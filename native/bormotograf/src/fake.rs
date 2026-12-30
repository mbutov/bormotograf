//! Подменённые устройства для тестов (#232): `BORMOTOGRAF_FAKE_DEVICES=КАТАЛОГ`.
//!
//! Вместо звуковой системы помощник берёт `КАТАЛОГ/devices.json` - то же, что
//! печатает `devices`, и у входов ещё:
//!
//! * `file` - звук входа (float32 little-endian, 48 кГц, моно, путь от
//!   каталога): `mic` отдаёт его в темпе реального времени, потом тишину;
//! * `fail_after` - через столько секунд `mic` выходит с ошибкой "устройство
//!   отказало" (выдернули гарнитуру); отказ запоминается (`failed-<id>` в
//!   каталоге): следующий `mic` с этого входа отказывает сразу;
//! * `raw: false` - драйвер без режима RAW: `mic --raw` пишет об этом.
//!
//! Выключатель и громкость входа (`input`) - в `КАТАЛОГ/input-<id>.json`: `muted`, `volume` и
//! `done` - что с ними делали; `fail` - какие из этих действий по одному разу не выйдут.
//!
//! `play` пишет сыгранное в `КАТАЛОГ/played-<id>.f32` (float32, моно, частота
//! `--rate`, дописывает) в темпе реального времени; оборванное - до места
//! обрыва. Тесты чёрного ящика идут через настоящий протокол bormo и
//! помощника, без железа.

use std::fs::{File, OpenOptions};
use std::io::{Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use crate::MicOptions;
use crate::devices::{Devices, Input, Output};
use crate::microphone::Controls;
use crate::play::Sink;
use crate::stream::{Outlet, Resampler, watch_stdin};

const ENV: &str = "BORMOTOGRAF_FAKE_DEVICES";
/// Вместо подавителя эха в `ear` - тише на столько дБ: комната, в которой он не сходится.
const CANCELLER_ENV: &str = "BORMOTOGRAF_FAKE_CANCELLER";
/// Частота файлов звука входов.
const FILE_RATE: f64 = 48000.0;
/// `mic` отдаёт звук кусками по столько.
const BLOCK_S: f64 = 0.02;
/// `play` принимает вперёд не больше стольких секунд: как буфер устройства.
const SINK_AHEAD_S: f64 = 0.1;
const RAW_UNSUPPORTED: &str = "# микрофон не поддерживает режим RAW, пишу как обычно";

/// Каталог подменённых устройств или None - настоящие устройства.
pub fn dir() -> Option<PathBuf> {
    std::env::var_os(ENV)
        .filter(|value| !value.is_empty())
        .map(PathBuf::from)
}

/// На сколько дБ срезает подменённый подавитель эха; None - настоящий.
pub fn canceller_db() -> Option<f32> {
    std::env::var(CANCELLER_ENV).ok()?.parse().ok()
}

#[derive(Debug, Deserialize)]
struct FakeInput {
    id: String,
    name: String,
    #[serde(default)]
    loopback: bool,
    file: Option<String>,
    fail_after: Option<f64>,
    raw: Option<bool>,
}

#[derive(Debug, Deserialize)]
struct Setup {
    #[serde(default)]
    outputs: Vec<Output>,
    #[serde(default)]
    inputs: Vec<FakeInput>,
    default_output: Option<String>,
    default_input: Option<String>,
}

fn load(dir: &Path) -> Result<Setup, String> {
    let path = dir.join("devices.json");
    let text = std::fs::read_to_string(&path)
        .map_err(|e| format!("подменённые устройства: {}: {e}", path.display()))?;
    serde_json::from_str(&text)
        .map_err(|e| format!("подменённые устройства: {}: {e}", path.display()))
}

/// Перечень подменённых устройств.
pub fn devices(dir: &Path) -> Result<Devices, String> {
    let setup = load(dir)?;
    Ok(Devices {
        outputs: setup.outputs,
        inputs: setup
            .inputs
            .into_iter()
            .map(|input| Input {
                id: input.id,
                name: input.name,
                loopback: input.loopback,
            })
            .collect(),
        default_output: setup.default_output,
        default_input: setup.default_input,
    })
}

/// Вход по id (без id - по умолчанию); с loopback - только звук выхода.
fn find_input<'a>(
    setup: &'a Setup,
    device: Option<&str>,
    loopback: bool,
) -> Result<&'a FakeInput, String> {
    let id = device
        .or(setup.default_input.as_deref())
        .ok_or("нет микрофона")?;
    setup
        .inputs
        .iter()
        .find(|input| input.id == id && (!loopback || input.loopback))
        .ok_or_else(|| format!("нет устройства {id:?}"))
}

