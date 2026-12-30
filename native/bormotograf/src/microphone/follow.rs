//! `input follow`: громкость входа в системе - по речи (`--mic-gain system`, #99).
//!
//! Усиление до оцифровки лучше цифрового: шум оцифровки не растёт вместе с речью, а перегруз можно
//! убрать, только убавив вход. Так же делает автонастройка микрофона в Zoom и Teams.
//!
//! stdin - по строке JSON на фразу: `{"level": уровень речи, дБ, "peak": пик}`; закрыт - вернуть
//! прежнюю громкость и выйти. stdout - `{"note": "..."}`, если громкость не подстроить: дальше
//! bormo усиливает только сам. Громкость общая для всех программ; процесс упал - прежнюю вернут по
//! отметке (marks.rs).

use std::io::BufRead;
use std::sync::mpsc;
use std::time::{Duration, Instant};

use serde::Deserialize;
use serde_json::json;

use super::marks::{Kind, Mark};
use super::{Microphone, Remote};
use crate::ear::GAIN_TARGET_DB;
use crate::{number, process};

/// Подстраивать не чаще: уровень следующих фраз должен успеть показать результат.
const PERIOD: Duration = Duration::from_secs(4);
/// Речь тише рабочего уровня больше чем на столько - прибавить вход, громче - убавить.
const QUIET_DB: f64 = 6.0;
const LOUD_DB: f64 = 6.0;
/// Пики фразы у предела - перегруз, убавить.
const CLIP: f64 = 0.98;
/// Громкость за раз меняется не больше чем в столько раз.
const STEP_UP: f64 = 1.4;
const STEP_DOWN: f64 = 0.8;
/// Меньшая разница - та же громкость.
const SAME: f64 = 0.01;

#[derive(Deserialize)]
struct Phrase {
    level: f64,
    peak: f64,
}

struct Request {
    mic: Option<String>,
    remote: Option<Remote>,
    period: Duration,
}

pub fn run(args: &[String]) -> Result<(), String> {
    let request = parse(args)?;
    process::ignore_interrupt(); // Ctrl+C - дело bormo: он закроет stdin, и громкость вернётся
    if let Err(problem) = follow(&request, &phrases()) {
        println!(
            "{}",
            json!({"note": format!("--mic-gain system: {problem}")})
        );
    }
    Ok(())
}

fn parse(args: &[String]) -> Result<Request, String> {
    let (mut mic, mut host, mut helper, mut period) = (None, None, None, PERIOD);
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        let value = rest.next();
        let text = || value.cloned().ok_or(format!("{arg}: нужно значение"));
        match arg.as_str() {
            "--mic" => mic = Some(text()?),
            "--ssh" => host = Some(text()?),
            "--helper" => helper = Some(text()?),
            "--period" => period = Duration::from_secs_f64(number(arg, value)?),
            other => return Err(format!("непонятный параметр {other:?}")),
        }
    }
    if host.is_some() != helper.is_some() {
        return Err("input follow: --ssh и --helper - только вместе".into());
    }
    Ok(Request {
        mic,
        remote: host.zip(helper),
        period,
    })
}

/// Фразы из stdin; закрыт - отправителя нет.
fn phrases() -> mpsc::Receiver<Phrase> {
    let (sender, received) = mpsc::channel();
    std::thread::spawn(move || {
        for line in std::io::stdin().lock().lines().map_while(Result::ok) {
            if let Ok(phrase) = serde_json::from_str(&line)
                && sender.send(phrase).is_err()
            {
                return;
            }
        }
    });
    received
}

