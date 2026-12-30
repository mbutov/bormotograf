//! bormotograf - нативный помощник Бормотографа (пакет bormotograf-native): то, что требует API системы (#104).
//!
//! Каждая возможность - своя команда. bormo (Python) запускает помощника и
//! читает результат из stdout; у `tap` это звук: float32 little-endian,
//! моно, с частотой --rate. Сообщения - в stderr. Помощник работает, пока открыт
//! stdin: запустивший процесс пропал или закрыл его - помощник заканчивает работу.
//!
//! Под именем `bormo` помощник - сама команда bormo: разбор ключей и справка - cli/mod.rs (#236).
//!
//! Команды помощника:
//!
//! * `bormotograf --version`
//! * `bormotograf supports tap|screen|mic|aec|devices|play|listen` - код 0, если в этой
//!   системе есть захват звука выхода (process tap), экрана, микрофона,
//!   микрофона с подавителем эха, перечень устройств, воспроизведение кусками
//!   (play) и захват с отметками времени (listen)
//! * `bormotograf devices` - выходы и входы звука, JSON (devices.rs, #232)
//! * `bormotograf device speaker|mic|loopback [ЧАСТЬ]` - какое из них взять (choose.rs, #235)
//! * `bormotograf answer --rate N --samples N ...` - сыграть ответ агента здесь или по ssh, с
//!   отметками для отсева его эха (answer/mod.rs, #235)
//! * `bormotograf input muted|mute|unmute|volume|follow|restore ...` - выключатель и громкость
//!   микрофона (microphone/mod.rs, #235)
//! * `bormotograf deliver МАШИНА` - помощник на другой машине для `--ssh` (deliver.rs, #235)
//! * `bormotograf tap [--rate N] [--exclude-pid PID]...` - звук выхода
//!   (macOS 14.2+: Core Audio process tap, без BlackHole)
//! * `bormotograf mic [--device ID] [--rate N] [--loopback [--follow-default]] [--raw] [--aec [--speaker ID]]` -
//!   вход звука в stdout, как `tap`, непрерывно; id - из `devices`.
//!   `--loopback` - Windows: id - выход, писать то, что на нём играет (в Linux
//!   монитор выхода - обычный вход); `--raw` - Windows: микрофон без обработки
//!   драйвера; `--aec` - Windows: с системным подавителем эха, образец - всё,
//!   что играет на выходе --speaker
//! * `bormotograf capture --journal КАТАЛОГ --name ИМЯ mic|tap|remote ...` - то же, но в
//!   журнал фонового процесса bormo, формат - в journal.rs, источники - в capture.rs (#235)
//! * `bormotograf ear --journal КАТАЛОГ ...` - звук этого журнала фразами: без эха, с
//!   отметками времени; команды - в stdin, фразы - в stdout (ear/mod.rs, #235)
//! * `bormotograf serve --version ВЕРСИЯ ...` - фоновый процесс bormo: загруженные модели,
//!   очередь ответов, фразы с микрофона и выхода (serve/mod.rs, #235)
//! * `bormotograf supervise --home КАТАЛОГ --journals КАТАЛОГ -- КОМАНДА...` - сторож
//!   фонового процесса bormo: запускает и перезапускает рабочий процесс (команду), держит
//!   захваты звука (supervise/mod.rs, #235)
//! * `bormotograf screen [--display N] [--size ШxВ] [--fps N] [--crf N] [--no-cursor]` -
//!   экран, кадры H.264 с отметкой времени (macOS 12.3+: ScreenCaptureKit, формат - в
//!   macos/blocks.rs)
//! * `bormotograf play --rate N [--device ID]` - звук кусками из stdin в выход:
//!   ответ bormo и на этой машине, и с другой (`--ssh`), формат - в play.rs
//! * `bormotograf listen --rate N [--output]` - Linux: микрофон (с --output -
//!   звук выхода) для bormo на другой машине: блоки с отметкой времени этой
//!   машины, формат - в listen.rs (#224)
//! * `bormotograf speakable --engine piper|silero` - текст из stdin словами, как его
//!   прочитает голос: числа, даты, сокращения, латиница - в text/mod.rs (#233)
//! * `bormotograf synth --library ФАЙЛ --model ФАЙЛ ...` - синтез голосом Piper: запросы -
//!   в stdin, звук - в stdout, библиотека sherpa-onnx - отдельный файл, в voice/synth.rs (#233)
//! * `bormotograf recognize --library ФАЙЛ --encoder ФАЙЛ ...` - слова фраз и файлов: звук
//!   или имя файла - в stdin, текст - в stdout, в voice/recognize.rs (#234, #235)
//! * `bormotograf voiceprint --library ФАЙЛ --model ФАЙЛ` - отпечатки голоса фраз из stdin,
//!   в voice/voiceprint.rs (#234)
//! * `bormotograf echo` - микрофон без звука динамиков: оба - в stdin, в voice/echo.rs (#234)
//! * `bormotograf model ЧТО [ИМЯ]` - файлы модели, недостающее - скачать, в models/mod.rs (#235)
//! * `bormotograf daemon connect|stop|status` - фоновый процесс для команд на Python, в client/mod.rs (#236)
//! * `bormotograf launch -- КОМАНДА...` - запустить отдельно от этого процесса: так команда
//!   запускает фоновый процесс, в client/launch.rs (#271)
//! * `bormotograf app` - macOS: программа приложения Бормотограф.app, собрав его, если нужно
//! * `bormotograf latest` - узнать последнюю версию bormo, в command/notice.rs (#236)
//! * `bormotograf transcript ФАЙЛ` - расшифровка ли это, для MCP-сервера, в command/people.rs (#236)
//! * `bormotograf silero PYTHON ПАКЕТЫ` - поставить и скачать всё для голосов Silero, в silero.rs (#236)
//! * `bormotograf failure КОМАНДА` - записать ошибку команды на Python, в command/failure.rs (#236)
//! * `bormotograf install РАБОТА` - Windows: поставить новую версию после выхода `bormo update`,
//!   в command/update/install.rs (#236)
//! * `bormotograf fetch --url URL --to ФАЙЛ` - скачать файл, в fetch/mod.rs (#235)
//! * `bormotograf host -- КОМАНДА...` - macOS: запустить команду от имени
//!   Бормотограф.app, чтобы разрешения получало оно, а не терминал (#110);
//!   код выхода - команды
//!
//! `BORMOTOGRAF_FAKE_DEVICES=КАТАЛОГ` - подменённые устройства для тестов
//! (fake.rs): `devices`, `mic` и `play` работают с файлами, а не со звуком.

