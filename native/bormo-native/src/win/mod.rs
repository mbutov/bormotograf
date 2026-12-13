//! Windows: микрофон с системным подавителем эха (aec.rs). Остальное - как в
//! Linux (other.rs): звук выхода и экран пишет bormo сам, разрешения не нужны.
//! У exe есть иконка и сведения о версии (build.rs).

mod aec;

pub use crate::other::{host, screen, screen_supported, tap, tap_supported};
pub use aec::run as mic;

/// Микрофон помощником - только с подавителем эха (--aec): без него пишет bormo сам.
pub const MIC_SUPPORTED: bool = false;
pub const AEC_SUPPORTED: bool = true;
