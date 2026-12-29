//! Linux и Windows: звук выхода пишет `mic` (монитор PulseAudio, loopback
//! WASAPI), экран - ffmpeg; разрешения выдаёт только macOS. В Windows у exe
//! есть иконка и сведения о версии (build.rs).

use crate::stream::Outlet;
use crate::{ScreenOptions, TapOptions};

/// Разрешения "ответственному" приложению выдаёт только macOS: здесь `host` не нужен.
pub fn host(_command: &[String]) -> Result<i32, String> {
    Err("host - только в macOS".into())
}

pub fn tap_supported() -> bool {
    false
}

pub fn tap(_options: &TapOptions, _out: &mut dyn Outlet) -> Result<(), String> {
    Err("process tap есть только в macOS 14.2+, здесь звук выхода пишет mic".into())
}

pub fn screen_supported() -> bool {
    false
}

pub fn screen(_options: &ScreenOptions) -> Result<(), String> {
    Err("запись экрана помощником есть только в macOS 12.3+, здесь экран пишет ffmpeg".into())
}
