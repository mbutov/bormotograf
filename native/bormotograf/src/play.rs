//! `play`: ответ bormo на этой машине, когда bormo работает на другой (`--ssh`, #224).
//!
//! Звук приходит по ssh кусками целиком, обычно по паузам между предложениями.
//! Первый кусок начинает звучать, как только пришёл весь, следующие докачиваются,
//! пока играет текущий: зависание сети короче куска не рвёт звук, а если
//! следующий кусок не успел, пауза приходится на паузу речи.
//!
//! stdin - кадры:
//!
//! * `chunk N\n` и N байт звука: s16le, моно, частота --rate;
//! * `end\n` - кусков больше не будет: доиграть и выйти.
//!
//! stdin закрылся без `end` (bormo перебили, ssh оборвался) - замолчать сразу,
//! не доигрывая буфер. stdout - строки `start` (первый кусок начал звучать) и
//! `end` (всё доиграно).

use std::io::{BufRead, Write};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc;

/// Кусок звука пишется в устройство долями по столько: между ними проверяется обрыв.
pub const SLICE_S: f64 = 0.02;

/// Самый большой кусок: защита от испорченного заголовка, а не ограничение ответа.
const MAX_CHUNK_BYTES: usize = 64 << 20;

/// Куда играть: устройство системы или подмена в тестах.
pub trait Sink {
    /// Дописать звук; блокирует, пока устройству некуда его принять (темп воспроизведения).
    fn write(&mut self, pcm: &[u8]) -> Result<(), String>;
    /// Дождаться, пока записанное доиграет.
    fn drain(&mut self) -> Result<(), String>;
    /// Выбросить ещё не сыгранное: звук смолкает сразу.
    fn flush(&mut self);
}

/// Что пришло по stdin.
#[derive(Debug, PartialEq)]
pub enum Frame {
    Chunk(Vec<u8>),
    End,
}

/// Следующий кадр; None - stdin кончился (без `end` - это обрыв).
pub fn read_frame(input: &mut impl BufRead) -> Result<Option<Frame>, String> {
    let mut line = String::new();
    match input.read_line(&mut line) {
        Ok(0) => return Ok(None),
        Ok(_) => {}
        Err(e) => return Err(format!("чтение stdin: {e}")),
    }
    let line = line.trim_end();
    if line == "end" {
        return Ok(Some(Frame::End));
    }
    let size: usize = line
        .strip_prefix("chunk ")
        .and_then(|n| n.parse().ok())
        .filter(|&n| n <= MAX_CHUNK_BYTES && n % 2 == 0)
        .ok_or_else(|| format!("непонятный кадр {line:?}"))?;
    let mut pcm = vec![0u8; size];
    match input.read_exact(&mut pcm) {
        Ok(()) => Ok(Some(Frame::Chunk(pcm))),
        Err(e) if e.kind() == std::io::ErrorKind::UnexpectedEof => Ok(None),
        Err(e) => Err(format!("чтение stdin: {e}")),
    }
}

/// Как закончилось воспроизведение.
#[derive(Debug, PartialEq)]
pub enum Outcome {
    /// Всё доиграно.
    Played,
    /// stdin закрылся раньше `end`: звук оборван.
    Stopped,
}

/// Играть кадры из input в sink; строки `start` и `end` - в out.
pub fn play(
    input: impl BufRead + Send + 'static,
    out: &mut impl Write,
    sink: &mut dyn Sink,
    rate: u32,
) -> Result<Outcome, String> {
    let stopped = Arc::new(AtomicBool::new(false));
    let (chunks, received) = mpsc::channel();
    let reader_stopped = stopped.clone();
    std::thread::spawn(move || read_all(input, &chunks, &reader_stopped));
    let slice = (f64::from(rate) * SLICE_S) as usize * 2;
    let mut started = false;
    loop {
        let frame = match received.recv() {
            Ok(Ok(frame)) => frame,
            Ok(Err(message)) => {
                sink.flush();
                return Err(message);
            }
            Err(_) => {
                // поток чтения закончил без `end`: обрыв
                sink.flush();
                return Ok(Outcome::Stopped);
            }
        };
        let pcm = match frame {
            Frame::Chunk(pcm) => pcm,
            Frame::End => break,
        };
        for part in pcm.chunks(slice.max(2)) {
            if stopped.load(Ordering::SeqCst) {
                sink.flush();
                return Ok(Outcome::Stopped);
            }
            sink.write(part)?;
            if !started {
                started = true;
                say(out, "start");
            }
        }
    }
    if !started {
        say(out, "start");
    }
    sink.drain()?;
    say(out, "end");
    Ok(Outcome::Played)
}

