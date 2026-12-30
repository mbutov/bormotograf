//! Linux: звук через PulseAudio или PipeWire (pipewire-pulse) - протокол
//! PulseAudio на Rust (крейт `pulseaudio`), без libpulse (#224, #232).
//!
//! Перечень устройств (`devices`), запись любого источника, в том числе
//! монитора выхода (`mic`, `listen`), и воспроизведение в любой выход (`play`).
//! Частоту и каналы пересчитывает сервер: помощник просит моно с нужной
//! частотой.

mod input;

pub use input::InputControls;

use std::collections::VecDeque;
use std::ffi::CString;
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::pin::Pin;
use std::sync::{Arc, Condvar, Mutex};
use std::task::{Context, Poll, Waker};
use std::time::{Duration, Instant};

use futures::executor::block_on;
use pulseaudio::protocol::{
    self, SampleFormat, SampleSpec, stream::BufferAttr, stream::StreamFlags,
};
use pulseaudio::{Client, PlaybackSource, PlaybackStream, RecordStream};

use crate::MicOptions;
use crate::devices::{Devices, Input, Output};
use crate::listen::Source;
use crate::play::Sink;
use crate::stream::{Outlet, Resampler, pump, watch_stdin};

const NO_SERVER: &str = "нет связи со звуковым сервером (PulseAudio или PipeWire): он не \
    запущен или процессу не виден его сокет (XDG_RUNTIME_DIR, PULSE_SERVER)";
/// Буфер сервера при воспроизведении: помощнику на занятой машине не дали процессор на
/// столько - звук не рвётся. Перебили - буфер выбрасывается (flush), звук смолкает сразу.
const TARGET_LATENCY_S: f64 = 1.0;
const PREBUF_S: f64 = 0.05;
/// Свой буфер помощника перед сервером: write ждёт, пока в нём больше.
const LOCAL_BUFFER_S: f64 = 0.1;
/// Захват отдаёт звук кусками по столько: задержка микрофона небольшая.
const FRAGMENT_S: f64 = 0.02;
/// Запись микрофона: столько секунд звука ждут в очереди, пока их не заберут.
const CAPTURE_QUEUE_S: usize = 10;
/// Как часто проверять, что сервер и поток живы (иначе молчание выглядит как тишина).
const HEARTBEAT: Duration = Duration::from_millis(500);
/// Сервер молчит дольше - звук не читается или не играет.
const STALL: Duration = Duration::from_secs(5);
/// Монитор выхода по умолчанию - имя, которое понимает сервер.
const DEFAULT_MONITOR: &str = "@DEFAULT_MONITOR@";

unsafe extern "C" {
    fn getuid() -> u32;
}

/// Сокет сервера: PULSE_SERVER, PULSE_RUNTIME_PATH, XDG_RUNTIME_DIR, /run/user/UID.
fn socket_path() -> PathBuf {
    if let Ok(server) = std::env::var("PULSE_SERVER") {
        let path = server.strip_prefix("unix:").unwrap_or(&server);
        if path.starts_with('/') {
            return PathBuf::from(path);
        }
    }
    let runtime = std::env::var_os("PULSE_RUNTIME_PATH")
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("XDG_RUNTIME_DIR").map(|dir| PathBuf::from(dir).join("pulse")))
        .unwrap_or_else(|| {
            // SAFETY: getuid не имеет предусловий и не меняет состояние процесса.
            PathBuf::from(format!("/run/user/{}/pulse", unsafe { getuid() }))
        });
    runtime.join("native")
}

fn socket() -> Result<UnixStream, String> {
    let path = socket_path();
    UnixStream::connect(&path).map_err(|e| format!("{NO_SERVER}: {}: {e}", path.display()))
}

fn cookie() -> Option<Vec<u8>> {
    pulseaudio::cookie_path_from_env().and_then(|path| std::fs::read(path).ok())
}

/// Подключение к серверу.
fn connect() -> Result<Client, String> {
    Client::new_unix(c"bormotograf", socket()?, cookie()).map_err(|e| format!("{NO_SERVER}: {e}"))
}

fn text(value: &CString) -> String {
    value.to_string_lossy().into_owned()
}

