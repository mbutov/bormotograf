//! Файл, который пишет фоновый процесс (`say -o`).
//!
//! В macOS он работает от имени Бормотограф.app, и запись в "Документы" или на "Рабочий стол"
//! потребовала бы у приложения ещё одно разрешение (#111): там он пишет во временный каталог, а на
//! место файл переносит эта команда.

use std::path::{Path, PathBuf};

use crate::disk::Temporary;

const FORMATS: [&str; 5] = ["wav", "ogg", "opus", "mp3", "m4a"];

pub struct Output {
    /// Куда просил пользователь.
    target: PathBuf,
    format: String,
    /// Где пишет фоновый процесс, если не сразу на место.
    temporary: Option<Temporary>,
}

impl Output {
    /// Проверить до синтеза: это файл звука, каталог есть и доступен на запись.
    pub fn new(target: &str) -> Result<Self, String> {
        let target = std::path::absolute(target).map_err(|e| format!("-o: {target}: {e}"))?;
        let format = target.extension().unwrap_or_default().to_string_lossy();
        let format = format.to_lowercase();
        if !FORMATS.contains(&format.as_str()) {
            let known = FORMATS.map(|format| format!(".{format}")).join(", ");
            return Err(format!("-o: файл звука - {known}"));
        }
        let folder = target.parent().unwrap_or(&target);
        if !folder.is_dir() {
            return Err(format!("-o: нет каталога {}", folder.display()));
        }
        if !is_writable(folder) {
            return Err(format!("-o: нет прав на запись в {}", folder.display()));
        }
        let is_apart = cfg!(target_os = "macos");
        Ok(Self {
            temporary: is_apart.then(Temporary::new).transpose()?,
            target,
            format,
        })
    }

    /// Файл, который писать фоновому процессу.
    pub fn written(&self) -> PathBuf {
        match &self.temporary {
            Some(folder) => folder.join(&format!("out.{}", self.format)),
            None => self.target.clone(),
        }
    }

    /// Готовый файл - на место.
    pub fn deliver(self) -> Result<(), String> {
        let (written, target) = (self.written(), self.target);
        let Some(folder) = self.temporary else {
            return Ok(());
        };
        // другой диск: переименовать нельзя, только скопировать
        let moved = std::fs::rename(&written, &target)
            .or_else(|_| std::fs::copy(&written, &target).map(|_| ()));
        moved.map_err(|e| {
            folder.keep(); // готовый файл не выбрасывать
            let (target, written) = (target.display(), written.display());
            format!("-o: не удалось записать {target}: {e}; готовый файл - {written}")
        })
    }
}

#[cfg(unix)]
fn is_writable(folder: &Path) -> bool {
    use std::os::unix::ffi::OsStrExt;
    let Ok(path) = std::ffi::CString::new(folder.as_os_str().as_bytes()) else {
        return false;
    };
    // SAFETY: path - строка с нулём в конце, живёт до конца вызова.
    unsafe { libc::access(path.as_ptr(), libc::W_OK) == 0 }
}

/// Права на каталог в Windows заранее не узнать: откажет сама запись.
#[cfg(not(unix))]
fn is_writable(_folder: &Path) -> bool {
    true
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;

    #[test]
    fn target_checked() {
        let folder = temp_dir("output");
        let named = |name: &str| Output::new(&folder.join(name).to_string_lossy());
        assert_eq!(
            named("ответ.txt").err().unwrap(),
            "-o: файл звука - .wav, .ogg, .opus, .mp3, .m4a"
        );
        assert!(
            named("нет/ответ.ogg")
                .err()
                .unwrap()
                .starts_with("-o: нет каталога ")
        );
        let target = named("ответ.OGG").unwrap();
        std::fs::write(target.written(), "звук").unwrap();
        target.deliver().unwrap();
        assert_eq!(
            std::fs::read_to_string(folder.join("ответ.OGG")).unwrap(),
            "звук"
        );
        std::fs::remove_dir_all(folder).unwrap();
    }
}
