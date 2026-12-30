//! Форма новой задачи на GitHub с заполненными полями - ссылкой (#227).

const REPO: &str = "https://github.com/mbutov/bormotograf";
/// Длиннее браузеры и GitHub не примут.
const URL_MAX: usize = 8000;
const TRIM_MARK: &str = "\n...";

/// Ссылка на форму и поля, которые в неё не поместились целиком.
#[derive(Debug, PartialEq)]
pub struct Form {
    pub url: String,
    pub cut: Vec<String>,
}

/// template - имя формы в .github/ISSUE_TEMPLATE; fields - id поля и текст, по порядку важности:
/// что не помещается в адрес, обрезается, начиная с последних.
pub fn filled(template: &str, fields: &[(&str, &str)]) -> Form {
    let mut url = format!("{REPO}/issues/new?template={template}.yml");
    let mut cut = Vec::new();
    for (name, text) in fields.iter().filter(|(_, text)| !text.is_empty()) {
        let prefix = format!("&{name}=");
        let room = URL_MAX.saturating_sub(url.len() + prefix.len());
        let fitted = fit(text, room);
        if fitted != quoted(text) {
            cut.push((*name).to_owned());
        }
        if !fitted.is_empty() {
            url += &(prefix + &fitted);
        }
    }
    Form { url, cut }
}

/// Текст в кодировке адреса не длиннее room; обрезанный - с отметкой.
fn fit(text: &str, room: usize) -> String {
    let whole = quoted(text);
    if whole.len() <= room {
        return whole;
    }
    let mark = quoted(TRIM_MARK);
    let mut kept = String::new();
    for next in text.chars() {
        let next = quoted(next.encode_utf8(&mut [0; 4]));
        if kept.len() + next.len() + mark.len() > room {
            break;
        }
        kept += &next;
    }
    match kept.is_empty() {
        true => kept,
        false => kept + &mark,
    }
}

/// Текст значением в адресе: пробел - "+", прочее вне латиницы и цифр - %XX.
fn quoted(text: &str) -> String {
    let mut found = String::with_capacity(text.len());
    for byte in text.bytes() {
        match byte {
            b'a'..=b'z' | b'A'..=b'Z' | b'0'..=b'9' | b'_' | b'.' | b'-' | b'~' => {
                found.push(byte.into());
            }
            b' ' => found.push('+'),
            _ => found += &format!("%{byte:02X}"),
        }
    }
    found
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn short_fields_whole() {
        let form = filled("bug", &[("title", "-o & x"), ("what", ""), ("steps", "да")]);
        assert_eq!(
            form.url,
            format!("{REPO}/issues/new?template=bug.yml&title=-o+%26+x&steps=%D0%B4%D0%B0")
        );
        assert!(form.cut.is_empty());
    }

    /// Длинный текст обрезается с отметкой, что не влезло совсем - выпадает.
    #[test]
    fn long_field_cut_to_limit() {
        let long = "слово ".repeat(3000);
        let form = filled(
            "enhancement",
            &[("title", "имя"), ("goal", &long), ("now", "сейчас")],
        );
        assert!(form.url.len() <= URL_MAX && form.url.len() > URL_MAX - 20);
        assert_eq!(form.cut, ["goal", "now"]);
        assert!(form.url.ends_with(&quoted(TRIM_MARK)));
        assert!(form.url.contains("&title=%D0"));
    }
}
