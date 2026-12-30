//! Opus: libopus, 48 кГц моно.
//!
//! `say -o .ogg/.opus` - 32 кбит/с, как голосовые Telegram, страницы Ogg и заголовки - по RFC 7845;
//! запись звонка - 48 кбит/с, пакеты кладутся в Matroska.

use std::ffi::{c_int, c_uchar};

use ogg::writing::{PacketWriteEndInfo, PacketWriter};
use opusic_sys::{
    OPUS_APPLICATION_AUDIO, OPUS_APPLICATION_VOIP, OPUS_GET_LOOKAHEAD_REQUEST, OPUS_OK,
    OPUS_SET_BITRATE_REQUEST, OPUS_SET_SIGNAL_REQUEST, OPUS_SIGNAL_VOICE, OpusEncoder,
};

use super::resample::Resampler;

/// Частота Opus: кодек работает в ней, granule - в её отсчётах.
pub const OPUS_RATE: u32 = 48000;
/// Кадр 20 мс.
pub const FRAME: usize = 960;
/// Столько декодеру прочитать до места, с которого начать (RFC 7845).
pub const SEEK_PRE_ROLL_NS: u64 = 80_000_000;
/// Больше пакет Opus не бывает (RFC 6716).
const MAX_PACKET: usize = 1275;
const STREAM_SERIAL: u32 = 0x626F_726D;
const VENDOR: &str = "bormotograf";

/// Для чего кодировать.
#[derive(Clone, Copy, PartialEq)]
pub enum Purpose {
    /// Голос агента в файл.
    Voice,
    /// Звонок: речь, но и всё остальное, что играет на выходе.
    Call,
}

impl Purpose {
    fn application(self) -> c_int {
        match self {
            Self::Voice => OPUS_APPLICATION_VOIP,
            Self::Call => OPUS_APPLICATION_AUDIO,
        }
    }

    fn bitrate(self) -> c_int {
        match self {
            Self::Voice => 32000,
            Self::Call => 48000,
        }
    }
}

/// Длительность отсчётов 48 кГц.
pub fn nanoseconds(samples: u64) -> u64 {
    samples * 1_000_000_000 / u64::from(OPUS_RATE)
}

/// Файл Ogg Opus со звуком `samples` (моно, частота `rate`).
pub fn encode(samples: &[f32], rate: u32) -> Result<Vec<u8>, String> {
    let pcm = to_opus_rate(samples, rate)?;
    let mut encoder = Encoder::new(Purpose::Voice)?;
    let pre_skip = encoder.lookahead()?;
    let mut writer = PacketWriter::new(std::io::Cursor::new(Vec::new()));
    let headers = [opus_head(pre_skip, rate), opus_tags()];
    for header in headers {
        writer
            .write_packet(header, STREAM_SERIAL, PacketWriteEndInfo::EndPage, 0)
            .map_err(|e| e.to_string())?;
    }
    // кодировщик задерживает звук на pre_skip: кадров - на звук и эту задержку
    let total = pcm.len() + usize::from(pre_skip);
    let frames = total.div_ceil(FRAME).max(1);
    for index in 0..frames {
        let start = (index * FRAME).min(pcm.len());
        let end = pcm.len().min(start + FRAME);
        let mut frame = [0.0f32; FRAME];
        frame[..end - start].copy_from_slice(&pcm[start..end]);
        let packet = encoder.encode(&frame)?;
        let last = index + 1 == frames;
        // granule - отсчёты 48 кГц с начала, включая pre-skip; у последнего
        // пакета - конец звука, лишнее в последнем кадре отрезается
        let granule = if last { total } else { (index + 1) * FRAME } as u64;
        let end_info = if last {
            PacketWriteEndInfo::EndStream
        } else {
            PacketWriteEndInfo::NormalPacket
        };
        writer
            .write_packet(packet, STREAM_SERIAL, end_info, granule)
            .map_err(|e| e.to_string())?;
    }
    Ok(writer.into_inner().into_inner())
}

fn to_opus_rate(samples: &[f32], rate: u32) -> Result<Vec<f32>, String> {
    let mut resampler = Resampler::new(rate, OPUS_RATE)?;
    let mut pcm = Vec::with_capacity(samples.len() * OPUS_RATE as usize / rate as usize + FRAME);
    let mut sink = |chunk: &[f32]| {
        pcm.extend_from_slice(chunk);
        Ok(())
    };
    resampler
        .push(samples, &mut sink)
        .and_then(|()| resampler.finish(&mut sink))
        .map_err(|e| e.to_string())?;
    Ok(pcm)
}

