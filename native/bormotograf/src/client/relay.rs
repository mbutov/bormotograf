//! Что из журнала фонового процесса показать пользователю: загрузку моделей и запрос macOS, без
//! ответа на который звук не начнётся (choose.rs, #255).
//!
//! Только это: ответ на `say` и так приходит после воспроизведения, и общее "процесс ещё работает"
//! появлялось бы на каждой длинной фразе.

use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::PathBuf;

use crate::terminal;
use crate::text::pattern;

const SHOWN: &str = r"^(скачиваю |\s+\d+ / \d+ МБ$|# Hugging Face недоступен|# .*в кэш Hugging Face|# эту модель уже скачивает|# macOS ждёт ответа на запрос)";

/// Строка, которую показать; из строки с ходом на месте - последнее состояние.
pub fn shown(line: &str) -> Option<&str> {
    let line = line.rsplit('\r').next().unwrap_or_default().trim_end();
    pattern::found(SHOWN, line).then_some(line)
}

/// Журнал с того места, где он кончался при создании.
pub struct Relay {
    path: PathBuf,
    position: u64,
}

impl Relay {
    pub fn new(path: PathBuf) -> Self {
        let position = std::fs::metadata(&path).map_or(0, |data| data.len());
        Self { path, position }
    }

    /// Показать новое в stderr.
    pub fn poll(&mut self) {
        for line in self.fresh().unwrap_or_default() {
            terminal::note(&line);
        }
    }

    fn fresh(&mut self) -> std::io::Result<Vec<String>> {
        let mut log = File::open(&self.path)?;
        // журнал обрезал запуск процесса: старое не показывать
        self.position = self.position.min(log.metadata()?.len());
        log.seek(SeekFrom::Start(self.position))?;
        let mut data = Vec::new();
        log.read_to_end(&mut data)?;
        let Some(end) = data.iter().rposition(|byte| *byte == b'\n') else {
            return Ok(Vec::new()); // строка ещё пишется
        };
        self.position += end as u64 + 1;
        let text = String::from_utf8_lossy(&data[..end]);
        Ok(text
            .split('\n')
            .filter_map(shown)
            .map(str::to_owned)
            .collect())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;
    use std::io::Write;

    #[test]
    fn only_download_lines() {
        let folder = temp_dir("relay");
        let path = folder.join("server.log");
        std::fs::write(&path, "скачиваю старое\n").unwrap();
        let mut relay = Relay::new(path.clone());
        let mut log = File::options().append(true).open(&path).unwrap();
        log.write_all(
            "# фоновый процесс 5, порт 7\nскачиваю модель\n  1 / 9 МБ\r  2 / 9 МБ\n  3 /"
                .as_bytes(),
        )
        .unwrap();
        assert_eq!(relay.fresh().unwrap(), ["скачиваю модель", "  2 / 9 МБ"]);
        log.write_all(" 9 МБ\n# hub: фраза\n".as_bytes()).unwrap();
        assert_eq!(relay.fresh().unwrap(), ["  3 / 9 МБ"]);
        std::fs::write(&path, "x\n").unwrap(); // обрезан: показанное не повторяется
        assert_eq!(relay.fresh().unwrap(), [""; 0]);
        std::fs::remove_dir_all(folder).unwrap();
        assert!(relay.fresh().is_err());
    }
}
