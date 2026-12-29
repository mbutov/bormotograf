//! `synth`: синтез голосом Piper (#233).
//!
//! `bormotograf synth --library ФАЙЛ --model ФАЙЛ --tokens ФАЙЛ --espeak КАТАЛОГ
//! --noise X --noise-w X --length X --threads N` - загрузить голос один раз и читать
//! вслух, пока открыт stdin. Модель считает библиотека sherpa-onnx (sherpa.rs), её
//! помощник загружает при запуске: в ней espeak-ng под GPL, и в помощник он не входит.
//!
//! stdout: `ready ЧАСТОТА\n`, когда голос загружен. Дальше на каждый запрос из stdin
//! `say СКОРОСТЬ N\n` и N байт текста UTF-8 - один ответ:
//!
//! * `audio N\n` и N отсчётов float32 (little-endian), моно;
//! * `error ПРИЧИНА\n` - фраза не прочитана, можно просить следующую.
//!
//! Текст - как его написали: словами его делает text::for_piper.

mod chunks;
mod sherpa;

use std::io::{BufRead, Write};

use crate::text;

/// Кусок длиннее - долгий и памятью: текст режется по предложениям.
const CHUNK_CHARS: usize = 600;
/// Тишина в начале: устройство вывода просыпается и съедает первый слог.
const LEAD_S: f64 = 0.15;
/// Пауза после каждого куска.
const PAUSE_S: f64 = 0.25;
/// Самый большой текст: защита от испорченного заголовка, а не ограничение ответа.
const MAX_TEXT_BYTES: usize = 64 << 20;

/// Голос: текст словами - в звук.
trait Voice {
    fn rate(&self) -> u32;
    fn synthesize(&self, text: &str, speed: f32) -> Result<Vec<f32>, String>;
}

/// Команда `synth`.
pub fn run(args: &[String]) -> Result<(), String> {
    let voice = sherpa::Piper::load(&parse(args)?)?;
    serve(
        &voice,
        &mut std::io::stdin().lock(),
        &mut std::io::stdout().lock(),
    )
}

fn parse(args: &[String]) -> Result<sherpa::Options, String> {
    let mut options = sherpa::Options::default();
    let mut rest = args.iter();
    while let Some(name) = rest.next() {
        let value = rest.next().ok_or(format!("{name}: нужно значение"))?;
        let number = || -> Result<f32, String> {
            let wrong = |_| format!("{name}: нужно число, а не {value:?}");
            value.parse().map_err(wrong)
        };
        match name.as_str() {
            "--library" => options.library = value.clone(),
            "--model" => options.model = value.clone(),
            "--tokens" => options.tokens = value.clone(),
            "--espeak" => options.espeak = value.clone(),
            "--noise" => options.noise = number()?,
            "--noise-w" => options.noise_w = number()?,
            "--length" => options.length = number()?,
            "--threads" => options.threads = number()? as i32,
            other => return Err(format!("synth: непонятный параметр {other:?}")),
        }
    }
    let files = [
        ("--library", &options.library),
        ("--model", &options.model),
        ("--tokens", &options.tokens),
        ("--espeak", &options.espeak),
    ];
    for (name, value) in files {
        if value.is_empty() {
            return Err(format!("synth: нужно {name}"));
        }
        if !std::path::Path::new(value).exists() {
            return Err(format!("{name}: нет файла {value}"));
        }
    }
    Ok(options)
}

/// Отвечать на запросы, пока не закроется stdin.
fn serve(
    voice: &impl Voice,
    input: &mut impl BufRead,
    output: &mut impl Write,
) -> Result<(), String> {
    let written = |e: std::io::Error| format!("запись stdout: {e}");
    writeln!(output, "ready {}", voice.rate()).map_err(written)?;
    output.flush().map_err(written)?;
    while let Some((text, speed)) = read_request(input)? {
        match read_aloud(voice, &text, speed) {
            Ok(samples) => {
                let bytes: Vec<u8> = samples.iter().flat_map(|x| x.to_le_bytes()).collect();
                writeln!(output, "audio {}", samples.len()).map_err(written)?;
                output.write_all(&bytes).map_err(written)?;
            }
            Err(reason) => {
                writeln!(output, "error {}", reason.replace('\n', " ")).map_err(written)?;
            }
        }
        output.flush().map_err(written)?;
    }
    Ok(())
}

