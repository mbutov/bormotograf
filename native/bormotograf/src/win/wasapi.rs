//! Windows: устройства, захват и воспроизведение через WASAPI (#232).
//!
//! Перечень - активные конечные точки, имя - `PKEY_Device_FriendlyName`, id -
//! `IMMDevice::GetId`, как у soundcard: запомненные устройства находятся и
//! после перехода. Каждый выход ещё раз среди входов - как loopback с тем же id.
//!
//! Захват и воспроизведение - общий режим, float32, моно, с нужной частотой:
//! частоту и каналы пересчитывает система (`AUTOCONVERTPCM`,
//! `SRC_DEFAULT_QUALITY`). Loopback (`--loopback`) - звук выхода; в тишине
//! WASAPI его не отдаёт, и поток дополняется нулями по часам (stream.rs).
//! `--raw` - микрофон без обработки драйвера (IAudioClient2, режим RAW).

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use windows::Win32::Foundation::PROPERTYKEY;
use windows::Win32::Media::Audio::{
    AUDCLNT_BUFFERFLAGS_SILENT, AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM,
    AUDCLNT_STREAMFLAGS_LOOPBACK, AUDCLNT_STREAMFLAGS_NOPERSIST,
    AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY, AUDCLNT_STREAMOPTIONS_RAW, AudioCategory_Other,
    AudioClientProperties, DEVICE_STATE_ACTIVE, EDataFlow, IAudioCaptureClient, IAudioClient,
    IAudioClient2, IAudioRenderClient, IMMDevice, IMMDeviceEnumerator, MMDeviceEnumerator,
    WAVEFORMATEX, WAVEFORMATEXTENSIBLE, eCapture, eConsole, eRender,
};
use windows::Win32::System::Com::StructuredStorage::PropVariantClear;
use windows::Win32::System::Com::{
    CLSCTX_ALL, COINIT_MULTITHREADED, CoCreateInstance, CoInitializeEx, CoTaskMemFree, STGM_READ,
};
use windows::Win32::System::Variant::VT_LPWSTR;
use windows::core::{GUID, PWSTR};

use crate::MicOptions;
use crate::devices::{Devices, Input, Output};
use crate::play::Sink;
use crate::stream::{Outlet, Resampler, pump, watch_stdin};

/// Имя конечной точки (propkey.h).
const FRIENDLY_NAME: PROPERTYKEY = PROPERTYKEY {
    fmtid: GUID::from_u128(0xa45c254e_df1c_4efd_8020_67d146a850e0),
    pid: 14,
};
/// WAVEFORMATEXTENSIBLE: формат - в SubFormat.
const WAVE_FORMAT_EXTENSIBLE: u16 = 0xFFFE;
/// SubFormat float32 (KSDATAFORMAT_SUBTYPE_IEEE_FLOAT).
const IEEE_FLOAT: GUID = GUID::from_u128(0x00000003_0000_0010_8000_00aa00389b71);
const EXTENSIBLE_EXTRA: u16 = 22;
/// Маска каналов моно (KSAUDIO_SPEAKER_MONO = SPEAKER_FRONT_CENTER): маска стерео при одном канале
/// Windows читает как "только левый", и вход терял правый канал (#249).
const SPEAKER_MONO: u32 = 0x4;
/// Устройство пропало (выдернули гарнитуру).
const DEVICE_INVALIDATED: u32 = 0x8889_0004;
/// Буфер захвата и воспроизведения в единицах по 100 нс.
const CAPTURE_BUFFER_HNS: i64 = 1_000_000;
const RENDER_BUFFER_HNS: i64 = 2_000_000;
/// Забирать звук так часто.
const POLL: Duration = Duration::from_millis(10);
/// Запись: столько секунд звука ждут в очереди, пока их не заберут.
const CAPTURE_QUEUE_S: usize = 10;
/// Воспроизведение: устройство не берёт звук дольше - ошибка.
const STALL: Duration = Duration::from_secs(5);
const RAW_UNSUPPORTED: &str = "# микрофон не поддерживает режим RAW, пишу как обычно";

