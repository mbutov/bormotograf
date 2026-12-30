//! `bormo speakers`, `name` и `voices`: кто говорит в расшифровке и чьи голоса знакомы.

use std::collections::BTreeMap;
use std::path::Path;

use serde_json::json;

use super::Options;
use super::transcribe::{ensure_readable, explained};
use crate::disk;
use crate::ear::segmenter::{Heard, Segmenter};
use crate::ear::{FRAME, RATE};
use crate::entry::Entry;
use crate::fetch::{Failure, reply};
use crate::serve::engines::Engines;
use crate::speakers::records::{self, Voices};
use crate::speakers::reference::Reference;
use crate::speakers::{self, SHORT_S, transcript};
use crate::terminal::print;
use crate::voice::recording::sound;

/// В примеры - реплики длиннее: по коротким говорящего не узнать.
const EXAMPLE_MIN: usize = 40;
const EXAMPLE_MAX: usize = 200;
/// Для отпечатка нужно хотя бы столько речи, с.
const ADD_MIN_S: f64 = 10.0;

pub fn show(options: Options) -> Result<(), String> {
    let text = read(Path::new(options.text("transcript").unwrap_or_default()))?;
    let count = options.number("examples").unwrap_or(0.0) as usize;
    for (who, replies) in transcript::replies(&text) {
        print(&format!("== {who}: реплик {}\n", replies.len()));
        let long = replies.iter().filter(|x| x.chars().count() > EXAMPLE_MIN);
        for reply in long.take(count) {
            let shown: String = reply.chars().take(EXAMPLE_MAX).collect();
            print(&format!("   {shown}\n"));
        }
    }
    Ok(())
}

fn read(path: &Path) -> Result<String, String> {
    std::fs::read_to_string(path).map_err(|e| {
        format!(
            "не прочитать {}: {}",
            path.display(),
            disk::reason(path, &e)
        )
    })
}

/// Подставить имена ("Говорящий 1=Имя") и запомнить голоса.
pub fn name(options: Options) -> Result<(), String> {
    let path = Path::new(options.text("transcript").unwrap_or_default());
    let text = read(path)?;
    let pairs = options.words("pairs");
    let names = names(&pairs)?;
    let (renamed, counts) = transcript::rename(&text, &names);
    let file = records::find(path);
    let voices: Voices = records::read(&file)?.unwrap_or_default();
    let is_missing = |old: &&&str| !counts.contains_key(**old) && !voices.contains_key(**old);
    let missing: Vec<&str> = names.keys().filter(is_missing).copied().collect();
    if !missing.is_empty() {
        return Err(format!(
            "в {} нет говорящих: {} (кто есть - bormo speakers {})",
            path.file_name().unwrap_or_default().to_string_lossy(),
            missing.join(", "),
            path.display()
        ));
    }
    std::fs::write(path, renamed)
        .map_err(|e| format!("не записать {}: {}", path.display(), disk::reason(path, &e)))?;
    let remembered = names
        .keys()
        .filter(|old| voices.contains_key(**old))
        .count();
    if remembered > 0 {
        remember(voices, &names, &file)?;
    }
    let replies: usize = counts.values().sum();
    print(&format!(
        "имена подставлены: {}, реплик: {replies}, голосов запомнено: {remembered}\n",
        names.len()
    ));
    Ok(())
}

fn names<'a>(pairs: &[&'a str]) -> Result<BTreeMap<&'a str, &'a str>, String> {
    let mut names = BTreeMap::new();
    for pair in pairs {
        let (old, new) = pair.split_once('=').unwrap_or((pair, ""));
        let (old, new) = (old.trim(), new.trim());
        if new.is_empty() {
            return Err(format!("нужно 'Говорящий N=Имя': {pair}"));
        }
        if let Some(wrong) = [old, new].into_iter().find(|x| !transcript::is_label(x)) {
            return Err(format!(
                "имя - до 60 знаков, без двоеточия, квадратных скобок и переводов строки: {wrong:?}"
            ));
        }
        names.insert(old, new);
    }
    Ok(names)
}

