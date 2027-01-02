//! Подавитель эха и образец для него: звук выхода той же машины или голос агента.

use std::path::PathBuf;

use super::said::Said;
use super::{FRAME, RATE};
use crate::fake;
use crate::journal::reader::Reader;
use crate::stream::now;
use crate::voice::echo::Canceller;

/// Микрофон обрабатывается с этой задержкой: журнал выхода должен успеть дописаться.
const HOLD: usize = 3 * RATE / 10;
/// Выход не писал дольше - не ждать его.
const WAIT_S: f64 = 1.5;
/// Образец опоздал относительно часов микрофона больше - сдвинуть.
const LATE_S: f64 = 0.03;
/// Опережение образца терпеть до этого: подавитель его вычитает, а сдвиг сбивает.
const EARLY_S: f64 = 0.15;

enum Cleaner {
    Real(Box<Canceller>),
    /// Тесты: срезает на столько, во сколько раз.
    Weak(f32),
}

impl Cleaner {
    fn new(source: &Source) -> Self {
        let canceller = match (fake::canceller_db(), source) {
            (Some(db), _) => return Self::Weak(10_f32.powf(-db / 20.0)),
            (None, Source::Said) => Canceller::over_agent(),
            (None, Source::Out(_)) => Canceller::new(),
        };
        Self::Real(Box::new(canceller))
    }
}

/// Звук какого источника вычитать.
enum Source {
    Out(Reader),
    Said,
}

pub struct Subtraction {
    source: Source,
    cleaner: Cleaner,
    /// Время, на котором кончился прошлый кусок образца, и отсчёт журнала выхода.
    next: Option<(f64, Option<i64>)>,
}

impl Subtraction {
    /// Что вычитать теперь: звук выхода out, а если выход не слушается - недавний голос агента.
    /// Сменилось - подавитель заново.
    pub fn choose(current: Option<Self>, out: Option<&PathBuf>, is_said: bool) -> Option<Self> {
        if let Some(current) = current {
            let is_same = match &current.source {
                Source::Out(reader) => out.is_some_and(|out| out == reader.path()),
                Source::Said => out.is_none() && is_said,
            };
            if is_same {
                return Some(current);
            }
        }
        let source = match out {
            Some(path) => Source::Out(Reader::new(path, 0, RATE as u32)),
            None if is_said => Source::Said,
            None => return None,
        };
        Some(Self {
            cleaner: Cleaner::new(&source),
            source,
            next: None,
        })
    }

    /// Прочитать новые отметки часов выхода.
    pub fn refresh(&mut self) {
        if let Source::Out(out) = &mut self.source {
            out.refresh();
        }
    }

    /// Сколько из count последних прочитанных отсчётов микрофона уже можно отдать подавителю.
    ///
    /// Голос агента известен заранее. Звук выхода - не ближе HOLD к концу и только то, для чего
    /// выход уже записан: отставший захват выхода (перегрузка, ssh) дал бы подавителю тишину
    /// вместо образца, и эхо ушло бы фразой. Последний звук выхода старше WAIT_S - не ждать
    /// его: остановившийся захват выхода не держит микрофон. Отставание меряется по часам, а не
    /// по накопленному куску микрофона: поток микрофона, который сам отстал, читает сразу до
    /// секунды звука, и такой кусок не значит, что выход стоит.
    pub fn ready(&mut self, mic: &mut Reader, count: usize) -> usize {
        let Source::Out(out) = &mut self.source else {
            return count;
        };
        let held = count.saturating_sub(HOLD);
        if !out.opened() {
            return held;
        }
        let written = out.written().cast_signed();
        let written_t = out.time_of(written);
        if written_t < now() - WAIT_S {
            return held;
        }
        let factor = mic.factor() as i64;
        let first = mic.position().cast_signed() - count as i64 * factor;
        let covered = (mic.index_of(written_t) - first) / factor;
        held.min(usize::try_from(covered).unwrap_or(0))
    }

    /// Образец к куску микрофона, начавшемуся в момент t.
    ///
    /// Образец идёт сплошной лентой: кусок за куском без пропусков и повторов, иначе подавитель
    /// каждый раз заново ищет задержку и пропускает эхо. С часами микрофона он сверяется, но
    /// сдвигается, только если опоздал больше LATE_S или опередил больше EARLY_S. Опережение
    /// не страшно: подавитель вычитает эхо, пришедшее позже образца. А отметки часов журнала
    /// ставятся при записи и на загруженной машине опаздывают на десятки мс: пока их мало
    /// (первые секунды), оценка времени скачет, и сдвиг в обе стороны на каждый скачок сбивал
    /// подавитель как раз на эхе.
    pub fn reference(&mut self, said: &Said, t: f64, count: usize) -> Vec<f32> {
        let (start, index) = match self.next {
            Some((next, index)) if !is_drifted(next - t) => (next, index),
            _ => (t, None),
        };
        let end = start + count as f64 / RATE as f64;
        let out = match &mut self.source {
            Source::Out(out) => out,
            Source::Said => {
                self.next = Some((end, None));
                return said.sound(start, count);
            }
        };
        if !out.opened() {
            self.next = Some((end, None));
            return vec![0.0; count];
        }
        let (expected, factor) = (out.index_of(start), out.factor() as i64);
        let native = factor as f64 * RATE as f64;
        let from = index
            .filter(|index| !is_drifted((index - expected) as f64 / native))
            .unwrap_or(expected);
        self.next = Some((end, Some(from + count as i64 * factor)));
        out.samples(from, count)
    }

