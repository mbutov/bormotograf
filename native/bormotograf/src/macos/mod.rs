//! macOS: Core Audio (устройства, микрофон, звук выхода, воспроизведение), ScreenCaptureKit, VideoToolbox.

pub mod app;
pub mod blocks;
mod encode;
mod host;
mod input;
mod ioproc;
mod mic;
mod output;
mod property;
pub mod screen;
mod tap;

pub use host::run as host;
pub use mic::run as mic;

/// Микрофон помощник пишет в любой macOS (Core Audio).
pub const MIC_SUPPORTED: bool = true;
/// Системный подавитель эха (VoiceProcessingIO) с раздельными устройствами не работает (#104).
pub const AEC_SUPPORTED: bool = false;
pub use screen::{run as screen, supported as screen_supported};
pub use tap::{run as tap, supported as tap_supported};
/// Воспроизведение - IOProc на выходе (output.rs).
pub const PLAY_SUPPORTED: bool = true;
/// Как другая машина для `--ssh` macOS не обещана.
pub const LISTEN_SUPPORTED: bool = false;

pub use output::devices;

/// Выход для `play`: device или выход по умолчанию.
pub fn sink(rate: u32, device: Option<&str>) -> Result<Box<dyn crate::play::Sink>, String> {
    Ok(Box::new(output::Playback::open(rate, device)?))
}

/// Выключатель и громкость входа id.
pub fn input_controls(id: &str) -> Result<Box<dyn crate::microphone::Controls>, String> {
    Ok(Box::new(input::InputControls::open(id)?))
}

pub fn listen_source(_rate: u32, _output: bool) -> Result<Box<dyn crate::listen::Source>, String> {
    Err("listen - только в Linux".into())
}
