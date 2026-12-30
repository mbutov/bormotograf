//! Нарезка живого потока на фразы по паузам.
//!
//! Порог речи подстраивается под шум: 20-й перцентиль уровня за 9 с плюс 12 дБ;
//! если громкие кадры (95-й перцентиль) выше шума меньше чем на 24 дБ -
//! посередине между ними, но не меньше 3 дБ над шумом: собеседник из машины
//! всего на 6-8 дБ громче шума салона, а выход Windows с выравниванием
//! громкости поднимает тихие места ещё ближе к речи.
//!
//! Фраза кончается после 0,6 с тишины; длиннее 8 с - режется в самом тихом месте
//! последних 40%. Детектор речи здесь не годится: на живом потоке он терял
//! короткие "Да.", "Угу.".
//!
//! Тихий микрофон (gain) даёт речь тише -50 дБ. Нижняя граница порога опускается на
//! усиление, оно подбирается между фразами: громкие кадры речи за последние
//! GAIN_MEMORY_S (медиана по фразам, до первой фразы - громкие кадры потока) к
//! GAIN_TARGET_DB, не больше GAIN_MAX_DB и так, чтобы шум после него был не громче
//! GAIN_NOISE_CEIL_DB. Порог от шума от усиления не зависит.
//!
//! typing - рядом стучат по клавиатуре: внутри фразы речью считаются только
//! CLICK_RUN кадров выше порога подряд, щелчок (один кадр) фразу не продлевает.
//! На чистой речи фразы тогда режутся чаще, и ошибок распознавания больше (12,7%
//! вместо 8,6%), поэтому только по просьбе.

use std::collections::VecDeque;

use super::level::{frame_db, loud_db, median, sorted};
use super::{FRAME, GAIN_MAX_DB, GAIN_TARGET_DB, RATE};

/// Нижняя граница порога речи без усиления: ровная тишина и тихий фон - не фразы.
const SPEECH_FLOOR_DB: f64 = -50.0;
const GAIN_NOISE_CEIL_DB: f64 = -45.0;
const GAIN_MEMORY_S: f64 = 120.0;
/// Между фразами усиление пересчитывается раз в 0,3 с.
const GAIN_UPDATE_FRAMES: u32 = 10;
/// 0,3 с до начала речи: не съесть первый слог.
const PRE_ROLL: usize = 10;
const END_SILENCE: u32 = 20;
const MAX_FRAMES: usize = 8 * RATE / FRAME;
/// Меньше 0,18 с речи - щелчок.
const MIN_SPEECH: u32 = 6;
const NOISE_WINDOW: usize = 300;
/// Меньше кадров - шум ещё не известен.
const NOISE_KNOWN: usize = 30;
const MARGIN_DB: f64 = 12.0;
const MIN_MARGIN_DB: f64 = 3.0;
/// Микрофон с усилением: уровень кадров тихого шума гуляет на 7-11 дБ.
const GAIN_MIN_MARGIN_DB: f64 = 10.0;
const CLICK_RUN: u32 = 2;

/// Что услышано.
#[derive(Debug, PartialEq)]
pub enum Heard {
    /// Речь началась (true) или кончилась.
    Speech(bool),
    Phrase(Phrase),
}

#[derive(Debug, PartialEq)]
pub struct Phrase {
    /// Время начала по часам.
    pub started: f64,
    pub sound: Vec<f32>,
    /// Уровень громких кадров речи, дБ.
    pub speech_db: f64,
}

/// Кадр и его уровень.
struct Frame {
    sound: [f32; FRAME],
    db: f64,
}

pub struct Segmenter {
    typing: bool,
    gain: bool,
    frames: VecDeque<Frame>,
    history: VecDeque<f64>,
    started: Option<f64>,
    /// Кадров: речи во фразе, тишины подряд, речи подряд.
    speech: u32,
    silence: u32,
    run: u32,
    gain_db: f64,
    /// Уровень речи недавних фраз: (время, дБ).
    spoken: Vec<(f64, f64)>,
    since_update: u32,
}

impl Segmenter {
    pub fn new(gain: bool, typing: bool) -> Self {
        Self {
            typing,
            gain,
            frames: VecDeque::new(),
            history: VecDeque::new(),
            started: None,
            speech: 0,
            silence: 0,
            run: 0,
            gain_db: 0.0,
            spoken: Vec::new(),
            since_update: 0,
        }
    }

    /// Кадров, которые ещё могут войти во фразу.
    pub fn pending(&self) -> usize {
        self.frames.len()
    }

    /// Порог речи, дБ.
    pub fn threshold(&self) -> f64 {
        let limit = SPEECH_FLOOR_DB - self.gain_db;
        if self.history.len() < NOISE_KNOWN {
            return limit;
        }
        let levels = sorted(self.history.iter().copied());
        let (floor, peak) = (levels[levels.len() / 5], levels[levels.len() * 19 / 20]);
        let least = if self.gain_db > 0.0 {
            GAIN_MIN_MARGIN_DB
        } else {
            MIN_MARGIN_DB
        };
        let margin = ((peak - floor) / 2.0).max(least).min(MARGIN_DB);
        (floor + margin).max(limit)
    }

