//! Звук другой машины (`--ssh`, #224): `capture` запускает ssh с `listen` там и
//! принимает блоки с отметкой времени той машины (listen.rs).
//!
//! Часы двух машин сводятся по самой малой разнице "пришло минус отмечено" за
//! OFFSET_WINDOW_S: сеть звук только задерживает, поэтому минимум - это
//! расхождение часов без задержки сети, и зависания не сдвигают время фраз.

use std::collections::VecDeque;
use std::io::{BufRead, BufReader, Read};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use crate::journal::Journal;
use crate::stream::{Resampler, now, watch_stdin};

/// Расхождение часов - минимум за столько: дрейф часов успевает учесться.
const OFFSET_WINDOW_S: f64 = 120.0;
/// Звук блока не длиннее (байт): больше - это не блок `listen`.
const MAX_BLOCK: usize = 1 << 20;
/// После закрытия своего stdin ssh выходит сам за столько, иначе его снимают.
const QUIT_WAIT: Duration = Duration::from_secs(1);
const POLL: Duration = Duration::from_millis(50);
/// Строк stderr в причине отказа.
const ERROR_LINES: usize = 5;

/// Что и откуда принимать.
#[derive(Debug, PartialEq)]
pub struct Remote {
    /// Машина - для сообщений.
    pub host: String,
    /// Частота звука в блоках.
    pub source_rate: u32,
    /// ssh со всеми параметрами и командой `listen`.
    pub command: Vec<String>,
}

/// Время этой машины по отметке той.
#[derive(Default)]
struct Clock {
    /// (пришло, разница): разницы растут, первая - самая малая в окне.
    recent: VecDeque<(f64, f64)>,
}

impl Clock {
    fn local(&mut self, marked: f64, arrived: f64) -> f64 {
        let offset = arrived - marked;
        while self.recent.back().is_some_and(|last| last.1 >= offset) {
            self.recent.pop_back();
        }
        self.recent.push_back((arrived, offset));
        while self
            .recent
            .front()
            .is_some_and(|first| first.0 < arrived - OFFSET_WINDOW_S)
        {
            self.recent.pop_front();
        }
        marked + self.recent.front().map_or(offset, |first| first.1)
    }
}

/// Следующий блок: время конца по часам той машины и звук; None - поток кончился.
fn read_block(input: &mut impl Read) -> Option<(f64, Vec<f32>)> {
    let mut header = [0u8; 12];
    input.read_exact(&mut header).ok()?;
    let (time, size) = header.split_at(8);
    let end = f64::from_le_bytes(time.try_into().ok()?);
    let size = u32::from_le_bytes(size.try_into().ok()?) as usize;
    if size > MAX_BLOCK {
        return None;
    }
    let mut pcm = vec![0u8; size];
    input.read_exact(&mut pcm).ok()?;
    let sound = pcm
        .as_chunks::<2>()
        .0
        .iter()
        .map(|b| f32::from(i16::from_le_bytes(*b)) / 32768.0)
        .collect();
    Some((end, sound))
}

/// Блоки из input - в журнал с частотой rate, пока поток не кончился и не выставлен closed.
fn receive(
    input: &mut impl Read,
    source_rate: u32,
    rate: u32,
    journal: &mut Journal,
    closed: &AtomicBool,
) {
    let mut clock = Clock::default();
    let mut resampler = Resampler::new(f64::from(source_rate), f64::from(rate));
    let mut sound = Vec::new();
    while !closed.load(Ordering::SeqCst) {
        let Some((marked, block)) = read_block(input) else {
            return;
        };
        sound.clear();
        resampler.process(&block, &mut sound);
        if !journal.write_at(&sound, clock.local(marked, now())) {
            return;
        }
    }
}

/// Последние строки stderr ssh и помощника на той машине: причина отказа.
fn collect_errors(
    stderr: impl Read + Send + 'static,
    host: &str,
) -> (std::thread::JoinHandle<()>, Arc<Mutex<Vec<String>>>) {
    let lines: Arc<Mutex<Vec<String>>> = Arc::default();
    let (kept, host) = (lines.clone(), host.to_owned());
    let thread = std::thread::spawn(move || {
        for line in BufReader::new(stderr).split(b'\n').map_while(Result::ok) {
            let line = String::from_utf8_lossy(&line).trim().to_owned();
            if line.is_empty() {
                continue;
            }
            eprintln!("# ssh {host}: {line}");
            if let Ok(mut kept) = kept.lock() {
                kept.push(line);
                let extra = kept.len().saturating_sub(ERROR_LINES);
                kept.drain(..extra);
            }
        }
    });
    (thread, lines)
}

