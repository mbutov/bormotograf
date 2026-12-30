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
    /// Тому же, кому прежний файл; его не было - Common.
    Same,
}

/// Файл целиком или никак: читатель не застанет его пустым или недописанным.
pub fn write_whole(path: &Path, text: &str, access: Access) -> std::io::Result<()> {
    let temporary = path.with_extension(format!("{}.tmp", std::process::id()));
    let before = path.metadata().ok().filter(|_| access == Access::Same);
    let mut options = OpenOptions::new();
    options.write(true).create(true).truncate(true);
    #[cfg(unix)] // в Windows каталог и так в профиле пользователя
    if access == Access::Owner || before.is_some() {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    options.open(&temporary)?.write_all(text.as_bytes())?;
    if let Some(before) = before {
        std::fs::set_permissions(&temporary, before.permissions())?;
    }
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

/// Путь без ссылок, один и тот же, как бы его ни написали; файла может ещё не быть.
pub fn resolved(path: &Path) -> PathBuf {
    let path = std::path::absolute(path).unwrap_or_else(|_| path.to_owned());
    let found = path.canonicalize().or_else(|_| {
        let folder = path.parent().unwrap_or(&path).canonicalize()?;
        std::io::Result::Ok(folder.join(path.file_name().unwrap_or_default()))
    });
    plain(found.unwrap_or(path))
}

/// Windows: без приставки `\\?\`, которую ставит canonicalize.
fn plain(path: PathBuf) -> PathBuf {
    let text = path.to_string_lossy();
    match text.strip_prefix(r"\\?\UNC\") {
        Some(share) => format!(r"\\{share}").into(),
        None => match text.strip_prefix(r"\\?\") {
            Some(rest) => rest.into(),
            None => path,
        },
    }
}

/// Почему файл не прочитан или не записан, без кода ошибки системы и пути (#238).
///
/// Каталог в Windows открывается с отказом в правах, поэтому он проверяется раньше вида ошибки.
pub fn reason(path: &Path, error: &std::io::Error) -> String {
    use std::io::ErrorKind;

    match error.kind() {
        _ if path.is_dir() => "это каталог, а не файл".into(),
        ErrorKind::NotFound => "нет такого файла".into(),
        ErrorKind::PermissionDenied => "нет прав".into(),
        ErrorKind::InvalidData => "не текст в UTF-8".into(),
        _ => error.to_string(),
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
    fn same_path_however_written() {
        let dir = temp_dir("resolved");
        std::fs::create_dir(dir.join("а")).unwrap();
        let missing = resolved(&dir.join("а").join("..").join("нет.txt"));
        std::fs::write(dir.join("нет.txt"), "").unwrap();
        assert_eq!(resolved(&dir.join("нет.txt")), missing);
        assert!(!missing.to_string_lossy().contains('?'));
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink(&dir, dir.join("ссылка")).unwrap();
            assert_eq!(resolved(&dir.join("ссылка").join("нет.txt")), missing);
        }
        assert_eq!(plain(r"\\?\C:\a.txt".into()), PathBuf::from(r"C:\a.txt"));
        assert_eq!(plain(r"\\?\UNC\m\a".into()), PathBuf::from(r"\\m\a"));
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn reasons_for_user() {
        let dir = temp_dir("reason");
        let why = |path: &Path| reason(path, &std::fs::read_to_string(path).unwrap_err());
        assert_eq!(why(&dir), "это каталог, а не файл");
        assert_eq!(why(&dir.join("нет")), "нет такого файла");
        std::fs::write(dir.join("звук"), [0xff, 0xfe, 0x80]).unwrap();
        assert_eq!(why(&dir.join("звук")), "не текст в UTF-8");
        std::fs::remove_dir_all(dir).unwrap();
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
            std::fs::set_permissions(&file, PermissionsExt::from_mode(0o640)).unwrap();
            write_whole(&file, "три", Access::Same).unwrap();
            let mode = std::fs::metadata(&file).unwrap().permissions().mode();
            assert_eq!(mode & 0o777, 0o640);
        }
        std::fs::create_dir(dir.join("вложенный")).unwrap();
        std::fs::write(dir.join("вложенный").join("файл"), "x").unwrap();
        remove_tree(&dir, Duration::ZERO);
        assert!(!dir.exists());
        remove_tree(&dir, Duration::from_secs(5)); // каталога нет - не ждёт
    }
}
