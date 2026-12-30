//! Процесс разбора звука (`ear`): просьбы ему - в stdin, речь, фразы и перебивания - из stdout.
//! Формат - в ear/mod.rs и ear/requests.rs.

use std::io::{BufRead, BufReader, Read, Write};
use std::path::Path;
use std::process::{Child, ChildStdin, Stdio};
use std::sync::Mutex;
use std::sync::mpsc::{Receiver, channel};
use std::time::{Duration, Instant};

use serde::Deserialize;
use serde::de::IgnoredAny;
use serde_json::{Value, json};

use super::lock;
use crate::own;
use crate::process;
use crate::voice::exchange;

const CLOSE: Duration = Duration::from_secs(2);

/// Отрезанная фраза.
#[derive(Debug, Deserialize)]
pub struct Phrase {
    /// Её первый отсчёт журнала.
    pub first: i64,
    /// Начало по часам.
    pub started: f64,
    /// Только остаток вычтенного звука.
    pub echo: bool,
    /// Голос агента вычтен и проверен.
    pub subtracted: bool,
    /// Уровень речи, дБ; null - бесконечность.
    pub level: Option<f64>,
    pub peak: f64,
    count: usize,
    #[serde(skip)]
    pub sound: Vec<f32>,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Event {
    Speech(bool),
    Phrase(Phrase),
    /// Прочитано до отсчёта read; начав с safe, новый разбор ничего не потеряет.
    Position {
        safe: u64,
    },
    /// Пользователь перебил ответ агента в этот момент.
    Barge(f64),
    /// Микрофон с начала отдаёт ровные нули.
    Silent(IgnoredAny),
}

/// Что нужно от источника.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Wanted {
    /// Журнал выхода той же машины: его звук вычитать.
    pub out: Option<String>,
    /// Замечать, что пользователь перебил агента.
    pub interrupt: bool,
    /// Фразы не нужны: слушает только запись.
    pub idle: bool,
}

pub struct Settings<'a> {
    pub journal: &'a Path,
    pub position: u64,
    pub gain: bool,
    pub typing: bool,
    /// Сообщить, если источник с начала отдаёт столько секунд ровных нулей; 0 - не проверять.
    pub silent_s: f64,
}

pub struct Ear {
    child: Mutex<Child>,
    stdin: Mutex<Option<ChildStdin>>,
    /// Закроется, когда прочитаны все события.
    finished: Mutex<Receiver<()>>,
    pub started: Instant,
}

impl Ear {
    /// Запустить разбор; heard - события, из своего потока.
    pub fn start(
        settings: &Settings,
        mut heard: impl FnMut(Event) + Send + 'static,
    ) -> Result<Self, String> {
        let flag = |on| if on { "1" } else { "0" };
        let line = own::line(&[
            "ear",
            "--journal",
            &settings.journal.to_string_lossy(),
            "--position",
            &settings.position.to_string(),
            "--gain",
            flag(settings.gain),
            "--typing",
            flag(settings.typing),
            "--silent-s",
            &settings.silent_s.to_string(),
        ]);
        let mut child = process::command(&line)?
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .map_err(|e| format!("разбор звука не запустился: {e}"))?;
        let (done, finished) = channel();
        let stdin = Mutex::new(child.stdin.take());
        if let Some(stdout) = child.stdout.take() {
            std::thread::spawn(move || {
                let mut stdout = BufReader::new(stdout);
                while let Some(event) = read(&mut stdout) {
                    heard(event);
                }
                drop(done);
            });
        }
        Ok(Self {
            child: Mutex::new(child),
            stdin,
            finished: Mutex::new(finished),
            started: Instant::now(),
        })
    }

    pub fn want(&self, wanted: &Wanted) {
        let Wanted {
            out,
            interrupt,
            idle,
        } = wanted;
        let state = json!({"out": out, "interrupt": interrupt, "idle": idle});
        self.ask(&json!({"state": state}), &[]);
    }

