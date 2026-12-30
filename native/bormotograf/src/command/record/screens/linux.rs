//! Linux: экраны X11 - из xrandr, в сеансе Wayland их даёт портал (portal.rs).

use std::time::Duration;

use super::Screen;
use crate::command::record::portal;
use crate::{process, programs};

const ANSWER: Duration = Duration::from_secs(10);

pub fn is_wayland() -> bool {
    let is_set = |name| programs::folder(name).is_some();
    std::env::var("XDG_SESSION_TYPE").is_ok_and(|kind| kind == "wayland")
        || is_set("WAYLAND_DISPLAY") && !is_set("DISPLAY")
}

pub fn problem() -> Option<String> {
    if is_wayland() {
        return portal::problem();
    }
    if programs::folder("DISPLAY").is_none() {
        return Some("нет графического сеанса (DISPLAY)".into());
    }
    programs::which("xrandr").is_none().then(|| {
        "нет xrandr: поставьте пакет xorg-xrandr (Arch) или x11-xserver-utils (Debian, Ubuntu)"
            .into()
    })
}

pub fn list() -> Result<Vec<Screen>, String> {
    let line = ["xrandr", "--listmonitors"].map(str::to_owned);
    let done = process::output(&line, Vec::new(), ANSWER)?;
    match done.code {
        0 => Ok(parse(&String::from_utf8_lossy(&done.stdout))),
        _ => Err(format!("xrandr: {}", done.reason)),
    }
}

/// Строки вида ` 0: +*DP-1 2560/597x1440/336+1920+0  DP-1`.
fn parse(text: &str) -> Vec<Screen> {
    text.lines().filter_map(screen).collect()
}

fn screen(line: &str) -> Option<Screen> {
    let mut words = line.split_whitespace();
    words.next()?.strip_suffix(':')?.parse::<u32>().ok()?;
    let (_, frame, name) = (words.next()?, words.next()?, words.next()?);
    // ширина/миллиметры x высота/миллиметры + x + y
    let mut parts = frame.split('+');
    let (width, height) = parts.next()?.split_once('x')?;
    let pixels = |side: &str| side.split_once('/')?.0.parse().ok();
    Some(Screen {
        name: name.into(),
        width: pixels(width)?,
        height: pixels(height)?,
        x: parts.next()?.parse().ok()?,
        y: parts.next()?.parse().ok()?,
    })
}

#[cfg(test)]
mod tests {
    use super::super::tests::screen;
    use super::*;

    #[test]
    fn monitors_of_xrandr() {
        let text = "Monitors: 2\n 0: +*DP-1 2560/597x1440/336+1920+0  DP-1\n \
                    1: +HDMI-1 1920/509x1080/286+0+360  HDMI-1\n";
        let expected = [
            screen("DP-1", 2560, 1440, 1920, 0),
            screen("HDMI-1", 1920, 1080, 0, 360),
        ];
        assert_eq!(parse(text), expected);
    }
}
