//! macOS: перечень устройств и воспроизведение через Core Audio (#232).
//!
//! Перечень - устройства системы, как у soundcard: имя -
//! `kAudioObjectPropertyName`, id - номер устройства (AudioObjectID); выход -
//! устройство с выходными каналами, вход - с входными (у BlackHole - и то, и
//! другое). Звука выхода среди входов нет: его пишет `tap` (macOS 14.2+).
//!
//! Воспроизведение - IOProc на выходе: моно размножается по каналам
//! устройства, частота пересчитывается на его частоту; IOProc берёт звук из
//! кольцевого буфера (ждать он не может), в тишине - нули. Запускается без
//! Бормотограф.app. На выходе без входа разрешений не требует, а если у
//! устройства есть и вход (гарнитура, BlackHole), macOS спрашивает доступ к
//! микрофону, и `AudioDeviceCreateIOProcID` не возвращается до ответа (#255).

use std::ffi::c_void;
use std::ptr::NonNull;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use objc2::rc::Retained;
use objc2_core_audio::{
    AudioDeviceCreateIOProcID, AudioDeviceStart, AudioObjectGetPropertyData,
    AudioObjectGetPropertyDataSize, AudioObjectID, AudioObjectPropertyAddress,
    AudioObjectPropertyScope, AudioObjectPropertySelector, kAudioDevicePropertyNominalSampleRate,
    kAudioDevicePropertyStreamConfiguration, kAudioHardwarePropertyDefaultInputDevice,
    kAudioHardwarePropertyDefaultOutputDevice, kAudioHardwarePropertyDevices,
    kAudioObjectPropertyElementMain, kAudioObjectPropertyName, kAudioObjectPropertyScopeGlobal,
    kAudioObjectPropertyScopeInput, kAudioObjectPropertyScopeOutput, kAudioObjectSystemObject,
};
use objc2_core_audio_types::{AudioBuffer, AudioBufferList, AudioTimeStamp};
use objc2_foundation::NSString;

use super::ioproc::Running;
use super::property::{check, get};
use crate::devices::{Devices, Input, Output};
use crate::play::Sink;
use crate::stream::Resampler;

/// Звук вперёд в кольцевом буфере, с: write ждёт, пока в нём больше.
const AHEAD_S: f64 = 0.1;
/// Кольцевой буфер на столько секунд.
const RING_S: usize = 2;
/// Устройство не берёт звук дольше - ошибка.
const STALL: Duration = Duration::from_secs(5);
/// После опустевшего буфера: столько ещё звучит буфер устройства.
const DEVICE_TAIL: Duration = Duration::from_millis(50);

/// Данные свойства переменной длины (список устройств, конфигурация потоков), выровненные по 8.
fn property_words(
    object: AudioObjectID,
    selector: AudioObjectPropertySelector,
    scope: AudioObjectPropertyScope,
) -> Result<Vec<u64>, String> {
    let address = AudioObjectPropertyAddress {
        mSelector: selector,
        mScope: scope,
        mElement: kAudioObjectPropertyElementMain,
    };
    let mut size = 0u32;
    check(
        // SAFETY: address и size живут до конца вызова.
        unsafe {
            AudioObjectGetPropertyDataSize(
                object,
                NonNull::from(&address),
                0,
                std::ptr::null(),
                NonNull::from(&mut size),
            )
        },
        "свойство устройства",
    )?;
    let mut words = vec![0u64; (size as usize).div_ceil(8).max(1)];
    check(
        // SAFETY: words вмещает size байт (округлено вверх до 8), size передан как его размер.
        unsafe {
            AudioObjectGetPropertyData(
                object,
                NonNull::from(&address),
                0,
                std::ptr::null(),
                NonNull::from(&mut size),
                NonNull::new_unchecked(words.as_mut_ptr().cast()),
            )
        },
        "свойство устройства",
    )?;
    words.truncate((size as usize).div_ceil(8));
    Ok(words)
}