pub fn com() -> Result<(), String> {
    // SAFETY: инициализация COM в этом потоке, без указателей; повторная - S_FALSE, не ошибка.
    unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) }
        .ok()
        .map_err(|e| format!("COM: {e}"))
}

fn enumerator() -> Result<IMMDeviceEnumerator, String> {
    // SAFETY: COM инициализирован в этом потоке (com()).
    unsafe { CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL) }
        .map_err(|e| format!("список устройств: {e}"))
}

/// Строка, выделенная COM: прочитать и освободить.
fn take_string(text: PWSTR) -> String {
    // SAFETY: text - строка с нулём в конце от COM (GetId, PROPVARIANT VT_LPWSTR), читается до
    // освобождения.
    unsafe { text.to_string() }.unwrap_or_default()
}

fn device_id(device: &IMMDevice) -> Result<String, String> {
    // SAFETY: device - живой интерфейс IMMDevice.
    let id = unsafe { device.GetId() }.map_err(|e| format!("id устройства: {e}"))?;
    let text = take_string(id);
    // SAFETY: строку GetId выделяет CoTaskMemAlloc, освобождается один раз, после чтения.
    unsafe { CoTaskMemFree(Some(id.0 as *const _)) };
    Ok(text)
}

fn device_name(device: &IMMDevice) -> String {
    // SAFETY: device - живой интерфейс; PROPVARIANT из GetValue очищается PropVariantClear один
    // раз; строку читаем, только если тип - VT_LPWSTR.
    unsafe {
        let Ok(store) = device.OpenPropertyStore(STGM_READ) else {
            return String::new();
        };
        let Ok(mut value) = store.GetValue(&FRIENDLY_NAME) else {
            return String::new();
        };
        let inner = &value.Anonymous.Anonymous;
        let name = if inner.vt == VT_LPWSTR {
            take_string(inner.Anonymous.pwszVal)
        } else {
            String::new()
        };
        let _ = PropVariantClear(&mut value);
        name
    }
}

fn endpoints(enumerator: &IMMDeviceEnumerator, flow: EDataFlow) -> Result<Vec<IMMDevice>, String> {
    let error = |e: windows::core::Error| format!("список устройств: {e}");
    // SAFETY: enumerator - живой интерфейс; номера - от 0 до GetCount.
    unsafe {
        let found = enumerator
            .EnumAudioEndpoints(flow, DEVICE_STATE_ACTIVE)
            .map_err(error)?;
        let count = found.GetCount().map_err(error)?;
        (0..count).map(|i| found.Item(i).map_err(error)).collect()
    }
}

fn default_id(enumerator: &IMMDeviceEnumerator, flow: EDataFlow) -> Option<String> {
    // SAFETY: enumerator - живой интерфейс; нет устройства по умолчанию - ошибка, а не UB.
    let device = unsafe { enumerator.GetDefaultAudioEndpoint(flow, eConsole) }.ok()?;
    device_id(&device).ok()
}

/// Выходы и входы: сначала выходы как loopback, затем микрофоны - как у soundcard.
pub fn devices() -> Result<Devices, String> {
    com()?;
    let enumerator = enumerator()?;
    let mut outputs = Vec::new();
    for device in endpoints(&enumerator, eRender)? {
        outputs.push(Output {
            id: device_id(&device)?,
            name: device_name(&device),
        });
    }
    let mut inputs: Vec<Input> = outputs
        .iter()
        .map(|output| Input {
            id: output.id.clone(),
            name: output.name.clone(),
            loopback: true,
        })
        .collect();
    for device in endpoints(&enumerator, eCapture)? {
        inputs.push(Input {
            id: device_id(&device)?,
            name: device_name(&device),
            loopback: false,
        });
    }
    Ok(Devices {
        outputs,
        inputs,
        default_output: default_id(&enumerator, eRender),
        default_input: default_id(&enumerator, eCapture),
    })
}

