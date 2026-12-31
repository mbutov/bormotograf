//! Пользователь заговорил поверх ответа агента: микрофон после подавителя эха.
//!
//! Перебил - если за BARGE_FRAMES кадров речь занимает BARGE_SPEECH кадров и ответ звучит
//! дольше GRACE_S.
//!
//! Пока остаток эха не известен (первые ECHO_KNOWN кадров), речь - ещё и если подавитель
//! срезал меньше REMOVED_DB: голос агента он срезает на 10-15 дБ от сырого микрофона, речь
//! пользователя - на 1-5 дБ. Когда остаток известен, это сравнение не нужно и мешает: в комнате
//! с отзвуком AEC3 при двойной речи срезает и пользователя на 9-13 дБ, а при громком динамике -
//! на 15-20 дБ, и перебить не удавалось (#118).
//!
//! Речь - кадр выше порога нарезчика и громче ожидаемого остатка эха на ECHO_MARGIN_DB. Остаток
//! эха - насколько микрофон после подавителя тише образца голоса агента (медиана за ECHO_FIT
//! кадров ответа, с первой его секунды). Где подавитель не сходится (Mac mini, гарнитура на
//! столе слышит динамики громко, #92), эхо срезано на 0-5 дБ, выше порога нарезчика, и без этой
//! проверки ответ обрывался собственным голосом.
//!
//! Эха нет (наушники) - подавитель этого ещё не знает и первые 6-7 с ответа глушит самого
//! пользователя (#251). Тогда речь видна в сыром микрофоне: связь его с образцом (медиана, как у
//! остатка эха) говорит, что эхо тише порога речи (или микрофон при звучащем агенте не громче
//! шума), значит, кадр громче порога, шума и эха - пользователь.
//!
//! Эхо отстало от образца - это не пользователь: образец сдвигает lag.rs, и ответу снова даётся
//! GRACE_S.
//!
//! Постоянный шум подавитель то глушит, то отпускает, и отпущенный выше порога нарезчика:
//! речью считается только кадр громче шума сырого микрофона (#252).

use std::collections::VecDeque;

use super::level::{median, power, power_db, sorted};
use super::{QUIET_DB, REMOVED_DB};

/// 0,45 с.
const BARGE_FRAMES: usize = 15;
const BARGE_SPEECH: f64 = 0.7;
/// Первую секунду ответа подавитель ещё не сошёлся: эхо проходит почти целиком.
const GRACE_S: f64 = 1.0;
/// Образец к кадру микрофона - за столько кадров: эхо приходит позже и с отзвуком.
const ECHO_WINDOW: usize = 5;
const ECHO_FIT: usize = 300;
const ECHO_KNOWN: usize = 30;
const ECHO_MARGIN_DB: f64 = 6.0;
/// Без эха речь громче шума сырого микрофона на столько (как порог нарезчика).
const RAW_NOISE_MARGIN_DB: f64 = 12.0;
/// Кадр сырого микрофона не громче его шума на столько - это шум.
const RAW_NOISE_ONLY_DB: f64 = 3.0;
/// Агент звучит, а сырой микрофон в среднем громче своего шума меньше чем на столько - эха нет.
const RAW_QUIET_ECHO_DB: f64 = 3.0;

/// Кадр микрофона до и после подавителя и голос агента к нему.
#[derive(Clone, Copy)]
pub struct Moment<'a> {
    pub raw: &'a [f32],
    pub after: &'a [f32],
    pub agent: &'a [f32],
}

/// Сколько эха ждать в микрофоне, дБ: после подавителя и до него.
struct Expected {
    after: f64,
    raw: f64,
}

struct Frame {
    is_speech: bool,
    raw: f64,
    after: f64,
    echo_known: bool,
}

/// Значения последних кадров, не больше limit.
struct Recent<T> {
    limit: usize,
    values: VecDeque<T>,
}

impl<T> Recent<T> {
    fn new(limit: usize) -> Self {
        Self {
            limit,
            values: VecDeque::with_capacity(limit + 1),
        }
    }

    fn push(&mut self, value: T) {
        self.values.push_back(value);
        if self.values.len() > self.limit {
            self.values.pop_front();
        }
    }
}

pub struct BargeIn {
    frames: Recent<Frame>,
    /// Мощность образца.
    agent: Recent<f64>,
    /// Микрофон минус образец, дБ: после подавителя и до него.
    residual: Recent<f64>,
    coupling: Recent<f64>,
    /// Сырой микрофон, дБ.
    raw: Recent<f64>,
    /// Начало ответа, который уже перебит: он ещё звучит, пока не оборвётся.
    interrupted: Option<f64>,
    /// Образец сдвинут в этот момент: подавитель подстраивается заново.
    moved: f64,
}

