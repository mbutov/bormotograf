//! Воспроизведение ответа (`answer`) и его обрыв, когда пользователь перебил агента.

use std::io::{BufRead, BufReader, Write};
use std::process::{ChildStdin, Stdio};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Mutex};

use serde_json::Value;

use super::engines::Sound;
use super::hub::Hub;
use super::{RATE, lock};
use crate::files::resample::Resampler;
use crate::own;
use crate::process;

/// Как сыграть ответ.
#[derive(Default)]
pub struct Manner {
    /// Часть имени или id выхода.
    pub speaker: Option<String>,
    /// Другая машина.
    pub host: Option<String>,
    /// Микрофон той же машины выключен, пока ответ звучит.
    pub mute_mic: bool,
    pub mic: Option<String>,
}

pub struct Played {
    /// false - замолчал, не доиграв.
    pub whole: bool,
    /// Когда зазвучал; None - не успел.
    pub start: Option<f64>,
    /// Микрофон не выключился или не включился: агент должен узнать, а не думать, что обошлось.
    pub notes: Vec<String>,
}

/// Ответ, который звучит сейчас: где и как его оборвать.
#[derive(Default)]
pub struct Playing(Mutex<Option<(Option<String>, Sender<()>)>>);

impl Playing {
    /// Оборвать ответ, если он звучит на машине host: перебивание на одной машине не обрывает
    /// ответа на другой (#136).
    pub fn interrupt(&self, host: Option<&str>) {
        if let Some((place, stop)) = &*lock(&self.0)
            && place.as_deref() == host
        {
            let _ = stop.send(());
        }
    }

    /// Сыграть ответ text; hub узнаёт, когда звук начался.
    pub fn play(
        &self,
        hub: &Hub,
        sound: &Sound,
        text: &str,
        manner: &Manner,
    ) -> Result<Played, String> {
        let reference: Arc<[f32]> = resampled(sound)?.into();
        let mut child = process::command(&line(sound, manner)?)?
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .map_err(|e| format!("воспроизведение не запустилось: {e}"))?;
        let (stop, stopped) = channel();
        if let Some(stdin) = child.stdin.take() {
            let bytes = sound.samples.iter().flat_map(|x| x.to_le_bytes()).collect();
            std::thread::spawn(move || feed(stdin, bytes, &stopped));
        }
        *lock(&self.0) = Some((manner.host.clone(), stop));
        let mut last = Value::Null;
        let mut began = None;
        let mut notes = Vec::new();
        for line in BufReader::new(child.stdout.take().ok_or("нет вывода")?).lines() {
            last = serde_json::from_str(&line.unwrap_or_default()).unwrap_or_default();
            if let Some(start) = last["start"].as_f64() {
                began = Some(start);
                hub.played(manner.host.as_deref(), start, &reference, text);
            }
            notes.extend(own::text_of(&last["note"]));
        }
        lock(&self.0).take();
        let status = child.wait().map_err(|e| e.to_string())?;
        match last["played"].as_bool() {
            Some(whole) => Ok(Played {
                whole,
                start: began,
                notes,
            }),
            None => Err(own::text_of(&last["failed"]).unwrap_or_else(|| {
                let code = process::code(status);
                format!("помощник bormotograf вышел с кодом {code}")
            })),
        }
    }
}

/// Звук - процессу; stdin закрыть, когда ответ пора оборвать или он уже доиграл.
fn feed(mut stdin: ChildStdin, sound: Vec<u8>, stopped: &Receiver<()>) {
    if stdin.write_all(&sound).and_then(|()| stdin.flush()).is_ok() {
        let _ = stopped.recv();
    }
}

fn line(sound: &Sound, manner: &Manner) -> Result<Vec<String>, String> {
    let (rate, samples) = (sound.rate.to_string(), sound.samples.len().to_string());
    let mut line = own::line(&["answer", "--rate", &rate, "--samples", &samples, "--marked"]);
    let mut add = |words: &[&str]| line.extend(words.iter().map(|&word| word.to_owned()));
    match (&manner.host, &manner.speaker) {
        (Some(host), _) => add(&["--ssh", host, "--helper", &own::helper_on(host)?]),
        (None, Some(speaker)) => add(&["--speaker", speaker]),
        (None, None) => {}
    }
    if manner.mute_mic {
        add(&["--mute-mic"]);
        if let Some(mic) = &manner.mic {
            add(&["--mic", mic]);
        }
    }
    Ok(line)
}

/// Звук ответа с частотой распознавания: образец, который вычитают из микрофона.
fn resampled(sound: &Sound) -> Result<Vec<f32>, String> {
    let mut found = Vec::new();
    let mut resampler = Resampler::new(sound.rate, RATE as u32)?;
    let mut keep = |part: &[f32]| {
        found.extend_from_slice(part);
        Ok(())
    };
    let pushed = resampler.push(&sound.samples, &mut keep);
    let finished = pushed.and_then(|()| resampler.finish(&mut keep));
    finished.map_err(|e| e.to_string())?;
    Ok(found)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn interrupted_only_on_its_machine() {
        let (stop, stopped) = channel();
        let playing = Playing(Mutex::new(Some((Some("u@h".into()), stop))));
        playing.interrupt(None);
        playing.interrupt(Some("u@other"));
        assert!(stopped.try_recv().is_err());
        playing.interrupt(Some("u@h"));
        assert!(stopped.try_recv().is_ok());
    }
}
