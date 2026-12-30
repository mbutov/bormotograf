//! Откуда запущен bormo: его версия, программа, Python и пакеты рядом с ним (#236).
//!
//! Это знает только Python. Точка входа bormo (src/bormotograf/cli.py) и команды, которые ещё на нём,
//! кладут это в переменную BORMO_ENTRY.

use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use serde::Deserialize;
use sha1::Digest;

pub const VARIABLE: &str = "BORMO_ENTRY";
/// Модуль Python - точка входа команды bormo.
pub const COMMAND_LINE: &str = "bormotograf.cli";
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
    /// Каталог пакета bormotograf: в нём скилл этой версии.
    #[serde(default)]
    pub package: PathBuf,
    /// Каталог пакетов его окружения.
    #[serde(default)]
    pub packages: PathBuf,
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

    /// Версия Python - из описания его окружения.
    pub fn python_version(&self) -> Option<String> {
        let environment = self.python.ancestors().nth(2)?;
        let config = std::fs::read_to_string(environment.join("pyvenv.cfg")).ok()?;
        let settings = config.lines().filter_map(|line| line.split_once('='));
        let mut named = settings.filter(|(name, _)| name.trim().starts_with("version"));
        named.next().map(|(_, version)| version.trim().to_owned())
    }

    /// Версия bormo и отпечаток его окружения: после обновления или установки torch для Silero
    /// прежний фоновый процесс уступает место новому.
    pub fn runtime(&self) -> String {
        let mut names = distributions(&self.packages);
        names.sort();
        let print: String = sha1::Sha1::digest(names.join(" "))
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect();
        format!("{} {}", self.version, &print[..PRINT_DIGITS])
    }
}

const INFO: &str = ".dist-info";

/// Каталоги сведений об установленных пакетах: "torch-2.9.0.dist-info".
fn distributions(packages: &Path) -> Vec<String> {
    let entries = std::fs::read_dir(packages).into_iter().flatten().flatten();
    entries
        .map(|entry| entry.file_name().to_string_lossy().into_owned())
        .filter(|name| name.ends_with(INFO))
        .collect()
}

/// Каталог сведений о пакете name и версия; имя - со знаком "_" вместо "-".
fn distribution(packages: &Path, name: &str) -> Option<(PathBuf, String)> {
    distributions(packages).into_iter().find_map(|found| {
        let (own, version) = found.strip_suffix(INFO)?.split_once('-')?;
        own.eq_ignore_ascii_case(name)
            .then(|| (packages.join(&found), version.to_owned()))
    })
}

/// Сведения о пакете: его METADATA.
pub fn metadata(packages: &Path, name: &str) -> Option<String> {
    let (folder, _) = distribution(packages, name)?;
    std::fs::read_to_string(folder.join("METADATA")).ok()
}

/// Версия установленного пакета.
pub fn version(packages: &Path, name: &str) -> Option<String> {
    distribution(packages, name).map(|(_, version)| version)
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
        assert_eq!(version(&packages, "torch").as_deref(), Some("2.9"));
        assert_eq!(version(&packages, "tor"), None);
        assert!(entry.library().is_err());
        assert_eq!(entry.module("a.b"), ["py", "-P", "-m", "a.b"]);
        std::fs::remove_dir_all(packages).unwrap();
    }
}
