//! Русские числительные: количественные и порядковые по падежам и родам, дроби, номера по цифрам.

/// Падеж.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Case {
    Nominative,
    Genitive,
    Dative,
    Accusative,
    Instrumental,
    Prepositional,
}

/// Род.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Gender {
    Masculine,
    Feminine,
    Neuter,
}

use Case::*;
use Gender::*;

const DIGIT_NAMES: [&str; 10] = [
    "ноль",
    "один",
    "два",
    "три",
    "четыре",
    "пять",
    "шесть",
    "семь",
    "восемь",
    "девять",
];

/// Длиннее - названий разрядов нет, число читается по цифрам.
const MAX_DIGITS: usize = 33;

/// Формы слова: именительный (он же винительный), родительный, дательный, творительный, предложный.
type Forms = [&'static str; 5];

/// Числа 3-19 и ноль: род не меняют.
const UNITS: [Forms; 20] = [
    ["ноль", "ноля", "нолю", "нолём", "ноле"],
    [""; 5],
    [""; 5],
    ["три", "трёх", "трём", "тремя", "трёх"],
    ["четыре", "четырёх", "четырём", "четырьмя", "четырёх"],
    ["пять", "пяти", "пяти", "пятью", "пяти"],
    ["шесть", "шести", "шести", "шестью", "шести"],
    ["семь", "семи", "семи", "семью", "семи"],
    ["восемь", "восьми", "восьми", "восемью", "восьми"],
    ["девять", "девяти", "девяти", "девятью", "девяти"],
    ["десять", "десяти", "десяти", "десятью", "десяти"],
    [
        "одиннадцать",
        "одиннадцати",
        "одиннадцати",
        "одиннадцатью",
        "одиннадцати",
    ],
    [
        "двенадцать",
        "двенадцати",
        "двенадцати",
        "двенадцатью",
        "двенадцати",
    ],
    [
        "тринадцать",
        "тринадцати",
        "тринадцати",
        "тринадцатью",
        "тринадцати",
    ],
    [
        "четырнадцать",
        "четырнадцати",
        "четырнадцати",
        "четырнадцатью",
        "четырнадцати",
    ],
    [
        "пятнадцать",
        "пятнадцати",
        "пятнадцати",
        "пятнадцатью",
        "пятнадцати",
    ],
    [
        "шестнадцать",
        "шестнадцати",
        "шестнадцати",
        "шестнадцатью",
        "шестнадцати",
    ],
    [
        "семнадцать",
        "семнадцати",
        "семнадцати",
        "семнадцатью",
        "семнадцати",
    ],
    [
        "восемнадцать",
        "восемнадцати",
        "восемнадцати",
        "восемнадцатью",
        "восемнадцати",
    ],
    [
        "девятнадцать",
        "девятнадцати",
        "девятнадцати",
        "девятнадцатью",
        "девятнадцати",
    ],
];

/// Десятки от двадцати.
const TENS: [Forms; 8] = [
    ["двадцать", "двадцати", "двадцати", "двадцатью", "двадцати"],
    ["тридцать", "тридцати", "тридцати", "тридцатью", "тридцати"],
    ["сорок", "сорока", "сорока", "сорока", "сорока"],
    [
        "пятьдесят",
        "пятидесяти",
        "пятидесяти",
        "пятьюдесятью",
        "пятидесяти",
    ],
    [
        "шестьдесят",
        "шестидесяти",
        "шестидесяти",
        "шестьюдесятью",
        "шестидесяти",
    ],
    [
        "семьдесят",
        "семидесяти",
        "семидесяти",
        "семьюдесятью",
        "семидесяти",
    ],
    [
        "восемьдесят",
        "восьмидесяти",
        "восьмидесяти",
        "восемьюдесятью",
        "восьмидесяти",
    ],
    [
        "девяносто",
        "девяноста",
        "девяноста",
        "девяноста",
        "девяноста",
    ],
];

const HUNDREDS: [Forms; 9] = [
    ["сто", "ста", "ста", "ста", "ста"],
    ["двести", "двухсот", "двумстам", "двумястами", "двухстах"],
    ["триста", "трёхсот", "трёмстам", "тремястами", "трёхстах"],
    [
        "четыреста",
        "четырёхсот",
        "четырёмстам",
        "четырьмястами",
        "четырёхстах",
    ],
    ["пятьсот", "пятисот", "пятистам", "пятьюстами", "пятистах"],
    [
        "шестьсот",
        "шестисот",
        "шестистам",
        "шестьюстами",
        "шестистах",
    ],
    ["семьсот", "семисот", "семистам", "семьюстами", "семистах"],
    [
        "восемьсот",
        "восьмисот",
        "восьмистам",
        "восемьюстами",
        "восьмистах",
    ],
    [
        "девятьсот",
        "девятисот",
        "девятистам",
        "девятьюстами",
        "девятистах",
    ],
];

/// Разряды от миллиона: мужской род, окончания одни.
const LARGE: [&str; 9] = [
    "миллион",
    "миллиард",
    "триллион",
    "квадриллион",
    "квинтиллион",
    "секстиллион",
    "септиллион",
    "октиллион",
    "нониллион",
];

/// Основа порядкового 1-19 (третий склоняется иначе) и нуля.
const ORDINAL_UNITS: [&str; 20] = [
    "нулев",
    "перв",
    "втор",
    "трет",
    "четвёрт",
    "пят",
    "шест",
    "седьм",
    "восьм",
    "девят",
    "десят",
    "одиннадцат",
    "двенадцат",
    "тринадцат",
    "четырнадцат",
    "пятнадцат",
    "шестнадцат",
    "семнадцат",
    "восемнадцат",
    "девятнадцат",
];

const ORDINAL_TENS: [&str; 8] = [
    "двадцат",
    "тридцат",
    "сороков",
    "пятидесят",
    "шестидесят",
    "семидесят",
    "восьмидесят",
    "девяност",
];

/// Место падежа в Forms: винительный количественных - как именительный.
fn form(case: Case) -> usize {
    match case {
        Nominative | Accusative => 0,
        Genitive => 1,
        Dative => 2,
        Instrumental => 3,
        Prepositional => 4,
    }
}

/// Целое неотрицательное число любой длины: номер в тексте бывает длиннее любого целого типа.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Whole {
    /// Цифры ASCII без ведущих нулей; ноль - "0".
    digits: String,
}

