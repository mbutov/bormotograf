//! Насколько эхо опаздывает за голосом агента (#278).
//!
//! Образец для подавителя привязан к началу ответа. Звук на той машине запнулся (кусок по ssh не
//! успел) или выход запаздывает (Bluetooth) - эхо идёт позже образца, подавитель его не вычитает,
//! и собственный голос агента выглядит речью пользователя.
//!
//! Место звука микрофона в голосе агента находит взаимная корреляция с выравниванием спектра
//! (GCC-PHAT): у эха, даже искажённого динамиком и комнатой, - один острый пик, у речи другого
//! человека пика нет.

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
/// Задержка, с которой подавитель справляется сам, с.
const EASY_S: std::ops::RangeInclusive<f64> = 0.0..=0.25;
/// Сюда сдвигать эхо, которое сразу опаздывает больше, с.
const USUAL_S: f64 = 0.1;
/// Отражения от стен идут сразу за прямым звуком: это не новое место, с.
const SAME_S: f64 = 0.04;
/// Проверять, не сдвинулось ли эхо, раз в столько кадров.
const CHECK_FRAMES: usize = 16;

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
    until_check: usize,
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
            until_check: CHECK_FRAMES,
        }
    }

    /// Кадр сырого микрофона к моменту t, пока звучит ответ, начавшийся в answer. Время от времени
    /// - проверка: эхо сдвинулось - образец сдвигается за ним, и ответ - true.
    pub fn hear(&mut self, t: f64, raw: &[f32], answer: f64, said: &mut Said) -> bool {
        if self.answer != Some(answer) {
            self.answer = Some(answer);
            self.path = None;
            self.recent.clear();
        }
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
        let begin = t - seconds(WINDOW);
        let agent = said.sound(begin - seconds(LATE), LATE + WINDOW + EARLY);
        let Some(found) = self.find(&agent) else {
            return false;
        };
        let Some(path) = self.path else {
            if EASY_S.contains(&found) {
                self.path = Some(found);
                return false;
            }
            self.path = Some(USUAL_S);
            said.shift(answer, answer, found - USUAL_S);
            return true;
        };
        // сдвигать с того места ответа, которое слышно сейчас: до него всё уже прозвучало
        let by = found - path;
        said.shift(answer, begin - by.max(0.0), by);
        true
    }

    /// Насколько последний звук микрофона опаздывает за голосом агента agent, который начинается за
    /// LATE до него; None - голоса агента на новом месте в нём нет.
    fn find(&self, agent: &[f32]) -> Option<f64> {
        let recent: Vec<f32> = self
            .recent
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
        let is_new = self.path.is_none_or(|path| (lag(at) - path).abs() > SAME_S);
        (is_new && level > 0.0 && peak > SHARP * level).then(|| lag(at))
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
