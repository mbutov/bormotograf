//! Файл расшифровки: создаётся до распознавания, чтобы ошибка была сразу, а не после часа работы
//! (#139). Не получилось распознать - пустой заготовки не остаётся.

use std::path::{Path, PathBuf};
use std::sync::{Mutex, PoisonError};

use crate::process;

/// Код выхода по Ctrl+C, как у программ командной строки.
const INTERRUPTED: i32 = 130;
/// Заготовка: её убирает и команда, которую остановили.
static BLANK: Mutex<Option<PathBuf>> = Mutex::new(None);

pub struct Target {
    path: PathBuf,
}

impl Target {
    pub fn claim(path: PathBuf) -> Result<Self, String> {
        let is_new = !path.exists();
        let opened = std::fs::File::options()
            .append(true)
            .create(true)
            .open(&path);
        opened.map_err(|e| failure(&path, &e))?;
        if is_new {
            set_blank(Some(path.clone()));
        }
        Ok(Self { path })
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn write(self, text: &str) -> Result<(), String> {
        set_blank(None);
        std::fs::write(&self.path, text)
            .map_err(|e| format!("{}; она - в выводе выше", failure(&self.path, &e)))
    }
}

impl Drop for Target {
    fn drop(&mut self) {
        remove_blank();
    }
}

fn failure(path: &Path, error: &std::io::Error) -> String {
    let reason = match error.kind() {
        std::io::ErrorKind::NotFound => "нет такого каталога".into(),
        _ => crate::disk::reason(path, error),
    };
    format!("не записать расшифровку в {}: {reason}", path.display())
}

fn set_blank(path: Option<PathBuf>) {
    *BLANK.lock().unwrap_or_else(PoisonError::into_inner) = path;
}

fn remove_blank() {
    let blank = BLANK.lock().unwrap_or_else(PoisonError::into_inner).take();
    if let Some(path) = blank {
        let _ = std::fs::remove_file(path);
    }
}

/// По Ctrl+C и TERM выйти, не оставив заготовку. Звать до запуска потоков.
pub fn leave_nothing_when_stopped() {
    process::on_stop(|| {
        remove_blank();
        std::process::exit(INTERRUPTED);
    });
}

/// path, а если он занят - path-2, path-3 и так далее с тем же расширением.
pub fn free(path: &Path) -> PathBuf {
    let stem = path.file_stem().unwrap_or_default().to_string_lossy();
    let kind = path.extension().unwrap_or_default().to_string_lossy();
    let next = (2..).map(|n| path.with_file_name(format!("{stem}-{n}.{kind}")));
    std::iter::once(path.to_owned())
        .chain(next)
        .find(|path| !path.exists())
        .unwrap_or_else(|| path.to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;

    #[test]
    fn blank_removed_and_existing_kept() {
        let dir = temp_dir("target");
        let path = dir.join("созвон.txt");
        assert_eq!(free(&path), path);
        drop(Target::claim(path.clone()).unwrap());
        assert!(!path.exists());
        Target::claim(path.clone()).unwrap().write("да\n").unwrap();
        drop(Target::claim(path.clone()).unwrap());
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "да\n");
        std::fs::write(dir.join("созвон-2.txt"), "").unwrap();
        assert_eq!(free(&path), dir.join("созвон-3.txt"));
        let refused = Target::claim(dir.join("нет").join("x.txt")).err().unwrap();
        assert!(refused.ends_with("x.txt: нет такого каталога"), "{refused}");
        std::fs::remove_dir_all(dir).unwrap();
    }
}
