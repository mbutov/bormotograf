//! Вопросы `bormo record --setup`: ответы строками из терминала.

use std::io::{BufRead, Write};
use std::path::{Path, PathBuf};

const YES: [&str; 4] = ["y", "yes", "д", "да"];
/// т - n в русской раскладке.
const NO: [&str; 4] = ["n", "no", "т", "нет"];

/// Терминал: куда писать вопросы и откуда читать ответы.
pub struct Questions<R, W> {
    pub answers: R,
    pub shown: W,
}

/// Вариант ответа: значение и подпись.
pub type Choice<T> = (T, String);

impl<R: BufRead, W: Write> Questions<R, W> {
    pub fn say(&mut self, text: &str) {
        let _ = writeln!(self.shown, "{text}");
    }

    /// Ответ или default по Enter.
    fn ask(&mut self, prompt: &str, default: &str) -> Result<String, String> {
        let _ = write!(self.shown, "{prompt} [{default}]: ").and_then(|()| self.shown.flush());
        let mut answer = String::new();
        let read = self.answers.read_line(&mut answer);
        if read.map_err(|e| format!("ответ не прочитан: {e}"))? == 0 {
            return Err("настройка прервана".into()); // Ctrl+D
        }
        Ok(match answer.trim() {
            "" => default.to_owned(),
            answer => answer.to_owned(),
        })
    }

    /// Один из вариантов; по Enter - current, а без него первый.
    pub fn choose<T: PartialEq>(
        &mut self,
        title: &str,
        mut choices: Vec<Choice<T>>,
        current: &T,
    ) -> Result<T, String> {
        let known = choices.iter().position(|(value, _)| value == current);
        let default = known.unwrap_or(0) + 1;
        self.say(&format!("\n{title}"));
        for (at, (_, label)) in choices.iter().enumerate() {
            self.say(&format!("  {}) {label}", at + 1));
        }
        let number = self.number("номер", default, choices.len())?;
        Ok(choices.swap_remove(number - 1).0)
    }

    /// Число от 1 до max.
    pub fn number(&mut self, prompt: &str, default: usize, max: usize) -> Result<usize, String> {
        loop {
            let answer = self.ask(prompt, &default.to_string())?;
            match answer.parse() {
                Ok(number) if (1..=max).contains(&number) => return Ok(number),
                _ => self.say(&format!("  нужно число от 1 до {max}")),
            }
        }
    }

    pub fn yes(&mut self, prompt: &str, is_default: bool) -> Result<bool, String> {
        let default = if is_default { "y" } else { "n" };
        loop {
            let answer = self
                .ask(&format!("{prompt} (y/n)"), default)?
                .to_lowercase();
            match answer.as_str() {
                answer if YES.contains(&answer) => return Ok(true),
                answer if NO.contains(&answer) => return Ok(false),
                _ => self.say("  нужно y или n"),
            }
        }
    }

    /// Каталог для записей: Enter - сохранённый или обычный; другой должен уже быть.
    pub fn folder(&mut self, saved: Option<&Path>, usual: &Path) -> Result<PathBuf, String> {
        let mut offered = saved.unwrap_or(usual);
        loop {
            let answer = self.ask("\nКаталог для записей", &offered.to_string_lossy())?;
            let folder = std::path::absolute(from_home(&answer)).map_err(|e| e.to_string())?;
            // обычный каталог bormo создаст сам
            if folder == usual || folder.is_dir() {
                return Ok(folder);
            }
            self.say(&format!(
                "  нет каталога {}: создайте его или введите другой",
                folder.display()
            ));
            offered = usual;
        }
    }
}

/// Путь, где ~ - домашний каталог.
fn from_home(path: &str) -> PathBuf {
    match path.strip_prefix('~') {
        Some("") => std::env::home_dir().unwrap_or_default(),
        Some(rest) if rest.starts_with(['/', '\\']) => {
            std::env::home_dir().unwrap_or_default().join(&rest[1..])
        }
        _ => path.into(),
    }
}

#[cfg(test)]
pub mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;

    pub type Console<'a> = Questions<&'a [u8], Vec<u8>>;

    /// Терминал, в котором уже набраны ответы, по одному в строке.
    pub fn console(answers: &str) -> Console<'_> {
        Questions {
            answers: answers.as_bytes(),
            shown: Vec::new(),
        }
    }

    pub fn shown(console: &Console<'_>) -> String {
        String::from_utf8(console.shown.clone()).unwrap()
    }

    #[test]
    fn choice_by_number_and_enter() {
        let choices = || vec![('а', "первый".to_owned()), ('б', "второй".to_owned())];
        let chosen = |answers: &str, current| console(answers).choose("Что:", choices(), &current);
        assert_eq!(chosen("\n", 'б'), Ok('б'));
        assert_eq!(chosen("\n", 'я'), Ok('а'));
        assert_eq!(chosen("7\nдва\n2\n", 'а'), Ok('б'));
        assert_eq!(chosen("7\n", 'а'), Err("настройка прервана".into()));
    }

    #[test]
    fn yes_and_no() {
        let answer = |text: &str| console(text).yes("Писать?", true);
        for (text, expected) in [
            ("\n", true),
            ("Да\n", true),
            ("т\n", false),
            ("?\nn\n", false),
        ] {
            assert_eq!(answer(text), Ok(expected), "{text}");
        }
    }

    #[test]
    fn folder_asked_until_it_exists() {
        let home = temp_dir("folder");
        let usual = home.join("Videos"); // его ещё нет
        let calls = home.join("calls");
        std::fs::create_dir(&calls).unwrap();
        let ask = |answers: &str, saved: Option<&Path>| {
            let mut console = console(answers);
            let folder = console.folder(saved, &usual).unwrap();
            (folder, shown(&console).matches("нет каталога").count())
        };
        assert_eq!(ask("\n", None), (usual.clone(), 0));
        let missing = home.join("nope");
        let answers = format!("{}\n{}\n", missing.display(), calls.display());
        assert_eq!(ask(&answers, None), (calls.clone(), 1));
        // сохранённого каталога больше нет: предложить обычный
        assert_eq!(ask("\n\n", Some(&missing)), (usual.clone(), 1));
        std::fs::remove_dir_all(home).unwrap();
    }

    #[test]
    fn tilde_is_home() {
        let home = std::env::home_dir().unwrap();
        assert_eq!(from_home("~"), home);
        assert_eq!(from_home("~/calls"), home.join("calls"));
        assert_eq!(from_home("~u/calls"), Path::new("~u/calls"));
    }
}
