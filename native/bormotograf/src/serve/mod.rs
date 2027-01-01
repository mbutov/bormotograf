//! `serve`: фоновый процесс bormo (#235).
//!
//! `bormotograf serve --version ВЕРСИЯ --library ФАЙЛ --silero КОМАНДА --packages КАТАЛОГ
//! --journals КАТАЛОГ --idle МИН` - модели остаются загруженными, команды bormo передают запросы через локальный
//! сокет (server.rs).
//!
//! * --version - версия bormo и отпечаток его окружения: их сверяет клиент;
//! * --library - библиотека sherpa-onnx, --silero - команда голосов Silero, список слов JSON,
//!   --packages - каталог, куда ставить их пакеты Python;
//! * --journals - где держать звук источников, пока его слушают;
//! * --idle - выйти после стольких минут без работы.
//!
//! Адрес, ключ и номер процесса - в `server.json` каталога bormo. Запускает процесс сторож
//! (supervise): закрыт stdin - сторожа нет, процесс выходит. Без сторожа (`bormo serve
//! --foreground`) так его останавливает Ctrl+C.
//!
//! `--private` - свой процесс одной команды: `server.json` не пишет, адрес и ключ - первой строкой
//! stdout, общему не мешает.
//!
//! Модели, воспроизведение, захват и разбор звука, выбор устройств и чтение файлов - свои процессы:
//! сбой одного из них - ошибка одного запроса или источника.
//!
//! `--open-s`, `--adopt-s` и `--ear-s` - сроки для тестов (Limits).

mod caller;
mod capture;
mod ear;
mod engine;
pub mod engines;
mod hearing;
mod hub;
mod playing;
mod progress;
mod said;
mod server;
mod source;
mod speaking;
mod subscriber;
mod supervisor;
mod talk;
mod voices;
mod volume;

use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use serde_json::{Value, json};

use crate::disk::{self, Access};
use crate::own;
use crate::{models, number, process, random_hex};
use engines::Engines;
use hub::Hub;
use playing::Playing;
use server::Server;
use source::{Key, Kind};
use supervisor::Supervisor;

/// Частота распознавания.
const RATE: f64 = 16000.0;
const INFO: &str = "server.json";
/// Сторожа нет - выйти с этим кодом.
const ORPHAN: i32 = 3;
const STEP: Duration = Duration::from_millis(20);

/// Сроки источников звука.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Limits {
    /// Устройство не открылось за столько - захват заново, ждать вдвое дольше, потом ошибка.
    open: Duration,
    /// Подхваченный захват без подписчиков столько ждёт их возвращения.
    adopt: Duration,
    /// Разбор упал, проработав меньше, - ошибка источника, дольше - запустить заново.
    ear: Duration,
}

struct Options {
    version: String,
    library: String,
    silero: Vec<String>,
    /// Каталог пакетов Python: в него ставятся пакеты Silero.
    packages: String,
    journals: PathBuf,
    idle: Duration,
    limits: Limits,
    is_private: bool,
}

