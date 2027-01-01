//! Получить модель: из общего кэша Hugging Face, а если он недоступен - из запасного источника.
//!
//! * Модели с Hugging Face - в его общем кэше: их не скачивают заново другие программы, а bormo - их.
//! * Hugging Face не отвечает - архив с GitHub, в каталог bormo; час к Hugging Face не обращаемся.
//! * Скачанное прежними версиями в каталог bormo переходит в общий кэш: совпавшее по сумме
//!   перекладывается, скачивается только недостающее.

use std::env::consts::DLL_EXTENSION;
use std::fs::File;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::Duration;

use super::catalog::{HubModel, Packed, Single, WebFile};
use super::place;
use crate::fetch::{self, Failure};

/// Hugging Face не ответил - столько не пробовать, брать модели из каталога bormo.
const HUB_RETRY: Duration = Duration::from_secs(3600);
/// Временное старше этого осталось от прерванной загрузки.
const STALE: Duration = Duration::from_secs(24 * 3600);
/// Чтобы долгая загрузка не казалась зависанием.
const LONG: &str = "один раз, может занять несколько минут";
const REASON_CHARS: usize = 200;
const OFFLINE_HINT: &str = "а HF_HUB_OFFLINE=1 запрещает сеть";

/// Каталог bormo и срок молчания сети.
pub struct Store {
    pub home: PathBuf,
    pub timeout: Duration,
}

impl Store {
    pub fn open(timeout: Duration) -> Result<Self, Failure> {
        let home = place::home();
        std::fs::create_dir_all(&home).map_err(|e| disk(&home, &e))?;
        Ok(Self { home, timeout })
    }

    /// Модель из общего кэша, а чего там нет - скачать; None - Hugging Face недоступен или сеть запрещена.
    pub fn snapshot_of(&self, model: &HubModel) -> Option<PathBuf> {
        let snapshot = place::snapshot(model);
        if place::complete(&snapshot, model) {
            return Some(snapshot);
        }
        let legacy = self.home.join(&model.name);
        if self.hub_is_down() && place::complete(&legacy, model) || place::offline() {
            return None;
        }
        let known = legacy.exists();
        if !known {
            eprintln!("скачиваю {} с Hugging Face - {LONG}", model.repo);
        }
        match fetch::from_hub(model, known.then(|| legacy.clone()), self.timeout) {
            Ok(imported) if imported > 0 => {
                eprintln!(
                    "# {}: в кэш Hugging Face перенесено файлов - {imported}",
                    model.name
                );
            }
            Ok(_) => {}
            Err(reason) => {
                eprintln!("# Hugging Face недоступен: {}", cut(&reason));
                let _ = File::create(self.down_marker());
                return None;
            }
        }
        let _ = std::fs::remove_file(self.down_marker());
        let _ = if legacy.is_dir() {
            std::fs::remove_dir_all(&legacy)
        } else {
            std::fs::remove_file(&legacy)
        };
        Some(snapshot)
    }

    fn down_marker(&self) -> PathBuf {
        self.home.join("hf-unavailable")
    }

    /// Hugging Face недавно не отвечал.
    pub fn hub_is_down(&self) -> bool {
        age(&self.down_marker()).is_some_and(|age| age < HUB_RETRY)
    }

    /// Каталог модели из нескольких файлов.
    pub fn packed(&self, model: &Packed) -> Result<PathBuf, Failure> {
        if let Some(path) = self.snapshot_of(&model.hub) {
            return Ok(path);
        }
        let legacy = self.home.join(&model.hub.name);
        if legacy.is_dir() && !place::complete(&legacy, &model.hub) {
            if place::offline() {
                // недокачанное не удалять: скачать заново всё равно нельзя
                return Err(Failure::Refused(format!(
                    "модель {} скачана не полностью, {OFFLINE_HINT}: докачать - bormo setup без \
                     HF_HUB_OFFLINE",
                    model.hub.name
                )));
            }
            let _ = std::fs::remove_dir_all(&legacy);
        }
        self.unpacked(&model.archive)
    }

    /// Файл модели из одного файла.
    pub fn single(&self, model: &Single) -> Result<PathBuf, Failure> {
        match self.snapshot_of(&model.hub) {
            Some(path) => Ok(path.join(&model.file.name)),
            None => self.file(&model.file),
        }
    }

    /// Файл не с Hugging Face - в каталоге bormo.
    pub fn file(&self, file: &WebFile) -> Result<PathBuf, Failure> {
        let target = self.home.join(&file.name);
        if target.is_file() {
            return Ok(target);
        }
        let staging = Staging::new(&self.home, &file.name)?;
        let fresh = staging.path.join(&file.name);
        self.download(file, &fresh)?;
        settle(&fresh, &target, Path::is_file)?;
        Ok(target)
    }