impl Whole {
    /// Число из цифр (любых цифр Unicode), прочие символы пропускаются.
    pub fn parse(text: &str) -> Self {
        let digits: String = text.chars().filter_map(digit).map(ascii_digit).collect();
        let digits = digits.trim_start_matches('0');
        Self {
            digits: if digits.is_empty() { "0" } else { digits }.to_string(),
        }
    }

    /// Значение, если помещается в u32.
    pub fn small(&self) -> Option<u32> {
        self.digits.parse().ok()
    }

    pub fn is_zero(&self) -> bool {
        self.digits == "0"
    }

    /// Две последние цифры: по ним число согласуется.
    pub fn tail(&self) -> u32 {
        let start = self.digits.len().saturating_sub(2);
        self.digits[start..].parse().unwrap_or(0)
    }

    /// 1, 21, 101, но не 11: существительное в единственном числе.
    pub fn is_single(&self) -> bool {
        self.tail() % 10 == 1 && self.tail() != 11
    }

    /// 2-4, 22-24, но не 12-14.
    pub fn is_few(&self) -> bool {
        (2..=4).contains(&(self.tail() % 10)) && !(12..=14).contains(&self.tail())
    }

    /// Числитель дроби: "семь целых одна тысяча двадцать десятитысячных" - здесь "одна" нужна.
    fn numerator(&self) -> String {
        let words = cardinal(self, Nominative, Feminine);
        let one = if words.starts_with("тысяча") {
            "одна "
        } else if words.starts_with("миллион ") || words.starts_with("миллиард ") {
            "один "
        } else {
            ""
        };
        format!("{one}{words}")
    }

