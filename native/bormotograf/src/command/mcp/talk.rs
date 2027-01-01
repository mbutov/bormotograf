//! Инструменты разговора и звонка: say, listen, stop_listening, live_start, live_read, live_stop.

use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::Arc;
use std::time::{Duration, Instant};

use super::arguments::Arguments;
use super::call::{Bormo, Call, Refusal};
use super::files;
use super::server::{Listener, Live, Server};
use super::stream::Stream;
use crate::command::transcribe::target;
use crate::stream::now;
use crate::{clock, personal, text};

const SPEED_MAX: f64 = 10.0;
/// Столько ждать, пока live загрузит модель и назовёт устройства. Дольше двух попыток открыть устройство
/// (Limits.open в serve/mod.rs), иначе вместо их ошибки агент услышал бы "расшифровка запущена" (#276).
const LIVE_START: Duration = Duration::from_secs(45);

impl Server {
    pub fn say(&self, call: &Call, given: &Arguments) -> Result<String, Refusal> {
        let said = given.text("text").unwrap_or_default();
        // только эмодзи, разметка или ссылки молча не прозвучали бы (#145)
        if text::for_piper(said).trim().is_empty() {
            return Err("в text нечего произносить".into());
        }
        let speed = given.number("speed");
        if !(speed > 0.0 && speed <= SPEED_MAX) {
            return Err(format!("speed - больше 0 и до {SPEED_MAX}").into());
        }
        let mut options = vec![format!("--speed={speed}")];
        options.extend(given.options(&["engine", "voice", "seen"]));
        if given.is_set("mute_mic") {
            options.push("--mute-mic".into());
        }
        let out = given.text("out").map(|out| files::new(out, &files::SOUND));
        let out = out.transpose()?;
        if let Some(out) = &out {
            options.extend(["-o".into(), out.display().to_string()]);
        }
        // текст через stdin: начало с "-" не примут за ключ (#163)
        let child = Bormo::start(self.entry, "say", &options, Stdio::piped())?;
        let answer = call.run(child, Some(said), None)?;
        Ok(match (out, answer.trim()) {
            (Some(out), _) => format!("записано в {}", out.display()),
            (None, "") => "сказано".into(),
            (None, answer) => answer.into(), // перебили посреди listen - так и скажет
        })
    }

    pub fn listen(&self, call: &Call, given: &Arguments) -> Result<String, Refusal> {
        let stream = self.listener(given)?;
        call.report("слушаю");
        let timeout = given.number("timeout");
        let heard = stream.wait_lines(call, seconds(timeout), seconds(given.number("pause")));
        if let Some(listener) = &mut self.state().listener
            && Arc::ptr_eq(&listener.stream, &stream)
        {
            listener.used = Instant::now();
        }
        let lines = heard?;
        if !lines.is_empty() {
            return Ok(lines.join("\n"));
        }
        // закрыли другим вызовом: stop_listening, live_start, listen с другим микрофоном
        if stream.is_stopped() {
            return Ok("микрофон закрыт другим вызовом, пока listen ждал фразу".into());
        }
        if !stream.is_alive() {
            return Err(stream.failure().into());
        }
        let silence = format!("за {timeout} с пользователь ничего не сказал");
        Ok(with_notes(silence, stream.warnings()))
    }

