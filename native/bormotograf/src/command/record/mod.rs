//! `bormo record`: запись звонка в файл - звук и экраны отдельными дорожками Matroska.
//!
//! Первый запуск спрашивает, что и откуда писать (setup.rs), и может сохранить ответы: дальше запись
//! начинается без вопросов. Экран пишется в его настоящем разрешении: уменьшенный не читается.
//!
//! * только звук и, в macOS 12.3+, экраны - файл пишет сам bormo (writer.rs, screen.rs);
//! * экраны в Linux, Windows и старой macOS - ffmpeg (ffmpeg.rs), звук ему даёт bormo (listener.rs);
//!   в Wayland экраны отдаёт портал рабочего стола (portal.rs);
//! * звук - из журналов фонового процесса: тот же захват, что у `bormo live`, одни часы для микрофона и
//!   собеседника; без него - со своих устройств (sound.rs).
//!
//! Остановить - q, Ctrl+C, `bormo record --stop` или сигнал TERM: файл закрывается правильно.

mod ffmpeg;
mod keys;
mod listener;
pub mod mark;
#[cfg(target_os = "linux")]
mod portal;
mod questions;
#[cfg(target_os = "macos")]
mod screen;
mod screens;
mod settings;
mod setup;
mod sound;
mod writer;

use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

use super::{Options, said};
use crate::client::hold::{Held, Wanted};
use crate::entry::Entry;
use crate::stream::now;
use crate::terminal::note;
use crate::voice::recording::sound::{MIC_TRACK, MIX_TRACK, THEM_TRACK};
use crate::{clock, process};

use ffmpeg::{Ffmpeg, Grab, Input};
use keys::Keys;
use listener::Listener;
use mark::Mark;
pub use screens::Screen;
use settings::{AUTO, Settings, Video};
use sound::{Feeder, Outlet, Source, Start};
use writer::Writer;

const STEP: Duration = Duration::from_millis(100);
/// Прервана по Ctrl+C.
const INTERRUPTED: i32 = 130;
/// ffmpeg, остановленный по Ctrl+C или q.
const FFMPEG_STOPPED: i32 = 255;

static IS_STOP_ASKED: AtomicBool = AtomicBool::new(false);
static IS_ORDERLY: AtomicBool = AtomicBool::new(false);

/// По Ctrl+C, TERM и закрытию терминала закончить запись как положено, а до неё - просто выйти.
pub fn stop_in_order() {
    process::on_stop_or_hangup(|| {
        IS_STOP_ASKED.store(true, Ordering::SeqCst);
        if !IS_ORDERLY.load(Ordering::SeqCst) {
            std::process::exit(INTERRUPTED);
        }
    });
}

fn is_stop_asked() -> bool {
    IS_STOP_ASKED.load(Ordering::SeqCst)
}

fn taken(path: &Path) -> String {
    format!("файл {} уже есть: укажите другой в -o", path.display())
}

pub fn run(entry: &'static Entry, options: Options) -> Result<ExitCode, String> {
    if options.is_set("stop") {
        return Ok(match mark::request_stop(mark::STOP_WAIT) {
            true => ExitCode::SUCCESS,
            false => ExitCode::FAILURE,
        });
    }
    // вторая запись затёрла бы отметку первой, и --stop остановил бы не ту (#140)
    if let Some(busy) = mark::running() {
        return Err(format!(
            "запись уже идёт: {} (pid {}); остановить - bormo record --stop",
            busy.target, busy.pid
        ));
    }
    let settings = chosen(options.is_set("setup"))?;
    let target = target(&settings, options.text("out"))?;
    let code = record(entry, settings, &target)?;
    Ok(ExitCode::from(u8::try_from(code).unwrap_or(1)))
}

