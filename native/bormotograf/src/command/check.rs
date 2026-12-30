//! `bormo check`: проверка звука вместе с пользователем (#169).
//!
//! Агент запускает её при первом подключении bormo, предупредив пользователя: сейчас прозвучит
//! фраза, ответьте на неё.
//!
//! * секунда тишины: шум микрофона; ровные нули - он выключен или нет разрешения (macOS);
//! * фраза через динамики: слышно ли её в микрофоне - по распознанным словам и по тому, повторяет ли
//!   громкость в микрофоне громкость фразы;
//! * ответ пользователя: распознанный текст и уровень речи;
//! * советы.
//!
//! Вывод построчно, без вопросов: его читает агент и пересказывает. Микрофон слушает и фразу играет
//! сама команда, синтезирует и распознаёт фоновый процесс.

use std::collections::BTreeSet;
use std::io::{BufRead, BufReader, Read, Write};
use std::process::{Child, Stdio};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use base64::Engine;
use serde_json::{Value, json};

use super::Options;
use crate::client::{Daemon, launch};
use crate::disk::Temporary;
use crate::ear::segmenter::{Heard, Phrase, Segmenter};
use crate::ear::{FRAME, RATE, level};
use crate::entry::Entry;
use crate::files::read;
use crate::own;
use crate::process::{self, Messages};
use crate::stream::now;
use crate::terminal::print;

const PHRASE: &str = "Проверка звука. Если вы меня слышите, скажите: раз, два, три.";
const EXPECTED: [&str; 3] = ["раз", "два", "три"];
/// Тишина перед фразой: уровень шума.
const NOISE: Duration = Duration::from_secs(1);
/// После фразы: отражения в комнате.
const TAIL: Duration = Duration::from_millis(500);
const LISTEN_S: f64 = 8.0;
/// Столько слов фразы, распознанных в микрофоне, - эхо.
const ECHO_WORDS: usize = 2;
/// Громкость в микрофоне на столько выше шума и повторяет фразу - тоже эхо.
const ECHO_RISE_DB: f64 = 10.0;
const ECHO_CORRELATION: f64 = 0.5;
/// Звук доходит до микрофона с задержкой не больше стольких кадров.
const MAX_LAG: usize = 20;
/// По меньшему числу кадров сходство громкости не судить.
const MIN_FRAMES: usize = 10;
/// Речь тише - советовать громкость входа, громче - перегруз.
const QUIET_DB: f64 = -45.0;
const LOUD_DB: f64 = -6.0;
const CLOSE: Duration = Duration::from_secs(5);

pub fn run(entry: &Entry, options: Options) -> Result<(), String> {
    let (mic, speaker) = (options.text("mic"), options.text("speaker"));
    let wait_s = options.number("seconds").unwrap_or(LISTEN_S);
    let output = own::device("speaker", speaker)?;
    let device = own::device("mic", mic)?;
    let name = own::text_of(&device["name"]).unwrap_or_default();
    say(&format!("микрофон: {name}"));
    say(&format!(
        "выход: {}",
        output["name"].as_str().unwrap_or_default()
    ));

    let mut voice = Voice(Daemon::get(entry)?);
    let phrase = voice.synthesize(PHRASE)?;
    let microphone = Microphone::open(&device)?;
    std::thread::sleep(NOISE);
    let before = microphone.between(0.0, now());
    let noise = level::frame_db(&before);
    let is_silent = !before.is_empty() && level::peak(&before) == 0.0;
    say(&match is_silent {
        true => "шум микрофона: ровные нули".into(),
        false => format!("шум микрофона: {noise:.0} дБ"),
    });
    say(&format!("говорю: {PHRASE}"));
    let started = now();
    phrase.play(speaker)?;
    std::thread::sleep(TAIL);
    let ended = now();
    say("жду ответа...");
    std::thread::sleep(Duration::from_secs_f64(wait_s));
    let (heard, answer) = (
        microphone.between(started, ended),
        microphone.between(ended, now()),
    );
    microphone
        .close()
        .map_err(|e| format!("микрофон {name}: {e}"))?;

    let echo = voice.echo(&phrase, &heard, if is_silent { None } else { Some(noise) })?;
    say(&match &echo {
        Some(detail) => format!("эхо: микрофон слышит динамики ({detail})"),
        None => "эхо: нет".into(),
    });
    let reply = voice.reply(&answer)?;
    say(&match &reply {
        Some(reply) => format!(
            "ответ: \"{}\", уровень речи {:.0} дБ{}",
            reply.text,
            reply.level,
            if reply.is_expected() {
                ", фразу услышали"
            } else {
                ""
            }
        ),
        None => "ответ: не слышно".into(),
    });
    // ровные нули до фразы бывают и у живого входа (монитор молчащего выхода): выключен - если
    // нули везде
    let is_muted = is_silent && level::peak(&heard) == 0.0 && level::peak(&answer) == 0.0;
    for tip in advice(
        is_muted,
        echo.is_some(),
        reply.map(|reply| reply.level),
        wait_s,
    ) {
        say(&format!("совет: {tip}"));
    }
    Ok(())
}

