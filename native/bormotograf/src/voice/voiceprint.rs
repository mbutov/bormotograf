//! `voiceprint`: отпечатки голоса (#234).
//!
//! `bormotograf voiceprint --library ФАЙЛ --model ФАЙЛ [--threads N]` - загрузить модель один
//! раз и считать отпечатки, пока открыт stdin.
//!
//! stdout: `ready ЧИСЕЛ\n` - сколько чисел в отпечатке. Дальше на каждый запрос из stdin
//! `phrase N\n` и N отсчётов float32 (little-endian, 16 кГц, моно) - один ответ:
//!
//! * `print N\n` и N чисел float32: отпечаток длины 1, у слишком короткого звука - нули;
//! * `error ПРИЧИНА\n`.
//!
//! Отпечаток - биометрия: помощник отдаёт его только bormo и нигде не хранит.

use std::io::{BufRead, Write};

use super::exchange;
use super::options::Options;
use super::sherpa::speaker::CamPlus;

/// Модель отпечатков.
trait Extractor {
    fn dimension(&self) -> usize;
    /// None - звук слишком короткий.
    fn embed(&self, samples: &[f32]) -> Result<Option<Vec<f32>>, String>;
}

impl Extractor for CamPlus {
    fn dimension(&self) -> usize {
        CamPlus::dimension(self)
    }

    fn embed(&self, samples: &[f32]) -> Result<Option<Vec<f32>>, String> {
        CamPlus::embed(self, samples)
    }
}

/// Команда `voiceprint`.
pub fn run(args: &[String]) -> Result<(), String> {
    let mut options = Options::new("voiceprint", args);
    let library = options.path("--library")?;
    let model = options.path("--model")?;
    let threads = options.number("--threads", 1)?;
    options.nothing_else()?;
    serve(
        &CamPlus::load(&library, &model, threads)?,
        &mut std::io::stdin().lock(),
        &mut std::io::stdout().lock(),
    )
}

/// Отвечать на запросы, пока не закроется stdin.
fn serve(
    model: &impl Extractor,
    input: &mut impl BufRead,
    output: &mut impl Write,
) -> Result<(), String> {
    exchange::write_ready(output, model.dimension())?;
    while let Some(samples) = exchange::read_phrase(input, "phrase")? {
        match model.embed(&samples) {
            Ok(found) => {
                let print = found.unwrap_or_else(|| vec![0.0; model.dimension()]);
                exchange::write_samples(output, "print", &normalized(print))?;
            }
            Err(reason) => exchange::write_error(output, &reason)?,
        }
    }
    Ok(())
}

/// Той же стороны, длины 1; нули остаются нулями.
fn normalized(mut values: Vec<f32>) -> Vec<f32> {
    let norm = values.iter().map(|x| x * x).sum::<f32>().sqrt();
    if norm > 0.0 {
        values.iter_mut().for_each(|x| *x /= norm);
    }
    values
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Отпечаток - первые два отсчёта.
    struct Pair;

    impl Extractor for Pair {
        fn dimension(&self) -> usize {
            2
        }

        fn embed(&self, samples: &[f32]) -> Result<Option<Vec<f32>>, String> {
            match samples {
                [x, ..] if x.is_nan() => Err("не звук".into()),
                [_, _, ..] => Ok(Some(samples[..2].to_vec())),
                _ => Ok(None),
            }
        }
    }

    #[test]
    fn unit_print_zeros_for_short_and_error() {
        let phrase = |samples: &[f32]| exchange::request("phrase", samples);
        let input = [
            phrase(&[3.0, 4.0, 9.0]),
            phrase(&[1.0]),
            phrase(&[f32::NAN]),
        ]
        .concat();
        let mut output = Vec::new();
        serve(&Pair, &mut input.as_slice(), &mut output).unwrap();
        let expected = [
            b"ready 2\n".to_vec(),
            exchange::request("print", &[0.6, 0.8]),
            exchange::request("print", &[0.0, 0.0]),
            "error не звук\n".as_bytes().to_vec(),
        ]
        .concat();
        assert_eq!(output, expected);
    }
}
