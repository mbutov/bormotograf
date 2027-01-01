//! `ear`: журнал одного источника - фразами (#235).
//!
//! `bormotograf ear --journal КАТАЛОГ [--position N] [--gain 1] [--typing 1] [--silent-s N]` -
//! читать журнал захвата (journal.rs) с отсчёта N, пока открыт stdin. Микрофон перед нарезкой
//! (segmenter.rs) очищается от звука выхода той же машины или от голоса агента
//! (reference.rs), пользователь, перебивший ответ агента, замечается сразу (barge.rs), а фразы,
//! в которых только остаток эха, помечаются (residual.rs).
//!
//! * `--gain 1` - тихий микрофон: порог речи ниже, фразы подняты до рабочего уровня;
//! * `--typing 1` - рядом стучат по клавиатуре;
//! * `--silent-s N` - сообщить, если источник с начала отдаёт столько секунд ровных нулей.
//!
//! stdin - просьбы (requests.rs), начинать - после `"listen"`. stdout - строки JSON:
//!
//! * `{"speech": true|false}` - речь началась или кончилась;
//! * `{"phrase": {"first": N, "started": T, "echo": B, "subtracted": B, "level": дБ,
//!   "peak": X, "count": N}}` и count отсчётов float32 (little-endian, 16 кГц): фраза, её первый
//!   отсчёт журнала и время по часам; echo - в ней, похоже, только эхо: звук есть, только если это
//!   эхо голоса агента, коротким словом пользователя оно тоже бывает (#293); subtracted - голос
//!   агента вычтен и проверен; level и peak - уровень речи и самый громкий отсчёт до усиления;
//! * `{"position": {"read": N, "safe": N}}` - прочитано до отсчёта read, а начать с safe - значит
//!   не потерять ещё не отданной фразы;
//! * `{"barge": T}` - пользователь перебил агента в момент T;
//! * `{"silent": true}` - ровные нули.

mod barge;
mod lag;
pub mod level;
mod reference;
mod requests;
mod residual;
mod said;
pub mod segmenter;

use std::io::Write;
use std::path::PathBuf;
use std::sync::mpsc::{Receiver, RecvTimeoutError, TryRecvError};
use std::time::{Duration, Instant};

use serde_json::{Value, json};

use crate::journal::reader::Reader;
use crate::voice::exchange;
use crate::voice::options::Options;
use barge::{BargeIn, Moment};
use lag::Lag;
use reference::Subtraction;
use requests::{Request, State};
use residual::{TAIL, is_residual};
use said::Said;
use segmenter::{Heard, Phrase, Segmenter};

/// Частота распознавания.
pub const RATE: usize = 16000;
/// Кадр нарезчика, 30 мс.
pub const FRAME: usize = 480;
/// Громкие кадры речи после усиления.
pub const GAIN_TARGET_DB: f64 = -26.0;
const GAIN_MAX_DB: f64 = 30.0;
/// Подавитель срезал больше - остался только вычтенный звук.
const REMOVED_DB: f64 = 10.0;
/// Тише - ничего не звучит.
const QUIET_DB: f64 = -50.0;
const POLL: Duration = Duration::from_millis(30);
/// Позиция - не чаще, кроме отданной фразы.
const POSITION_PAUSE: Duration = Duration::from_millis(250);
/// За раз читать не больше.
const CHUNK: usize = RATE;

struct Settings {
    journal: PathBuf,
    position: u64,
    gain: bool,
    typing: bool,
    silent_s: f64,
}

/// Команда `ear`.
pub fn run(args: &[String]) -> Result<(), String> {
    let mut options = Options::new("ear", args);
    let settings = Settings {
        journal: options.path("--journal")?.into(),
        position: options.number("--position", 0)?,
        gain: options.number("--gain", 0_u8)? == 1,
        typing: options.number("--typing", 0_u8)? == 1,
        silent_s: options.number("--silent-s", 0.0)?,
    };
    options.nothing_else()?;
    let output = std::io::BufWriter::new(std::io::stdout().lock());
    serve(Ear::new(&settings, output), &requests::receive())
}

/// Слушать, пока не закроется stdin или не кончится журнал после `finish`.
fn serve<W: Write>(
    mut ear: Ear<W>,
    requests: &Receiver<Result<Request, String>>,
) -> Result<(), String> {
    let mut is_finishing = false;
    loop {
        match requests.recv() {
            Err(_) => return Ok(()),
            Ok(request) => match request? {
                Request::Listen => break,
                request => is_finishing |= ear.accept(request),
            },
        }
    }
    loop {
        match requests.try_recv() {
            Ok(request) => {
                is_finishing |= ear.accept(request?);
                continue;
            }
            Err(TryRecvError::Disconnected) => return Ok(()),
            Err(TryRecvError::Empty) => {}
        }
        if ear.listen()? {
            continue;
        }
        if is_finishing {
            return ear.finish();
        }
        match requests.recv_timeout(POLL) {
            Ok(request) => is_finishing |= ear.accept(request?),
            Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => return Ok(()),
        }
    }
}

