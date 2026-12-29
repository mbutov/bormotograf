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
use objc2_core_audio_types::{AudioBuffer, AudioBufferList, AudioTimeStamp};

use super::property::check;
use crate::stream::{Outlet, Resampler, pump};

const RING_S: usize = 4; // буфер на столько секунд: основной поток может задуматься, IOProc - нет

/// Состояние IOProc: только его поток пишет в producer.
struct Capture {
    producer: rtrb::Producer<f32>,
    dropped: AtomicU64,
    /// Брать только последний буфер: у составного устройства с process tap входы устройства
    /// вывода (микрофон гарнитуры) идут раньше tap, и смесь подмешивала бы их к звуку выхода (#151).
    only_last: bool,
}

/// IOProc: Core Audio вызывает его в своём потоке реального времени с входом устройства.
///
/// # Safety
///
/// client - указатель на Capture из capture(), живой, пока IOProc не остановлен и не
/// уничтожен (Running::drop - раньше Box::from_raw); input - список буферов Core Audio на
/// время вызова.
unsafe extern "C-unwind" fn io_proc(
    _device: AudioObjectID,
    _now: NonNull<AudioTimeStamp>,
    input: NonNull<AudioBufferList>,
    _input_time: NonNull<AudioTimeStamp>,
    _output: NonNull<AudioBufferList>,
    _output_time: NonNull<AudioTimeStamp>,
    client: *mut c_void,
) -> i32 {
    // SAFETY: client - Box<Capture> из capture(), освобождается только после остановки
    // IOProc; пишет в него только этот поток (единственный вызов IOProc за раз).
    let capture = unsafe { &mut *(client as *mut Capture) };
    // mBuffers объявлен массивом из одного элемента, а буферов mNumberBuffers: срез берётся от
    // указателя на весь список, а не от ссылки на его первый элемент - ссылка на один элемент
    // не даёт права читать соседние (#218).
    let list = input.as_ptr();
    // SAFETY: Core Audio отдаёт список на время вызова: mNumberBuffers структур AudioBuffer
    // подряд с адреса mBuffers, выровненных как AudioBuffer; список не меняется, пока мы читаем.
    let all = unsafe {
        let count = (*list).mNumberBuffers as usize;
        std::slice::from_raw_parts(
            std::ptr::addr_of!((*list).mBuffers).cast::<AudioBuffer>(),
            count,
        )
    };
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
                // SAFETY: формат входа - float32 с чередованием каналов (так его открывает
                // capture), mData не NULL и вмещает (frame + 1) * width отсчётов - проверено выше.
                sum += unsafe { *data.add(frame * width + channel) };
            }
        }
        slot.write(sum / channels as f32);
    }
    // SAFETY: все отсчёты куска записаны в цикле выше (a и b пройдены целиком).
    unsafe { chunk.commit_all() };
    0
}

/// IOProc устройства и его остановка в обратном порядке.
pub(super) struct Running {
    pub(super) device: AudioObjectID,
    pub(super) proc_id: AudioDeviceIOProcID,
    pub(super) started: bool,
}

impl Drop for Running {
    fn drop(&mut self) {
        // SAFETY: device и proc_id - из AudioDeviceCreateIOProcID этого же Running; останавливается
        // только запущенный, уничтожается только созданный, каждый - один раз.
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

/// Вход device (частота rate) - в out моно с частотой out_rate, пока не закрыт stdin (closed).
/// only_last - только последний входной буфер (tap составного устройства), иначе смесь всех.
pub fn capture(
    device: AudioObjectID,
    rate: f64,
    out_rate: f64,
    closed: &AtomicBool,
    only_last: bool,
    out: &mut dyn Outlet,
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
            // SAFETY: io_proc соответствует AudioDeviceIOProc; state живёт до Box::from_raw ниже,
            // то есть дольше IOProc (его останавливает и уничтожает drop(running) раньше).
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
            // SAFETY: proc_id только что создан для этого устройства.
            unsafe { AudioDeviceStart(device, running.proc_id) },
            "запуск захвата",
        )?;
        running.started = true;
        pump(
            consumer,
            Resampler::new(rate, out_rate),
            out_rate,
            closed,
            &mut |_| Ok(()),
            out,
        )
    })();
    drop(running); // сначала остановить IOProc, потом освобождать его состояние
    // SAFETY: state - из Box::into_raw выше; IOProc уже остановлен и уничтожен (drop(running)),
    // других владельцев нет.
    let state = unsafe { Box::from_raw(state) };
    let dropped = state.dropped.load(Ordering::Relaxed);
    if dropped > 0 {
        eprintln!("# помощник: потеряно {dropped} отсчётов - вывод не успевал");
    }
    result
}
