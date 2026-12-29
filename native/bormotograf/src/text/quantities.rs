//! Числа: телефоны и коды, единицы и деньги, диапазоны, версии, счёт предметов.

use std::sync::LazyLock;

use super::agreement::{
    accusative_fraction, case_after, case_before, case_of, ends_with_any, feminine_or_masculine,
    is_cyrillic, is_feminine, is_neuter, next_word, unit_named, unit_phrase,
};
use super::dates;
use super::grammar::{Case, Decimal, Gender, Whole, cardinal, count, digit, digit_words, plural};
use super::markup::{CURRENCY_SIGNS, trim_start};
use super::pattern::{
    Match, escape, found, found_i, last_word, replace, replace_with, replace_with_i,
};
use super::tables::{COMPARATIVES, MASCULINE_A, NOT_NOUN, PER_UNIT, SUBUNITS, UNITS};

use Case::*;
use Gender::*;

/// Слова таблицы - вариантами шаблона, длинные раньше коротких.
fn alternatives<'a>(words: impl Iterator<Item = &'a str>) -> String {
    let mut words: Vec<&str> = words.collect();
    words.sort_by_key(|word| std::cmp::Reverse(word.chars().count()));
    let words: Vec<String> = words.into_iter().map(escape).collect();
    words.join("|")
}

static UNIT: LazyLock<String> = LazyLock::new(|| alternatives(UNITS.iter().map(|unit| unit.key)));

/// После числа стоит единица.
pub static UNIT_AFTER: LazyLock<String> =
    LazyLock::new(|| format!(r"^\s*(?:{})(?:\.|(?![\w/]))", *UNIT));

static SIGN: LazyLock<String> = LazyLock::new(|| format!("[{}]", escape(CURRENCY_SIGNS)));

/// Число с группами разрядов ($1 000 000), но без пробела после него: иначе знак переносился за
/// пробел и слипался со следующим словом, "$100 и всё" - "сто $и всё" (#206).
const GROUPED: &str = r"(\d{1,3}(?:[ \x{a0}]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)";

const PHONE: &str = concat!(
    r"(?<![\w+])(?:(\+?\d{1,3})[\s(-]*)?\(?\d{2,3}\)?[\s-]*\d{3}[\s-]?\d{2}[\s-]?\d{2}(?!\d)",
    r"|(?<![\w+-])\d{3}-\d{2}-\d{2}(?![\d-])"
);
/// Номер карты группами по четыре.
const CARD: &str = r"(?<![\w-])(\d{4})([ -])(\d{4})\2(\d{4})\2(\d{4})(?![\d-])";

/// Перед номером через точку: Python 3.12, версия 2.1, раздел 3.2 - "три точка два".
const DOTTED_BEFORE: &str = concat!(
    r"(\b[A-Za-z][\w+#-]*|\b(?:верси\w*|раздел\w*|пункт\w*|глав[аеуы]|шаг\w*|",
    r"параграф\w*|релиз\w*|сборк\w*|выпуск\w*|обновлени\w*|патч\w*|билд\w*|",
    r"апдейт\w*|ветк\w*|спринт\w*|этап\w*))\s*$"
);

/// Длиннее - номер счёта или код: по цифрам.
const LONGEST_NUMBER: usize = 15;

pub fn is_dotted_before(before: &str) -> bool {
    found_i(DOTTED_BEFORE, before)
}

/// "3.12" - "три точка двенадцать".
pub fn dotted(raw: &str) -> String {
    let parts: Vec<String> = raw.split('.').map(|x| count(&Whole::parse(x))).collect();
    parts.join(" точка ")
}

/// Числа словами.
///
/// Без цифр читаются только единицы через косую ("рублей/мес") и рубли после разряда
/// словами ("два миллиона руб."): остальные шаблоны незачем и собирать.
pub fn read(text: &str) -> String {
    if !text.contains(char::is_numeric) {
        return rubles_after_words(&per_units(text));
    }
    let read_step = |text: String, step: &fn(&str) -> String| step(&text);
    STEPS.iter().fold(text.to_string(), read_step)
}