fn say(line: &str) {
    print(&format!("{line}\n"));
}

/// Фраза пользователя.
struct Reply {
    text: String,
    level: f64,
}

impl Reply {
    fn is_expected(&self) -> bool {
        let words = words(&self.text);
        EXPECTED
            .iter()
            .filter(|word| words.contains(**word))
            .count()
            >= 2
    }
}

/// Синтез и распознавание фоновым процессом.
struct Voice(Daemon);

impl Voice {
    fn synthesize(&mut self, text: &str) -> Result<Sound, String> {
        let folder = Temporary::new()?;
        let path = folder.join("phrase.wav");
        self.ask(&json!({"cmd": "say", "text": text, "out": path}))?;
        self.ask(&json!({"cmd": "warm"}))?; // распознавание понадобится сразу после фразы
        let failed = |e: crate::files::FileError| e.message().to_owned();
        let info = read::probe(&path).map_err(failed)?;
        let rate = info.tracks.first().and_then(|track| track.rate);
        let rate = rate.ok_or("у синтезированной фразы нет частоты")?;
        let decoded = |rate: u32| {
            let mut samples = Vec::new();
            let mut sink = |chunk: &[f32]| {
                samples.extend_from_slice(chunk);
                Ok(())
            };
            read::decode(&path, 0, rate, &mut sink).map_err(failed)?;
            Ok::<_, String>(samples)
        };
        Ok(Sound {
            samples: decoded(rate)?,
            rate,
            envelope: envelope(&decoded(RATE as u32)?),
        })
    }

    fn recognize(&mut self, mut sound: Vec<f32>) -> Result<String, String> {
        level::normalize(&mut sound);
        let bytes: Vec<u8> = sound.iter().flat_map(|x| x.to_le_bytes()).collect();
        let pcm = base64::engine::general_purpose::STANDARD.encode(bytes);
        let answer = self.ask(&json!({"cmd": "recognize", "pcm": pcm}))?;
        Ok(answer["value"]
            .as_str()
            .unwrap_or_default()
            .trim()
            .to_owned())
    }

    fn ask(&mut self, message: &Value) -> Result<Value, String> {
        let answer = self.0.ask(message);
        answer.map_err(|trouble| self.0.reason(trouble))
    }

    /// Слышен ли ответ агента в микрофоне: чем это видно. noise - уровень шума, None - нули.
    fn echo(
        &mut self,
        phrase: &Sound,
        heard: &[f32],
        noise: Option<f64>,
    ) -> Result<Option<String>, String> {
        let text = match heard.len() >= RATE / 2 {
            true => self.recognize(heard.to_vec())?,
            false => String::new(),
        };
        // слова ответа есть и во фразе: пользователь мог начать отвечать до её конца
        let spoken = words(PHRASE);
        let own = words(&text)
            .into_iter()
            .filter(|word| spoken.contains(word) && !EXPECTED.contains(&word.as_str()));
        if own.count() >= ECHO_WORDS {
            return Ok(Some(format!("распознано \"{text}\"")));
        }
        let heard = envelope(heard);
        let rise = noise.map_or(0.0, |noise| level::loud_db(heard.iter().copied()) - noise);
        let is_echo =
            rise >= ECHO_RISE_DB && similarity(&phrase.envelope, &heard) >= ECHO_CORRELATION;
        Ok(is_echo.then(|| format!("громкость +{rise:.0} дБ")))
    }

    /// Первая фраза пользователя.
    fn reply(&mut self, answer: &[f32]) -> Result<Option<Reply>, String> {
        let Some(phrase) = first_phrase(answer) else {
            return Ok(None);
        };
        let text = self.recognize(phrase.sound)?;
        let level = phrase.speech_db;
        Ok(Some(Reply { text, level }).filter(|reply| !reply.text.is_empty()))
    }
}

fn first_phrase(sound: &[f32]) -> Option<Phrase> {
    let (mut segmenter, mut heard) = (Segmenter::new(true, false), Vec::new());
    for frame in sound.as_chunks::<FRAME>().0 {
        segmenter.push(frame, 0.0, &mut heard);
    }
    segmenter.finish(0.0, &mut heard);
    heard.into_iter().find_map(|heard| match heard {
        Heard::Phrase(phrase) => Some(phrase),
        Heard::Speech(_) => None,
    })
}

