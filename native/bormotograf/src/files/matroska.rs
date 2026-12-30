//! Заголовок Matroska (mkv, mka, webm): названия звуковых дорожек и длительность.
//!
//! symphonia их не отдаёт, а по названиям "микрофон" и "собеседники" bormo
//! делит запись `bormo record` (#232). Читаются только элементы Segment до
//! первого Cluster: Info (TimecodeScale, Duration) и Tracks (TrackEntry).
//! Запись - write.rs.

pub mod write;

use std::io::{Read, Seek, SeekFrom};

const EBML: u32 = 0x1A45_DFA3;
const SEGMENT: u32 = 0x1853_8067;
const CLUSTER: u32 = 0x1F43_B675;
const INFO: u32 = 0x1549_A966;
const TIMECODE_SCALE: u32 = 0x2A_D7B1;
const DURATION: u32 = 0x4489;
const TRACKS: u32 = 0x1654_AE6B;
const TRACK_ENTRY: u32 = 0xAE;
const TRACK_NUMBER: u32 = 0xD7;
const TRACK_TYPE: u32 = 0x83;
const NAME: u32 = 0x536E;
const CODEC_DELAY: u32 = 0x56AA;
const AUDIO_TRACK_TYPE: u64 = 2;
const DEFAULT_TIMECODE_SCALE: u64 = 1_000_000;
/// Info и Tracks больше этого - не заголовок, а испорченный файл.
const MAX_HEADER_ELEMENT: u64 = 16 << 20;

/// Звуковая дорожка из заголовка.
#[derive(Debug, Clone, PartialEq)]
pub struct AudioTrack {
    /// Номер дорожки (TrackNumber) - он же id дорожки в symphonia.
    pub number: u64,
    /// Название (Name), "" - без названия.
    pub name: String,
    /// Задержка кодировщика (CodecDelay), наносекунды: столько отрезать в начале.
    pub codec_delay_ns: u64,
}

/// Что известно из заголовка Matroska.
#[derive(Debug, Default, PartialEq)]
pub struct Header {
    /// Длительность в секундах; None - не записана (недописанный файл, webm).
    pub duration: Option<f64>,
    /// Звуковые дорожки по порядку.
    pub audio: Vec<AudioTrack>,
}

/// Заголовок файла Matroska; None - файл не Matroska.
pub fn read<R: Read + Seek>(file: &mut R) -> Option<Header> {
    let (id, size) = element(file).ok()?;
    if id != EBML {
        return None;
    }
    skip(file, size).ok()?;
    let (id, size) = element(file).ok()?;
    if id != SEGMENT {
        return None;
    }
    let end = size.and_then(|s| file.stream_position().ok().map(|p| p + s));
    Some(segment(file, end))
}

/// Дочерние элементы Segment до первого Cluster; обрыв - что успели прочитать.
fn segment<R: Read + Seek>(file: &mut R, end: Option<u64>) -> Header {
    let mut header = Header::default();
    let mut scale = DEFAULT_TIMECODE_SCALE;
    let mut raw_duration = None;
    while end.is_none_or(|end| file.stream_position().is_ok_and(|p| p < end)) {
        let Ok((id, size)) = element(file) else { break };
        match (id, size) {
            (CLUSTER, _) | (_, None) => break,
            (INFO, Some(size)) if size <= MAX_HEADER_ELEMENT => {
                let Ok(body) = bytes(file, size) else { break };
                for (id, value) in children(&body) {
                    match id {
                        TIMECODE_SCALE => scale = uint(value),
                        DURATION => raw_duration = float(value),
                        _ => {}
                    }
                }
            }
            (TRACKS, Some(size)) if size <= MAX_HEADER_ELEMENT => {
                let Ok(body) = bytes(file, size) else { break };
                header.audio = children(&body)
                    .filter(|(id, _)| *id == TRACK_ENTRY)
                    .filter_map(|(_, entry)| audio_track(entry))
                    .collect();
            }
            (_, Some(size)) => {
                if skip(file, Some(size)).is_err() {
                    break;
                }
            }
        }
    }
    header.duration = raw_duration
        .filter(|d| *d > 0.0)
        .map(|d| d * scale as f64 / 1e9);
    header
}

fn audio_track(entry: &[u8]) -> Option<AudioTrack> {
    let mut track = AudioTrack {
        number: 0,
        name: String::new(),
        codec_delay_ns: 0,
    };
    let mut kind = 0;
    for (id, value) in children(entry) {
        match id {
            TRACK_NUMBER => track.number = uint(value),
            TRACK_TYPE => kind = uint(value),
            NAME => track.name = String::from_utf8_lossy(value).trim_end_matches('\0').into(),
            CODEC_DELAY => track.codec_delay_ns = uint(value),
            _ => {}
        }
    }
    (kind == AUDIO_TRACK_TYPE).then_some(track)
}

/// Дочерние элементы в памяти: (id, содержимое); неполный последний пропускается.
fn children(mut data: &[u8]) -> impl Iterator<Item = (u32, &[u8])> {
    std::iter::from_fn(move || {
        let (id, size) = element(&mut data).ok()?;
        let size = usize::try_from(size?).ok()?;
        let value = data.get(..size)?;
        data = &data[size..];
        Some((id, value))
    })
}

