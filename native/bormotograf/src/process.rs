//! Другие программы: без окон консоли, со сроком ожидания, снятие с потомками.

use std::io::{BufRead, BufReader, Read, Write};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::{Arc, Mutex, PoisonError, mpsc};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use crate::terminal;

const STEP: Duration = Duration::from_millis(20);
/// Насколько уступить остальным программам.
#[cfg(unix)]
const NICE: i32 = 10;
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
    answer(&mut command(line)?, input, timeout)
}

/// То же, но команда уже приготовлена.
pub fn answer(command: &mut Command, input: Vec<u8>, timeout: Duration) -> Result<Output, String> {
    let mut child = command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("{}: {e}", command.get_program().to_string_lossy()))?;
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

/// Сообщения запущенной программы из её stderr: одни показать сразу, последнее из прочих - причина,
/// если она отказала.
pub struct Messages {
    last: Arc<Mutex<String>>,
    reader: JoinHandle<()>,
}

impl Messages {
    /// shown - что из строки показать пользователю.
    pub fn read(stderr: impl Read + Send + 'static, shown: fn(&str) -> Option<&str>) -> Self {
        let last = Arc::new(Mutex::new(String::new()));
        let kept = Arc::clone(&last);
        let reader = std::thread::spawn(move || {
            for line in BufReader::new(stderr).split(b'\n').map_while(Result::ok) {
                let line = String::from_utf8_lossy(&line);
                if let Some(line) = shown(&line) {
                    terminal::note(line);
                } else if !line.starts_with('#') && !line.trim().is_empty() {
                    let line = line.trim().trim_start_matches("помощник: ");
                    line.clone_into(&mut kept.lock().unwrap_or_else(PoisonError::into_inner));
                }
            }
        });
        Self { last, reader }
    }

