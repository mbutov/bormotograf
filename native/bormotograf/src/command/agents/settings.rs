//! Настройки агентов в JSON: есть ли в них bormo и как его туда добавить.
//!
//! Прежний файл сохраняется в backups/ каталога bormo. Файл, который не читается как JSON, не
//! правится: пользователю - что добавить самому.

use std::path::Path;

use serde_json::{Map, Value, json};

use super::backup;
use crate::disk::{self, Access};
use crate::personal::short_path;

/// В section файла path есть name.
pub fn has(path: &Path, section: &str, name: &str) -> bool {
    let text = std::fs::read_to_string(path).unwrap_or_default();
    parsed(&plain(&text)).is_some_and(|settings| settings[section].get(name).is_some())
}

/// Содержимое файла настроек; пустой - пустые настройки, не JSON - None. BOM в начале, как
/// сохраняет Блокнот в Windows, - не помеха (#208).
fn parsed(text: &str) -> Option<Value> {
    let text = text.trim_start_matches('\u{feff}');
    match text.trim().is_empty() {
        true => Some(json!({})),
        false => serde_json::from_str(text).ok(),
    }
}

/// JSON без комментариев и запятых в конце списков (opencode.jsonc).
fn plain(text: &str) -> String {
    let mut kept = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(next) = rest.chars().next() {
        let length = match next {
            '"' => string(rest),
            '/' if rest.starts_with("//") => {
                rest = &rest[rest.find('\n').unwrap_or(rest.len())..];
                continue;
            }
            '/' if rest.starts_with("/*") => {
                rest = &rest[rest.find("*/").map_or(rest.len(), |end| end + 2)..];
                continue;
            }
            '}' | ']' => {
                let whole = kept.trim_end();
                kept.truncate(whole.strip_suffix(',').unwrap_or(whole).len());
                1
            }
            other => other.len_utf8(),
        };
        kept.push_str(&rest[..length]);
        rest = &rest[length..];
    }
    kept
}

/// Длина строки JSON вместе с кавычками.
fn string(text: &str) -> usize {
    let mut is_escaped = false;
    for (index, next) in text.char_indices().skip(1) {
        match next {
            '"' if !is_escaped => return index + 1,
            _ => is_escaped = next == '\\' && !is_escaped,
        }
    }
    text.len()
}

/// Добавить name в section файла path: что сделано или почему нет.
pub fn add(path: &Path, section: &str, name: &str, entry: Value) -> Result<String, String> {
    let place = short_path(path);
    let snippet = json!({section: {name: &entry}});
    let text = match std::fs::read_to_string(path) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
        Err(e) => return Err(format!("{place}: {}", disk::reason(path, &e))),
        Ok(text) => Some(text),
    };
    let Some(Value::Object(mut settings)) = parsed(text.as_deref().unwrap_or_default()) else {
        return Err(format!(
            "{place} не читается как JSON, не трогаю; добавьте сами: {snippet}"
        ));
    };
    let servers = settings
        .entry(section)
        .or_insert_with(|| Value::Object(Map::new()));
    let Some(servers) = servers.as_object_mut() else {
        return Err(format!(
            "в {place} {section} - не объект, не трогаю; добавьте: {snippet}"
        ));
    };
    servers.insert(name.into(), entry);
    let failed = |e: std::io::Error| format!("не записать {place}: {}", disk::reason(path, &e));
    let stem = path.file_stem().unwrap_or_default().to_string_lossy();
    let saved = text.map(|_| backup(path, &stem)).transpose();
    let saved = saved.map_err(failed)?;
    let settings = serde_json::to_string_pretty(&settings).map_err(|e| e.to_string())?;
    // ссылка (настройки в dotfiles) остаётся ссылкой, права - прежними: в этих файлах лежат ключи
    // других MCP-серверов (#208)
    let file = disk::resolved(path);
    let folder = path.parent().map_or(Ok(()), std::fs::create_dir_all);
    folder.map_err(failed)?;
    disk::write_whole(&file, &(settings + "\n"), Access::Same).map_err(failed)?;
    let saved = saved.map(|saved| format!(", прежний файл - {}", short_path(&saved)));
    Ok(format!(
        "зарегистрирован в {place}{}",
        saved.unwrap_or_default()
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn comments_and_commas_dropped() {
        let text = "{\n  // \"bormo\": здесь не считается\n  \"agent\": {\"bormo\": {}},\n  /* мои */\n\
                    \"url\": \"https://example.com/x,}\",\n  \"mcp\": {\"a\\\"//\": [1, 2,],},\n}\n";
        let found = parsed(&plain(text)).unwrap();
        assert_eq!(
            found,
            json!({"agent": {"bormo": {}}, "url": "https://example.com/x,}", "mcp": {"a\"//": [1, 2]}})
        );
        assert_eq!(plain("{\"незакрытая"), "{\"незакрытая");
        assert_eq!(plain("/* незакрытый"), "");
    }

    #[test]
    fn order_of_settings_kept() {
        let text = r#"{"theme":1,"mcpServers":{"b":{},"a":{}},"alpha":2}"#;
        assert_eq!(parsed(text).unwrap().to_string(), text);
        assert_eq!(parsed("\u{feff}{}"), Some(json!({})));
        assert_eq!(parsed(" \n"), Some(json!({})));
        assert_eq!(parsed("{ // комментарий\n}"), None);
    }
}
