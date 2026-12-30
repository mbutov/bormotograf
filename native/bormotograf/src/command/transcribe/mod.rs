//! `bormo transcribe`: распознать файлы (#236).
//!
//! Короткий файл разбирает фоновый процесс: модель там уже загружена. Длинный, с --speakers или без
//! фонового процесса - сама команда, модели - в своих процессах (serve/engines.rs).
//!
//! * report.rs - ход долгой расшифровки в stderr;
//! * target.rs - куда пишется расшифровка.

mod report;
mod target;

use std::path::{Path, PathBuf};

use serde_json::{Value, json};
use sha1::Digest;

use self::report::Report;
use self::target::Target;
use super::Options;
use crate::client::{Daemon, Trouble as Silence};
use crate::disk::{self, Temporary};
use crate::entry::Entry;
use crate::files;
use crate::serve::engines::{Engines, Step};
use crate::speakers;
use crate::terminal::{self, print};
use crate::voice::recording::{self, Phrase, Track, sound};
use crate::{models, process};

pub use target::leave_nothing_when_stopped;

/// Файл длиннее фоновый процесс не берёт (serve/hearing.rs).
#[cfg(target_os = "macos")]
const SHARED_MAX_S: f64 = 300.0;
/// Цифр хеша в имени файла с отметками подсказок.
const SAID_DIGITS: usize = 16;

/// Строка расшифровки: секунды от начала записи, кто и что сказал.
struct Said {
    start: f64,
    who: Option<String>,
    text: String,
}

pub fn run(entry: &Entry, options: Options) -> Result<(), String> {
    let files = options.words("files");
    let out = options.text("out");
    for file in &files {
        ensure_readable(Path::new(file))?; // опечатка в имени - сразу, а не после загрузки модели (#238)
    }
    if out.is_some() && files.len() > 1 {
        return Err("-o - только для одного файла".into());
    }
    let mut work = Work {
        entry,
        options,
        daemon: None,
        engines: None,
    };
    for file in &files {
        let path = Path::new(file);
        let target = match (out, options.is_set("speakers")) {
            (Some(out), _) => Some(Target::claim(out.into())?),
            // рядом с записью, а не в текущем каталоге; прежняя расшифровка, может быть, уже с
            // именами, не затирается
            (None, true) => Some(Target::claim(target::free(&path.with_extension("txt")))?),
            (None, false) => None,
        };
        let said = work.transcribe(path, target.as_ref().map(Target::path))?;
        let text = text(&said, !options.is_set("plain"));
        // сначала файл, потом stdout: не записался - расшифровка хотя бы на экране (#139)
        let written = target.map_or(Ok(()), |target| keep(target, path, &text));
        if files.len() > 1 {
            print(&format!("== {file}\n"));
        }
        print(&text);
        written?;
    }
    Ok(())
}

/// Записать расшифровку файла path и сказать, где она.
fn keep(target: Target, path: &Path, text: &str) -> Result<(), String> {
    let place = target.path().display().to_string();
    target.write(text)?;
    let name = path.file_name().unwrap_or_default().to_string_lossy();
    terminal::note(&format!("# {name} -> {place}"));
    Ok(())
}

pub fn ensure_readable(path: &Path) -> Result<(), String> {
    let unreadable = |e| {
        format!(
            "не прочитать {}: {}",
            path.display(),
            disk::reason(path, &e)
        )
    };
    let file = std::fs::File::open(path).map_err(unreadable)?;
    match file.metadata().is_ok_and(|data| data.is_dir()) {
        true => Err(unreadable(std::io::ErrorKind::IsADirectory.into())),
        false => Ok(()),
    }
}

fn text(said: &[Said], has_stamps: bool) -> String {
    let line = |said: &Said| {
        let who = said.who.as_ref().map(|who| format!("{who}: "));
        let text = format!("{}{}\n", who.unwrap_or_default(), said.text);
        match has_stamps {
            true => format!("[{}] {text}", files::clock(said.start as u64)),
            false => text,
        }
    };
    said.iter().map(line).collect()
}

/// Что держится от файла к файлу.
struct Work<'a> {
    entry: &'a Entry,
    options: Options<'a>,
    /// Общий процесс; внутри None - его нет, второй раз не искать.
    daemon: Option<Option<Daemon>>,
    /// Свои модели.
    engines: Option<Engines>,
}

