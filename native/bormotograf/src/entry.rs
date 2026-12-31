//! Откуда запущен bormo: его версия, программа, библиотека и Python, если запустил он (#236, #237).
//!
//! Точка входа на Python (src/bormotograf/cli.py) кладёт это в переменную BORMO_ENTRY. Нет её -
//! программа `bormo` работает сама: версия - своя, библиотека - рядом с ней.

use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use serde::Deserialize;
use sha1::Digest;

use crate::disk;

pub const VARIABLE: &str = "BORMO_ENTRY";
/// Модуль Python - точка входа команды bormo.
const COMMAND_LINE: &str = "bormotograf.cli";
/// Цифр в отпечатке окружения.
const PRINT_DIGITS: usize = 12;
const LIBRARY: &str = if cfg!(windows) {
    "sherpa-onnx-c-api.dll"
} else if cfg!(target_os = "macos") {
    "libsherpa-onnx-c-api.dylib"
} else {
    "libsherpa-onnx-c-api.so"
};
/// Где у программы без Python библиотека, от её каталога: в архиве и в системном каталоге.
const LIBRARY_FOLDERS: [&str; 2] = ["lib", "../lib/bormotograf"];

#[derive(Deserialize)]
pub struct Entry {
    /// Версия bormo.
    pub version: String,
    /// Программа bormo, которую запустил пользователь.
    pub program: PathBuf,
    /// Python, который её запустил.
    #[serde(flatten)]
    pub python: Option<Python>,
    /// Библиотека sherpa-onnx.
    library: Option<PathBuf>,
    /// Процесс, который запустил помощника: в Windows команда живёт не дольше него.
    #[cfg_attr(not(windows), allow(dead_code))]
    pid: Option<u32>,
}

/// Python с пакетом bormotograf.
#[derive(Deserialize)]
pub struct Python {
    #[serde(rename = "python")]
    pub program: PathBuf,
    /// Каталог пакета bormotograf: в нём скилл этой версии.
    pub package: PathBuf,
    /// Каталог пакетов его окружения.
    pub packages: PathBuf,
}

