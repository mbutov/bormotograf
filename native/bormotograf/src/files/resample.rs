//! Пересчёт частоты потока моно: rubato, синхронный FFT (частоты постоянны).

use rubato::audioadapter_buffers::direct::InterleavedSlice;
use rubato::{Fft, FixedSync, Indexing, Resampler as _};

/// Кусок входа, который FFT-ресемплер берёт за раз.
const CHUNK_FRAMES: usize = 1024;

/// Куда уходит пересчитанный звук.
pub type Sink<'a> = dyn FnMut(&[f32]) -> std::io::Result<()> + 'a;

/// Пересчёт частоты звука, который приходит кусками.
///
/// Задержка ресемплера отрезается в начале, хвост дополняется до длины
/// вход * (выход / вход): звук не сдвигается и не теряет конец.
pub struct Resampler {
    fft: Option<Fft<f32>>,
    ratio: f64,
    pending: Vec<f32>,
    output: Vec<f32>,
    delay_left: usize,
    frames_in: u64,
    frames_out: u64,
    finishing: bool,
}

impl Resampler {
    /// Ресемплер с частоты `from` на `to`; одинаковые частоты - звук без изменений.
    pub fn new(from: u32, to: u32) -> Result<Self, String> {
        let fft = if from == to {
            None
        } else {
            Some(
                Fft::new(
                    from as usize,
                    to as usize,
                    CHUNK_FRAMES,
                    1,
                    FixedSync::Input,
                )
                .map_err(|e| format!("пересчёт частоты {from} -> {to}: {e}"))?,
            )
        };
        let delay_left = fft.as_ref().map_or(0, |f| f.output_delay());
        let output = vec![0.0; fft.as_ref().map_or(0, |f| f.output_frames_max())];
        Ok(Self {
            fft,
            ratio: f64::from(to) / f64::from(from),
            pending: Vec::with_capacity(2 * CHUNK_FRAMES),
            output,
            delay_left,
            frames_in: 0,
            frames_out: 0,
            finishing: false,
        })
    }

    /// Добавить кусок звука; готовое - в `sink`.
    pub fn push(&mut self, samples: &[f32], sink: &mut Sink) -> std::io::Result<()> {
        self.frames_in += samples.len() as u64;
        if self.fft.is_none() {
            self.frames_out += samples.len() as u64;
            return sink(samples);
        }
        self.pending.extend_from_slice(samples);
        while self.pending.len() >= self.input_frames_next() {
            self.process(None, sink)?;
        }
        Ok(())
    }

    /// Звук кончился: дописать остаток.
    pub fn finish(&mut self, sink: &mut Sink) -> std::io::Result<()> {
        if self.fft.is_none() {
            return Ok(());
        }
        self.finishing = true;
        let expected = (self.frames_in as f64 * self.ratio).ceil() as u64;
        while self.frames_out < expected {
            let partial = self.pending.len().min(self.input_frames_next());
            self.process(Some(partial), sink)?;
        }
        Ok(())
    }

    /// Сколько отсчётов отдано.
    pub fn frames_out(&self) -> u64 {
        self.frames_out
    }

    fn input_frames_next(&self) -> usize {
        self.fft.as_ref().map_or(1, |f| f.input_frames_next())
    }

    /// Один кусок через ресемплер; `partial` - сколько настоящих отсчётов в
    /// неполном последнем куске (остальное - тишина).
    fn process(&mut self, partial: Option<usize>, sink: &mut Sink) -> std::io::Result<()> {
        let Some(fft) = self.fft.as_mut() else {
            return Ok(());
        };
        let need = fft.input_frames_next();
        let available = partial.unwrap_or(need);
        let padded: Vec<f32>;
        let input: &[f32] = if self.pending.len() >= need {
            &self.pending[..need]
        } else {
            padded = [&self.pending[..], &vec![0.0; need - self.pending.len()][..]].concat();
            &padded
        };
        let input = InterleavedSlice::new(input, 1, need).map_err(std::io::Error::other)?;
        let capacity = self.output.len();
        let mut output = InterleavedSlice::new_mut(&mut self.output, 1, capacity)
            .map_err(std::io::Error::other)?;
        let mut indexing = Indexing::new();
        indexing.partial_len = partial;
        let (_, produced) = fft
            .process_into_buffer(&input, &mut output, Some(&indexing))
            .map_err(std::io::Error::other)?;
        self.pending.drain(..available.min(self.pending.len()));
        let skip = self.delay_left.min(produced);
        self.delay_left -= skip;
        self.emit(skip, produced, sink)
    }

    /// Отдать output[skip..produced], не дальше ожидаемой длины при дописывании хвоста.
    fn emit(&mut self, skip: usize, produced: usize, sink: &mut Sink) -> std::io::Result<()> {
        let mut end = produced;
        if self.finishing {
            let expected = (self.frames_in as f64 * self.ratio).ceil() as u64;
            let room = expected.saturating_sub(self.frames_out) as usize;
            end = end.min(skip + room);
        }
        if end <= skip {
            return Ok(());
        }
        self.frames_out += (end - skip) as u64;
        sink(&self.output[skip..end])
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn resample(input: &[f32], from: u32, to: u32, piece: usize) -> Vec<f32> {
        let mut resampler = Resampler::new(from, to).unwrap();
        let mut out = Vec::new();
        let mut sink = |s: &[f32]| {
            out.extend_from_slice(s);
            Ok(())
        };
        for chunk in input.chunks(piece) {
            resampler.push(chunk, &mut sink).unwrap();
        }
        resampler.finish(&mut sink).unwrap();
        out
    }

    fn tone(rate: u32, seconds: f32) -> Vec<f32> {
        let n = (rate as f32 * seconds) as usize;
        (0..n)
            .map(|i| (i as f32 * 440.0 * std::f32::consts::TAU / rate as f32).sin() * 0.5)
            .collect()
    }

    #[test]
    fn length_follows_ratio() {
        for (from, piece) in [(48000, 960), (44100, 4096), (8000, 333), (22050, 1)] {
            let out = resample(&tone(from, 1.3), from, 16000, piece);
            let expected = (tone(from, 1.3).len() as f64 * 16000.0 / from as f64).ceil() as usize;
            assert_eq!(out.len(), expected, "{from}");
        }
    }

    #[test]
    fn no_shift() {
        // щелчок в 0.5 с должен остаться в 0.5 с
        let mut input = vec![0.0; 48000];
        input[24000] = 1.0;
        let out = resample(&input, 48000, 16000, 1000);
        let peak = out
            .iter()
            .enumerate()
            .max_by(|a, b| a.1.abs().total_cmp(&b.1.abs()))
            .unwrap()
            .0;
        assert!((peak as i64 - 8000).abs() <= 1, "пик на {peak}");
    }

    #[test]
    fn same_rate_passes_through() {
        let input = tone(16000, 0.1);
        assert_eq!(resample(&input, 16000, 16000, 100), input);
    }

    #[test]
    fn short_input() {
        assert_eq!(resample(&[0.1; 10], 48000, 16000, 10).len(), 4);
        assert!(resample(&[], 48000, 16000, 10).is_empty());
    }
}