fn read_samples(path: &Path) -> Result<Vec<f32>, String> {
    let bytes = std::fs::read(path).map_err(|e| format!("{}: {e}", path.display()))?;
    Ok(bytes
        .as_chunks::<4>()
        .0
        .iter()
        .map(|b| f32::from_le_bytes(*b))
        .collect())
}

/// Звук входа - в output в темпе реального времени: файл, потом тишина; отказ - через fail_after.
pub fn mic(dir: &Path, options: &MicOptions, output: &mut dyn Outlet) -> Result<(), String> {
    let closed = watch_stdin();
    let setup = load(dir)?;
    let input = find_input(&setup, options.device.as_deref(), options.loopback)?;
    let failed = dir.join(format!("failed-{}", file_safe(&input.id)));
    if failed.exists() {
        return Err(failure(&input.name));
    }
    if options.raw && input.raw == Some(false) {
        eprintln!("{RAW_UNSUPPORTED}");
    }
    let samples = match &input.file {
        Some(file) => read_samples(&dir.join(file))?,
        None => Vec::new(),
    };
    let rate = options.rate.map_or(FILE_RATE, f64::from);
    let mut sound = Vec::new();
    Resampler::new(FILE_RATE, rate).process(&samples, &mut sound);
    let result = stream_paced(&sound, rate, input.fail_after, &input.name, &closed, output);
    if result.is_err() {
        // выдернутая гарнитура не возвращается, пока её не вставят
        let _ = std::fs::write(&failed, b"");
    }
    result
}

fn failure(name: &str) -> String {
    format!("устройство отказало: {name}: отключено (подменённое устройство)")
}

/// id устройства в имени файла: только буквы, цифры и ._-
fn file_safe(id: &str) -> String {
    id.chars()
        .map(|c| {
            if c.is_alphanumeric() || "._-".contains(c) {
                c
            } else {
                '_'
            }
        })
        .collect()
}

/// sound, затем нули - в out кусками BLOCK_S по часам, пока не закрыт stdin или out.
fn stream_paced(
    sound: &[f32],
    rate: f64,
    fail_after: Option<f64>,
    name: &str,
    closed: &AtomicBool,
    out: &mut dyn Outlet,
) -> Result<(), String> {
    let block = ((rate * BLOCK_S) as usize).max(1);
    let start = Instant::now();
    let mut emitted = 0usize;
    let mut samples = Vec::with_capacity(block);
    while !closed.load(Ordering::SeqCst) {
        let at = emitted as f64 / rate;
        if fail_after.is_some_and(|limit| at >= limit) {
            return Err(failure(name));
        }
        samples.clear();
        samples.extend((emitted..emitted + block).map(|i| sound.get(i).copied().unwrap_or(0.0)));
        if !out.write(&samples) {
            return Ok(());
        }
        emitted += block;
        let due = Duration::from_secs_f64(emitted as f64 / rate);
        if let Some(wait) = due.checked_sub(start.elapsed()) {
            std::thread::sleep(wait);
        }
    }
    Ok(())
}

/// Выключатель и громкость подменённого входа.
pub struct FakeControls {
    path: PathBuf,
    state: InputState,
}

#[derive(Deserialize, Serialize)]
#[serde(default)]
struct InputState {
    muted: bool,
    volume: f64,
    done: Vec<String>,
    fail: Vec<String>,
}

impl Default for InputState {
    fn default() -> Self {
        Self {
            muted: false,
            volume: 1.0,
            done: Vec::new(),
            fail: Vec::new(),
        }
    }
}

