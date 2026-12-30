//! Отсев фраз микрофона, которые повторяют собеседника: его голос из динамиков.

use std::collections::HashSet;

use super::Phrase;
use crate::ear::level::power;
use crate::voice::sherpa::RATE;

/// Эхо приходит почти одновременно с оригиналом, с.
const GAP_S: f64 = 1.0;
/// Окно огибающей: 20 мс.
const ENVELOPE_WINDOW: usize = 320;
/// Задержка эха до 0,5 с: буфер вывода и путь от динамика до микрофона.
const LAG_WINDOWS: usize = 25;
/// Огибающие так похожи - эхо, даже если текст распознан иначе.
const SIMILAR: f64 = 0.6;
/// То же при совпадении слов: "Кирилл, привет" в ответ на "Привет" - не эхо.
const SIMILAR_WITH_WORDS: f64 = 0.3;
/// Сравнивать меньше окон или почти ровную громкость нет смысла.
const MIN_WINDOWS: usize = 10;
const MIN_DEVIATION: f64 = 1e-3;

/// Фразы микрофона без тех, что повторяют собеседника в то же время: громкость повторяет выход,
/// или слова - собеседника, а громкость хоть немного похожа.
pub fn drop_echo(mine: Vec<Phrase>, theirs: &[Phrase], mic: &[f32], out: &[f32]) -> Vec<Phrase> {
    mine.into_iter()
        .filter(|phrase| {
            let similar = similarity(piece(mic, phrase), piece(out, phrase));
            let threshold = match same_words(phrase, theirs) {
                true => SIMILAR_WITH_WORDS,
                false => SIMILAR,
            };
            !words(&phrase.text).is_empty() && similar <= threshold
        })
        .collect()
}

/// Не меньше половины слов фразы сказал и собеседник, почти в то же время.
fn same_words(phrase: &Phrase, theirs: &[Phrase]) -> bool {
    let said = words(&phrase.text);
    theirs
        .iter()
        .filter(|other| other.start - GAP_S < phrase.end && phrase.start < other.end + GAP_S)
        .any(|other| words(&other.text).intersection(&said).count() * 2 >= said.len())
}

fn words(text: &str) -> HashSet<String> {
    text.to_lowercase()
        .split(|c: char| !c.is_alphanumeric() && c != '_')
        .filter(|word| !word.is_empty())
        .map(str::to_string)
        .collect()
}

/// Звук дорожки за время фразы, сколько его есть.
fn piece<'a>(track: &'a [f32], phrase: &Phrase) -> &'a [f32] {
    let place = |seconds: f64| ((seconds * f64::from(RATE)) as usize).min(track.len());
    &track[place(phrase.start)..place(phrase.end)]
}

/// Сходство огибающих фразы микрофона и выхода за то же время, 0..1.
///
/// Эхо повторяет громкость выхода с задержкой; от уровней микрофона и выхода сходство не зависит.
/// Своя речь на фоне собеседника и тишина на выходе дают около нуля.
fn similarity(mic: &[f32], out: &[f32]) -> f64 {
    let (mic, out) = (envelope(mic), envelope(out));
    (0..=LAG_WINDOWS.min(mic.len()))
        .filter_map(|lag| correlation(&mic[lag..], &out))
        .fold(0.0, f64::max)
}

/// Логарифм громкости по окнам.
fn envelope(sound: &[f32]) -> Vec<f64> {
    let windows = sound.as_chunks::<ENVELOPE_WINDOW>().0;
    windows.iter().map(|x| (power(x) + 1e-8).ln()).collect()
}

/// Корреляция начал одинаковой длины; None - сравнивать нечего.
fn correlation(a: &[f64], b: &[f64]) -> Option<f64> {
    let count = a.len().min(b.len());
    if count < MIN_WINDOWS {
        return None;
    }
    let (a, b) = (centered(&a[..count]), centered(&b[..count]));
    let product = |x: &[f64], y: &[f64]| x.iter().zip(y).map(|(x, y)| x * y).sum::<f64>();
    let deviation = |x: &[f64]| (product(x, x) / count as f64).sqrt();
    let (of_a, of_b) = (deviation(&a), deviation(&b));
    (of_a >= MIN_DEVIATION && of_b >= MIN_DEVIATION)
        .then(|| product(&a, &b) / count as f64 / (of_a * of_b))
}

fn centered(values: &[f64]) -> Vec<f64> {
    let mean = values.iter().sum::<f64>() / values.len() as f64;
    values.iter().map(|x| x - mean).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    const LAG: usize = 1280;

    /// Псевдослучайный шум со слогами: громкость меняется каждые 0,15-0,4 с.
    fn bursts(mut state: u32) -> Vec<f32> {
        let mut next = move || {
            state = state.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            (state >> 16) as f32 / 65536.0
        };
        let mut sound = Vec::new();
        while sound.len() < 3 * RATE as usize {
            let loud = if next() < 0.5 { 0.01 } else { 0.3 };
            for _ in 0..((0.15 + 0.25 * next()) * RATE as f32) as usize {
                sound.push((next() - 0.5) * loud);
            }
        }
        sound.truncate(3 * RATE as usize);
        sound
    }

    fn said(text: &str) -> Vec<Phrase> {
        vec![Phrase::new(0.0, 3.0, text)]
    }

    /// Остались ли слова микрофона: собеседник сказал their, его звук - out.
    fn kept(mine: &str, their: &str, mic: &[f32], out: &[f32]) -> bool {
        !drop_echo(said(mine), &said(their), mic, out).is_empty()
    }

    #[test]
    fn echo_with_other_words_is_dropped() {
        let out = bursts(1);
        let mut mic = vec![0.0; LAG];
        mic.extend(out[..out.len() - LAG].iter().map(|x| x * 0.2));
        let theirs = "Привет, занимался задачей";
        assert!(!kept("привет занимался за дачей", theirs, &mic, &out));
        assert!(!kept("при вед за ним", theirs, &mic, &out));
        assert!(!kept("...", theirs, &bursts(2), &out));
    }

    #[test]
    fn own_reply_is_kept() {
        let (mic, out) = (bursts(2), bursts(1));
        assert!(kept("Кирилл, привет", "Привет", &mic, &out));
        // собеседник молчал, а дорожка его короче
        assert!(kept("Привет", "Привет", &mic, &vec![0.0; mic.len()]));
        assert!(kept("Привет", "Привет", &mic, &out[..100]));
        assert!(kept("Привет", "Привет", &[], &[]));
    }

    #[test]
    fn words_near_in_time() {
        let mine = Phrase::new(5.0, 6.0, "да, конечно");
        let near = |start, end, text| same_words(&mine, &[Phrase::new(start, end, text)]);
        assert!(near(4.0, 4.5, "Конечно!"));
        assert!(near(6.9, 7.5, "Да"));
        assert!(!near(3.0, 3.9, "Да, конечно"));
        assert!(!near(5.0, 6.0, "нет"));
    }
}
