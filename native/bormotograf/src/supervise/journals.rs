//! Журналы звука прошлых запусков: разговор не должен оставаться на диске после сбоя.

use std::path::Path;
use std::time::{Duration, SystemTime};

use serde_json::Value;

use super::process;
use crate::disk;

/// Живой захват пишет в журнал каждые сотые доли секунды.
const FRESH: Duration = Duration::from_secs(60);

/// Удалить журналы, которые никто не пишет, сколько их было.
pub fn remove_stale(journals: &Path) -> usize {
    let entries = std::fs::read_dir(journals).into_iter().flatten().flatten();
    let stale: Vec<_> = entries
        .map(|entry| entry.path())
        .filter(|path| !alive(path))
        .collect();
    for path in &stale {
        disk::remove_tree(path, Duration::from_secs(1));
    }
    stale.len()
}

/// Журнал пишет живой процесс захвата - возможно, другого экземпляра bormo (свой BORMO_MODELS,
/// `serve --foreground`): такой журнал не трогать.
///
/// Живой - если в каталог недавно писали и процесс захвата (pid из info.json) существует; без
/// info.json (устройство ещё открывается) - по одной свежести.
fn alive(path: &Path) -> bool {
    let changed = |path: &Path| std::fs::metadata(path).and_then(|m| m.modified()).ok();
    let files = std::fs::read_dir(path).into_iter().flatten().flatten();
    let times = files.filter_map(|file| changed(&file.path()));
    let Some(newest) = times.chain(changed(path)).max() else {
        return false;
    };
    // время в будущем (перевели часы) - свежий
    let age = SystemTime::now().duration_since(newest).unwrap_or_default();
    if age > FRESH {
        return false;
    }
    let info = std::fs::read_to_string(path.join("info.json"))
        .ok()
        .and_then(|text| serde_json::from_str::<Value>(&text).ok());
    match info {
        Some(info) => {
            let pid = info["pid"].as_u64().and_then(|pid| u32::try_from(pid).ok());
            pid.is_some_and(process::alive)
        }
        None => true,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs::{File, FileTimes};

    #[test]
    fn only_dead_journals_removed() {
        let dir = disk::tests::temp_dir("stale");
        // номер уже вышедшего процесса
        let mut child = std::process::Command::new(std::env::current_exe().unwrap())
            .arg("--list")
            .stdout(std::process::Stdio::null())
            .spawn()
            .unwrap();
        child.wait().unwrap();
        let gone = child.id();
        let make = |name: &str, pid: Option<u32>, old: bool| {
            let journal = dir.join(name);
            std::fs::create_dir(&journal).unwrap();
            if let Some(pid) = pid {
                std::fs::write(journal.join("info.json"), format!(r#"{{"pid": {pid}}}"#)).unwrap();
            }
            std::fs::write(journal.join("000000.pcm"), [0; 10]).unwrap();
            if old {
                let time = SystemTime::now() - Duration::from_secs(600);
                for entry in std::fs::read_dir(&journal).unwrap() {
                    let file = File::options().write(true).open(entry.unwrap().path());
                    let times = FileTimes::new().set_modified(time);
                    file.unwrap().set_times(times).unwrap();
                }
            }
        };
        let me = std::process::id();
        make("живой", Some(me), false);
        make("открывается", None, false); // info.json ещё нет
        make("процесса-нет", Some(gone), false);
        assert_eq!(remove_stale(&dir), 1);
        let mut left: Vec<_> = std::fs::read_dir(&dir)
            .unwrap()
            .map(|e| e.unwrap().file_name().into_string().unwrap())
            .collect();
        left.sort();
        assert_eq!(left, ["живой", "открывается"]);
        // время самого каталога на Windows так не сменить: давность проверяется в Linux и macOS
        #[cfg(unix)]
        {
            make("давно-не-пишут", Some(me), true);
            let time = SystemTime::now() - Duration::from_secs(600);
            let folder = File::open(dir.join("давно-не-пишут")).unwrap();
            folder
                .set_times(FileTimes::new().set_modified(time))
                .unwrap();
            assert_eq!(remove_stale(&dir), 1);
        }
        assert_eq!(remove_stale(&dir.join("нет-такого")), 0);
        std::fs::remove_dir_all(dir).unwrap();
    }
}