/// Настройки записи: сохранённые или, впервые и с --setup, - вопросами в терминале.
fn chosen(is_setup: bool) -> Result<Settings, String> {
    use std::io::IsTerminal;

    let saved = match Settings::load() {
        Err(reason) if is_setup => {
            note(&reason);
            None
        }
        saved => saved?,
    };
    match saved {
        Some(saved) if !is_setup => Ok(saved),
        _ if !std::io::stdin().is_terminal() => {
            Err("настройки записи не сохранены: один раз запустите bormo record в терминале".into())
        }
        saved => setup::ask(saved.unwrap_or_default()),
    }
}

/// Файл записи: -o или call-<дата>-<время>.mkv (.mka - без видео) в каталоге из настроек.
fn target(settings: &Settings, out: Option<&str>) -> Result<PathBuf, String> {
    let target = match out {
        Some(out) => PathBuf::from(out),
        None => {
            let folder = settings.folder();
            let created = std::fs::create_dir_all(&folder);
            created.map_err(|e| format!("{}: {e}", folder.display()))?;
            let end = if settings.video == Video::None {
                "mka"
            } else {
                "mkv"
            };
            folder.join(format!("call-{}.{end}", clock::dashed(now())))
        }
    };
    match target.exists() {
        true => Err(taken(&target)),
        false => Ok(target),
    }
}

/// Записать звонок в target; код выхода.
fn record(entry: &'static Entry, settings: Settings, target: &Path) -> Result<i32, String> {
    let screens = screens::chosen(&settings)?;
    let sources = sound::sources(&settings)?;
    let program = match is_written_here(&settings) {
        true => None,
        false => Some(ffmpeg::program()?),
    };
    let sources = with_journals(entry, &settings, sources);
    IS_ORDERLY.store(true, Ordering::SeqCst); // дальше есть что закрывать
    let start = Start::default();
    let code = match program {
        None => write_here(&settings, target, screens, sources, &start)?,
        Some(program) => write_by_ffmpeg(&settings, target, &program, screens, sources, &start)?,
    };
    Ok(finish(target, code, &start))
}

/// Файл пишет сам bormo.
fn is_written_here(settings: &Settings) -> bool {
    settings.video == Video::None
        || (cfg!(target_os = "macos") && crate::system::screen_supported())
}

type Sound = (Source, Option<PathBuf>);

/// К источникам - журналы фонового процесса, если он есть; причина, почему нет, - в stderr.
fn with_journals(entry: &'static Entry, settings: &Settings, sources: Vec<Source>) -> Vec<Sound> {
    let kind = |source: &Source| {
        if source.title == MIC_TRACK {
            "mic"
        } else {
            "out"
        }
    };
    // "как в bormo" - с переменными этой команды: у фонового процесса окружение своё
    let device = |chosen: &Option<String>, variable| match chosen.as_deref() {
        Some(AUTO) => std::env::var(variable).ok(),
        chosen => chosen.map(str::to_owned),
    };
    let wanted = Wanted {
        sources: sources.iter().map(kind).collect(),
        mic: device(&settings.mic, "BORMO_MIC"),
        speaker: device(&settings.speaker, "BORMO_SPEAKER"),
    };
    let mut journals = std::collections::BTreeMap::new();
    if !sources.is_empty() {
        match Held::take(entry, &wanted) {
            Ok(Some(mut held)) => {
                journals = std::mem::take(&mut held.journals);
                held.keep(entry, wanted);
            }
            Ok(None) => {}
            Err(reason) => note(&format!("# фоновый процесс: {reason}, пишу сам")),
        }
    }
    let sources = sources.into_iter();
    let sources = sources.map(|source| {
        let journal = journals.remove(kind(&source));
        (source, journal)
    });
    sources.collect()
}

/// Сказать, что пишется, и отметить запись: её найдёт `record --stop`.
fn announce(
    settings: &Settings,
    target: &Path,
    screens: &[&Screen],
    sources: &[Sound],
) -> Result<Mark, String> {
    note(&format!("\nЗапись в {}", target.display()));
    for screen in screens {
        let (name, size) = (&screen.name, screen.size());
        note(&format!(
            "  видео: {name} {size}, {} кадров/с",
            settings.fps
        ));
    }
    for (source, _) in sources {
        note(&format!("  звук: {} - {}", source.title, source.name));
    }
    if has_mix(settings, sources) {
        note(&format!("  звук: {MIX_TRACK}"));
    }
    note("Предупредите собеседников о записи. Остановить - q или Ctrl+C.\n");
    Mark::new(target)
}

