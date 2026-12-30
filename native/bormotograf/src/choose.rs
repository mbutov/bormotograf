//! `device speaker|mic|loopback [ЧАСТЬ]`: какое устройство взять - JSON в stdout.
//!
//! ЧАСТЬ - часть имени или id. Не задана - из BORMO_SPEAKER и BORMO_MIC, иначе запомненное
//! `bormo devices --mic/--speaker` (config.json, #169), иначе - по умолчанию. В Linux это вход,
//! парный выходу по умолчанию (гарнитура): системным микрофоном часто оказывается веб-камера.
//!
//! `loopback` - звук выхода, то, что слышно в наушниках: монитор выхода в Linux, loopback в
//! Windows; в macOS - process tap, а без него вход BlackHole.

use std::path::PathBuf;

use serde_json::{Value, json};

use crate::devices::{Devices, Input, Output};
use crate::fetch::{Failure, reply};
use crate::{USAGE, listed_devices, supported};

const MACOS_DOC: &str = "https://mbutov.github.io/bormotograf/#live-macos";

/// Команда `device`.
pub fn run(args: &[String]) -> Result<(), String> {
    let (kind, part) = match args {
        [kind] => (kind, None),
        [kind, part] => (kind, Some(part.as_str())),
        _ => return Err(USAGE.into()),
    };
    if !["speaker", "mic", "loopback"].contains(&kind.as_str()) {
        return Err(USAGE.into());
    }
    let chosen = listed_devices().and_then(|found| choose(&found, kind, part));
    reply(chosen.map_err(Failure::Refused))
}

fn choose(found: &Devices, kind: &str, part: Option<&str>) -> Result<Value, String> {
    match kind {
        "speaker" => speaker(found, wanted_speaker(part).as_deref())
            .map(|output| json!({"id": output.id, "name": output.name})),
        "mic" => microphone(found, wanted_microphone(part).as_deref()).map(input_json),
        _ => loopback_json(found, part),
    }
}

fn input_json(input: &Input) -> Value {
    json!({"id": input.id, "name": input.name, "loopback": input.loopback})
}

fn loopback_json(found: &Devices, part: Option<&str>) -> Result<Value, String> {
    let wanted = wanted_speaker(part);
    let output = speaker(found, wanted.as_deref())?;
    if let Some(input) = loopback(found, output, supported("tap") == Some(true)) {
        let mut chosen = input_json(input);
        // выход не выбран явно - запись идёт за выходом по умолчанию: подключили гарнитуру
        // посреди звонка (Linux, #247)
        let follow = cfg!(target_os = "linux") && input.loopback && wanted.is_none();
        chosen["follow_default"] = follow.into();
        return Ok(chosen);
    }
    if supported("tap") == Some(true) {
        return Ok(json!({"tap": true}));
    }
    Err(format!(
        "у выхода '{}' нет loopback-записи; на macOS старше 14.2 поставьте BlackHole и выведите звук \
         звонка через него: {MACOS_DOC}",
        output.name
    ))
}

/// Выход, выбранный явно; None - по умолчанию.
pub fn wanted_speaker(part: Option<&str>) -> Option<String> {
    wanted("BORMO_SPEAKER", "speaker", part)
}

/// Микрофон, выбранный явно; None - по умолчанию.
pub fn wanted_microphone(part: Option<&str>) -> Option<String> {
    wanted("BORMO_MIC", "mic", part)
}

/// Устройство, выбранное явно: параметром, переменной окружения или запомненное.
fn wanted(variable: &str, remembered: &str, part: Option<&str>) -> Option<String> {
    let given = part.map(str::to_owned).filter(|part| !part.is_empty());
    given
        .or_else(|| std::env::var(variable).ok().filter(|name| !name.is_empty()))
        .or_else(|| {
            let config: Value =
                serde_json::from_str(&std::fs::read_to_string(config_path()).ok()?).ok()?;
            let name = config["devices"][remembered].as_str()?;
            Some(name.to_owned()).filter(|name| !name.is_empty())
        })
}

/// Настройки пользователя: во всех системах в ~/.config.
fn config_path() -> PathBuf {
    let base = std::env::var_os("XDG_CONFIG_HOME").filter(|path| !path.is_empty());
    base.map_or_else(
        || std::env::home_dir().unwrap_or_default().join(".config"),
        PathBuf::from,
    )
    .join("bormotograf")
    .join("config.json")
}

