//! Модель в своём процессе (`synth`, `recognize`, `voiceprint` или Silero): один запрос - один ответ.
//!
//! Обмен - в voice/exchange.rs. Процесс упал на запросе или завис - ошибка с причиной, следующий
//! запрос запустит его заново. Убит, пока ждал (системе не хватило памяти), - запустится сразу.

use std::io::{BufRead, BufReader, Read, Write};
use std::process::{Child, Stdio};
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, channel};
use std::time::Duration;

use crate::process;

/// Столько модель может загружаться или думать над самым коротким запросом (#264).
const ANSWER: Duration = Duration::from_secs(120);
const CLOSE: Duration = Duration::from_secs(5);
/// Строки о ходе долгой работы: ответ ещё впереди, срок - от последней из них.
const PROGRESS: [&str; 3] = ["stage", "part", "note"];
/// Ответы отсчётами float32, остальные с данными - байтами.
const SAMPLES: [&str; 2] = ["audio", "print"];
const SAMPLE_BYTES: u64 = 4;
/// Сигнал KILL кодом процесса.
const KILLED: i32 = -9;

pub struct Reply {
    pub kind: String,
    pub value: String,
    /// Отсчёты или текст, если они есть у такого ответа.
    pub data: Vec<u8>,
}

pub struct Engine {
    line: Vec<String>,
    /// Что не вышло, если не вышло: "синтез", "распознавание".
    what: &'static str,
    /// Прибавка к сроку ответа на байт запроса.
    per_byte: Duration,
    running: Option<Running>,
    /// Что процесс сказал о модели: частота звука, размер отпечатка.
    pub value: u32,
}

impl Engine {
    pub fn start(
        line: Vec<String>,
        what: &'static str,
        per_byte: Duration,
    ) -> Result<Self, String> {
        let mut engine = Self {
            line,
            what,
            per_byte,
            running: None,
            value: 0,
        };
        engine.run()?;
        Ok(engine)
    }

    /// Ответ на запрос: строку header и data за ней; heard - строки о ходе работы.
    pub fn ask(
        &mut self,
        header: &str,
        data: &[u8],
        mut heard: impl FnMut(&Reply),
    ) -> Result<Reply, String> {
        if self.running.as_mut().is_some_and(Running::has_exited) {
            self.running = None;
        }
        if self.running.is_none() {
            self.run()?;
        }
        let request = [header.as_bytes(), b"\n", data].concat();
        let length = u32::try_from(request.len()).unwrap_or(u32::MAX);
        if let Some(running) = &self.running {
            let _ = running.requests.send(request); // процесс вышел - скажет ответ
        }
        let mut limit = ANSWER + self.per_byte * length;
        loop {
            let reply = self.reply(limit)?;
            if !PROGRESS.contains(&reply.kind.as_str()) {
                return match reply.kind.as_str() {
                    "error" => Err(format!("{}: {}", self.what, reply.value)),
                    _ => Ok(reply),
                };
            }
            heard(&reply);
            limit = ANSWER;
        }
    }

    fn run(&mut self) -> Result<(), String> {
        let started = Running::start(&self.line);
        self.running = Some(started.map_err(|e| format!("{}: {e}", self.what))?);
        self.value = self.reply(ANSWER)?.value.parse().unwrap_or_default();
        Ok(())
    }

    fn reply(&mut self, limit: Duration) -> Result<Reply, String> {
        let running = self.running.as_ref().ok_or("модель не запущена")?;
        running.replies.recv_timeout(limit).map_err(|problem| {
            let reason = match (problem, self.running.take()) {
                (RecvTimeoutError::Timeout, _) => {
                    format!("модель не ответила за {} с", limit.as_secs())
                }
                (_, running) => running.map(Running::failure).unwrap_or_default(),
            };
            format!("{}: {reason}", self.what)
        })
    }
}

struct Running {
    child: Child,
    /// Запросы - потоку записи: зависшая модель не дочитает их, а срок ответа идёт.
    requests: Sender<Vec<u8>>,
    replies: Receiver<Reply>,
    errors: Receiver<Vec<u8>>,
}

