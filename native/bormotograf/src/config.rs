//! Настройки пользователя: config.json - устройства по умолчанию, срок проверки новой версии.

use std::path::PathBuf;

use serde_json::{Map, Value};

use crate::disk::{self, Access};

/// Во всех системах - в ~/.config.
pub fn path() -> PathBuf {
    let base = std::env::var_os("XDG_CONFIG_HOME").filter(|path| !path.is_empty());
    base.map_or_else(
        || std::env::home_dir().unwrap_or_default().join(".config"),
        PathBuf::from,
    )
    .join("bormotograf")
    .join("config.json")
}

/// Настройки; файла нет или он испорчен - пустые.
pub fn load() -> Map<String, Value> {
    let text = std::fs::read_to_string(path()).unwrap_or_default();
    match serde_json::from_str(&text) {
        Ok(Value::Object(settings)) => settings,
        _ => Map::new(),
    }
}

/// Записать настройки целиком.
pub fn save(settings: &Map<String, Value>) -> Result<(), String> {
    let path = path();
    let failed = |e: std::io::Error| format!("{}: {e}", path.display());
    if let Some(folder) = path.parent() {
        std::fs::create_dir_all(folder).map_err(failed)?;
    }
    let text = serde_json::to_string_pretty(settings).map_err(|e| e.to_string())?;
    disk::write_whole(&path, &(text + "\n"), Access::Common).map_err(failed)
}