    /// Число тройками цифр, старшие - первыми; None - число слишком длинное.
    fn groups(&self) -> Option<Vec<usize>> {
        if self.digits.len() > MAX_DIGITS {
            return None;
        }
        let first = self.digits.len() % 3;
        let mut groups = Vec::new();
        if first > 0 {
            groups.push(self.digits[..first].parse().ok()?);
        }
        for start in (first..self.digits.len()).step_by(3) {
            groups.push(self.digits[start..start + 3].parse().ok()?);
        }
        Some(groups)
    }
}

impl From<u32> for Whole {
    fn from(value: u32) -> Self {
        Self {
            digits: value.to_string(),
        }
    }
}

/// Значение цифры, в том числе не ASCII; None - не цифра.
pub fn digit(ch: char) -> Option<u32> {
    if ch.is_ascii() {
        return ch.to_digit(10);
    }
    // десятичные цифры любой письменности стоят в Unicode подряд, от нуля до девяти
    let is_digit = |c: char| super::pattern::found(r"^\d", c.encode_utf8(&mut [0; 4]));
    if !is_digit(ch) {
        return None;
    }
    let before = (1..=ch as u32)
        .take_while(|back| char::from_u32(ch as u32 - back).is_some_and(is_digit))
        .count();
    Some(before as u32 % 10)
}

fn ascii_digit(value: u32) -> char {
    char::from_digit(value, 10).unwrap_or('0')
}

/// Форма существительного при счёте: один рубль, два рубля, пять рублей.
pub fn plural<'a>(value: &Whole, one: &'a str, few: &'a str, many: &'a str) -> &'a str {
    if value.is_single() {
        one
    } else if value.is_few() {
        few
    } else {
        many
    }
}

/// Цифры по одной: "один ноль ноль".
pub fn digit_words(text: &str) -> String {
    let words: Vec<&str> = text
        .chars()
        .filter_map(digit)
        .map(|value| DIGIT_NAMES[value as usize])
        .collect();
    words.join(" ")
}

fn unit(value: usize, case: Case, gender: Gender) -> &'static str {
    match (value, gender, case) {
        (1, Feminine, Nominative) => "одна",
        (1, Feminine, Accusative) => "одну",
        (1, Feminine, _) => "одной",
        (1, Neuter, Nominative | Accusative) => "одно",
        (1, Masculine, Nominative | Accusative) => "один",
        (1, _, Genitive) => "одного",
        (1, _, Dative) => "одному",
        (1, _, Instrumental) => "одним",
        (1, _, Prepositional) => "одном",
        (2, Feminine, Nominative | Accusative) => "две",
        (2, _, Nominative | Accusative) => "два",
        (2, _, Genitive | Prepositional) => "двух",
        (2, _, Dative) => "двум",
        (2, _, Instrumental) => "двумя",
        _ => UNITS[value][form(case)],
    }
}

/// Название разряда (1 - тысячи, 2 - миллионы) при числе value в этом разряде.
fn scale(rank: usize, value: usize, case: Case) -> String {
    let count = Whole::from(value as u32);
    let single = count.is_single();
    let (stem, ending) = if rank == 1 {
        let ending = match case {
            Nominative => plural(&count, "а", "и", ""),
            Accusative => plural(&count, "у", "и", ""),
            Genitive => plural(&count, "и", "", ""),
            Dative => plural(&count, "е", "ам", "ам"),
            Instrumental => plural(&count, "ей", "ами", "ами"),
            Prepositional => plural(&count, "е", "ах", "ах"),
        };
        ("тысяч", ending)
    } else {
        let ending = match case {
            Nominative | Accusative => plural(&count, "", "а", "ов"),
            Genitive if single => "а",
            Genitive => "ов",
            Dative => plural(&count, "у", "ам", "ам"),
            Instrumental => plural(&count, "ом", "ами", "ами"),
            Prepositional => plural(&count, "е", "ах", "ах"),
        };
        (LARGE[rank - 2], ending)
    };
    format!("{stem}{ending}")
}