/// Шаги по порядку: каждый читает текст, который оставили предыдущие.
const STEPS: &[fn(&str) -> String] = &[
    per_units,
    dotted_thousands,
    percent_adjectives,
    codes_and_signs,
    scaled_units,
    dates::durations,
    dates::iso_dates,
    dates::dot_times,
    dates::short_cases,
    dates::dotted_dates,
    dates::days_of_month,
    dates::month_years,
    dates::years,
    dates::clock,
    versions,
    dates::ordinal_suffixes,
    compounds,
    ranges,
    currency_signs,
    with_units,
    seconds,
    rubles_after_words,
    dates::slash_dates,
    slashes_and_signs,
    plain_numbers,
];

/// 100 руб./шт. - "за штуку", $20/мес - "в месяц": косая после единицы или суммы - не "или" (#207).
fn per_units(text: &str) -> String {
    if !text.contains('/') {
        return text.to_string();
    }
    let units = alternatives(PER_UNIT.iter().map(|(key, _)| *key));
    let signs = escape(CURRENCY_SIGNS);
    let pattern = format!(r"(?<=[\w.%{signs}])(?<!\s)/({units})(\.?)(?![\w/])");
    replace_with_i(&pattern, text, |m| {
        let key = m.group(1).to_lowercase();
        let (_, words) = PER_UNIT.iter().find(|(unit, _)| *unit == key)?;
        Some(format!(" {words}{}", m.sentence_dot()))
    })
}

/// 1.000.000 - разряды через точку: число, а не версия; 192.168.100.200 - адрес, не трогать (#207).
fn dotted_thousands(text: &str) -> String {
    let pattern = r"(?<![\w.])\d{1,3}(?:\.\d{3}){2,}(?![\w.]?\d)";
    replace_with(pattern, text, |m| {
        let groups: Vec<&str> = m.all().split('.').collect();
        let is_byte = |group: &&str| {
            Whole::parse(group)
                .small()
                .is_some_and(|value| value <= 255)
                && (*group == "0" || !group.starts_with('0'))
        };
        let is_address = groups.len() == 4 && groups.iter().all(is_byte);
        (!is_address).then(|| groups.concat())
    })
}

/// 5%-ный - как "5-процентный": пятипроцентный (#207).
fn percent_adjectives(text: &str) -> String {
    replace(r"(\d)\s?%-(?=[а-яё])", text, "${1}-процент")
}

/// Номера карт и телефоны, плюс и равно между числами.
fn codes_and_signs(text: &str) -> String {
    let text = replace_with(CARD, text, |m| {
        Some([1, 3, 4, 5].map(|i| digit_words(m.group(i))).join(", "))
    });
    let text = replace_with(PHONE, &text, phone);
    // +5%, 2+2=4: знаки между числами - словами (плюс перед телефоном уже прочитан)
    let text = plus_before_number(&text);
    let text = replace(r"(?<=\d)\s?\+\s?(?=\d)", &text, " плюс ");
    replace(r"(?<=\d)\s?=\s?(?=\d)", &text, " равно ")
}

fn plus_before_number(text: &str) -> String {
    replace(r"(?<![\w\d])\+(?=\d)", text, "плюс ")
}

