//! Общий фоновый процесс: найти, запустить, сменить прежнюю версию, остановить.
//!
//! Первая команда запускает его, следующие обращаются к нему же. Адрес и ключ - в `server.json`
//! каталога bormo.

use std::fmt;
use std::path::PathBuf;
use std::time::{Duration, Instant, SystemTime};

use super::call::Info;
use super::launch;
use super::relay::Relay;
use crate::entry::Entry;
use crate::{models, process, terminal};

/// Первый запуск с медленного диска бывает долгим.
const START: Duration = Duration::from_secs(120);
/// Столько ждать, пока процесс доиграет принятое, потом - остановить.
const FINISH: Duration = Duration::from_secs(15);
const PING: Duration = Duration::from_secs(3);
const STOP: Duration = Duration::from_secs(60);
const STEP: Duration = Duration::from_millis(100);
/// Windows: файлы процесса освобождаются после его выхода.
const RELEASE: Duration = Duration::from_millis(500);

/// Почему общего процесса нет.
#[derive(Debug, PartialEq)]
pub enum Absence {
    /// Процесс версии version занят слушателями: live на звонке или chat не обрывать.
    Busy {
        version: String,
        clients: u64,
    },
    NotStarted(String),
}

impl fmt::Display for Absence {
    fn fmt(&self, out: &mut fmt::Formatter) -> fmt::Result {
        match self {
            Self::Busy { version, clients } => write!(
                out,
                "фоновый процесс другой версии bormo ({version}) слушает для {clients} клиентов, \
                 работаю без него"
            ),
            Self::NotStarted(reason) if reason.is_empty() => write!(
                out,
                "фоновый процесс не запустился, см. {}",
                launch::log_path().display()
            ),
            Self::NotStarted(reason) => write!(out, "фоновый процесс не запустился: {reason}"),
        }
    }
}

fn info_path() -> PathBuf {
    models::home().join("server.json")
}

fn info() -> Option<Info> {
    Info::read(&info_path())
}

fn supervisor() -> Option<Info> {
    Info::read(&models::home().join("supervisor.json"))
}

/// Живой процесс этой версии.
pub fn current(version: &str) -> Option<Info> {
    info().filter(|info| info.version == version && info.is_alive())
}

/// Сторож жив: тогда рабочий процесс он запустит или перезапустит сам.
fn is_supervised() -> bool {
    supervisor().is_some_and(|info| info.tell("ping", PING).is_some())
}

fn stop_by_supervisor() -> bool {
    supervisor().is_some_and(|info| info.tell("stop", PING).is_some())
}

/// Живой процесс этой версии; нет его - запустить.
pub fn connect(entry: &Entry, idle: Option<f64>) -> Result<Info, Absence> {
    let version = entry.runtime();
    if let Some(info) = info().filter(Info::is_alive) {
        if info.version == version {
            return Ok(info);
        }
        retire(&info)?;
    }
    start(entry, idle, &version)
}

/// Процесс другой версии уступает место, если его никто не слушает.
fn retire(info: &Info) -> Result<(), Absence> {
    let answer = info.tell("ping", PING).unwrap_or_default();
    // старый процесс, ещё без счёта подписок, говорит, сколько запросов в работе
    let listening = answer["listening"].as_u64();
    let clients = listening.or(answer["queued"].as_u64()).unwrap_or(0);
    if clients > 0 {
        let version = info.version.split(' ').next().unwrap_or("?").to_owned();
        return Err(Absence::Busy { version, clients });
    }
    let _ = info.tell("stop", STOP); // сторож выйдет вслед за ним
    Ok(())
}

