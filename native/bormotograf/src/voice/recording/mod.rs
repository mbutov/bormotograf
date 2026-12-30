//! Расшифровка файла целиком (#235): запрос `file` команды `recognize`.
//!
//! `file N\n` и N байт: строка JSON `{"said": [[НАЧАЛО, КОНЕЦ], ...]}` - когда во время записи
//! звучали подсказки агента, секунды от её начала, - и за ней имя файла. Пока файл разбирается,
//! в ответ идут строки, чтобы bormo видел, что помощник не завис:
//!
//! * `stage ЭТАП\n`;
//! * `part РАЗОБРАНО ВСЕГО\n` - секунды записи, раз в 10 секунд; всего 0 - неизвестно;
//! * `note ТЕКСТ\n` - предупреждение пользователю: файл оборван.
//!
//! Кончается ответ одной из строк:
//!
//! * `text N\n` и N байт JSON `{"phrases": [{"start", "end", "text", "track"}]}` по порядку,
//!   track - `mic` или `out` у записи звонка по дорожкам, у остальных файлов null;
//! * `unreadable ПРИЧИНА\n` - дело в файле: не звук и не видео, нет звуковой дорожки;
//! * `error ПРИЧИНА\n`.
//!
//! Запись `bormo record` с дорожками "микрофон" и "собеседники" распознаётся по дорожкам: из
//! микрофона вычитается звук собеседников из динамиков, оставшиеся его повторы отбрасываются.

mod progress;
mod repeats;
pub mod sound;

use std::borrow::Cow;
use std::io::{BufRead, Write};
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use self::progress::Progress;
use self::sound::Sound;
use super::recognize::{Ear, words};
use super::sherpa::RATE;
use super::sherpa::vad::Segment;
use super::split::Heard;
use super::{echo, exchange};
use crate::files::{self, FileError};

const SAMPLES_PER_SECOND: f64 = RATE as f64;
/// Самый длинный запрос, байтов: защита от испорченного заголовка.
const MAX_REQUEST: usize = 1 << 24;
/// Подсказка начинает звучать с задержкой и доигрывает из буфера после конца передачи, с.
const SAID_LEAD_S: f64 = 0.3;
const SAID_TAIL_S: f64 = 1.0;

#[derive(Deserialize)]
struct Options {
    said: Vec<(f64, f64)>,
}

/// Дорожка записи звонка.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Track {
    /// Микрофон: говорит пользователь.
    Mic,
    /// Звук выхода: говорят собеседники.
    Out,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Phrase {
    /// Секунды от начала записи.
    pub start: f64,
    pub end: f64,
    pub text: String,
    pub track: Option<Track>,
}

impl Phrase {
    fn new(start: f64, end: f64, text: &str) -> Self {
        Self {
            start,
            end,
            text: text.to_string(),
            track: None,
        }
    }

    fn on(self, track: Track) -> Self {
        Self {
            track: Some(track),
            ..self
        }
    }
}

#[derive(Serialize, Deserialize)]
pub struct Answer {
    pub phrases: Vec<Phrase>,
}

/// Почему файл не расшифрован.
#[derive(Debug, PartialEq)]
pub enum Trouble {
    /// Дело в файле; причина - без его имени.
    Unreadable(String),
    Failed(String),
}

impl Trouble {
    fn file(error: &FileError, path: &Path) -> Self {
        match error.about_file(path) {
            Some(reason) => Self::Unreadable(reason.to_string()),
            None => Self::Failed(error.message().to_string()),
        }
    }
}

impl From<String> for Trouble {
    fn from(reason: String) -> Self {
        Self::Failed(reason)
    }
}

/// Ответить на запрос из size байтов.
pub fn serve(
    ear: &impl Ear,
    size: usize,
    input: &mut impl BufRead,
    output: &mut impl Write,
) -> Result<(), String> {
    if size > MAX_REQUEST {
        return Err(format!("слишком длинный запрос, байтов: {size}"));
    }
    let request = exchange::read_bytes(input, size)?;
    match transcribe(ear, &request, &mut Progress::new(output)) {
        Ok(phrases) => {
            let text = serde_json::to_string(&Answer { phrases }).map_err(|e| e.to_string())?;
            exchange::write_text(output, &text)
        }
        Err(Trouble::Unreadable(reason)) => {
            let reason = reason.replace('\n', " ");
            exchange::write(output, format!("unreadable {reason}\n").as_bytes())
        }
        Err(Trouble::Failed(reason)) => exchange::write_error(output, &reason),
    }
}

