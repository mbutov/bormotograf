//! Скачивание файлов и моделей (#235).
//!
//! `bormotograf fetch --url URL --to ФАЙЛ [--sha256 СУММА] [--timeout С]` - один файл. Ответ -
//! `{}` или отказ (reply), ход загрузки - в stderr. --timeout - столько секунд без единого байта
//! считаются обрывом. Модели скачивает команда `model` (models/mod.rs).
//!
//! Прокси - из переменных окружения или настроек системы (proxy.rs), сертификаты проверяет система.
//!
//! Зависшее соединение остаётся в своём потоке и держит замок файла, поэтому скачивает всегда
//! отдельный процесс: отказал - вышел.

mod hash;
mod hub;
mod meter;
mod proxy;
mod transfer;

use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use serde_json::{Value, json};

use crate::models::HubModel;
use transfer::Network;

pub use hash::Hash;
pub use meter::Meter;

pub const DEFAULT_TIMEOUT: Duration = Duration::from_secs(60);
const PYPI: &str = "https://pypi.org";
/// Другой адрес вместо PyPI - для тестов.
const PYPI_VARIABLE: &str = "BORMOTOGRAF_PYPI";
const TICK: Duration = Duration::from_millis(50);

/// Почему скачать не вышло.
#[derive(Debug)]
pub enum Failure {
    /// Сеть или диск: повторить можно.
    Download(String),
    /// Повтор не поможет: нет такой модели, сеть запрещена.
    Refused(String),
}

impl Failure {
    pub fn reason(self) -> String {
        match self {
            Self::Download(reason) | Self::Refused(reason) => reason,
        }
    }
}

/// Ответ команды строкой JSON; отказ - `{"failed": "причина", "download": true}` и код 1,
/// download - виновата сеть или диск, а не просьба.
pub fn reply(answer: Result<Value, Failure>) -> Result<(), String> {
    let (reason, download) = match answer {
        Ok(answer) => {
            println!("{answer}");
            return Ok(());
        }
        Err(Failure::Download(reason)) => (reason, true),
        Err(Failure::Refused(reason)) => (reason, false),
    };
    println!("{}", json!({"failed": reason, "download": download}));
    Err(String::new()) // причина уже в ответе
}

/// Команда `fetch`.
pub fn run(args: &[String]) -> Result<(), String> {
    let (mut url, mut target, mut sum, mut timeout) = (None, None, None, DEFAULT_TIMEOUT);
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        let value = rest.next().ok_or(format!("{arg}: нужно значение"))?;
        match arg.as_str() {
            "--url" => url = Some(value.clone()),
            "--to" => target = Some(PathBuf::from(value)),
            "--sha256" => {
                sum = Some(Hash::parse(value).ok_or(format!("--sha256: не сумма {value:?}"))?);
            }
            "--timeout" => timeout = Duration::from_secs(crate::number(arg, Some(value))?),
            other => return Err(format!("непонятный параметр {other:?}")),
        }
    }
    let url = url.ok_or("fetch: нужно --url URL")?;
    let target = target.ok_or("fetch: нужно --to ФАЙЛ")?;
    exit_with_owner();
    let done = from_web(&url, &target, sum, timeout);
    reply(done.map(|()| json!({})).map_err(Failure::Download))
}

/// Выйти, когда закрыт stdin: запустивший процесс пропал, скачивать не для кого.
pub fn exit_with_owner() {
    std::thread::spawn(|| {
        let mut block = [0; 256];
        let mut stdin = std::io::stdin().lock();
        while matches!(stdin.read(&mut block), Ok(read) if read > 0) {}
        std::process::exit(1);
    });
}

/// Адрес PyPI.
pub fn pypi() -> String {
    std::env::var(PYPI_VARIABLE).unwrap_or(PYPI.into())
}

/// Скачать url в target; sum - сверить.
pub fn from_web(
    url: &str,
    target: &Path,
    sum: Option<Hash>,
    timeout: Duration,
) -> Result<(), String> {
    let (url, target) = (url.to_string(), target.to_path_buf());
    watched(timeout, move |meter| {
        let network = Network::new(&url, None);
        // прежний недокачанный файл мог быть от другой версии: сумма известна, но начинаем заново
        let _ = std::fs::remove_file(&target);
        transfer::download(&network, &url, &target, None, sum.as_ref(), meter)
    })
}

/// Файлы модели - в общий кэш Hugging Face. legacy - файл или каталог модели, скачанной прежними
/// версиями: совпавшее по сумме берётся оттуда; возвращает, сколько файлов взято.
pub fn from_hub(
    model: &HubModel,
    legacy: Option<PathBuf>,
    timeout: Duration,
) -> Result<usize, String> {
    let snapshot = hub::Snapshot::new(model.clone(), legacy);
    watched(timeout, move |meter| snapshot.get(meter))
}

/// Выполнить work в своём потоке, показывая ход загрузки. Ни байта за timeout - обрыв: у ureq
/// срок бывает только на загрузку целиком, а большая модель вправе скачиваться долго.
fn watched<T: Send + 'static>(
    timeout: Duration,
    work: impl FnOnce(&Meter) -> Result<T, String> + Send + 'static,
) -> Result<T, String> {
    let meter = Arc::new(Meter::default());
    let inner = meter.clone();
    let worker = std::thread::spawn(move || work(&inner));
    while !worker.is_finished() {
        std::thread::sleep(TICK);
        meter.report();
        if meter.idle() > timeout {
            meter.finish();
            return Err(format!("нет ответа {} с", timeout.as_secs()));
        }
    }
    meter.finish();
    worker
        .join()
        .unwrap_or_else(|_| Err("сбой загрузки".into()))
}
