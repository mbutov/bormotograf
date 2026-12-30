//! Клиент, который ждёт ответа на запрос, и учёт работы: пока она есть, процесс не выходит.

use std::io::ErrorKind;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde_json::{Value, json};

use super::lock;
use crate::connection::Connection;

/// Сколько запросов в работе и сколько клиентов слушают.
pub struct Activity(Mutex<Counts>);

struct Counts {
    queued: usize,
    listening: usize,
    /// Когда начался или кончился последний запрос с работой; ping сторожа - не работа.
    last: Instant,
}

impl Activity {
    pub fn new() -> Arc<Self> {
        Arc::new(Self(Mutex::new(Counts {
            queued: 0,
            listening: 0,
            last: Instant::now(),
        })))
    }

    /// Запросов в работе и слушающих клиентов.
    pub fn counts(&self) -> (usize, usize) {
        let counts = lock(&self.0);
        (counts.queued, counts.listening)
    }

    /// Работы нет дольше limit.
    pub fn is_idle(&self, limit: Duration) -> bool {
        let counts = lock(&self.0);
        counts.queued + counts.listening == 0 && counts.last.elapsed() > limit
    }

    pub fn begin(self: &Arc<Self>, is_listening: bool) -> Work {
        let work = Work {
            activity: Arc::clone(self),
            is_listening,
        };
        work.count(|count| count + 1);
        work
    }
}

/// Работа, пока не уронят.
pub struct Work {
    activity: Arc<Activity>,
    is_listening: bool,
}

impl Work {
    fn count(&self, change: impl Fn(usize) -> usize) {
        let mut counts = lock(&self.activity.0);
        let count = match self.is_listening {
            true => &mut counts.listening,
            false => &mut counts.queued,
        };
        *count = change(*count);
        counts.last = Instant::now();
    }
}

impl Drop for Work {
    fn drop(&mut self) {
        self.count(|count| count - 1);
    }
}

pub struct Caller {
    /// None - ему уже ответили, осталась сама работа.
    connection: Option<Connection>,
    _work: Work,
}

impl Caller {
    pub fn new(connection: Option<Connection>, work: Work) -> Self {
        Self {
            connection,
            _work: work,
        }
    }

    /// Запрос выполнен: поля ответа.
    pub fn answer(self, mut answer: Value) {
        answer["ok"] = true.into();
        self.send(&answer);
    }

    pub fn fail(self, error: &str) {
        self.send(&json!({"ok": false, "error": error}));
    }

    /// Пусть клиент делает сам.
    pub fn refuse(self) {
        self.send(&json!({"ok": false, "local": true}));
    }

    fn send(self, answer: &Value) {
        if let Some(connection) = &self.connection {
            let _ = connection.tell(answer); // не дождался
        }
    }

    /// Клиент закрыл соединение: say прервали.
    pub fn is_gone(&self) -> bool {
        let Some(connection) = &self.connection else {
            return false;
        };
        if connection.set_nonblocking(true).is_err() {
            return true;
        }
        let seen = connection.peek(&mut [0]);
        let _ = connection.set_nonblocking(false);
        match seen {
            Ok(read) => read == 0,
            Err(e) => e.kind() != ErrorKind::WouldBlock,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::{TcpListener, TcpStream};

    #[test]
    fn work_counted_until_dropped() {
        let activity = Activity::new();
        let (listening, queued) = (activity.begin(true), activity.begin(false));
        assert_eq!(activity.counts(), (1, 1));
        assert!(!activity.is_idle(Duration::ZERO));
        drop(listening);
        assert_eq!(activity.counts(), (1, 0));
        drop(queued);
        std::thread::sleep(Duration::from_millis(5));
        assert!(activity.is_idle(Duration::from_millis(1)));
        assert!(!activity.is_idle(Duration::from_secs(60)));
    }

    #[test]
    fn gone_caller_noticed() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let connection = Connection::new(listener.accept().unwrap().0).unwrap();
        let caller = Caller::new(Some(connection), Activity::new().begin(false));
        assert!(!caller.is_gone());
        drop(client);
        std::thread::sleep(Duration::from_millis(50));
        assert!(caller.is_gone());
    }
}
