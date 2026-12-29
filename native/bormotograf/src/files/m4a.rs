//! m4a для `say -o .m4a`: AAC-LC кодировщиком rusty_aac, упаковка MP4 своя.
//!
//! Задержка кодировщика (priming) записана в список правок (`elst`), как у
//! ffmpeg и iTunes: проигрыватели и `decode` её отрезают.

use rusty_aac::{AacEncoder, AacEncoderConfig};

/// Речь моно: AAC-LC 64 кбит/с.
const BITRATE: u32 = 64000;
/// Отсчётов в кадре AAC-LC.
const FRAME: u32 = 1024;
const FIXED_ONE: u32 = 0x0001_0000;
const FULL_VOLUME: u16 = 0x0100;
/// Язык "und" в упаковке ISO 639-2/T.
const LANGUAGE_UNDETERMINED: u16 = 0x55C4;
/// objectTypeIndication в esds: Audio ISO/IEC 14496-3.
const OBJECT_TYPE_AAC: u8 = 0x40;
/// streamType 5 (аудио) << 2 | upStream 0 | reserved 1.
const STREAM_TYPE_AUDIO: u8 = 0x15;
/// Единичная матрица преобразования (mvhd, tkhd).
const MATRIX: [u32; 9] = [FIXED_ONE, 0, 0, 0, FIXED_ONE, 0, 0, 0, 0x4000_0000];

/// Файл m4a со звуком `samples` (моно, частота `rate`).
pub fn encode(samples: &[f32], rate: u32) -> Result<Vec<u8>, String> {
    let mut encoder = AacEncoder::new(AacEncoderConfig {
        bitrate_bps: BITRATE,
        ..AacEncoderConfig::default()
    });
    encoder
        .push_pcm(samples, 1, rate)
        .map_err(|e| e.to_string())?;
    encoder.finish();
    let mut packets = Vec::new();
    while let Ok(packet) = encoder.next_packet() {
        packets.push(packet.data);
    }
    let track = Track {
        rate,
        priming: encoder.priming_samples(),
        length: u32::try_from(samples.len()).map_err(|_| "звук длиннее 2^32 отсчётов")?,
        config: rusty_aac::audio_specific_config_bytes(rate, 1),
        sizes: packets.iter().map(|p| p.len() as u32).collect(),
    };
    Ok(mp4(&track, &packets.concat()))
}

/// Что нужно заголовку MP4.
struct Track {
    rate: u32,
    priming: u32,
    /// Отсчётов звука без задержки и добивки.
    length: u32,
    config: Vec<u8>,
    sizes: Vec<u32>,
}

impl Track {
    /// Отсчётов во всех кадрах.
    fn coded(&self) -> u32 {
        self.sizes.len() as u32 * FRAME
    }
}

fn mp4(track: &Track, data: &[u8]) -> Vec<u8> {
    let ftyp = mp4_box(
        b"ftyp",
        &[b"M4A ", &[0; 4][..], b"M4A ", b"isom", b"mp42"].concat(),
    );
    // смещение звука в stco зависит от размера moov, а размер от смещения - нет
    let moov_size = mp4_box(b"moov", &moov(track, 0)).len();
    let offset = u32::try_from(ftyp.len() + moov_size + 8).unwrap_or(u32::MAX);
    [
        ftyp,
        mp4_box(b"moov", &moov(track, offset)),
        mp4_box(b"mdat", data),
    ]
    .concat()
}

fn moov(track: &Track, data_offset: u32) -> Vec<u8> {
    let mut mvhd = full(0);
    mvhd.extend(be(&[0, 0, track.rate, track.length, FIXED_ONE]));
    mvhd.extend(FULL_VOLUME.to_be_bytes());
    mvhd.extend([0; 10]);
    mvhd.extend(be(&MATRIX));
    mvhd.extend([0; 24]);
    mvhd.extend(be(&[2]));
    [mp4_box(b"mvhd", &mvhd), trak(track, data_offset)].concat()
}

fn trak(track: &Track, data_offset: u32) -> Vec<u8> {
    let mut tkhd = full(3);
    tkhd.extend(be(&[0, 0, 1, 0, track.length, 0, 0]));
    tkhd.extend([0, 0, 0, 0]);
    tkhd.extend(FULL_VOLUME.to_be_bytes());
    tkhd.extend([0, 0]);
    tkhd.extend(be(&MATRIX));
    tkhd.extend(be(&[0, 0]));
    let mut elst = full(0);
    elst.extend(be(&[1, track.length, track.priming, FIXED_ONE]));
    let edts = mp4_box(b"edts", &mp4_box(b"elst", &elst));
    let mdia = mp4_box(b"mdia", &mdia(track, data_offset));
    mp4_box(b"trak", &[mp4_box(b"tkhd", &tkhd), edts, mdia].concat())
}

