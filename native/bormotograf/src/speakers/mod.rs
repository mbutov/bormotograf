//! Кто говорит: разметка расшифровки по голосам, знакомые, имена (`transcribe --speakers`, `speakers`,
//! `name`, `voices`).
//!
//! * group.rs - фразы записи по говорящим;
//! * reference.rs - справочник знакомых голосов;
//! * records.rs - отпечатки говорящих отдельных записей;
//! * transcript.rs - строки расшифровки;
//! * print.rs - сами отпечатки.
//!
//! Отпечатки голосов - биометрия: лежат только в `voices` каталога bormo, наружу не выводятся.

mod group;
mod print;
pub mod records;
pub mod reference;
pub mod transcript;

use std::path::{Path, PathBuf};

use crate::models;
use print::{Print, mean, rounded};
use records::{Voice, Voices};
use reference::Reference;

const RATE: f64 = 16000.0;
/// Отпечаток фразы короче считается по стольким секундам вокруг её середины.
pub const SHORT_S: f64 = 1.0;

/// Чьей фразы голос не узнать: отпечатка нет.
const NOBODY: &str = "?";

/// Фраза записи, секунды от её начала.
#[derive(Debug, Clone, PartialEq)]
pub struct Phrase {
    pub start: f64,
    pub end: f64,
    pub text: String,
}

impl Phrase {
    pub fn new(start: f64, end: f64, text: &str) -> Self {
        let text = text.to_owned();
        Self { start, end, text }
    }

    fn seconds(&self) -> f64 {
        self.end - self.start
    }

    /// Звук фразы, достаточный для отпечатка.
    fn heard<'a>(&self, sound: &'a [f32]) -> &'a [f32] {
        let (mut start, mut end) = (self.start, self.end);
        if self.seconds() < SHORT_S {
            let middle = f64::midpoint(start, end);
            (start, end) = (middle - SHORT_S / 2.0, middle + SHORT_S / 2.0);
        }
        let at = |seconds: f64| ((seconds.max(0.0) * RATE) as usize).min(sound.len());
        &sound[at(start)..at(end)]
    }
}

/// Каталог отпечатков.
fn folder() -> PathBuf {
    models::home().join("voices")
}

/// Каталог, который читает только владелец: домашний каталог бывает общедоступным.
fn ensure_folder(path: &Path) -> Result<(), String> {
    let created = std::fs::create_dir_all(path);
    #[cfg(unix)]
    let created = created.and_then(|()| {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o700))
    });
    created.map_err(|e| format!("{}: {e}", path.display()))
}

/// Отпечаток звука от модели; нули - звук слишком короткий.
fn print_of(found: &[f32]) -> Option<Print> {
    let is_known = found.iter().any(|x| *x != 0.0);
    is_known.then(|| found.iter().map(|x| f64::from(*x)).collect())
}

/// Подписать фразы звука sound говорящими; count - сколько их, 0 - неизвестно.
///
/// embed - модель отпечатков. Отпечатки говорящих остаются для `bormo name` расшифровки transcript.
pub fn label(
    phrases: &[Phrase],
    sound: &[f32],
    count: usize,
    transcript: &Path,
    mut embed: impl FnMut(&[f32]) -> Result<Vec<f32>, String>,
) -> Result<Vec<String>, String> {
    let prints = phrases
        .iter()
        .map(|phrase| embed(phrase.heard(sound)).map(|found| print_of(&found)));
    let prints = prints.collect::<Result<Vec<_>, String>>()?;
    let (who, voices) = named(phrases, &prints, count, &Reference::load()?);
    records::save(&records::path(transcript), &voices)?;
    records::forget_old();
    Ok(who)
}

/// Подпись каждой фразы и отпечатки говорящих: знакомые - по имени, остальные - "Говорящий N".
fn named(
    phrases: &[Phrase],
    prints: &[Option<Print>],
    count: usize,
    reference: &Reference,
) -> (Vec<String>, Voices) {
    let (labels, speakers) = group::speakers(phrases, prints, count);
    let names = reference.recognize(&speakers);
    let persons = reference.by_turns(phrases, prints, &labels, &names);
    let mut strangers: Vec<usize> = Vec::new();
    let stranger = |place: usize| format!("Говорящий {}", place + 1);
    let mut who = Vec::new();
    for (label, person) in labels.into_iter().zip(persons) {
        who.push(match (label, person) {
            (None, _) => NOBODY.to_owned(),
            (_, Some(person)) => person,
            (Some(number), None) => {
                let known = strangers.iter().position(|x| *x == number);
                stranger(known.unwrap_or_else(|| {
                    strangers.push(number);
                    strangers.len() - 1
                }))
            }
        });
    }
    let voices = speakers.iter().zip(names).enumerate();
    let voices = voices.map(|(number, (speaker, name))| {
        let place = strangers.iter().position(|x| *x == number);
        let label = name.or(place.map(stranger)).unwrap_or(NOBODY.to_owned());
        let voice = Voice {
            seconds: (speaker.seconds * 10.0).round() / 10.0,
            embedding: rounded(&speaker.print),
        };
        (label, voice)
    });
    let voices = voices.collect();
    (who, voices)
}

/// Отпечаток голоса по кускам речи одного человека.
pub fn voice_of(
    pieces: &[Vec<f32>],
    mut embed: impl FnMut(&[f32]) -> Result<Vec<f32>, String>,
) -> Result<Vec<f64>, String> {
    let mut prints = Vec::new();
    for piece in pieces {
        if let Some(print) = print_of(&embed(piece)?) {
            prints.push((print, piece.len() as f64));
        }
    }
    Ok(mean(prints.iter().map(|(print, weight)| (print, *weight))))
}
