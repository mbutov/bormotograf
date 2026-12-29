//! Согласование числа с текстом вокруг: падеж по предлогу и по окончанию существительного, род.

use super::grammar::{Case, Gender, Whole, cardinal, plural};
use super::pattern::{found, found_i, is_space, last_word};
use super::tables::{NOT_NOUN, PREPOSITION_CASE, UNITS, Unit};

use Case::*;
use Gender::*;

/// Начала слов женского рода, с которыми число согласуется: "две минуты".
const FEMININE: &[&str] = &[
    "минут",
    "секунд",
    "недел",
    "задач",
    "ошиб",
    "строк",
    "верси",
    "страниц",
    "копе",
    "штук",
    "тысяч",
    "встреч",
    "запис",
    "причин",
    "проблем",
    "команд",
    "итераци",
    "часть",
    "части",
    "частей",
    "книг",
    "машин",
    "компани",
    "систем",
    "функци",
    "таблиц",
    "колонк",
    "услуг",
    "позици",
    "заявк",
    "сборк",
    "ветк",
    "правк",
    "попытк",
    "точк",
    "копи",
    "групп",
    "роли",
    "роль",
    "роле",
    "ролй",
];

/// Средний род после 1: одно место, одно изменение; "раз", "день", "местный" - мужской (#146).
/// Не "-ия": линия.
const NEUTER: &str =
    r"^(?:мест[оаеу]|окн[оаеу]|сообщени\w*|задани\w*|событи\w*|\w{2,}ие|\w+ств[оаеу])\b";

/// После них - и счёт предметов в именительном ("нет 3 дня"), и родительный меры.
const COUNT_OR_GENITIVE: &[&str] = &[
    "больше",
    "меньше",
    "старше",
    "младше",
    "дольше",
    "выше",
    "ниже",
    "порядка",
    "нет",
];
/// "выше", "ниже" - ещё и "в тексте выше": родительный только с мерой ("ниже 5 градусов"),
/// а "ниже 5 примеров" - счёт.
const POSITION: &[&str] = &["выше", "ниже"];
const MEASURE: &[&str] = &[
    "градус",
    "процент",
    "балл",
    "метр",
    "километр",
    "сантиметр",
    "миллиметр",
    "грамм",
    "килограмм",
    "тонн",
    "литр",
    "рубл",
    "доллар",
    "евро",
    "копе",
    "цент",
    "минут",
    "секунд",
    "час",
    "дн",
    "недел",
    "месяц",
    "лет",
    "год",
    "раз",
    "тысяч",
    "миллион",
    "миллиард",
    "уровн",
    "этаж",
    "отметк",
    "нол",
    "нул",
];

/// Столько символов после числа просматривается в поисках существительного.
const NOUN_WINDOW: usize = 60;

pub fn is_cyrillic(ch: char) -> bool {
    matches!(ch, 'а'..='я' | 'ё')
}

pub fn ends_with_any(word: &str, endings: &[&str]) -> bool {
    endings.iter().any(|ending| word.ends_with(ending))
}

fn starts_with_any(word: &str, stems: &[&str]) -> bool {
    stems.iter().any(|stem| word.starts_with(stem))
}

fn lower_start(text: &str, chars: usize) -> String {
    let start: String = text.chars().take(chars).collect();
    start.to_lowercase()
}

/// Следующее русское слово (после пробелов) строчными; "" - дальше не русское слово.
pub fn next_word(text: &str) -> String {
    lower_start(text.trim_start_matches(is_space), NOUN_WINDOW)
        .chars()
        .take_while(|ch| is_cyrillic(*ch))
        .collect()
}

/// Предыдущее слово строчными.
pub fn previous_word(before: &str) -> String {
    last_word(before).to_lowercase()
}

/// Текст начинается словом женского рода.
pub fn is_feminine(text: &str) -> bool {
    starts_with_any(&lower_start(text, NOUN_WINDOW), FEMININE)
}

pub fn is_neuter(text: &str) -> bool {
    found_i(NEUTER, text)
}

/// Род предмета, если он виден по списку слов.
pub fn feminine_or_masculine(text: &str) -> Gender {
    if is_feminine(text) {
        Feminine
    } else {
        Masculine
    }
}

