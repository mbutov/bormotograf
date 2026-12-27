//! mp3 для `say -o .mp3`: LAME (LGPL, собран статически), 64 кбит/с моно.
//!
//! Первый кадр - тег LAME с задержкой кодировщика и добивкой: по нему
//! проигрыватели и `decode` отрезают тишину по краям.

use mp3lame_encoder::{Bitrate, Builder, FlushGap, MonoPcm};

/// Речь моно: 64 кбит/с.
const BITRATE: Bitrate = Bitrate::Kbps64;

/// Файл mp3 со звуком `samples` (моно, частота `rate`).
pub fn encode(samples: &[f32], rate: u32) -> Result<Vec<u8>, String> {
    let error = |e: &dyn std::fmt::Debug| format!("LAME: {e:?}");
    let mut builder = Builder::new().ok_or("LAME: нет памяти")?;
    builder.set_num_channels(1).map_err(|e| error(&e))?;
    builder.set_sample_rate(rate).map_err(|e| error(&e))?;
    builder.set_brate(BITRATE).map_err(|e| error(&e))?;
    builder.set_to_write_vbr_tag(true).map_err(|e| error(&e))?;
    let mut encoder = builder.build().map_err(|e| error(&e))?;
    let mut out = Vec::with_capacity(mp3lame_encoder::max_required_buffer_size(samples.len()));
    encoder
        .encode_to_vec(MonoPcm(samples), &mut out)
        .map_err(|e| error(&e))?;
    encoder
        .flush_to_vec::<FlushGap>(&mut out)
        .map_err(|e| error(&e))?;
    let mut tag = Vec::with_capacity(encoder.lame_tag_size());
    if encoder.lame_tag_encode_to_vec(&mut tag).is_some() && tag.len() <= out.len() {
        // LAME оставил под тег пустой первый кадр
        out[..tag.len()].copy_from_slice(&tag);
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn encodes_tone() {
        let tone: Vec<f32> = (0..22050).map(|i| (i as f32 * 0.05).sin() * 0.3).collect();
        let file = encode(&tone, 22050).unwrap();
        // кадр MPEG-2 Layer III (22.05 кГц) и тег LAME в нём
        assert_eq!((file[0], file[1] & 0xF0), (0xFF, 0xF0));
        assert!(file.windows(4).any(|w| w == b"Info" || w == b"Xing"));
        // секунда на 64 кбит/с - около 8 КБ
        assert!((6000..12000).contains(&file.len()), "{}", file.len());
    }
}
