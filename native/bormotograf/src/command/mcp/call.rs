//! Один вызов инструмента: его процесс `bormo ...`, отмена и уведомления о ходе.

use std::io::Write;
use std::process::{Child, Stdio};
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::{Duration, Instant};

use rmcp::RoleServer;
use rmcp::model::{ProgressNotificationParam, ProgressToken};
use rmcp::service::{Peer, RequestContext};
use tokio::runtime::Handle;
use tokio_util::sync::CancellationToken;

use crate::entry::Entry;
use crate::process;

/// Так часто клиент узнаёт, что работа идёт: с progressToken он продлевает ожидание.
const PROGRESS: Duration = Duration::from_secs(5);
/// Так часто смотреть, не закончился ли процесс и не отменён ли вызов.
const STEP: Duration = Duration::from_millis(20);
/// Столько последних строк stderr - причина отказа.
const REASON_LINES: usize = 10;

/// Почему инструмент не дал результата.
#[derive(Debug, PartialEq)]
pub enum Refusal {
    /// Вызов отменён: ответа не ждут.
    Cancelled,
    /// Ошибка, её текст получит агент.
    Failed(String),
}

impl From<String> for Refusal {
    fn from(reason: String) -> Self {
        Self::Failed(reason)
    }
}

impl From<&str> for Refusal {
    fn from(reason: &str) -> Self {
        Self::Failed(reason.to_owned())
    }
}

pub struct Call {
    stopped: CancellationToken,
    progress: Option<Progress>,
}

/// Куда сообщать о ходе.
struct Progress {
    token: ProgressToken,
    client: Peer<RoleServer>,
    runtime: Handle,
    sent: AtomicU32,
}

impl Call {
    /// Вызов по запросу клиента; из потока сервера.
    pub fn new(context: &RequestContext<RoleServer>, stopped: CancellationToken) -> Self {
        let token = context.meta.get_progress_token();
        let progress = token.map(|token| Progress {
            token,
            client: context.peer.clone(),
            runtime: Handle::current(),
            sent: AtomicU32::new(0),
        });
        Self { stopped, progress }
    }

    pub fn is_stopped(&self) -> bool {
        self.stopped.is_cancelled()
    }

    /// Сообщить о ходе, если клиент просил.
    pub fn report(&self, message: &str) {
        let Some(progress) = &self.progress else {
            return;
        };
        let sent = progress.sent.fetch_add(1, Ordering::Relaxed) + 1;
        let param = ProgressNotificationParam::new(progress.token.clone(), sent.into())
            .with_message(message);
        // клиент ушёл - это покажет закрытый stdin
        let _ = progress
            .runtime
            .block_on(progress.client.notify_progress(param));
    }

    /// Выполнить `bormo ...` до конца: stdout или конец stderr.
    ///
    /// limit - для команд, которые должны кончиться быстро: клиент продлевает ожидание по
    /// уведомлениям о ходе, а они идут и от зависшего процесса (#203). Без срока - расшифровка:
    /// длинный файл - не зависание.
    pub fn run(
        &self,
        mut child: Bormo,
        input: Option<&str>,
        limit: Option<Duration>,
    ) -> Result<String, Refusal> {
        if let (Some(mut pipe), Some(input)) = (child.process.stdin.take(), input) {
            let input = input.to_owned();
            // не дочитала - скажет её код
            std::thread::spawn(move || pipe.write_all(input.as_bytes()));
        }
        let stdout = process::gather(child.process.stdout.take());
        let stderr = process::gather(child.process.stderr.take());
        let status = self.wait(&mut child, limit)?;
        let read = |pipe: std::sync::mpsc::Receiver<Vec<u8>>| {
            let data = pipe.recv_timeout(process::PIPE_WAIT).unwrap_or_default();
            String::from_utf8_lossy(&data).replace("\r\n", "\n")
        };
        if status.success() {
            return Ok(read(stdout));
        }
        let reason = ending(&read(stderr));
        Err(Refusal::Failed(match reason.is_empty() {
            true => format!("bormo {}: код {}", child.command, process::code(status)),
            false => reason,
        }))
    }

