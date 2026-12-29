//! Отпечаток голоса моделью CAM++.

use std::ffi::c_char;

use libloading::Library;

use super::{RATE, c_string, function, length, open};

/// SherpaOnnxSpeakerEmbeddingExtractorConfig.
#[repr(C)]
struct Config {
    model: *const c_char,
    num_threads: i32,
    debug: i32,
    provider: *const c_char,
}

const _: () = assert!(size_of::<Config>() == 24);

/// SherpaOnnxSpeakerEmbeddingExtractor и SherpaOnnxOnlineStream: их устройство знает только библиотека.
#[repr(C)]
struct Extractor {
    _private: [u8; 0],
}
#[repr(C)]
struct Stream {
    _private: [u8; 0],
}

type Create = unsafe extern "C" fn(*const Config) -> *const Extractor;
type Destroy = unsafe extern "C" fn(*const Extractor);
type Dimension = unsafe extern "C" fn(*const Extractor) -> i32;
type CreateStream = unsafe extern "C" fn(*const Extractor) -> *const Stream;
type DestroyStream = unsafe extern "C" fn(*const Stream);
type Accept = unsafe extern "C" fn(*const Stream, i32, *const f32, i32);
type Finish = unsafe extern "C" fn(*const Stream);
type IsReady = unsafe extern "C" fn(*const Extractor, *const Stream) -> i32;
type Compute = unsafe extern "C" fn(*const Extractor, *const Stream) -> *const f32;
type DestroyEmbedding = unsafe extern "C" fn(*const f32);

/// Загруженная модель.
pub struct CamPlus {
    extractor: *const Extractor,
    dimension: usize,
    create_stream: CreateStream,
    destroy_stream: DestroyStream,
    accept: Accept,
    finish: Finish,
    is_ready: IsReady,
    compute: Compute,
    destroy_embedding: DestroyEmbedding,
    destroy: Destroy,
    /// Последним: функции выше живут, пока библиотека загружена.
    _library: Library,
}

impl CamPlus {
    pub fn load(library: &str, model: &str, threads: i32) -> Result<Self, String> {
        let library = open(library)?;
        let create: Create = function(&library, "SherpaOnnxCreateSpeakerEmbeddingExtractor")?;
        let dimension: Dimension = function(&library, "SherpaOnnxSpeakerEmbeddingExtractorDim")?;
        let create_stream = function(&library, "SherpaOnnxSpeakerEmbeddingExtractorCreateStream")?;
        let destroy_stream = function(&library, "SherpaOnnxDestroyOnlineStream")?;
        let accept = function(&library, "SherpaOnnxOnlineStreamAcceptWaveform")?;
        let finish = function(&library, "SherpaOnnxOnlineStreamInputFinished")?;
        let is_ready = function(&library, "SherpaOnnxSpeakerEmbeddingExtractorIsReady")?;
        let compute = function(
            &library,
            "SherpaOnnxSpeakerEmbeddingExtractorComputeEmbedding",
        )?;
        let destroy_embedding = function(
            &library,
            "SherpaOnnxSpeakerEmbeddingExtractorDestroyEmbedding",
        )?;
        let destroy = function(&library, "SherpaOnnxDestroySpeakerEmbeddingExtractor")?;
        let extractor = create_extractor(create, model, threads)?;
        // SAFETY: extractor только что создан этой же библиотекой и не нулевой.
        let found = unsafe { dimension(extractor) };
        Ok(Self {
            extractor,
            dimension: usize::try_from(found).map_err(|_| format!("размер отпечатка {found}"))?,
            create_stream,
            destroy_stream,
            accept,
            finish,
            is_ready,
            compute,
            destroy_embedding,
            destroy,
            _library: library,
        })
    }

    /// Чисел в отпечатке.
    pub fn dimension(&self) -> usize {
        self.dimension
    }

    /// Отпечаток; None - звук слишком короткий.
    pub fn embed(&self, samples: &[f32]) -> Result<Option<Vec<f32>>, String> {
        let count = length(samples)?;
        // SAFETY: extractor жив до drop.
        let stream = unsafe { (self.create_stream)(self.extractor) };
        if stream.is_null() {
            return Err("sherpa-onnx не начал отпечаток голоса".into());
        }
        // SAFETY: stream и extractor живы, samples - count отсчётов, библиотека их копирует.
        let ready = unsafe {
            (self.accept)(stream, RATE, samples.as_ptr(), count);
            (self.finish)(stream);
            (self.is_ready)(self.extractor, stream) != 0
        };
        let found = match ready {
            true => self.computed(stream).map(Some),
            false => Ok(None),
        };
        // SAFETY: stream создан выше и больше не используется.
        unsafe { (self.destroy_stream)(stream) };
        found
    }

    fn computed(&self, stream: *const Stream) -> Result<Vec<f32>, String> {
        // SAFETY: extractor и stream живы, звука достаточно (is_ready).
        let values = unsafe { (self.compute)(self.extractor, stream) };
        if values.is_null() {
            return Err("sherpa-onnx не посчитал отпечаток голоса".into());
        }
        // SAFETY: values - массив из dimension чисел, копируется до destroy_embedding.
        let found = unsafe { std::slice::from_raw_parts(values, self.dimension) }.to_vec();
        // SAFETY: values получен от compute и больше не используется.
        unsafe { (self.destroy_embedding)(values) };
        Ok(found)
    }
}

impl Drop for CamPlus {
    fn drop(&mut self) {
        // SAFETY: extractor создан в load, освобождается один раз, библиотека ещё загружена.
        unsafe { (self.destroy)(self.extractor) };
    }
}

fn create_extractor(create: Create, model: &str, threads: i32) -> Result<*const Extractor, String> {
    let (path, provider) = (c_string(model)?, c_string("cpu")?);
    let config = Config {
        model: path.as_ptr(),
        num_threads: threads,
        debug: 0,
        provider: provider.as_ptr(),
    };
    // SAFETY: config - структура версии VERSION, строки живут до конца вызова, библиотека их копирует.
    let extractor = unsafe { create(&config) };
    match extractor.is_null() {
        true => Err(format!("модель отпечатков не загрузилась: {model}")),
        false => Ok(extractor),
    }
}
