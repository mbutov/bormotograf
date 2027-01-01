//! Фразы, пока команда слушает: `chat`, `live`. Рабочий процесс упал и вернулся - слушать дальше,
//! с последней услышанной фразы.

use std::collections::BTreeMap;
use std::time::{Duration, Instant};

use serde_json::{Value, json};

use super::call::{Trouble, checked};
use super::lines::Lines;
use super::{Daemon, opening_limit};
use crate::entry::Entry;
use crate::stream::now;
use crate::terminal;

/// Столько ждать нового рабочего процесса после обрыва.
const RECONNECT: Duration = Duration::from_secs(90);
/// Процесс упал ещё раз, пока к нему возвращались, - следующая попытка.
const AGAIN: Duration = Duration::from_secs(1);
/// Дольше фразу ради `say --seen` не держать.
const TOLD: Duration = Duration::from_secs(1);
/// Та же фраза, распознанная новым рабочим процессом, начинается не ровно тогда же: отметок часов в
/// журнале уже больше. Две разные фразы так близко не начинаются (#270).
const SAME_PHRASE_S: f64 = 0.3;

/// Нарезчик режет фразы до 8 с: речь дольше без фразы - шум или отсеянное (эхо, чужой голос).
pub const SPEECH_STUCK: Duration = Duration::from_secs(12);

#[derive(Debug, PartialEq)]
pub enum Event {
    /// Началась (true) или кончилась речь.
    Speech(bool),
    Phrase {
        started: f64,
        /// Источник: mic или out.
        source: String,
        text: String,
        /// Поддакивание посреди ответа агента ("угу"), а не указание.
        is_aside: bool,
    },
}

/// Подписка на фразы.
pub struct Phrases {
    entry: &'static Entry,
    message: Value,
    sources: usize,
    daemon: Daemon,
    lines: Lines,
    names: Value,
    heard: Heard,
}

impl Phrases {
    /// message - запрос `listen` (serve/server.rs): источники, устройства, модель.
    pub fn subscribe(entry: &'static Entry, mut message: Value) -> Result<Self, String> {
        message["cmd"] = "listen".into();
        let sources = message["sources"].as_array().map_or(1, Vec::len);
        let mut daemon = Daemon::get(entry)?;
        let (lines, names) = match listen(&daemon, &message, sources) {
            Ok(subscribed) => subscribed,
            Err(trouble) => return Err(daemon.reason(trouble)),
        };
        Ok(Self {
            entry,
            message,
            sources,
            daemon,
            lines,
            names,
            heard: Heard::new(now()),
        })
    }

    /// Имя устройства источника.
    pub fn name(&self, source: &str) -> Option<&str> {
        self.names[source].as_str()
    }

    /// Сказать процессу, что фразы до начавшейся в until отданы агенту строкой text с временем time:
    /// `say --seen` узнает, есть ли за ней ещё. Пустая строка - фразы не отданы и не будут.
    pub fn printed(&self, time: &str, text: &str, until: f64, is_aside: bool) {
        let line = json!({"time": time, "text": text, "until": until, "aside": is_aside});
        let message = json!({"cmd": "printed", "ssh": self.message["ssh"], "line": line});
        // не узнал - say сыграет ответ, как без --seen
        let _ = self.daemon.info.ask(&message, Some(TOLD), || ());
    }

    /// Ждать следующего события, не дольше limit; None - его не было. Err - слушать больше нечего, с
    /// причиной.
    pub fn next(&mut self, limit: Option<Duration>) -> Result<Option<Event>, String> {
        let started = Instant::now();
        loop {
            let left = limit.map(|limit| limit.saturating_sub(started.elapsed()));
            if left.is_some_and(|left| left.is_zero()) {
                return Ok(None);
            }
            let is_shared = self.daemon.is_shared();
            let relay = &mut self.daemon.relay;
            let line = self.lines.next(left, || {
                if is_shared {
                    relay.poll();
                }
            });
            if matches!(line, Err(Trouble::Unreachable)) {
                return Ok(None);
            }
            // оборвана посреди строки - тоже обрыв связи (#137)
            let event = line
                .ok()
                .and_then(|line| serde_json::from_slice(&line).ok());
            let Some(event) = event else {
                self.reconnect()?;
                continue;
            };
            if let Some(event) = self.heard.told(&event)? {
                return Ok(Some(event));
            }
        }
    }

