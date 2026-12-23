//! `listen`: микрофон или выход этой машины для bormo на другой (`--ssh`, #224).
//!
//! Звук уходит в stdout блоками с отметкой времени этой машины: bormo ставит
//! время фраз по ней, а не по приходу звука, и зависания сети его не сдвигают.
//!
//! Блок: время конца блока (f64 little-endian, секунды Unix, уже за вычетом
//! задержки устройства), число байт звука (u32 little-endian), звук - s16le,
//! моно, частота --rate. Закрылся stdin (bormo пропал, ssh оборвался) - выход.

use std::io::Write;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

/// Блок звука, с.
pub const BLOCK_S: f64 = 0.02;

/// Откуда звук: устройство системы или подмена в тестах.
pub trait Source {
    /// Заполнить buf звуком; блокирует, пока не наберётся.
    fn read(&mut self, buf: &mut [u8]) -> Result<(), String>;
    /// Насколько только что прочитанный звук старше "сейчас", с.
    fn latency_s(&mut self) -> f64;
}

/// Время Unix, с.
fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0.0, |d| d.as_secs_f64())
}

/// Блоки из source - в out, пока не выставлен closed или out не закрылся.
pub fn listen(
    source: &mut dyn Source,
    out: &mut impl Write,
    rate: u32,
    closed: &AtomicBool,
) -> Result<(), String> {
    let mut buf = vec![0u8; (f64::from(rate) * BLOCK_S) as usize * 2];
    while !closed.load(Ordering::SeqCst) {
        source.read(&mut buf)?;
        let end = now() - source.latency_s();
        let mut header = [0u8; 12];
        header[..8].copy_from_slice(&end.to_le_bytes());
        header[8..].copy_from_slice(&(buf.len() as u32).to_le_bytes());
        if out
            .write_all(&header)
            .and_then(|()| out.write_all(&buf))
            .and_then(|()| out.flush())
            .is_err()
        {
            return Ok(()); // bormo закрыл канал: слушать некому
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Ramp {
        next: u8,
        reads: usize,
    }

    impl Source for Ramp {
        fn read(&mut self, buf: &mut [u8]) -> Result<(), String> {
            buf.fill(self.next);
            self.next = self.next.wrapping_add(1);
            self.reads += 1;
            Ok(())
        }
        fn latency_s(&mut self) -> f64 {
            0.5
        }
    }

    /// Писатель, который после limit байт закрывается, как ssh.
    struct Pipe {
        data: Vec<u8>,
        limit: usize,
    }

    impl Write for Pipe {
        fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
            if self.data.len() + buf.len() > self.limit {
                return Err(std::io::ErrorKind::BrokenPipe.into());
            }
            self.data.extend_from_slice(buf);
            Ok(buf.len())
        }
        fn flush(&mut self) -> std::io::Result<()> {
            Ok(())
        }
    }

    #[test]
    fn blocks_carry_time_minus_latency() {
        let mut source = Ramp { next: 1, reads: 0 };
        let block = 16000 * 2 / 50; // 20 мс
        let mut out = Pipe {
            data: Vec::new(),
            limit: 2 * (12 + block),
        };
        let before = now();
        listen(&mut source, &mut out, 16000, &AtomicBool::new(false)).unwrap();
        let after = now();
        assert_eq!(out.data.len(), 2 * (12 + block)); // третий блок упёрся в закрытый канал
        let time = f64::from_le_bytes(out.data[..8].try_into().unwrap());
        assert!(time >= before - 0.5 && time <= after - 0.5);
        let size = u32::from_le_bytes(out.data[8..12].try_into().unwrap()) as usize;
        assert_eq!(size, block);
        assert!(out.data[12..12 + block].iter().all(|&b| b == 1));
        assert!(out.data[24 + block..].iter().all(|&b| b == 2));
    }

    #[test]
    fn stops_when_stdin_closed() {
        let mut source = Ramp { next: 0, reads: 0 };
        let mut out = Vec::new();
        listen(&mut source, &mut out, 16000, &AtomicBool::new(true)).unwrap();
        assert_eq!(source.reads, 0);
    }
}
