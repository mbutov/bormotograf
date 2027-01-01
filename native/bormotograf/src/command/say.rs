//! `bormo say`: произнести текст или записать его в звуковой файл. Озвучивает фоновый процесс.

use std::io::Read;
use std::path::PathBuf;
use std::process::Stdio;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{Value, json};

use super::Options;
use super::output::Output;
use crate::client::{Daemon, Trouble};
use crate::entry::Entry;
use crate::fetch::Failure;
use crate::models::{self, catalog::Catalog};
use crate::terminal::{self, print};
use crate::{process, silero, text};

/// Подмена моделей в тестах: ставить torch незачем.
const FAKE: &str = "BORMO_TEST_MODELS";
const INTERRUPTED: &str = "пользователь перебил: ответ оборван или не начат, что он сказал - в bormo \
                           chat\n";
const NOISE: &str = "ответ оборван: рядом шумно, а слов пользователя не разобрать\n";
const NEWER: &str = "ответ не прозвучал: пока он готовился, пользователь сказал ещё. Дополнить ответ и \
                     сказать снова:\n";
/// Как часто смотреть, не наша ли очередь.
const STEP: Duration = Duration::from_millis(100);

pub fn run(entry: &Entry, options: Options) -> Result<(), String> {
    let (engine, voice) = resolve(options.text("engine"), options.text("voice"))?;
    let seen = options.text("seen").map(seen_time).transpose()?;
    let text = given_text(options)?;
    if options.is_set("dry_run") {
        print(&(spoken(entry, engine, &text)? + "\n"));
        return Ok(());
    }
    let output = options.text("out").map(Output::new).transpose()?;
    if engine == "silero" && std::env::var_os(FAKE).is_none() {
        // torch и модель - здесь, с выводом в терминал, а не в фоновом процессе
        silero::prepare_for(entry).map_err(Failure::reason)?;
    }
    if text::for_piper(&text).trim().is_empty() {
        // эмодзи, разметка - и не играть тишину
        terminal::note("say: нечего произносить");
        return Ok(());
    }
    let mut request = json!({"cmd": "say", "text": text, "engine": engine, "voice": voice,
        "speed": options.number("speed"), "mute_mic": options.is_set("mute_mic"), "seen": seen});
    for (name, key) in [("speaker", "speaker"), ("ssh", "ssh"), ("mic", "mic")] {
        request[name] = options.text(key).into();
    }
    request["out"] = json!(output.as_ref().map(Output::written));
    let answer = ask(entry, &request)?;
    if let Some(output) = output {
        output.deliver()?;
    }
    if let Some(note) = answer["note"].as_str() {
        print(&format!("внимание: {note}\n")); // агент должен знать, что микрофон не выключился (#141)
    }
    if answer["interrupted"] == true {
        print(&interruption(&answer));
    }
    Ok(())
}

/// Почему ответ не дозвучал или не начат.
fn interruption(answer: &Value) -> String {
    let lines = answer["lines"].as_array().into_iter().flatten();
    let text = |line: &Value, key: &str| line[key].as_str().unwrap_or_default().to_owned();
    let lines = lines.map(|line| format!("[{}] {}\n", text(line, "time"), text(line, "text")));
    let lines: String = lines.collect();
    match (lines.as_str(), answer["noise"] == true) {
        ("", true) => NOISE.into(),
        ("", false) => INTERRUPTED.into(),
        _ => format!("{NEWER}{lines}"),
    }
}

/// --seen: время строки chat; агент может взять его вместе со скобками.
fn seen_time(given: &str) -> Result<&str, String> {
    let time = given.trim_matches(['[', ']', ' ']);
    let parts: Vec<&str> = time.split(':').collect();
    let is_number = |part: &&str| part.len() == 2 && part.bytes().all(|byte| byte.is_ascii_digit());
    match parts.len() == 3 && parts.iter().all(is_number) {
        true => Ok(time),
        false => Err(format!(
            "--seen {given}: нужно время строки bormo chat, ЧЧ:ММ:СС"
        )),
    }
}

/// Слова команды, а без них - stdin.
fn given_text(options: Options) -> Result<String, String> {
    let words = options.0["text"].as_array().into_iter().flatten();
    let words: Vec<&str> = words.filter_map(Value::as_str).collect();
    let text = words.join(" ");
    if !text.is_empty() {
        return Ok(text);
    }
    let mut bytes = Vec::new();
    let read = std::io::stdin().read_to_end(&mut bytes);
    read.map_err(|e| format!("текст из stdin: {e}"))?;
    Ok(String::from_utf8_lossy(&bytes).into_owned())
}

/// Движок и голос. Без движка - по имени голоса: голоса Silero и Piper не пересекаются. Голос
/// другого движка или неизвестный - ошибка, а не молча голос по умолчанию.
fn resolve<'a>(
    engine: Option<&'a str>,
    voice: Option<&'a str>,
) -> Result<(&'a str, Option<&'a str>), String> {
    let is_silero = |voice: &str| silero::VOICES.contains(&voice);
    let engine = engine.unwrap_or(match voice {
        Some(voice) if is_silero(voice) => "silero",
        _ => "piper",
    });
    let Some(voice) = voice else {
        return Ok((engine, None));
    };
    let piper: Vec<String> = Catalog::load()?.voices.into_keys().collect();
    let own = match (is_silero(voice), piper.iter().any(|name| name == voice)) {
        (true, _) => "silero",
        (_, true) => "piper",
        _ => {
            return Err(format!(
                "нет голоса {voice}, есть: Piper - {}; Silero - {}",
                piper.join(", "),
                silero::VOICES.join(", ")
            ));
        }
    };
    match own == engine {
        true => Ok((engine, Some(voice))),
        false => Err(format!(
            "голос {voice} - у движка {own}, а не {engine}: --engine {own} или без --engine"
        )),
    }
}

