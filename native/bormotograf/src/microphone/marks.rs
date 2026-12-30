//! Отметки "изменено нами": микрофон выключен (`say --mute-mic`) или громкость входа подстроена
//! (`--mic-gain system`). Процесс, который это сделал, упал - по отметке вернёт сторож фонового
//! процесса, `bormo stop` или следующий запуск.
//!
//! Отметка - файл `muted/<вид>-<номер процесса>.json` в каталоге bormo: микрофон и команда, которая
//! вернёт прежнее. Пока процесс жив, файл заперт им: запертое он вернёт сам.

use std::collections::HashMap;
use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{Mutex, PoisonError};
use std::time::{Duration, Instant};

use serde_json::{Map, Value, json};

use crate::process;

const FOLDER: &str = "muted";
/// Отметки прежних версий (до 0.23): все в одном файле, микрофон -> команда.
const OLD_FILE: &str = "muted.json";
/// Модуль Python, который возвращал микрофон в Windows и macOS в прежних версиях.
const OLD_MODULE: &str = "bormotograf.system.sysmute";
/// Команда возврата: ssh к выключенной машине отказывает за 10 с.
const TIMEOUT: Duration = Duration::from_secs(15);
/// Не вернулось - снова через столько: ноутбук для --ssh выключен, PulseAudio ещё не поднялся.
const RETRY: Duration = Duration::from_secs(60);

/// Что изменено.
#[derive(Clone, Copy)]
pub enum Kind {
    Mute,
    Volume,
}

impl Kind {
    fn name(self) -> &'static str {
        match self {
            Self::Mute => "mute",
            Self::Volume => "volume",
        }
    }
}

/// Отметка этого процесса; уронить - файл останется, чтобы микрофон вернул кто-то другой.
pub struct Mark {
    path: PathBuf,
    /// Файл заперт, пока открыт.
    _file: File,
}

impl Mark {
    /// Отметить, что микрофон mic изменён, а вернёт его команда back.
    pub fn new(kind: Kind, mic: &str, back: &[String]) -> Result<Self, String> {
        Self::kept(&crate::models::home(), kind, mic, back)
            .map_err(|e| format!("отметка в каталоге bormo: {e}"))
    }

    fn kept(home: &Path, kind: Kind, mic: &str, back: &[String]) -> std::io::Result<Self> {
        let folder = home.join(FOLDER);
        std::fs::create_dir_all(&folder)?;
        let path = folder.join(format!("{}-{}.json", kind.name(), std::process::id()));
        // под своим именем файл появляется уже запертым и дописанным
        let draft = path.with_extension("tmp");
        let mut file = File::create(&draft)?;
        file.lock()?;
        file.write_all(json!({"mic": mic, "back": back}).to_string().as_bytes())?;
        std::fs::rename(&draft, &path)?;
        Ok(Self { path, _file: file })
    }

    /// Прежнее возвращено.
    pub fn forget(self) {
        let _ = std::fs::remove_file(&self.path);
    }
}

/// Микрофон выключен нами на время ответа или не включён после сбоя.
pub fn is_muted(home: &Path) -> bool {
    let marks = std::fs::read_dir(home.join(FOLDER)).into_iter().flatten();
    marks.flatten().any(|mark| {
        let name = mark.file_name().to_string_lossy().into_owned();
        name.starts_with("mute-") && name.ends_with(".json")
    })
}

/// Возвращает то, что не вернули упавшие.
pub struct Restorer {
    folder: PathBuf,
    /// Не вернувшиеся: когда пробовали.
    failed: Mutex<HashMap<PathBuf, Instant>>,
}

impl Restorer {
    pub fn new(home: &Path) -> Self {
        let folder = home.join(FOLDER);
        adopt_old(home, &folder);
        Self {
            folder,
            failed: Mutex::default(),
        }
    }

    /// Вернуть по отметкам, чьих процессов больше нет; сколько вернулось. Недавно не вернувшееся
    /// ждёт следующего раза, причина - в say, один раз.
    pub fn sweep(&self, say: impl Fn(&str)) -> usize {
        let mut failed = self.failed.lock().unwrap_or_else(PoisonError::into_inner);
        let entries = std::fs::read_dir(&self.folder).into_iter().flatten();
        let mut restored = 0;
        for path in entries.flatten().map(|entry| entry.path()) {
            let recent = failed.get(&path).is_some_and(|at| at.elapsed() < RETRY);
            if recent || path.extension().is_none_or(|kind| kind != "json") {
                continue;
            }
            // заперта - хозяин жив; снял её сам, пока мы открывали, - файла по этому имени уже нет
            let Some(mut file) = orphan(&path) else {
                continue;
            };
            let mut text = String::new();
            let _ = file.read_to_string(&mut text);
            let mark: Value = serde_json::from_str(&text).unwrap_or_default();
            match process::run(&words(&mark["back"]), TIMEOUT) {
                Ok(()) => {
                    let _ = std::fs::remove_file(&path);
                    failed.remove(&path);
                    restored += 1;
                }
                Err(problem) => {
                    if failed.insert(path, Instant::now()).is_none() {
                        let mic = mark["mic"].as_str().unwrap_or("?");
                        say(&format!(
                            "не удалось вернуть микрофон ({mic}), отметка осталась до следующей \
                             попытки: {problem}"
                        ));
                    }
                }
            }
        }
        restored
    }
}

