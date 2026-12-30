//! `bormo stop`: остановить всё, что запустил bormo (#116).
//!
//! По порядку: идущую запись - как `record --stop` (файл закрывается правильно), фоновый процесс со
//! сторожем - как `serve --stop`, потом оставшиеся процессы bormo этого пользователя и их потомков
//! (ffmpeg записи и т.п.): TERM, через GRACE - KILL. Микрофон, который они не успели включить
//! (say --mute-mic), и громкость входа возвращаются. Не трогает себя, своих предков (оболочку,
//! лаунчер) и `bormo mcp`: его запускает и держит клиент, без него у агента пропадут инструменты.

use std::collections::{HashMap, HashSet, VecDeque};
use std::time::{Duration, Instant};

use super::record::mark;
use crate::client::shared;
use crate::microphone::marks::Restorer;
use crate::processes::{self, Process};
use crate::terminal::note;
use crate::{models, process};

const GRACE: Duration = Duration::from_secs(5);
const STEP: Duration = Duration::from_millis(100);
/// Столько знаков командной строки показывать.
const SHOWN: usize = 200;

pub fn run() -> Result<(), String> {
    let mut spare = Vec::new();
    if mark::running().is_some() {
        mark::request_stop(mark::STOP_WAIT);
        // файл ещё дописывается: запись закончит сама, её и её процессы не трогать
        spare.extend(mark::running().map(|running| running.pid));
    }
    shared::stop(false);
    let found = processes::list()?;
    let doomed = targets(&found, std::process::id(), &spare);
    for process in &doomed {
        let line: String = process.line().chars().take(SHOWN).collect();
        note(&format!("останавливаю {}: {line}", process.pid));
        process::terminate(process.pid);
    }
    for pid in remaining(&doomed, GRACE) {
        let waited = GRACE.as_secs();
        note(&format!("не вышел за {waited} с, снимаю: {pid}"));
        process::kill(pid);
    }
    if doomed.is_empty() {
        note("других процессов bormo нет");
    }
    restore_microphones();
    Ok(())
}

/// Процессы bormo и их потомки, кроме me, его предков, bormo mcp и spare с потомками.
fn targets(all: &[Process], me: u32, spare: &[u32]) -> Vec<Process> {
    let by_pid: HashMap<u32, &Process> = all.iter().map(|p| (p.pid, p)).collect();
    let mut kept = descendants(all, spare, &HashSet::new());
    let mut next = Some(me);
    while let Some(pid) = next.filter(|pid| *pid != 0 && kept.insert(*pid)) {
        next = by_pid.get(&pid).map(|process| process.parent);
    }
    let own = all.iter().filter(|p| p.is_bormo() && !p.is_mcp());
    let own: Vec<u32> = own.map(|p| p.pid).collect();
    let doomed = descendants(all, &own, &kept);
    let doomed = all.iter().filter(|process| doomed.contains(&process.pid));
    doomed.cloned().collect()
}

/// Процессы first и все их потомки, не заходя в kept.
fn descendants(all: &[Process], first: &[u32], kept: &HashSet<u32>) -> HashSet<u32> {
    let mut found = HashSet::new();
    let mut queue: VecDeque<u32> = first.iter().copied().collect();
    while let Some(pid) = queue.pop_front() {
        if !kept.contains(&pid) && found.insert(pid) {
            let children = all.iter().filter(|process| process.parent == pid);
            queue.extend(children.map(|process| process.pid));
        }
    }
    found
}

/// Кто не вышел за limit.
fn remaining(processes: &[Process], limit: Duration) -> Vec<u32> {
    let deadline = Instant::now() + limit;
    let mut alive: Vec<u32> = processes.iter().map(|process| process.pid).collect();
    loop {
        alive.retain(|pid| process::alive(*pid));
        if alive.is_empty() || Instant::now() >= deadline {
            return alive;
        }
        std::thread::sleep(STEP);
    }
}

/// Включить микрофоны и вернуть громкость входа за остановленными процессами.
fn restore_microphones() {
    let restored = Restorer::new(&models::home()).sweep(note);
    if restored > 0 {
        note(&format!(
            "возвращено микрофонов (включены или с прежней громкостью): {restored}"
        ));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::processes::tests::process;

    #[test]
    fn bormo_and_children_except_self_and_mcp() {
        let all = [
            process(1, 0, "init", "init"),
            process(10, 1, "zsh", "zsh"),
            process(11, 10, "bormo.exe", "bormo.exe|stop"), // лаунчер команды stop
            process(12, 11, "bormotograf", "bormo|stop"),   // сама команда stop
            process(20, 1, "bormotograf", "bormo|record"),
            process(21, 20, "ffmpeg", "ffmpeg|-i|unix:///tmp/x|call.mkv"), // потомок - тоже
            process(30, 1, "bormo", "python3|/bin/bormo|mcp"),             // клиент держит
            process(
                31,
                30,
                "bormotograf",
                "/venv/bormotograf|supervise|--home|/h",
            ),
            process(40, 1, "bormo", "python3|/bin/bormo|chat"),
            process(41, 40, "bormotograf", "/venv/bormotograf|mic|--rate|16000"),
            process(50, 1, "firefox", "firefox"),
        ];
        let stopped = |spare: &[u32]| -> Vec<u32> {
            let found = targets(&all, 12, spare);
            found.iter().map(|process| process.pid).collect()
        };
        assert_eq!(stopped(&[]), [20, 21, 31, 40, 41]);
        // запись ещё дописывает файл: её и её процессы не трогать
        assert_eq!(stopped(&[20]), [31, 40, 41]);
    }
}
