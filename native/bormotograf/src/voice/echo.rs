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
//! Подавитель - как в разговоре с агентом (Canceller::over_agent).
//!
//! `recording N\n` вместо `phrase` - запись целиком, любой длины, своим подавителем: так же
//! очищает микрофон расшифровка файла (recording/mod.rs), а команда нужна, чтобы проверить его в
//! разных комнатах (tests/test_echo_room.py).
//!
//! Подавитель - крейт sonora, перенос обработки звука WebRTC на Rust: без библиотек C++.

use std::io::{BufRead, Write};

use sonora::config::{EchoCanceller, EchoCanceller3Config, HighPassFilter};
use sonora::{AudioProcessing, Config, StreamConfig};

use super::exchange;
use super::options::Options;
use crate::ear::level::sound_db;

const RATE: u32 = 16000;
/// Подавитель сначала проходит столько записи вхолостую: узнаёт путь эха (#122).
const WARM_FRAMES: usize = 1000;
/// Собеседник тише, дБ, - вычитать нечего.
const QUIET_DB: f64 = -50.0;
/// Полос у подавителя 65, последняя - 8 кГц.
const LAST_BAND: i32 = 64;
/// Подавитель работает кадрами по 10 мс.
pub const FRAME: usize = 160;

/// Команда `echo`.
pub fn run(args: &[String]) -> Result<(), String> {
    Options::new("echo", args).nothing_else()?;
    serve(
        &mut Canceller::over_agent(),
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
    while let Some((name, count)) = exchange::read_header(input)? {
        let sound = exchange::read_samples(input, count)?;
        let (mic, speaker) = sound.split_at(sound.len() / 2);
        let clean = match name.as_str() {
            "phrase" => canceller.clean(mic, speaker),
            "recording" => clean_recording(mic.to_vec(), speaker, &mut |_| Ok(())),
            _ => return Err(exchange::wrong(&name)),
        };
        match clean {
            Ok(clean) => exchange::write_samples(output, "clean", &clean)?,
            Err(reason) => exchange::write_error(output, &reason)?,
        }
    }
    Ok(())
}

/// Дорожка микрофона записи звонка без звука собеседников из динамиков; heard - сколько
/// отсчётов уже разобрано.
///
/// Дорожки идут по одним часам. Без этого речь пользователя, звучавшая поверх эха, пропадала
/// вместе с ним: фраза целиком повторяет громкость выхода и отсеивается как эхо.
///
/// Подавитель - всегда, когда собеседник звучит: есть ли эхо, по громкости не понять - в гулкой
/// комнате и когда пользователь часто говорит поверх собеседника, огибающие эха и наушников почти
/// одинаковы (#122). Сначала он проходит начало записи вхолостую: пока он не узнал путь эха, он
/// глушит и пользователя - в наушниках первые фразы целиком.
pub fn clean_recording(
    mut mic: Vec<f32>,
    speaker: &[f32],
    heard: &mut dyn FnMut(usize) -> Result<(), String>,
) -> Result<Vec<f32>, String> {
    if sound_db(speaker) <= QUIET_DB {
        return Ok(mic);
    }
    let length = mic.len();
    mic.resize(length.next_multiple_of(FRAME), 0.0);
    let mut canceller = Canceller::new();
    let speaker = |k: usize| padded(speaker.get(k * FRAME..).unwrap_or_default());
    for (k, frame) in mic
        .as_chunks::<FRAME>()
        .0
        .iter()
        .take(WARM_FRAMES)
        .enumerate()
    {
        canceller.clean_frame(frame, &speaker(k))?;
    }
    for (k, frame) in mic.as_chunks_mut::<FRAME>().0.iter_mut().enumerate() {
        *frame = canceller.clean_frame(frame, &speaker(k))?;
        heard((k + 1) * FRAME)?;
    }
    mic.truncate(length);
    Ok(mic)
}

/// Первый кадр звука; короче кадра - с тишиной в конце.
fn padded(sound: &[f32]) -> [f32; FRAME] {
    let mut frame = [0.0; FRAME];
    let count = sound.len().min(FRAME);
    frame[..count].copy_from_slice(&sound[..count]);
    frame
}

pub struct Canceller {
    processing: AudioProcessing,
}

impl Canceller {
    /// Для звука собеседников: звонка и записи.
    pub fn new() -> Self {
        Self::tuned(EchoCanceller3Config::default())
    }

    /// Для разговора с агентом: короткое слово поверх его голоса остаётся целым.
    ///
    /// Обычно верхние частоты глушатся вслед за полосой около 2 кГц, и "стоп" становится "оп":
    /// глухие согласные - выше. На записях с ноутбука "стоп" распознавалось 1 раз из 10, с этими
    /// настройками - 9, а эхо осталось таким же тихим.
    pub fn over_agent() -> Self {
        let mut config = EchoCanceller3Config::default();
        let suppressor = &mut config.suppressor;
        suppressor.high_frequency_suppression.limiting_gain_band = LAST_BAND;
        suppressor.normal_tuning.mask_hf.enr_transparent = 0.5;
        suppressor.normal_tuning.mask_hf.enr_suppress = 1.0;
        suppressor.nearend_tuning.mask_hf.enr_transparent = 1.0;
        suppressor.nearend_tuning.mask_hf.enr_suppress = 2.0;
        Self::tuned(config)
    }

    fn tuned(suppression: EchoCanceller3Config) -> Self {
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
                .echo_canceller3_config(suppression)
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
        let (mic, speaker) = (mic.as_chunks().0, speaker.as_chunks().0);
        for (mic, speaker) in mic.iter().zip(speaker) {
            clean.extend_from_slice(&self.clean_frame(mic, speaker)?);
        }
        Ok(clean)
    }

    fn clean_frame(
        &mut self,
        mic: &[f32; FRAME],
        speaker: &[f32; FRAME],
    ) -> Result<[f32; FRAME], String> {
        let mut out = [0.0; FRAME];
        self.processing
            .process_render_f32(&[&in_range(speaker)], &mut [&mut out])
            .map_err(|e| format!("звук динамиков: {e}"))?;
        self.processing
            .process_capture_f32(&[&in_range(mic)], &mut [&mut out])
            .map_err(|e| format!("микрофон: {e}"))?;
        Ok(out)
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
    fn recording_of_any_length() {
        let speaker = noise(RATE as usize * SECONDS);
        let mut mic = vec![0.0; DELAY];
        mic.extend(speaker.iter().map(|x| x * 0.2));
        mic.truncate(speaker.len() - 77);
        let mut last = 0;
        let clean = clean_recording(
            mic.clone(),
            &speaker[..speaker.len() - 1000],
            &mut |heard| {
                last = heard;
                Ok(())
            },
        )
        .unwrap();
        assert_eq!(clean.len(), mic.len());
        assert_eq!(last, mic.len().next_multiple_of(FRAME));
        // подавитель уже знает путь эха: его нет с первой секунды
        let first = DELAY..RATE as usize;
        assert!(power(&clean[first.clone()]) < power(&mic[first]) / 100.0);
        let quiet = vec![0.0; mic.len()];
        for silent in [&quiet[..], &[]] {
            let same = clean_recording(mic.clone(), silent, &mut |_| Ok(())).unwrap();
            assert_eq!(same, mic);
        }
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