mod answer;
mod capture;
mod choose;
mod cli;
mod client;
mod clock;
mod command;
mod config;
mod connection;
mod deliver;
mod devices;
mod disk;
mod ear;
mod entry;
mod fake;
mod fetch;
mod journal;
mod models;
mod own;
mod personal;
mod platform;
mod process;
mod processes;
mod programs;
mod remote;
mod serve;
mod silero;
mod speakers;
mod ssh;
mod stream;
mod supervise;
mod terminal;
mod uv;
mod version;

#[cfg_attr(not(target_os = "linux"), allow(dead_code))] // listen - только в Linux
mod listen;
mod microphone;
mod play;
#[cfg(target_os = "linux")]
mod pulse;

mod files;
mod text;
mod voice;

#[cfg(target_os = "macos")]
mod macos;
#[cfg(target_os = "macos")]
use macos as system;

#[cfg(not(target_os = "macos"))]
mod other;

#[cfg(target_os = "linux")]
mod linux;
#[cfg(target_os = "linux")]
use linux as system;

#[cfg(windows)]
mod win;
#[cfg(windows)]
use win as system;

use std::process::ExitCode;

/// Параметры захвата звука выхода.
#[derive(Debug)]
pub struct TapOptions {
    /// Частота звука в stdout; None - как у устройства.
    pub rate: Option<u32>,
    /// Процессы, чей звук не брать (pid).
    pub exclude: Vec<i32>,
}