/// Следующий запрос: текст и скорость; None - stdin закрыт.
fn read_request(input: &mut impl BufRead) -> Result<Option<(String, f32)>, String> {
    let failed = |e: std::io::Error| format!("чтение stdin: {e}");
    let mut line = String::new();
    if input.read_line(&mut line).map_err(failed)? == 0 {
        return Ok(None);
    }
    let wrong = || format!("непонятный запрос {:?}", line.trim_end());
    let fields: Vec<&str> = line.split_whitespace().collect();
    let ["say", speed, size] = fields[..] else {
        return Err(wrong());
    };
    let speed: f32 = speed.parse().map_err(|_| wrong())?;
    let size: usize = size.parse().map_err(|_| wrong())?;
    if size > MAX_TEXT_BYTES || !speed.is_finite() || speed <= 0.0 {
        return Err(wrong());
    }
    let mut bytes = vec![0; size];
    input.read_exact(&mut bytes).map_err(failed)?;
    Ok(Some((String::from_utf8_lossy(&bytes).into_owned(), speed)))
}

/// Звук всего текста: куски с паузами после каждого.
fn read_aloud(voice: &impl Voice, text: &str, speed: f32) -> Result<Vec<f32>, String> {
    let silence = |seconds: f64| (f64::from(voice.rate()) * seconds) as usize;
    let mut samples = vec![0.0; silence(LEAD_S)];
    for chunk in chunks::chunks(&text::for_piper(text), CHUNK_CHARS) {
        samples.extend(voice.synthesize(&chunk, speed)?);
        samples.resize(samples.len() + silence(PAUSE_S), 0.0);
    }
    Ok(samples)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Звук - по отсчёту на букву со значением скорости; на слове "сбой" - ошибка.
    struct Letters;

    impl Voice for Letters {
        fn rate(&self) -> u32 {
            100
        }

        fn synthesize(&self, text: &str, speed: f32) -> Result<Vec<f32>, String> {
            match text.contains("сбой") {
                true => Err("не вышло\nсовсем".into()),
                false => Ok(vec![speed; text.chars().count()]),
            }
        }
    }

    fn answers(input: &str) -> Result<Vec<u8>, String> {
        let mut output = Vec::new();
        serve(&Letters, &mut input.as_bytes(), &mut output).map(|()| output)
    }

    fn request(text: &str, speed: f32) -> String {
        format!("say {speed} {}\n{text}", text.len())
    }

    #[test]
    fn text_in_words_with_silence_around() {
        let output = answers(&request("5 мин", 1.5)).unwrap();
        // "пять минут": 15 отсчётов тишины, 10 букв, 25 тишины
        let sound = [vec![0.0f32; 15], vec![1.5; 10], vec![0.0; 25]].concat();
        let mut expected = b"ready 100\naudio 50\n".to_vec();
        expected.extend(sound.iter().flat_map(|x| x.to_le_bytes()));
        assert_eq!(output, expected);
    }

    #[test]
    fn failed_phrase_does_not_stop_voice() {
        let output = answers(&(request("сбой", 1.0) + &request("", 1.0))).unwrap();
        let head = "ready 100\nerror не вышло совсем\naudio 15\n".as_bytes();
        assert!(output.starts_with(head));
    }

    #[test]
    fn broken_requests() {
        for input in [
            "play 1 2\nда",
            "say 0 2\nab",
            "say NaN 2\nab",
            "say 1 9\nab",
        ] {
            assert!(answers(input).is_err(), "{input}");
        }
    }

    #[test]
    fn options_name_what_is_missing() {
        let args = |list: &[&str]| -> Vec<String> { list.iter().map(|x| x.to_string()).collect() };
        let error = |list: &[&str]| parse(&args(list)).err().unwrap();
        assert_eq!(error(&[]), "synth: нужно --library");
        assert_eq!(
            error(&["--library", "нет-такого.so"]),
            "--library: нет файла нет-такого.so"
        );
        assert_eq!(
            error(&["--noise", "много"]),
            "--noise: нужно число, а не \"много\""
        );
    }
}
