//! Озвучка (`say`): ответы звучат строго по очереди, следующий синтезируется, пока играет
//! предыдущий.

use std::collections::HashMap;
use std::process::Stdio;
use std::sync::Arc;
use std::sync::mpsc::{Receiver, Sender, SyncSender, channel, sync_channel};
use std::thread::JoinHandle;

use serde::Deserialize;
use serde_json::{Value, json};

use super::caller::Caller;
use super::engines::{Engines, Sound};
use super::hub::Hub;
use super::log;
use super::playing::{Manner, Playing};
use crate::own;
use crate::process;
use crate::stream::now;

/// Столько синтезированных ответов ждут воспроизведения.
const READY: usize = 2;

#[derive(Deserialize)]
pub struct Say {
    text: String,
    engine: Option<String>,
    voice: Option<String>,
    speed: Option<f64>,
    /// Записать в этот файл, а не сыграть.
    out: Option<String>,
    speaker: Option<String>,
    ssh: Option<String>,
    mute_mic: Option<bool>,
    mic: Option<String>,
}

struct Job {
    caller: Caller,
    say: Say,
    /// Когда пришёл запрос.
    arrived: f64,
}

pub struct Speaking {
    jobs: Sender<Job>,
    threads: Vec<JoinHandle<()>>,
}

impl Speaking {
    pub fn start(engines: Arc<Engines>, hub: Arc<Hub>, playing: Arc<Playing>) -> Self {
        let (jobs, asked) = channel();
        let (ready, waiting) = sync_channel(READY);
        let synthesis = std::thread::spawn(move || synthesize_all(&engines, &asked, &ready));
        let playback = std::thread::spawn(move || play_all(&hub, &playing, &waiting));
        Self {
            jobs,
            threads: vec![synthesis, playback],
        }
    }

    pub fn say(&self, caller: Caller, say: Say) {
        let arrived = now();
        let _ = self.jobs.send(Job {
            caller,
            say,
            arrived,
        });
    }

    /// Новых ответов не будет: потоки, которые доиграют принятое.
    pub fn close(self) -> Vec<JoinHandle<()>> {
        self.threads
    }
}

fn synthesize_all(engines: &Engines, jobs: &Receiver<Job>, ready: &SyncSender<(Job, Sound)>) {
    if let Err(e) = engines.warm_voice() {
        log(&format!("прогрев синтеза: {e}")); // загрузится по первому запросу, ошибка - ему
    }
    for job in jobs {
        let say = &job.say;
        let (name, voice) = (say.engine.as_deref(), say.voice.as_deref());
        let sound = engines.synthesize(&say.text, name, voice, say.speed.unwrap_or(1.0));
        match (sound, &say.out) {
            (Err(e), _) => job.caller.fail(&e),
            (Ok(sound), Some(path)) => match write(path, &sound) {
                Ok(()) => job.caller.answer(json!({})),
                Err(e) => job.caller.fail(&e),
            },
            (Ok(sound), None) => {
                let _ = ready.send((job, sound));
            }
        }
    }
}

/// Файл по расширению; пишет его отдельный процесс (`encode`).
fn write(path: &str, sound: &Sound) -> Result<(), String> {
    let line = own::line(&["encode", path, "--rate", &sound.rate.to_string()]);
    let mut child = process::command(&line)?
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| e.to_string())?;
    let errors = process::gather(child.stderr.take());
    if let Some(mut stdin) = child.stdin.take() {
        let bytes: Vec<u8> = sound.samples.iter().flat_map(|x| x.to_le_bytes()).collect();
        let _ = std::io::Write::write_all(&mut stdin, &bytes); // не дочитал - скажет его код
    }
    let status = child.wait().map_err(|e| e.to_string())?;
    if status.success() {
        return Ok(());
    }
    let errors = errors.recv_timeout(process::PIPE_WAIT).unwrap_or_default();
    let reason = process::last_line(&errors);
    Err(reason.trim_start_matches("помощник: ").to_owned())
}

fn play_all(hub: &Hub, playing: &Playing, ready: &Receiver<(Job, Sound)>) {
    // когда агента перебили - посреди ответа или до него, - по машинам: ответы, пришедшие раньше,
    // уже не нужны
    let mut interrupted: HashMap<Option<String>, f64> = HashMap::new();
    for (job, sound) in ready {
        if job.caller.is_gone() {
            continue; // say прервали, пока ждал очереди
        }
        let Job {
            caller,
            say,
            arrived,
        } = job;
        let manner = Manner {
            speaker: say.speaker,
            host: say.ssh,
            mute_mic: say.mute_mic.unwrap_or_default(),
            mic: say.mic,
        };
        if interrupted
            .get(&manner.host)
            .is_some_and(|at| arrived < *at)
        {
            caller.answer(json!({"interrupted": true}));
            continue;
        }
        if !hub.wait_turn(manner.host.as_deref(), || caller.is_gone()) {
            interrupted.insert(manner.host, now());
            caller.answer(json!({"interrupted": true}));
            continue;
        }
        if caller.is_gone() {
            continue;
        }
        let played = playing.play(hub, &sound, &say.text, &manner);
        let stopped = now();
        // звук оборвался или не начинался: образец голоса агента - только до этого момента, иначе
        // несыгранное вычиталось бы из микрофона и отсеивало фразы пользователя (#86, #91)
        if !played.as_ref().is_ok_and(|played| played.whole) {
            hub.stopped(manner.host.as_deref(), stopped);
        }
        match played {
            Err(e) => caller.fail(&e),
            Ok(played) => {
                let mut answer = json!({});
                if !played.notes.is_empty() {
                    answer["note"] = Value::from(played.notes.join("; "));
                }
                if !played.whole {
                    interrupted.insert(manner.host, stopped);
                    answer["interrupted"] = true.into();
                }
                caller.answer(answer);
            }
        }
    }
}
