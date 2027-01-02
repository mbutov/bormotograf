//! Что входит в отчёт об ошибке: разделы Markdown.
//!
//! Не входят текст фраз и ответов, звук, расшифровки, отпечатки голосов и ключ фонового процесса.
//! Домашний каталог, машины и имя пользователя убирает personal.rs - из готового текста целиком.

use std::collections::BTreeMap;
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;

use fancy_regex::Regex;
use serde_json::Value;

use crate::client::{self, launch};
use crate::command::update::manager::Manager;
use crate::command::{agents, devices, failure};
use crate::entry::{self, Entry, Python};
use crate::stream::now;
use crate::{clock, disk, models, personal, platform};

/// Столько последних строк журнала фонового процесса и не больше стольких байт.
const LOG_LINES: usize = 200;
const LOG_BYTES: u64 = 256 << 10;
/// Столько последних ошибок - с трассировкой.
const ERRORS: usize = 5;
const NOTHING: &str = "нет";

/// Переменные, которые bormo читает и которые помогают разобрать ошибку: со значением. Пути потом
/// проходят personal::redact, а имена устройств и так есть в разделе "Устройства".
const SHOWN: [&str; 16] = [
    "BORMO_ASR",
    "BORMO_MIC",
    "BORMO_SPEAKER",
    "BORMO_MIC_GAIN",
    "BORMO_THREADS",
    "BORMO_SERVE_IDLE",
    "BORMO_NO_SERVER",
    "BORMO_NO_UPDATE_CHECK",
    "BORMO_DEBUG",
    "BORMO_MODELS",
    "BORMO_NATIVE",
    "BORMO_NATIVE_APP",
    "HF_HUB_OFFLINE",
    MIRROR,
    "HF_HOME",
    "HF_HUB_CACHE",
];
/// Зеркало Hugging Face: в адресе бывают имя и пароль.
const MIRROR: &str = "HF_ENDPOINT";
/// Служебные переменные (BORMO_SUPERVISOR - порт и ключ сторожа) и переменные тестов: в отчёт не
/// попадают даже именем.
const HIDDEN: [&str; 4] = [
    "BORMO_SUPERVISOR",
    "BORMO_WORKER_ID",
    entry::VARIABLE,
    "BORMO_TEST_",
];
/// Прочие BORMO_* с такими словами в имени похожи на ключи - тоже не попадают.
const SECRET: [&str; 6] = ["TOKEN", "KEY", "SECRET", "PASS", "AUTH", "CRED"];
/// Биометрия, отметки записей и ключ: размер в отчёте не нужен, содержимое - тем более.
const PRIVATE: [&str; 3] = ["voices", "said", "server.json"];

/// Отчёт целиком, уже без личного.
pub fn build(entry: &Entry) -> String {
    let errors = failure::known();
    let created = clock::stamp(now()).replace('T', " ");
    let created = created.get(..16).unwrap_or(&created);
    let report = format!(
        "# Отчёт bormo\n\n\
         Собран {created}.\n\
         Без текста фраз, звука, расшифровок и отпечатков голосов.\n\
         Перед отправкой просмотрите: имена устройств бывают личными, их можно заменить.\n\n\
         ## Версии\n\n{}\n\n\
         ## Фоновый процесс\n\n{}\n\n\
         ## Устройства\n\n{}\n\n\
         ## Подключения к агентам\n\n{}\n\n\
         ## Модели\n\n{}\n\n\
         ## Переменные\n\n{}\n\n\
         ## Последние ошибки ({})\n\n{}\n\n\
         ## Журнал фонового процесса (последние {LOG_LINES} строк)\n\n{}\n",
        versions(entry),
        block(&client::status().unwrap_or_else(|absent| absent)),
        block(&devices::list().unwrap_or_else(|failure| format!("ошибка: {failure}"))),
        agents::status(entry).join("\n"),
        stored(),
        variables(std::env::vars().collect()),
        errors.len(),
        listed(&errors),
        block(&log_tail()),
    );
    personal::redact(&report)
}

