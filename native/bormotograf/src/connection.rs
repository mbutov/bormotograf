//! Принятое соединение: клиент узнаёт о его конце сразу.
//!
//! В Windows дочерние процессы наследуют принятый сокет: модель, запущенная при подписке, держала
//! бы её открытой и после того, как подписка кончилась. Копия сокета не наследуется, а конец
//! соединения объявляется явно: процесс мог запуститься и между приёмом и копией.

use std::io::Write;
use std::net::{Shutdown, TcpStream};
use std::ops::Deref;

use serde_json::Value;

pub struct Connection(TcpStream);

impl Connection {
    pub fn new(accepted: TcpStream) -> std::io::Result<Self> {
        Ok(Self(match cfg!(windows) {
            true => accepted.try_clone()?,
            false => accepted,
        }))
    }

    /// Послать value строкой.
    pub fn tell(&self, value: &Value) -> std::io::Result<()> {
        (&self.0).write_all(format!("{value}\n").as_bytes())
    }
}

impl Deref for Connection {
    type Target = TcpStream;

    fn deref(&self) -> &TcpStream {
        &self.0
    }
}

impl Drop for Connection {
    fn drop(&mut self) {
        let _ = self.0.shutdown(Shutdown::Write); // записанное дойдёт, за ним - конец
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::process;
    use serde_json::json;
    use std::io::Read;
    use std::net::TcpListener;
    use std::process::Stdio;
    use std::time::Duration;

    #[test]
    fn child_does_not_hold_it() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let accepted = listener.accept().unwrap().0;
        let line = if cfg!(windows) { "findstr x" } else { "cat" };
        let line: Vec<String> = line.split(' ').map(str::to_owned).collect();
        let mut child = process::command(&line).unwrap();
        let mut child = child.stdin(Stdio::piped()).spawn().unwrap();
        let connection = Connection::new(accepted).unwrap();
        connection.tell(&json!("да")).unwrap();
        drop(connection);
        let wait = Some(Duration::from_secs(5));
        client.set_read_timeout(wait).unwrap();
        let mut said = String::new();
        client.read_to_string(&mut said).unwrap();
        assert_eq!(said, "\"да\"\n");
        drop(child.stdin.take());
        child.wait().unwrap();
    }
}