/// Параметры захвата входа.
#[derive(Clone, Debug)]
pub struct MicOptions {
    /// Устройство - id из `devices`; None - вход по умолчанию.
    pub device: Option<String>,
    /// Частота звука в stdout; None - как у устройства.
    pub rate: Option<u32>,
    /// Windows: device - выход, писать то, что на нём играет.
    pub loopback: bool,
    /// Linux, с loopback: device - выход по умолчанию; сменился он - писать звук нового (#247).
    pub follow_default: bool,
    /// Windows: микрофон в режиме RAW, без обработки драйвера.
    pub raw: bool,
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
    /// Ширина и высота картинки; None - как у экрана.
    pub size: Option<(usize, usize)>,
    /// Качество, как crf у x264: меньше - лучше и больше кадры.
    pub crf: u32,
}

const USAGE: &str = "использование: bormotograf --version | supports tap|screen|mic|aec|devices|play|listen | devices | device speaker|mic|loopback [ЧАСТЬ] | answer --rate N --samples N [--speaker ЧАСТЬ | --ssh МАШИНА --helper ПУТЬ] [--marked] [--mute-mic [--mic ЧАСТЬ]] [--patience С] | input muted [ID] | input mute|unmute ID | input volume [ID [ДОЛЯ]] | input follow [--mic ЧАСТЬ | --ssh МАШИНА --helper ПУТЬ] [--period С] | input restore | deliver МАШИНА | play --rate N [--device ID] | listen --rate N [--output] | tap [--rate N] [--exclude-pid PID]... | mic [--device ID] [--rate N] [--loopback [--follow-default]] [--raw] [--aec [--speaker ID]] | screen [--display N] [--size ШxВ] [--fps N] [--crf N] [--no-cursor] | capture --journal КАТАЛОГ --name ИМЯ mic|tap|remote ПАРАМЕТРЫ... | ear --journal КАТАЛОГ [--position N] [--gain 1] [--typing 1] [--silent-s N] | serve --version ВЕРСИЯ --library ФАЙЛ --silero КОМАНДА [--packages КАТАЛОГ] --journals КАТАЛОГ --idle МИН | supervise --home КАТАЛОГ --journals КАТАЛОГ -- КОМАНДА... | speakable --engine piper|silero | synth --library ФАЙЛ --model ФАЙЛ --tokens ФАЙЛ --espeak КАТАЛОГ [--noise X] [--noise-w X] [--length X] [--threads N] | recognize --library ФАЙЛ --encoder ФАЙЛ --decoder ФАЙЛ --joiner ФАЙЛ --tokens ФАЙЛ --vad ФАЙЛ [--threads N] | voiceprint --library ФАЙЛ --model ФАЙЛ [--threads N] | echo | daemon connect|stop|status [--quiet] | launch -- КОМАНДА... | app | latest | transcript ФАЙЛ | silero PYTHON ПАКЕТЫ | failure КОМАНДА | fetch --url URL --to ФАЙЛ [--sha256 СУММА] [--timeout С] | model [--timeout С] asr|voice|vad|speakers|stress|silero|list [ИМЯ] | host -- КОМАНДА...";

fn number<T: std::str::FromStr>(name: &str, value: Option<&String>) -> Result<T, String> {
    let value = value.ok_or_else(|| format!("{name}: нужно значение"))?;
    value
        .parse()
        .map_err(|_| format!("{name}: не число {value:?}"))
}

/// Случайная строка: ключ доступа, метка запуска.
fn random_hex(bytes: usize) -> Result<String, String> {
    let mut random = vec![0; bytes];
    getrandom::fill(&mut random).map_err(|e| format!("случайные числа: {e}"))?;
    Ok(random.iter().map(|b| format!("{b:02x}")).collect())
}