/// Читать кадры до `end` или конца stdin; конец без `end` - флаг обрыва.
fn read_all(
    mut input: impl BufRead,
    chunks: &mpsc::Sender<Result<Frame, String>>,
    stopped: &AtomicBool,
) {
    loop {
        match read_frame(&mut input) {
            Ok(Some(Frame::End)) => {
                let _ = chunks.send(Ok(Frame::End));
                return;
            }
            Ok(Some(frame)) => {
                if chunks.send(Ok(frame)).is_err() {
                    return;
                }
            }
            Ok(None) => {
                stopped.store(true, Ordering::SeqCst);
                return;
            }
            Err(message) => {
                stopped.store(true, Ordering::SeqCst);
                let _ = chunks.send(Err(message));
                return;
            }
        }
    }
}

fn say(out: &mut impl Write, line: &str) {
    // bormo пропал - писать некуда, а звук всё равно оборвёт закрытый stdin
    let _ = writeln!(out, "{line}");
    let _ = out.flush();
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;
    use std::sync::Mutex;

    #[derive(Default)]
    struct Recorder {
        written: Arc<Mutex<Vec<u8>>>,
        drained: bool,
        flushed: bool,
    }

    impl Sink for Recorder {
        fn write(&mut self, pcm: &[u8]) -> Result<(), String> {
            self.written.lock().unwrap().extend_from_slice(pcm);
            Ok(())
        }
        fn drain(&mut self) -> Result<(), String> {
            self.drained = true;
            Ok(())
        }
        fn flush(&mut self) {
            self.flushed = true;
        }
    }

    fn frames(chunks: &[&[u8]], end: bool) -> Vec<u8> {
        let mut data = Vec::new();
        for chunk in chunks {
            data.extend_from_slice(format!("chunk {}\n", chunk.len()).as_bytes());
            data.extend_from_slice(chunk);
        }
        if end {
            data.extend_from_slice(b"end\n");
        }
        data
    }

    #[test]
    fn chunks_played_in_order_then_drained() {
        let input = Cursor::new(frames(&[&[1, 0, 2, 0], &[3, 0]], true));
        let mut out = Vec::new();
        let mut sink = Recorder::default();
        let outcome = play(input, &mut out, &mut sink, 16000).unwrap();
        assert_eq!(outcome, Outcome::Played);
        assert_eq!(*sink.written.lock().unwrap(), vec![1, 0, 2, 0, 3, 0]);
        assert!(sink.drained && !sink.flushed);
        assert_eq!(String::from_utf8(out).unwrap(), "start\nend\n");
    }

    #[test]
    fn closed_stdin_without_end_stops_at_once() {
        let input = Cursor::new(frames(&[&[1, 0]], false));
        let mut out = Vec::new();
        let mut sink = Recorder::default();
        assert_eq!(
            play(input, &mut out, &mut sink, 16000).unwrap(),
            Outcome::Stopped
        );
        assert!(sink.flushed && !sink.drained);
        assert!(!String::from_utf8(out).unwrap().contains("end"));
    }

    #[test]
    fn half_received_chunk_is_not_played() {
        let mut data = b"chunk 8\n".to_vec();
        data.extend_from_slice(&[1, 0, 2, 0]); // ssh оборвался посреди куска
        let mut sink = Recorder::default();
        let outcome = play(Cursor::new(data), &mut Vec::new(), &mut sink, 16000).unwrap();
        assert_eq!(outcome, Outcome::Stopped);
        assert!(sink.written.lock().unwrap().is_empty());
    }

    #[test]
    fn bad_frame_reported() {
        let mut sink = Recorder::default();
        assert!(
            play(
                Cursor::new(b"loud\n".to_vec()),
                &mut Vec::new(),
                &mut sink,
                16000
            )
            .is_err()
        );
        let mut odd = Cursor::new(b"chunk 3\nabc".to_vec());
        assert!(read_frame(&mut odd).is_err()); // s16: чётное число байт
    }
}
