//! Выключатель и громкость входа - IAudioEndpointVolume его конечной точки.

use windows::Win32::Media::Audio::Endpoints::IAudioEndpointVolume;
use windows::Win32::Media::Audio::eCapture;
use windows::Win32::System::Com::CLSCTX_ALL;

use super::wasapi;
use crate::microphone::Controls;

pub struct InputControls(IAudioEndpointVolume);

impl InputControls {
    pub fn open(id: &str) -> Result<Self, String> {
        wasapi::com()?;
        let device = wasapi::find(eCapture, Some(id))?;
        // SAFETY: device - живой интерфейс, COM включён в этом потоке.
        let volume = unsafe { device.Activate(CLSCTX_ALL, None) };
        volume.map(Self).map_err(|e| problem(&e))
    }
}

fn problem(error: &windows::core::Error) -> String {
    format!("выключатель и громкость микрофона: {error}")
}

impl Controls for InputControls {
    fn muted(&mut self) -> Result<bool, String> {
        // SAFETY: живой интерфейс.
        let muted = unsafe { self.0.GetMute() };
        muted.map(|muted| muted.as_bool()).map_err(|e| problem(&e))
    }

    fn mute(&mut self, muted: bool) -> Result<(), String> {
        // SAFETY: живой интерфейс; источник изменения (GUID) не задан.
        unsafe { self.0.SetMute(muted, std::ptr::null()) }.map_err(|e| problem(&e))
    }

    fn volume(&mut self) -> Result<f64, String> {
        // SAFETY: живой интерфейс.
        let volume = unsafe { self.0.GetMasterVolumeLevelScalar() };
        volume.map(f64::from).map_err(|e| problem(&e))
    }

    fn set_volume(&mut self, volume: f64) -> Result<(), String> {
        // SAFETY: живой интерфейс; источник изменения (GUID) не задан.
        unsafe {
            self.0
                .SetMasterVolumeLevelScalar(volume as f32, std::ptr::null())
        }
        .map_err(|e| problem(&e))
    }
}
