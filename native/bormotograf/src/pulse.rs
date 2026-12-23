//! Linux: звук через libpulse-simple (PulseAudio и PipeWire с pipewire-pulse):
//! воспроизведение для `play` и захват микрофона или выхода для `listen`.
//!
//! Библиотека загружается при запуске (dlopen), а не связывается при сборке:
//! пакет manylinux2014 собирается без неё и запускается на любом Linux, а где её
//! нет, `play` сообщает об этом, остальные команды работают.

use std::ffi::{CStr, c_char, c_int, c_void};

use libloading::{Library, Symbol};

use crate::listen::Source;
use crate::play::Sink;

const PA_STREAM_PLAYBACK: c_int = 1;
const PA_STREAM_RECORD: c_int = 2;
const PA_SAMPLE_S16LE: c_int = 3;
/// Буфер сервера при воспроизведении: помощнику на занятой машине не дали процессор на
/// столько - звук не рвётся. Перебили - буфер выбрасывается (flush), звук смолкает сразу.
const TARGET_LATENCY_S: f64 = 1.0;
const PREBUF_S: f64 = 0.05;
/// Захват отдаёт звук кусками по столько: задержка микрофона небольшая.
const FRAGMENT_S: f64 = 0.02;

#[repr(C)]
struct SampleSpec {
    format: c_int,
    rate: u32,
    channels: u8,
}

#[repr(C)]
struct BufferAttr {
    maxlength: u32,
    tlength: u32,
    prebuf: u32,
    minreq: u32,
    fragsize: u32,
}

type NewFn = unsafe extern "C" fn(
    *const c_char,
    *const c_char,
    c_int,
    *const c_char,
    *const c_char,
    *const SampleSpec,
    *const c_void,
    *const BufferAttr,
    *mut c_int,
) -> *mut c_void;
type WriteFn = unsafe extern "C" fn(*mut c_void, *const c_void, usize, *mut c_int) -> c_int;
type StreamFn = unsafe extern "C" fn(*mut c_void, *mut c_int) -> c_int;
type FreeFn = unsafe extern "C" fn(*mut c_void);
type ReadFn = unsafe extern "C" fn(*mut c_void, *mut c_void, usize, *mut c_int) -> c_int;
type LatencyFn = unsafe extern "C" fn(*mut c_void, *mut c_int) -> u64;
type StrerrorFn = unsafe extern "C" fn(c_int) -> *const c_char;

fn library() -> Result<Library, String> {
    // SAFETY: libpulse-simple при загрузке не выполняет ничего, кроме своих
    // конструкторов; загружаем по имени soname из системного каталога.
    unsafe { Library::new("libpulse-simple.so.0") }
        .map_err(|e| format!("нет libpulse-simple (PulseAudio или pipewire-pulse): {e}"))
}

/// Есть ли на этой машине чем играть.
pub fn supported() -> bool {
    library().is_ok()
}

/// Поток PulseAudio: воспроизведение или захват.
pub struct Pulse {
    library: Library,
    stream: *mut c_void,
}

/// Байт в отрезке длиной seconds при частоте rate (s16, моно).
fn bytes_for(rate: u32, seconds: f64) -> u32 {
    (f64::from(rate) * seconds) as u32 * 2
}

impl Pulse {
    /// Воспроизведение с небольшим буфером сервера (TARGET_LATENCY_S).
    pub fn playback(rate: u32) -> Result<Self, String> {
        let attr = BufferAttr {
            maxlength: u32::MAX,
            tlength: bytes_for(rate, TARGET_LATENCY_S),
            // начать, как только что-то есть: короткий ответ ("Да.") меньше буфера
            prebuf: bytes_for(rate, PREBUF_S),
            minreq: u32::MAX,
            fragsize: u32::MAX,
        };
        Self::open(PA_STREAM_PLAYBACK, None, c"bormo say", rate, &attr)
    }

    /// Захват микрофона по умолчанию или, с output, того, что играет на выходе.
    pub fn record(rate: u32, output: bool) -> Result<Self, String> {
        let attr = BufferAttr {
            maxlength: u32::MAX,
            tlength: u32::MAX,
            prebuf: u32::MAX,
            minreq: u32::MAX,
            fragsize: bytes_for(rate, FRAGMENT_S),
        };
        let device = output.then_some(c"@DEFAULT_MONITOR@");
        Self::open(PA_STREAM_RECORD, device, c"bormo listen", rate, &attr)
    }

