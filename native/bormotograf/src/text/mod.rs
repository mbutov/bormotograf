//! `speakable`: текст для синтеза речи - всё, что голос прочитал бы неверно, словами (#233).
//!
//! Синтезаторы читают только русские слова: Silero латиницу и цифры пропускает,
//! Piper (espeak) читает числа без согласования ("четыре декабря"), сокращения
//! по буквам ("тдтп"), а разметку - вслух ("звезда, звезда"). Поэтому перед
//! синтезом текст приводится к произносимому виду:
//!
//! * разметка markdown, эмодзи, ссылки и пути к файлам убираются или
//!   сокращаются до имени (markup.rs, entities.rs);
//! * сокращения раскрываются: "и т.д." - "и так далее", "руб." - "рублей";
//! * даты, время, порядковые, проценты и единицы - словами, с согласованием
//!   по роду и падежу: "4 декабря" - "четвёртое декабря", "до 5 минут" -
//!   "до пяти минут" (dates.rs, quantities.rs, agreement.rs, grammar.rs);
//! * римские числа - порядковыми: "XIX век" (roman.rs);
//! * аббревиатуры читаются по буквам: "ЖКУ" - "жэкэу", "API" - "эй пи ай";
//! * английские слова - русскими буквами: по словарю частых слов ("Kafka" -
//!   "кафка") или по правилам чтения (words.rs);
//! * знаки ударения - в том виде, который понимает движок (stress.rs).
//!
//! Команда: `bormotograf speakable --engine piper|silero` - текст UTF-8 из stdin
//! до его конца, произносимый текст - в stdout.

mod agreement;
mod dates;
mod entities;
mod grammar;
mod markup;
pub mod pattern;
mod quantities;
mod roman;
mod stress;
mod tables;
mod words;

use std::io::{Read, Write};

use pattern::{replace, replace_with, trim};

/// Движок синтеза: от него зависят только знаки ударения.
#[derive(Clone, Copy, Debug, PartialEq)]
enum Engine {
    Piper,
    Silero,
}

fn parse_engine(args: &[String]) -> Result<Engine, String> {
    match args {
        [key, value] if key == "--engine" => match value.as_str() {
            "piper" => Ok(Engine::Piper),
            "silero" => Ok(Engine::Silero),
            other => Err(format!("--engine: piper или silero, а не {other:?}")),
        },
        _ => Err("speakable: нужно --engine piper|silero".into()),
    }
}

/// Команда `speakable`.
pub fn run(args: &[String]) -> Result<(), String> {
    let engine = parse_engine(args)?;
    let mut bytes = Vec::new();
    std::io::stdin()
        .read_to_end(&mut bytes)
        .map_err(|e| format!("чтение stdin: {e}"))?;
    let text = String::from_utf8_lossy(&bytes);
    std::io::stdout()
        .write_all(for_engine(&text, engine).as_bytes())
        .map_err(|e| format!("запись stdout: {e}"))
}

/// Текст для голоса Piper: словами и без знаков ударения.
pub fn for_piper(text: &str) -> String {
    for_engine(text, Engine::Piper)
}

fn for_engine(text: &str, engine: Engine) -> String {
    let text = speakable(text);
    match engine {
        Engine::Piper => stress::removed(&text),
        Engine::Silero => stress::as_plus(&text),
    }
}

/// Текст, который синтезатор прочитает правильно.
fn speakable(text: &str) -> String {
    let steps: [fn(&str) -> String; 9] = [
        markup::strip_markup,
        markup::comparisons,
        markup::abbreviations,
        roman::read,
        split_letters,
        quantities::split_codes,
        quantities::read,
        words::read,
        symbols,
    ];
    let text = steps
        .iter()
        .fold(text.to_string(), |text, step| step(&text));
    trim(&text).to_string()
}

