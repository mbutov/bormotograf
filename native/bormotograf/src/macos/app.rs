//! Бормотограф.app: приложение, которое macOS спрашивает о разрешениях вместо терминала (#110).
//!
//! Собирается из этого помощника в ~/Library/Application Support/bormotograf, фоновый процесс и
//! запись экрана запускаются через него (host.rs). Подпись - ad hoc, и разрешения macOS выдаёт
//! этой самой сборке: пересобранное приложение она спросит заново. Поэтому у приложения свой номер,
//! а обновление bormo его не трогает: внутри остаётся помощник, с которым оно собрано, и нужна от
//! него только команда host (#237).

use std::fs::File;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use std::time::Duration;

use sha2::{Digest, Sha256};

use crate::{own, process, terminal};

const APP: &str = "Бормотограф.app";
const NAME: &str = "bormotograf";
const ICON: &[u8] = include_bytes!("../../assets/Bormotograf.icns");
const SIGN: Duration = Duration::from_secs(60);
/// Номер приложения. Сменить - собрать его у всех заново, и macOS снова спросит разрешения: только
/// ради исправления команды host, описания или иконки, со словами об этом в docs/changes.md.
macro_rules! revision {
    () => {
        "1.0"
    };
}
/// LSUIElement - без значка в Dock. Без описания микрофона macOS не даст его вовсе.
const PLIST: &str = concat!(
    r#"<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleDisplayName</key>
	<string>Бормотограф</string>
	<key>CFBundleExecutable</key>
	<string>bormotograf</string>
	<key>CFBundleIconFile</key>
	<string>Bormotograf</string>
	<key>CFBundleIdentifier</key>
	<string>io.github.mbutov.bormotograf</string>
	<key>CFBundleInfoDictionaryVersion</key>
	<string>6.0</string>
	<key>CFBundleName</key>
	<string>Бормотограф</string>
	<key>CFBundlePackageType</key>
	<string>APPL</string>
	<key>CFBundleShortVersionString</key>
	<string>"#,
    revision!(),
    r#"</string>
	<key>CFBundleVersion</key>
	<string>"#,
    revision!(),
    r#"</string>
	<key>LSMinimumSystemVersion</key>
	<string>11.0</string>
	<key>LSUIElement</key>
	<true/>
	<key>NSAudioCaptureUsageDescription</key>
	<string>Бормотограф слышит собеседников в звонке, чтобы расшифровать или записать его.</string>
	<key>NSMicrophoneUsageDescription</key>
	<string>Бормотограф распознаёт вашу речь на этом компьютере, без облака.</string>
</dict>
</plist>
"#
);

/// Программа приложения для host; None - процесс уже работает от его имени или оно не собралось.
pub fn outside() -> Option<&'static Path> {
    static BUILT: OnceLock<Option<PathBuf>> = OnceLock::new();
    if std::env::var_os("BORMO_NATIVE_APP").is_some_and(|path| !path.is_empty()) {
        return None;
    }
    let built = BUILT.get_or_init(|| {
        let app = App::of(PathBuf::from(own::line(&[]).remove(0)));
        let built = app.and_then(|app| app.built());
        built
            .inspect_err(|e| {
                terminal::note(&format!(
                    "# приложение {APP} не собралось, разрешения спросят у терминала: {e}"
                ));
            })
            .ok()
    });
    built.as_deref()
}

/// Отпечаток того, что сменилось бы вместе с номером.
fn digest() -> String {
    let mut hash = Sha256::new();
    hash.update(PLIST);
    hash.update(ICON);
    hash.finalize().iter().map(|b| format!("{b:02x}")).collect()
}

struct App {
    helper: PathBuf,
    root: PathBuf,
}

impl App {
    fn of(helper: PathBuf) -> Result<Self, String> {
        let home = std::env::home_dir().ok_or("нет домашнего каталога")?;
        let root = home.join("Library/Application Support/bormotograf");
        Ok(Self { helper, root })
    }

    /// Готовое приложение; его нет или сменились номер, описание или иконка - собрать.
    fn built(&self) -> Result<PathBuf, String> {
        let digest = digest();
        if self.is_fresh(&digest) {
            return Ok(self.program());
        }
        let failed = |e: std::io::Error| e.to_string();
        std::fs::create_dir_all(&self.root).map_err(failed)?;
        // два процесса bormo разом собирают одно приложение по очереди
        let lock = File::create(self.root.join(".lock")).map_err(failed)?;
        lock.lock().map_err(failed)?;
        if !self.is_fresh(&digest) {
            self.remove_leftovers();
            let fresh = self.root.join(format!(".{APP}.{}", std::process::id()));
            let done = self.assemble(&fresh).and_then(|()| {
                self.replace(&fresh).map_err(failed)?;
                std::fs::write(self.stamp(), digest + "\n").map_err(failed)
            });
            // подпись не вышла: недособранное приложение не оставлять (#154)
            let _ = std::fs::remove_dir_all(&fresh);
            done?;
        }
        Ok(self.program())
    }

