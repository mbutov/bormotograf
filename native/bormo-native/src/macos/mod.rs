//! macOS: Core Audio.

mod property;
mod tap;

pub use tap::{run as tap, supported as tap_supported};