/// Выходы, входы (с мониторами) и устройства по умолчанию.
pub fn devices() -> Result<Devices, String> {
    let client = connect()?;
    let server = block_on(client.server_info()).map_err(|e| format!("звуковой сервер: {e}"))?;
    let sinks = block_on(client.list_sinks()).map_err(|e| format!("выходы: {e}"))?;
    let sources = block_on(client.list_sources()).map_err(|e| format!("входы: {e}"))?;
    Ok(Devices {
        outputs: sinks
            .iter()
            .map(|sink| Output {
                id: text(&sink.name),
                name: sink
                    .description
                    .as_ref()
                    .map_or_else(|| text(&sink.name), text),
            })
            .collect(),
        inputs: sources
            .iter()
            .map(|source| Input {
                id: text(&source.name),
                name: source
                    .description
                    .as_ref()
                    .map_or_else(|| text(&source.name), text),
                loopback: source.monitor_of_sink_name.is_some(),
            })
            .collect(),
        default_output: server.default_sink_name.as_ref().map(text),
        default_input: server.default_source_name.as_ref().map(text),
    })
}

fn device_name(device: Option<&str>) -> Result<Option<CString>, String> {
    device
        .map(|name| CString::new(name).map_err(|_| format!("--device: недопустимое имя {name:?}")))
        .transpose()
}

fn record_params(
    source: Option<CString>,
    format: SampleFormat,
    rate: u32,
) -> protocol::RecordStreamParams {
    let bytes = format.bytes_per_sample() as f64;
    protocol::RecordStreamParams {
        source_name: source,
        sample_spec: SampleSpec {
            format,
            channels: 1,
            sample_rate: rate,
        },
        channel_map: protocol::ChannelMap::mono(),
        buffer_attr: BufferAttr {
            max_length: u32::MAX,
            fragment_size: (f64::from(rate) * FRAGMENT_S * bytes) as u32,
            ..Default::default()
        },
        flags: StreamFlags {
            adjust_latency: true,
            ..Default::default()
        },
        ..Default::default()
    }
}

/// Источник (микрофон или монитор выхода) - в out, моно с частотой --rate.
pub fn mic(options: &MicOptions, out: &mut dyn Outlet) -> Result<(), String> {
    let closed = watch_stdin();
    let rate = options.rate.unwrap_or(48000);
    let (producer, consumer) = rtrb::RingBuffer::<f32>::new(rate as usize * CAPTURE_QUEUE_S);
    let mut capture = MicCapture::open(options, rate, producer)?;
    let mut checked = Instant::now();
    let mut alive = |out: &mut dyn Outlet| {
        if checked.elapsed() < HEARTBEAT {
            return Ok(());
        }
        checked = Instant::now();
        capture.check(out)
    };
    let rate = f64::from(rate);
    pump(
        consumer,
        Resampler::new(rate, rate),
        rate,
        &closed,
        &mut alive,
        out,
    )
}

/// Поток записи для `mic` и присмотр за ним: жив ли, тот ли выход, воткнут ли микрофон.
struct MicCapture {
    client: Client,
    rate: u32,
    producer: Arc<Mutex<rtrb::Producer<f32>>>,
    /// None - прежний выход пропал, а новый ещё не открылся: пока тишина.
    stream: Option<RecordStream>,
    /// Имя источника; None - вход по умолчанию.
    source: Option<String>,
    follow_default: bool,
    loopback: bool,
    /// С какого момента звука нет (следим за выходом по умолчанию).
    lost: Option<Instant>,
    is_unplugged: bool,
}

impl MicCapture {
    fn open(
        options: &MicOptions,
        rate: u32,
        producer: rtrb::Producer<f32>,
    ) -> Result<Self, String> {
        let mut capture = Self {
            client: connect()?,
            rate,
            producer: Arc::new(Mutex::new(producer)),
            stream: None,
            source: options.device.clone(),
            follow_default: options.follow_default,
            loopback: options.loopback,
            lost: None,
            is_unplugged: false,
        };
        capture.stream = Some(capture.record(options.device.as_deref())?);
        capture.is_unplugged = capture.unplugged().unwrap_or(false);
        Ok(capture)
    }

    fn name(&self) -> &str {
        self.source.as_deref().unwrap_or("вход по умолчанию")
    }

