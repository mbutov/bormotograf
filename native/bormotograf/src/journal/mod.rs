//! Журнал звука: захват (`capture`) пишет, разбор на фразы (`ear`, reader.rs) и bormo читают.
//!
//! Захват звука вынесен в отдельный маленький процесс: если рабочий процесс упадёт, звук продолжает
//! писаться, а новый рабочий дочитает журнал с того места, где остановился прежний.
//!
//! Журнал одного источника - каталог:
//!
//! * `NNNNNN.pcm` - сегменты по SEGMENT_S секунд, моно, int16, частота - в `info.json`; хранятся
//!   последние KEEP_SEGMENTS, старые удаляет писатель;
//! * `clock` - строки "номер_сэмпла время": MARKS_PER_S раз в секунду, по ним сэмплу сопоставляется
//!   время по часам, общим для всех источников;
//! * `info.json` - имя устройства, pid процесса захвата и частота;
//! * `notes` - сообщения захвата пользователю, по строке (#247);
//! * `error` - ошибка устройства, `end` - захват закончен.
//!
//! Журнал - это звук разговора: он доступен только владельцу и удаляется после остановки захвата. Где
//! он лежит - models/place.rs; оставшийся после сбоя удаляет следующий запуск сторожа.

pub mod reader;
pub mod status;

use std::fs::{File, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};

use crate::disk::{Access, write_whole};
use crate::stream::{Outlet, now};

const SEGMENT_S: u64 = 60;
/// Хранятся последние столько сегментов.
const KEEP_SEGMENTS: u64 = 5;
const MARKS_PER_S: u64 = 10;

/// Писатель журнала одного источника.
pub struct Journal {
    path: PathBuf,
    rate: u32,
    /// Отсчётов записано.
    count: u64,
    /// С какого отсчёта пора ставить следующую отметку часов.
    next_mark: u64,
    clock: File,
    segment: Option<File>,
    /// Почему журнал не пишется (кончилось место, каталог удалён).
    error: Option<String>,
}

impl Journal {
    /// Завести журнал в каталоге path для устройства name.
    pub fn create(path: &Path, name: &str, rate: u32) -> std::io::Result<Self> {
        std::fs::create_dir_all(path)?;
        let info = serde_json::json!({"name": name, "pid": std::process::id(), "rate": rate});
        write_whole(&path.join("info.json"), &info.to_string(), Access::Common)?;
        Ok(Self {
            path: path.to_owned(),
            rate,
            count: 0,
            next_mark: 0,
            clock: append(&path.join("clock"))?,
            segment: None,
            error: None,
        })
    }

    /// Дописать отсчёты; end_s - время конца куска, если источник знает его сам (`--ssh`).
    /// false - журнал не пишется, причина - в `failure`.
    pub fn write_at(&mut self, samples: &[f32], end_s: f64) -> bool {
        if samples.is_empty() {
            return true;
        }
        match self.store(samples, end_s) {
            Ok(()) => true,
            Err(e) => {
                self.error = Some(format!("журнал звука не пишется: {e}"));
                false
            }
        }
    }

    fn store(&mut self, samples: &[f32], end_s: f64) -> std::io::Result<()> {
        if self.count >= self.next_mark {
            let end = self.count + samples.len() as u64;
            // строка - одной записью: читатель видит её целиком
            self.clock
                .write_all(format!("{end} {end_s:.4}\n").as_bytes())?;
            self.next_mark += u64::from(self.rate) / MARKS_PER_S;
        }
        let length = SEGMENT_S * u64::from(self.rate);
        let mut rest = samples;
        while !rest.is_empty() {
            let offset = self.count % length;
            if offset == 0 || self.segment.is_none() {
                self.open_segment(self.count / length)?;
            }
            let (part, later) = rest.split_at(rest.len().min((length - offset) as usize));
            let bytes: Vec<u8> = part.iter().flat_map(|s| pcm(*s).to_le_bytes()).collect();
            if let Some(file) = &mut self.segment {
                file.write_all(&bytes)?;
            }
            self.count += part.len() as u64;
            rest = later;
        }
        Ok(())
    }

    fn open_segment(&mut self, number: u64) -> std::io::Result<()> {
        self.segment = Some(append(&self.path.join(format!("{number:06}.pcm")))?);
        for entry in std::fs::read_dir(&self.path)?.flatten() {
            let path = entry.path();
            if segment_number(&path).is_some_and(|old| old + KEEP_SEGMENTS <= number) {
                // Windows: сегмент открыт читателем - удалится в следующий раз
                let _ = std::fs::remove_file(path);
            }
        }
        Ok(())
    }

