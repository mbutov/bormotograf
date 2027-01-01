//! Сколько журнала разобрано: новый фоновый процесс продолжит с места, до которого всё отдано.

use std::collections::BTreeMap;
use std::path::Path;
use std::sync::Mutex;
use std::time::{Duration, Instant};

use serde_json::{Value, json};

use super::lock;
use crate::disk::{self, Access};

const FILE: &str = "state.json";
/// Писать не чаще, кроме смены самой ранней неотданной фразы.
const PAUSE: Duration = Duration::from_millis(500);

pub struct Progress {
    state: Mutex<State>,
}

struct State {
    /// С этого отсчёта начать новому разбору: ничего не потеряется.
    safe: u64,
    serial: u64,
    /// Фразы отрезаны, но ещё не отданы: номер и первый отсчёт журнала.
    waiting: BTreeMap<u64, u64>,
    saved: Option<Saved>,
}

struct Saved {
    position: u64,
    earliest: Option<u64>,
    at: Instant,
}

impl State {
    /// Позиция, которую пора записать.
    ///
    /// Сменилась самая ранняя неотданная фраза - сразу: иначе новый фоновый процесс повторил бы уже
    /// отданную. Без речи позиция отстаёт не больше чем на PAUSE, перечитать её не страшно.
    fn due(&mut self) -> Option<u64> {
        let earliest = self.waiting.values().min().copied();
        let position = earliest.map_or(self.safe, |first| first.min(self.safe));
        let is_late = self.saved.as_ref().is_none_or(|saved| {
            saved.position != position
                && (saved.earliest != earliest || saved.at.elapsed() >= PAUSE)
        });
        is_late.then(|| {
            self.saved = Some(Saved {
                position,
                earliest,
                at: Instant::now(),
            });
            position
        })
    }
}

impl Progress {
    /// Есть отрезанные, но ещё не отданные фразы.
    pub fn is_waiting(&self) -> bool {
        !lock(&self.state).waiting.is_empty()
    }

    pub fn new(position: u64) -> Self {
        Self {
            state: Mutex::new(State {
                safe: position,
                serial: 0,
                waiting: BTreeMap::new(),
                saved: None,
            }),
        }
    }

    /// Позиция, записанная прежним фоновым процессом.
    pub fn saved_in(journal: &Path) -> u64 {
        let text = std::fs::read_to_string(journal.join(FILE)).unwrap_or_default();
        let state: Value = serde_json::from_str(&text).unwrap_or_default();
        state["position"].as_u64().unwrap_or_default()
    }

    pub fn position(&self) -> u64 {
        lock(&self.state).safe
    }

    /// Разобрано до отсчёта safe.
    pub fn read(&self, safe: u64, journal: &Path) {
        lock(&self.state).safe = safe;
        self.save(journal);
    }

    /// Отрезана фраза с отсчёта first: её номер.
    pub fn cut(&self, first: i64) -> u64 {
        let mut state = lock(&self.state);
        state.serial += 1;
        let serial = state.serial;
        state.waiting.insert(serial, first.max(0).unsigned_abs());
        serial
    }

    /// Фраза отдана или отброшена.
    pub fn done(&self, serial: u64, journal: &Path) {
        lock(&self.state).waiting.remove(&serial);
        self.save(journal);
    }

    fn save(&self, journal: &Path) {
        let mut state = lock(&self.state); // пишут поток разбора и поток фраз - по одному
        if let Some(position) = state.due() {
            let text = json!({"position": position}).to_string();
            let _ = disk::write_whole(&journal.join(FILE), &text, Access::Common);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;

    #[test]
    fn position_waits_for_phrase() {
        let journal = temp_dir("progress");
        let progress = Progress::new(Progress::saved_in(&journal));
        let saved = || Progress::saved_in(&journal);
        assert_eq!(progress.position(), 0);
        progress.read(100, &journal);
        assert_eq!(saved(), 100);
        progress.read(200, &journal);
        assert_eq!(saved(), 100); // не чаще двух раз в секунду
        let (first, second) = (progress.cut(150), progress.cut(-5));
        progress.read(900, &journal);
        assert_eq!(saved(), 0); // до самой ранней неотданной фразы - сразу
        progress.done(second, &journal);
        assert_eq!(saved(), 150);
        progress.done(first, &journal);
        assert_eq!(saved(), 900);
        assert_eq!(progress.position(), 900);
        std::fs::remove_dir_all(journal).unwrap();
    }

    #[test]
    fn position_saved_twice_a_second() {
        let journal = temp_dir("progress-time");
        let progress = Progress::new(0);
        progress.read(1, &journal);
        std::thread::sleep(PAUSE);
        progress.read(2, &journal);
        assert_eq!(Progress::saved_in(&journal), 2);
        std::fs::remove_dir_all(journal).unwrap();
    }
}