    fn wait(
        &self,
        child: &mut Bormo,
        limit: Option<Duration>,
    ) -> Result<std::process::ExitStatus, Refusal> {
        let started = Instant::now();
        let mut reported = started;
        loop {
            if let Some(status) =
                process::wait(&mut child.process, STEP).map_err(|e| e.to_string())?
            {
                return Ok(status);
            }
            if self.is_stopped() {
                return Err(Refusal::Cancelled);
            }
            if let Some(limit) = limit.filter(|limit| started.elapsed() >= *limit) {
                let (command, limit) = (child.command, limit.as_secs_f64());
                return Err(Refusal::Failed(format!(
                    "bormo {command} не закончил за {limit} с, процесс остановлен: не отвечает звук \
                     или фоновый процесс bormo. Повторить или запустить в терминале: bormo {command}"
                )));
            }
            if reported.elapsed() >= PROGRESS {
                reported = Instant::now();
                self.report(&format!("bormo {}: идёт", child.command));
            }
        }
    }
}

/// Запущенная команда bormo; уронить - снять, если ещё работает.
///
/// Инструменты - отдельные процессы: stdout сервера занят протоколом, а после `bormo update` они
/// уже новой версии.
pub struct Bormo {
    pub process: Child,
    /// Имя команды.
    pub command: &'static str,
    #[cfg(windows)]
    _leash: Option<std::os::windows::io::OwnedHandle>,
}

impl Bormo {
    pub fn start(
        entry: &Entry,
        command: &'static str,
        options: &[String],
        stdin: Stdio,
    ) -> Result<Self, String> {
        let mut line = entry.module(crate::entry::COMMAND_LINE);
        line.push(command.into());
        line.extend_from_slice(options);
        let started = process::command(&line)?
            .env("BORMO_NO_UPDATE_CHECK", "1")
            .env_remove(crate::entry::VARIABLE)
            .stdin(stdin)
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn();
        let process = started.map_err(|e| format!("{}: {e}", line[0]))?;
        Ok(Self::held(process, command))
    }

    /// В Windows процесс кончается и вместе с сервером, как бы тот ни закончился.
    fn held(process: Child, command: &'static str) -> Self {
        Self {
            #[cfg(windows)]
            _leash: crate::win::leash::hold(&process).ok(),
            process,
            command,
        }
    }

    pub fn is_alive(&mut self) -> bool {
        matches!(self.process.try_wait(), Ok(None))
    }
}

impl Drop for Bormo {
    fn drop(&mut self) {
        if self.is_alive() {
            // без потомков: среди них бывает только что запущенный фоновый процесс, а помощник в
            // Windows кончается вслед за тем, кто его запустил
            let _ = self.process.kill();
            let _ = self.process.wait();
        }
    }
}

/// Последние строки текста.
pub fn ending(text: &str) -> String {
    let lines: Vec<&str> = text.trim().lines().collect();
    lines[lines.len().saturating_sub(REASON_LINES)..].join("\n")
}

#[cfg(all(test, unix))]
pub mod tests {
    use super::*;

    pub fn call() -> (Call, CancellationToken) {
        let stopped = CancellationToken::new();
        let call = Call {
            stopped: stopped.clone(),
            progress: None,
        };
        (call, stopped)
    }

    /// Команда оболочки вместо bormo.
    pub fn script(text: &str) -> Bormo {
        let mut command = std::process::Command::new("/bin/sh");
        command.args(["-c", text]).stdin(Stdio::piped());
        command.stdout(Stdio::piped()).stderr(Stdio::piped());
        Bormo::held(command.spawn().unwrap(), "devices")
    }

    #[test]
    fn output_or_reason() {
        let (call, _) = call();
        assert_eq!(call.run(script("cat"), Some("да"), None), Ok("да".into()));
        let failed = |text: &str| call.run(script(text), None, None).unwrap_err();
        assert_eq!(failed("echo раз >&2; exit 2"), "раз".into());
        assert_eq!(failed("exit 2"), "bormo devices: код 2".into());
        assert_eq!(ending(&"x\n".repeat(50)).lines().count(), REASON_LINES);
    }

    /// Зависшая команда: по сроку процесс снят, агент получает ошибку, а не ждёт вечно (#203).
    #[test]
    fn stuck_or_cancelled_is_killed() {
        let (call, stopped) = call();
        let run = |limit| {
            let child = script("exec sleep 60");
            let pid = child.process.id();
            let refusal = call.run(child, None, limit).unwrap_err();
            assert!(!process::alive(pid));
            refusal
        };
        let Refusal::Failed(reason) = run(Some(Duration::from_millis(500))) else {
            panic!("не отказ");
        };
        assert!(reason.contains("не закончил за 0.5 с"), "{reason}");
        stopped.cancel();
        assert_eq!(run(None), Refusal::Cancelled);
    }
}
