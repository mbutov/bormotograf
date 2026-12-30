//! Запись Matroska: дорожки Opus и H.264, оглавление (Cues) в конце.
//!
//! Файл годен и недописанным: процесс сняли - остаётся всё до последнего кластера, нет только
//! длительности и оглавления.

use std::collections::VecDeque;
use std::io::{Seek, SeekFrom, Write};

use super::{
    AUDIO_TRACK_TYPE, CLUSTER, CODEC_DELAY, DEFAULT_TIMECODE_SCALE, DURATION, EBML, INFO, NAME,
    SEGMENT, TIMECODE_SCALE, TRACK_ENTRY, TRACK_NUMBER, TRACK_TYPE, TRACKS,
};
use crate::files::opus;

const EBML_VERSION: u32 = 0x4286;
const EBML_READ_VERSION: u32 = 0x42F7;
const EBML_MAX_ID_LENGTH: u32 = 0x42F2;
const EBML_MAX_SIZE_LENGTH: u32 = 0x42F3;
const DOC_TYPE: u32 = 0x4282;
const DOC_TYPE_VERSION: u32 = 0x4287;
const DOC_TYPE_READ_VERSION: u32 = 0x4285;
const VOID: u32 = 0xEC;
const SEEK_HEAD: u32 = 0x114D_9B74;
const SEEK: u32 = 0x4DBB;
const SEEK_ID: u32 = 0x53AB;
const SEEK_POSITION: u32 = 0x53AC;
const MUXING_APP: u32 = 0x4D80;
const WRITING_APP: u32 = 0x5741;
const TRACK_UID: u32 = 0x73C5;
const FLAG_LACING: u32 = 0x9C;
const LANGUAGE: u32 = 0x22_B59C;
const CODEC_ID: u32 = 0x86;
const CODEC_PRIVATE: u32 = 0x63A2;
const SEEK_PRE_ROLL: u32 = 0x56BB;
const VIDEO: u32 = 0xE0;
const PIXEL_WIDTH: u32 = 0xB0;
const PIXEL_HEIGHT: u32 = 0xBA;
const AUDIO: u32 = 0xE1;
const SAMPLING_FREQUENCY: u32 = 0xB5;
const CHANNELS: u32 = 0x9F;
const TIMECODE: u32 = 0xE7;
const SIMPLE_BLOCK: u32 = 0xA3;
const CUES: u32 = 0x1C53_BB6B;
const CUE_POINT: u32 = 0xBB;
const CUE_TIME: u32 = 0xB3;
const CUE_TRACK_POSITIONS: u32 = 0xB7;
const CUE_TRACK: u32 = 0xF7;
const CUE_CLUSTER_POSITION: u32 = 0xF1;

const APP: &str = concat!("bormotograf ", env!("CARGO_PKG_VERSION"));
const VIDEO_TRACK_TYPE: u64 = 1;
/// Язык дорожек не известен: без этого Matroska считает его английским.
const UNKNOWN_LANGUAGE: &[u8] = b"und";
/// Размер ещё не известен: файл дописывается.
const UNKNOWN_SIZE: u64 = 0x01FF_FFFF_FFFF_FFFF;
/// Место под SeekHead с тремя записями: id, размер и три Seek по 21 байту.
const SEEK_HEAD_BYTES: usize = 4 + 1 + 3 * 21;
/// Место под Duration: id, размер и число.
const DURATION_BYTES: usize = 2 + 1 + 8;
const KEY_FRAME: u8 = 0x80;
/// Кластер пишется целиком, когда в нём столько времени: больше при сбое не потеряется.
const CLUSTER_MS: i64 = 2000;
/// Дорожка отстала больше чем на столько - остальные её не ждут.
const HOLD_MS: u64 = 10_000;

/// Что в дорожке.
pub enum Codec {
    /// Opus 48 кГц, моно; delay - задержка кодировщика в отсчётах.
    Opus { delay: u16 },
    /// H.264, avcc - содержимое avcC.
    H264 {
        width: u32,
        height: u32,
        avcc: Vec<u8>,
    },
}