/// +7 (495) 123-45-67, +375 29 123-45-67, 8 916 123 45 67; городской 123-45-67 - только через дефисы.
fn phone(m: &Match) -> Option<String> {
    let has_plus = m.all().starts_with('+');
    let mut groups: Vec<String> = m
        .all()
        .split(|ch| digit(ch).is_none())
        .filter(|group| !group.is_empty())
        .map(|group| {
            let digits = group.chars().filter_map(digit);
            digits
                .filter_map(|value| char::from_digit(value, 10))
                .collect()
        })
        .collect();
    if let [number] = &groups[..] {
        // слитный номер: +79161234567, 89161234567, +375291234567 - страна, оператор, 3-2-2;
        // иначе - просто число: его прочитают правила ниже
        let is_phone =
            (11..=12).contains(&number.len()) && (has_plus || number.starts_with(['7', '8']));
        if !is_phone {
            return None;
        }
        let (head, tail) = number.split_at(number.len() - 7);
        let (country, operator) = head.split_at(if head.len() == 4 { 1 } else { 3 });
        let parts = [country, operator, &tail[..3], &tail[3..5], &tail[5..]];
        groups = parts.map(String::from).to_vec();
    }
    let words: Vec<String> = groups
        .iter()
        .map(|group| {
            if group.starts_with('0') {
                digit_words(group)
            } else {
                count(&Whole::parse(group))
            }
        })
        .collect();
    let plus = if has_plus { "плюс " } else { "" };
    Some(format!("{plus}{}", words.join(", ")))
}

/// Единица после разряда - во множественном: 10 тыс. км, 5 млн руб., 100 тыс. $ (#148).
///
/// Только сразу после цифр с разрядом: "Тысяча г. Москвы", "тысячам пользователей" - не трогать.
fn scaled_units(text: &str) -> String {
    let unit = &*UNIT;
    let pattern = format!(r"(?<=\d)(\s*(?:тыс|млн|млрд)\.?)\s*({unit})(\.|(?![\w/]))");
    replace_with_i(&pattern, text, |m| {
        let many = unit_named(m.group(2))?.many;
        Some(format!("{} {many}{}", m.group(1), m.sentence_dot()))
    })
}

/// Версии 0.3.0, v1.2.3.
fn versions(text: &str) -> String {
    replace_with(r"\bv?(\d+(?:\.\d+){2,})\b", text, |m| {
        Some(dotted(m.group(1)))
    })
}

/// Слитные слова с числом: 15-секундный, 3-дневный.
fn compounds(text: &str) -> String {
    let endings = "ый|ий|ой|ая|яя|ое|ее|ые|ие|ого|ему|ому|ым|им|ую|юю";
    let pattern = format!(r"\b(\d+)-([а-яё]{{4,}}(?:{endings})|лети(?:е|я|ю|ем))\b");
    replace_with(&pattern, text, |m| {
        let words = cardinal(&Whole::parse(m.group(1)), Genitive, Masculine);
        // части - в родительном, но "одно", "сто", "тысяче": двадцатиоднолетний, стопятидесятилетие
        let head: String = words
            .split(' ')
            .map(|word| match word {
                "одного" => "одно",
                "ста" => "сто",
                "тысячи" => "тысяче",
                "девяноста" => "девяносто",
                other => other,
            })
            .collect();
        Some(head + m.group(2))
    })
}

/// Диапазоны: 2-5 минут, 10-15%, $5-10.
fn ranges(text: &str) -> String {
    let (unit, sign) = (&*UNIT, &*SIGN);
    let dash = r"[-\x{2013}\x{2014}]";
    // единица раскрывается по второму числу
    let with_unit = |m: &Match, first: &str, last: &str, unit: &str| {
        let unit = unit_named(unit)?;
        let case = case_before(m.before());
        let first = cardinal(&Whole::parse(first), case, unit.gender);
        let last = unit_phrase(&Whole::parse(last), unit, case);
        Some(format!("{first} - {last}{}", m.sentence_dot()))
    };
    // 20%-30%, 2 км - 3 км: единица у обоих чисел - как 20-30% (#148)
    let both = format!(r"(?<![\w.,-])(\d+)\s*({unit}){dash}(\d+)\s*\2(?=\.|(?![\w/]))");
    let text = replace_with_i(&both, text, |m| {
        Some(format!("{}-{}{}", m.group(1), m.group(3), m.group(2)))
    });
    let after = format!(r"(?<![\w.,-])(\d+)\s*{dash}\s*(\d+)\s*({unit})(?:\.|(?![\w/]))");
    let text = replace_with_i(&after, &text, |m| {
        with_unit(m, m.group(1), m.group(2), m.group(3))
    });
    let before = format!(r"({sign})\s?(\d+)\s*{dash}\s*(\d+)(?![\w.,]\d)");
    let text = replace_with(&before, &text, |m| {
        with_unit(m, m.group(2), m.group(3), m.group(1))
    });
    let plain = format!(r"(?<![\w.,-])(\d+)\s*{dash}\s*(\d+)(?![\w.,]\d)");
    replace_with(&plain, &text, number_range)
}

