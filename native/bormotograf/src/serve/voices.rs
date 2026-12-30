//! Справочник голосов (`bormo name`): фразы одного человека для `chat --voice`.
//!
//! Отпечатки голосов - биометрия: только в памяти этого процесса, наружу не выводить.

use std::collections::BTreeMap;
use std::path::Path;

/// Близость отпечатка фразы к человеку. На созвонах (13 записей, эталон по содержанию, отпечаток
/// человека из другой записи) фразы 1-4 с: 17% фраз человека не проходят, проходят 4-9% чужих.
const THRESHOLD: f32 = 0.45;

/// Человек из справочника.
pub struct Voice {
    pub name: String,
    print: Vec<f32>,
}

impl Voice {
    /// Человек name; его имя - без учёта регистра.
    pub fn find(home: &Path, name: &str) -> Result<Self, String> {
        let text = std::fs::read_to_string(home.join("voices").join("reference.json"));
        let known: BTreeMap<String, Vec<Vec<f32>>> = text
            .ok()
            .and_then(|text| serde_json::from_str(&text).ok())
            .unwrap_or_default();
        let wanted = name.to_lowercase();
        let mut known = known.into_iter();
        known
            .find(|(known, _)| known.to_lowercase() == wanted)
            .map(|(name, prints)| Self {
                name,
                print: mean(&prints),
            })
            .ok_or_else(|| {
                format!(
                    "в справочнике голосов нет '{name}': bormo voices - список, как добавить себя - \
                     bormo name"
                )
            })
    }

    /// Фраза с отпечатком print сказана этим голосом; None - отпечатка нет.
    pub fn is_same(&self, print: Option<&[f32]>) -> bool {
        let closeness = |print: &[f32]| self.print.iter().zip(print).map(|(a, b)| a * b).sum();
        print.is_some_and(|print| {
            let closeness: f32 = closeness(print);
            closeness >= THRESHOLD
        })
    }
}

/// Средний отпечаток длины 1.
fn mean(prints: &[Vec<f32>]) -> Vec<f32> {
    let mut sum = vec![0.0; prints.first().map_or(0, Vec::len)];
    for print in prints {
        sum.iter_mut().zip(print).for_each(|(sum, x)| *sum += x);
    }
    let length = sum.iter().map(|x| x * x).sum::<f32>().sqrt();
    if length > 0.0 {
        sum.iter_mut().for_each(|x| *x /= length);
    }
    sum
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;

    #[test]
    fn phrases_of_one_person() {
        let home = temp_dir("voices");
        assert!(Voice::find(&home, "Я Сам").is_err()); // справочника ещё нет
        std::fs::create_dir(home.join("voices")).unwrap();
        let reference = r#"{"Я Сам": [[1, 0, 0], [0.8, 0.6, 0]], "Коллега": [[0, 0, 1]]}"#;
        std::fs::write(home.join("voices/reference.json"), reference).unwrap();
        let me = Voice::find(&home, "я сам").unwrap();
        assert_eq!(me.name, "Я Сам");
        assert!(me.is_same(Some(&[1.0, 0.0, 0.0])));
        assert!(!me.is_same(Some(&[0.0, 0.0, 1.0])));
        assert!(!me.is_same(None));
        let problem = Voice::find(&home, "Кто-то").err().unwrap();
        assert!(problem.contains("нет 'Кто-то'"), "{problem}");
        std::fs::remove_dir_all(home).unwrap();
    }
}