fn mdia(track: &Track, data_offset: u32) -> Vec<u8> {
    let mut mdhd = full(0);
    mdhd.extend(be(&[0, 0, track.rate, track.coded()]));
    mdhd.extend(LANGUAGE_UNDETERMINED.to_be_bytes());
    mdhd.extend([0, 0]);
    let mut hdlr = full(0);
    hdlr.extend([0; 4]);
    hdlr.extend(b"soun");
    hdlr.extend([0; 12]);
    hdlr.extend(b"SoundHandler\0");
    let mut smhd = full(0);
    smhd.extend([0; 4]);
    let mut dref = full(0);
    dref.extend(be(&[1]));
    dref.extend(mp4_box(b"url ", &full(1)));
    let minf = [
        mp4_box(b"smhd", &smhd),
        mp4_box(b"dinf", &mp4_box(b"dref", &dref)),
        mp4_box(b"stbl", &stbl(track, data_offset)),
    ]
    .concat();
    [
        mp4_box(b"mdhd", &mdhd),
        mp4_box(b"hdlr", &hdlr),
        mp4_box(b"minf", &minf),
    ]
    .concat()
}

/// Таблицы кадров: все кадры - в одном куске сразу после moov.
fn stbl(track: &Track, data_offset: u32) -> Vec<u8> {
    let count = track.sizes.len() as u32;
    let mut stsd = full(0);
    stsd.extend(be(&[1]));
    stsd.extend(mp4_box(b"mp4a", &mp4a(track)));
    let mut stts = full(0);
    stts.extend(be(&[1, count, FRAME]));
    let mut stsc = full(0);
    stsc.extend(be(&[1, 1, count, 1]));
    let mut stsz = full(0);
    stsz.extend(be(&[0, count]));
    stsz.extend(be(&track.sizes));
    let mut stco = full(0);
    stco.extend(be(&[1, data_offset]));
    [
        mp4_box(b"stsd", &stsd),
        mp4_box(b"stts", &stts),
        mp4_box(b"stsc", &stsc),
        mp4_box(b"stsz", &stsz),
        mp4_box(b"stco", &stco),
    ]
    .concat()
}

fn mp4a(track: &Track) -> Vec<u8> {
    let mut entry = vec![0; 6];
    entry.extend(1u16.to_be_bytes());
    entry.extend([0; 8]);
    entry.extend(1u16.to_be_bytes());
    entry.extend(16u16.to_be_bytes());
    entry.extend([0; 4]);
    entry.extend((track.rate << 16).to_be_bytes());
    entry.extend(mp4_box(b"esds", &esds(track)));
    entry
}

/// Описание потока MPEG-4 (ISO 14496-1): кодек и AudioSpecificConfig.
fn esds(track: &Track) -> Vec<u8> {
    let mut config = vec![OBJECT_TYPE_AAC, STREAM_TYPE_AUDIO, 0, 0, 0];
    let average = (u64::from(track.sizes.iter().sum::<u32>()) * 8 * u64::from(track.rate)
        / u64::from(track.coded().max(1))) as u32;
    let peak = track.sizes.iter().max().copied().unwrap_or(0) * 8 * track.rate / FRAME;
    config.extend(be(&[peak, average]));
    config.extend(descriptor(0x05, &track.config));
    let mut es = vec![0, 0, 0];
    es.extend(descriptor(0x04, &config));
    es.extend(descriptor(0x06, &[0x02]));
    [full(0), descriptor(0x03, &es)].concat()
}

fn descriptor(tag: u8, body: &[u8]) -> Vec<u8> {
    let length = u32::try_from(body.len()).unwrap_or(0);
    let mut out = vec![tag];
    out.extend([
        0x80 | (length >> 21) as u8 & 0x7F,
        0x80 | (length >> 14) as u8 & 0x7F,
        0x80 | (length >> 7) as u8 & 0x7F,
        length as u8 & 0x7F,
    ]);
    out.extend_from_slice(body);
    out
}

/// Версия 0 и флаги полного элемента (full box).
fn full(flags: u32) -> Vec<u8> {
    (flags & 0x00FF_FFFF).to_be_bytes().to_vec()
}

fn be(values: &[u32]) -> Vec<u8> {
    values.iter().flat_map(|v| v.to_be_bytes()).collect()
}

fn mp4_box(kind: &[u8; 4], body: &[u8]) -> Vec<u8> {
    let mut out = u32::try_from(body.len() + 8)
        .unwrap_or(u32::MAX)
        .to_be_bytes()
        .to_vec();
    out.extend_from_slice(kind);
    out.extend_from_slice(body);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn edit_list_reads_back() {
        let tone: Vec<f32> = (0..22050).map(|i| (i as f32 * 0.05).sin() * 0.3).collect();
        let file = encode(&tone, 22050).unwrap();
        let trims = super::super::mp4::read(&mut std::io::Cursor::new(file)).unwrap();
        assert_eq!(trims.len(), 1);
        assert!(trims[0][0].skip > 0.0);
        assert!((trims[0][0].length.unwrap() - 1.0).abs() < 1e-6);
    }
}