pub struct Track {
    pub title: String,
    pub codec: Codec,
}

/// Кусок дорожки: пакет Opus или кадр H.264.
pub struct Packet {
    /// Время от начала файла, мс.
    pub time: u64,
    pub is_key: bool,
    pub data: Vec<u8>,
}

/// Файл, в который пишутся дорожки.
pub struct Muxer<W> {
    out: W,
    /// Где в файле начинается содержимое Segment: от него считаются места в SeekHead и Cues.
    base: u64,
    info: u64,
    duration: u64,
    tracks: u64,
    queues: Vec<Queue>,
    cluster: Option<Cluster>,
    cues: Vec<Cue>,
    /// Дорожка, по которой оглавление: видео, а без него первая.
    main: usize,
    end: u64,
}

/// Куски дорожки, ещё не попавшие в файл.
#[derive(Default)]
struct Queue {
    packets: VecDeque<Packet>,
    is_over: bool,
}

struct Cluster {
    time: u64,
    blocks: Vec<u8>,
    /// Время первого куска главной дорожки, с которого можно начать показ.
    cue: Option<u64>,
}

struct Cue {
    time: u64,
    position: u64,
}

impl<W: Write + Seek> Muxer<W> {
    /// Записать заголовок; out - пустой файл.
    pub fn new(mut out: W, tracks: &[Track]) -> std::io::Result<Self> {
        out.write_all(&ebml_header())?;
        out.write_all(&id_bytes(SEGMENT))?;
        out.write_all(&UNKNOWN_SIZE.to_be_bytes())?;
        let base = out.stream_position()?;
        out.write_all(&void(SEEK_HEAD_BYTES))?;
        let info = out.stream_position()?;
        // длительность - последней: её место известно
        let fields = [
            uint(TIMECODE_SCALE, DEFAULT_TIMECODE_SCALE),
            element(MUXING_APP, APP.as_bytes()),
            element(WRITING_APP, APP.as_bytes()),
            void(DURATION_BYTES),
        ];
        out.write_all(&element(INFO, &fields.concat()))?;
        let tracks_at = out.stream_position()?;
        let entries = tracks.iter().enumerate();
        let entries: Vec<u8> = entries.flat_map(|(at, track)| entry(at, track)).collect();
        out.write_all(&element(TRACKS, &entries))?;
        let is_video = |track: &Track| matches!(track.codec, Codec::H264 { .. });
        Ok(Self {
            out,
            base,
            info,
            duration: tracks_at - DURATION_BYTES as u64,
            tracks: tracks_at,
            queues: tracks.iter().map(|_| Queue::default()).collect(),
            cluster: None,
            cues: Vec::new(),
            main: tracks.iter().position(is_video).unwrap_or(0),
            end: 0,
        })
    }

    /// Добавить кусок дорожки track; внутри дорожки куски идут по порядку.
    pub fn push(&mut self, track: usize, packet: Packet) -> std::io::Result<()> {
        self.queues[track].packets.push_back(packet);
        self.write_ready()
    }

    /// Дописать всё, что накоплено, длительность и оглавление; end - конец записи, мс.
    pub fn finish(mut self, end: u64) -> std::io::Result<W> {
        for queue in &mut self.queues {
            queue.is_over = true;
        }
        self.write_ready()?;
        self.close_cluster()?;
        let cues = self.out.stream_position()?;
        self.out.write_all(&self.cues())?;
        let size = self.out.stream_position()? - self.base;
        let places = [(INFO, self.info), (TRACKS, self.tracks), (CUES, cues)];
        let places = places.map(|(id, at)| seek(id, at - self.base)).concat();
        let duration = (self.end.max(end) as f64).to_be_bytes();
        self.replace(self.base - 8, &(size | 1 << 56).to_be_bytes())?;
        self.replace(self.base, &element(SEEK_HEAD, &places))?;
        self.replace(self.duration, &element(DURATION, &duration))?;
        self.out.flush()?;
        Ok(self.out)
    }

