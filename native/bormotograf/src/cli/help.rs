//! Справка: `bormo --help`, `bormo КОМАНДА --help` и подсказка при ошибке.

use super::commands::{self, ENVIRONMENT, GROUPS, HELP_FLAG, TOP};
use super::table::{Arg, Command, Count};
use super::wrap::{length, padded, paragraph, wrap};
use super::{DOCS, ISSUES, SUMMARY};

/// Не шире, даже в широком терминале: так справку легче читать.
const MAX_WIDTH: usize = 78;
const MIN_TEXT: usize = 11;
/// Примеры длиннее не выравнивают колонку пояснений.
const EXAMPLE_COLUMN: usize = 45;
/// Правее этой колонки пояснения ключей не начинаются.
const HELP_COLUMN: usize = 30;
const PREFIX: &str = "использование: ";
const VARIABLE_INDENT: usize = 6;

/// Ширина справки для терминала из columns колонок.
pub fn width(columns: usize) -> usize {
    columns.saturating_sub(2).min(MAX_WIDTH)
}

/// Общая справка: команды по группам, переменные окружения.
pub fn general(width: usize) -> String {
    let parts = [
        format!("{}\n", general_usage()),
        format!("bormo - {SUMMARY}.\n"),
        format!("команды:\n{}\n", list_of_commands()),
        format!(
            "ключи:\n{}\n",
            arguments(TOP.iter(), column(TOP, width), width)
        ),
        "справка по команде: bormo КОМАНДА --help, всё сразу: bormo man\n".into(),
        format!("переменные окружения:\n{}\n", variables()),
        format!("документация: {DOCS}\nошибки и пожелания: bormo report, {ISSUES}\n"),
    ];
    parts.join("\n")
}

/// Справка команды.
pub fn command(command: &Command, width: usize) -> String {
    let args = with_help(command);
    let column = column(&args, width);
    let mut parts = vec![
        format!("{}\n", usage(command, width)),
        format!("{}\n", paragraph(command.description, MAX_WIDTH, 0)),
    ];
    for (title, is_option) in [("аргументы", false), ("ключи", true)] {
        let mut shown = args
            .iter()
            .filter(|arg| arg.long.is_some() == is_option && !arg.is_hidden)
            .peekable();
        if shown.peek().is_some() {
            parts.push(format!("{title}:\n{}\n", arguments(shown, column, width)));
        }
    }
    parts.push(format!("примеры:\n{}\n", examples(command, "  ")));
    parts.push(format!("подробнее: {DOCS}#{}\n", command.anchor));
    parts.join("\n")
}

pub fn general_usage() -> String {
    format!("{PREFIX}bormo КОМАНДА [ключи]")
}

/// Строка "использование": ключи, потом слова; не помещается - с переносами.
pub fn usage(command: &Command, width: usize) -> String {
    let program = format!("bormo {}", command.name);
    let (options, words) = usage_parts(command);
    let line = [vec![program.clone()], options.clone(), words.clone()].concat();
    let line = line.join(" ");
    let width = width.max(MIN_TEXT);
    if length(PREFIX) + length(&line) <= width {
        return format!("{PREFIX}{line}");
    }
    let indent = length(PREFIX) + length(&program) + 1;
    let is_program_long = (length(PREFIX) + length(&program)) * 4 > width * 3;
    let indent = if is_program_long {
        length(PREFIX)
    } else {
        indent
    };
    let mut lines = filled(&options, width, indent);
    lines.extend(filled(&words, width, indent));
    let pad = format!("\n{}", " ".repeat(indent));
    let first = if is_program_long { &pad } else { " " };
    format!("{PREFIX}{program}{first}{}", lines.join(&pad))
}

/// Ключи и слова команды одной строкой, без "использование: bormo КОМАНДА".
pub fn usage_line(command: &Command) -> String {
    let (options, words) = usage_parts(command);
    [options, words].concat().join(" ")
}

/// Примеры с пояснениями в одну колонку; после длинной команды - пояснение сразу за ней.
pub fn examples(command: &Command, indent: &str) -> String {
    let lengths = command.examples.iter().map(|(line, _)| length(line));
    let width = lengths.filter(|n| *n <= EXAMPLE_COLUMN).max().unwrap_or(0);
    let lines: Vec<String> = command
        .examples
        .iter()
        .map(|(line, note)| match *note {
            "" => format!("{indent}{line}"),
            note => format!("{indent}{}   # {note}", padded(line, width)),
        })
        .collect();
    lines.join("\n")
}

fn with_help(command: &Command) -> Vec<Arg> {
    let mut args = vec![HELP_FLAG];
    args.extend(command.args);
    args
}