impl Running {
    fn start(line: &[String]) -> Result<Self, String> {
        let mut child = process::command(line)?
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|e| e.to_string())?;
        let (requests, asked) = channel::<Vec<u8>>();
        if let Some(mut stdin) = child.stdin.take() {
            std::thread::spawn(move || {
                while let Ok(request) = asked.recv() {
                    if stdin
                        .write_all(&request)
                        .and_then(|()| stdin.flush())
                        .is_err()
                    {
                        return;
                    }
                }
            });
        }
        let (sender, replies) = channel();
        if let Some(stdout) = child.stdout.take() {
            std::thread::spawn(move || {
                let mut stdout = BufReader::new(stdout);
                while let Some(reply) = read(&mut stdout) {
                    if sender.send(reply).is_err() {
                        return;
                    }
                }
            });
        }
        let errors = process::gather(child.stderr.take());
        Ok(Self {
            child,
            requests,
            replies,
            errors,
        })
    }

    fn has_exited(&mut self) -> bool {
        !matches!(self.child.try_wait(), Ok(None))
    }

    /// Почему процесс вышел, не ответив.
    fn failure(mut self) -> String {
        let status = process::wait(&mut self.child, CLOSE).ok().flatten();
        let code = status.map(process::code);
        if code == Some(KILLED) {
            return "процесс завершён снаружи (сигнал 9): возможно, системе не хватило памяти"
                .into();
        }
        let errors = self.errors.recv_timeout(process::PIPE_WAIT);
        let reason = process::last_line(&errors.unwrap_or_default());
        match reason.trim_start_matches("помощник: ") {
            "" => format!("помощник bormotograf вышел с кодом {}", code.unwrap_or(-1)),
            reason => reason.to_owned(),
        }
    }
}

impl Drop for Running {
    /// Занятый запросом процесс не дослушает, остальные выходят, когда закрыт stdin.
    fn drop(&mut self) {
        self.requests = channel().0;
        let child = &mut self.child;
        if !matches!(child.try_wait(), Ok(Some(_))) {
            process::kill_tree(child);
            let _ = child.wait();
        }
    }
}

/// Следующий ответ; None - процесс вышел или прислал не то.
fn read(output: &mut impl BufRead) -> Option<Reply> {
    let mut line = String::new();
    output.read_line(&mut line).ok()?;
    let line = line.strip_suffix('\n')?;
    let (kind, value) = line.split_once(' ').unwrap_or((line, ""));
    let size = match kind {
        "text" => value.parse().ok()?,
        kind if SAMPLES.contains(&kind) => value.parse::<u64>().ok()?.checked_mul(SAMPLE_BYTES)?,
        _ => 0,
    };
    let mut data = Vec::new();
    output.take(size).read_to_end(&mut data).ok()?;
    (data.len() as u64 == size).then(|| Reply {
        kind: kind.into(),
        value: value.into(),
        data,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn replies_with_data_and_without() {
        let mut output: &[u8] = b"ready 16000\naudio 1\nabcdtext 3\nabcerror two words\ntext 5\nab";
        let mut next = || read(&mut output).map(|r| (r.kind, r.value, r.data.len()));
        let expected = |kind: &str, value: &str, size| Some((kind.into(), value.into(), size));
        assert_eq!(next(), expected("ready", "16000", 0));
        assert_eq!(next(), expected("audio", "1", 4));
        assert_eq!(next(), expected("text", "3", 3));
        assert_eq!(next(), expected("error", "two words", 0));
        assert_eq!(next(), None); // упал посреди ответа
    }

    #[cfg(unix)]
    fn script(text: &str) -> Vec<String> {
        ["/bin/sh", "-c", text].map(str::to_owned).to_vec()
    }

    #[cfg(unix)]
    #[test]
    fn failure_named_and_model_restarted() {
        let script = script("echo ready 7; read x; echo ошибка >&2; exit 3");
        let mut engine = Engine::start(script, "синтез", Duration::ZERO).unwrap();
        assert_eq!(engine.value, 7);
        for _ in 0..2 {
            let failed = engine.ask("say", b"", |_| ()).err();
            assert_eq!(failed.as_deref(), Some("синтез: ошибка"));
        }
    }

    #[cfg(unix)]
    #[test]
    fn progress_then_answer() {
        let script = script("echo ready 0; read x; echo stage раз; echo text 2; echo ok");
        let mut engine = Engine::start(script, "распознавание", Duration::ZERO).unwrap();
        let mut stages = Vec::new();
        let reply = engine.ask("file 0", b"", |step| stages.push(step.value.clone()));
        assert_eq!(reply.unwrap().data, b"ok");
        assert_eq!(stages, ["раз"]);
    }

    #[cfg(unix)]
    #[test]
    fn missing_program_is_error() {
        let problem = Engine::start(vec!["/нет/такой".into()], "синтез", Duration::ZERO);
        assert!(problem.err().unwrap().starts_with("синтез: "));
    }
}
