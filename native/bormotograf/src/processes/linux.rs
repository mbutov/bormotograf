//! Linux: процессы из /proc, без ps - в минимальных системах и образах его нет (#123).

use std::os::unix::fs::MetadataExt;
use std::path::Path;

use super::Process;

pub fn list() -> Result<Vec<Process>, String> {
    // SAFETY: getuid без условий.
    let me = unsafe { libc::getuid() };
    let folders = std::fs::read_dir("/proc").map_err(|e| format!("/proc: {e}"))?;
    let own = folders.flatten().filter_map(|folder| {
        let pid = folder.file_name().to_str()?.parse().ok()?;
        let is_own = folder.metadata().ok()?.uid() == me;
        is_own.then(|| read(pid, &folder.path()))?
    });
    Ok(own.collect())
}

/// None - процесс вышел, пока читали.
fn read(pid: u32, folder: &Path) -> Option<Process> {
    let text = |name: &str| {
        let bytes = std::fs::read(folder.join(name)).ok()?;
        Some(String::from_utf8_lossy(&bytes).into_owned())
    };
    let stat = text("stat")?; // "pid (имя) состояние ppid ...", в имени бывают и скобки, и пробелы
    let parent = stat
        .rsplit_once(')')?
        .1
        .split_whitespace()
        .nth(1)?
        .parse()
        .ok()?;
    let line = text("cmdline")?;
    Some(Process {
        pid,
        parent,
        program: text("comm")?.trim().to_owned(),
        words: line
            .trim_end_matches('\0')
            .split('\0')
            .map(str::to_owned)
            .collect(),
    })
}