/// Устройства системы (номера).
fn all_devices() -> Result<Vec<AudioObjectID>, String> {
    let words = property_words(
        kAudioObjectSystemObject as AudioObjectID,
        kAudioHardwarePropertyDevices,
        kAudioObjectPropertyScopeGlobal,
    )?;
    Ok(words
        .iter()
        .flat_map(|word| [*word as u32, (*word >> 32) as u32])
        .filter(|id| *id != 0)
        .collect())
}

/// Сколько каналов у устройства в этом направлении (input или output).
fn channels(device: AudioObjectID, scope: AudioObjectPropertyScope) -> u32 {
    let Ok(words) = property_words(device, kAudioDevicePropertyStreamConfiguration, scope) else {
        return 0;
    };
    let list = words.as_ptr().cast::<AudioBufferList>();
    // SAFETY: words - AudioBufferList от Core Audio, выровненный по 8: mNumberBuffers структур
    // AudioBuffer подряд с адреса mBuffers, все внутри words (размер дал сам Core Audio).
    let buffers = unsafe {
        std::slice::from_raw_parts(
            std::ptr::addr_of!((*list).mBuffers).cast::<AudioBuffer>(),
            (*list).mNumberBuffers as usize,
        )
    };
    buffers.iter().map(|b| b.mNumberChannels).sum()
}

fn name(device: AudioObjectID) -> String {
    // SAFETY: kAudioObjectPropertyName - CFStringRef, который вызывающий освобождает; с NSString
    // он бесплатно соединён (toll-free bridged).
    let Ok(raw) =
        (unsafe { get::<*mut NSString, ()>(device, kAudioObjectPropertyName, None, "имя") })
    else {
        return String::new();
    };
    // SAFETY: строка со счётчиком +1 от Core Audio: Retained забирает эту ссылку.
    let text = unsafe { Retained::from_raw(raw) };
    text.map(|text| text.to_string()).unwrap_or_default()
}

fn default_device(selector: AudioObjectPropertySelector, what: &str) -> Option<String> {
    // SAFETY: свойства устройства по умолчанию системного объекта - AudioObjectID.
    let id: AudioObjectID = unsafe {
        get::<_, ()>(
            kAudioObjectSystemObject as AudioObjectID,
            selector,
            None,
            what,
        )
    }
    .ok()?;
    (id != 0).then(|| id.to_string())
}

/// Выходы и входы с номерами Core Audio и устройства по умолчанию.
pub fn devices() -> Result<Devices, String> {
    let mut found = Devices {
        default_output: default_device(kAudioHardwarePropertyDefaultOutputDevice, "выход"),
        default_input: default_device(kAudioHardwarePropertyDefaultInputDevice, "вход"),
        ..Devices::default()
    };
    for device in all_devices()? {
        let id = device.to_string();
        if channels(device, kAudioObjectPropertyScopeOutput) > 0 {
            found.outputs.push(Output {
                id: id.clone(),
                name: name(device),
            });
        }
        if channels(device, kAudioObjectPropertyScopeInput) > 0 {
            found.inputs.push(Input {
                id,
                name: name(device),
                loopback: false,
            });
        }
    }
    Ok(found)
}

/// Состояние IOProc воспроизведения: только его поток читает consumer.
struct Feed {
    consumer: rtrb::Consumer<f32>,
    /// Выбросить всё, что ждёт в буфере (перебили).
    flush: AtomicBool,
}

