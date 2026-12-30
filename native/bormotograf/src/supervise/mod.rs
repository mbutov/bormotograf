//! `supervise`: сторож фонового процесса bormo (#235).
//!
//! `bormotograf supervise --home КАТАЛОГ --journals КАТАЛОГ -- КОМАНДА...`,
//! команда - рабочий процесс: модели, звук, распознавание. Он может упасть или
//! зависнуть, а сторож нарочно маленький и делает три вещи:
//!
//! * запускает рабочий процесс, раз в PING_S проверяет, что тот отвечает, и
//!   перезапускает его при падении или зависании (не больше MAX_RESTARTS за
//!   RESTART_WINDOW, иначе сдаётся);
//! * держит процессы захвата звука (captures.rs): они переживают падение
//!   рабочего процесса, фразы не теряются;
//! * когда рабочий процесс вышел сам (простой, `bormo serve --stop`), закрывает
//!   захваты и выходит.
//!
//! Рабочий процесс обращается к нему по локальному сокету с ключом (control.rs),
//! адрес - в BORMO_SUPERVISOR. Закрыт stdin рабочего процесса - сторожа нет, и он
//! выходит. Свой адрес сторож пишет в `supervisor.json`: по нему его находит
//! `bormo serve --stop`, когда рабочий процесс не отвечает.
//!
//! `--ping-s` и `--start-s` - сроки проверок для тестов.

mod captures;
mod control;
mod journals;

use std::io::{BufRead, BufReader, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, ExitStatus, Stdio};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::SeqCst};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use serde_json::{Value, json};

use crate::disk::{self, Access};
use crate::microphone::marks::Restorer;
use crate::{USAGE, number, process};
use captures::Captures;

const PING_S: f64 = 2.0;
/// Столько неответов подряд - завис.
const PING_FAILS: u32 = 3;
/// Столько рабочему процессу даётся на загрузку до первого ответа.
const START_S: f64 = 120.0;
const MAX_RESTARTS: usize = 5;
const RESTART_WINDOW: Duration = Duration::from_secs(60);
const ANSWER: Duration = Duration::from_secs(5);
/// Как часто смотреть, не остался ли микрофон выключенным за упавшим процессом.
const MICS_STEP: Duration = Duration::from_secs(1);
/// Как часто смотреть, не вышел ли рабочий процесс.
const STEP: Duration = Duration::from_millis(100);

#[derive(Debug)]
struct Options {
    home: PathBuf,
    journals: PathBuf,
    ping: Duration,
    start: Duration,
    worker: Vec<String>,
}

/// Общее у цикла сторожа и команд по сокету.
struct Shared {
    key: String,
    captures: Captures,
    mics: Restorer,
    /// Рабочий процесс выходит сам или остановлен: не проверять и не перезапускать.
    leaving: AtomicBool,
    /// Снять рабочий процесс.
    halt: AtomicBool,
    restarts: AtomicUsize,
}

impl Shared {
    /// Включить микрофоны и вернуть громкость входа за упавшими процессами bormo.
    fn restore_microphones(&self) {
        let restored = self.mics.sweep(log);
        if restored > 0 {
            log(&format!(
                "после сбоя возвращено микрофонов (включены или с прежней громкостью): {restored}"
            ));
        }
    }
}

struct Worker {
    child: Child,
    /// Метка запуска, её рабочий процесс пишет в server.json. Не pid: в Windows python.exe
    /// окружения uv - запускатель, у настоящего pid другой.
    id: String,
    started: Instant,
}

/// Строка в журнал фонового процесса; журнал не пишется - работать дальше.
fn log(text: &str) {
    let _ = writeln!(std::io::stderr(), "# сторож: {text}");
}

/// Упавший поток не должен останавливать сторожа: данные под замком целы и после него.
fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

