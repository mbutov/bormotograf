//! Клиент фонового процесса: его находят, запускают и спрашивают команды bormo (#236).
//!
//! * shared.rs - общий процесс: найти, запустить, сменить прежнюю версию, остановить;
//! * private.rs - свой процесс команды, когда общего нет;
//! * call.rs, lines.rs - запрос и ответ, follow.rs - фразы, пока команда слушает;
//! * hold.rs - источники звука для записи звонка;
//! * relay.rs - загрузка моделей из журнала процесса - пользователю;
//! * launch.rs - чем и как процессы запускаются.
//!
//! Для команд, которые ещё на Python: `bormotograf daemon connect` - адрес и ключ общего процесса
//! строкой JSON или отказ, `daemon stop [--quiet]`, `daemon status`.

mod call;
mod follow;
pub mod hold;
pub mod launch;
mod lines;
mod private;
mod relay;
pub mod shared;

use std::process::ExitCode;
use std::time::Duration;

use serde_json::{Value, json};

pub use call::Trouble;
pub use follow::{Event, Phrases, SPEECH_STUCK};

use call::Info;
use private::Private;
use relay::Relay;

use crate::entry::Entry;
use crate::fetch::{Failure, reply};
use crate::terminal;

/// Не брать общий процесс.
const NO_SERVER: &str = "BORMO_NO_SERVER";
/// Одно устройство фоновый процесс открывает не дольше: Limits.open в serve/mod.rs, закрытие захвата и
/// вторая попытка вдвое дольше. Клиент ждёт дольше, иначе ошибка "устройство не открылось" до него
/// не доходит (#133).
const OPEN: Duration = Duration::from_secs(60);
const ANSWER: Duration = Duration::from_secs(10);

/// Процесс, который выполняет запросы команды.
pub struct Daemon {
    info: Info,
    /// None - общий, его журнал читает relay.
    private: Option<Private>,
    relay: Relay,
}

impl Daemon {
    /// Общий процесс, а без него - свой; почему так - в stderr.
    pub fn get(entry: &Entry) -> Result<Self, String> {
        match Self::shared(entry)? {
            Some(daemon) => Ok(daemon),
            None => Self::private(entry),
        }
    }

    /// Общий процесс; None - его нет, почему - в stderr.
    pub fn shared(entry: &Entry) -> Result<Option<Self>, String> {
        if std::env::var_os(NO_SERVER).is_some_and(|value| !value.is_empty()) {
            return Ok(None);
        }
        launch::ensure_home()?;
        let found = shared::connect(entry, None);
        let found = found.inspect_err(|absence| terminal::note(&format!("# {absence}")));
        Ok(found.ok().map(|info| Self {
            info,
            private: None,
            relay: Relay::new(launch::log_path()),
        }))
    }

    fn private(entry: &Entry) -> Result<Self, String> {
        let (private, info) = Private::start(entry)?;
        let relay = Relay::new(launch::log_path());
        Ok(Self {
            info,
            private: Some(private),
            relay,
        })
    }

    pub fn is_shared(&self) -> bool {
        self.private.is_none()
    }

    /// Ответ на запрос; пока его нет, показывать загрузку моделей.
    pub fn ask(&mut self, message: &Value) -> Result<Value, Trouble> {
        let (relay, is_shared) = (&mut self.relay, self.private.is_none());
        self.info.ask(message, None, || {
            if is_shared {
                relay.poll();
            }
        })
    }

    /// Причина для пользователя, когда запрос не выполнен.
    pub fn reason(&mut self, trouble: Trouble) -> String {
        match (trouble, &mut self.private) {
            (Trouble::Refused(reason), _) => reason,
            (_, Some(private)) => private.failure(),
            (_, None) => "фоновый процесс завершился, не ответив".into(),
        }
    }
}

/// Столько ждать ответа на подписку: устройства открываются по очереди.
fn opening_limit(sources: usize) -> Duration {
    ANSWER + OPEN * u32::try_from(sources.max(1)).unwrap_or(1)
}

/// Команда `daemon`.
pub fn run(args: &[String]) -> Result<(), String> {
    let words: Vec<&str> = args.iter().map(String::as_str).collect();
    match words[..] {
        ["connect"] => {
            launch::ensure_home()?;
            let found = shared::connect(Entry::load()?, None);
            let info = found.map(|info| json!({"port": info.port, "key": info.key}));
            reply(info.map_err(|absence| Failure::Refused(absence.to_string())))
        }
        ["stop"] | ["stop", "--quiet"] => match shared::stop(words.len() > 1) {
            true => Ok(()),
            false => Err(String::new()),
        },
        ["status"] => {
            println!("{}", status().unwrap_or_else(|absent| absent));
            Ok(())
        }
        _ => Err("daemon: нужно connect, stop [--quiet] или status".into()),
    }
}

/// Состояние общего процесса строкой; Err - он не запущен.
pub fn status() -> Result<String, String> {
    shared::status().ok_or_else(|| "фоновый процесс не запущен".into())
}

/// bormo serve: запустить общий процесс отдельно от терминала и вернуть консоль.
pub fn start(entry: &Entry, idle: Option<f64>) -> Result<ExitCode, String> {
    launch::ensure_home()?;
    let minutes = launch::idle_minutes(idle)?;
    if let Some(info) = shared::current(&entry.runtime()) {
        let (pid, port) = (info.pid, info.port);
        terminal::note(&format!("фоновый процесс уже запущен: {pid}, порт {port}"));
        return Ok(ExitCode::SUCCESS);
    }
    let info = shared::connect(entry, idle).map_err(|absence| match absence {
        shared::Absence::Busy { .. } => {
            format!("{absence}; заменить его - bormo serve --stop, потом bormo serve")
        }
        shared::Absence::NotStarted(_) => absence.to_string(),
    })?;
    terminal::note(&format!(
        "фоновый процесс {} запущен, порт {}, выход после {minutes} мин простоя; остановить - bormo \
         serve --stop",
        info.pid, info.port
    ));
    Ok(ExitCode::SUCCESS)
}

/// bormo serve --foreground: процесс в этом терминале, до Ctrl+C.
pub fn foreground(entry: &Entry, idle: Option<f64>) -> Result<ExitCode, String> {
    use crate::process;
    use std::process::Stdio;
    use std::sync::{Arc, Mutex, PoisonError};

    launch::ensure_home()?;
    let mut command = launch::prepared(&launch::hosted(launch::worker(entry, idle)?))?;
    // останавливает его закрытый stdin: Ctrl+C он не замечает
    let stdin = Arc::new(Mutex::new(None));
    let closing = Arc::clone(&stdin);
    process::on_stop(move || {
        drop(
            closing
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .take(),
        );
    });
    let started = command.stdin(Stdio::piped()).spawn();
    let mut worker = started.map_err(|e| format!("фоновый процесс не запустился: {e}"))?;
    *stdin.lock().unwrap_or_else(PoisonError::into_inner) = worker.stdin.take();
    let status = worker.wait().map_err(|e| e.to_string())?;
    let is_stopped = stdin.lock().is_ok_and(|stdin| stdin.is_none());
    if is_stopped {
        terminal::note("# фоновый процесс остановлен");
        return Ok(ExitCode::SUCCESS);
    }
    let code = u8::try_from(process::code(status)).unwrap_or(1);
    Ok(ExitCode::from(code))
}