    /// Почему журнал перестал писаться.
    pub fn failure(&self) -> Option<&str> {
        self.error.as_deref()
    }

    /// Захват закончен: с ошибкой устройства или без неё.
    pub fn finish(self, error: Option<&str>) {
        // каталога уже может не быть: хозяин удалил журнал раньше, чем захват вышел
        if let Some(error) = error {
            let _ = write_whole(&self.path.join("error"), error, Access::Common);
        }
        let _ = File::create(self.path.join("end"));
    }
}

impl Outlet for Journal {
    fn write(&mut self, samples: &[f32]) -> bool {
        self.write_at(samples, now())
    }

    fn notice(&mut self, text: &str) {
        eprintln!("# внимание: {text}");
        let line = format!("внимание: {text}\n");
        let _ = append(&self.path.join("notes")).and_then(|mut f| f.write_all(line.as_bytes()));
    }
}

fn pcm(sample: f32) -> i16 {
    (sample.clamp(-1.0, 1.0) * 32767.0) as i16
}

fn append(path: &Path) -> std::io::Result<File> {
    OpenOptions::new().create(true).append(true).open(path)
}

fn segment_number(path: &Path) -> Option<u64> {
    if path.extension()? != "pcm" {
        return None;
    }
    path.file_stem()?.to_str()?.parse().ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(name: &str) -> PathBuf {
        let dir =
            std::env::temp_dir().join(format!("bormotograf-journal-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        dir
    }

    fn text(dir: &Path, file: &str) -> String {
        std::fs::read_to_string(dir.join(file)).unwrap()
    }

    #[test]
    fn sound_marks_and_info() {
        let dir = temp_dir("sound");
        let mut journal = Journal::create(&dir, "Гарнитура", 1000).unwrap();
        assert!(journal.write_at(&[0.5; 60], 10.06));
        assert!(journal.write_at(&[-2.0; 60], 10.12)); // до следующей отметки (100) не дошли
        assert!(journal.write_at(&[0.0; 60], 10.18));
        journal.notice("выход сменился");
        journal.finish(None);
        assert_eq!(text(&dir, "clock"), "60 10.0600\n180 10.1800\n");
        assert_eq!(text(&dir, "notes"), "внимание: выход сменился\n");
        let info: serde_json::Value = serde_json::from_str(&text(&dir, "info.json")).unwrap();
        assert_eq!(info["name"], "Гарнитура");
        assert_eq!(info["rate"], 1000);
        assert_eq!(info["pid"], std::process::id());
        let sound = std::fs::read(dir.join("000000.pcm")).unwrap();
        assert_eq!(sound.len(), 360);
        assert_eq!(i16::from_le_bytes([sound[0], sound[1]]), 16383);
        assert_eq!(i16::from_le_bytes([sound[120], sound[121]]), -32767); // громче предела - предел
        assert!(dir.join("end").exists() && !dir.join("error").exists());
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn old_segments_removed() {
        let dir = temp_dir("segments");
        let mut journal = Journal::create(&dir, "", 10).unwrap(); // сегмент - 600 отсчётов
        assert!(journal.write_at(&vec![0.1; 600 * 7 + 5], 1.0)); // один кусок - через сегменты
        let mut found: Vec<u64> = std::fs::read_dir(&dir)
            .unwrap()
            .filter_map(|e| segment_number(&e.unwrap().path()))
            .collect();
        found.sort_unstable();
        assert_eq!(found, vec![3, 4, 5, 6, 7]);
        let length = |n: u64| {
            std::fs::metadata(dir.join(format!("{n:06}.pcm")))
                .unwrap()
                .len()
        };
        assert_eq!((length(6), length(7)), (1200, 10));
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn failure_is_told() {
        let dir = temp_dir("failure");
        let mut journal = Journal::create(&dir, "", 10).unwrap();
        std::fs::remove_dir_all(&dir).unwrap();
        assert!(!journal.write(&[0.0; 5]));
        assert!(journal.failure().unwrap().contains("не пишется"));
        journal.finish(Some("устройство отказало")); // каталога нет - не падает и не создаёт его
        assert!(!dir.exists());

        let dir = temp_dir("error");
        let journal = Journal::create(&dir, "", 10).unwrap();
        journal.finish(Some("устройство отказало"));
        assert_eq!(text(&dir, "error"), "устройство отказало");
        assert!(dir.join("end").exists());
        std::fs::remove_dir_all(dir).unwrap();
    }
}
