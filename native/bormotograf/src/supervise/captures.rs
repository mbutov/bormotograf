//! Процессы захвата звука (`capture`): сторож держит их, пока их не отпустят.
//!
//! Они переживают падение рабочего процесса: журнал пишется дальше, и новый
//! рабочий дочитывает его. Закрыт stdin захвата - захват выходит: без хозяина
//! микрофон не остаётся открытым.

use std::path::Path;
use std::process::{Child, Stdio};
use std::sync::Mutex;
use std::time::Duration;

use serde_json::{Map, Value};

use crate::disk;
use crate::process;

const CLOSE: Duration = Duration::from_secs(5);

struct Capture {
    /// Каталог журнала, он же - имя захвата.
    path: String,
    /// Источник, каким его подхватит новый рабочий: kind, spec, host, path, flags.
    about: Map<String, Value>,
    child: Child,
}

#[derive(Default)]
pub struct Captures {
    state: Mutex<State>,
}

#[derive(Default)]
struct State {
    running: Vec<Capture>,
    /// Сторож выходит: новых захватов не начинать.
    closed: bool,
}

impl Captures {
    /// Запустить захват командой line; такой уже идёт - ничего не делать.
    pub fn start(
        &self,
        path: &str,
        about: Map<String, Value>,
        line: &[String],
    ) -> Result<(), String> {
        let mut state = super::lock(&self.state);
        if state.closed {
            return Err("фоновый процесс выходит".into());
        }
        if state.running.iter().any(|c| c.path == path) {
            return Ok(());
        }
        let child = process::command(line)?
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .spawn()
            .map_err(|e| format!("захват звука не запустился: {e}"))?;
        state.running.push(Capture {
            path: path.to_owned(),
            about,
            child,
        });
        Ok(())
    }

    /// Закончить захват и удалить его журнал: звук разговора не храним.
    pub fn release(&self, path: &str) {
        let found = {
            let mut state = super::lock(&self.state);
            let at = state.running.iter().position(|c| c.path == path);
            at.map(|at| state.running.remove(at))
        };
        if let Some(capture) = found {
            close(capture.child);
        }
        disk::remove_tree(Path::new(path), CLOSE);
    }

    /// Все захваты и живы ли их процессы.
    pub fn listing(&self) -> Vec<Value> {
        let mut state = super::lock(&self.state);
        let about = state.running.iter_mut().map(|capture| {
            let mut about = capture.about.clone();
            let alive = matches!(capture.child.try_wait(), Ok(None));
            about.insert("alive".into(), alive.into());
            Value::Object(about)
        });
        about.collect()
    }

    /// Закончить все захваты, новых больше не будет.
    pub fn close(&self) {
        let paths: Vec<String> = {
            let mut state = super::lock(&self.state);
            state.closed = true;
            state.running.iter().map(|c| c.path.clone()).collect()
        };
        for path in paths {
            self.release(&path);
        }
    }
}

fn close(mut child: Child) {
    drop(child.stdin.take());
    if !matches!(process::wait(&mut child, CLOSE), Ok(Some(_))) {
        process::kill_tree(&mut child);
        let _ = child.wait();
    }
}