/// Дождаться выхода ssh, у которого закрыт stdin; не вышел - снять. Код выхода, если вышел сам.
fn finish(child: &mut Child) -> Option<i32> {
    drop(child.stdin.take());
    let deadline = Instant::now() + QUIT_WAIT;
    while Instant::now() < deadline {
        if let Ok(Some(status)) = child.try_wait() {
            return status.code();
        }
        std::thread::sleep(POLL);
    }
    let _ = child.kill();
    let _ = child.wait();
    None
}

/// Принимать звук, пока открыт stdin; связь оборвалась - ошибка с причиной.
pub fn run(remote: &Remote, rate: u32, journal: &mut Journal) -> Result<(), String> {
    let closed = watch_stdin();
    let (program, args) = remote.command.split_first().ok_or("нет команды ssh")?;
    let mut child = Command::new(program)
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("{program}: {e}"))?;
    let mut input = BufReader::new(child.stdout.take().ok_or("нет stdout у ssh")?);
    let (errors_done, errors) =
        collect_errors(child.stderr.take().ok_or("нет stderr у ssh")?, &remote.host);
    let child = Arc::new(Mutex::new(child));
    // сеть зависла - чтение ждёт блока; хозяин ушёл - снять ssh, и чтение кончится
    let watcher = {
        let (closed, child) = (closed.clone(), child.clone());
        std::thread::spawn(move || {
            while !closed.load(Ordering::SeqCst) {
                std::thread::sleep(POLL);
            }
            child.lock().ok().and_then(|mut child| finish(&mut child))
        })
    };
    receive(&mut input, remote.source_rate, rate, journal, &closed);
    if closed.load(Ordering::SeqCst) {
        let _ = watcher.join();
        return Ok(());
    }
    if let Some(failure) = journal.failure() {
        return Err(failure.to_owned());
    }
    let code = child.lock().ok().and_then(|mut child| finish(&mut child));
    let _ = errors_done.join(); // stderr закрыт вместе с ssh: последние строки - причина
    let lines = errors.lock().map(|lines| lines.join("; "));
    Err(match lines {
        Ok(lines) if !lines.is_empty() => lines,
        _ => code.map_or("ssh снят".into(), |code| format!("код выхода {code}")),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn block(end: f64, sound: &[i16]) -> Vec<u8> {
        let mut bytes = end.to_le_bytes().to_vec();
        bytes.extend((sound.len() as u32 * 2).to_le_bytes());
        bytes.extend(sound.iter().flat_map(|s| s.to_le_bytes()));
        bytes
    }

    #[test]
    fn delay_does_not_move_time() {
        let mut clock = Clock::default();
        // часы той машины отстают на 100 с, сеть задерживает на 10 мс
        assert!((clock.local(1.0, 101.01) - 101.01).abs() < 1e-9);
        // сеть зависла на 2 с: время - по прежнему расхождению
        assert!((clock.local(1.02, 103.03) - 101.03).abs() < 1e-9);
        // задержка меньше прежней - точнее
        assert!((clock.local(3.0, 103.005) - 103.005).abs() < 1e-9);
        // прежний минимум старше окна: часы успели разойтись
        assert!((clock.local(200.0, 300.5) - 300.5).abs() < 1e-9);
    }

    #[test]
    fn blocks_go_to_journal_in_its_rate() {
        let dir = std::env::temp_dir().join(format!("bormotograf-remote-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let mut journal = Journal::create(&dir, "x", 48000).unwrap();
        let mut input = block(5.0, &[1000; 320]);
        input.extend(block(5.02, &[1000; 320]));
        input.extend(&block(5.04, &[1000; 320])[..100]); // оборвалось посреди блока
        let closed = AtomicBool::new(false);
        receive(&mut &input[..], 16000, 48000, &mut journal, &closed);
        let sound = std::fs::read(dir.join("000000.pcm")).unwrap();
        let count = sound.len() / 2;
        assert!((1917..=1920).contains(&count), "{count}");
        assert!(
            sound.as_chunks::<2>().0[5..]
                .iter()
                .all(|b| { (999..=1000).contains(&i16::from_le_bytes(*b)) })
        );
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn garbage_is_not_a_block() {
        let mut bytes = 5.0f64.to_le_bytes().to_vec();
        bytes.extend(u32::MAX.to_le_bytes());
        assert!(read_block(&mut &bytes[..]).is_none());
    }
}
