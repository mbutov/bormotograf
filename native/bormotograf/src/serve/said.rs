//! Что и когда сказал агент, по машинам: его голос, вернувшийся в микрофон, - не речь пользователя.
//!
//! Сам звук вычитает разбор (ear); здесь он нужен, чтобы отдать его новому разбору, а слова -
//! чтобы узнать начало ответа, которое подавитель эха не успел вычесть.

use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex};

use super::{RATE, lock};
use crate::stream::now;
use crate::text;

/// Сыгранное помнить столько.
const KEEP_S: f64 = 120.0;
/// Звук агента доходит до микрофона с задержкой.
const TAIL_S: f64 = 0.5;
/// Слова ответа "около фразы": темп речи неровный, с запасом.
const MARGIN_S: f64 = 1.0;
/// Столько слов фразы микрофона из слов агента - это его голос.
const REPEAT_SHARE: f64 = 0.6;
/// В длинной фразе хватает и такой доли: столько слов агента разом пользователь не повторит.
const LONG_SHARE: f64 = 0.5;
const LONG: usize = 8;
/// Искажённое эхо: слово агента с другим окончанием ("готова" - "готово" 0,83).
const SIMILAR: f64 = 0.8;
/// Короткие слова ("да", "нет", "так") - только точно.
const SIMILAR_MIN: usize = 4;
/// Числительное в другом падеже: окончание не длиннее, а общее начало не короче стольких букв
/// ("пятая" - "пятую", но не "три" - "тридцать"). Короткие ("три", "сто") - только точно:
/// "три" - начало и у "триста".
const NUMBER_ENDING: usize = 3;
const NUMBER_STEM: usize = 3;
/// Фраза началась вместе с ответом, с: отозваться на него человек так быстро не успевает. Раньше ответа -
/// потому что нарезчик берёт в фразу и звук до речи.
const OPENING_S: std::ops::Range<f64> = -0.5..0.6;
/// Эхо кончается не позже чем через столько после ответа: отзвук и тишина в конце фразы.
const OPENING_TAIL_S: f64 = 1.0;

/// Поддакивание под самый конец ответа - уже ответ на него: "Сливаю?" - "Да".
const LAST_WORDS_S: f64 = 1.5;

struct Answer {
    start: f64,
    /// До этого момента поддакивание - не ответ на сказанное: у оборванного ответа, который ещё
    /// продолжится, конца нет.
    nods_until: f64,
    sound: Arc<[f32]>,
    text: Vec<char>,
    is_interrupted: bool,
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
        for answer in answers.iter_mut() {
            answer.nods_until = answer.nods_until.min(start); // продолжился или сменился другим
        }
        answers.push(Answer {
            start,
            nods_until: start + sound.len() as f64 / RATE - LAST_WORDS_S,
            sound,
            text,
            is_interrupted: false,
        });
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
                answer.nods_until = f64::INFINITY;
            }
        }
    }

    /// Ответ на машине host закончен, хотя и не дозвучал: дальше говорит пользователь.
    pub fn ended(&self, host: Option<&str>) {
        let mut answers = lock(&self.answers);
        let answers = answers.get_mut(&host.map(str::to_owned));
        for answer in answers.into_iter().flatten() {
            let end = answer.start + answer.length() - LAST_WORDS_S;
            answer.nods_until = answer.nods_until.min(end);
        }
    }

    /// Момент t - посреди ответа, в том числе оборванного, который ещё продолжится.
    pub fn is_during(&self, host: Option<&str>, t: f64) -> bool {
        let answers = lock(&self.answers);
        let mut answers = answers.get(&host.map(str::to_owned)).into_iter().flatten();
        answers.any(|answer| (answer.start..answer.nods_until).contains(&t))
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

    /// Пользователь перебил ответ в момент t. Отметить сразу, а не когда звук смолкнет (cut): фраза, которой
    /// перебили, на медленной машине приходит раньше.
    pub fn interrupted(&self, host: Option<&str>, t: f64) {
        let mut answers = lock(&self.answers);
        let answers = answers.get_mut(&host.map(str::to_owned));
        let last = answers.and_then(|answers| answers.iter_mut().rfind(|answer| answer.start <= t));
        if let Some(answer) = last {
            answer.is_interrupted = true;
        }
    }

    /// Фраза - эхо начала ответа (#286): началась вместе с ним, кончилась не позже него, а ответ никто
    /// не перебил.
    ///
    /// Подавитель в эту секунду ещё не подстроился, и слова искажены до неузнаваемости: "тесты прошли" -
    /// "сейчас посмотрю". Годится, только если ответ можно перебить: иначе он не оборван и тогда, когда
    /// пользователь говорил.
    pub fn is_opening(&self, host: Option<&str>, start: f64, end: f64) -> bool {
        let answers = lock(&self.answers);
        let mut answers = answers.get(&host.map(str::to_owned)).into_iter().flatten();
        answers.any(|answer| {
            let answer_end = answer.start + answer.length();
            !answer.is_interrupted
                && OPENING_S.contains(&(start - answer.start))
                && end <= answer_end + OPENING_TAIL_S
        })
    }
}

