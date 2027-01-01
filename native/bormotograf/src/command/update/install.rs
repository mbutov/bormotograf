//! Установка версии bormo и то, что после неё: подключения к агентам, скиллы при откате.
//!
//! В Linux и macOS это делает сама команда update: uv заменяет файлы, а запущенная программа
//! работает дальше. В Windows запущенный bormo.exe и помощник держат свои файлы открытыми, и uv
//! tool install падает. Поэтому там установку ведёт копия помощника из каталога bormo, после выхода
//! команды и её запускателя, с выводом в ту же консоль: `bormotograf install РАБОТА`.

use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};
use std::time::Duration;

use serde::{Deserialize, Serialize};

use super::PACKAGE;
use crate::command::agents::skill::{self, Installed, Packaged};
use crate::entry::Entry;
use crate::uv::Uv;
use crate::version::Version;
use crate::{process, terminal, terminal::print};

const CHANGES: &str = "https://mbutov.github.io/bormotograf/changes/";
/// Обновить подключения к агентам: дольше не ждать.
const AGENTS: Duration = Duration::from_secs(600);
const BORMO: &str = if cfg!(windows) { "bormo.exe" } else { "bormo" };

/// Что сделать после установки.
#[derive(Deserialize, Serialize)]
pub struct Following {
    /// Обновить подключения к агентам.
    has_agents: bool,
    /// Откат: копии скилла новее поставленной версии и правили ли каждую. Решено до установки: в
    /// старом пакете нет отпечатков более новых выпусков (#176).
    newer: Vec<(Installed, bool)>,
}

impl Following {
    pub fn new(entry: &Entry, target: &str, has_agents: bool) -> Self {
        let is_older = Version::parse(target) < Version::parse(&entry.version);
        let newer = match has_agents && is_older {
            true => skill::newer(target, Packaged::of(entry).as_ref()),
            false => Vec::new(),
        };
        Self { has_agents, newer }
    }
}

/// Сказать, что версия target поставлена, и обновить подключения к агентам её программой bormo;
/// packaged - её скилл.
pub fn follow(
    following: &Following,
    target: &str,
    bormo: Option<&Path>,
    packaged: impl FnOnce() -> Option<Packaged>,
) {
    print(&format!(
        "готово: {PACKAGE} {target}, что нового - {CHANGES}\n"
    ));
    if following.has_agents
        && let Some(bormo) = bormo
        && let Err(reason) = update_agents(bormo)
    {
        terminal::note(&format!(
            "подключения к агентам не обновлены ({reason}): bormo agents --update"
        ));
    }
    if !following.newer.is_empty() {
        replace_newer(&following.newer, target, packaged().as_ref());
    }
}

/// Откат: копии скилла новее поставленной версии - её скиллом. Сама она более новых копий не
/// трогает, а поправить её нельзя.
fn replace_newer(newer: &[(Installed, bool)], target: &str, packaged: Option<&Packaged>) {
    for (copy, is_edited) in newer {
        let line = match packaged {
            Some(packaged) => copy
                .replace(&packaged.text, target, *is_edited)
                .unwrap_or_else(|failure| failure),
            None => copy.left(target),
        };
        print(&(line + "\n"));
    }
}

/// Что поставить и что сделать потом.
#[derive(Deserialize, Serialize)]
pub struct Job {
    uv: PathBuf,
    /// Параметры uv.
    args: Vec<String>,
    /// Версия, которую они ставят.
    target: String,
    /// Каталог программ uv.
    programs: Option<PathBuf>,
    following: Following,
    /// Процесс update: установка начнётся после его выхода.
    pid: u32,
}

impl Job {
    pub fn new(uv: Uv, args: Vec<String>, target: String, following: Following) -> Self {
        Self {
            programs: uv.programs(),
            uv: uv.0,
            args,
            target,
            following,
            pid: std::process::id(),
        }
    }

    #[cfg(not(windows))]
    pub fn start(self) -> Result<ExitCode, String> {
        terminal::note(&format!("ставлю {PACKAGE} {}", self.target));
        self.install().map(ExitCode::from)
    }

    /// Поставить копией помощника, когда эта команда выйдет.
    #[cfg(windows)]
    pub fn start(self) -> Result<ExitCode, String> {
        use std::os::windows::process::CommandExt;
        use windows::Win32::System::Threading::CREATE_NEW_PROCESS_GROUP;

        let failed = |e: std::io::Error| format!("{PACKAGE} не обновлён: {e}");
        let copy = copy();
        let folder = copy.parent().unwrap_or(&copy);
        std::fs::create_dir_all(folder).map_err(failed)?;
        let own = std::env::current_exe().map_err(failed)?;
        std::fs::copy(own, &copy).map_err(failed)?;
        let job = serde_json::to_string(&self).map_err(|e| e.to_string())?;
        terminal::note(&format!(
            "ставлю {PACKAGE} {} после выхода этой команды, дождитесь строки \"готово\"",
            self.target
        ));
        // без CREATE_NO_WINDOW: вывод - в эту же консоль
        Command::new(&copy)
            .args(["install", &job])
            .env_remove(crate::entry::VARIABLE)
            .stdin(Stdio::null())
            .creation_flags(CREATE_NEW_PROCESS_GROUP.0)
            .spawn()
            .map_err(failed)?;
        Ok(ExitCode::SUCCESS)
    }

