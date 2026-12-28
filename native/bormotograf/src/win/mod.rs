//! Windows: микрофон с системным подавителем эха (aec.rs). Остальное - как в
//! Linux (other.rs): звук выхода и экран пишет bormo сам, разрешения не нужны.
//! У exe есть иконка и сведения о версии (build.rs).

mod aec;

pub use crate::other::{host, screen, screen_supported, tap, tap_supported};
pub use aec::run as mic;

/// Микрофон помощником - только с подавителем эха (--aec): без него пишет bormo сам.
pub const MIC_SUPPORTED: bool = false;
pub const AEC_SUPPORTED: bool = true;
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
