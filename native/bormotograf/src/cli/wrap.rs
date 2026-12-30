//! Перенос текста справки по ширине: по пробелам и после дефиса внутри слова.

use crate::text::pattern;

/// Кусок, после которого можно перенести: пробелы, часть слова с дефисом, слово.
const CHUNK: &str =
    r"\s+|[^\s]+?(?:-(?:(?<=\p{L}\p{L}-)|(?<=\p{L}-\p{L}-))(?=\p{L}-?\p{L})|(?=\s|\z))";

/// Строки не длиннее width символов.
pub fn wrap(text: &str, width: usize) -> Vec<String> {
    let text = text.split_whitespace().collect::<Vec<_>>().join(" ");
    let mut lines = vec![String::new()];
    for chunk in pattern::find_all(CHUNK, &text) {
        let chunk = chunk.all();
        let line = lines.last_mut().expect("строка всегда есть");
        if line.is_empty() || length(line) + length(chunk) <= width {
            if !(line.is_empty() && chunk == " ") {
                line.push_str(chunk);
            }
        } else if chunk == " " {
            lines.push(String::new());
        } else {
            lines.push(chunk.into());
        }
    }
    lines
        .iter()
        .map(|line| line.trim_end().to_string())
        .filter(|line| !line.is_empty())
        .collect()
}

/// Абзац с отступом у каждой строки.
pub fn paragraph(text: &str, width: usize, indent: usize) -> String {
    let pad = " ".repeat(indent);
    let lines = wrap(text, width.saturating_sub(indent).max(1));
    let lines: Vec<String> = lines.iter().map(|line| format!("{pad}{line}")).collect();
    lines.join("\n")
}

pub fn length(text: &str) -> usize {
    text.chars().count()
}

/// Текст, дополненный пробелами до width символов.
pub fn padded(text: &str, width: usize) -> String {
    let more = width.saturating_sub(length(text));
    format!("{text}{}", " ".repeat(more))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lines_fit() {
        assert_eq!(wrap("раз два  три", 7), ["раз два", "три"]);
        assert_eq!(wrap("раз два три", 6), ["раз", "два", "три"]);
        assert_eq!(wrap("", 10), [""; 0]);
        assert_eq!(wrap("длинноеслово и", 5), ["длинноеслово", "и"]);
    }

    #[test]
    fn hyphens() {
        assert_eq!(wrap("как MCP-сервер", 9), ["как MCP-", "сервер"]);
        assert_eq!(wrap("так --dry-run", 11), ["так --dry-", "run"]);
        assert_eq!(wrap("до 5-6 слов", 5), ["до", "5-6", "слов"]);
    }

    #[test]
    fn indented() {
        assert_eq!(paragraph("раз два три", 9, 2), "  раз два\n  три");
        assert_eq!(padded("да", 4), "да  ");
    }
}
