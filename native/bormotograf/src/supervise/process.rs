//! Процессы, которые запускает сторож: без окон консоли, со сроком ожидания, снятие с потомками.

use std::io::Read;
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::mpsc;
use std::time::{Duration, Instant};

const STEP: Duration = Duration::from_millis(20);
/// Столько ждать текст ошибки от вышедшей команды: её потомок мог оставить stderr открытым.
const STDERR_WAIT: Duration = Duration::from_secs(1);

/// Команда из строк; в Windows - без своего окна консоли.
pub fn command(line: &[String]) -> Result<Command, String> {
    let (program, args) = line.split_first().ok_or("пустая команда")?;
    let mut command = Command::new(program);
    command.args(args);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(windows::Win32::System::Threading::CREATE_NO_WINDOW.0);
    }
    Ok(command)
}

/// Дождаться выхода не дольше timeout; None - ещё работает.
pub fn wait(child: &mut Child, timeout: Duration) -> std::io::Result<Option<ExitStatus>> {
    let deadline = Instant::now() + timeout;
    loop {
        if let Some(status) = child.try_wait()? {
            return Ok(Some(status));
        }
        if Instant::now() >= deadline {
            return Ok(None);
        }
        std::thread::sleep(STEP);
    }
}

/// Снять процесс; в Windows - с потомками: python.exe окружения - запускатель настоящего.
pub fn kill_tree(child: &mut Child) {
    #[cfg(windows)]
    {
        let root = std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".into());
        let taskkill = format!(r"{root}\System32\taskkill.exe");
        let pid = child.id().to_string();
        let line = [&taskkill, "/T", "/F", "/PID", &pid].map(str::to_owned);
        let _ = run(&line, Duration::from_secs(10));
    }
    let _ = child.kill();
}

/// Код выхода; сигнал - отрицательным числом, как у Python.
pub fn code(status: ExitStatus) -> i32 {
    #[cfg(unix)]
    {
        use std::os::unix::process::ExitStatusExt;
        if let Some(signal) = status.signal() {
            return -signal;
        }
    }
    status.code().unwrap_or(-1)
}

/// Выполнить команду не дольше timeout; Err - что пошло не так.
pub fn run(line: &[String], timeout: Duration) -> Result<(), String> {
    let mut child = command(line)?
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("{}: {e}", line[0]))?;
    let (sender, stderr) = mpsc::channel();
    if let Some(mut pipe) = child.stderr.take() {
        std::thread::spawn(move || {
            let mut text = Vec::new();
            let _ = pipe.read_to_end(&mut text);
            let _ = sender.send(text);
        });
    }
    match wait(&mut child, timeout) {
        Ok(Some(status)) if status.success() => Ok(()),
        Ok(Some(status)) => {
            let text = stderr.recv_timeout(STDERR_WAIT).unwrap_or_default();
            let text = String::from_utf8_lossy(&text);
            let reason = text.trim().lines().last().map(|l| format!(": {l}"));
            Err(format!(
                "код {}{}",
                code(status),
                reason.unwrap_or_default()
            ))
        }
        Ok(None) => {
            let _ = child.kill();
            let _ = child.wait();
            Err(format!("нет ответа за {} с", timeout.as_secs()))
        }
        Err(e) => Err(e.to_string()),
    }
}

/// Процесс с таким номером существует (сам номер мог достаться другому процессу).
#[cfg(unix)]
pub fn alive(pid: u32) -> bool {
    // номер 0 для kill - вся своя группа процессов, а не процесс
    let Some(pid) = libc::pid_t::try_from(pid).ok().filter(|pid| *pid > 0) else {
        return false;
    };
    // SAFETY: сигнал 0 ничего не посылает, только проверяет, есть ли процесс.
    let found = unsafe { libc::kill(pid, 0) } == 0;
    // чужой процесс - но он есть
    found || std::io::Error::last_os_error().raw_os_error() == Some(libc::EPERM)
}

/// Процесс с таким номером существует (сам номер мог достаться другому процессу).
#[cfg(windows)]
pub fn alive(pid: u32) -> bool {
    use windows::Win32::Foundation::{CloseHandle, STILL_ACTIVE};
    use windows::Win32::System::Threading::{
        GetExitCodeProcess, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION,
    };
    let mut code = 0;
    // SAFETY: описатель открыт здесь же, проверен OpenProcess и закрывается один раз, code -
    // живая локальная переменная.
    unsafe {
        let Ok(process) = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) else {
            return false;
        };
        let known = GetExitCodeProcess(process, &mut code).is_ok();
        let _ = CloseHandle(process);
        known && code == STILL_ACTIVE.0 as u32
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn alive_processes() {
        assert!(alive(std::process::id()));
        assert!(!alive(0));
        assert!(!alive(u32::MAX));
    }

    #[test]
    fn command_result() {
        assert!(run(&[], Duration::ZERO).is_err());
        let missing = run(&["/нет/такой".into()], Duration::ZERO).unwrap_err();
        assert!(missing.starts_with("/нет/такой: "), "{missing}");
    }

    #[cfg(unix)]
    #[test]
    fn command_reason_and_timeout() {
        let shell = |script: &str| ["/bin/sh", "-c", script].map(str::to_owned);
        let second = Duration::from_secs(1);
        assert_eq!(run(&shell("exit 0"), second), Ok(()));
        let failed = run(&shell("echo раз >&2; echo два >&2; exit 3"), second);
        assert_eq!(failed, Err("код 3: два".into()));
        assert_eq!(run(&shell("kill -9 $$"), second), Err("код -9".into()));
        let started = Instant::now();
        assert!(run(&shell("exec sleep 30"), second).is_err());
        assert!(started.elapsed() < Duration::from_secs(5));
    }
}
