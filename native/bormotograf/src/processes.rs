//! Процессы bormo среди всех процессов этого пользователя (#116, #140).
//!
//! Процесс bormo узнаётся по программе: `bormo` и `bormotograf` (сам помощник, скрипт в Linux,
//! лаунчер `.exe` в Windows), Python со скриптом bormo или bormotograf или с `-m bormotograf.*`.

#[cfg_attr(target_os = "linux", path = "processes/linux.rs")]
#[cfg_attr(target_os = "macos", path = "processes/macos.rs")]
#[cfg_attr(windows, path = "processes/windows.rs")]
mod listing;

const NAMES: [&str; 2] = ["bormo", "bormotograf"];
/// Параметры Python со значением отдельным словом.
const PYTHON_ARG_OPTIONS: [&str; 2] = ["-X", "-W"];

/// Процесс этого пользователя.
#[derive(Clone, Debug, PartialEq)]
pub struct Process {
    pub pid: u32,
    pub parent: u32,
    /// Программа: имя или путь.
    pub program: String,
    /// Командная строка по словам, первое - сама программа.
    pub words: Vec<String>,
}

/// Процессы этого пользователя.
pub fn list() -> Result<Vec<Process>, String> {
    listing::list()
}

/// Процесс с номером pid - bormo, а не чужой, которому номер достался после умершей записи (#140).
/// Не удалось узнать - считать, что bormo: лучше переспросить, чем затереть идущую запись.
pub fn is_bormo_running(pid: u32) -> bool {
    match list() {
        Ok(found) => found.iter().any(|p| p.pid == pid && p.is_bormo()),
        Err(_) => true,
    }
}

impl Process {
    pub fn line(&self) -> String {
        self.words.join(" ")
    }

    /// Процесс bormo: по программе, а у Python - по скрипту или модулю -m.
    pub fn is_bormo(&self) -> bool {
        let name = name(&self.program);
        NAMES.contains(&name.as_str())
            || name.starts_with("python") && self.command_words().is_some()
    }

    /// bormo mcp: команда mcp - первое слово после программы, а не слово где угодно (`say ... mcp`).
    pub fn is_mcp(&self) -> bool {
        let words = self.command_words().unwrap_or_default();
        words.iter().find(|word| !word.starts_with('-')) == Some(&"mcp".to_owned())
    }

    /// Слова после программы bormo; None - процесс не bormo.
    fn command_words(&self) -> Option<&[String]> {
        let words = &self.words;
        let at = if name(&self.program).starts_with("python") {
            python_target(words)?
        } else {
            words
                .iter()
                .position(|word| NAMES.contains(&name(word).as_str()))?
        };
        words.get(at + 1..)
    }
}

/// Имя программы без каталога и .exe, строчными.
fn name(program: &str) -> String {
    let name = program.rsplit(['/', '\\']).next().unwrap_or_default();
    let name = name.to_lowercase();
    name.strip_suffix(".exe").unwrap_or(&name).to_owned()
}

/// Номер слова, которым Python запускает bormo: скрипта или модуля после -m; None - запускает не его.
///
/// Смотрит только скрипт и -m, а не все слова: путь на /bormotograf среди аргументов чужой
/// программы (pytest, http.server --directory) - не bormo (#130).
fn python_target(words: &[String]) -> Option<usize> {
    let is_module = |name: &str| {
        let name = name.to_lowercase();
        name == "bormotograf" || name.starts_with("bormotograf.")
    };
    let mut at = 1; // words[0] - сам Python
    while let Some(word) = words.get(at) {
        match word.as_str() {
            "-m" => return words.get(at + 1).filter(|m| is_module(m)).map(|_| at + 1),
            word if word.starts_with("-c") => return None,
            word if PYTHON_ARG_OPTIONS.contains(&word) => at += 2,
            word if word.starts_with("-m") => return is_module(&word[2..]).then_some(at),
            word if word.starts_with('-') => at += 1,
            script => return NAMES.contains(&name(script).as_str()).then_some(at),
        }
    }
    None
}

#[cfg(test)]
pub mod tests {
    use super::*;

