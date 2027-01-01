//! `bormo setup`: скачать модели заранее, по группам (#127). Уже скачанное не скачивается.
//!
//! Без ключей - модель распознавания (BORMO_ASR или по умолчанию), детектор речи и голос по
//! умолчанию. --voice заменяет голос по умолчанию; голос Silero ставит torch и модель Silero.

use super::Options;
use crate::entry::Entry;
use crate::fetch::Failure;
use crate::models::catalog::Catalog;
use crate::serve::engines::{DEFAULT_ASR, DEFAULT_VOICE};
use crate::terminal::print;
use crate::{models, silero};

const ALL: &str = "all";

pub fn run(entry: &Entry, options: Options) -> Result<(), String> {
    let wanted = Wanted::of(options, &Catalog::load()?);
    wanted.fetch(entry).map_err(|failure| match failure {
        Failure::Refused(reason) => reason,
        Failure::Download(reason) => format!(
            "не удалось скачать модели: {reason}\nпроверьте сеть и место на диске; зеркало \
             Hugging Face - переменная HF_ENDPOINT"
        ),
    })?;
    print(&format!(
        "bormotograf {}, модели в {} и {}\n",
        entry.version,
        models::hub_cache().display(),
        models::home().display()
    ));
    Ok(())
}

/// Что скачать.
#[derive(Debug, PartialEq)]
struct Wanted {
    recognizers: Vec<String>,
    /// Голоса Piper.
    voices: Vec<String>,
    has_speakers: bool,
    has_silero: bool,
}

impl Wanted {
    fn of(options: Options, catalog: &Catalog) -> Self {
        let is_full = options.is_set("full");
        let mut recognizers = options.words("asr");
        let common = std::env::var("BORMO_ASR").ok();
        let common = common.filter(|name| !name.is_empty());
        if recognizers.is_empty() {
            recognizers.push(common.as_deref().unwrap_or(DEFAULT_ASR));
        }
        if is_full || recognizers.contains(&ALL) {
            recognizers = catalog.asr.keys().map(String::as_str).collect();
        }
        let mut voices = options.words("voice");
        if voices.is_empty() {
            voices.push(DEFAULT_VOICE);
        }
        let is_silero = |voice: &&str| silero::VOICES.contains(voice);
        let has_silero = is_full || options.is_set("silero") || voices.iter().any(is_silero);
        if is_full || voices.contains(&ALL) {
            voices = catalog.voices.keys().map(String::as_str).collect();
        }
        voices.retain(|voice| !is_silero(voice));
        Self {
            recognizers: distinct(&recognizers),
            voices: distinct(&voices),
            has_speakers: is_full || options.is_set("speakers"),
            has_silero,
        }
    }

    fn fetch(&self, entry: &Entry) -> Result<(), Failure> {
        if entry.python.is_none() {
            entry.library()?;
        }
        for name in &self.recognizers {
            models::get("asr", Some(name))?;
        }
        models::get("vad", None)?;
        for name in &self.voices {
            models::get("voice", Some(name))?;
        }
        if self.has_speakers {
            models::get("speakers", None)?;
        }
        if self.has_silero {
            silero::prepare_for(entry)?;
        }
        Ok(())
    }
}

/// Без повторов, порядок прежний.
fn distinct(names: &[&str]) -> Vec<String> {
    let mut found: Vec<String> = Vec::new();
    for name in names {
        if !found.iter().any(|known| known == name) {
            found.push((*name).to_owned());
        }
    }
    found
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn wanted(options: serde_json::Value) -> Wanted {
        let options = options.as_object().unwrap();
        Wanted::of(Options(options), &Catalog::load().unwrap())
    }

    #[test]
    fn groups_by_options() {
        let common = wanted(json!({}));
        assert_eq!(common.recognizers, ["ru-en"]);
        assert_eq!(common.voices, ["dmitri"]);
        assert!(!common.has_speakers && !common.has_silero);
        assert_eq!(wanted(json!({"asr": ["ru", "ru"]})).recognizers, ["ru"]);
        assert_eq!(wanted(json!({"asr": ["all"]})).recognizers.len(), 2);
        assert!(wanted(json!({"speakers": true})).has_speakers);
        let silero = wanted(json!({"silero": true}));
        assert!(silero.has_silero && silero.voices == ["dmitri"]);
    }

    #[test]
    fn voices_of_both_engines() {
        let both = wanted(json!({"voice": ["denis", "xenia"]}));
        assert!(both.has_silero && both.voices == ["denis"]);
        let all = wanted(json!({"voice": ["all"]}));
        assert!(!all.has_silero && all.voices.len() == 4, "{all:?}");
        let full = wanted(json!({"full": true}));
        assert!(full.has_silero && full.has_speakers);
        assert_eq!((full.recognizers.len(), full.voices.len()), (2, 4));
    }
}