/// Голоса записи - в справочник под новыми именами.
fn remember(voices: Voices, names: &BTreeMap<&str, &str>, file: &Path) -> Result<(), String> {
    let mut reference = Reference::load()?;
    let known = names
        .iter()
        .filter_map(|(old, new)| Some((old, new, voices.get(*old)?)));
    let known: Vec<_> = known.collect();
    for (old, _, voice) in &known {
        reference.take_back(old, &voice.embedding); // исправление имени: у прежнего человека голоса нет
    }
    for (_, new, voice) in &known {
        reference.add(new, &voice.embedding);
    }
    reference.save()?;
    let renamed = voices.into_iter().map(|(label, voice)| {
        let new = names.get(label.as_str()).copied();
        (new.map_or(label, str::to_owned), voice)
    });
    records::save(file, &renamed.collect())
}

pub fn voices(entry: &Entry, options: Options) -> Result<(), String> {
    if let [name, path] = options.words("add")[..] {
        return add(entry, name, Path::new(path));
    }
    let mut reference = Reference::load()?;
    if let Some(name) = options.text("forget") {
        if !reference.forget(name) {
            return Err(format!("в справочнике нет '{name}'"));
        }
        reference.save()?;
        records::forget(name)?;
        print(&format!("'{name}' удалён из справочника\n"));
        return Ok(());
    }
    let list: String = reference
        .names()
        .map(|(name, count)| format!("{name}: записей {count}\n"))
        .collect();
    print(match list.is_empty() {
        true => "справочник голосов пуст: имена появятся после `bormo name`\n",
        false => &list,
    });
    Ok(())
}

/// Запомнить голос человека по записи, где говорит только он.
fn add(entry: &Entry, name: &str, path: &Path) -> Result<(), String> {
    ensure_readable(path)?;
    let sound = sound::own(path).map_err(|trouble| explained(trouble, path))?;
    let pieces = speech(&sound);
    let seconds = pieces.iter().map(Vec::len).sum::<usize>() as f64 / RATE as f64;
    if seconds < ADD_MIN_S {
        return Err(format!(
            "в записи {seconds:.0} с речи, нужно не меньше {ADD_MIN_S:.0} с"
        ));
    }
    let library = entry.library()?.to_string_lossy().into_owned();
    let engines = Engines::new(library, Vec::new(), String::new())?;
    let print_of_voice = speakers::voice_of(&pieces, |sound| engines.print(sound))?;
    let mut reference = Reference::load()?;
    let count = reference.add(name, &print_of_voice);
    reference.save()?;
    print(&format!(
        "голос '{name}' запомнен: {seconds:.0} с речи, записей у него {count}\n"
    ));
    Ok(())
}

/// Фразы, достаточно длинные для отпечатка.
fn speech(sound: &[f32]) -> Vec<Vec<f32>> {
    let mut segmenter = Segmenter::new(false, false);
    let mut heard = Vec::new();
    let mut end = 0.0;
    for frame in sound.as_chunks::<FRAME>().0 {
        end += FRAME as f64 / RATE as f64;
        segmenter.push(frame, end, &mut heard);
    }
    segmenter.finish(end, &mut heard);
    let phrases = heard.into_iter().filter_map(|heard| match heard {
        Heard::Phrase(phrase) => Some(phrase.sound),
        Heard::Speech(_) => None,
    });
    phrases
        .filter(|sound| sound.len() as f64 >= SHORT_S * RATE as f64)
        .collect()
}

/// Команда `transcript ФАЙЛ`: расшифровка ли это. У неё есть отпечатки голосов или каждая строка - с
/// отметкой времени; спрашивает MCP-сервер, чтобы `name` не правила посторонний текст (#138).
pub fn check(args: &[String]) -> Result<(), String> {
    let [path] = args else {
        return Err("transcript: нужен один файл".into());
    };
    let path = Path::new(path);
    // отпечатки - только этой расшифровки: по одному имени подошёл бы и чужой файл
    let found = match records::path(path).exists() {
        true => Ok(true),
        false => read(path).map(|text| transcript::is_transcript(&text)),
    };
    reply(
        found
            .map(|is_transcript| json!({"transcript": is_transcript}))
            .map_err(Failure::Refused),
    )
}