/// --dry-run: текст, каким его получит голос.
fn spoken(entry: &Entry, engine: &str, text: &str) -> Result<String, String> {
    if engine != "silero" {
        return Ok(text::for_piper(text));
    }
    silero::python(entry)?;
    let mut line = silero::program(entry);
    line.push("--words".into()); // ударения RUAccent - на Python
    let mut child = process::command(&line)?
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .map_err(|e| format!("{}: {e}", line[0]))?;
    if let Some(mut stdin) = child.stdin.take() {
        let _ = std::io::Write::write_all(&mut stdin, text.as_bytes()); // не дочитал - скажет код
    }
    let done = child.wait_with_output().map_err(|e| e.to_string())?;
    match done.status.success() {
        true => Ok(String::from_utf8_lossy(&done.stdout).into_owned()),
        false => Err("ударения Silero не расставить: причина - выше".into()),
    }
}

/// Ответ процесса на `say`. Оборвалось посреди фразы - не повторять: она прозвучала бы дважды
/// (#225).
fn ask(entry: &Entry, request: &Value) -> Result<Value, String> {
    let mut daemon = Daemon::get(entry)?;
    let _ticket = match daemon.is_shared() || !request["out"].is_null() {
        true => None, // очередь ведёт общий процесс
        false => Some(Ticket::waited()?),
    };
    match daemon.ask(request) {
        Ok(answer) => Ok(answer),
        Err(Trouble::Lost) if daemon.is_shared() => {
            Err("ответ оборван: фоновый процесс завершился посреди фразы".into())
        }
        Err(trouble) => Err(daemon.reason(trouble)),
    }
}

/// Место в очереди ответов без общего процесса: отметки в каталоге playing.
struct Ticket(PathBuf);

impl Ticket {
    /// Встать в очередь и дождаться её.
    fn waited() -> Result<Self, String> {
        let folder = models::home().join("playing");
        let since = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default();
        let name = format!("queue.{}.{}", since.as_nanos(), std::process::id());
        let ticket = Self(folder.join(&name));
        std::fs::create_dir_all(&folder)
            .and_then(|()| std::fs::write(&ticket.0, ""))
            .map_err(|e| format!("очередь ответов: {e}"))?;
        let is_waiting = || {
            let others = std::fs::read_dir(&folder).into_iter().flatten().flatten();
            let mut others = others.map(|entry| entry.file_name().to_string_lossy().into_owned());
            others.any(|other| other.starts_with("queue.") && other < name && is_owned(&other))
        };
        while is_waiting() {
            std::thread::sleep(STEP);
        }
        Ok(ticket)
    }
}

/// Отметка принадлежит живому процессу: снятый посреди ответа её не убрал.
fn is_owned(ticket: &str) -> bool {
    let pid = ticket.split('.').nth(2).and_then(|pid| pid.parse().ok());
    pid.is_some_and(process::alive)
}

impl Drop for Ticket {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.0);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn why_interrupted() {
        assert_eq!(interruption(&json!({"interrupted": true})), INTERRUPTED);
        let noise = json!({"interrupted": true, "noise": true});
        assert_eq!(interruption(&noise), NOISE);
        let lines = json!([{"time": "10:20:30", "text": "И тесты."}]);
        let newer = interruption(&json!({"interrupted": true, "lines": lines}));
        assert!(newer.ends_with(":\n[10:20:30] И тесты.\n"), "{newer}");
    }

    #[test]
    fn seen_time_checked() {
        assert_eq!(seen_time("10:20:30"), Ok("10:20:30"));
        assert_eq!(seen_time("[10:20:30]"), Ok("10:20:30"));
        for wrong in ["", "10:20", "10:20:3", "вчера", "1:2:3:4"] {
            assert!(seen_time(wrong).is_err(), "{wrong}");
        }
    }

    #[test]
    fn engine_by_voice() {
        assert_eq!(resolve(None, None), Ok(("piper", None)));
        assert_eq!(resolve(None, Some("xenia")), Ok(("silero", Some("xenia"))));
        assert_eq!(resolve(Some("silero"), None), Ok(("silero", None)));
        let other = resolve(Some("piper"), Some("xenia")).unwrap_err();
        assert!(other.contains("--engine silero"), "{other}");
        let unknown = resolve(None, Some("frob")).unwrap_err();
        assert!(
            unknown.starts_with("нет голоса frob, есть: Piper - "),
            "{unknown}"
        );
    }

    #[test]
    fn dead_tickets_do_not_wait() {
        assert!(is_owned(&format!("queue.1.{}", std::process::id())));
        assert!(!is_owned(&format!("queue.1.{}", u32::MAX)));
        assert!(!is_owned("queue.1"));
    }
}