/// Конечная точка по id (без учёта регистра) или по умолчанию.
pub fn find(flow: EDataFlow, id: Option<&str>) -> Result<IMMDevice, String> {
    let enumerator = enumerator()?;
    let Some(id) = id else {
        // SAFETY: enumerator - живой интерфейс.
        return unsafe { enumerator.GetDefaultAudioEndpoint(flow, eConsole) }
            .map_err(|e| format!("нет устройства по умолчанию: {e}"));
    };
    for device in endpoints(&enumerator, flow)? {
        if device_id(&device)?.eq_ignore_ascii_case(id) {
            return Ok(device);
        }
    }
    Err(format!("нет устройства {id}"))
}

/// Формат потока: float32, моно, rate - на основе формата микшера, как у soundcard, но с маской моно.
fn stream_format(client: &IAudioClient, rate: u32) -> Result<WAVEFORMATEXTENSIBLE, String> {
    // SAFETY: GetMixFormat отдаёт формат, выделенный CoTaskMemAlloc; читаем его до освобождения,
    // как WAVEFORMATEXTENSIBLE - только если это он (тег и размер дополнения).
    unsafe {
        let mix = client
            .GetMixFormat()
            .map_err(|e| format!("формат устройства: {e}"))?;
        let extensible =
            (*mix).wFormatTag == WAVE_FORMAT_EXTENSIBLE && (*mix).cbSize >= EXTENSIBLE_EXTRA;
        let mut format = if extensible {
            *(mix as *const WAVEFORMATEXTENSIBLE)
        } else {
            WAVEFORMATEXTENSIBLE::default()
        };
        CoTaskMemFree(Some(mix as *const _));
        format.Format.wFormatTag = WAVE_FORMAT_EXTENSIBLE;
        format.Format.cbSize = EXTENSIBLE_EXTRA;
        format.Format.nChannels = 1;
        format.Format.nSamplesPerSec = rate;
        format.Format.nAvgBytesPerSec = rate * 4;
        format.Format.nBlockAlign = 4;
        format.Format.wBitsPerSample = 32;
        format.Samples.wValidBitsPerSample = 32;
        format.dwChannelMask = SPEAKER_MONO;
        format.SubFormat = IEEE_FLOAT;
        Ok(format)
    }
}

/// Открыть поток: AUTOCONVERTPCM - частоту и каналы пересчитывает система.
fn initialize(
    client: &IAudioClient,
    rate: u32,
    loopback: bool,
    buffer_hns: i64,
) -> Result<(), String> {
    let format = stream_format(client, rate)?;
    let mut flags = AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM
        | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY
        | AUDCLNT_STREAMFLAGS_NOPERSIST;
    if loopback {
        flags |= AUDCLNT_STREAMFLAGS_LOOPBACK;
    }
    // SAFETY: format живёт до конца вызова и начинается с WAVEFORMATEX.
    unsafe {
        client.Initialize(
            AUDCLNT_SHAREMODE_SHARED,
            flags,
            buffer_hns,
            0,
            &format.Format as *const WAVEFORMATEX,
            None,
        )
    }
    .map_err(|e| format!("устройство не открылось: {e}"))
}

/// Режим RAW до Initialize; драйвер отказал - false.
fn set_raw(client: &IAudioClient) -> bool {
    let Ok(client2) = windows::core::Interface::cast::<IAudioClient2>(client) else {
        return false;
    };
    let properties = AudioClientProperties {
        cbSize: size_of::<AudioClientProperties>() as u32,
        bIsOffload: false.into(),
        eCategory: AudioCategory_Other,
        Options: AUDCLNT_STREAMOPTIONS_RAW,
    };
    // SAFETY: properties живёт до конца вызова; client2 - тот же объект, ещё не инициализирован.
    unsafe { client2.SetClientProperties(&properties) }.is_ok()
}