    /// Каталог из архива: сам каталог называется так же.
    pub fn unpacked(&self, archive: &WebFile) -> Result<PathBuf, Failure> {
        let name = archive.name.trim_end_matches(".tar.bz2");
        let target = self.home.join(name);
        if target.is_dir() {
            return Ok(target);
        }
        let staging = Staging::new(&self.home, name)?;
        let packed = staging.path.join(&archive.name);
        self.download(archive, &packed)?;
        unpack(&packed, &staging.path)
            .map_err(|e| Failure::Download(format!("{}: {e}", archive.name)))?;
        settle(&staging.path.join(name), &target, Path::is_dir)?;
        Ok(target)
    }

    /// Каталог с библиотеками из пакета Python (.whl): сам каталог называется как пакет.
    pub fn libraries(&self, package: &WebFile) -> Result<PathBuf, Failure> {
        let name = package.name.trim_end_matches(".whl");
        let target = self.home.join(name);
        if target.is_dir() {
            return Ok(target);
        }
        let staging = Staging::new(&self.home, name)?;
        let packed = staging.path.join(&package.name);
        self.download(package, &packed)?;
        let fresh = staging.path.join("lib");
        unpack_libraries(&packed, &fresh)
            .map_err(|e| Failure::Download(format!("{}: {e}", package.name)))?;
        settle(&fresh, &target, Path::is_dir)?;
        Ok(target)
    }

    pub fn download(&self, file: &WebFile, target: &Path) -> Result<(), Failure> {
        if place::offline() {
            return Err(Failure::Refused(format!(
                "нет модели {}, {OFFLINE_HINT}: скачать - bormo setup без HF_HUB_OFFLINE",
                file.name
            )));
        }
        eprintln!("скачиваю {} - {LONG}", file.url);
        let sum = fetch::Hash::parse(&file.sha256).ok_or_else(|| {
            Failure::Refused(format!("{}: не сумма {:?}", file.name, file.sha256))
        })?;
        fetch::from_web(&file.url, target, Some(sum), self.timeout).map_err(Failure::Download)
    }
}

/// Готовое - на место; другой процесс успел раньше - оставить его.
pub fn settle(fresh: &Path, target: &Path, ready: fn(&Path) -> bool) -> Result<(), Failure> {
    match std::fs::rename(fresh, target) {
        Err(e) if !ready(target) => Err(disk(target, &e)),
        _ => Ok(()),
    }
}

pub fn disk(path: &Path, error: &std::io::Error) -> Failure {
    Failure::Download(format!("{}: {error}", path.display()))
}

pub fn cut(text: &str) -> String {
    text.chars().take(REASON_CHARS).collect()
}

fn age(path: &Path) -> Option<Duration> {
    path.metadata().ok()?.modified().ok()?.elapsed().ok()
}

fn unpack(archive: &Path, target: &Path) -> std::io::Result<()> {
    let packed = std::io::BufReader::new(File::open(archive)?);
    untar(bzip2::bufread::MultiBzDecoder::new(packed), target)
}

/// Распаковать, не выходя из каталога target; ссылок и устройств в архивах bormo и моделей не бывает.
pub fn untar(archive: impl std::io::Read, target: &Path) -> std::io::Result<()> {
    let mut entries = tar::Archive::new(archive);
    for entry in entries.entries()? {
        let mut entry = entry?;
        let kind = entry.header().entry_type();
        if !(kind.is_file() || kind.is_dir()) || !entry.unpack_in(target)? {
            let name = entry.path()?.display().to_string();
            return Err(std::io::Error::other(format!(
                "архив с недопустимым элементом {name}"
            )));
        }
    }
    Ok(())
}

/// Библиотеки из каталога lib пакета - в каталог target, остальное не нужно.
fn unpack_libraries(package: &Path, target: &Path) -> std::io::Result<()> {
    std::fs::create_dir(target)?;
    let mut archive = zip::ZipArchive::new(File::open(package)?)?;
    for index in 0..archive.len() {
        let mut entry = archive.by_index(index)?;
        // путь из чужого архива: берётся только имя файла
        let Some(path) = entry.enclosed_name() else {
            continue;
        };
        let is_library = path.parent().is_some_and(|folder| folder.ends_with("lib"))
            && path.extension().is_some_and(|kind| kind == DLL_EXTENSION);
        if let Some(name) = path.file_name().filter(|_| is_library) {
            std::io::copy(&mut entry, &mut File::create(target.join(name))?)?;
        }
    }
    Ok(())
}

