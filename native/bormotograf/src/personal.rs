//! Личное в том, что bormo показывает: пути - от "~", а в отчёте для разработчика нет ни имён, ни
//! машин, ни сказанного.

use std::path::{MAIN_SEPARATOR, Path, PathBuf};

use fancy_regex::{NoExpand, Regex};

use crate::disk;

/// Текст фраз в журнале фонового процесса (BORMO_DEBUG) - после этой метки, до конца строки.
pub const SAID: &str = "текст фразы: ";
/// Метки журналов прежних версий.
const OLD_SAID: [&str; 2] = ["отброшена: ", "подписчикам: "];
/// Имя пользователя короче не искать: слишком часто это часть слова.
const NAME_MIN: usize = 3;

pub fn home() -> PathBuf {
    std::env::home_dir().unwrap_or_default()
}

/// Путь, где ~ - домашний каталог.
pub fn from_home(path: &str) -> PathBuf {
    match path.strip_prefix('~') {
        Some("") => home(),
        Some(rest) if rest.starts_with(['/', '\\']) => home().join(&rest[1..]),
        _ => path.into(),
    }
}

/// Домашний каталог, как он назван и без ссылок (/home/u -> /mnt/hdd/home/u); длинный - раньше.
fn homes() -> Vec<String> {
    let home = home();
    let mut found = vec![
        disk::resolved(&home).display().to_string(),
        home.display().to_string(),
    ];
    found.sort_by_key(|home| std::cmp::Reverse(home.len()));
    found.dedup();
    found.retain(|home| home.len() > 1);
    found
}

/// Путь для вывода: домашний каталог - "~".
pub fn short_path(path: &Path) -> String {
    let text = path.display().to_string();
    let rest = homes().into_iter().find_map(|home| {
        let rest = text.strip_prefix(&home)?;
        (rest.is_empty() || rest.starts_with(MAIN_SEPARATOR)).then(|| rest.to_owned())
    });
    rest.map_or(text, |rest| format!("~{rest}"))
}

/// Имя пользователя в системе.
fn user() -> Option<String> {
    let names = ["LOGNAME", "USER", "LNAME", "USERNAME"];
    let name = names
        .iter()
        .find_map(|name| std::env::var(name).ok().filter(|name| !name.is_empty()));
    name.filter(|name| name.chars().count() >= NAME_MIN)
}

/// Убрать личное: домашний каталог, имя пользователя, машины, текст фраз.
pub fn redact(text: &str) -> String {
    let mut text = text.to_owned();
    for home in homes() {
        for home in [home.replace('\\', "/"), home.replace('/', "\\"), home] {
            text = text.replace(&home, "~");
        }
    }
    let patterns = [
        // имя и пароль в адресе
        (
            r"\b([a-zA-Z][\w+.-]*://)[^\s/@<>]+@[\w.-]+",
            "$1<...>@<host>",
        ),
        (r"\b[\w.-]+@[\w.-]+\b", "<host>"),
        (r"(# ssh )[^\s:]+:", "$1<host>:"),
    ];
    for (pattern, replacement) in patterns {
        if let Ok(pattern) = Regex::new(pattern) {
            text = pattern.replace_all(&text, replacement).into_owned();
        }
    }
    if let Some(user) = user() {
        text = without_word(&text, &user, "<user>");
    }
    text.split('\n')
        .map(without_said)
        .collect::<Vec<_>>()
        .join("\n")
}

fn without_word(text: &str, word: &str, replacement: &str) -> String {
    let pattern = format!(r"(?<!\w){}(?!\w)", fancy_regex::escape(word));
    match Regex::new(&pattern) {
        Ok(pattern) => pattern
            .replace_all(text, NoExpand(replacement))
            .into_owned(),
        Err(_) => text.replace(word, replacement),
    }
}

/// Строка журнала без текста фразы.
fn without_said(line: &str) -> String {
    let marks = OLD_SAID.into_iter().chain([SAID]);
    let said = marks.filter_map(|mark| Some(line.find(mark)? + mark.len()));
    match said.min() {
        Some(start) => format!("{}<текст>", &line[..start]),
        None => line.to_owned(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn home_hosts_and_phrases() {
        let home = home().display().to_string();
        let text = format!(
            "File \"{home}/.local/x.py\", line 1\n# ssh laptop: connection refused\n\
             ssh: connect to user@192.168.1.5 failed\n\
             # hub: mic: слова агента, отброшена: я предлагаю\n\
             # hub: out: фраза 3 отдана 1 подписчикам: {{None: 'секрет'}}\n\
             # hub: фраза 3 отдана 1, {SAID}[\"тайна\"]\n"
        );
        let clean = redact(&text);
        for leak in [&home, "laptop", "192.168", "предлагаю", "секрет", "тайна"]
        {
            assert!(!clean.contains(leak), "{leak}: {clean}");
        }
        assert!(clean.contains("\"~/.local/x.py\""), "{clean}");
        assert!(clean.contains("# ssh <host>: connection refused\n"));
        assert!(clean.contains("ssh: connect to <host> failed\n"));
        assert!(clean.contains("# hub: mic: слова агента, отброшена: <текст>\n"));
        assert!(clean.ends_with(&format!("{SAID}<текст>\n")), "{clean}");
    }

    #[test]
    fn address_without_password() {
        let clean = redact("зеркало https://ivan:pa55word@mirror.example.org/hf недоступно");
        assert_eq!(clean, "зеркало https://<...>@<host>/hf недоступно");
    }

    #[test]
    fn name_only_as_whole_word() {
        let clean = without_word("ivan, ivanov и /srv/ivan/x", "ivan", "<user>");
        assert_eq!(clean, "<user>, ivanov и /srv/<user>/x");
    }

    #[test]
    fn path_from_home() {
        assert_eq!(short_path(&home()), "~");
        let inner = home().join("a").join("b.txt");
        assert_eq!(
            short_path(&inner),
            format!("~{MAIN_SEPARATOR}a{MAIN_SEPARATOR}b.txt")
        );
        assert_eq!(short_path(Path::new("нет/b.txt")), "нет/b.txt");
    }

    #[test]
    fn tilde_is_home() {
        let home = home();
        assert_eq!(from_home("~"), home);
        assert_eq!(from_home("~/calls"), home.join("calls"));
        assert_eq!(from_home("~u/calls"), Path::new("~u/calls"));
    }
}
