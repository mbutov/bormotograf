//! `deliver МАШИНА`: помощник на другой машине (`--ssh`, #224) - ответ `{"helper": путь}`.
//!
//! Если на той машине стоит bormo (`uv tool install`) и его помощник совпадает с нужным по сумме,
//! берётся он. Иначе нужный помощник копируется в её каталог bormo (~/.cache/bormotograf/helper)
//! под именем с суммой: свой файл, если система та же, а нет - из пакета bormotograf-native этой
//! же версии с PyPI, скачанного один раз.

use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::{Value, json};

use crate::fetch::{self, DEFAULT_TIMEOUT, Failure, Hash, reply};
use crate::{USAGE, models, ssh};

const FOLDER: &str = "${XDG_CACHE_HOME:-$HOME/.cache}/bormotograf/helper";
/// Помощник bormo, поставленного на той машине `uv tool install`.
const INSTALLED: &str = "${XDG_DATA_HOME:-$HOME/.local/share}/uv/tools/bormotograf/lib/python3*/site-packages/bormotograf_native/bormotograf";
const PYPI: &str = "https://pypi.org";
/// Другой адрес вместо PyPI - для тестов.
const PYPI_VARIABLE: &str = "BORMOTOGRAF_PYPI";
const LIST_TIMEOUT: Duration = Duration::from_secs(30);
const IN_WHEEL: &str = "bormotograf_native/bormotograf";
const VERSION: &str = env!("CARGO_PKG_VERSION");

/// Команда `deliver`.
pub fn run(args: &[String]) -> Result<(), String> {
    let [host] = args else {
        return Err(USAGE.into());
    };
    fetch::exit_with_owner();
    reply(deliver(host).map(|path| json!({"helper": path})))
}

fn deliver(host: &str) -> Result<String, Failure> {
    let words = ssh::script(host, "uname -sm", Vec::new()).map_err(Failure::Refused)?;
    let binary = match words.split_whitespace().collect::<Vec<_>>()[..] {
        [system, machine] => binary_for(system, machine)?,
        _ => {
            return Err(Failure::Refused(format!(
                "--ssh {host}: не понял систему той машины: {:?}",
                words.trim()
            )));
        }
    };
    copy(host, binary).map_err(Failure::Refused)
}