/// Команда `serve`.
pub fn run(args: &[String]) -> Result<(), String> {
    let options = parse(args)?;
    process::ignore_interrupt(); // Ctrl+C - дело bormo: он закроет stdin
    let home = models::home();
    if !options.is_private
        && let Some(pid) = running(&home.join(INFO))
    {
        log(&format!("фоновый процесс уже запущен: {pid}"));
        return Ok(());
    }
    let supervisor = Supervisor::found();
    let captures = supervisor.as_ref().map(adoptable).unwrap_or_default();

    let engines = Arc::new(Engines::new(
        options.library,
        options.silero,
        options.packages,
    )?);
    let playing = Arc::new(Playing::default());
    let hub = Hub::new(
        (home.clone(), options.journals),
        options.limits,
        supervisor.clone(),
        Arc::clone(&engines),
        Arc::clone(&playing),
    );
    if let Some(supervisor) = &supervisor
        && !captures.is_empty()
    {
        log(&format!("подхватываю захваты звука: {}", captures.len()));
        hub.adopt(captures, supervisor);
    }
    let key = random_hex(16)?;
    let server = Server::new(
        key.clone(),
        options.idle,
        &engines,
        Arc::clone(&hub),
        playing,
    )?;
    let port = server.port()?;
    let (pid, worker) = (std::process::id(), std::env::var("BORMO_WORKER_ID").ok());
    let info = json!({"pid": pid, "port": port, "key": key, "version": options.version,
        "worker": worker});
    let path = home.join(INFO);
    if options.is_private {
        println!("{info}");
    } else {
        disk::write_whole(&path, &info.to_string(), Access::Owner)
            .map_err(|e| format!("{}: {e}", path.display()))?;
    }
    let minutes = options.idle.as_secs_f64() / 60.0;
    log(&format!(
        "фоновый процесс {pid}, порт {port}, выход после {minutes} мин простоя"
    ));
    watch_owner(supervisor.is_some(), hub, path.clone());
    let leaving = || {
        // ping больше не отвечу: не считать зависшим и не перезапускать
        let _ = supervisor.map(|supervisor| supervisor.call(json!({"cmd": "leaving"})));
    };
    let finished = server.run(leaving);
    forget(&path);
    finished
}

/// Номер фонового процесса, который уже отвечает.
fn running(info: &Path) -> Option<u64> {
    let info: Value = serde_json::from_str(&std::fs::read_to_string(info).ok()?).ok()?;
    let port = u16::try_from(info["port"].as_u64()?).ok()?;
    let ping = json!({"cmd": "ping", "key": info["key"]});
    let answer = supervisor::request(port, &ping).ok()?;
    (answer["ok"] == true).then_some(info["pid"].as_u64()?)
}

fn parse(args: &[String]) -> Result<Options, String> {
    let (mut version, mut library, mut silero, mut journals) = (None, None, None, None);
    let mut packages = String::new();
    let mut idle: Option<f64> = None;
    let mut is_private = false;
    let (mut open, mut adopt, mut ear) = (10.0, 60.0, 10.0);
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        if arg == "--private" {
            is_private = true;
            continue;
        }
        let value = rest.next();
        let text = || value.cloned().ok_or(format!("{arg}: нужно значение"));
        match arg.as_str() {
            "--version" => version = Some(text()?),
            "--library" => library = Some(text()?),
            "--silero" => silero = Some(text()?),
            "--packages" => packages = text()?,
            "--journals" => journals = Some(text()?),
            "--idle" => idle = Some(number(arg, value)?),
            "--open-s" => open = number(arg, value)?,
            "--adopt-s" => adopt = number(arg, value)?,
            "--ear-s" => ear = number(arg, value)?,
            other => return Err(format!("непонятный параметр {other:?}")),
        }
    }
    let needed = |value: Option<String>, name| value.ok_or(format!("serve: нужно {name}"));
    let seconds = |value: f64| Duration::try_from_secs_f64(value).map_err(|e| e.to_string());
    let silero = needed(silero, "--silero")?;
    Ok(Options {
        version: needed(version, "--version")?,
        library: needed(library, "--library")?,
        silero: serde_json::from_str(&silero).map_err(|e| format!("--silero: {e}"))?,
        packages,
        journals: needed(journals, "--journals")?.into(),
        idle: seconds(idle.ok_or("serve: нужно --idle")? * 60.0)?,
        limits: Limits {
            open: seconds(open)?,
            adopt: seconds(adopt)?,
            ear: seconds(ear)?,
        },
        is_private,
    })
}

/// Захваты, которые сторож держит от прежнего фонового процесса; мёртвые - отпустить, с журналом.
fn adoptable(supervisor: &Supervisor) -> Vec<(Key, PathBuf)> {
    let captures = supervisor
        .call(json!({"cmd": "captures"}))
        .unwrap_or_default();
    let captures = captures.as_array().into_iter().flatten();
    let alive = captures.filter(|capture| {
        let is_alive = capture["alive"] == true;
        if !is_alive {
            let _ = supervisor.call(json!({"cmd": "release", "path": capture["path"]}));
        }
        is_alive
    });
    alive.filter_map(adopted).collect()
}