impl Work<'_> {
    fn transcribe(&mut self, path: &Path, target: Option<&Path>) -> Result<Vec<Said>, String> {
        let prompts = prompts(path);
        if self.options.is_set("speakers") {
            return self.by_voices(path, &prompts, target.unwrap_or(path));
        }
        match self.shared(path, &prompts)? {
            Some(found) => Ok(found),
            None => self.by_tracks(path, &prompts),
        }
    }

    fn label(&self, track: Track) -> String {
        let (name, usual) = match track {
            Track::Mic => ("me", "я"),
            Track::Out => ("them", "собеседник"),
        };
        self.options.text(name).unwrap_or(usual).to_owned()
    }

    /// Фразы от общего процесса; None - делать самому.
    fn shared(&mut self, path: &Path, prompts: &[(f64, f64)]) -> Result<Option<Vec<Said>>, String> {
        let Some(copy) = Reachable::new(path)? else {
            return Ok(None);
        };
        if self.daemon.is_none() {
            self.daemon = Some(Daemon::shared(self.entry)?);
        }
        let Some(Some(daemon)) = &mut self.daemon else {
            return Ok(None);
        };
        let answer = daemon.ask(&json!({
            "cmd": "transcribe",
            "path": copy.path,
            "me": self.options.text("me"),
            "them": self.options.text("them"),
            "asr": self.options.asr(),
            "said": prompts,
        }));
        match answer {
            Ok(answer) => Ok(Some(phrases_of(&answer["value"]))),
            Err(Silence::Refused(reason)) => Err(copy.explained(&reason, path)),
            Err(_) => Ok(None), // процесс не взялся или пропал
        }
    }

    fn by_tracks(&mut self, path: &Path, prompts: &[(f64, f64)]) -> Result<Vec<Said>, String> {
        let phrases = self.recognize(path, prompts, &mut Report::new())?;
        let said = phrases.into_iter().map(|phrase| Said {
            start: phrase.start,
            who: phrase.track.map(|track| self.label(track)),
            text: phrase.text,
        });
        Ok(said.collect())
    }

    /// Кто сказал - по голосу; у записи звонка так делится дорожка собеседников.
    fn by_voices(
        &mut self,
        path: &Path,
        prompts: &[(f64, f64)],
        target: &Path,
    ) -> Result<Vec<Said>, String> {
        // до распознавания: без сети час работы не пропадёт в самом конце (#139)
        self.engines()?.fetch_prints()?;
        let mut report = Report::new();
        let phrases = self.recognize(path, prompts, &mut report)?;
        report.stage("разметка по голосам");
        let (mine, others): (Vec<Phrase>, Vec<Phrase>) = phrases
            .into_iter()
            .partition(|phrase| phrase.track == Some(Track::Mic));
        let others: Vec<speakers::Phrase> = others
            .into_iter()
            .map(|phrase| speakers::Phrase::new(phrase.start, phrase.end, &phrase.text))
            .collect();
        let sound = sound::others(path).map_err(|trouble| explained(trouble, path))?;
        let count = self.options.number("num_speakers").unwrap_or(0.0) as usize;
        let engines = self.engines()?;
        let embed = |sound: &[f32]| engines.print(sound);
        let who = speakers::label(&others, &sound, count, target, embed)?;
        let me = self.label(Track::Mic);
        let mine = mine.into_iter().map(|phrase| Said {
            start: phrase.start,
            who: Some(me.clone()),
            text: phrase.text,
        });
        let others = others.into_iter().zip(who).map(|(phrase, who)| Said {
            start: phrase.start,
            who: Some(who),
            text: phrase.text,
        });
        let mut said: Vec<Said> = mine.chain(others).collect();
        said.sort_by(|a, b| a.start.total_cmp(&b.start));
        Ok(said)
    }

    fn engines(&mut self) -> Result<&Engines, String> {
        if self.engines.is_none() {
            process::lower_priority();
            let library = self.entry.library()?.to_string_lossy().into_owned();
            self.engines = Some(Engines::new(library, Vec::new(), String::new())?);
        }
        self.engines.as_ref().ok_or("нет моделей".into())
    }

    /// Фразы файла своей моделью.
    fn recognize(
        &mut self,
        path: &Path,
        prompts: &[(f64, f64)],
        report: &mut Report,
    ) -> Result<Vec<Phrase>, String> {
        let asr = self.options.asr();
        let engines = self.engines()?;
        if !engines.has_recognizer() {
            report.stage("загрузка модели распознавания");
            engines.warm_recognizer(asr.as_deref())?;
        }
        let name = path.file_name().unwrap_or_default().to_string_lossy();
        report.stage(&format!("чтение {name}"));
        let mut heard = |step: Step| match step {
            Step::Stage(what) | Step::Note(what) => report.stage(what),
            Step::Part { done, total } => report.part(done, total),
        };
        let found = engines.transcribe(path, asr.as_deref(), prompts, &mut heard);
        report.clear(); // ошибка - не поверх строки о ходе работы
        found.map_err(|trouble| explained(trouble, path))
    }
}

