//! Разбор командной строки bormo: слова, ключи, их значения и сообщения об ошибках.
//!
//! Ключ узнаётся по полному имени или по его однозначному началу (`--interr`), значение -
//! следующим словом, через `=` или слитно с коротким ключом (`-oответ.ogg`). Отрицательное
//! число и слово с пробелом - значение, а не ключ, после `--` ключей нет.

use serde_json::{Map, Value};

use super::commands;
use super::recorded::Recorded;
use super::table::{Arg, Command, Count, Kind};
use crate::text::pattern;

/// Значения ключей и слов команды по их именам.
pub type Values = Map<String, Value>;

/// Что просят.
pub enum Request {
    /// Справка команды или общая.
    Help(Option<&'static Command>),
    Version,
    Run(Call),
}

/// Команда с разобранными ключами.
pub struct Call {
    pub command: &'static Command,
    pub values: Values,
    /// Командная строка без текста и личного - для журнала ошибок (#166).
    pub recorded: String,
}

/// Ошибка в командной строке; command - чью показать подсказку.
pub struct Refusal {
    pub command: Option<&'static Command>,
    pub message: String,
}

/// Есть у каждой команды.
static HELP: Arg = commands::HELP_FLAG;
const NUMBER: &str = r"^-(\d+(_\d+)*(\.\d+(_\d+)*)?|\.\d+(_\d+)*)$";

pub fn parse(args: &[String]) -> Result<Request, Refusal> {
    let refuse = |message| Refusal {
        command: None,
        message,
    };
    let Some(first) = args.first() else {
        return Err(refuse("не хватает аргументов: КОМАНДА".into()));
    };
    match find(commands::TOP, first).map_err(refuse)? {
        Token::Option(arg, None) if arg.long == HELP.long => return Ok(Request::Help(None)),
        Token::Option(_, None) => return Ok(Request::Version),
        Token::Option(arg, Some(value)) => return Err(refuse(excess(arg, &value))),
        Token::Unknown => return Err(refuse(format!("неизвестные аргументы: {first}"))),
        Token::Word => {}
    }
    let command = commands::find(first).ok_or_else(|| refuse(unknown_command(first)))?;
    Line::new(command)
        .read(&args[1..])
        .map_err(|message| Refusal {
            command: Some(command),
            message,
        })
}

pub fn unknown_command(name: &str) -> String {
    format!("нет такой команды: {name}; команды - bormo help")
}

/// Чем оказалось слово командной строки.
enum Token {
    Option(&'static Arg, Option<String>),
    Unknown,
    Word,
}

/// Ключ с этим именем, с однозначным его началом или слово.
fn find(options: &'static [Arg], text: &str) -> Result<Token, String> {
    if !text.starts_with('-') || text == "-" {
        return Ok(Token::Word);
    }
    let own = || options.iter().filter(|arg| arg.long.is_some());
    let known = || std::iter::once(&HELP).chain(own().filter(|arg| arg.long != HELP.long));
    let exact = |name: &str| known().find(|arg| arg.names().any(|own| own == name));
    if let Some(arg) = exact(text) {
        return Ok(Token::Option(arg, None));
    }
    let (name, value) = match text.split_once('=') {
        Some((name, value)) => (name, Some(value.to_string())),
        None => (text, None),
    };
    if let Some(arg) = exact(name) {
        return Ok(Token::Option(arg, value));
    }
    if name.starts_with("--") {
        let begun: Vec<&Arg> = known()
            .filter(|arg| arg.long.is_some_and(|long| long.starts_with(name)))
            .collect();
        match begun[..] {
            [] => {}
            [arg] => return Ok(Token::Option(arg, value)),
            _ => {
                let names: Vec<&str> = begun.iter().filter_map(|arg| arg.long).collect();
                let names = names.join(", ");
                return Err(format!("неоднозначный ключ {text}: подходят {names}"));
            }
        }
    } else if let Some((at, _)) = text.char_indices().nth(2)
        && let Some(arg) = known().find(|arg| arg.short == Some(&text[..at]))
    {
        return Ok(Token::Option(arg, Some(text[at..].to_string())));
    }
    if pattern::found(NUMBER, text) || text.contains(' ') {
        return Ok(Token::Word);
    }
    Ok(Token::Unknown)
}

fn excess(arg: &Arg, value: &str) -> String {
    format!("{}: лишнее значение '{value}'", arg.title())
}

/// Разбираемая строка одной команды.
struct Line {
    command: &'static Command,
    values: Values,
    words: Vec<String>,
    unknown: Vec<String>,
    /// Названный ключ из тех, что нельзя вместе.
    exclusive: Option<&'static Arg>,
    recorded: Recorded,
}

impl Line {
    fn new(command: &'static Command) -> Self {
        let values = command
            .args
            .iter()
            .map(|arg| (arg.name(), initial(arg)))
            .collect();
        Self {
            command,
            values,
            words: Vec::new(),
            unknown: Vec::new(),
            exclusive: None,
            recorded: Recorded::new(command.name),
        }
    }

