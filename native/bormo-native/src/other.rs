//! Linux и Windows: своих возможностей у помощника пока нет, звук выхода bormo
//! пишет через soundcard (monitor-источник PulseAudio, WASAPI loopback).

use crate::TapOptions;

pub fn tap_supported() -> bool {
    false
}

pub fn tap(_options: &TapOptions) -> Result<(), String> {
    Err(
        "захват звука выхода помощником есть только в macOS 14.2+, здесь его пишет bormo сам"
            .into(),
    )
}
