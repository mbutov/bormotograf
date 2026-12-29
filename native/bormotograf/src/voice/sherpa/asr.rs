//! Распознавание фразы моделью GigaAM (transducer).

use std::ffi::{CStr, c_char, c_float};

use libloading::Library;

use super::{RATE, c_string, function, length, open};

const FEATURES: i32 = 80;

/// Файлы модели.
pub struct Options {
    pub library: String,
    pub encoder: String,
    pub decoder: String,
    pub joiner: String,
    pub tokens: String,
    pub threads: i32,
}

/// SherpaOnnxOfflineRecognizerConfig вместе с вложенными структурами.
#[repr(C)]
struct Config {
    sample_rate: i32,
    feature_dim: i32,
    encoder: *const c_char,
    decoder: *const c_char,
    joiner: *const c_char,
    /// Другие модели (paraformer, nemo_ctc, whisper, tdnn): нули.
    models_before: [usize; 1 + 1 + 6 + 1],
    tokens: *const c_char,
    num_threads: i32,
    debug: i32,
    provider: *const c_char,
    model_type: *const c_char,
    modeling_unit: *const c_char,
    bpe_vocab: *const c_char,
    telespeech_ctc: *const c_char,
    /// Другие модели, от sense_voice до cohere_transcribe: нули.
    models_after: [usize; 3 + 5 + 2 + 1 + 1 + 5 + 1 + 1 + 1 + 11 + 1 + 8 + 4],
    lm_model: *const c_char,
    lm_scale: c_float,
    decoding_method: *const c_char,
    max_active_paths: i32,
    hotwords_file: *const c_char,
    hotwords_score: c_float,
    rule_fsts: *const c_char,
    rule_fars: *const c_char,
    blank_penalty: c_float,
    /// SherpaOnnxHomophoneReplacerConfig: нули.
    homophones: [usize; 3],
}

/// SherpaOnnxOfflineRecognizerResult до ys_log_probs: дальше поля не нужны.
#[repr(C)]
struct ResultHead {
    text: *const c_char,
    timestamps: *const f32,
    count: i32,
    tokens: *const c_char,
    tokens_arr: *const *const c_char,
    json: *const c_char,
    lang: *const c_char,
    emotion: *const c_char,
    event: *const c_char,
    durations: *const f32,
    ys_log_probs: *const f32,
}

const _: () = {
    assert!(size_of::<Config>() == 608);
    assert!(std::mem::offset_of!(ResultHead, ys_log_probs) == 80);
};

/// SherpaOnnxOfflineRecognizer и SherpaOnnxOfflineStream: их устройство знает только библиотека.
#[repr(C)]
struct Recognizer {
    _private: [u8; 0],
}
#[repr(C)]
struct Stream {
    _private: [u8; 0],
}

type Create = unsafe extern "C" fn(*const Config) -> *const Recognizer;
type Destroy = unsafe extern "C" fn(*const Recognizer);
type CreateStream = unsafe extern "C" fn(*const Recognizer) -> *const Stream;
type DestroyStream = unsafe extern "C" fn(*const Stream);
type Accept = unsafe extern "C" fn(*const Stream, i32, *const f32, i32);
type Decode = unsafe extern "C" fn(*const Recognizer, *const Stream);
type GetResult = unsafe extern "C" fn(*const Stream) -> *const ResultHead;
type DestroyResult = unsafe extern "C" fn(*const ResultHead);

/// Распознанная фраза.
pub struct Heard {
    pub text: String,
    /// Средний логарифм вероятности слов: насколько модель уверена.
    pub log_prob: f64,
}

/// Загруженная модель.
pub struct GigaAm {
    recognizer: *const Recognizer,
    create_stream: CreateStream,
    destroy_stream: DestroyStream,
    accept: Accept,
    decode: Decode,
    get_result: GetResult,
    destroy_result: DestroyResult,
    destroy: Destroy,
    /// Последним: функции выше живут, пока библиотека загружена.
    _library: Library,
}

