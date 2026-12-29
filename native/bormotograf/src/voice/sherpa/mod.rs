//! Библиотека sherpa-onnx (C API), загруженная при запуске: синтез, распознавание,
//! детектор речи и отпечатки голоса.
//!
//! Структуры - из c-api.h версии VERSION: в другой версии они могут быть другими,
//! поэтому с ней помощник работать отказывается.

pub mod asr;
pub mod speaker;
pub mod tts;
pub mod vad;

use std::ffi::{CStr, CString, c_char};

use libloading::Library;

/// Версия sherpa-onnx, под которую описаны структуры; та же закреплена в pyproject.toml.
const VERSION: &str = "1.13.8";
/// Частота звука для распознавания, детектора речи и отпечатков.
pub const RATE: i32 = 16_000;

type GetVersion = unsafe extern "C" fn() -> *const c_char;

/// Загрузить библиотеку нужной версии; onnxruntime она берёт из своего каталога.
pub fn open(path: &str) -> Result<Library, String> {
    let library = load(path)?;
    check_version(&library)?;
    Ok(library)
}

fn load(path: &str) -> Result<Library, String> {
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

/// Длина звука, как её принимает библиотека.
fn length(samples: &[f32]) -> Result<i32, String> {
    i32::try_from(samples.len()).map_err(|_| format!("слишком длинный звук: {}", samples.len()))
}

fn c_string(text: &str) -> Result<CString, String> {
    CString::new(text).map_err(|_| format!("нулевой символ в {text:?}"))
}
