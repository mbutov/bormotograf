//! bormo-native - нативный помощник bormotograf: то, что требует API системы (#104).
//!
//! Каждая возможность - своя команда. Python bormotograf запускает помощника и
//! читает результат из stdout; у `tap` это звук: float32 little-endian,
//! моно, с частотой --rate. Сообщения - в stderr. Помощник работает, пока открыт
//! stdin: запустивший процесс пропал или закрыл его - помощник заканчивает работу.
//!
//! Команды:
//!
//! * `bormo-native --version`
//! * `bormo-native supports tap` - код 0, если в этой системе есть захват звука выхода
//! * `bormo-native tap [--rate N] [--exclude-pid PID]...` - звук выхода
//!   (macOS 14.2+: Core Audio process tap, без BlackHole)
//! * `bormo-native host -- КОМАНДА...` - macOS: запустить команду от имени
//!   Бормотограф.app, чтобы разрешения получало оно, а не терминал (#110);
//!   код выхода - команды

#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // захват в stdout пока есть только в macOS
mod stream;

#[cfg(target_os = "macos")]
mod macos;
#[cfg(target_os = "macos")]
use macos as system;

#[cfg(not(target_os = "macos"))]
mod other;
#[cfg(not(target_os = "macos"))]
use other as system;

use std::process::ExitCode;

/// Параметры захвата звука выхода.
pub struct TapOptions {
    /// Частота звука в stdout; None - как у устройства.
    pub rate: Option<u32>,
    /// Процессы, чей звук не брать (pid).
    pub exclude: Vec<i32>,
}

const USAGE: &str = "использование: bormo-native --version | supports tap | tap [--rate N] [--exclude-pid PID]... | host -- КОМАНДА...";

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

fn run(args: &[String]) -> Result<(), String> {
    match args.first().map(String::as_str) {
        Some("--version" | "version") => {
            println!("bormo-native {}", env!("CARGO_PKG_VERSION"));
            Ok(())
        }
        Some("supports") => match args.get(1).map(String::as_str) {
            Some("tap") if system::tap_supported() => Ok(()),
            Some("tap") => Err(String::new()),
            _ => Err(USAGE.into()),
        },
        Some("tap") => system::tap(&parse_tap(&args[1..])?),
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
    if args.first().map(String::as_str) == Some("host") {
        return match host_command(&args[1..]).and_then(system::host) {
            Ok(code) => ExitCode::from(u8::try_from(code).unwrap_or(1)),
            Err(message) => {
                eprintln!("bormo-native: {message}");
                ExitCode::FAILURE
            }
        };
    }
    match run(&args) {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            if !message.is_empty() {
                eprintln!("bormo-native: {message}");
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
    fn host_needs_separator() {
        assert_eq!(
            host_command(&args(&["--", "ffmpeg", "-i", "x"])).unwrap(),
            &args(&["ffmpeg", "-i", "x"])[..]
        );
        assert!(host_command(&args(&["ffmpeg"])).is_err());
        assert!(host_command(&args(&[])).is_err());
    }
}