    fn record(&self, source: Option<&str>) -> Result<RecordStream, String> {
        let mut params = record_params(device_name(source)?, SampleFormat::Float32Le, self.rate);
        // устройство выдернули - сервер перевёл бы поток на другое (веб-камеру) молча (#247)
        params.flags.no_move = source.is_some();
        let producer = self.producer.clone();
        block_on(
            self.client
                .create_record_stream(params, move |data: &[u8]| {
                    let Ok(mut producer) = producer.lock() else {
                        return;
                    };
                    for sample in data.as_chunks::<4>().0 {
                        // очередь полна - звук не забирают: лишнее выбросить, а не держать сервер
                        let _ = producer.push(f32::from_le_bytes(*sample));
                    }
                }),
        )
        .map_err(|e| {
            format!(
                "запись {} не открылась: {e}",
                source.unwrap_or("вход по умолчанию")
            )
        })
    }

    /// Раз в HEARTBEAT; ошибка - устройство отказало, конец работы.
    fn check(&mut self, out: &mut dyn Outlet) -> Result<(), String> {
        if self.follow_default {
            self.follow(out);
        }
        let result = match &self.stream {
            Some(stream) => block_on(stream.timing_info())
                .map(|_| ())
                .map_err(|e| e.to_string()),
            None => Err("выход пропал".into()),
        };
        match result {
            Ok(()) => {
                self.lost = None;
                self.watch_plug(out);
                Ok(())
            }
            // выход пропал: новый по умолчанию сервер назовёт через мгновение
            Err(_)
                if self.follow_default
                    && self.lost.get_or_insert_with(Instant::now).elapsed() < STALL =>
            {
                Ok(())
            }
            Err(e) => Err(format!("устройство отказало: {}: {e}", self.name())),
        }
    }

    /// Сменился выход по умолчанию - писать звук нового.
    fn follow(&mut self, out: &mut dyn Outlet) {
        let Some((monitor, description)) = self.default_monitor() else {
            return;
        };
        if self.source.as_deref() == Some(monitor.as_str()) && self.stream.is_some() {
            return;
        }
        self.stream = None;
        if let Ok(stream) = self.record(Some(&monitor)) {
            self.stream = Some(stream);
            self.source = Some(monitor);
            out.notice(&format!("выход сменился, пишу звук нового: {description}"));
        }
    }

    /// Монитор выхода по умолчанию и описание этого выхода.
    fn default_monitor(&self) -> Option<(String, String)> {
        let name = block_on(self.client.server_info())
            .ok()?
            .default_sink_name?;
        let sink = block_on(self.client.sink_info_by_name(name)).ok()?;
        let description = sink.description.as_ref().unwrap_or(&sink.name);
        Some((text(sink.monitor_source_name.as_ref()?), text(description)))
    }

    /// Штекер микрофона вынули или вставили: источник тот же, а звука в нём нет.
    fn watch_plug(&mut self, out: &mut dyn Outlet) {
        let Some(unplugged) = self.unplugged() else {
            return;
        };
        if unplugged != self.is_unplugged {
            self.is_unplugged = unplugged;
            out.notice(if unplugged {
                "микрофон отключён, пишется тишина: вставьте его обратно"
            } else {
                "микрофон снова подключён"
            });
        }
    }

    /// Вынут ли штекер активного порта; None - не микрофон или сервер не ответил.
    fn unplugged(&self) -> Option<bool> {
        if self.loopback {
            return None;
        }
        let source = CString::new(self.source.as_deref()?).ok()?;
        let info = block_on(self.client.source_info_by_name(source)).ok()?;
        let port = info.ports.get(info.active_port)?;
        Some(port.available == protocol::port_info::PortAvailable::No)
    }
}

/// Запись для `listen`: байты s16le из потока сервера.
pub struct Capture {
    _client: Client,
    stream: RecordStream,
    queue: Arc<(Mutex<VecDeque<u8>>, Condvar)>,
}