fn parse_mic(args: &[String]) -> Result<MicOptions, String> {
    let mut options = MicOptions {
        device: None,
        rate: None,
        loopback: false,
        follow_default: false,
        raw: false,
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
            "--loopback" => options.loopback = true,
            "--follow-default" => options.follow_default = true,
            "--raw" => options.raw = true,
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
    if options.follow_default && !options.loopback {
        return Err("--follow-default: только с --loopback".into());
    }
    if options.aec && (options.loopback || options.raw) {
        return Err("--aec - только у микрофона, без --loopback и --raw".into());
    }
    Ok(options)
}

fn parse_screen(args: &[String]) -> Result<ScreenOptions, String> {
    let mut options = ScreenOptions {
        display: 0,
        fps: 15,
        cursor: true,
        size: None,
        crf: 23,
    };
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        match arg.as_str() {
            "--display" => options.display = number("--display", rest.next())?,
            "--fps" => options.fps = number("--fps", rest.next())?,
            "--no-cursor" => options.cursor = false,
            "--size" => {
                let size: String = number("--size", rest.next())?;
                let (width, height) = size.split_once('x').unwrap_or_default();
                let side = |side: &str| {
                    side.parse()
                        .map_err(|_| format!("--size: {size:?}, нужно ШxВ"))
                };
                options.size = Some((side(width)?, side(height)?));
            }
            "--crf" => options.crf = number("--crf", rest.next())?,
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

/// Параметры `play`.
#[derive(Debug, PartialEq)]
struct PlayOptions {
    rate: u32,
    /// Выход - id из `devices`; None - выход по умолчанию.
    device: Option<String>,
}

fn parse_play(args: &[String]) -> Result<PlayOptions, String> {
    let mut rate = None;
    let mut device = None;
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        match arg.as_str() {
            "--rate" => rate = Some(number::<u32>("--rate", rest.next())?),
            "--device" => {
                device = Some(rest.next().cloned().ok_or("--device: нужно значение")?);
            }
            other => return Err(format!("непонятный параметр {other:?}\n{USAGE}")),
        }
    }
    match rate {
        Some(0) => Err("--rate: нужна частота больше нуля".into()),
        Some(rate) => Ok(PlayOptions { rate, device }),
        None => Err(format!("play: нужно --rate N\n{USAGE}")),
    }
}

fn parse_listen(args: &[String]) -> Result<(u32, bool), String> {
    let output = args.iter().any(|a| a == "--output");
    let rest: Vec<String> = args.iter().filter(|a| *a != "--output").cloned().collect();
    match parse_play(&rest)? {
        PlayOptions { rate, device: None } => Ok((rate, output)),
        PlayOptions {
            device: Some(_), ..
        } => Err("listen: устройство - только по умолчанию".into()),
    }
}

/// Микрофон или выход этой машины - в stdout блоками с отметкой времени (#224).
fn listen_here(rate: u32, output: bool) -> Result<(), String> {
    let mut source = system::listen_source(rate, output)?;
    let closed = stream::watch_stdin();
    listen::listen(
        source.as_mut(),
        &mut std::io::stdout().lock(),
        rate,
        &closed,
    )
}

/// Звук кусками из stdin - в выход этой машины (ответ bormo здесь или с другой машины).
fn play_here(options: &PlayOptions) -> Result<(), String> {
    let device = options.device.as_deref();
    let mut sink: Box<dyn play::Sink> = match fake::dir() {
        Some(dir) => Box::new(fake::FakeSink::open(&dir, options.rate, device)?),
        None => system::sink(options.rate, device)?,
    };
    let input = std::io::BufReader::new(std::io::stdin());
    play::play(input, &mut std::io::stdout(), sink.as_mut(), options.rate).map(|_| ())
}

/// Устройства этой машины или подменённые.
fn listed_devices() -> Result<devices::Devices, String> {
    match fake::dir() {
        Some(dir) => fake::devices(&dir),
        None => system::devices(),
    }
}

/// Вход этой машины (или подменённый) - в out: stdout или журнал.
fn capture_mic(options: &MicOptions, out: &mut dyn stream::Outlet) -> Result<(), String> {
    match fake::dir() {
        Some(dir) if !options.aec => fake::mic(&dir, options, out),
        _ => system::mic(options, out),
    }
}

/// Есть ли возможность в этой системе (с подменёнными устройствами - звук есть всегда).
fn supported(feature: &str) -> Option<bool> {
    let fake = fake::dir().is_some();
    Some(match feature {
        // подмена - без звуковой системы: process tap не нужен, loopback - вход из devices.json
        "tap" => !fake && system::tap_supported(),
        "screen" => system::screen_supported(),
        "mic" | "devices" => fake || system::MIC_SUPPORTED,
        "aec" => system::AEC_SUPPORTED,
        "play" => fake || system::PLAY_SUPPORTED,
        "listen" => system::LISTEN_SUPPORTED,
        _ => return None,
    })
}

fn run(args: &[String]) -> Result<(), String> {
    match args.first().map(String::as_str) {
        Some("--version" | "version") => {
            println!("bormotograf-native {}", env!("CARGO_PKG_VERSION"));
            Ok(())
        }
        Some("supports") => match args.get(1).map(String::as_str).and_then(supported) {
            Some(true) => Ok(()),
            Some(false) => Err(String::new()),
            None => Err(USAGE.into()),
        },
        Some("devices") => devices::print(&listed_devices()?),
        Some("device") => choose::run(&args[1..]),
        Some("answer") => answer::run(&args[1..]),
        Some("input") => microphone::run(&args[1..]),
        Some("deliver") => deliver::run(&args[1..]),
        Some("tap") => system::tap(&parse_tap(&args[1..])?, &mut stream::stdout()),
        Some("screen") => system::screen(&parse_screen(&args[1..])?),
        Some("mic") => capture_mic(&parse_mic(&args[1..])?, &mut stream::stdout()),
        Some("capture") => capture::run(&args[1..]),
        Some("ear") => ear::run(&args[1..]),
        Some("serve") => serve::run(&args[1..]),
        Some("supervise") => supervise::run(&args[1..]),
        Some("play") => play_here(&parse_play(&args[1..])?),
        Some("speakable") => text::run(&args[1..]),
        Some("synth") => voice::synth::run(&args[1..]),
        Some("recognize") => voice::recognize::run(&args[1..]),
        Some("voiceprint") => voice::voiceprint::run(&args[1..]),
        Some("echo") => voice::echo::run(&args[1..]),
        Some("daemon") => client::run(&args[1..]),
        Some("launch") => client::launch::launch(&args[1..]),
        Some("app") => {
            print_app();
            Ok(())
        }
        Some("latest") => command::notice::refresh(),
        Some("transcript") => command::people::check(&args[1..]),
        Some("silero") => silero::run(&args[1..]),
        Some("failure") => command::failure::run(&args[1..]),
        Some("fetch") => fetch::run(&args[1..]),
        Some("model") => models::run(&args[1..]),
        Some("listen") => {
            let (rate, output) = parse_listen(&args[1..])?;
            listen_here(rate, output)
        }
        _ => Err(USAGE.into()),
    }
}

/// Приложение, от имени которого работает команда `host`; нигде, кроме macOS, его нет.
fn print_app() {
    #[cfg(target_os = "macos")]
    if let Some(program) = macos::app::outside() {
        println!("{}", program.display());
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
    let mut words = Vec::new();
    for word in std::env::args_os() {
        match word.into_string() {
            Ok(word) => words.push(word),
            Err(word) => {
                eprintln!("помощник: не в UTF-8: {}", word.display());
                return ExitCode::FAILURE;
            }
        }
    }
    let args = words.split_off(1.min(words.len()));
    if words.first().is_some_and(|program| cli::is_called(program)) {
        return cli::run(&args);
    }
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
    #[cfg(windows)]
    if args.first().map(String::as_str) == Some("install") {
        return command::update::install::run(&args[1..]);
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
        let options =
            parse_mic(&args(&["--device", "{0.0.0}.{x}", "--loopback", "--raw"])).unwrap();
        assert!(options.loopback && options.raw && !options.aec);
        assert!(parse_mic(&args(&["--aec", "--loopback"])).is_err());
        assert!(parse_mic(&args(&["--loud"])).is_err());
        assert!(parse_mic(&args(&["--follow-default"])).is_err()); // следить - только за выходом
        assert!(
            parse_mic(&args(&["--loopback", "--follow-default"]))
                .unwrap()
                .follow_default
        );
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
        assert_eq!(
            parse_play(&args(&["--rate", "24000"])),
            Ok(PlayOptions {
                rate: 24000,
                device: None
            })
        );
        assert_eq!(
            parse_play(&args(&["--device", "hdmi", "--rate", "24000"])),
            Ok(PlayOptions {
                rate: 24000,
                device: Some("hdmi".into())
            })
        );
        assert!(parse_play(&args(&["--rate", "24000", "--device"])).is_err());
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
