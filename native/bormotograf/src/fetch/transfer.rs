//! Загрузка одного файла: докачка после обрыва, проверка размера и суммы.

use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use ureq::Agent;
use ureq::config::RedirectAuthHeaders;
use ureq::http::Response;
use ureq::tls::{RootCerts, TlsConfig, TlsProvider};

use super::hash::Hash;
use super::meter::Meter;

const CONNECT_TIMEOUT: Duration = Duration::from_secs(10);
/// Попыток подряд, не добавивших ни байта.
const TRIES: u32 = 5;
const BLOCK: usize = 1 << 16;
const PARTIAL: u16 = 206;
const RANGE_NOT_SATISFIABLE: u16 = 416;

/// Ответ rustls-platform-verifier, когда в системе нет ни одного корневого сертификата.
const NO_CERTIFICATES: &str = "No CA certificates were loaded";

/// Шифрование соединений.
#[expect(
    deprecated,
    reason = "ring помечен из-за отсутствия постквантовых алгоритмов: они прячут переписку от \
              расшифровки в будущем, а здесь - открытые модели, их подлинность проверяют суммы"
)]
fn crypto() -> Arc<rustls::crypto::CryptoProvider> {
    Arc::new(rustls::crypto::ring::default_provider())
}

/// Соединения с одним сервером и ключ доступа к нему.
pub struct Network {
    agent: Agent,
    token: Option<String>,
}

/// Почему попытка не удалась.
enum Failure {
    /// Связь или сервер: можно повторить.
    Passing(String),
    /// Повторять незачем.
    Final(String),
}

impl Network {
    /// url - только чтобы решить, позволен ли http: с https туда не перенаправит никто.
    pub fn new(url: &str, token: Option<String>) -> Self {
        let tls = TlsConfig::builder()
            .provider(TlsProvider::Rustls)
            .unversioned_rustls_crypto_provider(crypto())
            .root_certs(RootCerts::PlatformVerifier)
            .build();
        let agent = Agent::config_builder()
            .tls_config(tls)
            .proxy(super::proxy::found())
            .timeout_connect(Some(CONNECT_TIMEOUT))
            .https_only(url.starts_with("https://"))
            .http_status_as_error(false)
            .redirect_auth_headers(RedirectAuthHeaders::SameHost)
            .user_agent(concat!("bormotograf/", env!("CARGO_PKG_VERSION")))
            .build()
            .new_agent();
        Self { agent, token }
    }

    /// Ответ на GET, начиная с байта from; код ответа не проверяется.
    fn get(&self, url: &str, from: u64) -> Result<Response<ureq::Body>, Failure> {
        let mut request = self.agent.get(url);
        if let Some(token) = &self.token {
            request = request.header("Authorization", format!("Bearer {token}"));
        }
        if from > 0 {
            request = request.header("Range", format!("bytes={from}-"));
        }
        request.call().map_err(|e| refused(&e, url))
    }

    /// Ответ целиком, для JSON.
    pub fn text(&self, url: &str, meter: &Meter) -> Result<Vec<u8>, String> {
        let response = self.get(url, 0).map_err(Failure::text)?;
        if !response.status().is_success() {
            return Err(format!("ответ {} ({url})", response.status()));
        }
        let mut reader = response.into_body().into_reader();
        let mut body = Vec::new();
        let mut block = vec![0; BLOCK];
        loop {
            let read = reader
                .read(&mut block)
                .map_err(|e| format!("{e} ({url})"))?;
            if read == 0 {
                return Ok(body);
            }
            body.extend_from_slice(&block[..read]);
            meter.beat();
        }
    }

    /// Заголовки ответа на HEAD, без перехода по перенаправлениям.
    pub fn head(&self, url: &str) -> Result<ureq::http::HeaderMap, String> {
        let mut request = self.agent.head(url).config().max_redirects(0).build();
        if let Some(token) = &self.token {
            request = request.header("Authorization", format!("Bearer {token}"));
        }
        let response = request.call().map_err(|e| refused(&e, url).text())?;
        if response.status().is_client_error() || response.status().is_server_error() {
            return Err(format!("ответ {} ({url})", response.status()));
        }
        Ok(response.headers().clone())
    }
}

/// Соединение не состоялось. Без корневых сертификатов не состоится и следующее: в минимальных
/// системах Linux их ставят отдельным пакетом.
fn refused(error: &ureq::Error, url: &str) -> Failure {
    let text = format!("{error} ({url})");
    if text.contains(NO_CERTIFICATES) {
        return Failure::Final(format!(
            "в системе нет корневых сертификатов, без них не проверить сервер: \
             поставьте пакет ca-certificates ({url})"
        ));
    }
    Failure::Passing(text)
}

