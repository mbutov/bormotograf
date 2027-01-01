//! Запросы команд bormo: локальный сокет, на соединение - строка JSON с ключом и строка ответа.
//!
//! `ping`, `stop`, `say` (speaking.rs), `recognize`, `transcribe`, `warm` (hearing.rs) и `listen`:
//! после ответа на подписку соединение остаётся, по нему идут фразы - `{"t": начало, "who":
//! "mic"|"out", "text": ...}`, предупреждения `{"note": ...}`, ошибка источника `{"error": ...}` и,
//! если просили, `{"speech": true|false}`.

use std::io::Read;
use std::net::{Ipv4Addr, TcpListener, TcpStream};
use std::sync::Arc;
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use serde::Deserialize;
use serde::de::DeserializeOwned;
use serde_json::{Value, json};

use super::caller::{Activity, Caller};
use super::engines::{DEFAULT_ASR, Engines};
use super::hearing::{Hearing, Request};
use super::hub::{Hub, Wish};
use super::playing::Playing;
use super::source::{Key, Kind};
use super::speaking::Speaking;
use super::subscriber::Subscriber;
use super::talk::Line;
use super::{log, wait_until};
use crate::connection::Connection;
use crate::models;

/// Столько даётся клиенту на отправку запроса: молчащее соединение не держит остальные и ping
/// сторожа.
const REQUEST: Duration = Duration::from_secs(2);
/// Запрос длиннее не читается: самый большой - фраза на распознавание, меньше 1 МБ.
const MAX_REQUEST: usize = 64 << 20;
/// Проверять простой.
const IDLE_STEP: Duration = Duration::from_secs(1);
/// Столько доигрывать и дораспознавать принятое.
const FINISH: Duration = Duration::from_secs(600);

/// `bormo chat` напечатал строку; ssh - машина, которую он слушает.
#[derive(Deserialize)]
struct Printed {
    ssh: Option<String>,
    line: Line,
}

#[derive(Deserialize)]
struct Listen {
    sources: Option<Vec<String>>,
    mic: Option<String>,
    speaker: Option<String>,
    ssh: Option<String>,
    asr: Option<String>,
    since: Option<f64>,
    raw: Option<bool>,
    speech: Option<bool>,
    interrupt: Option<bool>,
    voice: Option<String>,
    mic_flags: Option<Vec<String>>,
}

pub struct Server {
    key: String,
    idle: Duration,
    listener: TcpListener,
    activity: Arc<Activity>,
    hub: Arc<Hub>,
    speaking: Speaking,
    hearing: Hearing,
}

impl Server {
    pub fn new(
        key: String,
        idle: Duration,
        engines: &Arc<Engines>,
        hub: Arc<Hub>,
        playing: Arc<Playing>,
    ) -> Result<Self, String> {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0));
        let speaking = Speaking::start(Arc::clone(engines), Arc::clone(&hub), playing);
        Ok(Self {
            key,
            idle,
            listener: listener.map_err(|e| format!("порт фонового процесса: {e}"))?,
            activity: Activity::new(),
            hub,
            speaking,
            hearing: Hearing::start(Arc::clone(engines)),
        })
    }

    pub fn port(&self) -> Result<u16, String> {
        let address = self.listener.local_addr();
        address
            .map(|address| address.port())
            .map_err(|e| e.to_string())
    }

    /// Выполнять запросы до простоя или команды stop. leaving - новых больше не принимаем.
    pub fn run(self, leaving: impl FnOnce()) -> Result<(), String> {
        self.wake_when_idle(self.port()?);
        let mut is_stopped = false;
        for connection in self.listener.incoming() {
            match connection.and_then(Connection::new) {
                Ok(connection) => is_stopped = self.handle(connection),
                Err(_) => std::thread::sleep(Duration::from_millis(100)), // кончились описатели
            }
            if is_stopped || self.activity.is_idle(self.idle) {
                break;
            }
        }
        let Self {
            listener,
            hub,
            speaking,
            hearing,
            ..
        } = self;
        drop(listener);
        leaving();
        // chat и live должны выйти, а не поднимать процесс заново
        hub.close(match is_stopped {
            true => "фоновый процесс остановлен (bormo serve --stop)",
            false => "фоновый процесс вышел",
        });
        finish(speaking, hearing);
        Ok(())
    }

    /// Простой замечает цикл приёма, а будит его соединение отсюда.
    fn wake_when_idle(&self, port: u16) {
        let (activity, idle) = (Arc::clone(&self.activity), self.idle);
        std::thread::spawn(move || {
            loop {
                std::thread::sleep(IDLE_STEP);
                if activity.is_idle(idle)
                    && TcpStream::connect((Ipv4Addr::LOCALHOST, port)).is_err()
                {
                    return;
                }
            }
        });
    }

    /// Выполнить один запрос; true - это команда остановиться.
    fn handle(&self, connection: Connection) -> bool {
        let Some(message) = read(&connection) else {
            return false;
        };
        let tell = |answer: Value| {
            let _ = connection.tell(&answer); // не дождался
        };
        if message["key"].as_str() != Some(&self.key) {
            tell(json!({"ok": false, "error": "wrong key"}));
            return false;
        }
        let command = message["cmd"].as_str().unwrap_or_default().to_owned();
        match command.as_str() {
            "ping" => {
                let (queued, listening) = self.activity.counts();
                let idle_min = self.idle.as_secs() / 60;
                tell(json!({"ok": true, "queued": queued, "listening": listening,
                    "idle_min": idle_min}));
            }
            "stop" => {
                tell(json!({"ok": true}));
                return true;
            }
            "warm" => {
                tell(json!({"ok": true})); // модель загрузится без него
                let caller = Caller::new(None, self.activity.begin(false));
                let asr = message["asr"].as_str().map(str::to_owned);
                self.hearing.ask(caller, Request::Warm(asr));
            }
            "listen" => self.listen(connection, message),
            "printed" => tell(match parsed::<Printed>(message) {
                Ok(Printed { ssh, line }) => {
                    self.hub.talk.printed(ssh.as_deref(), line);
                    json!({"ok": true})
                }
                Err(e) => json!({"ok": false, "error": e}),
            }),
            "say" | "recognize" | "transcribe" => {
                let caller = Caller::new(Some(connection), self.activity.begin(false));
                self.work(&command, caller, message);
            }
            _ => tell(json!({"ok": false, "error": "unknown command"})),
        }
        false
    }

    fn work(&self, command: &str, caller: Caller, message: Value) {
        let request = match command {
            "say" => match parsed(message) {
                Ok(say) => return self.speaking.say(caller, say),
                Err(e) => Err(e),
            },
            "recognize" => parsed(message).map(Request::Phrase),
            _ => parsed(message).map(Request::File),
        };
        match request {
            Ok(request) => self.hearing.ask(caller, request),
            Err(e) => caller.fail(&format!("{command}: {e}")),
        }
    }

    /// Подписка: пока клиент слушает, процесс не выходит по простою.
    fn listen(&self, connection: Connection, message: Value) {
        let (hub, work) = (Arc::clone(&self.hub), self.activity.begin(true));
        std::thread::spawn(move || {
            let client = Arc::new(Subscriber::new(connection));
            let subscribed = parsed(message)
                .and_then(wish)
                .and_then(|wish| hub.subscribe(wish, &client));
            match subscribed {
                Ok((id, answer)) => {
                    client.answer(&answer);
                    client.wait();
                    hub.unsubscribe(id);
                }
                Err(e) => client.refuse(&json!({"ok": false, "error": e})),
            }
            drop(work);
        });
    }
}