fn words(text: &str) -> BTreeSet<String> {
    let text = text.to_lowercase();
    let words = text.split(|c: char| !matches!(c, 'а'..='я' | 'ё'));
    words
        .filter(|word| !word.is_empty())
        .map(str::to_owned)
        .collect()
}

/// Громкость по кадрам, дБ.
fn envelope(sound: &[f32]) -> Vec<f64> {
    let frames = sound.as_chunks::<FRAME>().0;
    frames.iter().map(|frame| level::sound_db(frame)).collect()
}

/// Насколько громкость в микрофоне повторяет громкость фразы (0..1), с задержкой.
fn similarity(played: &[f64], heard: &[f64]) -> f64 {
    let lags = (0..=MAX_LAG).filter(|lag| *lag < heard.len());
    lags.map(|lag| correlation(played, &heard[lag..]))
        .fold(0.0, f64::max)
}

fn correlation(a: &[f64], b: &[f64]) -> f64 {
    let count = a.len().min(b.len());
    if count < MIN_FRAMES {
        return 0.0;
    }
    let (a, b) = (&a[..count], &b[..count]);
    let mean = |x: &[f64]| x.iter().sum::<f64>() / count as f64;
    let (mean_a, mean_b) = (mean(a), mean(b));
    let sum = |x: &[f64], mx: f64, y: &[f64], my: f64| -> f64 {
        x.iter().zip(y).map(|(x, y)| (x - mx) * (y - my)).sum()
    };
    let spread = (sum(a, mean_a, a, mean_a) * sum(b, mean_b, b, mean_b)).sqrt();
    match spread > 1e-9 {
        true => sum(a, mean_a, b, mean_b) / spread,
        false => 0.0, // ровная громкость ничего не повторяет
    }
}

fn advice(is_muted: bool, is_echo: bool, level: Option<f64>, wait_s: f64) -> Vec<String> {
    let other = "другой микрофон - bormo devices, затем bormo check --mic ЧАСТЬ_ИМЕНИ";
    let mut tips = Vec::new();
    match level {
        _ if is_muted => {
            let permission = match cfg!(target_os = "macos") {
                true => " или у приложения Бормотограф нет разрешения на микрофон",
                false => "",
            };
            tips.push(format!(
                "микрофон отдаёт тишину: он выключен в системе{permission}; {other}"
            ));
        }
        None => tips.push(format!(
            "ответа не слышно за {wait_s:.0} с: проверьте, что говорили в этот микрофон и он не \
             выключен; {other}"
        )),
        Some(level) if level < QUIET_DB => tips.push(
            "вас слышно тихо: поднимите громкость микрофона в системе или включите --mic-gain \
             system (bormo подстроит её сам)"
                .into(),
        ),
        Some(level) if level > LOUD_DB => {
            tips.push("микрофон перегружен: уменьшите его громкость в системе".into());
        }
        Some(_) => {}
    }
    if is_echo {
        tips.push(
            "микрофон слышит динамики (без наушников): в разговоре голосом агента можно перебивать \
             - bormo chat --interrupt, подсказки на звонке - в наушники или say --mute-mic, иначе \
             их услышат собеседники"
                .into(),
        );
    }
    if tips.is_empty() {
        tips.push("звук в порядке: можно начинать".into());
    }
    tips.push(
        "запомнить другие устройства - bormo devices --mic ЧАСТЬ_ИМЕНИ --speaker ЧАСТЬ_ИМЕНИ"
            .into(),
    );
    tips
}

/// Синтезированная фраза.
struct Sound {
    samples: Vec<f32>,
    rate: u32,
    envelope: Vec<f64>,
}

impl Sound {
    /// Сыграть до конца командой `answer` (answer/mod.rs).
    fn play(&self, speaker: Option<&str>) -> Result<(), String> {
        let (rate, count) = (self.rate.to_string(), self.samples.len().to_string());
        let mut args = vec!["answer", "--rate", &rate, "--samples", &count];
        args.extend(speaker.iter().flat_map(|part| ["--speaker", part]));
        let mut child = process::command(&own::line(&args))?
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .map_err(|e| format!("воспроизведение: {e}"))?;
        let bytes: Vec<u8> = self.samples.iter().flat_map(|x| x.to_le_bytes()).collect();
        let mut stdin = child.stdin.take();
        let _ = stdin.as_mut().map(|stdin| stdin.write_all(&bytes)); // не дочитал - скажет ответ
        let mut last = Value::Null;
        for line in child
            .stdout
            .take()
            .into_iter()
            .flat_map(|out| BufReader::new(out).lines())
        {
            last = serde_json::from_str(&line.unwrap_or_default()).unwrap_or(last);
        }
        drop(stdin); // закрыть раньше - замолчит, не доиграв
        let status = child.wait().map_err(|e| e.to_string())?;
        match (&last["played"], own::text_of(&last["failed"])) {
            (Value::Bool(_), _) => Ok(()),
            (_, Some(reason)) => Err(reason),
            _ => Err(format!("воспроизведение: код {}", process::code(status))),
        }
    }
}

