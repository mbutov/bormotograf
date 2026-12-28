//! Общее для захвата: звук в stdout, конец работы по закрытию stdin, смена частоты.

use std::io::{Read, Write};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

/// Источник молчит дольше - в stdout идут нули: поток непрерывный, как у микрофона
/// (process tap в macOS не вызывает IOProc, пока ни одна программа не играет).
const GAP_S: f64 = 0.1;

/// Хозяин пропал - через столько секунд выйти, даже если основной поток занят
/// (ждёт ответа на запрос разрешения macOS и т.п.): помощник не остаётся без хозяина.
const ORPHAN_EXIT_S: u64 = 2;

/// Флаг "хозяин пропал": stdin закрыт (EOF или ошибка чтения).
pub fn watch_stdin() -> Arc<AtomicBool> {
    let closed = Arc::new(AtomicBool::new(false));
    let flag = closed.clone();
    std::thread::spawn(move || {
        let mut sink = [0u8; 256];
        let mut stdin = std::io::stdin().lock();
        while matches!(stdin.read(&mut sink), Ok(n) if n > 0) {}
        flag.store(true, Ordering::SeqCst);
        std::thread::sleep(Duration::from_secs(ORPHAN_EXIT_S));
        // основной поток не закончил сам - выйти; tap и составное устройство система
        // разбирает вместе с процессом (они частные)
        std::process::exit(0);
    });
    closed
}

/// Линейная смена частоты для речи: 44.1 кГц устройства -> 48 кГц журнала и т.п.
pub struct Resampler {
    step: f64,
    pos: f64,
    last: f32,
}

impl Resampler {
    pub fn new(from: f64, to: f64) -> Self {
        Self {
            step: from / to,
            pos: 1.0,
            last: 0.0,
        }
    }

    /// Отсчёты input с частотой from - в out с частотой to.
    pub fn process(&mut self, input: &[f32], out: &mut Vec<f32>) {
        if input.is_empty() {
            return;
        }
        if self.step == 1.0 {
            out.extend_from_slice(input);
            return;
        }
        // отсчёты [last, input...]: позиция 0 - последний отсчёт прошлого куска
        let n = input.len() as f64;
        while self.pos < n {
            let i = self.pos as usize;
            let a = if i == 0 { self.last } else { input[i - 1] };
            let b = input[i];
            let t = (self.pos - i as f64) as f32;
            out.push(a + (b - a) * t);
            self.pos += self.step;
        }
        self.pos -= n;
        self.last = input[input.len() - 1];
    }
}

/// Сколько нулей дописать в тишине: источник молчит дольше GAP_S (quiet_s) и выдача отстала от
/// часов больше чем на GAP_S - догнать до GAP_S / 2. Без молчания - ничего: часы устройства идут
/// чуть медленнее системных, и отставание по одним часам вставляло бы нули посреди звука (#152).
fn silence_due(emitted: u64, elapsed_s: f64, rate: f64, quiet_s: f64) -> u64 {
    if quiet_s < GAP_S {
        return 0;
    }
    let due = (elapsed_s * rate) as u64;
    let gap = (GAP_S * rate) as u64;
    if due > emitted + gap {
        due - emitted - gap / 2
    } else {
        0
    }
}

fn write(stdout: &mut impl Write, samples: &[f32], bytes: &mut Vec<u8>) -> bool {
    bytes.clear();
    for sample in samples {
        bytes.extend_from_slice(&sample.to_le_bytes());
    }
    stdout
        .write_all(bytes)
        .and_then(|()| stdout.flush())
        .is_ok()
}

