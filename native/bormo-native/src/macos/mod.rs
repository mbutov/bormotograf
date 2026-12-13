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
