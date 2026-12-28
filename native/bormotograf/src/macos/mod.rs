//! macOS: Core Audio, ScreenCaptureKit.

mod host;
mod ioproc;
mod mic;
mod property;
mod screen;
mod tap;

pub use host::run as host;
pub use mic::run as mic;

/// Микрофон помощник пишет в любой macOS (Core Audio).
pub const MIC_SUPPORTED: bool = true;
/// Системный подавитель эха (VoiceProcessingIO) с раздельными устройствами не работает (#104).
pub const AEC_SUPPORTED: bool = false;
pub use screen::{run as screen, supported as screen_supported};
pub use tap::{run as tap, supported as tap_supported};
pub const PLAY_SUPPORTED: bool = false;
pub const LISTEN_SUPPORTED: bool = false;

pub fn devices() -> Result<crate::devices::Devices, String> {
    Err("перечень устройств - пока только в Linux".into())
}

pub fn sink(_rate: u32, _device: Option<&str>) -> Result<Box<dyn crate::play::Sink>, String> {
    Err("play - пока только в Linux".into())
}

pub fn listen_source(_rate: u32, _output: bool) -> Result<Box<dyn crate::listen::Source>, String> {
    Err("listen - только в Linux".into())
}
