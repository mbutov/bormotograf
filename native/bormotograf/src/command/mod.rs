//! Команды bormo (#236). Разбор ключей - cli/mod.rs, команды, которые ещё на Python, -
//! cli/python.rs.

pub mod agents;
mod check;
mod devices;
pub mod failure;
pub mod notice;
mod output;
pub mod people;
mod phrases;
pub mod record;
mod report;
mod said;
mod say;
mod setup;
mod stop;
mod transcribe;
pub mod update;

use std::process::ExitCode;

use serde_json::Value;

use crate::client::{self, shared};
use crate::entry::Entry;
use crate::terminal::{self, print};

pub use phrases::exit_when_stopped;
pub use transcribe::leave_nothing_when_stopped;

/// Значения ключей команды.
#[derive(Clone, Copy)]
pub struct Options<'a>(pub &'a serde_json::Map<String, Value>);

impl<'a> Options<'a> {
    fn text(self, name: &str) -> Option<&'a str> {
        self.0.get(name)?.as_str().filter(|text| !text.is_empty())
    }

    fn number(self, name: &str) -> Option<f64> {
        self.0.get(name)?.as_f64()
    }

    /// Слова или значения ключа, у которого их несколько.
    fn words(self, name: &str) -> Vec<&'a str> {
        let words = self.0.get(name).and_then(Value::as_array);
        words
            .into_iter()
            .flatten()
            .flat_map(Value::as_str)
            .collect()
    }

    fn is_given(self, name: &str) -> bool {
        self.0.get(name).is_some_and(|value| !value.is_null())
    }

    fn is_set(self, name: &str) -> bool {
        self.0.get(name) == Some(&Value::Bool(true))
    }

    /// Модель распознавания: ключ, а без него - BORMO_ASR.
    fn asr(self) -> Option<String> {
        let common = || {
            std::env::var("BORMO_ASR")
                .ok()
                .filter(|name| !name.is_empty())
        };
        self.text("asr").map(str::to_owned).or_else(common)
    }
}

/// Выполнить команду; None - она ещё на Python.
pub fn run(
    entry: &'static Entry,
    name: &str,
    options: Options,
) -> Option<Result<ExitCode, String>> {
    let done = |result: Result<(), String>| result.map(|()| ExitCode::SUCCESS);
    Some(match name {
        "say" => done(say::run(entry, options)),
        "chat" => done(phrases::chat(entry, options)),
        "live" => done(phrases::live(entry, options)),
        "devices" => done(devices::run(options)),
        "check" => done(check::run(entry, options)),
        "serve" => serve(entry, options),
        "record" => record::run(entry, options),
        "stop" => done(stop::run()),
        "transcribe" => done(transcribe::run(entry, options)),
        "speakers" => done(people::show(options)),
        "name" => done(people::name(options)),
        "voices" => done(people::voices(entry, options)),
        "setup" => done(setup::run(entry, options)),
        "report" => done(report::run(entry, options)),
        "update" => update::run(entry, options),
        "agents" => {
            agents::run(entry, options);
            Ok(ExitCode::SUCCESS)
        }
        _ => return None,
    })
}

fn serve(entry: &Entry, options: Options) -> Result<ExitCode, String> {
    let idle = options.number("idle");
    if options.is_set("stop") {
        return Ok(match shared::stop(false) {
            true => ExitCode::SUCCESS,
            false => ExitCode::FAILURE,
        });
    }
    if options.is_set("status") {
        let status = client::status();
        let code = match status {
            Ok(_) => ExitCode::SUCCESS,
            Err(_) => ExitCode::FAILURE,
        };
        print(&(status.unwrap_or_else(|absent| absent) + "\n"));
        return Ok(code);
    }
    if options.is_set("foreground") {
        return client::foreground(entry, idle);
    }
    client::start(entry, idle)
}

/// Предупреждение агенту в stderr.
fn warn(text: &str) {
    terminal::note(&format!("# {text}"));
}
