//! Один ответ: куски - в stdin помощника `play`, здесь или по ssh, отметки "начал" и "доиграл" -
//! из его stdout. Замолчать - закрыть ему stdin: он выбрасывает и то, что уже в буфере устройства.

use std::io::{BufRead, BufReader, Write};
use std::process::{Child, ChildStdin, Stdio};
use std::sync::atomic::{AtomicBool, Ordering::SeqCst};
use std::sync::{Arc, mpsc};
use std::time::{Duration, Instant};

use crate::process;

/// Как часто проверять, не пора ли замолчать.
const TICK: Duration = Duration::from_millis(20);
/// После закрытия stdin помощник выходит сам за столько, иначе - снять.
const QUIT_WAIT: Duration = Duration::from_secs(2);
/// Доля куска, после которой проверяется, не пора ли замолчать, в отсчётах.
const SLICE: usize = 8192;

/// Чем и где играть.
pub struct Player {
    pub command: Vec<String>,
    /// Где играет - для сообщения об ошибке.
    pub place: String,
    /// Звук не начался за столько - сообщить (Event::Waiting).
    pub patience: Duration,
}

/// Что происходит с ответом.
#[derive(Debug, PartialEq)]
pub enum Event {
    Started,
    /// Звук не начался за patience.
    Waiting,
}

/// Сыграть куски; true - доиграл, false - велено замолчать (stop).
pub fn play(
    player: Player,
    pieces: Vec<Vec<i16>>,
    stop: &AtomicBool,
    mut report: impl FnMut(Event),
) -> Result<bool, String> {
    let mut child = process::command(&player.command)?
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("{}: {e}", player.command[0]))?;
    let closed = Arc::new(AtomicBool::new(false));
    if let Some(stdin) = child.stdin.take() {
        let closed = closed.clone();
        std::thread::spawn(move || send(stdin, &pieces, &closed));
    }
    let errors = process::gather(child.stderr.take());
    let marks = marks(&mut child);
    let (began, mut waiting) = (Instant::now(), true);
    let played = loop {
        if stop.load(SeqCst) {
            break Some(false);
        }
        match marks.recv_timeout(TICK) {
            Ok(mark) if mark == "start" => {
                waiting = false;
                report(Event::Started);
            }
            Ok(mark) if mark == "end" => break Some(true),
            Ok(_) => {}
            Err(mpsc::RecvTimeoutError::Disconnected) => break None, // помощник или ssh вышел
            Err(mpsc::RecvTimeoutError::Timeout) => {
                if waiting && began.elapsed() > player.patience {
                    waiting = false;
                    report(Event::Waiting);
                }
            }
        }
    };
    closed.store(true, SeqCst);
    let code = finish(&mut child);
    played.ok_or_else(|| {
        let errors = errors.recv_timeout(process::PIPE_WAIT).unwrap_or_default();
        let reason = process::last_line(&errors);
        let reason = reason.trim_start_matches("помощник: ");
        format!(
            "воспроизведение {} не удалось (код {code}) {reason}",
            player.place
        )
    })
}

/// Куски, затем `end`; stdin - открытым, пока не closed: закрыть раньше - значит оборвать.
fn send(mut stdin: ChildStdin, pieces: &[Vec<i16>], closed: &AtomicBool) {
    let mut write = |data: &[u8]| !closed.load(SeqCst) && stdin.write_all(data).is_ok();
    let sent = pieces.iter().all(|piece| {
        write(format!("chunk {}\n", piece.len() * 2).as_bytes())
            && piece.chunks(SLICE).all(|part| {
                let bytes: Vec<u8> = part.iter().flat_map(|x| x.to_le_bytes()).collect();
                write(&bytes)
            })
    }) && write(b"end\n");
    while sent && !closed.load(SeqCst) {
        std::thread::sleep(TICK);
    }
}

fn marks(child: &mut Child) -> mpsc::Receiver<String> {
    let (sender, received) = mpsc::channel();
    if let Some(stdout) = child.stdout.take() {
        std::thread::spawn(move || {
            for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                if sender.send(line.trim().to_owned()).is_err() {
                    return;
                }
            }
        });
    }
    received
}

/// Дождаться выхода, не вышел - снять; код выхода.
fn finish(child: &mut Child) -> i32 {
    if let Ok(Some(status)) = process::wait(child, QUIT_WAIT) {
        return process::code(status);
    }
    let _ = child.kill();
    child.wait().map_or(-1, process::code)
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    /// Ответ из одного куска вместо помощника играет сценарий sh; что вышло и что сообщалось.
    fn played(script: &str, stop_after: Option<Duration>) -> (Result<bool, String>, Vec<Event>) {
        let player = Player {
            command: ["sh", "-c", script].map(str::to_owned).to_vec(),
            place: "выход X".into(),
            patience: Duration::from_millis(300),
        };
        let stop = Arc::new(AtomicBool::new(false));
        if let Some(after) = stop_after {
            let stop = stop.clone();
            std::thread::spawn(move || {
                std::thread::sleep(after);
                stop.store(true, SeqCst);
            });
        }
        let mut events = Vec::new();
        let result = play(player, vec![vec![0; 160]], &stop, |event| {
            events.push(event)
        });
        (result, events)
    }

    #[test]
    fn waiting_said_once_and_then_played() {
        let (result, events) = played("sleep 0.7; echo start; echo end; cat >/dev/null", None);
        assert_eq!(result, Ok(true));
        assert_eq!(events, [Event::Waiting, Event::Started]);
    }

    #[test]
    fn started_sound_is_not_waiting() {
        let (result, events) = played("echo start; sleep 0.7; echo end; cat >/dev/null", None);
        assert_eq!((result, events), (Ok(true), vec![Event::Started]));
    }

    #[test]
    fn stopped_player_sees_closed_input() {
        let file = std::env::temp_dir().join(format!("bormotograf-session-{}", std::process::id()));
        // ждёт конца stdin: закрыт - смолкает и выходит сам, снимать его не нужно
        let script = format!(
            "echo start; cat >/dev/null; echo closed > '{}'",
            file.display()
        );
        let began = Instant::now();
        let (result, events) = played(&script, Some(Duration::from_millis(200)));
        assert_eq!((result, events), (Ok(false), vec![Event::Started]));
        assert!(began.elapsed() < QUIT_WAIT);
        assert_eq!(std::fs::read_to_string(&file).unwrap(), "closed\n");
        std::fs::remove_file(file).unwrap();
    }

    #[test]
    fn hung_player_is_killed() {
        let began = Instant::now();
        let (result, _) = played("exec sleep 30", Some(Duration::from_millis(100)));
        assert_eq!(result, Ok(false));
        assert!(began.elapsed() < QUIT_WAIT * 2);
    }

    #[test]
    fn failure_names_place_and_reason() {
        let (result, _) = played("echo 'помощник: нет устройства' >&2; exit 3", None);
        assert_eq!(
            result.unwrap_err(),
            "воспроизведение выход X не удалось (код 3) нет устройства"
        );
    }
}