    fn replace(&mut self, at: u64, data: &[u8]) -> std::io::Result<()> {
        self.out.seek(SeekFrom::Start(at))?;
        self.out.write_all(data)
    }

    /// Куски всех дорожек - в файл по времени, пока ни одна не может прислать более ранний.
    fn write_ready(&mut self) -> std::io::Result<()> {
        let times = self.queues.iter().filter_map(|queue| queue.packets.back());
        let newest = times.map(|packet| packet.time).max().unwrap_or(0);
        loop {
            let heads = self.queues.iter().enumerate();
            let heads = heads.filter_map(|(at, queue)| Some((queue.packets.front()?.time, at)));
            let Some((time, track)) = heads.min() else {
                return Ok(());
            };
            let mut waited = self.queues.iter();
            let is_waiting = waited.any(|queue| !queue.is_over && queue.packets.is_empty());
            if is_waiting && newest - time <= HOLD_MS {
                return Ok(());
            }
            if let Some(packet) = self.queues[track].packets.pop_front() {
                self.write(track, &packet)?;
            }
        }
    }

    fn write(&mut self, track: usize, packet: &Packet) -> std::io::Result<()> {
        let since = |cluster: &Cluster| packet.time.cast_signed() - cluster.time.cast_signed();
        let is_near = |cluster: &Cluster| since(cluster).abs() < CLUSTER_MS;
        if !self.cluster.as_ref().is_some_and(is_near) {
            self.close_cluster()?;
        }
        let cluster = self.cluster.get_or_insert_with(|| Cluster {
            time: packet.time,
            blocks: Vec::new(),
            cue: None,
        });
        // CLUSTER_MS помещается в i16
        let since = since(cluster) as i16;
        let number = 0x80 | (track + 1) as u8;
        let flags = if packet.is_key { KEY_FRAME } else { 0 };
        let mut head = vec![number];
        head.extend(since.to_be_bytes());
        head.push(flags);
        cluster.blocks.extend(id_bytes(SIMPLE_BLOCK));
        let size = head.len() + packet.data.len();
        cluster.blocks.extend(size_bytes(size));
        cluster.blocks.extend(head);
        cluster.blocks.extend(&packet.data);
        if track == self.main && packet.is_key {
            cluster.cue.get_or_insert(packet.time);
        }
        self.end = self.end.max(packet.time);
        Ok(())
    }

    fn close_cluster(&mut self) -> std::io::Result<()> {
        let Some(cluster) = self.cluster.take() else {
            return Ok(());
        };
        let position = self.out.stream_position()? - self.base;
        let time = uint(TIMECODE, cluster.time);
        let whole = element(CLUSTER, &[time, cluster.blocks].concat());
        self.out.write_all(&whole)?;
        let last = self.cues.last().map(|cue| cue.time);
        // отставшая дорожка пишется позже: оглавление - только вперёд
        if let Some(time) = cluster
            .cue
            .filter(|time| last.is_none_or(|last| last < *time))
        {
            self.cues.push(Cue { time, position });
        }
        Ok(())
    }

    fn cues(&self) -> Vec<u8> {
        let point = |cue: &Cue| {
            let track = uint(CUE_TRACK, self.main as u64 + 1);
            let place = [track, uint(CUE_CLUSTER_POSITION, cue.position)].concat();
            let place = element(CUE_TRACK_POSITIONS, &place);
            element(CUE_POINT, &[uint(CUE_TIME, cue.time), place].concat())
        };
        let points: Vec<u8> = self.cues.iter().flat_map(point).collect();
        element(CUES, &points)
    }
}