impl FakeControls {
    pub fn open(dir: &Path, id: &str) -> Result<Self, String> {
        let setup = load(dir)?;
        let safe = file_safe(&find_input(&setup, Some(id), false)?.id);
        let path = dir.join(format!("input-{safe}.json"));
        let state = std::fs::read_to_string(&path).ok();
        let state = state.map_or_else(
            || Ok(InputState::default()),
            |text| serde_json::from_str(&text),
        );
        let state = state.map_err(|e| format!("{}: {e}", path.display()))?;
        Ok(Self { path, state })
    }

    /// Сделать action, change меняет состояние; назначен отказ - отказать.
    fn act(&mut self, action: &str, change: impl FnOnce(&mut InputState)) -> Result<(), String> {
        let failing = self.state.fail.iter().position(|name| name == action);
        match failing {
            Some(at) => drop(self.state.fail.remove(at)),
            None => {
                self.state.done.push(action.into());
                change(&mut self.state);
            }
        }
        let text = serde_json::to_string(&self.state).map_err(|e| e.to_string())?;
        std::fs::write(&self.path, text).map_err(|e| e.to_string())?;
        match failing {
            Some(_) => Err(format!("подменённый вход: {action} не вышло")),
            None => Ok(()),
        }
    }
}

impl Controls for FakeControls {
    fn muted(&mut self) -> Result<bool, String> {
        self.act("muted", |_| {}).map(|()| self.state.muted)
    }

    fn mute(&mut self, muted: bool) -> Result<(), String> {
        let action = if muted { "mute" } else { "unmute" };
        self.act(action, |state| state.muted = muted)
    }

    fn volume(&mut self) -> Result<f64, String> {
        self.act("volume", |_| {}).map(|()| self.state.volume)
    }

    fn set_volume(&mut self, volume: f64) -> Result<(), String> {
        let action = format!("volume {volume}");
        self.act(&action, |state| state.volume = volume)
    }
}

/// id выхода для `play`: заданный или по умолчанию; такого выхода нет - ошибка.
fn find_output(setup: &Setup, device: Option<&str>) -> Result<String, String> {
    let id = device
        .or(setup.default_output.as_deref())
        .ok_or("нет выхода звука")?;
    setup
        .outputs
        .iter()
        .find(|output| output.id == id)
        .map(|output| output.id.clone())
        .ok_or_else(|| format!("нет устройства {id:?}"))
}

/// Выход: сыгранное - в played-<id>.f32 в темпе реального времени.
pub struct FakeSink {
    file: File,
    /// Сколько байт было в файле до этого воспроизведения.
    base: u64,
    rate: f64,
    /// Записано отсчётов и когда началось воспроизведение.
    written: usize,
    start: Option<Instant>,
}

impl FakeSink {
    pub fn open(dir: &Path, rate: u32, device: Option<&str>) -> Result<Self, String> {
        let setup = load(dir)?;
        let id = find_output(&setup, device)?;
        let safe = file_safe(&id);
        let path = dir.join(format!("played-{safe}.f32"));
        let file = OpenOptions::new()
            .create(true)
            .append(true)
            .open(&path)
            .map_err(|e| format!("{}: {e}", path.display()))?;
        let base = file.metadata().map_err(|e| e.to_string())?.len();
        Ok(Self {
            file,
            base,
            rate: f64::from(rate),
            written: 0,
            start: None,
        })
    }

    fn played_s(&self) -> f64 {
        self.start
            .map_or(0.0, |start| start.elapsed().as_secs_f64())
    }
}

impl Sink for FakeSink {
    fn write(&mut self, pcm: &[u8]) -> Result<(), String> {
        self.start.get_or_insert_with(Instant::now);
        let mut bytes = Vec::with_capacity(pcm.len() * 2);
        for pair in pcm.as_chunks::<2>().0 {
            let sample = f32::from(i16::from_le_bytes(*pair)) / 32768.0;
            bytes.extend_from_slice(&sample.to_le_bytes());
        }
        self.file
            .write_all(&bytes)
            .map_err(|e| format!("подменённый выход: {e}"))?;
        self.written += pcm.len() / 2;
        let ahead = self.pending_s() - SINK_AHEAD_S;
        if ahead > 0.0 {
            std::thread::sleep(Duration::from_secs_f64(ahead));
        }
        Ok(())
    }

