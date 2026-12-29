//! Список правок (edit list) звуковых дорожек MP4 (m4a, mp4, mov).
//!
//! Кодировщик AAC добавляет в начало тишину (1024 отсчёта у AAC-LC, больше у
//! HE-AAC), а в конец - добивку до целого кадра; ffmpeg пишет, сколько
//! отрезать, в `elst`. symphonia его не читает: без него звук и отметки
//! времени сдвинуты на 50-160 мс. У смонтированной без перекодирования записи
//! правок несколько: каждая - свой отрезок звука (#258).

use std::io::{Read, Seek, SeekFrom};

use super::read::Trim;

/// moov больше этого - не заголовок, а испорченный файл (час AAC - около 1 МБ).
const MAX_MOOV: u64 = 256 << 20;
const BOX_HEADER: u64 = 8;
const LARGE_SIZE: u64 = 8;
const SOUND_HANDLER: &[u8; 4] = b"soun";
/// media_time пустой правки (пауза до начала дорожки).
const EMPTY_EDIT: i64 = -1;

/// Отрезки звуковых дорожек по порядку (пусто - дорожка целиком); None - файл не MP4.
pub fn read<R: Read + Seek>(file: &mut R) -> Option<Vec<Vec<Trim>>> {
    let moov = find_moov(file)?;
    let movie_scale = children(&moov)
        .find(|(kind, _)| kind == b"mvhd")
        .and_then(|(_, body)| timescale(body))?;
    Some(
        children(&moov)
            .filter(|(kind, _)| kind == b"trak")
            .filter_map(|(_, trak)| sound_edits(trak, movie_scale))
            .collect(),
    )
}

/// Тело moov; верхние элементы перебираются без чтения mdat.
fn find_moov<R: Read + Seek>(file: &mut R) -> Option<Vec<u8>> {
    let mut first = true;
    loop {
        let (kind, size) = box_header(file).ok()?;
        if first && &kind != b"ftyp" {
            return None;
        }
        first = false;
        if &kind == b"moov" {
            if size > MAX_MOOV {
                return None;
            }
            let mut body = Vec::new();
            file.take(size).read_to_end(&mut body).ok()?;
            return (body.len() as u64 == size).then_some(body);
        }
        file.seek(SeekFrom::Current(i64::try_from(size).ok()?))
            .ok()?;
    }
}

/// Тип и размер тела элемента в файле.
fn box_header<R: Read>(file: &mut R) -> std::io::Result<([u8; 4], u64)> {
    let mut header = [0u8; 8];
    file.read_exact(&mut header)?;
    let kind: [u8; 4] = header[4..].try_into().expect("4 байта");
    let size = u64::from(u32::from_be_bytes(header[..4].try_into().expect("4 байта")));
    if size == 1 {
        let mut large = [0u8; 8];
        file.read_exact(&mut large)?;
        let size = u64::from_be_bytes(large);
        return Ok((kind, size.saturating_sub(BOX_HEADER + LARGE_SIZE)));
    }
    Ok((kind, size.saturating_sub(BOX_HEADER)))
}

/// Отрезки звуковой дорожки trak; None - дорожка не звуковая.
fn sound_edits(trak: &[u8], movie_scale: u32) -> Option<Vec<Trim>> {
    let mdia = child(trak, b"mdia")?;
    let handler = child(mdia, b"hdlr")?.get(8..12)?;
    if handler != SOUND_HANDLER {
        return None;
    }
    let media_scale = child(mdia, b"mdhd").and_then(timescale);
    let list = child(trak, b"edts").and_then(|e| child(e, b"elst"));
    Some(match (list, media_scale) {
        (Some(list), Some(scale)) if scale > 0 && movie_scale > 0 => edits(list)
            .map(|(duration, start)| Trim {
                skip: start as f64 / f64::from(scale),
                length: (duration > 0).then(|| duration as f64 / f64::from(movie_scale)),
            })
            .collect(),
        _ => Vec::new(),
    })
}

/// Непустые правки: (длительность в единицах фильма, начало в единицах дорожки).
fn edits(elst: &[u8]) -> impl Iterator<Item = (u64, i64)> {
    let entry_size = if elst.first() == Some(&1) { 20 } else { 12 };
    let count = elst
        .get(4..8)
        .and_then(|bytes| bytes.try_into().ok())
        .map_or(0, u32::from_be_bytes) as usize;
    elst.get(8..)
        .unwrap_or_default()
        .chunks_exact(entry_size)
        .take(count)
        .filter_map(edit)
        .filter(|(_, start)| *start != EMPTY_EDIT)
}

