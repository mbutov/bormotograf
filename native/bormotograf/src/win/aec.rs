//! Микрофон с системным подавителем эха Windows (DMO Voice Capture,
//! CLSID_CWMAudioAEC), #104 шаг 4.
//!
//! Объект сам открывает микрофон и выход (режим источника, SINGLE_CHANNEL_AEC):
//! образец эха - всё, что играет на этом выходе, от любой программы. Отдаёт
//! 16 кГц, 16 бит, моно; помощник пишет его в stdout float32 с запрошенной
//! частотой, как `tap` и `mic` в macOS. Устройства - id конечных точек WASAPI
//! (как у soundcard), без них - микрофон и выход по умолчанию.
//!
//! Описание объекта и его свойств:
//! https://learn.microsoft.com/en-us/windows/win32/medfound/voicecapturedmo
//! Рабочий пример режима источника на C++:
//! https://github.com/dashandeda/aecmicarray

use std::io::Write;
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use windows::Win32::Foundation::PROPERTYKEY;
use windows::Win32::Media::Audio::{
    AUDCLNT_BUFFERFLAGS_SILENT, AUDCLNT_SHAREMODE_SHARED, DEVICE_STATE_ACTIVE, EDataFlow,
    IAudioClient, IAudioRenderClient, IMMDevice, IMMDeviceEnumerator, MMDeviceEnumerator,
    WAVE_FORMAT_PCM, WAVEFORMATEX, eCapture, eConsole, eRender,
};
use windows::Win32::Media::DxMediaObjects::{
    DMO_MEDIA_TYPE, DMO_OUTPUT_DATA_BUFFER, DMO_OUTPUT_DATA_BUFFERF_INCOMPLETE, IMediaBuffer,
    IMediaBuffer_Impl, IMediaObject, MoFreeMediaType, MoInitMediaType,
};
use windows::Win32::Media::MediaFoundation::{
    CWMAudioAEC, FORMAT_WaveFormatEx, MEDIASUBTYPE_PCM, MEDIATYPE_Audio, SINGLE_CHANNEL_AEC,
};
use windows::Win32::System::Com::StructuredStorage::PROPVARIANT;
use windows::Win32::System::Com::{
    CLSCTX_ALL, CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED, CoCreateInstance, CoInitializeEx,
    CoTaskMemFree,
};
use windows::Win32::System::Variant::{VT_BOOL, VT_I4};
use windows::Win32::UI::Shell::PropertiesSystem::IPropertyStore;
use windows::core::{GUID, Interface, implement};

use crate::MicOptions;
use crate::stream::{Resampler, watch_stdin};

const AEC_RATE: u32 = 16000;
/// ProcessOutput: на выходе ничего не играет, образца эха нет.
const NO_LOOPBACK: u32 = 0x87CC000A;
/// Забирать результат так часто: объект копит у себя около секунды.
const POLL: Duration = Duration::from_millis(10);

/// Свойства подавителя (wmcodecdsp.h): одна группа, номера с 2.
const AEC_KEYS: GUID = GUID::from_u128(0x6f52c567_0360_4bd2_9617_ccbf1421c939);
const SYSTEM_MODE: PROPERTYKEY = PROPERTYKEY {
    fmtid: AEC_KEYS,
    pid: 2,
};
const DEVICE_INDEXES: PROPERTYKEY = PROPERTYKEY {
    fmtid: AEC_KEYS,
    pid: 4,
};
const FEATURE_MODE: PROPERTYKEY = PROPERTYKEY {
    fmtid: AEC_KEYS,
    pid: 5,
};
const FEATR_AGC: PROPERTYKEY = PROPERTYKEY {
    fmtid: AEC_KEYS,
    pid: 9,
};

/// Буфер, в который объект кладёт результат (IMediaBuffer).
#[implement(IMediaBuffer)]
struct Buffer {
    /// Размер не меняется: указатель на данные, отданный объекту, остаётся верным.
    data: Mutex<Vec<u8>>,
    length: AtomicU32,
}

