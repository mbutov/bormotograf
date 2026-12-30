//! `bormo record --setup`: что и откуда писать.

use std::io::{BufRead, Write};

use super::questions::{Choice, Questions};
use super::screens::{self, Screen};
use super::settings::{self, AUTO, Settings, Video};
use crate::devices::Devices;
use crate::own;

const MAX_FPS: usize = 120;

/// Что можно выбрать на этой машине.
struct Offer {
    devices: Devices,
    /// Что сейчас берёт bormo: микрофон и выход.
    usual: (String, String),
    screens: Screens,
}

/// Экраны, которые можно записать.
enum Screens {
    /// Никакие, и почему.
    None(String),
    /// Их выбирают в окне системы.
    Portal,
    Known(Vec<Screen>),
}

/// Спросить в терминале и, если пользователь согласен, сохранить.
pub fn ask(previous: Settings) -> Result<Settings, String> {
    let name = |kind| {
        let found = own::device(kind, None)?;
        own::text_of(&found["name"]).ok_or_else(|| format!("устройство без имени: {kind}"))
    };
    let offer = Offer {
        devices: own::devices()?,
        usual: (name("mic")?, name("speaker")?),
        screens: match screens::problem() {
            Some(problem) => Screens::None(problem),
            None if screens::is_wayland() => Screens::Portal,
            None => Screens::Known(screens::list()?),
        },
    };
    let mut terminal = Questions {
        answers: std::io::stdin().lock(),
        shown: std::io::stdout(),
    };
    let settings = offer.ask(&mut terminal, previous)?;
    if terminal.yes(
        "\nСохранить настройки, чтобы дальше писать без вопросов?",
        true,
    )? {
        settings.save()?;
        terminal.say(&format!(
            "сохранено в {}, изменить - bormo record --setup",
            settings::path().display()
        ));
    }
    Ok(settings)
}

impl Offer {
    fn ask(
        &self,
        terminal: &mut Questions<impl BufRead, impl Write>,
        previous: Settings,
    ) -> Result<Settings, String> {
        terminal.say("Настройка записи. Enter - вариант в скобках.");
        let mics = self.devices.inputs.iter().filter(|input| !input.loopback);
        let mic = terminal.choose(
            "Ваш микрофон:",
            devices(
                format!("как в bormo: вход гарнитуры (сейчас - {})", self.usual.0),
                mics.map(|input| (&input.id, &input.name)),
            ),
            &previous.mic,
        )?;
        let outputs = self.devices.outputs.iter();
        let speaker = terminal.choose(
            "Звук собеседников - то, что играет на выходе:",
            devices(
                format!("выход по умолчанию (сейчас - {})", self.usual.1),
                outputs.map(|output| (&output.id, &output.name)),
            ),
            &previous.speaker,
        )?;
        let mix = "\nДобавить общую дорожку (микрофон и собеседники вместе)?";
        let mix = mic.is_some() && speaker.is_some() && terminal.yes(mix, previous.mix)?;
        let (video, screens) = self.ask_video(terminal, &previous)?;
        if mic.is_none() && speaker.is_none() && video == Video::None {
            return Err("нечего записывать: не выбраны ни звук, ни экран".into());
        }
        let fps = match video {
            Video::None => previous.fps,
            _ => {
                let prompt = "\nКадров в секунду (для показа экрана хватает 15)";
                terminal.number(prompt, previous.fps as usize, MAX_FPS)? as u32
            }
        };
        let dir = terminal.folder(previous.dir.as_deref(), &settings::videos_dir())?;
        Ok(Settings {
            mic,
            speaker,
            mix,
            video,
            screens,
            fps,
            dir: Some(dir),
            portal_token: None, // экраны в Wayland - выбрать заново
            ..previous
        })
    }

    fn ask_video(
        &self,
        terminal: &mut Questions<impl BufRead, impl Write>,
        previous: &Settings,
    ) -> Result<(Video, Vec<String>), String> {
        let sound_only = ((Video::None, Vec::new()), "только звук".to_owned());
        let (choices, current) = match &self.screens {
            Screens::None(problem) => {
                terminal.say(&format!("\nЭкран: {problem}. Пишется только звук."));
                return Ok(sound_only.0);
            }
            Screens::Portal => {
                let label = "экраны, которые выберете в окне системы (Wayland), каждый - \
                             отдельной дорожкой";
                let portal = ((Video::Wayland, Vec::new()), label.to_owned());
                let current = match previous.video {
                    Video::None => sound_only.0.clone(),
                    _ => portal.0.clone(),
                };
                (vec![sound_only, portal], current)
            }
            Screens::Known(found) => {
                let choices = std::iter::once(sound_only).chain(screen_choices(found));
                let current = (previous.video, previous.screens.clone());
                (choices.collect(), current)
            }
        };
        terminal.choose("Видео:", choices, &current)
    }
}

