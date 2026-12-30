//! Отпечаток голоса: числа, по близости которых узнают человека.
//!
//! Это биометрия: хранится только в каталоге bormo, в файлах владельца, и никуда не выводится.

/// Нормированный: длина 1.
pub type Print = Vec<f64>;

/// Знаков после запятой в файлах.
const PRECISION: f64 = 1e5;

/// Близость двух отпечатков: от -1 до 1.
pub fn dot(a: &[f64], b: &[f64]) -> f64 {
    a.iter().zip(b).map(|(x, y)| x * y).sum()
}

/// Средний отпечаток по частям и их весам.
pub fn mean<'a>(parts: impl Iterator<Item = (&'a Print, f64)>) -> Print {
    let mut sum = Print::new();
    for (print, weight) in parts {
        sum.resize(print.len(), 0.0);
        for (total, x) in sum.iter_mut().zip(print) {
            *total += x * weight;
        }
    }
    let norm = dot(&sum, &sum).sqrt();
    if norm > 0.0 {
        sum.iter_mut().for_each(|x| *x /= norm);
    }
    sum
}

/// Каким отпечаток записывается в файл.
pub fn rounded(print: &[f64]) -> Print {
    let round = |x: &f64| (x * PRECISION).round() / PRECISION;
    print.iter().map(round).collect()
}

/// Один и тот же отпечаток, прочитанный из двух файлов.
pub fn is_same(a: &[f64], b: &[f64]) -> bool {
    let close = |(x, y): (&f64, &f64)| (x - y).abs() * PRECISION < 0.5;
    a.len() == b.len() && a.iter().zip(b).all(close)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn weighted_mean() {
        let (x, y) = (vec![1.0, 0.0], vec![0.0, 1.0]);
        assert_eq!(mean([(&x, 3.0), (&y, 4.0)].into_iter()), [0.6, 0.8]);
        assert_eq!(mean([(&vec![0.0, 0.0], 1.0)].into_iter()), [0.0, 0.0]);
        assert!(mean(std::iter::empty()).is_empty());
    }

    #[test]
    fn same_after_file() {
        let print = rounded(&[0.123_456_7, -0.5]);
        assert_eq!(print, [0.12346, -0.5]);
        assert!(is_same(&print, &[0.123_460_000_1, -0.5]));
        assert!(!is_same(&print, &[0.12347, -0.5]));
        assert!(!is_same(&print, &[0.12346]));
    }
}
