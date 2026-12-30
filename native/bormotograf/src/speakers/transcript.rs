//! Расшифровка: строки `[ЧЧ:ММ:СС] Кто: текст`.

use std::collections::BTreeMap;

/// Самая длинная подпись, знаков.
const LABEL_MAX: usize = 60;
const BOM: char = '\u{feff}';
/// Заголовок файла, когда расшифровано несколько.
const FILE_HEADER: &str = "== ";

/// Строка расшифровки.
#[derive(Debug, PartialEq)]
struct Line<'a> {
    /// Всё до подписи: отметка времени со скобками и пробелом.
    head: &'a str,
    who: Option<&'a str>,
    text: &'a str,
}

fn parse(line: &str) -> Line<'_> {
    let length = stamp(line.trim_start_matches(BOM)).map_or(0, |stamp| stamp.len() + "[] ".len());
    let bom = line.len() - line.trim_start_matches(BOM).len();
    let (head, rest) = line.split_at(bom + length);
    match rest.split_once(": ") {
        Some((who, text)) if is_label(who) => Line {
            head,
            who: Some(who),
            text,
        },
        _ => Line {
            head,
            who: None,
            text: rest,
        },
    }
}

/// Отметка времени в начале строки, без скобок.
fn stamp(line: &str) -> Option<&str> {
    let (stamp, _) = line.strip_prefix('[')?.split_once("] ")?;
    let is_time = stamp.chars().all(|c| c.is_ascii_digit() || c == ':');
    (is_time && !stamp.is_empty()).then_some(stamp)
}

/// Подпись, которая не ломает разбор строк: с двоеточием или переводом строки ломала бы (#138).
pub fn is_label(text: &str) -> bool {
    let is_common = !text.contains([':', '[', ']', '\r', '\n']);
    is_common && !text.is_empty() && text.chars().count() <= LABEL_MAX
}

/// Реплики говорящих: сначала тех, у кого их больше.
pub fn replies(text: &str) -> Vec<(&str, Vec<String>)> {
    let mut found: Vec<(&str, Vec<String>)> = Vec::new();
    for line in text.lines() {
        let line = parse(line);
        let (Some(who), Some(stamp)) = (line.who, stamp(line.head.trim_start_matches(BOM))) else {
            continue;
        };
        let reply = format!("[{stamp}] {}", line.text);
        match found.iter_mut().find(|(known, _)| *known == who) {
            Some((_, replies)) => replies.push(reply),
            None => found.push((who, vec![reply])),
        }
    }
    found.sort_by_key(|(_, replies)| std::cmp::Reverse(replies.len()));
    found
}

/// Новые подписи одним проходом: "А=Б" "Б=А" меняет их местами. Ответ - текст и сколько реплик у
/// каждой прежней подписи.
pub fn rename<'a>(
    text: &str,
    names: &BTreeMap<&'a str, &str>,
) -> (String, BTreeMap<&'a str, usize>) {
    let mut counts = BTreeMap::new();
    let renamed = text.split_inclusive('\n').map(|line| {
        let parsed = parse(line);
        let known = parsed.who.and_then(|who| names.get_key_value(who));
        let Some((old, new)) = known else {
            return line.to_owned();
        };
        *counts.entry(*old).or_default() += 1;
        format!("{}{new}: {}", parsed.head, parsed.text)
    });
    let text = renamed.collect();
    (text, counts)
}

/// Похоже на расшифровку: каждая непустая строка начинается с `[ЧЧ:ММ:СС]` или `[ЧЧ:ММ:СС кто]`.
pub fn is_transcript(text: &str) -> bool {
    let text = text.trim_start_matches(BOM);
    let mut lines = text
        .lines()
        .filter(|line| !line.trim().is_empty() && !line.starts_with(FILE_HEADER))
        .peekable();
    lines.peek().is_some() && lines.all(is_stamped)
}

fn is_stamped(line: &str) -> bool {
    let inside = line.strip_prefix('[').and_then(|x| x.split_once("] "));
    let Some((inside, _)) = inside else {
        return false;
    };
    let (time, who) = match inside.split_once(' ') {
        Some((time, who)) => (time, Some(who)),
        None => (inside, None),
    };
    let is_time = time.len() == "ЧЧ:ММ:СС".chars().count()
        && time.bytes().enumerate().all(|(i, byte)| match i {
            2 | 5 => byte == b':',
            _ => byte.is_ascii_digit(),
        });
    is_time && who.is_none_or(|who| !who.is_empty() && !who.contains(']'))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parts_of_line() {
        let parts = |line| {
            let Line { head, who, text } = parse(line);
            (head, who, text)
        };
        assert_eq!(
            parts("[00:00:01] Говорящий 1: да: вот"),
            ("[00:00:01] ", Some("Говорящий 1"), "да: вот")
        );
        assert_eq!(parts("Анна: да"), ("", Some("Анна"), "да"));
        assert_eq!(parts("[00:00:01] да"), ("[00:00:01] ", None, "да"));
        assert_eq!(parts("[1] см. [2]: да").1, None);
        assert_eq!(parts("в 10:30 начнём: да").1, None);
        let long = format!("{}: да", "я".repeat(LABEL_MAX + 1));
        assert_eq!(parts(&long).1, None);
        assert_eq!(parts("\u{feff}[00:01] Анна: да").1, Some("Анна"));
    }

    #[test]
    fn replies_by_count() {
        let text = "[00:00:01] А: раз\nБ: без времени\n[00:00:02] Б: два\r\n[00:00:03] Б: три\n";
        assert_eq!(
            replies(text),
            [
                (
                    "Б",
                    vec!["[00:00:02] два".into(), "[00:00:03] три".to_owned()]
                ),
                ("А", vec!["[00:00:01] раз".into()])
            ]
        );
    }

    #[test]
    fn names_swapped_and_the_rest_kept() {
        let text = "[00:00:01] А: раз\r\n[00:00:02] Б: А: два\n\nВ: три\nА: четыре";
        let names = BTreeMap::from([("А", "Б"), ("Б", "А"), ("Г", "Д")]);
        let (renamed, counts) = rename(text, &names);
        assert_eq!(
            renamed,
            "[00:00:01] Б: раз\r\n[00:00:02] А: А: два\n\nВ: три\nБ: четыре"
        );
        assert_eq!(counts, BTreeMap::from([("А", 2), ("Б", 1)]));
    }

    #[test]
    fn transcripts_and_other_texts() {
        for text in [
            "[00:00:01] Говорящий 1: привет\n\n[00:01:02] да\n",
            "\u{feff}[00:00:01] Говорящий 1: привет\n",
            "[10:00:00 собеседник] здравствуйте\n",
            "== a.mkv\n[00:00:01] привет\n== b.mkv\n[00:00:02] да\n",
        ] {
            assert!(is_transcript(text), "{text}");
        }
        for text in [
            "name: prod\ncurrent-context: prod\n",
            "[1] Иванов: статья\n",
            "[00:00:01] да\nпросто строка\n",
            "== a.mkv\n",
            "",
        ] {
            assert!(!is_transcript(text), "{text}");
        }
    }
}
