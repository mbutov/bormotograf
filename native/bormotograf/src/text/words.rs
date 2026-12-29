//! Латиница русскими буквами, аббревиатуры по буквам.

use super::pattern::{find_all, found, replace, replace_with};
use super::tables::{EN_LETTERS, EN_RULES, ENGLISH, RU_LETTERS, SHOUTED};

const CONSONANTS: &str = "bcdfghjklmnpqrstvwxz";
const RU_VOWELS: &str = "АЕЁИОУЫЭЮЯ";
/// Длиннее - слово заглавными, а не аббревиатура.
const LONGEST_ABBREVIATION: usize = 6;

/// Слово по словарю частых английских слов.
pub fn english(word: &str) -> Option<&'static str> {
    let word = word.to_lowercase();
    ENGLISH
        .iter()
        .find(|(known, _)| *known == word)
        .map(|(_, words)| *words)
}

/// Название русской буквы: Т2 - "тэ два".
pub fn russian_letter(letter: char) -> Option<&'static str> {
    letter_name(letter, RU_LETTERS)
}

fn letter_name(letter: char, names: &'static [(char, &'static str)]) -> Option<&'static str> {
    let mut found = names.iter().filter(|(known, _)| *known == letter);
    found.next().map(|(_, name)| *name)
}

/// Слово по буквам.
fn spell(word: &str, names: &'static [(char, &'static str)], separator: &str) -> String {
    let letters: Vec<String> = word
        .to_uppercase()
        .chars()
        .map(|ch| letter_name(ch, names).map_or_else(|| ch.to_string(), String::from))
        .collect();
    letters.join(separator)
}

/// Аббревиатура, которую говорят словом (ГОСТ, ВУЗ, ОМОН), а не по буквам (ЖКУ, СФО).
fn is_pronounceable(word: &str) -> bool {
    let upper: Vec<char> = word.to_uppercase().chars().collect();
    let is_vowel = |ch: &char| RU_VOWELS.contains(*ch);
    let vowels = upper.iter().filter(|ch| is_vowel(ch)).count();
    upper.len() >= 3
        && upper[..2].iter().any(is_vowel)
        && upper.split(is_vowel).all(|cluster| cluster.len() <= 2)
        && vowels * 4 >= upper.len()
}

/// Окончание -ed: (основа, чтение окончания). failed, skipped, tested.
fn past_ending(word: &str) -> Option<(String, &'static str)> {
    let stem = word.strip_suffix("ed").filter(|_| word.len() > 4)?;
    let last = stem.chars().last().filter(char::is_ascii_lowercase)?;
    let ending = if "td".contains(last) {
        "ед"
    } else if "pkcfsx".contains(last) || stem.ends_with("ch") || stem.ends_with("sh") {
        "т"
    } else {
        "д"
    };
    // немое e основы (replace-d, use-d) - только после одной гласной и одной согласной
    let is_silent = found(&format!(r"(^|[{CONSONANTS}])[aeiou][{CONSONANTS}]$"), stem);
    let silent = if is_silent { "e" } else { "" };
    Some((format!("{stem}{silent}"), ending))
}

/// Немое e удлиняет гласную перед одной согласной: case, time, note, cute.
fn without_silent_e(word: &str) -> String {
    if word.len() <= 3 {
        return word.to_string();
    }
    let long = format!(r"([aeiou])([{CONSONANTS}])e(s?)$");
    let read = replace_with(&long, word, |m| {
        let vowel = match m.group(1) {
            "a" => "ay",
            "e" => "ee",
            "i" => "igh",
            "o" => "ow",
            _ => "yu",
        };
        let consonant = match m.group(2) {
            "c" => "s", // replace
            "g" => "j", // page
            other => other,
        };
        Some(format!("{vowel}{consonant}{}", m.group(3)))
    });
    if read == word {
        return word.strip_suffix('e').unwrap_or(word).to_string();
    }
    read
}

/// Английское слово русскими буквами по упрощённым правилам чтения.
fn transliterate(word: &str) -> String {
    let mut word = word.to_lowercase();
    let without_e = word.strip_suffix('e').unwrap_or(&word);
    let has_syllables = find_all(r"[aeiouy]+", without_e).len() > 1; // слоги, без немого e
    let mut ending = String::new();
    if let Some((stem, past)) = past_ending(&word) {
        word = stem;
        ending = past.into();
    }
    // message, office
    for (suffix, read) in [("age", "идж"), ("ice", "ис")] {
        if let Some(stem) = word.strip_suffix(suffix).filter(|_| has_syllables) {
            word = stem.to_string();
            ending = format!("{read}{ending}");
            break;
        }
    }
    let word = without_silent_e(&word);
    let word = replace(&format!(r"([{CONSONANTS}])\1"), &word, "${1}");
    letters_by_rules(&word) + &ending
}

