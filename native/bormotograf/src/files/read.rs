//! Чтение файлов звука и видео: заголовок (`probe`) и звук дорожки (`decode`).
//!
//! Контейнеры и кодеки - symphonia, Opus - libopus, AAC всех видов - rusty_aac,
//! названия дорожек и длительность Matroska - свой разбор заголовка.

use std::fs::File;
use std::io::Seek;
use std::path::Path;

use symphonia::core::codecs::audio::well_known::{
    CODEC_ID_AAC, CODEC_ID_FLAC, CODEC_ID_MP3, CODEC_ID_OPUS, CODEC_ID_PCM_S32LE, CODEC_ID_VORBIS,
};
use symphonia::core::codecs::audio::{AudioCodecId, AudioCodecParameters, AudioDecoderOptions};
use symphonia::core::codecs::registry::CodecRegistry;
use symphonia::core::errors::Error;
use symphonia::core::formats::probe::Hint;
use symphonia::core::formats::{FormatOptions, FormatReader, Track};
use symphonia::core::io::MediaSourceStream;
use symphonia::core::meta::MetadataOptions;
use symphonia::core::packet::Packet;
use symphonia_adapter_libopus::OpusDecoder;

use super::resample::{Resampler, Sink};
use super::{FileError, matroska, mp4};

/// Звуковая дорожка файла.
pub struct TrackInfo {
    /// Название ("" - без названия): у Matroska - элемент Name.
    pub title: String,
    pub codec: String,
    pub rate: Option<u32>,
    pub channels: Option<usize>,
}

/// Заголовок файла.
pub struct FileInfo {
    /// Длительность в секундах; None - в заголовке её нет.
    pub duration: Option<f64>,
    /// Звуковые дорожки по порядку.
    pub tracks: Vec<TrackInfo>,
}

/// Что отрезать от декодированного звука дорожки по заголовку контейнера.
#[derive(Debug, Default, Clone, Copy, PartialEq)]
pub struct Trim {
    /// Секунд в начале: задержка кодировщика.
    pub skip: f64,
    /// Секунд звука после неё; None - до конца.
    pub length: Option<f64>,
}

/// Чем кончилось чтение звука дорожки.
pub struct Decoded {
    /// Отсчётов с частотой вывода.
    pub frames: u64,
    /// Файл оборван: звук до этого места, дальше - ошибка контейнера.
    pub truncated: bool,
}

/// Заголовок файла: длительность и звуковые дорожки.
pub fn probe(path: &Path) -> Result<FileInfo, FileError> {
    let opened = Opened::new(path)?;
    let tracks = opened
        .audio
        .iter()
        .map(|track| {
            let params = audio_params(track);
            TrackInfo {
                title: opened.title(track.id),
                codec: codec_name(params.codec),
                rate: params.sample_rate,
                channels: params.channels.as_ref().map(|c| c.count()),
            }
        })
        .collect();
    let duration = match &opened.matroska {
        Some(header) => header.duration,
        None => (0..opened.audio.len())
            .filter_map(|i| opened.trim(i).length.or_else(|| seconds(&opened.audio[i])))
            .reduce(f64::max),
    };
    Ok(FileInfo { duration, tracks })
}

/// Звук дорожки `index` (по порядку среди звуковых) - моно с частотой `rate` в `sink`.
pub fn decode(path: &Path, index: usize, rate: u32, sink: &mut Sink) -> Result<Decoded, FileError> {
    let mut opened = Opened::new(path)?;
    let track = opened
        .audio
        .get(index)
        .cloned()
        .ok_or_else(|| FileError::no_audio(path, index))?;
    let mut decoder =
        TrackDecoder::new(audio_params(&track)).map_err(|e| FileError::unreadable(path, &e))?;
    let mut mono = Mono::new(rate, opened.trim(index));
    let mut truncated = false;
    loop {
        let packet = match opened.format.next_packet() {
            Ok(Some(packet)) => packet,
            Ok(None) => break,
            Err(e) if mono.started() => {
                truncated = !matches!(e, Error::ResetRequired);
                break;
            }
            Err(e) => return Err(FileError::unreadable(path, &e.to_string())),
        };
        if packet.track_id != track.id {
            continue;
        }
        if let Some(block) = decoder.decode(&packet) {
            mono.push(&block, sink).map_err(|e| FileError::output(&e))?;
        }
    }
    if !mono.started() {
        let reason = decoder.last_error.unwrap_or_else(|| "нет звука".into());
        return Err(FileError::unreadable(path, &reason));
    }
    let frames = mono.finish(sink).map_err(|e| FileError::output(&e))?;
    Ok(Decoded { frames, truncated })
}