    fn read(mut self, args: &[String]) -> Result<Request, String> {
        let mut at = 0;
        while at < args.len() {
            let text = &args[at];
            at += 1;
            if text == "--" {
                args[at..].iter().for_each(|word| self.word(word));
                break;
            }
            match find(self.command.args, text)? {
                Token::Option(arg, value) if arg.long == HELP.long && value.is_none() => {
                    return Ok(Request::Help(Some(self.command)));
                }
                Token::Option(arg, value) => at += self.option(arg, value, &args[at..])?,
                Token::Unknown => self.unknown.push(text.clone()),
                Token::Word => self.word(text),
            }
        }
        self.finish().map(Request::Run)
    }

    fn word(&mut self, word: &str) {
        self.recorded.word(word);
        self.words.push(word.into());
    }

    /// Ключ со значениями; сколько следующих слов он забрал.
    fn option(
        &mut self,
        arg: &'static Arg,
        joined: Option<String>,
        rest: &[String],
    ) -> Result<usize, String> {
        self.exclude(arg)?;
        self.recorded.option(arg);
        if arg.count == Count::No {
            self.values.insert(arg.name(), true.into());
            return match joined {
                None => Ok(0),
                // -no ФАЙЛ: короткие ключи слитно
                Some(more) if arg.short.is_some() => {
                    match find(self.command.args, &format!("-{more}"))? {
                        Token::Option(next, value) => self.option(next, value, rest),
                        _ => Err(excess(arg, &more)),
                    }
                }
                Some(value) => Err(excess(arg, &value)),
            };
        }
        let taken: Vec<String> = match joined {
            Some(value) => vec![value],
            None => self.following(arg, rest)?,
        };
        if arg.count == Count::Two && taken.len() != 2 {
            return Err(format!("{}: нужно значений: 2", arg.title()));
        }
        let used = if rest.starts_with(&taken) {
            taken.len()
        } else {
            0
        };
        self.store(arg, taken)?;
        Ok(used)
    }

    /// Слова после ключа, которые ему подходят.
    fn following(&self, arg: &Arg, rest: &[String]) -> Result<Vec<String>, String> {
        let limit = match arg.count {
            Count::One => 1,
            Count::Two => 2,
            _ => usize::MAX,
        };
        let mut taken = Vec::new();
        for text in rest.iter().take(limit) {
            if text == "--" || !matches!(find(self.command.args, text)?, Token::Word) {
                break;
            }
            taken.push(text.clone());
        }
        if arg.count == Count::One && taken.is_empty() {
            return Err(format!("{}: нужно значение", arg.title()));
        }
        Ok(taken)
    }

    fn exclude(&mut self, arg: &'static Arg) -> Result<(), String> {
        if !arg.is_exclusive {
            return Ok(());
        }
        match self.exclusive.replace(arg) {
            Some(other) if other.long != arg.long => Err(format!(
                "{}: нельзя вместе с {}",
                arg.title(),
                other.title()
            )),
            _ => Ok(()),
        }
    }

    fn store(&mut self, arg: &Arg, texts: Vec<String>) -> Result<(), String> {
        self.recorded.values(arg, &texts);
        let mut found = Vec::new();
        for text in &texts {
            found.push(value(arg, text)?);
        }
        let name = arg.name();
        if arg.is_repeated {
            match self.values.get_mut(&name) {
                Some(Value::Array(before)) => before.extend(found),
                _ => {
                    self.values.insert(name, found.into());
                }
            }
            return Ok(());
        }
        let is_single = matches!(arg.count, Count::One | Count::Optional);
        let stored = match found.pop() {
            Some(single) if is_single => single,
            last => {
                found.extend(last);
                found.into()
            }
        };
        self.values.insert(name, stored);
        Ok(())
    }