/// IOProc: Core Audio вызывает его в своём потоке реального времени за звуком для выхода.
///
/// # Safety
///
/// client - указатель на Feed из Playback::open, живой, пока IOProc не остановлен и не
/// уничтожен (Playback::drop); output - список буферов Core Audio на время вызова.
unsafe extern "C-unwind" fn feed_proc(
    _device: AudioObjectID,
    _now: NonNull<AudioTimeStamp>,
    _input: NonNull<AudioBufferList>,
    _input_time: NonNull<AudioTimeStamp>,
    output: NonNull<AudioBufferList>,
    _output_time: NonNull<AudioTimeStamp>,
    client: *mut c_void,
) -> i32 {
    // SAFETY: client - Box<Feed> из open, освобождается только после остановки IOProc; читает
    // consumer только этот поток.
    let feed = unsafe { &mut *(client as *mut Feed) };
    if feed.flush.swap(false, Ordering::SeqCst) {
        let ready = feed.consumer.slots();
        if let Ok(chunk) = feed.consumer.read_chunk(ready) {
            chunk.commit_all();
        }
    }
    let list = output.as_ptr();
    // SAFETY: Core Audio отдаёт список на время вызова: mNumberBuffers структур AudioBuffer подряд
    // с адреса mBuffers (как в ioproc.rs, #218).
    let buffers = unsafe {
        std::slice::from_raw_parts_mut(
            std::ptr::addr_of_mut!((*list).mBuffers).cast::<AudioBuffer>(),
            (*list).mNumberBuffers as usize,
        )
    };
    let Some(first) = buffers.first() else {
        return 0;
    };
    let frames = first.mDataByteSize as usize / 4 / first.mNumberChannels.max(1) as usize;
    let ready = feed.consumer.slots().min(frames);
    let chunk = feed.consumer.read_chunk(ready).ok();
    let (a, b) = chunk.as_ref().map_or((&[][..], &[][..]), |c| c.as_slices());
    for buffer in buffers.iter_mut() {
        let width = buffer.mNumberChannels.max(1) as usize;
        let count = (buffer.mDataByteSize as usize / 4).min(frames * width);
        if buffer.mData.is_null() {
            continue;
        }
        // SAFETY: формат выхода - float32 с чередованием каналов, mData вмещает mDataByteSize байт:
        // count отсчётов не больше этого.
        let data = unsafe { std::slice::from_raw_parts_mut(buffer.mData as *mut f32, count) };
        for (i, slot) in data.iter_mut().enumerate() {
            *slot = sample_at(a, b, i / width);
        }
    }
    if let Some(chunk) = chunk {
        chunk.commit_all();
    }
    0
}

/// Отсчёт frame из куска кольцевого буфера (две части подряд); дальше куска - тишина.
fn sample_at(first: &[f32], second: &[f32], frame: usize) -> f32 {
    if frame < first.len() {
        first[frame]
    } else {
        second.get(frame - first.len()).copied().unwrap_or(0.0)
    }
}

/// Воспроизведение s16le моно в выход (или выход по умолчанию).
pub struct Playback {
    running: Running,
    feed: *mut Feed,
    producer: rtrb::Producer<f32>,
    resampler: Resampler,
    device_rate: f64,
    samples: Vec<f32>,
    resampled: Vec<f32>,
}

impl Playback {
    pub fn open(rate: u32, device: Option<&str>) -> Result<Self, String> {
        let device: AudioObjectID = match device {
            Some(id) => id
                .parse()
                .map_err(|_| format!("--device: в macOS - номер устройства, а не {id:?}"))?,
            None => default_device(kAudioHardwarePropertyDefaultOutputDevice, "выход")
                .and_then(|id| id.parse().ok())
                .ok_or("нет выхода звука")?,
        };
        if channels(device, kAudioObjectPropertyScopeOutput) == 0 {
            return Err(format!("нет выхода {device}"));
        }
        // SAFETY: kAudioDevicePropertyNominalSampleRate - Float64.
        let device_rate: f64 = unsafe {
            get::<_, ()>(
                device,
                kAudioDevicePropertyNominalSampleRate,
                None,
                "частота выхода",
            )?
        };
        let (producer, consumer) = rtrb::RingBuffer::new(device_rate as usize * RING_S);
        let feed = Box::into_raw(Box::new(Feed {
            consumer,
            flush: AtomicBool::new(false),
        }));
        let mut playback = Self {
            running: Running {
                device,
                proc_id: None,
                started: false,
            },
            feed,
            producer,
            resampler: Resampler::new(f64::from(rate), device_rate),
            device_rate,
            samples: Vec::new(),
            resampled: Vec::new(),
        };
        check(
            // SAFETY: feed_proc соответствует AudioDeviceIOProc; feed живёт до Playback::drop, где
            // IOProc останавливается и уничтожается раньше освобождения feed.
            unsafe {
                AudioDeviceCreateIOProcID(
                    device,
                    Some(feed_proc),
                    feed.cast(),
                    NonNull::from(&mut playback.running.proc_id),
                )
            },
            "IOProc выхода",
        )?;
        check(
            // SAFETY: proc_id только что создан для этого устройства.
            unsafe { AudioDeviceStart(device, playback.running.proc_id) },
            "запуск выхода",
        )?;
        playback.running.started = true;
        Ok(playback)
    }