    fn open(
        direction: c_int,
        device: Option<&CStr>,
        name: &CStr,
        rate: u32,
        attr: &BufferAttr,
    ) -> Result<Self, String> {
        let library = library()?;
        let spec = SampleSpec {
            format: PA_SAMPLE_S16LE,
            rate,
            channels: 1,
        };
        let mut error: c_int = 0;
        // SAFETY: сигнатура pa_simple_new из pulse/simple.h; строки - нулём
        // оканчивающиеся CStr, spec и attr живут до конца вызова.
        let stream = unsafe {
            let new: Symbol<NewFn> = library
                .get(b"pa_simple_new\0")
                .map_err(|e| format!("libpulse-simple без pa_simple_new: {e}"))?;
            new(
                std::ptr::null(),
                c"bormotograf".as_ptr(),
                direction,
                device.map_or(std::ptr::null(), CStr::as_ptr),
                name.as_ptr(),
                &spec,
                std::ptr::null(),
                attr,
                &mut error,
            )
        };
        if stream.is_null() {
            return Err(format!("звук не открылся: {}", strerror(error)));
        }
        Ok(Self { library, stream })
    }

    /// Захват: заполнить buf звуком (блокирует, пока не наберётся).
    pub fn read(&mut self, buf: &mut [u8]) -> Result<(), String> {
        let mut error: c_int = 0;
        // SAFETY: pa_simple_read(pa_simple*, void*, size_t, int*); buf изменяемый
        // и живёт до конца вызова, длина - его длина.
        let code = unsafe {
            let read: Symbol<ReadFn> = self
                .library
                .get(b"pa_simple_read\0")
                .map_err(|e| format!("libpulse-simple: {e}"))?;
            read(self.stream, buf.as_mut_ptr().cast(), buf.len(), &mut error)
        };
        if code < 0 {
            return Err(format!("звук не читается: {}", strerror(error)));
        }
        Ok(())
    }

    /// Задержка устройства и сервера, с: у захвата - насколько прочитанное старше "сейчас".
    pub fn latency_s(&mut self) -> f64 {
        let mut error: c_int = 0;
        // SAFETY: pa_simple_get_latency(pa_simple*, int*) -> pa_usec_t; stream открыт.
        let usec = unsafe {
            match self.library.get::<LatencyFn>(b"pa_simple_get_latency\0") {
                Ok(latency) => latency(self.stream, &mut error),
                Err(_) => return 0.0,
            }
        };
        if usec == u64::MAX {
            0.0
        } else {
            usec as f64 / 1e6
        }
    }

    fn call(&self, name: &[u8], what: &str) -> Result<(), String> {
        let mut error: c_int = 0;
        // SAFETY: pa_simple_drain и pa_simple_flush - (pa_simple*, int*) -> int,
        // stream открыт и не освобождён до drop.
        let code = unsafe {
            let function: Symbol<StreamFn> = self
                .library
                .get(name)
                .map_err(|e| format!("libpulse-simple: {e}"))?;
            function(self.stream, &mut error)
        };
        if code < 0 {
            return Err(format!("{what}: {}", strerror(error)));
        }
        Ok(())
    }
}

impl Sink for Pulse {
    fn write(&mut self, pcm: &[u8]) -> Result<(), String> {
        let mut error: c_int = 0;
        // SAFETY: pa_simple_write(pa_simple*, const void*, size_t, int*); pcm
        // живёт до конца вызова, длина - его длина.
        let code = unsafe {
            let write: Symbol<WriteFn> = self
                .library
                .get(b"pa_simple_write\0")
                .map_err(|e| format!("libpulse-simple: {e}"))?;
            write(self.stream, pcm.as_ptr().cast(), pcm.len(), &mut error)
        };
        if code < 0 {
            return Err(format!("звук не играет: {}", strerror(error)));
        }
        Ok(())
    }

    fn pending_s(&mut self) -> f64 {
        self.latency_s()
    }

    fn drain(&mut self) -> Result<(), String> {
        self.call(b"pa_simple_drain\0", "звук не доиграл")
    }

    fn flush(&mut self) {
        // не вышло выбросить буфер - звук доиграет его, меньше TARGET_LATENCY_S
        let _ = self.call(b"pa_simple_flush\0", "буфер не сброшен");
    }
}

impl Source for Pulse {
    fn read(&mut self, buf: &mut [u8]) -> Result<(), String> {
        Pulse::read(self, buf)
    }

    fn latency_s(&mut self) -> f64 {
        Pulse::latency_s(self)
    }
}

impl Drop for Pulse {
    fn drop(&mut self) {
        // SAFETY: pa_simple_free(pa_simple*); stream открыт в open и освобождается один раз.
        unsafe {
            if let Ok(free) = self.library.get::<FreeFn>(b"pa_simple_free\0") {
                free(self.stream);
            }
        }
    }
}

/// Текст ошибки PulseAudio; pa_strerror - в libpulse, её подгружает libpulse-simple.
fn strerror(code: c_int) -> String {
    // SAFETY: libpulse уже загружена как зависимость libpulse-simple; pa_strerror
    // возвращает статическую строку или NULL.
    unsafe {
        let Ok(library) = Library::new("libpulse.so.0") else {
            return format!("код {code}");
        };
        let Ok(function) = library.get::<StrerrorFn>(b"pa_strerror\0") else {
            return format!("код {code}");
        };
        let text = function(code);
        if text.is_null() {
            return format!("код {code}");
        }
        CStr::from_ptr(text).to_string_lossy().into_owned()
    }
}
