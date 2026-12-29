//! Голоса Piper через библиотеку sherpa-onnx (C API), загруженную при запуске.
//!
//! Структуры - из c-api.h версии VERSION: в другой версии они могут быть другими,
//! поэтому с ней помощник работать отказывается.

use std::ffi::{CStr, CString, c_char, c_float};

use libloading::Library;

use super::Voice;

/// Версия sherpa-onnx, под которую описаны структуры; та же закреплена в pyproject.toml.
const VERSION: &str = "1.13.8";
/// Пауза внутри куска между предложениями: доля от паузы модели, как по умолчанию в sherpa-onnx.
const SILENCE_SCALE: f32 = 0.2;

/// Файлы и настройки голоса.
#[derive(Default)]
pub struct Options {
    pub library: String,
    pub model: String,
    pub tokens: String,
    pub espeak: String,
    pub noise: f32,
    pub noise_w: f32,
    pub length: f32,
    pub threads: i32,
}

/// SherpaOnnxOfflineTtsVitsModelConfig.
#[repr(C)]
struct VitsConfig {
    model: *const c_char,
    lexicon: *const c_char,
    tokens: *const c_char,
    data_dir: *const c_char,
    noise_scale: c_float,
    noise_scale_w: c_float,
    length_scale: c_float,
    dict_dir: *const c_char,
}

/// SherpaOnnxOfflineTtsConfig вместе с вложенным SherpaOnnxOfflineTtsModelConfig.
#[repr(C)]
struct TtsConfig {
    vits: VitsConfig,
    num_threads: i32,
    debug: i32,
    provider: *const c_char,
    /// Настройки других моделей (matcha, kokoro, kitten, zipvoice, pocket, supertonic): нули.
    other_models: [usize; 7 + 8 + 5 + 8 + 8 + 7],
    rule_fsts: *const c_char,
    max_num_sentences: i32,
    rule_fars: *const c_char,
    silence_scale: c_float,
}

/// SherpaOnnxGeneratedAudio.
#[repr(C)]
struct GeneratedAudio {
    samples: *const f32,
    n: i32,
    sample_rate: i32,
}

/// SherpaOnnxOfflineTts: его устройство знает только библиотека.
#[repr(C)]
struct OfflineTts {
    _private: [u8; 0],
}

type GetVersion = unsafe extern "C" fn() -> *const c_char;
type Create = unsafe extern "C" fn(*const TtsConfig) -> *const OfflineTts;
type Destroy = unsafe extern "C" fn(*const OfflineTts);
type SampleRate = unsafe extern "C" fn(*const OfflineTts) -> i32;
type Generate =
    unsafe extern "C" fn(*const OfflineTts, *const c_char, i32, c_float) -> *const GeneratedAudio;
type DestroyAudio = unsafe extern "C" fn(*const GeneratedAudio);

/// Загруженный голос.
pub struct Piper {
    tts: *const OfflineTts,
    rate: u32,
    generate: Generate,
    destroy_audio: DestroyAudio,
    destroy: Destroy,
    /// Последним: функции выше живут, пока библиотека загружена.
    _library: Library,
}

impl Piper {
    pub fn load(options: &Options) -> Result<Self, String> {
        let library = open(&options.library)?;
        check_version(&library)?;
        let create: Create = function(&library, "SherpaOnnxCreateOfflineTts")?;
        let sample_rate: SampleRate = function(&library, "SherpaOnnxOfflineTtsSampleRate")?;
        let generate = function(&library, "SherpaOnnxOfflineTtsGenerate")?;
        let destroy_audio = function(&library, "SherpaOnnxDestroyOfflineTtsGeneratedAudio")?;
        let destroy = function(&library, "SherpaOnnxDestroyOfflineTts")?;
        let tts = create_voice(create, options)?;
        // SAFETY: tts только что создан этой же библиотекой и не нулевой.
        let rate = unsafe { sample_rate(tts) };
        Ok(Self {
            tts,
            rate: u32::try_from(rate).map_err(|_| format!("частота голоса {rate}"))?,
            generate,
            destroy_audio,
            destroy,
            _library: library,
        })
    }
}

impl Voice for Piper {
    fn rate(&self) -> u32 {
        self.rate
    }