    /// Агент начал играть sound (16 кГц) в момент start.
    pub fn said(&self, start: f64, sound: &[f32]) {
        let bytes: Vec<u8> = sound.iter().flat_map(|x| x.to_le_bytes()).collect();
        self.ask(
            &json!({"said": {"start": start, "count": sound.len()}}),
            &bytes,
        );
    }

    /// Ответ агента оборван в момент t.
    pub fn cut(&self, t: f64) {
        self.ask(&json!({"cut": {"t": t}}), &[]);
    }

    /// Всё, что нужно знать заранее, сказано: начать.
    pub fn listen(&self) {
        self.ask(&json!("listen"), &[]);
    }

    /// Захват закончен: дочитать журнал и отдать последние фразы.
    pub fn finish(&self) {
        self.ask(&json!("finish"), &[]);
        let _ = lock(&self.finished).recv_timeout(CLOSE);
    }

    /// Код выхода; None - работает.
    pub fn exit_code(&self) -> Option<i32> {
        let status = lock(&self.child).try_wait().ok()?;
        status.map(process::code)
    }

    /// Закончить сразу.
    pub fn close(&self) {
        lock(&self.stdin).take();
        let mut child = lock(&self.child);
        if !matches!(process::wait(&mut child, CLOSE), Ok(Some(_))) {
            process::kill_tree(&mut child);
            let _ = child.wait();
        }
    }

    /// Просьба - целиком: строка и звук за ней. Процесс вышел - заметит хозяин (exit_code).
    fn ask(&self, request: &Value, sound: &[u8]) {
        if let Some(stdin) = lock(&self.stdin).as_mut() {
            let bytes = [format!("{request}\n").as_bytes(), sound].concat();
            let _ = stdin.write_all(&bytes).and_then(|()| stdin.flush());
        }
    }
}

/// Следующее событие; None - процесс вышел.
fn read(output: &mut impl BufRead) -> Option<Event> {
    let mut line = String::new();
    output.read_line(&mut line).ok()?;
    let mut event = serde_json::from_str(&line).ok()?;
    if let Event::Phrase(phrase) = &mut event {
        let mut bytes = Vec::new();
        let size = phrase.count * size_of::<f32>();
        output.take(size as u64).read_to_end(&mut bytes).ok()?;
        phrase.sound = exchange::samples(&bytes);
        if phrase.sound.len() < phrase.count {
            return None; // упал посреди фразы
        }
    }
    Some(event)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn events_and_phrase_sound() {
        let mut output = concat!(
            r#"{"speech":true}"#,
            "\n",
            r#"{"phrase":{"first":-3,"started":1.5,"echo":false,"subtracted":true,"level":null,"#,
            r#""peak":0.5,"count":2}}"#,
            "\n"
        )
        .as_bytes()
        .to_vec();
        output.extend([0.5_f32, -1.0].iter().flat_map(|x| x.to_le_bytes()));
        output.extend(
            b"{\"position\":{\"read\":9,\"safe\":7}}\n{\"barge\":2.5}\n{\"silent\":true}\n",
        );
        output.extend(b"{\"phrase\":{\"first\":1,");
        let mut output = output.as_slice();
        assert!(matches!(read(&mut output), Some(Event::Speech(true))));
        let Some(Event::Phrase(phrase)) = read(&mut output) else {
            panic!("нет фразы");
        };
        assert_eq!((phrase.first, phrase.level), (-3, None));
        assert_eq!(phrase.sound, [0.5, -1.0]);
        assert!(matches!(
            read(&mut output),
            Some(Event::Position { safe: 7 })
        ));
        assert!(matches!(read(&mut output), Some(Event::Barge(t)) if t == 2.5));
        assert!(matches!(read(&mut output), Some(Event::Silent(_))));
        assert!(read(&mut output).is_none()); // строка оборвана
    }
}
