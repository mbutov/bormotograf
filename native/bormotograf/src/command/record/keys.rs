//! Клавиша q в терминале - остановить запись. Ctrl+C работает как обычно.

use std::io::IsTerminal;

const STOP: [&str; 2] = ["q", "й"];

/// Терминал отдаёт клавиши сразу, без Enter; уронить - вернуть как было.
pub struct Keys(#[cfg(unix)] Option<libc::termios>);

#[cfg(unix)]
impl Keys {
    pub fn new() -> Self {
        let mut mode = std::mem::MaybeUninit::<libc::termios>::uninit();
        // SAFETY: tcgetattr при успехе заполняет termios целиком; stdin - живой описатель.
        let saved = unsafe {
            (is_ours() && libc::tcgetattr(libc::STDIN_FILENO, mode.as_mut_ptr()) == 0)
                .then(|| mode.assume_init())
        };
        if let Some(mut mode) = saved {
            mode.c_lflag &= !(libc::ICANON | libc::ECHO);
            mode.c_cc[libc::VMIN] = 1;
            mode.c_cc[libc::VTIME] = 0;
            set(&mode);
        }
        Self(saved)
    }

    pub fn is_stop_pressed(&self) -> bool {
        // в фоне чтение терминала остановило бы запись (SIGTTIN)
        self.0.is_some() && is_ours() && pressed().is_some_and(|keys| is_stop(&keys))
    }
}

#[cfg(unix)]
impl Drop for Keys {
    fn drop(&mut self) {
        if let Some(mode) = self.0.filter(|_| is_ours()) {
            set(&mode);
        }
    }
}

/// stdin - терминал, и эта команда в нём на переднем плане или задания он не различает.
#[cfg(unix)]
fn is_ours() -> bool {
    // SAFETY: вызовы без условий на память; терминал другого сеанса - tcgetpgrp вернёт -1.
    let group = unsafe { libc::tcgetpgrp(libc::STDIN_FILENO) };
    // SAFETY: без условий.
    group == unsafe { libc::getpgrp() } || (group == -1 && std::io::stdin().is_terminal())
}

#[cfg(unix)]
fn set(mode: &libc::termios) {
    // SAFETY: mode - termios этого же терминала.
    unsafe { libc::tcsetattr(libc::STDIN_FILENO, libc::TCSADRAIN, mode) };
}

/// Нажатое с прошлого раза; None - ничего.
#[cfg(unix)]
fn pressed() -> Option<String> {
    let mut stdin = libc::pollfd {
        fd: libc::STDIN_FILENO,
        events: libc::POLLIN,
        revents: 0,
    };
    let mut keys = [0_u8; 64];
    // SAFETY: stdin - живая локальная переменная, keys вмещает запрошенное.
    let count = unsafe {
        if libc::poll(&raw mut stdin, 1, 0) != 1 {
            return None;
        }
        libc::read(libc::STDIN_FILENO, keys.as_mut_ptr().cast(), keys.len())
    };
    let count = usize::try_from(count).ok().filter(|count| *count > 0)?;
    Some(String::from_utf8_lossy(&keys[..count]).into_owned())
}

#[cfg(windows)]
unsafe extern "C" {
    fn _kbhit() -> libc::c_int;
    fn _getwch() -> u16;
}

#[cfg(windows)]
impl Keys {
    pub fn new() -> Self {
        Self()
    }

    pub fn is_stop_pressed(&self) -> bool {
        let mut keys = Vec::new();
        // SAFETY: функции среды C без условий на память; _getwch не ждёт: клавиша уже нажата.
        while std::io::stdin().is_terminal() && unsafe { _kbhit() } != 0 {
            // SAFETY: то же условие
            keys.push(unsafe { _getwch() });
        }
        is_stop(&String::from_utf16_lossy(&keys))
    }
}

fn is_stop(keys: &str) -> bool {
    let keys = keys.to_lowercase();
    STOP.iter().any(|key| keys.contains(key))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stop_in_both_layouts() {
        assert!(is_stop("q") && is_stop("Й") && is_stop("абQ"));
        assert!(!is_stop("") && !is_stop("\n"));
    }
}
