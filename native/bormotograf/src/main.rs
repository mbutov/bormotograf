//! bormotograf - нативный помощник Бормотографа (пакет bormotograf-native): то, что требует API системы (#104).
//!
//! Каждая возможность - своя команда. bormo (Python) запускает помощника и
//! читает результат из stdout; у `tap` это звук: float32 little-endian,
//! моно, с частотой --rate. Сообщения - в stderr. Помощник работает, пока открыт
//! stdin: запустивший процесс пропал или закрыл его - помощник заканчивает работу.
//!
//! Команды:
//!
//! * `bormotograf --version`
//! * `bormotograf supports tap|screen|mic|aec|play|listen` - код 0, если в этой системе есть
//!   захват звука выхода, экрана, микрофона, микрофона с подавителем эха или
//!   воспроизведение кусками (play) и захват с отметками времени (listen)
//! * `bormotograf tap [--rate N] [--exclude-pid PID]...` - звук выхода
//!   (macOS 14.2+: Core Audio process tap, без BlackHole)
//! * `bormotograf mic [--device ID] [--rate N] [--aec [--speaker ID]]` -
//!   микрофон, как `tap` (macOS: вход Core Audio, id - AudioObjectID, как у
//!   soundcard); `--aec` - Windows: с системным подавителем эха, образец - всё,
//!   что играет на выходе --speaker (id конечных точек, как у soundcard)
//! * `bormotograf screen [--display N] [--fps N] [--no-cursor]` - экран, кадры
//!   NV12 с отметкой времени (macOS 12.3+: ScreenCaptureKit, формат - в
//!   macos/screen.rs)
//! * `bormotograf play --rate N` - Linux: ответ bormo с другой машины (`--ssh`):
//!   звук кусками из stdin, формат - в play.rs (#224)
//! * `bormotograf listen --rate N [--output]` - Linux: микрофон (с --output -
//!   звук выхода) для bormo на другой машине: блоки с отметкой времени этой
//!   машины, формат - в listen.rs (#224)
//! * `bormotograf host -- КОМАНДА...` - macOS: запустить команду от имени
//!   Бормотограф.app, чтобы разрешения получало оно, а не терминал (#110);
//!   код выхода - команды

#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // в Linux из него - только watch_stdin
mod stream;

#[cfg_attr(not(target_os = "linux"), allow(dead_code))] // listen и play пока только в Linux
mod listen;
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
mod play;
#[cfg(target_os = "linux")]
mod pulse;

mod files;

#[cfg(target_os = "macos")]
mod macos;
#[cfg(target_os = "macos")]
use macos as system;

#[cfg(not(target_os = "macos"))]
mod other;
#[cfg(not(any(target_os = "macos", windows)))]
use other as system;

#[cfg(windows)]
mod win;
#[cfg(windows)]
use win as system;

use std::process::ExitCode;

/// Параметры захвата звука выхода.
pub struct TapOptions {
    /// Частота звука в stdout; None - как у устройства.
    pub rate: Option<u32>,
    /// Процессы, чей звук не брать (pid).
    pub exclude: Vec<i32>,
}

/// Параметры захвата микрофона.
pub struct MicOptions {
    /// Устройство (в macOS - AudioObjectID, в Windows - id конечной точки); None - вход по умолчанию.
    pub device: Option<String>,
    /// Частота звука в stdout; None - как у устройства.
    pub rate: Option<u32>,
    /// С системным подавителем эха (Windows).
    pub aec: bool,
    /// Выход, чей звук вычитать (с --aec); None - выход по умолчанию.
    pub speaker: Option<String>,
}

/// Параметры записи экрана.
pub struct ScreenOptions {
    /// Номер экрана в списке активных (0 - основной).
    pub display: usize,
    /// Не больше стольких кадров в секунду.
    pub fps: u32,
    pub cursor: bool,
}

const USAGE: &str = "использование: bormotograf --version | supports tap|screen|mic|aec|play|listen | play --rate N | listen --rate N [--output] | tap [--rate N] [--exclude-pid PID]... | mic [--device ID] [--rate N] [--aec [--speaker ID]] | screen [--display N] [--fps N] [--no-cursor] | host -- КОМАНДА...";

fn number<T: std::str::FromStr>(name: &str, value: Option<&String>) -> Result<T, String> {
    let value = value.ok_or_else(|| format!("{name}: нужно значение"))?;
    value
        .parse()
        .map_err(|_| format!("{name}: не число {value:?}"))
}

