//! Уровни звука и порядковые статистики по ним.

use super::{FRAME, GAIN_MAX_DB, GAIN_TARGET_DB};

/// Усиленная фраза не перегружается.
const PEAK_LIMIT: f64 = 0.97;

/// Средняя мощность.
pub fn power(sound: &[f32]) -> f64 {
    let sum: f64 = sound.iter().map(|x| f64::from(*x).powi(2)).sum();
    sum / sound.len().max(1) as f64
}

/// Уровень кадра, дБ; ровная тишина - -100.
pub fn frame_db(frame: &[f32]) -> f64 {
    match power(frame) {
        power if power > 0.0 => 10.0 * power.log10(),
        _ => -100.0,
    }
}

/// Уровень мощности, дБ; тишина - -120.
pub fn power_db(power: f64) -> f64 {
    10.0 * (power + 1e-12).log10()
}

/// Уровень звука, дБ; тишина - -120.
pub fn sound_db(sound: &[f32]) -> f64 {
    power_db(power(sound))
}

pub fn sorted(values: impl IntoIterator<Item = f64>) -> Vec<f64> {
    let mut values: Vec<f64> = values.into_iter().collect();
    values.sort_by(f64::total_cmp);
    values
}

/// Доля share (0..1) значений не больше результата, между соседними - линейно.
fn quantile(values: impl IntoIterator<Item = f64>, share: f64) -> Option<f64> {
    let values = sorted(values);
    let at = share * values.len().checked_sub(1)? as f64;
    let (low, high) = (values[at.floor() as usize], values[at.ceil() as usize]);
    Some(low + (high - low) * at.fract())
}

pub fn median(values: impl IntoIterator<Item = f64>) -> Option<f64> {
    quantile(values, 0.5)
}

/// Уровень речи по уровням её кадров: 95-й перцентиль (громкие слоги, не щелчок).
pub fn loud_db(levels: impl IntoIterator<Item = f64>) -> f64 {
    quantile(levels, 0.95).unwrap_or(-100.0)
}

/// Самый громкий отсчёт.
pub fn peak(sound: &[f32]) -> f32 {
    sound.iter().fold(0.0, |peak, x| peak.max(x.abs()))
}

/// Фраза тихого микрофона - до рабочего уровня распознавания: громкие кадры к GAIN_TARGET_DB, не
/// больше чем на GAIN_MAX_DB и без перегруза. Громкую фразу не трогает.
pub fn normalize(phrase: &mut [f32]) {
    let frames = phrase.as_chunks::<FRAME>().0;
    if frames.is_empty() {
        return;
    }
    let powers = frames.iter().map(|frame| power(frame)).filter(|p| *p > 0.0);
    let loud = loud_db(powers.map(|p| 10.0 * p.log10()));
    let gain_db = (GAIN_TARGET_DB - loud).min(GAIN_MAX_DB);
    let peak = f64::from(peak(phrase));
    if gain_db <= 0.0 || peak == 0.0 {
        return;
    }
    let gain = 10f64.powf(gain_db / 20.0).min(PEAK_LIMIT / peak);
    if gain > 1.0 {
        phrase.iter_mut().for_each(|x| *x *= gain as f32);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn levels() {
        assert_eq!(frame_db(&[0.0; 10]), -100.0);
        assert!((sound_db(&[0.0; 10]) + 120.0).abs() < 1e-9);
        assert!((frame_db(&[0.1, -0.1]) + 20.0).abs() < 1e-5);
    }

    #[test]
    fn quantiles() {
        assert_eq!(median([3.0, 1.0, 2.0]), Some(2.0));
        assert_eq!(median([4.0, 1.0, 2.0, 3.0]), Some(2.5));
        assert_eq!(median([]), None);
        let hundred = (0..=100).map(f64::from);
        assert!((loud_db(hundred) - 95.0).abs() < 1e-9);
        assert_eq!(loud_db([]), -100.0);
    }

    #[test]
    fn quiet_phrase_raised() {
        let tone = |level: f32| -> Vec<f32> {
            (0..16000).map(|i| (i as f32 * 0.3).sin() * level).collect()
        };
        let mut quiet = tone(0.01);
        normalize(&mut quiet);
        assert!((sound_db(&quiet) - GAIN_TARGET_DB).abs() < 0.1);
        let mut loud = tone(0.5);
        normalize(&mut loud);
        assert_eq!(loud, tone(0.5));
        let mut faint = tone(0.0001);
        normalize(&mut faint); // не больше чем на GAIN_MAX_DB
        assert!((peak(&faint) / 0.0001 - 31.6).abs() < 0.1);
        let mut click = tone(0.001);
        click[100] = 0.5;
        normalize(&mut click); // щелчок не перегружается
        assert!((peak(&click) - 0.97).abs() < 1e-4);
        let mut silent = [0.0; 1000];
        normalize(&mut silent);
        assert_eq!(silent, [0.0; 1000]);
    }
}
