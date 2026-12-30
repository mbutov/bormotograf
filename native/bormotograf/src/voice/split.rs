//! Нарезка записи на фразы детектором речи (#234).

use super::sherpa::vad::{Segment, Silero, WINDOW};

/// Что услышал детектор.
#[derive(Debug, PartialEq)]
pub enum Heard {
    /// Прослушано столько отсчётов.
    Part(usize),
    /// Законченный кусок речи. Последнее окно записи дополняется тишиной, поэтому последний кусок
    /// может кончаться чуть позже записи.
    Speech(Segment),
}

/// Детектор речи.
pub trait Detector {
    fn accept(&self, window: &[f32]) -> Result<(), String>;
    /// Запись кончилась: последняя речь - тоже законченный кусок.
    fn finish(&self);
    fn next_segment(&self) -> Option<Segment>;
}

impl Detector for Silero {
    fn accept(&self, window: &[f32]) -> Result<(), String> {
        Silero::accept(self, window)
    }

    fn finish(&self) {
        self.flush();
    }

    fn next_segment(&self) -> Option<Segment> {
        Silero::next_segment(self)
    }
}

/// Прослушать запись новым детектором; куски речи - в found по ходу записи.
pub fn split(
    detector: &impl Detector,
    sound: &[f32],
    found: &mut dyn FnMut(Heard) -> Result<(), String>,
) -> Result<(), String> {
    let (whole, rest) = sound.as_chunks::<WINDOW>();
    let mut last = [0.0; WINDOW];
    last[..rest.len()].copy_from_slice(rest);
    let windows = whole.iter().chain((!rest.is_empty()).then_some(&last));
    for (k, window) in windows.enumerate() {
        detector.accept(window)?;
        while let Some(segment) = detector.next_segment() {
            found(Heard::Speech(segment))?;
        }
        found(Heard::Part(sound.len().min((k + 1) * WINDOW)))?;
    }
    detector.finish();
    while let Some(segment) = detector.next_segment() {
        found(Heard::Speech(segment))?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use std::cell::RefCell;

    use super::*;

    /// Каждое окно, начатое не с тишины, - кусок речи; в конце - ещё один.
    #[derive(Default)]
    struct Loud {
        heard: RefCell<usize>,
        ready: RefCell<Vec<Segment>>,
    }

    impl Loud {
        fn found(&self, length: usize) {
            let start = *self.heard.borrow();
            self.ready.borrow_mut().push(Segment { start, length });
        }
    }

    impl Detector for Loud {
        fn accept(&self, window: &[f32]) -> Result<(), String> {
            if window[0] != 0.0 {
                self.found(window.iter().filter(|x| **x != 0.0).count());
            }
            *self.heard.borrow_mut() += window.len();
            Ok(())
        }

        fn finish(&self) {
            self.found(1);
        }

        fn next_segment(&self) -> Option<Segment> {
            self.ready.borrow_mut().pop()
        }
    }

    #[test]
    fn segments_with_padded_last_window() {
        let sound = [vec![0.0f32; WINDOW], vec![1.0; WINDOW + 3]].concat();
        let mut found = Vec::new();
        split(&Loud::default(), &sound, &mut |heard| {
            found.push(heard);
            Ok(())
        })
        .unwrap();
        let speech = |start, length| Heard::Speech(Segment { start, length });
        assert_eq!(
            found,
            [
                Heard::Part(512),
                speech(512, 512),
                Heard::Part(1024),
                speech(1024, 3),
                Heard::Part(1027),
                speech(1536, 1),
            ]
        );
    }
}
