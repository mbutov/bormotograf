//! Ход загрузки: сколько получено, сколько всего и давно ли был последний байт.

use std::io::Write;
use std::sync::Mutex;
use std::time::{Duration, Instant};

/// Не чаще: мелкие файлы не должны засыпать читателя событиями.
const REPORT_EVERY: Duration = Duration::from_millis(200);

pub struct Meter {
    state: Mutex<State>,
}

struct State {
    done: u64,
    total: u64,
    moved: Instant,
    reported: Option<(Instant, u64)>,
}

impl Default for Meter {
    fn default() -> Self {
        Self {
            state: Mutex::new(State {
                done: 0,
                total: 0,
                moved: Instant::now(),
                reported: None,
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

    /// Строка о ходе загрузки, если он изменился.
    pub fn report(&self) {
        let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
        let finished = state.done == state.total;
        let due = match state.reported {
            None => state.done > 0,
            Some((when, done)) => done != state.done && (finished || when.elapsed() > REPORT_EVERY),
        };
        if due {
            state.reported = Some((Instant::now(), state.done));
            event(&serde_json::json!({"done": state.done, "total": state.total}));
        }
    }
}

/// Событие строкой JSON; читателя уже нет - не беда, об этом скажет stdin.
pub fn event(value: &serde_json::Value) {
    let mut stdout = std::io::stdout().lock();
    let _ = writeln!(stdout, "{value}").and_then(|()| stdout.flush());
}