/// Падеж числа по окончанию существительного после него: "2 часов" - двух.
///
/// Именительный и винительный при счёте требуют "2 часа", "5 часов", "1 час";
/// другая форма существительного выдаёт падеж. Прилагательные ("рабочих")
/// пропускаются. Для 5 и больше родительный не отличить от счёта, там
/// решают только окончания дательного, творительного и предложного.
pub fn case_after(value: &Whole, next: &str) -> Option<Case> {
    if next_word(next).is_empty() {
        return None;
    }
    let window = lower_start(next, NOUN_WINDOW);
    let mut words = window
        .split(|ch| !is_cyrillic(ch))
        .filter(|word| !word.is_empty())
        .peekable();
    let mut noun = words.next()?;
    while words.peek().is_some() && ends_with_any(noun, &["ых", "их"]) {
        noun = words.next()?;
    }
    if NOT_NOUN.contains(&noun) || noun.chars().count() < 3 || ends_with_any(noun, &["ому", "ему"])
    // "тому", "этому"
    {
        return None;
    }
    if ends_with_any(noun, &["ами", "ями", "ьми"]) {
        return Some(Instrumental); // и "детьми", "людьми"
    }
    if ends_with_any(noun, &["ам", "ям"]) && !ends_with_any(noun, &["мам", "мям"]) {
        return Some(Dative); // "программ" - родительный
    }
    if ends_with_any(noun, &["ах", "ях"]) {
        return Some(Prepositional);
    }
    if value.is_few() {
        // родительный множественного: "часов", "дней", "версий"; без окончания - только
        // у известных слов женского рода ("минут", "задач"): "будет", "через" - не существительные
        let is_genitive = ends_with_any(noun, &["ов", "ев", "ёв", "ей", "ий"])
            || (is_feminine(noun) && noun.ends_with(|ch| "бвгджзклмнпрстфхцчшщь".contains(ch)));
        return is_genitive.then_some(Genitive);
    }
    if value.is_single() && is_feminine(noun) {
        // род известен только у слов из списка
        if noun.ends_with(['у', 'ю']) {
            return Some(Accusative);
        }
        if noun.ends_with(['ы', 'и']) {
            return Some(Genitive);
        }
    }
    None
}

/// Падеж по слову перед числом.
pub fn case_before(before: &str) -> Case {
    if found_i(r"\bиз-(?:за|под)\s*$", tail(before)) {
        return Genitive; // из-за 2 ошибок, а не "за" (#147)
    }
    let word = previous_word(before);
    PREPOSITION_CASE
        .iter()
        .find(|(preposition, _)| *preposition == word)
        .map_or(Nominative, |(_, case)| *case)
}

/// Конец текста: шаблону с концом строки незачем просматривать его весь.
fn tail(text: &str) -> &str {
    let start = text
        .char_indices()
        .rev()
        .nth(NOUN_WINDOW)
        .map_or(0, |(at, _)| at);
    &text[start..]
}

/// Падеж целого числа после before (#147).
///
/// next - текст после числа, если за ним не единица: после "больше", "нет" и т.п. существительное
/// в форме счёта ("ниже 3 варианта", "нет 3 дня") оставляет именительный; "по 1 рублю" - дательный,
/// только если и существительное в дательном.
pub fn case_of(before: &str, value: &Whole, next: Option<&str>) -> Case {
    let case = case_before(before);
    let word = previous_word(before);
    if case == Genitive
        && COUNT_OR_GENITIVE.contains(&word.as_str())
        && next.is_some_and(|next| is_counted(&word, value, next))
    {
        return Nominative;
    }
    let is_each = word == "по" && !found_i(r"\bс\s+\d+\s+по\s*$", tail(before));
    if case == Nominative && value.is_single() && is_each {
        // по 1 рублю, по 1 таблетке; "по 21." - нет
        let is_dative = next.is_none_or(|next| next_word(next).ends_with(['у', 'ю', 'е']));
        if is_dative {
            return Dative;
        }
    }
    case
}

/// Счёт предметов, а не мера: "ниже 3 варианта", "нет 3 дня".
fn is_counted(word: &str, value: &Whole, next: &str) -> bool {
    let noun = next_word(next);
    if noun.is_empty() {
        return false;
    }
    if POSITION.contains(&word) && !starts_with_any(&noun, MEASURE) {
        return true;
    }
    if value.is_single() {
        return !noun.ends_with(['а', 'я', 'ы', 'и'])
            || (is_feminine(&noun) && noun.ends_with(['а', 'я']));
    }
    value.is_few() && case_after(value, next) != Some(Genitive)
}

/// Единица по написанию в тексте: регистр и точка сокращения не важны.
pub fn unit_named(text: &str) -> Option<&'static Unit> {
    let key = text.to_lowercase();
    let key = key.trim_end_matches('.');
    UNITS.iter().find(|unit| unit.key == key)
}

