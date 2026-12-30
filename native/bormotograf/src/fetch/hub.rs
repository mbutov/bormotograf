//! Файлы репозитория Hugging Face в его общем кэше.
//!
//! Раскладка кэша - как у huggingface_hub, чтобы одну модель не скачивали дважды разные
//! программы: `models--org--name/blobs/СУММА` и ссылка на неё из `snapshots/КОММИТ/ПУТЬ`; где
//! ссылок нет (Windows без режима разработчика) - сам файл в snapshots. Замок - тот же файл
//! `.locks/models--org--name/СУММА.lock`, недокачанное - `blobs/СУММА.incomplete`.

use std::collections::HashSet;
use std::fs::{File, TryLockError};
use std::io::ErrorKind;
use std::path::{Component, Path, PathBuf};
use std::sync::Mutex;
use std::time::Duration;

use serde::Deserialize;

use super::hash::Hash;
use super::meter::Meter;
use super::transfer::{Network, download};
use crate::models::{HubModel, hub_cache};

const DEFAULT_ENDPOINT: &str = "https://huggingface.co";
/// Файлов одновременно: в словаре espeak-ng их больше трёхсот, почти все мелкие.
const PARALLEL: usize = 8;
const LOCK_PAUSE: Duration = Duration::from_millis(200);

/// Что скачать и куда.
pub struct Snapshot {
    model: HubModel,
    cache: PathBuf,
    endpoint: String,
    /// Модель, скачанная прежними версиями bormo: файл или каталог. Совпавшее по сумме берётся
    /// отсюда, сам он не меняется.
    legacy: Option<PathBuf>,
}

/// Ответ `api/models/ИМЯ/revision/КОММИТ?blobs=true`.
#[derive(Deserialize)]
struct Revision {
    #[serde(default)]
    siblings: Vec<Sibling>,
}

#[derive(Clone, Deserialize)]
struct Sibling {
    rfilename: String,
    #[serde(rename = "blobId")]
    blob_id: Option<String>,
    size: Option<u64>,
    lfs: Option<Lfs>,
}

#[derive(Clone, Deserialize)]
struct Lfs {
    sha256: String,
    size: u64,
}

/// Файл, которого в кэше нет.
struct Item {
    path: String,
    hash: Hash,
    size: u64,
}

/// Адрес сервера без косой черты на конце; пустой - как не заданный.
fn endpoint(given: Option<String>) -> String {
    let given = given.unwrap_or_default();
    match given.trim_end_matches('/') {
        "" => DEFAULT_ENDPOINT.into(),
        text => text.into(),
    }
}

/// Ключ доступа - только своему зеркалу: модели bormo открыты, Hugging Face он ни к чему.
fn token(endpoint: &str, given: Option<String>) -> Option<String> {
    given.filter(|token| endpoint != DEFAULT_ENDPOINT && !token.is_empty())
}

impl Snapshot {
    pub fn new(model: HubModel, legacy: Option<PathBuf>) -> Self {
        Self {
            model,
            cache: hub_cache(),
            endpoint: endpoint(std::env::var("HF_ENDPOINT").ok()),
            legacy,
        }
    }

    /// Скачать недостающее; сколько файлов взято из legacy.
    pub fn get(&self, meter: &Meter) -> Result<usize, String> {
        let network = Network::new(
            &self.endpoint,
            token(&self.endpoint, std::env::var("HF_TOKEN").ok()),
        );
        let items = self.missing(&network, meter)?;
        let blobs = self.store().join("blobs");
        create_dir(&blobs)?;
        // положенное сюда этим запуском: без ссылок оно в snapshots, а здесь лишнее
        let created = Mutex::new(HashSet::new());
        let imported = self.import(&items, &created, meter)?;
        let mut seen = HashSet::new();
        let wanted: Vec<&Item> = items
            .iter()
            .filter(|item| !blobs.join(item.hash.text()).exists() && seen.insert(&item.hash))
            .collect();
        meter.set_total(wanted.iter().map(|item| item.size).sum());
        self.download_all(&network, &wanted, &created, meter)?;
        let created = created.into_inner().unwrap_or_else(|e| e.into_inner());
        self.place(&items, &created)?;
        Ok(imported)
    }

    fn folder(&self) -> String {
        format!("models--{}", self.model.repo.replace('/', "--"))
    }

