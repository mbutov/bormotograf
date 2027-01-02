//! MCP-сервер bormo в настройках агентов: `bormo agents --install-mcp [АГЕНТ ...]` (#179).
//!
//! Регистрируется `bormo mcp` с полным путём к bormo: приложения (Claude Desktop, Cursor, VS Code)
//! запускаются не из терминала и PATH его не видят. Где у агента есть своя команда - ею, а у Claude
//! Desktop и Cursor - правкой их JSON (settings.rs).
//!
//! Уже зарегистрирован или bormo даёт плагин или расширение - не трогать. Без названий агентов - во
//! все найденные, кроме тех, где уже стоит скилл bormo: два описания одного и того же агенту ни к
//! чему. Названный агент получает MCP и при скилле.

use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::json;

use super::{NAME, scan, settings, skill};
use crate::command::update::manager;
use crate::personal::home;
use crate::programs;

const REGISTER: Duration = Duration::from_secs(60);

#[derive(Clone, Copy, PartialEq)]
enum Agent {
    ClaudeCode,
    Codex,
    Gemini,
    OpenCode,
    VsCode,
    ClaudeDesktop,
    Cursor,
}

/// Агенты: название в ключе команды и для пользователя.
const AGENTS: [(Agent, &str, &str); 7] = [
    (Agent::ClaudeCode, "claude-code", "Claude Code"),
    (Agent::Codex, "codex", "Codex"),
    (Agent::Gemini, "gemini", "Gemini CLI"),
    (Agent::OpenCode, "opencode", "OpenCode"),
    (Agent::VsCode, "vscode", "VS Code"),
    (Agent::ClaudeDesktop, "claude-desktop", "Claude Desktop"),
    (Agent::Cursor, "cursor", "Cursor"),
];

/// Названия агентов для ключа --install-mcp.
pub fn known() -> Vec<&'static str> {
    AGENTS.iter().map(|(_, name, _)| *name).collect()
}

impl Agent {
    /// Его команда.
    fn program(self) -> Option<PathBuf> {
        programs::which(match self {
            Self::ClaudeCode => "claude",
            Self::Codex => "codex",
            Self::Gemini => "gemini",
            Self::OpenCode => "opencode",
            Self::VsCode => "code",
            Self::ClaudeDesktop => return None,
            Self::Cursor => "cursor",
        })
    }

    fn is_here(self) -> bool {
        let folder = match self {
            Self::OpenCode => opencode_folder(),
            Self::Cursor => home().join(".cursor"),
            Self::ClaudeDesktop => scan::application("Claude"),
            _ => return self.program().is_some(),
        };
        folder.is_dir() || self.program().is_some()
    }

    fn is_registered(self) -> bool {
        let has = |path: &Path, section| settings::has(path, section, NAME);
        match self {
            Self::ClaudeCode => {
                let folder = programs::folder("CLAUDE_CONFIG_DIR").unwrap_or_else(home);
                has(&folder.join(".claude.json"), "mcpServers")
            }
            Self::Codex => {
                let config = skill::codex_folder().join("config.toml");
                let text = std::fs::read_to_string(config).unwrap_or_default();
                let section = format!("[mcp_servers.{NAME}]");
                text.lines().any(|line| line.starts_with(&section))
            }
            Self::Gemini => {
                let folder = home().join(".gemini");
                has(&folder.join("settings.json"), "mcpServers")
            }
            // bormo в разделе mcp, а не где угодно в файле (#208)
            Self::OpenCode => ["opencode.json", "opencode.jsonc"]
                .iter()
                .any(|name| has(&opencode_folder().join(name), "mcp")),
            Self::VsCode => {
                let folder = scan::application("Code").join("User");
                has(&folder.join("mcp.json"), "servers")
            }
            Self::ClaudeDesktop | Self::Cursor => has(&self.config(), "mcpServers"),
        }
    }

    /// Настройки, которые правит bormo, а не команда агента.
    fn config(self) -> PathBuf {
        match self {
            Self::ClaudeDesktop => scan::application("Claude").join("claude_desktop_config.json"),
            _ => home().join(".cursor").join("mcp.json"),
        }
    }

    /// Плагин или расширение, в котором bormo уже есть вместе с MCP-сервером.
    fn extension(self) -> Option<String> {
        match self {
            Self::ClaudeCode => scan::claude_plugin().map(|plugin| format!("плагин {}", plugin.id)),
            Self::Gemini => scan::gemini_extension().map(|_| "расширение bormo".into()),
            Self::ClaudeDesktop => {
                scan::desktop_extension().map(|_| "расширение Бормотограф".into())
            }
            _ => None,
        }
    }