/// Захват входа (или звука выхода с --loopback) - в out, моно с частотой --rate.
pub fn mic(options: &MicOptions, out: &mut dyn Outlet) -> Result<(), String> {
    if options.aec {
        // подавитель пишет в stdout сам: им пользуется только команда `mic`
        return super::aec::run(options);
    }
    let closed = watch_stdin();
    let rate = options.rate.unwrap_or(48000);
    let (producer, consumer) = rtrb::RingBuffer::<f32>::new(rate as usize * CAPTURE_QUEUE_S);
    let failure: Arc<Mutex<Option<String>>> = Arc::default();
    let stop = Arc::new(AtomicBool::new(false));
    let (ready, opened) = std::sync::mpsc::channel();
    let thread = {
        let (options, failure, stop) = (options.clone(), failure.clone(), stop.clone());
        std::thread::spawn(move || {
            let result = capture(&options, rate, producer, &stop, &ready);
            if let Err(message) = result {
                let _ = ready.send(Err(message.clone()));
                if let Ok(mut failed) = failure.lock() {
                    *failed = Some(message);
                }
            }
        })
    };
    let name = opened
        .recv()
        .map_err(|_| "захват не начался".to_string())??;
    eprintln!("# помощник: {name}, {rate} Гц");
    let mut alive = |_: &mut dyn Outlet| match failure.lock().map(|mut failed| failed.take()) {
        Ok(Some(message)) => Err(message),
        _ => Ok(()),
    };
    let rate = f64::from(rate);
    let result = pump(
        consumer,
        Resampler::new(rate, rate),
        rate,
        &closed,
        &mut alive,
        out,
    );
    stop.store(true, Ordering::SeqCst);
    let _ = thread.join();
    result
}

/// Поток захвата: открыть устройство, сообщить имя в ready, затем класть звук в producer до stop.
fn capture(
    options: &MicOptions,
    rate: u32,
    mut producer: rtrb::Producer<f32>,
    stop: &AtomicBool,
    ready: &std::sync::mpsc::Sender<Result<String, String>>,
) -> Result<(), String> {
    com()?;
    let flow = if options.loopback { eRender } else { eCapture };
    let device = find(flow, options.device.as_deref())?;
    let name = device_name(&device);
    let error = |e: windows::core::Error| format!("устройство отказало: {name}: {e}");
    // SAFETY: device - живой интерфейс; Activate отдаёт новый IAudioClient.
    let client: IAudioClient =
        unsafe { device.Activate(CLSCTX_ALL, None) }.map_err(|e| format!("{name}: {e}"))?;
    if options.raw && !options.loopback && !set_raw(&client) {
        eprintln!("{RAW_UNSUPPORTED}");
    }
    initialize(&client, rate, options.loopback, CAPTURE_BUFFER_HNS)?;
    // SAFETY: client инициализирован; GetService и Start - его методы.
    let reader: IAudioCaptureClient = unsafe { client.GetService() }.map_err(error)?;
    // SAFETY: см. выше.
    unsafe { client.Start() }.map_err(error)?;
    let _ = ready.send(Ok(name.clone()));
    while !stop.load(Ordering::SeqCst) {
        read_packets(&reader, &mut producer).map_err(|e| {
            if e.code().0 as u32 == DEVICE_INVALIDATED {
                format!("устройство отказало: {name}: устройство отключено")
            } else {
                format!("устройство отказало: {name}: {e}")
            }
        })?;
        std::thread::sleep(POLL);
    }
    // SAFETY: client запущен выше.
    let _ = unsafe { client.Stop() };
    Ok(())
}

/// Все готовые пакеты захвата - в producer; тишина (флаг SILENT) - нулями.
fn read_packets(
    reader: &IAudioCaptureClient,
    producer: &mut rtrb::Producer<f32>,
) -> windows::core::Result<()> {
    loop {
        // SAFETY: reader - живой IAudioCaptureClient запущенного потока.
        if unsafe { reader.GetNextPacketSize() }? == 0 {
            return Ok(());
        }
        let mut data = std::ptr::null_mut();
        let mut frames = 0u32;
        let mut flags = 0u32;
        // SAFETY: data, frames и flags - живые локальные переменные под ответ; GetBuffer и
        // ReleaseBuffer - парой на те же кадры; данные - float32 моно (формат потока), frames кадров.
        unsafe {
            reader.GetBuffer(&mut data, &mut frames, &mut flags, None, None)?;
            let silent = flags & AUDCLNT_BUFFERFLAGS_SILENT.0 as u32 != 0;
            let samples = std::slice::from_raw_parts(data as *const f32, frames as usize);
            for &sample in samples {
                // очередь полна - звук не забирают: лишнее выбросить
                let _ = producer.push(if silent { 0.0 } else { sample });
            }
            reader.ReleaseBuffer(frames)?;
        }
    }
}