/// Выход: part - часть имени или id, None - по умолчанию.
pub fn speaker<'a>(found: &'a Devices, part: Option<&str>) -> Result<&'a Output, String> {
    let outputs = || found.outputs.iter();
    if let Some(part) = part {
        return outputs()
            .find(|output| matches(part, &output.id, &output.name))
            .ok_or_else(|| {
                unknown(
                    part,
                    "выходов",
                    outputs().map(|output| (&output.id, &output.name)),
                )
            });
    }
    outputs()
        .find(|output| Some(&output.id) == found.default_output.as_ref())
        .or(found.outputs.first())
        .ok_or_else(|| {
            "нет выхода звука: подключите наушники или колонки (bormo devices - список выходов)"
                .into()
        })
}

/// Микрофон: part - часть имени или id, None - по умолчанию.
pub fn microphone<'a>(found: &'a Devices, part: Option<&str>) -> Result<&'a Input, String> {
    let microphones = || found.inputs.iter().filter(|input| !input.loopback);
    if let Some(part) = part {
        // сначала настоящие входы: PulseAudio отдаёт монитор выхода раньше входа той же карты, и
        // "--mic Built-in" выбирал бы звук выхода (#129); монитор - по имени, которое есть лишь у него
        return microphones()
            .chain(&found.inputs)
            .find(|input| matches(part, &input.id, &input.name))
            .ok_or_else(|| {
                let all = found.inputs.iter().map(|input| (&input.id, &input.name));
                unknown(part, "входов", all)
            });
    }
    let output = found.default_output.as_deref().unwrap_or_default();
    let pair = output
        .strip_prefix("alsa_output.")
        .map(|card| format!("alsa_input.{card}"));
    // macOS без входа по умолчанию - первый вход
    microphones()
        .find(|input| Some(&input.id) == pair.as_ref())
        .or_else(|| microphones().find(|input| Some(&input.id) == found.default_input.as_ref()))
        .or_else(|| microphones().next())
        .ok_or_else(|| {
            "нет микрофона: подключите микрофон или гарнитуру (bormo devices - список входов)"
                .into()
        })
}

/// Вход, который пишет звук выхода output; None - такого нет, его пишет process tap, если он есть.
fn loopback<'a>(found: &'a Devices, output: &Output, tap: bool) -> Option<&'a Input> {
    let monitor = format!("{}.monitor", output.id);
    found.inputs.iter().find(|input| {
        // виртуальное устройство macOS (BlackHole): вход - то же устройство, что выход
        let same = input.id == output.id && (input.loopback || tap || cfg!(target_os = "macos"));
        same || input.loopback && input.id == monitor
    })
}

/// Чего ждёт воспроизведение, если звук не начинается; None - причина неизвестна.
///
/// macOS: на устройстве, у которого есть и вход (USB-гарнитура, BlackHole), система спрашивает
/// доступ к микрофону и у того, кто только играет, и до ответа держит открытие выхода (#255).
/// Начало строки знает client.server.Relay: из журнала фонового процесса она попадает в терминал.
pub fn microphone_prompt(found: &Devices, output: &Output) -> Option<String> {
    let mut microphones = found.inputs.iter().filter(|input| !input.loopback);
    microphones.any(|input| input.id == output.id).then(|| {
        format!(
            "# macOS ждёт ответа на запрос доступа к микрофону: у выхода '{}' есть микрофон. Ответьте \
             в окне запроса на экране, без ответа звук не начнётся",
            output.name
        )
    })
}

fn matches(part: &str, id: &str, name: &str) -> bool {
    let part = part.to_lowercase();
    id.to_lowercase().contains(&part) || name.to_lowercase().contains(&part)
}

