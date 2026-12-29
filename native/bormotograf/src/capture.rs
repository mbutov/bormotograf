//! `capture`: захват одного источника в журнал (journal.rs) для фонового процесса
//! bormo (#235).
//!
//! `bormotograf capture --journal КАТАЛОГ --name ИМЯ ИСТОЧНИК`, источник:
//!
//! * `mic --rate N ...` - вход или звук выхода, параметры - как у команды `mic`
//!   (кроме `--aec`);
//! * `tap --rate N ...` - звук выхода в macOS, параметры - как у команды `tap`;
//! * `remote --rate N --source-rate N --host МАШИНА -- КОМАНДА...` - звук другой
//!   машины: команда - ssh с `listen` там.
//!
//! Имя устройства знает bormo: он его и выбирал. Процесс нарочно маленький,
//! моделей и распознавания в нём нет: рабочий процесс bormo упадёт - звук
//! пишется дальше. Причину отказа устройства захват пишет в журнал.

use std::path::PathBuf;

use crate::journal::Journal;
use crate::remote::{self, Remote};
use crate::{MicOptions, TapOptions, USAGE, capture_mic, number, parse_mic, parse_tap, system};

#[derive(Debug)]
enum Source {
    Mic(MicOptions),
    Tap(TapOptions),
    Remote(Remote),
}

#[derive(Debug)]
struct Options {
    journal: PathBuf,
    name: String,
    rate: u32,
    source: Source,
}

fn parse(args: &[String]) -> Result<Options, String> {
    let (mut journal, mut name) = (None, None);
    let mut at = 0;
    while let Some(arg) = args.get(at) {
        let value = args.get(at + 1);
        match arg.as_str() {
            "--journal" => journal = value.map(PathBuf::from),
            "--name" => name = value.cloned(),
            _ => break,
        }
        at += 2;
    }
    let (Some(journal), Some(name)) = (journal, name) else {
        return Err(format!("capture: нужны --journal и --name\n{USAGE}"));
    };
    let rest = args.get(at + 1..).unwrap_or_default();
    let (source, rate) = match args.get(at).map(String::as_str) {
        Some("mic") => {
            let options = parse_mic(rest)?;
            if options.aec {
                return Err("capture: микрофон - без --aec".into());
            }
            let rate = options.rate;
            (Source::Mic(options), rate)
        }
        Some("tap") => {
            let options = parse_tap(rest)?;
            let rate = options.rate;
            (Source::Tap(options), rate)
        }
        Some("remote") => {
            let (remote, rate) = parse_remote(rest)?;
            (Source::Remote(remote), Some(rate))
        }
        _ => {
            return Err(format!(
                "capture: нужен источник mic, tap или remote\n{USAGE}"
            ));
        }
    };
    Ok(Options {
        journal,
        name,
        rate: rate.ok_or("capture: нужно --rate N")?,
        source,
    })
}

fn parse_remote(args: &[String]) -> Result<(Remote, u32), String> {
    let (mut rate, mut source_rate, mut host) = (None, None, None);
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        match arg.as_str() {
            "--rate" => rate = Some(number::<u32>("--rate", rest.next())?),
            "--source-rate" => source_rate = Some(number::<u32>("--source-rate", rest.next())?),
            "--host" => host = rest.next().cloned(),
            "--" => break,
            other => return Err(format!("непонятный параметр {other:?}\n{USAGE}")),
        }
    }
    let command: Vec<String> = rest.cloned().collect();
    match (rate, source_rate, host) {
        (Some(rate), Some(source_rate), Some(host))
            if rate > 0 && source_rate > 0 && !command.is_empty() =>
        {
            let remote = Remote {
                host,
                source_rate,
                command,
            };
            Ok((remote, rate))
        }
        _ => Err(format!(
            "remote: нужны --rate, --source-rate, --host и команда после --\n{USAGE}"
        )),
    }
}

fn record(options: &Options, journal: &mut Journal) -> Result<(), String> {
    match &options.source {
        Source::Mic(source) => capture_mic(source, journal)
            .map_err(|e| format!("захват звука {} прервался: {e}", options.name)),
        Source::Tap(source) => {
            system::tap(source, journal).map_err(|e| format!("захват звука выхода прервался: {e}"))
        }
        Source::Remote(source) => remote::run(source, options.rate, journal)
            .map_err(|e| format!("захват звука по ssh с {} прервался: {e}", source.host)),
    }
}

pub fn run(args: &[String]) -> Result<(), String> {
    let options = parse(args)?;
    let mut journal = Journal::create(&options.journal, &options.name, options.rate)
        .map_err(|e| format!("журнал звука {}: {e}", options.journal.display()))?;
    let result = record(&options, &mut journal);
    // журнал перестал писаться: для захвата это конец работы, а причину знает только он
    let result = match journal.failure() {
        Some(failure) if result.is_ok() => Err(failure.to_owned()),
        _ => result,
    };
    journal.finish(result.as_ref().err().map(String::as_str));
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(line: &str) -> Vec<String> {
        line.split(' ').map(str::to_owned).collect()
    }

    #[test]
    fn sources() {
        let options = parse(&args(
            "--journal /tmp/j --name Гарнитура mic --device x --rate 48000 --loopback",
        ))
        .unwrap();
        assert_eq!(options.journal, PathBuf::from("/tmp/j"));
        assert_eq!((options.name.as_str(), options.rate), ("Гарнитура", 48000));
        assert!(matches!(options.source, Source::Mic(o) if o.loopback));
        let options = parse(&args("--journal j --name x tap --rate 16000")).unwrap();
        assert!(matches!(options.source, Source::Tap(_)));
        let options = parse(&args(
            "--journal j --name x remote --rate 48000 --source-rate 16000 --host u@h -- ssh u@h listen --rate 16000",
        ))
        .unwrap();
        let Source::Remote(remote) = options.source else {
            panic!("не remote");
        };
        assert_eq!(remote.command, args("ssh u@h listen --rate 16000"));
        assert_eq!((remote.host.as_str(), remote.source_rate), ("u@h", 16000));
    }

    #[test]
    fn wrong_options() {
        for line in [
            "mic --rate 48000",
            "--journal j mic --rate 48000",
            "--journal j --name x",
            "--journal j --name x mic",
            "--journal j --name x mic --rate 48000 --aec",
            "--journal j --name x remote --rate 48000 --host h -- ssh",
            "--journal j --name x remote --rate 48000 --source-rate 16000 --host h --",
            "--journal j --name x screen",
        ] {
            assert!(parse(&args(line)).is_err(), "{line}");
        }
    }
}
