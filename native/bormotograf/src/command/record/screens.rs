//! Экраны этой машины: имя, размер в настоящих пикселях и место на рабочем столе.

#[cfg_attr(target_os = "linux", path = "screens/linux.rs")]
#[cfg_attr(target_os = "macos", path = "screens/macos.rs")]
#[cfg_attr(windows, path = "screens/windows.rs")]
mod system;

use super::settings::{Settings, Video};

const SETUP: &str = "bormo record --setup";

/// Экран или весь рабочий стол.
#[derive(Clone, Debug, PartialEq)]
pub struct Screen {
    pub name: String,
    pub width: u32,
    pub height: u32,
    pub x: i32,
    pub y: i32,
}

impl Screen {
    pub fn size(&self) -> String {
        format!("{}x{}", self.width, self.height)
    }

    /// Размер, который примет кодировщик: с цветом 4:2:0 он нужен чётный, теряется не больше пикселя.
    pub fn even(&self) -> (u32, u32) {
        (self.width / 2 * 2, self.height / 2 * 2)
    }
}

pub fn list() -> Result<Vec<Screen>, String> {
    system::list()
}

/// Почему экран этой машины не записать; None - можно.
pub fn problem() -> Option<String> {
    system::problem()
}

/// Экраны даёт портал рабочего стола: сеанс Wayland.
pub fn is_wayland() -> bool {
    system::is_wayland()
}

/// Все экраны одной картинкой: рамка вокруг них.
pub fn desktop(screens: &[Screen]) -> Option<Screen> {
    let left = screens.iter().map(|screen| screen.x).min()?;
    let top = screens.iter().map(|screen| screen.y).min()?;
    let width = |screen: &Screen| (screen.x - left).unsigned_abs() + screen.width;
    let height = |screen: &Screen| (screen.y - top).unsigned_abs() + screen.height;
    Some(Screen {
        name: "рабочий стол".into(),
        width: screens.iter().map(width).max()?,
        height: screens.iter().map(height).max()?,
        x: left,
        y: top,
    })
}

/// Экраны, выбранные в настройках; в Wayland их даст портал.
pub fn chosen(settings: &Settings) -> Result<Vec<Screen>, String> {
    if matches!(settings.video, Video::None | Video::Wayland) {
        return Ok(Vec::new());
    }
    if is_wayland() {
        return Err(format!(
            "сеанс Wayland, а экраны в настройках - для X11: {SETUP}"
        ));
    }
    if let Some(problem) = problem() {
        return Err(problem);
    }
    pick(settings, list()?)
}

fn pick(settings: &Settings, found: Vec<Screen>) -> Result<Vec<Screen>, String> {
    if found.is_empty() {
        let asleep = if cfg!(target_os = "macos") {
            " (дисплей спит?)"
        } else {
            ""
        };
        return Err(format!(
            "не найдено ни одного экрана{asleep}: запишите только звук - {SETUP}"
        ));
    }
    if settings.video == Video::Desktop {
        // macOS несколько экранов в одну картинку не склеивает: только основной
        return Ok(match cfg!(target_os = "macos") {
            true => found.into_iter().take(1).collect(),
            false => desktop(&found).into_iter().collect(),
        });
    }
    let named = |name: &String| found.iter().find(|screen| screen.name == *name).cloned();
    let missing: Vec<&str> = settings
        .screens
        .iter()
        .filter(|name| named(name).is_none())
        .map(String::as_str)
        .collect();
    if !missing.is_empty() {
        let known: Vec<&str> = found.iter().map(|screen| screen.name.as_str()).collect();
        return Err(format!(
            "нет экранов {}, есть {}: {SETUP}",
            missing.join(", "),
            known.join(", ")
        ));
    }
    Ok(settings.screens.iter().filter_map(named).collect())
}

#[cfg(test)]
pub mod tests {
    use super::*;

    pub fn screen(name: &str, width: u32, height: u32, x: i32, y: i32) -> Screen {
        Screen {
            name: name.into(),
            width,
            height,
            x,
            y,
        }
    }

    fn two() -> Vec<Screen> {
        vec![
            screen("0", 2880, 1800, 0, 0),
            screen("1", 1920, 1080, -1920, 200),
        ]
    }

    #[test]
    fn frame_around_all() {
        let all = desktop(&two()).unwrap();
        assert_eq!((all.size().as_str(), all.x, all.y), ("4800x1800", -1920, 0));
        assert_eq!(desktop(&[]), None);
    }

    #[test]
    fn chosen_by_name() {
        let picked = |video, names: &[&str]| {
            let settings = Settings {
                video,
                screens: names.iter().map(|&name| name.into()).collect(),
                ..Settings::default()
            };
            pick(&settings, two()).map(|found| found.iter().map(Screen::size).collect::<Vec<_>>())
        };
        assert_eq!(picked(Video::Screens, &["1"]).unwrap(), ["1920x1080"]);
        let missing = picked(Video::Screens, &["1", "7"]).unwrap_err();
        assert!(missing.starts_with("нет экранов 7, есть 0, 1"), "{missing}");
        let desktop = if cfg!(target_os = "macos") {
            "2880x1800"
        } else {
            "4800x1800"
        };
        assert_eq!(picked(Video::Desktop, &[]).unwrap(), [desktop]);
        assert!(pick(&Settings::default(), Vec::new()).is_err());
    }
}
