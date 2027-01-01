//! Мысль пользователя целиком: куски, на которые её разрезали паузы, - одной строкой (#282). И пауза
//! голосом: пользователь отвлёкся на человека рядом, агенту этого не слышать (#284).

use std::time::{Duration, Instant};

use crate::client::SPEECH_STUCK;

/// Мысль без конца не копится: шум и разговор рядом не кончаются.
const LONGEST: Duration = Duration::from_secs(30);
/// Фразы, после которых chat ничего не отдаёт. "Подожди" среди них нет: так говорят и самому агенту.
const PAUSES: [&str; 4] = ["пауза", "на паузу", "поставь на паузу", "сделай паузу"];
/// А после короткой фразы с таким словом - снова отдаёт: "продолжаем", "давай продолжим".
const RESUME: &str = "продолж";
const RESUME_WORDS: usize = 3;

const PAUSED: &str = "пауза: фразы не отдаются, пока не скажете \"продолжаем\"";
const RESUMED: &str = "пауза кончилась";

pub struct Thoughts {
    /// Столько тишины после фразы - мысль закончена.
    pause: Duration,
    collected: Option<Collected>,
    is_speaking: bool,
    /// Последняя фраза, начало или конец речи.
    changed: Instant,
    is_paused: bool,
}

struct Collected {
    /// Начало первого куска, по часам.
    started: f64,
    text: String,
    since: Instant,
    /// Больше не ждать.
    is_whole: bool,
}

impl Thoughts {
    pub fn new(pause: Duration, now: Instant) -> Self {
        Self {
            pause,
            collected: None,
            is_speaking: false,
            changed: now,
            is_paused: false,
        }
    }

    pub fn speech(&mut self, is_speaking: bool, now: Instant) {
        self.is_speaking = is_speaking;
        self.changed = now;
    }

    /// Распознанная фраза; ответ - что сказать пользователю о паузе.
    pub fn add(&mut self, started: f64, text: &str, now: Instant) -> Option<&'static str> {
        let was_paused = self.is_paused;
        self.is_paused = match was_paused {
            true => !is_resume(text),
            false => is_pause(text),
        };
        if was_paused && self.is_paused {
            return None;
        }
        self.changed = now;
        let is_whole = self.is_paused || self.pause.is_zero();
        match &mut self.collected {
            Some(collected) => {
                collected.text.push(' ');
                collected.text.push_str(text);
                collected.is_whole |= is_whole;
            }
            None => {
                self.collected = Some(Collected {
                    started,
                    text: text.to_owned(),
                    since: now,
                    is_whole,
                });
            }
        }
        match (was_paused, self.is_paused) {
            (false, true) => Some(PAUSED),
            (true, false) => Some(RESUMED),
            _ => None,
        }
    }

    /// Сколько ещё ждать продолжения мысли; None - её ещё не начинали.
    pub fn wait(&self, now: Instant) -> Option<Duration> {
        let collected = self.collected.as_ref()?;
        if collected.is_whole {
            return Some(Duration::ZERO);
        }
        let quiet = match self.is_speaking {
            true => SPEECH_STUCK,
            false => self.pause,
        };
        let more = quiet.saturating_sub(now - self.changed);
        Some(more.min(LONGEST.saturating_sub(now - collected.since)))
    }

    /// Законченная мысль: начало и текст.
    pub fn take(&mut self) -> Option<(f64, String)> {
        let collected = self.collected.take()?;
        Some((collected.started, collected.text))
    }
}

fn is_pause(text: &str) -> bool {
    PAUSES.contains(&words(text).join(" ").as_str())
}

fn is_resume(text: &str) -> bool {
    let words = words(text);
    words.len() <= RESUME_WORDS && words.iter().any(|word| word.starts_with(RESUME))
}

fn words(text: &str) -> Vec<String> {
    let text = text.to_lowercase();
    let words = text.split(|letter: char| !letter.is_alphanumeric());
    let words = words.filter(|word| !word.is_empty());
    words.map(str::to_owned).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    const PAUSE: Duration = Duration::from_secs(1);

    fn after(start: Instant, seconds: f64) -> Instant {
        start + Duration::from_secs_f64(seconds)
    }

    #[test]
    fn parts_joined() {
        let start = Instant::now();
        let mut thoughts = Thoughts::new(PAUSE, start);
        assert_eq!(thoughts.wait(start), None);
        thoughts.add(10.0, "не будем ис", after(start, 1.0));
        assert_eq!(
            thoughts.wait(after(start, 1.4)),
            Some(Duration::from_millis(600))
        );
        thoughts.speech(true, after(start, 1.5)); // продолжает: ждать, пока договорит
        assert!(thoughts.wait(after(start, 4.0)) > Some(PAUSE));
        thoughts.speech(false, after(start, 5.0));
        thoughts.add(12.0, "пользовать", after(start, 5.2));
        assert_eq!(thoughts.wait(after(start, 6.2)), Some(Duration::ZERO));
        assert_eq!(
            thoughts.take(),
            Some((10.0, "не будем ис пользовать".into()))
        );
        assert_eq!(thoughts.wait(after(start, 9.0)), None);
    }

    #[test]
    fn endless_speech_given() {
        let start = Instant::now();
        let mut thoughts = Thoughts::new(PAUSE, start);
        thoughts.speech(true, start);
        thoughts.add(1.0, "раз", start);
        assert_eq!(thoughts.wait(after(start, 12.0)), Some(Duration::ZERO)); // шум вместо речи
        for second in 1..=30 {
            thoughts.add(2.0, "и", after(start, f64::from(second)));
        }
        assert_eq!(thoughts.wait(after(start, 30.0)), Some(Duration::ZERO));
    }

    #[test]
    fn no_pause_no_wait() {
        let start = Instant::now();
        let mut thoughts = Thoughts::new(Duration::ZERO, start);
        thoughts.speech(true, start);
        thoughts.add(1.0, "раз", start);
        assert_eq!(thoughts.wait(start), Some(Duration::ZERO));
    }

    #[test]
    fn paused_by_voice() {
        let start = Instant::now();
        let mut thoughts = Thoughts::new(PAUSE, start);
        thoughts.add(1.0, "Запусти тесты.", start);
        assert_eq!(thoughts.add(2.0, "Пауза.", start), Some(PAUSED));
        assert_eq!(thoughts.wait(start), Some(Duration::ZERO));
        assert_eq!(thoughts.take(), Some((1.0, "Запусти тесты. Пауза.".into())));
        for nearby in ["Суп на плите", "Да", "Я завтра продолжу с этим разбираться"]
        {
            assert_eq!(thoughts.add(3.0, nearby, start), None);
            assert_eq!(thoughts.wait(start), None);
        }
        assert_eq!(thoughts.add(4.0, "Всё, продолжаем.", start), Some(RESUMED));
        assert_eq!(thoughts.take(), Some((4.0, "Всё, продолжаем.".into())));
        assert_eq!(thoughts.add(5.0, "Сделай паузу между тестами", start), None);
        assert!(!thoughts.is_paused);
    }
}
