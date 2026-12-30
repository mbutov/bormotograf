//! Запись экрана через ffmpeg: Linux, Windows и macOS до 12.3. Звук ему даёт bormo (listener.rs).

use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use super::MIX_TRACK;
use super::screens::Screen;
use super::settings::Settings;
use super::sound::{Feeder, RATE};
use crate::process;
use crate::programs;
use crate::terminal::note;

/// Экраны macOS ffmpeg берёт только по одному, звук - отдельными входами.
const NO_SOUND: &str = "none";
const HELP: Duration = Duration::from_secs(20);
const STEP: Duration = Duration::from_millis(100);
/// Не вышел за столько после просьбы остановиться - снять.
const PATIENCE: Duration = Duration::from_secs(20);

/// Откуда ffmpeg берёт экран.
#[derive(Debug, PartialEq)]
pub enum Grab {
    /// Дисплей X11.
    X11(String),
    /// Рабочий стол Windows.
    Gdi,
    /// macOS до 12.3.
    AvFoundation,
    /// Wayland: канал с кадрами y4m.
    #[cfg_attr(not(target_os = "linux"), allow(dead_code))]
    Channel(PathBuf),
}

impl Grab {
    /// Экран этой системы; в Wayland - канал portal.rs.
    pub fn here() -> Self {
        if cfg!(windows) {
            Self::Gdi
        } else if cfg!(target_os = "macos") {
            Self::AvFoundation
        } else {
            Self::X11(std::env::var("DISPLAY").unwrap_or_default())
        }
    }

    fn input(&self, screen: &Screen, fps: u32) -> Vec<String> {
        let (width, height) = screen.even();
        let (size, fps) = (format!("{width}x{height}"), fps.to_string());
        let (x, y) = (screen.x.to_string(), screen.y.to_string());
        match self {
            Self::X11(display) => {
                let place = format!("{display}+{x},{y}");
                words(&[
                    "-f",
                    "x11grab",
                    "-framerate",
                    &fps,
                    "-video_size",
                    &size,
                    "-i",
                    &place,
                ])
            }
            Self::Gdi => words(&[
                "-f",
                "gdigrab",
                "-framerate",
                &fps,
                "-offset_x",
                &x,
                "-offset_y",
                &y,
                "-video_size",
                &size,
                "-i",
                "desktop",
            ]),
            // yuv420p avfoundation не отдаёт, nv12 - ближайший к нему
            Self::AvFoundation => words(&[
                "-f",
                "avfoundation",
                "-capture_cursor",
                "1",
                "-pixel_format",
                "nv12",
                "-framerate",
                &fps,
                "-i",
                &format!("Capture screen {}:{NO_SOUND}", screen.name),
            ]),
            // время кадра - по часам: GStreamer отдаёт кадры, когда они есть, дорожки не расходятся
            Self::Channel(path) => words(&[
                "-use_wallclock_as_timestamps",
                "1",
                "-f",
                "yuv4mpegpipe",
                "-i",
                &path.to_string_lossy(),
            ]),
        }
    }

    /// Обрезать до чётных размеров: остальные берут экран сразу такого размера.
    fn crop(&self, screen: &Screen) -> Option<String> {
        let (width, height) = screen.even();
        let is_cropped =
            matches!(self, Self::Channel(_)) && (width, height) != (screen.width, screen.height);
        is_cropped.then(|| format!("crop={width}:{height}:0:0"))
    }
}

/// Дорожка звука: название и откуда ffmpeg её читает.
pub struct Input {
    pub title: &'static str,
    pub url: String,
}

/// ffmpeg или совет, как его поставить.
pub fn program() -> Result<PathBuf, String> {
    let advice = if cfg!(windows) {
        "winget install Gyan.FFmpeg, затем новое окно терминала"
    } else if cfg!(target_os = "macos") {
        "brew install ffmpeg (или macOS 12.3+ - там он не нужен)"
    } else {
        "поставьте пакет ffmpeg (pacman, apt, dnf)"
    };
    programs::which("ffmpeg").ok_or_else(|| {
        format!("для записи экрана нужен ffmpeg: {advice}; только звук - bormo record --setup")
    })
}

