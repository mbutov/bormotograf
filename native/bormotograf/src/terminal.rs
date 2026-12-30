//! Терминал: ширина, вывод, Ctrl+C.

use std::io::Write;

const DEFAULT_COLUMNS: usize = 80;

/// Ширина терминала: COLUMNS, самого stdout или обычная.
pub fn columns() -> usize {
    let named = std::env::var("COLUMNS").ok().and_then(|n| n.parse().ok());
    named
        .or_else(measured)
        .filter(|columns| *columns > 0)
        .unwrap_or(DEFAULT_COLUMNS)
}

/// Текст в stdout; читатель мог закрыть канал (`bormo man | head`) - это не ошибка.
pub fn print(text: &str) {
    let mut out = std::io::stdout().lock();
    let _ = out.write_all(text.as_bytes()).and_then(|()| out.flush());
}

/// Строка в stderr; читатель и его мог закрыть.
pub fn note(text: &str) {
    let _ = writeln!(std::io::stderr(), "{text}");
}

#[cfg(unix)]
fn measured() -> Option<usize> {
    let mut size = libc::winsize {
        ws_row: 0,
        ws_col: 0,
        ws_xpixel: 0,
        ws_ypixel: 0,
    };
    // SAFETY: TIOCGWINSZ заполняет winsize, size - живая локальная переменная.
    let code = unsafe { libc::ioctl(libc::STDOUT_FILENO, libc::TIOCGWINSZ, &mut size) };
    (code == 0).then_some(size.ws_col.into())
}

#[cfg(windows)]
fn measured() -> Option<usize> {
    use windows::Win32::System::Console::{
        CONSOLE_SCREEN_BUFFER_INFO, GetConsoleScreenBufferInfo, GetStdHandle, STD_OUTPUT_HANDLE,
    };
    let mut info = CONSOLE_SCREEN_BUFFER_INFO::default();
    // SAFETY: описатель stdout закрывать не нужно, info - живая локальная переменная.
    unsafe {
        let output = GetStdHandle(STD_OUTPUT_HANDLE).ok()?;
        GetConsoleScreenBufferInfo(output, &mut info).ok()?;
    }
    usize::try_from(info.srWindow.Right - info.srWindow.Left + 1).ok()
}

/// Ctrl+C и закрытие окна оставить запущенной отсюда команде: она прибирает за собой, а этот
/// процесс ждёт её. SetConsoleCtrlHandler(None, true) не годится: этот запрет наследуется.
#[cfg(windows)]
pub fn leave_interrupt_to_child() {
    use windows::Win32::System::Console::SetConsoleCtrlHandler;
    use windows::core::BOOL;

    extern "system" fn handled(_event: u32) -> BOOL {
        true.into()
    }
    // SAFETY: обработчик - функция без состояния, живёт всё время процесса.
    unsafe {
        let _ = SetConsoleCtrlHandler(Some(handled), true);
    }
}