fn has_mix(settings: &Settings, sources: &[Sound]) -> bool {
    settings.mix && sources.len() == 2
}

fn write_here(
    settings: &Settings,
    target: &Path,
    screens: Vec<Screen>,
    sources: Vec<Sound>,
    start: &Start,
) -> Result<i32, String> {
    let titles: Vec<&str> = sources.iter().map(|(source, _)| source.title).collect();
    let tracks = screens.iter().map(|screen| {
        let (width, height) = screen.even();
        writer::ScreenTrack {
            title: screen.name.clone(),
            width,
            height,
        }
    });
    let writer = Writer::create(
        target,
        tracks.collect(),
        &titles,
        has_mix(settings, &sources),
    )?;
    let writer = Arc::new(writer);
    start.begin();
    let mark = announce(
        settings,
        target,
        &screens.iter().collect::<Vec<_>>(),
        &sources,
    )
    .inspect_err(|_| drop(std::fs::remove_file(target)))?;
    #[cfg(target_os = "macos")]
    let captures = screen::Captures::start(&screens, settings, &writer, start);
    let feeders = sources
        .into_iter()
        .enumerate()
        .map(|(at, (source, journal))| {
            let outlet = Outlet::File(Arc::clone(&writer), at);
            Feeder::new(source, journal, outlet, start.clone())
        });
    let feeders: Vec<Feeder> = feeders.collect();
    let keys = Keys::new();
    let mut code = 0;
    while !(is_stop_asked() || keys.is_stop_pressed() || mark.is_stop_asked()) {
        if let Some(failure) = writer.failure() {
            note(&format!("# запись прервалась: {failure}"));
            code = 1;
            break;
        }
        #[cfg(target_os = "macos")]
        if captures.is_broken() {
            code = 1;
            break;
        }
        std::thread::sleep(STEP);
    }
    #[cfg(target_os = "macos")]
    captures.stop();
    Feeder::stop(feeders);
    let length = start.elapsed();
    let finished = writer.finish(length);
    #[cfg(target_os = "macos")]
    if code != 0 && !captures.has_frames() {
        let _ = std::fs::remove_file(target); // экран не дал ни кадра (нет разрешения?)
        return Ok(code);
    }
    if code == 0 {
        finished.map_err(|e| format!("{}: {e}", target.display()))?;
    }
    Ok(code)
}

