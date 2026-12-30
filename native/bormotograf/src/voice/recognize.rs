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
//!
//! `file N\n` - расшифровать файл целиком, в recording/mod.rs.

use std::io::{BufRead, Write};

use super::noise::is_noise;
use super::options::Options;
use super::sherpa::RATE;
use super::sherpa::asr::{self, GigaAm, Heard};
use super::sherpa::vad::{Silero, WINDOW};
use super::split::{self, Heard as Part};
use super::{exchange, recording};

/// Кто слушает фразы и записи.
pub trait Ear {
    fn hear(&self, samples: &[f32]) -> Result<Heard, String>;
    /// Сколько окон детектора заняты речью.
    fn speech_windows(&self, samples: &[f32]) -> Result<usize, String>;
    /// Куски речи в записи, по ходу записи.
    fn split(
        &self,
        sound: &[f32],
        found: &mut dyn FnMut(Part) -> Result<(), String>,
    ) -> Result<(), String>;
}

struct Models {
    asr: GigaAm,
    vad: Silero,
    /// Библиотека и модель детектора: у записи он свой, vad сбрасывается на каждой фразе.
    detector: (String, String),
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

    fn split(
        &self,
        sound: &[f32],
        found: &mut dyn FnMut(Part) -> Result<(), String>,
    ) -> Result<(), String> {
        let (library, model) = &self.detector;
        split::split(&Silero::load(library, model)?, sound, found)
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
        detector: (library, vad),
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
    while let Some((name, size)) = exchange::read_header(input)? {
        match name.as_str() {
            "phrase" => match words(ear, &exchange::read_samples(input, size)?) {
                Ok(text) => exchange::write_text(output, &text)?,
                Err(reason) => exchange::write_error(output, &reason)?,
            },
            "file" => recording::serve(ear, size, input, output)?,
            _ => return Err(exchange::wrong(&name)),
        }
    }
    Ok(())
}

/// Слова фразы; пусто - их нет.
pub fn words(ear: &impl Ear, samples: &[f32]) -> Result<String, String> {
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

        fn split(
            &self,
            _: &[f32],
            _: &mut dyn FnMut(Part) -> Result<(), String>,
        ) -> Result<(), String> {
            Ok(())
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