/// Число до тысячи по словам.
fn below_thousand(value: usize, case: Case, gender: Gender) -> Vec<&'static str> {
    let mut words = Vec::new();
    if value >= 100 {
        words.push(HUNDREDS[value / 100 - 1][form(case)]);
    }
    let mut rest = value % 100;
    if rest >= 20 {
        words.push(TENS[rest / 10 - 2][form(case)]);
        rest %= 10;
    }
    if rest > 0 {
        words.push(unit(rest, case, gender));
    }
    words
}

/// Количественное числительное целиком; "одна тысяча", "один миллион" в начале - без "один".
fn cardinal_groups(groups: &[usize], case: Case, gender: Gender) -> String {
    let mut words: Vec<String> = Vec::new();
    for (at, &value) in groups.iter().enumerate() {
        let rank = groups.len() - 1 - at;
        if value == 0 {
            continue;
        }
        // тысяча - женского рода, миллион и дальше - мужского; род предмета - только у единиц
        let group_gender = match rank {
            0 => gender,
            1 => Feminine,
            _ => Masculine,
        };
        // "один триллион" - с числом: слово редкое, без него непонятно
        if !(value == 1 && words.is_empty() && (1..=3).contains(&rank)) {
            let read = below_thousand(value, case, group_gender);
            words.extend(read.into_iter().map(String::from));
        }
        if rank > 0 {
            words.push(scale(rank, value, case));
        }
    }
    if words.is_empty() {
        words.push(UNITS[0][form(case)].to_string());
    }
    words.join(" ")
}

/// Количественное: "пять", "до пяти", "через одну".
///
/// Винительный при счёте предметов совпадает с именительным, кроме "одну" и "тысячу" перед ним.
pub fn cardinal(value: &Whole, case: Case, gender: Gender) -> String {
    let case = if case == Accusative && !(gender == Feminine && value.is_single()) {
        Nominative
    } else {
        case
    };
    match value.groups() {
        Some(groups) => cardinal_groups(&groups, case, gender),
        None => digit_words(&value.digits),
    }
}

/// Количественное в именительном, мужской род.
pub fn count(value: &Whole) -> String {
    cardinal(value, Nominative, Masculine)
}

/// Порядковое с основой stem: "пят" - "пятый", "пятого", "пятая".
fn ordinal_form(stem: &str, case: Case, gender: Gender) -> String {
    let soft = stem == "трет";
    let stressed = matches!(
        stem,
        "нулев" | "втор" | "шест" | "седьм" | "восьм" | "сороков"
    );
    let ending = match (gender, case) {
        (Masculine, Nominative | Accusative) if soft => "ий",
        (Masculine, Nominative | Accusative) if stressed => "ой",
        (Masculine, Nominative | Accusative) => "ый",
        (Feminine, Nominative) if soft => "ья",
        (Feminine, Nominative) => "ая",
        (Feminine, Accusative) if soft => "ью",
        (Feminine, Accusative) => "ую",
        (Feminine, _) if soft => "ьей",
        (Feminine, _) => "ой",
        (Neuter, Nominative | Accusative) if soft => "ье",
        (Neuter, Nominative | Accusative) => "ое",
        (_, Genitive) if soft => "ьего",
        (_, Genitive) => "ого",
        (_, Dative) if soft => "ьему",
        (_, Dative) => "ому",
        (_, Instrumental) if soft => "ьим",
        (_, Instrumental) => "ым",
        (_, Prepositional) if soft => "ьем",
        (_, Prepositional) => "ом",
    };
    format!("{stem}{ending}")
}

