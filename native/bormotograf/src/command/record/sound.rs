//! Звук дорожки записи: из журнала фонового процесса, а без него - со своего устройства.
//!
//! Дорожка непрерывна и идёт от общего начала записи: чего источник не дал - тишина. Журнал - тот же
//! захват, что у `bormo live`, он переживает перезапуск рабочего процесса. Пропал журнал - запись
//! открывает устройство сама. Отказало и оно (выдернули гарнитуру) - дальше тишина до конца записи:
//! дорожка не обрывается и не расходится с видео (#210).

use std::io::{Read, Write};
use std::path::PathBuf;
use std::process::{Child, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, OnceLock};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use super::listener::Listener;
use super::settings::{AUTO, Settings};
use super::writer::Writer;
use super::{MIC_TRACK, THEM_TRACK};
use crate::client::launch;
use crate::journal::reader::Reader;
use crate::journal::status::Status;
use crate::process::{self, Messages};
use crate::stream::now;
use crate::terminal::note;
use crate::{files, own};

pub const RATE: u32 = files::opus::OPUS_RATE;
/// Звук берётся кусками не больше стольких отсчётов.
const PIECE: usize = RATE as usize / 10;
/// В журнале нового ещё нет.
const STEP: Duration = Duration::from_millis(20);
/// Тишина вместо отказавшего устройства - кусками.
const SILENCE_STEP: Duration = Duration::from_millis(100);
/// Устройство закрывается, когда закрыт stdin захвата; не вышел - снять.
const CLOSE: Duration = Duration::from_secs(5);
/// Столько ждать, пока поток звука допишет последнее.
const FINISH: Duration = Duration::from_secs(2);

/// Источник звука одной дорожки.
pub struct Source {
    pub title: &'static str,
    /// Имя устройства.
    pub name: String,
    /// Захват этого устройства: параметры помощника.
    pub capture: Vec<String>,
}

/// Источники из настроек.
pub fn sources(settings: &Settings) -> Result<Vec<Source>, String> {
    let chosen = [
        (MIC_TRACK, "mic", &settings.mic),
        (THEM_TRACK, "loopback", &settings.speaker),
    ];
    let chosen = chosen.into_iter().filter_map(|(title, kind, device)| {
        let part = device.as_deref()?;
        Some((title, kind, Some(part).filter(|part| *part != AUTO)))
    });
    let source = |(title, kind, part)| {
        let (name, capture) = own::source(&own::device(kind, part)?, RATE, false);
        Ok(Source {
            title,
            name,
            capture,
        })
    };
    chosen.map(source).collect()
}

/// Начало записи, общее для всех дорожек: первое подключение к звуку или создание файла.
#[derive(Clone, Default)]
pub struct Start(Arc<OnceLock<(Instant, f64)>>);

impl Start {
    /// Начать, если ещё не начато.
    pub fn begin(&self) {
        self.0.get_or_init(|| (Instant::now(), now()));
    }

    pub fn elapsed(&self) -> Duration {
        self.0.get().map_or(Duration::ZERO, |(at, _)| at.elapsed())
    }

    /// Время Unix.
    pub fn time(&self) -> Option<f64> {
        self.0.get().map(|(_, time)| *time)
    }
}

/// Куда идёт звук дорожки.
pub enum Outlet {
    /// ffmpeg: он подключится сам.
    Ffmpeg(Listener),
    /// Файл, который пишет bormo: дорожка с этим номером.
    File(Arc<Writer>, usize),
}

/// Поток, который подаёт звук одной дорожки.
pub struct Feeder {
    is_stopped: Arc<AtomicBool>,
    thread: JoinHandle<()>,
}

impl Feeder {
    /// journal - каталог журнала этого источника у фонового процесса.
    pub fn new(source: Source, journal: Option<PathBuf>, outlet: Outlet, start: Start) -> Self {
        let is_stopped = Arc::new(AtomicBool::new(false));
        let stopped = Arc::clone(&is_stopped);
        let thread = std::thread::spawn(move || {
            let sink: Sink = match outlet {
                Outlet::File(writer, at) => {
                    Box::new(move |samples| writer.sound(at, samples).map_err(|_| Over))
                }
                Outlet::Ffmpeg(listener) => match listener.accept(&stopped) {
                    Some(mut connection) => Box::new(move |samples| {
                        let bytes: Vec<u8> = samples.iter().flat_map(|x| x.to_le_bytes()).collect();
                        connection.write_all(&bytes).map_err(|_| Over)
                    }),
                    None => return,
                },
            };
            start.begin();
            let track = TrackSound {
                sink,
                start,
                sent: 0,
                is_stopped: stopped,
            };
            let _ = track.play(&source, journal); // Over: писать больше некуда
        });
        Self { is_stopped, thread }
    }

