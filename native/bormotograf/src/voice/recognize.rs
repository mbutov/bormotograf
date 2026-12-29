//! `recognize`: слова фраз (#234).
//!
//! `bormotograf recognize --library ФАЙЛ --encoder ФАЙЛ --decoder ФАЙЛ --joiner ФАЙЛ
//! --tokens ФАЙЛ --vad ФАЙЛ [--threads N]` - загрузить модель один раз и распознавать,
//! пока открыт stdin.
//!
//! stdout: `ready 16000\n`, когда модель загружена. Дальше на каждый запрос из stdin
//! `phrase N\n` и N отсчётов float32 (little-endian, 16 кГц, моно) - один ответ:
//!
//! * `text N\n` и N байт текста UTF-8; пусто - в фразе нет слов или это выдумка модели на
//!   шуме (noise.rs);
//! * `error ПРИЧИНА\n` - фраза не распознана, можно присылать следующую.

use std::io::{BufRead, Write};

use super::exchange;
use super::noise::is_noise;
use super::options::Options;
use super::sherpa::RATE;
use super::sherpa::asr::{self, GigaAm, Heard};
use super::sherpa::vad::{Silero, WINDOW};

/// Кто слушает фразу.
trait Ear {
    fn hear(&self, samples: &[f32]) -> Result<Heard, String>;
    /// Сколько окон детектора заняты речью.
    fn speech_windows(&self, samples: &[f32]) -> Result<usize, String>;
}

struct Models {
    asr: GigaAm,
    vad: Silero,
}

impl Ear for Models {
    fn hear(&self, samples: &[f32]) -> Result<Heard, String> {
        self.asr.recognize(samples)
    }

    fn speech_windows(&self, samples: &[f32]) -> Result<usize, String> {
        self.vad.reset();
        let mut count = 0;
        // последнее целое окно, если за ним ничего нет, не слушается: пороги noise.rs измерены так
        let counted = &samples[..samples.len().saturating_sub(1)];
        for window in counted.as_chunks::<WINDOW>().0 {
            self.vad.accept(window)?;
            count += usize::from(self.vad.detected());
        }
        self.vad.reset();
        Ok(count)
    }
}

/// Команда `recognize`.
pub fn run(args: &[String]) -> Result<(), String> {
    let mut options = Options::new("recognize", args);
    let library = options.path("--library")?;
    let vad = options.path("--vad")?;
    let model = asr::Options {
        library: library.clone(),
        encoder: options.path("--encoder")?,
        decoder: options.path("--decoder")?,
        joiner: options.path("--joiner")?,
        tokens: options.path("--tokens")?,
        threads: options.number("--threads", 1)?,
    };
    options.nothing_else()?;
    let models = Models {
        asr: GigaAm::load(&model)?,
        vad: Silero::load(&library, &vad)?,
    };
    serve(
        &models,
        &mut std::io::stdin().lock(),
        &mut std::io::stdout().lock(),
    )
}

/// Отвечать на запросы, пока не закроется stdin.
fn serve(ear: &impl Ear, input: &mut impl BufRead, output: &mut impl Write) -> Result<(), String> {
    exchange::write_ready(output, RATE)?;
    while let Some(samples) = exchange::read_phrase(input, "phrase")? {
        match words(ear, &samples) {
            Ok(text) => exchange::write_text(output, &text)?,
            Err(reason) => exchange::write_error(output, &reason)?,
        }
    }
    Ok(())
}

/// Слова фразы; пусто - их нет.
fn words(ear: &impl Ear, samples: &[f32]) -> Result<String, String> {
    let heard = ear.hear(samples)?;
    if heard.text.is_empty() || is_noise(&heard.text, ear.speech_windows(samples)?, heard.log_prob)
    {
        return Ok(String::new());
    }
    Ok(heard.text)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Слышит "Да." с уверенностью из первого отсчёта, окон речи - 20; на пустой фразе - ошибка.
    struct Yes;

    impl Ear for Yes {
        fn hear(&self, samples: &[f32]) -> Result<Heard, String> {
            let first = samples.first().ok_or("нет\nзвука")?;
            Ok(Heard {
                text: "Да.".into(),
                log_prob: f64::from(*first),
            })
        }

        fn speech_windows(&self, samples: &[f32]) -> Result<usize, String> {
            Ok(samples.len())
        }
    }

    #[test]
    fn words_noise_and_failure() {
        let clear = exchange::request("phrase", &[-0.2; 20]);
        let noise = exchange::request("phrase", &[-1.5; 2]);
        let failure = exchange::request("phrase", &[]);
        let input = [clear.clone(), noise, failure, clear].concat();
        let mut output = Vec::new();
        serve(&Yes, &mut input.as_slice(), &mut output).unwrap();
        assert_eq!(
            String::from_utf8(output).unwrap(),
            "ready 16000\ntext 5\nДа.text 0\nerror нет звука\ntext 5\nДа."
        );
    }
}
