//! `bormo agents`: что из bormo подключено к агентам, поставить и обновить.
//!
//! * skill.rs - скилл в каталогах скиллов;
//! * mcp.rs, settings.rs - MCP-сервер в настройках агентов;
//! * scan.rs - плагин Claude Code, расширения Gemini CLI и Claude Desktop.
//!
//! `--update` (его запускает `bormo update` после установки новой версии) обновляет то, что уже
//! подключено, и ничего не ставит заново: копии скилла - из пакета, плагин Claude Code и расширение
//! Gemini CLI - их собственными командами. Расширение Claude Desktop ставит сам пользователь.
//! MCP-сервер `bormo mcp` обновлён вместе с пакетом.

pub mod mcp;
mod scan;
mod settings;
pub mod skill;

use std::path::{Path, PathBuf};
use std::time::Duration;

use super::Options;
use crate::entry::Entry;
use crate::stream::now;
use crate::terminal::print;
use crate::version::Version;
use crate::{clock, models, programs};
use skill::Packaged;

const NAME: &str = "bormo";
const EXTENSION: &str =
    "https://github.com/mbutov/bormotograf/releases/latest/download/bormotograf.mcpb";
/// Обновление плагина или расширения: дольше не ждать.
const REFRESH: Duration = Duration::from_secs(180);

pub fn run(entry: &Entry, options: Options) {
    let packaged = Packaged::load(&entry.package);
    let packaged = packaged.as_ref();
    let names = options.words("install_mcp");
    let lines = if options.is_given("install_mcp") {
        mcp::install(&names, &entry.program)
    } else if options.is_set("install_skill") {
        skill::install(packaged)
    } else if options.is_set("update") {
        update(entry, packaged)
    } else {
        status(entry)
    };
    print(&(lines.join("\n") + "\n"));
}

/// Что подключено, строками.
pub fn status(entry: &Entry) -> Vec<String> {
    let mut lines = vec![format!("bormo {}", entry.version)];
    lines.extend(skill::status(Packaged::load(&entry.package).as_ref()));
    if let Some(plugin) = scan::claude_plugin() {
        lines.push(format!(
            "плагин Claude Code: {}, версия {}",
            plugin.id, plugin.version
        ));
    }
    if let Some(version) = scan::gemini_extension() {
        lines.push(format!("расширение Gemini CLI: версия {version}"));
    }
    if let Some(version) = scan::desktop_extension() {
        lines.push(format!("расширение Claude Desktop: версия {version}"));
    }
    lines.extend(mcp::status());
    let server = "MCP-сервер: bormo mcp - из этого пакета, uvx bormotograf@latest - последняя \
                  версия; зарегистрировать в агентах - bormo agents --install-mcp";
    lines.push(server.into());
    lines
}

/// Обновить подключённое.
fn update(entry: &Entry, packaged: Option<&Packaged>) -> Vec<String> {
    let (mut lines, mut is_updated) = skill::update(packaged);
    if let Some(plugin) = scan::claude_plugin()
        && let Some(claude) = programs::which("claude")
    {
        let catalog = plugin.id.split_once('@').map_or("", |(_, catalog)| catalog);
        let catalog = Some(catalog).filter(|name| !name.is_empty());
        let catalog = catalog.unwrap_or("bormotograf");
        let marketplace = ["plugin", "marketplace", "update", catalog];
        let _ = programs::run(&programs::line(&claude, &marketplace), REFRESH);
        lines.push(refreshed(
            "плагин Claude Code",
            &programs::line(&claude, &["plugin", "update", &plugin.id]),
        ));
        is_updated = true;
    }
    if scan::gemini_extension().is_some() {
        let title = "расширение Gemini CLI";
        let args = ["extensions", "update", NAME];
        lines.push(match programs::which("gemini") {
            Some(gemini) => refreshed(title, &programs::line(&gemini, &args)),
            None => format!("{title}: обновить - gemini {}", args.join(" ")),
        });
        is_updated = true;
    }
    let current = packaged.map_or(&entry.version, |packaged| &packaged.version);
    if let Some(desktop) = scan::desktop_extension()
        && Version::parse(&desktop) < Version::parse(current)
    {
        lines.push(format!(
            "расширение Claude Desktop {desktop}: скачайте новое {EXTENSION} и откройте его"
        ));
    }
    if is_updated {
        lines.push("агент подхватит новый скилл и MCP-сервер в новой сессии".into());
    }
    if lines.is_empty() {
        lines.push("к агентам ничего не подключено, обновлять нечего".into());
    }
    lines
}

/// Обновить title командой самого агента: строка итога.
fn refreshed(title: &str, line: &[String]) -> String {
    match programs::run(line, REFRESH) {
        Ok(()) => format!("{title}: обновлён"),
        Err(reason) => format!(
            "{title}: не обновился ({reason}), обновить вручную: {}",
            line.join(" ")
        ),
    }
}

/// Сохранить файл в backups/ каталога bormo под именем name-ВРЕМЯ: у каждой копии имя своё (#273).
fn backup(file: &Path, name: &str) -> std::io::Result<PathBuf> {
    let folder = models::home().join("backups");
    std::fs::create_dir_all(&folder)?;
    let extension = file.extension().unwrap_or_default().to_string_lossy();
    let name = format!("{name}-{}", clock::compact(now()));
    let numbered = (2..).map(|number| format!("{name}-{number}.{extension}"));
    let mut places = std::iter::once(format!("{name}.{extension}"))
        .chain(numbered)
        .map(|name| folder.join(name));
    let place = places.find(|place| !place.exists()).unwrap_or(folder);
    std::fs::copy(file, &place)?;
    Ok(place)
}
