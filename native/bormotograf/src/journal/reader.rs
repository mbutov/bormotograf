//! Чтение журнала звука: отсчёты и их время по часам, общим для всех источников.
//!
//! То же для записи звонка (`bormo record`) - src/bormotograf/system/journal.py.

use std::collections::VecDeque;
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

use super::{KEEP_SEGMENTS, MARKS_PER_S, SEGMENT_S, segment_number};
use crate::stream::now;

/// По стольким отметкам рядом усредняются часы журнала.
const MARKS_FIT: usize = 40;
const MARKS_KEPT: usize = (KEEP_SEGMENTS * SEGMENT_S * MARKS_PER_S) as usize + MARKS_FIT;
const TAPS: usize = 63;

/// Частота журнала и во сколько раз она выше нужной читателю.
#[derive(Clone, Copy)]
struct Format {
    rate: u32,
    factor: usize,
    /// Отсчётов в сегменте.
    segment: u64,
}

/// Читатель журнала одного источника. Номера отсчётов - в частоте журнала, звук - в частоте rate.
pub struct Reader {
    path: PathBuf,
    rate: u32,
    /// Следующий отсчёт журнала.
    position: u64,
    /// None - захват ещё не записал info.json: устройство не открыто.
    format: Option<Format>,
    down: Downsampler,
    /// Отметки часов: (отсчёт, время).
    marks: VecDeque<(i64, f64)>,
    clock_offset: u64,
}

