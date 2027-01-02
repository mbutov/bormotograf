//! Один источник звука: захват, его журнал и разбор журнала на фразы.
//!
//! Устройство открывает процесс захвата (capture.rs) и пишет звук в журнал. Журнал читает разбор
//! (ear.rs): вычитает эхо и режет звук на фразы. Оба - отдельные процессы: завис или упал один -
//! источник запускает его заново или сообщает подписчикам об ошибке.

use std::collections::VecDeque;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering::SeqCst};
use std::sync::{Arc, Condvar, Mutex};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use serde_json::Value;

use super::capture::Capture;
use super::ear::{Ear, Event, Phrase, Settings, Wanted};
use super::hub::{Cut, Hub};
use super::progress::Progress;
use super::volume::Volume;
use super::{debug, lock, log};
use crate::disk;
use crate::journal::status::Status;
use crate::microphone::marks;

/// Проверять, открылось ли устройство.
const OPENING_STEP: Duration = Duration::from_millis(30);
/// Пока на запрос разрешения не ответили, macOS держит устройство неоткрытым.
const PERMISSION: &str = match cfg!(target_os = "macos") {
    true => {
        "; если macOS спрашивает разрешение для приложения \"Бормотограф\" - ответить и запустить снова"
    }
    false => "",
};
/// Проверять захват и разбор и менять, что нужно от источника, - с такой паузой.
const CONTROL: Duration = Duration::from_millis(100);
/// Жив ли захват - не чаще: у сторожа это соединение и запрос.
const ALIVE_STEP: Duration = Duration::from_secs(1);
const THREAD_CLOSE: Duration = Duration::from_secs(2);
const REMOVE_WAIT: Duration = Duration::from_secs(5);
/// Микрофон с начала отдаёт столько ровных нулей - сказать клиентам.
const SILENT_S: f64 = 3.0;
/// Столько последних фраз помнить: переподключившемуся клиенту.
const RECENT: usize = 300;
/// И столько секунд - их звук: вернувшемуся клиенту с --voice отпечаток посчитается по нему.
const RECENT_SOUND_S: f64 = 120.0;

#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq)]
pub enum Kind {
    Mic,
    /// То, что играет на выходе, - собеседник.
    Out,
}

impl Kind {
    pub fn name(self) -> &'static str {
        match self {
            Self::Mic => "mic",
            Self::Out => "out",
        }
    }

    pub fn named(name: &str) -> Option<Self> {
        [Self::Mic, Self::Out]
            .into_iter()
            .find(|kind| kind.name() == name)
    }
}

/// Что слушать; у подписчиков с одинаковым ключом источник общий.
#[derive(Clone, Debug, Eq, Hash, PartialEq)]
pub struct Key {
    pub kind: Kind,
    /// Часть имени или id; None - по умолчанию.
    pub device: Option<String>,
    /// Другая машина (`--ssh`); None - эта.
    pub host: Option<String>,
    /// Флаги микрофона: raw - Windows без обработки драйвера, typing - стук клавиш не продлевает
    /// фразу, nogain - без усиления тихого, sysgain - и подстраивать громкость входа в системе.
    pub flags: Vec<String>,
}

impl Key {
    pub fn new(
        kind: Kind,
        device: Option<String>,
        host: Option<String>,
        mut flags: Vec<String>,
    ) -> Self {
        flags.sort();
        flags.retain(|_| kind == Kind::Mic);
        Self {
            kind,
            device,
            host,
            flags,
        }
    }

    pub fn has(&self, flag: &str) -> bool {
        self.flags.iter().any(|own| own == flag)
    }
}

/// Фраза, которую помнят для переподключившегося клиента.
#[derive(Clone)]
pub struct Recent {
    pub t: f64,
    pub event: Value,
    /// Отпечаток голоса, если его уже посчитали; нет - звук, чтобы посчитать.
    pub print: Option<Arc<[f32]>>,
    pub sound: Option<Arc<[f32]>>,
}

