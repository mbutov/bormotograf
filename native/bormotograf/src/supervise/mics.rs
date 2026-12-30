//! Микрофоны, выключенные на время фразы (`say --mute-mic`), и громкость входа
//! (`--mic-gain system`): вернуть их, когда рабочий процесс упал.
//!
//! Команду, которая вернёт микрофон, рабочий процесс сообщает сторожу и пишет в
//! `muted.json` (system/mute.py): упадёт и сторож - вернёт следующий запуск.

use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::Duration;

use serde_json::{Map, Value};

use super::{log, process};
use crate::disk::{self, Access};

const TIMEOUT: Duration = Duration::from_secs(10);

pub struct Mics {
    /// Отметки, пережившие падение: микрофон -> команда.
    marks: PathBuf,
    /// То же от нынешнего рабочего процесса.
    muted: Mutex<Vec<(String, Vec<String>)>>,
}

impl Mics {
    pub fn new(home: &Path) -> Self {
        Self {
            marks: home.join("muted.json"),
            muted: Mutex::new(Vec::new()),
        }
    }

    /// Рабочий процесс выключил микрофон (command вернёт его) или уже включил (None).
    pub fn set(&self, mic: &str, command: Option<Vec<String>>) {
        let mut muted = super::lock(&self.muted);
        muted.retain(|(name, _)| name != mic);
        if let Some(command) = command.filter(|c| !c.is_empty()) {
            muted.push((mic.to_owned(), command));
        }
    }

    /// Рабочий процесс пропал: вернуть всё, что он не вернул.
    pub fn restore(&self) {
        let commands = std::mem::take(&mut *super::lock(&self.muted));
        for (_, command) in &commands {
            // не вышло - отметка в файле осталась, причину назовёт restore_marked
            let _ = process::run(command, TIMEOUT);
        }
        if !commands.is_empty() {
            log(&format!(
                "микрофонов включено после упавшего рабочего процесса: {}",
                commands.len()
            ));
        }
        self.restore_marked();
    }

    /// Вернуть микрофоны по отметкам, сколько вернулось. Не вернувшиеся ждут следующей попытки:
    /// ноутбук для --ssh выключен, PulseAudio ещё не поднялся.
    pub fn restore_marked(&self) -> usize {
        let mut restored = Vec::new();
        for (mic, line) in self.load() {
            match process::run(&words(&line), TIMEOUT) {
                Ok(()) => restored.push((mic, line)),
                Err(problem) => log(&format!(
                    "не удалось вернуть микрофон ({mic}), отметка осталась до следующей попытки: {problem}"
                )),
            }
        }
        if restored.is_empty() {
            return 0;
        }
        // команды идут секунды: за это время отметку могли сменить, такую - оставить
        let mut marks = self.load();
        for (mic, line) in &restored {
            if marks.get(mic) == Some(line) {
                marks.remove(mic);
            }
        }
        if let Err(e) = self.save(marks) {
            log(&format!("{}: {e}", self.marks.display()));
        }
        restored.len()
    }

    fn load(&self) -> Map<String, Value> {
        std::fs::read_to_string(&self.marks)
            .ok()
            .and_then(|text| serde_json::from_str(&text).ok())
            .unwrap_or_default()
    }

    fn save(&self, marks: Map<String, Value>) -> std::io::Result<()> {
        if marks.is_empty() {
            return std::fs::remove_file(&self.marks);
        }
        disk::write_whole(
            &self.marks,
            &Value::Object(marks).to_string(),
            Access::Common,
        )
    }
}

/// Команда из JSON: список строк, непонятное - пустая команда.
pub fn words(line: &Value) -> Vec<String> {
    let words = line.as_array().map(Vec::as_slice).unwrap_or_default();
    let strings = words.iter().map(|w| w.as_str().map(str::to_owned));
    strings.collect::<Option<_>>().unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn words_of_command() {
        assert_eq!(words(&json!(["pactl", "0"])), ["pactl", "0"]);
        assert!(words(&json!(["pactl", 0])).is_empty());
        assert!(words(&json!("pactl")).is_empty());
    }

    #[test]
    fn told_and_untold() {
        let mics = Mics::new(Path::new("нет-такого"));
        mics.set("a", Some(vec!["x".into()]));
        mics.set("a", Some(vec!["y".into()])); // новая команда вместо прежней
        mics.set("b", Some(vec!["z".into()]));
        mics.set("b", None);
        mics.set("c", Some(Vec::new()));
        assert_eq!(
            *mics.muted.lock().unwrap(),
            [("a".into(), vec!["y".into()])]
        );
    }

    #[cfg(unix)]
    #[test]
    fn changed_mark_stays() {
        let dir = crate::disk::tests::temp_dir("mics");
        let mics = Mics::new(&dir);
        let mark = |text: &str| std::fs::write(&mics.marks, text).unwrap();
        // команда сама меняет отметку: как remember() рабочего, пока она шла
        let changed = json!({"a": ["new"], "b": ["added"]}).to_string();
        let script = "printf %s \"$1\" > \"$2\"";
        let path = mics.marks.to_str().unwrap();
        let line = json!({"a": ["/bin/sh", "-c", script, "sh", changed, path]});
        mark(&line.to_string());
        assert_eq!(mics.restore_marked(), 1);
        assert_eq!(std::fs::read_to_string(&mics.marks).unwrap(), changed);
        mark(
            &json!({"a": ["/bin/sh", "-c", "exit 0"], "b": ["/bin/sh", "-c", "exit 255"]})
                .to_string(),
        );
        assert_eq!(mics.restore_marked(), 1);
        assert_eq!(mics.load().keys().collect::<Vec<_>>(), ["b"]);
        mark(&json!({"b": ["/bin/sh", "-c", "exit 0"]}).to_string());
        assert_eq!(mics.restore_marked(), 1);
        assert!(!mics.marks.exists());
        std::fs::remove_dir_all(dir).unwrap();
    }
}