fn ebml_header() -> Vec<u8> {
    let fields = [
        uint(EBML_VERSION, 1),
        uint(EBML_READ_VERSION, 1),
        uint(EBML_MAX_ID_LENGTH, 4),
        uint(EBML_MAX_SIZE_LENGTH, 8),
        element(DOC_TYPE, b"matroska"),
        uint(DOC_TYPE_VERSION, 4),
        uint(DOC_TYPE_READ_VERSION, 2),
    ];
    element(EBML, &fields.concat())
}

fn entry(at: usize, track: &Track) -> Vec<u8> {
    let number = at as u64 + 1;
    let kind = match track.codec {
        Codec::Opus { .. } => AUDIO_TRACK_TYPE,
        Codec::H264 { .. } => VIDEO_TRACK_TYPE,
    };
    let mut fields = [
        uint(TRACK_NUMBER, number),
        uint(TRACK_UID, number),
        uint(TRACK_TYPE, kind),
        uint(FLAG_LACING, 0),
        element(LANGUAGE, UNKNOWN_LANGUAGE),
        element(NAME, track.title.as_bytes()),
    ]
    .concat();
    fields.extend(match &track.codec {
        Codec::Opus { delay } => opus_fields(*delay),
        Codec::H264 {
            width,
            height,
            avcc,
        } => h264_fields(*width, *height, avcc),
    });
    element(TRACK_ENTRY, &fields)
}

fn opus_fields(delay: u16) -> Vec<u8> {
    let rate = f64::from(opus::OPUS_RATE);
    let audio = [
        element(SAMPLING_FREQUENCY, &rate.to_be_bytes()),
        uint(CHANNELS, 1),
    ];
    [
        element(CODEC_ID, b"A_OPUS"),
        element(CODEC_PRIVATE, &opus::opus_head(delay, opus::OPUS_RATE)),
        uint(CODEC_DELAY, opus::nanoseconds(delay.into())),
        uint(SEEK_PRE_ROLL, opus::SEEK_PRE_ROLL_NS),
        element(AUDIO, &audio.concat()),
    ]
    .concat()
}

fn h264_fields(width: u32, height: u32, avcc: &[u8]) -> Vec<u8> {
    let size = [
        uint(PIXEL_WIDTH, width.into()),
        uint(PIXEL_HEIGHT, height.into()),
    ];
    [
        element(CODEC_ID, b"V_MPEG4/ISO/AVC"),
        element(CODEC_PRIVATE, avcc),
        element(VIDEO, &size.concat()),
    ]
    .concat()
}

fn seek(id: u32, position: u64) -> Vec<u8> {
    let position = element(SEEK_POSITION, &position.to_be_bytes());
    element(SEEK, &[element(SEEK_ID, &id_bytes(id)), position].concat())
}

/// Пустой элемент длиной ровно length байт (до 128): его место займёт другой.
fn void(length: usize) -> Vec<u8> {
    element(VOID, &vec![0; length - 2])
}

fn element(id: u32, body: &[u8]) -> Vec<u8> {
    [&id_bytes(id)[..], &size_bytes(body.len()), body].concat()
}

fn uint(id: u32, value: u64) -> Vec<u8> {
    let bytes = value.to_be_bytes();
    let first = (value.leading_zeros() / 8).min(7) as usize;
    element(id, &bytes[first..])
}

/// Байты id: маркер длины - уже его часть.
fn id_bytes(id: u32) -> Vec<u8> {
    let first = (id.leading_zeros() / 8) as usize;
    id.to_be_bytes()[first..].to_vec()
}

/// Размер числом переменной длины, кратчайшим.
fn size_bytes(size: usize) -> Vec<u8> {
    let size = size as u64;
    // все единицы значат "размер не известен"
    let length = (1..8).find(|length| size < (1 << (7 * length)) - 1);
    let length = length.unwrap_or(8);
    let marked = size | 1 << (7 * length);
    marked.to_be_bytes()[8 - length..].to_vec()
}

#[cfg(test)]
mod tests {
    use super::super::read;
    use super::*;
    use std::io::Cursor;

    fn sound(title: &str) -> Track {
        Track {
            title: title.into(),
            codec: Codec::Opus { delay: 312 },
        }
    }