fn transcribe(
    ear: &impl Ear,
    request: &[u8],
    progress: &mut Progress,
) -> Result<Vec<Phrase>, Trouble> {
    let (options, path) = parse(request)?;
    match sound::read(&path, progress)? {
        Sound::Common(sound) => Ok(phrases(ear, &sound, "распознавание", progress)?),
        Sound::Call { mic, out } => Ok(by_tracks(ear, mic, &out, &options.said, progress)?),
    }
}

fn parse(request: &[u8]) -> Result<(Options, PathBuf), String> {
    let end = request
        .iter()
        .position(|x| *x == b'\n')
        .ok_or("file: нет имени файла")?;
    let options = serde_json::from_slice(&request[..end]).map_err(|e| format!("file: {e}"))?;
    Ok((options, path(&request[end + 1..])))
}

/// Имя файла в Linux - любые байты, не обязательно UTF-8.
#[cfg(unix)]
fn path(bytes: &[u8]) -> PathBuf {
    use std::os::unix::ffi::OsStrExt;
    std::ffi::OsStr::from_bytes(bytes).into()
}

#[cfg(not(unix))]
fn path(bytes: &[u8]) -> PathBuf {
    String::from_utf8_lossy(bytes).into_owned().into()
}

/// Запись звонка: с микрофона - пользователь, с выхода - собеседники.
fn by_tracks(
    ear: &impl Ear,
    mic: Vec<f32>,
    out: &[f32],
    said: &[(f64, f64)],
    progress: &mut Progress,
) -> Result<Vec<Phrase>, String> {
    let heard = phrases(ear, out, "распознавание собеседников", progress)?;
    progress.stage("подавление эха")?;
    let total = mic.len();
    let mic = echo::clean_recording(mic, out, &mut |done| progress.part(done, total))?;
    let mine = phrases(ear, &mic, "распознавание микрофона", progress)?;
    // отсев эха - по всему, что звучало, и подсказкам тоже: без наушников микрофон слышит и их
    let mine = repeats::drop_echo(mine, &heard, &mic, out);
    // голос агента - на дорожке собеседников, там всё, что играет на выходе (#144)
    let theirs = heard.into_iter().filter(|phrase| !prompted(phrase, said));
    let mut all: Vec<Phrase> = mine
        .into_iter()
        .map(|phrase| phrase.on(Track::Mic))
        .chain(theirs.map(|phrase| phrase.on(Track::Out)))
        .collect();
    all.sort_by(|a, b| a.start.total_cmp(&b.start));
    Ok(all)
}

/// Фраза больше чем наполовину пришлась на подсказки агента.
fn prompted(phrase: &Phrase, said: &[(f64, f64)]) -> bool {
    let overlap: f64 = said
        .iter()
        .map(|(start, end)| {
            phrase.end.min(end + SAID_TAIL_S) - phrase.start.max(start + SAID_LEAD_S)
        })
        .map(|seconds| seconds.max(0.0))
        .sum();
    overlap > (phrase.end - phrase.start) / 2.0
}

/// Фразы звука по порядку.
fn phrases(
    ear: &impl Ear,
    sound: &[f32],
    what: &str,
    progress: &mut Progress,
) -> Result<Vec<Phrase>, String> {
    let length = files::clock((sound.len() / RATE as usize) as u64);
    progress.stage(&format!("{what}: {length} записи"))?;
    let mut found = Vec::new();
    ear.split(sound, &mut |heard| {
        let segment = match heard {
            Heard::Part(done) => return progress.part(done, sound.len()),
            Heard::Speech(segment) => segment,
        };
        let text = words(ear, &cut(sound, segment))?;
        if !text.is_empty() {
            let start = segment.start as f64 / SAMPLES_PER_SECOND;
            let end = start + segment.length as f64 / SAMPLES_PER_SECOND;
            found.push(Phrase::new(start, end, &text));
        }
        Ok(())
    })?;
    Ok(found)
}