/// Подстраивать, пока идут фразы, и вернуть прежнюю громкость.
fn follow(request: &Request, phrases: &mpsc::Receiver<Phrase>) -> Result<(), String> {
    let unknown = |e: String| format!("громкость входа не узнать, не трогаю её: {e}");
    let (microphone, volume) =
        Microphone::asked(request.mic.as_deref(), request.remote.as_ref(), "volume")
            .map_err(unknown)?;
    let original = volume.as_f64();
    let original = original.ok_or_else(|| unknown("непонятный ответ".into()))?;
    // шесть знаков: у PulseAudio 65536 ступеней, прежняя возвращается точно
    let exact = format!("{original:.6}");
    let back = ["volume", &microphone.id, &exact];
    let mark = Mark::new(
        Kind::Volume,
        &microphone.label(),
        &microphone.command(&back)?,
    )
    .map_err(|e| format!("не трогаю громкость входа: {e}"))?;

    let mut volume = original;
    let adjusted = adjust(&microphone, &mut volume, request.period, phrases);
    if (volume - original).abs() >= SAME || adjusted.is_err() {
        microphone.insist(&back).map_err(|e| {
            format!(
                "громкость входа не вернулась ({:.0}%): {e}",
                original * 100.0
            )
        })?;
    }
    mark.forget();
    adjusted
}

fn adjust(
    microphone: &Microphone,
    volume: &mut f64,
    period: Duration,
    phrases: &mpsc::Receiver<Phrase>,
) -> Result<(), String> {
    let mut changed: Option<Instant> = None;
    while let Ok(mut phrase) = phrases.recv() {
        // решает последняя фраза: остальные - до прошлой подстройки
        while let Ok(newer) = phrases.try_recv() {
            phrase = newer;
        }
        if changed.is_some_and(|at| at.elapsed() < period) {
            continue;
        }
        let new = step(*volume, &phrase).filter(|new| (new - *volume).abs() >= SAME);
        let Some(new) = new else { continue };
        let words = ["volume", &microphone.id, &format!("{new:.6}")];
        microphone.ask(&words).map_err(|e| {
            format!("громкость входа не изменить, дальше усиливаю только в bormo: {e}")
        })?;
        eprintln!(
            "# громкость входа {}: {:.0}% -> {:.0}% (речь {:.0} дБ)",
            microphone.id,
            *volume * 100.0,
            new * 100.0,
            phrase.level
        );
        (*volume, changed) = (new, Some(Instant::now()));
    }
    Ok(())
}

/// Новая громкость входа после фразы; None - не менять. Выше 100% не поднимается: дальше - то же
/// цифровое усиление.
fn step(volume: f64, phrase: &Phrase) -> Option<f64> {
    let hundredths = |value: f64| (value * 100.0).round() / 100.0;
    if phrase.peak >= CLIP || phrase.level > GAIN_TARGET_DB + LOUD_DB {
        return Some(hundredths(volume * STEP_DOWN));
    }
    if phrase.level < GAIN_TARGET_DB - QUIET_DB && volume < 1.0 {
        // шкала кубическая, как в PulseAudio: дБ = 60 lg; у Windows и macOS своя, потому и STEP_UP
        let factor = 10f64.powf((GAIN_TARGET_DB - phrase.level) / 60.0);
        return Some(hundredths(volume * factor.min(STEP_UP)).min(1.0));
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn steps() {
        let step = |volume, over_db, peak| {
            let level = GAIN_TARGET_DB + over_db;
            step(volume, &Phrase { level, peak })
        };
        assert_eq!(step(0.5, 0.0, 0.3), None); // речь на рабочем уровне
        assert_eq!(step(0.5, -30.0, 0.01), Some(0.7)); // тихо: не больше STEP_UP
        assert_eq!(step(0.5, -7.0, 0.05), Some(0.65)); // по разнице уровней
        assert_eq!(step(0.9, -30.0, 0.01), Some(1.0)); // выше 100% - нет
        assert_eq!(step(1.0, -30.0, 0.01), None);
        assert_eq!(step(0.5, 10.0, 0.5), Some(0.4)); // громко
        assert_eq!(step(0.5, 0.0, 0.99), Some(0.4)); // перегруз
    }
}