    /// Поставить и обновить подключения; код uv.
    fn install(&self) -> Result<u8, String> {
        let uv = Uv(self.uv.clone());
        let status = uv.command(&self.args).stdin(Stdio::null()).status();
        let status = status.map_err(|e| format!("{}: {e}", self.uv.display()))?;
        if !status.success() {
            let code = process::code(status);
            let command = uv.shown(&self.args);
            terminal::note(&format!("uv завершился с кодом {code}, команда: {command}"));
            return Ok(u8::try_from(code).unwrap_or(1));
        }
        let bormo = self.programs.as_ref().map(|folder| folder.join(BORMO));
        follow(&self.following, &self.target, bormo.as_deref(), || {
            Packaged::load(&package(&uv.tools()?.join(PACKAGE))?)
        });
        Ok(0)
    }
}

/// Подключения к агентам обновляет программа bormo новой версии.
fn update_agents(bormo: &Path) -> Result<(), String> {
    let mut command = Command::new(bormo);
    let command = command.args(["agents", "--update"]);
    let started = command
        .env("BORMO_NO_UPDATE_CHECK", "1")
        .env_remove(crate::entry::VARIABLE)
        .stdin(Stdio::null())
        .spawn();
    let mut bormo = started.map_err(|e| e.to_string())?;
    match process::wait(&mut bormo, AGENTS).map_err(|e| e.to_string())? {
        Some(status) if status.success() => Ok(()),
        Some(status) => Err(format!("код {}", process::code(status))),
        None => {
            process::kill_tree(&mut bormo);
            Err(format!("нет ответа за {} с", AGENTS.as_secs()))
        }
    }
}

/// Каталог пакета bormotograf в окружении, которое поставил uv.
fn package(environment: &Path) -> Option<PathBuf> {
    let libraries = environment.join(if cfg!(windows) { "Lib" } else { "lib" });
    let versions = std::fs::read_dir(&libraries)
        .into_iter()
        .flatten()
        .flatten();
    std::iter::once(libraries)
        .chain(versions.map(|version| version.path()))
        .map(|folder| folder.join("site-packages").join(PACKAGE))
        .find(|package| package.is_dir())
}

#[cfg(windows)]
mod after {
    use super::*;
    use std::time::Instant;

    const EXIT: Duration = Duration::from_secs(60);
    /// Запускатель выходит следом за командой.
    const RELEASE: Duration = Duration::from_secs(30);
    const STEP: Duration = Duration::from_millis(100);

    /// Копия помощника, которая ведёт установку.
    pub fn copy() -> PathBuf {
        crate::models::home().join("update").join("bormotograf.exe")
    }

    /// Убрать копию прошлой установки; она ещё работает - удалит следующая команда.
    pub fn sweep() {
        let copy = copy();
        if copy.is_file() && std::fs::remove_file(&copy).is_ok() {
            let _ = std::fs::remove_dir(copy.parent().unwrap_or(&copy));
        }
    }

    impl Job {
        /// Дождаться выхода update и поставить.
        pub fn install_after(&self) -> Result<u8, String> {
            wait(EXIT, || !process::alive(self.pid));
            let bormo = self.programs.as_ref().map(|folder| folder.join(BORMO));
            // uv не заменил бы занятые файлы и оставил бы установку сломанной
            if bormo.is_some_and(|bormo| !wait(RELEASE, || is_free(&bormo))) {
                return Err(format!(
                    "{PACKAGE} не обновлён: bormo ещё работает в другом окне (chat, live, record \
                     или mcp). Закройте его и повторите bormo update"
                ));
            }
            self.install()
        }
    }

    /// Файл программы не занят: его можно переименовать.
    fn is_free(program: &Path) -> bool {
        let renamed = program.with_extension("check");
        !program.exists()
            || std::fs::rename(program, &renamed)
                .and_then(|()| std::fs::rename(&renamed, program))
                .is_ok()
    }

    fn wait(limit: Duration, is_done: impl Fn() -> bool) -> bool {
        let deadline = Instant::now() + limit;
        while !is_done() {
            if Instant::now() > deadline {
                return false;
            }
            std::thread::sleep(STEP);
        }
        true
    }
}

#[cfg(windows)]
use after::copy;
#[cfg(windows)]
pub use after::sweep;

/// Команда `install РАБОТА`: код выхода - uv.
#[cfg(windows)]
pub fn run(args: &[String]) -> ExitCode {
    let job: Option<Job> = args.first().and_then(|job| serde_json::from_str(job).ok());
    let done = job.ok_or_else(|| "install: нужна работа".to_owned());
    match done.and_then(|job| job.install_after()) {
        Ok(code) => ExitCode::from(code),
        Err(message) => {
            terminal::note(&message);
            ExitCode::FAILURE
        }
    }
}
