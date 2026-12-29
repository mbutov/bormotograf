//! `split`: где в записи речь (#234).
//!
//! `bormotograf split --library ФАЙЛ --vad ФАЙЛ` - запись целиком в stdin (float32
//! little-endian, 16 кГц, моно), в stdout по строке на кусок речи, по ходу чтения:
//! `НАЧАЛО ДЛИНА\n`, в отсчётах.
//!
//! Последнее окно дополняется тишиной, поэтому последний кусок может кончаться чуть позже
//! записи.

use std::io::{BufRead, Read, Write};

use super::exchange;
use super::options::Options;
use super::sherpa::vad::{Segment, Silero, WINDOW};

/// Детектор речи.
trait Detector {
    fn accept(&self, window: &[f32]) -> Result<(), String>;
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

/// Команда `split`.
pub fn run(args: &[String]) -> Result<(), String> {
    let mut options = Options::new("split", args);
    let library = options.path("--library")?;
    let vad = options.path("--vad")?;
    options.nothing_else()?;
    split(
        &Silero::load(&library, &vad)?,
        &mut std::io::stdin().lock(),
        &mut std::io::stdout().lock(),
    )
}

fn split(
    detector: &impl Detector,
    input: &mut impl BufRead,
    output: &mut impl Write,
) -> Result<(), String> {
    while let Some(window) = read_window(input)? {
        detector.accept(&window)?;
        write_segments(detector, output)?;
    }
    detector.finish();
    write_segments(detector, output)
}

/// Следующее окно, последнее - с тишиной в конце; None - запись кончилась.
fn read_window(input: &mut impl BufRead) -> Result<Option<Vec<f32>>, String> {
    let size = WINDOW * size_of::<f32>();
    let mut bytes = Vec::with_capacity(size);
    input
        .take(size as u64)
        .read_to_end(&mut bytes)
        .map_err(|e| format!("чтение stdin: {e}"))?;
    let mut window = exchange::samples(&bytes);
    if window.is_empty() {
        return Ok(None);
    }
    window.resize(WINDOW, 0.0);
    Ok(Some(window))
}

fn write_segments(detector: &impl Detector, output: &mut impl Write) -> Result<(), String> {
    while let Some(Segment { start, length }) = detector.next_segment() {
        exchange::write(output, format!("{start} {length}\n").as_bytes())?;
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
        let audio = [vec![0.0f32; WINDOW], vec![1.0; WINDOW + 3]].concat();
        let bytes: Vec<u8> = audio.iter().flat_map(|x| x.to_le_bytes()).collect();
        let mut output = Vec::new();
        split(&Loud::default(), &mut bytes.as_slice(), &mut output).unwrap();
        assert_eq!(
            String::from_utf8(output).unwrap(),
            "512 512\n1024 3\n1536 1\n"
        );
    }
}