impl GigaAm {
    pub fn load(options: &Options) -> Result<Self, String> {
        let library = open(&options.library)?;
        let create: Create = function(&library, "SherpaOnnxCreateOfflineRecognizer")?;
        let create_stream = function(&library, "SherpaOnnxCreateOfflineStream")?;
        let destroy_stream = function(&library, "SherpaOnnxDestroyOfflineStream")?;
        let accept = function(&library, "SherpaOnnxAcceptWaveformOffline")?;
        let decode = function(&library, "SherpaOnnxDecodeOfflineStream")?;
        let get_result = function(&library, "SherpaOnnxGetOfflineStreamResult")?;
        let destroy_result = function(&library, "SherpaOnnxDestroyOfflineRecognizerResult")?;
        let destroy = function(&library, "SherpaOnnxDestroyOfflineRecognizer")?;
        Ok(Self {
            recognizer: create_recognizer(create, options)?,
            create_stream,
            destroy_stream,
            accept,
            decode,
            get_result,
            destroy_result,
            destroy,
            _library: library,
        })
    }

    pub fn recognize(&self, samples: &[f32]) -> Result<Heard, String> {
        let count = length(samples)?;
        // SAFETY: recognizer жив до drop.
        let stream = unsafe { (self.create_stream)(self.recognizer) };
        if stream.is_null() {
            return Err("sherpa-onnx не начал распознавание".into());
        }
        // SAFETY: stream и recognizer живы, samples - count отсчётов, библиотека их копирует.
        let result = unsafe {
            (self.accept)(stream, RATE, samples.as_ptr(), count);
            (self.decode)(self.recognizer, stream);
            (self.get_result)(stream)
        };
        // SAFETY: result - ноль или ответ библиотеки, он жив до destroy_result.
        let heard = unsafe { result.as_ref() }
            .map(heard)
            .ok_or_else(|| "sherpa-onnx не распознал фразу".into());
        // SAFETY: result и stream получены выше и больше не используются; ноль библиотека допускает.
        unsafe {
            (self.destroy_result)(result);
            (self.destroy_stream)(stream);
        }
        heard
    }
}

impl Drop for GigaAm {
    fn drop(&mut self) {
        // SAFETY: recognizer создан в load, освобождается один раз, библиотека ещё загружена.
        unsafe { (self.destroy)(self.recognizer) };
    }
}

fn heard(found: &ResultHead) -> Heard {
    let text = match found.text.is_null() {
        true => String::new(),
        // SAFETY: не нулевой text - строка с нулём в конце.
        false => unsafe { CStr::from_ptr(found.text) }
            .to_string_lossy()
            .trim()
            .to_string(),
    };
    let probabilities = match usize::try_from(found.count) {
        Ok(count) if !found.ys_log_probs.is_null() => {
            // SAFETY: не нулевой ys_log_probs - массив из count чисел, по одному на токен.
            unsafe { std::slice::from_raw_parts(found.ys_log_probs, count) }
        }
        _ => &[],
    };
    Heard {
        text,
        log_prob: mean(probabilities),
    }
}

/// Среднее; без чисел - 0: модель без вероятностей считается уверенной.
fn mean(values: &[f32]) -> f64 {
    let sum: f64 = values.iter().copied().map(f64::from).sum();
    sum / values.len().max(1) as f64
}

fn create_recognizer(create: Create, options: &Options) -> Result<*const Recognizer, String> {
    let (encoder, decoder) = (c_string(&options.encoder)?, c_string(&options.decoder)?);
    let (joiner, tokens) = (c_string(&options.joiner)?, c_string(&options.tokens)?);
    let (provider, model_type) = (c_string("cpu")?, c_string("nemo_transducer")?);
    let method = c_string("greedy_search")?;
    let none = std::ptr::null();
    let config = Config {
        sample_rate: RATE,
        feature_dim: FEATURES,
        encoder: encoder.as_ptr(),
        decoder: decoder.as_ptr(),
        joiner: joiner.as_ptr(),
        models_before: [0; 9],
        tokens: tokens.as_ptr(),
        num_threads: options.threads,
        debug: 0,
        provider: provider.as_ptr(),
        model_type: model_type.as_ptr(),
        modeling_unit: none,
        bpe_vocab: none,
        telespeech_ctc: none,
        models_after: [0; 44],
        lm_model: none,
        lm_scale: 0.0,
        decoding_method: method.as_ptr(),
        max_active_paths: 4,
        hotwords_file: none,
        hotwords_score: 0.0,
        rule_fsts: none,
        rule_fars: none,
        blank_penalty: 0.0,
        homophones: [0; 3],
    };
    // SAFETY: config - структура версии VERSION, строки живут до конца вызова, библиотека их копирует.
    let recognizer = unsafe { create(&config) };
    match recognizer.is_null() {
        true => Err(format!(
            "модель распознавания не загрузилась: {}",
            options.encoder
        )),
        false => Ok(recognizer),
    }
}