/// Кусок звука и время его конца.
type Block = (f64, [f32; FRAME]);

/// Микрофон своим процессом: в macOS - от имени приложения, разрешение спросят у него.
struct Microphone {
    process: Child,
    blocks: Arc<Mutex<Vec<Block>>>,
    messages: Option<Messages>,
}

impl Microphone {
    fn open(device: &Value) -> Result<Self, String> {
        let id = own::text_of(&device["id"]).ok_or("у микрофона нет id")?;
        let rate = RATE.to_string();
        let mut args = vec!["mic", "--device", &id, "--rate", &rate];
        if device["loopback"] == true {
            args.push("--loopback");
        }
        let mut process = process::command(&launch::hosted(own::line(&args)))?
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|e| format!("микрофон: {e}"))?;
        let blocks = Arc::new(Mutex::new(Vec::new()));
        if let Some(mut sound) = process.stdout.take() {
            let blocks = Arc::clone(&blocks);
            std::thread::spawn(move || {
                let mut bytes = [0; FRAME * size_of::<f32>()];
                while sound.read_exact(&mut bytes).is_ok() {
                    let mut block = [0.0; FRAME];
                    for (x, bytes) in block.iter_mut().zip(bytes.as_chunks::<4>().0) {
                        *x = f32::from_le_bytes(*bytes);
                    }
                    let mut blocks = blocks.lock().unwrap_or_else(PoisonError::into_inner);
                    blocks.push((now(), block));
                }
            });
        }
        let messages = process
            .stderr
            .take()
            .map(|stderr| Messages::read(stderr, notice));
        Ok(Self {
            process,
            blocks,
            messages,
        })
    }

    fn between(&self, start: f64, end: f64) -> Vec<f32> {
        let blocks = self.blocks.lock().unwrap_or_else(PoisonError::into_inner);
        let chosen = blocks.iter().filter(|(at, _)| start < *at && *at <= end);
        chosen.flat_map(|(_, block)| block).copied().collect()
    }

    /// Закрыть; Err - микрофон отказал раньше.
    fn close(mut self) -> Result<(), String> {
        let failed = self.process.try_wait().map_err(|e| e.to_string())?;
        if let Some(status) = failed {
            let reason = self.messages.as_ref().and_then(Messages::reason);
            return Err(reason.unwrap_or(format!("код {}", process::code(status))));
        }
        Ok(())
    }
}

/// Сообщения помощника для пользователя: чего ждёт звук.
fn notice(line: &str) -> Option<&str> {
    line.starts_with('#').then_some(line)
}

impl Drop for Microphone {
    fn drop(&mut self) {
        drop(self.process.stdin.take());
        if !matches!(process::wait(&mut self.process, CLOSE), Ok(Some(_))) {
            process::kill_tree(&mut self.process);
            let _ = self.process.wait();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn echo_repeats_loudness() {
        let phrase: Vec<f64> = (0..60)
            .map(|i| (f64::from(i) * 0.7).sin() * 20.0 - 40.0)
            .collect();
        let mut delayed = vec![-60.0; 7];
        delayed.extend(phrase.iter().map(|db| db * 0.5 - 30.0));
        assert!(similarity(&phrase, &delayed) > 0.99);
        let other: Vec<f64> = (0..60).map(|i| f64::from(i * i % 17)).collect();
        assert!(similarity(&phrase, &other) < 0.5);
        assert_eq!(similarity(&phrase, &[-50.0; 60]), 0.0);
        assert_eq!(similarity(&phrase, &[-50.0; 3]), 0.0);
    }

    #[test]
    fn expected_words() {
        let reply = |text: &str| {
            let text = text.to_owned();
            Reply { text, level: -30.0 }.is_expected()
        };
        assert!(reply("Раз, два, три."));
        assert!(reply("ну раз... Три!"));
        assert!(!reply("разве два"));
    }

    #[test]
    fn tips() {
        let tips = |is_muted, is_echo, level| advice(is_muted, is_echo, level, 8.0).join("\n");
        assert!(tips(false, false, Some(-25.0)).starts_with("звук в порядке"));
        assert!(tips(false, false, None).contains("не слышно за 8 с"));
        assert!(tips(true, false, None).starts_with("микрофон отдаёт тишину"));
        assert!(tips(false, false, Some(-50.0)).contains("--mic-gain system"));
        assert!(tips(false, false, Some(-3.0)).contains("перегружен"));
        assert!(tips(false, true, Some(-25.0)).contains("--interrupt"));
        assert!(!tips(false, true, Some(-25.0)).contains("в порядке"));
    }
}