/// Очередь у входов экрана: в ffmpeg 9.1 эту опцию у входов убрали.
pub fn queue(program: &Path) -> Vec<String> {
    let line = programs::line(program, &["-hide_banner", "-h", "full"]);
    let help = programs::answer(&line, HELP).unwrap_or_default();
    match help.contains("queued packets from the demuxer") {
        true => words(&["-thread_queue_size", "1024"]),
        false => Vec::new(),
    }
}

/// Параметры ffmpeg, кроме файла записи.
pub fn arguments(
    settings: &Settings,
    queue: &[String],
    screens: &[(Screen, Grab)],
    sounds: &[Input],
) -> Vec<String> {
    let mut args = words(&["-hide_banner", "-loglevel", "error", "-stats", "-n"]);
    if cfg!(unix) {
        args.push("-nostdin".into()); // клавиши читает bormo
    }
    let (mut maps, mut titles, mut filters) = (Vec::new(), Vec::new(), Vec::new());
    for (at, (screen, grab)) in screens.iter().enumerate() {
        args.extend_from_slice(queue);
        args.extend(grab.input(screen, settings.fps));
        maps.extend([
            "-map".to_owned(),
            match grab.crop(screen) {
                Some(crop) => {
                    filters.push(format!("[{at}:v]{crop}[v{at}]"));
                    format!("[v{at}]")
                }
                None => format!("{at}:v"),
            },
        ]);
        titles.extend([
            format!("-metadata:s:v:{at}"),
            format!("title={}", screen.name),
        ]);
    }
    let rate = RATE.to_string();
    let first = screens.len();
    for (at, sound) in sounds.iter().enumerate() {
        // без probesize ffmpeg 6 секунду изучает первый вход и ко второму подключается позже (#275)
        args.extend(words(&[
            "-probesize",
            "32",
            "-f",
            "f32le",
            "-ar",
            &rate,
            "-ch_layout",
            "mono",
            "-i",
            &sound.url,
        ]));
        maps.extend(["-map".to_owned(), format!("{}:a", first + at)]);
        titles.extend([
            format!("-metadata:s:a:{at}"),
            format!("title={}", sound.title),
        ]);
    }
    if settings.mix && sounds.len() == 2 {
        let both = format!("[{first}:a][{}:a]", first + 1);
        filters.push(format!("{both}amix=inputs=2:normalize=0[all]"));
        maps.extend(words(&["-map", "[all]"]));
        titles.extend(["-metadata:s:a:2".to_owned(), format!("title={MIX_TRACK}")]);
    }
    if !filters.is_empty() {
        args.extend(["-filter_complex".to_owned(), filters.join(";")]);
    }
    args.extend(maps);
    args.extend(titles);
    // zerolatency: иначе x264 отстаёт на десятки кадров, ffmpeg придерживает звук до видео и при
    // остановке теряет накопленное - до 2,4 с конца разговора (#254)
    args.extend(words(&[
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-tune",
        "zerolatency",
    ]));
    args.extend(words(&[
        "-crf",
        &settings.crf.to_string(),
        "-pix_fmt",
        "yuv420p",
    ]));
    if !sounds.is_empty() {
        args.extend(words(&["-c:a", "libopus", "-b:a", "48k"]));
    }
    args
}

/// Идущая запись.
pub struct Ffmpeg {
    child: Child,
    patience: Duration,
}

impl Ffmpeg {
    /// Ctrl+C терминала получает только bormo и останавливает запись по порядку.
    #[cfg(not(target_os = "macos"))]
    pub fn start(program: &Path, args: &[String], target: &Path) -> Result<Self, String> {
        let mut command = Command::new(program);
        command.args(args).arg(target);
        #[cfg(unix)]
        {
            command.stdin(Stdio::null());
            process::detach(&mut command);
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            use windows::Win32::System::Threading::CREATE_NEW_PROCESS_GROUP;
            command.stdin(Stdio::piped()); // останавливает его q
            command.creation_flags(CREATE_NEW_PROCESS_GROUP.0);
        }
        Self::spawn(command)
    }