/// Открытый файл: symphonia и свой разбор заголовков Matroska и MP4.
struct Opened {
    format: Box<dyn FormatReader>,
    audio: Vec<Track>,
    matroska: Option<matroska::Header>,
    /// Правки звуковых дорожек MP4 по порядку; None - не MP4.
    mp4: Option<Vec<Trim>>,
}

impl Opened {
    fn new(path: &Path) -> Result<Self, FileError> {
        let mut file = File::open(path).map_err(|e| FileError::open(path, &e))?;
        let matroska = matroska::read(&mut file);
        let mp4 = file.rewind().ok().and_then(|()| mp4::read(&mut file));
        let file = File::open(path).map_err(|e| FileError::open(path, &e))?;
        let source = MediaSourceStream::new(Box::new(file), Default::default());
        let format = symphonia::default::get_probe()
            .probe(
                &Hint::new(),
                source,
                FormatOptions::default(),
                MetadataOptions::default(),
            )
            .map_err(|e| FileError::unreadable(path, &e.to_string()))?;
        let audio = format
            .tracks()
            .iter()
            .filter(|t| t.codec_params.as_ref().and_then(|c| c.audio()).is_some())
            .cloned()
            .collect();
        Ok(Self {
            format,
            audio,
            matroska,
            mp4,
        })
    }

    /// Что отрезать у звуковой дорожки `index`.
    ///
    /// Opus отрезает задержку (pre-skip из OpusHead) сам, остальным кодекам
    /// её отрезает помощник: в MP4 - по списку правок, в Matroska - по CodecDelay.
    fn trim(&self, index: usize) -> Trim {
        let Some(track) = self.audio.get(index) else {
            return Trim::default();
        };
        if audio_params(track).codec == CODEC_ID_OPUS {
            return Trim::default();
        }
        if let Some(trims) = &self.mp4 {
            return trims.get(index).copied().unwrap_or_default();
        }
        let delay_ns = self.matroska.as_ref().and_then(|h| {
            h.audio
                .iter()
                .find(|t| t.number == u64::from(track.id))
                .map(|t| t.codec_delay_ns)
        });
        Trim {
            skip: delay_ns.unwrap_or(0) as f64 / NANOS_PER_SECOND,
            length: None,
        }
    }

    fn title(&self, id: u32) -> String {
        self.matroska
            .as_ref()
            .and_then(|h| h.audio.iter().find(|t| t.number == u64::from(id)))
            .map(|t| t.name.clone())
            .unwrap_or_default()
    }
}

fn audio_params(track: &Track) -> AudioCodecParameters {
    track
        .codec_params
        .as_ref()
        .and_then(|c| c.audio())
        .cloned()
        .unwrap_or_default()
}

/// Длительность дорожки по заголовку.
fn seconds(track: &Track) -> Option<f64> {
    let rate = audio_params(track).sample_rate;
    match (track.num_frames, rate) {
        (Some(frames), Some(rate)) if rate > 0 => Some(frames as f64 / f64::from(rate)),
        _ => track
            .time_base
            .zip(track.duration)
            .and_then(|(base, duration)| base.calc_duration(duration))
            .map(|t| t.as_secs_f64()),
    }
}

fn codec_name(codec: AudioCodecId) -> String {
    let name = match codec {
        CODEC_ID_OPUS => "opus",
        CODEC_ID_VORBIS => "vorbis",
        CODEC_ID_MP3 => "mp3",
        CODEC_ID_AAC => "aac",
        CODEC_ID_FLAC => "flac",
        // well_known: PCM всех видов - от PCM_S32LE до VORBIS
        other if (CODEC_ID_PCM_S32LE..CODEC_ID_VORBIS).contains(&other) => "pcm",
        other => return other.to_string(),
    };
    name.into()
}

const NANOS_PER_SECOND: f64 = 1e9;

/// Отсчёты одного декодированного пакета.
struct Block {
    rate: u32,
    channels: usize,
    /// Отсчёты по кадрам, каналы чередуются.
    samples: Vec<f32>,
}

/// Декодер дорожки (стратегия): AAC - rusty_aac, остальное - кодеки symphonia.
enum Codec {
    Symphonia(Box<dyn symphonia::core::codecs::audio::AudioDecoder>),
    Aac(Box<rusty_aac::AacDecoder>),
}

struct TrackDecoder {
    codec: Codec,
    /// Последняя ошибка испорченного пакета: если звука не было совсем, она - причина.
    last_error: Option<String>,
    buffer: Vec<f32>,
}

