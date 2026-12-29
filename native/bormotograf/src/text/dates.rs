//! Даты, годы, время и длительности словами.

use std::sync::LazyLock;

use super::agreement::{case_before, is_feminine, next_word, previous_word};
use super::grammar::{Case, Gender, Whole, cardinal, count, ordinal, plural};
use super::markup::{CURRENCY_SIGNS, trim_start};
use super::pattern::{escape, found, found_i, last_word, replace_with, replace_with_i};
use super::quantities::{UNIT_AFTER, dotted, is_dotted_before};

use Case::*;
use Gender::*;

const MONTHS: [&str; 12] = [
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
];

/// Месяц в родительном: "4 декабря".
static MONTH: LazyLock<String> = LazyLock::new(|| MONTHS.join("|"));

/// Месяц в других падежах: в декабре 2026 г., декабрь 2026 - год после него в родительном (#149).
static MONTH_FORMS: LazyLock<Vec<String>> = LazyLock::new(|| {
    let with = |stems: &[&str], endings: &[&str]| -> Vec<String> {
        stems
            .iter()
            .flat_map(|stem| endings.iter().map(move |ending| format!("{stem}{ending}")))
            .collect()
    };
    let soft = [
        "январ",
        "феврал",
        "апрел",
        "июн",
        "июл",
        "сентябр",
        "октябр",
        "ноябр",
        "декабр",
    ];
    let mut forms = with(&soft, &["ь", "е", "ю", "ём", "ем"]);
    forms.extend(with(&["март", "август"], &["", "е", "у", "ом"]));
    forms.extend(["май", "мае", "маю", "маем"].map(String::from));
    forms
});

/// Дата в именительном ("сегодня четвёртое декабря") только после этих слов, в
/// начале фразы и после двоеточия или тире; в связном тексте - родительный
/// ("встреча четвёртого декабря").
const NOMINATIVE_DATE: &str = concat!(
    r"(?:^|[.!?:\n]|\s[-\x{2013}\x{2014}]|\b(?:сегодня|завтра|вчера|послезавтра|позавчера|",
    r"это|был|было|будет|наступило|наступит|дата))\s*$"
);

fn date_case(before: &str) -> Case {
    let case = case_before(before);
    if case != Nominative {
        case
    } else if ["по", "на", "за"].contains(&last_word(before)) {
        Accusative
    } else if found_i(NOMINATIVE_DATE, before) {
        Nominative
    } else {
        Genitive
    }
}

/// "четвёртое декабря две тысячи двадцать шестого года"; None - такого дня или месяца нет.
fn date(day: &str, month: &str, year: Option<Whole>, case: Case) -> Option<String> {
    let day = Whole::parse(day);
    let month = Whole::parse(month)
        .small()
        .filter(|m| (1..=12).contains(m))?;
    day.small().filter(|d| (1..=31).contains(d))?;
    let words = format!(
        "{} {}",
        ordinal(&day, case, Neuter),
        MONTHS[month as usize - 1]
    );
    Some(match year.filter(|year| !year.is_zero()) {
        Some(year) => format!("{words} {} года", ordinal(&year, Genitive, Masculine)),
        None => words,
    })
}

/// Длительность 1:30:00.
pub fn durations(text: &str) -> String {
    replace_with(r"\b(\d{1,2}):(\d{2}):(\d{2})\b", text, |m| {
        let [hours, minutes, seconds] = [1, 2, 3].map(|i| Whole::parse(m.group(i)));
        let mut parts = Vec::new();
        if !hours.is_zero() {
            let noun = plural(&hours, "час", "часа", "часов");
            parts.push(format!("{} {noun}", count(&hours)));
        }
        if !minutes.is_zero() {
            let noun = plural(&minutes, "минута", "минуты", "минут");
            parts.push(format!(
                "{} {noun}",
                cardinal(&minutes, Nominative, Feminine)
            ));
        }
        if !seconds.is_zero() {
            let noun = plural(&seconds, "секунда", "секунды", "секунд");
            parts.push(format!(
                "{} {noun}",
                cardinal(&seconds, Nominative, Feminine)
            ));
        }
        Some(if parts.is_empty() {
            "ноль секунд".into()
        } else {
            parts.join(" ")
        })
    })
}