/// Одна правка: 20 байт в версии 1, 12 - в версии 0.
fn edit(entry: &[u8]) -> Option<(u64, i64)> {
    Some(match entry.len() {
        20 => (
            u64::from_be_bytes(entry[..8].try_into().ok()?),
            i64::from_be_bytes(entry[8..16].try_into().ok()?),
        ),
        _ => (
            u64::from(u32::from_be_bytes(entry[..4].try_into().ok()?)),
            i64::from(i32::from_be_bytes(entry[4..8].try_into().ok()?)),
        ),
    })
}

/// timescale из mvhd или mdhd (версии 0 и 1).
fn timescale(body: &[u8]) -> Option<u32> {
    let offset = if *body.first()? == 1 { 20 } else { 12 };
    Some(u32::from_be_bytes(
        body.get(offset..offset + 4)?.try_into().ok()?,
    ))
}

fn child<'a>(data: &'a [u8], kind: &[u8; 4]) -> Option<&'a [u8]> {
    children(data)
        .find(|(k, _)| k == kind)
        .map(|(_, body)| body)
}

/// Дочерние элементы в памяти: (тип, тело).
fn children(mut data: &[u8]) -> impl Iterator<Item = ([u8; 4], &[u8])> {
    std::iter::from_fn(move || {
        let (kind, size) = box_header(&mut data).ok()?;
        let body = data.get(..usize::try_from(size).ok()?)?;
        data = &data[body.len()..];
        Some((kind, body))
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    fn mp4_box(kind: &[u8; 4], body: &[u8]) -> Vec<u8> {
        let mut out = u32::try_from(body.len() + 8)
            .unwrap()
            .to_be_bytes()
            .to_vec();
        out.extend_from_slice(kind);
        out.extend_from_slice(body);
        out
    }

    fn header_v0(scale: u32) -> Vec<u8> {
        let mut body = vec![0; 12];
        body.extend(scale.to_be_bytes());
        body.extend([0; 4]);
        body
    }

    fn trak(handler: &[u8; 4], scale: u32, edits: &[(u32, i32)]) -> Vec<u8> {
        let mut hdlr = vec![0; 8];
        hdlr.extend_from_slice(handler);
        let mdia = [mp4_box(b"mdhd", &header_v0(scale)), mp4_box(b"hdlr", &hdlr)].concat();
        let mut elst = vec![0, 0, 0, 0];
        elst.extend(u32::try_from(edits.len()).unwrap().to_be_bytes());
        for (duration, start) in edits {
            elst.extend(duration.to_be_bytes());
            elst.extend(start.to_be_bytes());
            elst.extend([0, 1, 0, 0]);
        }
        let edts = mp4_box(b"edts", &mp4_box(b"elst", &elst));
        mp4_box(b"trak", &[edts, mp4_box(b"mdia", &mdia)].concat())
    }

    #[test]
    fn he_aac_edit() {
        // как у ffmpeg: HE-AAC 44.1 кГц, отрезать 5058 отсчётов, звука 2.707 с
        let moov = [
            mp4_box(b"mvhd", &header_v0(44100)),
            trak(b"vide", 90000, &[(1000, 0)]),
            trak(b"soun", 44100, &[(44100, -1), (119_374, 5058)]),
        ]
        .concat();
        let file = [
            mp4_box(b"ftyp", b"M4A "),
            mp4_box(b"mdat", &[0; 16]),
            mp4_box(b"moov", &moov),
        ]
        .concat();
        let tracks = read(&mut Cursor::new(file)).unwrap();
        assert_eq!(tracks.len(), 1);
        let [trim] = tracks[0][..] else {
            panic!("правка одна: {:?}", tracks[0]);
        };
        assert!((trim.skip - 5058.0 / 44100.0).abs() < 1e-9);
        assert!((trim.length.unwrap() - 119_374.0 / 44100.0).abs() < 1e-9);
    }

    #[test]
    fn several_edits() {
        let moov = [
            mp4_box(b"mvhd", &header_v0(1000)),
            trak(b"soun", 8000, &[(3000, 800), (500, -1), (4000, 40000)]),
        ]
        .concat();
        let file = [mp4_box(b"ftyp", b"M4A "), mp4_box(b"moov", &moov)].concat();
        let span = |skip, length| Trim {
            skip,
            length: Some(length),
        };
        assert_eq!(
            read(&mut Cursor::new(file)).unwrap(),
            [[span(0.1, 3.0), span(5.0, 4.0)]]
        );
    }

    #[test]
    fn no_edit_list() {
        let moov = [
            mp4_box(b"mvhd", &header_v0(1000)),
            trak(b"soun", 22050, &[]),
        ]
        .concat();
        let file = [mp4_box(b"ftyp", b"M4A "), mp4_box(b"moov", &moov)].concat();
        assert_eq!(read(&mut Cursor::new(file)).unwrap(), [vec![]]);
    }

    #[test]
    fn not_mp4() {
        assert_eq!(read(&mut Cursor::new(b"OggS\0\0\0\0\0\0".to_vec())), None);
    }
}