impl Reader {
    pub fn new(path: &Path, position: u64, rate: u32) -> Self {
        Self {
            path: path.to_owned(),
            rate,
            position,
            format: None,
            down: Downsampler::new(1),
            marks: VecDeque::new(),
            clock_offset: 0,
        }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn position(&self) -> u64 {
        self.position
    }

    /// Захват пишет журнал, частота известна.
    pub fn opened(&mut self) -> bool {
        self.format().is_some()
    }

    /// Отсчётов журнала на отсчёт читателя.
    pub fn factor(&mut self) -> usize {
        self.format().map_or(1, |format| format.factor)
    }

    fn format(&mut self) -> Option<Format> {
        if self.format.is_none() {
            let text = std::fs::read_to_string(self.path.join("info.json")).ok()?;
            let info: serde_json::Value = serde_json::from_str(&text).ok()?;
            let rate = u32::try_from(info["rate"].as_u64()?).ok()?;
            let factor = (rate / self.rate).max(1) as usize;
            self.down = Downsampler::new(factor);
            self.format = Some(Format {
                rate,
                factor,
                segment: SEGMENT_S * u64::from(rate),
            });
        }
        self.format
    }

    /// Прочитать новые отметки часов: ими пользуются time_of и index_of.
    pub fn refresh(&mut self) {
        let mut text = Vec::new();
        let found = File::open(self.path.join("clock")).and_then(|mut file| {
            file.seek(SeekFrom::Start(self.clock_offset))?;
            file.read_to_end(&mut text)
        });
        // неполная последняя строка - в следующий раз
        let Some(end) = text.iter().rposition(|b| *b == b'\n') else {
            return;
        };
        if found.is_err() {
            return;
        }
        for line in String::from_utf8_lossy(&text[..=end]).lines() {
            let mark = line.split_once(' ');
            if let Some((Ok(index), Ok(t))) = mark.map(|(i, t)| (i.parse(), t.parse())) {
                self.marks.push_back((index, t));
            }
        }
        self.clock_offset += end as u64 + 1;
        let extra = self.marks.len().saturating_sub(MARKS_KEPT);
        self.marks.drain(..extra);
    }

    /// Смещение часов журнала: время отсчёта i - смещение + i / частота.
    ///
    /// Отметки пишутся в момент записи куска и дрожат на 10-20 мс. По одной ближайшей отметке
    /// время скачет при переходе к следующей, а подавителю эха нужен ровный образец: смещение -
    /// медиана по MARKS_FIT отметкам рядом с at. Медиана, а не среднее: устройство в Windows
    /// отдаёт первый кадр и замолкает почти на секунду, пока запускается, - одна такая отметка
    /// сдвигала бы время на десятые доли секунды, пока не уйдёт из окна.
    ///
    /// Отметка не бывает раньше звука, только позже. Если у более поздней отметки смещение
    /// меньше, прежняя опоздала, и её смещение - то меньшее. Так захват, замерший и догоняющий
    /// пачкой кадров (#204), не сдвигает время в первые секунды, пока ровных отметок меньше
    /// половины окна.
    fn offset(&self, at: usize, rate: f64) -> f64 {
        let half = MARKS_FIT / 2;
        let near = at.saturating_sub(half)..(at + half).min(self.marks.len());
        let mut least = f64::INFINITY;
        let mut offsets: Vec<f64> = self
            .marks
            .range(near)
            .rev()
            .map(|(i, t)| {
                least = least.min(t - *i as f64 / rate);
                least
            })
            .collect();
        offsets.sort_by(f64::total_cmp);
        let mid = offsets.len() / 2;
        if offsets.len().is_multiple_of(2) {
            f64::midpoint(offsets[mid - 1], offsets[mid])
        } else {
            offsets[mid]
        }
    }

    /// Время отсчёта журнала по часам; отметок ещё нет - сейчас.
    pub fn time_of(&mut self, index: i64) -> f64 {
        match self.format() {
            Some(Format { rate, .. }) if !self.marks.is_empty() => {
                let at = self.marks.partition_point(|mark| mark.0 < index);
                self.offset(at, f64::from(rate)) + index as f64 / f64::from(rate)
            }
            _ => now(),
        }
    }

    /// Отсчёт журнала, записанный в момент t: может быть до начала или после конца.
    pub fn index_of(&mut self, t: f64) -> i64 {
        match self.format() {
            Some(Format { rate, .. }) if !self.marks.is_empty() => {
                let at = self.marks.partition_point(|mark| mark.1 < t);
                ((t - self.offset(at, f64::from(rate))) * f64::from(rate)).round() as i64
            }
            _ => 0,
        }
    }

    /// Новые отсчёты после позиции, не больше max; пусто - новых нет.
    pub fn read(&mut self, max: usize) -> Vec<f32> {
        let Some(format) = self.format() else {
            return Vec::new();
        };
        let mut sound = Vec::new();
        let mut need = (max * format.factor) as u64;
        while need > 0 {
            let (segment, offset) = (
                self.position / format.segment,
                self.position % format.segment,
            );
            let Ok(part) = read_part(
                &self.path.join(format!("{segment:06}.pcm")),
                offset,
                need.min(format.segment - offset),
            ) else {
                // отстали дольше, чем хранится, - догнать
                match self.oldest_segment() {
                    Some(oldest) if oldest > segment => {
                        self.position = oldest * format.segment;
                        continue;
                    }
                    _ => break,
                }
            };
            let count = part.len() as u64;
            sound.extend(part);
            self.position += count;
            need -= count;
            if count == 0 || offset + count < format.segment {
                break;
            }
        }
        self.down.push(&sound)
    }

    /// Звук с отсчёта журнала first, count отсчётов читателя; тишина там, где журнала нет.
    pub fn samples(&mut self, first: i64, count: usize) -> Vec<f32> {
        let mut out = vec![0.0; count];
        let Some(format) = self.format() else {
            return out;
        };
        let factor = format.factor as i64;
        // окно начинается раньше журнала или в уже удалённом сегменте - там тишина, а не звук,
        // к которому перескочило бы чтение
        let origin = (self.oldest_segment().unwrap_or(0) * format.segment) as i64;
        let lead = ((origin - first).max(0) + factor - 1) / factor;
        let Some(audible) = usize::try_from(lead).ok().and_then(|at| out.get_mut(at..)) else {
            return out;
        };
        // фильтру нужно немного звука до начала
        let begin = (first - TAPS as i64).max(origin);
        let skip = ((first + lead * factor - begin) / factor) as usize;
        let mut reader = Self::new(&self.path, begin.unsigned_abs(), self.rate);
        let sound = reader.read(skip + audible.len() + 1);
        let sound = sound.get(skip..).unwrap_or_default();
        audible.iter_mut().zip(sound).for_each(|(o, s)| *o = *s);
        out
    }

    /// Звук с момента t, count отсчётов читателя; тишина там, где журнала нет.
    pub fn window(&mut self, t: f64, count: usize) -> Vec<f32> {
        if self.marks.is_empty() {
            return vec![0.0; count];
        }
        let first = self.index_of(t);
        self.samples(first, count)
    }

    /// Сколько отсчётов журнала уже записано.
    pub fn written(&mut self) -> u64 {
        let (Some(format), Some(newest)) = (self.format(), self.segments().max()) else {
            return 0;
        };
        let file = self.path.join(format!("{newest:06}.pcm"));
        let bytes = std::fs::metadata(file).map_or(0, |meta| meta.len());
        newest * format.segment + bytes / 2
    }

    fn oldest_segment(&self) -> Option<u64> {
        self.segments().min()
    }

    fn segments(&self) -> impl Iterator<Item = u64> {
        let entries = std::fs::read_dir(&self.path).into_iter().flatten();
        entries
            .flatten()
            .filter_map(|entry| segment_number(&entry.path()))
    }
}

/// Не больше count отсчётов сегмента с места offset.
fn read_part(path: &Path, offset: u64, count: u64) -> std::io::Result<Vec<f32>> {
    let mut file = File::open(path)?;
    file.seek(SeekFrom::Start(offset * 2))?;
    let mut bytes = Vec::new();
    file.take(count * 2).read_to_end(&mut bytes)?;
    let (whole, _) = bytes.as_chunks::<2>();
    Ok(whole
        .iter()
        .map(|x| f32::from(i16::from_le_bytes(*x)) / 32768.0)
        .collect())
}

/// Понижение частоты в целое число раз: фильтр против наложения и каждый factor-й отсчёт.
/// Поток режется на куски как угодно, результат тот же.
struct Downsampler {
    factor: usize,
    filter: Vec<f32>,
    /// Последние TAPS - 1 отсчётов и новые за ними.
    tail: Vec<f32>,
    /// Через сколько отсчётов следующий отсчёт результата.
    wait: usize,
}

impl Downsampler {
    fn new(factor: usize) -> Self {
        use std::f64::consts::PI;
        let cutoff = 0.45 / factor as f64; // чуть ниже новой половины частоты
        let filter: Vec<f64> = (0..TAPS)
            .map(|i| {
                let n = i as f64 - (TAPS - 1) as f64 / 2.0;
                let x = 2.0 * PI * cutoff * n;
                let sinc = if n == 0.0 { 1.0 } else { x.sin() / x };
                sinc * (0.54 - 0.46 * (2.0 * PI * i as f64 / (TAPS - 1) as f64).cos())
            })
            .collect();
        let sum: f64 = filter.iter().sum();
        Self {
            factor,
            filter: filter.iter().map(|h| (h / sum) as f32).collect(),
            tail: vec![0.0; TAPS - 1],
            wait: 0,
        }
    }