fn parse_mic(args: &[String]) -> Result<MicOptions, String> {
    let mut options = MicOptions {
        device: None,
        rate: None,
        aec: false,
        speaker: None,
    };
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        let mut text = |name: &str| {
            rest.next()
                .cloned()
                .ok_or_else(|| format!("{name}: нужно значение"))
        };
        match arg.as_str() {
            "--device" => options.device = Some(text("--device")?),
            "--speaker" => options.speaker = Some(text("--speaker")?),
            "--aec" => options.aec = true,
            "--rate" => options.rate = Some(number("--rate", rest.next())?),
            other => return Err(format!("непонятный параметр {other:?}\n{USAGE}")),
        }
    }
    if options.rate == Some(0) {
        return Err("--rate: нужна частота больше нуля".into());
    }
    if options.speaker.is_some() && !options.aec {
        return Err("--speaker - только с --aec".into());
    }
    Ok(options)
}

fn parse_screen(args: &[String]) -> Result<ScreenOptions, String> {
    let mut options = ScreenOptions {
        display: 0,
        fps: 15,
        cursor: true,
    };
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        match arg.as_str() {
            "--display" => options.display = number("--display", rest.next())?,
            "--fps" => options.fps = number("--fps", rest.next())?,
            "--no-cursor" => options.cursor = false,
            other => return Err(format!("непонятный параметр {other:?}\n{USAGE}")),
        }
    }
    if !(1..=120).contains(&options.fps) {
        return Err("--fps: нужно от 1 до 120".into());
    }
    Ok(options)
}

fn parse_tap(args: &[String]) -> Result<TapOptions, String> {
    let mut options = TapOptions {
        rate: None,
        exclude: Vec::new(),
    };
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        let mut value = |name: &str| rest.next().ok_or_else(|| format!("{name}: нужно значение"));
        match arg.as_str() {
            "--rate" => {
                let rate = value("--rate")?;
                options.rate = Some(
                    rate.parse()
                        .map_err(|_| format!("--rate: не число {rate:?}"))?,
                );
            }
            "--exclude-pid" => {
                let pid = value("--exclude-pid")?;
                options.exclude.push(
                    pid.parse()
                        .map_err(|_| format!("--exclude-pid: не число {pid:?}"))?,
                );
            }
            other => return Err(format!("непонятный параметр {other:?}\n{USAGE}")),
        }
    }
    if options.rate == Some(0) {
        return Err("--rate: нужна частота больше нуля".into());
    }
    Ok(options)
}

fn parse_play(args: &[String]) -> Result<u32, String> {
    match args {
        [flag, value] if flag == "--rate" => match number("--rate", Some(value))? {
            0 => Err("--rate: нужна частота больше нуля".into()),
            rate => Ok(rate),
        },
        _ => Err(format!("play: нужно --rate N\n{USAGE}")),
    }
}

fn parse_listen(args: &[String]) -> Result<(u32, bool), String> {
    let output = args.iter().any(|a| a == "--output");
    let rest: Vec<String> = args.iter().filter(|a| *a != "--output").cloned().collect();
    Ok((parse_play(&rest)?, output))
}

/// Микрофон или выход этой машины - в stdout блоками с отметкой времени (#224).
#[cfg(target_os = "linux")]
fn listen_here(rate: u32, output: bool) -> Result<(), String> {
    let mut source = pulse::Pulse::record(rate, output)?;
    let closed = stream::watch_stdin();
    listen::listen(&mut source, &mut std::io::stdout().lock(), rate, &closed)
}

#[cfg(not(target_os = "linux"))]
fn listen_here(_rate: u32, _output: bool) -> Result<(), String> {
    Err("listen - пока только в Linux".into())
}

#[cfg(target_os = "linux")]
fn play_supported() -> bool {
    pulse::supported()
}

#[cfg(not(target_os = "linux"))]
fn play_supported() -> bool {
    false
}

/// Ответ bormo с другой машины: куски из stdin - в динамики этой (#224).
#[cfg(target_os = "linux")]
fn play_answer(rate: u32) -> Result<(), String> {
    let mut sink = pulse::Pulse::playback(rate)?;
    let input = std::io::BufReader::new(std::io::stdin());
    play::play(input, &mut std::io::stdout(), &mut sink, rate).map(|_| ())
}

#[cfg(not(target_os = "linux"))]
fn play_answer(_rate: u32) -> Result<(), String> {
    Err("play - пока только в Linux".into())
}

