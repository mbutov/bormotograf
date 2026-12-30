//! Соединение клиента, который слушает фразы (`chat`, `live`, запись звонка).
//!
//! Первой строкой клиент ждёт ответ на подписку, а предупреждение об источнике и пропущенные фразы
//! появляются раньше: до ответа события копятся. Дальше они идут через очередь и свой поток
//! записи: клиент, который не читает (Ctrl+Z), не держит фразы остальным (#79).

use std::io::{ErrorKind, Read, Write};
use std::net::{Shutdown, TcpStream};
use std::sync::Mutex;
use std::sync::atomic::{AtomicBool, Ordering::SeqCst};
use std::sync::mpsc::{Receiver, SyncSender, sync_channel};
use std::time::Duration;

use serde_json::Value;

use super::lock;
use crate::connection::Connection;

/// Событий в очереди; больше - клиент давно не читает.
const CAPACITY: usize = 1000;
/// Как часто смотреть, не пора ли бросить клиента.
const STEP: Duration = Duration::from_secs(1);

pub struct Subscriber {
    connection: Connection,
    state: Mutex<State>,
    dropped: AtomicBool,
}

enum State {
    /// Ответа на подписку ещё не было.
    Held(Vec<Value>),
    Told(SyncSender<Value>),
    Closed,
}

impl Subscriber {
    pub fn new(connection: Connection) -> Self {
        Self {
            connection,
            state: Mutex::new(State::Held(Vec::new())),
            dropped: AtomicBool::new(false),
        }
    }

    pub fn send(&self, event: Value) {
        let mut state = lock(&self.state);
        let sent = match &mut *state {
            State::Held(events) => {
                events.push(event);
                return;
            }
            State::Told(queue) => queue.try_send(event),
            State::Closed => return,
        };
        if sent.is_err() {
            // очнувшись, клиент переподключится и получит пропущенное
            *state = State::Closed;
            self.drop_client();
        }
    }

    /// Ответ на подписку, за ним - накопленное: предупреждения, потом фразы по времени.
    pub fn answer(&self, answer: &Value) {
        self.answer_with(answer, CAPACITY);
    }

    fn answer_with(&self, answer: &Value, capacity: usize) {
        let (queue, events) = sync_channel(capacity);
        let mut state = lock(&self.state);
        let State::Held(mut held) = std::mem::replace(&mut *state, State::Told(queue)) else {
            return;
        };
        drop(state);
        held.sort_by(|a, b| time_of(a).total_cmp(&time_of(b)));
        held.insert(0, answer.clone());
        if let Ok(connection) = self.connection.try_clone() {
            std::thread::spawn(move || write(connection, held, &events));
        }
    }

    /// Отказать в подписке.
    pub fn refuse(&self, answer: &Value) {
        let _ = self.connection.tell(answer);
    }

    /// Ждать, пока клиент не закроет соединение или не перестанет читать.
    pub fn wait(&self) {
        let mut connection: &TcpStream = &self.connection;
        let _ = connection.set_read_timeout(Some(STEP));
        while !self.dropped.load(SeqCst) {
            match connection.read(&mut [0; 256]) {
                Ok(0) => break,
                Err(e) if !matches!(e.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) => break,
                _ => {} // клиент ничего не шлёт
            }
        }
        *lock(&self.state) = State::Closed;
    }

    fn drop_client(&self) {
        self.dropped.store(true, SeqCst);
        let _ = self.connection.shutdown(Shutdown::Both);
    }
}

/// Время фразы; у остальных событий его нет, они - первыми.
fn time_of(event: &Value) -> f64 {
    event["t"].as_f64().unwrap_or(f64::NEG_INFINITY)
}

/// Писать, пока есть кому: очередь закрывает конец подписки.
fn write(mut connection: TcpStream, held: Vec<Value>, events: &Receiver<Value>) {
    for event in held.into_iter().chain(events) {
        if connection
            .write_all(format!("{event}\n").as_bytes())
            .is_err()
        {
            let _ = connection.shutdown(Shutdown::Both); // клиент ушёл - подписку снимет wait
            return;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::io::{BufRead, BufReader};
    use std::net::TcpListener;
    use std::time::Instant;

    fn connected() -> (Subscriber, TcpStream) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let accepted = Connection::new(listener.accept().unwrap().0).unwrap();
        (Subscriber::new(accepted), client)
    }

    fn phrase(t: f64, size: usize) -> Value {
        json!({"t": t, "who": "mic", "text": "ф".repeat(size)})
    }

    #[test]
    fn answer_then_backlog_then_new() {
        let (subscriber, client) = connected();
        // не помещается в буферы сокетов: пока клиент не читает, запись стоит
        for t in (0..200).rev() {
            subscriber.send(phrase(f64::from(t), 32768));
        }
        subscriber.send(json!({"note": "источник переподключён"}));
        let started = Instant::now();
        subscriber.answer(&json!({"ok": true}));
        subscriber.send(phrase(1000.0, 1));
        assert!(started.elapsed() < Duration::from_secs(5)); // рассылка клиента не ждала
        let lines = BufReader::new(client).lines().take(203);
        let got: Vec<Value> = lines
            .map(|line| serde_json::from_str(&line.unwrap()).unwrap())
            .collect();
        assert_eq!(got[0], json!({"ok": true}));
        assert_eq!(got[1]["note"], "источник переподключён");
        let times: Vec<f64> = got[2..].iter().map(time_of).collect();
        let expected: Vec<f64> = (0..200).chain([1000]).map(f64::from).collect();
        assert_eq!(times, expected);
    }

    #[test]
    fn stuck_client_dropped() {
        let (subscriber, client) = connected();
        subscriber.answer_with(&json!({"ok": true}), 10);
        let sent = (0..10_000).find(|_| {
            subscriber.send(phrase(0.0, 32768));
            subscriber.dropped.load(SeqCst)
        });
        assert!(sent.is_some());
        subscriber.wait(); // возвращается сразу
        subscriber.send(phrase(0.0, 1)); // и больше ничего не копит
        drop(client);
    }

    #[test]
    fn gone_client_noticed() {
        let (subscriber, client) = connected();
        subscriber.answer(&json!({"ok": true}));
        drop(client);
        subscriber.wait();
        assert!(matches!(*lock(&subscriber.state), State::Closed));
    }
}
