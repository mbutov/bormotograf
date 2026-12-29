//! Замены по шаблонам для чтения текста.
//!
//! Шаблоны - с обратными ссылками и просмотром в обе стороны, поэтому
//! fancy-regex. "Буква слова" здесь - буква, цифра или подчёркивание, но не
//! знак над буквой: ударение (U+0301) - не часть слова, и граница слова до и
//! после него есть. У крейта regex знаки входят в `\w`, поэтому `\w`, `\b`,
//! `\s` и `$` в шаблоне разворачиваются здесь в явный вид.

use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;

use fancy_regex::{Captures, Regex, RegexBuilder};

/// Шагов возврата на один поиск: шаблон на необычном тексте не должен считать вечно.
const BACKTRACK_LIMIT: usize = 5_000_000;

const WORD: &str = r"\p{L}\p{N}_";
const SPACE: &str = r"\s\x1c-\x1f";
/// Граница слова.
const BOUNDARY: &str =
    r"(?:(?<=[\p{L}\p{N}_])(?![\p{L}\p{N}_])|(?<![\p{L}\p{N}_])(?=[\p{L}\p{N}_]))";
/// Граница перед словом, когда шаблон дальше и так требует букву: проверка вдвое короче полной.
const WORD_START: &str = r"(?<![\p{L}\p{N}_])";
/// Граница после слова, когда шаблон до неё кончился буквой.
const WORD_END: &str = r"(?![\p{L}\p{N}_])";
/// Конец текста, может быть, с переводом строки.
const END: &str = r"(?=\n?\z)";

/// Граница слова в самом дешёвом виде: шаблоны собираются при каждом запуске помощника.
///
/// before и rest - шаблон до `\b` и после.
/// Класс с `\w` и знаками ("[\w.+-]") может оказаться и не буквой: там граница полная.
fn boundary(before: &str, rest: &str) -> &'static str {
    let ends_word = [")", "|", r"\s", r"\.", "(?!"];
    if rest.starts_with(r"[\w") || before.ends_with(".-]+") {
        BOUNDARY
    } else if rest.is_empty() || ends_word.iter().any(|next| rest.starts_with(next)) {
        WORD_END
    } else {
        WORD_START
    }
}

/// Шаблон с `\w`, `\b`, `\s`, `\S`, `$` в явном виде.
fn expand(pattern: &str) -> String {
    let mut out = String::with_capacity(pattern.len() * 2);
    let mut in_class = false;
    let mut chars = pattern.chars();
    while let Some(ch) = chars.next() {
        match ch {
            '\\' => {
                let escaped = chars.next().unwrap_or('\\');
                match (escaped, in_class) {
                    ('w', true) => out.push_str(WORD),
                    ('w', false) => out.push_str(&format!("[{WORD}]")),
                    ('s', true) => out.push_str(SPACE),
                    ('s', false) => out.push_str(&format!("[{SPACE}]")),
                    ('S', false) => out.push_str(&format!("[^{SPACE}]")),
                    ('b', false) => {
                        let rest = chars.as_str();
                        let before = &pattern[..pattern.len() - rest.len() - r"\b".len()];
                        out.push_str(boundary(before, rest));
                    }
                    _ => out.extend(['\\', escaped]),
                }
            }
            '[' if in_class => out.push_str(r"\["),
            '[' => {
                in_class = true;
                out.push('[');
            }
            ']' if in_class => {
                in_class = false;
                out.push(']');
            }
            '$' if !in_class => out.push_str(END),
            _ => out.push(ch),
        }
    }
    out
}

thread_local! {
    static COMPILED: RefCell<HashMap<(String, bool), Rc<Regex>>> = RefCell::default();
}

/// Готовый шаблон; ignore_case - без учёта регистра.
///
/// Шаблоны - постоянные (часть собрана из таблиц), ошибка в них - ошибка в коде.
fn compiled(pattern: &str, ignore_case: bool) -> Rc<Regex> {
    COMPILED.with_borrow_mut(|cache| {
        cache
            .entry((pattern.to_string(), ignore_case))
            .or_insert_with(|| {
                let regex = RegexBuilder::new(&expand(pattern))
                    .case_insensitive(ignore_case)
                    .backtrack_limit(BACKTRACK_LIMIT)
                    .build();
                Rc::new(regex.unwrap_or_else(|e| panic!("шаблон {pattern}: {e}")))
            })
            .clone()
    })
}

/// Есть ли шаблон в тексте.
pub fn found(pattern: &str, text: &str) -> bool {
    compiled(pattern, false).is_match(text).unwrap_or(false)
}

/// То же без учёта регистра.
pub fn found_i(pattern: &str, text: &str) -> bool {
    compiled(pattern, true).is_match(text).unwrap_or(false)
}

/// Все совпадения шаблона.
pub fn find_all<'t>(pattern: &str, text: &'t str) -> Vec<Match<'t>> {
    let regex = compiled(pattern, false);
    regex
        .captures_iter(text)
        .map_while(Result::ok)
        .map(|groups| Match { groups, text })
        .collect()
}

/// Совпадение шаблона вместе с текстом вокруг.
pub struct Match<'t> {
    groups: Captures<'t, str>,
    text: &'t str,
}