/// Отметка, чьего процесса больше нет, - запертой нами.
fn orphan(path: &Path) -> Option<File> {
    let file = OpenOptions::new().read(true).write(true).open(path).ok()?;
    file.try_lock().ok()?;
    path.exists().then_some(file)
}

/// Отметки прежней версии bormo: она упала или её обновили посреди фразы.
fn adopt_old(home: &Path, folder: &Path) {
    let old = home.join(OLD_FILE);
    let Ok(text) = std::fs::read_to_string(&old) else {
        return;
    };
    let marks: Map<String, Value> = serde_json::from_str(&text).unwrap_or_default();
    let adopted = marks.iter().enumerate().all(|(i, (mic, line))| {
        let (kind, mic) = match mic.strip_prefix("volume:") {
            Some(mic) => (Kind::Volume, mic),
            None => (Kind::Mute, mic.as_str()),
        };
        let mark = json!({"mic": mic, "back": modern(words(line))}).to_string();
        let path = folder.join(format!("{}-old-{i}.json", kind.name()));
        std::fs::create_dir_all(folder).is_ok() && std::fs::write(path, mark).is_ok()
    });
    if adopted {
        let _ = std::fs::remove_file(old);
    }
}

/// Команда прежней версии: модуля Python, который она запускала, больше нет, его параметры - те же,
/// что у `input`.
fn modern(line: Vec<String>) -> Vec<String> {
    let module = line.iter().position(|word| word == OLD_MODULE);
    match (module, std::env::current_exe()) {
        (Some(at), Ok(me)) => [me.to_string_lossy().into_owned(), "input".into()]
            .into_iter()
            .chain(line[at + 1..].iter().cloned())
            .collect(),
        _ => line,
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
    #[cfg(unix)]
    use crate::disk::tests::temp_dir;
    #[cfg(unix)]
    use std::cell::RefCell;

    #[test]
    fn words_of_command() {
        assert_eq!(words(&json!(["pactl", "0"])), ["pactl", "0"]);
        assert!(words(&json!(["pactl", 0])).is_empty());
        assert!(words(&json!("pactl")).is_empty());
    }

    #[test]
    fn old_python_module_replaced() {
        let line = ["python", "-P", "-m", OLD_MODULE, "volume", "42", "0.4"].map(str::to_owned);
        let line = modern(line.to_vec());
        assert_eq!(line[1..], ["input", "volume", "42", "0.4"]);
        let pactl = ["pactl", "set-source-mute", "x", "0"].map(str::to_owned);
        assert_eq!(modern(pactl.to_vec()), pactl);
    }

    #[cfg(unix)]
    fn shell(script: &str) -> Vec<String> {
        ["/bin/sh", "-c", script].map(str::to_owned).to_vec()
    }

    #[cfg(unix)]
    #[test]
    fn owner_alive_then_gone() {
        let home = temp_dir("marks");
        let done = home.join("done");
        let back = shell(&format!("touch '{}'", done.display()));
        let restorer = Restorer::new(&home);
        let sweep = || restorer.sweep(|text| panic!("{text}"));
        assert_eq!(sweep(), 0); // каталога отметок ещё нет

        let mark = Mark::kept(&home, Kind::Mute, "local:x", &back).unwrap();
        assert_eq!(sweep(), 0); // хозяин жив - вернёт сам
        assert!(!done.exists());
        drop(mark); // упал
        // процесс, который в этот миг запускает соседний тест, до exec держит копию замка отметки
        let mut tries = 0..100;
        while sweep() == 0 && tries.next().is_some() {
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
        assert!(done.exists());
        assert_eq!(home.join(FOLDER).read_dir().unwrap().count(), 0);

        Mark::kept(&home, Kind::Volume, "local:x", &back)
            .unwrap()
            .forget();
        assert_eq!(sweep(), 0); // вернул сам
        std::fs::remove_dir_all(home).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn old_marks_adopted_and_failure_said_once() {
        let home = temp_dir("old-marks");
        let old = json!({"laptop:a": shell("echo 'нет связи' >&2; exit 255"),
            "volume:local:b": shell("exit 0")});
        std::fs::write(home.join(OLD_FILE), old.to_string()).unwrap();
        let restorer = Restorer::new(&home);
        assert!(!home.join(OLD_FILE).exists());
        let said = RefCell::new(Vec::new());
        let sweep = || restorer.sweep(|text| said.borrow_mut().push(text.to_owned()));
        assert_eq!((sweep(), sweep()), (1, 0));
        let said = said.take();
        assert_eq!(said.len(), 1);
        assert!(said[0].contains("(laptop:a)") && said[0].ends_with("код 255: нет связи"));
        let left: Vec<_> = home.join(FOLDER).read_dir().unwrap().flatten().collect();
        assert_eq!(left.len(), 1);
        assert_eq!(left[0].file_name(), "mute-old-0.json");
        std::fs::remove_dir_all(home).unwrap();
    }
}