    pub fn process(pid: u32, parent: u32, program: &str, line: &str) -> Process {
        Process {
            pid,
            parent,
            program: program.into(),
            words: line.split('|').map(str::to_owned).collect(),
        }
    }

    const APP: &str = "/Users/u/Library/Application Support/bormotograf/Бормотограф.app/Contents/MacOS/bormotograf";

    #[test]
    fn bormo_processes() {
        let hosted = format!("{APP}|host|--|/venv/bormotograf|supervise|--home|/h");
        for (program, line) in [
            ("bormo", "/usr/bin/python3|/home/u/.local/bin/bormo|chat"), // Linux: comm скрипта
            ("python3", "/usr/bin/python3|-m|bormotograf.cli|--idle|30"),
            (
                "/opt/homebrew/Python.app/Contents/MacOS/Python",
                "python3.13|/Users/u/.local/bin/bormo|live|-o|x.txt",
            ),
            (
                "python.exe",
                r"C:\venv\Scripts\python.exe|C:\venv\Scripts\bormo.exe|chat",
            ),
            ("bormo.exe", r"C:\Users\u\.local\bin\bormo.exe|record"),
            (APP, hosted.as_str()),
            ("bormotograf", "bormo|record"),
            ("bormotograf.exe", r"C:\venv\bormotograf.exe|mic|--aec"),
            (
                "python3",
                "/usr/bin/python3|/home/u/.local/bin/bormotograf|serve",
            ),
            // путь с пробелом (#130)
            ("python", "/home/John Smith/bin/python|-m|bormotograf.cli"),
            ("python3", "python3|/Users/John Smith/.local/bin/bormo|chat"),
            // параметры Python перед скриптом
            (
                "python3",
                "python3|-u|-X|utf8|/home/u/.local/bin/bormo|chat",
            ),
            ("python3", "python3|-I|-W|ignore|-m|bormotograf.cli"),
            ("python3", "python3|-mbormotograf.cli"),
        ] {
            assert!(process(1, 0, program, line).is_bormo(), "{line}");
        }
    }

    #[test]
    fn other_processes() {
        for (program, line) in [
            ("git", "git|commit|-m|fix bormo stop"),
            ("vim", "vim|bormo"),
            ("python3", "python3|/tmp/aec_bench.py"),
            ("python3", "python3|-m|pytest|tests/test_bormotograf.py"),
            ("bash", "bash|-c|bormo say привет"),
            ("cargo", "cargo|build|-p|bormotograf"),
            // путь на /bormotograf или /bormo среди аргументов чужой программы (#130)
            ("python3", "python3|-m|pytest|/home/u/src/bormotograf"),
            ("python3", "python3|-m|http.server|--directory|/srv/bormo"),
            ("python3", "python3|tool.py|/home/u/bormotograf"),
            ("python3", "python3|-c|import bormotograf|/x/bormo"),
            ("python3", "python3|-m|bormotograf-x"),
            ("python3", "python3"),
        ] {
            assert!(!process(1, 0, program, line).is_bormo(), "{line}");
        }
    }

    #[test]
    fn mcp_is_the_command() {
        for (program, line) in [
            ("bormotograf", "bormo|mcp"),
            ("bormo", "python3|/home/u/.local/bin/bormo|mcp"),
            ("bormo.exe", r"C:\Users\u\.local\bin\bormo.exe|mcp"),
            ("python3", "python3|-m|bormotograf|mcp"),
            ("python3", "python3|-P|-m|bormotograf.handlers|mcp|{}"),
        ] {
            assert!(process(1, 0, program, line).is_mcp(), "{line}");
        }
        for line in ["bormo|say|слово|mcp", "bormo|chat|-o|mcp", "bormo"] {
            assert!(!process(1, 0, "bormotograf", line).is_mcp(), "{line}");
        }
    }

    #[test]
    fn running_processes_listed() {
        let found = list().unwrap();
        let me = found.iter().find(|p| p.pid == std::process::id()).unwrap();
        // имя программы тестов начинается с имени помощника: bormotograf-<хеш>
        assert!(name(&me.words[0]).starts_with("bormotograf-"), "{me:?}");
        assert!(found.iter().any(|p| p.pid == me.parent), "{me:?}");
        assert!(!is_bormo_running(std::process::id()));
    }
}