    fn program(&self) -> PathBuf {
        self.root.join(APP).join("Contents/MacOS").join(NAME)
    }

    /// Не внутри приложения: лишний файл ломает подпись.
    fn stamp(&self) -> PathBuf {
        self.root.join(format!("{APP}.sha256"))
    }

    fn is_fresh(&self, digest: &str) -> bool {
        let stamp = std::fs::read_to_string(self.stamp()).unwrap_or_default();
        self.program().is_file() && stamp.trim() == digest
    }

    fn assemble(&self, app: &Path) -> Result<(), String> {
        let contents = app.join("Contents");
        let filled = || -> std::io::Result<()> {
            let _ = std::fs::remove_dir_all(app);
            std::fs::create_dir_all(contents.join("MacOS"))?;
            std::fs::create_dir(contents.join("Resources"))?;
            std::fs::copy(&self.helper, contents.join("MacOS").join(NAME))?;
            std::fs::write(contents.join("Info.plist"), PLIST)?;
            std::fs::write(contents.join("Resources/Bormotograf.icns"), ICON)
        };
        filled().map_err(|e| e.to_string())?;
        let path = app.to_string_lossy();
        let line = ["/usr/bin/codesign", "--force", "--sign", "-", &path].map(str::to_owned);
        process::run(&line, SIGN).map_err(|e| format!("codesign: {e}"))
    }

    /// Поставить fresh на место; запущенное из старого приложения работает дальше.
    fn replace(&self, fresh: &Path) -> std::io::Result<()> {
        let (app, pid) = (self.root.join(APP), std::process::id());
        let old = self.root.join(format!(".{APP}.old.{pid}"));
        if app.exists() {
            std::fs::rename(&app, &old)?;
        }
        std::fs::rename(fresh, &app)?;
        let _ = std::fs::remove_dir_all(&old);
        Ok(())
    }

    /// Остатки сборок от процессов, которые умерли посреди них (#154).
    fn remove_leftovers(&self) {
        let prefix = format!(".{APP}.");
        for entry in std::fs::read_dir(&self.root)
            .into_iter()
            .flatten()
            .flatten()
        {
            let name = entry.file_name().to_string_lossy().into_owned();
            let pid = name
                .strip_prefix(&prefix)
                .and_then(|rest| rest.rsplit('.').next());
            let pid: Option<u32> = pid.and_then(|pid| pid.parse().ok());
            if pid.is_some_and(|pid| pid != std::process::id() && !process::alive(pid)) {
                let _ = std::fs::remove_dir_all(entry.path());
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;

    #[test]
    fn outlives_new_helper() {
        let root = temp_dir("app");
        let helper = root.join("helper");
        std::fs::copy("/usr/bin/true", &helper).unwrap();
        let own = root.join("свой");
        let app = App {
            helper: helper.clone(),
            root: own.clone(),
        };
        let program = app.built().unwrap();
        let bundle = own.join(APP).to_string_lossy().into_owned();
        let line = ["/usr/bin/codesign", "--verify", &bundle].map(str::to_owned);
        assert_eq!(process::run(&line, SIGN), Ok(()));
        let first = std::fs::read(&program).unwrap();

        // другой помощник: приложение прежнее, и подпись у него прежняя
        std::fs::copy("/usr/bin/false", &helper).unwrap();
        assert_eq!(app.built().unwrap(), program);
        assert_eq!(std::fs::read(&program).unwrap(), first);

        // другое приложение и остаток умершей сборки
        std::fs::write(app.stamp(), "прежний отпечаток").unwrap();
        std::fs::create_dir(own.join(format!(".{APP}.old.{}", u32::MAX))).unwrap();
        app.built().unwrap();
        assert_ne!(std::fs::read(&program).unwrap(), first);
        let left = std::fs::read_dir(&own).unwrap().flatten();
        let left = left.filter(|entry| entry.file_name().to_string_lossy().starts_with(".Б"));
        assert_eq!(left.count(), 0);
        std::fs::remove_dir_all(root).unwrap();
    }
}