    /// Следующий кадр, end - время его конца.
    pub fn push(&mut self, sound: &[f32; FRAME], end: f64, heard: &mut Vec<Heard>) {
        let db = frame_db(sound);
        self.history.push_back(db);
        if self.history.len() > NOISE_WINDOW {
            self.history.pop_front();
        }
        let is_speech = db > self.threshold();
        self.run = if is_speech { self.run + 1 } else { 0 };
        self.frames.push_back(Frame { sound: *sound, db });
        if self.started.is_none() {
            self.between_phrases(is_speech, end, heard);
            return;
        }
        if is_speech && (!self.typing || self.run >= CLICK_RUN) {
            self.speech += 1;
            self.silence = 0;
        } else {
            self.silence += 1;
        }
        if self.silence >= END_SILENCE {
            self.cut(self.frames.len(), end, heard);
        } else if self.frames.len() >= MAX_FRAMES {
            self.cut(self.quietest() + 1, end, heard);
        }
    }

    fn between_phrases(&mut self, is_speech: bool, end: f64, heard: &mut Vec<Heard>) {
        if self.gain {
            self.since_update += 1;
            if self.since_update >= GAIN_UPDATE_FRAMES {
                self.since_update = 0;
                self.update_gain(end);
            }
        }
        if is_speech {
            self.started = Some(end - seconds(self.frames.len()));
            (self.speech, self.silence) = (1, 0);
            heard.push(Heard::Speech(true));
        } else if self.frames.len() > PRE_ROLL {
            self.frames.pop_front();
        }
    }

    /// Усиление - по уровню недавней речи, шум - не выше GAIN_NOISE_CEIL_DB.
    fn update_gain(&mut self, now: f64) {
        self.spoken.retain(|(t, _)| now - t < GAIN_MEMORY_S);
        let speech = match median(self.spoken.iter().map(|(_, db)| *db)) {
            Some(speech) => speech,
            None if self.history.len() >= NOISE_KNOWN => loud_db(self.history.iter().copied()),
            None => return,
        };
        let floor = sorted(self.history.iter().copied())[self.history.len() / 5];
        self.gain_db = (GAIN_TARGET_DB - speech)
            .min(GAIN_MAX_DB)
            .min(GAIN_NOISE_CEIL_DB - floor)
            .max(0.0);
    }

    /// Самый тихий кадр в последних 40% фразы.
    fn quietest(&self) -> usize {
        let count = self.frames.len();
        let tail = count - count * 2 / 5..count;
        tail.min_by(|a, b| self.frames[*a].db.total_cmp(&self.frames[*b].db))
            .unwrap_or(count - 1)
    }

    /// Поток кончился: отдать начатую фразу.
    pub fn finish(&mut self, end: f64, heard: &mut Vec<Heard>) {
        self.cut(self.frames.len(), end, heard);
    }

    /// Отрезать фразу из первых count кадров; остальные - начало следующей.
    fn cut(&mut self, count: usize, end: f64, heard: &mut Vec<Heard>) {
        let Some(started) = self.started else {
            return;
        };
        let threshold = self.threshold();
        let mut rest = self.frames.split_off(count);
        let phrase = std::mem::take(&mut self.frames);
        if self.speech >= MIN_SPEECH {
            let voiced = phrase.iter().map(|f| f.db).filter(|db| *db > threshold);
            let speech_db = loud_db(voiced);
            if self.gain {
                self.spoken.push((end, speech_db));
            }
            heard.push(Heard::Phrase(Phrase {
                started,
                sound: phrase.iter().flat_map(|f| f.sound).collect(),
                speech_db,
            }));
        }
        let loud = rest.iter().filter(|f| f.db > threshold).count();
        self.silence = 0;
        if loud > 0 {
            self.started = Some(end - seconds(rest.len()));
            self.speech = loud as u32;
        } else {
            self.started = None;
            self.speech = 0;
            heard.push(Heard::Speech(false));
            rest.drain(..rest.len().saturating_sub(PRE_ROLL));
        }
        self.frames = rest;
    }
}

fn seconds(frames: usize) -> f64 {
    (frames * FRAME) as f64 / RATE as f64
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Усиление после шести секунд ровного звука уровня db; None - полная тишина.
    fn gain_after(db: Option<f64>) -> f64 {
        let level = db.map_or(0.0, |db| 10f64.powf(db / 20.0)) as f32;
        let mut segmenter = Segmenter::new(true, false);
        let mut heard = Vec::new();
        for i in 1..=200 {
            segmenter.push(&[level; FRAME], seconds(i), &mut heard);
        }
        assert!(heard.is_empty(), "{heard:?}");
        segmenter.gain_db
    }

    #[test]
    fn gain_has_limits() {
        // шум после усиления не громче GAIN_NOISE_CEIL_DB
        assert!((gain_after(Some(-62.0)) - 17.0).abs() < 0.01);
        assert!((gain_after(None) - GAIN_MAX_DB).abs() < 0.01);
        assert!((gain_after(Some(-90.0)) - GAIN_MAX_DB).abs() < 0.01);
    }
}
