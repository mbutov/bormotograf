//! Запись `say -o`: звук моно в файл, формат по расширению.

use std::io::Write;
use std::path::{Path, PathBuf};

use super::{m4a, mp3, opus};

/// Формат файла `say -o`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Format {
    /// RIFF WAVE, PCM 16 бит, частота звука.
    Wav,
    /// Opus в Ogg, 48 кГц: `.ogg` и `.opus`.
    OggOpus,
    /// MP3, частота звука.
    Mp3,
    /// AAC-LC в MP4, частота звука.
    M4a,
}

impl Format {
    /// Формат по расширению без учёта регистра; None - расширение не поддерживается.
    pub fn of(path: &Path) -> Option<Self> {
        let extension = path.extension()?.to_str()?.to_lowercase();
        Some(match extension.as_str() {
            "wav" => Self::Wav,
            "ogg" | "opus" => Self::OggOpus,
            "mp3" => Self::Mp3,
            "m4a" => Self::M4a,
            _ => return None,
        })
    }
}

/// Записать звук в файл: сначала во временный рядом, затем переименовать -
/// оборванная запись не оставляет полфайла вместо прежнего.
pub fn write(path: &Path, format: Format, samples: &[f32], rate: u32) -> Result<(), String> {
    let data = match format {
        Format::Wav => wav(samples, rate),
        Format::OggOpus => opus::encode(samples, rate)?,
        Format::Mp3 => mp3::encode(samples, rate)?,
        Format::M4a => m4a::encode(samples, rate)?,
    };
    let partial = partial_path(path);
    let written = std::fs::File::create(&partial)
        .and_then(|mut file| file.write_all(&data).and_then(|()| file.sync_all()))
        .and_then(|()| std::fs::rename(&partial, path));
    written.map_err(|e| {
        let _ = std::fs::remove_file(&partial);
        format!("{}: {e}", path.display())
    })
}

fn partial_path(path: &Path) -> PathBuf {
    let mut name = path.file_name().unwrap_or_default().to_os_string();
    name.push(".part");
    path.with_file_name(name)
}

/// RIFF WAVE, PCM 16 бит моно.
fn wav(samples: &[f32], rate: u32) -> Vec<u8> {
    const HEADER: u32 = 36;
    const PCM: u16 = 1;
    const BYTES: u16 = 2;
    let data_size = u32::try_from(samples.len() * usize::from(BYTES)).unwrap_or(u32::MAX - HEADER);
    let mut out = Vec::with_capacity(data_size as usize + 44);
    out.extend(b"RIFF");
    out.extend((HEADER + data_size).to_le_bytes());
    out.extend(b"WAVEfmt ");
    out.extend(16u32.to_le_bytes());
    out.extend(PCM.to_le_bytes());
    out.extend(1u16.to_le_bytes());
    out.extend(rate.to_le_bytes());
    out.extend((rate * u32::from(BYTES)).to_le_bytes());
    out.extend(BYTES.to_le_bytes());
    out.extend(16u16.to_le_bytes());
    out.extend(b"data");
    out.extend(data_size.to_le_bytes());
    for sample in samples {
        let value = (sample.clamp(-1.0, 1.0) * f32::from(i16::MAX)) as i16;
        out.extend(value.to_le_bytes());
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn format_by_extension() {
        assert_eq!(Format::of(Path::new("a.WAV")), Some(Format::Wav));
        assert_eq!(Format::of(Path::new("a.opus")), Some(Format::OggOpus));
        assert_eq!(Format::of(Path::new("a.Ogg")), Some(Format::OggOpus));
        assert_eq!(Format::of(Path::new("a.m4a")), Some(Format::M4a));
        assert_eq!(Format::of(Path::new("a.flac")), None);
        assert_eq!(Format::of(Path::new("a")), None);
    }

    #[test]
    fn wav_header() {
        let file = wav(&[0.0, 1.0, -2.0], 22050);
        assert_eq!(file.len(), 44 + 6);
        assert_eq!(&file[..4], b"RIFF");
        assert_eq!(u32::from_le_bytes(file[24..28].try_into().unwrap()), 22050);
        assert_eq!(i16::from_le_bytes([file[46], file[47]]), i16::MAX);
        assert_eq!(i16::from_le_bytes([file[48], file[49]]), -i16::MAX);
    }
}
