//! Другие программы: без окон консоли, со сроком ожидания, снятие с потомками.

use std::io::{Read, Write};
use std::net::TcpStream;
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::mpsc;
use std::time::{Duration, Instant};

const STEP: Duration = Duration::from_millis(20);
/// Столько ждать вывод вышедшей команды: её потомок мог оставить stdout и stderr открытыми.
pub const PIPE_WAIT: Duration = Duration::from_secs(1);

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

/// Чем закончилась команда.
pub struct Output {
    pub code: i32,
    pub stdout: Vec<u8>,
    /// Последняя непустая строка stderr: в ней причина отказа.
    pub reason: String,
}

/// Выполнить команду с input на входе не дольше timeout; Err - не запустилась или не закончила.
pub fn output(line: &[String], input: Vec<u8>, timeout: Duration) -> Result<Output, String> {
    let mut child = command(line)?
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("{}: {e}", line[0]))?;
    if let Some(mut pipe) = child.stdin.take() {
        std::thread::spawn(move || pipe.write_all(&input)); // не дочитала - скажет её код
    }
    let (stdout, stderr) = (gather(child.stdout.take()), gather(child.stderr.take()));
    match wait(&mut child, timeout) {
        Ok(Some(status)) => {
            let stderr = stderr.recv_timeout(PIPE_WAIT).unwrap_or_default();
            Ok(Output {
                code: code(status),
                stdout: stdout.recv_timeout(PIPE_WAIT).unwrap_or_default(),
                reason: last_line(&stderr),
            })
        }
        Ok(None) => {
            let _ = child.kill();
            let _ = child.wait();
            Err(format!("нет ответа за {} с", timeout.as_secs()))
        }
        Err(e) => Err(e.to_string()),
    }
}

/// Прочитать поток до конца в своём потоке.
pub fn gather(pipe: Option<impl Read + Send + 'static>) -> mpsc::Receiver<Vec<u8>> {
    let (sender, received) = mpsc::channel();
    if let Some(mut pipe) = pipe {
        std::thread::spawn(move || {
            let mut data = Vec::new();
            let _ = pipe.read_to_end(&mut data);
            let _ = sender.send(data);
        });
    }
    received
}

/// Последняя непустая строка текста.
pub fn last_line(text: &[u8]) -> String {
    let text = String::from_utf8_lossy(text);
    text.trim().lines().last().unwrap_or_default().to_string()
}

/// Выполнить команду не дольше timeout; Err - что пошло не так.
pub fn run(line: &[String], timeout: Duration) -> Result<(), String> {
    match output(line, Vec::new(), timeout)? {
        Output { code: 0, .. } => Ok(()),
        Output { code, reason, .. } if reason.is_empty() => Err(format!("код {code}")),
        Output { code, reason, .. } => Err(format!("код {code}: {reason}")),
    }
}

/// Не выходить по Ctrl+C, как и запущенные отсюда программы: терминал шлёт его всем сразу, а
/// прибрать за собой нужно, когда bormo закроет stdin.
pub fn ignore_interrupt() {
    #[cfg(unix)]
    // SAFETY: SIG_IGN - готовый обработчик, своего кода в обработке сигнала нет.
    unsafe {
        libc::signal(libc::SIGINT, libc::SIG_IGN);
    }
    #[cfg(windows)]
    // SAFETY: без своего обработчика вызов только меняет признак процесса.
    unsafe {
        let _ = windows::Win32::System::Console::SetConsoleCtrlHandler(None, true);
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

/// Принятое соединение - так, чтобы оно не досталось дочерним процессам.
///
/// В Windows они наследуют его: модель, запущенная при подписке, держала бы её открытой и после
/// того, как подписка кончилась, и клиент не узнал бы об этом. У копии соединения этого нет.
pub fn not_inherited(connection: TcpStream) -> std::io::Result<TcpStream> {
    match cfg!(windows) {
        true => connection.try_clone(),
        false => Ok(connection),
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

    #[test]
    fn child_does_not_hold_connection() {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let connection = not_inherited(listener.accept().unwrap().0).unwrap();
        let line = if cfg!(windows) { "findstr x" } else { "cat" };
        let line: Vec<String> = line.split(' ').map(str::to_owned).collect();
        let mut child = command(&line).unwrap();
        let mut child = child.stdin(Stdio::piped()).spawn().unwrap();
        drop(connection);
        client
            .set_read_timeout(Some(Duration::from_secs(5)))
            .unwrap();
        assert_eq!(client.read(&mut [0]).unwrap(), 0);
        drop(child.stdin.take());
        child.wait().unwrap();
    }
}