fn write_by_ffmpeg(
    settings: &Settings,
    target: &Path,
    program: &Path,
    screens: Vec<Screen>,
    sources: Vec<Sound>,
    start: &Start,
) -> Result<i32, String> {
    #[cfg(target_os = "linux")]
    let portal = match settings.video {
        Video::Wayland => Some(open_portal(settings)?),
        _ => None,
    };
    #[cfg(target_os = "linux")]
    let screens: Vec<(Screen, Grab)> = match &portal {
        Some((_, channels)) => {
            let channels = channels.screens.iter().cloned();
            channels
                .map(|(screen, path)| (screen, Grab::Channel(path)))
                .collect()
        }
        None => screens
            .into_iter()
            .map(|screen| (screen, Grab::here()))
            .collect(),
    };
    #[cfg(not(target_os = "linux"))]
    let screens: Vec<(Screen, Grab)> = screens
        .into_iter()
        .map(|screen| (screen, Grab::here()))
        .collect();

    let listeners = sources.iter().map(|_| Listener::new());
    let listeners: Vec<Listener> = listeners.collect::<Result<_, _>>()?;
    let inputs = sources
        .iter()
        .zip(&listeners)
        .map(|((source, _), listener)| Input {
            title: source.title,
            url: listener.url().to_owned(),
        });
    let inputs: Vec<Input> = inputs.collect();
    let args = ffmpeg::arguments(settings, &ffmpeg::queue(program), &screens, &inputs);
    let shown: Vec<&Screen> = screens.iter().map(|(screen, _)| screen).collect();
    let mark = announce(settings, target, &shown, &sources)?;
    let feeders = sources.into_iter().zip(listeners);
    let feeders = feeders.map(|((source, journal), listener)| {
        Feeder::new(source, journal, Outlet::Ffmpeg(listener), start.clone())
    });
    let feeders: Vec<Feeder> = feeders.collect();
    #[cfg(target_os = "linux")]
    let grabbers = match &portal {
        Some((portal, channels)) => Some(portal.grab(channels, settings.fps)?),
        None => None,
    };
    let process = Ffmpeg::start(program, &args, target)?;
    #[cfg(target_os = "linux")]
    let grabbers = std::cell::RefCell::new(grabbers);
    let is_grab_broken = || {
        #[cfg(target_os = "linux")]
        if let Some(grabbers) = grabbers.borrow_mut().as_mut() {
            return grabbers.is_broken();
        }
        false
    };
    let keys = Keys::new();
    let is_over =
        || is_stop_asked() || keys.is_stop_pressed() || mark.is_stop_asked() || is_grab_broken();
    let code = process.wait(is_over, feeders);
    if target.metadata().is_ok_and(|data| data.len() == 0) {
        let _ = std::fs::remove_file(target); // ffmpeg не начал писать, а файл открывали мы
    }
    Ok(code)
}

/// Экраны от портала (в первый раз - окно выбора); новый ключ портала - в настройки: прежний
/// одноразовый.
#[cfg(target_os = "linux")]
fn open_portal(settings: &Settings) -> Result<(portal::Portal, portal::Channels), String> {
    if !screens::is_wayland() {
        return Err(
            "в настройках экран через портал Wayland, а сеанс не Wayland: bormo record --setup"
                .into(),
        );
    }
    if let Some(problem) = screens::problem() {
        return Err(problem);
    }
    if settings.portal_token.is_none() {
        note("Выберите экраны для записи в окне системы.");
    }
    let portal = portal::Portal::open(settings.portal_token.as_deref())?;
    if portal.token.is_some()
        && let Some(mut saved) = Settings::load()?
    {
        saved.portal_token.clone_from(&portal.token);
        saved.save()?;
    }
    let channels = portal.channels()?;
    Ok((portal, channels))
}

/// Отметить подсказки агента к записи и сказать, как расшифровать; код выхода.
fn finish(target: &Path, code: i32, start: &Start) -> i32 {
    if !target.exists() {
        return if code == 0 { 1 } else { code };
    }
    if let Some(started) = start.time()
        && let Err(e) = said::save(target, started, now())
    {
        note(&format!("# отметки подсказок агента не сохранены: {e}"));
    }
    let text = target.with_extension("txt");
    let text = text.file_name().unwrap_or_default().to_string_lossy();
    note(&format!(
        "\nзаписано: {target}\nрасшифровать: bormo transcribe -o {text} {target}\n  (несколько \
         собеседников - ещё --speakers)",
        target = target.display()
    ));
    if code == FFMPEG_STOPPED { 0 } else { code }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;

    #[test]
    fn file_name_by_date() {
        let folder = temp_dir("target").join("новый");
        let settings = Settings {
            dir: Some(folder.clone()),
            ..Settings::default()
        };
        let path = target(&settings, None).unwrap();
        assert!(folder.is_dir());
        let name = path.file_name().unwrap().to_str().unwrap();
        // call-2026-12-30-153000.mka
        assert_eq!((name.len(), &name[..5], &name[22..]), (26, "call-", ".mka"));
        std::fs::write(folder.join("a.mkv"), "").unwrap();
        let given = folder.join("a.mkv");
        let refused = target(&settings, given.to_str()).unwrap_err();
        assert!(refused.contains("уже есть"), "{refused}");
        std::fs::remove_dir_all(folder.parent().unwrap()).unwrap();
    }
}