/// Открыто ли устройство. До этого имя и журнал не окончательные: повторное открытие (#82) их
/// меняет, и вторая подписка ждёт (#134).
#[derive(Clone)]
enum Opening {
    Waiting,
    Ready,
    Failed(String),
}

pub struct Source {
    pub key: Key,
    hub: Arc<Hub>,
    /// Подхвачен после перезапуска: клиенты ещё переподключаются за пропущенным.
    adopted: bool,
    path: Mutex<PathBuf>,
    name: Mutex<String>,
    capture: Mutex<Option<Arc<Capture>>>,
    opening: Mutex<Opening>,
    opened: Condvar,
    /// Предупреждение об источнике - и тем, кто подпишется позже.
    pub note: Mutex<Option<String>>,
    pub recent: Mutex<VecDeque<Recent>>,
    progress: Progress,
    ear: Mutex<Option<Arc<Ear>>>,
    volume: Mutex<Option<Volume>>,
    /// Сейчас говорят: фраза началась и ещё не отрезана.
    speech: AtomicBool,
    stopping: AtomicBool,
    thread: Mutex<Option<JoinHandle<()>>>,
}

impl Source {
    pub fn new(hub: Arc<Hub>, key: Key) -> Arc<Self> {
        let path = hub.new_journal(key.kind);
        Arc::new(Self::build(hub, key, path, None, 0))
    }

    /// Подхватить захват, который сторож держит от прежнего фонового процесса.
    pub fn adopt(hub: Arc<Hub>, key: Key, path: &Path, capture: Capture) -> Arc<Self> {
        let position = Progress::saved_in(path);
        debug(|| format!("{}: подхвачен с отсчёта {position}", key.kind.name()));
        let name = Status::new(path).device();
        let source = Self::build(hub, key, path.to_owned(), Some(capture), position);
        if let Some(name) = name {
            *lock(&source.name) = name;
        }
        *lock(&source.opening) = Opening::Ready;
        Arc::new(source)
    }

    fn build(
        hub: Arc<Hub>,
        key: Key,
        path: PathBuf,
        capture: Option<Capture>,
        position: u64,
    ) -> Self {
        Self {
            name: Mutex::new(key.kind.name().into()),
            key,
            hub,
            adopted: capture.is_some(),
            path: Mutex::new(path),
            capture: Mutex::new(capture.map(Arc::new)),
            opening: Mutex::new(Opening::Waiting),
            opened: Condvar::new(),
            note: Mutex::default(),
            recent: Mutex::default(),
            progress: Progress::new(position),
            ear: Mutex::default(),
            volume: Mutex::default(),
            speech: AtomicBool::new(false),
            stopping: AtomicBool::new(false),
            thread: Mutex::default(),
        }
    }