/// Дата 2026-12-31.
pub fn iso_dates(text: &str) -> String {
    replace_with(r"\b(\d{4})-(\d{2})-(\d{2})\b", text, |m| {
        let year = Whole::parse(m.group(1));
        date(m.group(3), m.group(2), Some(year), date_case(m.before()))
    })
}

/// Время через точку: с 9.00 до 18.00, если минуты не могут быть месяцем.
pub fn dot_times(text: &str) -> String {
    let time = r"\b(с|до|в|к|от|после|около|по)(\s+)(\d{1,2})\.(\d{2})\b(?!\.\d)";
    replace_with_i(time, text, |m| {
        let hours = Whole::parse(m.group(3)).small()?;
        let minutes = Whole::parse(m.group(4)).small()?;
        // 9.30, 18.45; 3.13 - версия или дробь
        let is_minutes = minutes == 0 || (12 < minutes && minutes < 60 && minutes % 5 == 0);
        let is_quantity = found(r"^\s*(?:раз|%)", m.after()) || found_i(&UNIT_AFTER, m.after());
        (hours <= 24 && is_minutes && !is_quantity).then(|| {
            let [preposition, space, hours, minutes] = [1, 2, 3, 4].map(|i| m.group(i));
            format!("{preposition}{space}{hours}:{minutes}")
        })
    })
}

/// Даты 04.12.2026, 04.12.
pub fn dotted_dates(text: &str) -> String {
    let sign_before = format!(r"[{}]\s?$", escape(CURRENCY_SIGNS));
    let pattern = r"\b(\d{1,2})\.(\d{2})(?:\.(\d{4}|\d{2}))?(?!\.?\d)(\s*г\.)?";
    replace_with(pattern, text, |m| {
        let year_mark = m.group(4);
        if m.optional(3).is_none() {
            if is_dotted_before(m.before()) {
                // Python 3.12 - не дата
                let number = format!("{}.{}", m.group(1), m.group(2));
                return Some(dotted(&number) + year_mark);
            }
            let is_quantity = found_i(&UNIT_AFTER, m.after()) || found(&sign_before, m.before());
            if year_mark.is_empty() && is_quantity {
                return None; // 5.10 руб., $5.10, 1.05% - число с единицей, а не пятое октября
            }
        }
        let year = m.optional(3).map(|year| {
            let is_short = year.chars().count() == 2;
            let year = Whole::parse(year);
            match year.small() {
                Some(short) if is_short => Whole::from(2000 + short),
                _ => year,
            }
        });
        let words = date(m.group(1), m.group(2), year, date_case(m.before()))?;
        Some(if year_mark.is_empty() {
            words
        } else {
            words + " "
        })
    })
}