    /// Дописать последнее и закончить.
    pub fn stop(feeders: Vec<Self>) {
        for feeder in &feeders {
            feeder.is_stopped.store(true, Ordering::SeqCst);
        }
        let deadline = Instant::now() + FINISH;
        for feeder in feeders {
            while !feeder.thread.is_finished() && Instant::now() < deadline {
                std::thread::sleep(STEP);
            }
        }
    }
}

/// Звук больше некуда писать.
#[derive(Debug, PartialEq)]
struct Over;

type Sink = Box<dyn FnMut(&[f32]) -> Result<(), Over>>;

struct TrackSound {
    sink: Sink,
    start: Start,
    /// Отсчётов отдано.
    sent: usize,
    is_stopped: Arc<AtomicBool>,
}

impl TrackSound {
    fn play(mut self, source: &Source, journal: Option<PathBuf>) -> Result<(), Over> {
        let name = &source.name;
        if let Some(journal) = journal {
            let Some(reason) = self.play_journal(&journal)? else {
                return Ok(());
            };
            note(&format!("# звук {name}: {reason}, пишу сам"));
        }
        let Some(reason) = self.play_device(&source.capture)? else {
            return Ok(());
        };
        note(&format!(
            "# звук {name}: устройство отказало ({reason}), дальше в этой дорожке - тишина"
        ));
        while !self.is_stopped() {
            self.fill_until(self.elapsed())?;
            std::thread::sleep(SILENCE_STEP);
        }
        Ok(())
    }

    fn is_stopped(&self) -> bool {
        self.is_stopped.load(Ordering::SeqCst)
    }

    /// Отсчётов от начала записи до этого момента.
    fn elapsed(&self) -> usize {
        (self.start.elapsed().as_secs_f64() * f64::from(RATE)) as usize
    }

    fn write(&mut self, samples: &[f32]) -> Result<(), Over> {
        self.sent += samples.len();
        (self.sink)(samples)
    }

    /// Тишина до отсчёта at.
    fn fill_until(&mut self, at: usize) -> Result<(), Over> {
        while self.sent < at {
            self.write(&[0.0; PIECE][..PIECE.min(at - self.sent)])?;
        }
        Ok(())
    }

    /// Звук журнала с отсчёта, звучавшего в начале записи; Some - журнала больше нет, причина.
    fn play_journal(&mut self, path: &std::path::Path) -> Result<Option<String>, Over> {
        let mut status = Status::new(path);
        let over = |status: &Status| {
            let failed = |e| format!("устройство отказало у фонового процесса ({e})");
            let is_gone = || !path.exists() || path.join("end").exists();
            status
                .error()
                .map(failed)
                .or_else(|| is_gone().then(|| "фоновый процесс пропал".into()))
        };
        while !status.is_started() {
            if self.is_stopped() {
                return Ok(None);
            }
            if let Some(reason) = over(&status) {
                return Ok(Some(reason));
            }
            std::thread::sleep(STEP);
        }
        let mut clock = Reader::new(path, 0, RATE);
        clock.refresh();
        let first = clock.index_of(self.start.time().unwrap_or_else(now));
        // журнал начался позже записи - до него тишина
        self.fill_until(usize::try_from(-first).unwrap_or(0))?;
        let mut reader = Reader::new(path, u64::try_from(first).unwrap_or(0), RATE);
        loop {
            for text in status.notes() {
                note(&format!("# {text}"));
            }
            // сначала узнать, что журнал кончился: последний кусок мог прийти перед самым концом
            let reason = over(&status);
            let samples = reader.read(PIECE);
            if !samples.is_empty() {
                self.write(&samples)?;
            } else if self.is_stopped() {
                return Ok(None);
            } else if reason.is_some() {
                return Ok(reason);
            } else {
                std::thread::sleep(STEP);
            }
        }
    }

    /// Звук своего захвата; Some - устройство отказало, причина.
    fn play_device(&mut self, capture: &[String]) -> Result<Option<String>, Over> {
        let mut capture = match Capture::start(capture) {
            Ok(capture) => capture,
            Err(reason) => return Ok(Some(reason)),
        };
        let mut is_first = true;
        while let Some(samples) = capture.read() {
            if is_first {
                // по первому куску, а не по открытию: захват от имени приложения (macOS) начинает
                // писать через полсекунды после запуска, и звук ушёл бы раньше видео
                self.fill_until(self.elapsed().saturating_sub(samples.len()))?;
                is_first = false;
            }
            self.write(&samples)?;
            if self.is_stopped() {
                return Ok(None);
            }
        }
        match self.is_stopped() {
            true => Ok(None),
            false => Ok(Some(capture.reason())),
        }
    }
}

/// Из сообщений захвата - предупреждения пользователю.
fn shown(line: &str) -> Option<&str> {
    line.starts_with('#').then_some(line)
}

/// Захват устройства отдельным процессом.
struct Capture {
    process: Child,
    messages: Option<Messages>,
    /// Прочитанные байты неполного отсчёта.
    rest: Vec<u8>,
}

