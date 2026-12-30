//! Файлы звука и видео (#232): команды `probe`, `decode`, `encode`.
//!
//! * `probe ФАЙЛ` - одна строка JSON:
//!   `{"duration": секунды|null, "tracks": [{"title", "codec", "rate", "channels"}]}`,
//!   только звуковые дорожки, по порядку;
//! * `decode ФАЙЛ [--track N] [--rate R]` - звуковая дорожка N (с 0) в stdout:
//!   float32 little-endian, моно, частота R (по умолчанию 16000); файл оборван -
//!   звук до обрыва, код 0 и строка "файл оборван на ЧЧ:ММ:СС" в stderr;
//! * `encode ФАЙЛ --rate R` - float32 моно с частотой R из stdin в файл, формат
//!   по расширению: wav, ogg и opus (Opus), mp3, m4a (AAC).
//!
//! Коды выхода: 0 - успех, 1 - ошибка в параметрах или записи, 3 - файл не
//! читается как звук или видео, 4 - нет звуковой дорожки. Сообщение - одной
//! строкой в stderr. Протокол внутренний, Python - `voice/audiofile.py`.

mod m4a;
mod matroska;
mod mp3;
mod mp4;
mod opus;
pub mod read;
pub mod resample;
mod write;

use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

/// Частота вывода `decode` по умолчанию - частота моделей распознавания.
const DEFAULT_RATE: u32 = 16000;
const SECONDS_PER_HOUR: u64 = 3600;
const SECONDS_PER_MINUTE: u64 = 60;

/// Сбой команды файлов: код выхода и сообщение для stderr.
#[derive(Debug)]
pub struct FileError {
    code: u8,
    message: String,
}

impl FileError {
    /// Читатель закрыл stdout: звук ему больше не нужен, это не ошибка.
    const READER_GONE: u8 = 0;
    const USAGE: u8 = 1;
    const UNREADABLE: u8 = 3;
    const NO_AUDIO: u8 = 4;

    /// Причина без имени файла, если дело в самом файле: он не читается или в нём нет звука.
    pub fn about_file(&self, path: &Path) -> Option<&str> {
        let prefix = format!("{}: ", path.display());
        [Self::UNREADABLE, Self::NO_AUDIO]
            .contains(&self.code)
            .then(|| self.message.strip_prefix(&prefix).unwrap_or(&self.message))
    }

    pub fn message(&self) -> &str {
        &self.message
    }

    fn usage(message: String) -> Self {
        Self {
            code: Self::USAGE,
            message,
        }
    }

    fn open(path: &Path, error: &std::io::Error) -> Self {
        let reason = if error.kind() == std::io::ErrorKind::NotFound {
            "нет такого файла".to_string()
        } else {
            error.to_string()
        };
        Self::unreadable(path, &reason)
    }

    fn unreadable(path: &Path, reason: &str) -> Self {
        Self {
            code: Self::UNREADABLE,
            message: format!("{}: не удалось прочитать: {reason}", path.display()),
        }
    }

    pub fn no_audio(path: &Path, index: usize) -> Self {
        let message = if index == 0 {
            format!("{}: нет звуковой дорожки", path.display())
        } else {
            format!("{}: нет звуковой дорожки {index}", path.display())
        };
        Self {
            code: Self::NO_AUDIO,
            message,
        }
    }

    fn output(error: &std::io::Error) -> Self {
        Self {
            code: if error.kind() == std::io::ErrorKind::BrokenPipe {
                Self::READER_GONE
            } else {
                Self::USAGE
            },
            message: format!("вывод: {error}"),
        }
    }
}

/// Команды файлов; None - это не команда файлов.
pub fn run(args: &[String]) -> Option<ExitCode> {
    let rest = args.get(1..).unwrap_or_default();
    let result = match args.first().map(String::as_str) {
        Some("probe") => probe(rest),
        Some("decode") => decode(rest),
        Some("encode") => encode(rest),
        _ => return None,
    };
    Some(match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("помощник: {}", error.message);
            ExitCode::from(error.code)
        }
    })
}

/// Параметры `decode`.
#[derive(Debug, PartialEq)]
struct DecodeOptions {
    path: PathBuf,
    track: usize,
    rate: u32,
}

fn parse_decode(args: &[String]) -> Result<DecodeOptions, FileError> {
    let mut path = None;
    let mut track = 0;
    let mut rate = DEFAULT_RATE;
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        match arg.as_str() {
            "--track" => track = number("--track", rest.next())?,
            "--rate" => rate = number("--rate", rest.next())?,
            flag if flag.starts_with("--") => {
                return Err(FileError::usage(format!("непонятный параметр {flag:?}")));
            }
            file if path.is_none() => path = Some(PathBuf::from(file)),
            extra => return Err(FileError::usage(format!("лишний параметр {extra:?}"))),
        }
    }
    if rate == 0 {
        return Err(FileError::usage("--rate: нужна частота больше нуля".into()));
    }
    let path = path.ok_or_else(|| FileError::usage("decode: нужен файл".into()))?;
    Ok(DecodeOptions { path, track, rate })
}

fn number<T: std::str::FromStr>(name: &str, value: Option<&String>) -> Result<T, FileError> {
    let value = value.ok_or_else(|| FileError::usage(format!("{name}: нужно значение")))?;
    value
        .parse()
        .map_err(|_| FileError::usage(format!("{name}: не число {value:?}")))
}

