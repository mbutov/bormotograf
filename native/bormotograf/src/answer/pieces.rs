//! Ответ кусками, разрезанный по паузам речи: первый короткий, чтобы начать быстро, следующие
//! докачиваются, пока играет текущий. Зависание сети короче куска не рвёт звук, а не успевший
//! кусок даёт паузу на паузе речи.

use crate::files::resample::Resampler;

/// Выше по сети - вдвое больше байт, а речь не звучит лучше.
const NETWORK_RATE: u32 = 24000;
/// Первый кусок - короткий: ответ начинается быстро.
const FIRST_S: (f64, f64) = (1.0, 2.5);
/// Следующие успевают докачаться, пока играет предыдущий.
const NEXT_S: (f64, f64) = (3.0, 6.0);
/// Резать - по самому тихому кадру такой длины в окне.
const PAUSE_S: f64 = 0.02;

/// Звук для сети: частота не выше NETWORK_RATE.
pub fn for_network(sound: Vec<f32>, rate: u32) -> Result<(Vec<f32>, u32), String> {
    if rate <= NETWORK_RATE {
        return Ok((sound, rate));
    }
    let mut lowered = Vec::with_capacity(sound.len());
    let mut resampler = Resampler::new(rate, NETWORK_RATE)?;
    let mut keep = |part: &[f32]| {
        lowered.extend_from_slice(part);
        Ok(())
    };
    resampler
        .push(&sound, &mut keep)
        .and_then(|()| resampler.finish(&mut keep))
        .map_err(|e| e.to_string())?;
    Ok((lowered, NETWORK_RATE))
}

/// Отсчёты s16 из звука -1..1.
pub fn samples(sound: &[f32]) -> Vec<i16> {
    let scaled = sound.iter().map(|x| x.clamp(-1.0, 1.0) * 32767.0);
    scaled.map(|x| x as i16).collect()
}

/// Куски звука, разрезанные по самым тихим местам.
pub fn cut(samples: &[i16], rate: u32) -> Vec<&[i16]> {
    let count = |seconds: f64| (seconds * f64::from(rate)) as usize;
    let (mut found, mut rest, mut window) = (Vec::new(), samples, FIRST_S);
    while rest.len() > count(window.1) {
        let from = count(window.0);
        let at = from + quietest(&rest[from..count(window.1)], count(PAUSE_S).max(1));
        let (piece, tail) = rest.split_at(at);
        found.push(piece);
        (rest, window) = (tail, NEXT_S);
    }
    found.push(rest);
    found
}

/// Начало самого тихого кадра.
fn quietest(sound: &[i16], frame: usize) -> usize {
    let energy = |frame: &[i16]| -> i64 { frame.iter().map(|&x| i64::from(x).pow(2)).sum() };
    let frames = sound.chunks_exact(frame).enumerate();
    frames
        .min_by_key(|(_, frame)| energy(frame))
        .map_or(0, |(index, _)| index * frame)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cut_in_pauses_first_short() {
        let rate = 16000;
        let (mut speech, mut pauses) = (Vec::new(), Vec::new());
        for length in [1.5, 2.0, 2.5, 1.0, 3.0, 2.0] {
            let tone = (0..(length * f64::from(rate)) as usize)
                .map(|i| ((i as f64 / 3.0).sin() * 8000.0) as i16);
            speech.extend(tone);
            let start = speech.len();
            speech.resize(start + 4800, 0);
            pauses.push(start..=speech.len());
        }
        let pieces = cut(&speech, rate);
        assert_eq!(pieces.concat(), speech); // ничего не потеряно
        assert!(pieces.len() > 2 && pieces[0].len() <= 40000);
        let mut at = 0;
        for piece in &pieces[..pieces.len() - 1] {
            at += piece.len();
            assert!(
                pauses.iter().any(|pause| pause.contains(&at)),
                "разрез на {at}"
            );
        }
    }

    #[test]
    fn short_answer_is_one_piece() {
        assert_eq!(cut(&[1; 16000], 16000).len(), 1);
        assert_eq!(cut(&[], 16000).len(), 1);
    }

    #[test]
    fn high_rate_lowered_for_network() {
        let (sound, rate) = for_network(vec![0.0; 48000], 48000).unwrap();
        assert_eq!((sound.len(), rate), (24000, 24000));
        let (sound, rate) = for_network(vec![0.5; 22050], 22050).unwrap();
        assert_eq!((sound.len(), rate), (22050, 22050));
        assert_eq!(samples(&[0.5, -2.0, 2.0]), [16383, -32767, 32767]);
    }
}