    /// macOS: экран - с разрешения приложения, а не терминала (#110), файл открыт здесь и отдан
    /// открытым: иначе каталог в "Документах" потребовал бы у приложения доступ к ним (#111).
    #[cfg(target_os = "macos")]
    pub fn start(program: &Path, args: &[String], target: &Path) -> Result<Self, String> {
        use std::os::fd::AsRawFd;
        use std::os::unix::process::CommandExt;

        let file = std::fs::File::create_new(target);
        let file = file.map_err(|e| format!("{}: {e}", target.display()))?;
        let fd = file.as_raw_fd();
        let mut line = vec![program.to_string_lossy().into_owned()];
        line.extend_from_slice(args);
        line.extend(words(&["-f", "matroska", "-fd", &fd.to_string(), "fd:"]));
        let mut command = process::command(&crate::client::launch::hosted(line))?;
        command.stdin(Stdio::null());
        process::detach(&mut command);
        // SAFETY: между fork и exec - только fcntl, она безопасна для сигналов; fd открыт в file.
        unsafe {
            command.pre_exec(move || match libc::fcntl(fd, libc::F_SETFD, 0) {
                -1 => Err(std::io::Error::last_os_error()),
                _ => Ok(()),
            });
        }
        Self::spawn(command)
    }

    fn spawn(mut command: Command) -> Result<Self, String> {
        let started = command.spawn();
        let child = started.map_err(|e| format!("ffmpeg: {e}"))?;
        Ok(Self {
            child,
            patience: PATIENCE,
        })
    }

    /// Ждать конца записи; когда is_stop_asked - остановить: сначала звук, чтобы ffmpeg дописал его до
    /// конца. Код выхода ffmpeg.
    pub fn wait(mut self, is_stop_asked: impl Fn() -> bool, feeders: Vec<Feeder>) -> i32 {
        let mut feeders = Some(feeders);
        let mut kill_at = None;
        let code = loop {
            match process::wait(&mut self.child, STEP) {
                Ok(Some(status)) => break process::code(status),
                Ok(None) => {}
                Err(e) => {
                    note(&format!("ffmpeg: {e}"));
                    break 1;
                }
            }
            if feeders.is_some() && is_stop_asked() {
                Feeder::stop(feeders.take().unwrap_or_default());
                self.ask_to_stop();
                kill_at = Some(Instant::now() + self.patience);
            }
            if kill_at.is_some_and(|at| Instant::now() >= at) {
                // macOS: пока нет ответа на запрос разрешения, ffmpeg не отвечает на сигналы
                note(
                    "# ffmpeg не остановился сам - снимаю (macOS: дано ли приложению Бормотограф \
                     разрешение на запись экрана?)",
                );
                process::kill_group(&mut self.child);
                kill_at = None;
            }
        };
        Feeder::stop(feeders.unwrap_or_default());
        code
    }

    /// ffmpeg дописывает и закрывает файл.
    fn ask_to_stop(&mut self) {
        #[cfg(unix)]
        process::interrupt(self.child.id());
        #[cfg(windows)]
        if let Some(mut stdin) = self.child.stdin.take() {
            use std::io::Write;
            let _ = stdin.write_all(b"q");
        }
    }
}

fn words(words: &[&str]) -> Vec<String> {
    words.iter().map(|&word| word.to_owned()).collect()
}

#[cfg(test)]
mod tests {
    use super::super::screens::tests::screen;
    use super::*;

    fn sounds() -> Vec<Input> {
        let input = |title, url: &str| Input {
            title,
            url: url.into(),
        };
        vec![
            input("микрофон", "unix:///a"),
            input("собеседники", "unix:///b"),
        ]
    }

