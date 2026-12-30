//! Что и когда сказал агент, по машинам: его голос, вернувшийся в микрофон, - не речь пользователя.
//!
//! Сам звук вычитает разбор (ear); здесь он нужен, чтобы отдать его новому разбору, а слова -
//! чтобы узнать начало ответа, которое подавитель эха не успел вычесть.

use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex};

use super::{RATE, lock};
use crate::stream::now;

/// Сыгранное помнить столько.
const KEEP_S: f64 = 120.0;
/// Звук агента доходит до микрофона с задержкой.
const TAIL_S: f64 = 0.5;
/// Слова ответа "около фразы": темп речи неровный, с запасом.
const MARGIN_S: f64 = 1.0;
/// Столько слов фразы микрофона из слов агента - это его голос.
const REPEAT_SHARE: f64 = 0.6;
/// Искажённое эхо: слово агента с другим окончанием ("готова" - "готово" 0,83).
const SIMILAR: f64 = 0.8;
/// Короткие слова ("да", "нет", "так") - только точно.
const SIMILAR_MIN: usize = 4;

struct Answer {
    start: f64,
    sound: Arc<[f32]>,
    text: Vec<char>,
}

impl Answer {
    fn length(&self) -> f64 {
        self.sound.len() as f64 / RATE
    }
}

#[derive(Default)]
pub struct Said {
    answers: Mutex<HashMap<Option<String>, Vec<Answer>>>,
}

impl Said {
    /// На машине host (None - эта) в момент start начал звучать ответ text.
    pub fn add(&self, host: Option<&str>, start: f64, sound: Arc<[f32]>, text: &str) {
        let mut answers = lock(&self.answers);
        let answers = answers.entry(host.map(str::to_owned)).or_default();
        let text = text.chars().collect();
        answers.push(Answer { start, sound, text });
        answers.retain(|answer| answer.start + answer.length() >= now() - KEEP_S);
    }

    /// Недавние ответы: начало и звук 16 кГц.
    pub fn recent(&self, host: Option<&str>) -> Vec<(f64, Arc<[f32]>)> {
        let answers = lock(&self.answers);
        let answers = answers.get(&host.map(str::to_owned)).into_iter().flatten();
        answers
            .filter(|answer| answer.start + answer.length() >= now() - KEEP_S)
            .map(|answer| (answer.start, Arc::clone(&answer.sound)))
            .collect()
    }

    /// Ответ оборван в момент t: дальше его нет ни в звуке, ни в словах.
    pub fn cut(&self, host: Option<&str>, t: f64) {
        let mut answers = lock(&self.answers);
        for answer in answers
            .get_mut(&host.map(str::to_owned))
            .into_iter()
            .flatten()
        {
            if (answer.start..answer.start + answer.length()).contains(&t) {
                let keep = ((t - answer.start) * RATE) as usize;
                // слова - в той же доле, что и звук: темп остаётся прежним
                let letters = answer.text.len() * keep / answer.sound.len().max(1);
                answer.text.truncate(letters);
                answer.sound = answer.sound[..keep].into();
            }
        }
    }

    /// Что говорил агент, пока звучала фраза: из ответов, на которые она хотя бы наполовину пришлась.
    ///
    /// Суфлёр: пользователь повторяет подсказку собеседнику сразу после неё. Такая фраза лишь краем
    /// задевает ответ и не должна считаться его эхом. Из ответа - только слова, звучавшие около
    /// фразы: короткая реплика поверх длинного ответа ("Нет, не так") почти вся есть где-то в нём.
    pub fn text(&self, host: Option<&str>, start: f64, end: f64) -> String {
        let answers = lock(&self.answers);
        let answers = answers.get(&host.map(str::to_owned)).into_iter().flatten();
        let mut parts = Vec::new();
        for answer in answers {
            let (from, length) = (answer.start, answer.length());
            let overlap = end.min(from + length + TAIL_S) - start.max(from);
            if overlap < (end - start) / 2.0 || length == 0.0 {
                continue;
            }
            let per_s = answer.text.len() as f64 / length;
            let first = ((start - from - TAIL_S - MARGIN_S).max(0.0) * per_s) as usize;
            let last = ((end - from + MARGIN_S).min(length).max(0.0) * per_s) as usize;
            parts.push(whole_words(&answer.text, first, last));
        }
        parts.join(" ")
    }
}

/// Буквы first..last, крайние слова - целиком.
fn whole_words(text: &[char], first: usize, last: usize) -> String {
    let is_letter = |at: usize| text.get(at).is_some_and(|letter| letter.is_alphanumeric());
    let (mut first, mut last) = (first.min(text.len()), last.min(text.len()));
    while first > 0 && is_letter(first - 1) {
        first -= 1;
    }
    while is_letter(last) {
        last += 1;
    }
    text.get(first..last).unwrap_or_default().iter().collect()
}