    fn synthesize(&self, text: &str, speed: f32) -> Result<Vec<f32>, String> {
        let text = c_string(&text.replace('\0', " "))?;
        // SAFETY: tts жив до drop, строка - до конца вызова.
        let audio = unsafe { (self.generate)(self.tts, text.as_ptr(), 0, speed) };
        // SAFETY: библиотека вернула либо ноль, либо звук, который живёт до destroy_audio.
        let Some(found) = (unsafe { audio.as_ref() }) else {
            return Err("sherpa-onnx не синтезировал фразу".into());
        };
        let samples = match usize::try_from(found.n) {
            Ok(n) if n > 0 && !found.samples.is_null() => {
                // SAFETY: samples - массив из n отсчётов, копируется до destroy_audio.
                unsafe { std::slice::from_raw_parts(found.samples, n) }.to_vec()
            }
            _ => Vec::new(),
        };
        // SAFETY: audio получен от generate и больше не используется.
        unsafe { (self.destroy_audio)(audio) };
        Ok(samples)
    }
}

impl Drop for Piper {
    fn drop(&mut self) {
        // SAFETY: tts создан в load, освобождается один раз, библиотека ещё загружена.
        unsafe { (self.destroy)(self.tts) };
    }
}

/// Загрузить библиотеку; onnxruntime она берёт из своего каталога.
fn open(path: &str) -> Result<Library, String> {
    let failed = |e: libloading::Error| format!("библиотека sherpa-onnx не загрузилась: {e}");
    #[cfg(windows)]
    {
        use libloading::os::windows::{LOAD_WITH_ALTERED_SEARCH_PATH, Library as WindowsLibrary};

        // в System32 есть своя onnxruntime.dll, старая: искать сначала рядом с библиотекой
        // SAFETY: инициализация sherpa-onnx и onnxruntime не требует ничего от вызывающего.
        unsafe { WindowsLibrary::load_with_flags(path, LOAD_WITH_ALTERED_SEARCH_PATH) }
            .map(Library::from)
            .map_err(failed)
    }
    #[cfg(not(windows))]
    {
        // SAFETY: инициализация sherpa-onnx и onnxruntime не требует ничего от вызывающего.
        unsafe { Library::new(path) }.map_err(failed)
    }
}

fn function<T: Copy>(library: &Library, name: &str) -> Result<T, String> {
    // SAFETY: тип T каждой функции - из c-api.h версии VERSION, версию сверяет check_version.
    unsafe { library.get::<T>(name.as_bytes()) }
        .map(|found| *found)
        .map_err(|e| format!("в библиотеке sherpa-onnx нет {name}: {e}"))
}

fn check_version(library: &Library) -> Result<(), String> {
    let version: GetVersion = function(library, "SherpaOnnxGetVersionStr")?;
    // SAFETY: функция без параметров возвращает постоянную строку с нулём в конце.
    let found = unsafe { CStr::from_ptr(version()) }.to_string_lossy();
    match found == VERSION {
        true => Ok(()),
        false => Err(format!(
            "нужна библиотека sherpa-onnx {VERSION}, а не {found}: переустановите bormotograf"
        )),
    }
}

fn create_voice(create: Create, options: &Options) -> Result<*const OfflineTts, String> {
    let (model, tokens) = (c_string(&options.model)?, c_string(&options.tokens)?);
    let (espeak, provider) = (c_string(&options.espeak)?, c_string("cpu")?);
    let none = std::ptr::null();
    let config = TtsConfig {
        vits: VitsConfig {
            model: model.as_ptr(),
            lexicon: none,
            tokens: tokens.as_ptr(),
            data_dir: espeak.as_ptr(),
            noise_scale: options.noise,
            noise_scale_w: options.noise_w,
            length_scale: options.length,
            dict_dir: none,
        },
        num_threads: options.threads,
        debug: 0,
        provider: provider.as_ptr(),
        other_models: [0; 43],
        rule_fsts: none,
        max_num_sentences: 1,
        rule_fars: none,
        silence_scale: SILENCE_SCALE,
    };
    // SAFETY: config - структура версии VERSION, строки живут до конца вызова, библиотека их копирует.
    let tts = unsafe { create(&config) };
    match tts.is_null() {
        true => Err(format!("голос не загрузился: {}", options.model)),
        false => Ok(tts),
    }
}

fn c_string(text: &str) -> Result<CString, String> {
    CString::new(text).map_err(|_| format!("нулевой символ в {text:?}"))
}
