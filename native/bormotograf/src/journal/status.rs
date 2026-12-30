//! Что захват сообщает о себе в журнале: открылось ли устройство, его имя, сообщения и ошибка.

use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

pub struct Status {
    path: PathBuf,
    /// Столько байтов `notes` уже отдано.
    noted: u64,
}

impl Status {
    /// Журнал path; сообщения, записанные раньше, прежний читатель уже получил.
    pub fn new(path: &Path) -> Self {
        let noted = std::fs::metadata(path.join("notes")).map_or(0, |notes| notes.len());
        Self {
            path: path.to_owned(),
            noted,
        }
    }

    /// Журнал path своего захвата: важны и сообщения, записанные при открытии устройства.
    pub fn from_start(path: &Path) -> Self {
        Self {
            path: path.to_owned(),
            noted: 0,
        }
    }

    /// Первый кадр записан: устройство открылось.
    pub fn is_started(&self) -> bool {
        std::fs::metadata(self.path.join("clock")).is_ok_and(|clock| clock.len() > 0)
    }

    pub fn device(&self) -> Option<String> {
        let text = std::fs::read_to_string(self.path.join("info.json")).ok()?;
        let info: serde_json::Value = serde_json::from_str(&text).ok()?;
        let name = info["name"].as_str().filter(|name| !name.is_empty());
        name.map(str::to_owned)
    }

    /// Почему захват прервался.
    pub fn error(&self) -> Option<String> {
        std::fs::read_to_string(self.path.join("error")).ok()
    }

    /// Новые сообщения пользователю.
    pub fn notes(&mut self) -> Vec<String> {
        let mut text = Vec::new();
        let read = File::open(self.path.join("notes")).and_then(|mut file| {
            file.seek(SeekFrom::Start(self.noted))?;
            file.read_to_end(&mut text)
        });
        // последняя строка может ещё писаться
        let end = text.iter().rposition(|byte| *byte == b'\n');
        let (Ok(_), Some(end)) = (read, end) else {
            return Vec::new();
        };
        self.noted += end as u64 + 1;
        let text = String::from_utf8_lossy(&text[..end]);
        text.split('\n').map(str::to_owned).collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;
    use crate::journal::Journal;
    use crate::stream::Outlet;

    #[test]
    fn capture_seen_from_outside() {
        let dir = temp_dir("status");
        let journal = dir.join("mic");
        assert!(!Status::new(&journal).is_started());
        let mut writer = Journal::create(&journal, "Гарнитура", 1000).unwrap();
        writer.notice("старое");
        let mut status = Status::new(&journal);
        assert_eq!(status.device().as_deref(), Some("Гарнитура"));
        assert!(!status.is_started() && status.notes().is_empty());
        assert!(writer.write(&[0.0; 10]));
        writer.notice("выход сменился");
        writer.notice("микрофон отключён");
        assert!(status.is_started());
        let notes = ["внимание: выход сменился", "внимание: микрофон отключён"];
        assert_eq!(status.notes(), notes); // каждое - один раз
        assert!(status.notes().is_empty());
        assert_eq!(status.error(), None);
        writer.finish(Some("устройство отказало"));
        assert_eq!(status.error().as_deref(), Some("устройство отказало"));
        let mut own = Status::from_start(&journal);
        assert_eq!(own.notes()[0], "внимание: старое"); // записано раньше, чем стали читать
        std::fs::remove_dir_all(dir).unwrap();
    }
}
