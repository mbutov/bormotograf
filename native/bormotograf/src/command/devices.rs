//! `bormo devices`: устройства этой машины и те, что взять по умолчанию.

use serde_json::{Map, Value, json};

use super::Options;
use crate::devices::Devices;
use crate::terminal::print;
use crate::{config, own, supported};

const MACOS_DOC: &str = "https://mbutov.github.io/bormotograf/#live-macos";

pub fn run(options: Options) -> Result<(), String> {
    let (mic, speaker) = (options.text("set_mic"), options.text("set_speaker"));
    let is_reset = options.is_set("reset");
    if mic.is_some() || speaker.is_some() || is_reset {
        return remember(mic, speaker, is_reset);
    }
    print(&(list()? + "\n"));
    Ok(())
}

/// Устройства, строками.
pub fn list() -> Result<String, String> {
    let found: Devices = own::devices()?;
    let microphones: Vec<_> = found
        .inputs
        .iter()
        .filter(|input| !input.loopback)
        .collect();
    let mut lines = vec!["Выходы (--speaker):".to_owned()];
    let line = |name: &str, id: &str| format!("  {name}  [{id}]");
    lines.extend(
        found
            .outputs
            .iter()
            .map(|output| line(&output.name, &output.id)),
    );
    lines.push("Входы (--mic):".into());
    lines.extend(microphones.iter().map(|input| line(&input.name, &input.id)));
    let mic = if microphones.is_empty() {
        lines.push("  нет".into());
        "- нет".into()
    } else {
        format!("'{}'", name_of("mic", None)?)
    };
    let speaker = name_of("speaker", None)?;
    lines.push(format!("По умолчанию: выход '{speaker}', вход {mic}"));
    lines.extend(remembered());
    if cfg!(target_os = "macos") {
        lines.push(match supported("tap") {
            Some(true) => "macOS: звук звонка - весь звук выхода, без BlackHole (помощник \
                           bormotograf, process tap)"
                .into(),
            _ => format!("macOS: для расшифровки звонка нужен BlackHole: {MACOS_DOC}"),
        });
    }
    Ok(lines.join("\n"))
}

/// Имя устройства, которое взять: названное, запомненное или системное.
fn name_of(kind: &str, part: Option<&str>) -> Result<String, String> {
    let device = own::device(kind, part)?;
    Ok(own::text_of(&device["name"]).unwrap_or_default())
}

fn remembered() -> Option<String> {
    let config = config::load();
    let saved = config.get("devices")?.as_object()?;
    let saved: Vec<String> = saved
        .iter()
        .filter_map(|(kind, name)| {
            let kind = if kind == "mic" {
                "вход"
            } else {
                "выход"
            };
            Some(format!("{kind} '{}'", name.as_str()?))
        })
        .collect();
    let saved = Some(saved.join(", ")).filter(|saved| !saved.is_empty())?;
    Some(format!(
        "Запомнено (bormo devices --mic/--speaker, забыть - --reset): {saved}"
    ))
}

/// Запомнить имена найденных устройств или забыть запомненные.
fn remember(mic: Option<&str>, speaker: Option<&str>, is_reset: bool) -> Result<(), String> {
    let mut settings = config::load();
    let mut saved = match settings.remove("devices") {
        Some(Value::Object(saved)) if !is_reset => saved,
        _ => Map::new(),
    };
    let mut lines = Vec::new();
    if is_reset {
        lines.push("запомненные устройства забыты: по умолчанию - как в системе".to_owned());
    }
    for (kind, given, title) in [("mic", mic, "микрофон"), ("speaker", speaker, "выход")]
    {
        if given.is_some() {
            let name = name_of(kind, given)?;
            lines.push(format!("{title} по умолчанию: {name}"));
            saved.insert(kind.into(), name.into());
        }
    }
    if !saved.is_empty() {
        settings.insert("devices".into(), json!(saved));
    }
    config::save(&settings)?;
    print(&(lines.join("\n") + "\n"));
    Ok(())
}
