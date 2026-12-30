//! Командная строка bormo: разбор ключей, справка, man и запуск команд (#236).
//!
//! Помощник, запущенный под именем `bormo`, - это сама команда bormo. Точка входа пакета
//! bormotograf (cli.py) только находит его и запускает. Команды, которые ещё на Python,
//! помощник запускает сам, с уже разобранными ключами (entry.rs).

mod commands;
mod entry;
mod help;
#[cfg(windows)]
mod leash;
mod man;
mod parse;
mod recorded;
mod rules;
mod table;
mod terminal;
mod wrap;

use std::path::Path;
use std::process::ExitCode;

use entry::Entry;
use parse::{Call, Refusal, Request};
use table::Command;
use terminal::print;

const NAME: &str = "bormo";
const DOCS: &str = "https://mbutov.github.io/bormotograf/";
const ISSUES: &str = "https://github.com/mbutov/bormotograf/issues";
const SUMMARY: &str = "распознавание и синтез русской речи на своём компьютере, без облака";
/// Ошибка в ключах, как принято у программ командной строки.
const WRONG_USAGE: u8 = 2;

/// Помощника запустили под именем bormo.
pub fn is_called(program: &str) -> bool {
    Path::new(program)
        .file_stem()
        .is_some_and(|name| name == NAME)
}

pub fn run(args: &[String]) -> ExitCode {
    let refusal = match parse::parse(args) {
        Ok(Request::Help(command)) => {
            show_help(command);
            return ExitCode::SUCCESS;
        }
        Ok(Request::Version) => return finish(version()),
        Ok(Request::Run(call)) => match checked(call) {
            Ok(call) => return finish(execute(&call)),
            Err(refusal) => refusal,
        },
        Err(refusal) => refusal,
    };
    refuse(&refusal)
}

fn finish(result: Result<ExitCode, String>) -> ExitCode {
    result.unwrap_or_else(|message| {
        eprintln!("{message}");
        ExitCode::FAILURE
    })
}

fn version() -> Result<ExitCode, String> {
    print(&format!("bormotograf {}\n", Entry::load()?.version));
    Ok(ExitCode::SUCCESS)
}

fn checked(mut call: Call) -> Result<Call, Refusal> {
    let variable = |name: &str| std::env::var(name).ok();
    let name = call.command.name;
    let is_topic_known = |topic: &str| commands::find(topic).is_some();
    let result = match call.values.get("topic").and_then(|topic| topic.as_str()) {
        Some(topic) if !is_topic_known(topic) => {
            return Err(Refusal {
                command: None,
                message: parse::unknown_command(topic),
            });
        }
        _ => rules::from_environment(&mut call.values, variable),
    };
    match result.and_then(|()| rules::check(name, &call.values)) {
        Ok(()) => Ok(call),
        Err(message) => Err(Refusal {
            command: Some(call.command),
            message,
        }),
    }
}

fn execute(call: &Call) -> Result<ExitCode, String> {
    match call.command.name {
        "help" => {
            show_help(call.values["topic"].as_str().and_then(commands::find));
            return Ok(ExitCode::SUCCESS);
        }
        "man" => {
            let is_source = call.values["roff"] == true;
            return man::show(&Entry::load()?.version, is_source).map(ExitCode::from);
        }
        _ => {}
    }
    let entry = Entry::load()?;
    if call.command.name != "mcp" {
        man::refresh(&entry.program, &entry.version);
    }
    entry.hand_over(call)
}

fn show_help(command: Option<&Command>) {
    let width = help::width(terminal::columns());
    print(&match command {
        Some(command) => help::command(command, width),
        None => help::general(width),
    });
}

/// Строка "использование" и причина - в stderr.
fn refuse(refusal: &Refusal) -> ExitCode {
    let width = help::width(terminal::columns());
    let (usage, program) = match refusal.command {
        Some(command) => (
            help::usage(command, width),
            format!("{NAME} {}", command.name),
        ),
        None => (help::general_usage(), NAME.into()),
    };
    eprintln!("{usage}\n{program}: ошибка: {}", refusal.message);
    ExitCode::from(WRONG_USAGE)
}
