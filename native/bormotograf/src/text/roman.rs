//! Римские числа: "XIX век", "глава IV", "Пётр I" - порядковыми, а "вариант X" - буквой.

use std::collections::HashSet;

use super::agreement::ends_with_any;
use super::grammar::{Case, Gender, Whole, ordinal};
use super::pattern::{Match, find_all, replace_with};
use super::tables::{FEMALE_NAMES, MALE_NAMES, ROMAN_NOUNS};

use Case::*;
use Gender::*;

/// Правильное число до 89: перед ним уже проверено, что слово целиком из этих букв.
const NUMBER: &str = r"L?X{0,3}(?:IX|IV|V?I{0,3})(?<=[IVXL])";

/// Одиночные цифры, которые чаще бывают буквой: "класс X", "голос I".
const SINGLE: [&str; 3] = ["I", "V", "X"];

/// Документы и слова с номером после них: "Рисунок I", "Олимпиада XXII" - именительный.
const DOCUMENT_NOUNS: [&str; 3] = ["рисунок", "олимпиада", "цивилизация"];

const NAME_ENDINGS: &[&str] = &[
    "", "а", "у", "ом", "е", "я", "ю", "ем", "й", "ь", "ей", "ём", "ы", "и", "ой", "ою", "ия",
    "ию", "ии", "ья", "ью", "ье", "ьи", "ией",
];

/// Род и падеж порядкового.
type Form = (Gender, Case);

fn value(number: &str) -> Whole {
    let (mut total, mut largest) = (0i32, 0);
    for ch in number.chars().rev() {
        let digit = match ch {
            'I' => 1,
            'V' => 5,
            'X' => 10,
            'L' => 50,
            _ => 100,
        };
        total += if digit < largest { -digit } else { digit };
        largest = largest.max(digit);
    }
    Whole::from(total.unsigned_abs())
}

/// Порядковое из групп first и second (диапазон), если вторая есть.
fn numbers(m: &Match, first: usize, second: usize, (gender, case): Form) -> String {
    let read = |number: &str| ordinal(&value(number), case, gender);
    let words = read(m.group(first));
    match m.optional(second) {
        Some(last) => format!("{words} - {}", read(last)),
        None => words,
    }
}

/// Римские числа в тексте - словами.
pub fn read(text: &str) -> String {
    let text = replace_with(
        r"\b([IVXLC]{1,6})\s+(века|веке|веком|веку|век)\b",
        text,
        |m| {
            let case = match m.group(2) {
                "века" => Genitive,
                "веке" => Prepositional,
                "веком" => Instrumental,
                "веку" => Dative,
                _ => Nominative,
            };
            let words = ordinal(&value(m.group(1)), case, Masculine);
            Some(format!("{words} {}", m.group(2)))
        },
    );
    // IV квартал, во II полугодии, II-III этап: порядковое по слову после него (#150);
    // одна X или V перед словом - буква: "X раздел"
    let before_noun = format!(r"(?=[IVXL]+\b)(?!(?:X|V)\b){NUMBER}");
    let range = r"\s*[-\x{2013}\x{2014}]\s*";
    let pattern = format!(r"\b({before_noun})(?:{range}({before_noun}))?\s+([а-яёА-ЯЁ]+)\b");
    let text = replace_with(&pattern, &text, |m| {
        let form = counted_form(m.group(3))?;
        Some(format!("{} {}", numbers(m, 1, 2, form), m.group(3)))
    });
    // глава IV, в разделе II, Таблица I, Пётр I, при Петре I, Екатерина II
    let lettered = lettered_nouns(&text);
    let number = format!(r"(?=[IVXL]+\b){NUMBER}");
    let pattern = format!(r"\b([А-Яа-яЁё]+)\s+({number})(?:{range}({number}))?\b");
    replace_with(&pattern, &text, |m| {
        let word = m.group(1);
        let is_single = SINGLE.contains(&m.group(2)) && m.optional(3).is_none();
        let form = form_after(word, is_single, &lettered)?;
        Some(format!("{word} {}", numbers(m, 2, 3, form)))
    })
}

/// Род и падеж числа после слова; None - это не число, а буква или слово без номера.
///
/// Одна I, X или V - буква ("класс X", "в группе X", "Голос I"), а число - после имени ("Карл V")
/// и в заголовке ("Раздел V", "Глава X"); у слова, после которого в тексте уже есть буква,
/// - тоже буква: "Вариант I и вариант V" (#241).
fn form_after(word: &str, is_single: bool, lettered: &HashSet<String>) -> Option<Form> {
    let is_name = is_name(word);
    let form = noun_form(word).or_else(|| is_name.then(|| name_form(word)));
    let is_letter = reads_single_as_letter(word, form) || lettered.contains(&word.to_lowercase());
    if is_single && !is_name && is_letter {
        return None;
    }
    // другое слово с заглавной: "Задача I" - первая
    form.or_else(|| is_capitalized(word).then(|| (ending_gender(word), Nominative)))
}