/// Скачать url в target и сверить. Начало файла, уже лежащее в target, не скачивается снова.
/// Без суммы попытка одна: после обрыва нечем проверить, что продолжение - от того же файла.
pub fn download(
    network: &Network,
    url: &str,
    target: &Path,
    size: Option<u64>,
    hash: Option<&Hash>,
    meter: &Meter,
) -> Result<(), String> {
    let Some(hash) = hash else {
        return attempt(network, url, target, size, 0, meter).map_err(Failure::text);
    };
    let resumed = length(target);
    meter.add(resumed);
    complete(network, url, target, size, meter)?;
    if check(hash, target, meter)? {
        return Ok(());
    }
    // начало могла оставить другая программа, писавшая файл не подряд: один раз - с нуля
    meter.discard(length(target));
    let _ = std::fs::remove_file(target);
    if resumed > 0 {
        complete(network, url, target, size, meter)?;
        if check(hash, target, meter)? {
            return Ok(());
        }
        let _ = std::fs::remove_file(target);
    }
    Err(format!(
        "контрольная сумма не совпала с закреплённой - файл подменён или перезалит, \
         bormo его не возьмёт ({url})"
    ))
}

impl Failure {
    fn text(self) -> String {
        match self {
            Self::Passing(text) | Self::Final(text) => text,
        }
    }
}

fn length(path: &Path) -> u64 {
    std::fs::metadata(path).map_or(0, |data| data.len())
}

fn check(hash: &Hash, path: &Path, meter: &Meter) -> Result<bool, String> {
    hash.matches(path, meter)
        .map_err(|e| format!("{}: {e}", path.display()))
}

/// Получить файл целиком, повторяя после обрывов с того же места.
fn complete(
    network: &Network,
    url: &str,
    target: &Path,
    size: Option<u64>,
    meter: &Meter,
) -> Result<(), String> {
    let mut best = length(target);
    let mut failed = 0;
    loop {
        let have = length(target);
        if have > 0 && size == Some(have) {
            return Ok(());
        }
        match attempt(network, url, target, size, have, meter) {
            Ok(()) => return Ok(()),
            Err(Failure::Final(text)) => return Err(text),
            Err(Failure::Passing(text)) => {
                failed = if length(target) > best { 1 } else { failed + 1 };
                best = best.max(length(target));
                if failed >= TRIES {
                    return Err(text);
                }
                std::thread::sleep(Duration::from_secs(1 << (failed - 1)));
            }
        }
    }
}

/// Одно соединение: дописать target с байта have до конца.
fn attempt(
    network: &Network,
    url: &str,
    target: &Path,
    size: Option<u64>,
    have: u64,
    meter: &Meter,
) -> Result<(), Failure> {
    let response = network.get(url, have)?;
    let status = response.status();
    if status.as_u16() == RANGE_NOT_SATISFIABLE {
        restart(target, have, meter)?;
        return Err(Failure::Passing(format!("ответ {status} ({url})")));
    }
    if !status.is_success() {
        let text = format!("ответ {status} ({url})");
        let passing = status.is_server_error() || matches!(status.as_u16(), 408 | 429);
        return Err(if passing {
            Failure::Passing(text)
        } else {
            Failure::Final(text)
        });
    }
    let start = if status.as_u16() == PARTIAL { have } else { 0 };
    if start != have {
        restart(target, have, meter)?;
    }
    let announced = response.body().content_length().map(|rest| start + rest);
    if size.is_none() {
        meter.set_total(announced.unwrap_or(0));
    }
    let mut file = open(target, start)?;
    let got = start
        + copy(
            url,
            &mut response.into_body().into_reader(),
            &mut file,
            meter,
        )?;
    match size.or(announced) {
        Some(full) if full != got => Err(Failure::Passing(format!(
            "загрузка оборвалась: получено {got} из {full} байт ({url})"
        ))),
        _ => Ok(()),
    }
}

fn restart(target: &Path, have: u64, meter: &Meter) -> Result<(), Failure> {
    meter.discard(have);
    open(target, 0).map(|_| ())
}

fn open(target: &Path, start: u64) -> Result<File, Failure> {
    let mut options = OpenOptions::new();
    options.create(true);
    if start > 0 {
        options.append(true);
    } else {
        options.write(true).truncate(true);
    }
    options
        .open(target)
        .map_err(|e| Failure::Final(format!("{}: {e}", target.display())))
}

fn copy(url: &str, source: &mut impl Read, file: &mut File, meter: &Meter) -> Result<u64, Failure> {
    let mut block = vec![0; BLOCK];
    let mut got = 0;
    loop {
        let read = source.read(&mut block).map_err(|e| {
            Failure::Passing(format!(
                "загрузка оборвалась: получено {got} байт, {e} ({url})"
            ))
        })?;
        if read == 0 {
            return Ok(got);
        }
        file.write_all(&block[..read])
            .map_err(|e| Failure::Final(format!("не записать файл: {e}")))?;
        got += read as u64;
        meter.add(read as u64);
    }
}