    /// Причина отказа программы, которая уже вышла; None - не сказала.
    pub fn reason(&self) -> Option<String> {
        let deadline = Instant::now() + PIPE_WAIT;
        while !self.reader.is_finished() && Instant::now() < deadline {
            std::thread::sleep(STEP);
        }
        let last = self.last.lock().unwrap_or_else(PoisonError::into_inner);
        Some(last.clone()).filter(|last| !last.is_empty())
    }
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

/// По Ctrl+C и TERM выполнить action вместо обычного конца - в своём потоке, один раз.
#[cfg(unix)]
pub fn on_stop(action: impl FnOnce() + Send + 'static) {
    on_signals(&[libc::SIGINT, libc::SIGTERM], action);
}

/// То же и когда закрыли терминал; запущенная через nohup этого не замечает.
#[cfg(unix)]
pub fn on_stop_or_hangup(action: impl FnOnce() + Send + 'static) {
    // SAFETY: SIG_IGN и SIG_DFL - готовые обработчики, своего кода в обработке сигнала нет.
    let is_ignored = unsafe { libc::signal(libc::SIGHUP, libc::SIG_IGN) } == libc::SIG_IGN;
    let known = [libc::SIGINT, libc::SIGTERM, libc::SIGHUP];
    on_signals(&known[..if is_ignored { 2 } else { 3 }], action);
}

/// Выполнить action по первому из сигналов; остальные после него не действуют.
///
/// Обработчик только будит поток через канал: у запущенных отсюда программ сигналы работают как обычно,
/// а маску сигналов они унаследовали бы и не остановились.
#[cfg(unix)]
fn on_signals(known: &[libc::c_int], action: impl FnOnce() + Send + 'static) {
    use std::os::fd::IntoRawFd;
    use std::sync::atomic::{AtomicI32, Ordering};

    static WAKE: AtomicI32 = AtomicI32::new(-1);

    extern "C" fn wake(_signal: libc::c_int) {
        // SAFETY: write безопасна для сигналов; канал не закрывается до конца процесса.
        unsafe { libc::write(WAKE.load(Ordering::SeqCst), [0_u8].as_ptr().cast(), 1) };
    }

    let Ok((mut woken, waker)) = std::io::pipe() else {
        return; // нет описателей: сигнал закончит процесс как обычно
    };
    WAKE.store(waker.into_raw_fd(), Ordering::SeqCst);
    for signal in known {
        // SAFETY: нулевая sigaction - без флагов и с пустой маской; wake вызывает только write.
        unsafe {
            let mut handler: libc::sigaction = std::mem::zeroed();
            handler.sa_sigaction = wake as extern "C" fn(libc::c_int) as usize;
            handler.sa_flags = libc::SA_RESTART;
            libc::sigaction(*signal, &raw const handler, std::ptr::null_mut());
        }
    }
    std::thread::spawn(move || {
        if woken.read_exact(&mut [0]).is_ok() {
            action();
        }
    });
}

/// Закрытие окна on_stop видит и так.
#[cfg(windows)]
pub fn on_stop_or_hangup(action: impl FnOnce() + Send + 'static) {
    on_stop(action);
}

/// По Ctrl+C и закрытию окна выполнить action вместо обычного конца.
#[cfg(windows)]
pub fn on_stop(action: impl FnOnce() + Send + 'static) {
    use windows::Win32::System::Console::SetConsoleCtrlHandler;
    use windows::core::BOOL;

    static STOPPED: Mutex<Option<mpsc::Sender<()>>> = Mutex::new(None);

    extern "system" fn handled(_event: u32) -> BOOL {
        let stopped = STOPPED.lock().unwrap_or_else(PoisonError::into_inner);
        let _ = stopped.as_ref().map(|stopped| stopped.send(()));
        true.into()
    }
    let (sender, stopped) = mpsc::channel();
    *STOPPED.lock().unwrap_or_else(PoisonError::into_inner) = Some(sender);
    // SAFETY: обработчик - функция, живёт всё время процесса, состояние - под замком.
    let _ = unsafe { SetConsoleCtrlHandler(Some(handled), true) };
    std::thread::spawn(move || {
        if stopped.recv().is_ok() {
            action();
        }
    });
}

/// Долгая работа этого процесса и запущенных отсюда не мешает остальному на машине.
pub fn lower_priority() {
    #[cfg(unix)]
    // SAFETY: nice меняет только приоритет этого процесса.
    unsafe {
        let _ = libc::nice(NICE);
    }
    #[cfg(windows)]
    // SAFETY: описатель своего процесса закрывать не нужно; этот класс приоритета наследуется.
    unsafe {
        use windows::Win32::System::Threading::{
            BELOW_NORMAL_PRIORITY_CLASS, GetCurrentProcess, SetPriorityClass,
        };
        let _ = SetPriorityClass(GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS);
    }
}

/// Попросить процесс закончить; в Windows - снять.
#[cfg(unix)]
pub fn terminate(pid: u32) {
    send(pid, libc::SIGTERM);
}

/// Снять процесс.
#[cfg(unix)]
pub fn kill(pid: u32) {
    send(pid, libc::SIGKILL);
}

/// Как Ctrl+C в терминале процесса.
#[cfg(unix)]
pub fn interrupt(pid: u32) {
    send(pid, libc::SIGINT);
}

#[cfg(unix)]
fn send(pid: u32, signal: libc::c_int) {
    if let Some(pid) = libc::pid_t::try_from(pid).ok().filter(|pid| *pid > 0) {
        // SAFETY: kill без условий на память; номер - одного процесса, не группы.
        unsafe { libc::kill(pid, signal) };
    }
}

/// Снять процесс, запущенный через detach, со всеми потомками: их сеанс и группа - его.
#[cfg(unix)]
pub fn kill_group(child: &mut Child) {
    if let Some(pid) = libc::pid_t::try_from(child.id())
        .ok()
        .filter(|pid| *pid > 1)
    {
        // SAFETY: killpg без условий на память; группа - потомка, которого ещё не дождались.
        unsafe { libc::killpg(pid, libc::SIGKILL) };
    }
    let _ = child.kill();
}

/// Снять процесс с потомками.
#[cfg(windows)]
pub fn kill_group(child: &mut Child) {
    kill_tree(child);
}

#[cfg(windows)]
pub fn kill(pid: u32) {
    terminate(pid);
}

#[cfg(windows)]
pub fn terminate(pid: u32) {
    use windows::Win32::Foundation::CloseHandle;
    use windows::Win32::System::Threading::{OpenProcess, PROCESS_TERMINATE, TerminateProcess};
    // SAFETY: описатель открыт здесь же и закрывается один раз.
    unsafe {
        if let Ok(process) = OpenProcess(PROCESS_TERMINATE, false, pid) {
            let _ = TerminateProcess(process, 1);
            let _ = CloseHandle(process);
        }
    }
}

/// Запустить так, чтобы процесс пережил эту команду: сигналы её терминала туда не доходят, потоки
/// её вывода он не держит.
pub fn detach(command: &mut Command) {
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        // SAFETY: между fork и exec вызывается только setsid, она безопасна для сигналов.
        unsafe {
            command.pre_exec(|| match libc::setsid() {
                -1 => Err(std::io::Error::last_os_error()),
                _ => Ok(()),
            });
        }
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        use windows::Win32::System::Threading::{
            CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW, DETACHED_PROCESS,
        };
        crate::win::leash::keep_own_streams();
        let flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW;
        command.creation_flags(flags.0);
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