fn unknown<'a>(
    part: &str,
    kind: &str,
    all: impl Iterator<Item = (&'a String, &'a String)>,
) -> String {
    let names: String = all.map(|(id, name)| format!("\n  {name} ({id})")).collect();
    format!("нет устройства '{part}' среди {kind}:{names}")
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Устройства: (id, имя); первый выход - по умолчанию, мониторы - раньше входов, как в PulseAudio.
    fn found(
        outputs: &[(&str, &str)],
        monitors: &[(&str, &str)],
        mics: &[(&str, &str)],
    ) -> Devices {
        let input = |loopback| {
            move |(id, name): &(&str, &str)| Input {
                id: (*id).into(),
                name: (*name).into(),
                loopback,
            }
        };
        let monitors = monitors.iter().map(input(true));
        Devices {
            outputs: outputs
                .iter()
                .map(|(id, name)| Output {
                    id: (*id).into(),
                    name: (*name).into(),
                })
                .collect(),
            inputs: monitors.chain(mics.iter().map(input(false))).collect(),
            default_output: outputs.first().map(|(id, _)| (*id).into()),
            default_input: mics.first().map(|(id, _)| (*id).into()),
        }
    }

    const MAC: [(&str, &str); 2] = [("71", "Mac mini Speakers"), ("85", "BlackHole 2ch")];

    #[test]
    fn mac_numbers_and_names() {
        let found = found(&MAC, &[], &[("90", "MacBook Pro Microphone"), MAC[1]]);
        assert_eq!(speaker(&found, Some("blackhole")).unwrap().id, "85");
        assert_eq!(speaker(&found, None).unwrap().id, "71");
        assert_eq!(microphone(&found, None).unwrap().id, "90");
        assert_eq!(microphone(&found, Some("90")).unwrap().id, "90");
        // звук звонка на BlackHole - его вход, на колонках - process tap
        let output = |part| speaker(&found, Some(part)).unwrap();
        assert_eq!(loopback(&found, output("85"), true).unwrap().id, "85");
        assert!(loopback(&found, output("71"), true).is_none());
        assert!(microphone_prompt(&found, output("71")).is_none());
        let prompt = microphone_prompt(&found, output("85")).unwrap();
        assert!(prompt.contains("BlackHole 2ch"), "{prompt}");
    }

    #[test]
    fn mac_without_default_input() {
        let mut found = found(&MAC[..1], &[], &[("90", "USB Microphone")]);
        found.default_input = None;
        assert_eq!(microphone(&found, None).unwrap().id, "90");
    }

    #[test]
    fn nothing_connected() {
        let found = found(&[], &[], &[]);
        assert!(
            microphone(&found, None)
                .unwrap_err()
                .contains("нет микрофона")
        );
        assert!(speaker(&found, None).unwrap_err().contains("нет выхода"));
    }

    #[test]
    fn linux_pair_of_default_output() {
        let found = found(
            &[("alsa_output.usb.stereo", "Гарнитура")],
            &[("alsa_output.usb.stereo.monitor", "Monitor of Гарнитура")],
            &[
                ("alsa_input.webcam", "Webcam C310"),
                ("alsa_input.usb.stereo", "Вход гарнитуры"),
            ],
        );
        assert_eq!(
            microphone(&found, None).unwrap().id,
            "alsa_input.usb.stereo"
        );
        let output = speaker(&found, None).unwrap();
        assert_eq!(
            loopback(&found, output, false).unwrap().id,
            "alsa_output.usb.stereo.monitor"
        );
    }

    #[test]
    fn input_before_monitor_of_the_same_card() {
        let found = found(
            &[("alsa_output.pci.analog", "Built-in Audio")],
            &[(
                "alsa_output.pci.analog.monitor",
                "Monitor of Built-in Audio",
            )],
            &[("alsa_input.pci.analog", "Built-in Audio")],
        );
        for part in ["Built-in", "analog", "PCI"] {
            assert_eq!(
                microphone(&found, Some(part)).unwrap().id,
                "alsa_input.pci.analog"
            );
        }
        assert!(microphone(&found, Some("monitor")).unwrap().loopback); // его и просили
        let error = microphone(&found, Some("нет-такого")).unwrap_err();
        assert!(error.contains("'нет-такого' среди входов"), "{error}");
        assert!(
            error.contains("Built-in Audio (alsa_input.pci.analog)"),
            "{error}"
        );
    }

    #[test]
    fn windows_loopback_has_output_id() {
        let output = ("{0.0.0.00000000}.{a1}", "Динамики");
        let found = found(
            &[output],
            &[output],
            &[("{0.0.1.00000000}.{b2}", "Микрофон")],
        );
        assert_eq!(microphone(&found, None).unwrap().name, "Микрофон");
        let output = speaker(&found, None).unwrap();
        assert!(loopback(&found, output, false).unwrap().loopback);
    }
}
