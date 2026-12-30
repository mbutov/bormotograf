//! Связь со сторожем (supervise): адрес - в BORMO_SUPERVISOR, команды - в supervise/control.rs.

use std::io::{BufRead, BufReader, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::time::Duration;

use serde_json::Value;

const ANSWER: Duration = Duration::from_secs(10);

#[derive(Clone)]
pub struct Supervisor {
    port: u16,
    key: String,
}

impl Supervisor {
    /// None - фоновый процесс запущен без сторожа.
    pub fn found() -> Option<Self> {
        let address = std::env::var("BORMO_SUPERVISOR").ok()?;
        let (port, key) = address.split_once(':')?;
        Some(Self {
            port: port.parse().ok()?,
            key: key.into(),
        })
    }

    /// Выполнить команду: её value.
    pub fn call(&self, mut message: Value) -> Result<Value, String> {
        message["key"] = self.key.as_str().into();
        let answer = request(self.port, &message).map_err(|e| format!("сторож: {e}"))?;
        match answer["ok"] == true {
            true => Ok(answer["value"].clone()),
            false => Err(answer["error"]
                .as_str()
                .unwrap_or("сторож не ответил")
                .into()),
        }
    }
}

/// Ответ процесса bormo, который слушает port этой машины.
pub fn request(port: u16, message: &Value) -> std::io::Result<Value> {
    let address = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let mut connection = TcpStream::connect_timeout(&address, ANSWER)?;
    connection.set_read_timeout(Some(ANSWER))?;
    connection.write_all(format!("{message}\n").as_bytes())?;
    let mut line = String::new();
    BufReader::new(connection).read_line(&mut line)?;
    Ok(serde_json::from_str(&line)?)
}
