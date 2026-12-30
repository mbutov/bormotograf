//! Звук файла для расшифровки: какие дорожки брать.

use std::path::Path;

use super::progress::Progress;
use super::{SAMPLES_PER_SECOND, Trouble};
use crate::files::{self, FileError, read};
use crate::voice::sherpa::RATE;

/// Дорожки записи `bormo record`.
const MIC_TRACK: &str = "микрофон";
const THEM_TRACK: &str = "собеседники";
const MIX_TRACK: &str = "вместе";

/// Звук файла: 16 кГц, моно.
#[derive(Debug, PartialEq)]
pub enum Sound {
    /// Запись звонка: кто говорит, видно по дорожке.
    Call {
        mic: Vec<f32>,
        out: Vec<f32>,
    },
    Common(Vec<f32>),
}

pub fn read(path: &Path, progress: &mut Progress) -> Result<Sound, Trouble> {
    let trouble = |error: FileError| Trouble::file(&error, path);
    let info = read::probe(path).map_err(trouble)?;
    let expected = (info.duration.unwrap_or(0.0) * SAMPLES_PER_SECOND) as usize;
    let titled = |title: &str| info.tracks.iter().position(|track| track.title == title);
    let mut track = |index| decode(path, index, expected, progress);
    if let (Some(mic), Some(out)) = (titled(MIC_TRACK), titled(THEM_TRACK)) {
        return Ok(Sound::Call {
            mic: track(mic)?,
            out: track(out)?,
        });
    }
    let sound = match (info.tracks.len(), titled(MIX_TRACK)) {
        (0, _) => return Err(trouble(FileError::no_audio(path, 0))),
        (_, Some(mix)) => track(mix)?,
        (1, None) => track(0)?,
        (count, None) => {
            let mut sum = Vec::new();
            for index in 0..count {
                add(&mut sum, &track(index)?);
            }
            sum.iter_mut().for_each(|x| *x = x.clamp(-1.0, 1.0));
            sum
        }
    };
    Ok(Sound::Common(sound))
}

/// Прибавить дорожку к общей: та - по самой длинной.
fn add(sum: &mut Vec<f32>, track: &[f32]) {
    sum.resize(sum.len().max(track.len()), 0.0);
    for (total, x) in sum.iter_mut().zip(track) {
        *total += x;
    }
}

/// Дорожка index; expected - отсчётов в ней по заголовку, 0 - там не сказано.
fn decode(
    path: &Path,
    index: usize,
    expected: usize,
    progress: &mut Progress,
) -> Result<Vec<f32>, Trouble> {
    let mut sound = Vec::new();
    // место - сразу по заголовку, чтобы звук часовой записи не переезжал; соврал - вырастет сам
    let _ = sound.try_reserve_exact(expected);
    let mut told = Ok(());
    let decoded = read::decode(path, index, RATE as u32, &mut |chunk| {
        sound.extend_from_slice(chunk);
        told = progress.part(sound.len(), expected);
        told.clone().map_err(std::io::Error::other)
    });
    told.map_err(Trouble::Failed)?;
    let decoded = decoded.map_err(|error| Trouble::file(&error, path))?;
    if decoded.truncated {
        let place = files::clock(decoded.frames / RATE as u64);
        progress.note(&format!("{}: файл оборван на {place}", path.display()))?;
    }
    Ok(sound)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ear::level::sound_db;

    const AUDIO: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/../../tests/golden/audio/");

    fn read_golden(name: &str) -> (Result<Sound, Trouble>, String) {
        let mut output = Vec::new();
        let sound = read(
            &Path::new(AUDIO).join(name),
            &mut Progress::new(&mut output),
        );
        (sound, String::from_utf8(output).unwrap())
    }

    fn common(name: &str) -> Vec<f32> {
        match read_golden(name).0 {
            Ok(Sound::Common(sound)) => sound,
            other => panic!("{name}: {:?}", other.err()),
        }
    }

    #[test]
    fn call_and_other_tracks() {
        let Ok(Sound::Call { mic, out }) = read_golden("call.mka").0 else {
            panic!("не запись звонка");
        };
        assert!(mic != out && mic.len() > RATE as usize && out.len() > RATE as usize);
        // дорожка "вместе" - одна, без меток - все сразу: вторая фраза - на второй дорожке
        let ending = |name| sound_db(&common(name)[5 * RATE as usize..]);
        assert!(ending("mix-and-other.mka") < -60.0);
        assert!(ending("two-tracks.mka") > -40.0);
    }

    #[test]
    fn tracks_added() {
        let mut sum = Vec::new();
        add(&mut sum, &[0.5]);
        add(&mut sum, &[0.25, 1.0]);
        add(&mut sum, &[0.25]);
        assert_eq!(sum, [1.0, 1.0]);
    }

    #[test]
    fn cut_file_and_no_sound() {
        let (sound, told) = read_golden("cut.mp3");
        assert!(sound.is_ok());
        assert!(told.is_empty() || told.starts_with("note "), "{told}");
        let (sound, told) = read_golden("unfinished.mka");
        assert!(sound.is_ok());
        // обе дорожки оборваны в одном месте: сказано один раз
        assert_eq!(told.matches("файл оборван на 00:00:0").count(), 1, "{told}");
        assert_eq!(
            read_golden("screen.mkv").0,
            Err(Trouble::Unreadable("нет звуковой дорожки".into()))
        );
        for name in ["notes.txt", "нет-такого.ogg"] {
            let trouble = read_golden(name).0.unwrap_err();
            assert!(
                matches!(&trouble, Trouble::Unreadable(why) if why.starts_with("не удалось прочитать: "))
            );
        }
    }
}