/// Доиграть и дораспознать принятое.
fn finish(speaking: Speaking, hearing: Hearing) {
    let mut threads = speaking.close();
    threads.push(hearing.close());
    let is_finished = || threads.iter().all(JoinHandle::is_finished);
    if !wait_until(FINISH, is_finished) {
        log("принятые запросы не закончены, выхожу");
    }
}

fn parsed<T: DeserializeOwned>(message: Value) -> Result<T, String> {
    serde_json::from_value(message).map_err(|e| e.to_string())
}

fn wish(listen: Listen) -> Result<Wish, String> {
    let given = |text: Option<String>| text.filter(|text| !text.is_empty());
    let (mic, speaker, host) = (given(listen.mic), given(listen.speaker), given(listen.ssh));
    let flags = listen.mic_flags.unwrap_or_default();
    let names = listen.sources.filter(|names| !names.is_empty());
    let names = names.unwrap_or(vec!["mic".into()]);
    let sources = names.iter().map(|name| {
        let kind = Kind::named(name).ok_or_else(|| format!("нет источника {name}"))?;
        let device = if kind == Kind::Mic { &mic } else { &speaker };
        Ok(Key::new(kind, device.clone(), host.clone(), flags.clone()))
    });
    Ok(Wish {
        sources: sources.collect::<Result<_, String>>()?,
        asr: asr(given(listen.asr))?,
        since: listen.since,
        raw: listen.raw.unwrap_or_default(),
        speech: listen.speech.unwrap_or_default(),
        interrupt: listen.interrupt.unwrap_or_default(),
        voice: given(listen.voice),
    })
}

/// Модель подписки; None - по умолчанию, в том числе названная явно (`--asr ru-en`): иначе фраза
/// распознавалась бы дважды. Неизвестная - ошибка сразу, а не на каждой фразе.
fn asr(name: Option<String>) -> Result<Option<String>, String> {
    let Some(name) = name.filter(|name| name != DEFAULT_ASR) else {
        return Ok(None);
    };
    let known = models::recognizers()?;
    match known.contains(&name) {
        true => Ok(Some(name)),
        false => Err(format!(
            "нет модели распознавания {name}, есть: {}",
            known.join(", ")
        )),
    }
}

/// Запрос - объект JSON одной строкой; None - не пришёл в срок или не по форме.
fn read(mut connection: &TcpStream) -> Option<Value> {
    let deadline = Instant::now() + REQUEST; // на весь запрос, а не на каждый кусок
    let mut data = Vec::new();
    let mut chunk = vec![0; 1 << 16];
    while data.last() != Some(&b'\n') {
        let left = deadline.saturating_duration_since(Instant::now());
        connection
            .set_read_timeout(Some(Some(left).filter(|left| !left.is_zero())?))
            .ok()?;
        match connection.read(&mut chunk) {
            Ok(1..) if data.len() > MAX_REQUEST => return None,
            Ok(count @ 1..) => data.extend_from_slice(&chunk[..count]),
            _ => return None,
        }
    }
    connection.set_read_timeout(None).ok()?;
    let message: Value = serde_json::from_slice(&data).ok()?;
    message.is_object().then_some(message)
}
