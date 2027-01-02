//! `bormo update [ВЕРСИЯ]`: поставить последнюю или указанную версию с PyPI через uv и обновить
//! подключения к агентам командой новой версии: старая не знает её скилла (#168).
//!
//! Silero, если он стоит, сохраняется. Саму установку делает install.rs: в Windows - после выхода
//! этой команды. Программу без Python обновляет archive.rs, архивом с GitHub, а если её поставил
//! менеджер пакетов - он сам, его команду называет manager.rs (#237). О новой версии при запуске
//! напоминает notice.rs, срок проверки ему задаёт `--check-period`.

pub mod archive;
pub mod install;
pub mod manager;

use std::path::Path;
use std::process::ExitCode;
use std::time::Duration;

use super::{Options, notice};
use crate::client::shared;
use crate::entry::Entry;
use crate::terminal::{self, print};
use crate::uv::{TORCH, Uv};
use crate::version::{self, Releases, Version};
use crate::{config, disk, silero};
use install::{Following, Job};
use manager::Manager;

const PACKAGE: &str = "bormotograf";
const RELEASES: &str = "https://github.com/mbutov/bormotograf/releases";
/// Как в установщике: для самого нового Python у sherpa-onnx может не быть готового пакета.
const PYTHON: &str = "3.13";
const TIMEOUT: Duration = Duration::from_secs(30);
/// Ошибка в ключах.
const WRONG_USAGE: u8 = 2;

pub fn run(entry: &Entry, options: Options) -> Result<ExitCode, String> {
    if let Some(period) = options.text("check_period") {
        return set_check_period(period);
    }
    let releases = version::published(TIMEOUT)
        .map_err(|e| format!("не удалось узнать выпуски {PACKAGE}: {e}"))?;
    let current = &entry.version;
    let target = match chosen(&releases, options.text("target"), current)? {
        Choice::Install(target) => target,
        Choice::Nothing(reason) => {
            print(&(reason + "\n"));
            return Ok(ExitCode::SUCCESS);
        }
    };
    if entry.python.is_none()
        && let Some(manager) = Manager::of(&disk::resolved(&entry.program))
    {
        let newest = releases.last_key_value().map(|(_, name)| name);
        return Err(manager.advice(&target, newest == Some(&target)));
    }
    let following = Following::new(entry, &target, !options.is_set("no_agents"));
    let Some(python) = &entry.python else {
        return archive::install(&target, &following);
    };
    let uv = Uv::find().filter(|uv| is_uv_tool(uv, &python.program));
    let uv = uv.ok_or_else(|| {
        format!(
            "{PACKAGE} поставлен не через uv tool install, обновить: pipx upgrade {PACKAGE} или \
             pip install -U {PACKAGE}"
        )
    })?;
    shared::stop(false); // в Windows его файлы заняты, обновить их нельзя
    let args = arguments(&target, silero::has(&python.packages, "torch"));
    Job::new(uv, args, target, following).start()
}

enum Choice {
    Install(String),
    /// Ставить нечего и почему.
    Nothing(String),
}

/// Какую версию ставить: названную wanted или последнюю.
fn chosen(releases: &Releases, wanted: Option<&str>, current: &str) -> Result<Choice, String> {
    let Some((&newest, name)) = releases.last_key_value() else {
        return Err(format!("на PyPI нет выпусков {PACKAGE}"));
    };
    notice::remember(Some(name));
    let target = wanted.unwrap_or(name);
    if !releases.values().any(|name| name == target) {
        let known: Vec<&str> = releases.values().map(String::as_str).collect();
        let known = known.join(", ");
        return Err(format!("версии {target} нет, выпущены: {known}"));
    }
    if target == current {
        let is_newest = if target == name {
            ", она последняя"
        } else {
            ""
        };
        let reason = format!("уже установлена {PACKAGE} {current}{is_newest}");
        return Ok(Choice::Nothing(reason));
    }
    if wanted.is_none() && Version::parse(current).is_some_and(|current| current > newest) {
        let reason = format!("установлена {PACKAGE} {current}, она новее выпущенной {target}");
        return Ok(Choice::Nothing(reason));
    }
    Ok(Choice::Install(target.to_owned()))
}

/// bormo с этим python поставлен `uv tool install`.
fn is_uv_tool(uv: &Uv, python: &Path) -> bool {
    // окружение/bin/python или окружение\Scripts\python.exe; сам python - ссылка на общий
    let environment = python.ancestors().nth(2).map(disk::resolved);
    let tools = uv.tools().map(|tools| disk::resolved(&tools));
    let place = environment.as_deref().and_then(Path::parent);
    tools.is_some() && place == tools.as_deref()
}

/// Параметры uv, которые ставят версию target.
fn arguments(target: &str, has_silero: bool) -> Vec<String> {
    let native = format!("{PACKAGE}-native");
    let extra = if has_silero { "[silero]" } else { "" };
    let package = format!("{PACKAGE}{extra}=={target}");
    // --refresh-package: список версий с PyPI заново, кэш uv может не знать новую - и у помощника,
    // который выходит вместе с bormo и закреплён точной версией (#156)
    let args = [
        "tool",
        "install",
        "--force",
        "--python",
        PYTHON,
        "--refresh-package",
        PACKAGE,
        "--refresh-package",
        &native,
        &package,
    ];
    let torch: &[&str] = if has_silero { &TORCH } else { &[] };
    let args = args.iter().chain(torch);
    args.map(|&arg| arg.to_owned()).collect()
}

/// Запомнить, как часто проверять новую версию.
fn set_check_period(period: &str) -> Result<ExitCode, String> {
    if !notice::is_period(period) {
        terminal::note(&format!(
            "--check-period: число и единица - 12h, 3d, 2w, 1m (месяц) или 0, а не '{period}'"
        ));
        return Ok(ExitCode::from(WRONG_USAGE));
    }
    let period = period.trim().to_lowercase();
    let mut settings = config::load();
    settings.insert(notice::PERIOD.into(), period.clone().into());
    config::save(&settings)?;
    let state = match period.as_str() {
        "0" => "выключена, обновить вручную: bormo update".to_owned(),
        _ => format!("раз в {period}"),
    };
    let place = config::path();
    print(&format!(
        "проверка новой версии {state} ({})\n",
        place.display()
    ));
    Ok(ExitCode::SUCCESS)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn silero_with_torch_for_processor() {
        let plain = arguments("0.12.0", false);
        assert_eq!(plain.last().unwrap(), "bormotograf==0.12.0");
        let full = arguments("0.12.0", true);
        assert_eq!(full[full.len() - 5], "bormotograf[silero]==0.12.0");
        assert_eq!(full[full.len() - 4..], TORCH);
    }
}