fn parse(args: &[String]) -> Result<Options, String> {
    let (mut home, mut journals) = (None, None);
    let (mut ping, mut start) = (PING_S, START_S);
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        match arg.as_str() {
            "--home" => home = rest.next().map(PathBuf::from),
            "--journals" => journals = rest.next().map(PathBuf::from),
            "--ping-s" => ping = number("--ping-s", rest.next())?,
            "--start-s" => start = number("--start-s", rest.next())?,
            "--" => break,
            other => return Err(format!("непонятный параметр {other:?}\n{USAGE}")),
        }
    }
    let worker: Vec<String> = rest.cloned().collect();
    let seconds = |name: &str, value: f64| {
        Duration::try_from_secs_f64(value).map_err(|_| format!("{name}: не срок {value}"))
    };
    match (home, journals) {
        (Some(home), Some(journals)) if !worker.is_empty() => Ok(Options {
            home,
            journals,
            ping: seconds("--ping-s", ping)?,
            start: seconds("--start-s", start)?,
            worker,
        }),
        _ => Err(format!(
            "supervise: нужны --home, --journals и команда после --\n{USAGE}"
        )),
    }
}

/// Случайная строка: ключ доступа, метка запуска.
fn random_hex(bytes: usize) -> Result<String, String> {
    let mut random = vec![0; bytes];
    getrandom::fill(&mut random).map_err(|e| format!("случайные числа: {e}"))?;
    Ok(random.iter().map(|b| format!("{b:02x}")).collect())
}

struct Supervisor {
    options: Options,
    port: u16,
    shared: Arc<Shared>,
}

impl Supervisor {
    fn start_worker(&self) -> Result<Worker, String> {
        let id = random_hex(8)?;
        let child = process::command(&self.options.worker)?
            .env(
                "BORMO_SUPERVISOR",
                format!("{}:{}", self.port, self.shared.key),
            )
            .env("BORMO_WORKER_ID", &id)
            .stdin(Stdio::piped())
            .spawn()
            .map_err(|e| format!("рабочий процесс не запустился: {e}"))?;
        let started = Instant::now();
        Ok(Worker { child, id, started })
    }

    /// Рабочий процесс отвечает на ping по адресу из своего server.json или ещё загружается.
    fn answers(&self, worker: &Worker) -> bool {
        let info = std::fs::read_to_string(self.options.home.join("server.json"))
            .ok()
            .and_then(|text| serde_json::from_str::<Value>(&text).ok())
            .filter(|info| info["worker"].as_str() == Some(&worker.id));
        match info.and_then(|info| ping(&info)) {
            Some(answered) => answered,
            None => worker.started.elapsed() < self.options.start,
        }
    }

    /// Ждать выхода рабочего процесса; зависший или остановленный - снять.
    fn watch(&self, worker: &mut Worker) -> std::io::Result<ExitStatus> {
        let mut fails = 0;
        let mut checked = Instant::now();
        loop {
            if let Some(status) = worker.child.try_wait()? {
                return Ok(status);
            }
            if self.shared.halt.load(SeqCst) {
                process::kill_tree(&mut worker.child);
                return worker.child.wait();
            }
            // выходящий сам на ping уже не ответит: снятый как зависший, он оборвал бы ответ на
            // полуслове, а перезапуск вернул бы только что остановленный процесс
            if checked.elapsed() >= self.options.ping && !self.shared.leaving.load(SeqCst) {
                fails = if self.answers(worker) { 0 } else { fails + 1 };
                checked = Instant::now();
                if fails >= PING_FAILS && !self.shared.leaving.load(SeqCst) {
                    log("рабочий процесс не отвечает, перезапускаю");
                    process::kill_tree(&mut worker.child);
                    return worker.child.wait();
                }
            }
            std::thread::sleep(STEP.min(self.options.ping));
        }
    }

    fn run(&self) -> Result<(), String> {
        let mut crashes: Vec<Instant> = Vec::new();
        loop {
            let mut worker = self.start_worker()?;
            let status = self.watch(&mut worker);
            drop(worker);
            let status = status.map_err(|e| format!("ожидание рабочего процесса: {e}"))?;
            if status.success() || self.shared.leaving.load(SeqCst) {
                return Ok(());
            }
            crashes.retain(|at| at.elapsed() < RESTART_WINDOW);
            crashes.push(Instant::now());
            self.shared.restarts.store(crashes.len(), SeqCst);
            let code = process::code(status);
            if crashes.len() > MAX_RESTARTS {
                return Err(format!(
                    "рабочий процесс падает снова и снова (код {code}), выхожу"
                ));
            }
            log(&format!("рабочий процесс упал (код {code}), перезапускаю"));
        }
    }
}