/// Варианты устройства: как обычно, каждое из списка и никакое.
fn devices<'a>(
    usual: String,
    found: impl Iterator<Item = (&'a String, &'a String)>,
) -> Vec<Choice<Option<String>>> {
    let found = found.map(|(id, name)| (Some(id.clone()), name.clone()));
    let usual = std::iter::once((Some(AUTO.to_owned()), usual));
    let none = std::iter::once((None, "не записывать".to_owned()));
    usual.chain(found).chain(none).collect()
}

fn screen_choices(found: &[Screen]) -> Vec<Choice<(Video, Vec<String>)>> {
    let described = |screen: &Screen| format!("{} {}", screen.name, screen.size());
    let mut choices = Vec::new();
    // macOS несколько экранов в одну картинку не склеивает
    if let Some(all) =
        screens::desktop(found).filter(|_| found.len() == 1 || !cfg!(target_os = "macos"))
    {
        let label = format!("весь рабочий стол одной картинкой, {}", all.size());
        choices.push(((Video::Desktop, Vec::new()), label));
    }
    if found.len() > 1 {
        let names = found.iter().map(|screen| screen.name.clone()).collect();
        let list: Vec<String> = found.iter().map(described).collect();
        let label = format!("каждый экран отдельной видеодорожкой ({})", list.join(", "));
        choices.push(((Video::Screens, names), label));
    }
    let each = found.iter().map(|screen| {
        let only = (Video::Screens, vec![screen.name.clone()]);
        (only, format!("только экран {}", described(screen)))
    });
    choices.extend(each);
    choices
}

#[cfg(test)]
mod tests {
    use super::super::questions::tests::{console, shown};
    use super::super::screens::tests::screen;
    use super::*;
    use crate::devices::{Input, Output};
    use crate::disk::tests::temp_dir;

    fn offer(screens: Screens) -> Offer {
        let input = |id: &str, name: &str, loopback| Input {
            id: id.into(),
            name: name.into(),
            loopback,
        };
        Offer {
            devices: Devices {
                outputs: vec![Output {
                    id: "out".into(),
                    name: "Наушники".into(),
                }],
                inputs: vec![
                    input("out.monitor", "Monitor", true),
                    input("mic", "Гарнитура", false),
                    input("cam", "Веб-камера", false),
                ],
                default_output: None,
                default_input: None,
            },
            usual: ("Гарнитура".into(), "Наушники".into()),
            screens,
        }
    }

    fn previous() -> Settings {
        Settings {
            portal_token: Some("ключ".into()),
            ..Settings::default()
        }
    }

    #[test]
    fn enter_keeps_previous() {
        let folder = temp_dir("setup");
        let screens = vec![screen("A", 10, 20, 0, 0), screen("B", 30, 40, 10, 0)];
        let previous = Settings {
            mic: Some("cam".into()),
            mix: false,
            video: Video::Screens,
            screens: vec!["B".into()],
            fps: 30,
            dir: Some(folder.clone()),
            ..previous()
        };
        let mut terminal = console("\n\n\n\n\n\n");
        let settings = offer(Screens::Known(screens)).ask(&mut terminal, previous.clone());
        let expected = Settings {
            portal_token: None,
            ..previous
        };
        assert_eq!(settings, Ok(expected));
        let shown = shown(&terminal);
        assert!(shown.contains("1) как в bormo: вход гарнитуры (сейчас - Гарнитура)"));
        assert!(
            shown.contains("3) Веб-камера\n  4) не записывать\nномер [3]"),
            "{shown}"
        );
        assert!(!shown.contains("Monitor"), "{shown}");
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn wayland_and_no_screen() {
        // микрофона нет - нет и вопроса об общей дорожке
        let mut terminal = console("4\n\n2\n5\n\n");
        let settings = offer(Screens::Portal)
            .ask(&mut terminal, previous())
            .unwrap();
        assert_eq!((settings.mic, settings.mix), (None, false));
        assert_eq!((settings.video, settings.fps), (Video::Wayland, 5));
        let none = || offer(Screens::None("нет xrandr".into()));
        let mut terminal = console("4\n3\n");
        let nothing = none().ask(&mut terminal, previous());
        assert!(nothing.unwrap_err().starts_with("нечего записывать"));
        assert!(shown(&terminal).contains("Экран: нет xrandr. Пишется только звук."));
    }
}