pub fn explained(trouble: recording::Trouble, path: &Path) -> String {
    match trouble {
        recording::Trouble::Unreadable(reason) => format!("{}: {reason}", path.display()),
        recording::Trouble::Failed(reason) => reason,
    }
}

/// Ответ фонового процесса: `[[начало, кто или null, текст]]`.
fn phrases_of(value: &Value) -> Vec<Said> {
    let phrases = value.as_array().into_iter().flatten();
    let said = phrases.map(|phrase| Said {
        start: phrase[0].as_f64().unwrap_or(0.0),
        who: phrase[1].as_str().map(str::to_owned),
        text: phrase[2].as_str().unwrap_or_default().to_owned(),
    });
    said.collect()
}

/// Файл, который прочитает фоновый процесс.
///
/// В macOS он работает от имени Бормотограф.app, и чтение из "Документов", "Рабочего стола" и
/// "Загрузок" потребовало бы у приложения ещё одно разрешение (#111): там это копия во временном
/// каталоге, а длинный файл не копируется - фоновый процесс его и не возьмёт.
struct Reachable {
    path: PathBuf,
    _copy: Option<Temporary>,
}

impl Reachable {
    #[cfg(not(target_os = "macos"))]
    fn new(path: &Path) -> Result<Option<Self>, String> {
        let path = std::path::absolute(path).map_err(|e| format!("{}: {e}", path.display()))?;
        Ok(Some(Self { path, _copy: None }))
    }

    #[cfg(target_os = "macos")]
    fn new(path: &Path) -> Result<Option<Self>, String> {
        let seconds = files::read::probe(path).ok().and_then(|info| info.duration);
        if seconds.is_none_or(|seconds| seconds <= 0.0 || seconds > SHARED_MAX_S) {
            return Ok(None);
        }
        let folder = Temporary::new()?;
        let kind = path.extension().unwrap_or_default().to_string_lossy();
        let copy = folder.join(&format!("audio.{kind}"));
        std::fs::copy(path, &copy).map_err(|e| format!("{}: {e}", path.display()))?;
        Ok(Some(Self {
            path: copy,
            _copy: Some(folder),
        }))
    }

    /// Причина отказа - с именем файла пользователя, а не копии.
    fn explained(&self, reason: &str, path: &Path) -> String {
        let own = self.path.display().to_string();
        reason.replace(&own, &path.display().to_string())
    }
}

/// Когда во время записи звучали подсказки агента, секунды от её начала: `said/<хеш пути>.json`
/// каталога bormo пишет `record` (#144).
fn prompts(record: &Path) -> Vec<(f64, f64)> {
    let path = disk::resolved(record);
    let hash: String = sha1::Sha1::digest(path.to_string_lossy().as_bytes())
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    let name = format!("{}.json", &hash[..SAID_DIGITS]);
    let text = std::fs::read_to_string(models::home().join("said").join(name));
    let found: Value = serde_json::from_str(&text.unwrap_or_default()).unwrap_or_default();
    serde_json::from_value(found["said"].clone()).unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lines_of_transcript() {
        let said = [
            Said {
                start: 3903.9,
                who: Some("я".into()),
                text: "да".into(),
            },
            Said {
                start: 36000.0,
                who: None,
                text: "нет".into(),
            },
        ];
        assert_eq!(text(&said, true), "[01:05:03] я: да\n[10:00:00] нет\n");
        assert_eq!(text(&said, false), "я: да\nнет\n");
        assert_eq!(text(&[], true), "");
    }

    #[test]
    fn answer_of_daemon() {
        let found = phrases_of(&json!([[1.5, "я", "да"], [2, null, "нет"]]));
        assert_eq!(text(&found, true), "[00:00:01] я: да\n[00:00:02] нет\n");
        assert!(phrases_of(&Value::Null).is_empty());
    }
}
