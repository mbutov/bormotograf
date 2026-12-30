//! Ход расшифровки в stderr: долгая запись не должна казаться зависшей.
//!
//! Этапы - строками `# этап`. В терминале под этапом - сколько записи разобрано: эта строка
//! обновляется на месте и стирается, когда этап кончился. Агенту и в файл - только этапы.

use std::io::{IsTerminal, Stderr, Write};

use crate::files;

pub struct Report<W: Write = Stderr> {
    out: W,
    is_terminal: bool,
    /// Знаков в строке о ходе работы, которая сейчас на экране.
    shown: usize,
}

impl Report {
    pub fn new() -> Self {
        let out = std::io::stderr();
        let is_terminal = out.is_terminal();
        Self::to(out, is_terminal)
    }
}

impl<W: Write> Report<W> {
    fn to(out: W, is_terminal: bool) -> Self {
        Self {
            out,
            is_terminal,
            shown: 0,
        }
    }

    /// Начался этап; то же - предупреждение.
    pub fn stage(&mut self, text: &str) {
        self.clear();
        self.write(&format!("# {text}\n"));
    }

    /// Разобрано done секунд записи из total; 0 - сколько всего, неизвестно.
    pub fn part(&mut self, done: f64, total: f64) {
        if !self.is_terminal {
            return;
        }
        let mut text = format!("#   {}", files::clock(done as u64));
        if total > 0.0 {
            let percent = (100.0 * done / total).min(100.0) as u64;
            text += &format!(" из {} ({percent}%)", files::clock(total as u64));
        }
        let length = text.chars().count();
        self.write(&format!("\r{text:<width$}", width = self.shown));
        self.shown = length;
    }

    /// Стереть строку о ходе работы.
    pub fn clear(&mut self) {
        if self.shown > 0 {
            self.write(&format!("\r{:width$}\r", "", width = self.shown));
            self.shown = 0;
        }
    }

    fn write(&mut self, text: &str) {
        let written = self.out.write_all(text.as_bytes());
        let _ = written.and_then(|()| self.out.flush()); // читатель stderr мог его закрыть
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn told(is_terminal: bool, tell: impl Fn(&mut Report<&mut Vec<u8>>)) -> String {
        let mut out = Vec::new();
        tell(&mut Report::to(&mut out, is_terminal));
        String::from_utf8(out).unwrap()
    }

    #[test]
    fn terminal_updates_in_place() {
        let text = told(true, |report| {
            report.stage("распознавание: 00:10:00 записи");
            report.part(60.0, 600.0);
            report.part(300.0, 600.0);
            report.stage("подавление эха");
        });
        let line = "#   00:05:00 из 00:10:00 (50%)";
        let blank = " ".repeat(line.chars().count());
        assert_eq!(
            text,
            format!(
                "# распознавание: 00:10:00 записи\n\r#   00:01:00 из 00:10:00 (10%)\r{line}\r{blank}\r\
                 # подавление эха\n"
            )
        );
    }

    #[test]
    fn only_stages_without_terminal() {
        let text = told(false, |report| {
            report.stage("чтение a.mp3");
            report.part(300.0, 600.0);
            report.clear();
        });
        assert_eq!(text, "# чтение a.mp3\n");
    }

    #[test]
    fn shorter_line_covers_previous() {
        let text = told(true, |report| {
            report.part(60.0, 60.0);
            report.part(60.0, 0.0);
        });
        let blank = " ".repeat(" из 00:01:00 (100%)".chars().count());
        assert!(
            text.ends_with(&format!("\r#   00:01:00{blank}")),
            "{text:?}"
        );
    }
}