    fn push(&mut self, sound: &[f32]) -> Vec<f32> {
        if self.factor == 1 {
            return sound.to_vec();
        }
        self.tail.extend_from_slice(sound);
        let out: Vec<f32> = self
            .tail
            .windows(TAPS)
            .skip(self.wait)
            .step_by(self.factor)
            .map(|window| window.iter().zip(&self.filter).map(|(x, h)| x * h).sum())
            .collect();
        self.wait = (self.wait + out.len() * self.factor).saturating_sub(sound.len());
        self.tail.drain(..sound.len());
        out
    }
}

#[cfg(test)]
mod tests {
    use super::super::Journal;
    use super::*;
    use crate::disk::tests::temp_dir;

    const RATE: u32 = 16000;
    const FRAME: usize = 480;
    const FRAME_S: f64 = 0.03;
    const T0: f64 = 1_000_000.0;

    fn tone(rate: u32, hz: f64, count: usize) -> Vec<f32> {
        let step = 2.0 * std::f64::consts::PI * hz / f64::from(rate);
        (0..count)
            .map(|i| (i as f64 * step).sin() as f32 * 0.5)
            .collect()
    }

    fn peak(sound: &[f32]) -> f32 {
        sound.iter().fold(0.0, |peak, x| peak.max(x.abs()))
    }

