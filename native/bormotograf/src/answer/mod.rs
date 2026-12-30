//! `answer`: сыграть ответ агента здесь или на другой машине, с отметками для отсева его эха (#235).
//!
//! `bormotograf answer --rate N --samples N [--speaker ЧАСТЬ | --ssh МАШИНА --helper ПУТЬ]
//! [--marked] [--mute-mic [--mic ЧАСТЬ]] [--patience С]`
//!
//! stdin - samples отсчётов float32 little-endian, моно; закрыт раньше конца ответа - замолчать.
//! stdout - строки JSON: `{"start": время}`, когда звук начался, `{"note": "..."}`, если микрофон
//! не выключился или не включился, и последней `{"played": true}`,
//! false - замолчал, не доиграв; отказ - `{"failed": "причина"}` и код 1.
//!
//! * --speaker - выход, как у `device speaker`;
//! * --helper - помощник на той машине, его путь даёт `deliver`;
//! * --marked - отметить, что ответ звучит (marks.rs);
//! * --mute-mic - микрофон --mic той же машины выключен, пока ответ звучит (microphone/muted.rs);
//! * --patience - звук не начался за столько секунд - сказать, чего он ждёт (#255).

pub mod marks;
mod pieces;
mod session;

use std::io::{Read, Write};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering::SeqCst};
use std::time::Duration;

use serde_json::{Value, json};

use crate::fetch::{Failure, reply};
use crate::microphone::{Remote, muted};
use crate::stream::now;
use crate::{choose, listed_devices, models, number, process, ssh};
use marks::Mark;
use session::{Event, Player};

const PATIENCE: Duration = Duration::from_secs(3);

struct Request {
    rate: u32,
    samples: usize,
    speaker: Option<String>,
    /// Другая машина и помощник на ней.
    remote: Option<Remote>,
    marked: bool,
    mute_mic: bool,
    mic: Option<String>,
    patience: Duration,
}

/// Команда `answer`.
pub fn run(args: &[String]) -> Result<(), String> {
    let request = parse(args)?;
    process::ignore_interrupt(); // Ctrl+C - дело bormo: он закроет stdin, и ответ смолкнет
    let mut bytes = vec![0; request.samples * 4];
    if std::io::stdin().read_exact(&mut bytes).is_err() {
        return reply(Ok(json!({"played": false}))); // прервали раньше, чем передали звук
    }
    let sound = bytes.as_chunks::<4>().0;
    let sound = sound.iter().map(|x| f32::from_le_bytes(*x)).collect();
    let stop = watch_owner();
    reply(unheard(&request, sound, &stop).map_err(Failure::Refused))
}

/// Строка для bormo. Его уже нет - не беда: ответ смолкнет по закрытому stdin.
fn tell(line: &Value) {
    let _ = writeln!(std::io::stdout(), "{line}");
}

/// Ответ - с выключенным микрофоном, если так просили.
fn unheard(request: &Request, sound: Vec<f32>, stop: &AtomicBool) -> Result<Value, String> {
    let note = |problem: String| {
        eprintln!("# {problem}");
        tell(&json!({"note": problem}));
    };
    let mut off = None;
    if request.mute_mic {
        off = muted::mute(request.mic.as_deref(), request.remote.as_ref()).unwrap_or_else(|e| {
            note(e);
            None
        });
    }
    let played = answer(request, sound, stop);
    if let Some(Err(problem)) = off.map(muted::Muted::end) {
        note(problem);
    }
    played
}

fn parse(args: &[String]) -> Result<Request, String> {
    let (mut rate, mut samples, mut speaker) = (0, None, None);
    let (mut host, mut helper) = (None, None);
    let (mut marked, mut patience) = (false, PATIENCE);
    let (mut mute_mic, mut mic) = (false, None);
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        if arg == "--marked" {
            marked = true;
            continue;
        }
        if arg == "--mute-mic" {
            mute_mic = true;
            continue;
        }
        let value = rest.next();
        let text = || value.cloned().ok_or(format!("{arg}: нужно значение"));
        match arg.as_str() {
            "--rate" => rate = number(arg, value)?,
            "--samples" => samples = Some(number(arg, value)?),
            "--speaker" => speaker = Some(text()?),
            "--mic" => mic = Some(text()?),
            "--ssh" => host = Some(text()?),
            "--helper" => helper = Some(text()?),
            "--patience" => patience = Duration::from_secs_f64(number(arg, value)?),
            other => return Err(format!("непонятный параметр {other:?}")),
        }
    }
    if rate == 0 {
        return Err("answer: нужно --rate N".into());
    }
    if host.is_some() != helper.is_some() {
        return Err("answer: --ssh и --helper - только вместе".into());
    }
    Ok(Request {
        rate,
        samples: samples.ok_or("answer: нужно --samples N")?,
        speaker,
        remote: host.zip(helper),
        marked,
        mute_mic,
        mic,
        patience,
    })
}

/// Флаг "замолчать": stdin закрыт.
fn watch_owner() -> Arc<AtomicBool> {
    let stop = Arc::new(AtomicBool::new(false));
    let flag = stop.clone();
    std::thread::spawn(move || {
        let mut block = [0; 256];
        while matches!(std::io::stdin().read(&mut block), Ok(read) if read > 0) {}
        flag.store(true, SeqCst);
    });
    stop
}

fn answer(request: &Request, sound: Vec<f32>, stop: &AtomicBool) -> Result<Value, String> {
    let host = request.remote.as_ref().map(|(host, _)| host.as_str());
    let (sound, rate) = match host {
        Some(_) => pieces::for_network(sound, request.rate)?,
        None => (sound, request.rate),
    };
    let length_s = sound.len() as f64 / f64::from(rate);
    let _mark = if request.marked {
        let mark = Mark::new(&models::home(), length_s, host);
        Some(mark.map_err(|e| format!("отметка воспроизведения: {e}"))?)
    } else {
        None
    };
    let samples = pieces::samples(&sound);
    let pieces = pieces::cut(&samples, rate);
    let pieces = pieces.into_iter().map(<[i16]>::to_vec).collect();
    let (player, prompt) = player(request, rate)?;
    let played = session::play(player, pieces, stop, |event| match event {
        Event::Started => tell(&json!({"start": now()})),
        Event::Waiting => prompt.iter().for_each(|text| eprintln!("{text}")),
    })?;
    Ok(json!({"played": played}))
}

/// Чем играть и что сказать, если звук не начинается.
fn player(request: &Request, rate: u32) -> Result<(Player, Option<String>), String> {
    let patience = request.patience;
    if let Some((host, helper)) = &request.remote {
        let player = Player {
            command: ssh::helper_command(host, helper, &format!("play --rate {rate}")),
            place: format!("по ssh на {host}"),
            patience,
        };
        return Ok((player, None));
    }
    let found = listed_devices()?;
    let wanted = choose::wanted_speaker(request.speaker.as_deref());
    let output = choose::speaker(&found, wanted.as_deref())?;
    let me = std::env::current_exe().map_err(|e| e.to_string())?;
    let me = me.to_string_lossy();
    let prompt = choose::microphone_prompt(&found, output);
    let player = Player {
        command: [
            &me,
            "play",
            "--rate",
            &rate.to_string(),
            "--device",
            &output.id,
        ]
        .map(str::to_owned)
        .to_vec(),
        place: format!("выход {}", output.name),
        patience,
    };
    Ok((player, prompt.filter(|_| cfg!(target_os = "macos"))))
}