impl Buffer {
    fn new(size: usize) -> Self {
        Self {
            data: Mutex::new(vec![0; size]),
            length: AtomicU32::new(0),
        }
    }
}

impl IMediaBuffer_Impl for Buffer_Impl {
    fn SetLength(&self, length: u32) -> windows::core::Result<()> {
        self.length.store(length, Ordering::SeqCst);
        Ok(())
    }

    fn GetMaxLength(&self) -> windows::core::Result<u32> {
        Ok(self.data.lock().map_or(0, |d| d.len() as u32))
    }

    fn GetBufferAndLength(
        &self,
        buffer: *mut *mut u8,
        length: *mut u32,
    ) -> windows::core::Result<()> {
        // SAFETY: buffer и length - NULL или указатели вызывающего (объект DMO) на место под
        // значение; указатель на данные остаётся верным, пока жив Buffer: размер Vec не меняется.
        unsafe {
            if !buffer.is_null() {
                *buffer = self
                    .data
                    .lock()
                    .map_or(std::ptr::null_mut(), |mut d| d.as_mut_ptr());
            }
            if !length.is_null() {
                *length = self.length.load(Ordering::SeqCst);
            }
        }
        Ok(())
    }
}

fn int(value: i32) -> PROPVARIANT {
    let mut v = PROPVARIANT::default();
    // SAFETY: PROPVARIANT::default - VT_EMPTY; пишем тип VT_I4 и значение той же ветви объединения.
    unsafe {
        let inner = &mut *v.Anonymous.Anonymous;
        inner.vt = VT_I4;
        inner.Anonymous.lVal = value;
    }
    v
}

fn boolean(value: bool) -> PROPVARIANT {
    let mut v = PROPVARIANT::default();
    // SAFETY: PROPVARIANT::default - VT_EMPTY; пишем тип VT_BOOL и значение той же ветви
    // объединения.
    unsafe {
        let inner = &mut *v.Anonymous.Anonymous;
        inner.vt = VT_BOOL;
        inner.Anonymous.boolVal =
            windows::Win32::Foundation::VARIANT_BOOL(if value { -1 } else { 0 });
    }
    v
}

fn same_id(device: &IMMDevice, id: &str) -> bool {
    // SAFETY: device - живой интерфейс IMMDevice.
    let Ok(name) = (unsafe { device.GetId() }) else {
        return false;
    };
    // SAFETY: name - строка из GetId с нулём в конце, освобождается ниже.
    let same = unsafe { name.to_string() }
        .ok()
        .is_some_and(|name| name.eq_ignore_ascii_case(id));
    // SAFETY: строку GetId выделяет CoTaskMemAlloc, освобождается один раз, после чтения.
    unsafe { CoTaskMemFree(Some(name.0 as *const _)) }; // строку GetId освобождает вызывающий (#154)
    same
}

/// Устройство по id (без учёта регистра: в Windows id пишут и так, и так) и его номер в списке
/// активных конечных точек - так их считает подавитель; None в номере - это устройство по умолчанию.
/// Устройству по умолчанию номер не нужен: свой номер выхода по умолчанию подавитель не находит
/// (AEERR_ITEM_NOT_FOUND, 0x887C001A), а -1 работает.
fn find_device(
    flow: EDataFlow,
    id: Option<&str>,
    what: &str,
) -> Result<(IMMDevice, Option<u32>), String> {
    let error = |e: windows::core::Error| format!("список устройств: {e}");
    // SAFETY: COM инициализирован в этом потоке (CoInitializeEx в run или render_silence);
    // интерфейсы живут до конца блока, аргументы - значения своих типов.
    unsafe {
        let enumerator: IMMDeviceEnumerator =
            CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL).map_err(error)?;
        let default = enumerator.GetDefaultAudioEndpoint(flow, eConsole);
        let Some(id) = id else {
            return Ok((default.map_err(error)?, None));
        };
        if let Ok(default) = default
            && same_id(&default, id)
        {
            return Ok((default, None));
        }
        let devices = enumerator
            .EnumAudioEndpoints(flow, DEVICE_STATE_ACTIVE)
            .map_err(error)?;
        let count = devices.GetCount().map_err(error)?;
        (0..count)
            .find_map(|i| {
                devices
                    .Item(i)
                    .ok()
                    .filter(|d| same_id(d, id))
                    .map(|d| (d, Some(i)))
            })
            .ok_or_else(|| format!("нет устройства {what} {id}"))
    }
}