/// Начало слова "двухтысячный", "стопятидесятимиллионный": число до тысячи слитно.
fn joined_prefix(value: usize) -> String {
    if value == 1 {
        return String::new(); // тысячный
    }
    below_thousand(value, Genitive, Neuter)
        .into_iter()
        .map(|word| match word {
            "ста" => "сто",
            "девяноста" => "девяносто",
            "одного" => "одно",
            other => other,
        })
        .collect()
}

/// Основа порядкового от круглой тысячи, миллиона: "двухтысячн", "миллионн".
fn scale_stem(rank: usize, value: usize) -> String {
    let name = if rank == 1 {
        "тысяч"
    } else {
        LARGE[rank - 2]
    };
    format!("{}{name}н", joined_prefix(value))
}

/// Порядковое: "четвёртое", "две тысячи двадцать шестого".
pub fn ordinal(value: &Whole, case: Case, gender: Gender) -> String {
    let Some(mut groups) = value.groups() else {
        return digit_words(&value.digits);
    };
    let last = groups.iter().rposition(|&group| group != 0);
    let Some(last) = last else {
        return ordinal_form(ORDINAL_UNITS[0], case, gender);
    };
    let rank = groups.len() - 1 - last;
    let number = std::mem::take(&mut groups[last]);
    let mut words = Vec::new();
    // склоняется только последнее слово, всё до него - количественное в именительном
    if groups.iter().any(|&group| group != 0) {
        words.push(cardinal_groups(&groups, Nominative, Masculine));
    }
    let stem = if rank > 0 {
        scale_stem(rank, number)
    } else {
        let (whole, stem) = match (number / 100, number % 100) {
            (hundreds, 0) => (0, hundred_stem(hundreds)),
            (hundreds, rest @ 1..20) => (hundreds * 100, ORDINAL_UNITS[rest].to_string()),
            (hundreds, rest) if rest % 10 == 0 => {
                (hundreds * 100, ORDINAL_TENS[rest / 10 - 2].to_string())
            }
            (_, rest) => (number - rest % 10, ORDINAL_UNITS[rest % 10].to_string()),
        };
        let before = below_thousand(whole, Nominative, Masculine);
        words.extend(before.into_iter().map(String::from));
        stem
    };
    words.push(ordinal_form(&stem, case, gender));
    words.join(" ")
}

/// Основа порядкового от круглой сотни: "сот", "двухсот".
fn hundred_stem(hundreds: usize) -> String {
    if hundreds == 1 {
        "сот".into()
    } else {
        HUNDREDS[hundreds - 1][form(Genitive)].into()
    }
}

/// Дробное неотрицательное число: целая часть и знаки после запятой без лишних нулей.
#[derive(Clone, Debug, PartialEq)]
pub struct Decimal {
    pub whole: Whole,
    /// Хотя бы одна цифра: у "2,0" - "0".
    decimals: String,
}

impl Decimal {
    /// "1.50" - 1.5; text - цифры с одной точкой.
    pub fn parse(text: &str) -> Self {
        let (whole, decimals) = text.split_once('.').unwrap_or((text, "0"));
        let decimals: String = decimals
            .chars()
            .filter_map(digit)
            .map(ascii_digit)
            .collect();
        let decimals = decimals.trim_end_matches('0');
        Self {
            whole: Whole::parse(whole),
            decimals: if decimals.is_empty() { "0" } else { decimals }.to_string(),
        }
    }

    /// Половина после запятой: 1,5, 2,5.
    pub fn is_half(&self) -> bool {
        self.decimals == "5"
    }

    /// "одна целая двадцать пять сотых".
    fn parts(&self) -> String {
        let part = Whole::parse(&self.decimals);
        let share = Whole::parse(&format!("1{}", "0".repeat(self.decimals.len())));
        if self.whole.groups().is_none() || share.groups().is_none() {
            return format!(
                "{} точка {}",
                digit_words(&self.whole.digits),
                digit_words(&self.decimals)
            );
        }
        let share = if part.is_single() {
            ordinal(&share, Nominative, Feminine)
        } else {
            // десятых: родительный множественного
            let one = ordinal(&share, Nominative, Feminine);
            format!("{}ых", one.trim_end_matches("ая"))
        };
        format!(
            "{} {} {} {share}",
            cardinal(&self.whole, Nominative, Feminine),
            if self.whole.is_single() {
                "целая"
            } else {
                "целых"
            },
            part.numerator(),
        )
    }

