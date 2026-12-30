//! Фразы записи - по говорящим: одна группа близких отпечатков - один человек.
//!
//! Группируются фразы, а не отдельная разметка звука: каждая фраза bormo и так получает одного
//! говорящего. На созвонах с 16 участниками (10 записей, эталон по содержанию) это 0,94 верно
//! отнесённой речи против 0,86 у разметки pyannote, и в 19 раз быстрее.

use super::Phrase;
use super::print::{Print, dot, mean};

/// Фразы от стольких секунд образуют группы, короче - присоединяются к ближайшей.
const CORE_S: f64 = 2.0;
/// Группы сливаются, пока средняя близость их фраз не ниже.
const THRESHOLD: f64 = 0.5;

/// Говорящий записи.
#[derive(Debug, PartialEq)]
pub struct Speaker {
    /// Секунд его речи.
    pub seconds: f64,
    pub print: Print,
}

/// Номер говорящего каждой фразы (None - отпечатка нет) и сами говорящие; count - сколько их, 0 -
/// неизвестно.
pub fn speakers(
    phrases: &[Phrase],
    prints: &[Option<Print>],
    count: usize,
) -> (Vec<Option<usize>>, Vec<Speaker>) {
    let with_print = |least: f64| -> Vec<usize> {
        let found = (0..phrases.len()).filter(|&i| prints[i].is_some());
        found.filter(|&i| phrases[i].seconds() >= least).collect()
    };
    let mut core = with_print(CORE_S);
    if core.is_empty() {
        core = with_print(0.0);
    }
    let known: Vec<&Print> = core.iter().filter_map(|&i| prints[i].as_ref()).collect();
    let mut labels = vec![None; phrases.len()];
    for (&i, number) in core.iter().zip(group(&known, count)) {
        labels[i] = Some(number);
    }
    let found = labels.iter().flatten().max().map_or(0, |last| last + 1);
    let spoken = |labels: &[Option<usize>], number| {
        let own = |i: &usize| labels[*i] == Some(number);
        let own: Vec<usize> = (0..phrases.len()).filter(own).collect();
        let parts = own.iter().filter_map(|&i| prints[i].as_ref());
        let print = mean(parts.zip(own.iter().map(|&i| phrases[i].seconds())));
        let seconds = own.iter().map(|&i| phrases[i].seconds()).sum();
        Speaker { seconds, print }
    };
    let centers: Vec<Speaker> = (0..found).map(|number| spoken(&labels, number)).collect();
    for (label, print) in labels.iter_mut().zip(prints) {
        if let (None, Some(print)) = (&label, print) {
            *label = nearest(centers.iter().map(|center| dot(&center.print, print)));
        }
    }
    let all = (0..found).map(|number| spoken(&labels, number)).collect();
    (labels, all)
}

/// Место наибольшего значения, первого из равных.
fn nearest(values: impl Iterator<Item = f64>) -> Option<usize> {
    let mut best: Option<(usize, f64)> = None;
    for (i, value) in values.enumerate() {
        if best.is_none_or(|(_, most)| value > most) {
            best = Some((i, value));
        }
    }
    best.map(|(i, _)| i)
}

/// Агломеративная группировка (средняя связь, косинус): номер группы каждого отпечатка, 0 - самая
/// большая. Слияние - пока средняя близость групп не ниже THRESHOLD, а с count - пока групп больше.
fn group(prints: &[&Print], count: usize) -> Vec<usize> {
    let mut groups = Groups::new(prints);
    while let Some((closeness, a, b)) = groups.closest() {
        let is_done = match count {
            0 => closeness < THRESHOLD,
            count => groups.members.iter().flatten().count() <= count,
        };
        if is_done {
            break;
        }
        groups.merge(a, b);
    }
    let mut members: Vec<Vec<usize>> = groups.members.into_iter().flatten().collect();
    members.sort_by_key(|own| std::cmp::Reverse(own.len()));
    let mut labels = vec![0; prints.len()];
    for (number, own) in members.iter().enumerate() {
        own.iter().for_each(|&i| labels[i] = number);
    }
    labels
}

struct Groups {
    /// Средняя близость групп; у слитых и с самой собой - минус бесконечность.
    closeness: Vec<Vec<f64>>,
    /// Ближайшая группа каждой: чтобы не искать по всей таблице на каждом слиянии.
    nearest: Vec<(f64, usize)>,
    /// Что в группе; None - слита с другой.
    members: Vec<Option<Vec<usize>>>,
}

impl Groups {
    fn new(prints: &[&Print]) -> Self {
        let own = f64::NEG_INFINITY;
        let row = |i: usize| {
            let close = |j: usize| match i == j {
                true => own,
                false => dot(prints[i], prints[j]),
            };
            (0..prints.len()).map(close).collect()
        };
        let closeness: Vec<Vec<f64>> = (0..prints.len()).map(row).collect();
        Self {
            nearest: closeness.iter().map(|row| nearest_in(row)).collect(),
            closeness,
            members: (0..prints.len()).map(|i| Some(vec![i])).collect(),
        }
    }

    /// Две самые близкие группы; None - осталась одна.
    fn closest(&self) -> Option<(f64, usize, usize)> {
        let a = nearest(self.nearest.iter().map(|(closeness, _)| *closeness))?;
        let (closeness, b) = self.nearest[a];
        closeness.is_finite().then_some((closeness, a, b))
    }

