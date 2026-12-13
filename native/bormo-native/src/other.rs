//! Linux и Windows: своих возможностей у помощника пока нет, звук выхода bormo
//! пишет через soundcard (monitor-источник PulseAudio, WASAPI loopback). В Windows
//! у exe есть иконка и сведения о версии (build.rs).

use crate::{MicOptions, ScreenOptions, TapOptions};

/// Разрешения "ответственному" приложению выдаёт только macOS: здесь `host` не нужен.
pub fn host(_command: &[String]) -> Result<i32, String> {
    Err("host - только в macOS".into())
}

pub fn tap_supported() -> bool {
    false
}

pub fn tap(_options: &TapOptions) -> Result<(), String> {
    Err(
        "захват звука выхода помощником есть только в macOS 14.2+, здесь его пишет bormo сам"
            .into(),
    )
}

pub fn screen_supported() -> bool {
    false
}

pub fn screen(_options: &ScreenOptions) -> Result<(), String> {
    Err("запись экрана помощником есть только в macOS 12.3+, здесь экран пишет ffmpeg".into())
}

/// Микрофон в Linux пишет bormo сам (soundcard).
#[cfg_attr(windows, allow(dead_code))]
pub const MIC_SUPPORTED: bool = false;
#[cfg_attr(windows, allow(dead_code))]
pub const AEC_SUPPORTED: bool = false;

#[cfg_attr(windows, allow(dead_code))]
pub fn mic(_options: &MicOptions) -> Result<(), String> {
    Err("захват микрофона помощником есть только в macOS, здесь его пишет bormo сам".into())
}
