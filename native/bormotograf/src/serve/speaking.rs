//! Озвучка (`say`): ответы звучат строго по очереди, следующий синтезируется, пока играет
//! предыдущий.

use std::borrow::Cow;
use std::collections::HashMap;
use std::process::Stdio;
use std::sync::Arc;
use std::sync::mpsc::{Receiver, Sender, SyncSender, channel, sync_channel};
use std::thread::JoinHandle;

use serde::Deserialize;
use serde_json::{Value, json};

use super::caller::Caller;
use super::engines::{Engines, Sound};
use super::hub::{Hub, Turn};
use super::log;
use super::playing::{Manner, Playing};
use super::said::words_after;
use crate::own;
use crate::process;
use crate::stream::now;

/// Столько синтезированных ответов ждут воспроизведения.
const READY: usize = 2;
/// Столько раз ответ продолжается после звука без слов; больше - рядом шумно.
const RESUMES: usize = 5;
/// Продолжать не с полуслова: с самого тихого места в этих секундах до обрыва. Ближе к обрыву звук
/// пользователь уже мог не услышать.
const STEP_BACK_S: std::ops::Range<f64> = 0.3..1.5;
/// Тише всего - кусок такой длины.
const QUIET_S: f64 = 0.06;
/// Осталось меньше - ответ уже прозвучал.
const REST_S: f64 = 0.3;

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
    /// Время последней строки chat, которую агент учёл в ответе, ЧЧ:ММ:СС.
    seen: Option<String>,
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
        let Job {
            caller,
            say,
            arrived,
        } = job;
        if caller.is_gone() {
            continue; // say прервали, пока ждал очереди
        }
        let manner = Manner {
            speaker: say.speaker,
            host: say.ssh,
            mute_mic: say.mute_mic.unwrap_or_default(),
            mic: say.mic,
        };
        let is_gone = || caller.is_gone();
        let is_late = interrupted
            .get(&manner.host)
            .is_some_and(|at| arrived < *at);
        let stale = stale(
            hub,
            manner.host.as_deref(),
            say.seen.as_deref(),
            is_late,
            is_gone,
        );
        if caller.is_gone() {
            continue;
        }
        let played = match stale {
            Some(answer) => Ok(answer),
            None => play_through(hub, playing, sound, &say.text, &manner, is_gone),
        };
        match played {
            Err(e) => caller.fail(&e),
            Ok(mut answer) => {
                if let Some(seen) = &say.seen {
                    check_seen(hub, manner.host.as_deref(), seen, &mut answer);
                }
                if answer["interrupted"] == true {
                    interrupted.insert(manner.host, now());
                }
                caller.answer(answer);
            }
        }
    }
}

/// Дождаться очереди говорить на машине host; ответ устарел - что сказать агенту вместо него.
///
/// seen - время последней строки chat, которую агент учёл; is_late - ответ пришёл раньше, чем его
/// перебили. Известную строку агент назвал сам, и судить по времени просьбы незачем.
fn stale(
    hub: &Hub,
    host: Option<&str>,
    seen: Option<&str>,
    is_late: bool,
    is_gone: impl Fn() -> bool,
) -> Option<Value> {
    let newer = || seen.and_then(|seen| hub.talk.after(host, seen));
    let is_known = newer().is_some();
    if is_late && !is_known {
        return Some(json!({"interrupted": true}));
    }
    let turn = hub.wait_turn(host, is_known, is_gone);
    let lines = newer().unwrap_or_default();
    match (lines.is_empty(), turn) {
        (false, _) => Some(json!({"interrupted": true, "lines": lines})),
        (true, Turn::Phrase) => Some(json!({"interrupted": true})),
        (true, _) => None,
    }
}

/// Агент назвал строку, которой не было: сказать ему.
fn check_seen(hub: &Hub, host: Option<&str>, seen: &str, answer: &mut Value) {
    if hub.talk.after(host, seen).is_none() && !hub.talk.is_empty(host) {
        let note = format!("строки с временем {seen} в bormo chat не было");
        add_note(answer, &note);
    }
}

fn add_note(answer: &mut Value, note: &str) {
    answer["note"] = match answer["note"].as_str() {
        Some(other) => format!("{other}; {note}").into(),
        None => note.into(),
    };
}

/// Сыграть ответ. Оборвался, а слов не было - кашель, стук, "угу", - продолжить с того же места (#291).
fn play_through(
    hub: &Hub,
    playing: &Playing,
    mut sound: Sound,
    text: &str,
    manner: &Manner,
    is_gone: impl Fn() -> bool,
) -> Result<Value, String> {
    let (began, host) = (now(), manner.host.as_deref());
    let mut text = Cow::Borrowed(text);
    let mut answer = json!({});
    let mut resumes = 0;
    loop {
        let played = playing.play(hub, &sound, &text, manner);
        let stopped = now();
        // звук оборвался или не начинался: образец голоса агента - только до этого момента, иначе
        // несыгранное вычиталось бы из микрофона и отсеивало фразы пользователя (#86, #91)
        if !played.as_ref().is_ok_and(|played| played.whole) {
            hub.stopped(host, stopped);
        }
        let played = played.inspect_err(|_| hub.said.ended(host))?;
        for note in &played.notes {
            add_note(&mut answer, note);
        }
        if played.whole {
            return Ok(answer);
        }
        let turn = match resumes < RESUMES {
            true => hub.wait_words(host, began, &is_gone),
            false => Turn::Noise,
        };
        if turn != Turn::Nothing || is_gone() {
            hub.said.ended(host);
            answer["interrupted"] = true.into();
            if turn == Turn::Noise {
                answer["noise"] = true.into();
            }
            return Ok(answer);
        }
        let from = resume_at(&sound, played.start.map_or(0.0, |start| stopped - start));
        let count = sound.samples.len();
        if ((count - from) as f64) < REST_S * f64::from(sound.rate) {
            return Ok(answer);
        }
        text = words_after(&text, from as f64 / count as f64).into();
        sound.samples.drain(..from);
        resumes += 1;
    }
}

/// С какого отсчёта продолжить ответ, смолкший через played секунд: с паузы между словами.
fn resume_at(sound: &Sound, played: f64) -> usize {
    let at = |seconds: f64| (seconds.max(0.0) * f64::from(sound.rate)) as usize;
    let size = at(QUIET_S).max(1);
    let last = at(played - STEP_BACK_S.start).min(sound.samples.len().saturating_sub(size));
    // отступать не больше чем на половину: иначе частые "угу" не дали бы ответу продвинуться
    let first = at(played - STEP_BACK_S.end.min(played / 2.0)).min(last);
    let loudness = |from: usize| -> f32 {
        sound.samples[from..from + size]
            .iter()
            .map(|x| x.abs())
            .sum()
    };
    let places = (first..=last).step_by((size / 4).max(1));
    places
        .min_by(|a, b| loudness(*a).total_cmp(&loudness(*b)))
        .unwrap_or(0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resumed_from_pause_between_words() {
        let mut samples = vec![0.3; 16000 * 4];
        samples[33600..35200].fill(0.0); // пауза на 2.1-2.2 с
        let sound = Sound {
            samples,
            rate: 16000,
        };
        let from = resume_at(&sound, 3.0);
        assert!((33600..35200).contains(&from), "{from}");
        assert_eq!(resume_at(&sound, 0.0), 0);
        assert_eq!(resume_at(&sound, 0.2), 0); // только начал - с начала
        assert!(resume_at(&sound, 1.4) >= 11200); // продвинулся хотя бы на половину
        assert!(resume_at(&sound, 60.0) < 16000 * 4);
    }
}