    /// Раздать слова без ключа и проверить, что нет ни лишних, ни недостающих.
    fn finish(mut self) -> Result<Call, String> {
        let places = || self.command.args.iter().filter(|arg| arg.long.is_none());
        let mut words = std::mem::take(&mut self.words);
        let mut missing = Vec::new();
        let mut taken = Vec::new();
        for arg in places() {
            let count = match arg.count {
                Count::Any | Count::AtLeastOne => words.len(),
                _ => words.len().min(1),
            };
            if count > 0 {
                taken.push((arg, words.drain(..count).collect::<Vec<_>>()));
            } else if matches!(arg.count, Count::One | Count::AtLeastOne) {
                missing.push(arg.title());
            }
        }
        if !missing.is_empty() {
            return Err(format!("не хватает аргументов: {}", missing.join(", ")));
        }
        for (arg, texts) in taken {
            self.store(arg, texts)?;
        }
        self.unknown.append(&mut words);
        if !self.unknown.is_empty() {
            return Err(unknown_arguments(&self.unknown));
        }
        Ok(Call {
            command: self.command,
            values: self.values,
            recorded: self.recorded.line(),
        })
    }
}

fn unknown_arguments(unknown: &[String]) -> String {
    let mut message = format!("неизвестные аргументы: {}", unknown.join(" "));
    // "-1,5%" - текст, а не ключ (#207)
    if unknown.iter().any(|text| pattern::found(r"^-[\d.,]", text)) {
        message += "; текст с минусом в начале - после --: bormo say -- '-1,5%'";
    }
    message
}

/// Значение, если ключ не назвали.
fn initial(arg: &Arg) -> Value {
    match (arg.count, arg.default) {
        (Count::No, _) => false.into(),
        (Count::Any, _) if arg.long.is_none() => Value::Array(Vec::new()),
        (_, None) => Value::Null,
        (_, Some(text)) => value(arg, text).unwrap_or(Value::Null),
    }
}

fn value(arg: &Arg, text: &str) -> Result<Value, String> {
    let refuse = |why: String| format!("{}: {why}", arg.title());
    let wrong = || refuse(format!("не то значение: '{text}'"));
    let value: Value = match arg.kind {
        Kind::Text => text.into(),
        Kind::Integer => text.trim().parse::<i64>().map_err(|_| wrong())?.into(),
        Kind::Number => finite(text).ok_or_else(wrong)?.into(),
        Kind::Speed => {
            let speed = finite(text).ok_or_else(|| refuse(format!("нужно число: {text}")))?;
            if speed <= 0.0 || speed > 10.0 {
                return Err(refuse(format!("скорость - больше 0 и до 10: {text}")));
            }
            speed.into()
        }
    };
    if !arg.choices.is_empty() && !arg.choices.contains(&text) {
        let choices = arg.choices.join(", ");
        return Err(refuse(format!(
            "нет такого значения: '{text}', можно: {choices}"
        )));
    }
    Ok(value)
}

fn finite(text: &str) -> Option<f64> {
    text.trim().parse().ok().filter(|n: &f64| n.is_finite())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(args: &[&str]) -> Result<Call, String> {
        let args: Vec<String> = args.iter().map(|s| s.to_string()).collect();
        match parse(&args) {
            Ok(Request::Run(call)) => Ok(call),
            Ok(Request::Help(command)) => {
                Err(format!("справка {}", command.map_or("", |c| c.name)))
            }
            Ok(Request::Version) => Err("версия".into()),
            Err(refusal) => Err(refusal.message),
        }
    }

    fn values(args: &[&str]) -> Values {
        run(args).unwrap_or_else(|e| panic!("{args:?}: {e}")).values
    }

    fn refused(args: &[&str]) -> String {
        run(args)
            .map(|call| call.recorded)
            .expect_err("должна быть ошибка")
    }

    #[test]
    fn words_and_options_in_any_order() {
        let say = values(&[
            "say",
            "привет",
            "--speed",
            "1.2",
            "мир",
            "-oответ.ogg",
            "-n",
        ]);
        assert_eq!(say["text"], serde_json::json!(["привет", "мир"]));
        assert_eq!(say["speed"], 1.2);
        assert_eq!(say["out"], "ответ.ogg");
        assert_eq!(say["dry_run"], true);
        assert_eq!(say["mute_mic"], false);
        assert_eq!(say["voice"], Value::Null);
        assert_eq!(values(&["say", "-no", "a.ogg"])["out"], "a.ogg");
        assert_eq!(values(&["say", "--voice=xenia"])["voice"], "xenia");
        assert_eq!(values(&["chat", "--interr"])["interrupt"], true);
        assert_eq!(values(&["say"])["text"], serde_json::json!([]));
    }

    #[test]
    fn text_that_looks_like_option() {
        for text in ["-5", "-1.5", "-5 градусов", "-"] {
            assert_eq!(values(&["say", text])["text"], serde_json::json!([text]));
        }
        let after = values(&["say", "--dry-run", "--", "-1,5%", "--voice"]);
        assert_eq!(after["text"], serde_json::json!(["-1,5%", "--voice"]));
        assert!(refused(&["say", "-1,5%"]).contains("после --: bormo say"));
        assert_eq!(
            refused(&["say", "--bogus", "x"]),
            "неизвестные аргументы: --bogus"
        );
    }

    #[test]
    fn several_values() {
        let voices = values(&["voices", "--add", "Иванов Иван", "я.ogg"]);
        assert_eq!(voices["add"], serde_json::json!(["Иванов Иван", "я.ogg"]));
        assert_eq!(
            refused(&["voices", "--add", "Иванов"]),
            "--add: нужно значений: 2"
        );
        let setup = values(&["setup", "--voice", "denis", "--voice", "xenia"]);
        assert_eq!(setup["voice"], serde_json::json!(["denis", "xenia"]));
        assert_eq!(setup["asr"], Value::Null);
        let agents = |more: &[&str]| values(&[&["agents"], more].concat())["install_mcp"].clone();
        assert_eq!(agents(&[]), Value::Null);
        assert_eq!(agents(&["--install-mcp"]), serde_json::json!([]));
        assert_eq!(
            agents(&["--install-mcp", "codex", "cursor"]),
            serde_json::json!(["codex", "cursor"])
        );
    }

    #[test]
    fn numbers() {
        assert_eq!(values(&["speakers", "a.txt"])["examples"], 5);
        assert_eq!(values(&["serve", "--idle", "120"])["idle"], 120.0);
        assert_eq!(
            refused(&["speakers", "a.txt", "--examples", "x"]),
            "--examples: не то значение: 'x'"
        );
        for speed in ["0", "-1", "abc", "nan", "11"] {
            assert!(refused(&["say", "--speed", speed]).starts_with("--speed: "));
        }
    }

    #[test]
    fn refusals() {
        assert_eq!(refused(&[]), "не хватает аргументов: КОМАНДА");
        assert_eq!(
            refused(&["frob"]),
            "нет такой команды: frob; команды - bormo help"
        );
        assert_eq!(refused(&["transcribe"]), "не хватает аргументов: ФАЙЛ");
        assert_eq!(
            refused(&["say", "--engine", "foo"]),
            "--engine: нет такого значения: 'foo', можно: piper, silero"
        );
        assert_eq!(refused(&["say", "--out"]), "-o/--out: нужно значение");
        assert_eq!(
            refused(&["say", "--out", "--dry-run"]),
            "-o/--out: нужно значение"
        );
        assert_eq!(
            refused(&["agents", "--update", "--install-skill"]),
            "--install-skill: нельзя вместе с --update"
        );
        assert_eq!(
            refused(&["say", "--mute-mic=1"]),
            "--mute-mic: лишнее значение '1'"
        );
        assert!(refused(&["say", "--s"]).starts_with("неоднозначный ключ --s: подходят --speed"));
        assert_eq!(refused(&["stop", "всё"]), "неизвестные аргументы: всё");
    }

    #[test]
    fn help_and_version() {
        assert_eq!(refused(&["--help"]), "справка ");
        assert_eq!(refused(&["say", "текст", "-h"]), "справка say");
        assert_eq!(refused(&["-V"]), "версия");
    }

    #[test]
    fn recorded_without_text_names_and_paths() {
        let line = |args: &[&str]| run(args).unwrap().recorded;
        assert_eq!(
            line(&[
                "say",
                "секретный",
                "текст",
                "--voice",
                "dmitri",
                "--speed",
                "1.2"
            ]),
            "bormo say <текст> <текст> --voice <...> --speed 1.2"
        );
        assert_eq!(
            line(&[
                "transcribe",
                "--asr",
                "ru",
                "/home/u/собеседование Иванова.mp3"
            ]),
            "bormo transcribe --asr ru <файл .mp3>"
        );
        assert_eq!(
            line(&[
                "chat",
                "--voice",
                "Иванов Иван",
                "--typing",
                "--ssh=user@laptop"
            ]),
            "bormo chat --voice <...> --typing --ssh <...>"
        );
        assert_eq!(
            line(&["name", "созвон.txt", "Говорящий 1=И. Иванов"]),
            "bormo name <файл .txt> <...>"
        );
    }
}