    fn store(&self) -> PathBuf {
        self.cache.join(self.folder())
    }

    fn pointer(&self, path: &str) -> PathBuf {
        let mut pointer = self.store().join("snapshots").join(&self.model.revision);
        pointer.extend(path.split('/'));
        pointer
    }

    fn url(&self, path: &str) -> String {
        format!(
            "{}/{}/resolve/{}/{}",
            self.endpoint,
            self.model.repo,
            self.model.revision,
            encoded(path)
        )
    }

    /// Нужные файлы, которых в snapshots ещё нет, с размерами и суммами.
    fn missing(&self, network: &Network, meter: &Meter) -> Result<Vec<Item>, String> {
        let url = format!(
            "{}/api/models/{}/revision/{}?blobs=true",
            self.endpoint, self.model.repo, self.model.revision
        );
        let revision: Revision = serde_json::from_slice(&network.text(&url, meter)?)
            .map_err(|e| format!("{url}: непонятный ответ, {e}"))?;
        select(&self.model.files, &revision.siblings)?
            .into_iter()
            .filter(|sibling| !self.pointer(&sibling.rfilename).exists())
            .map(|sibling| self.describe(network, sibling))
            .collect()
    }

    /// Сумма и размер файла; зеркало без них в списке файлов сообщает их в заголовках.
    fn describe(&self, network: &Network, sibling: &Sibling) -> Result<Item, String> {
        let path = sibling.rfilename.clone();
        let known = match (&sibling.lfs, &sibling.blob_id, sibling.size) {
            (Some(lfs), ..) => Some((lfs.sha256.clone(), lfs.size)),
            (None, Some(id), Some(size)) => Some((id.clone(), size)),
            _ => None,
        };
        let (sum, size) = match known {
            Some(known) => known,
            None => {
                let headers = network.head(&self.url(&path))?;
                let text = |name: &str| headers.get(name).and_then(|value| value.to_str().ok());
                let sum = text("x-linked-etag").or_else(|| text("etag")).unwrap_or("");
                let size = text("x-linked-size").or_else(|| text("content-length"));
                (
                    sum.trim_start_matches("W/").trim_matches('"').to_string(),
                    size.and_then(|size| size.parse().ok())
                        .ok_or(format!("{path}: сервер не сообщил размер"))?,
                )
            }
        };
        let hash = Hash::parse(&sum).ok_or(format!("{path}: сервер не сообщил сумму"))?;
        Ok(Item { path, hash, size })
    }

    /// Взять из прежнего каталога файлы с той же суммой; число взятых.
    fn import(
        &self,
        items: &[Item],
        created: &Mutex<HashSet<Hash>>,
        meter: &Meter,
    ) -> Result<usize, String> {
        let Some(legacy) = &self.legacy else {
            return Ok(0);
        };
        let mut imported = 0;
        for item in items {
            let local = if legacy.is_file() {
                if legacy.file_name().and_then(|name| name.to_str()) != Some(&item.path) {
                    continue;
                }
                legacy.clone()
            } else {
                legacy.join(&item.path)
            };
            let same = std::fs::metadata(&local).is_ok_and(|data| data.len() == item.size)
                && item.hash.matches(&local, meter).unwrap_or(false);
            if !same {
                continue;
            }
            let blob = self.store().join("blobs").join(item.hash.text());
            if !blob.exists() {
                share(&local, &blob).map_err(|e| format!("{}: {e}", blob.display()))?;
                mark(created, &item.hash);
            }
            imported += 1;
        }
        Ok(imported)
    }

    fn download_all(
        &self,
        network: &Network,
        items: &[&Item],
        created: &Mutex<HashSet<Hash>>,
        meter: &Meter,
    ) -> Result<(), String> {
        let queue = Mutex::new(items.iter());
        let failure = Mutex::new(None);
        std::thread::scope(|scope| {
            for _ in 0..PARALLEL.min(items.len()) {
                scope.spawn(|| {
                    while failure.lock().is_ok_and(|text| text.is_none()) {
                        let Some(item) = queue.lock().ok().and_then(|mut rest| rest.next()) else {
                            break;
                        };
                        match self.download_blob(network, item, meter) {
                            Ok(true) => mark(created, &item.hash),
                            Ok(false) => {}
                            Err(text) => {
                                if let Ok(mut first) = failure.lock() {
                                    first.get_or_insert(text);
                                }
                            }
                        }
                    }
                });
            }
        });
        match failure.into_inner().unwrap_or_else(|e| e.into_inner()) {
            Some(text) => Err(text),
            None => Ok(()),
        }
    }