/// Параметры `encode`: файл и частота звука в stdin.
fn parse_encode(args: &[String]) -> Result<(PathBuf, write::Format, u32), FileError> {
    let (path, rate) = match args {
        [path, flag, rate] if flag == "--rate" => {
            (PathBuf::from(path), number("--rate", Some(rate))?)
        }
        _ => return Err(FileError::usage("encode: нужно ФАЙЛ --rate N".into())),
    };
    if rate == 0 {
        return Err(FileError::usage("--rate: нужна частота больше нуля".into()));
    }
    let format = write::Format::of(&path).ok_or_else(|| {
        FileError::usage(format!(
            "{}: неизвестное расширение, можно .wav, .ogg, .opus, .mp3, .m4a",
            path.display()
        ))
    })?;
    Ok((path, format, rate))
}

fn encode(args: &[String]) -> Result<(), FileError> {
    let (path, format, rate) = parse_encode(args)?;
    let mut bytes = Vec::new();
    std::io::Read::read_to_end(&mut std::io::stdin().lock(), &mut bytes)
        .map_err(|e| FileError::usage(format!("ввод: {e}")))?;
    let samples: Vec<f32> = bytes
        .as_chunks::<4>()
        .0
        .iter()
        .map(|b| f32::from_le_bytes(*b))
        .collect();
    write::write(&path, format, &samples, rate).map_err(FileError::usage)
}

fn single_path(command: &str, args: &[String]) -> Result<PathBuf, FileError> {
    match args {
        [path] => Ok(PathBuf::from(path)),
        _ => Err(FileError::usage(format!("{command}: нужен один файл"))),
    }
}

fn probe(args: &[String]) -> Result<(), FileError> {
    let info = read::probe(&single_path("probe", args)?)?;
    println!("{}", probe_json(&info));
    Ok(())
}

fn decode(args: &[String]) -> Result<(), FileError> {
    let options = parse_decode(args)?;
    let mut out = std::io::BufWriter::new(std::io::stdout().lock());
    let mut bytes = Vec::new();
    let mut sink = |samples: &[f32]| {
        bytes.clear();
        bytes.extend(samples.iter().flat_map(|s| s.to_le_bytes()));
        out.write_all(&bytes)
    };
    let decoded = read::decode(&options.path, options.track, options.rate, &mut sink);
    let decoded =
        match decoded.and_then(|d| out.flush().map(|()| d).map_err(|e| FileError::output(&e))) {
            Err(error) if error.code == FileError::READER_GONE => return Ok(()),
            other => other?,
        };
    if decoded.truncated {
        let seconds = decoded.frames / u64::from(options.rate);
        eprintln!(
            "помощник: {}: файл оборван на {}",
            options.path.display(),
            clock(seconds)
        );
    }
    Ok(())
}

/// ЧЧ:ММ:СС.
pub fn clock(seconds: u64) -> String {
    format!(
        "{:02}:{:02}:{:02}",
        seconds / SECONDS_PER_HOUR,
        seconds % SECONDS_PER_HOUR / SECONDS_PER_MINUTE,
        seconds % SECONDS_PER_MINUTE
    )
}

fn probe_json(info: &read::FileInfo) -> String {
    let tracks: Vec<String> = info
        .tracks
        .iter()
        .map(|t| {
            format!(
                "{{\"title\": {}, \"codec\": {}, \"rate\": {}, \"channels\": {}}}",
                json_string(&t.title),
                json_string(&t.codec),
                json_option(t.rate),
                json_option(t.channels)
            )
        })
        .collect();
    format!(
        "{{\"duration\": {}, \"tracks\": [{}]}}",
        json_option(info.duration),
        tracks.join(", ")
    )
}

fn json_option<T: std::fmt::Display>(value: Option<T>) -> String {
    value.map_or_else(|| "null".into(), |v| v.to_string())
}

fn json_string(text: &str) -> String {
    let mut out = String::with_capacity(text.len() + 2);
    out.push('"');
    for c in text.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            c if u32::from(c) < 0x20 => out.push_str(&format!("\\u{:04x}", u32::from(c))),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(list: &[&str]) -> Vec<String> {
        list.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn decode_options() {
        assert_eq!(
            parse_decode(&args(&["a.ogg"])).unwrap(),
            DecodeOptions {
                path: "a.ogg".into(),
                track: 0,
                rate: 16000
            }
        );
        let options = parse_decode(&args(&["--track", "2", "a.mkv", "--rate", "8000"])).unwrap();
        assert_eq!((options.track, options.rate), (2, 8000));
        assert!(parse_decode(&args(&[])).is_err());
        assert!(parse_decode(&args(&["a", "b"])).is_err());
        assert!(parse_decode(&args(&["a", "--rate", "0"])).is_err());
        assert!(parse_decode(&args(&["a", "--loud"])).is_err());
    }

    #[test]
    fn encode_options() {
        let (path, format, rate) = parse_encode(&args(&["a.OGG", "--rate", "22050"])).unwrap();
        assert_eq!(
            (path, format, rate),
            ("a.OGG".into(), write::Format::OggOpus, 22050)
        );
        assert!(parse_encode(&args(&["a.flac", "--rate", "22050"])).is_err());
        assert!(parse_encode(&args(&["a.wav"])).is_err());
        assert!(parse_encode(&args(&["a.wav", "--rate", "0"])).is_err());
    }

    #[test]
    fn json() {
        let info = read::FileInfo {
            duration: Some(1.5),
            tracks: vec![read::TrackInfo {
                title: "микрофон \"1\"\n".into(),
                codec: "opus".into(),
                rate: Some(48000),
                channels: None,
            }],
        };
        assert_eq!(
            probe_json(&info),
            r#"{"duration": 1.5, "tracks": [{"title": "микрофон \"1\"\u000a", "codec": "opus", "rate": 48000, "channels": null}]}"#
        );
    }

    #[test]
    fn clock_format() {
        assert_eq!(clock(3725), "01:02:05");
    }
}
