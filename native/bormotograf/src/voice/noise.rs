//! Отсев выдуманных фраз: что модель "слышит" на кашле, стуке клавиш и обрывках эха.

use std::sync::LazyLock;

use fancy_regex::Regex;

/// Английские междометия, которые GigaAM (модель ru-en) пишет на кашле, вздохах и коротких "угу"
/// слушателей: на созвонах это до 15% фраз. Фраза только из них отбрасывается всегда, из них и
/// частых английских слов (COMMON) - если сказана нечётко.
const INTERJECTIONS: &str = "mm mhm hmm mm-hmm uh-huh uh um ah oh ohh huh hm mmm";

/// Частые английские слова: из них GigaAM складывает выдуманные фразы на коротких неразборчивых
/// русских репликах ("Thank you", "Let me show", "Which is"). Термины (Kafka, review, ready, QA)
/// сюда не входят.
const COMMON: &str = "
a an the and or but if so as at by for from in into of off on onto out over to up with without
i me my mine we us our you your he him his she her it its they them their this that these those
is am are was were be been being do does did done have has had will would shall should can could
may might must not no yes yep yup yeah oh ok okay well just only also too very really more most much
many some any all each every both few other another such what which who whom whose when where why
how here there now then than again ever never always still yet even back away let lets make made
take took give gave get got go going went come came see saw look show tell told say said know
knew think thought want need like love please thank thanks sorry hello hi hey bye good great nice
right sure fine one two three first last new old big little long little day time way man men
people thing things something nothing everything fee bush deal whole wait hold mean means
i'm it's don't that's gonna gon wanna gotta";

/// Чётко сказанная фраза из частых английских слов - настоящая реплика ("Yes.", "Thank you.",
/// "What do you mean?"), а не выдумка модели. Замер на записях рабочих созвонов (3.7 ч, 5800 фраз):
/// из 305 фраз, которые отбрасывал прежний фильтр (все - выдумки на русской речи и шуме), чёткими
/// считаются 3, с порогами мягче (10 окон, -0.5) - 9. Синтезированные английские реплики проходят
/// в 103 случаях из 142: фразы из нескольких слов - почти все, отдельные "Yes.", "No.", "Okay." -
/// около половины: у тихих и коротких мало окон речи.
///
/// Окон Silero по 32 мс с речью: от 0.4 с.
const CLEAR_WINDOWS: usize = 12;
const CLEAR_LOG_PROB: f64 = -0.45;

/// На кашле и стуке клавиш GigaAM "слышит" "Okay." и т.п. Когда и Silero не слышит речи, и модель
/// не уверена, это шум: у речи от 13 окон и уверенность от -0.43, у шума 0 окон и ниже -0.98.
const SILENT_WINDOWS: usize = 3;
const SILENT_LOG_PROB: f64 = -0.7;

/// Короткая фраза, в которой модель совсем не уверена, - выдумка на шуме или обрывке эха: на
/// шорохе, звоне посуды и последних 0.15 с вопроса агента ("...ать?") GigaAM пишет "Да." с
/// уверенностью от -1.1 до -2.0, и агент принимал его за согласие (#239). Настоящие короткие ответы
/// ("Да.", "Нет.", "Угу.", "Стоп.", 9 голосов, сухо, в комнате и тихо) - выше -1.0 в 214 случаях из
/// 216, два оставшихся и распознаны неверно.
const UNSURE_SHORT_LOG_PROB: f64 = -1.0;

static WORD: LazyLock<Regex> =
    LazyLock::new(|| Regex::new("[a-z]+(?:['-][a-z]+)*").expect("шаблон постоянный"));

/// Фраза - выдумка модели.
///
/// windows - окон с речью по детектору, log_prob - средний логарифм вероятности слов.
pub fn is_noise(text: &str, windows: usize, log_prob: f64) -> bool {
    let silent = windows < SILENT_WINDOWS && log_prob < SILENT_LOG_PROB;
    let unsure = windows < CLEAR_WINDOWS && log_prob < UNSURE_SHORT_LOG_PROB;
    let unclear = windows < CLEAR_WINDOWS || log_prob < CLEAR_LOG_PROB;
    silent || unsure || only(text, &[INTERJECTIONS]) || (unclear && is_filler(text))
}

/// Только из междометий и частых английских слов.
fn is_filler(text: &str) -> bool {
    only(text, &[INTERJECTIONS, COMMON])
}

/// Фраза без русских слов и цифр, все слова которой - из списков.
fn only(text: &str, lists: &[&str]) -> bool {
    let meaningful = |ch: char| matches!(ch, 'а'..='я' | 'ё' | 'А'..='Я' | 'Ё' | '0'..='9');
    if text.contains(meaningful) {
        return false;
    }
    let lower = text.to_lowercase();
    let words: Vec<&str> = WORD
        .find_iter(&lower)
        .flatten()
        .map(|found| found.as_str())
        .collect();
    let listed = |word: &str| {
        lists
            .iter()
            .any(|list| list.split_whitespace().any(|known| known == word))
    };
    !words.is_empty() && words.into_iter().all(listed)
}

#[cfg(test)]
mod tests {
    use super::*;

    const SPEECH: [&str; 10] = [
        "Угу.",
        "Okay, давай",
        "4, 5, 6.",
        "DLS.",
        "S 4.",
        "ready for review",
        "Kafka.",
        "Spring Boot.",
        "It depends.",
        "Yura.",
    ];
    const REPLIES: [&str; 6] = [
        "Yes.",
        "No.",
        "Thank you.",
        "Okay.",
        "What do you mean?",
        "Sorry, I need to go.",
    ];

    #[test]
    fn filler_words() {
        // последняя - хвост эха после фразы пользователя (Windows, live)
        for text in [
            "Mm-hmm.",
            "Okay.",
            "Ohh.",
            "Yep.",
            "Yup.",
            "The.",
            "Let me show.",
            "Which is.",
            "Do you.",
            "Ohh, I'm not gon",
        ] {
            assert!(is_filler(text), "{text}");
        }
        for text in SPEECH.into_iter().chain(["", "...", "Émile"]) {
            assert!(!is_filler(text), "{text}");
        }
    }

    #[test]
    fn english_reply_kept_only_when_clear() {
        for text in REPLIES {
            assert!(!is_noise(text, 20, -0.2), "{text}");
            for (windows, log_prob) in [(CLEAR_WINDOWS - 1, -0.2), (20, -0.5), (0, -0.3)] {
                assert!(is_noise(text, windows, log_prob), "{text} {windows}");
            }
        }
    }

    #[test]
    fn interjections_always_dropped() {
        for text in ["Mm-hmm.", "Ohh.", "Uh-huh, mm.", "Hmm?"] {
            assert!(is_noise(text, 30, -0.05), "{text}");
        }
    }

    #[test]
    fn russian_reply() {
        for (windows, log_prob, dropped) in [
            (15, -0.3, false),
            // тихий короткий ответ
            (0, -0.66, false),
            // шум без речи
            (0, -0.75, true),
            // "Да." на шорохе или обрывке эха (#239)
            (8, -1.15, true),
            (40, -1.2, false),
        ] {
            assert_eq!(is_noise("Да.", windows, log_prob), dropped, "{windows}");
        }
        for text in SPEECH {
            assert!(!is_noise(text, 3, -0.6), "{text}");
        }
    }
}