/// День месяца и диапазоны дней: 4 декабря, 4-10 декабря, с 1 по 5 декабря.
pub fn days_of_month(text: &str) -> String {
    let month = &*MONTH;
    let day = |text: &str, case| ordinal(&Whole::parse(text), case, Neuter);
    // с 1 по 5 декабря: "с первого по пятое декабря"
    let from_to = format!(r"\b(со?)\s+(\d{{1,2}})\s+по\s+(\d{{1,2}})\s+({month})");
    let text = replace_with_i(&from_to, text, |m| {
        let (first, last) = (day(m.group(2), Genitive), day(m.group(3), Accusative));
        Some(format!("{} {first} по {last} {}", m.group(1), m.group(4)))
    });
    // 4-10 декабря: "с четвёртого по десятое декабря"
    let range = format!(r"\b(\d{{1,2}})\s*[-\x{{2013}}\x{{2014}}]\s*(\d{{1,2}})\s+({month})");
    let text = replace_with(&range, &text, |m| {
        let (first, last, month) = (m.group(1), m.group(2), m.group(3));
        Some(match case_before(m.before()) {
            Nominative => format!(
                "с {} по {} {month}",
                day(first, Genitive),
                day(last, Accusative)
            ),
            // до 3-4 декабря: "до третьего - четвёртого декабря"
            case => format!("{} - {} {month}", day(first, case), day(last, case)),
        })
    });
    // 4 декабря: "четвёртое декабря", "до четвёртого декабря"
    let single = format!(r"\b(\d{{1,2}})\s+({month})\b");
    let text = replace_with(&single, &text, |m| {
        let words = day(m.group(1), date_case(m.before()));
        Some(format!("{words} {}", m.group(2)))
    });
    // 1 мая 2026 прошла: год после месяца - и без слова "года"
    let with_year = format!(r"\b({month})\s+(\d{{4}})\b(?!\s*(?:г\.|год))");
    replace_with_i(&with_year, &text, |m| {
        Some(format!("{} {}", m.group(1), genitive_year(m.group(2))))
    })
}

fn genitive_year(year: &str) -> String {
    format!("{} года", ordinal(&Whole::parse(year), Genitive, Masculine))
}

/// Год после месяца: в марте 2026, декабрь 2026 (#149); "в марте 1500 заявок" - не год.
pub fn month_years(text: &str) -> String {
    let months = MONTH_FORMS.join("|");
    let pattern = format!(r"\b({months})\s+(\d{{4}})\b(?![-\w])(?!\s*(?:г\.|год))");
    replace_with_i(&pattern, text, |m| {
        let year = Whole::parse(m.group(2)).small()?;
        let counted = ["ов", "ев", "ей", "ий", "ок", "ек", "ых", "их"];
        let is_counted = super::agreement::ends_with_any(&next_word(m.after()), &counted)
            || found_i(&UNIT_AFTER, m.after());
        ((1900..=2100).contains(&year) && !is_counted)
            .then(|| format!("{} {}", m.group(1), genitive_year(m.group(2))))
    })
}

/// Форма слова "год" по падежу: "к 2020 г." - "к ... году".
fn year_noun(case: Case) -> &'static str {
    match case {
        Nominative | Accusative => "год",
        Genitive => "года",
        Dative => "году",
        Instrumental => "годом",
        Prepositional => "годе",
    }
}

/// "о 2020-2022 гг." - "о ... годах".
fn years_noun(case: Case) -> &'static str {
    match case {
        Nominative | Accusative => "годы",
        Genitive => "годов",
        Dative => "годам",
        Instrumental => "годами",
        Prepositional => "годах",
    }
}

/// Перед годом стоит "в", "во" (и с латинской o).
fn is_in(before: &str) -> bool {
    ["в", "во", "вo"].contains(&previous_word(before).as_str())
}

/// Падеж года по предлогу: "в" - предложный, "между", "над", "перед" - творительный.
fn year_case(before: &str) -> Case {
    if is_in(before) {
        Prepositional
    } else if ["между", "над", "перед"].contains(&previous_word(before).as_str()) {
        Instrumental
    } else {
        case_before(before)
    }
}

fn year_words(year: &str, case: Case) -> String {
    ordinal(&Whole::parse(year), case, Masculine)
}

/// Годы и их диапазоны: 2026 год, в 2026 г., 2020-2022 гг.
pub fn years(text: &str) -> String {
    single_years(&year_ranges(text))
}

