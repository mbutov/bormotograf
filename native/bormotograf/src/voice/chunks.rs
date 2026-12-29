//! Текст кусками для синтеза: по предложениям, длинные - по запятым и словам.

/// Текст кусками до limit символов; слово длиннее limit - как есть.
pub fn chunks(text: &str, limit: usize) -> Vec<String> {
    joined(pieces(text, limit).into_iter(), limit)
}

/// Предложения; длиннее limit - по запятым и точкам с запятой, а что и так длиннее - по словам (#163).
fn pieces(text: &str, limit: usize) -> Vec<String> {
    let mut found = Vec::new();
    for sentence in split_after(text.trim(), ".!?") {
        if length(sentence) <= limit {
            found.push(sentence.to_string());
            continue;
        }
        for part in split_after(sentence, ",;:") {
            if length(part) <= limit {
                found.push(part.to_string());
            } else {
                found.extend(joined(part.split_whitespace().map(String::from), limit));
            }
        }
    }
    found
}

/// Соседние куски через пробел, пока вместе не длиннее limit.
fn joined(pieces: impl Iterator<Item = String>, limit: usize) -> Vec<String> {
    let mut parts: Vec<String> = Vec::new();
    for piece in pieces.filter(|piece| !piece.is_empty()) {
        match parts.last_mut() {
            Some(last) if length(last) + 1 + length(&piece) <= limit => {
                last.push(' ');
                last.push_str(&piece);
            }
            _ => parts.push(piece),
        }
    }
    parts
}

/// Разрезать по пробелам после знаков marks; сами знаки остаются.
fn split_after<'t>(text: &'t str, marks: &str) -> Vec<&'t str> {
    let mut parts = Vec::new();
    let mut rest = text;
    let mut from = 0;
    while let Some(at) = rest[from..].find(char::is_whitespace).map(|at| from + at) {
        let after = rest[at..].trim_start();
        if rest[..at].ends_with(|ch| marks.contains(ch)) {
            parts.push(&rest[..at]);
            rest = after;
            from = 0;
        } else {
            from = rest.len() - after.len();
        }
    }
    parts.push(rest);
    parts
}

fn length(text: &str) -> usize {
    text.chars().count()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sentences_joined_up_to_limit() {
        assert_eq!(chunks("Раз. Два! Три?", 9), ["Раз. Два!", "Три?"]);
        assert!(chunks("  ", 9).is_empty());
    }

    #[test]
    fn long_sentence_split_by_commas_then_words() {
        let list: Vec<String> = (0..400).map(|i| format!("пункт {i}")).collect();
        let words = vec!["слово"; 300].join(" ");
        for text in [
            list.join(", ") + ".",
            words.clone(),
            format!("Да, {words}."),
        ] {
            let parts = chunks(&text, 600);
            assert!(parts.len() > 1);
            assert!(parts.iter().all(|part| length(part) <= 600));
            assert_eq!(parts.join(" "), text);
        }
    }

    #[test]
    fn word_longer_than_limit_kept() {
        assert_eq!(chunks("а длинноеслово б", 5), ["а", "длинноеслово", "б"]);
    }
}