impl<'t> Match<'t> {
    /// Группа; не участвовала в совпадении - пустая строка.
    pub fn group(&self, index: usize) -> &'t str {
        self.optional(index).unwrap_or("")
    }

    /// Группа или None, если она не участвовала в совпадении.
    pub fn optional(&self, index: usize) -> Option<&'t str> {
        self.groups.get(index).map(|group| group.as_str())
    }

    pub fn all(&self) -> &'t str {
        self.group(0)
    }

    fn range(&self) -> std::ops::Range<usize> {
        self.groups
            .get(0)
            .map_or(0..0, |all| all.start()..all.end())
    }

    /// Текст до совпадения.
    pub fn before(&self) -> &'t str {
        &self.text[..self.range().start]
    }

    /// Текст после совпадения.
    pub fn after(&self) -> &'t str {
        &self.text[self.range().end..]
    }

    /// Точка сокращения в конце предложения - ещё и конец предложения: её сохранить.
    pub fn sentence_dot(&self) -> &'static str {
        if self.all().ends_with('.') && found(r"^(?:\s*$|\s+[A-ZА-ЯЁ])", self.after()) {
            "."
        } else {
            ""
        }
    }
}

/// Заменить совпадения тем, что вернула replacement; None - оставить фрагмент как есть.
pub fn replace_with(
    pattern: &str,
    text: &str,
    replacement: impl Fn(&Match) -> Option<String>,
) -> String {
    replace_matches(&compiled(pattern, false), text, replacement)
}

/// То же без учёта регистра.
pub fn replace_with_i(
    pattern: &str,
    text: &str,
    replacement: impl Fn(&Match) -> Option<String>,
) -> String {
    replace_matches(&compiled(pattern, true), text, replacement)
}

/// Заменить совпадения строкой; `${1}` - группа.
pub fn replace(pattern: &str, text: &str, replacement: &str) -> String {
    replace_with(pattern, text, |m| Some(filled(replacement, m)))
}

/// То же без учёта регистра.
pub fn replace_i(pattern: &str, text: &str, replacement: &str) -> String {
    replace_with_i(pattern, text, |m| Some(filled(replacement, m)))
}

fn filled(replacement: &str, m: &Match) -> String {
    let mut out = String::new();
    m.groups.expand(replacement, &mut out);
    out
}

fn replace_matches(
    regex: &Regex,
    text: &str,
    replacement: impl Fn(&Match) -> Option<String>,
) -> String {
    let mut out = String::with_capacity(text.len());
    let mut copied = 0;
    // перебор вариантов превысил предел - остаток текста без этой замены
    for groups in regex.captures_iter(text).map_while(Result::ok) {
        let m = Match { groups, text };
        let range = m.range();
        out.push_str(&text[copied..range.start]);
        match replacement(&m) {
            Some(words) => out.push_str(&words),
            None => out.push_str(m.all()),
        }
        copied = range.end;
    }
    out.push_str(&text[copied..]);
    out
}

/// Пробельный символ: и управляющие разделители U+001C-U+001F.
pub fn is_space(ch: char) -> bool {
    ch.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&ch)
}

/// Буква слова: буква, цифра или подчёркивание, но не знак над буквой.
pub fn is_word(ch: char) -> bool {
    thread_local! {
        static LETTER: Regex = Regex::new(r"\A[\p{L}\p{N}_]\z").expect("постоянный шаблон");
    }
    if ch.is_ascii() {
        return ch.is_ascii_alphanumeric() || ch == '_';
    }
    if matches!(ch, 'а'..='я' | 'А'..='Я' | 'ё' | 'Ё') {
        return true;
    }
    LETTER.with(|letter| {
        letter
            .is_match(ch.encode_utf8(&mut [0; 4]))
            .unwrap_or(false)
    })
}

pub fn trim(text: &str) -> &str {
    text.trim_matches(is_space)
}

/// Последнее слово текста, после него - только пробелы; "" - там не слово.
pub fn last_word(text: &str) -> &str {
    let text = text.trim_end_matches(is_space);
    let start = text
        .char_indices()
        .rev()
        .take_while(|(_, ch)| is_word(*ch))
        .last()
        .map_or(text.len(), |(at, _)| at);
    &text[start..]
}

/// Строка для вставки в шаблон.
pub fn escape(text: &str) -> String {
    fancy_regex::escape(text).into_owned()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stress_mark_is_not_a_letter() {
        assert!(!found(r"^\w+$", "за\u{301}мок"));
        assert!(found(r"а\b", "за\u{301}мок"));
        assert!(found(r"^\w+$", "x²_ё9"));
    }

    #[test]
    fn end_allows_last_newline() {
        assert!(found(r"а$", "а\n"));
        assert!(!found(r"а$", "а\n\n"));
    }

    #[test]
    fn last_word_before_spaces() {
        assert_eq!(last_word("к вам на  "), "на");
        assert_eq!(last_word("из-за "), "за");
        assert_eq!(last_word("вот, "), "");
        assert_eq!(last_word(""), "");
    }

    #[test]
    fn unchanged_fragment_when_not_read() {
        let text = replace_with(r"\d+", "1, 22, 3", |m| {
            (m.all().len() == 1).then(|| "x".into())
        });
        assert_eq!(text, "x, 22, x");
    }
}