/// Версия, система и последняя ошибка - для поля формы.
pub fn summary(entry: &Entry) -> String {
    let mut lines = vec![format!(
        "bormotograf {}, {}, установка: {}",
        entry.version,
        system(entry),
        installed(entry)
    )];
    if let Some(last) = failure::known().last() {
        let trace = text(last, "traceback");
        let reason = trace.trim().lines().last().unwrap_or_default().to_owned();
        let (time, command) = (text(last, "time"), text(last, "command"));
        lines.push(format!("последняя ошибка {time}: {command} - {reason}"));
    }
    personal::redact(&lines.join("\n"))
}

fn block(text: &str) -> String {
    format!("```\n{}\n```", text.trim())
}

fn text(entry: &Value, name: &str) -> String {
    entry[name].as_str().unwrap_or("?").to_owned()
}

fn versions(entry: &Entry) -> String {
    let Some(python) = &entry.python else {
        return format!(
            "* bormotograf {}\n* {}\n* установка: {}",
            entry.version,
            platform::name(),
            installed(entry)
        );
    };
    let own = format!("bormotograf-native {}", env!("CARGO_PKG_VERSION"));
    let others = [("sherpa-onnx-core", "sherpa_onnx_core"), ("torch", "torch")];
    let others = others.iter().filter_map(|(title, name)| {
        let version = entry::version(&python.packages, name)?;
        Some(format!("{title} {version}"))
    });
    let packages: Vec<String> = std::iter::once(own).chain(others).collect();
    format!(
        "* bormotograf {}\n* {}\n* установка: {}\n* пакеты: {}",
        entry.version,
        system(entry),
        installed(entry),
        packages.join(", ")
    )
}

/// Система и Python.
fn system(entry: &Entry) -> String {
    match entry.python.as_ref().and_then(Python::version) {
        Some(version) => format!("{}, Python {version}", platform::name()),
        None => platform::name(),
    }
}

/// Как поставлен bormo.
fn installed(entry: &Entry) -> &'static str {
    let Some(python) = &entry.python else {
        let manager = Manager::of(&disk::resolved(&entry.program));
        return manager.map_or("программа без Python", Manager::title);
    };
    let python = python.program.to_string_lossy().replace('\\', "/");
    if python.contains("/uv/tools/") {
        "uv tool"
    } else if python.contains("/.venv/") || std::env::var_os("VIRTUAL_ENV").is_some() {
        "окружение разработки"
    } else {
        "другая"
    }
}

/// Модели bormo в кэше Hugging Face и содержимое каталога bormo; чужие модели кэша не показываются.
fn stored() -> String {
    let models = models::listed();
    let mut lines: Vec<String> = match &models {
        Ok(found) => found["models"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|model| {
                let kind = match model["kind"].as_str() {
                    Some("asr") => "распознавание",
                    Some("voice") => "голос",
                    Some("espeak") => "словарь espeak",
                    _ => "отпечатки голосов",
                };
                let title = format!("{kind} {}", model["name"].as_str().unwrap_or_default());
                let is_cached = if model["cached"] == true {
                    "есть"
                } else {
                    "нет"
                };
                format!("* {}: {is_cached} в кэше HF", title.trim())
            })
            .collect(),
        Err(reason) => vec![format!("* модели: ошибка проверки: {reason}")],
    };
    let entries = std::fs::read_dir(models::home()).into_iter().flatten();
    let mut entries: Vec<_> = entries.flatten().map(|entry| entry.path()).collect();
    entries.sort();
    lines.extend(entries.iter().map(|path| described(path)));
    lines.join("\n")
}

/// Файл или каталог среди файлов bormo: название и размер.
fn described(path: &Path) -> String {
    let name = path.file_name().unwrap_or_default().to_string_lossy();
    let slash = if path.is_dir() { "/" } else { "" };
    if PRIVATE.contains(&&*name) {
        return format!("* {name}{slash} в каталоге bormotograf (не показывается)");
    }
    let megabytes = size(path) as f64 / 1e6;
    format!("* {name}{slash} в каталоге bormotograf: {megabytes:.1} МБ")
}

