//! Ход разговора на каждой машине: что пользователь сказал и какие строки агент уже мог прочесть.
//!
//! Ответ готовится несколько секунд, и за это время пользователь договаривает (#292). `say --seen`
//! называет последнюю строку chat, которую агент учёл; была ещё одна - ответ устарел.

use std::collections::{HashMap, VecDeque};
use std::sync::Mutex;

use serde::{Deserialize, Serialize};

use super::lock;
use crate::stream::now;

/// Столько последних строк помнить: агент отвечает на недавнее.
const LINES: usize = 50;
/// Время фразы возвращается от chat через JSON - не до последнего знака.
const SAME_S: f64 = 0.001;
/// Слова, которыми только поддакивают: посреди ответа это не указание (#291).
const NODS: [&str; 20] = [
    "да", "ага", "угу", "ну", "м", "мм", "ммм", "мгм", "хм", "гм", "э", "ээ", "эм", "а", "аа", "о",
    "ох", "ой", "ах", "у",
];
/// А с таким словом короткая фраза заканчивает ответ, даже если она короче, чем нужно перебиванию.
const STOPS: [&str; 10] = [
    "стоп",
    "нет",
    "подожди",
    "подождите",
    "погоди",
    "постой",
    "хватит",
    "достаточно",
    "пауза",
    "замолчи",
];
const STOP_WORDS: usize = 3;

/// Строка, напечатанная `bormo chat`.
#[derive(Clone, Debug, Default, Deserialize, PartialEq, Serialize)]
pub struct Line {
    /// Время в строке, ЧЧ:ММ:СС.
    #[serde(default)]
    pub time: String,
    /// Пусто - chat фразу не напечатал: пауза голосом.
    #[serde(default)]
    pub text: String,
    /// Начало последней фразы строки, по часам.
    pub until: f64,
    /// Поддакивание во время ответа.
    #[serde(default)]
    pub aside: bool,
}

#[derive(Default)]
struct Side {
    /// Последняя фраза пользователя: когда начата и когда отдана агенту, которого можно перебить.
    heard: Option<(f64, f64)>,
    /// До какой фразы chat всё напечатал.
    printed: f64,
    lines: VecDeque<Line>,
}

/// Разговоры по машинам; None - эта.
#[derive(Default)]
pub struct Talk(Mutex<HashMap<Option<String>, Side>>);

impl Talk {
    fn with<T>(&self, host: Option<&str>, act: impl FnOnce(&mut Side) -> T) -> T {
        act(lock(&self.0).entry(host.map(str::to_owned)).or_default())
    }

    /// Фраза, начатая в started, отдана агенту.
    pub fn heard(&self, host: Option<&str>, started: f64) {
        self.with(host, |side| side.heard = Some((started, now())));
    }

    /// Начиная с момента t агенту отдали фразу.
    pub fn is_heard_since(&self, host: Option<&str>, t: f64) -> bool {
        self.with(host, |side| side.heard.is_some_and(|(_, given)| given >= t))
    }

    /// chat ещё держит фразу: мысль, может быть, не закончена.
    pub fn is_unprinted(&self, host: Option<&str>) -> bool {
        self.with(host, |side| {
            side.heard
                .is_some_and(|(started, _)| started > side.printed + SAME_S)
        })
    }

    pub fn printed(&self, host: Option<&str>, line: Line) {
        self.with(host, |side| {
            side.printed = side.printed.max(line.until);
            // тот же микрофон слушают две команды
            if line.text.is_empty() || side.lines.contains(&line) {
                return;
            }
            side.lines.push_back(line);
            if side.lines.len() > LINES {
                side.lines.pop_front();
            }
        });
    }

    /// Строки после той, что напечатана с временем seen; None - такой не было.
    pub fn after(&self, host: Option<&str>, seen: &str) -> Option<Vec<Line>> {
        self.with(host, |side| {
            let at = side.lines.iter().rposition(|line| line.time == seen)?;
            let newer = side.lines.iter().skip(at + 1).filter(|line| !line.aside);
            Some(newer.cloned().collect())
        })
    }

    /// Строк ещё не было: фоновый процесс только запущен или слушает другой.
    pub fn is_empty(&self, host: Option<&str>) -> bool {
        self.with(host, |side| side.lines.is_empty())
    }
}

/// Только поддакивание: "угу", "да-да".
pub fn is_nod(text: &str) -> bool {
    let words = words(text);
    !words.is_empty() && words.iter().all(|word| NODS.contains(&word.as_str()))
}

/// Короткая просьба замолчать: "стоп", "нет, подожди".
pub fn is_stop(text: &str) -> bool {
    let words = words(text);
    words.len() <= STOP_WORDS && words.iter().any(|word| STOPS.contains(&word.as_str()))
}

fn words(text: &str) -> Vec<String> {
    let text = text.to_lowercase();
    let words = text.split(|letter: char| !letter.is_alphanumeric());
    let words = words.filter(|word| !word.is_empty());
    words.map(str::to_owned).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn line(time: &str, until: f64) -> Line {
        Line {
            time: time.into(),
            text: format!("в {time}"),
            until,
            aside: false,
        }
    }

    #[test]
    fn newer_lines() {
        let talk = Talk::default();
        assert!(talk.is_empty(None) && talk.after(None, "10:00:00").is_none());
        talk.printed(None, line("10:00:00", 1.0));
        talk.printed(None, line("10:00:00", 1.0)); // вторая команда слушает тот же микрофон
        assert_eq!(talk.after(None, "10:00:00"), Some(vec![]));
        let nod = Line {
            aside: true,
            ..line("10:00:03", 3.0)
        };
        talk.printed(None, nod);
        assert_eq!(talk.after(None, "10:00:00"), Some(vec![])); // поддакивание ответа не меняет
        talk.printed(None, line("10:00:05", 5.0));
        let newer = Some(vec![line("10:00:05", 5.0)]);
        assert_eq!(talk.after(None, "10:00:00"), newer);
        assert_eq!(talk.after(None, "10:00:03"), newer);
        assert_eq!(talk.after(None, "10:00:04"), None);
        assert!(talk.is_empty(Some("laptop")));
    }

    #[test]
    fn phrase_waits_for_its_line() {
        let (talk, began) = (Talk::default(), now());
        assert!(!talk.is_unprinted(None) && !talk.is_heard_since(None, began));
        talk.heard(None, 7.0);
        assert!(talk.is_unprinted(None) && talk.is_heard_since(None, began));
        assert!(!talk.is_unprinted(Some("laptop")));
        talk.printed(None, line("10:00:05", 5.0));
        assert!(talk.is_unprinted(None));
        let unsaid = Line {
            until: 7.0 - 1e-6,
            ..Line::default()
        };
        talk.printed(None, unsaid); // пауза голосом: фраза не напечатана и не будет
        assert!(!talk.is_unprinted(None));
        assert_eq!(talk.after(None, "10:00:05"), Some(vec![]));
    }

    #[test]
    fn nods_and_stops() {
        for nod in ["Угу.", "Да-да.", "Ну да", "М-м", "Ага, ага."] {
            assert!(is_nod(nod), "{nod}");
        }
        for words in ["", "Да, делай", "Нет", "Так", "Хорошо", "Ну и что"]
        {
            assert!(!is_nod(words), "{words}");
        }
        for stop in ["Стоп!", "Нет, не так", "Подожди", "Ну хватит"] {
            assert!(is_stop(stop), "{stop}");
        }
        for words in ["", "Да", "Нет, я имел в виду другую ветку", "Дальше"]
        {
            assert!(!is_stop(words), "{words}");
        }
    }
}
