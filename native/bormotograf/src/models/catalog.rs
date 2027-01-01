//! Каталог моделей bormo: откуда берётся каждая и какой должна быть.
//!
//! Версии закреплены: модели с Hugging Face - коммитом репозитория, остальные файлы - суммой.
//! Подменённый или перезалитый файл - ошибка, а не молча другая модель: Silero TTS - pickle,
//! загрузка подменённого выполнила бы чужой код.
//!
//! Сам каталог - catalog.json. `BORMOTOGRAF_CATALOG=ФАЙЛ` - другой, для тестов.

use std::collections::BTreeMap;

use serde::Deserialize;

const BUILT_IN: &str = include_str!("catalog.json");
const OVERRIDE: &str = "BORMOTOGRAF_CATALOG";

/// Файлы репозитория Hugging Face; `каталог/**` - каталог целиком.
#[derive(Clone, Deserialize)]
pub struct HubModel {
    /// Имя модели в каталоге bormo: туда её складывали прежние версии и складывает запасной источник.
    pub name: String,
    pub repo: String,
    pub revision: String,
    pub files: Vec<String>,
}

/// Файл не с Hugging Face.
#[derive(Deserialize)]
pub struct WebFile {
    pub name: String,
    pub url: String,
    pub sha256: String,
}

/// Модель из нескольких файлов и её архив на GitHub - запасной источник.
#[derive(Deserialize)]
pub struct Packed {
    pub hub: HubModel,
    pub archive: WebFile,
}

/// Модель из одного файла и он же на GitHub.
#[derive(Deserialize)]
pub struct Single {
    pub hub: HubModel,
    pub file: WebFile,
}

#[derive(Deserialize)]
#[serde(tag = "format", rename_all = "lowercase")]
pub enum Voice {
    /// Голос в сборке sherpa-onnx, со своим словарём espeak-ng.
    Sherpa(Packed),
    /// Голос Piper 1.5 из репозитория Piper: в формат sherpa-onnx переводит piper.rs.
    Piper {
        hub: HubModel,
        /// Модель, её настройки и описание с лицензией, в том же порядке, что в hub.
        github: [WebFile; 3],
    },
}

#[derive(Deserialize)]
pub struct Catalog {
    pub asr: BTreeMap<String, Packed>,
    pub voices: BTreeMap<String, Voice>,
    /// Словарь произношения espeak-ng для голосов Piper 1.5.
    pub espeak: Packed,
    /// Отпечатки голоса.
    pub speakers: Single,
    /// Ударения для Silero; запасного источника нет: без них Silero ставит ударения сам.
    pub stress: HubModel,
    /// Детектор речи: этой версии на Hugging Face нет, а пороги подобраны под неё.
    pub vad: WebFile,
    pub silero: WebFile,
    /// Пакеты с библиотекой sherpa-onnx, по системе и процессору ("linux-x86_64"): те же, что в
    /// uv.lock. Программе без Python больше неоткуда её взять (#237).
    #[serde(default)]
    pub library: BTreeMap<String, WebFile>,
}

impl Voice {
    pub fn hub(&self) -> &HubModel {
        match self {
            Self::Sherpa(packed) => &packed.hub,
            Self::Piper { hub, .. } => hub,
        }
    }
}

impl Catalog {
    pub fn load() -> Result<Self, String> {
        let text = match std::env::var_os(OVERRIDE) {
            Some(path) => std::fs::read_to_string(&path)
                .map_err(|e| format!("{OVERRIDE}={}: {e}", path.display()))?,
            None => BUILT_IN.into(),
        };
        serde_json::from_str(&text).map_err(|e| format!("каталог моделей: {e}"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::fetch::Hash;

    #[test]
    fn built_in_is_pinned() {
        let catalog: Catalog = serde_json::from_str(BUILT_IN).unwrap();
        let mut hubs = vec![&catalog.espeak.hub, &catalog.speakers.hub, &catalog.stress];
        let mut files = vec![
            &catalog.espeak.archive,
            &catalog.speakers.file,
            &catalog.vad,
            &catalog.silero,
        ];
        files.extend(catalog.library.values());
        for model in catalog.asr.values() {
            hubs.push(&model.hub);
            files.push(&model.archive);
        }
        for voice in catalog.voices.values() {
            hubs.push(voice.hub());
            match voice {
                Voice::Sherpa(packed) => files.push(&packed.archive),
                Voice::Piper { hub, github } => {
                    files.extend(github);
                    assert_eq!(hub.files.len(), github.len());
                }
            }
        }
        for hub in hubs {
            assert_eq!(hub.revision.len(), 40, "{}: коммит, а не ветка", hub.name);
        }
        for file in files {
            let sum = Hash::parse(&file.sha256);
            assert!(matches!(sum, Some(Hash::Sha256(_))), "{}", file.name);
            assert!(file.url.starts_with("https://"), "{}", file.name);
        }
    }
}