struct Ear<W> {
    output: W,
    journal: Reader,
    gain: bool,
    typing: bool,
    state: State,
    said: Said,
    segmenter: Segmenter,
    subtraction: Option<Subtraction>,
    barge: BargeIn,
    lag: Lag,
    /// Прочитано, но ещё не разобрано.
    waiting: Vec<f32>,
    /// Разбора нет: слушает только запись.
    is_idle: bool,
    /// Сколько ещё ровных нулей с начала стерпеть; None - проверять нечего.
    silence_left: Option<usize>,
    safe: u64,
    told: (Instant, u64),
}

impl<W: Write> Ear<W> {
    fn new(settings: &Settings, output: W) -> Self {
        Self {
            output,
            journal: Reader::new(&settings.journal, settings.position, RATE as u32),
            gain: settings.gain,
            typing: settings.typing,
            state: State::default(),
            said: Said::default(),
            segmenter: Segmenter::new(settings.gain, settings.typing),
            subtraction: None,
            barge: BargeIn::new(),
            lag: Lag::new(),
            waiting: Vec::new(),
            is_idle: false,
            silence_left: Some((settings.silent_s * RATE as f64) as usize).filter(|n| *n > 0),
            safe: settings.position,
            told: (Instant::now(), settings.position),
        }
    }

    /// Выполнить просьбу; true - после неё дочитать и выйти.
    fn accept(&mut self, request: Request) -> bool {
        match request {
            Request::State(state) => self.state = state,
            Request::Said { start, sound } => self.said.add(start, sound),
            Request::Cut { t } => self.said.cut(t),
            Request::Listen => {}
            Request::Finish => return true,
        }
        false
    }

    /// Разобрать новый звук; false - нового нет.
    fn listen(&mut self) -> Result<bool, String> {
        self.journal.refresh();
        let sound = self.journal.read(CHUNK);
        if sound.is_empty() {
            self.tell_position(false)?;
            return Ok(false);
        }
        self.check_silence(&sound)?;
        if self.state.idle {
            self.rest()?;
        } else {
            if self.is_idle {
                self.wake();
            }
            self.waiting.extend(sound);
            self.process(false)?;
        }
        self.tell_position(false)?;
        Ok(true)
    }

    /// Журнал кончился: разобрать остаток.
    fn finish(mut self) -> Result<(), String> {
        self.process(true)?;
        self.end_phrase()?;
        self.tell_position(true)
    }

    /// Слушает только запись: ей нужен журнал, а не фразы.
    fn rest(&mut self) -> Result<(), String> {
        if !self.is_idle {
            self.end_phrase()?;
            self.is_idle = true;
            self.waiting.clear();
        }
        self.safe = self.journal.position();
        Ok(())
    }

    /// Снова нужны фразы: нарезка с этого места, подавитель - заново.
    fn wake(&mut self) {
        self.is_idle = false;
        self.subtraction = None;
        self.segmenter = Segmenter::new(self.gain, self.typing);
    }

    /// Микрофон с начала отдаёт ровные нули: выключен или нет доступа.
    fn check_silence(&mut self, sound: &[f32]) -> Result<(), String> {
        let Some(left) = self.silence_left else {
            return Ok(());
        };
        if sound.iter().any(|x| *x != 0.0) {
            self.silence_left = None;
        } else if left <= sound.len() {
            self.silence_left = None;
            return self.tell(&json!({"silent": true}), &[]);
        } else {
            self.silence_left = Some(left - sound.len());
        }
        Ok(())
    }

    /// Целые кадры прочитанного: вычесть образец и отдать нарезчику; all - не ждать выхода.
    fn process(&mut self, all: bool) -> Result<(), String> {
        let is_said = self.said.active(crate::stream::now());
        let out = self.state.out.as_ref();
        self.subtraction = Subtraction::choose(self.subtraction.take(), out, is_said);
        let mut usable = self.waiting.len();
        if let Some(subtraction) = &mut self.subtraction {
            subtraction.refresh();
            if !all {
                usable = subtraction.ready(&mut self.journal, usable);
            }
        }
        let factor = self.journal.factor() as u64;
        let first = self.journal.position() - self.waiting.len() as u64 * factor;
        if self.subtraction.is_some() && !all {
            let begin = self.journal.time_of(first.cast_signed());
            let waiting = &self.waiting[..usable];
            usable = self.lag.ready(waiting, begin, &mut self.said);
        }
        let count = usable / FRAME * FRAME;
        if count > 0 {
            let raw: Vec<f32> = self.waiting.drain(..count).collect();
            self.hear(first.cast_signed(), &raw)?;
        }
        // ещё не отрезанная фраза и неразобранный хвост - тоже не отданы
        let kept = self.waiting.len() + self.segmenter.pending() * FRAME;
        self.safe = self.journal.position().saturating_sub(kept as u64 * factor);
        Ok(())
    }

