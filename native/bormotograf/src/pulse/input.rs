//! Выключатель и громкость входа: у клиента крейта таких команд нет, поэтому - своё соединение и
//! сообщения протокола.

use std::io::BufReader;
use std::os::unix::net::UnixStream;

use pulseaudio::protocol::{
    self, ChannelVolume, Command, CommandReply, Prop, Props, ProtocolError, SetDeviceMuteParams,
    SetDeviceVolumeParams, SourceInfo, Volume,
};

use super::{CString, cookie, socket};
use crate::microphone::Controls;

pub struct InputControls {
    socket: BufReader<UnixStream>,
    version: u16,
    source: CString,
}

impl InputControls {
    pub fn open(id: &str) -> Result<Self, String> {
        let source = CString::new(id).map_err(|_| format!("недопустимое имя {id:?}"))?;
        let mut controls = Self {
            socket: BufReader::new(socket()?),
            version: protocol::MAX_VERSION,
            source,
        };
        let auth = protocol::AuthParams {
            version: protocol::MAX_VERSION,
            supports_shm: false,
            supports_memfd: false,
            cookie: cookie().unwrap_or_default(),
        };
        let server: protocol::AuthReply = controls.asked(Command::Auth(auth))?;
        controls.version = server.version.min(protocol::MAX_VERSION);
        let mut props = Props::new();
        props.set(Prop::ApplicationName, c"bormotograf");
        let _: protocol::SetClientNameReply = controls.asked(Command::SetClientName(props))?;
        Ok(controls)
    }

    fn send(&mut self, command: &Command) -> Result<(), String> {
        protocol::write_command_message(self.socket.get_mut(), 0, command, self.version)
            .map_err(|e| self.problem(&e))
    }

    fn asked<R: CommandReply>(&mut self, command: Command) -> Result<R, String> {
        self.send(&command)?;
        let reply = protocol::read_reply_message(&mut self.socket, self.version);
        reply.map(|(_, reply)| reply).map_err(|e| self.problem(&e))
    }

    fn told(&mut self, command: Command) -> Result<(), String> {
        self.send(&command)?;
        let done = protocol::read_ack_message(&mut self.socket);
        done.map(|_| ()).map_err(|e| self.problem(&e))
    }

    fn problem(&self, error: &ProtocolError) -> String {
        format!("звуковой сервер, вход {:?}: {error}", self.source)
    }

    fn info(&mut self) -> Result<SourceInfo, String> {
        self.asked(Command::GetSourceInfo(protocol::GetSourceInfo {
            index: None,
            name: Some(self.source.clone()),
        }))
    }
}

impl Controls for InputControls {
    fn muted(&mut self) -> Result<bool, String> {
        Ok(self.info()?.muted)
    }

    fn mute(&mut self, mute: bool) -> Result<(), String> {
        self.told(Command::SetSourceMute(SetDeviceMuteParams {
            device_index: None,
            device_name: Some(self.source.clone()),
            mute,
        }))
    }

    fn volume(&mut self) -> Result<f64, String> {
        Ok(loudest(&self.info()?.cvolume))
    }

    fn set_volume(&mut self, volume: f64) -> Result<(), String> {
        let now = self.info()?.cvolume;
        self.told(Command::SetSourceVolume(SetDeviceVolumeParams {
            device_index: None,
            device_name: Some(self.source.clone()),
            volume: scaled(&now, volume),
        }))
    }
}

/// Громкость самого громкого канала.
fn loudest(volume: &ChannelVolume) -> f64 {
    let channels = volume.channels().iter().map(Volume::as_u32);
    f64::from(channels.max().unwrap_or_default()) / f64::from(Volume::NORM.as_u32())
}

/// Самый громкий канал - volume, остальные - в прежнем отношении к нему.
fn scaled(now: &ChannelVolume, volume: f64) -> ChannelVolume {
    let loudest = loudest(now);
    let mut scaled = ChannelVolume::empty();
    for channel in now.channels() {
        let share = match loudest {
            0.0 => 1.0,
            _ => f64::from(channel.as_u32()) / f64::from(Volume::NORM.as_u32()) / loudest,
        };
        let raw = share * volume * f64::from(Volume::NORM.as_u32());
        scaled.push(Volume::from_u32_clamped(raw.round() as u32));
    }
    scaled
}

#[cfg(test)]
mod tests {
    use super::*;

    fn volumes(raw: &[u32]) -> ChannelVolume {
        let mut volumes = ChannelVolume::empty();
        raw.iter()
            .for_each(|&raw| volumes.push(Volume::from_u32_clamped(raw)));
        volumes
    }

    #[test]
    fn balance_kept_and_original_exact() {
        let original = volumes(&[26214, 13107]);
        let louder = scaled(&original, 0.56);
        assert_eq!(louder, volumes(&[36700, 18350]));
        let back: f64 = format!("{:.6}", loudest(&original)).parse().unwrap();
        assert_eq!(scaled(&louder, back), original);
        assert_eq!(scaled(&volumes(&[0, 0]), 0.5), volumes(&[32768, 32768]));
    }
}
