//! Когда во время записи звонка звучали подсказки агента (#144): они попадают в дорожку
//! собеседников, и расшифровка записи их выбрасывает.
//!
//! `record` сохраняет их в `said/<хеш пути записи>.json` каталога bormo, `transcribe` читает.

use std::path::{Path, PathBuf};
use std::time::Duration;

use serde::{Deserialize, Serialize};
use sha1::Digest;

use crate::answer::marks;
use crate::disk::{self, Access};
use crate::models;

/// Столько знаков хеша в имени файла.
const DIGITS: usize = 16;
/// Столько же хранятся отпечатки голосов записи.
const KEEP: Duration = Duration::from_secs(30 * 24 * 3600);

#[derive(Default, Deserialize, Serialize)]
struct Said {
    /// Секунды от начала записи.
    said: Vec<(f64, f64)>,
}

fn file(record: &Path) -> PathBuf {
    let path = disk::resolved(record);
    let hash = sha1::Sha1::digest(path.to_string_lossy().as_bytes());
    let hash: String = hash.iter().map(|byte| format!("{byte:02x}")).collect();
    let name = format!("{}.json", &hash[..DIGITS]);
    models::home().join("said").join(name)
}

/// Подсказки во время записи record, секунды от её начала.
pub fn during(record: &Path) -> Vec<(f64, f64)> {
    let text = std::fs::read_to_string(file(record)).unwrap_or_default();
    serde_json::from_str::<Said>(&text).unwrap_or_default().said
}

/// Сохранить подсказки к записи record, шедшей от started до ended; старые отметки - удалить.
pub fn save(record: &Path, started: f64, ended: f64) -> std::io::Result<()> {
    let file = file(record);
    let folder = file.parent().unwrap_or(&file);
    forget_old(folder);
    let played = marks::played(&models::home(), started, ended);
    if played.is_empty() {
        // отметки прежней записи с тем же путём - не этой
        return match std::fs::remove_file(&file) {
            Err(e) if e.kind() != std::io::ErrorKind::NotFound => Err(e),
            _ => Ok(()),
        };
    }
    let said = played
        .iter()
        .map(|(from, to)| (from - started, to - started));
    let said = Said {
        said: said.collect(),
    };
    std::fs::create_dir_all(folder)?;
    disk::write_whole(&file, &serde_json::to_string(&said)?, Access::Common)
}

fn forget_old(folder: &Path) {
    for entry in std::fs::read_dir(folder).into_iter().flatten().flatten() {
        let changed = entry.metadata().and_then(|data| data.modified());
        let age = changed.ok().and_then(|changed| changed.elapsed().ok());
        let is_mark = entry.path().extension().is_some_and(|end| end == "json");
        if is_mark && age.is_some_and(|age| age > KEEP) {
            let _ = std::fs::remove_file(entry.path());
        }
    }
}