    /// Стоит ли скилл bormo там, где его читает агент; у приложений скилла нет.
    fn has_skill(self) -> bool {
        let (shared, claude) = (
            skill::shared_skills(),
            skill::claude_folder().join("skills"),
        );
        skill::is_in(&match self {
            Self::ClaudeCode => vec![claude],
            Self::Codex => vec![shared, skill::codex_folder().join("skills")],
            Self::Gemini => vec![shared, home().join(".gemini").join("skills")],
            Self::OpenCode => vec![shared, opencode_folder().join("skills"), claude],
            _ => return false,
        })
    }

    /// Зарегистрировать bormo: строка итога без названия агента.
    fn register(self, bormo: &str) -> Result<String, String> {
        if matches!(self, Self::ClaudeDesktop | Self::Cursor) {
            let entry = json!({"command": bormo, "args": ["mcp"]});
            return settings::add(&self.config(), "mcpServers", NAME, entry);
        }
        let Some(program) = self.program() else {
            let snippet = json!({"mcp": {NAME: {"type": "local", "command": [bormo, "mcp"]}}});
            return Err(format!(
                "команды opencode нет, добавьте в opencode.json: {snippet}"
            ));
        };
        let described = json!({"name": NAME, "command": bormo, "args": ["mcp"]}).to_string();
        let args: &[&str] = match self {
            Self::ClaudeCode => &["mcp", "add", "--scope", "user", NAME, "--", bormo, "mcp"],
            Self::Codex => &["mcp", "add", NAME, "--", bormo, "mcp"],
            Self::Gemini => &["mcp", "add", "--scope", "user", NAME, bormo, "mcp"],
            Self::OpenCode => &["mcp", "add", "--global", NAME, "--", bormo, "mcp"],
            _ => &["--add-mcp", &described],
        };
        let line = programs::line(&program, args);
        match programs::run(&line, REGISTER) {
            Ok(()) => Ok("зарегистрирован".into()),
            Err(reason) => Err(format!(
                "не зарегистрирован ({reason}), вручную: {}",
                line.join(" ")
            )),
        }
    }
}

fn opencode_folder() -> PathBuf {
    home().join(".config").join("opencode")
}

/// Полный путь к bormo: тот, что запущен, или из PATH; иначе просто bormo.
fn program(started: &Path) -> String {
    let is_bormo = started.file_stem().is_some_and(|name| name == NAME);
    let found = is_bormo.then(|| manager::lasting(started));
    let found = found.or_else(|| programs::which(NAME));
    found.map_or(NAME.into(), |path| path.display().to_string())
}

/// MCP-сервер bormo по найденным агентам, строками.
pub fn status() -> Vec<String> {
    let here = AGENTS.iter().filter(|(agent, ..)| agent.is_here());
    let state = |agent: Agent| match agent.extension() {
        Some(extension) => format!("даёт {extension}"),
        None if agent.is_registered() => "есть".into(),
        None => "нет".into(),
    };
    here.map(|(agent, _, title)| format!("MCP в {title}: {}", state(*agent)))
        .collect()
}

/// Зарегистрировать bormo в названных агентах, а без названий - во всех найденных.
pub fn install(names: &[&str], started: &Path) -> Vec<String> {
    let bormo = program(started);
    let is_named = |name: &str| names.contains(&name);
    let mut lines = Vec::new();
    let mut is_changed = false;
    for &(agent, name, title) in AGENTS.iter() {
        if !names.is_empty() && !is_named(name) {
            continue;
        }
        let state = if !agent.is_here() {
            if names.is_empty() {
                continue;
            }
            format!("{title} здесь не найден")
        } else if let Some(extension) = agent.extension() {
            format!("bormo уже даёт {extension}")
        } else if agent.is_registered() {
            "уже зарегистрирован".into()
        } else if names.is_empty() && agent.has_skill() {
            format!(
                "уже есть скилл bormo, MCP не нужен; всё равно поставить - bormo agents \
                 --install-mcp {name}"
            )
        } else {
            let done = agent.register(&bormo);
            is_changed |= done.is_ok();
            done.unwrap_or_else(|failure| failure)
        };
        lines.push(format!("MCP в {title}: {state}"));
    }
    if lines.is_empty() {
        lines.push(format!(
            "агентов с MCP не нашёл; назвать самому - bormo agents --install-mcp {}",
            known().join("|")
        ));
    }
    if is_changed {
        lines.push(format!(
            "команда сервера: {bormo} mcp; агент увидит его в новой сессии или после перезапуска"
        ));
    }
    lines
}
