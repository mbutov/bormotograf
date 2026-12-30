//! uv: где он и как его вызвать. Им ставятся новая версия bormo и пакеты для Silero.

use std::path::PathBuf;
use std::process::Command;
use std::time::Duration;

use crate::{personal, programs};

/// torch для процессора: сборка под видеокарту весит несколько гигабайт.
pub const TORCH_INDEX: &str = "https://download.pytorch.org/whl/cpu";
/// Индекс PyTorch, а не `--torch-backend cpu`: на `uv tool install` тот выводит предупреждение
/// "experimental" при каждом обновлении. Пакеты выбираются те же (#213).
pub const TORCH: [&str; 4] = [
    "--index",
    TORCH_INDEX,
    "--index-strategy",
    "unsafe-best-match",
];
const ANSWER: Duration = Duration::from_secs(30);
const PROGRAM: &str = if cfg!(windows) { "uv.exe" } else { "uv" };

pub struct Uv(pub PathBuf);

impl Uv {
    /// uv из PATH или из обычных мест установки.
    pub fn find() -> Option<Self> {
        let usual = || {
            let folders = [".local", ".cargo"].map(|name| personal::home().join(name).join("bin"));
            folders
                .map(|folder| folder.join(PROGRAM))
                .into_iter()
                .find(|path| path.is_file())
        };
        programs::which("uv").or_else(usual).map(Self)
    }

    fn answer(&self, args: &[&str]) -> Option<String> {
        programs::answer(&programs::line(&self.0, args), ANSWER)
    }

    /// Каталог, где uv держит окружения программ.
    pub fn tools(&self) -> Option<PathBuf> {
        Some(self.answer(&["tool", "dir"])?.trim().into())
    }

    /// Каталог, куда uv кладёт сами программы.
    pub fn programs(&self) -> Option<PathBuf> {
        Some(self.answer(&["tool", "dir", "--bin"])?.trim().into())
    }

    /// Команда uv с сертификатами системы: за прокси компании PyPI открывается только с ними.
    pub fn command(&self, args: &[String]) -> Command {
        let mut command = Command::new(&self.0);
        command.args(args).env("BORMO_NO_UPDATE_CHECK", "1");
        let variables = ["UV_SYSTEM_CERTS", "UV_NATIVE_TLS"];
        if variables
            .iter()
            .all(|name| std::env::var_os(name).is_none())
        {
            let help = self.answer(&["help"]);
            let is_modern = help.is_none_or(|help| help.contains("--system-certs"));
            command.env(variables[usize::from(!is_modern)], "1");
        }
        command
    }

    /// Команда словами: пользователю - повторить самому.
    pub fn shown(&self, args: &[String]) -> String {
        format!("{} {}", self.0.display(), args.join(" "))
    }
}