fn usage_parts(command: &Command) -> (Vec<String>, Vec<String>) {
    let (mut options, mut words) = (Vec::new(), Vec::new());
    let args: Vec<Arg> = with_help(command)
        .into_iter()
        .filter(|arg| !arg.is_hidden)
        .collect();
    let is_exclusive = |at: usize| args.get(at).is_some_and(|arg| arg.is_exclusive);
    for (at, arg) in args.iter().enumerate() {
        let Some(name) = arg.names().next() else {
            words.push(arg.placeholder());
            continue;
        };
        let text = with_placeholder(name, arg);
        let is_inside = arg.is_exclusive && at > 0 && is_exclusive(at - 1);
        let open = if is_inside { "" } else { "[" };
        let close = if arg.is_exclusive && is_exclusive(at + 1) {
            " |"
        } else {
            "]"
        };
        options.push(format!("{open}{text}{close}"));
    }
    (options, words)
}

fn with_placeholder(name: &str, arg: &Arg) -> String {
    match arg.count {
        Count::No => name.into(),
        _ => format!("{name} {}", arg.placeholder()),
    }
}

/// Части через пробел, строками, которые вместе с отступом не шире width.
fn filled(parts: &[String], width: usize, indent: usize) -> Vec<String> {
    let mut lines: Vec<String> = Vec::new();
    for part in parts {
        match lines.last_mut() {
            Some(line) if indent + length(line) + 1 + length(part) <= width => {
                line.push(' ');
                line.push_str(part);
            }
            _ => lines.push(part.clone()),
        }
    }
    lines
}

/// Как ключ или слово названы в списке: -o, --out ФАЙЛ.
fn title(arg: &Arg) -> String {
    match arg.long {
        None => arg.metavar.concat(),
        Some(_) => {
            let names: Vec<&str> = arg.names().collect();
            with_placeholder(&names.join(", "), arg)
        }
    }
}

/// Колонка, с которой начинаются пояснения.
fn column(args: &[Arg], width: usize) -> usize {
    let shown = args.iter().filter(|arg| !arg.is_hidden);
    let longest = shown.map(|arg| length(&title(arg))).max().unwrap_or(0);
    let limit = HELP_COLUMN.min(width.saturating_sub(20).max(4));
    (longest + 4).min(limit)
}

fn arguments<'a>(args: impl Iterator<Item = &'a Arg>, column: usize, width: usize) -> String {
    let mut lines = Vec::new();
    for arg in args {
        let title = format!("  {}", title(arg));
        let mut notes = wrap(arg.help, width.saturating_sub(column).max(MIN_TEXT)).into_iter();
        if length(&title) + 2 <= column {
            let first = notes.next().unwrap_or_default();
            lines.push(format!("{}{first}", padded(&title, column)));
        } else {
            lines.push(title);
        }
        lines.extend(notes.map(|note| format!("{}{note}", " ".repeat(column))));
    }
    lines.join("\n")
}

fn list_of_commands() -> String {
    let width = commands::all().map(|c| length(c.name)).max().unwrap_or(0);
    let mut lines = Vec::new();
    for (group, commands) in GROUPS {
        lines.push(format!("  {group}"));
        for command in *commands {
            let name = padded(command.name, width);
            lines.push(format!("    {name}  {}", command.summary));
        }
    }
    lines.join("\n")
}

fn variables() -> String {
    let lines: Vec<String> = ENVIRONMENT
        .iter()
        .map(|(name, text)| {
            let text = paragraph(text, MAX_WIDTH, VARIABLE_INDENT);
            format!("  {name}\n{text}")
        })
        .collect();
    lines.join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn everything_described() {
        for command in commands::all() {
            assert!(!command.summary.is_empty() && !command.examples.is_empty());
            for arg in command.args.iter().filter(|arg| !arg.is_hidden) {
                let title = format!("{} {}", command.name, arg.title());
                assert!(!arg.help.is_empty(), "{title}: нет пояснения");
                let has_value = arg.count != Count::No;
                let is_named = !arg.metavar.is_empty() || !arg.choices.is_empty();
                assert!(!has_value || is_named, "{title}: значение не названо");
            }
        }
    }

    #[test]
    fn fits_width() {
        for columns in [80, 200] {
            let width = width(columns);
            for command in commands::all() {
                let text = usage(command, width);
                assert!(text.lines().all(|line| length(line) <= width), "{text}");
            }
        }
    }

    #[test]
    fn exclusive_options_in_usage() {
        let agents = commands::find("agents").unwrap();
        let expected = "[-h] [--install-skill | --install-mcp [АГЕНТ ...] | --update]";
        assert_eq!(usage_line(agents), expected);
    }

    #[test]
    fn hidden_option_not_shown() {
        let chat = commands::find("chat").unwrap();
        assert!(!command(chat, MAX_WIDTH).contains("--speech-events"));
    }
}
