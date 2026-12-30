//! Команды bormo, которые ещё на Python (#236): src/bormotograf/handlers.py.

use std::process::ExitCode;

use serde_json::json;

use super::parse::{Call, Values};
use crate::entry::{Entry, VARIABLE};

const ASR: &str = "BORMO_ASR";
const HANDLERS: &str = "bormotograf.handlers";

/// Выполнить команду на Python; в Linux и macOS - вместо этого процесса.
pub fn hand_over(entry: &Entry, call: &Call) -> Result<ExitCode, String> {
    let request = json!({"values": call.values, "recorded": call.recorded});
    let mut python = std::process::Command::new(&entry.python);
    // -P - без текущего каталога в поиске модулей
    python
        .args(["-P", "-m", HANDLERS, call.command.name])
        .arg(request.to_string())
        .env_remove(VARIABLE);
    if let Some(asr) = chosen_model(&call.values) {
        python.env(ASR, asr);
    }
    run(&mut python).map_err(|e| format!("{}: {e}", entry.python.display()))
}

/// Модель, названная ключом --asr: её же берут процессы, запущенные командой.
fn chosen_model(values: &Values) -> Option<&str> {
    values.get("asr")?.as_str()
}

#[cfg(unix)]
fn run(python: &mut std::process::Command) -> std::io::Result<ExitCode> {
    use std::os::unix::process::CommandExt;
    Err(python.exec())
}

#[cfg(windows)]
fn run(python: &mut std::process::Command) -> std::io::Result<ExitCode> {
    crate::terminal::leave_interrupt_to_child();
    let mut child = python.spawn()?;
    let _leash = crate::win::leash::hold(&child); // не вышло - команда работает и без этого
    let code = child.wait()?.code().unwrap_or(1);
    // код завершения Windows - 32 бита: аварийный (0xC0000005) не должен стать нулём
    std::process::exit(code)
}
