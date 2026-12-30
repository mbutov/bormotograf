//! Отпечатки говорящих отдельных записей: `voices/records/<расшифровка>-<хеш пути>.json` каталога
//! bormo, `{метка: {"seconds", "embedding"}}`.
//!
//! Нужны, только пока говорящим подбирают имена: через KEEP без изменений удаляются.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};
use sha1::Digest;

use super::print::Print;
use super::{ensure_folder, folder, reference};
use crate::disk::{self, Access};

const KEEP: Duration = Duration::from_hours(30 * 24);
/// Цифр хеша в имени файла.
const DIGITS: usize = 8;

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Voice {
    pub seconds: f64,
    pub embedding: Print,
}

pub type Voices = BTreeMap<String, Voice>;

/// Имя файла отпечатков расшифровки: её имя и хеш полного пути.
///
/// По одному имени записи с одинаковым названием в разных каталогах делили бы один файл, и `bormo
/// name` запоминал бы под именем человека голос из другой записи.
fn key(transcript: &Path) -> String {
    let path = disk::resolved(transcript);
    let hash: String = sha1::Sha1::digest(path.to_string_lossy().as_bytes())
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    format!("{}-{}", stem(&path), &hash[..DIGITS])
}

fn stem(path: &Path) -> String {
    let stem = path.file_stem().unwrap_or_default();
    stem.to_string_lossy().into_owned()
}

/// В своём каталоге: запись с именем "reference" не затирает справочник.
fn own_folder() -> PathBuf {
    folder().join("records")
}

/// Файл отпечатков ровно этой расшифровки.
pub fn path(transcript: &Path) -> PathBuf {
    own_folder().join(format!("{}.json", key(transcript)))
}

/// Файл отпечатков расшифровки, в том числе перемещённой или сделанной прежней версией bormo (по
/// одному имени).
pub fn find(transcript: &Path) -> PathBuf {
    let own = path(transcript);
    if own.exists() {
        return own;
    }
    let stem = stem(&disk::resolved(transcript));
    let moved: Vec<PathBuf> = files_in(&own_folder())
        .into_iter()
        .filter(|file| is_key_of(file, &stem))
        .collect();
    if let [moved] = &moved[..] {
        return moved.clone();
    }
    let older = [own_folder(), folder()].map(|folder| folder.join(format!("{stem}.json")));
    let found = older
        .into_iter()
        .find(|file| file.exists() && *file != reference::path());
    found.unwrap_or(own)
}

/// Файл назван по расшифровке stem: `<stem>-<хеш>.json`.
fn is_key_of(file: &Path, stem: &str) -> bool {
    let name = self::stem(file);
    let hash = name.strip_prefix(stem).and_then(|x| x.strip_prefix('-'));
    hash.is_some_and(|hash| hash.chars().count() == DIGITS)
}

pub fn save(file: &Path, voices: &Voices) -> Result<(), String> {
    ensure_folder(&folder())?;
    ensure_folder(&own_folder())?;
    let text = serde_json::to_string(voices).map_err(|e| e.to_string())?;
    disk::write_whole(file, &text, Access::Owner).map_err(|e| format!("{}: {e}", file.display()))
}

/// Содержимое файла голосов; None - его нет.
pub fn read<T: DeserializeOwned>(path: &Path) -> Result<Option<T>, String> {
    let text = match std::fs::read_to_string(path) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        text => text.map_err(|e| format!("{}: {e}", path.display()))?,
    };
    let found = serde_json::from_str(&text);
    found.map_err(|e| format!("{}: {e}", path.display()))
}

fn files_in(folder: &Path) -> Vec<PathBuf> {
    let files = std::fs::read_dir(folder).into_iter().flatten().flatten();
    let mut files: Vec<PathBuf> = files
        .map(|entry| entry.path())
        .filter(|file| file.extension().is_some_and(|kind| kind == "json"))
        .collect();
    files.sort();
    files
}

/// Файлы всех записей: и прежние (до 0.7.0 они лежали рядом со справочником).
fn all() -> impl Iterator<Item = PathBuf> {
    let files = [own_folder(), folder()].into_iter();
    let files = files.flat_map(|folder| files_in(&folder));
    files.filter(|file| *file != reference::path())
}

/// Удалить отпечатки записей, к которым не возвращались KEEP.
pub fn forget_old() {
    for file in all() {
        let changed = std::fs::metadata(&file).and_then(|data| data.modified());
        let age = changed.map(|at| SystemTime::now().duration_since(at).unwrap_or_default());
        if age.is_ok_and(|age| age > KEEP) {
            let _ = std::fs::remove_file(file);
        }
    }
}

/// Убрать человека из отпечатков всех записей.
pub fn forget(name: &str) -> Result<(), String> {
    for file in all() {
        let mut voices: Voices = read(&file)?.unwrap_or_default();
        if voices.remove(name).is_some() {
            save(&file, &voices)?;
        }
    }
    Ok(())
}