    fn pending_s(&mut self) -> f64 {
        (self.written as f64 / self.rate - self.played_s()).max(0.0)
    }

    fn drain(&mut self) -> Result<(), String> {
        std::thread::sleep(Duration::from_secs_f64(self.pending_s()));
        Ok(())
    }

    fn flush(&mut self) {
        // смолкло сейчас: несыгранное из файла убрать
        let played = ((self.played_s() * self.rate) as usize).min(self.written);
        let length = self.base + played as u64 * 4;
        let _ = self.file.set_len(length);
        let _ = self.file.seek(SeekFrom::End(0));
        self.written = played;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::stream::Raw;

    fn temp_dir(name: &str) -> PathBuf {
        let dir =
            std::env::temp_dir().join(format!("bormotograf-fake-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    const SETUP: &str = r#"{
        "outputs": [{"id": "headset", "name": "Гарнитура"}, {"id": "hdmi", "name": "HDMI"}],
        "inputs": [
            {"id": "headset.monitor", "name": "Monitor of Гарнитура", "loopback": true},
            {"id": "mic", "name": "Гарнитура", "file": "mic.f32", "fail_after": 0.1, "raw": false}
        ],
        "default_output": "headset",
        "default_input": "mic"
    }"#;

    #[test]
    fn devices_hide_test_fields() {
        let dir = temp_dir("devices");
        std::fs::write(dir.join("devices.json"), SETUP).unwrap();
        let devices = devices(&dir).unwrap();
        assert_eq!(devices.outputs.len(), 2);
        assert!(devices.inputs[0].loopback);
        assert_eq!(devices.default_input.as_deref(), Some("mic"));
        assert!(!devices.to_json().contains("fail_after"));
        let setup = load(&dir).unwrap();
        assert_eq!(find_input(&setup, None, false).unwrap().id, "mic");
        assert!(find_input(&setup, Some("mic"), true).is_err()); // микрофон - не звук выхода
        assert_eq!(find_output(&setup, Some("hdmi")).unwrap(), "hdmi");
        assert!(find_output(&setup, Some("нет")).is_err());
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn mic_streams_sound_then_silence_then_fails() {
        let sound = [0.5f32; 160];
        let mut out = Vec::new();
        let started = Instant::now();
        let result = stream_paced(
            &sound,
            16000.0,
            Some(0.1),
            "Гарнитура",
            &AtomicBool::new(false),
            &mut Raw::new(&mut out),
        );
        let message = result.unwrap_err();
        assert!(
            message.contains("устройство отказало") && message.contains("Гарнитура"),
            "{message}"
        );
        assert!(started.elapsed() >= Duration::from_millis(90)); // в темпе реального времени
        let samples: Vec<f32> = out
            .as_chunks::<4>()
            .0
            .iter()
            .map(|b| f32::from_le_bytes(*b))
            .collect();
        assert_eq!(samples.len(), 1600);
        assert!(samples[..160].iter().all(|&s| s == 0.5));
        assert!(samples[160..].iter().all(|&s| s == 0.0));
    }

    #[test]
    fn sink_keeps_played_part_on_flush() {
        let dir = temp_dir("sink");
        std::fs::write(dir.join("devices.json"), SETUP).unwrap();
        let mut sink = FakeSink::open(&dir, 16000, Some("hdmi")).unwrap();
        let second = vec![0u8; 16000 * 2];
        let started = Instant::now();
        sink.write(&second).unwrap(); // 1 с звука: ждёт, пока впереди не останется 0.1 с
        assert!(started.elapsed() >= Duration::from_millis(850));
        sink.flush();
        let length = std::fs::metadata(dir.join("played-hdmi.f32"))
            .unwrap()
            .len();
        let played = length as f64 / 4.0 / 16000.0;
        assert!((0.85..=1.0).contains(&played), "{played}");
        std::fs::remove_dir_all(dir).unwrap();
    }
}
