//! Справочник знакомых голосов: `voices/reference.json` каталога bormo, `{имя: [отпечаток, ...]}`.

use std::collections::BTreeMap;
use std::path::PathBuf;

use super::Phrase;
use super::group::Speaker;
use super::print::{Print, dot, is_same, mean, rounded};
use crate::disk::{self, Access};

/// Порог близости к справочнику и отрыв от второго кандидата: на записях созвонов с эталоном 0,78
/// речи подписано верно, 0,04 ошибочно.
const THRESHOLD: f64 = 0.6;
const MARGIN: f64 = 0.05;
/// Выступление от TURN_S секунд в группе со знакомым именем подписывается другим знакомым, если оно
/// ближе к нему с отрывом TURN_MARGIN от имени группы. На дейли, где двоих с похожими голосами
/// склеивало в одну группу, это исправило все такие выступления.
const TURN_S: f64 = 2.0;
const TURN_MARGIN: f64 = 0.03;

#[derive(Debug, Default)]
pub struct Reference(BTreeMap<String, Vec<Print>>);

/// Знакомый и его средний отпечаток.
struct Person<'a> {
    name: &'a str,
    print: Print,
}

pub fn path() -> PathBuf {
    super::folder().join("reference.json")
}

impl Reference {
    pub fn load() -> Result<Self, String> {
        let path = path();
        super::records::read(&path).map(|found| Self(found.unwrap_or_default()))
    }

    pub fn save(&self) -> Result<(), String> {
        let path = path();
        super::ensure_folder(&super::folder())?;
        let text = serde_json::to_string(&self.0).map_err(|e| e.to_string())?;
        disk::write_whole(&path, &text, Access::Owner)
            .map_err(|e| format!("{}: {e}", path.display()))
    }

    /// Имена и число записей каждого.
    pub fn names(&self) -> impl Iterator<Item = (&str, usize)> {
        self.0
            .iter()
            .map(|(name, prints)| (name.as_str(), prints.len()))
    }

    /// Запомнить голос; ответ - сколько записей у этого человека.
    pub fn add(&mut self, name: &str, print: &[f64]) -> usize {
        let prints = self.0.entry(name.to_owned()).or_default();
        prints.push(rounded(print));
        prints.len()
    }

    /// Убрать этот голос у человека: имя исправили.
    pub fn take_back(&mut self, name: &str, print: &[f64]) {
        let Some(prints) = self.0.get_mut(name) else {
            return;
        };
        if let Some(at) = prints.iter().position(|own| is_same(own, print)) {
            prints.remove(at);
        }
        if prints.is_empty() {
            self.0.remove(name);
        }
    }

    /// Забыть человека; false - его и не было.
    pub fn forget(&mut self, name: &str) -> bool {
        self.0.remove(name).is_some()
    }

