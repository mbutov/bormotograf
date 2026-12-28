//! `devices`: выходы и входы звука этой машины - JSON в stdout (#232).
//!
//! Имена и id - те, что у звуковой системы (как их показывал soundcard): bormo
//! выбирает устройство по части имени или id, а запомненные устройства
//! переживают обновление.
//!
//! * Linux - описание и имя устройства PulseAudio; мониторы выходов - входы с
//!   `loopback`;
//! * Windows - имя и id конечной точки WASAPI; каждый выход ещё раз среди
//!   входов с `loopback` и тем же id (звук выхода пишет `mic --loopback`);
//! * macOS - имя и номер устройства Core Audio.

use serde::{Deserialize, Serialize};

/// Выход звука.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Output {
    pub id: String,
    pub name: String,
}

/// Вход звука: микрофон или звук выхода (монитор PulseAudio, loopback WASAPI).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Input {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub loopback: bool,
}

/// Устройства этой машины и те, что система называет устройствами по умолчанию.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct Devices {
    pub outputs: Vec<Output>,
    pub inputs: Vec<Input>,
    pub default_output: Option<String>,
    pub default_input: Option<String>,
}

impl Devices {
    /// JSON для bormo, одной строкой.
    pub fn to_json(&self) -> String {
        serde_json::to_string(self).unwrap_or_else(|_| "{}".into())
    }
}

/// Напечатать перечень в stdout.
pub fn print(devices: &Devices) -> Result<(), String> {
    use std::io::Write;

    let mut stdout = std::io::stdout().lock();
    writeln!(stdout, "{}", devices.to_json()).map_err(|e| format!("stdout: {e}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn json_round_trip() {
        let devices = Devices {
            outputs: vec![Output {
                id: "alsa_output.usb".into(),
                name: "Гарнитура \"USB\"".into(),
            }],
            inputs: vec![Input {
                id: "alsa_output.usb.monitor".into(),
                name: "Monitor of Гарнитура".into(),
                loopback: true,
            }],
            default_output: Some("alsa_output.usb".into()),
            default_input: None,
        };
        let json = devices.to_json();
        assert!(json.contains("\"default_input\":null"), "{json}");
        assert_eq!(serde_json::from_str::<Devices>(&json).unwrap(), devices);
    }

    #[test]
    fn loopback_defaults_to_false() {
        let input: Input = serde_json::from_str(r#"{"id": "1", "name": "Mic"}"#).unwrap();
        assert!(!input.loopback);
    }
}
