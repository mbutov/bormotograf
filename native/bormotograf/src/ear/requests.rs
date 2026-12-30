//! Просьбы bormo разбору звука: строка JSON в stdin, за `said` - ещё и отсчёты.

use std::io::BufRead;
use std::path::PathBuf;
use std::sync::mpsc::{Receiver, channel};

use serde::Deserialize;

use crate::voice::exchange;

/// Что сейчас нужно от источника.
#[derive(Debug, Default, Deserialize, PartialEq)]
pub struct State {
    /// Журнал выхода той же машины: его звук вычитать.
    pub out: Option<PathBuf>,
    /// Сообщать, что пользователь перебил ответ агента.
    pub interrupt: bool,
    /// Фразы никому не нужны: слушает только запись звонка.
    pub idle: bool,
}

#[derive(Debug, PartialEq)]
pub enum Request {
    State(State),
    /// Агент начал играть звук в момент start.
    Said {
        start: f64,
        sound: Vec<f32>,
    },
    /// Ответ агента оборван в момент t.
    Cut {
        t: f64,
    },
    /// Всё, что нужно знать заранее, сказано: слушать.
    Listen,
    /// Захват закончен: дочитать журнал и выйти.
    Finish,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
enum Line {
    State(State),
    Said { start: f64, count: usize },
    Cut { t: f64 },
    Listen,
    Finish,
}

/// Следующая просьба; None - stdin закрыт.
fn read(input: &mut impl BufRead) -> Result<Option<Request>, String> {
    let Some(line) = exchange::read_line(input)? else {
        return Ok(None);
    };
    let request = match serde_json::from_str(&line).map_err(|_| exchange::wrong(&line))? {
        Line::State(state) => Request::State(state),
        Line::Said { start, count } => Request::Said {
            start,
            sound: exchange::read_samples(input, count)?,
        },
        Line::Cut { t } => Request::Cut { t },
        Line::Listen => Request::Listen,
        Line::Finish => Request::Finish,
    };
    Ok(Some(request))
}

/// Просьбы из stdin по мере поступления; закрыт stdin - закрыт и канал.
pub fn receive() -> Receiver<Result<Request, String>> {
    let (sender, receiver) = channel();
    std::thread::spawn(move || {
        let mut input = std::io::stdin().lock();
        while let Some(request) = read(&mut input).transpose() {
            let is_broken = request.is_err();
            if sender.send(request).is_err() || is_broken {
                return;
            }
        }
    });
    receiver
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requests_in_order() {
        let mut input = concat!(
            r#"{"state":{"out":"/tmp/out","interrupt":true,"idle":false}}"#,
            "\n",
            r#"{"said":{"start":1.5,"count":2}}"#,
            "\n"
        )
        .as_bytes()
        .to_vec();
        input.extend([0.5_f32, -1.0].iter().flat_map(|x| x.to_le_bytes()));
        input.extend(b"{\"cut\":{\"t\":2.5}}\n\"listen\"\n\"finish\"\n");
        let mut input = input.as_slice();
        let state = State {
            out: Some("/tmp/out".into()),
            interrupt: true,
            idle: false,
        };
        let sound = vec![0.5, -1.0];
        for expected in [
            Request::State(state),
            Request::Said { start: 1.5, sound },
            Request::Cut { t: 2.5 },
            Request::Listen,
            Request::Finish,
        ] {
            assert_eq!(read(&mut input), Ok(Some(expected)));
        }
        assert_eq!(read(&mut input), Ok(None));
    }

    #[test]
    fn broken_requests() {
        for input in [
            "listen\n",
            "{\"said\":{\"start\":1,\"count\":2}}\nabcd",
            "{\"mute\":{}}\n",
        ] {
            assert!(read(&mut input.as_bytes()).is_err(), "{input}");
        }
    }
}