    /// Скачать содержимое в blobs; false - пока ждали замка, его скачала другая программа.
    fn download_blob(&self, network: &Network, item: &Item, meter: &Meter) -> Result<bool, String> {
        let _lock = self.lock(&item.hash, meter);
        let blob = self.store().join("blobs").join(item.hash.text());
        if blob.exists() {
            meter.add(item.size);
            return Ok(false);
        }
        let part = blob.with_extension("incomplete");
        let url = self.url(&item.path);
        download(
            network,
            &url,
            &part,
            Some(item.size),
            Some(&item.hash),
            meter,
        )?;
        std::fs::rename(&part, &blob).map_err(|e| format!("{}: {e}", blob.display()))?;
        Ok(true)
    }

    /// Замок файла, общий с huggingface_hub. None - файловая система замков не умеет.
    fn lock(&self, hash: &Hash, meter: &Meter) -> Option<File> {
        let folder = self.cache.join(".locks").join(self.folder());
        std::fs::create_dir_all(&folder).ok()?;
        let path = folder.join(format!("{}.lock", hash.text()));
        let file = File::options()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(path)
            .ok()?;
        let mut told = false;
        loop {
            match file.try_lock() {
                Ok(()) => return Some(file),
                Err(TryLockError::WouldBlock) => {
                    if !told {
                        eprintln!("# эту модель уже скачивает другая программа, жду её");
                        told = true;
                    }
                    meter.beat();
                    std::thread::sleep(LOCK_PAUSE);
                }
                Err(TryLockError::Error(_)) => return None,
            }
        }
    }

    /// Файлы на свои места в snapshots - когда скачаны все: прерванная загрузка не оставит
    /// каталог, похожий на готовый.
    fn place(&self, items: &[Item], created: &HashSet<Hash>) -> Result<(), String> {
        let blobs = self.store().join("blobs");
        let mut spare = HashSet::new();
        for item in items {
            let pointer = self.pointer(&item.path);
            if let Some(folder) = pointer.parent() {
                create_dir(folder)?;
            }
            let linked = place_one(&blobs.join(item.hash.text()), &pointer, &item.path)
                .map_err(|e| format!("{}: {e}", pointer.display()))?;
            if !linked && created.contains(&item.hash) {
                spare.insert(&item.hash);
            }
        }
        for hash in spare {
            let _ = std::fs::remove_file(blobs.join(hash.text()));
        }
        Ok(())
    }
}

/// Файл path репозитория из blob в pointer; true - ссылкой.
fn place_one(blob: &Path, pointer: &Path, path: &str) -> std::io::Result<bool> {
    if !is_set("HF_HUB_DISABLE_SYMLINKS") {
        // из snapshots/КОММИТ/ПУТЬ: вверх на КОММИТ, snapshots и каталоги пути
        let mut target: PathBuf = std::iter::repeat_n("..", path.split('/').count() + 1).collect();
        target.push("blobs");
        target.extend(blob.file_name());
        match symlink(&target, pointer) {
            Ok(()) => return Ok(true),
            // положила другая программа - ей и решать, ссылкой ли
            Err(e) if e.kind() == ErrorKind::AlreadyExists => return Ok(true),
            Err(_) => {}
        }
    }
    match share(blob, pointer) {
        Err(e) if e.kind() == ErrorKind::AlreadyExists => Ok(false),
        done => done.map(|()| false),
    }
}

/// Переменная-выключатель, как её понимает huggingface_hub.
fn is_set(name: &str) -> bool {
    std::env::var(name)
        .is_ok_and(|value| ["1", "on", "yes", "true"].contains(&value.to_lowercase().as_str()))
}

#[cfg(unix)]
use std::os::unix::fs::symlink;
#[cfg(windows)]
use std::os::windows::fs::symlink_file as symlink;