/// Запустить сторожа (если его нет) и ждать рабочий процесс этой версии.
fn start(entry: &Entry, idle: Option<f64>, version: &str) -> Result<Info, Absence> {
    let mut lock = SpawnLock::new();
    let mut relay = Relay::new(launch::log_path());
    let (mut is_spawned, mut was_supervised) = (false, false);
    let started = Instant::now();
    while started.elapsed() < START {
        if let Some(info) = current(version) {
            return Ok(info);
        }
        relay.poll();
        let is_supervised = is_supervised();
        if !is_spawned && !is_supervised && lock.take() {
            launch::detached(entry, idle).map_err(Absence::NotStarted)?;
            is_spawned = true;
            relay = Relay::new(launch::log_path()); // запуск обрезает журнал
        } else if is_spawned {
            // сторож был и пропал: рабочий процесс падает снова и снова, ждать нечего
            if was_supervised && !is_supervised {
                break;
            }
            was_supervised |= is_supervised;
        }
        std::thread::sleep(STEP);
    }
    Err(Absence::NotStarted(String::new()))
}

/// Отметка server.lock: из одновременных команд фоновый процесс запускает одна.
struct SpawnLock {
    path: PathBuf,
    is_taken: bool,
}

impl SpawnLock {
    fn new() -> Self {
        Self {
            path: models::home().join("server.lock"),
            is_taken: false,
        }
    }

    /// Взять отметку; false - запускает другая команда.
    fn take(&mut self) -> bool {
        let new = std::fs::File::create_new(&self.path);
        self.is_taken = match new {
            Ok(_) => true,
            // зависшую отметку не ждать дольше срока
            Err(_) => self.is_stale() && std::fs::write(&self.path, "").is_ok(),
        };
        self.is_taken
    }

    fn is_stale(&self) -> bool {
        let changed = std::fs::metadata(&self.path).and_then(|data| data.modified());
        let age = changed.map(|at| SystemTime::now().duration_since(at).unwrap_or_default());
        age.is_ok_and(|age| age > START)
    }
}

impl Drop for SpawnLock {
    fn drop(&mut self) {
        if self.is_taken {
            let _ = std::fs::remove_file(&self.path);
        }
    }
}

/// Остановить процесс и дождаться его выхода; true - его больше нет. is_quiet - не говорить, что
/// останавливать нечего.
pub fn stop(is_quiet: bool) -> bool {
    let Some(info) = info().filter(Info::is_alive) else {
        // рабочий не отвечает (загружается, завис, доигрывает), а сторож жив и поднял бы его снова
        if stop_by_supervisor() {
            wait(FINISH, || !is_supervised());
            std::thread::sleep(RELEASE);
            terminal::note("фоновый процесс остановлен");
        } else if !is_quiet {
            terminal::note("фоновый процесс не запущен");
        }
        return true;
    };
    let pid = info.pid;
    let _ = info.tell("stop", STOP);
    // приём запросов он закрывает сразу, а доигрывает и дораспознаёт принятое: ждать выхода самого
    // процесса, а не "не отвечает" - иначе update в Windows шёл бы по занятым файлам (#135)
    let is_gone = || !process::alive(pid);
    if !wait(FINISH, is_gone) {
        terminal::note(&format!(
            "фоновый процесс {pid} ещё доигрывает принятое, останавливаю"
        ));
        if !stop_by_supervisor() {
            process::terminate(pid);
        }
        wait(FINISH, is_gone);
    }
    wait(FINISH, || !is_supervised()); // сторож закрывает захваты и выходит следом
    std::thread::sleep(RELEASE);
    if !is_gone() || is_supervised() {
        terminal::note(&format!("фоновый процесс {pid} не вышел"));
        return false;
    }
    terminal::note(&format!("фоновый процесс {pid} остановлен"));
    true
}

fn wait(limit: Duration, is_done: impl Fn() -> bool) -> bool {
    let started = Instant::now();
    while !is_done() {
        if started.elapsed() >= limit {
            return false;
        }
        std::thread::sleep(STEP);
    }
    true
}

/// Состояние процесса строкой; None - не запущен.
pub fn status() -> Option<String> {
    let info = info()?;
    let answer = info.tell("ping", PING)?;
    let count = |name: &str| answer[name].as_u64().unwrap_or(0);
    Some(format!(
        "фоновый процесс {}, bormotograf {}, порт {}, запросов в работе {}, слушают {}, выход после {} \
         мин простоя",
        info.pid,
        info.version.split(' ').next().unwrap_or_default(),
        info.port,
        count("queued"),
        count("listening"),
        count("idle_min")
    ))
}