/// Целое число с единицей: "десять минут", "через одну минуту", "до двадцати одного рубля".
pub fn unit_phrase(value: &Whole, unit: &Unit, case: Case) -> String {
    let number = cardinal(value, case, unit.gender);
    let noun = match case {
        Nominative => plural(value, unit.one, unit.few, unit.many).to_string(),
        // "через одну минуту": у женского рода в единственном числе своя форма
        Accusative if value.is_single() && unit.gender == Feminine => accusative(unit.one),
        Accusative => plural(value, unit.one, unit.few, unit.many).to_string(),
        Genitive if value.is_single() => unit.fraction.to_string(),
        Genitive => unit.many.to_string(),
        Dative | Prepositional => unit_form(unit.one, case == Dative, !value.is_single()),
        Instrumental => unit.few.to_string(),
    };
    format!("{number} {noun}")
}

/// минута - минуту, рупия - рупию.
fn accusative(noun: &str) -> String {
    if let Some(stem) = noun.strip_suffix('а') {
        return format!("{stem}у");
    }
    match noun.strip_suffix('я') {
        Some(stem) => format!("{stem}ю"),
        None => noun.to_string(),
    }
}

/// Единица в дательном или предложном падеже - из именительного единственного.
///
/// "процент" - "процентам", "минута" - "минутах", "российский рубль" - "российским рублям";
/// несклоняемые ("евро", "тенге") и хвост ("в час", "Цельсия") не меняются.
fn unit_form(one: &str, is_dative: bool, is_many: bool) -> String {
    let words: Vec<&str> = one.split(' ').collect();
    let has_adjective = words.len() > 1 && is_adjective(words[0]);
    let noun_at = usize::from(has_adjective);
    let read = |(at, word): (usize, &&str)| {
        if at < noun_at || (at == noun_at && is_adjective(word)) {
            adjective_form(word, is_dative, is_many)
        } else if at == noun_at {
            noun_form(word, is_dative, is_many)
        } else {
            word.to_string()
        }
    };
    let words: Vec<String> = words.iter().enumerate().map(read).collect();
    words.join(" ")
}

fn is_adjective(word: &str) -> bool {
    ends_with_any(word, &["ый", "ий"])
}

/// российский, злотый
fn adjective_form(word: &str, is_dative: bool, is_many: bool) -> String {
    let (stem, vowel) = match word.strip_suffix("ий") {
        Some(stem) => (stem, "и"),
        None => (word.trim_end_matches("ый"), "ы"),
    };
    match (is_many, is_dative) {
        (true, true) => format!("{stem}{vowel}м"),
        (true, false) => format!("{stem}{vowel}х"),
        (false, true) => format!("{stem}ому"),
        (false, false) => format!("{stem}ом"),
    }
}

fn noun_form(word: &str, is_dative: bool, is_many: bool) -> String {
    if word.ends_with(['о', 'е', 'и', 'у']) {
        return word.to_string(); // евро, тенге
    }
    let is_soft = word.ends_with(['ь', 'я']); // рубль, юань, рупия
    let stem = word.trim_end_matches(['ь', 'я', 'а']);
    let ending = match (is_many, is_dative, is_soft) {
        (true, true, true) => "ям",
        (true, false, true) => "ях",
        (true, true, false) => "ам",
        (true, false, false) => "ах",
        (false, ..) if word.ends_with("ия") => "и",
        (false, true, _) if word.ends_with('ь') => "ю",
        (false, true, false) if !word.ends_with('а') => "у", // процент, час
        (false, ..) => "е",
    };
    format!("{stem}{ending}")
}

/// Дробь после "на", "в", "за", "через": "на одну целую пять сотых".
pub fn accusative_fraction(words: String, before: &str) -> String {
    let word = previous_word(before);
    if ["на", "в", "за", "через", "про"].contains(&word.as_str())
        && found(r"\bодна целая\b", &words)
    {
        return words.replacen("одна целая", "одну целую", 1);
    }
    words
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn units_in_oblique_cases() {
        let phrase = |value: u32, unit: &str, case| {
            unit_phrase(&value.into(), unit_named(unit).unwrap(), case)
        };
        assert_eq!(phrase(5, "%", Dative), "пяти процентам");
        assert_eq!(phrase(1, "мин.", Prepositional), "одной минуте");
        assert_eq!(phrase(2, "RUB", Dative), "двум российским рублям");
        assert_eq!(phrase(1, "pln", Dative), "одному злотому");
        assert_eq!(phrase(5, "inr", Prepositional), "пяти рупиях");
        assert_eq!(phrase(21, "мин", Accusative), "двадцать одну минуту");
        assert_eq!(phrase(3, "км/ч", Dative), "трём километрам в час");
        assert_eq!(phrase(2, "\u{20ac}", Dative), "двум евро");
    }

    #[test]
    fn case_by_noun_ending() {
        assert_eq!(case_after(&2.into(), " часов"), Some(Genitive));
        assert_eq!(case_after(&2.into(), " часа"), None);
        assert_eq!(case_after(&3.into(), " рабочих дней"), Some(Genitive));
        assert_eq!(case_after(&5.into(), " программ"), None);
    }
}
