//! Файл записи, который пишет сам bormo, без ffmpeg: дорожки звука, их смесь и, в macOS, экраны.
//!
//! Дорожки называются так же, как в записи через ffmpeg: по названиям их узнаёт `transcribe`.

use std::fs::File;
use std::io::ErrorKind;
use std::path::Path;
use std::sync::{Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use super::MIX_TRACK;
use crate::files::matroska::write::{Codec, Muxer, Packet, Track};
use crate::files::opus::{Encoder, FRAME, OPUS_RATE, Purpose};

const MS_PER_S: u64 = 1000;

/// Дорожка экрана.
#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // остальные экраны пишет ffmpeg
pub struct ScreenTrack {
    pub title: String,
    pub width: u32,
    pub height: u32,
}

/// Файл записи; пишут в него сразу несколько потоков.
pub struct Writer(Mutex<State>);

struct State {
    output: Output,
    screens: Vec<ScreenTrack>,
    sounds: Vec<Sound>,
    mix: Option<Mix>,
    /// Почему писать больше нельзя.
    failure: Option<String>,
}

impl Writer {
    /// Создать файл: сначала дорожки экранов, за ними звук и, с has_mix, его смесь.
    pub fn create(
        path: &Path,
        screens: Vec<ScreenTrack>,
        sounds: &[&str],
        has_mix: bool,
    ) -> Result<Self, String> {
        let file = File::create_new(path).map_err(|e| match e.kind() {
            ErrorKind::AlreadyExists => super::taken(path),
            _ => format!("{}: {e}", path.display()),
        })?;
        let mut tracks: Vec<Option<Track>> = screens.iter().map(|_| None).collect();
        let mut sound = |title: &str| {
            let encoder = Encoder::new(Purpose::Call)?;
            let delay = encoder.lookahead()?;
            let codec = Codec::Opus { delay };
            let title = title.to_owned();
            tracks.push(Some(Track { title, codec }));
            let track = tracks.len() - 1;
            Ok::<_, String>(Sound::new(encoder, delay, track))
        };
        let sounds = sounds.iter().map(|title| sound(title));
        let sounds: Vec<Sound> = sounds.collect::<Result<_, _>>()?;
        let mix = match has_mix {
            true => Some(Mix {
                sound: sound(MIX_TRACK)?,
                waiting: [Vec::new(), Vec::new()],
            }),
            false => None,
        };
        let output = Output::new(file, tracks).map_err(|e| format!("{}: {e}", path.display()))?;
        Ok(Self(Mutex::new(State {
            output,
            screens,
            sounds,
            mix,
            failure: None,
        })))
    }

    fn state(&self) -> MutexGuard<'_, State> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Звук дорожки at, встык к прежнему.
    pub fn sound(&self, at: usize, samples: &[f32]) -> Result<(), String> {
        self.state().attempt(|state| {
            state.sounds[at].push(samples, &mut state.output)?;
            match &mut state.mix {
                Some(mix) => mix.push(at, samples, &mut state.output),
                None => Ok(()),
            }
        })
    }

    /// Экран at: настройки его H.264, содержимое avcC.
    #[cfg_attr(not(target_os = "macos"), allow(dead_code))]
    pub fn screen_opened(&self, at: usize, avcc: &[u8]) -> Result<(), String> {
        self.state().attempt(|state| {
            let ScreenTrack {
                title,
                width,
                height,
            } = &state.screens[at];
            let codec = Codec::H264 {
                width: *width,
                height: *height,
                avcc: avcc.to_owned(),
            };
            let title = title.clone();
            state.output.describe(at, Track { title, codec })
        })
    }

    /// Кадр экрана at.
    #[cfg_attr(not(target_os = "macos"), allow(dead_code))]
    pub fn frame(&self, at: usize, packet: Packet) -> Result<(), String> {
        self.state()
            .attempt(|state| state.output.push(at, packet).map_err(|e| e.to_string()))
    }

    /// Почему запись прервалась: кончилось место и т.п.
    pub fn failure(&self) -> Option<String> {
        self.state().failure.clone()
    }

    /// Дописать файл; length - длина записи.
    ///
    /// Писать в него после этого нельзя: поток, застрявший на устройстве, мог ещё остаться.
    pub fn finish(&self, length: Duration) -> Result<(), String> {
        let mut state = self.state();
        if let Some(failure) = state.failure.replace("запись закончена".into()) {
            return Err(failure);
        }
        let State {
            output,
            sounds,
            mix,
            ..
        } = &mut *state;
        for sound in sounds
            .iter_mut()
            .chain(mix.as_mut().map(|mix| &mut mix.sound))
        {
            sound.finish(output)?;
        }
        let length = u64::try_from(length.as_millis()).unwrap_or(0);
        output.finish(length).map_err(|e| e.to_string())
    }
}

impl State {
    /// После первого отказа не пробовать снова.
    fn attempt(
        &mut self,
        action: impl FnOnce(&mut Self) -> Result<(), String>,
    ) -> Result<(), String> {
        if let Some(failure) = &self.failure {
            return Err(failure.clone());
        }
        action(self).inspect_err(|failure| self.failure = Some(failure.clone()))
    }
}

/// Дорожка звука: отсчёты - в пакеты Opus.
struct Sound {
    encoder: Encoder,
    delay: u16,
    track: usize,
    waiting: Vec<f32>,
    packets: u64,
}

impl Sound {
    fn new(encoder: Encoder, delay: u16, track: usize) -> Self {
        Self {
            encoder,
            delay,
            track,
            waiting: Vec::new(),
            packets: 0,
        }
    }

    fn push(&mut self, samples: &[f32], output: &mut Output) -> Result<(), String> {
        self.waiting.extend_from_slice(samples);
        let (frames, _) = self.waiting.as_chunks::<FRAME>();
        let count = frames.len();
        for frame in frames {
            let packet = Packet {
                time: self.packets * FRAME as u64 * MS_PER_S / u64::from(OPUS_RATE),
                is_key: true,
                data: self.encoder.encode(frame)?,
            };
            self.packets += 1;
            output.push(self.track, packet).map_err(|e| e.to_string())?;
        }
        self.waiting.drain(..count * FRAME);
        Ok(())
    }

    /// Дописать остаток и то, что кодировщик ещё держит.
    fn finish(&mut self, output: &mut Output) -> Result<(), String> {
        let left = self.waiting.len() + usize::from(self.delay);
        let silence = left.next_multiple_of(FRAME) - self.waiting.len();
        self.push(&vec![0.0; silence], output)
    }
}

/// Общая дорожка: сумма отсчётов, пока они есть у обоих источников.
struct Mix {
    sound: Sound,
    waiting: [Vec<f32>; 2],
}

impl Mix {
    fn push(&mut self, at: usize, samples: &[f32], output: &mut Output) -> Result<(), String> {
        self.waiting[at].extend_from_slice(samples);
        let [a, b] = &mut self.waiting;
        let ready = a.len().min(b.len());
        let both = a.drain(..ready).zip(b.drain(..ready));
        let sum: Vec<f32> = both.map(|(a, b)| a + b).collect();
        self.sound.push(&sum, output)
    }
}

/// Файл: заголовок пишется, когда о каждой дорожке всё известно, до тех пор куски ждут.
struct Output {
    /// None - заголовок уже записан.
    file: Option<File>,
    muxer: Option<Muxer<File>>,
    /// None - экран ещё не дал ни кадра.
    tracks: Vec<Option<Track>>,
    /// Номера дорожек в файле.
    places: Vec<Option<usize>>,
    waiting: Vec<(usize, Packet)>,
}

impl Output {
    fn new(file: File, tracks: Vec<Option<Track>>) -> std::io::Result<Self> {
        let mut output = Self {
            file: Some(file),
            muxer: None,
            tracks,
            places: Vec::new(),
            waiting: Vec::new(),
        };
        output.open_if_known()?;
        Ok(output)
    }

    fn describe(&mut self, at: usize, track: Track) -> Result<(), String> {
        if self.file.is_some() {
            self.tracks[at] = Some(track);
            self.open_if_known().map_err(|e| e.to_string())?;
        }
        Ok(())
    }

    fn open_if_known(&mut self) -> std::io::Result<()> {
        match self.tracks.iter().all(Option::is_some) {
            true => self.open(),
            false => Ok(()),
        }
    }

    /// Записать заголовок с известными дорожками и всё, что ждало его.
    fn open(&mut self) -> std::io::Result<()> {
        let Some(file) = self.file.take() else {
            return Ok(());
        };
        let mut count = 0;
        let place = |track: &Option<Track>| {
            track.as_ref().map(|_| {
                count += 1;
                count - 1
            })
        };
        self.places = self.tracks.iter().map(place).collect();
        let known: Vec<Track> = self.tracks.drain(..).flatten().collect();
        self.muxer = Some(Muxer::new(file, &known)?);
        let mut waited = std::mem::take(&mut self.waiting);
        waited
            .drain(..)
            .try_for_each(|(at, packet)| self.push(at, packet))
    }

    fn push(&mut self, at: usize, packet: Packet) -> std::io::Result<()> {
        match &mut self.muxer {
            Some(muxer) => match self.places[at] {
                Some(place) => muxer.push(place, packet),
                None => Ok(()),
            },
            None => {
                self.waiting.push((at, packet));
                Ok(())
            }
        }
    }

    fn finish(&mut self, length: u64) -> std::io::Result<()> {
        self.open()?; // экран, не давший ни кадра, - без дорожки
        match self.muxer.take() {
            Some(muxer) => muxer.finish(length)?.sync_all(),
            None => Ok(()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;
    use crate::files::read;

    fn tone(hz: f32, seconds: f32) -> Vec<f32> {
        let step = std::f32::consts::TAU * hz / OPUS_RATE as f32;
        let count = (seconds * OPUS_RATE as f32) as usize;
        (0..count).map(|i| (i as f32 * step).sin() * 0.3).collect()
    }

    fn decoded(path: &Path, track: usize) -> Vec<f32> {
        let mut sound = Vec::new();
        let mut sink = |samples: &[f32]| {
            sound.extend_from_slice(samples);
            Ok(())
        };
        read::decode(path, track, OPUS_RATE, &mut sink).unwrap();
        sound
    }

    fn level(sound: &[f32]) -> f32 {
        (sound.iter().map(|x| x * x).sum::<f32>() / sound.len() as f32).sqrt()
    }

    #[test]
    fn tracks_titles_and_mix() {
        let folder = temp_dir("writer");
        let path = folder.join("a.mka");
        let writer = Writer::create(&path, Vec::new(), &["микрофон", "собеседники"], true).unwrap();
        let (mic, them) = (tone(300.0, 1.5), tone(900.0, 1.0));
        mic.chunks(1000).for_each(|x| writer.sound(0, x).unwrap());
        them.chunks(777).for_each(|x| writer.sound(1, x).unwrap());
        writer.finish(Duration::from_millis(1500)).unwrap();
        let info = read::probe(&path).unwrap();
        let titles: Vec<&str> = info.tracks.iter().map(|track| &*track.title).collect();
        assert_eq!(titles, ["микрофон", "собеседники", MIX_TRACK]);
        assert_eq!(info.duration, Some(1.5));
        let sound = decoded(&path, 0);
        // не сдвинут и не короче: хвост - меньше кадра
        assert!(
            (mic.len()..mic.len() + FRAME).contains(&sound.len()),
            "{}",
            sound.len()
        );
        let error: Vec<f32> = mic.iter().zip(&sound).map(|(a, b)| a - b).collect();
        assert!(level(&error[4800..]) < 0.03, "{}", level(&error[4800..]));
        let (one, both) = (level(&decoded(&path, 1)[4800..40000]), decoded(&path, 2));
        assert!((level(&both[4800..40000]) / one - 1.41).abs() < 0.1);
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn existing_file_kept() {
        let folder = temp_dir("writer-taken");
        let path = folder.join("a.mka");
        std::fs::write(&path, "чужое").unwrap();
        let refused = Writer::create(&path, Vec::new(), &["микрофон"], false).err();
        assert!(refused.unwrap().contains("уже есть"));
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "чужое");
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn screen_without_frames_is_omitted() {
        let folder = temp_dir("writer-screen");
        let path = folder.join("a.mkv");
        let screen = |title: &str| ScreenTrack {
            title: title.into(),
            width: 64,
            height: 48,
        };
        let screens = vec![screen("0"), screen("1")];
        let writer = Writer::create(&path, screens, &["микрофон"], false).unwrap();
        writer.sound(0, &tone(300.0, 0.5)).unwrap();
        writer.screen_opened(1, &[1, 2, 3]).unwrap();
        let packet = Packet {
            time: 0,
            is_key: true,
            data: vec![7; 10],
        };
        writer.frame(1, packet).unwrap();
        assert_eq!(std::fs::metadata(&path).unwrap().len(), 0); // первый экран ещё может ожить
        writer.finish(Duration::from_millis(500)).unwrap();
        let info = read::probe(&path).unwrap();
        assert_eq!(info.tracks.len(), 1);
        assert!(decoded(&path, 0).len() >= 24000);
        std::fs::remove_dir_all(folder).unwrap();
    }
}
