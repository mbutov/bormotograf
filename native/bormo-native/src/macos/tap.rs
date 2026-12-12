//! Звук выхода без BlackHole: Core Audio process tap (macOS 14.2+).
//!
//! Цепочка: описание tap (моно, все процессы, кроме исключённых) -> tap ->
//! скрытое составное устройство (часы - выход по умолчанию, вход - tap) ->
//! IOProc. IOProc идёт в потоке реального времени: он только кладёт отсчёты
//! в кольцевой буфер, в stdout их пишет основной поток (stream::pump).
//!
//! AudioHardwareCreateProcessTap и AudioHardwareDestroyProcessTap появились в
//! macOS 14.2: прямая ссылка на них не дала бы помощнику запуститься в более
//! старой системе, поэтому их адреса - через dlsym во время работы.

use std::ffi::{CStr, c_void};
use std::ptr::NonNull;
use std::sync::atomic::{AtomicU64, Ordering};

use objc2::AnyThread;
use objc2::rc::Retained;
use objc2::runtime::AnyObject;
use objc2_core_audio::{
    AudioDeviceCreateIOProcID, AudioDeviceDestroyIOProcID, AudioDeviceIOProcID, AudioDeviceStart,
    AudioDeviceStop, AudioHardwareCreateAggregateDevice, AudioHardwareDestroyAggregateDevice,
    AudioObjectID, CATapDescription, CATapMuteBehavior, kAudioAggregateDeviceIsPrivateKey,
    kAudioAggregateDeviceIsStackedKey, kAudioAggregateDeviceMainSubDeviceKey,
    kAudioAggregateDeviceNameKey, kAudioAggregateDeviceSubDeviceListKey,
    kAudioAggregateDeviceTapAutoStartKey, kAudioAggregateDeviceTapListKey,
    kAudioAggregateDeviceUIDKey, kAudioDevicePropertyDeviceUID,
    kAudioHardwarePropertyDefaultOutputDevice, kAudioHardwarePropertyTranslatePIDToProcessObject,
    kAudioObjectSystemObject, kAudioSubDeviceUIDKey, kAudioSubTapDriftCompensationKey,
    kAudioSubTapUIDKey, kAudioTapPropertyFormat,
};
use objc2_core_audio_types::{
    AudioBufferList, AudioStreamBasicDescription, AudioTimeStamp, kAudioFormatFlagIsFloat,
};
use objc2_core_foundation::CFDictionary;
use objc2_foundation::{NSArray, NSDictionary, NSNumber, NSString, NSUUID};

use super::property::{check, get};
use crate::TapOptions;
use crate::stream::{Resampler, pump, watch_stdin};

type CreateTap = unsafe extern "C-unwind" fn(Option<&CATapDescription>, *mut AudioObjectID) -> i32;
type DestroyTap = unsafe extern "C-unwind" fn(AudioObjectID) -> i32;

const RING_S: usize = 4; // буфер на столько секунд: основной поток может задуматься, IOProc - нет

fn symbol<T>(name: &CStr) -> Option<T> {
    let address = unsafe { libc::dlsym(libc::RTLD_DEFAULT, name.as_ptr()) };
    (!address.is_null()).then(|| unsafe { std::mem::transmute_copy::<*mut c_void, T>(&address) })
}

fn functions() -> Option<(CreateTap, DestroyTap)> {
    Some((
        symbol(c"AudioHardwareCreateProcessTap")?,
        symbol(c"AudioHardwareDestroyProcessTap")?,
    ))
}

pub fn supported() -> bool {
    functions().is_some()
}

/// Объекты Core Audio, которые надо разобрать в обратном порядке.
struct Tap {
    destroy: DestroyTap,
    tap: AudioObjectID,
    device: AudioObjectID,
    proc_id: AudioDeviceIOProcID,
    started: bool,
}

impl Drop for Tap {
    fn drop(&mut self) {
        unsafe {
            if self.started {
                AudioDeviceStop(self.device, self.proc_id);
            }
            if self.proc_id.is_some() {
                AudioDeviceDestroyIOProcID(self.device, self.proc_id);
            }
            if self.device != 0 {
                AudioHardwareDestroyAggregateDevice(self.device);
            }
            if self.tap != 0 {
                (self.destroy)(self.tap);
            }
        }
    }
}

