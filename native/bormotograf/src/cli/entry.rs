//! Кто запустил помощника командой bormo: версия, программа и Python для команд, которые
//! ещё не перенесены (#236).
//!
//! Точка входа bormo (src/bormotograf/cli.py) кладёт это в переменную BORMO_ENTRY.

use std::path::PathBuf;
use std::process::ExitCode;

use serde::Deserialize;
use serde_json::json;

use super::parse::{Call, Values};

const VARIABLE: &str = "BORMO_ENTRY";
const ASR: &str = "BORMO_ASR";
const HANDLERS: &str = "bormotograf.handlers";

#[derive(Deserialize)]
pub struct Entry {
    /// Версия bormo.
    pub version: String,
    /// Программа bormo, которую запустил пользователь.
    pub program: PathBuf,
    /// Python с пакетом bormotograf.
    python: PathBuf,
    /// Процесс точки входа: в Windows команда живёт не дольше него.
    #[cfg_attr(not(windows), allow(dead_code))]
    pid: Option<u32>,
}

impl Entry {
    pub fn load() -> Result<Self, String> {
        let text = std::env::var(VARIABLE)
            .map_err(|_| format!("помощника запускает команда bormo: нет {VARIABLE}"))?;
        let entry: Self = serde_json::from_str(&text).map_err(|e| format!("{VARIABLE}: {e}"))?;
        #[cfg(windows)]
        if let Some(pid) = entry.pid {
            super::leash::exit_with(pid);
        }
        Ok(entry)
    }

    /// Выполнить команду на Python; в Linux и macOS - вместо этого процесса.
    pub fn hand_over(&self, call: &Call) -> Result<ExitCode, String> {
        let request = json!({"values": call.values, "recorded": call.recorded});
        let mut python = std::process::Command::new(&self.python);
        // -P - без текущего каталога в поиске модулей
        python
            .args(["-P", "-m", HANDLERS, call.command.name])
            .arg(request.to_string())
            .env_remove(VARIABLE);
        if let Some(asr) = chosen_model(&call.values) {
            python.env(ASR, asr);
        }
        run(&mut python).map_err(|e| format!("{}: {e}", self.python.display()))
    }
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
    super::terminal::leave_interrupt_to_child();
    let mut child = python.spawn()?;
    let _leash = super::leash::hold(&child); // не вышло - команда работает и без этого
    let code = child.wait()?.code().unwrap_or(1);
    // код завершения Windows - 32 бита: аварийный (0xC0000005) не должен стать нулём
    std::process::exit(code)
}
