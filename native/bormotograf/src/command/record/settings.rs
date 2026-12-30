//! Настройки записи: record.json рядом с config.json.

use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::config;
use crate::disk::{self, Access};

/// Устройство "как в bormo": по умолчанию или выбранное для всех команд.
pub const AUTO: &str = "auto";

/// Что записывать с экрана.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Video {
    /// Только звук.
    None,
    /// Весь рабочий стол одной картинкой.
    Desktop,
    /// Экраны из `screens`, каждый - своей дорожкой.
    Screens,
    /// Экраны, выбранные в окне системы.
    Wayland,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(default)]
pub struct Settings {
    /// Микрофон: id, `auto` или None - не записывать.
    pub mic: Option<String>,
    /// Выход, чей звук писать: id, `auto` или None - не записывать.
    pub speaker: Option<String>,
    /// Общая дорожка: микрофон и собеседники вместе.
    pub mix: bool,
    pub video: Video,
    pub screens: Vec<String>,
    pub fps: u32,
    /// Качество x264: меньше - лучше и больше файл.
    pub crf: u32,
    /// Каталог записей; None - каталог видео пользователя.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub dir: Option<PathBuf>,
    /// Ключ портала Wayland: с ним экраны берутся без вопроса.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub portal_token: Option<String>,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            mic: Some(AUTO.into()),
            speaker: Some(AUTO.into()),
            mix: true,
            video: Video::None,
            screens: Vec::new(),
            fps: 15,
            crf: 23,
            dir: None,
            portal_token: None,
        }
    }
}

pub fn path() -> PathBuf {
    config::path().with_file_name("record.json")
}

impl Settings {
    /// Сохранённые настройки; None - их ещё нет.
    pub fn load() -> Result<Option<Self>, String> {
        let path = path();
        match std::fs::read_to_string(&path) {
            Ok(text) => serde_json::from_str(&text).map(Some).map_err(|e| {
                format!(
                    "настройки записи испорчены, {}: {e}; задать заново - bormo record --setup",
                    path.display()
                )
            }),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
            Err(e) => Err(format!("{}: {}", path.display(), disk::reason(&path, &e))),
        }
    }

    pub fn save(&self) -> Result<(), String> {
        let path = path();
        let failed = |e: std::io::Error| format!("{}: {e}", path.display());
        let folder = path.parent().unwrap_or(Path::new("."));
        std::fs::create_dir_all(folder).map_err(failed)?;
        let text = serde_json::to_string_pretty(self).map_err(|e| e.to_string())?;
        // ключ портала - чужим не показывать
        disk::write_whole(&path, &(text + "\n"), Access::Owner).map_err(failed)
    }

    /// Каталог записей.
    pub fn folder(&self) -> PathBuf {
        self.dir.clone().unwrap_or_else(videos_dir)
    }
}

/// Каталог видео пользователя: в macOS ~/Movies, в Linux - из XDG, иначе ~/Videos.
pub fn videos_dir() -> PathBuf {
    let home = std::env::home_dir().unwrap_or_default();
    if cfg!(target_os = "macos") {
        return home.join("Movies");
    }
    let dirs = std::fs::read_to_string(home.join(".config/user-dirs.dirs"));
    named_dir(&dirs.unwrap_or_default(), &home).unwrap_or_else(|| home.join("Videos"))
}

/// Каталог видео из user-dirs.dirs.
fn named_dir(text: &str, home: &Path) -> Option<PathBuf> {
    let line = text
        .lines()
        .find_map(|line| line.strip_prefix("XDG_VIDEOS_DIR=\""))?;
    let folder = line.strip_suffix('"').filter(|folder| !folder.is_empty())?;
    Some(folder.replace("$HOME", &home.to_string_lossy()).into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn missing_keys_and_null() {
        let settings: Settings = serde_json::from_str(r#"{"mic": null, "fps": 5}"#).unwrap();
        assert_eq!((settings.mic, settings.fps), (None, 5));
        assert_eq!(settings.speaker.as_deref(), Some(AUTO));
        assert!(settings.mix);
        // лишние ключи - от другой версии bormo
        assert!(serde_json::from_str::<Settings>(r#"{"новое": 1, "video": "wayland"}"#).is_ok());
        assert!(serde_json::from_str::<Settings>(r#"{"video": "кино"}"#).is_err());
    }

    #[test]
    fn videos_from_xdg() {
        let home = Path::new("/home/u");
        let text = "# x\nXDG_MUSIC_DIR=\"$HOME/m\"\nXDG_VIDEOS_DIR=\"$HOME/Видео\"\n";
        assert_eq!(named_dir(text, home), Some("/home/u/Видео".into()));
        assert_eq!(named_dir("", home), None);
    }
}