fn adopted(capture: &Value) -> Option<(Key, PathBuf)> {
    let text = |name: &str| own::text_of(&capture[name]);
    let flags = capture["flags"].as_array().into_iter().flatten();
    let key = Key::new(
        Kind::named(&text("kind")?)?,
        text("spec"),
        text("host"),
        flags.filter_map(own::text_of).collect(),
    );
    Some((key, text("path")?.into()))
}

/// Закрыт stdin - запустившего процесса больше нет.
fn watch_owner(is_supervised: bool, hub: Arc<Hub>, info: PathBuf) {
    std::thread::spawn(move || {
        let _ = std::io::stdin().lock().read_to_end(&mut Vec::new());
        if is_supervised {
            // захваты закроются сами, а клиенты переподключатся к новому сторожу
            std::process::exit(ORPHAN);
        }
        hub.close("фоновый процесс остановлен");
        forget(&info);
        std::process::exit(0);
    });
}

/// Удалить свой server.json, а не нового процесса, запущенного следом.
fn forget(path: &Path) {
    let text = std::fs::read_to_string(path).unwrap_or_default();
    let info: Value = serde_json::from_str(&text).unwrap_or_default();
    if info["pid"] == std::process::id() {
        let _ = std::fs::remove_file(path);
    }
}

/// Имя, которого ещё не было.
fn random_name() -> String {
    random_hex(4).unwrap_or_else(|_| format!("{:x}", crate::stream::now().to_bits()))
}

/// Строка в журнал фонового процесса.
fn log(text: &str) {
    use std::io::Write;
    let _ = writeln!(std::io::stderr(), "# {text}"); // журнал не пишется - работать дальше
}

/// Подробности разбора фраз - только с BORMO_DEBUG.
fn debug(text: impl FnOnce() -> String) {
    static WANTED: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    if *WANTED.get_or_init(|| std::env::var("BORMO_DEBUG").is_ok_and(|value| !value.is_empty())) {
        log(&format!("hub: {}", text()));
    }
}

/// Упавший поток не останавливает остальные: данные под замком целы и после него.
fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Ждать условия не дольше limit; true - дождались.
fn wait_until(limit: Duration, is_done: impl Fn() -> bool) -> bool {
    let deadline = Instant::now() + limit;
    while !is_done() {
        if Instant::now() >= deadline {
            return false;
        }
        std::thread::sleep(STEP);
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(line: &str) -> Vec<String> {
        line.split(' ').map(str::to_owned).collect()
    }

    #[test]
    fn options() {
        let needed = r#"--version 1 --library l --silero ["python","-m"] --journals j --idle 0.5"#;
        let options = parse(&args(&format!("{needed} --open-s 2"))).unwrap();
        assert_eq!(options.silero, ["python", "-m"]);
        assert_eq!(options.idle, Duration::from_secs(30));
        assert_eq!(options.limits.open, Duration::from_secs(2));
        assert_eq!(options.limits.adopt, Duration::from_secs(60));
        assert!(parse(&args("--version 1")).is_err());
        assert!(parse(&args(&format!("{needed} --idle -1"))).is_err());
        assert!(parse(&args(&format!("{needed} --loud 1"))).is_err());
    }

    #[test]
    fn adopted_source() {
        let capture = json!({"kind": "mic", "spec": null, "host": "laptop", "path": "/j/mic-1",
            "flags": ["typing", "raw"], "alive": true});
        let (key, path) = adopted(&capture).unwrap();
        assert_eq!(
            (key.kind, key.device, key.host.as_deref()),
            (Kind::Mic, None, Some("laptop"))
        );
        assert_eq!(key.flags, ["raw", "typing"]);
        assert_eq!(path, PathBuf::from("/j/mic-1"));
        assert!(adopted(&json!({"kind": "screen", "path": "x"})).is_none());
    }
}
