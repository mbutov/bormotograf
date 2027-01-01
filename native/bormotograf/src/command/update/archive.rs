//! Обновление программы, поставленной из архива: архив выпуска с GitHub, сверка суммы, проба
//! запуском и замена файла на месте (#237).
//!
//! Готовится новая программа рядом с прежней: замена - переименование, и недокачанной или чужой
//! программы на её месте не бывает. Windows не даёт заменить работающий файл, но даёт
//! переименовать его: прежний отходит в сторону, убирает его следующий запуск (sweep).

use std::fs::File;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Duration;

use super::install::{Following, follow};
use super::{PACKAGE, RELEASES};
use crate::client::shared;
use crate::command::agents::skill::Packaged;
use crate::entry::VARIABLE;
use crate::fetch::{self, Hash};
use crate::models::{self, Staging};
use crate::version::Version;
use crate::{disk, process, terminal};

/// Первый выпуск с готовыми программами.
const FIRST: &str = "0.23.0";
/// Другой адрес вместо GitHub - для тестов.
const ADDRESS: &str = "BORMOTOGRAF_RELEASES";
const SUMS: &str = "SHA256SUMS";
const BORMO: &str = if cfg!(windows) { "bormo.exe" } else { "bormo" };
/// Первый запуск новой программы проверяет антивирус.
const ANSWER: Duration = Duration::from_secs(60);
/// Конец имени прежней программы, которая ещё работает; дальше - номер процесса.
#[cfg(windows)]
const ASIDE: &str = ".old-";

/// Поставить версию target вместо этой программы.
pub fn install(target: &str, following: &Following) -> Result<ExitCode, String> {
    if Version::parse(target) < Version::parse(FIRST) {
        return Err(format!(
            "у {PACKAGE} {target} нет готовой программы: они есть с версии {FIRST}"
        ));
    }
    let program = std::env::current_exe().map_err(|e| format!("{PACKAGE} не обновлён: {e}"))?;
    let program = disk::resolved(&program);
    let folder = program.parent().unwrap_or(&program);
    let staging = Staging::new(folder, PACKAGE).map_err(|failure| {
        let reason = failure.reason();
        format!("{PACKAGE} не обновлён, каталог программы не изменить: {reason}")
    })?;
    terminal::note(&format!("ставлю {PACKAGE} {target}"));
    let unpacked = unpacked(&staging.path, target)
        .map_err(|reason| format!("{PACKAGE} не обновлён: {reason}"))?;
    let fresh = unpacked.join(BORMO);
    check(&fresh, target).map_err(|reason| {
        format!("{PACKAGE} не обновлён, новая программа не запустилась: {reason}")
    })?;
    shared::stop(false);
    replace(&fresh, &program).map_err(|e| format!("{PACKAGE} не обновлён: {e}"))?;
    follow(following, target, Some(&program), || {
        Packaged::load(&unpacked)
    });
    Ok(ExitCode::SUCCESS)
}

/// Архив этой системы в выпуске version, без расширения: так же называется каталог в нём.
fn name(version: &str) -> String {
    let (system, machine) = (std::env::consts::OS, std::env::consts::ARCH);
    match system {
        "macos" => format!("{PACKAGE}-{version}-macos"), // один на оба процессора
        _ => format!("{PACKAGE}-{version}-{system}-{machine}"),
    }
}

/// Скачать и распаковать архив версии target в folder; каталог с программой.
fn unpacked(folder: &Path, target: &str) -> Result<PathBuf, String> {
    let releases = std::env::var(ADDRESS).unwrap_or(RELEASES.into());
    let release = format!("{releases}/download/{target}");
    let (name, sums, packed) = (name(target), folder.join(SUMS), folder.join("archive"));
    let file = format!("{name}.{}", if cfg!(windows) { "zip" } else { "tar.gz" });
    fetch::from_web(&format!("{release}/{SUMS}"), &sums, None, super::TIMEOUT)?;
    let sums = std::fs::read_to_string(&sums).map_err(|e| format!("{SUMS}: {e}"))?;
    let sum = sum_of(&sums, &file).ok_or(format!("в {SUMS} нет {file}"))?;
    let address = format!("{release}/{file}");
    fetch::from_web(&address, &packed, Some(sum), fetch::DEFAULT_TIMEOUT)?;
    let archive = File::open(&packed).map_err(|e| e.to_string())?;
    let done = if cfg!(windows) {
        let opened = zip::ZipArchive::new(archive);
        opened
            .and_then(|mut archive| archive.extract(folder))
            .map_err(std::io::Error::from)
    } else {
        models::untar(flate2::read::GzDecoder::new(archive), folder)
    };
    done.map_err(|e| format!("{file}: {e}"))?;
    Ok(folder.join(name))
}

/// Сумма файла name из строк "СУММА  ИМЯ".
fn sum_of(sums: &str, name: &str) -> Option<Hash> {
    let mut pairs = sums.lines().filter_map(|line| line.split_once("  "));
    let (sum, _) = pairs.find(|(_, file)| *file == name)?;
    Hash::parse(sum).filter(|sum| matches!(sum, Hash::Sha256(_)))
}

/// Программа запускается здесь и говорит, что она версии target.
fn check(program: &Path, target: &str) -> Result<(), String> {
    let line = [&program.to_string_lossy(), "--version"].map(str::to_owned);
    let mut command = process::command(&line)?;
    // сведения о прежней программе новой не нужны
    let done = process::answer(command.env_remove(VARIABLE), Vec::new(), ANSWER)?;
    let answer = String::from_utf8_lossy(&done.stdout).trim().to_owned();
    match done.code {
        0 if answer == format!("{PACKAGE} {target}") => Ok(()),
        0 => Err(format!("ответ {answer:?} вместо версии {target}")),
        code => Err(format!("код {code}: {}", done.reason)),
    }
}

#[cfg(not(windows))]
fn replace(fresh: &Path, program: &Path) -> std::io::Result<()> {
    std::fs::rename(fresh, program)
}

#[cfg(windows)]
fn replace(fresh: &Path, program: &Path) -> std::io::Result<()> {
    let mut aside = program.as_os_str().to_owned();
    aside.push(format!("{ASIDE}{}", std::process::id()));
    std::fs::rename(program, &aside)?;
    std::fs::rename(fresh, program).inspect_err(|_| {
        let _ = std::fs::rename(&aside, program);
    })
}

/// Убрать прежние программы; какая ещё работает, ту - следующий запуск.
#[cfg(windows)]
pub fn sweep() {
    let Ok(program) = std::env::current_exe() else {
        return;
    };
    let name = program.file_name().unwrap_or_default().to_string_lossy();
    let prefix = format!("{name}{ASIDE}");
    let entries = program.parent().and_then(|folder| folder.read_dir().ok());
    for entry in entries.into_iter().flatten().flatten() {
        if entry.file_name().to_string_lossy().starts_with(&prefix) {
            let _ = std::fs::remove_file(entry.path());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sum_by_whole_name() {
        let sum = "ab".repeat(32);
        let sums = format!(
            "{}  x.zip.sig\n{sum}  x.zip\nкороткая  y.zip\n",
            "cd".repeat(32)
        );
        assert!(matches!(sum_of(&sums, "x.zip"), Some(Hash::Sha256(found)) if found == sum));
        assert!(sum_of(&sums, "y.zip").is_none() && sum_of(&sums, "z.zip").is_none());
    }
}