/// Слова ответа после доли share его звука.
pub fn words_after(text: &str, share: f64) -> String {
    let text: Vec<char> = text.chars().collect();
    let first = (text.len() as f64 * share) as usize;
    whole_words(&text, first, text.len())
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
///
/// Число распознаватель пишет цифрами, а в ответе оно словами, или наоборот (#283): ответ
/// известен и так, как написан, и так, как прочитан.
pub fn repeats(phrase: &str, said: &str) -> bool {
    let phrase = words(phrase);
    let known: HashSet<Vec<char>> = [words(said), words(&text::for_piper(said))]
        .concat()
        .into_iter()
        .collect();
    let is_repeated = |word: &&Vec<char>| is_known(word, &known) || is_known_number(word, &known);
    let repeated = phrase.iter().filter(is_repeated).count();
    let share = if phrase.len() < LONG {
        REPEAT_SHARE
    } else {
        LONG_SHARE
    };
    !phrase.is_empty() && !known.is_empty() && repeated as f64 >= share * phrase.len() as f64
}

/// Слова текста; число с окончанием ("145-я") - одно слово.
fn words(text: &str) -> Vec<Vec<char>> {
    let letters: Vec<char> = text.to_lowercase().replace('ё', "е").chars().collect();
    let is_ending = |at: usize| {
        let near = |at: Option<usize>| at.and_then(|at| letters.get(at));
        letters[at] == '-'
            && near(at.checked_sub(1)).is_some_and(char::is_ascii_digit)
            && near(Some(at + 1)).is_some_and(|letter| letter.is_alphabetic())
    };
    let is_letter =
        |at: usize| letters[at].is_alphanumeric() || letters[at] == '_' || is_ending(at);
    let mut found = vec![Vec::new()];
    for (at, letter) in letters.iter().enumerate() {
        match (is_letter(at), found.last_mut()) {
            (true, Some(word)) => word.push(*letter),
            _ => found.push(Vec::new()),
        }
    }
    found.retain(|word| !word.is_empty());
    found
}

/// Число цифрами, все слова которого агент сказал; окончание у него бывает другим ("145-я" -
/// "сто сорок пятую").
fn is_known_number(word: &[char], known: &HashSet<Vec<char>>) -> bool {
    if !word.first().is_some_and(char::is_ascii_digit) {
        return false;
    }
    let read = words(&text::for_piper(&word.iter().collect::<String>()));
    let is_said = |word: &Vec<char>| {
        known.contains(word) || known.iter().any(|other| is_same_number(word, other))
    };
    !read.is_empty() && read.iter().all(is_said)
}

fn is_same_number(a: &[char], b: &[char]) -> bool {
    let stem = a.iter().zip(b).take_while(|(a, b)| a == b).count();
    let is_long = a.len().min(b.len()) > NUMBER_STEM;
    is_long && stem >= NUMBER_STEM && a.len().max(b.len()) - stem <= NUMBER_ENDING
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
    fn agent_numbers_recognized() {
        let answer = "Принято. Следующая, сто сорок четвёртая. Если ключи";
        assert!(repeats("Принято следующая - 144-я.", answer));
        assert!(repeats("Следующая 144-ю", answer));
        assert!(!repeats("144-я, исправляем", answer)); // ответ пользователя
        assert!(!repeats("Следующая 145-я", answer));
        assert!(repeats("сто сорок четвёртая", "Готова #144-я"));
        for user in ["3", "30", "5", "60"] {
            let answer = "Осталось триста тридцать два теста, пятнадцать и шесть.";
            assert_eq!(repeats(user, answer), user == "30", "{user}");
        }
        let answer = "Следующая, сто сорок пятая. Свой копировщик регистрирует объект, а его поля \
                      заполняет позже, отложенной задачей.";
        let echo = "Ещё 145-я копировщик регистрирует объект, а его полис выполняет после \
                    отложенной задачи.";
        assert!(repeats(echo, answer));
        assert!(!repeats(
            "Нет, для 145-й копировщик не трогай, а запиши всё это в документацию",
            answer
        ));
    }

    #[test]
    fn opening_of_answer() {
        let (said, t) = (Said::default(), now());
        said.add(
            None,
            t,
            silence(5.0),
            "Тесты прошли, осталось обновить документацию.",
        );
        assert!(said.is_opening(None, t + 0.2, t + 2.4));
        assert!(!said.is_opening(None, t + 0.8, t + 2.4)); // пользователь отозвался на ответ
        assert!(!said.is_opening(None, t + 0.2, t + 7.0)); // говорит дольше ответа
        assert!(!said.is_opening(Some("laptop"), t + 0.2, t + 2.4));
        said.cut(None, t + 3.0); // звук оборвался не из-за пользователя
        assert!(said.is_opening(None, t + 0.2, t + 2.4));
        said.interrupted(None, t + 1.5);
        assert!(!said.is_opening(None, t + 0.2, t + 2.4));
    }

    #[test]
    fn during_answer() {
        let (said, t) = (Said::default(), now());
        said.add(None, t, silence(10.0), "");
        assert!(said.is_during(None, t + 3.0) && !said.is_during(None, t - 0.1));
        assert!(!said.is_during(None, t + 9.0)); // отвечает на последние слова
        said.cut(None, t + 2.0);
        assert!(said.is_during(None, t + 9.0)); // ответ ещё продолжится
        said.add(None, t + 12.0, silence(8.0), "");
        assert!(said.is_during(None, t + 11.9) && said.is_during(None, t + 15.0));
        assert!(!said.is_during(None, t + 19.0));
        said.cut(None, t + 14.0);
        said.ended(None);
        assert!(!said.is_during(None, t + 15.0));
    }

    #[test]
    fn rest_of_words() {
        assert_eq!(words_after("Сначала соберу проект", 0.5), "соберу проект");
        assert_eq!(words_after("Проект", 1.0), "Проект");
        assert_eq!(words_after("Да", 0.0), "Да");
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