/// Состояние IOProc: только его поток пишет в producer.
struct Capture {
    producer: rtrb::Producer<f32>,
    dropped: AtomicU64,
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
    let buffers =
        unsafe { std::slice::from_raw_parts(list.mBuffers.as_ptr(), list.mNumberBuffers as usize) };
    // моно-tap - один буфер с одним каналом; иначе каналы смешиваются (буферы и чередование)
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

fn key(name: &CStr) -> Retained<NSString> {
    NSString::from_str(name.to_str().unwrap_or_default())
}

fn dictionary(pairs: &[(&CStr, &AnyObject)]) -> Retained<NSDictionary<NSString, AnyObject>> {
    let keys: Vec<Retained<NSString>> = pairs.iter().map(|(k, _)| key(k)).collect();
    let keys: Vec<&NSString> = keys.iter().map(|k| &**k).collect();
    let values: Vec<&AnyObject> = pairs.iter().map(|(_, v)| *v).collect();
    NSDictionary::from_slices(&keys, &values)
}

/// UID выхода по умолчанию: его часы ведут составное устройство.
fn default_output_uid() -> Result<Retained<NSString>, String> {
    let system = kAudioObjectSystemObject as AudioObjectID;
    let device: AudioObjectID = unsafe {
        get::<_, ()>(
            system,
            kAudioHardwarePropertyDefaultOutputDevice,
            None,
            "выход по умолчанию",
        )?
    };
    let uid: *mut NSString =
        unsafe { get::<_, ()>(device, kAudioDevicePropertyDeviceUID, None, "UID выхода")? };
    unsafe { Retained::from_raw(uid) }.ok_or_else(|| "UID выхода: пусто".into())
}

/// Объекты процессов Core Audio для исключаемых pid (процесс без звука - пропускается).
fn process_objects(pids: &[i32]) -> Vec<Retained<NSNumber>> {
    let system = kAudioObjectSystemObject as AudioObjectID;
    pids.iter()
        .filter_map(|pid| unsafe {
            get::<AudioObjectID, i32>(
                system,
                kAudioHardwarePropertyTranslatePIDToProcessObject,
                Some(pid),
                "процесс",
            )
            .ok()
        })
        .filter(|object| *object != 0)
        .map(NSNumber::new_u32)
        .collect()
}

pub fn run(options: &TapOptions) -> Result<(), String> {
    // следить за stdin с самого начала: запрос разрешения macOS задерживает создание tap
    let closed = watch_stdin();
    let (create, destroy) = functions()
        .ok_or("захват звука выхода без BlackHole - только с macOS 14.2 (process tap)")?;

    let excluded = NSArray::from_retained_slice(&process_objects(&options.exclude));
    let description = unsafe {
        CATapDescription::initMonoGlobalTapButExcludeProcesses(CATapDescription::alloc(), &excluded)
    };
    unsafe {
        description.setName(&NSString::from_str("bormo"));
        description.setPrivate(true);
        description.setMuteBehavior(CATapMuteBehavior::Unmuted);
    }
    let mut tap = Tap {
        destroy,
        tap: 0,
        device: 0,
        proc_id: None,
        started: false,
    };
    check(
        unsafe { create(Some(&description), &mut tap.tap) },
        "создание tap",
    )?;
    let format: AudioStreamBasicDescription =
        unsafe { get::<_, ()>(tap.tap, kAudioTapPropertyFormat, None, "формат tap")? };
    if format.mFormatFlags & kAudioFormatFlagIsFloat == 0 || format.mBitsPerChannel != 32 {
        return Err(format!(
            "формат tap не float32: флаги {:#x}, {} бит",
            format.mFormatFlags, format.mBitsPerChannel
        ));
    }

    let output = default_output_uid()?;
    let tap_uid = unsafe { description.UUID() }.UUIDString();
    let aggregate_uid = NSUUID::new().UUIDString();
    let yes = NSNumber::new_bool(true);
    let no = NSNumber::new_bool(false);
    let sub_device = dictionary(&[(kAudioSubDeviceUIDKey, &output)]);
    let sub_tap = dictionary(&[
        (kAudioSubTapUIDKey, &tap_uid),
        (kAudioSubTapDriftCompensationKey, &yes),
    ]);
    let sub_devices = NSArray::from_retained_slice(&[sub_device]);
    let sub_taps = NSArray::from_retained_slice(&[sub_tap]);
    let name = NSString::from_str("bormo tap");
    let aggregate = dictionary(&[
        (kAudioAggregateDeviceNameKey, &name),
        (kAudioAggregateDeviceUIDKey, &aggregate_uid),
        (kAudioAggregateDeviceMainSubDeviceKey, &output),
        (kAudioAggregateDeviceIsPrivateKey, &yes),
        (kAudioAggregateDeviceIsStackedKey, &no),
        (kAudioAggregateDeviceTapAutoStartKey, &yes),
        (kAudioAggregateDeviceSubDeviceListKey, &sub_devices),
        (kAudioAggregateDeviceTapListKey, &sub_taps),
    ]);
    let aggregate: &CFDictionary =
        unsafe { &*(Retained::as_ptr(&aggregate) as *const CFDictionary) };
    check(
        unsafe { AudioHardwareCreateAggregateDevice(aggregate, NonNull::from(&mut tap.device)) },
        "составное устройство",
    )?;

    let rate = format.mSampleRate;
    let (producer, consumer) = rtrb::RingBuffer::new(rate as usize * RING_S);
    let capture = Box::into_raw(Box::new(Capture {
        producer,
        dropped: AtomicU64::new(0),
    }));
    let result = (|| {
        check(
            unsafe {
                AudioDeviceCreateIOProcID(
                    tap.device,
                    Some(io_proc),
                    capture.cast(),
                    NonNull::from(&mut tap.proc_id),
                )
            },
            "IOProc",
        )?;
        check(
            unsafe { AudioDeviceStart(tap.device, tap.proc_id) },
            "запуск захвата",
        )?;
        tap.started = true;
        let out_rate = options.rate.map_or(rate, f64::from);
        eprintln!(
            "# bormo-native: звук выхода через process tap, {rate} Гц{}",
            if out_rate == rate {
                String::new()
            } else {
                format!(" -> {out_rate} Гц")
            }
        );
        pump(consumer, Resampler::new(rate, out_rate), out_rate, &closed)
    })();
    drop(tap); // сначала остановить IOProc, потом освобождать его состояние
    let capture = unsafe { Box::from_raw(capture) };
    let dropped = capture.dropped.load(Ordering::Relaxed);
    if dropped > 0 {
        eprintln!("# bormo-native: потеряно {dropped} отсчётов - stdout не успевал");
    }
    result
}