fn is_capitalized(word: &str) -> bool {
    word.starts_with(char::is_uppercase)
}

/// Одиночная I, V или X после слова - буква, если это не заголовок вида "Глава X".
fn reads_single_as_letter(word: &str, form: Option<Form>) -> bool {
    form.is_none() || !is_capitalized(word)
}

/// Слова (строчными), после которых в тексте стоит одиночная латинская буква, читаемая буквой.
///
/// "Вариант A", "вариант V" - буквы; по ним "Вариант I" в том же тексте - тоже буква (#241).
fn lettered_nouns(text: &str) -> HashSet<String> {
    find_all(r"\b([А-Яа-яЁё]+)\s+([A-Z])\b", text)
        .iter()
        .map(|m| (m.group(1), m.group(2)))
        .filter(|(word, letter)| {
            let is_digit = "IVXLCDM".contains(letter);
            let is_letter =
                SINGLE.contains(letter) && reads_single_as_letter(word, noun_form(word));
            !is_name(word) && (!is_digit || is_letter)
        })
        .map(|(word, _)| word.to_lowercase())
        .collect()
}

/// Род слова в именительном по окончанию: таблица, приложение, рисунок.
fn ending_gender(word: &str) -> Gender {
    let word = word.to_lowercase();
    if word.ends_with(['а', 'я']) {
        Feminine
    } else if word.ends_with(['е', 'о']) {
        Neuter
    } else {
        Masculine
    }
}

fn noun_form(word: &str) -> Option<Form> {
    let is_document = DOCUMENT_NOUNS.contains(&word.to_lowercase().as_str());
    counted_form(word).or_else(|| is_document.then(|| (ending_gender(word), Nominative)))
}

/// Слово, у которого бывает номер: глава, в разделе, кварталом.
fn counted_form(word: &str) -> Option<Form> {
    let word = word.to_lowercase();
    ROMAN_NOUNS.iter().find_map(|(stem, gender, endings)| {
        let ending = word.strip_prefix(stem)?;
        let (_, case) = endings.iter().find(|(known, _)| *known == ending)?;
        Some((*gender, *case))
    })
}

/// Имя с номером: Пётр, Петра, Николаю, Екатерина, Анну.
fn is_name(word: &str) -> bool {
    let lower = word.to_lowercase();
    is_capitalized(word)
        && MALE_NAMES
            .iter()
            .chain(FEMALE_NAMES)
            .filter_map(|stem| lower.strip_prefix(stem))
            .any(|ending| NAME_ENDINGS.contains(&ending))
}

/// Род и падеж имени по окончанию: Пётр, Петра, Петре; Екатерина, Екатерины, Екатерине.
fn name_form(name: &str) -> Form {
    let lower = name.to_lowercase();
    let is_feminine = FEMALE_NAMES.iter().any(|stem| lower.starts_with(stem));
    let ends = |endings: &[&str]| ends_with_any(&lower, endings);
    if is_feminine {
        let case = if ends(&["ой", "ей"]) {
            Some(Instrumental)
        } else if ends(&["а", "я"]) {
            Some(Nominative)
        } else if ends(&["ы", "и"]) {
            Some(Genitive)
        } else if ends(&["у", "ю"]) {
            Some(Accusative)
        } else {
            ends(&["е"]).then_some(Prepositional)
        };
        if let Some(case) = case {
            return (Feminine, case);
        }
    }
    let case = if ends(&["ом", "ем"]) {
        Instrumental
    } else if ends(&["а", "я"]) {
        Genitive
    } else if ends(&["у", "ю"]) {
        Dative
    } else if ends(&["е"]) {
        Prepositional
    } else {
        Nominative
    };
    (Masculine, case)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn numbers_by_noun_and_name() {
        for (text, expected) in [
            ("в XIX веке", "в девятнадцатом веке"),
            ("II-III этап", "второй - третий этап"),
            ("при Петре I", "при Петре первом"),
            ("Екатерины II", "Екатерины второй"),
            ("класс X", "класс X"),
            ("Глава X", "Глава десятая"),
            ("Вариант I и вариант V", "Вариант I и вариант V"),
        ] {
            assert_eq!(read(text), expected);
        }
    }
}
