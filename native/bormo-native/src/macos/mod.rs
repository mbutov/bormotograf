//! macOS: Core Audio.

mod host;
mod property;
mod tap;

pub use host::run as host;
pub use tap::{run as tap, supported as tap_supported};