/// Диапазон без единицы: "от двух до пяти", "две - пять минут".
fn number_range(m: &Match) -> Option<String> {
    let next = trim_start(m.after());
    let gender = feminine_or_masculine(next);
    let pair = |case| {
        let read = |i| cardinal(&Whole::parse(m.group(i)), case, gender);
        (read(1), read(2))
    };
    let case = case_before(m.before());
    let is_counted =
        next.starts_with(is_cyrillic) || ["в", "на", "по"].contains(&last_word(m.before()));
    if case != Nominative || is_counted {
        let (first, last) = pair(case);
        return Some(format!("{first} - {last}"));
    }
    let (first, last) = pair(Genitive);
    Some(format!("от {first} до {last}"))
}

/// Знак валюты перед числом: $20 - двадцать долларов, $5 млн - пять миллионов долларов.
fn currency_signs(text: &str) -> String {
    let sign = &*SIGN;
    let scaled = format!(r"({sign})\s?{GROUPED}\s*(тыс|млн|млрд)\.?(?!\w)");
    let text = replace_with(&scaled, text, |m| {
        let many = unit_named(m.group(1))?.many;
        let dot = m.sentence_dot();
        Some(format!("{} {}. {many}{dot}", m.group(2), m.group(3)))
    });
    // -5 евро со знаком впереди: минус - перед числом, знак - после (#207)
    let single = format!(r"({sign})\s?([-\x{{2212}}]?){GROUPED}");
    replace(&single, &text, "${2}${3} ${1}")
}

/// Числа с единицами: 15%, 1500 руб., 2,5 млн руб., -5°C.
fn with_units(text: &str) -> String {
    let unit = &*UNIT;
    let number = r"((?:\d{1,3}(?:[ \x{a0}]\d{3})+|\d+)(?:[.,]\d+)?)";
    let pattern = format!(r"(?<![\w.])([-\x{{2212}}])?{number}\s*({unit})(?:\.|(?![\w/]))");
    replace_with_i(&pattern, text, |m| {
        let minus = if m.optional(1).is_some() {
            "минус "
        } else {
            ""
        };
        let raw = without_groups(m.group(2));
        let words = unit_quantity(&raw, m.group(3), m.before())?;
        Some(format!("{minus}{words}{}", m.sentence_dot()))
    })
}

/// Цифры без пробелов между разрядами, дробная часть - через точку.
fn without_groups(number: &str) -> String {
    number.replace([' ', '\u{a0}'], "").replace(',', ".")
}

fn unit_quantity(raw: &str, unit_text: &str, before: &str) -> Option<String> {
    let unit = unit_named(unit_text)?;
    let Some((whole, decimals)) = raw.split_once('.') else {
        let value = Whole::parse(raw);
        return Some(unit_phrase(&value, unit, case_of(before, &value, None)));
    };
    let subunit = SUBUNITS.iter().find(|(key, _)| *key == unit.key);
    if let (Some((_, subunit)), 2) = (subunit, decimals.chars().count()) {
        // сумма с копейками или центами; падеж - у каждого числа свой: "по одному рублю пятьдесят копеек"
        let (whole, cents) = (Whole::parse(whole), Whole::parse(decimals));
        let mut parts = Vec::new();
        if !whole.is_zero() {
            parts.push(unit_phrase(&whole, unit, case_of(before, &whole, None)));
        }
        if !cents.is_zero() || parts.is_empty() {
            let subunit = unit_named(subunit)?;
            parts.push(unit_phrase(&cents, subunit, case_of(before, &cents, None)));
        }
        return Some(parts.join(" "));
    }
    let value = Decimal::parse(raw);
    let case = case_before(before);
    // полтора, два с половиной - как "два": белорусских рубля; пять с половиной килограммов (#148)
    let noun = match case {
        _ if !value.is_half() => unit.fraction,
        Genitive if !value.whole.is_zero() && value.whole.small() != Some(1) => unit.many,
        Nominative | Accusative if !value.whole.is_zero() => {
            plural(&value.whole, unit.few, unit.few, unit.many)
        }
        _ => unit.few,
    };
    let words = accusative_fraction(value.read(unit.gender, case), before);
    Some(format!("{words} {noun}"))
}

