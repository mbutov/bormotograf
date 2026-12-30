//! Командная строка для журнала ошибок: без текста фраз, имён, путей и машин (#166).

use std::path::Path;

use super::table::Arg;

const HIDDEN: &str = "<...>";
/// Самое длинное расширение файла: длиннее - уже не расширение, а часть имени.
const EXTENSION_CHARS: usize = 4;
/// Ключи, чьи значения не личные.
const SAFE: [&str; 8] = [
    "--asr",
    "--engine",
    "--speed",
    "--mic-gain",
    "--num-speakers",
    "--idle",
    "--examples",
    "--check-period",
];

pub struct Recorded {
    is_speech: bool,
    parts: Vec<String>,
}

impl Recorded {
    pub fn new(command: &str) -> Self {
        Self {
            is_speech: command == "say",
            parts: vec!["bormo".into(), command.into()],
        }
    }

    pub fn word(&mut self, word: &str) {
        self.parts.push(match extension(word) {
            _ if self.is_speech => "<текст>".into(),
            Some(extension) => format!("<файл .{extension}>"),
            None => HIDDEN.into(),
        });
    }

    pub fn option(&mut self, arg: &Arg) {
        self.parts.extend(arg.long.map(String::from));
    }

    /// Значения ключа; слова без ключа уже записаны как word.
    pub fn values(&mut self, arg: &Arg, values: &[String]) {
        let Some(long) = arg.long else { return };
        let is_safe = SAFE.contains(&long);
        for value in values {
            self.parts.push(if is_safe {
                value.clone()
            } else {
                HIDDEN.into()
            });
        }
    }

    pub fn line(self) -> String {
        self.parts.join(" ")
    }
}

fn extension(word: &str) -> Option<&str> {
    let found = Path::new(word).extension()?.to_str()?;
    let is_plain = found.chars().all(|c| c.is_ascii_alphanumeric());
    (is_plain && (1..=EXTENSION_CHARS).contains(&found.len())).then_some(found)
}