/// Ответ рабочего процесса на ping; None - связи нет.
fn ping(info: &Value) -> Option<bool> {
    let port = u16::try_from(info["port"].as_u64()?).ok()?;
    let address = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let mut connection = TcpStream::connect_timeout(&address, ANSWER).ok()?;
    connection.set_read_timeout(Some(ANSWER)).ok()?;
    let message = json!({"cmd": "ping", "key": info["key"]});
    connection
        .write_all(format!("{message}\n").as_bytes())
        .ok()?;
    let mut line = String::new();
    BufReader::new(connection).read_line(&mut line).ok()?;
    let answer: Value = serde_json::from_str(&line).ok()?;
    Some(answer["ok"] == true)
}

/// Удалить свой supervisor.json, а не нового сторожа, запущенного следом.
fn forget(own: &Path) {
    let text = std::fs::read_to_string(own).unwrap_or_default();
    let info: Value = serde_json::from_str(&text).unwrap_or_default();
    if info["pid"] == std::process::id() {
        let _ = std::fs::remove_file(own);
    }
}

pub fn run(args: &[String]) -> Result<(), String> {
    let options = parse(args)?;
    let mics = Restorer::new(&options.home);
    let stale = journals::remove_stale(&options.journals);
    if stale > 0 {
        log(&format!("удалено журналов звука прошлых запусков: {stale}"));
    }

    let listener =
        TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).map_err(|e| format!("порт сторожа: {e}"))?;
    let port = listener.local_addr().map_err(|e| e.to_string())?.port();
    let shared = Arc::new(Shared {
        key: random_hex(16)?,
        captures: Captures::default(),
        mics,
        leaving: AtomicBool::new(false),
        halt: AtomicBool::new(false),
        restarts: AtomicUsize::new(0),
    });
    let own = options.home.join("supervisor.json");
    let info = json!({"pid": std::process::id(), "port": port, "key": shared.key});
    disk::write_whole(&own, &info.to_string(), Access::Owner)
        .map_err(|e| format!("{}: {e}", own.display()))?;
    let served = Arc::clone(&shared);
    std::thread::spawn(move || control::serve(&listener, &served));
    let watched = Arc::clone(&shared);
    std::thread::spawn(move || {
        loop {
            watched.restore_microphones();
            std::thread::sleep(MICS_STEP);
        }
    });

    let supervisor = Supervisor {
        options,
        port,
        shared,
    };
    let result = supervisor.run();
    if let Err(problem) = &result {
        log(problem);
    }
    supervisor.shared.captures.close();
    supervisor.shared.restore_microphones();
    forget(&own);
    result.map_err(|_| String::new())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(line: &str) -> Vec<String> {
        line.split(' ').map(str::to_owned).collect()
    }

    #[test]
    fn options() {
        let options = parse(&args(
            "--home h --journals j --ping-s 0.5 -- python -m x --home y",
        ))
        .unwrap();
        assert_eq!(options.home, PathBuf::from("h"));
        assert_eq!(options.journals, PathBuf::from("j"));
        assert_eq!(options.ping, Duration::from_millis(500));
        assert_eq!(options.start, Duration::from_secs(120));
        assert_eq!(options.worker, args("python -m x --home y"));
        for line in [
            "--home h -- x",
            "--journals j -- x",
            "--home h --journals j",
            "--home h --journals j --",
            "--home h --journals j --ping-s -1 -- x",
            "--home h --journals j --loud -- x",
        ] {
            assert!(parse(&args(line)).is_err(), "{line}");
        }
    }

    #[test]
    fn random_differs() {
        let key = random_hex(16).unwrap();
        assert_eq!(key.len(), 32);
        assert_ne!(key, random_hex(16).unwrap());
    }

    #[test]
    fn only_own_file_forgotten() {
        let dir = disk::tests::temp_dir("forget");
        let own = dir.join("supervisor.json");
        std::fs::write(&own, r#"{"pid": 1}"#).unwrap();
        forget(&own);
        assert!(own.exists());
        std::fs::write(&own, format!(r#"{{"pid": {}}}"#, std::process::id())).unwrap();
        forget(&own);
        assert!(!own.exists());
        forget(&own);
        std::fs::remove_dir_all(dir).unwrap();
    }
}
