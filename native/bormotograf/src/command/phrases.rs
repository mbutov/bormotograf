//! `bormo chat` и `bormo live`: фразы - в stdout и файл, всё остальное - в stderr.

use std::fs::File;
use std::io::Write;
use std::sync::{Mutex, PoisonError};

use serde_json::{Value, json};

use super::{Options, warn};
use crate::client::{Event, Phrases};
use crate::entry::Entry;
use crate::{clock, own, process};

const MIC_GAIN: &str = "BORMO_MIC_GAIN";
const GAINS: [&str; 3] = ["auto", "system", "off"];
/// Команду останавливают, только пока она не печатает: строка есть и в stdout, и в файле.
static PRINTING: Mutex<()> = Mutex::new(());

/// Ctrl+C и TERM - обычный конец `chat` и `live`. Звать до запуска потоков.
pub fn exit_when_stopped() {
    process::on_stop(|| {
        let _printing = PRINTING.lock().unwrap_or_else(PoisonError::into_inner);
        std::process::exit(0);
    });
}

pub fn chat(entry: &'static Entry, options: Options) -> Result<(), String> {
    let voice = options.text("voice");
    if voice.is_some() {
        // модель отпечатков голоса скачать здесь, с выводом в терминал
        own::ask(&["model", "speakers"]).map(drop)?;
    }
    let mut request = request(&["mic"], options)?;
    request["interrupt"] = options.is_set("interrupt").into();
    request["voice"] = voice.into();
    request["speech"] = options.is_set("speech_events").into();
    let mut transcript = Transcript::new(options.text("out"))?;
    let mut phrases = Phrases::subscribe(entry, request)?;
    let given = options.text("ssh").or(options.text("mic"));
    let name = phrases.name("mic").or(given).unwrap_or("микрофон");
    warn(&format!("слушаю: {name}"));
    loop {
        match phrases.next()? {
            Event::Speech(true) => warn("речь"),
            Event::Speech(false) => warn("тишина"),
            Event::Phrase { started, text, .. } => transcript.add(started, None, &text)?,
        }
    }
}

pub fn live(entry: &'static Entry, options: Options) -> Result<(), String> {
    let label = |source: &str| match source {
        "mic" => options.text("me").unwrap_or("я"),
        _ => options.text("them").unwrap_or("собеседник"),
    };
    let mut transcript = Transcript::new(options.text("out"))?;
    let mut phrases = Phrases::subscribe(entry, request(&["out", "mic"], options)?)?;
    for source in ["out", "mic"] {
        let name = phrases.name(source).unwrap_or(source);
        warn(&format!("{}: {name}", label(source)));
    }
    loop {
        if let Event::Phrase {
            started,
            source,
            text,
        } = phrases.next()?
        {
            transcript.add(started, Some(label(&source)), &text)?;
        }
    }
}

fn request(sources: &[&str], options: Options) -> Result<Value, String> {
    let gain = std::env::var(MIC_GAIN).ok();
    Ok(json!({
        "sources": sources,
        "mic": options.text("mic"),
        "speaker": options.text("speaker"),
        "ssh": options.text("ssh"),
        "asr": options.asr(),
        "mic_flags": mic_flags(options, gain.as_deref())?,
    }))
}

/// Как слушать микрофон: --mic-gain (или BORMO_MIC_GAIN), --raw-mic, --typing.
fn mic_flags(options: Options, common: Option<&str>) -> Result<Vec<&'static str>, String> {
    let common = common.filter(|gain| !gain.is_empty());
    let gain = options.text("mic_gain").or(common).unwrap_or("auto");
    if !GAINS.contains(&gain) {
        return Err(format!("{MIC_GAIN}={gain}: можно {}", GAINS.join(", ")));
    }
    let mut flags = Vec::new();
    match gain {
        "off" => flags.push("nogain"),
        "system" => flags.push("sysgain"),
        _ => {}
    }
    if options.is_set("raw_mic") {
        match cfg!(windows) && options.text("ssh").is_none() {
            true => flags.push("raw"),
            false => warn("--raw-mic действует только на микрофоне Windows"),
        }
    }
    if options.is_set("typing") {
        flags.push("typing");
    }
    Ok(flags)
}

/// Фразы строками "[ЧЧ:ММ:СС] текст" или "[ЧЧ:ММ:СС кто] текст".
struct Transcript {
    file: Option<(String, File)>,
}

impl Transcript {
    fn new(path: Option<&str>) -> Result<Self, String> {
        let open = |path: &str| {
            let file = File::options().append(true).create(true).open(path);
            file.map(|file| (path.to_owned(), file))
                .map_err(|e| format!("-o: {path}: {e}"))
        };
        let file = path.map(open).transpose()?;
        Ok(Self { file })
    }

    /// Напечатать фразу, начатую в started (по часам).
    fn add(&mut self, started: f64, who: Option<&str>, text: &str) -> Result<(), String> {
        let line = line(&clock::time(started), who, text);
        let _printing = PRINTING.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some((path, file)) = &mut self.file {
            let written = file.write_all(line.as_bytes());
            written.map_err(|e| format!("-o: {path}: {e}"))?;
        }
        let mut out = std::io::stdout().lock();
        let printed = out.write_all(line.as_bytes()).and_then(|()| out.flush());
        // читателя больше нет: слушать микрофон не для кого
        printed.map_err(|e| format!("вывод фраз закрыт: {e}"))
    }
}

fn line(time: &str, who: Option<&str>, text: &str) -> String {
    let who = who.map(|who| format!(" {who}")).unwrap_or_default();
    format!("[{time}{who}] {text}\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn microphone_flags() {
        let flags = |values: Value, common: Option<&str>| {
            mic_flags(Options(values.as_object().unwrap()), common)
        };
        assert_eq!(flags(json!({}), None), Ok(vec![]));
        assert_eq!(
            flags(json!({"typing": true}), Some("off")),
            Ok(vec!["nogain", "typing"])
        );
        assert_eq!(
            flags(json!({"mic_gain": "system"}), Some("off")),
            Ok(vec!["sysgain"])
        );
        let refused = flags(json!({}), Some("loud")).unwrap_err();
        assert_eq!(refused, "BORMO_MIC_GAIN=loud: можно auto, system, off");
        let raw = flags(json!({"raw_mic": true}), None).unwrap();
        assert_eq!(raw.is_empty(), !cfg!(windows));
        assert_eq!(
            flags(json!({"raw_mic": true, "ssh": "h"}), None),
            Ok(vec![])
        );
    }

    #[test]
    fn transcript_lines() {
        assert_eq!(line("10:20:30", None, "да"), "[10:20:30] да\n");
        assert_eq!(line("10:20:30", Some("я"), "да"), "[10:20:30 я] да\n");
    }
}
