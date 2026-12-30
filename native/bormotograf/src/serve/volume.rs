//! Громкость входа в системе для тихого микрофона (`--mic-gain system`, #99): подстраивает процесс
//! `input follow` (microphone/follow.rs), здесь ему сообщают уровень и пик каждой фразы.

use std::io::{BufRead, BufReader, Write};
use std::process::{Child, ChildStdin, Stdio};
use std::sync::Mutex;
use std::time::Duration;

use serde_json::{Value, json};

use super::source::Key;
use super::{lock, log};
use crate::own;
use crate::process;

/// Вернуть громкость по ssh - секунды; дольше не ждать: помощник вернёт её и без нас.
const CLOSE: Duration = Duration::from_secs(15);

pub struct Volume {
    child: Child,
    stdin: Mutex<Option<ChildStdin>>,
}

impl Volume {
    /// Подстраивать микрофон key; note - сказать клиентам, что громкость не подстроить.
    pub fn follow(key: &Key, note: impl Fn(&str) + Send + 'static) -> Result<Self, String> {
        let mut line = own::line(&["input", "follow"]);
        match (&key.host, &key.device) {
            (Some(host), _) => {
                let helper = own::helper_on(host)?;
                line.extend(["--ssh", host, "--helper", &helper].map(str::to_owned));
            }
            (None, Some(mic)) => line.extend(["--mic".to_owned(), mic.clone()]),
            (None, None) => {}
        }
        let mut child = process::command(&line)?
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .map_err(|e| e.to_string())?;
        let stdin = Mutex::new(child.stdin.take());
        if let Some(stdout) = child.stdout.take() {
            std::thread::spawn(move || {
                for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                    let answer: Value = serde_json::from_str(&line).unwrap_or_default();
                    if let Some(text) = answer["note"].as_str() {
                        note(text);
                    }
                }
            });
        }
        Ok(Self { child, stdin })
    }

    /// Фраза отрезана: уровень её речи и пик.
    pub fn observe(&self, level_db: f64, peak: f64) {
        if let Some(stdin) = lock(&self.stdin).as_mut() {
            let phrase = json!({"level": level_db, "peak": peak});
            let _ = stdin.write_all(format!("{phrase}\n").as_bytes()); // вышел - почему, уже сказал
        }
    }

    /// Вернуть прежнюю громкость входа.
    pub fn close(mut self) {
        lock(&self.stdin).take();
        if !matches!(process::wait(&mut self.child, CLOSE), Ok(Some(_))) {
            log("громкость входа: система не ответила, прежнюю вернёт помощник или сторож");
        }
    }
}