/// Пишет звук из consumer в stdout с частотой rate, пока stdin открыт и stdout принимает.
/// В тишине - нули по часам: отсчётов в потоке столько, сколько прошло времени.
/// alive - жив ли источник (зовётся в каждом цикле); ошибка - устройство отказало, конец работы.
pub fn pump(
    mut consumer: rtrb::Consumer<f32>,
    mut resampler: Resampler,
    rate: f64,
    closed: &AtomicBool,
    alive: &mut dyn FnMut() -> Result<(), String>,
) -> Result<(), String> {
    let start = Instant::now();
    let mut heard = start; // когда источник последний раз дал отсчёты
    let mut emitted = 0u64;
    let mut stdout = std::io::stdout().lock();
    let mut input = Vec::new();
    let mut output = Vec::new();
    let mut bytes = Vec::new();
    while !closed.load(Ordering::SeqCst) {
        alive()?;
        let ready = consumer.slots();
        if ready == 0 {
            let missing = silence_due(
                emitted,
                start.elapsed().as_secs_f64(),
                rate,
                heard.elapsed().as_secs_f64(),
            );
            if missing > 0 {
                output.clear();
                output.resize(missing as usize, 0.0);
                if !write(&mut stdout, &output, &mut bytes) {
                    break;
                }
                emitted += missing;
            }
            std::thread::sleep(Duration::from_millis(5));
            continue;
        }
        heard = Instant::now();
        let chunk = consumer.read_chunk(ready).map_err(|e| e.to_string())?;
        let (first, second) = chunk.as_slices();
        input.clear();
        input.extend_from_slice(first);
        input.extend_from_slice(second);
        chunk.commit_all();
        output.clear();
        resampler.process(&input, &mut output);
        if !write(&mut stdout, &output, &mut bytes) {
            break; // читатель закрыл трубу - конец работы, не ошибка
        }
        emitted += output.len() as u64;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn silence_follows_clock() {
        assert_eq!(silence_due(0, 0.05, 16000.0, 0.05), 0); // меньше GAP_S - ждать звука
        assert_eq!(silence_due(0, 0.2, 16000.0, 0.2), 3200 - 800);
        assert_eq!(silence_due(3200, 0.2, 16000.0, 0.2), 0); // звук шёл - догонять нечего
        assert_eq!(silence_due(1000, 10.0, 16000.0, 10.0), 160000 - 1000 - 800);
    }

    #[test]
    fn slow_device_clock_is_not_silence() {
        // устройство отстало от системных часов на 0.2 с за 17 минут, но звук идёт: нулей нет (#152)
        let elapsed = 1020.0;
        let emitted = ((elapsed - 0.2) * 16000.0) as u64;
        assert_eq!(silence_due(emitted, elapsed, 16000.0, 0.01), 0);
        assert!(silence_due(emitted, elapsed, 16000.0, 0.5) > 0); // замолчал - догнать
    }

    #[test]
    fn same_rate_passes_through() {
        let mut r = Resampler::new(48000.0, 48000.0);
        let mut out = Vec::new();
        r.process(&[0.1, 0.2, 0.3], &mut out);
        assert_eq!(out, vec![0.1, 0.2, 0.3]);
    }

    #[test]
    fn chunks_give_same_result_as_whole() {
        let signal: Vec<f32> = (0..4410).map(|i| (i as f32 * 0.05).sin()).collect();
        let mut whole = Vec::new();
        Resampler::new(44100.0, 48000.0).process(&signal, &mut whole);
        let mut parts = Vec::new();
        let mut r = Resampler::new(44100.0, 48000.0);
        for piece in signal.chunks(441) {
            r.process(piece, &mut parts);
        }
        assert_eq!(whole.len(), parts.len());
        assert!((whole.len() as i64 - 4800).abs() <= 1, "{}", whole.len());
        for (a, b) in whole.iter().zip(&parts) {
            assert!((a - b).abs() < 1e-6);
        }
    }

    #[test]
    fn downsampled_sine_keeps_shape() {
        // 1 кГц на 48 кГц -> 16 кГц: отсчёты ложатся на ту же синусоиду
        let signal: Vec<f32> = (0..480)
            .map(|i| (i as f32 * 2.0 * std::f32::consts::PI / 48.0).sin())
            .collect();
        let mut out = Vec::new();
        Resampler::new(48000.0, 16000.0).process(&signal, &mut out);
        assert_eq!(out.len(), 160);
        for (k, v) in out.iter().enumerate() {
            let expected = ((k * 3) as f32 * 2.0 * std::f32::consts::PI / 48.0).sin();
            assert!((v - expected).abs() < 1e-3, "{k}: {v} {expected}");
        }
    }
}
