//! Непойманная ошибка команды: в errors.log каталога bormo и подсказка, как сообщить (#166).
//!
//! Записывается только место в коде: в самом сообщении мог оказаться текст фразы. Журнал читает
//! `bormo report`. Ошибки команд, которые ещё на Python, записывает команда
//! `bormotograf failure КОМАНДА`: трассировка - из stdin, ответ - путь журнала.

use std::io::Read;
use std::path::PathBuf;

use serde_json::{Value, json};

use crate::disk::{self, Access};
use crate::entry::Entry;
use crate::stream::now;
use crate::{clock, models, personal, platform, terminal};

/// Столько последних ошибок хранить.
const KEEP: usize = 20;

/// command - командная строка без текста и личного.
pub fn record_panics(version: &str, command: &str) {
    let (version, command) = (version.to_owned(), command.to_owned());
    let print = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |panic| {
        print(panic);
        let place = panic.location().map(ToString::to_string);
        let place = place.unwrap_or("неизвестно где".into());
        let trace = format!("помощник {}: {place}\n", env!("CARGO_PKG_VERSION"));
        let recorded = record(&entry(&version, &command, &trace));
        let recorded = recorded.map(|path| format!(" в {}", path.display()));
        terminal::note(&format!(
            "\nошибка bormo записана{}; сообщить разработчику - bormo report",
            recorded.unwrap_or_default()
        ));
    }));
}

/// Команда `failure`: ошибка команды на Python.
pub fn run(args: &[String]) -> Result<(), String> {
    let [command] = args else {
        return Err("failure: нужна КОМАНДА".into());
    };
    let mut trace = Vec::new();
    let read = std::io::stdin().read_to_end(&mut trace);
    read.map_err(|e| e.to_string())?;
    let trace = personal::redact(&String::from_utf8_lossy(&trace));
    let path = record(&entry(&Entry::load()?.version, command, &trace));
    println!("{}", path.map_err(|e| e.to_string())?.display());
    Ok(())
}

fn entry(version: &str, command: &str, trace: &str) -> Value {
    json!({"time": clock::stamp(now()), "version": version, "platform": platform::name(),
        "command": command, "traceback": trace})
}

fn path() -> PathBuf {
    models::home().join("errors.log")
}

/// Записанные ошибки, последняя - в конце.
pub fn known() -> Vec<Value> {
    let known = std::fs::read_to_string(path()).unwrap_or_default();
    let lines = known.lines().map(serde_json::from_str);
    lines.flatten().collect()
}

fn record(entry: &Value) -> std::io::Result<PathBuf> {
    std::fs::create_dir_all(models::home())?;
    let path = path();
    let known = std::fs::read_to_string(&path).unwrap_or_default();
    disk::write_whole(&path, &appended(&known, entry), Access::Common)?;
    Ok(path)
}

/// Журнал с новой записью; испорченные строки не хранить.
fn appended(known: &str, entry: &Value) -> String {
    let is_whole = |line: &&str| serde_json::from_str::<Value>(line).is_ok();
    let lines: Vec<&str> = known.lines().filter(is_whole).collect();
    let recent = &lines[lines.len().saturating_sub(KEEP - 1)..];
    let recent: String = recent.iter().map(|line| format!("{line}\n")).collect();
    format!("{recent}{entry}\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn last_errors_kept() {
        let mut log = "испорчено\n".to_owned();
        for number in 0..25 {
            log = appended(&log, &json!({"command": number}));
        }
        let lines: Vec<&str> = log.lines().collect();
        assert_eq!((lines.len(), lines[0]), (KEEP, r#"{"command":5}"#));
    }
}