impl Capture {
    /// Микрофон по умолчанию или, с output, то, что играет на выходе по умолчанию.
    pub fn open(rate: u32, output: bool) -> Result<Self, String> {
        let client = connect()?;
        let source = if output {
            device_name(Some(DEFAULT_MONITOR))?
        } else {
            None
        };
        let queue = Arc::new((Mutex::new(VecDeque::new()), Condvar::new()));
        let incoming = queue.clone();
        let params = record_params(source, SampleFormat::S16Le, rate);
        let stream = block_on(client.create_record_stream(params, move |data: &[u8]| {
            let (lock, ready) = &*incoming;
            if let Ok(mut queue) = lock.lock() {
                queue.extend(data);
                ready.notify_all();
            }
        }))
        .map_err(|e| format!("звук не открылся: {e}"))?;
        Ok(Self {
            _client: client,
            stream,
            queue,
        })
    }
}

impl Source for Capture {
    fn read(&mut self, buf: &mut [u8]) -> Result<(), String> {
        let (lock, ready) = &*self.queue;
        let mut queue = lock.lock().map_err(|e| e.to_string())?;
        while queue.len() < buf.len() {
            let (next, timeout) = ready
                .wait_timeout(queue, STALL)
                .map_err(|e| e.to_string())?;
            queue = next;
            if timeout.timed_out() && queue.len() < buf.len() {
                return Err("звук не читается: сервер молчит".into());
            }
        }
        let wanted = buf.len();
        for (slot, byte) in buf.iter_mut().zip(queue.drain(..wanted)) {
            *slot = byte;
        }
        Ok(())
    }

    fn latency_s(&mut self) -> f64 {
        let queued = self.queue.0.lock().map_or(0, |queue| queue.len());
        let rate = f64::from(self.stream.sample_spec().sample_rate);
        let server =
            block_on(self.stream.timing_info()).map_or(0.0, |t| t.source_usec as f64 / 1e6);
        server + queued as f64 / 2.0 / rate
    }
}

/// Звук, который ждёт, пока сервер его запросит.
#[derive(Default)]
struct Pending {
    bytes: VecDeque<u8>,
    waker: Option<Waker>,
}

type SharedPending = Arc<(Mutex<Pending>, Condvar)>;

/// Источник потока воспроизведения: сервер забирает звук из очереди помощника.
struct Feed(SharedPending);

impl PlaybackSource for Feed {
    fn poll_read(self: Pin<&mut Self>, cx: &mut Context<'_>, out: &mut [u8]) -> Poll<usize> {
        let (lock, taken) = &*self.0;
        let Ok(mut pending) = lock.lock() else {
            return Poll::Ready(0);
        };
        if pending.bytes.is_empty() {
            // 0 значило бы конец потока: пока звука нет - ждать, сервер доигрывает буфер
            pending.waker = Some(cx.waker().clone());
            return Poll::Pending;
        }
        let n = out.len().min(pending.bytes.len()) & !1;
        for (slot, byte) in out.iter_mut().zip(pending.bytes.drain(..n)) {
            *slot = byte;
        }
        taken.notify_all();
        Poll::Ready(n)
    }
}

/// Воспроизведение s16le моно в выход (или выход по умолчанию).
pub struct Playback {
    _client: Client,
    stream: PlaybackStream,
    pending: SharedPending,
    bytes_per_s: f64,
    /// С какого момента буфер потока пуст: дальше доигрывает только устройство.
    emptied: Option<Instant>,
}

impl Playback {
    pub fn open(rate: u32, device: Option<&str>) -> Result<Self, String> {
        let client = connect()?;
        let bytes_per_s = f64::from(rate) * 2.0;
        let params = protocol::PlaybackStreamParams {
            sample_spec: SampleSpec {
                format: SampleFormat::S16Le,
                channels: 1,
                sample_rate: rate,
            },
            channel_map: protocol::ChannelMap::mono(),
            sink_name: device_name(device)?,
            buffer_attr: BufferAttr {
                max_length: u32::MAX,
                target_length: (bytes_per_s * TARGET_LATENCY_S) as u32,
                // начать, как только что-то есть: короткий ответ ("Да.") меньше буфера
                pre_buffering: (bytes_per_s * PREBUF_S) as u32,
                minimum_request_length: u32::MAX,
                fragment_size: u32::MAX,
            },
            flags: StreamFlags {
                adjust_latency: true,
                ..Default::default()
            },
            ..Default::default()
        };
        let pending = SharedPending::default();
        let stream = block_on(client.create_playback_stream(params, Feed(pending.clone())))
            .map_err(|e| {
                format!(
                    "звук не открылся ({}): {e}",
                    device.unwrap_or("выход по умолчанию")
                )
            })?;
        Ok(Self {
            _client: client,
            stream,
            pending,
            bytes_per_s,
            emptied: None,
        })
    }