/// Каталог, где готовится модель; удаляется вместе со значением.
///
/// Рядом с местом модели, а не во временном каталоге системы: перенос оттуда был бы копированием,
/// а в Windows файлы сохранили бы закрытые права того каталога (#253).
pub struct Staging {
    pub path: PathBuf,
}

impl Staging {
    pub fn new(parent: &Path, name: &str) -> Result<Self, Failure> {
        static NUMBER: AtomicU32 = AtomicU32::new(0);
        let prefix = format!(".{name}.");
        forget_stale(parent, &prefix);
        let number = NUMBER.fetch_add(1, Ordering::Relaxed);
        let path = parent.join(format!("{prefix}{}.{number}.tmp", std::process::id()));
        let _ = std::fs::remove_dir_all(&path);
        std::fs::create_dir_all(&path).map_err(|e| disk(&path, &e))?;
        Ok(Self { path })
    }
}

impl Drop for Staging {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.path);
    }
}

/// Удалить оставшееся от загрузок, прерванных вместе с процессом.
fn forget_stale(parent: &Path, prefix: &str) {
    for entry in std::fs::read_dir(parent).into_iter().flatten().flatten() {
        let name = entry.file_name().to_string_lossy().into_owned();
        let ours = name.starts_with(prefix) && name.ends_with(".tmp");
        if ours && age(&entry.path()).is_some_and(|age| age > STALE) {
            let _ = std::fs::remove_dir_all(entry.path());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;
    use std::io::Write;

    fn archive(path: &Path, name: &str, kind: tar::EntryType) {
        let packed =
            bzip2::write::BzEncoder::new(File::create(path).unwrap(), bzip2::Compression::fast());
        let mut builder = tar::Builder::new(packed);
        let mut header = tar::Header::new_gnu();
        header.set_entry_type(kind);
        // имя - прямо в заголовок: set_path не даёт записать ".."
        header.as_gnu_mut().unwrap().name[..name.len()].copy_from_slice(name.as_bytes());
        if kind.is_symlink() {
            header.set_link_name("/etc/passwd").unwrap();
        }
        header.set_size(0);
        header.set_mode(0o644);
        header.set_cksum();
        builder.append(&header, std::io::empty()).unwrap();
        builder
            .into_inner()
            .unwrap()
            .finish()
            .unwrap()
            .flush()
            .unwrap();
    }

    #[test]
    fn archive_stays_inside() {
        let root = temp_dir("unpack");
        let packed = root.join("m.tar.bz2");
        let target = root.join("target");
        std::fs::create_dir(&target).unwrap();
        archive(&packed, "m/model.onnx", tar::EntryType::Regular);
        unpack(&packed, &target).unwrap();
        assert!(target.join("m/model.onnx").is_file());
        for (name, kind) in [
            ("../evil", tar::EntryType::Regular),
            ("m/link", tar::EntryType::Symlink),
        ] {
            archive(&packed, name, kind);
            assert!(unpack(&packed, &target).is_err(), "{name}");
        }
        assert!(!root.join("evil").exists());
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn only_libraries_from_package() {
        let root = temp_dir("libraries");
        let package = root.join("p.whl");
        let mut packed = zip::ZipWriter::new(File::create(&package).unwrap());
        let library = format!("libone.{DLL_EXTENSION}");
        for name in [
            format!("sherpa_onnx/lib/{library}"),
            "sherpa_onnx/lib/one.lib".into(),
            format!("sherpa_onnx/other.{DLL_EXTENSION}"),
            format!("../lib/evil.{DLL_EXTENSION}"),
        ] {
            let options = zip::write::SimpleFileOptions::default();
            packed.start_file(name, options).unwrap();
            packed.write_all(b"x").unwrap();
        }
        packed.finish().unwrap();
        let target = root.join("target");
        unpack_libraries(&package, &target).unwrap();
        let found = std::fs::read_dir(&target).unwrap().flatten();
        let found: Vec<_> = found.map(|entry| entry.file_name()).collect();
        assert_eq!(found, [library.as_str()]);
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn staging_leaves_nothing() {
        let root = temp_dir("staging");
        let first = Staging::new(&root, "m").unwrap();
        let second = Staging::new(&root, "m").unwrap();
        assert_ne!(first.path, second.path);
        drop((first, second));
        assert_eq!(std::fs::read_dir(&root).unwrap().count(), 0);
        std::fs::remove_dir_all(&root).unwrap();
    }
}
