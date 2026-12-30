//! Сжатый экран между `screen` и `record`: блоки в stdout помощника.
//!
//! * заголовок 16 байт, little-endian: вид u32 (CONFIG, FRAME, KEY_FRAME), размер данных u32, время
//!   f64 - секунды часов хоста;
//! * данные: у CONFIG - настройки H.264 (avcC), у кадров - блоки NAL с длиной перед каждым.
//!
//! CONFIG идёт перед первым кадром и ещё раз, если настройки кодировщика сменились.

use std::io::{Read, Write};

pub const CONFIG: u32 = 0;
pub const FRAME: u32 = 1;
pub const KEY_FRAME: u32 = 2;

pub struct Block {
    pub kind: u32,
    /// Секунды часов host_clock.
    pub time: f64,
    pub data: Vec<u8>,
}

impl Block {
    pub fn write(kind: u32, time: f64, data: &[u8], out: &mut impl Write) -> std::io::Result<()> {
        out.write_all(&kind.to_le_bytes())?;
        out.write_all(&(data.len() as u32).to_le_bytes())?;
        out.write_all(&time.to_le_bytes())?;
        out.write_all(data)
    }

    /// Следующий блок; None - их больше нет.
    pub fn read(input: &mut impl Read) -> Option<Self> {
        let (mut kind, mut size, mut time) = ([0; 4], [0; 4], [0; 8]);
        input.read_exact(&mut kind).ok()?;
        input.read_exact(&mut size).ok()?;
        input.read_exact(&mut time).ok()?;
        let mut data = vec![0; u32::from_le_bytes(size) as usize];
        input.read_exact(&mut data).ok()?;
        Some(Self {
            kind: u32::from_le_bytes(kind),
            time: f64::from_le_bytes(time),
            data,
        })
    }
}

/// Часы, по которым ScreenCaptureKit ставит отметки (mach_absolute_time), в секундах.
pub fn host_clock() -> f64 {
    let mut time = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    // SAFETY: time - живая переменная.
    unsafe { libc::clock_gettime(libc::CLOCK_UPTIME_RAW, &raw mut time) };
    time.tv_sec as f64 + time.tv_nsec as f64 / 1e9
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn written_and_read() {
        let mut bytes = Vec::new();
        Block::write(KEY_FRAME, 12.5, &[1, 2, 3], &mut bytes).unwrap();
        let mut input = &bytes[..];
        let block = Block::read(&mut input).unwrap();
        assert_eq!(
            (block.kind, block.time, &*block.data),
            (KEY_FRAME, 12.5, &[1, 2, 3][..])
        );
        assert!(Block::read(&mut input).is_none());
        assert!(Block::read(&mut &bytes[..18]).is_none());
    }
}
