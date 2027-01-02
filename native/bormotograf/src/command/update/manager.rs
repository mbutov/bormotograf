//! Программа без Python, которую поставил менеджер пакетов: Homebrew, winget или npm (#237).
//!
//! Файлами такой программы управляет он: bormo update её не заменяет, а называет его команду.

use std::path::{Path, PathBuf};

use super::PACKAGE;

/// Программа из @bormotograf/linux-x64 и других пакетов npm под системы.
const NPM_FOLDER: &str = "/node_modules/@bormotograf/";
const BREW_FOLDER: &str = "/cellar/bormotograf/";
const WINGET_FOLDER: &str = "/winget/packages/";
const WINGET_NAME: &str = "mbutov.Bormotograf";

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Manager {
    Homebrew,
    Winget,
    Npm,
}

impl Manager {
    /// Кто поставил программу program (путь без ссылок); None - её распаковали из архива.
    pub fn of(program: &Path) -> Option<Self> {
        let path = program.to_string_lossy().replace('\\', "/").to_lowercase();
        let places = [
            (BREW_FOLDER, Self::Homebrew),
            (WINGET_FOLDER, Self::Winget),
            (NPM_FOLDER, Self::Npm),
        ];
        let found = places.into_iter().find(|(place, _)| path.contains(place));
        found.map(|(_, manager)| manager)
    }

    pub fn title(self) -> &'static str {
        match self {
            Self::Homebrew => "Homebrew",
            Self::Winget => "winget",
            Self::Npm => "npm",
        }
    }

    /// Чем поставить версию target; None - не последнюю этот менеджер не ставит.
    fn command(self, target: &str, is_newest: bool) -> Option<String> {
        match self {
            Self::Homebrew if is_newest => Some(format!("brew upgrade {PACKAGE}")),
            Self::Homebrew => None,
            Self::Winget if is_newest => Some(format!("winget upgrade --id {WINGET_NAME} -e")),
            Self::Winget => Some(format!(
                "winget install --id {WINGET_NAME} -e --version {target} --force"
            )),
            Self::Npm => Some(format!("npm install -g {PACKAGE}@{target}")),
        }
    }

    /// Почему bormo update не ставит target и что сделать вместо него.
    pub fn advice(self, target: &str, is_newest: bool) -> String {
        let title = self.title();
        match self.command(target, is_newest) {
            Some(command) => format!(
                "{PACKAGE} поставлен через {title}, обновить: {command}\n\
                 потом подключения к агентам: bormo agents --update"
            ),
            None => format!(
                "{PACKAGE} поставлен через {title}, он ставит только последнюю версию; {target} - \
                 в архивах: {}",
                super::RELEASES
            ),
        }
    }
}

/// Путь к программе, который переживёт обновление: у Homebrew и winget каталог программы - с
/// номером версии, а ссылка на неё постоянна.
pub fn lasting(program: &Path) -> PathBuf {
    let link = |packages: &str, linked: &str| {
        let mut folders = program.ancestors();
        let packages = folders.find(|folder| folder.ends_with(packages))?;
        Some(packages.parent()?.join(linked))
    };
    let linked = link("Cellar", "bin/bormo").or_else(|| link("WinGet/Packages", "Links/bormo.exe"));
    linked
        .filter(|linked| linked.exists())
        .unwrap_or_else(|| program.to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn of(path: &str) -> Option<Manager> {
        Manager::of(Path::new(path))
    }

    #[test]
    fn manager_by_folder() {
        for prefix in ["/opt/homebrew", "/usr/local", "/home/linuxbrew/.linuxbrew"] {
            let program = format!("{prefix}/Cellar/bormotograf/0.24.0/bin/bormo");
            assert_eq!(of(&program), Some(Manager::Homebrew));
        }
        let user = r"C:\Users\u\AppData\Local\Microsoft\WinGet\Packages";
        let source = "mbutov.Bormotograf_Microsoft.Winget.Source_8wekyb3d8bbwe";
        for packages in [user, r"C:\Program Files\WinGet\Packages"] {
            let program = format!(r"{packages}\{source}\bormo.exe");
            assert_eq!(of(&program), Some(Manager::Winget));
        }
        let npm = "/usr/lib/node_modules/bormotograf/node_modules/@bormotograf/linux-x64/bormo";
        assert_eq!(of(npm), Some(Manager::Npm));
        for unpacked in ["/home/u/.local/bin/bormo", r"C:\tools\bormo.exe"] {
            assert_eq!(of(unpacked), None);
        }
    }

    #[test]
    fn lasting_path_without_version() {
        let folder = crate::disk::tests::temp_dir("linked");
        let places = [
            ("Cellar/bormotograf/0.24.0/bin/bormo", "bin/bormo"),
            (
                "WinGet/Packages/mbutov.Bormotograf_x/bormotograf-0.24.0/bormo.exe",
                "WinGet/Links/bormo.exe",
            ),
        ];
        for (program, linked) in places.map(|(a, b)| (folder.join(a), folder.join(b))) {
            assert_eq!(lasting(&program), program); // ссылки нет
            std::fs::create_dir_all(linked.parent().unwrap()).unwrap();
            std::fs::write(&linked, "").unwrap();
            assert_eq!(lasting(&program), linked);
            assert_eq!(lasting(&linked), linked);
        }
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn advice_names_command() {
        let brew = Manager::Homebrew;
        assert!(
            brew.advice("0.25.0", true)
                .contains("brew upgrade bormotograf\n")
        );
        let older = brew.advice("0.24.0", false);
        assert!(older.contains("только последнюю версию; 0.24.0") && !older.contains("upgrade"));
        let npm = Manager::Npm.advice("0.24.0", false);
        assert!(npm.contains("npm install -g bormotograf@0.24.0\n"));
        let winget = |is_newest| Manager::Winget.advice("0.24.0", is_newest);
        assert!(winget(true).contains("winget upgrade --id mbutov.Bormotograf -e\n"));
        assert!(winget(false).contains("-e --version 0.24.0 --force\n"));
    }
}
