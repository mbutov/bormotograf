//! Знаки ударения в тексте: плюс перед гласной и U+0301 над ней (#242).

use super::pattern::{replace_i, replace_with_i};

const OVER_VOWEL: &str = r"\+?([аеёиоуыэюя])\x{301}";
/// Плюс - знак ударения только перед русской гласной в слове: 2+2, a + b, C++ и +7 не трогать.
const PLUS: &str = r"(?:(?<=[а-яё])|(?<![\w+]))\+(?=[аеёиоуыэюя])";

/// Знак над гласной - плюсом перед ней (з+амок): Silero понимает только плюс, а знак над гласной
/// молча выбрасывает.
pub fn as_plus(text: &str) -> String {
    replace_i(OVER_VOWEL, text, "+${1}")
}

/// Без знаков ударения: Piper (espeak-ng) читает плюс словом "плюс", а ударение над гласной не
/// учитывает или переносит не туда.
pub fn removed(text: &str) -> String {
    let text = replace_i(OVER_VOWEL, text, "${1}");
    replace_with_i(PLUS, &text, |_| Some(String::new()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn marks_by_engine() {
        assert_eq!(as_plus("за\u{301}мок и втор+о\u{301}й"), "з+амок и втор+ой");
        assert_eq!(
            removed("за\u{301}мок, втор+ой, 2+2 и C++"),
            "замок, второй, 2+2 и C++"
        );
    }
}