impl BargeIn {
    pub fn new() -> Self {
        Self {
            frames: Recent::new(BARGE_FRAMES),
            agent: Recent::new(ECHO_WINDOW),
            residual: Recent::new(ECHO_FIT),
            coupling: Recent::new(ECHO_FIT),
            raw: Recent::new(ECHO_FIT),
            interrupted: None,
            moved: f64::NEG_INFINITY,
        }
    }

    /// Кадр к моменту t: true - пользователь перебил ответ, начавшийся в answer; threshold -
    /// порог речи нарезчика.
    pub fn watch(
        &mut self,
        t: f64,
        answer: Option<f64>,
        threshold: f64,
        moment: Moment<'_>,
    ) -> bool {
        let Some(answer) = answer.filter(|answer| Some(*answer) != self.interrupted) else {
            self.frames.values.clear();
            return false;
        };
        // первая секунда ответа и после сдвига: перебивать нельзя, но остаток эха - запомнить
        let expected = self.learn(moment);
        if t - answer.max(self.moved) < GRACE_S {
            self.frames.values.clear();
            return false;
        }
        let is_barge = self.judge(threshold, moment, expected.as_ref());
        if is_barge {
            self.frames.values.clear();
        }
        is_barge
    }

    /// В момент t образец сдвинут за эхом (lag.rs).
    pub fn moved(&mut self, t: f64) {
        self.moved = t;
        self.residual.values.clear(); // мерился по образцу не на своём месте
        self.coupling.values.clear();
    }

    /// Ответ, начавшийся в answer, перебит: больше о нём не сообщать.
    pub fn done(&mut self, answer: f64) {
        self.interrupted = Some(answer);
    }

    /// Запомнить остаток эха, пока звучит ответ.
    fn learn(&mut self, moment: Moment<'_>) -> Option<Expected> {
        self.agent.push(power(moment.agent));
        let agent = power_db(self.agent.values.iter().copied().fold(0.0, f64::max));
        let raw = power_db(power(moment.raw));
        self.raw.push(raw);
        if agent <= QUIET_DB {
            return None;
        }
        // агент звучит: в микрофоне его эхо и, может быть, пользователь
        self.residual.push(power_db(power(moment.after)) - agent);
        self.coupling.push(raw - agent);
        if self.residual.values.len() < ECHO_KNOWN {
            return None;
        }
        Some(Expected {
            after: agent + median(self.residual.values.iter().copied())?,
            raw: agent + median(self.coupling.values.iter().copied())?,
        })
    }

    fn judge(&mut self, threshold: f64, moment: Moment<'_>, expected: Option<&Expected>) -> bool {
        let (raw, after) = (power(moment.raw), power(moment.after));
        // шум сырого микрофона: пятая часть кадров ответа тише него
        let noise = sorted(self.raw.values.iter().copied())[self.raw.values.len() / 5];
        let is_loud = power_db(after) > threshold
            && expected.is_none_or(|echo| power_db(after) > echo.after + ECHO_MARGIN_DB)
            && power_db(raw) > noise + RAW_NOISE_ONLY_DB;
        let is_heard_raw =
            || expected.is_some_and(|echo| self.no_echo(power_db(raw), noise, echo.raw, threshold));
        let is_speech = is_loud || is_heard_raw();
        self.frames.push(Frame {
            is_speech,
            raw,
            after,
            echo_known: expected.is_some(),
        });
        let frames = &self.frames.values;
        let speech = frames.iter().filter(|frame| frame.is_speech).count();
        if frames.len() < BARGE_FRAMES || (speech as f64) < BARGE_SPEECH * BARGE_FRAMES as f64 {
            return false;
        }
        // остаток эха известен во всём окне: речь уже громче его
        let total = |value: fn(&Frame) -> f64| power_db(frames.iter().map(value).sum::<f64>());
        frames.iter().all(|frame| frame.echo_known)
            || total(|frame| frame.after) - total(|frame| frame.raw) > -REMOVED_DB
    }

    /// Эха в микрофоне не слышно (наушники), а кадр - громче порога речи, шума и ожидаемого эха.
    fn no_echo(&self, raw: f64, noise: f64, echo: f64, threshold: f64) -> bool {
        let middle = median(self.raw.values.iter().copied()).unwrap_or(raw);
        // в шуме связь с образцом - это сам шум: эха нет, если агент не поднимает микрофон над шумом
        if echo >= threshold && middle >= noise + RAW_QUIET_ECHO_DB {
            return false;
        }
        raw > threshold
            .max(noise + RAW_NOISE_MARGIN_DB)
            .max(echo + ECHO_MARGIN_DB)
    }
}