    #[test]
    fn marks_with_any_line_ends() {
        let dir = temp_dir("line-ends");
        std::fs::write(dir.join("info.json"), r#"{"rate": 16000}"#).unwrap();
        std::fs::write(dir.join("clock"), "16000 101.0\r\n").unwrap();
        let mut reader = Reader::new(&dir, 0, 16000);
        reader.refresh();
        assert_eq!(reader.time_of(0), 100.0);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn pieces_do_not_change_downsampling() {
        let sound = tone(48000, 1000.0, 48000);
        let whole = Downsampler::new(3).push(&sound);
        let mut down = Downsampler::new(3);
        let mut parts = Vec::new();
        for range in [
            0..1000,
            1000..1001,
            1001..1002,
            1002..1002,
            1002..30000,
            30000..48000,
        ] {
            parts.extend(down.push(&sound[range]));
        }
        assert_eq!(whole.len(), 16000);
        assert_eq!(parts, whole);
        assert!(peak(&whole[100..]) > 0.45); // 1 кГц проходит
        let high = Downsampler::new(3).push(&tone(48000, 12000.0, 48000));
        assert!(peak(&high[100..]) < 0.05); // 12 кГц выше новой половины - не наложится
    }

    #[test]
    fn sound_and_time() {
        let dir = temp_dir("reader-sound");
        let mut journal = Journal::create(&dir, "", RATE).unwrap();
        let sound = tone(RATE, 5.0, FRAME * 60);
        for (k, frame) in sound.chunks(FRAME).enumerate() {
            journal.write_at(frame, T0 + (k + 1) as f64 * FRAME_S);
        }
        let mut reader = Reader::new(&dir, 0, RATE);
        let read = reader.read(10 * RATE as usize);
        assert_eq!(read.len(), sound.len());
        assert!(read.iter().zip(&sound).all(|(a, b)| (a - b).abs() < 1e-3));
        assert_eq!(reader.position(), sound.len() as u64);
        assert_eq!(reader.written(), sound.len() as u64);
        reader.refresh();
        assert!((reader.time_of(0) - T0).abs() < 0.001);
        assert!((reader.index_of(T0 + 1.0) - 16000).abs() <= 2);
        assert_eq!(reader.window(T0 - 5.0, 1600), [0.0; 1600]); // до начала - тишина
        let part = reader.window(T0 - 0.1, 3200);
        assert_eq!(peak(&part[..1590]), 0.0);
        assert!((part[3199] - sound[1599]).abs() < 0.01);
        std::fs::remove_dir_all(dir).unwrap();
    }

    /// Кадры по 30 мс, k-й записан в момент written(k); время проверяется по ходу записи.
    fn time_is_even(name: &str, frames: usize, begin: f64, written: impl Fn(usize) -> Option<f64>) {
        let dir = temp_dir(name);
        let mut journal = Journal::create(&dir, "", RATE).unwrap();
        let mut reader = Reader::new(&dir, 0, RATE);
        for k in 0..frames {
            let end = (k + 1) as f64 * FRAME_S;
            let late = written(k);
            journal.write_at(&[0.0; FRAME], begin + late.map_or(end, |late| end + late));
            reader.refresh();
            if k >= 30 {
                let t = reader.time_of(((k + 1) * FRAME) as i64);
                assert!((t - begin - end).abs() < 0.01, "{name}, кадр {k}: {t}");
            }
        }
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn late_marks_do_not_move_time() {
        // Windows: первый кадр - и почти секунда тишины, дальше ровно
        time_is_even("reader-stall", 400, T0, |k| (k == 0).then_some(-0.9));
        // загруженная машина: каждый пятый кадр пишется на 80 мс позже (#98)
        time_is_even("reader-late", 100, T0, |k| (k % 5 == 4).then_some(0.08));
        // захват замер на 0,6 с после первого кадра и догнал пачкой (#204)
        time_is_even("reader-burst", 100, T0, |k| {
            (1..21).contains(&k).then_some(0.6 - k as f64 * FRAME_S)
        });
    }

    #[test]
    fn deleted_segment_is_silence() {
        let dir = temp_dir("reader-old");
        let rate = 100; // сегмент - 6000 отсчётов
        let mut journal = Journal::create(&dir, "", rate).unwrap();
        for minute in 0..8_u8 {
            journal.write_at(&[f32::from(minute + 1) / 10.0; 6000], T0);
        }
        let mut reader = Reader::new(&dir, 0, rate);
        let oldest = 3 * 6000;
        assert_eq!(reader.samples(0, 100), [0.0; 100]);
        let edge = reader.samples(oldest - 50, 100); // через границу: тишина, затем звук
        assert_eq!(peak(&edge[..50]), 0.0);
        assert!((edge[50] - 0.4).abs() < 0.001 && (edge[99] - 0.4).abs() < 0.001);
        assert!((reader.read(1)[0] - 0.4).abs() < 0.001); // отставший догоняет
        assert_eq!(reader.position(), oldest.unsigned_abs() + 1);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn no_journal_yet() {
        let mut reader = Reader::new(Path::new("нет-такого-журнала"), 0, RATE);
        reader.refresh();
        assert!(!reader.opened() && reader.read(100).is_empty());
        assert_eq!(reader.samples(0, 10), [0.0; 10]);
        assert_eq!(reader.window(T0, 10), [0.0; 10]);
        assert_eq!(reader.written(), 0);
    }
}