/// Буквы отдельно: A/B, k8s, Т2.
fn split_letters(text: &str) -> String {
    // A/B: буквы через косую черту читаются подряд
    let text = replace(r"\b([A-Za-z])/([A-Za-z])\b", text, "${1} ${2}");
    // k8s: слова с цифрой внутри - целиком по словарю, пока буквы не отделены от цифр
    let text = replace_with(r"\b[A-Za-z]+\d+[A-Za-z]+\b", &text, |m| {
        words::english(m.all()).map(String::from)
    });
    let edge = r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z]{2})";
    let text = replace(edge, &text, " ");
    // Т2: одна заглавная кириллическая буква и число - буква по названию
    replace_with(r"\b([А-ЯЁ])(\d+)\b", &text, |m| {
        let letter = m.group(1).chars().next()?;
        Some(format!("{} {}", words::russian_letter(letter)?, m.group(2)))
    })
}

/// Оставшиеся знаки: стрелки, скобки, кавычки, лишняя пунктуация.
fn symbols(text: &str) -> String {
    let mut text = text.to_string();
    for (pattern, words) in tables::SYMBOLS {
        text = replace(pattern, &text, words);
    }
    text
}

#[cfg(test)]
mod tests {
    use super::grammar::Case;
    use super::*;

    /// Случаи эталона tests/golden: (текст, чтение).
    fn golden(name: &str) -> Vec<(String, String)> {
        let folder = concat!(env!("CARGO_MANIFEST_DIR"), "/../../tests/golden/");
        let text = std::fs::read_to_string(format!("{folder}{name}.jsonl")).unwrap();
        text.lines()
            .filter(|line| !line.is_empty() && !line.starts_with('#'))
            .map(|line| {
                let case: serde_json::Value = serde_json::from_str(line).unwrap();
                let field = |name: &str| case[name].as_str().unwrap().to_string();
                (field("text"), field("spoken"))
            })
            .collect()
    }

    #[test]
    fn golden_cases() {
        for name in ["say-dry-run", "english-words"] {
            for (text, spoken) in golden(name) {
                assert_eq!(speakable(&text), spoken, "{text}");
            }
        }
    }

    /// Каждый предлог таблицы: 1, 2, 5 и 21 с единицей мужского и женского рода в нужном падеже.
    #[test]
    fn prepositions_with_units() {
        let forms = |case| match case {
            Case::Genitive => [
                "одного рубля, двух рублей, пяти рублей, двадцати одного рубля",
                "одной минуты, двух минут, пяти минут, двадцати одной минуты",
            ],
            Case::Dative => [
                "одному рублю, двум рублям, пяти рублям, двадцати одному рублю",
                "одной минуте, двум минутам, пяти минутам, двадцати одной минуте",
            ],
            Case::Prepositional => [
                "одном рубле, двух рублях, пяти рублях, двадцати одном рубле",
                "одной минуте, двух минутах, пяти минутах, двадцати одной минуте",
            ],
            Case::Accusative => [
                "один рубль, два рубля, пять рублей, двадцать один рубль",
                "одну минуту, две минуты, пять минут, двадцать одну минуту",
            ],
            other => panic!("у предлога падеж {other:?}"),
        };
        for (preposition, case) in tables::PREPOSITION_CASE {
            for (unit, expected) in ["руб.", "мин."].iter().zip(forms(*case)) {
                for (number, form) in [1, 2, 5, 21].iter().zip(expected.split(", ")) {
                    let spoken = speakable(&format!("{preposition} {number} {unit}"));
                    let expected = format!("{preposition} {form}");
                    assert_eq!(spoken.trim_end_matches('.'), expected);
                }
            }
        }
    }

    #[test]
    fn long_numbers_leave_no_digits() {
        for text in [
            "7".repeat(400),
            format!("до {} руб.", "9".repeat(40)),
            format!("{}.5 кг", "1".repeat(40)),
            format!("{}-й", "9".repeat(36)),
            format!("-{}", "3".repeat(35)),
        ] {
            assert!(
                !speakable(&text).contains(|ch: char| ch.is_ascii_digit()),
                "{text}"
            );
        }
    }

    #[test]
    fn engine_option() {
        let args = |list: &[&str]| -> Vec<String> { list.iter().map(|s| s.to_string()).collect() };
        assert_eq!(
            parse_engine(&args(&["--engine", "silero"])),
            Ok(Engine::Silero)
        );
        assert!(parse_engine(&args(&["--engine", "espeak"])).is_err());
        assert!(parse_engine(&args(&[])).is_err());
    }
}
