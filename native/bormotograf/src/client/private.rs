//! Свой фоновый процесс команды: общего нет, он занят другой версией или его запретили
//! (BORMO_NO_SERVER). Живёт, пока открыт его stdin, то есть не дольше команды, даже снятой.

use std::io::{BufRead, BufReader, Read};
use std::process::{Child, ChildStdin, Stdio};
use std::time::Duration;

use super::call::Info;
use super::{launch, relay};
use crate::entry::Entry;
use crate::process::{self, Messages};

/// Столько ждать выхода процесса, когда команда закончилась.
const CLOSE: Duration = Duration::from_secs(5);
/// Адрес и ключ - короткая строка.
const ADDRESS_MAX: u64 = 4096;

pub struct Private {
    process: Child,
    stdin: Option<ChildStdin>,
    messages: Option<Messages>,
}

impl Private {
    pub fn start(entry: &Entry) -> Result<(Self, Info), String> {
        launch::ensure_home()?;
        let mut line = launch::worker(entry, None)?;
        line.push("--private".into());
        let mut command = launch::prepared(&launch::hosted(line))?;
        command.stdin(Stdio::piped()).stdout(Stdio::piped());
        let started = command.stderr(Stdio::piped()).spawn();
        let mut process = started.map_err(|e| format!("свой процесс команды: {e}"))?;
        let stderr = process.stderr.take();
        let mut private = Self {
            stdin: process.stdin.take(),
            // это журнал процесса, а не вывод команды: показать только загрузку моделей
            messages: stderr.map(|stderr| Messages::read(stderr, relay::shown)),
            process,
        };
        let mut address = String::new();
        if let Some(stdout) = private.process.stdout.take() {
            let _ = BufReader::new(stdout.take(ADDRESS_MAX)).read_line(&mut address);
        }
        match serde_json::from_str(&address) {
            Ok(info) => Ok((private, info)),
            Err(_) => Err(private.failure()),
        }
    }

    /// Почему процесс пропал.
    pub fn failure(&mut self) -> String {
        let code = match process::wait(&mut self.process, process::PIPE_WAIT) {
            Ok(Some(status)) => format!("код {}", process::code(status)),
            _ => return "свой процесс команды не отвечает".into(),
        };
        let reason = self.messages.as_ref().and_then(Messages::reason);
        format!("свой процесс команды пропал: {}", reason.unwrap_or(code))
    }
}

impl Drop for Private {
    fn drop(&mut self) {
        drop(self.stdin.take());
        if !matches!(process::wait(&mut self.process, CLOSE), Ok(Some(_))) {
            process::kill_tree(&mut self.process);
            let _ = self.process.wait();
        }
    }
}
