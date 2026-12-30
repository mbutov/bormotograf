//! Один запрос фоновому процессу: строка JSON с ключом и строка ответа (serve/server.rs).

use std::io::Write;
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::path::Path;
use std::time::Duration;

use serde::Deserialize;
use serde_json::{Value, json};

use super::lines::Lines;

const CONNECT: Duration = Duration::from_secs(5);

/// Адрес и ключ процесса: server.json, supervisor.json.
#[derive(Clone, Debug, Deserialize)]
pub struct Info {
    pub pid: u32,
    pub port: u16,
    pub key: String,
    #[serde(default)]
    pub version: String,
}

/// Почему ответа нет.
#[derive(Debug, PartialEq)]
pub enum Trouble {
    /// Процесса нет или он не отвечает: запрос не выполнялся.
    Unreachable,
    /// Соединение оборвалось: процесс мог успеть начать.
    Lost,
    /// Процесс за это не берётся: пусть делает сама команда.
    Declined,
    /// Процесс отказал, с причиной.
    Refused(String),
}

impl Info {
    /// Из файла; None - процесс не запускался или файл испорчен.
    pub fn read(path: &Path) -> Option<Self> {
        serde_json::from_str(&std::fs::read_to_string(path).ok()?).ok()
    }

    /// Соединение, в которое послан запрос.
    pub fn send(&self, message: &Value) -> Result<TcpStream, Trouble> {
        let address = SocketAddr::from((Ipv4Addr::LOCALHOST, self.port));
        let connection = TcpStream::connect_timeout(&address, CONNECT);
        let mut connection = connection.map_err(|_| Trouble::Unreachable)?;
        let mut message = message.clone();
        message["key"] = json!(self.key);
        connection
            .write_all(format!("{message}\n").as_bytes())
            .map_err(|_| Trouble::Lost)?;
        Ok(connection)
    }

    /// Ответ на запрос не позже limit; waiting - что делать, пока его нет.
    pub fn ask(
        &self,
        message: &Value,
        limit: Option<Duration>,
        waiting: impl FnMut(),
    ) -> Result<Value, Trouble> {
        let answer = Lines::new(self.send(message)?).next(limit, waiting)?;
        checked(serde_json::from_slice(&answer).map_err(|_| Trouble::Lost)?)
    }

    /// Команда без данных; None - процесс не ответил или отказал.
    pub fn tell(&self, command: &str, limit: Duration) -> Option<Value> {
        self.ask(&json!({"cmd": command}), Some(limit), || ()).ok()
    }

    pub fn is_alive(&self) -> bool {
        self.tell("ping", CONNECT).is_some()
    }
}

/// Ответ процесса или причина отказа из него.
pub fn checked(answer: Value) -> Result<Value, Trouble> {
    if answer["ok"] == true {
        return Ok(answer);
    }
    if answer["local"] == true {
        return Err(Trouble::Declined);
    }
    let reason = answer["error"].as_str().unwrap_or_default();
    Err(Trouble::Refused(match reason {
        "" => "ошибка фонового процесса".into(),
        reason => reason.into(),
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{BufRead, BufReader};
    use std::net::TcpListener;

    /// Процесс, который на один запрос отвечает кусками answer с паузой перед каждым.
    fn process(answer: &'static [&'static str]) -> Info {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        std::thread::spawn(move || {
            let (mut connection, _) = listener.accept().unwrap();
            let mut line = String::new();
            let copy = connection.try_clone().unwrap();
            BufReader::new(copy).read_line(&mut line).unwrap();
            let request: Value = serde_json::from_str(&line).unwrap();
            assert_eq!(request["key"], "k");
            for part in answer {
                std::thread::sleep(Duration::from_millis(120));
                connection.write_all(part.as_bytes()).unwrap();
            }
        });
        let key = "k".into();
        Info {
            pid: 1,
            port,
            key,
            version: String::new(),
        }
    }

    #[test]
    fn answers() {
        let ask = |answer| process(answer).ask(&json!({"cmd": "x"}), None, || ());
        assert_eq!(
            ask(&["{\"ok\": true, ", "\"value\": 5}\n"]).unwrap()["value"],
            5
        );
        let refused = ask(&["{\"ok\": false, \"error\": \"нет\"}\n"]);
        assert_eq!(refused, Err(Trouble::Refused("нет".into())));
        let declined = ask(&["{\"ok\": false, \"local\": true}\n"]);
        assert_eq!(declined, Err(Trouble::Declined));
        assert_eq!(ask(&["{\"ok\": tr"]), Err(Trouble::Lost));
        assert_eq!(ask(&[]), Err(Trouble::Lost));
    }

    #[test]
    fn silent_and_missing() {
        let silent = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = silent.local_addr().unwrap().port();
        let info = Info {
            pid: 1,
            port,
            key: "k".into(),
            version: String::new(),
        };
        let limit = Some(Duration::from_millis(50));
        assert_eq!(
            info.ask(&json!({}), limit, || ()),
            Err(Trouble::Unreachable)
        );
        drop(silent);
        assert!(!info.is_alive());
    }
}
