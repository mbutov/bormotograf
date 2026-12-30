//! Скачивание файлов и моделей (#235).
//!
//! * `bormotograf fetch --url URL --to ФАЙЛ [--sha256 СУММА] [--timeout С]` - один файл;
//! * `bormotograf hub --repo ИМЯ --revision КОММИТ --cache КАТАЛОГ [--endpoint URL]
//!   [--legacy ПУТЬ] [--timeout С] ФАЙЛ...` - файлы репозитория Hugging Face в его общий
//!   кэш (hub.rs); `каталог/**` - каталог целиком.
//!
//! Ход загрузки - в stdout, строка JSON на событие: `{"done":байт,"total":байт}`,
//! `{"imported":файлов}` - столько взято из прежнего каталога, `{"waiting":true}` - тот же файл
//! скачивает другая программа. Причина отказа - в stderr, код 1.
//! --timeout - столько секунд без единого байта считаются обрывом.
//!
//! Прокси - из переменных окружения (HTTPS_PROXY, NO_PROXY), сертификаты проверяет система.

mod hash;
mod hub;
mod meter;
mod transfer;

use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::Ordering;
use std::time::Duration;

use hash::Hash;
use meter::Meter;
use transfer::Network;

const DEFAULT_TIMEOUT_S: u64 = 60;
const TICK: Duration = Duration::from_millis(50);

/// Параметры обеих команд: --имя значение, остальное - файлы.
#[derive(Default)]
struct Arguments {
    named: std::collections::HashMap<String, String>,
    files: Vec<String>,
}

impl Arguments {
    fn parse(args: &[String], known: &[&str]) -> Result<Self, String> {
        let mut parsed = Self::default();
        let mut rest = args.iter();
        while let Some(arg) = rest.next() {
            match arg.strip_prefix("--") {
                Some(name) if known.contains(&name) => {
                    let value = rest.next().ok_or(format!("{arg}: нужно значение"))?;
                    parsed.named.insert(name.into(), value.clone());
                }
                Some(_) => return Err(format!("непонятный параметр {arg:?}")),
                None => parsed.files.push(arg.clone()),
            }
        }
        Ok(parsed)
    }

    fn take(&mut self, name: &str) -> Result<String, String> {
        self.named
            .remove(name)
            .ok_or(format!("нужно --{name} ЗНАЧЕНИЕ"))
    }

    fn timeout(&mut self) -> Result<Duration, String> {
        match self.named.remove("timeout") {
            Some(text) => text
                .parse()
                .map(Duration::from_secs)
                .map_err(|_| format!("--timeout: не число {text:?}")),
            None => Ok(Duration::from_secs(DEFAULT_TIMEOUT_S)),
        }
    }
}

/// Команда `fetch`.
pub fn run_file(args: &[String]) -> Result<(), String> {
    let mut options = Arguments::parse(args, &["url", "to", "sha256", "timeout"])?;
    let timeout = options.timeout()?;
    let url = options.take("url")?;
    let target = PathBuf::from(options.take("to")?);
    let hash = match options.named.remove("sha256") {
        Some(sum) => Some(Hash::parse(&sum).ok_or(format!("--sha256: не сумма {sum:?}"))?),
        None => None,
    };
    watched(timeout, move |meter| {
        let network = Network::new(&url, None);
        // прежний недокачанный файл мог быть от другой версии: сумма известна, но начинаем заново
        let _ = std::fs::remove_file(&target);
        transfer::download(&network, &url, &target, None, hash.as_ref(), meter)
    })
}

/// Команда `hub`.
pub fn run_hub(args: &[String]) -> Result<(), String> {
    let known = ["repo", "revision", "cache", "endpoint", "legacy", "timeout"];
    let mut options = Arguments::parse(args, &known)?;
    let timeout = options.timeout()?;
    let snapshot = hub::Snapshot {
        repo: options.take("repo")?,
        revision: options.take("revision")?,
        cache: PathBuf::from(options.take("cache")?),
        endpoint: hub::endpoint(options.named.remove("endpoint")),
        legacy: options.named.remove("legacy").map(PathBuf::from),
        files: options.files,
    };
    watched(timeout, move |meter| snapshot.get(meter))
}

/// Выполнить work в своём потоке, показывая ход загрузки. Ни байта за timeout - обрыв: у ureq
/// срок бывает только на загрузку целиком, а большая модель вправе скачиваться долго.
fn watched(
    timeout: Duration,
    work: impl FnOnce(&Meter) -> Result<(), String> + Send + 'static,
) -> Result<(), String> {
    let orphan = crate::stream::watch_stdin();
    let meter = Arc::new(Meter::default());
    let inner = meter.clone();
    let worker = std::thread::spawn(move || work(&inner));
    while !worker.is_finished() {
        std::thread::sleep(TICK);
        meter.report();
        if orphan.load(Ordering::SeqCst) {
            return Err("запустивший процесс пропал".into());
        }
        if meter.idle() > timeout {
            return Err(format!("нет ответа {} с", timeout.as_secs()));
        }
    }
    meter.report();
    worker
        .join()
        .unwrap_or_else(|_| Err("сбой загрузки".into()))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(list: &[&str]) -> Vec<String> {
        list.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn arguments() {
        let known = ["repo", "timeout"];
        let mut parsed =
            Arguments::parse(&args(&["--repo", "a/b", "x.onnx", "d/**"]), &known).unwrap();
        assert_eq!(parsed.take("repo").unwrap(), "a/b");
        assert!(parsed.take("repo").is_err());
        assert_eq!(parsed.files, ["x.onnx", "d/**"]);
        assert_eq!(
            parsed.timeout().unwrap(),
            Duration::from_secs(DEFAULT_TIMEOUT_S)
        );
        assert!(Arguments::parse(&args(&["--repo"]), &known).is_err());
        assert!(Arguments::parse(&args(&["--loud", "1"]), &known).is_err());
        let mut parsed = Arguments::parse(&args(&["--timeout", "x"]), &known).unwrap();
        assert!(parsed.timeout().is_err());
    }
}
