//! Откуда запущен bormo: его версия, программа, Python и пакеты рядом с ним (#236).
//!
//! Это знает только Python. Точка входа bormo (src/bormotograf/cli.py) и команды, которые ещё на нём,
//! кладут это в переменную BORMO_ENTRY.

use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use serde::Deserialize;
use sha1::Digest;

pub const VARIABLE: &str = "BORMO_ENTRY";
/// Цифр в отпечатке окружения.
const PRINT_DIGITS: usize = 12;

#[derive(Deserialize)]
pub struct Entry {
    /// Версия bormo.
    pub version: String,
    /// Программа bormo, которую запустил пользователь.
    pub program: PathBuf,
    /// Python с пакетом bormotograf.
    pub python: PathBuf,
    /// Каталог, где лежит пакет bormotograf; рядом с ним - остальные пакеты окружения.
    #[serde(default)]
    packages: PathBuf,
    /// Библиотека sherpa-onnx.
    library: Option<PathBuf>,
    /// Процесс, который запустил помощника: в Windows команда живёт не дольше него.
    #[cfg_attr(not(windows), allow(dead_code))]
    pid: Option<u32>,
}

impl Entry {
    pub fn load() -> Result<&'static Self, String> {
        static LOADED: OnceLock<Result<Entry, String>> = OnceLock::new();
        let loaded = LOADED.get_or_init(|| {
            let text = std::env::var(VARIABLE)
                .map_err(|_| format!("помощника запускает команда bormo: нет {VARIABLE}"))?;
            let entry: Self =
                serde_json::from_str(&text).map_err(|e| format!("{VARIABLE}: {e}"))?;
            #[cfg(windows)]
            if let Some(pid) = entry.pid {
                crate::win::leash::exit_with(pid);
            }
            Ok(entry)
        });
        loaded.as_ref().map_err(String::clone)
    }

    /// Библиотека sherpa-onnx: ею считают модели.
    pub fn library(&self) -> Result<&Path, String> {
        self.library.as_deref().ok_or_else(|| {
            "нет библиотеки sherpa-onnx (пакет sherpa-onnx-core): переустановите bormotograf".into()
        })
    }

    /// Команда: модуль bormo этим Python; -P - без текущего каталога в поиске модулей.
    pub fn module(&self, name: &str) -> Vec<String> {
        let python = self.python.to_string_lossy();
        [&python, "-P", "-m", name].map(str::to_owned).to_vec()
    }

    /// Версия bormo и отпечаток его окружения: после обновления или установки torch для Silero
    /// прежний фоновый процесс уступает место новому.
    pub fn runtime(&self) -> String {
        let mut names: Vec<String> = std::fs::read_dir(&self.packages)
            .into_iter()
            .flatten()
            .flatten()
            .map(|entry| entry.file_name().to_string_lossy().into_owned())
            .filter(|name| name.ends_with(".dist-info"))
            .collect();
        names.sort();
        let print: String = sha1::Sha1::digest(names.join(" "))
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect();
        format!("{} {}", self.version, &print[..PRINT_DIGITS])
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;

    #[test]
    fn runtime_changes_with_packages() {
        let packages = temp_dir("runtime");
        let text = serde_json::json!({"version": "1.2.3", "program": "bormo", "python": "py",
            "packages": packages});
        let entry: Entry = serde_json::from_value(text).unwrap();
        let empty = entry.runtime();
        assert_eq!(empty, "1.2.3 da39a3ee5e6b");
        std::fs::create_dir(packages.join("torch")).unwrap();
        assert_eq!(entry.runtime(), empty);
        std::fs::create_dir(packages.join("torch-2.9.dist-info")).unwrap();
        assert_ne!(entry.runtime(), empty);
        assert!(entry.library().is_err());
        assert_eq!(entry.module("a.b"), ["py", "-P", "-m", "a.b"]);
        std::fs::remove_dir_all(packages).unwrap();
    }
}