/// Фраза почти целиком из слов агента: его голос, прошедший мимо подавителя.
pub fn repeats(phrase: &str, said: &str) -> bool {
    let phrase = words(phrase);
    let known: HashSet<Vec<char>> = words(said).into_iter().collect();
    let repeated = phrase.iter().filter(|word| is_known(word, &known)).count();
    !phrase.is_empty() && !known.is_empty() && repeated as f64 >= REPEAT_SHARE * phrase.len() as f64
}

fn words(text: &str) -> Vec<Vec<char>> {
    let text = text.to_lowercase().replace('ё', "е");
    text.split(|letter: char| !letter.is_alphanumeric() && letter != '_')
        .filter(|word| !word.is_empty())
        .map(|word| word.chars().collect())
        .collect()
}

/// Слово агента и в искажённом эхе: распознаватель меняет окончания. Длинное - похоже не меньше
/// SIMILAR (не "сделай" и "сделать": пользователь отвечает словами агента).
fn is_known(word: &Vec<char>, known: &HashSet<Vec<char>>) -> bool {
    if known.contains(word) {
        return true;
    }
    let long = |word: &[char]| word.len() >= SIMILAR_MIN;
    long(word)
        && known
            .iter()
            .any(|other| long(other) && similarity(word, other) >= SIMILAR)
}

/// Доля общих кусков двух слов: 1 - одинаковые, 0 - ни одной общей буквы.
fn similarity(a: &[char], b: &[char]) -> f64 {
    2.0 * common(a, b) as f64 / (a.len() + b.len()).max(1) as f64
}

/// Букв в самом длинном общем куске и, так же, слева и справа от него.
fn common(a: &[char], b: &[char]) -> usize {
    let mut best = (0, 0, 0);
    for i in 0..a.len() {
        for j in 0..b.len() {
            let same = a[i..].iter().zip(&b[j..]).take_while(|(x, y)| x == y);
            let length = same.count();
            if length > best.2 {
                best = (i, j, length);
            }
        }
    }
    match best {
        (_, _, 0) => 0,
        (i, j, length) => {
            common(&a[..i], &b[..j]) + length + common(&a[i + length..], &b[j + length..])
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn silence(seconds: f64) -> Arc<[f32]> {
        vec![0.0; (seconds * RATE) as usize].into()
    }

    #[test]
    fn agent_words_recognized() {
        let answer = "Сейчас я расскажу, как устроен фоновый процесс.";
        assert!(repeats("Сейчас я расскажу, как устроен", answer));
        assert!(!repeats("Плюс добавила задачку по", answer));
        assert!(!repeats("стоп", ""));
        assert!(!repeats("...", answer));
        // распознаватель поменял окончание (#92)
        assert!(repeats("Готова.", "Готово. Я прогнал все тесты."));
        assert!(repeats(
            "Я прогнала все тест",
            "Готово. Я прогнал все тесты."
        ));
        // а ответ пользователя словами агента - не эхо
        assert!(!repeats("Да, сделай отчёт", "Сделать отчёт за неделю?"));
        assert!(!repeats("Нет", "Нету данных.")); // короткие слова - только точно
    }

    #[test]
    fn words_near_phrase() {
        let (said, t) = (Said::default(), now());
        said.add(None, t, silence(1.0), "Привет.");
        assert_eq!(said.text(None, t + 0.5, t + 1.4), "Привет."); // эхо доходит с задержкой
        assert_eq!(said.text(None, t + 1.2, t + 3.0), ""); // повторяет подсказку после неё
        assert_eq!(said.text(Some("laptop"), t + 0.5, t + 1.4), "");
        // длинный ответ: фраза сравнивается только со словами около неё (#18)
        let answer = [
            "Сначала соберу проект. ".repeat(4),
            "Нет, не так делать не надо.".into(),
            " Потом прогоню тесты.".repeat(4),
        ];
        said.add(None, t + 10.0, silence(20.0), &answer.concat());
        let middle = said.text(None, t + 12.0, t + 13.0);
        assert!(
            middle.contains("соберу") && !middle.contains("не так"),
            "{middle}"
        );
        assert!(!repeats("Нет, не так.", &middle));
        assert!(said.text(None, t + 19.0, t + 21.0).contains("не так"));
        said.cut(None, t + 15.0);
        assert!(!said.text(None, t + 14.0, t + 15.5).contains("Потом"));
    }

    #[test]
    fn old_answers_forgotten_and_cut_shortens() {
        let (said, t) = (Said::default(), now());
        said.add(None, t - 200.0, silence(1.0), "");
        said.add(None, t, silence(10.0), "");
        said.cut(None, t + 2.5);
        let recent = said.recent(None);
        assert_eq!(recent.len(), 1);
        assert_eq!(recent[0].0, t);
        assert!((recent[0].1.len() as f64 / RATE - 2.5).abs() < 0.001);
        assert!(said.recent(Some("laptop")).is_empty());
    }
}
