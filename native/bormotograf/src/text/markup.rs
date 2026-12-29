//! Разметка, ссылки, пути, эмодзи и символы HTML: что голосу читать не надо.

use super::pattern::{escape, is_space, replace, replace_i, replace_with, replace_with_i, trim};

const URL: &str = r#"\b(?:https?://|www\.)[^\s<>"']+[^\s<>"'.,;:!?)]"#;
const EMAIL: &str = r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b";
/// Путь к файлу: с расширением в конце или с явным началом (/, ~/, ./); без них слова через
/// косую черту - перечисление ("Linux/Windows/macOS", "да/нет/не знаю"), его читать целиком.
const PATH: &str = concat!(
    r"(?<![\w/])(?:~|\.{1,2})?/?(?:[\w.-]+/)+([\w-]+\.[A-Za-z]\w{0,4})\b",
    r"|(?<![\w/])(?:~/|\.{1,2}/|/)(?:[\w.-]+/)+([\w.-]+)"
);
/// Открывающий тег - не сразу после буквы или цифры: "если a<b и c>d" - сравнение, а не тег.
const HTML_TAG: &str = r"(?<!\w)<[A-Za-z][\w-]*(?:\s[^<>]*)?/?>|</[A-Za-z][\w-]*\s*>";
/// Знаки валют: перед числом ($20) и после (100 ₸); юань - и иена, у белорусского знака в
/// Unicode нет, пишут Br или BYN.
pub const CURRENCY_SIGNS: &str = "$\u{20ac}\u{20bd}\u{a3}\u{a5}\u{20b8}\u{20b4}\u{20ba}\u{20b9}\u{20be}\u{20bc}\u{20a9}\u{20bf}\u{58f}\u{20c0}\u{20c3}";
/// Варианты начертания, склейка, рамка клавиши.
const EMOJI_PARTS: &str = "\u{fe0e}\u{fe0f}\u{200d}\u{20e3}";
/// Оттенки кожи эмодзи.
const SKIN_TONES: std::ops::RangeInclusive<char> = '\u{1f3fb}'..='\u{1f3ff}';

/// Текст без разметки: заголовки и пункты списков - отдельными фразами.
pub fn strip_markup(text: &str) -> String {
    let text = replace(r"(?s)```.*?```", text, " ");
    let text = super::entities::unescape(&replace(HTML_TAG, &text, " "));
    let text = replace(r"\[([^\]]+)\]\([^)]+\)", &text, "${1}");
    let text = replace_i(&format!(r"(ссылк\w*)\s*:?\s*{URL}"), &text, "${1}");
    let text = replace_i(URL, &text, "ссылка");
    let text = replace(EMAIL, &text, " почта ");
    let text = replace_with(PATH, &text, |m| {
        Some(m.optional(1).unwrap_or(m.group(2)).to_string())
    });
    let text = text.replace('`', "");
    // смайлики
    let text = replace(r"(?<!\w)[:;]-?[)(DPp](?!\w)", &text, "");
    // хеши коммитов
    let hash = r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b";
    let text = replace(hash, &text, "");
    // .env
    let text = replace(r"(?<![\w.])\.(?=[A-Za-z]\w*)", &text, "точка ");
    let text = replace(r"(?<=\w)_(?=\w)", &text, " ");
    let emphasis = r"(\*\*|__|\*|~~)(?=\S)(.+?)(?<=\S)\1";
    let text = replace(emphasis, &text, "${2}");
    without_pictograms(&join_lines(&text))
}

/// Абзац, разбитый переносами, - одной строкой; заголовок и пункт списка - отдельной фразой.
fn join_lines(text: &str) -> String {
    let mut blocks: Vec<String> = Vec::new();
    let mut current: Vec<String> = Vec::new();
    let marker = r"^\s{0,3}(?:#{1,6}|>|[-*+\x{2022}]|\d+[.)])\s+";
    for line in lines(&text.replace("\r\n", "\n")) {
        let unmarked = replace(marker, line, "");
        let is_blank = trim(line).is_empty();
        if (is_blank || unmarked.len() != line.len()) && !current.is_empty() {
            blocks.push(std::mem::take(&mut current).join(" "));
        }
        if !is_blank {
            current.push(trim(&unmarked).to_string());
        }
    }
    if !current.is_empty() {
        blocks.push(current.join(" "));
    }
    if blocks.len() > 1 {
        for block in &mut blocks {
            if !block.ends_with(['.', '!', '?', ':', ';', ',']) {
                block.push('.');
            }
        }
    }
    blocks.join(" ")
}

/// Строки текста: переводом строки считаются и разрывы страниц и абзацев Unicode.
fn lines(text: &str) -> impl Iterator<Item = &str> {
    text.split(|ch| {
        matches!(
            ch,
            '\n' | '\r' | '\u{b}' | '\u{c}' | '\u{1c}'
                ..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}'
        )
    })
}

fn without_pictograms(text: &str) -> String {
    let symbols = format!(
        r"(?![\x{{2116}}\x{{b0}}\x{{a9}}{}])",
        escape(CURRENCY_SIGNS)
    );
    let text = replace(&format!(r"{symbols}[\p{{So}}\p{{Co}}]"), text, "");
    text.chars()
        .filter(|ch| !EMOJI_PARTS.contains(*ch) && !SKIN_TONES.contains(ch))
        .collect()
}

/// a<b, x >= 0 - "меньше", "больше или равно", до чисел: "больше пяти" (#207).
///
/// <имя> - заготовка в угловых скобках (перед "<" и после ">" не буква), а не сравнение;
/// стрелки -> и <- не трогать.
pub fn comparisons(text: &str) -> String {
    let text = replace(r"(?<!\w)<([^<>\n]+)>(?!\w)", text, "${1}");
    let sign = r"(?<=[\w)])\s*(<=|>=|!=|==|<|>)\s*(?=[\w(]|[-\x{2212}]\d)";
    replace_with(sign, &text, |m| {
        let words = match m.group(1) {
            "<=" => "меньше или равно",
            ">=" => "больше или равно",
            "!=" => "не равно",
            "==" => "равно",
            "<" => "меньше",
            _ => "больше",
        };
        Some(format!(" {words} "))
    })
}

/// Сокращения словами: "и т.д." - "и так далее".
pub fn abbreviations(text: &str) -> String {
    let mut text = text.to_string();
    for (pattern, words) in super::tables::ABBREVIATIONS {
        // предложение кончается только на "и т.д." и подобных, не на "см." или "т.е."
        let ends_sentence = words.starts_with("и ") || words.starts_with("так далее");
        text = replace_with_i(pattern, &text, |m| {
            let dot = if ends_sentence { m.sentence_dot() } else { "" };
            Some(format!("{words}{dot}"))
        });
    }
    text
}

/// Без пробелов в начале.
pub fn trim_start(text: &str) -> &str {
    text.trim_start_matches(is_space)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn list_items_are_phrases() {
        assert_eq!(
            strip_markup("# План\n- раз\n- два,\nтри"),
            "План. раз. два, три."
        );
        assert_eq!(strip_markup("строка\r\nабзаца"), "строка абзаца");
    }

    #[test]
    fn pictograms_removed_signs_kept() {
        assert_eq!(
            strip_markup("5\u{b0} \u{1f44d}\u{1f3fd} 7\u{20bd}\u{2705}"),
            "5\u{b0}  7\u{20bd}"
        );
    }
}