    fn kind(&self) -> &'static str {
        self.key.kind.name()
    }

    pub fn path(&self) -> PathBuf {
        lock(&self.path).clone()
    }

    /// Имя устройства.
    pub fn name(&self) -> String {
        lock(&self.name).clone()
    }

    /// Открыть устройство.
    ///
    /// Не открылось в срок - один раз заново: на холодном старте захват бывает медленнее (диск,
    /// антивирус), а CoreAudio и WASAPI изредка зависают на открытии устройства.
    pub fn open(self: &Arc<Self>) -> Result<(), String> {
        let limit = self.hub.limits.open;
        if !self.open_within(limit)? {
            let seconds = limit.as_secs_f64();
            let kind = self.kind();
            log(&format!(
                "{kind}: устройство не открылось за {seconds} с, запускаю захват заново"
            ));
            self.close_capture();
            disk::remove_tree(&self.path(), REMOVE_WAIT);
            *lock(&self.path) = self.hub.new_journal(self.key.kind);
            if !self.open_within(limit * 2)? {
                let twice = seconds * 2.0;
                return Err(format!(
                    "устройство {kind} не открылось за {seconds} + {twice} с{PERMISSION}"
                ));
            }
        }
        self.set_opening(Opening::Ready);
        self.run();
        Ok(())
    }

    /// Запустить захват и ждать первого звука; false - не успел.
    fn open_within(&self, limit: Duration) -> Result<bool, String> {
        let path = self.path();
        let capture = Capture::start(&self.key, &path, self.hub.supervisor.as_ref())?;
        let capture = Arc::new(capture);
        *lock(&self.capture) = Some(Arc::clone(&capture));
        if self.stopping.load(SeqCst) {
            capture.close(); // закрыли, пока устройство выбиралось
            return Err("фоновый процесс остановлен".into());
        }
        let (status, deadline) = (Status::new(&path), Instant::now() + limit);
        while Instant::now() < deadline {
            if let Some(error) = status.error() {
                return Err(error);
            }
            if status.is_started() {
                if let Some(name) = status.device() {
                    *lock(&self.name) = name;
                }
                return Ok(true);
            }
            if !capture.is_alive() {
                let error = status.error();
                return Err(error.unwrap_or("процесс захвата звука завершился".into()));
            }
            std::thread::sleep(OPENING_STEP);
        }
        Ok(false)
    }

    /// Дождаться, пока устройство откроет другая подписка.
    pub fn wait_open(&self) -> Result<(), String> {
        let limit = self.hub.limits.open * 5; // дольше двух попыток открытия
        let opening = lock(&self.opening);
        let waiting = |opening: &mut Opening| matches!(opening, Opening::Waiting);
        let waited = self.opened.wait_timeout_while(opening, limit, waiting);
        let opening = waited.map(|(opening, _)| opening.clone());
        match opening.unwrap_or(Opening::Waiting) {
            Opening::Ready => Ok(()),
            Opening::Failed(error) => Err(error),
            Opening::Waiting => Err(format!(
                "устройство {} не открылось за {} с",
                self.kind(),
                limit.as_secs()
            )),
        }
    }

    fn set_opening(&self, opening: Opening) {
        *lock(&self.opening) = opening;
        self.opened.notify_all();
    }

    /// Начать разбор: устройство открыто.
    pub fn run(self: &Arc<Self>) {
        let source = Arc::clone(self);
        // у подхваченного прежние сообщения клиенты уже получили
        let status = match self.adopted {
            true => Status::new(&self.path()),
            false => Status::from_start(&self.path()),
        };
        *lock(&self.thread) = Some(std::thread::spawn(move || {
            if let Err(e) = source.listen(status) {
                let error = format!("ошибка обработки звука {}: {e}", source.kind());
                source.hub.source_failed(&source, &error);
            }
        }));
        if self.stopping.load(SeqCst) {
            self.wake();
        }
    }

    /// Подписки сменились: узнать, что нужно от разбора, сразу, а не через CONTROL.
    pub fn wake(&self) {
        if let Some(thread) = &*lock(&self.thread) {
            thread.thread().unpark();
        }
    }

    /// Пока источник нужен: держать разбор и следить за захватом.
    fn listen(self: &Arc<Self>, mut status: Status) -> Result<(), String> {
        self.follow_volume();
        let mut wanted = self.wanted();
        let Some(mut ear) = self.start_ear(&wanted)? else {
            return Ok(());
        };
        let mut next_check = Instant::now();
        loop {
            std::thread::park_timeout(CONTROL);
            if self.stopping.load(SeqCst) {
                return Ok(());
            }
            for note in status.notes() {
                self.hub.source_note(self, &note);
            }
            if let Some(code) = ear.exit_code() {
                ear = match self.restart_ear(&ear, code, &wanted)? {
                    Some(ear) => ear,
                    None => return Ok(()),
                };
                continue;
            }
            let now_wanted = self.wanted();
            if now_wanted != wanted {
                ear.want(&now_wanted);
                wanted = now_wanted;
            }
            let mut error = status.error();
            if error.is_none() && Instant::now() >= next_check {
                next_check = Instant::now() + ALIVE_STEP;
                error = self.capture_error(&status);
            }
            if let Some(error) = error {
                ear.finish();
                self.hub.source_failed(self, &error);
                return Ok(());
            }
        }
    }

    fn capture_error(&self, status: &Status) -> Option<String> {
        let capture = lock(&self.capture).clone();
        let is_alive = capture.is_some_and(|capture| capture.is_alive());
        let error = || {
            status
                .error()
                .unwrap_or("процесс захвата звука завершился".into())
        };
        (!is_alive).then(error)
    }

    /// Что нужно от разбора.
    fn wanted(&self) -> Wanted {
        // только запись: ей нужен журнал, а не фразы
        let idle = !self.adopted && self.hub.is_only_recorded(&self.key);
        if self.key.kind != Kind::Mic {
            return Wanted {
                idle,
                ..Wanted::default()
            };
        }
        // путь, а не источник: повторное открытие выхода его меняет, читать надо новый (#134)
        let out = self.hub.out_beside(self);
        Wanted {
            out: out.map(|out| out.path().to_string_lossy().into_owned()),
            interrupt: self.hub.is_interrupted_by(&self.key),
            idle,
        }
    }

    /// Запустить разбор с первого неотданного отсчёта; None - источник уже закрывают.
    fn start_ear(self: &Arc<Self>, wanted: &Wanted) -> Result<Option<Arc<Ear>>, String> {
        let is_mic = self.key.kind == Kind::Mic;
        let journal = self.path();
        let settings = Settings {
            journal: &journal,
            position: self.progress.position(),
            gain: is_mic && !self.key.has("nogain"),
            typing: self.key.has("typing"),
            silent_s: if is_mic { SILENT_S } else { 0.0 },
        };
        self.speech.store(false, SeqCst); // начатую фразу новый разбор услышит сам
        let mut own = lock(&self.ear); // сыгранное агентом - до того, как спросят ещё
        if self.stopping.load(SeqCst) {
            return Ok(None);
        }
        let source = Arc::clone(self);
        let ear = Arc::new(Ear::start(&settings, move |event| source.hear(event))?);
        ear.want(wanted);
        if is_mic {
            for (start, sound) in self.hub.said.recent(self.key.host.as_deref()) {
                ear.said(start, &sound);
            }
        }
        ear.listen();
        *own = Some(Arc::clone(&ear));
        Ok(Some(ear))
    }

    /// Разбор упал: продолжить с места, на котором он остановился.
    fn restart_ear(
        self: &Arc<Self>,
        ear: &Ear,
        code: i32,
        wanted: &Wanted,
    ) -> Result<Option<Arc<Ear>>, String> {
        ear.close();
        if ear.started.elapsed() < self.hub.limits.ear {
            return Err(format!("разбор звука завершился (код {code})"));
        }
        log(&format!(
            "{}: разбор звука завершился (код {code}), запускаю заново",
            self.kind()
        ));
        self.start_ear(wanted)
    }

    /// Агент на машине этого микрофона начал играть sound: разбору - образец его голоса.
    pub fn agent_said(&self, start: f64, sound: &[f32]) {
        if let Some(ear) = &*lock(&self.ear) {
            ear.said(start, sound);
        }
    }

    /// Ответ агента оборван в момент t.
    pub fn agent_cut(&self, t: f64) {
        if let Some(ear) = &*lock(&self.ear) {
            ear.cut(t);
        }
    }

    fn hear(self: &Arc<Self>, event: Event) {
        match event {
            Event::Position { safe } => self.progress.read(safe, &self.path()),
            Event::Speech(is_speech) => {
                self.speech.store(is_speech, SeqCst);
                self.hub.speech(&self.key, is_speech);
            }
            Event::Phrase(phrase) => self.cut(phrase),
            Event::Barge(t) => {
                debug(|| format!("mic: пользователь перебил агента, t={t:.2}"));
                self.hub.interrupt(self.key.host.as_deref(), t);
            }
            // выключили мы сами на время подсказки (say --mute-mic) - не предупреждать
            Event::Silent(_) if marks::is_muted(&self.hub.home) => {}
            Event::Silent(_) => self.hub.source_note(self, &silence_note(&self.name())),
        }
    }

    /// Фраза отрезана: в очередь на распознавание, эхо без звука - отбросить.
    fn cut(self: &Arc<Self>, phrase: Phrase) {
        if let (Some(volume), Some(level)) = (&*lock(&self.volume), phrase.level) {
            volume.observe(level, phrase.peak);
        }
        let length = phrase.sound.len() as f64 / super::RATE;
        debug(|| {
            let (kind, started, echo) = (self.kind(), phrase.started, phrase.echo);
            format!("{kind}: фраза с {started:.2}, {length:.1} с, эхо: {echo}")
        });
        if !phrase.echo || !phrase.sound.is_empty() {
            self.hub.recognize_later(Cut {
                serial: self.progress.cut(phrase.first),
                source: Arc::clone(self),
                phrase,
            });
        }
    }

    /// Говорят или сказанное ещё распознаётся.
    pub fn is_busy(&self) -> bool {
        self.speech.load(SeqCst) || self.progress.is_waiting()
    }

    /// Фраза отдана или отброшена.
    pub fn done(&self, serial: u64) {
        self.progress.done(serial, &self.path());
    }

    /// Запомнить распознанную фразу для переподключившихся.
    pub fn remember(&self, phrase: Recent) {
        let mut recent = lock(&self.recent);
        let old = phrase.t - RECENT_SOUND_S;
        recent.push_back(phrase);
        if recent.len() > RECENT {
            recent.pop_front();
        }
        for phrase in recent.iter_mut().take_while(|phrase| phrase.t < old) {
            phrase.sound = None;
        }
    }

    fn follow_volume(self: &Arc<Self>) {
        if !self.key.has("sysgain") {
            return;
        }
        let source = Arc::clone(self);
        let note = move |text: &str| source.hub.source_note(&source, text);
        match Volume::follow(&self.key, note) {
            Ok(volume) => *lock(&self.volume) = Some(volume),
            Err(e) => {
                let text = format!("--mic-gain system: громкость входа не подстроить: {e}");
                self.hub.source_note(self, &text);
            }
        }
    }

    fn close_capture(&self) {
        let capture = lock(&self.capture).clone();
        if let Some(capture) = capture {
            capture.close();
        }
    }

    /// Источник больше никому не нужен.
    pub fn close(&self) {
        self.stopping.store(true, SeqCst);
        self.wake();
        self.close_capture();
        let thread = lock(&self.thread).take();
        if let Some(thread) = thread {
            super::wait_until(THREAD_CLOSE, || thread.is_finished());
        }
        self.clean();
    }

    /// Источник отказал.
    pub fn fail(&self, error: &str) {
        self.set_opening(Opening::Failed(error.into())); // ждущим подпискам - ошибка, а не до срока
        self.close_capture();
        self.clean();
    }

    /// Закрыть разбор, вернуть громкость входа и удалить журнал: звук разговора не храним.
    fn clean(&self) {
        let ear = lock(&self.ear).take();
        if let Some(ear) = ear {
            ear.close();
        }
        let volume = lock(&self.volume).take();
        if let Some(volume) = volume {
            volume.close();
        }
        disk::remove_tree(&self.path(), REMOVE_WAIT);
    }
}

/// Микрофон отдаёт ровные нули: живой микрофон даже в тишине шумит.
fn silence_note(name: &str) -> String {
    let silent = format!("внимание: микрофон {name} отдаёт ровную тишину - похоже,");
    if cfg!(target_os = "macos") {
        return format!(
            "{silent} у приложения \"Бормотограф\" нет разрешения на микрофон (\"Системные \
             настройки\" > \"Конфиденциальность и безопасность\" > \"Микрофон\"); после обновления \
             помощника bormotograf macOS спрашивает его заново"
        );
    }
    format!("{silent} он выключен в системе или к нему нет доступа")
}
