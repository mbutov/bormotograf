//! `input`: выключатель и громкость микрофона, здесь или на другой машине (#235).
//!
//! * `input muted [ID]` - выключен ли микрофон: `{"id": ..., "muted": ...}`;
//! * `input mute|unmute ID` - выключить, включить;
//! * `input volume [ID [ДОЛЯ]]` - громкость входа, от 0 до 1: `{"id": ..., "volume": ...}`;
//! * `input follow [--mic ЧАСТЬ | --ssh МАШИНА --helper ПУТЬ] [--period С]` - подстраивать её под
//!   речь (follow.rs);
//! * `input restore` - вернуть то, что не вернул упавший процесс bormo (marks.rs).
//!
//! ID - из `devices`, без него - вход по умолчанию. Отказ - `{"failed": "причина"}` и код 1.
//! Linux - протокол PulseAudio, Windows - IAudioEndpointVolume, macOS - Core Audio.

mod follow;
pub mod marks;
pub mod muted;

use std::time::Duration;

use serde_json::{Value, json};

use crate::fetch::{Failure, reply};
use crate::{USAGE, choose, fake, listed_devices, number, process, ssh, system};

/// Столько ждать звуковую систему или ssh.
const TIMEOUT: Duration = Duration::from_secs(10);

/// Выключатель и громкость одного входа.
pub trait Controls {
    fn muted(&mut self) -> Result<bool, String>;
    fn mute(&mut self, muted: bool) -> Result<(), String>;
    /// Доля от 0 до 1, как в настройках системы.
    fn volume(&mut self) -> Result<f64, String>;
    fn set_volume(&mut self, volume: f64) -> Result<(), String>;
}

/// Команда `input`.
pub fn run(args: &[String]) -> Result<(), String> {
    let words: Vec<&str> = args.iter().map(String::as_str).collect();
    let answer = match words[..] {
        ["follow", ..] => return follow::run(&args[1..]),
        ["restore"] => {
            let restorer = marks::Restorer::new(&crate::models::home());
            Ok(json!({"restored": restorer.sweep(|text| eprintln!("# {text}"))}))
        }
        ["muted"] => default_id().and_then(|id| muted(&id)),
        ["muted", id] => muted(id),
        ["mute", id] => controls(id)
            .and_then(|mut c| c.mute(true))
            .map(|()| json!({})),
        ["unmute", id] => controls(id)
            .and_then(|mut c| c.mute(false))
            .map(|()| json!({})),
        ["volume"] => default_id().and_then(|id| volume(&id)),
        ["volume", id] => volume(id),
        ["volume", id, _] => {
            let value: f64 = number("громкость", args.get(2))?;
            let set = |mut c: Box<dyn Controls>| c.set_volume(value.clamp(0.0, 1.0));
            controls(id).and_then(set).map(|()| json!({}))
        }
        _ => return Err(USAGE.into()),
    };
    reply(answer.map_err(Failure::Refused))
}

fn controls(id: &str) -> Result<Box<dyn Controls>, String> {
    match fake::dir() {
        Some(dir) => Ok(Box::new(fake::FakeControls::open(&dir, id)?)),
        None => system::input_controls(id),
    }
}

fn default_id() -> Result<String, String> {
    let id = listed_devices()?.default_input;
    id.ok_or_else(|| "нет микрофона".into())
}

fn muted(id: &str) -> Result<Value, String> {
    Ok(json!({"id": id, "muted": controls(id)?.muted()?}))
}

fn volume(id: &str) -> Result<Value, String> {
    Ok(json!({"id": id, "volume": controls(id)?.volume()?}))
}

/// Другая машина: имя для ssh и путь помощника на ней.
pub type Remote = (String, String);

/// Микрофон, который слушает bormo: здесь или на другой машине.
///
/// Спрашивает и меняет его отдельная команда `input`: по ssh так и надо, а здесь зависшая
/// звуковая система не вешает того, кто ждёт, и вернуть микрофон после сбоя можно той же командой.
pub struct Microphone {
    id: String,
    remote: Option<Remote>,
}

impl Microphone {
    /// Микрофон mic (часть имени, None - тот, что слушает bormo) и ответ о нём на вопрос
    /// question: `muted` или `volume`. На другой машине - её вход по умолчанию.
    fn asked(
        mic: Option<&str>,
        remote: Option<&Remote>,
        question: &str,
    ) -> Result<(Self, Value), String> {
        let mut microphone = Self {
            id: match remote {
                Some(_) => String::new(),
                None => {
                    let wanted = choose::wanted_microphone(mic);
                    let found = listed_devices()?;
                    choose::microphone(&found, wanted.as_deref())?.id.clone()
                }
            },
            remote: remote.cloned(),
        };
        let mut words = vec![question, &microphone.id];
        words.retain(|word| !word.is_empty());
        let answer = microphone.ask(&words)?;
        if let Some(id) = answer["id"].as_str() {
            microphone.id = id.to_owned();
        }
        Ok((microphone, answer[question].clone()))
    }

    /// Команда `input words...` той машине, где микрофон.
    fn command(&self, words: &[&str]) -> Result<Vec<String>, String> {
        if let Some((host, helper)) = &self.remote {
            let words: Vec<String> = words.iter().map(|word| ssh::quoted(word)).collect();
            let line = format!("input {}", words.join(" "));
            return Ok(ssh::helper_command(host, helper, &line));
        }
        let me = std::env::current_exe().map_err(|e| e.to_string())?;
        let mut line = vec![me.to_string_lossy().into_owned(), "input".into()];
        line.extend(words.iter().map(|&word| word.into()));
        Ok(line)
    }

    fn ask(&self, words: &[&str]) -> Result<Value, String> {
        let place = |reason: String| match &self.remote {
            Some((host, _)) => format!("--ssh {host}: {reason}"),
            None => reason,
        };
        let done = process::output(&self.command(words)?, Vec::new(), TIMEOUT).map_err(place)?;
        let answer: Value = serde_json::from_slice(&done.stdout).unwrap_or_default();
        if done.code == 0 {
            return Ok(answer);
        }
        let reason = answer["failed"].as_str().unwrap_or(&done.reason);
        Err(place(format!("{reason} (код {})", done.code)))
    }

    /// Повторять change, пока не выйдет: сбой ssh или звуковой системы бывает разовым.
    fn insist(&self, words: &[&str]) -> Result<(), String> {
        const TRIES: usize = 3;
        const PAUSE: Duration = Duration::from_millis(500);
        let mut tries = 1;
        loop {
            match self.ask(words) {
                Err(_) if tries < TRIES => {
                    tries += 1;
                    std::thread::sleep(PAUSE);
                }
                done => return done.map(|_| ()),
            }
        }
    }

    /// Имя для сообщений и отметок.
    fn label(&self) -> String {
        let place = self.remote.as_ref().map_or("local", |(host, _)| host);
        format!("{place}:{}", self.id)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn remote_command_is_quoted() {
        let microphone = Microphone {
            id: "alsa_input.it's; rm".into(),
            remote: Some(("laptop".into(), "/h/bormotograf".into())),
        };
        let line = microphone.command(&["unmute", &microphone.id]).unwrap();
        assert_eq!(line[line.len() - 2], "laptop");
        let last = line.last().unwrap();
        assert!(
            last.ends_with(r#"'/h/bormotograf' input 'unmute' 'alsa_input.it'"'"'s; rm'"#),
            "{last}"
        );
        assert_eq!(microphone.label(), "laptop:alsa_input.it's; rm");
    }
}
