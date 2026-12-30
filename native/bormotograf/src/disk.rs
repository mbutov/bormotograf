//! Служебные файлы bormo: подмена целиком и удаление каталогов.

use std::fs::OpenOptions;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use crate::random_hex;

/// Попыток подменить файл, занятый читателем (Windows), и пауза между ними.
const REPLACE_TRIES: u32 = 50;
const REPLACE_PAUSE: Duration = Duration::from_millis(10);
const REMOVE_PAUSE: Duration = Duration::from_millis(200);

/// Кому виден файл.
#[derive(Clone, Copy, PartialEq)]
pub enum Access {
    Common,
    /// Только владельцу, с момента создания: в файле ключ.
    Owner,
}

/// Файл целиком или никак: читатель не застанет его пустым или недописанным.
pub fn write_whole(path: &Path, text: &str, access: Access) -> std::io::Result<()> {
    let temporary = path.with_extension(format!("{}.tmp", std::process::id()));
    let mut options = OpenOptions::new();
    options.write(true).create(true).truncate(true);
    #[cfg(unix)]
    if access == Access::Owner {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    #[cfg(not(unix))]
    let _ = access; // каталог bormo и так в профиле пользователя
    options.open(&temporary)?.write_all(text.as_bytes())?;
    let mut tries = 1;
    loop {
        match std::fs::rename(&temporary, path) {
            Err(e) if e.kind() == std::io::ErrorKind::PermissionDenied && tries < REPLACE_TRIES => {
                tries += 1;
                std::thread::sleep(REPLACE_PAUSE);
            }
            Err(e) => {
                let _ = std::fs::remove_file(&temporary);
                return Err(e);
            }
            Ok(()) => return Ok(()),
        }
    }
}

/// Удалить каталог, что удаётся - сразу; в Windows файлы отпускаются не сразу после выхода
/// процесса, на это - срок wait.
pub fn remove_tree(path: &Path, wait: Duration) {
    let deadline = Instant::now() + wait;
    loop {
        for entry in std::fs::read_dir(path).into_iter().flatten().flatten() {
            let inner = entry.path();
            let _ = match entry.file_type() {
                Ok(kind) if kind.is_dir() => std::fs::remove_dir_all(inner),
                _ => std::fs::remove_file(inner),
            };
        }
        if std::fs::remove_dir(path).is_ok() || !path.exists() || Instant::now() > deadline {
            return;
        }
        std::thread::sleep(REMOVE_PAUSE);
    }
}

/// Временный каталог; уронить - удалить.
pub struct Temporary(PathBuf);

impl Temporary {
    pub fn new() -> Result<Self, String> {
        let folder = std::env::temp_dir().join(format!("bormo-{}", random_hex(8)?));
        std::fs::create_dir(&folder).map_err(|e| format!("{}: {e}", folder.display()))?;
        Ok(Self(folder))
    }

    pub fn join(&self, name: &str) -> PathBuf {
        self.0.join(name)
    }

    /// Не удалять.
    pub fn keep(self) {
        std::mem::forget(self);
    }
}

impl Drop for Temporary {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

#[cfg(test)]
pub mod tests {
    use super::*;

    /// Пустой каталог теста.
    pub fn temp_dir(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("bormotograf-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn file_replaced_and_tree_removed() {
        let dir = temp_dir("disk");
        let file = dir.join("server.json");
        write_whole(&file, "раз", Access::Common).unwrap();
        write_whole(&file, "два", Access::Owner).unwrap();
        assert_eq!(std::fs::read_to_string(&file).unwrap(), "два");
        assert_eq!(std::fs::read_dir(&dir).unwrap().count(), 1); // временных не осталось
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = std::fs::metadata(&file).unwrap().permissions().mode();
            assert_eq!(mode & 0o777, 0o600);
        }
        std::fs::create_dir(dir.join("вложенный")).unwrap();
        std::fs::write(dir.join("вложенный").join("файл"), "x").unwrap();
        remove_tree(&dir, Duration::ZERO);
        assert!(!dir.exists());
        remove_tree(&dir, Duration::from_secs(5)); // каталога нет - не ждёт
    }
}