    fn people(&self) -> Vec<Person<'_>> {
        self.0
            .iter()
            .map(|(name, prints)| Person {
                name,
                print: mean(prints.iter().map(|print| (print, 1.0))),
            })
            .collect()
    }

    /// Имена говорящих записи: близость не ниже порога и отрыв от второго кандидата.
    pub fn recognize(&self, speakers: &[Speaker]) -> Vec<Option<String>> {
        let people = self.people();
        let mut names: Vec<Option<String>> = vec![None; speakers.len()];
        let mut order: Vec<usize> = (0..speakers.len()).collect();
        order.sort_by(|a, b| speakers[*b].seconds.total_cmp(&speakers[*a].seconds));
        for i in order {
            let mut scores: Vec<(f64, &str)> = people
                .iter()
                .map(|person| (dot(&person.print, &speakers[i].print), person.name))
                .collect();
            scores.sort_by(|a, b| b.0.total_cmp(&a.0));
            let Some((best, name)) = scores.first() else {
                break;
            };
            let second = scores.get(1).map_or(-1.0, |(score, _)| *score);
            let is_used = names.iter().flatten().any(|used| used == name);
            if *best >= THRESHOLD && best - second >= MARGIN && !is_used {
                names[i] = Some((*name).to_owned());
            }
        }
        names
    }

    /// Имя каждой фразы: имя её говорящего, а у выступления, которое по справочнику явно ближе к
    /// другому знакомому, - его имя.
    ///
    /// Кто говорит мало (короткий статус на дейли), своей группы не набирает и попадает в группу
    /// похожего голоса, а с ней - и под чужое имя. Выступление - фразы одного говорящего подряд,
    /// фразы без отпечатка его не прерывают.
    pub fn by_turns(
        &self,
        phrases: &[Phrase],
        prints: &[Option<Print>],
        labels: &[Option<usize>],
        names: &[Option<String>],
    ) -> Vec<Option<String>> {
        let named = |label: &Option<usize>| label.and_then(|number| names[number].clone());
        let mut who: Vec<Option<String>> = labels.iter().map(named).collect();
        let people = self.people();
        let mut order: Vec<usize> = (0..phrases.len())
            .filter(|&i| labels[i].is_some())
            .collect();
        order.sort_by(|a, b| phrases[*a].start.total_cmp(&phrases[*b].start));
        for turn in order.chunk_by(|a, b| labels[*a] == labels[*b]) {
            let Some(own) = who[turn[0]].clone() else {
                continue;
            };
            if turn.iter().map(|&i| phrases[i].seconds()).sum::<f64>() < TURN_S {
                continue;
            }
            let parts = turn.iter().filter_map(|&i| prints[i].as_ref());
            let print = mean(parts.zip(turn.iter().map(|&i| phrases[i].seconds())));
            let score = |person: &Person| dot(&person.print, &print);
            let to_own = people.iter().find(|x| x.name == own).map_or(-1.0, score);
            let best = people.iter().max_by(|a, b| score(a).total_cmp(&score(b)));
            let Some(best) = best.filter(|person| person.name != own) else {
                continue;
            };
            if score(best) >= THRESHOLD && score(best) - to_own >= TURN_MARGIN {
                turn.iter()
                    .for_each(|&i| who[i] = Some(best.name.to_owned()));
            }
        }
        who
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const ANNA: [f64; 3] = [1.0, 0.0, 0.0];
    const HOST: [f64; 3] = [0.0, 0.0, 1.0];

    fn reference(boris: [f64; 3]) -> Reference {
        let mut reference = Reference::default();
        reference.add("Анна", &ANNA);
        reference.add("Борис", &boris);
        reference
    }

    fn speaker(print: [f64; 3], seconds: f64) -> Speaker {
        let print = print.to_vec();
        Speaker { print, seconds }
    }

    #[test]
    fn known_by_closeness_and_lead() {
        let similar = [0.8, 0.6, 0.0];
        let reference = reference(similar);
        let known = |found: &[Speaker]| reference.recognize(found);
        assert_eq!(known(&[speaker(ANNA, 5.0)]), [Some("Анна".into())]);
        assert_eq!(known(&[speaker(HOST, 5.0)]), [None]);
        // отрыва от второго кандидата нет
        let between = [0.9487, 0.3162, 0.0];
        assert_eq!(known(&[speaker(between, 5.0)]), [None]);
        // имя - одному: тому, кто говорил дольше
        let both = [speaker(ANNA, 5.0), speaker(ANNA, 9.0)];
        assert_eq!(known(&both), [None, Some("Анна".into())]);
        assert_eq!(Reference::default().recognize(&both), [None, None]);
    }

    /// Имена трёх фраз: первая и третья - Анны, вторая с отпечатком second длится seconds.
    fn turns(second: [f64; 3], seconds: f64, labels: [usize; 3]) -> Vec<Option<String>> {
        let at = |start: f64, end: f64| Phrase::new(start, end, "");
        let phrases = [at(0.0, 3.0), at(3.0, 3.0 + seconds), at(7.0, 10.0)];
        let prints = [ANNA, second, ANNA].map(|print| Some(print.to_vec()));
        let names = [Some("Анна".into()), None];
        let boris = [0.0, 1.0, 0.0];
        reference(boris).by_turns(&phrases, &prints, &labels.map(Some), &names)
    }

    #[test]
    fn turn_of_similar_voice_gets_its_own_name() {
        let name = |name: &str| Some(name.to_owned());
        let boris = [0.0, 1.0, 0.0];
        let kept = [name("Анна"), name("Анна"), name("Анна")];
        // вся группа подряд - одно выступление: ближе Анна
        assert_eq!(turns(boris, 3.0, [0, 0, 0]), kept);
        // чужая группа без имени так и остаётся без него
        assert_eq!(
            turns(boris, 3.0, [0, 1, 0]),
            [name("Анна"), None, name("Анна")]
        );
        // ведущий даёт слово: выступления отдельные, второе ближе к Борису
        let at = |start: f64| Phrase::new(start, start + 3.0, "");
        let phrases = [at(0.0), at(3.0), at(6.0), at(9.0)];
        let similar = [0.8, 0.6, 0.0];
        let prints = [ANNA, HOST, similar, HOST].map(|print| Some(print.to_vec()));
        let labels = [0, 1, 0, 1].map(Some);
        let names = [name("Анна"), None];
        assert_eq!(
            reference(similar).by_turns(&phrases, &prints, &labels, &names),
            [name("Анна"), None, name("Борис"), None]
        );
        // короткое выступление - по группе
        let short = [at(0.0), at(3.0), Phrase::new(6.0, 7.0, ""), at(9.0)];
        assert_eq!(
            reference(similar).by_turns(&short, &prints, &labels, &names),
            [name("Анна"), None, name("Анна"), None]
        );
    }
}
