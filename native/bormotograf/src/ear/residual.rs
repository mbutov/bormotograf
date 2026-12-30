//! Остаток вычтенного звука: фраза, в которой после подавителя эха речи не осталось.

use super::level::sound_db;
use super::{QUIET_DB, RATE, REMOVED_DB};

/// Звук доходит до микрофона с задержкой: образец к фразе - с такого запаса до её начала.
pub const TAIL: usize = RATE / 2;
const WINDOW: usize = RATE / 2;
/// Остаток тише образца на столько: на записи с роликом в динамиках остатки были на 28-32 дБ
/// тише выхода, речь пользователя - на 11-19 дБ.
const RESIDUAL_DB: f64 = 22.0;

/// Во фразе phrase только остаток образца reference (с TAIL отсчётов до её начала); raw - та же
/// фраза до подавителя.
///
/// Остаток - если в каждом окне, где что-то слышно, фраза и намного тише образца, и намного тише
/// сырого микрофона. Одного сравнения с образцом мало: это цифровой звук, а на тихом микрофоне
/// (массив микрофонов ноутбука) живой пользователь тоже тише его на 20 дБ и больше. По окнам -
/// потому что остаток эха и пользователь бывают одной фразой.
pub fn is_residual(phrase: &[f32], raw: &[f32], reference: &[f32]) -> bool {
    let starts = (0..phrase.len().saturating_sub(WINDOW / 5)).step_by(WINDOW);
    let mut heard = starts
        .map(|at| {
            let window = |sound: &[f32], length: usize| {
                let end = (at + length).min(sound.len());
                sound_db(sound.get(at..end).unwrap_or_default())
            };
            let (after, before) = (window(phrase, WINDOW), window(raw, WINDOW));
            (after, before, window(reference, WINDOW + TAIL))
        })
        .filter(|(after, _, _)| *after > QUIET_DB)
        .peekable();
    if heard.peek().is_none() {
        // ни одного слышного окна: остаток (вычтено всё), только если образец в это время
        // звучал; иначе это тихая речь при молчащем агенте и выходе - её выбрасывать нельзя
        return sound_db(reference) > QUIET_DB;
    }
    heard.all(|(after, before, reference)| {
        reference > QUIET_DB && after < reference - RESIDUAL_DB && after < before - REMOVED_DB
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Ровный звук уровня db.
    fn level(db: f64, count: usize) -> Vec<f32> {
        vec![10_f64.powf(db / 20.0) as f32; count]
    }

    #[test]
    fn residual_or_speech() {
        let loud = level(-20.0, RATE + TAIL);
        let verdict = |after: f64, before: f64, reference: &[f32]| {
            is_residual(&level(after, RATE), &level(before, RATE), reference)
        };
        assert!(verdict(-45.0, -30.0, &loud));
        assert!(!verdict(-35.0, -30.0, &loud)); // громче остатка
        assert!(!verdict(-45.0, -40.0, &loud)); // тихий микрофон: подавитель почти не срезал
        assert!(!verdict(-45.0, -30.0, &level(-60.0, RATE + TAIL))); // агент молчал
        let mut mixed = level(-45.0, RATE);
        mixed[RATE / 2..].fill(0.05); // эхо, а за ним пользователь
        assert!(!is_residual(&mixed, &level(-20.0, RATE), &loud));
    }

    #[test]
    fn quiet_phrase_only_with_sounding_reference() {
        let phrase = level(-54.0, RATE);
        assert!(!is_residual(&phrase, &phrase, &vec![0.0; RATE + TAIL]));
        assert!(is_residual(&phrase, &phrase, &level(-20.0, RATE + TAIL)));
    }
}
