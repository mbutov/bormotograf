//! Новая версия bormo: сказать о ней при запуске команды.
//!
//! Последнюю версию на PyPI узнаёт отдельный процесс (`bormotograf latest`) не чаще раза в срок и
//! записывает в update.json каталога bormo: команду проверка не задерживает, о новой версии скажет
//! следующая. Нет сети - следующая проверка тоже через срок. Срок - update_check_period в config.json
//! (`bormo update --check-period 12h|3d|2w|1m`, 0 - не проверять), BORMO_NO_UPDATE_CHECK=1 - не
//! проверять в этом запуске.

use std::io::IsTerminal;
use std::path::PathBuf;
use std::process::Stdio;
use std::time::Duration;

use serde_json::{Value, json};

use crate::disk::{self, Access, Temporary};
use crate::stream::now;
use crate::{config, fetch, models, own, process, terminal};

const CHANGES: &str = "https://mbutov.github.io/bormotograf/changes/";
const TIMEOUT: Duration = Duration::from_secs(10);
const HOUR_S: f64 = 3600.0;
const DAY_S: f64 = 24.0 * HOUR_S;
/// Вывод этих команд читает агент: в нём только фразы (#268).
const FOLLOWED: [&str; 2] = ["chat", "live"];
const YANKED: &str = "yanked";

/// Сказать о новой версии, если она известна, а давно не проверяли - проверить.
pub fn tell(installed: &str, command: &str) {
    if std::env::var_os("BORMO_NO_UPDATE_CHECK").is_some_and(|value| !value.is_empty()) {
        return;
    }
    let period_s = period();
    if period_s == 0.0 {
        return;
    }
    let (checked, latest) = known();
    if now() - checked >= period_s {
        check_apart();
    }
    let is_followed = FOLLOWED.contains(&command) && !std::io::stderr().is_terminal();
    if let Some(latest) = latest.filter(|latest| is_newer(latest, installed) && !is_followed) {
        terminal::note(&format!(
            "# доступна bormotograf {latest} (установлена {installed}), что нового - {CHANGES}\n\
             # обновить: bormo update, не проверять: bormo update --check-period 0"
        ));
    }
}

/// Срок проверки в секундах; испорченный - раз в сутки.
fn period() -> f64 {
    let settings = config::load();
    let given = settings.get("update_check_period").and_then(Value::as_str);
    given.and_then(period_seconds).unwrap_or(DAY_S)
}

/// "12h", "3d", "2w", "1m" (30 дней) или "0".
fn period_seconds(text: &str) -> Option<f64> {
    let text = text.trim().to_lowercase();
    if text == "0" {
        return Some(0.0);
    }
    let unit = match text.chars().last()? {
        'h' => HOUR_S,
        'd' => DAY_S,
        'w' => 7.0 * DAY_S,
        'm' => 30.0 * DAY_S,
        _ => return None,
    };
    let number = &text[..text.len() - 1];
    let is_plain = number.starts_with(|c: char| c.is_ascii_digit());
    let count: f64 = number.parse().ok().filter(|_| is_plain)?;
    Some(count * unit)
}

fn path() -> PathBuf {
    models::home().join("update.json")
}

/// Когда проверяли и последняя версия.
fn known() -> (f64, Option<String>) {
    let text = std::fs::read_to_string(path()).unwrap_or_default();
    let known: Value = serde_json::from_str(&text).unwrap_or_default();
    let latest = own::text_of(&known["latest"]);
    (known["checked"].as_f64().unwrap_or(0.0), latest)
}

/// Проверить отдельным процессом: он переживёт короткую команду.
fn check_apart() {
    let Ok(mut command) = process::command(&own::line(&["latest"])) else {
        return;
    };
    command
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    process::detach(&mut command);
    let _ = command.spawn(); // не вышло - проверит следующая команда
}

/// Команда `latest`: последняя выпущенная версия - в update.json.
pub fn refresh() -> Result<(), String> {
    let before = known().1;
    // нет сети - уже известную новую версию не забывать (#209), а повторить через срок
    let latest = published().ok().flatten().or(before);
    let text = json!({"checked": now(), "latest": latest}).to_string();
    std::fs::create_dir_all(models::home())
        .and_then(|()| disk::write_whole(&path(), &text, Access::Common))
        .map_err(|e| e.to_string())
}

fn published() -> Result<Option<String>, String> {
    let folder = Temporary::new()?;
    let answer = folder.join("answer.json");
    let url = format!("{}/pypi/bormotograf/json", fetch::pypi());
    fetch::from_web(&url, &answer, None, TIMEOUT)?;
    let text = std::fs::read_to_string(&answer).map_err(|e| e.to_string())?;
    let answer: Value = serde_json::from_str(&text).map_err(|e| e.to_string())?;
    Ok(newest(&answer))
}

/// Последняя из выпущенных версий X.Y.Z, без отозванных.
fn newest(answer: &Value) -> Option<String> {
    let releases = answer["releases"].as_object()?.iter();
    let released = releases.filter(|(_, files)| {
        let mut files = files.as_array().into_iter().flatten();
        files.any(|file| file[YANKED] != true)
    });
    let versions = released.filter_map(|(name, _)| Some((Version::parse(name)?, name)));
    let released = versions.filter(|(version, _)| version.is_release);
    released.max().map(|(_, name)| name.clone())
}

fn is_newer(latest: &str, installed: &str) -> bool {
    let versions = (Version::parse(latest), Version::parse(installed));
    matches!(versions, (Some(latest), Some(installed)) if latest > installed)
}

/// X.Y.Z или X.Y.Z.devN: такая старше X.Y.Z.
#[derive(Debug, PartialEq, PartialOrd, Eq, Ord)]
struct Version {
    numbers: [u32; 3],
    is_release: bool,
}

impl Version {
    fn parse(text: &str) -> Option<Self> {
        let mut parts = text.splitn(4, '.');
        let mut number = || parts.next()?.parse().ok();
        let numbers = [number()?, number()?, number()?];
        let is_release = match parts.next() {
            None => true,
            Some(rest) if rest.starts_with("dev") => false,
            Some(_) => return None,
        };
        Some(Self {
            numbers,
            is_release,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn newest_release() {
        let file = |yanked: bool| json!([{"yanked": yanked}]);
        let answer = json!({"releases": {"0.9.0": file(false), "0.10.0": file(false),
            "0.11.0": file(true), "0.12.0": [], "0.13.0.dev1": file(false), "1.0rc1": file(false)}});
        assert_eq!(newest(&answer).as_deref(), Some("0.10.0"));
        assert_eq!(newest(&json!({"releases": {}})), None);
        assert_eq!(newest(&json!({})), None);
    }

    #[test]
    fn versions_compared() {
        assert!(is_newer("0.10.0", "0.9.9"));
        assert!(is_newer("0.3.0", "0.3.0.dev0"));
        assert!(!is_newer("0.3.0.dev0", "0.3.0"));
        assert!(!is_newer("0.3.0", "0.3.0"));
        assert!(!is_newer("0.3.0", "неизвестна"));
    }

    #[test]
    fn periods() {
        assert_eq!(period_seconds("12h"), Some(12.0 * HOUR_S));
        assert_eq!(period_seconds(" 1.5D "), Some(1.5 * DAY_S));
        assert_eq!(period_seconds("1m"), Some(30.0 * DAY_S));
        assert_eq!(period_seconds("0"), Some(0.0));
        for wrong in ["", "d", "3", "-1d", "1y", "infd", "3д"] {
            assert_eq!(period_seconds(wrong), None, "{wrong}");
        }
    }
}
