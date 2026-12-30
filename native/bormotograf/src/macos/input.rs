//! Выключатель и громкость входа: kAudioDevicePropertyMute и kAudioDevicePropertyVolumeScalar.

use objc2_core_audio::{
    AudioObjectID, AudioObjectPropertyAddress, AudioObjectPropertySelector,
    kAudioDevicePropertyMute, kAudioDevicePropertyVolumeScalar, kAudioObjectPropertyElementMain,
    kAudioObjectPropertyScopeInput,
};

use super::property;
use crate::microphone::Controls;

/// Каналы входа: у USB-гарнитур громкость бывает только у них, а не общая.
const CHANNELS: [u32; 2] = [1, 2];

pub struct InputControls(AudioObjectID);

impl InputControls {
    pub fn open(id: &str) -> Result<Self, String> {
        let id = id.parse().map_err(|_| format!("нет устройства {id}"))?;
        Ok(Self(id))
    }

    fn switch(&self) -> Result<AudioObjectPropertyAddress, String> {
        let address = address(kAudioDevicePropertyMute, kAudioObjectPropertyElementMain);
        if property::has(self.0, &address) {
            return Ok(address);
        }
        Err(format!("у микрофона {} в macOS нет выключателя", self.0))
    }

    /// Регуляторы громкости: общий или по каналам.
    fn sliders(&self) -> Result<Vec<AudioObjectPropertyAddress>, String> {
        let slider = |element| address(kAudioDevicePropertyVolumeScalar, element);
        let common = slider(kAudioObjectPropertyElementMain);
        if property::has(self.0, &common) {
            return Ok(vec![common]);
        }
        let channels = CHANNELS.map(slider).into_iter();
        let channels: Vec<_> = channels.filter(|a| property::has(self.0, a)).collect();
        if channels.is_empty() {
            return Err(format!(
                "у микрофона {} в macOS нет регулятора громкости",
                self.0
            ));
        }
        Ok(channels)
    }
}

fn address(selector: AudioObjectPropertySelector, element: u32) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress {
        mSelector: selector,
        mScope: kAudioObjectPropertyScopeInput,
        mElement: element,
    }
}

impl Controls for InputControls {
    fn muted(&mut self) -> Result<bool, String> {
        let address = self.switch()?;
        // SAFETY: kAudioDevicePropertyMute - UInt32.
        let muted: u32 =
            unsafe { property::read(self.0, &address, None::<&()>, "выключатель") }?;
        Ok(muted != 0)
    }

    fn mute(&mut self, muted: bool) -> Result<(), String> {
        let address = self.switch()?;
        // SAFETY: kAudioDevicePropertyMute - UInt32.
        unsafe { property::set(self.0, &address, &u32::from(muted), "выключатель") }
    }

    fn volume(&mut self) -> Result<f64, String> {
        let slider = self.sliders()?[0];
        // SAFETY: kAudioDevicePropertyVolumeScalar - Float32.
        let volume: f32 =
            unsafe { property::read(self.0, &slider, None::<&()>, "громкость") }?;
        Ok(volume.into())
    }

    fn set_volume(&mut self, volume: f64) -> Result<(), String> {
        self.sliders()?.iter().try_for_each(|slider| {
            // SAFETY: kAudioDevicePropertyVolumeScalar - Float32.
            unsafe { property::set(self.0, slider, &(volume as f32), "громкость") }
        })
    }
}