impl Capture {
    fn start(args: &[String]) -> Result<Self, String> {
        let args: Vec<&str> = args.iter().map(String::as_str).collect();
        let mut command = process::command(&launch::hosted(own::line(&args)))?;
        command.stdin(Stdio::piped()).stdout(Stdio::piped());
        let started = command.stderr(Stdio::piped()).spawn();
        let mut process = started.map_err(|e| e.to_string())?;
        let messages = process.stderr.take();
        Ok(Self {
            messages: messages.map(|stderr| Messages::read(stderr, shown)),
            process,
            rest: Vec::new(),
        })
    }

    /// Следующий кусок; None - захват закончился.
    fn read(&mut self) -> Option<Vec<f32>> {
        let mut bytes = std::mem::take(&mut self.rest);
        let mut chunk = [0; PIECE * 4];
        let stdout = self.process.stdout.as_mut()?;
        while bytes.len() < 4 {
            match stdout.read(&mut chunk) {
                Ok(count @ 1..) => bytes.extend_from_slice(&chunk[..count]),
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
                _ => return None,
            }
        }
        let (whole, rest) = bytes.as_chunks::<4>();
        self.rest = rest.to_vec();
        Some(whole.iter().map(|x| f32::from_le_bytes(*x)).collect())
    }

    /// Почему захват закончился сам.
    fn reason(&mut self) -> String {
        let code = match process::wait(&mut self.process, process::PIPE_WAIT) {
            Ok(Some(status)) => format!("код выхода {}", process::code(status)),
            _ => "не отвечает".into(),
        };
        let said = self.messages.as_ref().and_then(Messages::reason);
        said.unwrap_or(code)
    }
}

impl Drop for Capture {
    fn drop(&mut self) {
        drop(self.process.stdin.take()); // закрытый stdin - сигнал закончить
        if !matches!(process::wait(&mut self.process, CLOSE), Ok(Some(_))) {
            process::kill_tree(&mut self.process);
            let _ = self.process.wait();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;
    use crate::journal::Journal;
    use std::sync::Mutex;

    /// Дорожка, которая складывает звук в память, начатая ago секунд назад.
    fn track(ago: f64) -> (TrackSound, Arc<Mutex<Vec<f32>>>) {
        let heard = Arc::new(Mutex::new(Vec::new()));
        let kept = Arc::clone(&heard);
        let start = Start::default();
        let began = Instant::now().checked_sub(Duration::from_secs_f64(ago));
        start.0.set((began.unwrap(), now() - ago)).unwrap();
        let track = TrackSound {
            sink: Box::new(move |samples| {
                kept.lock().unwrap().extend_from_slice(samples);
                Ok(())
            }),
            start,
            sent: 0,
            is_stopped: Arc::new(AtomicBool::new(false)),
        };
        (track, heard)
    }

    /// Журнал с seconds секунд звука громкостью 0,5, начатого began секунд назад.
    fn journal(path: &std::path::Path, seconds: f64, began: f64) -> Journal {
        let mut journal = Journal::create(path, "Гарнитура", RATE).unwrap();
        let t0 = now() - began;
        for piece in 1..=(seconds * 50.0) as usize {
            let sound = [0.5; RATE as usize / 50];
            journal.write_at(&sound, t0 + piece as f64 / 50.0);
        }
        journal
    }

    #[test]
    fn journal_from_the_start_of_recording() {
        let folder = temp_dir("feeder");
        // журнал пишется 3 с, запись началась секунду назад: из него - последняя секунда
        let path = folder.join("mic");
        journal(&path, 3.0, 3.0).finish(None);
        let (mut sound, heard) = track(1.0);
        let reason = sound.play_journal(&path).unwrap().unwrap();
        assert_eq!(reason, "фоновый процесс пропал");
        let count = heard.lock().unwrap().len();
        assert!(
            count.abs_diff(RATE as usize) < RATE as usize / 20,
            "{count}"
        );
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn silence_until_late_journal() {
        let folder = temp_dir("feeder-late");
        let path = folder.join("mic");
        journal(&path, 1.0, 1.0).finish(Some("выдернули"));
        let (mut sound, heard) = track(3.0);
        let reason = sound.play_journal(&path).unwrap().unwrap();
        assert!(reason.contains("(выдернули)"), "{reason}");
        let heard = heard.lock().unwrap();
        let loud = heard.iter().position(|x| *x > 0.4).unwrap();
        assert!(
            loud.abs_diff(2 * RATE as usize) < RATE as usize / 20,
            "{loud}"
        );
        assert_eq!(heard.len() - loud, RATE as usize);
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn stopped_before_journal_opens() {
        let (mut sound, _) = track(0.0);
        sound.is_stopped.store(true, Ordering::SeqCst);
        let missing = std::path::Path::new("нет-такого-журнала");
        assert_eq!(sound.play_journal(missing), Ok(None));
    }
}