    fn line(screens: &[(Screen, Grab)], sounds: &[Input], has_mix: bool) -> String {
        let settings = Settings {
            mix: has_mix,
            ..Settings::default()
        };
        arguments(&settings, &words(&["-q"]), screens, sounds).join(" ")
    }

    #[test]
    fn screens_of_each_system() {
        let one = |grab: Grab| line(&[(screen("1", 1921, 1080, -5, 7), grab)], &[], true);
        let x11 = one(Grab::X11(":0".into()));
        let expected = "-q -f x11grab -framerate 15 -video_size 1920x1080 -i :0+-5,7 -map 0:v";
        assert!(x11.contains(expected), "{x11}");
        assert!(
            x11.contains("-metadata:s:v:0 title=1") && !x11.contains("-c:a"),
            "{x11}"
        );
        // кодировщик не держит кадров: иначе при остановке теряется конец разговора (#254)
        assert!(x11.contains("-tune zerolatency"), "{x11}");
        let gdi = one(Grab::Gdi);
        assert!(
            gdi.contains("-offset_x -5 -offset_y 7 -video_size 1920x1080 -i desktop"),
            "{gdi}"
        );
        let mac = one(Grab::AvFoundation);
        assert!(mac.contains("-i Capture screen 1:none"), "{mac}");
    }

    #[test]
    fn crop_and_mix_share_one_graph() {
        let channel = || Grab::Channel("/tmp/s.y4m".into());
        let screens = [
            (screen("экран 1", 1366, 767, 0, 0), channel()),
            (screen("экран 2", 1920, 1080, 0, 0), channel()),
        ];
        let line = line(&screens, &sounds(), true);
        let graph =
            "-filter_complex [0:v]crop=1366:766:0:0[v0];[2:a][3:a]amix=inputs=2:normalize=0[all]";
        assert!(line.contains(graph), "{line}");
        assert_eq!(line.matches("-filter_complex").count(), 1);
        assert!(
            line.contains("-map [v0] -map 1:v -map 2:a -map 3:a -map [all]"),
            "{line}"
        );
        assert!(line.contains("-metadata:s:a:2 title=вместе"), "{line}");
        assert!(
            line.contains("-probesize 32 -f f32le -ar 48000 -ch_layout mono -i unix:///b"),
            "{line}"
        );
    }

    #[test]
    fn mix_only_of_two() {
        let screens = [(screen("0", 100, 100, 0, 0), Grab::Gdi)];
        assert!(!line(&screens, &sounds(), false).contains("amix"));
        assert!(!line(&screens, &sounds()[..1], true).contains("amix"));
    }

    /// Код выхода подменного ffmpeg, который на просьбу остановиться делает on_interrupt.
    #[cfg(unix)]
    fn code_when_stopped(name: &str, on_interrupt: &str) -> i32 {
        let folder = crate::disk::tests::temp_dir(name);
        let script = folder.join("ffmpeg");
        let ready = folder.join("ready");
        let text = format!("trap '{on_interrupt}' INT\n: > \"$1\"\nwhile :; do sleep 0.05; done\n");
        std::fs::write(&script, text).unwrap();
        let line = [
            "/bin/sh".to_owned(),
            script.display().to_string(),
            ready.display().to_string(),
        ];
        let mut command = process::command(&line).unwrap();
        process::detach(&mut command);
        let mut ffmpeg = Ffmpeg::spawn(command).unwrap();
        ffmpeg.patience = Duration::from_millis(300);
        let code = ffmpeg.wait(|| ready.exists(), Vec::new());
        std::fs::remove_dir_all(folder).unwrap();
        code
    }

    #[cfg(unix)]
    #[test]
    fn asked_to_stop_as_by_ctrl_c() {
        assert_eq!(code_when_stopped("ffmpeg", "exit 7"), 7);
    }

    #[cfg(unix)]
    #[test]
    fn stuck_one_is_killed() {
        let killed = code_when_stopped("ffmpeg-stuck", ":");
        assert!(![0, 7].contains(&killed), "{killed}");
    }
}