/// "с" - секунды только в конце фразы: "0.25 с", но не "40 с Кириллом".
fn seconds(text: &str) -> String {
    let pattern = r"(?<![\w.])(\d+(?:[.,]\d+)?)\s*с(?=\s*[.,;:!?)]|\s*$)";
    replace_with(pattern, text, |m| {
        let raw = without_groups(m.group(1));
        if raw.contains('.') {
            let words = Decimal::parse(&raw).read(Feminine, Nominative);
            return Some(format!("{words} секунды"));
        }
        let value = Whole::parse(&raw);
        let noun = plural(&value, "секунда", "секунды", "секунд");
        Some(format!("{} {noun}", cardinal(&value, Nominative, Feminine)))
    })
}

/// Рубли после уже прочитанного числа: "два миллиона руб." (#148).
fn rubles_after_words(text: &str) -> String {
    let pattern = r"(миллион\w*|миллиард\w*|тысяч\w*)\s+(руб|р)\.(?!\w)";
    replace_with(pattern, text, |m| {
        Some(format!("{} рублей{}", m.group(1), m.sentence_dot()))
    })
}

/// Через косую черту (дроби, 24/7), плюс и минус перед числом.
fn slashes_and_signs(text: &str) -> String {
    // 3/4 стакана: простые дроби перед словом
    let fraction = r"(?<![\w/])([123])/([234])(?![\w/])(?=\s+[а-яё])";
    let text = replace_with(fraction, text, |m| {
        let words = match (m.group(1), m.group(2)) {
            ("1", "2") => "одна вторая",
            ("1", "3") => "одна третья",
            ("2", "3") => "две третьих",
            ("1", "4") => "одна четвёртая",
            ("3", "4") => "три четвёртых",
            _ => return None,
        };
        Some(words.into())
    });
    // 50/50, 24/7
    let text = replace(r"\b(\d+)/(\d+)\b", &text, "${1} на ${2}");
    let text = plus_before_number(&text);
    // 25:70, 1:2 - не время (его уже прочитали): счёт или отношение, двоеточие не читается (#207)
    let text = replace(r"(?<=\d):(?=\d)", &text, " ");
    replace(r"(?<![\w\d])[-\x{2212}](\d)", &text, "минус ${1}")
}

/// Остальные числа: согласование с предлогом и родом следующего слова.
fn plain_numbers(text: &str) -> String {
    let pattern = concat!(
        r"(?<![\w.])\d{1,3}(?:[ \x{a0}]\d{3})+(?:[.,]\d+)?(?![\d])",
        r"|(?<![\w])\d+(?:[.,]\d+)?"
    );
    replace_with(pattern, text, |m| {
        let raw = without_groups(m.all());
        let next = trim_start(m.after());
        if raw.contains('.') {
            // Python 3.10-3.14
            let before = replace(r"\d+\.\d+\s*[-\x{2013}\x{2014}]\s*$", m.before(), "");
            // 2.0, 5.0 - номер: "две целых ноль десятых" так не говорят
            let is_version = is_dotted_before(&before) || found(r"^\d+\.0$", m.all());
            if m.all().contains('.') && is_version {
                return Some(dotted(&raw));
            }
            let gender = feminine_or_masculine(next);
            let words = Decimal::parse(&raw).read(gender, case_before(m.before()));
            return Some(accusative_fraction(words, m.before()));
        }
        let length = raw.chars().count();
        if (raw.starts_with('0') && length > 1) || length > LONGEST_NUMBER {
            return Some(digit_words(&raw)); // код с ведущими нулями, номер счёта
        }
        let value = Whole::parse(&raw);
        let (case, gender) = counted_form(&value, m.before(), next);
        Some(cardinal(&value, case, gender))
    })
}

