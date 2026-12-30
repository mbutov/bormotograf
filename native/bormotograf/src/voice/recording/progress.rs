//! Ход расшифровки: строки для bormo, пока готовится ответ.

use std::io::Write;

use super::SAMPLES_PER_SECOND;
use crate::voice::exchange;

/// О ходе работы говорится раз в столько отсчётов записи: 10 с.
const STEP: usize = 160_000;

pub struct Progress<'a> {
    output: &'a mut dyn Write,
    told: usize,
    notes: Vec<String>,
}

impl<'a> Progress<'a> {
    pub fn new(output: &'a mut dyn Write) -> Self {
        Self {
            output,
            told: 0,
            notes: Vec::new(),
        }
    }

    /// Начался этап.
    pub fn stage(&mut self, what: &str) -> Result<(), String> {
        self.told = 0;
        self.line("stage", what)
    }

    /// Разобрано done отсчётов из total; 0 - сколько всего, неизвестно.
    pub fn part(&mut self, done: usize, total: usize) -> Result<(), String> {
        if done < self.told {
            self.told = 0;
        }
        if done < self.told + STEP {
            return Ok(());
        }
        self.told = done;
        let seconds = |samples: usize| samples as f64 / SAMPLES_PER_SECOND;
        self.line("part", &format!("{} {}", seconds(done), seconds(total)))
    }

    /// Предупреждение пользователю; одно и то же - один раз.
    pub fn note(&mut self, text: &str) -> Result<(), String> {
        if self.notes.iter().any(|told| told == text) {
            return Ok(());
        }
        self.notes.push(text.to_string());
        self.line("note", text)
    }

    fn line(&mut self, kind: &str, text: &str) -> Result<(), String> {
        let line = format!("{kind} {}\n", text.replace('\n', " "));
        exchange::write(&mut self.output, line.as_bytes())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lines_every_ten_seconds() {
        let mut output = Vec::new();
        let mut progress = Progress::new(&mut output);
        for done in (0..=STEP * 2).step_by(STEP / 4) {
            progress.part(done, STEP * 3).unwrap();
        }
        progress.part(STEP, 0).unwrap(); // следующая дорожка
        progress.stage("эхо").unwrap();
        progress.part(STEP + 8000, 0).unwrap();
        progress.note("файл\nоборван").unwrap();
        progress.note("файл\nоборван").unwrap();
        assert_eq!(
            String::from_utf8(output).unwrap(),
            "part 10 30\npart 20 30\npart 10 0\nstage эхо\npart 10.5 0\nnote файл оборван\n"
        );
    }
}
