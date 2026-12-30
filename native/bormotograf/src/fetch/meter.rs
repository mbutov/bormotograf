//! Ход загрузки: сколько получено, сколько всего и давно ли был последний байт.
//!
//! Показывается в stderr: в терминале - на месте, агенту и в журнал фонового процесса - строкой на
//! каждые 10%. О мелких файлах не пишет: они скачиваются мгновенно.

use std::io::{IsTerminal, Write};
use std::sync::Mutex;
use std::time::{Duration, Instant};

const MEGABYTE: u64 = 1 << 20;

pub struct Meter {
    state: Mutex<State>,
}

struct State {
    done: u64,
    total: u64,
    moved: Instant,
    /// Показано последним: мегабайты и десятые доли.
    shown: (u64, u64),
}

impl Default for Meter {
    fn default() -> Self {
        Self {
            state: Mutex::new(State {
                done: 0,
                total: 0,
                moved: Instant::now(),
                shown: (0, 0),
            }),
        }
    }
}

impl Meter {
    fn change(&self, change: impl FnOnce(&mut State)) {
        let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
        change(&mut state);
        state.moved = Instant::now();
    }

    /// 0 - размер неизвестен.
    pub fn set_total(&self, bytes: u64) {
        self.change(|state| state.total = bytes);
    }

    pub fn add(&self, bytes: u64) {
        self.change(|state| state.done += bytes);
    }

    /// Файл скачивается заново: полученное не считается.
    pub fn discard(&self, bytes: u64) {
        self.change(|state| state.done = state.done.saturating_sub(bytes));
    }

    /// Работа идёт, хотя байтов нет: сверяется сумма, ждём другую программу.
    pub fn beat(&self) {
        self.change(|_| ());
    }

    pub fn idle(&self) -> Duration {
        let state = self.state.lock().unwrap_or_else(|e| e.into_inner());
        state.moved.elapsed()
    }

    /// Показать ход загрузки, если он изменился.
    pub fn report(&self) {
        let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
        if state.total < MEGABYTE {
            return;
        }
        let now = (state.done / MEGABYTE, state.done * 10 / state.total);
        let text = format!("  {} / {} МБ", now.0, state.total / MEGABYTE);
        let mut stderr = std::io::stderr().lock();
        let _ = if stderr.is_terminal() && now.0 != state.shown.0 {
            write!(stderr, "\r{text}").and_then(|()| stderr.flush())
        } else if !stderr.is_terminal() && now.1 > state.shown.1 {
            writeln!(stderr, "{text}")
        } else {
            return;
        };
        state.shown = now;
    }

    /// Загрузка кончилась: дальше писать с новой строки.
    pub fn finish(&self) {
        self.report();
        let state = self.state.lock().unwrap_or_else(|e| e.into_inner());
        if state.shown.0 > 0 && std::io::stderr().is_terminal() {
            eprintln!();
        }
    }
}