/// Номер для подавителя: -1 - по умолчанию.
fn index(found: Option<u32>) -> i32 {
    found.map_or(-1, |i| i as i32)
}

/// Тишина на выход, пока пишется микрофон: если на выходе ничего не играет, подавителю не из чего
/// взять образец эха, и он не отдаёт и микрофон (ProcessOutput - NO_LOOPBACK, 0x87CC000A). Так же
/// держит воспроизведение открытым WebRTC. Возвращается, когда тишина пошла (или не смогла).
fn keep_render_alive(id: Option<String>, stop: Arc<AtomicBool>) -> std::thread::JoinHandle<()> {
    let (ready, started) = std::sync::mpsc::channel();
    let thread = std::thread::spawn(move || {
        if let Err(e) = render_silence(id.as_deref(), &stop, &ready) {
            eprintln!(
                "# помощник: тишина на выход: {e} - без звука на выходе подавитель не отдаёт микрофон"
            );
            let _ = ready.send(());
        }
    });
    let _ = started.recv_timeout(Duration::from_secs(2));
    thread
}

fn render_silence(
    id: Option<&str>,
    stop: &AtomicBool,
    ready: &std::sync::mpsc::Sender<()>,
) -> Result<(), String> {
    fn error(what: &'static str) -> impl Fn(windows::core::Error) -> String {
        move |e| format!("{what}: {e}")
    }
    // SAFETY: COM инициализируется в этом потоке первым же вызовом; format из GetMixFormat
    // освобождается CoTaskMemFree один раз после Initialize; GetBuffer и ReleaseBuffer - парами на
    // свободное место буфера.
    unsafe {
        CoInitializeEx(None, COINIT_MULTITHREADED)
            .ok()
            .map_err(error("COM"))?;
        let (device, _) = find_device(eRender, id, "выхода")?;
        let client: IAudioClient = device.Activate(CLSCTX_ALL, None).map_err(error("выход"))?;
        let format = client.GetMixFormat().map_err(error("формат выхода"))?;
        let started = client
            .Initialize(AUDCLNT_SHAREMODE_SHARED, 0, 2_000_000, 0, format, None) // буфер 0.2 с
            .map_err(error("выход"));
        CoTaskMemFree(Some(format as *const _));
        started?;
        let size = client.GetBufferSize().map_err(error("выход"))?;
        let render: IAudioRenderClient = client.GetService().map_err(error("выход"))?;
        client.Start().map_err(error("выход"))?;
        let _ = ready.send(());
        while !stop.load(Ordering::SeqCst) {
            let free = size - client.GetCurrentPadding().map_err(error("выход"))?;
            if free > 0 {
                render.GetBuffer(free).map_err(error("выход"))?;
                render
                    .ReleaseBuffer(free, AUDCLNT_BUFFERFLAGS_SILENT.0 as u32)
                    .map_err(error("выход"))?;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        let _ = client.Stop();
    }
    Ok(())
}

pub fn run(options: &MicOptions) -> Result<(), String> {
    let closed = watch_stdin();
    // SAFETY: инициализация COM в этом потоке, без указателей.
    unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) }
        .ok()
        .map_err(|e| format!("COM: {e}"))?;
    let mic = index(find_device(eCapture, options.device.as_deref(), "входа")?.1);
    let speaker = index(find_device(eRender, options.speaker.as_deref(), "выхода")?.1);
    let stop_render = Arc::new(AtomicBool::new(false));
    let render = keep_render_alive(options.speaker.clone(), stop_render.clone());
    let aec = create_canceller(mic, speaker)?;
    let out_rate = options.rate.map_or(AEC_RATE as f64, f64::from);
    eprintln!(
        "# помощник: микрофон с подавителем эха Windows (микрофон {mic}, выход {speaker}), {AEC_RATE} Гц -> {out_rate} Гц"
    );
    set_output_format(&aec)?;
    let buffer: IMediaBuffer = Buffer::new(AEC_RATE as usize * 2).into(); // секунда
    let mut output = Output::new(out_rate);
    while !closed.load(Ordering::SeqCst) {
        if !drain(&aec, &buffer, &render, &mut output)? {
            break; // читатель закрыл трубу
        }
        std::thread::sleep(POLL);
    }
    // SAFETY: aec - живой объект, ресурсы потока выделены в set_output_format.
    let _ = unsafe { aec.FreeStreamingResources() };
    stop_render.store(true, Ordering::SeqCst);
    let _ = render.join();
    Ok(())
}

