//! Отметки воспроизведения ответов: по ним отсеивается их эхо в микрофоне, а расшифровка записи
//! выбрасывает подсказки агента (#144). Читает их voice/playback.py.
//!
//! Каталог playing в каталоге bormo: пока ответ звучит, в нём файл `now.*` - начало и срок, до
//! которого отметка действует, сыгранное дописывается в журнал `log` - начало и конец. У ответа на
//! другой машине третьим словом её имя (#136).

use std::fs::OpenOptions;
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::mpsc;
use std::thread::JoinHandle;
use std::time::Duration;

use crate::disk::{self, Access};
use crate::stream::now;

/// Пока ответ звучит, отметка продлевается так часто.
const KEEP: Duration = Duration::from_secs(1);
/// Отметка живёт не дольше ответа и этого запаса: процесс упал - она истечёт сама.
const SLACK_S: f64 = 5.0;
/// Эху нужны последние 20 строк, а записи звонка - все ответы за неё.
const LOG_MAX: u64 = 1 << 20;
const LOG_KEEP: u64 = 256 << 10;

/// Ответ звучит; уронить - доиграл.
pub struct Mark {
    folder: PathBuf,
    started: f64,
    /// Имя другой машины с пробелом впереди или ничего.
    place: String,
    done: Option<mpsc::Sender<()>>,
    keeper: Option<JoinHandle<()>>,
}

impl Mark {
    /// Отметить ответ длиной length_s, который начинает звучать здесь или на машине host.
    pub fn new(home: &Path, length_s: f64, host: Option<&str>) -> std::io::Result<Self> {
        Self::kept(home, length_s, host, KEEP, SLACK_S)
    }

    fn kept(
        home: &Path,
        length_s: f64,
        host: Option<&str>,
        keep: Duration,
        slack_s: f64,
    ) -> std::io::Result<Self> {
        let folder = home.join("playing");
        std::fs::create_dir_all(&folder)?;
        let started = now();
        let place = host.map(|host| format!(" {host}")).unwrap_or_default();
        let file = folder.join(format!("now.{}", (started * 1e9) as u64));
        let mut until = started + length_s + slack_s;
        std::fs::write(&file, format!("{started} {until}{place}"))?;
        let (done, wait) = mpsc::channel::<()>();
        let place_kept = place.clone();
        // по ssh на медленной сети ответ звучит дольше своей длины: отметка не истекает (#224)
        let keeper = std::thread::spawn(move || {
            while wait.recv_timeout(keep) == Err(mpsc::RecvTimeoutError::Timeout) {
                until = until.max(now() + slack_s);
                let text = format!("{started} {until}{place_kept}");
                if replace(&file, &text).is_err() {
                    break; // каталог отметок убрали - продлевать нечего
                }
            }
            let _ = std::fs::remove_file(&file);
        });
        Ok(Self {
            folder,
            started,
            place,
            done: Some(done),
            keeper: Some(keeper),
        })
    }
}

impl Drop for Mark {
    fn drop(&mut self) {
        drop(self.done.take());
        let _ = self.keeper.take().map(JoinHandle::join);
        let path = self.folder.join("log");
        let line = format!("{} {}{}\n", self.started, now(), self.place);
        let log = OpenOptions::new().create(true).append(true).open(&path);
        let _ = log.and_then(|mut log| log.write_all(line.as_bytes()));
        let _ = trim(&path, LOG_MAX, LOG_KEEP);
    }
}

/// Новый текст отметки: читатель `now.*` не увидит недописанную.
fn replace(file: &Path, text: &str) -> std::io::Result<()> {
    let name = file.file_name().unwrap_or_default().to_string_lossy();
    let fresh = file.with_file_name(format!("tmp.{name}"));
    std::fs::write(&fresh, text)?;
    std::fs::rename(&fresh, file)
}

/// Оставить последние keep байт журнала с начала строки, если он вырос больше max.
fn trim(path: &Path, max: u64, keep: u64) -> std::io::Result<()> {
    let mut log = std::fs::File::open(path)?;
    if log.metadata()?.len() <= max {
        return Ok(());
    }
    log.seek(SeekFrom::End(-(keep as i64)))?;
    let mut tail = String::new();
    log.read_to_string(&mut tail)?;
    drop(log);
    let start = tail.find('\n').map_or(0, |end| end + 1);
    disk::write_whole(path, &tail[start..], Access::Common)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;

    fn marks(home: &Path) -> Vec<String> {
        let files = std::fs::read_dir(home.join("playing")).unwrap().flatten();
        files
            .filter(|file| file.file_name().to_string_lossy().starts_with("now."))
            .map(|file| std::fs::read_to_string(file.path()).unwrap())
            .collect()
    }

    fn numbers(text: &str) -> Vec<f64> {
        text.split(' ')
            .take(2)
            .map(|x| x.parse().unwrap())
            .collect()
    }

    #[test]
    fn mark_lives_while_answer_plays() {
        let home = temp_dir("mark");
        // 0,01 с звука играют 0,6 с
        let mark = Mark::kept(&home, 0.01, Some("laptop"), Duration::from_millis(50), 0.2).unwrap();
        std::thread::sleep(Duration::from_millis(600));
        let text = marks(&home).remove(0);
        assert!(text.ends_with(" laptop"), "{text}");
        assert!(numbers(&text)[1] > now(), "{text}");
        drop(mark);
        assert!(marks(&home).is_empty());
        std::fs::remove_dir_all(home).unwrap();
    }

    #[test]
    fn played_goes_to_log() {
        let home = temp_dir("log");
        for host in [None, Some("laptop")] {
            drop(Mark::new(&home, 1.0, host).unwrap());
        }
        let log = std::fs::read_to_string(home.join("playing/log")).unwrap();
        let lines: Vec<&str> = log.lines().collect();
        // на этой машине - два числа: их читают и прежние версии (#136)
        assert_eq!(lines[0].split(' ').count(), 2);
        assert!(lines[1].ends_with(" laptop"));
        let interval = numbers(lines[0]);
        assert!(interval[0] <= interval[1]);
        std::fs::remove_dir_all(home).unwrap();
    }

    #[test]
    fn log_keeps_whole_last_lines() {
        let home = temp_dir("trim");
        let path = home.join("log");
        std::fs::write(&path, "1 2\n3 4\n5 6\n").unwrap();
        trim(&path, 12, 6).unwrap();
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "1 2\n3 4\n5 6\n");
        trim(&path, 11, 6).unwrap();
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "5 6\n");
        std::fs::remove_dir_all(home).unwrap();
    }
}
