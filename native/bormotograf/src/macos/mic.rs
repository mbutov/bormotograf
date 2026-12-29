//! Микрофон (любой вход Core Audio) в stdout, #115.
//!
//! Без фонового процесса bormo в macOS пишет микрофон от имени Бормотограф.app
//! (#111): этой командой помощник делает это сам, без процесса Python, -
//! запускается сразу и почти не занимает памяти. Устройство - AudioObjectID,
//! как id микрофона у soundcard; без него - вход по умолчанию.

use objc2_core_audio::{
    AudioObjectGetPropertyDataSize, AudioObjectID, AudioObjectPropertyAddress,
    kAudioDevicePropertyNominalSampleRate, kAudioDevicePropertyStreams,
    kAudioHardwarePropertyDefaultInputDevice, kAudioObjectPropertyElementMain,
    kAudioObjectPropertyScopeInput, kAudioObjectSystemObject,
};
use std::ptr::NonNull;

use super::ioproc::capture;
use super::property::get;
use crate::MicOptions;
use crate::stream::{Outlet, watch_stdin};

/// Есть ли у устройства входные потоки (иначе это выход, а не микрофон).
fn has_input(device: AudioObjectID) -> bool {
    let address = AudioObjectPropertyAddress {
        mSelector: kAudioDevicePropertyStreams,
        mScope: kAudioObjectPropertyScopeInput,
        mElement: kAudioObjectPropertyElementMain,
    };
    let mut size = 0u32;
    // SAFETY: address и size живут до конца вызова; device - номер объекта Core Audio
    // (несуществующий даёт ошибку, а не UB).
    let status = unsafe {
        AudioObjectGetPropertyDataSize(
            device,
            NonNull::from(&address),
            0,
            std::ptr::null(),
            NonNull::from(&mut size),
        )
    };
    status == 0 && size > 0
}

pub fn run(options: &MicOptions, out: &mut dyn Outlet) -> Result<(), String> {
    let closed = watch_stdin();
    if options.aec || options.speaker.is_some() {
        return Err("подавителя эха у микрофона в macOS нет: VoiceProcessingIO не вычитает эхо раздельных устройств".into());
    }
    let device = match &options.device {
        Some(device) => device
            .parse::<AudioObjectID>()
            .map_err(|_| format!("--device: в macOS - номер устройства, а не {device:?}"))?,
        // SAFETY: свойство kAudioHardwarePropertyDefaultInputDevice системного объекта -
        // AudioObjectID.
        None => unsafe {
            get::<AudioObjectID, ()>(
                kAudioObjectSystemObject as AudioObjectID,
                kAudioHardwarePropertyDefaultInputDevice,
                None,
                "вход по умолчанию",
            )?
        },
    };
    if device == 0 || !has_input(device) {
        return Err(format!("нет микрофона {device}"));
    }
    // SAFETY: свойство kAudioDevicePropertyNominalSampleRate - Float64.
    let rate: f64 = unsafe {
        get::<_, ()>(
            device,
            kAudioDevicePropertyNominalSampleRate,
            None,
            "частота входа",
        )?
    };
    let out_rate = options.rate.map_or(rate, f64::from);
    eprintln!("# помощник: микрофон {device}, {rate} Гц -> {out_rate} Гц");
    capture(device, rate, out_rate, &closed, false, out)
}
