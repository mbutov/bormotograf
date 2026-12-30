//! Источники звука фонового процесса, открытые для записи: она читает их журналы, а фразы ей не нужны.

use std::collections::BTreeMap;
use std::path::PathBuf;
use std::time::{Duration, Instant};

use serde::Deserialize;
use serde_json::{Value, json};

use super::call::{Trouble, checked};
use super::lines::Lines;
use super::{Daemon, opening_limit};
use crate::entry::Entry;

/// Столько пробовать снова взять источники у перезапущенного рабочего процесса.
const RETURN: Duration = Duration::from_secs(60);
const AGAIN: Duration = Duration::from_secs(1);

/// Что держать открытым; устройство None - выберет фоновый процесс.
pub struct Wanted {
    pub sources: Vec<&'static str>,
    pub mic: Option<String>,
    pub speaker: Option<String>,
}

/// Источники открыты, пока открыто соединение.
pub struct Held {
    lines: Lines,
    /// Каталоги журналов по источникам: mic и out.
    pub journals: BTreeMap<String, PathBuf>,
}

#[derive(Deserialize)]
struct Answer {
    #[serde(default)]
    paths: BTreeMap<String, PathBuf>,
}

impl Held {
    /// None - фонового процесса нет или он не ответил; Err - он отказал, с причиной.
    pub fn take(entry: &Entry, wanted: &Wanted) -> Result<Option<Self>, String> {
        let Some(daemon) = Daemon::shared(entry)? else {
            return Ok(None);
        };
        let message = json!({
            "cmd": "listen",
            "raw": true,
            "sources": wanted.sources,
            "mic": wanted.mic,
            "speaker": wanted.speaker,
        });
        match open(&daemon, &message, wanted.sources.len()) {
            Ok(held) => Ok(Some(held)),
            Err(Trouble::Refused(reason)) => Err(reason),
            Err(_) => Ok(None),
        }
    }

    /// Держать до конца записи: рабочий процесс перезапустился - взять источники снова, сторож отдаст
    /// те же журналы. Процесс остановили нарочно - не поднимать его заново: журналы кончатся, и
    /// запись перейдёт на свои устройства.
    pub fn keep(mut self, entry: &'static Entry, wanted: Wanted) {
        std::thread::spawn(move || {
            while !self.is_stopped_on_purpose() {
                let deadline = Instant::now() + RETURN;
                self = loop {
                    std::thread::sleep(AGAIN);
                    match Self::take(entry, &wanted) {
                        Ok(Some(held)) => break held,
                        _ if Instant::now() < deadline => {}
                        _ => return,
                    }
                };
            }
        });
    }

    /// Ждать, пока процесс закроет соединение.
    fn is_stopped_on_purpose(&mut self) -> bool {
        let mut is_stopped = false;
        while let Ok(line) = self.lines.next(None, || ()) {
            let event: Value = serde_json::from_slice(&line).unwrap_or_default();
            is_stopped |= event["stopped"] == true;
        }
        is_stopped
    }
}

fn open(daemon: &Daemon, message: &Value, sources: usize) -> Result<Held, Trouble> {
    let mut lines = Lines::new(daemon.info.send(message)?);
    let first = lines.next(Some(opening_limit(sources)), || ())?;
    let answer = checked(serde_json::from_slice(&first).map_err(|_| Trouble::Lost)?)?;
    let answer: Answer = serde_json::from_value(answer).map_err(|_| Trouble::Lost)?;
    let journals = answer.paths;
    Ok(Held { lines, journals })
}
