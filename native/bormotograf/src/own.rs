//! Свои команды помощника - отдельными процессами: зависшая звуковая система или испорченный файл
//! не роняют ни фоновый процесс, ни команду bormo.

use std::collections::BTreeMap;
use std::io::Read;
use std::process::Stdio;
use std::sync::{Mutex, OnceLock, PoisonError};
use std::time::Duration;

use serde_json::Value;

use crate::devices::Devices;
use crate::process;

/// Перечень устройств; дольше - звуковая система зависла.
const DEVICES: Duration = Duration::from_secs(15);

/// Команда этого же помощника.
pub fn line(args: &[&str]) -> Vec<String> {
    static PROGRAM: OnceLock<String> = OnceLock::new();
    // путь из командной строки: после обновления пакета current_exe в Linux - удалённый файл
    let program = PROGRAM.get_or_init(|| {
        let given = std::env::args().next().unwrap_or_default();
        match std::env::current_exe() {
            Ok(found) if !std::path::Path::new(&given).is_absolute() => found.display().to_string(),
            _ => given,
        }
    });
    let args = args.iter().map(|&arg| arg.to_owned());
    std::iter::once(program.clone()).chain(args).collect()
}

/// Ответ своей команды.
pub fn ask(args: &[&str]) -> Result<Value, String> {
    ask_line(&line(args))
}

/// Ответ команды строкой JSON; её сообщения идут в stderr этого процесса.
pub fn ask_line(line: &[String]) -> Result<Value, String> {
    let mut child = process::command(line)?
        .stdin(Stdio::piped()) // закроется - команда бросит работу
        .stdout(Stdio::piped())
        .spawn()
        .map_err(|e| format!("{}: {e}", line[0]))?;
    let mut text = Vec::new();
    if let Some(mut stdout) = child.stdout.take() {
        let _ = stdout.read_to_end(&mut text);
    }
    let status = child.wait().map_err(|e| e.to_string())?;
    let found: Value = serde_json::from_slice(&text).map_err(|_| {
        let code = process::code(status);
        format!(
            "команда {} вышла с кодом {code}",
            line.get(1).map_or("", String::as_str)
        )
    })?;
    match status.success() {
        true => Ok(found),
        false => Err(text_of(&found["failed"]).unwrap_or_default()),
    }
}

/// Устройства этой машины.
pub fn devices() -> Result<Devices, String> {
    let done = process::output(&line(&["devices"]), Vec::new(), DEVICES).map_err(sound_failure)?;
    match done.code {
        0 => serde_json::from_slice(&done.stdout).map_err(|e| e.to_string()),
        _ => Err(done.reason.trim_start_matches("помощник: ").to_owned()),
    }
}

fn sound_failure(reason: String) -> String {
    format!("звуковая система: {reason}")
}

/// Устройство, которое взять: ответ команды `device` (choose.rs).
pub fn device(kind: &str, part: Option<&str>) -> Result<Value, String> {
    let args: Vec<&str> = ["device", kind].into_iter().chain(part).collect();
    let done = process::output(&line(&args), Vec::new(), DEVICES).map_err(sound_failure)?;
    let found: Value = serde_json::from_slice(&done.stdout).map_err(|_| done.reason)?;
    match done.code {
        0 => Ok(found),
        _ => Err(text_of(&found["failed"]).unwrap_or_default()),
    }
}

/// Помощник на машине host, путь там: в первый раз проверить и, если надо, скопировать.
pub fn helper_on(host: &str) -> Result<String, String> {
    static KNOWN: Mutex<BTreeMap<String, String>> = Mutex::new(BTreeMap::new());
    let mut known = KNOWN.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some(path) = known.get(host) {
        return Ok(path.clone());
    }
    let path = text_of(&ask(&["deliver", host])?["helper"]).ok_or("нет помощника на той машине")?;
    known.insert(host.to_owned(), path.clone());
    Ok(path)
}

pub fn text_of(value: &Value) -> Option<String> {
    value.as_str().map(str::to_owned)
}
