//! Linux: звук - PulseAudio или PipeWire (pulse.rs). Звук выхода - монитор
//! выхода, обычный вход; экран пишет ffmpeg, разрешения не нужны (other.rs).

use crate::listen::Source;
use crate::microphone::Controls;
use crate::play::Sink;
use crate::pulse;

pub use crate::other::{host, screen, screen_supported, tap, tap_supported};
pub use pulse::{devices, mic};

/// Микрофон и мониторы выходов - помощником (#232).
pub const MIC_SUPPORTED: bool = true;
pub const AEC_SUPPORTED: bool = false;
/// Воспроизведение кусками и захват с отметками времени (`--ssh`, #224).
pub const PLAY_SUPPORTED: bool = true;
pub const LISTEN_SUPPORTED: bool = true;

/// Выход для `play`: device или выход по умолчанию.
pub fn sink(rate: u32, device: Option<&str>) -> Result<Box<dyn Sink>, String> {
    Ok(Box::new(pulse::Playback::open(rate, device)?))
}

/// Выключатель и громкость входа id.
pub fn input_controls(id: &str) -> Result<Box<dyn Controls>, String> {
    Ok(Box::new(pulse::InputControls::open(id)?))
}

/// Источник для `listen`: микрофон по умолчанию или, с output, звук выхода по умолчанию.
pub fn listen_source(rate: u32, output: bool) -> Result<Box<dyn Source>, String> {
    Ok(Box::new(pulse::Capture::open(rate, output)?))
}