    /// Открытый микрофон с этими параметрами; другой открытый - закрыть.
    fn listener(&self, given: &Arguments) -> Result<Arc<Stream>, Refusal> {
        let mut options = given.options(&["voice"]);
        if !given.is_set("interrupt") {
            options.push("--no-interrupt".into());
        }
        let mic = given.text("mic");
        let mut state = self.open_state()?;
        if state.has_live() {
            return Err(
                "идёт расшифровка звонка: listen слышал бы реплики собеседникам как указания \
                 агенту. Управлять агентом во время звонка - текстом, после звонка - live_stop"
                    .into(),
            );
        }
        let is_same = |open: &&mut Listener| {
            let is_same_mic = mic.is_none() || mic == open.mic.as_deref();
            is_same_mic && open.options == options && open.stream.is_alive()
        };
        if let Some(open) = state.listener.as_mut().filter(is_same) {
            open.used = Instant::now();
            return Ok(Arc::clone(&open.stream));
        }
        state.stop_listener();
        // куски реплики собирает wait_lines: у вызовов listen разный pause
        let mut line = vec!["--speech-events".to_owned(), "--pause=0".to_owned()];
        line.extend(given.options(&["mic"]));
        line.extend_from_slice(&options);
        let stream = Arc::new(Stream::start(self.entry, "chat", &line)?);
        state.listener = Some(Listener {
            stream: Arc::clone(&stream),
            mic: mic.map(str::to_owned),
            options,
            used: Instant::now(),
        });
        Ok(stream)
    }

    pub fn stop_listening(&self, _call: &Call, _given: &Arguments) -> Result<String, Refusal> {
        Ok(match self.state().stop_listener() {
            true => "микрофон закрыт".into(),
            false => "микрофон и так не слушается".into(),
        })
    }

    pub fn live_start(&self, call: &Call, given: &Arguments) -> Result<String, Refusal> {
        let live = self.start_live(given)?;
        // live называет устройства, загрузив модель; другие строки "# " - не они (#143)
        let labels = [
            given.text("them").unwrap_or("собеседник"),
            given.text("me").unwrap_or("я"),
        ];
        let labels = labels.map(|label| format!("# {label}: "));
        let devices = live.stream.wait_notes(call, &labels, LIVE_START);
        let is_stopped = live.stream.is_stopped(); // live_stop, пока live запускался
        if devices.is_err() || !live.stream.is_alive() {
            // клиент отменил вызов: не оставлять расшифровку работать без его ведома
            self.drop_live(&live);
        }
        let devices = devices?;
        if is_stopped {
            return Err("расшифровку остановили (live_stop), пока она запускалась".into());
        }
        if live.stream.is_stopped() {
            return Err(live.stream.failure().into());
        }
        Ok(started(&live.target, devices, labels.len()))
    }

    /// Запустить live. Он сразу в состоянии сервера: второй live_start и listen его видят.
    fn start_live(&self, given: &Arguments) -> Result<Live, Refusal> {
        let mut state = self.open_state()?;
        if let Some(live) = state.live.as_ref().filter(|live| live.stream.is_alive()) {
            let target = live.target.display();
            return Err(format!("расшифровка уже идёт в {target}, live_stop - остановить").into());
        }
        let target = match given.text("out") {
            Some(out) => files::new(out, &files::TEXT)?,
            None => usual_target(),
        };
        state.stop_listener(); // реплики собеседникам - не указания агенту
        let mut options = vec!["-o".into(), target.display().to_string()];
        options.extend(given.options(&["mic", "speaker", "me", "them"]));
        let live = Live {
            stream: Arc::new(Stream::start(self.entry, "live", &options)?),
            target,
        };
        state.live = Some(live.clone());
        Ok(live)
    }

    /// Остановить этот live; из состояния убрать, только если там он, а не live другого вызова.
    fn drop_live(&self, live: &Live) {
        let mut state = self.state();
        let is_same = |known: &mut Live| Arc::ptr_eq(&known.stream, &live.stream);
        state.live.take_if(is_same);
        live.stream.stop();
    }

    pub fn live_read(&self, call: &Call, given: &Arguments) -> Result<String, Refusal> {
        let live = self.state().live.clone();
        let Some(Live { stream, .. }) = live else {
            return Err("расшифровка не запущена: live_start".into());
        };
        let wait = given.number("wait");
        let lines = match wait > 0.0 {
            true => stream.wait_lines(call, seconds(wait), Duration::ZERO)?,
            false => stream.take(),
        };
        // live_stop из другого вызова - не ошибка расшифровки
        if stream.is_stopped() {
            let stopped = "# расшифровка остановлена: live_stop".to_owned();
            return Ok([lines, vec![stopped]].concat().join("\n"));
        }
        if !lines.is_empty() {
            return Ok(lines.join("\n"));
        }
        if !stream.is_alive() {
            let reason = stream.failure();
            return Err(format!("расшифровка остановилась: {reason}").into());
        }
        Ok(with_notes("новых фраз нет".into(), stream.warnings()))
    }

