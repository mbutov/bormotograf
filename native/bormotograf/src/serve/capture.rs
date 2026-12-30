//! Процесс захвата звука (`capture`): пишет источник в журнал, пока его не отпустят.
//!
//! Держит его сторож, и захват переживает падение фонового процесса; без сторожа (`bormo serve
//! --foreground`) - сам фоновый процесс.

use std::path::{Path, PathBuf};
use std::process::{Child, Stdio};
use std::sync::Mutex;
use std::time::Duration;

use serde_json::{Value, json};

use super::lock;
use super::source::{Key, Kind};
use super::supervisor::Supervisor;
use crate::own;
use crate::{process, ssh};

/// Частота журнала: запись звонка берёт звук отсюда же.
const JOURNAL_RATE: &str = "48000";
/// Микрофон по сети: 32 КБ/с вместо 96, распознаванию хватает.
const REMOTE_RATE: &str = "16000";
const TAP_NAME: &str = "звук выхода (process tap)";
const CLOSE: Duration = Duration::from_secs(5);

pub enum Capture {
    Own(Mutex<Child>),
    Supervised {
        supervisor: Supervisor,
        path: PathBuf,
    },
}

impl Capture {
    /// Начать писать источник key в журнал path. Выбор устройства и помощник по ssh - это секунды.
    pub fn start(key: &Key, path: &Path, supervisor: Option<&Supervisor>) -> Result<Self, String> {
        let line = command(key, path)?;
        let Some(supervisor) = supervisor else {
            let child = process::command(&line)?
                .stdin(Stdio::piped())
                .stdout(Stdio::null())
                .spawn()
                .map_err(|e| format!("захват звука не запустился: {e}"))?;
            return Ok(Self::Own(Mutex::new(child)));
        };
        // источник сторож отдаст следующему фоновому процессу, если этот упадёт
        supervisor.call(
            json!({"cmd": "capture", "kind": key.kind.name(), "spec": key.device,
            "host": key.host, "path": path, "flags": key.flags, "command": line}),
        )?;
        Ok(Self::adopted(path, supervisor))
    }

    /// Захват, который сторож держит от прежнего фонового процесса.
    pub fn adopted(path: &Path, supervisor: &Supervisor) -> Self {
        Self::Supervised {
            supervisor: supervisor.clone(),
            path: path.to_owned(),
        }
    }

    pub fn is_alive(&self) -> bool {
        match self {
            Self::Own(child) => matches!(lock(child).try_wait(), Ok(None)),
            Self::Supervised { supervisor, path } => {
                let captures = supervisor.call(json!({"cmd": "captures"}));
                let captures = captures.unwrap_or_default();
                let mut captures = captures.as_array().into_iter().flatten();
                captures.any(|one| one["path"] == json!(path) && one["alive"] == true)
            }
        }
    }

    /// Закончить: устройство закрывается.
    pub fn close(&self) {
        match self {
            Self::Own(child) => {
                let mut child = lock(child);
                drop(child.stdin.take());
                if !matches!(process::wait(&mut child, CLOSE), Ok(Some(_))) {
                    process::kill_tree(&mut child);
                    let _ = child.wait();
                }
            }
            Self::Supervised { supervisor, path } => {
                let _ = supervisor.call(json!({"cmd": "release", "path": path}));
            }
        }
    }
}

/// Команда захвата источника key в журнал path.
fn command(key: &Key, path: &Path) -> Result<Vec<String>, String> {
    let is_out = key.kind == Kind::Out;
    let (name, source) = match &key.host {
        Some(host) => {
            let name = if is_out {
                format!("{host}: выход")
            } else {
                host.clone()
            };
            (name, remote(host, is_out)?)
        }
        None => {
            let kind = if is_out { "loopback" } else { "mic" };
            local(&own::device(kind, key.device.as_deref())?, key.has("raw"))
        }
    };
    let path = path.to_string_lossy();
    let mut line = own::line(&["capture", "--journal", &path, "--name", &name]);
    line.extend(source);
    Ok(line)
}

fn remote(host: &str, is_out: bool) -> Result<Vec<String>, String> {
    let output = if is_out { " --output" } else { "" };
    let listen = format!("listen --rate {REMOTE_RATE}{output}");
    let source = [
        "remote",
        "--rate",
        JOURNAL_RATE,
        "--source-rate",
        REMOTE_RATE,
        "--host",
        host,
        "--",
    ];
    let mut line: Vec<String> = source.map(str::to_owned).to_vec();
    line.extend(ssh::helper_command(host, &own::helper_on(host)?, &listen));
    Ok(line)
}

/// Имя и параметры устройства chosen; raw - микрофон Windows без обработки драйвера.
fn local(chosen: &Value, raw: bool) -> (String, Vec<String>) {
    if chosen["tap"] == true {
        let source = ["tap", "--rate", JOURNAL_RATE].map(str::to_owned);
        return (TAP_NAME.into(), source.to_vec());
    }
    let text = |field: &str| own::text_of(&chosen[field]).unwrap_or_default();
    let mut source = vec!["mic".to_owned(), "--device".into(), text("id")];
    source.extend(["--rate", JOURNAL_RATE].map(str::to_owned));
    if chosen["loopback"] == true {
        source.push("--loopback".into());
        if chosen["follow_default"] == true {
            source.push("--follow-default".into());
        }
    } else if raw {
        source.push("--raw".into());
    }
    (text("name"), source)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn device_options() {
        let line = |chosen: Value, raw| local(&chosen, raw).1.join(" ");
        let mic = json!({"id": "a", "name": "Гарнитура", "loopback": false});
        assert_eq!(local(&mic, false).0, "Гарнитура");
        assert_eq!(line(mic.clone(), false), "mic --device a --rate 48000");
        assert_eq!(line(mic, true), "mic --device a --rate 48000 --raw");
        let mut out = json!({"id": "b", "name": "", "loopback": true, "follow_default": true});
        let expected = "mic --device b --rate 48000 --loopback --follow-default";
        assert_eq!(line(out.clone(), true), expected);
        out["follow_default"] = false.into();
        assert_eq!(line(out, false), "mic --device b --rate 48000 --loopback");
        assert_eq!(line(json!({"tap": true}), false), "tap --rate 48000");
    }
}
