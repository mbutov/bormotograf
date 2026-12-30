//! Идущая запись: отметка о ней и просьба остановиться (`bormo record --stop`).
//!
//! Рядом с настройками: `record.pid` - номер процесса и файл записи, `record.stop` - просьба.

use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use crate::disk::{self, Access};
use crate::terminal::note;
use crate::{config, process, processes};

/// `--stop` ждёт, пока запись допишет файл.
pub const STOP_WAIT: Duration = Duration::from_secs(15);
const STEP: Duration = Duration::from_millis(200);

/// Идущая запись.
#[derive(Debug, Deserialize, PartialEq, Serialize)]
pub struct Running {
    pub pid: u32,
    pub target: String,
}

fn mark_path() -> PathBuf {
    config::path().with_file_name("record.pid")
}

fn request_path() -> PathBuf {
    config::path().with_file_name("record.stop")
}

fn read() -> Option<Running> {
    serde_json::from_str(&std::fs::read_to_string(mark_path()).ok()?).ok()
}

/// Идущая запись; отметку умершей - убрать: её номер мог достаться чужому процессу (#140).
pub fn running() -> Option<Running> {
    let running = read()?;
    if process::alive(running.pid) && processes::is_bormo_running(running.pid) {
        return Some(running);
    }
    let _ = std::fs::remove_file(mark_path());
    None
}

/// Попросить идущую запись остановиться и ждать не дольше limit, пока файл допишется; false - запись
/// не идёт.
pub fn request_stop(limit: Duration) -> bool {
    let Some(running) = running() else {
        let _ = std::fs::remove_file(request_path()); // просьба без записи не нужна
        note("запись не идёт");
        return false;
    };
    let (pid, target) = (running.pid, &running.target);
    if let Err(e) = std::fs::write(request_path(), "") {
        note(&format!("{}: {e}", request_path().display()));
    }
    let deadline = Instant::now() + limit;
    while Instant::now() < deadline {
        // что это bormo, running() уже проверил: дальше хватит отметки и номера
        if !mark_path().exists() || !process::alive(pid) {
            note(&format!("запись остановлена: {target}"));
            return true;
        }
        std::thread::sleep(STEP);
    }
    note(&format!(
        "запись останавливается, файл ещё дописывается: {target} (pid {pid})"
    ));
    true
}

/// Отметка этой записи; уронить - убрать.
pub struct Mark;

impl Mark {
    pub fn new(target: &Path) -> Result<Self, String> {
        let _ = std::fs::remove_file(request_path()); // просьба, оставшаяся от прошлой записи
        let running = Running {
            pid: std::process::id(),
            target: target.to_string_lossy().into_owned(),
        };
        let text = serde_json::to_string(&running).map_err(|e| e.to_string())?;
        let path = mark_path();
        let folder = path.parent().unwrap_or(&path);
        std::fs::create_dir_all(folder)
            .and_then(|()| disk::write_whole(&path, &text, Access::Common))
            .map_err(|e| format!("{}: {e}", path.display()))?;
        Ok(Self)
    }

    /// Пришла просьба `bormo record --stop`; она снята.
    pub fn is_stop_asked(&self) -> bool {
        std::fs::remove_file(request_path()).is_ok()
    }
}

impl Drop for Mark {
    fn drop(&mut self) {
        // не чужую: вторая запись могла начаться позже
        if read().is_some_and(|running| running.pid == std::process::id()) {
            let _ = std::fs::remove_file(mark_path());
        }
    }
}