/// OpusHead (RFC 7845, 5.1): моно, без таблицы каналов.
pub fn opus_head(pre_skip: u16, input_rate: u32) -> Vec<u8> {
    let mut head = b"OpusHead".to_vec();
    head.push(1);
    head.push(1);
    head.extend(pre_skip.to_le_bytes());
    head.extend(input_rate.to_le_bytes());
    head.extend(0i16.to_le_bytes());
    head.push(0);
    head
}

/// OpusTags (RFC 7845, 5.2): имя кодировщика, без тегов.
fn opus_tags() -> Vec<u8> {
    let mut tags = b"OpusTags".to_vec();
    tags.extend(u32::try_from(VENDOR.len()).unwrap_or(0).to_le_bytes());
    tags.extend(VENDOR.as_bytes());
    tags.extend(0u32.to_le_bytes());
    tags
}

/// Кодировщик libopus; освобождается при выходе из области видимости.
pub struct Encoder(*mut OpusEncoder);

// SAFETY: состояние кодировщика принадлежит только этому значению и к потоку не привязано.
unsafe impl Send for Encoder {}

impl Encoder {
    pub fn new(purpose: Purpose) -> Result<Self, String> {
        let mut error: c_int = 0;
        // SAFETY: аргументы - допустимые частота, число каналов и режим; error - на стеке.
        let encoder = unsafe {
            opusic_sys::opus_encoder_create(
                OPUS_RATE as i32,
                1,
                purpose.application(),
                &raw mut error,
            )
        };
        if encoder.is_null() || error != OPUS_OK {
            return Err(format!("libopus: ошибка {error}"));
        }
        let encoder = Self(encoder);
        encoder.set(OPUS_SET_BITRATE_REQUEST, purpose.bitrate())?;
        if purpose == Purpose::Voice {
            encoder.set(OPUS_SET_SIGNAL_REQUEST, OPUS_SIGNAL_VOICE)?;
        }
        Ok(encoder)
    }

    fn set(&self, request: c_int, value: c_int) -> Result<(), String> {
        // SAFETY: self.0 создан opus_encoder_create; запросы SET принимают одно opus_int32.
        let result = unsafe { opusic_sys::opus_encoder_ctl(self.0, request, value) };
        if result == OPUS_OK {
            Ok(())
        } else {
            Err(format!("libopus: запрос {request}: ошибка {result}"))
        }
    }

    /// Задержка кодировщика в отсчётах 48 кГц - pre-skip в OpusHead.
    pub fn lookahead(&self) -> Result<u16, String> {
        let mut value: c_int = 0;
        // SAFETY: self.0 создан opus_encoder_create; GET_LOOKAHEAD пишет opus_int32 по указателю.
        let result = unsafe {
            opusic_sys::opus_encoder_ctl(self.0, OPUS_GET_LOOKAHEAD_REQUEST, &raw mut value)
        };
        if result != OPUS_OK {
            return Err(format!("libopus: задержка: ошибка {result}"));
        }
        u16::try_from(value).map_err(|_| format!("libopus: задержка {value}"))
    }

    pub fn encode(&mut self, frame: &[f32; FRAME]) -> Result<Vec<u8>, String> {
        let mut packet = vec![0u8; MAX_PACKET];
        // SAFETY: self.0 создан opus_encoder_create; frame - FRAME отсчётов моно,
        // packet - MAX_PACKET байт, их длины переданы.
        let length = unsafe {
            opusic_sys::opus_encode_float(
                self.0,
                frame.as_ptr(),
                FRAME as c_int,
                packet.as_mut_ptr().cast::<c_uchar>(),
                MAX_PACKET as i32,
            )
        };
        let length = usize::try_from(length).map_err(|_| format!("libopus: ошибка {length}"))?;
        packet.truncate(length);
        Ok(packet)
    }
}

impl Drop for Encoder {
    fn drop(&mut self) {
        // SAFETY: self.0 создан opus_encoder_create и освобождается один раз.
        unsafe { opusic_sys::opus_encoder_destroy(self.0) }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn headers() {
        let head = opus_head(312, 22050);
        assert_eq!(&head[..8], b"OpusHead");
        assert_eq!(head.len(), 19);
        assert_eq!(u16::from_le_bytes([head[10], head[11]]), 312);
        assert_eq!(&opus_tags()[..8], b"OpusTags");
    }

    #[test]
    fn encodes_tone() {
        let tone: Vec<f32> = (0..22050).map(|i| (i as f32 * 0.05).sin() * 0.3).collect();
        let file = encode(&tone, 22050).unwrap();
        assert_eq!(&file[..4], b"OggS");
        // секунда речи на 32 кбит/с - около 4 КБ
        assert!((2000..8000).contains(&file.len()), "{}", file.len());
    }
}