    pub fn live_stop(&self, _call: &Call, _given: &Arguments) -> Result<String, Refusal> {
        let mut state = self.state();
        let Some(live) = state.live.take() else {
            return Ok("расшифровка не запущена".into());
        };
        live.stream.stop();
        drop(state);
        let target = live.target.display();
        let stopped = format!("# расшифровка остановлена, файл {target}");
        Ok([live.stream.take(), vec![stopped]].concat().join("\n"))
    }
}

fn with_notes(first: String, notes: Vec<String>) -> String {
    [vec![first], notes].concat().join("\n")
}

/// Ответ live_start; expected - сколько строк об устройствах должно быть.
fn started(target: &Path, devices: Vec<String>, expected: usize) -> String {
    let is_open = devices.len() == expected;
    let first = match is_open {
        true => format!("расшифровка идёт, файл {}", target.display()),
        false => format!(
            "расшифровка запущена, файл {}, но устройства ещё не открылись: проверить - live_read",
            target.display()
        ),
    };
    with_notes(first, devices)
}

/// Срок из аргумента: отрицательный - нисколько, непомерный - без срока.
fn seconds(given: f64) -> Duration {
    Duration::try_from_secs_f64(given.max(0.0)).unwrap_or(Duration::MAX)
}

/// Файл расшифровки, если агент его не назвал: в текущем каталоге, а если туда не записать (клиенты
/// запускают сервер и из корня диска) - в домашнем.
fn usual_target() -> PathBuf {
    let name = format!("live-{}.txt", clock::dashed(now()));
    let here = std::env::current_dir().unwrap_or_default();
    let is_usable = here.parent().is_some() && is_writable(&here.join(&name));
    let folder = if is_usable { here } else { personal::home() };
    target::free(&folder.join(name))
}

/// Можно ли создать такой файл; занятый - не трогать.
fn is_writable(path: &Path) -> bool {
    match std::fs::File::create_new(path) {
        Ok(_) => std::fs::remove_file(path).is_ok(),
        Err(e) => e.kind() == std::io::ErrorKind::AlreadyExists,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;

    #[test]
    fn live_start_does_not_promise_devices_that_are_not_open() {
        let answer = |devices: &[&str]| {
            let devices = devices.iter().map(|&line| line.into()).collect();
            started(Path::new("звонок.txt"), devices, 2)
        };
        let open = answer(&["# собеседник: Динамики", "# я: Гарнитура"]);
        assert!(open.starts_with("расшифровка идёт, файл звонок.txt\n# собеседник"));
        let waiting = answer(&["# собеседник: Динамики"]);
        assert!(waiting.contains("ещё не открылись"), "{waiting}");
        assert!(waiting.ends_with("# собеседник: Динамики"));
    }

    #[test]
    fn terms_from_arguments() {
        assert_eq!(seconds(0.5), Duration::from_millis(500));
        assert_eq!(seconds(-1.0), Duration::ZERO);
        assert_eq!(seconds(f64::MAX), Duration::MAX);
        assert_eq!(seconds(f64::NAN), Duration::ZERO);
    }

    #[test]
    fn probe_leaves_nothing() {
        let folder = temp_dir("mcp-live");
        assert!(is_writable(&folder.join("live.txt")));
        assert!(!folder.join("live.txt").exists());
        assert!(!is_writable(&folder.join("нет").join("live.txt")));
        std::fs::remove_dir_all(folder).unwrap();
    }
}
