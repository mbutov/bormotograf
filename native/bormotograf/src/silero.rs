//! Голоса Silero: модуль Python, который ими говорит, его пакеты и модели.
//!
//! `bormotograf silero PYTHON ПАКЕТЫ` - поставить и скачать всё, что им нужно; ПАКЕТЫ - каталог
//! пакетов этого Python, ответ - `{"model": ФАЙЛ}`. Первая установка torch - минуты, поэтому она
//! отдельно от запуска голоса. Пакеты добавляются в окружение bormo, сама программа не
//! переставляется: в Windows её файлы заняты. `bormo update` потом их сохраняет.

use std::path::Path;
use std::process::Stdio;

use serde_json::Value;

use crate::entry::{Entry, Python, metadata};
use crate::fetch::{self, Failure};
use crate::uv::{TORCH, TORCH_INDEX, Uv};
use crate::{models, terminal};

pub const VOICES: [&str; 5] = ["xenia", "baya", "kseniya", "aidar", "eugene"];
const MODULE: &str = "bormotograf.voice.silero";
const EXTRA: &str = "silero";

pub const NEEDS_PYTHON: &str = "голоса Silero говорят только в bormo, поставленном с Python: uv tool \
                            install --python 3.13 bormotograf";

/// Команда голоса без её параметров; пустая - Python нет.
pub fn program(entry: &Entry) -> Vec<String> {
    let python = entry.python.as_ref();
    python.map_or_else(Vec::new, |python| python.module(MODULE))
}

/// Python, которым говорит Silero.
pub fn python(entry: &Entry) -> Result<&Python, String> {
    entry.python.as_ref().ok_or_else(|| NEEDS_PYTHON.into())
}

/// Поставить и скачать всё для Python этого bormo.
pub fn prepare_for(entry: &Entry) -> Result<Value, Failure> {
    let python = python(entry).map_err(Failure::Refused)?;
    prepare(&python.program, &python.packages)
}

/// Команда `silero`.
pub fn run(args: &[String]) -> Result<(), String> {
    let [python, packages] = args else {
        return Err("silero: нужно PYTHON ПАКЕТЫ".into());
    };
    fetch::reply(prepare(Path::new(python), Path::new(packages)))
}

/// Поставить пакеты и скачать модели; ответ команды `model silero`.
fn prepare(python: &Path, packages: &Path) -> Result<Value, Failure> {
    install(python, packages).map_err(Failure::Refused)?;
    let model = models::get("silero", None)?;
    if models::get("stress", None)?.is_null() {
        terminal::note("# модели ударений нет, Silero ставит ударения сам");
    }
    Ok(model)
}

/// Поставить недостающие пакеты: ruaccent мог не стоять при torch от прежней версии.
fn install(python: &Path, packages: &Path) -> Result<(), String> {
    let missing = missing(packages)?;
    if missing.is_empty() {
        return Ok(());
    }
    let Some(uv) = Uv::find() else {
        return Err(format!(
            "для Silero нужны {}: {} -m pip install {} --extra-index-url {TORCH_INDEX}",
            missing.join(", "),
            python.display(),
            missing.join(" ")
        ));
    };
    if missing.iter().any(|package| module(package) == "torch") {
        terminal::note(
            "для Silero ставлю torch, один раз: скачать около 200 МБ, на диске около 800 МБ",
        );
    }
    let args = ["pip", "install", "--python", &python.to_string_lossy()].map(str::to_owned);
    let torch = TORCH.map(str::to_owned);
    let args: Vec<String> = args.into_iter().chain(missing).chain(torch).collect();
    let status = uv
        .command(&args)
        .stdin(Stdio::null())
        .stdout(std::io::stderr()) // в stdout - только ответ
        .status()
        .map_err(|e| format!("{}: {e}", uv.0.display()))?;
    if status.success() && self::missing(packages)?.is_empty() {
        return Ok(());
    }
    Err(format!(
        "не удалось поставить пакеты Silero (код {}), команда: {}",
        crate::process::code(status),
        uv.shown(&args)
    ))
}

/// Пакеты Silero, которых в окружении нет.
fn missing(packages: &Path) -> Result<Vec<String>, String> {
    let known = metadata(packages, "bormotograf").ok_or_else(|| {
        let packages = packages.display();
        format!("в {packages} нет сведений о пакете bormotograf: переустановите его")
    })?;
    let mut needed = requirements(&known);
    needed.retain(|package| !has(packages, module(package).as_str()));
    Ok(needed)
}

/// В окружении есть модуль Python.
pub fn has(packages: &Path, module: &str) -> bool {
    packages.join(module).is_dir() || packages.join(format!("{module}.py")).is_file()
}

/// Пакеты дополнения [silero] из сведений о bormotograf: версии - как в pyproject.toml.
fn requirements(metadata: &str) -> Vec<String> {
    let wanted = format!("extra==\"{EXTRA}\"");
    metadata
        .lines()
        .filter_map(|line| line.strip_prefix("Requires-Dist:")?.split_once(';'))
        .filter(|(_, marker)| {
            marker
                .replace('\'', "\"")
                .replace(' ', "")
                .contains(&wanted)
        })
        .map(|(package, _)| package.trim().to_owned())
        .collect()
}

/// Имя модуля пакета: "ruaccent>=2,<3" - ruaccent.
fn module(requirement: &str) -> String {
    let is_name = |c: &char| c.is_ascii_alphanumeric() || "_.-".contains(*c);
    let name: String = requirement.chars().take_while(is_name).collect();
    name.replace('-', "_").to_lowercase()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;

    #[test]
    fn only_missing_packages() {
        let packages = temp_dir("silero");
        assert!(missing(&packages).is_err());
        // помощник - другой пакет, а не другая версия bormotograf
        for (name, needs) in [
            (
                "bormotograf_native-1.0.0",
                "Requires-Dist: x; extra == \"silero\"\n",
            ),
            (
                "bormotograf-1.0.0",
                "Name: bormotograf\nRequires-Dist: numpy\nRequires-Dist: torch; extra == \"silero\"\n\
                 Requires-Dist: ruaccent<3,>=2.0.0; extra == 'silero'\nRequires-Dist: x; extra == 'test'\n",
            ),
        ] {
            let folder = packages.join(format!("{name}.dist-info"));
            std::fs::create_dir(&folder).unwrap();
            std::fs::write(folder.join("METADATA"), needs).unwrap();
        }
        assert_eq!(missing(&packages).unwrap(), ["torch", "ruaccent<3,>=2.0.0"]);
        std::fs::create_dir(packages.join("torch")).unwrap(); // от прежней версии
        assert_eq!(missing(&packages).unwrap(), ["ruaccent<3,>=2.0.0"]);
        std::fs::write(packages.join("ruaccent.py"), "").unwrap();
        assert!(missing(&packages).unwrap().is_empty());
        std::fs::remove_dir_all(packages).unwrap();
    }
}