fn year_ranges(text: &str) -> String {
    // в 2020-2022 гг.: "в две тысячи двадцатом - две тысячи двадцать втором годах"; падеж - по слову
    // "годам", "годами" и т.п., а у "гг." - по предлогу: "к 2020-2022 гг." - "к ... годам"
    let range = concat!(
        r"\b(\d{4})\s*[-\x{2013}\x{2014}]\s*(\d{4})\s*",
        r"(гг\.|годами|годам|годах|годов|годы)(?!\w)"
    );
    let text = replace_with(range, text, |m| {
        let case = match (m.group(3), year_case(m.before())) {
            ("гг.", case) | ("годы", case @ Accusative) => case,
            ("годы", _) => Nominative,
            ("годов", _) => Genitive,
            ("годам", _) => Dative,
            ("годами", _) => Instrumental,
            _ => Prepositional,
        };
        let (first, last) = (year_words(m.group(1), case), year_words(m.group(2), case));
        let dot = m.sentence_dot();
        Some(format!("{first} - {last} {}{dot}", years_noun(case)))
    });
    // с 2020 по 2022 год: "с две тысячи двадцатого по две тысячи двадцать второй год" (#149)
    let from_to = r"\b(со?)\s+(\d{4})\s+по\s+(\d{4})\s*(?:гг\.|г\.|годы|года|год)(?!\w)";
    let text = year_pair(from_to, &text, "по", Genitive, Nominative, "год");
    // от 2020 до 2022 гг.: "от две тысячи двадцатого до две тысячи двадцать второго года"
    let until = r"\b(от|со?)\s+(\d{4})\s+до\s+(\d{4})\s*(?:гг\.|г\.|годов|года)(?!\w)";
    let text = year_pair(until, &text, "до", Genitive, Genitive, "года");
    // между 2020 и 2022 гг.: "между две тысячи двадцатым и две тысячи двадцать вторым годами"
    let between = r"\b(между)\s+(\d{4})\s+и\s+(\d{4})\s*(?:гг\.|годами)(?!\w)";
    year_pair(between, &text, "и", Instrumental, Instrumental, "годами")
}

/// Два года со словами вокруг: предлог (группа 1), год, joint, год, noun.
fn year_pair(
    pattern: &str,
    text: &str,
    joint: &str,
    first: Case,
    last: Case,
    noun: &str,
) -> String {
    replace_with_i(pattern, text, |m| {
        let (first, last) = (year_words(m.group(2), first), year_words(m.group(3), last));
        let dot = m.sentence_dot();
        Some(format!("{} {first} {joint} {last} {noun}{dot}", m.group(1)))
    })
}

fn single_years(text: &str) -> String {
    let pattern = r"\b(\d{3,4})\s*(году|годом|годе|года|год|г\.)(?!\w)";
    replace_with(pattern, text, |m| {
        let before = m.before();
        let (case, noun) = match m.group(2) {
            "г." => {
                let year = Whole::parse(m.group(1)).small()?;
                if !(1000..=2199).contains(&year) {
                    return None; // 500 г. сыра - граммы
                }
                let month = last_word(before);
                let is_after_month =
                    MONTHS.contains(&month) || MONTH_FORMS.iter().any(|form| form == month);
                // 5 мая 2026 г.
                let case = if is_after_month {
                    Genitive
                } else {
                    year_case(before)
                };
                // в 2026 г. - "в ... году", о 2026 г. - "о ... годе"
                let is_locative = case == Prepositional && is_in(before);
                (
                    case,
                    if is_locative {
                        "году"
                    } else {
                        year_noun(case)
                    },
                )
            }
            "году" if ["к", "ко"].contains(&previous_word(before).as_str()) => {
                (Dative, "году")
            }
            noun => {
                let case = match noun {
                    "года" => Genitive,
                    "году" | "годе" => Prepositional,
                    "годом" => Instrumental,
                    _ => Nominative,
                };
                (case, noun)
            }
        };
        Some(format!("{} {noun}", year_words(m.group(1), case)))
    })
}

