//! Символы HTML (`&amp;`, `&#8381;`, `&nbsp`) по правилам HTML 5.

use super::pattern::replace_with;

/// Имена и их символы: строка - "имя коды", по алфавиту (список HTML 5, с точкой с запятой и без).
const NAMES: &str = include_str!("entities.txt");

/// Коды 0x80-0x9F в ссылках - символы windows-1252, а не управляющие.
const WINDOWS_1252: [u32; 32] = [
    0x20ac, 0x81, 0x201a, 0x192, 0x201e, 0x2026, 0x2020, 0x2021, 0x2c6, 0x2030, 0x160, 0x2039,
    0x152, 0x8d, 0x17d, 0x8f, 0x90, 0x2018, 0x2019, 0x201c, 0x201d, 0x2022, 0x2013, 0x2014, 0x2dc,
    0x2122, 0x161, 0x203a, 0x153, 0x9d, 0x17e, 0x178,
];

/// Текст с символами вместо ссылок на них.
pub fn unescape(text: &str) -> String {
    if !text.contains('&') {
        return text.to_string();
    }
    let reference = r"&(#[0-9]+;?|#[xX][0-9a-fA-F]+;?|[^\t\n\x0c <&#;]{1,32};?)";
    replace_with(reference, text, |m| {
        let name = m.group(1);
        match name.strip_prefix('#') {
            Some(number) => Some(numeric(number.trim_end_matches(';'))),
            None => longest_named(name),
        }
    })
}

fn numeric(number: &str) -> String {
    let code = match number.strip_prefix(['x', 'X']) {
        Some(hex) => u32::from_str_radix(hex, 16),
        None => number.parse(),
    };
    let code = match code {
        Ok(0) | Err(_) => 0xfffd,
        Ok(0x0d) => 0x0d,
        Ok(code @ 0x80..=0x9f) => WINDOWS_1252[code as usize - 0x80],
        Ok(code) => code,
    };
    let is_control = matches!(code, 0x1..=0x8 | 0xb | 0xe..=0x1f | 0x7f)
        || matches!(code, 0xfdd0..=0xfdef)
        || code & 0xfffe == 0xfffe;
    if is_control {
        return String::new();
    }
    char::from_u32(code).unwrap_or('\u{fffd}').to_string()
}

/// Самое длинное имя в начале name; остаток - как есть. None - такого символа нет.
fn longest_named(name: &str) -> Option<String> {
    name.char_indices()
        .map(|(at, ch)| at + ch.len_utf8())
        .rev()
        .filter(|end| *end > 1)
        .find_map(|end| Some(format!("{}{}", named(&name[..end])?, &name[end..])))
}

fn named(name: &str) -> Option<String> {
    thread_local! {
        static LINES: Vec<(&'static str, &'static str)> =
            NAMES.lines().filter_map(|line| line.split_once(' ')).collect();
    }
    LINES.with(|lines| {
        let at = lines.binary_search_by_key(&name, |(known, _)| known).ok()?;
        lines[at]
            .1
            .split(' ')
            .map(|code| u32::from_str_radix(code, 16).ok().and_then(char::from_u32))
            .collect()
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn references() {
        assert_eq!(unescape("a &lt; b &amp;&nbsp;c"), "a < b &\u{a0}c");
        assert_eq!(unescape("&#8381; &#x41; &#151;"), "\u{20bd} A \u{2014}");
        assert_eq!(unescape("&notit; &unknown; R&D"), "\u{ac}it; &unknown; R&D");
        assert_eq!(unescape("&#0;&#1;&#99999999999;"), "\u{fffd}\u{fffd}");
    }
}
