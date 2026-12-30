//! `echo`: микрофон без звука динамиков - подавитель эха WebRTC AEC3 (#234).
//!
//! `bormotograf echo` - вычитать, пока открыт stdin. Подавитель подстраивается под путь эха и
//! помнит его между запросами: звук - подряд, для другого источника - другой процесс.
//!
//! stdout: `ready 160\n` - отсчётов в кадре. Дальше на каждый запрос из stdin `phrase N\n` и N
//! отсчётов float32 (little-endian, 16 кГц, моно) - сначала микрофон, за ним столько же звука
//! динамиков за то же время, по целому числу кадров, - один ответ:
//!
//! * `clean M\n` и M отсчётов: микрофон без эха, M - половина N;
//! * `error ПРИЧИНА\n`.
//!
//! Подавитель - крейт sonora, перенос обработки звука WebRTC на Rust: без библиотек C++.

use std::io::{BufRead, Write};

use sonora::config::{EchoCanceller, HighPassFilter};
use sonora::{AudioProcessing, Config, StreamConfig};

use super::exchange;
use super::options::Options;

const RATE: u32 = 16000;
/// Подавитель работает кадрами по 10 мс.
pub const FRAME: usize = 160;

/// Команда `echo`.
pub fn run(args: &[String]) -> Result<(), String> {
    Options::new("echo", args).nothing_else()?;
    serve(
        &mut Canceller::new(),
        &mut std::io::stdin().lock(),
        &mut std::io::stdout().lock(),
    )
}

/// Отвечать на запросы, пока не закроется stdin.
fn serve(
    canceller: &mut Canceller,
    input: &mut impl BufRead,
    output: &mut impl Write,
) -> Result<(), String> {
    exchange::write_ready(output, FRAME)?;
    while let Some(sound) = exchange::read_phrase(input, "phrase")? {
        let (mic, speaker) = sound.split_at(sound.len() / 2);
        match canceller.clean(mic, speaker) {
            Ok(clean) => exchange::write_samples(output, "clean", &clean)?,
            Err(reason) => exchange::write_error(output, &reason)?,
        }
    }
    Ok(())
}

pub struct Canceller {
    processing: AudioProcessing,
}

impl Canceller {
    pub fn new() -> Self {
        let mono = StreamConfig::new(RATE, 1);
        let config = Config {
            echo_canceller: Some(EchoCanceller::default()),
            high_pass_filter: Some(HighPassFilter::default()),
            ..Config::default()
        };
        Self {
            processing: AudioProcessing::builder()
                .config(config)
                .capture_config(mono)
                .render_config(mono)
                .build(),
        }
    }

    /// Микрофон без эха; speaker - звук динамиков за то же время.
    pub fn clean(&mut self, mic: &[f32], speaker: &[f32]) -> Result<Vec<f32>, String> {
        if mic.len() != speaker.len() || !mic.len().is_multiple_of(FRAME) {
            return Err(format!(
                "нужно поровну микрофона и динамиков, кадрами по {FRAME}: отсчётов {} и {}",
                mic.len(),
                speaker.len()
            ));
        }
        let mut clean = Vec::with_capacity(mic.len());
        let mut out = [0.0; FRAME];
        for (mic, speaker) in mic
            .as_chunks::<FRAME>()
            .0
            .iter()
            .zip(speaker.as_chunks::<FRAME>().0)
        {
            self.processing
                .process_render_f32(&[&in_range(speaker)], &mut [&mut out])
                .map_err(|e| format!("звук динамиков: {e}"))?;
            self.processing
                .process_capture_f32(&[&in_range(mic)], &mut [&mut out])
                .map_err(|e| format!("микрофон: {e}"))?;
            clean.extend_from_slice(&out);
        }
        Ok(clean)
    }
}

/// Перегруженный звук - в пределах -1..1, на которые рассчитан подавитель.
fn in_range(frame: &[f32; FRAME]) -> [f32; FRAME] {
    frame.map(|x| x.clamp(-1.0, 1.0))
}

#[cfg(test)]
mod tests {
    use super::*;

    const SECONDS: usize = 4;
    const DELAY: usize = 640;

    /// Псевдослучайный звук: такой же при каждом запуске.
    fn noise(count: usize) -> Vec<f32> {
        let mut state = 1_u32;
        (0..count)
            .map(|_| {
                state = state.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                ((state >> 16) as f32 / 65536.0 - 0.5) * 0.4
            })
            .collect()
    }

    fn power(sound: &[f32]) -> f32 {
        sound.iter().map(|x| x * x).sum::<f32>() / sound.len() as f32
    }

    #[test]
    fn echo_removed() {
        let speaker = noise(RATE as usize * SECONDS);
        let mut mic = vec![0.0; DELAY];
        mic.extend(speaker[..speaker.len() - DELAY].iter().map(|x| x * 0.2));
        let clean = Canceller::new().clean(&mic, &speaker).unwrap();
        assert_eq!(clean.len(), mic.len());
        let last = mic.len() - RATE as usize;
        assert!(power(&clean[last..]) < power(&mic[last..]) / 100.0);
    }

    #[test]
    fn requests_until_stdin_closes() {
        let quiet = exchange::request("phrase", &[0.0; 2 * FRAME]);
        let odd = exchange::request("phrase", &[0.0; FRAME]);
        let mut output = Vec::new();
        let input = [quiet, odd].concat();
        serve(&mut Canceller::new(), &mut input.as_slice(), &mut output).unwrap();
        let text = String::from_utf8_lossy(&output);
        assert!(text.starts_with("ready 160\nclean 160\n"));
        assert!(text.contains("error нужно поровну"));
    }
}