    /// Кусок микрофона с отсчёта журнала first.
    fn hear(&mut self, first: i64, raw: &[f32]) -> Result<(), String> {
        let started = self.journal.time_of(first);
        let mut clean = None;
        let mut agent = None;
        if let Some(subtraction) = &mut self.subtraction {
            let reference = subtraction.reference(&self.said, started, raw.len());
            clean = Some(subtraction.clean(raw, &reference)?);
            // остаток эха перебивание оценивает по голосу агента: в звуке выхода его может и не
            // быть (say играет на другом устройстве), и эхо принималось бы за речь пользователя
            agent = self.state.interrupt.then(|| match subtraction.is_said() {
                true => reference,
                false => self.said.sound(started, raw.len()),
            });
        }
        let clean = clean.as_deref().unwrap_or(raw);
        let factor = self.journal.factor() as i64;
        for (k, after) in clean.as_chunks::<FRAME>().0.iter().enumerate() {
            let at = k * FRAME..(k + 1) * FRAME;
            let end = self.journal.time_of(first + at.end as i64 * factor);
            let mut heard = Vec::new();
            self.segmenter.push(after, end, &mut heard);
            self.tell_heard(heard)?;
            if let Some(agent) = &agent {
                let (raw, agent) = (&raw[at.clone()], &agent[at]);
                self.watch(end, Moment { raw, after, agent })?;
            }
        }
        Ok(())
    }

    fn watch(&mut self, t: f64, moment: Moment<'_>) -> Result<(), String> {
        let (answer, threshold) = (self.said.playing(t), self.segmenter.threshold());
        if let Some(answer) = answer
            && self.lag.hear(t, moment.raw, answer, &mut self.said)
        {
            self.barge.moved(t);
        }
        if !self.barge.watch(t, answer, threshold, moment) {
            return Ok(());
        }
        let Some(answer) = answer.filter(|_| !self.lag.follow(t, &mut self.said)) else {
            self.barge.moved(t); // не пользователь, а эхо, которое отстало от образца
            return Ok(());
        };
        self.barge.done(answer);
        self.tell(&json!({"barge": t}), &[])
    }

    /// Отдать начатую фразу.
    fn end_phrase(&mut self) -> Result<(), String> {
        let position = self.journal.position().cast_signed();
        let end = self.journal.time_of(position);
        let mut heard = Vec::new();
        self.segmenter.finish(end, &mut heard);
        self.tell_heard(heard)
    }

    fn tell_heard(&mut self, heard: Vec<Heard>) -> Result<(), String> {
        for heard in heard {
            match heard {
                Heard::Speech(is_speech) => self.tell(&json!({"speech": is_speech}), &[])?,
                Heard::Phrase(phrase) => self.tell_phrase(phrase)?,
            }
        }
        Ok(())
    }

    fn tell_phrase(&mut self, phrase: Phrase) -> Result<(), String> {
        let Phrase {
            started,
            mut sound,
            speech_db,
        } = phrase;
        let is_subtracted = self.state.interrupt && self.subtraction.is_some();
        let is_echo = self.is_echo(started, &sound, is_subtracted);
        let peak = level::peak(&sound);
        let is_over_agent =
            is_subtracted && self.subtraction.as_ref().is_some_and(Subtraction::is_said);
        // проверка эха - по сырому звуку, распознаванию и отпечатку голоса - поднятый
        if is_echo && !is_over_agent {
            sound.clear();
        } else if self.gain {
            level::normalize(&mut sound);
        }
        let event = json!({"phrase": {
            "first": self.journal.index_of(started),
            "started": started,
            "echo": is_echo,
            "subtracted": is_subtracted,
            "level": speech_db,
            "peak": peak,
            "count": sound.len(),
        }});
        self.tell(&event, &sound)
    }

    /// Во фразе только остаток голоса агента (is_subtracted) или звука выхода.
    fn is_echo(&mut self, started: f64, phrase: &[f32], is_subtracted: bool) -> bool {
        let Some(subtraction) = &mut self.subtraction else {
            return false;
        };
        let (from, count) = (started - TAIL as f64 / RATE as f64, phrase.len() + TAIL);
        let agent = is_subtracted.then(|| self.said.sound(from, count));
        let out = subtraction.out(from, count);
        let raw = self.journal.window(started, phrase.len());
        let mut references = [agent, out].into_iter().flatten();
        references.any(|reference| is_residual(phrase, &raw, &reference))
    }

    fn tell_position(&mut self, is_last: bool) -> Result<(), String> {
        let (when, read) = self.told;
        let position = self.journal.position();
        if !is_last && (read == position || when.elapsed() < POSITION_PAUSE) {
            return Ok(());
        }
        self.told = (Instant::now(), position);
        self.tell(
            &json!({"position": {"read": position, "safe": self.safe}}),
            &[],
        )
    }

    fn tell(&mut self, event: &Value, sound: &[f32]) -> Result<(), String> {
        let mut bytes = format!("{event}\n").into_bytes();
        bytes.extend(sound.iter().flat_map(|x| x.to_le_bytes()));
        exchange::write(&mut self.output, &bytes)
    }
}
