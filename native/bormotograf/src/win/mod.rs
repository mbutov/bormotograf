//! Windows: устройства, захват и воспроизведение - WASAPI (wasapi.rs),
//! микрофон с системным подавителем эха - aec.rs. Экран пишет ffmpeg,
//! разрешения не нужны (other.rs). У exe есть иконка и сведения о версии
//! (build.rs).

mod aec;
mod input;
pub mod leash;
mod wasapi;

use crate::listen::Source;
use crate::play::Sink;

pub use crate::other::{host, screen, screen_supported, tap, tap_supported};
pub use wasapi::{devices, mic};

/// Микрофон и звук выходов (loopback) - помощником (#232).
pub const MIC_SUPPORTED: bool = true;
pub const AEC_SUPPORTED: bool = true;
pub const PLAY_SUPPORTED: bool = true;
/// Как другая машина для `--ssh` Windows не обещана.
pub const LISTEN_SUPPORTED: bool = false;

/// Выход для `play`: device или выход по умолчанию.
pub fn sink(rate: u32, device: Option<&str>) -> Result<Box<dyn Sink>, String> {
    Ok(Box::new(wasapi::Playback::open(rate, device)?))
}

/// Выключатель и громкость входа id.
pub fn input_controls(id: &str) -> Result<Box<dyn crate::microphone::Controls>, String> {
    Ok(Box::new(input::InputControls::open(id)?))
}

pub fn listen_source(_rate: u32, _output: bool) -> Result<Box<dyn Source>, String> {
    Err("listen - только в Linux".into())
}
