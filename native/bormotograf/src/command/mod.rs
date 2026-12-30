//! Команды bormo (#236). Разбор ключей - cli/mod.rs, команды, которые ещё на Python, -
//! cli/python.rs.

mod check;
mod devices;
pub mod failure;
pub mod notice;
mod output;
mod phrases;
mod say;

use std::process::ExitCode;

use serde_json::Value;

use crate::client::{self, shared};
use crate::entry::Entry;
use crate::terminal::{self, print};

pub use phrases::exit_when_stopped;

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