/// Звук куска речи; за концом записи - тишина, в ней детектор дослушал последнее окно.
fn cut(sound: &[f32], segment: Segment) -> Cow<'_, [f32]> {
    let end = segment.start + segment.length;
    match sound.get(segment.start..end) {
        Some(piece) => piece.into(),
        None => {
            let mut piece = sound.get(segment.start..).unwrap_or_default().to_vec();
            piece.resize(segment.length, 0.0);
            piece.into()
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::voice::sherpa::asr;

    const CALL: &str = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../tests/golden/audio/call.mka"
    );

    /// Каждая секунда записи - фраза "N отсчётов"; тишина - без слов.
    struct Seconds;

    impl Ear for Seconds {
        fn hear(&self, samples: &[f32]) -> Result<asr::Heard, String> {
            let quiet = samples.iter().all(|x| *x == 0.0);
            Ok(asr::Heard {
                text: if quiet {
                    String::new()
                } else {
                    samples.len().to_string()
                },
                log_prob: 0.0,
            })
        }

        fn speech_windows(&self, samples: &[f32]) -> Result<usize, String> {
            Ok(samples.len())
        }

        fn split(
            &self,
            sound: &[f32],
            found: &mut dyn FnMut(Heard) -> Result<(), String>,
        ) -> Result<(), String> {
            let length = RATE as usize;
            for start in (0..sound.len()).step_by(length) {
                found(Heard::Speech(Segment { start, length }))?;
                found(Heard::Part(sound.len().min(start + length)))?;
            }
            Ok(())
        }
    }

    fn ask(path: &str) -> String {
        let request = format!("{{\"said\": []}}\n{path}");
        let mut output = Vec::new();
        serve(
            &Seconds,
            request.len(),
            &mut request.as_bytes(),
            &mut output,
        )
        .unwrap();
        String::from_utf8(output).unwrap()
    }

    #[test]
    fn call_by_tracks() {
        let answer = ask(CALL);
        let stages: Vec<&str> = answer.lines().filter(|x| x.starts_with("stage")).collect();
        assert!(stages[0].starts_with("stage распознавание собеседников: 00:00:0"));
        assert_eq!(stages[1], "stage подавление эха");
        assert!(stages[2].starts_with("stage распознавание микрофона: 00:00:0"));
        let last = answer.lines().last().unwrap();
        let found: serde_json::Value = serde_json::from_str(last).unwrap();
        let phrases = found["phrases"].as_array().unwrap();
        let on = |track| phrases.iter().filter(move |x| x["track"] == track).count();
        assert!(on("mic") > 0 && on("out") > 0, "{last}");
        let starts: Vec<f64> = phrases
            .iter()
            .map(|x| x["start"].as_f64().unwrap())
            .collect();
        assert!(starts.is_sorted(), "{starts:?}");
    }

    #[test]
    fn file_without_sound() {
        let answer = ask("нет-такого.ogg");
        assert_eq!(
            answer,
            "unreadable не удалось прочитать: нет такого файла\n"
        );
        let mut output = Vec::new();
        serve(&Seconds, 2, &mut &b"{}"[..], &mut output).unwrap();
        assert!(output.starts_with(b"error "));
    }

    #[test]
    fn last_piece_longer_than_sound() {
        let sound = [0.5f32; 10];
        let piece = |start, length| cut(&sound, Segment { start, length }).into_owned();
        assert_eq!(piece(2, 3), [0.5; 3]);
        assert_eq!(piece(8, 4), [0.5, 0.5, 0.0, 0.0]);
        assert_eq!(piece(12, 2), [0.0, 0.0]);
    }

    #[test]
    fn prompts_of_agent() {
        let said = [(10.0, 13.0)];
        let heard = |start, end| prompted(&Phrase::new(start, end, "да"), &said);
        assert!(heard(10.4, 12.5));
        assert!(heard(13.0, 14.0));
        assert!(!heard(2.0, 4.0));
        assert!(!heard(8.0, 11.0));
        assert!(!heard(20.0, 21.0));
    }
}