    /// 1,5 - полтора, 2,5 - два с половиной, иначе - целые и доли.
    pub fn read(&self, gender: Gender, case: Case) -> String {
        if !self.is_half() || self.whole.is_zero() {
            return self.parts();
        }
        if self.whole.small() != Some(1) {
            return format!("{} с половиной", cardinal(&self.whole, case, gender));
        }
        match (case, gender) {
            (Nominative | Accusative, Feminine) => "полторы",
            (Nominative | Accusative, _) => "полтора",
            _ => "полутора",
        }
        .into()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn whole(text: &str) -> Whole {
        Whole::parse(text)
    }

    #[test]
    fn cardinals_by_case_and_gender() {
        for (number, case, gender, expected) in [
            ("0", Genitive, Masculine, "ноля"),
            ("21", Genitive, Feminine, "двадцати одной"),
            ("1", Accusative, Feminine, "одну"),
            ("1500", Nominative, Masculine, "тысяча пятьсот"),
            ("1001", Accusative, Feminine, "тысячу одну"),
            ("2001", Accusative, Feminine, "две тысячи одну"),
            ("342", Instrumental, Masculine, "тремястами сорока двумя"),
            // разряд от миллиона - мужского рода, какого бы рода ни был предмет
            ("2000000", Nominative, Feminine, "два миллиона"),
            (
                "21000002",
                Nominative,
                Feminine,
                "двадцать один миллион две",
            ),
            ("1000000000000", Nominative, Masculine, "один триллион"),
        ] {
            assert_eq!(cardinal(&whole(number), case, gender), expected);
        }
    }

    #[test]
    fn too_long_number_by_digits() {
        assert!(
            !cardinal(&whole(&"9".repeat(33)), Nominative, Masculine).contains("девять девять")
        );
        assert_eq!(
            cardinal(&whole(&"1".repeat(34)), Genitive, Masculine),
            ["один"; 34].join(" ")
        );
    }

    #[test]
    fn ordinals() {
        for (number, case, gender, expected) in [
            ("0", Nominative, Masculine, "нулевой"),
            ("3", Genitive, Neuter, "третьего"),
            ("40", Nominative, Masculine, "сороковой"),
            ("100", Nominative, Feminine, "сотая"),
            ("2000", Prepositional, Masculine, "двухтысячном"),
            ("2026", Genitive, Masculine, "две тысячи двадцать шестого"),
            ("1900", Nominative, Masculine, "тысяча девятисотый"),
            ("20001", Nominative, Masculine, "двадцать тысяч первый"),
            ("1002000", Nominative, Masculine, "миллион двухтысячный"),
            ("121000", Nominative, Masculine, "стодвадцатиоднотысячный"),
        ] {
            assert_eq!(ordinal(&whole(number), case, gender), expected);
        }
    }

    #[test]
    fn decimals() {
        let read = |text: &str| Decimal::parse(text).read(Feminine, Nominative);
        assert_eq!(read("1.50"), "полторы");
        assert_eq!(read("2.5"), "две с половиной");
        assert_eq!(read("0.5"), "ноль целых пять десятых");
        assert_eq!(read("1.21"), "одна целая двадцать одна сотая");
        assert_eq!(read("3.0"), "три целых ноль десятых");
        assert_eq!(read("0.00001"), "ноль целых одна стотысячная");
    }

    #[test]
    fn digits_of_other_scripts() {
        assert_eq!(whole("٣٤").small(), Some(34));
        assert_eq!(digit('x'), None);
        assert_eq!(digit('²'), None);
    }
}