    fn packet(time: u64) -> Packet {
        Packet {
            time,
            is_key: true,
            data: vec![time as u8; 3],
        }
    }

    fn muxer(tracks: &[Track]) -> Muxer<Cursor<Vec<u8>>> {
        Muxer::new(Cursor::new(Vec::new()), tracks).unwrap()
    }

    /// Время блоков по порядку в файле: (дорожка, мс).
    fn blocks(data: &[u8]) -> Vec<(u8, i64)> {
        let mut found = Vec::new();
        let start = data.windows(4).position(|x| x == id_bytes(CLUSTER));
        for (id, body) in super::super::children(&data[start.unwrap()..]) {
            if id != CLUSTER {
                continue;
            }
            let mut time = 0;
            for (id, value) in super::super::children(body) {
                match id {
                    TIMECODE => time = super::super::uint(value).cast_signed(),
                    SIMPLE_BLOCK => {
                        let since = i16::from_be_bytes([value[1], value[2]]);
                        found.push((value[0] & 0x7F, time + i64::from(since)));
                    }
                    _ => {}
                }
            }
        }
        found
    }

    #[test]
    fn sizes() {
        assert_eq!(size_bytes(5), [0x85]);
        assert_eq!(size_bytes(126), [0xFE]);
        assert_eq!(size_bytes(127), [0x40, 127]);
        assert_eq!(size_bytes(16383), [0x20, 0x3F, 0xFF]);
        assert_eq!(uint(TRACK_NUMBER, 0), [0xD7, 0x81, 0]);
        assert_eq!(uint(TRACK_NUMBER, 256), [0xD7, 0x82, 1, 0]);
        assert_eq!(void(DURATION_BYTES).len(), DURATION_BYTES);
        let places = [seek(INFO, 1), seek(TRACKS, 2), seek(CUES, 3)].concat();
        assert_eq!(element(SEEK_HEAD, &places).len(), SEEK_HEAD_BYTES);
    }

    #[test]
    fn header_and_duration() {
        let mut file = muxer(&[sound("микрофон"), sound("собеседники")]);
        file.push(0, packet(0)).unwrap();
        let unfinished = file.out.clone();
        let header = read(&mut Cursor::new(unfinished.into_inner())).unwrap();
        assert_eq!((header.duration, header.audio.len()), (None, 2));
        file.push(1, packet(40)).unwrap();
        let data = file.finish(1500).unwrap().into_inner();
        let header = read(&mut Cursor::new(&data)).unwrap();
        assert_eq!(header.duration, Some(1.5));
        assert_eq!(header.audio[1].name, "собеседники");
        assert_eq!(header.audio[1].codec_delay_ns, 6_500_000);
        assert_eq!(blocks(&data), [(1, 0), (2, 40)]);
    }

    #[test]
    fn tracks_interleaved_by_time() {
        let mut file = muxer(&[sound("а"), sound("б")]);
        for time in [0, 20, 40] {
            file.push(0, packet(time)).unwrap();
        }
        assert!(file.cluster.is_none()); // вторая дорожка может прислать более раннее
        file.push(1, packet(10)).unwrap();
        file.push(1, packet(5000)).unwrap();
        let data = file.finish(0).unwrap().into_inner();
        assert_eq!(
            blocks(&data),
            [(1, 0), (2, 10), (1, 20), (1, 40), (2, 5000)]
        );
    }

    #[test]
    fn late_track_is_not_waited_forever() {
        let mut file = muxer(&[sound("а"), sound("б")]);
        for time in (0..=HOLD_MS + 40).step_by(20) {
            file.push(0, packet(time)).unwrap();
        }
        assert_eq!(file.queues[0].packets.len(), HOLD_MS as usize / 20 + 1);
        file.push(1, packet(0)).unwrap();
        let data = file.finish(0).unwrap().into_inner();
        assert!(blocks(&data).contains(&(2, 0)));
    }
}
