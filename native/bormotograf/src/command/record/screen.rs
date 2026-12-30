//! macOS: экраны в файл записи - сжатые кадры от помощника `bormotograf screen`.
//!
//! Помощник работает от имени приложения "Бормотограф": запись экрана macOS разрешает ему, а не
//! терминалу (#110). Экран может пропасть посреди записи (дисплей уснул, отключён): звук пишется
//! дальше, а помощник запускается снова, пока экран не вернётся.

use std::process::{Child, ChildStdout, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::thread::JoinHandle;
use std::time::Duration;

use super::screens::Screen;
use super::settings::Settings;
use super::sound::Start;
use super::writer::Writer;
use crate::client::launch;
use crate::files::matroska::write::Packet;
use crate::macos::blocks;
use crate::terminal::note;
use crate::{own, process};

/// Как часто пробовать экран, который пропал.
const RETRY: Duration = Duration::from_secs(2);
const STEP: Duration = Duration::from_millis(100);
/// Помощник дописывает последнее не дольше.
const FINISH: Duration = Duration::from_secs(5);
const MS_PER_S: f64 = 1000.0;

/// Запись экранов: на каждый - свой поток и помощник.
pub struct Captures(Vec<(Arc<Shared>, JoinHandle<()>)>);

/// Общее с потоком экрана.
struct Shared {
    name: String,
    process: Mutex<Option<Child>>,
    is_stopping: AtomicBool,
    has_frames: AtomicBool,
    is_over: AtomicBool,
}

impl Captures {
    pub fn start(
        screens: &[Screen],
        settings: &Settings,
        writer: &Arc<Writer>,
        start: &Start,
    ) -> Self {
        let began = blocks::host_clock() - start.elapsed().as_secs_f64();
        let captures = screens.iter().enumerate().map(|(at, screen)| {
            let shared = Arc::new(Shared {
                name: screen.name.clone(),
                process: Mutex::new(None),
                is_stopping: AtomicBool::new(false),
                has_frames: AtomicBool::new(false),
                is_over: AtomicBool::new(false),
            });
            let capture = Capture {
                shared: Arc::clone(&shared),
                args: arguments(screen, settings),
                track: Track::new(Arc::clone(writer), at, began),
            };
            (shared, std::thread::spawn(move || capture.run()))
        });
        Self(captures.collect())
    }

    /// Экран не дал ни кадра и больше не даст: нет разрешения и т.п.
    pub fn is_broken(&self) -> bool {
        let over = |shared: &Shared| shared.is_over.load(Ordering::SeqCst);
        let broken = self.0.iter().find(|(shared, _)| over(shared));
        if let Some((shared, _)) = broken {
            let name = &shared.name;
            note(&format!(
                "# запись экрана {name} прервалась - останавливаю запись"
            ));
        }
        broken.is_some()
    }

    pub fn has_frames(&self) -> bool {
        let mut captures = self.0.iter();
        captures.any(|(shared, _)| shared.has_frames.load(Ordering::SeqCst))
    }

    /// Дописать последние кадры и закончить.
    pub fn stop(&self) {
        for (shared, _) in &self.0 {
            shared.is_stopping.store(true, Ordering::SeqCst);
            if let Some(process) = shared.process().as_mut() {
                drop(process.stdin.take()); // закрытый stdin - просьба закончить
            }
        }
        for (shared, thread) in &self.0 {
            let ended = until(FINISH, || thread.is_finished());
            if !ended && let Some(process) = shared.process().as_mut() {
                process::kill_group(process);
            }
        }
        let is_finished = || self.0.iter().all(|(_, thread)| thread.is_finished());
        until(RETRY, is_finished);
    }
}

/// Дождаться условия не дольше limit.
fn until(limit: Duration, is_met: impl Fn() -> bool) -> bool {
    let deadline = std::time::Instant::now() + limit;
    while !is_met() {
        if std::time::Instant::now() >= deadline {
            return false;
        }
        std::thread::sleep(STEP);
    }
    true
}

fn arguments(screen: &Screen, settings: &Settings) -> Vec<String> {
    // размер постоянный: он записан в файле, а экран мог вернуться другим
    let (width, height) = screen.even();
    let (size, fps) = (format!("{width}x{height}"), settings.fps.to_string());
    let crf = settings.crf.to_string();
    own::line(&[
        "screen",
        "--display",
        &screen.name,
        "--size",
        &size,
        "--fps",
        &fps,
        "--crf",
        &crf,
    ])
}

impl Shared {
    fn process(&self) -> MutexGuard<'_, Option<Child>> {
        self.process.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn is_stopping(&self) -> bool {
        self.is_stopping.load(Ordering::SeqCst)
    }
}

struct Capture {
    shared: Arc<Shared>,
    args: Vec<String>,
    track: Track,
}

impl Capture {
    fn run(mut self) {
        if let Err(reason) = self.write() {
            note(&format!("# экран {}: {reason}", self.shared.name));
        }
        self.shared.is_over.store(true, Ordering::SeqCst);
    }

    /// Писать экран до остановки; закончить раньше - если он не дал ни кадра.
    fn write(&mut self) -> Result<(), String> {
        let shared = Arc::clone(&self.shared);
        let mut is_lost = false;
        loop {
            // повторные запуски, пока экрана нет, - без сообщений помощника
            let Some(mut output) = self.open(is_lost)? else {
                return Ok(());
            };
            while let Some(block) = blocks::Block::read(&mut output) {
                let is_frame = block.kind != blocks::CONFIG;
                self.track.push(block)?;
                if is_frame && std::mem::take(&mut is_lost) {
                    note(&format!("# экран {} снова пишется", shared.name));
                }
                if is_frame {
                    shared.has_frames.store(true, Ordering::SeqCst);
                }
            }
            if let Some(mut process) = shared.process().take() {
                let _ = process.wait();
            }
            if shared.is_stopping() || !shared.has_frames.load(Ordering::SeqCst) {
                return Ok(());
            }
            if !std::mem::replace(&mut is_lost, true) {
                note(&format!(
                    "# экран {} пропал (дисплей уснул?): звук пишется дальше, жду экран",
                    shared.name
                ));
            }
            if until(RETRY, || shared.is_stopping()) {
                return Ok(());
            }
        }
    }

    /// Запустить помощника; None - запись уже останавливают.
    fn open(&self, is_quiet: bool) -> Result<Option<ChildStdout>, String> {
        let mut command = process::command(&launch::hosted(self.args.clone()))?;
        command.stdin(Stdio::piped()).stdout(Stdio::piped());
        if is_quiet {
            command.stderr(Stdio::null());
        }
        process::detach(&mut command); // Ctrl+C терминала - только этой команде
        let mut current = self.shared.process();
        if self.shared.is_stopping() {
            return Ok(None);
        }
        let mut process = command.spawn().map_err(|e| e.to_string())?;
        let output = process.stdout.take();
        *current = Some(process);
        Ok(output)
    }
}

/// Дорожка экрана в файле.
struct Track {
    writer: Arc<Writer>,
    at: usize,
    /// Начало записи по часам кадров.
    began: f64,
    /// Отметка последнего кадра, мс.
    last: Option<u64>,
    /// Настройки H.264, с которыми дорожка открыта.
    config: Vec<u8>,
    /// Другие настройки помощника, запущенного снова: их несёт сам ключевой кадр.
    changed: Vec<u8>,
}

impl Track {
    fn new(writer: Arc<Writer>, at: usize, began: f64) -> Self {
        Self {
            writer,
            at,
            began,
            last: None,
            config: Vec::new(),
            changed: Vec::new(),
        }
    }

    fn push(&mut self, block: blocks::Block) -> Result<(), String> {
        if block.kind == blocks::CONFIG {
            return self.set_up(block.data);
        }
        let is_key = block.kind == blocks::KEY_FRAME;
        let own = ((block.time - self.began) * MS_PER_S).max(0.0) as u64;
        // первый кадр - сразу: дорожки начинаются вместе; пропустить нельзя ни одного: следующие без
        // него не показать
        let time = self.last.map_or(0, |last| own.max(last + 1));
        self.last = Some(time);
        let mut data = block.data;
        if is_key && !self.changed.is_empty() {
            data.splice(..0, self.changed.iter().copied());
        }
        self.writer.frame(self.at, Packet { time, is_key, data })
    }

    fn set_up(&mut self, config: Vec<u8>) -> Result<(), String> {
        if self.config.is_empty() {
            self.writer.screen_opened(self.at, &config)?;
            self.config = config;
            return Ok(());
        }
        self.changed = match config == self.config {
            true => Vec::new(),
            false => parameter_sets(&config).ok_or("испорченные настройки H.264")?,
        };
        Ok(())
    }
}

/// Наборы параметров (SPS и PPS) из avcC - блоками NAL с длиной в 4 байта.
fn parameter_sets(config: &[u8]) -> Option<Vec<u8>> {
    let mut sets = Vec::new();
    let mut rest = config.get(5..)?;
    // число SPS - в младших 5 битах, число PPS - весь байт
    for mask in [0x1f, 0xff] {
        let (count, mut left) = rest.split_first()?;
        for _ in 0..count & mask {
            let (size, after) = left.split_first_chunk::<2>()?;
            let (set, after) = after.split_at_checked(u16::from_be_bytes(*size).into())?;
            sets.extend_from_slice(&u32::try_from(set.len()).ok()?.to_be_bytes());
            sets.extend_from_slice(set);
            left = after;
        }
        rest = left;
    }
    Some(sets)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;
    use crate::files::read;

    const CONFIG: [u8; 14] = [1, 100, 0, 40, 0xff, 0xe1, 0, 2, 0x67, 7, 1, 0, 1, 0x68];

    #[test]
    fn sets_from_config() {
        let sets = [0, 0, 0, 2, 0x67, 7, 0, 0, 0, 1, 0x68];
        assert_eq!(parameter_sets(&CONFIG).unwrap(), sets);
        assert_eq!(parameter_sets(&CONFIG[..9]), None);
    }

    #[test]
    fn frames_kept_in_order() {
        let folder = temp_dir("screen-track");
        let path = folder.join("a.mkv");
        let screen = super::super::writer::ScreenTrack {
            title: "0".into(),
            width: 64,
            height: 48,
        };
        let writer = Arc::new(Writer::create(&path, vec![screen], &[], false).unwrap());
        let mut track = Track::new(Arc::clone(&writer), 0, 100.0);
        let block = |kind, time, data: &[u8]| blocks::Block {
            kind,
            time,
            data: data.to_vec(),
        };
        track.push(block(blocks::CONFIG, 0.0, &CONFIG)).unwrap();
        // первый, не по порядку и после повторного запуска с другими настройками
        for (kind, time, last) in [
            (blocks::KEY_FRAME, 100.2, 0),
            (blocks::FRAME, 99.5, 1),
            (blocks::FRAME, 101.0, 1000),
        ] {
            track.push(block(kind, time, &[1])).unwrap();
            assert_eq!(track.last, Some(last));
        }
        let mut other = CONFIG;
        other[9] = 8;
        track.push(block(blocks::CONFIG, 0.0, &other)).unwrap();
        assert_eq!(track.changed.len(), 11);
        track.push(block(blocks::CONFIG, 0.0, &CONFIG)).unwrap();
        assert!(track.changed.is_empty());
        writer.finish(Duration::from_secs(2)).unwrap();
        assert_eq!(read::probe(&path).unwrap().duration, Some(2.0));
        std::fs::remove_dir_all(folder).unwrap();
    }
}
