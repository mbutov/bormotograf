//! Голос Piper 1.5 - в формат sherpa-onnx.
//!
//! Голоса переобучены без lessac: его записи не разрешают коммерческое использование. sherpa-onnx
//! ждёт в модели свои метаданные, а таблицу фонем - отдельным файлом. Переводится голос один раз.

use std::fs::File;
use std::io::Write;
use std::path::{Path, PathBuf};

use serde::Deserialize;
use serde_json::{Map, Value};

use super::catalog::{HubModel, WebFile};
use super::store::{Staging, Store, cut, disk, settle};
use crate::fetch::{Failure, Hash, Meter};

/// Поле metadata_props в ModelProto и поля key и value в нём, все - с длиной.
const METADATA_TAG: u8 = 14 << 3 | 2;
const KEY_TAG: u8 = 1 << 3 | 2;
const VALUE_TAG: u8 = 2 << 3 | 2;
const REVISION_CHARS: usize = 12;

/// Настройки голоса рядом с моделью (.onnx.json).
#[derive(Deserialize)]
struct Config {
    espeak: Espeak,
    num_speakers: u32,
    audio: Audio,
    phoneme_id_map: Map<String, Value>,
}

#[derive(Deserialize)]
struct Espeak {
    voice: String,
}

#[derive(Deserialize)]
struct Audio {
    sample_rate: u32,
}

/// Каталог голоса name в формате sherpa-onnx: model.onnx, tokens.txt, config.json, MODEL_CARD.
pub fn converted(
    store: &Store,
    name: &str,
    hub: &HubModel,
    github: &[WebFile; 3],
) -> Result<PathBuf, Failure> {
    let folder = store.home.join("piper");
    let revision: String = hub.revision.chars().take(REVISION_CHARS).collect();
    let target = folder.join(format!("ru_RU-{name}-medium-{revision}"));
    if ready(&target) {
        return Ok(target);
    }
    if let Some(snapshot) = store.snapshot_of(hub) {
        let files: Vec<PathBuf> = hub.files.iter().map(|file| snapshot.join(file)).collect();
        convert(name, &files, &github[0].sha256, &target)?;
        return Ok(target);
    }
    let staging = Staging::new(&store.home, &hub.name)?;
    let mut files = Vec::new();
    for file in github {
        let path = staging.path.join(&file.name);
        store.download(file, &path).map_err(|failure| match failure {
            Failure::Download(reason) => Failure::Refused(format!(
                "голос {name}: Hugging Face недоступен, запасной источник на GitHub тоже ({}); через \
                 зеркало HF - переменная HF_ENDPOINT",
                cut(&reason)
            )),
            refused => refused,
        })?;
        files.push(path);
    }
    convert(name, &files, &github[0].sha256, &target)?;
    Ok(target)
}

fn ready(target: &Path) -> bool {
    target.join("model.onnx").is_file()
}

/// files - модель, её настройки, описание с лицензией.
fn convert(name: &str, files: &[PathBuf], sha256: &str, target: &Path) -> Result<(), Failure> {
    let [model, config, card] = files else {
        return Err(Failure::Refused(format!("голос {name}: нужны три файла")));
    };
    let known = Hash::parse(sha256)
        .is_some_and(|sum| sum.matches(model, &Meter::default()).unwrap_or(false));
    if !known {
        return Err(Failure::Refused(format!(
            "голос {name}: файл {} не совпадает с закреплённой суммой, удалите его и повторите",
            model.display()
        )));
    }
    let text = std::fs::read_to_string(config).map_err(|e| disk(config, &e))?;
    let settings: Config = serde_json::from_str(&text)
        .map_err(|e| Failure::Refused(format!("голос {name}: {}: {e}", config.display())))?;
    let parent = target.parent().unwrap_or(target);
    let label = target.file_name().unwrap_or_default().to_string_lossy();
    let staging = Staging::new(parent, &label)?;
    let fresh = staging.path.join("голос");
    write(&settings, [model, config, card], &fresh).map_err(|e| disk(&fresh, &e))?;
    settle(&fresh, target, ready)
}

fn write(
    settings: &Config,
    [model, config, card]: [&Path; 3],
    fresh: &Path,
) -> std::io::Result<()> {
    std::fs::create_dir(fresh)?;
    copy(model, &fresh.join("model.onnx"))?.write_all(&metadata(settings))?;
    std::fs::write(fresh.join("tokens.txt"), tokens(&settings.phoneme_id_map))?;
    copy(config, &fresh.join("config.json"))?;
    copy(card, &fresh.join("MODEL_CARD"))?;
    Ok(())
}

/// Копия, открытая на запись: права источника, в отличие от std::fs::copy, не переносятся - в кэше
/// Hugging Face файлы бывают только для чтения.
fn copy(from: &Path, to: &Path) -> std::io::Result<File> {
    let mut target = File::create(to)?;
    std::io::copy(&mut File::open(from)?, &mut target)?;
    Ok(target)
}

/// Строки "знак номер". Дифтонги ("aɪ") Piper 1.5 записал одним символом, sherpa-onnx берёт только
/// по одному знаку; в русских записях они почти не встречаются.
fn tokens(phonemes: &Map<String, Value>) -> String {
    phonemes
        .iter()
        .filter(|(symbol, _)| symbol.chars().count() == 1)
        .map(|(symbol, ids)| format!("{symbol} {}\n", ids[0]))
        .collect()
}

/// Метаданные sherpa-onnx байтами protobuf. Дописанные в конец файла модели, они добавляются к её
/// метаданным: повторяющееся поле можно продолжать в любом месте сообщения.
fn metadata(settings: &Config) -> Vec<u8> {
    let fields = [
        ("model_type", "vits".to_string()),
        ("comment", "piper".into()),
        ("language", "Russian".into()),
        ("voice", settings.espeak.voice.clone()),
        ("has_espeak", "1".into()),
        ("n_speakers", settings.num_speakers.to_string()),
        ("sample_rate", settings.audio.sample_rate.to_string()),
    ];
    let mut out = Vec::new();
    for (key, value) in fields {
        let mut entry = Vec::new();
        field(&mut entry, KEY_TAG, key.as_bytes());
        field(&mut entry, VALUE_TAG, value.as_bytes());
        field(&mut out, METADATA_TAG, &entry);
    }
    out
}

fn field(out: &mut Vec<u8>, tag: u8, data: &[u8]) {
    out.push(tag);
    let mut size = data.len();
    while size >= 0x80 {
        out.push(size as u8 | 0x80);
        size >>= 7;
    }
    out.push(size as u8);
    out.extend_from_slice(data);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn protobuf_field() {
        let mut out = Vec::new();
        field(&mut out, METADATA_TAG, &[7; 200]);
        assert_eq!(&out[..3], [0x72, 0xC8, 0x01]); // поле 14, длина 200 - два байта
        assert_eq!(out.len(), 203);
    }

    #[test]
    fn diphthongs_skipped() {
        let map = serde_json::json!({"_": [0], "a": [14], "aɪ": [161], " ": [3]});
        let text = tokens(map.as_object().unwrap());
        let mut lines: Vec<&str> = text.lines().collect();
        lines.sort_unstable();
        assert_eq!(lines, ["  3", "_ 0", "a 14"]);
    }
}
