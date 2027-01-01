//! Запуск фонового процесса: общего, со сторожем и отдельно от терминала, и своего у команды.

use std::fs::OpenOptions;
use std::path::PathBuf;
use std::process::{Command, Stdio};

use serde_json::json;

use crate::entry::{self, Entry};
use crate::fetch::Failure;
use crate::{answer, models, own, process, silero};

/// Без работы процесс выходит через столько минут.
const IDLE_MIN: f64 = 30.0;
const IDLE: &str = "BORMO_SERVE_IDLE";
/// Устройства и модель распознавания каждая команда называет сама: иначе `chat --asr ru`, запустивший
/// фоновый процесс, сменил бы модель по умолчанию всем следующим командам.
const OWN_CHOICE: [&str; 3] = ["BORMO_MIC", "BORMO_SPEAKER", "BORMO_ASR"];
/// Журнал больше этого при запуске обрезается до последних LOG_KEEP байтов.
const LOG_MAX: u64 = 1 << 20;
const LOG_KEEP: u64 = 256 << 10;

/// Журнал общего фонового процесса.
pub fn log_path() -> PathBuf {
    models::home().join("server.log")
}

/// Через сколько минут без работы выйти: --idle, BORMO_SERVE_IDLE или 30.
pub fn idle_minutes(given: Option<f64>) -> Result<f64, String> {
    if let Some(minutes) = given.filter(|minutes| *minutes != 0.0) {
        return Ok(minutes);
    }
    match std::env::var(IDLE).ok().filter(|text| !text.is_empty()) {
        Some(text) => text
            .trim()
            .parse()
            .map_err(|_| format!("{IDLE}={text}: нужно число минут")),
        None => Ok(IDLE_MIN),
    }
}

/// Команда рабочего процесса.
pub fn worker(entry: &Entry, idle: Option<f64>) -> Result<Vec<String>, String> {
    let silero = json!(silero::program(entry)).to_string();
    let library = entry.library().map_err(Failure::reason)?;
    let library = library.to_string_lossy();
    let packages = entry.python.as_ref().map(|python| python.packages.clone());
    let packages = packages.unwrap_or_default();
    let journals = models::journals().map_err(|e| format!("каталог журналов звука: {e}"))?;
    Ok(own::line(&[
        "serve",
        "--version",
        &entry.runtime(),
        "--library",
        &library,
        "--silero",
        &silero,
        "--packages",
        &packages.to_string_lossy(),
        "--journals",
        &journals.to_string_lossy(),
        "--idle",
        &idle_minutes(idle)?.to_string(),
    ]))
}

/// Команда сторожа: он запустит рабочий процесс и будет за ним следить.
fn supervisor(entry: &Entry, idle: Option<f64>) -> Result<Vec<String>, String> {
    let journals = models::journals().map_err(|e| format!("каталог журналов звука: {e}"))?;
    let home = models::home();
    let mut line = own::line(&[
        "supervise",
        "--home",
        &home.to_string_lossy(),
        "--journals",
        &journals.to_string_lossy(),
        "--",
    ]);
    line.extend(worker(entry, idle)?);
    Ok(line)
}

/// macOS: команда от имени приложения "Бормотограф" - микрофон и звук выхода разрешат ему, а не
/// терминалу (#110); иначе как есть.
pub fn hosted(line: Vec<String>) -> Vec<String> {
    #[cfg(target_os = "macos")]
    if let Some(app) = crate::macos::app::outside() {
        let host = [
            app.to_string_lossy().into_owned(),
            "host".into(),
            "--".into(),
        ];
        return host.into_iter().chain(line).collect();
    }
    line
}

/// Программа с окружением фонового процесса.
pub fn prepared(line: &[String]) -> Result<Command, String> {
    let mut command = process::command(line)?;
    command.env("BORMO_NO_UPDATE_CHECK", "1");
    for name in OWN_CHOICE {
        command.env_remove(name);
    }
    for name in [entry::VARIABLE, "BORMO_SUPERVISOR", "BORMO_WORKER_ID"] {
        command.env_remove(name);
    }
    Ok(command)
}

/// Запустить сторожа общего процесса так, чтобы он не зависел от этой команды.
pub fn detached(entry: &Entry, idle: Option<f64>) -> Result<(), String> {
    let path = log_path();
    let _ = answer::marks::trim(&path, LOG_MAX, LOG_KEEP);
    let open = OpenOptions::new().append(true).create(true).open(&path);
    let log = open.map_err(|e| format!("{}: {e}", path.display()))?;
    let copy = log.try_clone().map_err(|e| e.to_string())?;
    let mut command = prepared(&outliving(hosted(supervisor(entry, idle)?)))?;
    command.stdin(Stdio::null()).stdout(log).stderr(copy);
    process::detach(&mut command);
    let started = command.spawn();
    let mut launcher = started.map_err(|e| format!("фоновый процесс не запустился: {e}"))?;
    let _ = launcher.wait(); // посредник: он уже вышел
    Ok(())
}

/// Сторож - не потомок команды: посредник запускает его в фоне и сразу выходит. Иначе убийство
/// дерева процессов команды (так останавливает фоновые задачи Claude Code) уносило сторожа и
/// обрывало звучащий ответ (#225, #271).
fn outliving(line: Vec<String>) -> Vec<String> {
    let mut mediator = own::line(&["launch", "--"]);
    mediator.extend(line);
    mediator
}

/// Команда `launch -- КОМАНДА...`: запустить её отдельно от терминала и не ждать; вывод - туда же,
/// куда у этого процесса.
pub fn launch(args: &[String]) -> Result<(), String> {
    let line = match args.split_first() {
        Some((first, line)) if first == "--" && !line.is_empty() => line,
        _ => return Err("launch: нужно -- КОМАНДА...".into()),
    };
    let mut command = process::command(line)?;
    process::detach(&mut command);
    let started = command.stdin(Stdio::null()).spawn();
    started.map(drop).map_err(|e| format!("{}: {e}", line[0]))
}

/// Каталог bormo: он нужен раньше, чем его создаст фоновый процесс.
pub fn ensure_home() -> Result<PathBuf, String> {
    let home = models::home();
    std::fs::create_dir_all(&home).map_err(|e| format!("{}: {e}", home.display()))?;
    Ok(home)
}
