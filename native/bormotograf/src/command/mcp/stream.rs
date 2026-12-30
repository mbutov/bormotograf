//! Долгий `bormo chat` или `bormo live`: строки stdout копятся до следующего вызова инструмента.

use std::io::{BufRead, BufReader, Read};
use std::process::Stdio;
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use super::call::{Bormo, Call, Refusal, ending};
use crate::entry::Entry;
use crate::process;

/// Нарезчик режет фразы до 8 с: речь дольше без строки - шум или отсеянное (эхо, чужой голос).
const SPEECH_STUCK: Duration = Duration::from_secs(12);
const PROGRESS: Duration = Duration::from_secs(5);
/// Так часто смотреть, не отменён ли вызов и не вышел ли процесс.
const STEP: Duration = Duration::from_millis(200);
/// Столько ждать, пока процесс закроет файл расшифровки.
const STOP: Duration = Duration::from_secs(5);
/// Отметки `chat --speech-events`.
const SPEECH: &str = "# речь";
const SILENCE: &str = "# тишина";
const WARNING: &str = "# внимание: ";

pub struct Stream {
    child: Mutex<Bormo>,
    heard: Arc<Heard>,
}

#[derive(Default)]
struct Heard {
    state: Mutex<State>,
    news: Condvar,
}

#[derive(Default)]
struct State {
    /// Ещё не отданные строки.
    lines: Vec<String>,
    /// stderr без отметок речи.
    notes: Vec<String>,
    is_speaking: bool,
    speech_changed: Option<Instant>,
    is_stopped: bool,
    /// Сколько потоков вывода ещё читается.
    open: usize,
}

impl Heard {
    fn lock(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn wait<'a>(&self, state: MutexGuard<'a, State>, time: Duration) -> MutexGuard<'a, State> {
        let woken = self.news.wait_timeout(state, time);
        woken.unwrap_or_else(PoisonError::into_inner).0
    }

    /// Читать поток до конца в своём потоке.
    fn read(
        self: &Arc<Self>,
        pipe: Option<impl Read + Send + 'static>,
        add: fn(&mut State, String),
    ) {
        let Some(pipe) = pipe else {
            return;
        };
        self.lock().open += 1;
        let heard = Arc::clone(self);
        std::thread::spawn(move || {
            for line in BufReader::new(pipe).split(b'\n').map_while(Result::ok) {
                let line = String::from_utf8_lossy(&line);
                add(&mut heard.lock(), line.trim_end().to_owned());
                heard.news.notify_all();
            }
            heard.lock().open -= 1;
            heard.news.notify_all();
        });
    }
}

impl State {
    fn add_line(&mut self, line: String) {
        if !line.is_empty() {
            self.lines.push(line);
        }
    }

    fn add_note(&mut self, line: String) {
        if line != SPEECH && line != SILENCE {
            return self.notes.push(line);
        }
        self.is_speaking = line == SPEECH;
        self.speech_changed = Some(Instant::now());
    }

    /// Реплика закончена: с последней строки (last) и конца речи прошло pause. Строка приходит в
    /// конце фразы, и пауза посреди реплики без учёта речи выглядела бы её концом (#45).
    fn is_finished(&self, last: Instant, pause: Duration) -> bool {
        let changed = self
            .speech_changed
            .map_or(last, |changed| changed.max(last));
        let limit = if self.is_speaking {
            SPEECH_STUCK
        } else {
            pause
        };
        changed.elapsed() >= limit
    }
}

impl Stream {
    pub fn start(entry: &Entry, command: &'static str, options: &[String]) -> Result<Self, String> {
        Bormo::start(entry, command, options, Stdio::null()).map(Self::follow)
    }

    fn follow(mut child: Bormo) -> Self {
        let heard = Arc::new(Heard::default());
        heard.read(child.process.stdout.take(), State::add_line);
        heard.read(child.process.stderr.take(), State::add_note);
        Self {
            child: Mutex::new(child),
            heard,
        }
    }

