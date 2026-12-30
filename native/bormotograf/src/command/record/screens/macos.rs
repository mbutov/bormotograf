//! macOS: экраны из CoreGraphics; имя - номер, "0" - основной.

use super::Screen;
use crate::macos::screen;

pub fn is_wayland() -> bool {
    false
}

pub fn problem() -> Option<String> {
    None
}

pub fn list() -> Result<Vec<Screen>, String> {
    screen::displays()
}