    /// Группа b - в группу a; близость новой к остальным - по Лансу-Уильямсу.
    fn merge(&mut self, a: usize, b: usize) {
        let moved = self.members[b].take().unwrap_or_default();
        let joined = moved.len() as f64;
        let own = self.members[a].get_or_insert_default();
        let size = own.len() as f64;
        own.extend(moved);
        for i in 0..self.members.len() {
            if i == a || i == b || self.members[i].is_none() {
                continue;
            }
            let sum = size * self.closeness[a][i] + joined * self.closeness[b][i];
            let mean = sum / (size + joined);
            self.closeness[a][i] = mean;
            self.closeness[i][a] = mean;
            self.closeness[i][b] = f64::NEG_INFINITY;
            let (most, at) = self.nearest[i];
            if at == a || at == b {
                self.nearest[i] = nearest_in(&self.closeness[i]);
            } else if mean > most || (mean == most && a < at) {
                self.nearest[i] = (mean, a);
            }
        }
        self.closeness[a][b] = f64::NEG_INFINITY;
        self.nearest[a] = nearest_in(&self.closeness[a]);
        self.closeness[b] = Vec::new();
        self.nearest[b] = (f64::NEG_INFINITY, 0);
    }
}

fn nearest_in(row: &[f64]) -> (f64, usize) {
    nearest(row.iter().copied()).map_or((f64::NEG_INFINITY, 0), |j| (row[j], j))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Отпечаток на плоскости под углом degrees.
    fn at(degrees: f64) -> Print {
        vec![degrees.to_radians().cos(), degrees.to_radians().sin()]
    }

    fn grouped(angles: &[f64], count: usize) -> Vec<usize> {
        let prints: Vec<Print> = angles.iter().map(|angle| at(*angle)).collect();
        group(&prints.iter().collect::<Vec<_>>(), count)
    }

    #[test]
    fn groups_by_closeness_or_count() {
        // порог 0,5 - это 60 градусов; самая большая группа - первая
        assert_eq!(grouped(&[90.0, 0.0, 10.0, 95.0, 5.0], 0), [1, 0, 0, 1, 0]);
        assert_eq!(grouped(&[90.0, 0.0, 10.0, 95.0, 5.0], 1), [0; 5]);
        assert_eq!(grouped(&[0.0, 20.0, 21.0], 2), [1, 0, 0]);
        assert_eq!(grouped(&[0.0, 20.0], 5), [0, 1]);
        assert_eq!(grouped(&[7.0], 0), [0]);
        assert!(grouped(&[], 0).is_empty());
    }

    /// Та же группировка без запоминания ближайших.
    fn plain(angles: &[f64]) -> Vec<Vec<usize>> {
        let mut groups: Vec<Vec<usize>> = (0..angles.len()).map(|i| vec![i]).collect();
        loop {
            let mut best = (THRESHOLD, 0, 0);
            for a in 0..groups.len() {
                for b in a + 1..groups.len() {
                    let pairs = groups[a]
                        .iter()
                        .flat_map(|i| groups[b].iter().map(move |j| (i, j)));
                    let sum: f64 = pairs
                        .map(|(i, j)| dot(&at(angles[*i]), &at(angles[*j])))
                        .sum();
                    let mean = sum / (groups[a].len() * groups[b].len()) as f64;
                    if mean > best.0 {
                        best = (mean, a, b);
                    }
                }
            }
            if best.1 == best.2 {
                return groups;
            }
            let moved = groups.remove(best.2);
            groups[best.1].extend(moved);
        }
    }

    #[test]
    fn same_as_plain_search() {
        // углы вразброс, без повторов
        let angles: Vec<f64> = (0..60)
            .map(|i| f64::from(i * i * 37 % 1009) * 0.35)
            .collect();
        let labels = grouped(&angles, 0);
        let expected = plain(&angles);
        assert!(expected.len() > 2);
        assert_eq!(labels.iter().max(), Some(&(expected.len() - 1)));
        for own in expected {
            assert!(own.iter().all(|i| labels[*i] == labels[own[0]]));
        }
    }

    #[test]
    fn short_phrases_join_groups() {
        let phrase = |start: f64, end: f64| Phrase::new(start, end, "");
        let phrases = [
            phrase(0.0, 3.0),
            phrase(3.0, 6.0),
            phrase(6.0, 7.0), // короткая: ближе ко второму
            phrase(7.0, 7.1), // без отпечатка
        ];
        let prints = [Some(at(0.0)), Some(at(90.0)), Some(at(70.0)), None];
        let (labels, found) = speakers(&phrases, &prints, 0);
        assert_eq!(labels, [Some(0), Some(1), Some(1), None]);
        assert_eq!(found.len(), 2);
        assert!((found[1].seconds - 4.0).abs() < 1e-9);
        assert!(dot(&found[1].print, &at(85.0)) > 0.999);
        // все короткие: группируются они
        let (labels, _) = speakers(&phrases[2..3], &prints[2..3], 0);
        assert_eq!(labels, [Some(0)]);
        let (labels, found) = speakers(&phrases[3..], &prints[3..], 0);
        assert_eq!((labels, found.len()), (vec![None], 0));
    }
}