/// Подавитель эха Windows (DMO Voice Capture) для микрофона mic и выхода speaker
/// (номера устройств, -1 - по умолчанию), без автоусиления.
fn create_canceller(mic: i32, speaker: i32) -> Result<IMediaObject, String> {
    // SAFETY: COM инициализирован в run; CWMAudioAEC - класс DMO Voice Capture.
    let aec: IMediaObject = unsafe { CoCreateInstance(&CWMAudioAEC, None, CLSCTX_INPROC_SERVER) }
        .map_err(|e| format!("подавитель эха Windows: {e}"))?;
    let props: IPropertyStore = aec
        .cast()
        .map_err(|e| format!("свойства подавителя: {e}"))?;
    // SAFETY: props - свойства живого объекта подавителя, значения - PROPVARIANT нужных типов (int,
    // boolean).
    unsafe {
        props
            .SetValue(&SYSTEM_MODE, &int(SINGLE_CHANNEL_AEC.0))
            .map_err(|e| format!("режим подавителя: {e}"))?;
        // старшие 16 бит - выход, младшие - микрофон; -1 - по умолчанию
        let indexes = ((speaker as u32) << 16) | (mic as u32 & 0xffff);
        props
            .SetValue(&DEVICE_INDEXES, &int(indexes as i32))
            .map_err(|e| format!("устройства подавителя: {e}"))?;
        // без автоусиления: громкость bormo подстраивает сам (--mic-gain)
        props
            .SetValue(&FEATURE_MODE, &boolean(true))
            .map_err(|e| format!("настройки подавителя: {e}"))?;
        props
            .SetValue(&FEATR_AGC, &boolean(false))
            .map_err(|e| format!("автоусиление: {e}"))?;
    }
    Ok(aec)
}

/// Выход подавителя - PCM 16 бит, моно, AEC_RATE; ресурсы для потока.
fn set_output_format(aec: &IMediaObject) -> Result<(), String> {
    let mut media = DMO_MEDIA_TYPE::default();
    // SAFETY: media инициализируется MoInitMediaType с местом под WAVEFORMATEX и освобождается
    // MoFreeMediaType после SetOutputType; pbFormat указывает на это место.
    unsafe {
        MoInitMediaType(&mut media, size_of::<WAVEFORMATEX>() as u32)
            .map_err(|e| format!("формат: {e}"))?;
        media.majortype = MEDIATYPE_Audio;
        media.subtype = MEDIASUBTYPE_PCM;
        media.lSampleSize = 0;
        media.bFixedSizeSamples = true.into();
        media.bTemporalCompression = false.into();
        media.formattype = FORMAT_WaveFormatEx;
        *(media.pbFormat as *mut WAVEFORMATEX) = WAVEFORMATEX {
            wFormatTag: WAVE_FORMAT_PCM as u16,
            nChannels: 1,
            nSamplesPerSec: AEC_RATE,
            nAvgBytesPerSec: AEC_RATE * 2,
            nBlockAlign: 2,
            wBitsPerSample: 16,
            cbSize: 0,
        };
        let set = aec.SetOutputType(0, Some(&media), 0);
        let _ = MoFreeMediaType(&mut media);
        set.map_err(|e| format!("формат подавителя: {e}"))?;
        aec.AllocateStreamingResources()
            .map_err(|e| format!("запуск подавителя: {e}"))?;
    }
    Ok(())
}