/// Время 10:30.
pub fn clock(text: &str) -> String {
    replace_with(r"\b(\d{1,2}):(\d{2})\b", text, |m| {
        let [hours, minutes] = [1, 2].map(|i| Whole::parse(m.group(i)));
        if hours.small()? > 24 || minutes.small()? > 59 {
            return None;
        }
        let case = case_before(m.before());
        let is_whole_hour = minutes.is_zero();
        Some(match case {
            Genitive if is_whole_hour => {
                let noun = plural(&hours, "часа", "часов", "часов");
                format!("{} {noun}", cardinal(&hours, case, Masculine))
            }
            Dative if is_whole_hour => {
                let noun = plural(&hours, "часу", "часам", "часам");
                format!("{} {noun}", cardinal(&hours, case, Masculine))
            }
            _ if is_whole_hour => {
                format!(
                    "{} {}",
                    count(&hours),
                    plural(&hours, "час", "часа", "часов")
                )
            }
            Genitive | Dative => format!(
                "{} {}",
                cardinal(&hours, case, Masculine),
                cardinal(&minutes, case, Feminine)
            ),
            _ => format!(
                "{} {}{}",
                count(&hours),
                if minutes.small()? < 10 {
                    "ноль "
                } else {
                    ""
                },
                cardinal(&minutes, Nominative, Feminine)
            ),
        })
    })
}

/// Дата через косую черту: 04/12/2026.
pub fn slash_dates(text: &str) -> String {
    replace_with(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", text, |m| {
        let year = Whole::parse(m.group(3));
        date(m.group(1), m.group(2), Some(year), date_case(m.before()))
    })
}

/// Порядковые с окончанием: 1-й, 2-я, 3-е, 5-го, 10-м, 90-х.
pub fn ordinal_suffixes(text: &str) -> String {
    let pattern = r"\b(\d+)-(ого|ому|ый|ой|ая|ое|ую|ых|ые|го|му|й|я|е|м|ом|ю|х)\b";
    replace_with(pattern, text, |m| {
        let value = Whole::parse(m.group(1));
        let plural_form = |ending: &str| {
            let word = ordinal(&value, Nominative, Masculine);
            let stem = ["ый", "ий", "ой"]
                .iter()
                .find_map(|end| word.strip_suffix(end));
            stem.map_or(word.clone(), |stem| format!("{stem}{ending}"))
        };
        let is_years = trim_start(m.after()).starts_with("год");
        let (case, gender) = match m.group(2) {
            "е" | "ые" if is_years => return Some(plural_form("ые")),
            "х" | "ых" => return Some(plural_form("ых")),
            "й" | "ый" | "ые" => (Nominative, Masculine),
            "ой" => (Genitive, Feminine),
            "я" | "ая" => (Nominative, Feminine),
            "е" | "ое" => (Nominative, Neuter),
            "го" | "ого" => (Genitive, Masculine),
            "му" | "ому" => (Dative, Masculine),
            "м" | "ом" => (Prepositional, Masculine),
            _ => (Accusative, Feminine),
        };
        Some(ordinal(&value, case, gender))
    })
}

/// Падеж по окончанию: 2-х, 5-ти, 7-ми - родительный (предложный), 7-мя, 5-тью - творительный.
pub fn short_cases(text: &str) -> String {
    replace_with(
        r"\b(\d+)-(х|ти|ми|и|мя|тью|ью|мью)\b",
        text,
        |m| {
            let value = Whole::parse(m.group(1));
            if m.group(2) == "х" && !(value.is_few() && value.small()? < 100) {
                return None; // 90-х - порядковое, см. ordinal_suffixes
            }
            let case = match m.group(2) {
                "мя" | "тью" | "ью" | "мью" => Instrumental,
                _ => Genitive,
            };
            let is_feminine = is_feminine(trim_start(m.after()));
            let gender = if is_feminine { Feminine } else { Masculine };
            Some(cardinal(&value, case, gender))
        },
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unit_after_month_is_not_year() {
        assert_eq!(month_years("в марте 2000 руб."), "в марте 2000 руб.");
        assert_eq!(
            month_years("в марте 2026"),
            "в марте две тысячи двадцать шестого года"
        );
    }

    #[test]
    fn impossible_date_unchanged() {
        assert_eq!(iso_dates("2026-13-40"), "2026-13-40");
        assert_eq!(slash_dates("40/12/2026"), "40/12/2026");
    }
}
