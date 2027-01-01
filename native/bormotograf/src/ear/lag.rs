//! Насколько эхо опаздывает за голосом агента (#278).
//!
//! Образец для подавителя привязан к началу ответа. Звук на той машине запнулся (кусок по ssh не
//! успел) или выход запаздывает (Bluetooth) - эхо идёт позже образца, подавитель его не вычитает,
//! и собственный голос агента выглядит речью пользователя.
//!
//! Место звука микрофона в голосе агента находит взаимная корреляция с выравниванием спектра
//! (GCC-PHAT): у эха, даже искажённого динамиком и комнатой, - один острый пик, у речи другого
//! человека пика нет.
//!
//! Эхо каждого ответа приводится к одной и той же задержке: отметка начала дрожит, а подавитель,
//! у которого от ответа к ответу меняется задержка, каждый раз подстраивается заново (#290).
//! Поэтому начало ответа ждёт: сначала найти в нём эхо и сдвинуть образец, потом вычитать.

use std::collections::VecDeque;
use std::sync::Arc;

use realfft::num_complex::Complex;
use realfft::{ComplexToReal, RealFftPlanner, RealToComplex};

use super::said::Said;
use super::{FRAME, RATE};

/// Столько последнего звука микрофона сверяется с голосом агента: окно решения о перебивании.
const WINDOW: usize = 15 * FRAME;
/// Эхо раньше образца: отметка начала опоздала.
const EARLY: usize = RATE / 2;
/// Эхо позже образца.
const LATE: usize = 26 * RATE / 10;
/// Длина преобразования: окно и все его возможные места.
const SIZE: usize = 1 << 16;
/// Полоса речи, которую играют и маленькие динамики, Гц.
const BAND: (usize, usize) = (300, 6000);
/// Самый высокий пик выше среднего уровня корреляции во столько раз - эхо. У эха - 20-110, у
/// речи другого человека - до 14.
const SHARP: f64 = 18.0;
/// Задержка, с которой подавитель справляется сам, с. Меньше - эхо следующего ответа может оказаться
/// раньше образца.
const EASY_S: std::ops::RangeInclusive<f64> = 0.02..=0.25;
/// Сюда сдвигать эхо, которое сразу опаздывает больше, с.
const USUAL_S: f64 = 0.1;
/// Отражения от стен идут сразу за прямым звуком: это не новое место, с.
const SAME_S: f64 = 0.04;
/// Проверять, не сдвинулось ли эхо, раз в столько кадров.
const CHECK_FRAMES: usize = 16;
/// Начало ответа ждёт места эха не дольше: потом пользователь уже может перебить, с.
const HOLD_S: f64 = 0.95;
/// И проверяется с таким шагом.
const HOLD_STEP: usize = 3 * FRAME;

const _: () = assert!(2 * WINDOW + EARLY + LATE <= SIZE);

pub struct Lag {
    forward: Arc<dyn RealToComplex<f32>>,
    inverse: Arc<dyn ComplexToReal<f32>>,
    /// Плавные края окна: резкий край сам даёт пик на каждом начале слова.
    window: Vec<f32>,
    /// Последний звук микрофона, пока звучит ответ.
    recent: VecDeque<f32>,
    /// Начало ответа и найденная в нём задержка эха, с.
    answer: Option<f64>,
    path: Option<f64>,
    /// Задержка эха, к которой подстроился подавитель: общая для всех ответов, с.
    place: Option<f64>,
    /// Насколько сдвинуто начало прошлого ответа: следующий, скорее всего, опоздает так же, с.
    usual_shift: f64,
    until_check: usize,
    /// До этого момента начало ответа проверено, эха не нашлось.
    checked: f64,
}

impl Lag {
    pub fn new() -> Self {
        let mut planner = RealFftPlanner::new();
        Self {
            forward: planner.plan_fft_forward(SIZE),
            inverse: planner.plan_fft_inverse(SIZE),
            window: (0..WINDOW).map(smooth).collect(),
            recent: VecDeque::with_capacity(WINDOW + FRAME),
            answer: None,
            path: None,
            place: None,
            usual_shift: 0.0,
            until_check: CHECK_FRAMES,
            checked: 0.0,
        }
    }

    /// Звук микрофона waiting с момента begin ещё не разобран: сколько его отсчётов отдать сейчас.
    /// Начало нового ответа остаётся ждать, пока образец не встанет на место.
    pub fn ready(&mut self, waiting: &[f32], begin: f64, said: &mut Said) -> usize {
        let end = begin + seconds(waiting.len());
        let Some(answer) = said.playing(end) else {
            return waiting.len();
        };
        self.start(answer, said);
        let first = answer + self.usual_shift.max(0.0);
        let from = ((first - begin).max(0.0) * RATE as f64) as usize;
        let mut until = from + WINDOW;
        while self.path.is_none() && until <= waiting.len() {
            let t = begin + seconds(until);
            if t > first + HOLD_S {
                break;
            }
            if t > self.checked {
                self.checked = t;
                self.settle(&waiting[until - WINDOW..until], t, answer, said);
            }
            until += HOLD_STEP;
        }
        if self.path.is_some() || end >= first + HOLD_S {
            return waiting.len();
        }
        from.min(waiting.len())
    }