/// Звук подавителя - в stdout: float32 в нужной частоте.
struct Output {
    resampler: Resampler,
    samples: Vec<f32>,
    resampled: Vec<f32>,
    bytes: Vec<u8>,
    stdout: std::io::StdoutLock<'static>,
}

impl Output {
    fn new(rate: f64) -> Self {
        Self {
            resampler: Resampler::new(AEC_RATE as f64, rate),
            samples: Vec::new(),
            resampled: Vec::new(),
            bytes: Vec::new(),
            stdout: std::io::stdout().lock(),
        }
    }

    /// Записать кусок s16le; false - читатель закрыл трубу.
    fn write(&mut self, pcm: &[u8]) -> bool {
        self.samples.clear();
        // по байтам, а не приведением указателя к *const i16: буфер Vec<u8> выровнен по байту (#218)
        self.samples.extend(
            pcm.as_chunks::<2>()
                .0
                .iter()
                .map(|b| i16::from_le_bytes(*b) as f32 / 32768.0),
        );
        self.resampled.clear();
        self.resampler.process(&self.samples, &mut self.resampled);
        self.bytes.clear();
        for s in &self.resampled {
            self.bytes.extend_from_slice(&s.to_le_bytes());
        }
        self.stdout
            .write_all(&self.bytes)
            .and_then(|()| self.stdout.flush())
            .is_ok()
    }
}

/// Забрать у подавителя всё готовое; false - читатель закрыл трубу.
fn drain(
    aec: &IMediaObject,
    buffer: &IMediaBuffer,
    render: &std::thread::JoinHandle<()>,
    output: &mut Output,
) -> Result<bool, String> {
    loop {
        // SAFETY: buffer - наш IMediaBuffer, SetLength только меняет число.
        unsafe { buffer.SetLength(0) }.map_err(|e| e.to_string())?;
        let mut out = [DMO_OUTPUT_DATA_BUFFER {
            pBuffer: std::mem::ManuallyDrop::new(Some(buffer.clone())),
            ..Default::default()
        }];
        let mut status = 0u32;
        // SAFETY: out - один буфер выхода с нашим IMediaBuffer, status - живая переменная; aec -
        // живой объект с заданным форматом.
        let result = unsafe { aec.ProcessOutput(0, &mut out, &mut status) };
        let flags = out[0].dwStatus;
        // SAFETY: pBuffer - ManuallyDrop с клоном интерфейса, освобождается один раз, после
        // ProcessOutput.
        unsafe { std::mem::ManuallyDrop::drop(&mut out[0].pBuffer) };
        match result {
            // тишина на выход прервалась (устройство пропало): подавитель больше ничего не
            // отдаст - ошибка, а не молчание без конца потока (#154)
            Err(e) if e.code().0 as u32 == NO_LOOPBACK && render.is_finished() => {
                return Err("тишина на выход прервалась - подавитель не отдаёт микрофон".into());
            }
            // на выходе ещё ничего не играет (тишина только запускается) - данных пока нет
            Err(e) if e.code().0 as u32 == NO_LOOPBACK => return Ok(true),
            other => other.map_err(|e| format!("подавитель эха: {e}"))?,
        }
        let mut data = std::ptr::null_mut();
        let mut length = 0u32;
        // SAFETY: data и length - живые локальные переменные под ответ.
        unsafe { buffer.GetBufferAndLength(Some(&mut data), Some(&mut length)) }
            .map_err(|e| e.to_string())?;
        if length > 0 {
            // SAFETY: data - указатель на данные нашего Buffer (Vec<u8> на секунду звука), length -
            // сколько байт в нём записал подавитель, не больше размера Vec.
            let pcm = unsafe { std::slice::from_raw_parts(data as *const u8, length as usize) };
            if !output.write(pcm) {
                return Ok(false);
            }
        }
        if flags & DMO_OUTPUT_DATA_BUFFERF_INCOMPLETE.0 as u32 == 0 {
            return Ok(true);
        }
    }
}
