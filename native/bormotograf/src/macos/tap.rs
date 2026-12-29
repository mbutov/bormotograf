//! Звук выхода без BlackHole: Core Audio process tap (macOS 14.2+).
//!
//! Цепочка: описание tap (моно, все процессы, кроме исключённых) -> tap ->
//! скрытое составное устройство (часы - выход по умолчанию, вход - tap) ->
//! IOProc. IOProc идёт в потоке реального времени: он только кладёт отсчёты
//! в кольцевой буфер, забирает их оттуда основной поток (stream::pump).
//!
//! AudioHardwareCreateProcessTap и AudioHardwareDestroyProcessTap появились в
//! macOS 14.2: прямая ссылка на них не дала бы помощнику запуститься в более
//! старой системе, поэтому их адреса - через dlsym во время работы.

use std::ffi::{CStr, c_void};
use std::ptr::NonNull;

use objc2::AnyThread;
use objc2::rc::Retained;
use objc2::runtime::AnyObject;
use objc2_core_audio::{
    AudioHardwareCreateAggregateDevice, AudioHardwareDestroyAggregateDevice, AudioObjectID,
    CATapDescription, CATapMuteBehavior, kAudioAggregateDeviceIsPrivateKey,
    kAudioAggregateDeviceIsStackedKey, kAudioAggregateDeviceMainSubDeviceKey,
    kAudioAggregateDeviceNameKey, kAudioAggregateDeviceSubDeviceListKey,
    kAudioAggregateDeviceTapAutoStartKey, kAudioAggregateDeviceTapListKey,
    kAudioAggregateDeviceUIDKey, kAudioDevicePropertyDeviceUID,
    kAudioHardwarePropertyDefaultOutputDevice, kAudioHardwarePropertyTranslatePIDToProcessObject,
    kAudioObjectSystemObject, kAudioSubDeviceUIDKey, kAudioSubTapDriftCompensationKey,
    kAudioSubTapUIDKey, kAudioTapPropertyFormat,
};
use objc2_core_audio_types::{AudioStreamBasicDescription, kAudioFormatFlagIsFloat};
use objc2_core_foundation::CFDictionary;
use objc2_foundation::{NSArray, NSDictionary, NSNumber, NSString, NSUUID};

use super::ioproc::capture;
use super::property::{check, get};
use crate::TapOptions;
use crate::stream::{Outlet, watch_stdin};

type CreateTap = unsafe extern "C-unwind" fn(Option<&CATapDescription>, *mut AudioObjectID) -> i32;
type DestroyTap = unsafe extern "C-unwind" fn(AudioObjectID) -> i32;

fn symbol<T>(name: &CStr) -> Option<T> {
    // SAFETY: name - CStr с нулём в конце; dlsym только ищет символ.
    let address = unsafe { libc::dlsym(libc::RTLD_DEFAULT, name.as_ptr()) };
    // SAFETY: T - тип указателя на функцию (CreateTap или DestroyTap, оба размером с указатель),
    // адрес - не NULL адрес функции CoreAudio с этой сигнатурой (macOS 14.2+).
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
}

impl Drop for Tap {
    fn drop(&mut self) {
        // SAFETY: device и tap созданы этим же Tap и разбираются один раз, в обратном порядке
        // создания.
        unsafe {
            if self.device != 0 {
                AudioHardwareDestroyAggregateDevice(self.device);
            }
            if self.tap != 0 {
                (self.destroy)(self.tap);
            }
        }
    }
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
    // SAFETY: kAudioHardwarePropertyDefaultOutputDevice системного объекта - AudioObjectID.
    let device: AudioObjectID = unsafe {
        get::<_, ()>(
            system,
            kAudioHardwarePropertyDefaultOutputDevice,
            None,
            "выход по умолчанию",
        )?
    };
    let uid: *mut NSString =
        // SAFETY: kAudioDevicePropertyDeviceUID - CFStringRef, который вызывающий освобождает: с
        // NSString он бесплатно соединён (toll-free bridged).
        unsafe { get::<_, ()>(device, kAudioDevicePropertyDeviceUID, None, "UID выхода")? };
    // SAFETY: uid - CFStringRef со счётчиком +1 от Core Audio (правило Copy/Get свойства UID):
    // Retained забирает эту ссылку.
    unsafe { Retained::from_raw(uid) }.ok_or_else(|| "UID выхода: пусто".into())
}

