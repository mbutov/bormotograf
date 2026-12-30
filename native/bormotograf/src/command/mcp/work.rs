//! Инструменты файлов, устройств и отчёта: transcribe, speakers, name, devices, check, voices, report.

use std::path::{Path, PathBuf};
use std::time::Duration;

use super::arguments::Arguments;
use super::call::{Call, Refusal};
use super::files;
use super::server::Server;
use crate::command::people;
use crate::command::transcribe::target;

/// devices кончается за секунды, check - за 15 с; дольше - зависли звук или фоновый процесс.
const DEVICES: Duration = Duration::from_secs(60);
/// check ждёт и распознавания, а при первом запуске - ещё и загрузки модели.
const CHECK: Duration = Duration::from_secs(300);
/// Поля форм задач GitHub - ключи `bormo report`.
const REPORT_FIELDS: [&str; 6] = ["title", "what", "steps", "goal", "now", "proposal"];

impl Server {
    pub fn transcribe(&self, call: &Call, given: &Arguments) -> Result<String, Refusal> {
        let sounds: Vec<PathBuf> = given.texts("files").into_iter().map(files::named).collect();
        let missing = sounds.iter().filter(|sound| !sound.is_file());
        let missing: Vec<String> = missing.map(|sound| shown(sound)).collect();
        if !missing.is_empty() {
            return Err(format!("нет файла: {}", missing.join(", ")).into());
        }
        let out = given.text("out");
        if out.is_some() && sounds.len() > 1 {
            return Err("out - только для одного файла".into());
        }
        let out = out.map(|out| files::new(out, &files::TEXT)).transpose()?;
        let options = transcribe_options(given);
        if out.is_none() && !given.is_set("speakers") {
            let words = sounds.iter().map(|sound| shown(sound)).chain(options);
            let text = self.bormo(call, "transcribe", &words.collect::<Vec<_>>(), None)?;
            return Ok(if text.is_empty() {
                "речи не найдено".into()
            } else {
                text
            });
        }
        // в файл рядом с записью, а не в текущем каталоге сервера: по одному
        let mut parts = Vec::new();
        for sound in &sounds {
            let usual = || target::free(&sound.with_extension("txt")); // прежнюю не затирать (#42)
            let target = out.clone().unwrap_or_else(usual);
            let mut words = vec![shown(sound)];
            words.extend_from_slice(&options);
            words.extend(["-o".into(), shown(&target)]);
            let text = self.bormo(call, "transcribe", &words, None)?;
            let title = match sounds.len() {
                1 => String::new(),
                _ => format!("== {}\n", sound.display()),
            };
            parts.push(title + &files::preview(&text, &target));
        }
        Ok(parts.join("\n\n"))
    }

    pub fn speakers(&self, call: &Call, given: &Arguments) -> Result<String, Refusal> {
        let examples = format!("--examples={}", given.number("examples"));
        let options = [transcript(given).map(|path| shown(&path))?, examples];
        self.bormo(call, "speakers", &options, None)
    }

    pub fn name(&self, call: &Call, given: &Arguments) -> Result<String, Refusal> {
        let path = transcript(given)?;
        // name правит файл на месте: только расшифровка bormo, а не любой текст (#138)
        if !files::has_kind(&path, &files::TEXT) {
            let kinds = files::TEXT.join("/");
            return Err(format!("transcript - расшифровка {kinds}: {}", path.display()).into());
        }
        if !people::is_transcript(&path)? {
            return Err(format!(
                "{} - не расшифровка bormo (строки \"[ЧЧ:ММ:СС] Говорящий: текст\"); расшифровку без \
                 отметок времени (--plain) пользователь правит сам: bormo name",
                path.display()
            )
            .into());
        }
        // метка с "-" в начале - не ключ
        let mut words = vec!["--".to_owned(), shown(&path)];
        let names = given.pairs("names");
        words.extend(names.iter().map(|(label, who)| format!("{label}={who}")));
        let done = self.bormo(call, "name", &words, None)?;
        Ok(match done.is_empty() {
            true => format!("имена подставлены в {}", path.display()),
            false => done,
        })
    }

    pub fn devices(&self, call: &Call, given: &Arguments) -> Result<String, Refusal> {
        let mut options = given.options(&["mic", "speaker"]);
        if given.is_set("reset") {
            options.push("--reset".into());
        }
        self.bormo(call, "devices", &options, Some(DEVICES))
    }

    pub fn check(&self, call: &Call, given: &Arguments) -> Result<String, Refusal> {
        let options = given.options(&["mic", "speaker"]);
        self.bormo(call, "check", &options, Some(CHECK))
    }

    pub fn voices(&self, call: &Call, _given: &Arguments) -> Result<String, Refusal> {
        let known = self.bormo(call, "voices", &[], None)?;
        Ok(match known.is_empty() {
            true => "справочник голосов пуст".into(),
            false => known,
        })
    }

    pub fn report(&self, call: &Call, given: &Arguments) -> Result<String, Refusal> {
        let flags = ["idea", "open"]
            .into_iter()
            .filter(|flag| given.is_set(flag));
        let mut options: Vec<String> = flags.map(|flag| format!("--{flag}")).collect();
        options.extend(given.options(&REPORT_FIELDS));
        self.bormo(call, "report", &options, None)
    }
}

fn transcribe_options(given: &Arguments) -> Vec<String> {
    let mut options = Vec::new();
    if given.is_set("speakers") {
        options.push("--speakers".into());
    }
    let people = given.number("num_speakers");
    if people != 0.0 {
        options.push(format!("--num-speakers={people}"));
    }
    if !given.is_set("timestamps") {
        options.push("--plain".into());
    }
    options
}

fn transcript(given: &Arguments) -> Result<PathBuf, Refusal> {
    let path = given.text("transcript").ok_or("не задан transcript")?;
    Ok(files::named(path))
}

fn shown(path: &Path) -> String {
    path.display().to_string()
}
