//! macOS: Core Audio, ScreenCaptureKit.

mod host;
mod property;
mod screen;
mod tap;

pub use host::run as host;
pub use screen::{run as screen, supported as screen_supported};
pub use tap::{run as tap, supported as tap_supported};
