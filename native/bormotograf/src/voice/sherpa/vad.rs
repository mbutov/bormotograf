//! Детектор речи Silero.

use std::ffi::{c_char, c_float};

use libloading::Library;

use super::{RATE, c_string, function, length, open};

/// Детектор слушает окнами по столько отсчётов (32 мс).
pub const WINDOW: usize = 512;
const THRESHOLD: f32 = 0.5;
const MIN_SILENCE_S: f32 = 0.1;
const MIN_SPEECH_S: f32 = 0.05;
/// Речь без пауз длиннее - режется.
const MAX_SPEECH_S: f32 = 20.0;
const BUFFER_S: f32 = 600.0;

/// SherpaOnnxSileroVadModelConfig и SherpaOnnxTenVadModelConfig: поля одни и те же.
#[repr(C)]
struct ModelConfig {
    model: *const c_char,
    threshold: c_float,
    min_silence: c_float,
    min_speech: c_float,
    window: i32,
    max_speech: c_float,
}

/// SherpaOnnxVadModelConfig.
#[repr(C)]
struct Config {
    silero: ModelConfig,
    sample_rate: i32,
    num_threads: i32,
    provider: *const c_char,
    debug: i32,
    ten: ModelConfig,
}

const _: () = assert!(size_of::<Config>() == 88);

/// SherpaOnnxSpeechSegment.
#[repr(C)]
struct SpeechSegment {
    start: i32,
    samples: *const f32,
    n: i32,
}

/// SherpaOnnxVoiceActivityDetector: его устройство знает только библиотека.
#[repr(C)]
struct Detector {
    _private: [u8; 0],
}

type Create = unsafe extern "C" fn(*const Config, c_float) -> *const Detector;
type Accept = unsafe extern "C" fn(*const Detector, *const f32, i32);
type Ask = unsafe extern "C" fn(*const Detector) -> i32;
type Act = unsafe extern "C" fn(*const Detector);
type Front = unsafe extern "C" fn(*const Detector) -> *const SpeechSegment;
type DestroySegment = unsafe extern "C" fn(*const SpeechSegment);

/// Кусок речи: место в записи, в отсчётах.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Segment {
    pub start: usize,
    pub length: usize,
}

/// Загруженный детектор: помнит, что слышал, до reset.
pub struct Silero {
    detector: *const Detector,
    accept: Accept,
    empty: Ask,
    detected: Ask,
    front: Front,
    destroy_segment: DestroySegment,
    pop: Act,
    reset: Act,
    flush: Act,
    destroy: Act,
    /// Последним: функции выше живут, пока библиотека загружена.
    _library: Library,
}

impl Silero {
    pub fn load(library: &str, model: &str) -> Result<Self, String> {
        let library = open(library)?;
        let create: Create = function(&library, "SherpaOnnxCreateVoiceActivityDetector")?;
        let accept = function(&library, "SherpaOnnxVoiceActivityDetectorAcceptWaveform")?;
        let empty = function(&library, "SherpaOnnxVoiceActivityDetectorEmpty")?;
        let detected = function(&library, "SherpaOnnxVoiceActivityDetectorDetected")?;
        let front = function(&library, "SherpaOnnxVoiceActivityDetectorFront")?;
        let destroy_segment = function(&library, "SherpaOnnxDestroySpeechSegment")?;
        let pop = function(&library, "SherpaOnnxVoiceActivityDetectorPop")?;
        let reset = function(&library, "SherpaOnnxVoiceActivityDetectorReset")?;
        let flush = function(&library, "SherpaOnnxVoiceActivityDetectorFlush")?;
        let destroy = function(&library, "SherpaOnnxDestroyVoiceActivityDetector")?;
        Ok(Self {
            detector: create_detector(create, model)?,
            accept,
            empty,
            detected,
            front,
            destroy_segment,
            pop,
            reset,
            flush,
            destroy,
            _library: library,
        })
    }

    /// Дать детектору следующее окно.
    pub fn accept(&self, window: &[f32]) -> Result<(), String> {
        let count = length(window)?;
        // SAFETY: detector жив до drop, window - count отсчётов, библиотека их копирует.
        unsafe { (self.accept)(self.detector, window.as_ptr(), count) };
        Ok(())
    }

    /// Слышна ли сейчас речь.
    pub fn detected(&self) -> bool {
        // SAFETY: detector жив до drop.
        unsafe { (self.detected)(self.detector) != 0 }
    }

    /// Следующий законченный кусок речи.
    pub fn next_segment(&self) -> Option<Segment> {
        // SAFETY: detector жив до drop; front - только у непустой очереди.
        let segment = unsafe {
            if (self.empty)(self.detector) != 0 {
                return None;
            }
            (self.front)(self.detector)
        };
        // SAFETY: segment - ноль или кусок, который жив до destroy_segment.
        let found = unsafe { segment.as_ref() }.map(|found| Segment {
            start: usize::try_from(found.start).unwrap_or(0),
            length: usize::try_from(found.n).unwrap_or(0),
        });
        // SAFETY: segment получен от front и больше не используется, очередь не пуста.
        unsafe {
            (self.destroy_segment)(segment);
            (self.pop)(self.detector);
        }
        found
    }

    /// Запись кончилась: последняя речь - тоже законченный кусок.
    pub fn flush(&self) {
        // SAFETY: detector жив до drop.
        unsafe { (self.flush)(self.detector) };
    }

    /// Забыть всё услышанное.
    pub fn reset(&self) {
        // SAFETY: detector жив до drop.
        unsafe { (self.reset)(self.detector) };
    }
}

impl Drop for Silero {
    fn drop(&mut self) {
        // SAFETY: detector создан в load, освобождается один раз, библиотека ещё загружена.
        unsafe { (self.destroy)(self.detector) };
    }
}

fn create_detector(create: Create, model: &str) -> Result<*const Detector, String> {
    let (path, provider) = (c_string(model)?, c_string("cpu")?);
    let config = Config {
        silero: ModelConfig {
            model: path.as_ptr(),
            threshold: THRESHOLD,
            min_silence: MIN_SILENCE_S,
            min_speech: MIN_SPEECH_S,
            window: WINDOW as i32,
            max_speech: MAX_SPEECH_S,
        },
        sample_rate: RATE,
        num_threads: 1,
        provider: provider.as_ptr(),
        debug: 0,
        ten: ModelConfig {
            model: std::ptr::null(),
            threshold: 0.0,
            min_silence: 0.0,
            min_speech: 0.0,
            window: 0,
            max_speech: 0.0,
        },
    };
    // SAFETY: config - структура версии VERSION, строки живут до конца вызова, библиотека их копирует.
    let detector = unsafe { create(&config, BUFFER_S) };
    match detector.is_null() {
        true => Err(format!("детектор речи не загрузился: {model}")),
        false => Ok(detector),
    }
}
