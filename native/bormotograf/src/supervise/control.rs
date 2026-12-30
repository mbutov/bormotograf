//! Команды сторожу от рабочего процесса и `bormo serve --stop`.
//!
//! Локальный сокет, на соединение - строка JSON с ключом и строка ответа:
//! `{"ok": true, "value": ...}` или `{"ok": false, "error": ...}`. Команды:
//!
//! * `capture` - запустить захват звука (command) в журнал path;
//! * `release` - закончить захват, журнал удалить;
//! * `captures` - какие захваты идут;
//! * `muted` - микрофон mic выключен (command вернёт его) или уже включён;
//! * `leaving` - рабочий процесс выходит сам: не проверять и не перезапускать;
//! * `stop` - остановить рабочий процесс, который не отвечает;
//! * `ping`.

use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::Arc;
use std::sync::atomic::Ordering::SeqCst;
use std::time::Duration;

use serde_json::{Map, Value, json};

use super::{Shared, mics};

const TIMEOUT: Duration = Duration::from_secs(10);
/// Команда не бывает длиннее: столько от чужой программы не копить.
const MAX_MESSAGE: u64 = 1 << 20;

/// Принимать команды, каждое соединение - в своём потоке.
pub fn serve(listener: &TcpListener, shared: &Arc<Shared>) {
    for connection in listener.incoming() {
        let Ok(connection) = connection else {
            std::thread::sleep(Duration::from_millis(100)); // кончились описатели - подождать
            continue;
        };
        let shared = Arc::clone(shared);
        std::thread::spawn(move || {
            let _ = handle(&connection, &shared); // оборванное соединение - дело того, кто звал
        });
    }
}

fn handle(connection: &TcpStream, shared: &Shared) -> std::io::Result<()> {
    connection.set_read_timeout(Some(TIMEOUT))?;
    connection.set_write_timeout(Some(TIMEOUT))?;
    let mut line = String::new();
    BufReader::new(connection.take(MAX_MESSAGE)).read_line(&mut line)?;
    let answer = match serde_json::from_str::<Value>(&line) {
        Ok(message) => answer(&message, shared),
        Err(_) => return Ok(()),
    };
    let answer = match answer {
        Ok(Value::Object(mut fields)) => {
            fields.insert("ok".into(), true.into());
            Value::Object(fields)
        }
        Ok(value) => json!({"ok": true, "value": value}),
        Err(error) => json!({"ok": false, "error": error}),
    };
    let mut connection = connection;
    connection.write_all(format!("{answer}\n").as_bytes())
}

/// Ответ на команду: объект - поля ответа, остальное - его value.
fn answer(message: &Value, shared: &Shared) -> Result<Value, String> {
    if message["key"].as_str() != Some(&shared.key) {
        return Err("wrong key".into());
    }
    let text = |name: &str| {
        let value = message[name].as_str();
        value.ok_or_else(|| format!("нет поля {name}"))
    };
    match message["cmd"].as_str() {
        Some("capture") => {
            let line = mics::words(&message["command"]);
            shared
                .captures
                .start(text("path")?, about(message), &line)?;
        }
        Some("release") => shared.captures.release(text("path")?),
        Some("captures") => return Ok(shared.captures.listing().into()),
        Some("muted") => {
            let line = Some(mics::words(&message["command"]));
            shared.mics.set(text("mic")?, line);
        }
        Some("leaving") => shared.leaving.store(true, SeqCst),
        Some("stop") => {
            shared.leaving.store(true, SeqCst);
            shared.halt.store(true, SeqCst); // снимает его цикл watch: здесь он мог ещё не запуститься
        }
        Some("ping") => {
            let restarts = shared.restarts.load(SeqCst);
            return Ok(json!({"pid": std::process::id(), "restarts": restarts}));
        }
        _ => return Err("unknown command".into()),
    }
    Ok(json!({}))
}

/// Источник из команды capture - таким его увидит новый рабочий процесс.
fn about(message: &Value) -> Map<String, Value> {
    let field = |name: &str| (name.to_owned(), message[name].clone());
    let mut about: Map<_, _> = ["kind", "spec", "host", "path"]
        .map(field)
        .into_iter()
        .collect();
    let flags = message["flags"].as_array().cloned().unwrap_or_default();
    about.insert("flags".into(), flags.into());
    about
}