fn run(args: &[String]) -> Result<(), String> {
    match args.first().map(String::as_str) {
        Some("--version" | "version") => {
            println!("bormotograf-native {}", env!("CARGO_PKG_VERSION"));
            Ok(())
        }
        Some("supports") => match args.get(1).map(String::as_str) {
            Some("tap") if system::tap_supported() => Ok(()),
            Some("screen") if system::screen_supported() => Ok(()),
            Some("mic") if system::MIC_SUPPORTED => Ok(()),
            Some("aec") if system::AEC_SUPPORTED => Ok(()),
            Some("play" | "listen") if play_supported() => Ok(()),
            Some("tap" | "screen" | "mic" | "aec" | "play" | "listen") => Err(String::new()),
            _ => Err(USAGE.into()),
        },
        Some("tap") => system::tap(&parse_tap(&args[1..])?),
        Some("screen") => system::screen(&parse_screen(&args[1..])?),
        Some("mic") => system::mic(&parse_mic(&args[1..])?),
        Some("play") => play_answer(parse_play(&args[1..])?),
        Some("listen") => {
            let (rate, output) = parse_listen(&args[1..])?;
            listen_here(rate, output)
        }
        _ => Err(USAGE.into()),
    }
}

/// Команда после `host --`.
fn host_command(args: &[String]) -> Result<&[String], String> {
    match args.first().map(String::as_str) {
        Some("--") => Ok(&args[1..]),
        _ => Err(format!("host: нужно -- перед командой\n{USAGE}")),
    }
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if let Some(code) = files::run(&args) {
        return code;
    }
    if args.first().map(String::as_str) == Some("host") {
        return match host_command(&args[1..]).and_then(system::host) {
            Ok(code) => ExitCode::from(u8::try_from(code).unwrap_or(1)),
            Err(message) => {
                eprintln!("помощник: {message}");
                ExitCode::FAILURE
            }
        };
    }
    match run(&args) {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            if !message.is_empty() {
                eprintln!("помощник: {message}");
            }
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(list: &[&str]) -> Vec<String> {
        list.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn tap_options() {
        let options = parse_tap(&args(&[
            "--rate",
            "48000",
            "--exclude-pid",
            "12",
            "--exclude-pid",
            "34",
        ]))
        .unwrap();
        assert_eq!(options.rate, Some(48000));
        assert_eq!(options.exclude, vec![12, 34]);
        assert!(parse_tap(&args(&["--rate"])).is_err());
        assert!(parse_tap(&args(&["--rate", "0"])).is_err());
        assert!(parse_tap(&args(&["--loud"])).is_err());
    }

    #[test]
    fn mic_options() {
        let options = parse_mic(&args(&["--device", "98", "--rate", "48000"])).unwrap();
        assert_eq!(
            (options.device.as_deref(), options.rate, options.aec),
            (Some("98"), Some(48000), false)
        );
        let options = parse_mic(&args(&["--aec", "--speaker", "{0.0.0}.{x}"])).unwrap();
        assert_eq!(
            (options.device, options.aec, options.speaker.as_deref()),
            (None, true, Some("{0.0.0}.{x}"))
        );
        assert!(parse_mic(&args(&["--rate", "0"])).is_err());
        assert!(parse_mic(&args(&["--device"])).is_err());
        assert!(parse_mic(&args(&["--speaker", "x"])).is_err()); // выход - только с подавителем
        assert!(parse_mic(&args(&["--loud"])).is_err());
    }

    #[test]
    fn screen_options() {
        let options =
            parse_screen(&args(&["--display", "1", "--fps", "30", "--no-cursor"])).unwrap();
        assert_eq!(
            (options.display, options.fps, options.cursor),
            (1, 30, false)
        );
        let options = parse_screen(&args(&[])).unwrap();
        assert_eq!(
            (options.display, options.fps, options.cursor),
            (0, 15, true)
        );
        assert!(parse_screen(&args(&["--fps", "0"])).is_err());
        assert!(parse_screen(&args(&["--display"])).is_err());
        assert!(parse_screen(&args(&["--display", "x"])).is_err());
    }

    #[test]
    fn play_options() {
        assert_eq!(parse_play(&args(&["--rate", "24000"])), Ok(24000));
        assert!(parse_play(&args(&["--rate", "0"])).is_err());
        assert!(parse_play(&args(&[])).is_err());
        assert!(parse_play(&args(&["--rate", "x"])).is_err());
        assert_eq!(
            parse_listen(&args(&["--rate", "16000", "--output"])),
            Ok((16000, true))
        );
        assert_eq!(
            parse_listen(&args(&["--rate", "16000"])),
            Ok((16000, false))
        );
        assert!(parse_listen(&args(&["--output"])).is_err());
    }

    #[test]
    fn host_needs_separator() {
        assert_eq!(
            host_command(&args(&["--", "ffmpeg", "-i", "x"])).unwrap(),
            &args(&["ffmpeg", "-i", "x"])[..]
        );
        assert!(host_command(&args(&["ffmpeg"])).is_err());
        assert!(host_command(&args(&[])).is_err());
    }
}
