//! Распознавание для команд: фразы `chat` без подписки, короткие файлы `transcribe`. Очередь своя:
//! озвучку не задерживает.

use std::path::Path;
use std::sync::Arc;
use std::sync::mpsc::{Receiver, Sender, channel};
use std::thread::JoinHandle;

use base64::Engine as _;
use base64::prelude::BASE64_STANDARD;
use serde::Deserialize;
use serde_json::{Value, json};

use super::caller::Caller;
use super::engines::{Engines, Names};
use super::log;
use crate::own;
use crate::voice::exchange;

/// Файл длиннее, с, распознаёт сама команда: не занимать очередь надолго.
const MAX_FILE_S: f64 = 300.0;

#[derive(Deserialize)]
pub struct Phrase {
    /// Отсчёты float32 (little-endian, 16 кГц) в base64.
    pcm: String,
    asr: Option<String>,
}

#[derive(Deserialize)]
pub struct File {
    path: String,
    asr: Option<String>,
    me: Option<String>,
    them: Option<String>,
    /// Когда звучали подсказки агента, от начала записи.
    #[serde(default)]
    said: Value,
}

pub enum Request {
    Phrase(Phrase),
    File(File),
    /// Загрузить модель заранее.
    Warm(Option<String>),
}

pub struct Hearing {
    requests: Sender<(Caller, Request)>,
    thread: JoinHandle<()>,
}

impl Hearing {
    pub fn start(engines: Arc<Engines>) -> Self {
        let (requests, asked) = channel();
        let thread = std::thread::spawn(move || hear_all(&engines, &asked));
        Self { requests, thread }
    }

    pub fn ask(&self, caller: Caller, request: Request) {
        let _ = self.requests.send((caller, request));
    }

    /// Новых запросов не будет: поток, который распознает принятое.
    pub fn close(self) -> JoinHandle<()> {
        self.thread
    }
}

fn hear_all(engines: &Engines, requests: &Receiver<(Caller, Request)>) {
    for (caller, request) in requests {
        let is_warming = matches!(request, Request::Warm(_));
        match hear(engines, request) {
            Ok(Some(value)) => caller.answer(json!({"value": value})),
            Ok(None) => caller.refuse(),
            Err(e) => {
                if is_warming {
                    log(&format!("прогрев распознавания: {e}")); // загрузится по первому запросу
                }
                caller.fail(&e);
            }
        }
    }
}

/// Ответ на запрос; None - пусть клиент делает сам.
fn hear(engines: &Engines, request: Request) -> Result<Option<Value>, String> {
    match request {
        Request::Warm(asr) => engines
            .warm_recognizer(asr.as_deref())
            .map(|()| Some(Value::Null)),
        Request::Phrase(phrase) => {
            let bytes = BASE64_STANDARD.decode(phrase.pcm);
            let sound = exchange::samples(&bytes.map_err(|e| format!("pcm: {e}"))?);
            let text = engines.recognize(&sound, phrase.asr.as_deref())?;
            Ok(Some(text.into()))
        }
        Request::File(file) => {
            // не звук - ошибку с именем файла скажет клиент, прочитав его сам; нет длительности в
            // заголовке (webm, незакрытый mkv) - как длинный
            let about = own::ask(&["probe", &file.path]).unwrap_or_default();
            let seconds = about["duration"].as_f64().filter(|seconds| *seconds > 0.0);
            if seconds.is_none_or(|seconds| seconds > MAX_FILE_S) {
                return Ok(None);
            }
            let names = Names {
                me: file.me.unwrap_or("я".into()),
                them: file.them.unwrap_or("собеседник".into()),
            };
            let said = if file.said.is_array() {
                file.said
            } else {
                json!([])
            };
            engines.transcribe(Path::new(&file.path), file.asr.as_deref(), &said, &names)
        }
    }
}