fn letters_by_rules(word: &str) -> String {
    let mut out = String::new();
    let mut rest = word;
    if let Some(after) = word.strip_prefix('e') {
        out.push('э'); // enter, edit
        rest = after;
    }
    let mut previous = None;
    while let Some(first) = rest.chars().next() {
        let taken = if is_short_u(previous, rest) {
            out.push('а'); // customer, success, cut
            1
        } else if let Some((letters, read)) = EN_RULES
            .iter()
            .find(|(letters, _)| rest.starts_with(letters))
        {
            out.push_str(read);
            letters.len()
        } else {
            out.push(first);
            first.len_utf8()
        };
        previous = rest[..taken].chars().last();
        rest = &rest[taken..];
    }
    out
}

/// u перед двумя согласными или согласной в конце слова.
fn is_short_u(previous: Option<char>, rest: &str) -> bool {
    let is_consonant = |ch: char| CONSONANTS.contains(ch);
    let mut next = rest.chars();
    next.next() == Some('u')
        && !previous.is_some_and(|ch| "aeioqy".contains(ch))
        && next.next().is_some_and(is_consonant)
        && next.next().is_none_or(is_consonant)
}

/// Слово латиницей.
fn latin(word: &str) -> String {
    if let Some(words) = english(word) {
        return words.to_string();
    }
    // CamelCase и склеенные части: GitLabRunner - гитлаб раннер
    let part = r"[A-Z]{2,}(?=[A-Z][a-z]|\b|\d)|[A-Z]?[a-z]+|[A-Z]+|\d+";
    let parts = find_all(part, word);
    if parts.len() > 1 {
        let read = parts.iter().map(|part| {
            let is_number = part.all().starts_with(|ch: char| ch.is_ascii_digit());
            if is_number {
                part.all().to_string()
            } else {
                latin(part.all())
            }
        });
        return read.collect::<Vec<_>>().join(" ");
    }
    let is_upper = !word.contains(|ch: char| ch.is_ascii_lowercase());
    let has_vowel = word.contains(|ch: char| "aeiouy".contains(ch.to_ascii_lowercase()));
    if (is_upper && word.len() <= LONGEST_ABBREVIATION) || !has_vowel || word.len() == 1 {
        return spell(word, EN_LETTERS, " ");
    }
    transliterate(word)
}

/// ЖКУ, МФЦ, ЭТрН: слово кириллицей с двумя и больше заглавными.
fn abbreviation(word: &str) -> Option<String> {
    let capitals = word.chars().filter(|ch| ch.is_uppercase()).count();
    if capitals < 2 {
        return None;
    }
    let lower = word.to_lowercase();
    if lower == "ок" {
        return Some("окей".into());
    }
    // "Я НЕ менял": выделение, а не аббревиатура
    if SHOUTED.contains(&lower.as_str()) || is_pronounceable(word) {
        return Some(lower);
    }
    Some(spell(word, RU_LETTERS, ""))
}

/// Латиница и аббревиатуры - русскими словами.
pub fn read(text: &str) -> String {
    // имена файлов: tts.py - tts точка py
    let file = r"\b(\w+)\.([A-Za-z]{1,5})\b(?!\.\w)";
    let text = replace(file, text, "${1} точка ${2}");
    let text = replace_with(r"[A-Za-z][A-Za-z0-9']*", &text, |m| Some(latin(m.all())));
    let abbreviated = r"\b(?=\w*[А-ЯЁ]\w*[А-ЯЁ])[А-ЯЁа-яё]{2,6}\b";
    replace_with(abbreviated, &text, |m| abbreviation(m.all()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn words_by_rules() {
        for (word, expected) in [
            ("GitLabRunner", "гит лаб раннер"),
            ("HTTPServer", "эйч ти ти пи сервер"),
            ("replaced", "реплейст"),
            ("tested", "тестед"),
            ("x", "икс"),
        ] {
            assert_eq!(latin(word), expected);
        }
    }

    #[test]
    fn abbreviations() {
        assert_eq!(read("ЖКУ и ГОСТ, Я НЕ менял"), "жэкэу и гост, Я не менял");
        assert_eq!(read("Москва ЭТрН"), "Москва этээрэн");
    }
}