impl TrackDecoder {
    fn new(params: AudioCodecParameters) -> Result<Self, String> {
        let codec = if params.codec == CODEC_ID_AAC {
            let config = match params.extra_data.as_deref() {
                Some(config) if !config.is_empty() => config.to_vec(),
                // ADTS: заголовки кадров снимает symphonia, конфигурация - по ним
                _ => rusty_aac::audio_specific_config_bytes(
                    params.sample_rate.unwrap_or_default(),
                    params.channels.as_ref().map_or(1, |c| c.count() as u16),
                ),
            };
            let decoder =
                rusty_aac::AacDecoder::with_config_bytes(&config).map_err(|e| e.to_string())?;
            Codec::Aac(Box::new(decoder))
        } else {
            let decoder = codecs()
                .make_audio_decoder(&params, &AudioDecoderOptions::default())
                .map_err(|e| format!("кодек {}: {e}", codec_name(params.codec)))?;
            Codec::Symphonia(decoder)
        };
        Ok(Self {
            codec,
            last_error: None,
            buffer: Vec::new(),
        })
    }

    /// Звук пакета; испорченный пакет пропускается, как в ffmpeg.
    fn decode(&mut self, packet: &Packet) -> Option<Block> {
        let result = match &mut self.codec {
            Codec::Symphonia(decoder) => match decoder.decode(packet) {
                Ok(decoded) => {
                    decoded.copy_to_vec_interleaved(&mut self.buffer);
                    Ok(Block {
                        rate: decoded.spec().rate(),
                        channels: decoded.spec().channels().count(),
                        samples: std::mem::take(&mut self.buffer),
                    })
                }
                Err(e) => Err(e.to_string()),
            },
            Codec::Aac(decoder) => decoder
                .decode(&packet.data, None)
                .map(|a| Block {
                    rate: a.sample_rate,
                    channels: usize::from(a.channels),
                    samples: a.samples,
                })
                .map_err(|e| e.to_string()),
        };
        result.map_err(|e| self.last_error = Some(e)).ok()
    }
}

fn codecs() -> CodecRegistry {
    let mut registry = CodecRegistry::new();
    registry.register_audio_decoder::<OpusDecoder>();
    symphonia::default::register_enabled_codecs(&mut registry);
    registry
}

/// Сведение каналов в один, правки контейнера и пересчёт частоты; ресемплер -
/// по частоте первого блока.
struct Mono {
    rate: u32,
    trim: Trim,
    resampler: Option<Resampler>,
    mono: Vec<f32>,
    /// Сколько отсчётов с частотой файла ещё отрезать в начале.
    skip_left: u64,
    /// Сколько ещё отдать; None - до конца.
    left: Option<u64>,
}

impl Mono {
    fn new(rate: u32, trim: Trim) -> Self {
        Self {
            rate,
            trim,
            resampler: None,
            mono: Vec::new(),
            skip_left: 0,
            left: None,
        }
    }

    fn started(&self) -> bool {
        self.resampler.is_some()
    }

    fn push(&mut self, block: &Block, sink: &mut Sink) -> std::io::Result<()> {
        if block.channels == 0 || block.rate == 0 || block.samples.is_empty() {
            return Ok(());
        }
        if self.resampler.is_none() {
            self.start(block.rate)?;
        }
        let scale = 1.0 / block.channels as f32;
        let frames = block.samples.chunks_exact(block.channels);
        let skip = usize::try_from(self.skip_left)
            .unwrap_or(usize::MAX)
            .min(frames.len());
        self.skip_left -= skip as u64;
        let take = self
            .left
            .map_or(usize::MAX, |n| usize::try_from(n).unwrap_or(usize::MAX));
        self.mono.clear();
        self.mono.extend(
            frames
                .skip(skip)
                .take(take)
                .map(|frame| frame.iter().sum::<f32>() * scale),
        );
        if let Some(left) = self.left.as_mut() {
            *left -= self.mono.len() as u64;
        }
        let resampler = self.resampler.as_mut().expect("создан в start");
        resampler.push(&self.mono, sink)
    }

    fn start(&mut self, rate: u32) -> std::io::Result<()> {
        self.resampler = Some(Resampler::new(rate, self.rate).map_err(std::io::Error::other)?);
        self.skip_left = frames_at(self.trim.skip, rate);
        self.left = self.trim.length.map(|seconds| frames_at(seconds, rate));
        Ok(())
    }

    /// Дописать хвост; возвращает число отданных отсчётов.
    fn finish(&mut self, sink: &mut Sink) -> std::io::Result<u64> {
        let Some(resampler) = self.resampler.as_mut() else {
            return Ok(0);
        };
        resampler.finish(sink)?;
        Ok(resampler.frames_out())
    }
}

/// Секунды в отсчёты с частотой `rate`.
fn frames_at(seconds: f64, rate: u32) -> u64 {
    (seconds * f64::from(rate)).round().max(0.0) as u64
}