    fn reconnect(&mut self) -> Result<(), String> {
        if !self.daemon.is_shared() {
            return Err(self.daemon.reason(Trouble::Lost)); // свой процесс никто не перезапустит
        }
        terminal::note("# связь с фоновым процессом прервалась, переподключаюсь");
        let deadline = Instant::now() + RECONNECT;
        while Instant::now() < deadline {
            std::thread::sleep(AGAIN);
            self.daemon = Daemon::get(self.entry)?;
            self.message["since"] = json!(self.heard.since(self.sources));
            match listen(&self.daemon, &self.message, self.sources) {
                Ok((lines, _)) => {
                    self.lines = lines;
                    terminal::note("# снова на связи");
                    return Ok(());
                }
                Err(Trouble::Refused(reason)) => return Err(reason),
                Err(_) => {}
            }
        }
        Err("фоновый процесс не вернулся".into())
    }
}

/// Подписаться: строки событий и имена устройств.
fn listen(daemon: &Daemon, message: &Value, sources: usize) -> Result<(Lines, Value), Trouble> {
    let mut lines = Lines::new(daemon.info.send(message)?);
    let first = lines.next(Some(opening_limit(sources)), || ())?;
    let first = checked(serde_json::from_slice(&first).map_err(|_| Trouble::Lost)?)?;
    Ok((lines, first["names"].clone()))
}

/// Что уже услышано. По источникам: фраза микрофона может прийти позже фразы собеседника,
/// начавшейся чуть позже неё, - это не повтор.
struct Heard {
    began: f64,
    last: BTreeMap<String, f64>,
}

impl Heard {
    fn new(began: f64) -> Self {
        let last = BTreeMap::new();
        Self { began, last }
    }

    /// Событие процесса; None - предупреждение, уже показанное, или повтор.
    fn told(&mut self, event: &Value) -> Result<Option<Event>, String> {
        if let Some(reason) = event["error"].as_str() {
            return Err(reason.to_owned());
        }
        if let Some(note) = event["note"].as_str() {
            terminal::note(&format!("# {note}"));
            return Ok(None);
        }
        if let Some(is_speech) = event["speech"].as_bool() {
            return Ok(Some(Event::Speech(is_speech)));
        }
        let (Some(started), Some(text)) = (event["t"].as_f64(), event["text"].as_str()) else {
            return Ok(None);
        };
        let source = event["who"].as_str().unwrap_or_default().to_owned();
        let last = self.last.get(&source);
        if last.is_some_and(|last| started <= last + SAME_PHRASE_S) {
            return Ok(None); // новый рабочий распознал заново то, что уже пришло
        }
        self.last.insert(source.clone(), started);
        Ok(Some(Event::Phrase {
            started,
            source,
            text: text.to_owned(),
            is_aside: event["aside"] == true,
        }))
    }

    /// С какого времени просить пропущенное: с самой ранней из последних фраз источников, а у
    /// источника без фраз - с подключения.
    fn since(&self, sources: usize) -> f64 {
        let last = self.last.values().copied().fold(f64::INFINITY, f64::min);
        match self.last.len() < sources {
            true => last.min(self.began - 1.0),
            false => last,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn phrase(started: f64, source: &str) -> Value {
        json!({"t": started, "who": source, "text": "да"})
    }

    #[test]
    fn repeated_phrases_dropped() {
        let mut heard = Heard::new(100.0);
        assert!(heard.told(&phrase(110.0, "out")).unwrap().is_some());
        // фраза микрофона пришла позже, хотя начата раньше
        assert!(heard.told(&phrase(109.0, "mic")).unwrap().is_some());
        assert!(heard.told(&phrase(110.2, "out")).unwrap().is_none());
        assert!(heard.told(&phrase(109.0, "mic")).unwrap().is_none());
        assert!(heard.told(&phrase(110.5, "out")).unwrap().is_some());
    }

    #[test]
    fn missed_since() {
        let mut heard = Heard::new(100.0);
        assert_eq!(heard.since(2), 99.0);
        heard.told(&phrase(110.0, "out")).unwrap();
        assert_eq!(heard.since(2), 99.0); // от микрофона ещё ничего не было
        assert_eq!(heard.since(1), 110.0);
        heard.told(&phrase(105.0, "mic")).unwrap();
        assert_eq!(heard.since(2), 105.0);
    }

    #[test]
    fn other_events() {
        let mut heard = Heard::new(0.0);
        let speech = heard.told(&json!({"speech": false})).unwrap();
        assert_eq!(speech, Some(Event::Speech(false)));
        assert_eq!(heard.told(&json!({"note": "тихо"})), Ok(None));
        let refused = heard.told(&json!({"error": "вынут"}));
        assert_eq!(refused, Err("вынут".into()));
    }
}