    fn queued(&self) -> usize {
        self.pending
            .0
            .lock()
            .map_or(0, |pending| pending.bytes.len())
    }
}

impl Sink for Playback {
    fn write(&mut self, pcm: &[u8]) -> Result<(), String> {
        let limit = (self.bytes_per_s * LOCAL_BUFFER_S) as usize;
        let (lock, taken) = &*self.pending;
        let mut pending = lock.lock().map_err(|e| e.to_string())?;
        while pending.bytes.len() > limit {
            let (next, timeout) = taken
                .wait_timeout(pending, STALL)
                .map_err(|e| e.to_string())?;
            pending = next;
            if timeout.timed_out() && pending.bytes.len() > limit {
                return Err("звук не играет: сервер не забирает звук".into());
            }
        }
        pending.bytes.extend(pcm);
        if let Some(waker) = pending.waker.take() {
            waker.wake();
        }
        Ok(())
    }

    fn pending_s(&mut self) -> f64 {
        let local = self.queued() as f64 / self.bytes_per_s;
        let (buffered, device, playing) =
            block_on(self.stream.timing_info()).map_or((0.0, 0.0, false), |t| {
                (
                    (t.write_offset - t.read_offset).max(0) as f64 / self.bytes_per_s,
                    t.sink_usec as f64 / 1e6,
                    t.playing,
                )
            });
        if local == 0.0 && is_tail_held(buffered, playing) {
            return 0.0;
        }
        let queued = local + buffered;
        if queued > 0.0 {
            self.emptied = None;
            return queued + device;
        }
        let emptied = *self.emptied.get_or_insert_with(Instant::now);
        device_tail_s(device, emptied.elapsed())
    }

    fn drain(&mut self) -> Result<(), String> {
        let started = Instant::now();
        while self.queued() > 0 && started.elapsed() < STALL {
            std::thread::sleep(Duration::from_millis(5));
        }
        block_on(self.stream.drain()).map_err(|e| format!("звук не доиграл: {e}"))
    }

    fn flush(&mut self) {
        if let Ok(mut pending) = self.pending.0.lock() {
            pending.bytes.clear();
        }
        // не вышло выбросить буфер - звук доиграет его, меньше TARGET_LATENCY_S
        let _ = block_on(self.stream.flush());
    }
}

/// Держит ли сервер хвост звука: буфер опустел посреди ответа (синтез не успел), и остаток
/// меньше PREBUF_S сервер не играет, пока не добавят ещё. Доигрывает его только drain.
fn is_tail_held(buffered_s: f64, playing: bool) -> bool {
    !playing && buffered_s > 0.0 && buffered_s <= PREBUF_S
}

/// Сколько ещё звучит хвост в устройстве, когда буфер потока уже пуст.
///
/// Задержка устройства, которую сообщает сервер, - постоянная его буфера, а не
/// остаток звука: она не убывает, и её отсчитывают от момента, когда буфер опустел.
fn device_tail_s(device_latency_s: f64, since_emptied: Duration) -> f64 {
    (device_latency_s - since_emptied.as_secs_f64()).max(0.0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn short_tail_after_underrun_is_held_by_server() {
        assert!(is_tail_held(0.02, false));
        assert!(is_tail_held(PREBUF_S, false));
        assert!(!is_tail_held(0.02, true)); // играет - доиграет сам
        assert!(!is_tail_held(0.0, false));
        assert!(!is_tail_held(0.4, false)); // хватает на prebuf: сервер вот-вот начнёт
    }

    #[test]
    fn device_tail_runs_out_even_with_long_device_latency() {
        assert!((device_tail_s(0.425, Duration::ZERO) - 0.425).abs() < 1e-9);
        assert!((device_tail_s(0.425, Duration::from_millis(400)) - 0.025).abs() < 1e-9);
        assert_eq!(device_tail_s(0.425, Duration::from_millis(500)), 0.0);
        assert_eq!(device_tail_s(0.0, Duration::ZERO), 0.0);
    }
}