/// Воспроизведение s16le моно в выход (или выход по умолчанию).
pub struct Playback {
    client: IAudioClient,
    render: IAudioRenderClient,
    buffer_frames: u32,
    rate: f64,
    started: bool,
}

impl Playback {
    pub fn open(rate: u32, device: Option<&str>) -> Result<Self, String> {
        com()?;
        let device = find(eRender, device)?;
        let name = device_name(&device);
        let error = |e: windows::core::Error| format!("выход {name}: {e}");
        // SAFETY: device - живой интерфейс; Activate отдаёт новый IAudioClient.
        let client: IAudioClient = unsafe { device.Activate(CLSCTX_ALL, None) }.map_err(error)?;
        initialize(&client, rate, false, RENDER_BUFFER_HNS)?;
        // SAFETY: client инициализирован.
        let buffer_frames = unsafe { client.GetBufferSize() }.map_err(error)?;
        // SAFETY: client инициализирован.
        let render: IAudioRenderClient = unsafe { client.GetService() }.map_err(error)?;
        Ok(Self {
            client,
            render,
            buffer_frames,
            rate: f64::from(rate),
            started: false,
        })
    }

    fn padding(&self) -> Result<u32, String> {
        // SAFETY: client инициализирован в open.
        unsafe { self.client.GetCurrentPadding() }.map_err(|e| format!("звук не играет: {e}"))
    }

    /// Дописать samples в буфер устройства, сколько влезает; сколько записано.
    fn put(&mut self, samples: &[f32]) -> Result<usize, String> {
        let free = (self.buffer_frames - self.padding()?) as usize;
        let count = free.min(samples.len());
        if count == 0 {
            return Ok(0);
        }
        // SAFETY: GetBuffer отдаёт место под count кадров float32 моно (формат потока), не больше
        // свободного; ReleaseBuffer - парой на те же кадры.
        unsafe {
            let data = self
                .render
                .GetBuffer(count as u32)
                .map_err(|e| format!("звук не играет: {e}"))?;
            std::ptr::copy_nonoverlapping(samples.as_ptr(), data as *mut f32, count);
            self.render
                .ReleaseBuffer(count as u32, 0)
                .map_err(|e| format!("звук не играет: {e}"))?;
        }
        if !self.started {
            // SAFETY: client инициализирован, в буфере уже есть звук.
            unsafe { self.client.Start() }.map_err(|e| format!("звук не играет: {e}"))?;
            self.started = true;
        }
        Ok(count)
    }
}

impl Sink for Playback {
    fn write(&mut self, pcm: &[u8]) -> Result<(), String> {
        let samples: Vec<f32> = pcm
            .as_chunks::<2>()
            .0
            .iter()
            .map(|b| f32::from(i16::from_le_bytes(*b)) / 32768.0)
            .collect();
        let mut done = 0;
        let mut waited = Instant::now();
        while done < samples.len() {
            let put = self.put(&samples[done..])?;
            if put > 0 {
                done += put;
                waited = Instant::now();
                continue;
            }
            if waited.elapsed() > STALL {
                return Err("звук не играет: устройство не берёт звук".into());
            }
            std::thread::sleep(Duration::from_millis(5));
        }
        Ok(())
    }

    fn pending_s(&mut self) -> f64 {
        self.padding()
            .map_or(0.0, |frames| f64::from(frames) / self.rate)
    }

    fn drain(&mut self) -> Result<(), String> {
        let started = Instant::now();
        while self.padding()? > 0 && started.elapsed() < STALL {
            std::thread::sleep(Duration::from_millis(5));
        }
        Ok(())
    }

    fn flush(&mut self) {
        // SAFETY: client инициализирован; Reset - только у остановленного потока.
        unsafe {
            let _ = self.client.Stop();
            let _ = self.client.Reset();
        }
        self.started = false;
    }
}

impl Drop for Playback {
    fn drop(&mut self) {
        // SAFETY: client инициализирован в open.
        let _ = unsafe { self.client.Stop() };
    }
}