/// Путь помощника на той машине; нет его там - скопировать.
fn copy(host: &str, binary: Vec<u8>) -> Result<String, String> {
    let sum = Hash::of(&binary);
    let target = format!("{FOLDER}/bormotograf-{}", &sum.text()[..16]);
    let listing =
        format!(r#"for f in "{target}" {INSTALLED}; do [ -x "$f" ] && sha256sum "$f"; done; true"#);
    let listing = ssh::script(host, &listing, Vec::new())?;
    let mut present = listing.lines().filter_map(|line| line.split_once("  "));
    if let Some((_, path)) = present.find(|(found, _)| *found == sum.text()) {
        return Ok(path.into());
    }
    eprintln!("# копирую помощник bormotograf на {host}");
    // временный файл - свой у каждой копии: две программы bormo копируют разом и чужой не трогают
    let copied = ssh::script(
        host,
        &format!(
            r#"d="{FOLDER}"; f="{target}"; t="$f.$$.tmp"; mkdir -p "$d" && cat > "$t" && chmod +x "$t" && mv "$t" "$f" && find "$d" -name "bormotograf-*" ! -name "${{f##*/}}*" -delete && echo "$f""#
        ),
        binary,
    )?;
    Ok(copied.trim().into())
}

/// Помощник для той системы (как её называет `uname`): этот же файл или из пакета с PyPI.
fn binary_for(system: &str, machine: &str) -> Result<Vec<u8>, Failure> {
    let own_system = match std::env::consts::OS {
        "linux" => "Linux",
        "macos" => "Darwin",
        other => other,
    };
    let own_machine = match (own_system, std::env::consts::ARCH) {
        ("Darwin", "aarch64") => "arm64",
        (_, other) => other,
    };
    if (system, machine) == (own_system, own_machine) {
        let me = std::env::current_exe().and_then(std::fs::read);
        return me.map_err(|e| Failure::Refused(format!("--ssh: свой файл помощника: {e}")));
    }
    let tag = match (system, machine) {
        ("Linux", "x86_64") => "manylinux2014_x86_64",
        ("Linux", "aarch64") => "manylinux2014_aarch64",
        _ => {
            return Err(Failure::Refused(format!(
                "--ssh: на той машине {system} {machine}, ответы по ssh пока - только на Linux x86_64 и \
                 aarch64"
            )));
        }
    };
    from_wheel(tag)
}

/// Исполняемый файл из пакета bormotograf-native этой версии для платформы tag.
fn from_wheel(tag: &str) -> Result<Vec<u8>, Failure> {
    let cached = models::home()
        .join("helpers")
        .join(format!("{VERSION}-{tag}"))
        .join("bormotograf");
    if let Ok(binary) = std::fs::read(&cached) {
        return Ok(binary);
    }
    if models::offline() {
        return Err(Failure::Refused(format!(
            "--ssh: нет помощника bormotograf {VERSION} для {tag}, а HF_HUB_OFFLINE=1 запрещает сеть"
        )));
    }
    let binary = download(tag, &cached).map_err(Failure::Download)?;
    binary.ok_or_else(|| {
        Failure::Refused(format!(
            "--ssh: на PyPI нет помощника bormotograf-native {VERSION} для {tag}"
        ))
    })
}

fn download(tag: &str, cached: &Path) -> Result<Option<Vec<u8>>, String> {
    let folder = cached.parent().unwrap_or(Path::new("."));
    let disk = |e: std::io::Error| format!("{}: {e}", folder.display());
    std::fs::create_dir_all(folder).map_err(disk)?;
    let temporary = |name: &str| folder.join(format!("{name}.{}.tmp", std::process::id()));
    let (list, wheel, ready) = (temporary("list"), temporary("wheel"), temporary("ready"));
    let _cleanup = Cleanup([list.clone(), wheel.clone(), ready.clone()]);
    let pypi = std::env::var(PYPI_VARIABLE).unwrap_or(PYPI.into());
    let url = format!("{pypi}/pypi/bormotograf-native/{VERSION}/json");
    fetch::from_web(&url, &list, None, LIST_TIMEOUT)?;
    let list: Value = serde_json::from_slice(&std::fs::read(&list).map_err(disk)?)
        .map_err(|e| format!("{url}: {e}"))?;
    let Some((url, sum)) = wheel_of(&list, tag) else {
        return Ok(None);
    };
    eprintln!("скачиваю {url} - один раз");
    fetch::from_web(&url, &wheel, Some(sum), DEFAULT_TIMEOUT)?;
    let binary = unzip(&wheel).map_err(|e| format!("{url}: {e}"))?;
    std::fs::write(&ready, &binary).map_err(disk)?;
    std::fs::rename(&ready, cached).map_err(disk)?;
    Ok(Some(binary))
}

/// Адрес и сумма пакета для платформы tag в ответе PyPI.
fn wheel_of(list: &Value, tag: &str) -> Option<(String, Hash)> {
    let mut files = list["urls"].as_array()?.iter();
    let file = files.find(|file| {
        file["filename"]
            .as_str()
            .is_some_and(|name| name.contains(tag))
    })?;
    let sum = Hash::parse(file["digests"]["sha256"].as_str()?)?;
    Some((file["url"].as_str()?.into(), sum))
}

fn unzip(wheel: &Path) -> Result<Vec<u8>, String> {
    let file = std::fs::File::open(wheel).map_err(|e| e.to_string())?;
    let mut archive = zip::ZipArchive::new(file).map_err(|e| e.to_string())?;
    let mut packed = archive
        .by_name(IN_WHEEL)
        .map_err(|e| format!("{IN_WHEEL}: {e}"))?;
    let mut binary = Vec::new();
    std::io::copy(&mut packed, &mut binary).map_err(|e| e.to_string())?;
    Ok(binary)
}

/// Временные файлы, которых не останется ни при успехе, ни при отказе.
struct Cleanup([PathBuf; 3]);

impl Drop for Cleanup {
    fn drop(&mut self) {
        for path in &self.0 {
            let _ = std::fs::remove_file(path);
        }
    }
}