    /// Микрофон без образца.
    pub fn clean(&mut self, mic: &[f32], reference: &[f32]) -> Result<Vec<f32>, String> {
        match &mut self.cleaner {
            Cleaner::Real(canceller) => canceller.clean(mic, reference),
            Cleaner::Weak(left) => Ok(mic.iter().map(|x| x * *left).collect()),
        }
    }

    /// Образец - голос агента, а не звук выхода.
    pub fn is_said(&self) -> bool {
        matches!(self.source, Source::Said)
    }

    /// Звук выхода с момента t; None - вычитается голос агента.
    pub fn out(&mut self, t: f64, count: usize) -> Option<Vec<f32>> {
        match &mut self.source {
            Source::Out(out) => Some(out.window(t, count)),
            Source::Said => None,
        }
    }
}

/// Образец опережает нужное место на lead с (меньше нуля - опаздывает) настолько, что его
/// сдвинуть.
fn is_drifted(lead: f64) -> bool {
    !(-LATE_S..=EARLY_S).contains(&lead)
}

const _: () = assert!(FRAME.is_multiple_of(crate::voice::echo::FRAME));

#[cfg(test)]
mod tests {
    use std::path::Path;

    use super::*;
    use crate::disk::tests::temp_dir;
    use crate::journal::Journal;

    #[test]
    fn lead_tolerated_lag_not() {
        assert!(!is_drifted(0.1) && !is_drifted(-0.02));
        assert!(is_drifted(-0.05) && is_drifted(0.2));
    }

    #[test]
    fn source_changes_with_what_sounds() {
        let (first, second) = (PathBuf::from("out-1"), PathBuf::from("out-2"));
        assert!(Subtraction::choose(None, None, false).is_none());
        let mut said = Subtraction::choose(None, None, true).unwrap();
        assert!(said.is_said());
        said.next = Some((1.0, None));
        let said = Subtraction::choose(Some(said), None, true).unwrap();
        assert!(said.next.is_some()); // тот же
        let mut out = Subtraction::choose(Some(said), Some(&first), true).unwrap();
        assert!(!out.is_said() && out.next.is_none());
        out.next = Some((1.0, None));
        let out = Subtraction::choose(Some(out), Some(&second), true).unwrap();
        assert!(out.next.is_none()); // выход открылся заново: журнал другой (#134)
        assert!(Subtraction::choose(Some(out), None, false).is_none());
    }

    #[test]
    fn microphone_waits_for_output() {
        let dir = temp_dir("reference");
        let (mic_dir, out_dir) = (dir.join("mic"), dir.join("out"));
        let begin = now() - 2.0;
        let write = |path: &Path, seconds: f64| {
            let mut journal = Journal::create(path, "", RATE as u32).unwrap();
            for k in 1..=(seconds * 10.0) as usize {
                journal.write_at(&[0.1; RATE / 10], begin + k as f64 / 10.0);
            }
        };
        write(&mic_dir, 2.0);
        write(&out_dir, 1.0); // отстал на секунду
        let mut mic = Reader::new(&mic_dir, 0, RATE as u32);
        mic.refresh();
        assert_eq!(mic.read(2 * RATE).len(), 2 * RATE);
        let mut out = Subtraction::choose(None, Some(&out_dir), false).unwrap();
        out.refresh();
        let ready = out.ready(&mut mic, 2 * RATE);
        assert!(ready.abs_diff(RATE) <= 2, "{ready}");
        let reference = out.reference(&Said::default(), begin + 0.5, RATE);
        assert!(reference[RATE / 4] > 0.09 && reference[RATE - 100] == 0.0);
        write(&dir.join("late"), 0.2); // молчит дольше WAIT_S: не ждать
        let mut late = Subtraction::choose(None, Some(&dir.join("late")), false).unwrap();
        late.refresh();
        assert_eq!(late.ready(&mut mic, 2 * RATE), 2 * RATE - HOLD);
        std::fs::remove_dir_all(dir).unwrap();
    }
}
