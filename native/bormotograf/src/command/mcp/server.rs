//! Состояние MCP-сервера: открытый микрофон и идущая расшифровка звонка.

use std::path::PathBuf;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use super::call::{Bormo, Call, Refusal};
use super::calls::Calls;
use super::stream::Stream;
use crate::entry::Entry;

/// Столько без вызовов listen микрофон остаётся открытым.
const LISTEN_IDLE: Duration = Duration::from_secs(300);
const IDLE_CHECK: Duration = Duration::from_secs(10);
/// При выходе столько ждать вызовы: они снимают свои процессы.
const CLOSE: Duration = Duration::from_secs(5);
const STEP: Duration = Duration::from_millis(20);

pub struct Server {
    pub entry: &'static Entry,
    pub calls: Arc<Calls>,
    /// Вызовы идут каждый в своём потоке: проверка и запуск chat или live - под этим замком, иначе
    /// два вызова запустят два процесса. Долгие ожидания - без него, по своей ссылке на Stream.
    state: Mutex<State>,
}

#[derive(Default)]
pub struct State {
    pub listener: Option<Listener>,
    pub live: Option<Live>,
    is_closed: bool,
}

/// `bormo chat`: слушает и между вызовами listen, сказанное в это время не теряется.
pub struct Listener {
    pub stream: Arc<Stream>,
    pub mic: Option<String>,
    /// Ключи chat, кроме микрофона.
    pub options: Vec<String>,
    pub used: Instant,
}

/// `bormo live`.
#[derive(Clone)]
pub struct Live {
    pub stream: Arc<Stream>,
    pub target: PathBuf,
}

impl State {
    /// Закрыть микрофон; true - было что закрывать.
    pub fn stop_listener(&mut self) -> bool {
        let stream = self.listener.take().map(|listener| listener.stream);
        let alive = stream.filter(|stream| stream.is_alive());
        alive.inspect(|stream| stream.stop()).is_some()
    }

    pub fn has_live(&self) -> bool {
        self.live
            .as_ref()
            .is_some_and(|live| live.stream.is_alive())
    }
}

impl Server {
    pub fn new(entry: &'static Entry) -> Self {
        Self {
            entry,
            calls: Arc::default(),
            state: Mutex::default(),
        }
    }

    pub fn state(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Состояние, чтобы запустить chat или live; сервер уже закрывается - отказ.
    pub fn open_state(&self) -> Result<MutexGuard<'_, State>, Refusal> {
        let state = self.state();
        match state.is_closed {
            true => Err(Refusal::Cancelled),
            false => Ok(state),
        }
    }

    /// Выполнить `bormo ...` до конца.
    pub fn bormo(
        &self,
        call: &Call,
        command: &'static str,
        options: &[String],
        limit: Option<Duration>,
    ) -> Result<String, Refusal> {
        let child = Bormo::start(self.entry, command, options, std::process::Stdio::null())?;
        Ok(call.run(child, None, limit)?.trim().to_owned())
    }

    /// Закрывать микрофон, который давно не слушают; пока идёт любой вызов - не закрывать.
    pub fn close_idle_microphone(&self) {
        loop {
            std::thread::sleep(IDLE_CHECK);
            let mut state = self.state();
            let used = state.listener.as_ref().map(|listener| listener.used);
            if self.calls.is_empty() && used.is_some_and(|used| used.elapsed() > LISTEN_IDLE) {
                state.stop_listener();
            }
        }
    }

    /// Остановить всё, что запущено отсюда: микрофон не остаётся открытым.
    pub fn close(&self) {
        self.calls.abort(None);
        let mut state = self.state();
        state.is_closed = true;
        state.stop_listener();
        if let Some(live) = state.live.take() {
            live.stream.stop();
        }
        drop(state);
        let started = Instant::now();
        while !self.calls.is_empty() && started.elapsed() < CLOSE {
            std::thread::sleep(STEP);
        }
    }
}