/// Падеж и род числа перед словом next.
fn counted_form(value: &Whole, before: &str, next: &str) -> (Case, Gender) {
    let mut case = case_of(before, value, Some(next));
    let after = case_after(value, next);
    if case == Nominative || matches!(after, Some(Instrumental | Dative | Prepositional)) {
        case = after.unwrap_or(case);
    }
    let noun = next_word(next);
    let is_in = ["в", "во", "на", "о", "об", "при"].contains(&last_word(before));
    if case == Nominative
        && is_in
        && value.is_single()
        && noun.ends_with('е')
        && !COMPARATIVES.contains(&noun.as_str())
    {
        case = Prepositional; // в 1 файле
    }
    let is_each = case == Dative
        && value.is_single()
        && noun.ends_with('е')
        && noun != "е"
        && !noun.ends_with("уе");
    let gender = if is_feminine(next) {
        Feminine
    } else if value.is_single() && is_neuter(next) {
        Neuter
    } else if is_each {
        Feminine // по 1 таблетке
    } else {
        Masculine
    };
    if gender == Masculine && matches!(case, Nominative | Accusative) && is_noun(&noun) {
        // род по окончанию: "1 ссылка", "1 ссылку", "2 ссылки" - женский
        if value.is_single() && noun.ends_with(['у', 'ю']) {
            return (Accusative, Feminine);
        }
        let is_feminine = (value.is_single() && noun.ends_with(['а', 'я']))
            || (value.is_few() && noun.ends_with(['ы', 'и']));
        if is_feminine {
            return (case, Feminine);
        }
    }
    (case, gender)
}

/// Слово после числа похоже на существительное, род которого виден по окончанию.
fn is_noun(word: &str) -> bool {
    !NOT_NOUN.contains(&word)
        && !MASCULINE_A.contains(&word)
        && !ends_with_any(word, &["ому", "ему"])
        && !found(r"^\w{3,}[аяиеыуо]л[аио]$", word) // "написала" - глагол
}

/// ETRN-2263, CR39, Q3, 2FA, 3D: буквы отдельно от цифр - до чтения чисел.
pub fn split_codes(text: &str) -> String {
    let dimensions = r"\b([23])[DdДд]\b";
    let text = replace_with(dimensions, text, |m| {
        Some(format!("{} дэ", count(&Whole::parse(m.group(1)))))
    });
    let text = replace(
        r"\b([A-Za-z]+|[А-Яа-яЁё]{2,})-?(\d+)(?=\b|_)",
        &text,
        "${1} ${2}",
    );
    let text = replace(r"\b(\d+)([A-Za-z]{1,4})\b", &text, "${1} ${2}");
    // до чисел: после них цифр уже нет (#148)
    replace(r"[~\x{2248}]\s*(?=\d)", &text, "примерно ")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn phones() {
        assert_eq!(
            codes_and_signs("+79161234567"),
            "плюс семь, девятьсот шестнадцать, сто двадцать три, сорок пять, шестьдесят семь"
        );
        assert_eq!(codes_and_signs("12345678901"), "12345678901");
    }

    #[test]
    fn genders_and_cases() {
        for (text, expected) in [
            ("1 ссылку", "одну ссылку"),
            ("2 ссылки", "две ссылки"),
            ("в 1 файле", "в одном файле"),
            ("на 1 больше", "на один больше"),
            ("по 1 таблетке", "по одной таблетке"),
            ("1 мужчина", "один мужчина"),
        ] {
            assert_eq!(plain_numbers(text), expected);
        }
    }
}