/// Заголовок элемента: id и размер (None - неизвестный размер).
fn element<R: Read>(input: &mut R) -> std::io::Result<(u32, Option<u64>)> {
    let (id, _) = vint(input)?;
    let (size, length) = vint(input)?;
    let id = u32::try_from(id).map_err(|_| std::io::ErrorKind::InvalidData)?;
    let all_ones = (1u64 << (7 * length)) - 1;
    let size = size & all_ones;
    Ok((id, (size != all_ones).then_some(size)))
}

/// Число переменной длины EBML с маркером длины (для id маркер - часть
/// значения, у размера его снимает `element`) и его длина в байтах.
fn vint<R: Read>(input: &mut R) -> std::io::Result<(u64, u32)> {
    let mut first = [0u8; 1];
    input.read_exact(&mut first)?;
    let length = first[0].leading_zeros() + 1;
    if length > 8 {
        return Err(std::io::ErrorKind::InvalidData.into());
    }
    let mut value = u64::from(first[0]);
    for _ in 1..length {
        input.read_exact(&mut first)?;
        value = (value << 8) | u64::from(first[0]);
    }
    Ok((value, length))
}

fn bytes<R: Read>(file: &mut R, size: u64) -> std::io::Result<Vec<u8>> {
    let mut body = Vec::new();
    file.take(size).read_to_end(&mut body)?;
    if body.len() as u64 != size {
        return Err(std::io::ErrorKind::UnexpectedEof.into());
    }
    Ok(body)
}

fn skip<R: Seek>(file: &mut R, size: Option<u64>) -> std::io::Result<()> {
    let size = size.ok_or(std::io::ErrorKind::InvalidData)?;
    let offset = i64::try_from(size).map_err(|_| std::io::ErrorKind::InvalidData)?;
    file.seek(SeekFrom::Current(offset)).map(|_| ())
}

fn uint(value: &[u8]) -> u64 {
    value.iter().fold(0, |acc, b| (acc << 8) | u64::from(*b))
}

fn float(value: &[u8]) -> Option<f64> {
    match value.len() {
        4 => Some(f64::from(f32::from_be_bytes(value.try_into().ok()?))),
        8 => Some(f64::from_be_bytes(value.try_into().ok()?)),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    /// Элемент с id из байтов и размером в один байт.
    fn el(id: &[u8], body: &[u8]) -> Vec<u8> {
        let mut out = id.to_vec();
        out.push(0x80 | u8::try_from(body.len()).unwrap());
        out.extend_from_slice(body);
        out
    }

    fn entry(number: u8, kind: u8, name: &str) -> Vec<u8> {
        let mut body = el(&[0xD7], &[number]);
        body.extend(el(&[0x83], &[kind]));
        body.extend(el(&[0x56, 0xAA], &46_440_933u32.to_be_bytes()));
        if !name.is_empty() {
            body.extend(el(&[0x53, 0x6E], name.as_bytes()));
        }
        el(&[0xAE], &body)
    }

    fn file(segment_size: Option<usize>, children: &[Vec<u8>]) -> Vec<u8> {
        let mut out = el(&[0x1A, 0x45, 0xDF, 0xA3], &el(&[0x42, 0x82], b"matroska"));
        out.extend([0x18, 0x53, 0x80, 0x67]);
        let body = children.concat();
        match segment_size {
            Some(_) => out.extend((0x0100_0000_0000_0000u64 | body.len() as u64).to_be_bytes()),
            None => out.extend([0x01, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF]),
        }
        out.extend(body);
        out
    }

    #[test]
    fn names_and_duration() {
        let mut info = el(&[0x2A, 0xD7, 0xB1], &[0x0F, 0x42, 0x40]);
        info.extend(el(&[0x44, 0x89], &1500.0f64.to_be_bytes()));
        let tracks = [
            entry(1, 1, "экран"),
            entry(2, 2, "микрофон"),
            entry(3, 2, "собеседники"),
            entry(4, 2, ""),
        ]
        .concat();
        let data = file(
            Some(0),
            &[
                el(&[0xEC], &[0; 3]),
                el(&[0x15, 0x49, 0xA9, 0x66], &info),
                el(&[0x16, 0x54, 0xAE, 0x6B], &tracks),
                el(&[0x1F, 0x43, 0xB6, 0x75], &[0; 4]),
            ],
        );
        let header = read(&mut Cursor::new(data)).unwrap();
        assert_eq!(header.duration, Some(1.5));
        let names: Vec<(u64, &str)> = header
            .audio
            .iter()
            .map(|t| (t.number, t.name.as_str()))
            .collect();
        assert_eq!(names, [(2, "микрофон"), (3, "собеседники"), (4, "")]);
        assert_eq!(header.audio[0].codec_delay_ns, 46_440_933);
    }

    #[test]
    fn unfinished_file() {
        // размер Segment неизвестен, Duration нет, Tracks оборван
        let tracks = entry(1, 2, "вместе");
        let mut data = file(None, &[el(&[0x16, 0x54, 0xAE, 0x6B], &tracks)]);
        let header = read(&mut Cursor::new(data.clone())).unwrap();
        assert_eq!(header.duration, None);
        assert_eq!(header.audio[0].name, "вместе");
        data.truncate(data.len() - 3);
        assert_eq!(read(&mut Cursor::new(data)).unwrap().audio, []);
    }

    #[test]
    fn not_matroska() {
        assert_eq!(read(&mut Cursor::new(b"OggS\0\x02".to_vec())), None);
        assert_eq!(read(&mut Cursor::new(Vec::new())), None);
    }
}