/// Объекты процессов Core Audio для исключаемых pid (процесс без звука - пропускается).
fn process_objects(pids: &[i32]) -> Vec<Retained<NSNumber>> {
    let system = kAudioObjectSystemObject as AudioObjectID;
    pids.iter()
        // SAFETY: kAudioHardwarePropertyTranslatePIDToProcessObject: квалификатор - pid_t, значение
        // - AudioObjectID.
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

pub fn run(options: &TapOptions, out: &mut dyn Outlet) -> Result<(), String> {
    // следить за stdin с самого начала: запрос разрешения macOS задерживает создание tap
    let closed = watch_stdin();
    let (create, destroy) = functions()
        .ok_or("захват звука выхода без BlackHole - только с macOS 14.2 (process tap)")?;

    let excluded = NSArray::from_retained_slice(&process_objects(&options.exclude));
    // SAFETY: alloc и init - пара Objective-C: init получает только что выделенный объект; excluded
    // - NSArray<NSNumber> объектов процессов.
    let description = unsafe {
        CATapDescription::initMonoGlobalTapButExcludeProcesses(CATapDescription::alloc(), &excluded)
    };
    // SAFETY: description - живой CATapDescription, сеттеры принимают значения своих типов.
    unsafe {
        description.setName(&NSString::from_str("bormo"));
        description.setPrivate(true);
        description.setMuteBehavior(CATapMuteBehavior::Unmuted);
    }
    let mut tap = Tap {
        destroy,
        tap: 0,
        device: 0,
    };
    check(
        // SAFETY: create - AudioHardwareCreateProcessTap (CreateTap); description жив до конца
        // вызова, tap.tap - место под AudioObjectID.
        unsafe { create(Some(&description), &mut tap.tap) },
        "создание tap",
    )?;
    let format: AudioStreamBasicDescription =
        // SAFETY: kAudioTapPropertyFormat - AudioStreamBasicDescription.
        unsafe { get::<_, ()>(tap.tap, kAudioTapPropertyFormat, None, "формат tap")? };
    if format.mFormatFlags & kAudioFormatFlagIsFloat == 0 || format.mBitsPerChannel != 32 {
        return Err(format!(
            "формат tap не float32: флаги {:#x}, {} бит",
            format.mFormatFlags, format.mBitsPerChannel
        ));
    }

    let output = default_output_uid()?;
    // SAFETY: description - живой CATapDescription; UUID без побочных эффектов.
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
        // SAFETY: NSDictionary и CFDictionary - одна структура (toll-free bridged), aggregate жив,
        // пока жива ссылка.
        unsafe { &*(Retained::as_ptr(&aggregate) as *const CFDictionary) };
    check(
        // SAFETY: aggregate - словарь описания составного устройства, tap.device - место под
        // AudioObjectID.
        unsafe { AudioHardwareCreateAggregateDevice(aggregate, NonNull::from(&mut tap.device)) },
        "составное устройство",
    )?;

    let rate = format.mSampleRate;
    let out_rate = options.rate.map_or(rate, f64::from);
    eprintln!(
        "# помощник: звук выхода через process tap, {rate} Гц{}",
        if out_rate == rate {
            String::new()
        } else {
            format!(" -> {out_rate} Гц")
        }
    );
    // IOProc останавливается раньше, чем разбирается составное устройство (drop tap - после)
    capture(tap.device, rate, out_rate, &closed, true, out)
}
