//! Где лежат модели: каталог bormo и общий кэш Hugging Face.
//!
//! Кэш, зеркало и работа без сети задаются теми же переменными, что у huggingface_hub.

use std::path::{Path, PathBuf};

use super::catalog::HubModel;

const YES: [&str; 4] = ["1", "on", "yes", "true"];
/// Каталог `каталог/**` готов, только если в нём есть эти файлы: загрузку могли прервать на середине.
const REQUIRED_IN: [(&str, &[&str]); 1] = [(
    "espeak-ng-data",
    &[
        "phondata",
        "phonindex",
        "phontab",
        "intonations",
        "ru_dict",
        "en_dict",
        "lang",
        "voices",
    ],
)];

/// Непустая переменная окружения.
fn variable(name: &str) -> Option<String> {
    std::env::var(name).ok().filter(|value| !value.is_empty())
}

fn user_home() -> PathBuf {
    std::env::home_dir().unwrap_or_default()
}

/// Каталог кэшей пользователя: XDG_CACHE_HOME или ~/.cache.
fn user_cache() -> PathBuf {
    variable("XDG_CACHE_HOME").map_or_else(|| user_home().join(".cache"), PathBuf::from)
}

/// Каталог bormo: BORMO_MODELS, иначе bormotograf среди кэшей пользователя.
pub fn home() -> PathBuf {
    if let Some(path) = variable("BORMO_MODELS") {
        return path.into();
    }
    let parent = match variable("LOCALAPPDATA") {
        Some(local) if cfg!(windows) => local.into(),
        _ if cfg!(windows) => user_home(),
        _ => user_cache(),
    };
    parent.join("bormotograf")
}

/// Общий кэш моделей Hugging Face.
pub fn hub_cache() -> PathBuf {
    let given = variable("HF_HUB_CACHE").or_else(|| variable("HUGGINGFACE_HUB_CACHE"));
    if let Some(path) = given {
        return expanded(&path);
    }
    match variable("HF_HOME") {
        Some(path) => expanded(&path).join("hub"),
        None => user_cache().join("huggingface").join("hub"),
    }
}

/// HF_HUB_OFFLINE=1: не обращаться к сети ни за чем, брать только скачанное.
pub fn offline() -> bool {
    ["HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"]
        .iter()
        .filter_map(|name| variable(name))
        .any(|value| YES.contains(&value.to_lowercase().as_str()))
}

/// Путь из переменной, как его понимает huggingface_hub: с `~` и `$ИМЯ`.
fn expanded(path: &str) -> PathBuf {
    let mut found = PathBuf::new();
    for (index, part) in Path::new(path).components().enumerate() {
        let text = part.as_os_str().to_string_lossy();
        let name = text
            .strip_prefix('$')
            .map(|name| name.trim_start_matches('{').trim_end_matches('}'));
        match name.and_then(variable) {
            Some(value) => found.push(value),
            None if index == 0 && text == "~" => found.push(user_home()),
            None => found.push(part),
        }
    }
    found
}

/// Каталог коммита репозитория в общем кэше; скачан ли он, не проверяется.
pub fn snapshot(model: &HubModel) -> PathBuf {
    hub_cache()
        .join(format!("models--{}", model.repo.replace('/', "--")))
        .join("snapshots")
        .join(&model.revision)
}

/// Все нужные файлы модели на месте; path - её каталог, а у модели из одного файла - и сам файл.
pub fn complete(path: &Path, model: &HubModel) -> bool {
    if path.is_file() {
        return path.file_name().is_some_and(|name| name == &*model.name);
    }
    model
        .files
        .iter()
        .all(|file| match file.strip_suffix("/**") {
            Some(folder) => folder_complete(&path.join(folder)),
            None => path.join(file).is_file(),
        })
}

/// Каталог по шаблону `каталог/**` скачан до конца.
pub fn folder_complete(path: &Path) -> bool {
    let required = REQUIRED_IN
        .iter()
        .find(|(name, _)| path.file_name().is_some_and(|found| found == *name))
        .map_or(&[][..], |(_, files)| files);
    path.is_dir() && required.iter().all(|file| path.join(file).exists())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;

    #[test]
    fn half_downloaded_folder_is_not_a_model() {
        let root = temp_dir("complete");
        let model = HubModel {
            name: "voice".into(),
            repo: "org/voice".into(),
            revision: "c0ffee".into(),
            files: vec!["voice.onnx".into(), "espeak-ng-data/**".into()],
        };
        let data = root.join("espeak-ng-data");
        std::fs::create_dir(&data).unwrap();
        std::fs::write(root.join("voice.onnx"), "x").unwrap();
        std::fs::write(data.join("phondata"), "x").unwrap();
        assert!(!complete(&root, &model));
        for name in REQUIRED_IN[0].1 {
            std::fs::write(data.join(name), "x").unwrap();
        }
        assert!(complete(&root, &model));
        std::fs::remove_file(root.join("voice.onnx")).unwrap();
        assert!(!complete(&root, &model));
        std::fs::remove_dir_all(&root).unwrap();
    }
}
