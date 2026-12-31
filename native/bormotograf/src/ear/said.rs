//! Что и когда сыграл агент (`say`): образец его голоса для подавителя эха.
//!
//! Голос агента из динамиков попадает в микрофон. Его звук известен точно, поэтому
//! микрофон очищается от него так же, как от звука собеседника, и пользователь,
//! перебивший агента, остаётся слышен.

use super::RATE;

/// Сыгранное помнить столько.
const KEEP_S: f64 = 120.0;

struct Answer {
    start: f64,
    sound: Vec<f32>,
}

impl Answer {
    fn end(&self) -> f64 {
        self.start + self.sound.len() as f64 / RATE as f64
    }
}

#[derive(Default)]
pub struct Said {
    answers: Vec<Answer>,
}

impl Said {
    /// Агент начал играть sound в момент start; повтор того же ответа - вместо прежнего.
    pub fn add(&mut self, start: f64, sound: Vec<f32>) {
        self.answers.retain(|answer| answer.start != start);
        self.answers.push(Answer { start, sound });
    }

    /// Ответ оборван в момент t: дальше его нет.
    pub fn cut(&mut self, t: f64) {
        for answer in &mut self.answers {
            if (answer.start..answer.end()).contains(&t) {
                let keep = ((t - answer.start) * RATE as f64) as usize;
                answer.sound.truncate(keep);
            }
        }
    }

    /// Ответ, начавшийся в start, с момента from звучит на by с позже (меньше нуля - раньше).
    pub fn shift(&mut self, start: f64, from: f64, by: f64) {
        let count = (by.abs() * RATE as f64).round() as usize;
        for answer in self
            .answers
            .iter_mut()
            .filter(|answer| answer.start == start)
        {
            let at = ((from - start).max(0.0) * RATE as f64) as usize;
            let at = at.min(answer.sound.len());
            if by > 0.0 {
                answer.sound.splice(at..at, std::iter::repeat_n(0.0, count));
            } else {
                let end = (at + count).min(answer.sound.len());
                answer.sound.drain(at..end);
            }
        }
    }

    /// Агент говорил недавно: его голос стоит вычитать.
    pub fn active(&mut self, now: f64) -> bool {
        self.answers.retain(|answer| answer.end() >= now - KEEP_S);
        !self.answers.is_empty()
    }

    /// Голос агента с момента t, count отсчётов; тишина там, где он молчал.
    pub fn sound(&self, t: f64, count: usize) -> Vec<f32> {
        let mut out = vec![0.0; count];
        for answer in &self.answers {
            // место начала ответа в окне, может быть и до него
            let at = ((answer.start - t) * RATE as f64).round() as i64;
            let skip = usize::try_from(-at).unwrap_or(0);
            let from = usize::try_from(at).unwrap_or(0);
            let sound = answer.sound.get(skip..).unwrap_or_default();
            let window = out.get_mut(from..).unwrap_or_default();
            window.iter_mut().zip(sound).for_each(|(o, s)| *o += s);
        }
        out
    }

    /// Начало ответа, который звучит в момент t.
    pub fn playing(&self, t: f64) -> Option<f64> {
        let mut answers = self.answers.iter();
        let playing = answers.find(|answer| (answer.start..answer.end()).contains(&t));
        playing.map(|answer| answer.start)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn window_and_cut() {
        let mut said = Said::default();
        assert!(!said.active(100.0));
        said.add(100.0, vec![1.0; RATE]);
        let window = said.sound(99.5, RATE);
        assert_eq!(window[..RATE / 2], vec![0.0; RATE / 2]);
        assert_eq!(window[RATE / 2..], vec![1.0; RATE / 2]);
        let window = said.sound(100.75, RATE);
        assert_eq!(window.iter().sum::<f32>(), RATE as f32 / 4.0);
        assert_eq!(said.sound(500.0, 10), [0.0; 10]);
        assert_eq!(said.sound(0.0, 10), [0.0; 10]);
        assert_eq!(said.playing(100.5), Some(100.0));
        assert_eq!(said.playing(101.0), None);
        said.cut(100.25);
        assert_eq!(said.playing(100.5), None);
        assert_eq!(said.sound(100.0, RATE).iter().sum::<f32>(), 4000.0);
        assert!(said.active(220.0));
        assert!(!said.active(221.0)); // забыт
    }
    #[test]
    fn shifted_from_moment() {
        let mut said = Said::default();
        said.add(100.0, vec![1.0; RATE]);
        said.shift(100.0, 100.5, 0.25);
        let expected = [
            [1.0; RATE / 4],
            [1.0; RATE / 4],
            [0.0; RATE / 4],
            [1.0; RATE / 4],
        ];
        assert_eq!(said.sound(100.0, RATE), expected.concat());
        assert_eq!(said.playing(101.2), Some(100.0)); // звучит дольше
        said.shift(100.0, 100.5, -0.25);
        assert_eq!(said.sound(100.0, RATE), vec![1.0; RATE]);
        assert_eq!(said.playing(101.2), None);
        said.shift(100.0, 200.0, -1.0); // за концом ответа сдвигать нечего
        said.shift(50.0, 50.0, 1.0); // такого ответа нет
        assert_eq!(said.playing(100.9), Some(100.0));
    }
}
