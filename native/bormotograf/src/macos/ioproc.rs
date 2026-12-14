//! Вход устройства Core Audio в stdout: IOProc кладёт отсчёты в кольцевой
//! буфер (он идёт в потоке реального времени и ждать не может), основной поток
//! пишет их в stdout (stream::pump). Общее у `tap` (составное устройство с
//! process tap) и `mic` (микрофон).

use std::ffi::c_void;
use std::ptr::NonNull;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};

use objc2_core_audio::{
    AudioDeviceCreateIOProcID, AudioDeviceDestroyIOProcID, AudioDeviceIOProcID, AudioDeviceStart,
    AudioDeviceStop, AudioObjectID,
};
use objc2_core_audio_types::{AudioBufferList, AudioTimeStamp};

use super::property::check;
use crate::stream::{Resampler, pump};

const RING_S: usize = 4; // буфер на столько секунд: основной поток может задуматься, IOProc - нет

/// Состояние IOProc: только его поток пишет в producer.
struct Capture {
    producer: rtrb::Producer<f32>,
    dropped: AtomicU64,
    /// Брать только последний буфер: у составного устройства с process tap входы устройства
    /// вывода (микрофон гарнитуры) идут раньше tap, и смесь подмешивала бы их к звуку выхода (#151).
    only_last: bool,
}

unsafe extern "C-unwind" fn io_proc(
    _device: AudioObjectID,
    _now: NonNull<AudioTimeStamp>,
    input: NonNull<AudioBufferList>,
    _input_time: NonNull<AudioTimeStamp>,
    _output: NonNull<AudioBufferList>,
    _output_time: NonNull<AudioTimeStamp>,
    client: *mut c_void,
) -> i32 {
    let capture = unsafe { &mut *(client as *mut Capture) };
    let list = unsafe { input.as_ref() };
    let all =
        unsafe { std::slice::from_raw_parts(list.mBuffers.as_ptr(), list.mNumberBuffers as usize) };
    let buffers = if capture.only_last && !all.is_empty() {
        &all[all.len() - 1..]
    } else {
        all
    };
    // моно - один буфер с одним каналом; иначе каналы смешиваются (буферы и чередование)
    let channels: usize = buffers
        .iter()
        .map(|b| b.mNumberChannels.max(1) as usize)
        .sum();
    let Some(first) = buffers.first() else {
        return 0;
    };
    let frames = first.mDataByteSize as usize / 4 / first.mNumberChannels.max(1) as usize;
    let Ok(mut chunk) = capture.producer.write_chunk_uninit(frames) else {
        capture.dropped.fetch_add(frames as u64, Ordering::Relaxed);
        return 0;
    };
    let (a, b) = chunk.as_mut_slices();
    for (frame, slot) in a.iter_mut().chain(b.iter_mut()).enumerate() {
        let mut sum = 0.0f32;
        for buffer in buffers {
            let width = buffer.mNumberChannels.max(1) as usize;
            if buffer.mData.is_null() || (buffer.mDataByteSize as usize) < (frame + 1) * width * 4 {
                continue;
            }
            let data = buffer.mData as *const f32;
            for channel in 0..width {
                sum += unsafe { *data.add(frame * width + channel) };
            }
        }
        slot.write(sum / channels as f32);
    }
    unsafe { chunk.commit_all() };
    0
}

/// IOProc устройства и его остановка в обратном порядке.
struct Running {
    device: AudioObjectID,
    proc_id: AudioDeviceIOProcID,
    started: bool,
}

impl Drop for Running {
    fn drop(&mut self) {
        unsafe {
            if self.started {
                AudioDeviceStop(self.device, self.proc_id);
            }
            if self.proc_id.is_some() {
                AudioDeviceDestroyIOProcID(self.device, self.proc_id);
            }
        }
    }
}

/// Вход device (частота rate) - в stdout моно с частотой out_rate, пока не закрыт stdin (closed).
/// only_last - только последний входной буфер (tap составного устройства), иначе смесь всех.
pub fn capture(
    device: AudioObjectID,
    rate: f64,
    out_rate: f64,
    closed: &AtomicBool,
    only_last: bool,
) -> Result<(), String> {
    let (producer, consumer) = rtrb::RingBuffer::new(rate as usize * RING_S);
    let state = Box::into_raw(Box::new(Capture {
        producer,
        dropped: AtomicU64::new(0),
        only_last,
    }));
    let mut running = Running {
        device,
        proc_id: None,
        started: false,
    };
    let result = (|| {
        check(
            unsafe {
                AudioDeviceCreateIOProcID(
                    device,
                    Some(io_proc),
                    state.cast(),
                    NonNull::from(&mut running.proc_id),
                )
            },
            "IOProc",
        )?;
        check(
            unsafe { AudioDeviceStart(device, running.proc_id) },
            "запуск захвата",
        )?;
        running.started = true;
        pump(consumer, Resampler::new(rate, out_rate), out_rate, closed)
    })();
    drop(running); // сначала остановить IOProc, потом освобождать его состояние
    let state = unsafe { Box::from_raw(state) };
    let dropped = state.dropped.load(Ordering::Relaxed);
    if dropped > 0 {
        eprintln!("# помощник: потеряно {dropped} отсчётов - stdout не успевал");
    }
    result
}
