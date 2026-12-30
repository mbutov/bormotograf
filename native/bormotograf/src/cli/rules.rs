//! Чего нельзя сказать одними ключами: умолчания из переменных окружения и сочетания ключей.

use std::ops::RangeInclusive;

use serde_json::Value;

use super::commands::ASR;
use super::parse::Values;

/// Ключ и переменная с устройством по умолчанию. Подставляются здесь: фоновый процесс запущен
/// другой командой, и в его окружении этих переменных нет или остались чужие.
const DEVICES: [(&str, &str); 2] = [("mic", "BORMO_MIC"), ("speaker", "BORMO_SPEAKER")];
const ANSWER_S: RangeInclusive<f64> = 1.0..=60.0;
const BUG_FIELDS: [&str; 2] = ["what", "steps"];
const IDEA_FIELDS: [&str; 3] = ["goal", "now", "proposal"];

/// Значения, которых нет среди ключей, - из переменных окружения.
pub fn from_environment(
    values: &mut Values,
    variable: impl Fn(&str) -> Option<String>,
) -> Result<(), String> {
    let asr = variable("BORMO_ASR").unwrap_or_default();
    if values.get("asr") == Some(&Value::Null) && !asr.is_empty() && !ASR.contains(&asr.as_str()) {
        // фоновому процессу негодное имя уходило бы с каждой фразой
        let known = ASR.join(", ");
        return Err(format!(
            "BORMO_ASR={asr}: нет такой модели распознавания, есть: {known}"
        ));
    }
    for (name, own) in DEVICES {
        if let Some(value @ Value::Null) = values.get_mut(name) {
            *value = variable(own).filter(|device| !device.is_empty()).into();
        }
    }
    Ok(())
}

/// Ключи команды, которые не годятся вместе.
pub fn check(command: &str, values: &Values) -> Result<(), String> {
    match command {
        "check" => {
            let seconds = values["seconds"].as_f64().unwrap_or_default();
            if !ANSWER_S.contains(&seconds) {
                return Err("--seconds - от 1 до 60".into());
            }
        }
        "update" if !values["check_period"].is_null() && !values["target"].is_null() => {
            return Err("--check-period - без версии".into());
        }
        "report" => return only_own_fields(values),
        _ => {}
    }
    Ok(())
}

/// Поля формы об ошибке и формы улучшения - разные.
fn only_own_fields(values: &Values) -> Result<(), String> {
    let is_idea = values["idea"] == true;
    let (others, hint): (&[&str], _) = if is_idea {
        (&BUG_FIELDS, "без")
    } else {
        (&IDEA_FIELDS, "только с")
    };
    let wrong: Vec<String> = others
        .iter()
        .filter(|name| values[**name] != "")
        .map(|name| format!("--{name}"))
        .collect();
    if wrong.is_empty() {
        return Ok(());
    }
    Err(format!("{} - {hint} --idea", wrong.join(", ")))
}

#[cfg(test)]
mod tests {
    use super::super::parse::{Request, parse};
    use super::*;

    fn values(line: &str) -> Values {
        let args: Vec<String> = line.split(' ').map(String::from).collect();
        match parse(&args) {
            Ok(Request::Run(call)) => call.values,
            _ => panic!("{line}"),
        }
    }

    fn checked(line: &str) -> Result<(), String> {
        check(line.split(' ').next().unwrap_or_default(), &values(line))
    }

    #[test]
    fn devices_from_environment() {
        let variable = |name: &str| (name == "BORMO_MIC").then(|| "гарнитура".to_string());
        let mut chat = values("chat");
        from_environment(&mut chat, variable).unwrap();
        assert_eq!(chat["mic"], "гарнитура");
        assert!(!chat.contains_key("speaker"));
        let mut named = values("live --mic камера");
        from_environment(&mut named, variable).unwrap();
        assert_eq!(named["mic"], "камера");
        assert_eq!(named["speaker"], Value::Null);
        // запомнить нужно только названное ключом
        let mut devices = values("devices --reset");
        from_environment(&mut devices, variable).unwrap();
        assert_eq!(devices["set_mic"], Value::Null);
    }

    #[test]
    fn unknown_model_in_environment() {
        let variable = |name: &str| (name == "BORMO_ASR").then(|| "large".to_string());
        let refused = from_environment(&mut values("chat"), variable).unwrap_err();
        assert!(refused.starts_with("BORMO_ASR=large: "), "{refused}");
        assert!(from_environment(&mut values("chat --asr ru"), variable).is_ok());
        assert!(from_environment(&mut values("devices"), variable).is_ok());
    }

    #[test]
    fn options_that_do_not_fit() {
        assert!(checked("check --seconds 60").is_ok());
        assert_eq!(
            checked("check --seconds 61"),
            Err("--seconds - от 1 до 60".into())
        );
        assert!(checked("update --check-period 1w").is_ok());
        assert_eq!(
            checked("update 0.6.0 --check-period 1w"),
            Err("--check-period - без версии".into())
        );
        assert!(checked("report --what x --open").is_ok());
        assert_eq!(
            checked("report --idea --what x --steps y"),
            Err("--what, --steps - без --idea".into())
        );
        assert_eq!(
            checked("report --goal x"),
            Err("--goal - только с --idea".into())
        );
    }
}