    fn queued(&self) -> usize {
        self.producer.buffer().capacity() - self.producer.slots()
    }
}

impl Sink for Playback {
    fn write(&mut self, pcm: &[u8]) -> Result<(), String> {
        self.samples.clear();
        self.samples.extend(
            pcm.as_chunks::<2>()
                .0
                .iter()
                .map(|b| f32::from(i16::from_le_bytes(*b)) / 32768.0),
        );
        self.resampled.clear();
        self.resampler.process(&self.samples, &mut self.resampled);
        let limit = (self.device_rate * AHEAD_S) as usize;
        let mut done = 0;
        let mut waited = Instant::now();
        while done < self.resampled.len() {
            let room = self.producer.slots();
            if self.queued() > limit || room == 0 {
                if waited.elapsed() > STALL {
                    return Err("звук не играет: устройство не берёт звук".into());
                }
                std::thread::sleep(Duration::from_millis(5));
                continue;
            }
            let count = room.min(self.resampled.len() - done);
            let mut chunk = self
                .producer
                .write_chunk_uninit(count)
                .map_err(|e| e.to_string())?;
            let (a, b) = chunk.as_mut_slices();
            for (slot, sample) in a
                .iter_mut()
                .chain(b.iter_mut())
                .zip(&self.resampled[done..])
            {
                slot.write(*sample);
            }
            // SAFETY: все count отсчётов куска записаны выше (zip по count местам и отсчётам).
            unsafe { chunk.commit_all() };
            done += count;
            waited = Instant::now();
        }
        Ok(())
    }

    fn pending_s(&mut self) -> f64 {
        self.queued() as f64 / self.device_rate
    }

    fn drain(&mut self) -> Result<(), String> {
        let started = Instant::now();
        while self.queued() > 0 && started.elapsed() < STALL {
            std::thread::sleep(Duration::from_millis(5));
        }
        std::thread::sleep(DEVICE_TAIL);
        Ok(())
    }

    fn flush(&mut self) {
        // SAFETY: feed живёт до drop; flush - атомарный флаг, его читает IOProc.
        unsafe { &*self.feed }.flush.store(true, Ordering::SeqCst);
        let started = Instant::now();
        // SAFETY: см. выше.
        while unsafe { &*self.feed }.flush.load(Ordering::SeqCst)
            && started.elapsed() < Duration::from_millis(200)
        {
            std::thread::sleep(Duration::from_millis(2));
        }
    }
}

impl Drop for Playback {
    fn drop(&mut self) {
        // сначала остановить и уничтожить IOProc, потом освобождать его состояние
        let running = std::mem::replace(
            &mut self.running,
            Running {
                device: 0,
                proc_id: None,
                started: false,
            },
        );
        drop(running);
        // SAFETY: feed - из Box::into_raw в open; IOProc уже остановлен и уничтожен, других
        // владельцев нет.
        drop(unsafe { Box::from_raw(self.feed) });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn samples_from_both_ring_parts_then_silence() {
        let (first, second) = ([0.1, 0.2], [0.3]);
        let got: Vec<f32> = (0..5)
            .map(|frame| sample_at(&first, &second, frame))
            .collect();
        assert_eq!(got, vec![0.1, 0.2, 0.3, 0.0, 0.0]);
    }
}
