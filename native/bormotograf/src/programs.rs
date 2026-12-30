//! Чужие программы: где они и что ответили.

use std::path::{Path, PathBuf};
use std::time::Duration;

use crate::process;

/// Полный путь программы из PATH; текущий каталог не смотрится и в Windows.
pub fn which(name: &str) -> Option<PathBuf> {
    let folders = std::env::var_os("PATH").unwrap_or_default();
    std::env::split_paths(&folders)
        .filter(|folder| folder.is_absolute())
        .find_map(|folder| runnable(&folder, name))
}

#[cfg(unix)]
fn runnable(folder: &Path, name: &str) -> Option<PathBuf> {
    use std::os::unix::fs::PermissionsExt;
    let path = folder.join(name);
    let found = path.metadata().ok()?;
    (found.is_file() && found.permissions().mode() & 0o111 != 0).then_some(path)
}

/// Программы с расширениями из PATHEXT: команды npm - .cmd, а не .exe.
#[cfg(windows)]
fn runnable(folder: &Path, name: &str) -> Option<PathBuf> {
    let extensions = std::env::var("PATHEXT").unwrap_or(".EXE;.BAT;.CMD".into());
    extensions
        .split(';')
        .map(|extension| folder.join(format!("{name}{extension}")))
        .find(|path| path.is_file())
}

/// Выполнить программу не дольше timeout; Err - последняя строка её вывода или почему его нет.
pub fn run(line: &[String], timeout: Duration) -> Result<(), String> {
    let done = process::output(line, Vec::new(), timeout)?;
    if done.code == 0 {
        return Ok(());
    }
    let said = [done.reason, process::last_line(&done.stdout)];
    let said = said.into_iter().find(|line| !line.is_empty());
    Err(said.unwrap_or(format!("код {}", done.code)))
}

/// Вывод программы; не вышло или код не 0 - None.
pub fn answer(line: &[String], timeout: Duration) -> Option<String> {
    let done = process::output(line, Vec::new(), timeout).ok()?;
    (done.code == 0).then(|| String::from_utf8_lossy(&done.stdout).into_owned())
}

/// Команда словами.
pub fn line(program: &Path, args: &[&str]) -> Vec<String> {
    let program = program.to_string_lossy().into_owned();
    let args = args.iter().map(|&arg| arg.to_owned());
    std::iter::once(program).chain(args).collect()
}

/// Каталог из переменной окружения; пустая - как незаданная.
pub fn folder(variable: &str) -> Option<PathBuf> {
    let value = std::env::var_os(variable)?;
    (!value.is_empty()).then(|| value.into())
}