    /// Дальше - ответ, начавшийся в answer.
    fn start(&mut self, answer: f64, said: &mut Said) {
        if self.answer == Some(answer) {
            return;
        }
        self.answer = Some(answer);
        self.path = None;
        self.recent.clear();
        said.shift(answer, answer, self.usual_shift);
    }

    /// Эхо ответа слышно в window, который кончился в момент t, - привести его к общей задержке.
    /// Насколько сдвинут образец; None - эха не слышно.
    fn settle(&mut self, window: &[f32], t: f64, answer: f64, said: &mut Said) -> Option<f64> {
        let found = self.locate(window, t, said)?;
        let place = *self.place.get_or_insert(match found {
            late if late > *EASY_S.end() => USUAL_S,
            _ => found.max(*EASY_S.start()),
        });
        let by = found - place;
        self.path = Some(place);
        self.usual_shift += by;
        said.shift(answer, answer, by);
        Some(by)
    }

    /// Кадр сырого микрофона к моменту t, пока звучит ответ, начавшийся в answer. Время от времени
    /// - проверка: эхо сдвинулось - образец сдвигается за ним, и ответ - true.
    pub fn hear(&mut self, t: f64, raw: &[f32], answer: f64, said: &mut Said) -> bool {
        self.start(answer, said);
        self.recent.extend(raw);
        let extra = self.recent.len().saturating_sub(WINDOW);
        self.recent.drain(..extra);
        self.until_check -= 1;
        if self.until_check > 0 {
            return false;
        }
        self.until_check = CHECK_FRAMES;
        self.follow(t, said)
    }

    /// В последнем звуке микрофона - голос агента на новом месте; образец сдвинут туда же.
    pub fn follow(&mut self, t: f64, said: &mut Said) -> bool {
        let (Some(answer), true) = (self.answer, self.recent.len() == WINDOW) else {
            return false;
        };
        let recent: Vec<f32> = self.recent.iter().copied().collect();
        let Some(path) = self.path else {
            let moved = self.settle(&recent, t, answer, said);
            return moved.is_some_and(|by| by.abs() > SAME_S);
        };
        let Some(found) = self.locate(&recent, t, said) else {
            return false;
        };
        if (found - path).abs() <= SAME_S {
            return false;
        }
        // сдвигать с того места ответа, которое слышно сейчас: до него всё уже прозвучало
        let by = found - path;
        said.shift(answer, t - seconds(WINDOW) - by.max(0.0), by);
        true
    }

    /// Насколько звук микрофона window, который кончился в момент t, опаздывает за голосом агента;
    /// None - голоса агента в нём не слышно.
    fn locate(&self, window: &[f32], t: f64, said: &Said) -> Option<f64> {
        let begin = t - seconds(WINDOW) - seconds(LATE);
        let agent = &said.sound(begin, LATE + WINDOW + EARLY);
        let recent: Vec<f32> = window
            .iter()
            .zip(&self.window)
            .map(|(x, w)| x * w)
            .collect();
        let (mic, mut product) = (self.spectrum(&recent)?, self.spectrum(agent)?);
        for (bin, (mic, agent)) in mic.iter().zip(&mut product).enumerate() {
            let is_speech = (BAND.0..BAND.1).contains(&(bin * RATE / SIZE));
            let cross = *agent * mic.conj();
            let size = cross.norm();
            *agent = match is_speech && size > 0.0 {
                true => cross / size,
                false => Complex::default(),
            };
        }
        let mut places = self.inverse.make_output_vec();
        self.inverse.process(&mut product, &mut places).ok()?;
        let places = &places[..=LATE + EARLY];
        let lag = |at: usize| (LATE as f64 - at as f64) / RATE as f64;
        let level = super::level::power(places).sqrt();
        let sizes = places.iter().map(|value| f64::from(value.abs()));
        let (at, peak) = sizes.enumerate().max_by(|a, b| a.1.total_cmp(&b.1))?;
        (level > 0.0 && peak > SHARP * level).then(|| lag(at))
    }

    fn spectrum(&self, sound: &[f32]) -> Option<Vec<Complex<f32>>> {
        let mut input = self.forward.make_input_vec();
        input[..sound.len()].copy_from_slice(sound);
        let mut spectrum = self.forward.make_output_vec();
        self.forward.process(&mut input, &mut spectrum).ok()?;
        Some(spectrum)
    }
}

/// Окно Ханна.
fn smooth(at: usize) -> f32 {
    let turn = std::f32::consts::TAU * at as f32 / (WINDOW - 1) as f32;
    0.5 - 0.5 * turn.cos()
}

fn seconds(count: usize) -> f64 {
    count as f64 / RATE as f64
}