/// Тот же файл под вторым именем: жёсткой ссылкой, на другом диске - копией.
fn share(source: &Path, target: &Path) -> std::io::Result<()> {
    match std::fs::hard_link(source, target) {
        Err(e) if e.kind() != ErrorKind::AlreadyExists => {
            let copy = target.with_extension(format!("{}.tmp", std::process::id()));
            std::fs::copy(source, &copy)?;
            std::fs::rename(&copy, target)
        }
        done => done,
    }
}

fn mark(created: &Mutex<HashSet<Hash>>, hash: &Hash) {
    created
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .insert(hash.clone());
}

fn create_dir(path: &Path) -> Result<(), String> {
    std::fs::create_dir_all(path).map_err(|e| format!("{}: {e}", path.display()))
}

/// Файлы репозитория по списку wanted. Чего в репозитории нет - ошибка: коммит закреплён.
fn select<'a>(wanted: &[String], siblings: &'a [Sibling]) -> Result<Vec<&'a Sibling>, String> {
    let mut found = Vec::new();
    for pattern in wanted {
        let before = found.len();
        found.extend(
            siblings
                .iter()
                .filter(|sibling| match pattern.strip_suffix("**") {
                    Some(folder) => sibling.rfilename.starts_with(folder),
                    None => sibling.rfilename == *pattern,
                }),
        );
        if found.len() == before {
            return Err(format!("в репозитории нет {pattern}"));
        }
    }
    match found.iter().find(|sibling| !inside(&sibling.rfilename)) {
        Some(bad) => Err(format!("недопустимое имя файла {:?}", bad.rfilename)),
        None => Ok(found),
    }
}

/// Путь не выводит из каталога модели.
fn inside(path: &str) -> bool {
    !path.contains(['\\', ':'])
        && Path::new(path)
            .components()
            .all(|part| matches!(part, Component::Normal(_)))
}

/// Путь для адреса: всё, кроме заведомо безопасного, - кодами %XX.
fn encoded(path: &str) -> String {
    path.bytes()
        .map(|byte| match byte {
            b'/' | b'-' | b'.' | b'_' | b'~' => char::from(byte).to_string(),
            byte if byte.is_ascii_alphanumeric() => char::from(byte).to_string(),
            byte => format!("%{byte:02X}"),
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn siblings(names: &[&str]) -> Vec<Sibling> {
        names
            .iter()
            .map(|name| Sibling {
                rfilename: name.to_string(),
                blob_id: None,
                size: None,
                lfs: None,
            })
            .collect()
    }

    fn chosen(wanted: &[&str], names: &[&str]) -> Result<Vec<String>, String> {
        let wanted: Vec<String> = wanted.iter().map(|s| s.to_string()).collect();
        let all = siblings(names);
        select(&wanted, &all).map(|found| {
            found
                .iter()
                .map(|sibling| sibling.rfilename.clone())
                .collect()
        })
    }

    #[test]
    fn selection() {
        let names = ["a.onnx", "data/ru", "data/lang/x", "data.txt", "b.onnx"];
        assert_eq!(
            chosen(&["a.onnx", "data/**"], &names).unwrap(),
            ["a.onnx", "data/ru", "data/lang/x"]
        );
        assert!(chosen(&["c.onnx"], &names).is_err());
        assert!(chosen(&["other/**"], &names).is_err());
    }

    #[test]
    fn names_stay_inside() {
        for bad in ["d/../../x", "d/..\\x", "d/C:x"] {
            assert!(chosen(&["d/**"], &[bad]).is_err(), "{bad}");
        }
        assert!(!inside("/etc/passwd"));
        assert!(inside("espeak-ng-data/voices/!v/Alex"));
    }

    #[test]
    fn token_only_for_own_mirror() {
        let given = || Some("x".to_string());
        assert_eq!(token(DEFAULT_ENDPOINT, given()), None);
        assert_eq!(token("https://hub.example.org", given()), given());
        assert_eq!(token("https://hub.example.org", Some(String::new())), None);
    }

    #[test]
    fn addresses() {
        assert_eq!(encoded("a/!v/б c"), "a/%21v/%D0%B1%20c");
        assert_eq!(endpoint(None), DEFAULT_ENDPOINT);
        assert_eq!(endpoint(Some(String::new())), DEFAULT_ENDPOINT);
        assert_eq!(
            endpoint(Some("https://hf-mirror.com/".into())),
            "https://hf-mirror.com"
        );
    }
}