    fn child(&self) -> MutexGuard<'_, Bormo> {
        self.child.lock().unwrap_or_else(PoisonError::into_inner)
    }

    pub fn is_alive(&self) -> bool {
        self.child().is_alive()
    }

    /// Остановлен отсюда, а не закончился сам.
    pub fn is_stopped(&self) -> bool {
        self.heard.lock().is_stopped
    }

    pub fn take(&self) -> Vec<String> {
        std::mem::take(&mut self.heard.lock().lines)
    }

    /// Предупреждения bormo, например микрофон молчит нулями.
    pub fn warnings(&self) -> Vec<String> {
        let state = self.heard.lock();
        let warnings = state.notes.iter().filter(|line| line.starts_with(WARNING));
        warnings
            .map(|line| line.trim_start_matches("# ").to_owned())
            .collect()
    }

    /// Почему процесс вышел.
    pub fn failure(&self) -> String {
        self.wait_output();
        let reason = ending(&self.heard.lock().notes.join("\n"));
        if !reason.is_empty() {
            return reason;
        }
        let mut child = self.child();
        let status = child.process.try_wait().ok().flatten();
        let code = status.map_or(-1, process::code);
        format!("bormo {}: код {code}", child.command)
    }

    /// Ждать первую строку до timeout, затем тишину в pause; без строк - пусто.
    pub fn wait_lines(
        &self,
        call: &Call,
        timeout: Duration,
        pause: Duration,
    ) -> Result<Vec<String>, Refusal> {
        let started = Instant::now();
        let mut reported = started;
        let (mut count, mut last) = (0, None);
        loop {
            let is_alive = self.is_alive();
            let mut state = self.heard.lock();
            if state.lines.len() != count {
                (count, last) = (state.lines.len(), Some(Instant::now()));
            }
            let is_over = match last {
                None => started.elapsed() >= timeout || (!is_alive && state.open == 0),
                Some(last) => state.is_finished(last, pause),
            };
            if is_over {
                return Ok(std::mem::take(&mut state.lines));
            }
            drop(self.heard.wait(state, STEP));
            if call.is_stopped() {
                return Err(Refusal::Cancelled);
            }
            if reported.elapsed() >= PROGRESS {
                reported = Instant::now();
                call.report("слушаю");
            }
        }
    }

    /// Ждать в stderr по строке на каждое начало из prefixes: процесс сообщил, что готов.
    pub fn wait_notes(
        &self,
        call: &Call,
        prefixes: &[String],
        timeout: Duration,
    ) -> Result<Vec<String>, Refusal> {
        let started = Instant::now();
        loop {
            let is_alive = self.is_alive();
            let state = self.heard.lock();
            let find = |prefix: &String| state.notes.iter().find(|line| line.starts_with(prefix));
            let found: Vec<String> = prefixes.iter().filter_map(find).cloned().collect();
            if found.len() == prefixes.len() || !is_alive || started.elapsed() >= timeout {
                return Ok(found);
            }
            drop(self.heard.wait(state, STEP));
            if call.is_stopped() {
                return Err(Refusal::Cancelled);
            }
        }
    }

    /// Остановить процесс: live закрывает файл расшифровки. Строки остаются для take.
    pub fn stop(&self) {
        self.heard.lock().is_stopped = true;
        let mut child = self.child();
        if child.is_alive() {
            #[cfg(unix)]
            process::terminate(child.process.id());
            // Windows: попросить процесс без окна нельзя, а строки в файле - уже все
            if cfg!(windows) || matches!(process::wait(&mut child.process, STOP), Ok(None)) {
                let _ = child.process.kill();
            }
            let _ = child.process.wait();
        }
        drop(child);
        self.wait_output();
    }

    /// Дождаться конца вывода процесса, который вышел.
    fn wait_output(&self) {
        let started = Instant::now();
        let mut state = self.heard.lock();
        while state.open > 0 && started.elapsed() < process::PIPE_WAIT {
            state = self.heard.wait(state, STEP);
        }
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::super::call::tests::{call, script};
    use super::*;

    const SHORT: Duration = Duration::from_millis(400);

    #[test]
    fn phrases_collected_until_pause() {
        let (call, _) = call();
        let stream = Stream::follow(script("echo раз; sleep 0.1; echo два; exec sleep 60"));
        let wait = |timeout| stream.wait_lines(&call, timeout, SHORT).unwrap();
        assert_eq!(wait(STOP), ["раз", "два"]);
        assert!(wait(SHORT).is_empty());
        assert!(stream.is_alive() && !stream.is_stopped());
        stream.stop();
        assert!(!stream.is_alive() && stream.is_stopped());
    }

    #[test]
    fn failure_and_warnings() {
        let (call, _) = call();
        let text = "echo '# внимание: тишина' >&2; echo 'нет микрофона' >&2; exit 1";
        let stream = Stream::follow(script(text));
        assert!(stream.wait_lines(&call, STOP, SHORT).unwrap().is_empty());
        assert_eq!(stream.failure(), "# внимание: тишина\nнет микрофона");
        assert_eq!(stream.warnings(), ["внимание: тишина"]);
        assert_eq!(
            Stream::follow(script("exit 3")).failure(),
            "bormo devices: код 3"
        );
    }

    #[test]
    fn pause_inside_speech_is_not_the_end() {
        let ago = |seconds| Instant::now().checked_sub(Duration::from_secs(seconds));
        let state = |is_speaking, changed| State {
            is_speaking,
            speech_changed: ago(changed),
            ..State::default()
        };
        let (last, pause) = (ago(5).unwrap(), Duration::from_secs(2));
        assert!(State::default().is_finished(last, pause));
        assert!(!state(true, 3).is_finished(last, pause));
        assert!(!state(false, 1).is_finished(last, pause));
        assert!(state(false, 3).is_finished(last, pause));
        // шум без единой строки концу реплики не мешает
        assert!(state(true, 60).is_finished(ago(13).unwrap(), pause));
    }
}