/// Размер файлов; ссылки на файлы - по тем, на которые указывают, ссылки на каталоги - нет.
fn size(path: &Path) -> u64 {
    if !path.is_dir() {
        return path.metadata().map_or(0, |found| found.len());
    }
    let entries = std::fs::read_dir(path).into_iter().flatten().flatten();
    let inner = entries.map(|entry| entry.path());
    inner
        .filter(|path| !(path.is_symlink() && path.is_dir()))
        .map(|path| size(&path))
        .sum()
}

/// Известные переменные - со значением, прочие BORMO_* - только именем.
fn variables(variables: BTreeMap<String, String>) -> String {
    let lines = variables.iter().filter_map(|(name, value)| {
        if SHOWN.contains(&name.as_str()) {
            let is_mirror = name == MIRROR;
            let value = if is_mirror {
                &without_password(value)
            } else {
                value
            };
            return Some(format!("* {name}={value}"));
        }
        let is_hidden = HIDDEN.iter().any(|hidden| name.starts_with(hidden))
            || SECRET.iter().any(|secret| name.contains(secret));
        let is_own = name.starts_with("BORMO_") && !is_hidden;
        is_own.then(|| format!("* {name} задана (значение не показывается)"))
    });
    let lines: Vec<String> = lines.collect();
    match lines.is_empty() {
        true => NOTHING.into(),
        false => lines.join("\n"),
    }
}

/// Адрес без имени и пароля; хост зеркала нужен для разбора.
fn without_password(address: &str) -> String {
    match Regex::new(r"^([a-zA-Z][\w+.-]*://)?[^\s/@]+@") {
        Ok(pattern) => pattern.replace(address, "$1<...>@").into_owned(),
        Err(_) => "<...>".into(),
    }
}

fn listed(errors: &[Value]) -> String {
    let last = errors.iter().skip(errors.len().saturating_sub(ERRORS));
    let last = last.map(|error| {
        format!(
            "### {}: {}\n\nbormotograf {}, {}\n\n{}",
            text(error, "time"),
            text(error, "command"),
            text(error, "version"),
            text(error, "platform"),
            block(&text(error, "traceback"))
        )
    });
    let last: Vec<String> = last.collect();
    match last.is_empty() {
        true => NOTHING.into(),
        false => last.join("\n\n"),
    }
}

/// Конец журнала фонового процесса.
fn log_tail() -> String {
    let read = || -> std::io::Result<Vec<u8>> {
        let mut log = std::fs::File::open(launch::log_path())?;
        let length = log.metadata()?.len();
        log.seek(SeekFrom::Start(length.saturating_sub(LOG_BYTES)))?;
        let mut tail = Vec::new();
        log.read_to_end(&mut tail)?;
        Ok(tail)
    };
    let Ok(tail) = read() else {
        return "журнала нет".into();
    };
    let tail = String::from_utf8_lossy(&tail);
    let lines: Vec<&str> = tail.lines().collect();
    lines[lines.len().saturating_sub(LOG_LINES)..].join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn shown(pairs: &[(&str, &str)]) -> Vec<String> {
        let pairs = pairs.iter().map(|(k, v)| (k.to_string(), v.to_string()));
        let lines = variables(pairs.collect());
        lines.lines().map(str::to_owned).collect()
    }

    #[test]
    fn known_variables_with_values() {
        let lines = shown(&[
            ("BORMO_ASR", "ru"),
            (MIRROR, "https://ivan:pa55word@mirror.example.org"),
            ("BORMO_NEW_SETTING", "/личный/путь"),
            ("PATH", "/bin"),
        ]);
        assert_eq!(
            lines,
            [
                "* BORMO_ASR=ru",
                "* BORMO_NEW_SETTING задана (значение не показывается)",
                "* HF_ENDPOINT=https://<...>@mirror.example.org",
            ]
        );
    }

    #[test]
    fn secret_variables_not_even_named() {
        let secret = [
            ("BORMO_SUPERVISOR", "40123:ключ"),
            ("BORMO_WORKER_ID", "abc"),
            ("BORMO_ENTRY", "{}"),
            ("BORMO_TEST_MODELS", "1"),
            ("BORMO_API_TOKEN", "t0ken"),
            ("BORMO_SECRET", "s3cret"),
            ("HF_TOKEN", "hf_x"),
        ];
        assert_eq!(shown(&secret), ["нет"]);
    }
}