impl Entry {
    pub fn load() -> Result<&'static Self, String> {
        static LOADED: OnceLock<Result<Entry, String>> = OnceLock::new();
        let loaded = LOADED.get_or_init(|| {
            let Ok(text) = std::env::var(VARIABLE) else {
                return Self::own();
            };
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

    /// Программа, запущенная без Python.
    fn own() -> Result<Self, String> {
        let program = PathBuf::from(crate::own::program());
        Ok(Self {
            version: env!("CARGO_PKG_VERSION").into(),
            library: library_near(&disk::resolved(&program)),
            program,
            python: None,
            pid: None,
        })
    }

    /// Библиотека sherpa-onnx: ею считают модели.
    pub fn library(&self) -> Result<&Path, String> {
        self.library.as_deref().ok_or_else(|| match self.python {
            Some(_) => "нет библиотеки sherpa-onnx (пакет sherpa-onnx-core): переустановите \
                        bormotograf"
                .into(),
            None => format!(
                "нет библиотеки sherpa-onnx: {LIBRARY} ожидалась в {}",
                library_places(&disk::resolved(&self.program))
                    .map(|place| place.display().to_string())
                    .join(" или ")
            ),
        })
    }

    /// Команда, которая запускает bormo ещё раз.
    pub fn command_line(&self) -> Vec<String> {
        match &self.python {
            Some(python) => python.module(COMMAND_LINE),
            None => vec![self.program.to_string_lossy().into_owned()],
        }
    }

    /// Версия bormo и отпечаток его окружения: после обновления или установки torch для Silero
    /// прежний фоновый процесс уступает место новому.
    pub fn runtime(&self) -> String {
        let made_of = match &self.python {
            Some(python) => {
                let mut names = distributions(&python.packages);
                names.sort();
                names.join(" ")
            }
            None => stamp(&self.program),
        };
        let print: String = sha1::Sha1::digest(made_of)
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect();
        format!("{} {}", self.version, &print[..PRINT_DIGITS])
    }
}

impl Python {
    /// Команда: модуль bormo этим Python; -P - без текущего каталога в поиске модулей.
    pub fn module(&self, name: &str) -> Vec<String> {
        let python = self.program.to_string_lossy();
        [&python, "-P", "-m", name].map(str::to_owned).to_vec()
    }

    /// Версия Python - из описания его окружения.
    pub fn version(&self) -> Option<String> {
        let environment = self.program.ancestors().nth(2)?;
        let config = std::fs::read_to_string(environment.join("pyvenv.cfg")).ok()?;
        let settings = config.lines().filter_map(|line| line.split_once('='));
        let mut named = settings.filter(|(name, _)| name.trim().starts_with("version"));
        named.next().map(|(_, version)| version.trim().to_owned())
    }
}

/// Каталоги, где ищется библиотека программы program (путь без ссылок).
fn library_places(program: &Path) -> [PathBuf; 2] {
    let folder = program.parent().unwrap_or(program);
    LIBRARY_FOLDERS.map(|place| match place.strip_prefix("../") {
        Some(beside) => folder.parent().unwrap_or(folder).join(beside),
        None => folder.join(place),
    })
}

fn library_near(program: &Path) -> Option<PathBuf> {
    let files = library_places(program).map(|place| place.join(LIBRARY));
    files.into_iter().find(|file| file.is_file())
}

/// Размер и время файла: у пересобранной программы той же версии они другие.
fn stamp(program: &Path) -> String {
    let changed = |about: &std::fs::Metadata| {
        let time = about.modified().ok()?;
        time.duration_since(std::time::UNIX_EPOCH).ok()
    };
    std::fs::metadata(program).map_or_else(
        |_| String::new(),
        |about| format!("{} {:?}", about.len(), changed(&about)),
    )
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
            "package": "p", "packages": packages});
        let entry: Entry = serde_json::from_value(text).unwrap();
        let empty = entry.runtime();
        assert_eq!(empty, "1.2.3 da39a3ee5e6b");
        std::fs::create_dir(packages.join("torch")).unwrap();
        assert_eq!(entry.runtime(), empty);
        std::fs::create_dir(packages.join("torch-2.9.dist-info")).unwrap();
        assert_ne!(entry.runtime(), empty);
        assert_eq!(version(&packages, "torch").as_deref(), Some("2.9"));
        assert_eq!(version(&packages, "tor"), None);
        assert!(entry.library().unwrap_err().contains("переустановите"));
        assert_eq!(entry.command_line(), ["py", "-P", "-m", "bormotograf.cli"]);
        std::fs::remove_dir_all(packages).unwrap();
    }

    #[test]
    fn library_next_to_program() {
        let folder = disk::resolved(&temp_dir("library"));
        let program = folder.join("bin").join("bormo");
        assert_eq!(library_near(&program), None);
        for place in ["lib/bormotograf", "bin/lib"] {
            let place = folder.join(place);
            std::fs::create_dir_all(&place).unwrap();
            std::fs::write(place.join(LIBRARY), "").unwrap();
            assert_eq!(library_near(&program), Some(place.join(LIBRARY)));
        }
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn rebuilt_program_is_another_runtime() {
        let folder = temp_dir("stamp");
        let program = folder.join("bormo");
        std::fs::write(&program, "1").unwrap();
        let entry = Entry {
            version: "1.2.3".into(),
            program: program.clone(),
            python: None,
            library: None,
            pid: None,
        };
        let before = entry.runtime();
        assert_eq!(entry.runtime(), before);
        std::fs::write(&program, "22").unwrap();
        assert_ne!(entry.runtime(), before);
        assert!(entry.library().unwrap_err().contains(LIBRARY));
        assert_eq!(entry.command_line(), [program.to_string_lossy()]);
        std::fs::remove_dir_all(folder).unwrap();
    }
}
