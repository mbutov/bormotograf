//! Что из bormo уже стоит у агентов: плагин Claude Code, расширения Gemini CLI и Claude Desktop.

use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use std::time::Duration;

use serde_json::Value;

use super::NAME;
use crate::personal::home;
use crate::programs;

/// claude запускается секунды, а не ответит за столько - считать, что плагина нет.
const LIST: Duration = Duration::from_secs(30);
/// Версия, которую не прочитать.
const UNKNOWN: &str = "?";

/// Плагин bormo в Claude Code.
pub struct Plugin {
    /// bormo или bormo@каталог.
    pub id: String,
    pub version: String,
}

/// Плагин bormo в Claude Code; claude спрашивается один раз.
pub fn claude_plugin() -> Option<&'static Plugin> {
    static FOUND: OnceLock<Option<Plugin>> = OnceLock::new();
    let ask = || {
        let claude = programs::which("claude")?;
        let list = programs::line(&claude, &["plugin", "list", "--json"]);
        plugin(&serde_json::from_str(&programs::answer(&list, LIST)?).ok()?)
    };
    FOUND.get_or_init(ask).as_ref()
}

fn plugin(list: &Value) -> Option<Plugin> {
    list.as_array()?.iter().find_map(|plugin| {
        let id = plugin["id"].as_str().or(plugin["name"].as_str())?;
        let (name, _) = id.split_once('@').unwrap_or((id, ""));
        (name == NAME).then(|| Plugin {
            id: id.to_owned(),
            version: version(plugin),
        })
    })
}

fn version(manifest: &Value) -> String {
    manifest["version"].as_str().unwrap_or(UNKNOWN).to_owned()
}

/// Версия расширения bormo в Gemini CLI.
pub fn gemini_extension() -> Option<String> {
    let folder = home().join(".gemini").join("extensions").join(NAME);
    let manifest = || manifest(&folder.join("gemini-extension.json"));
    folder
        .is_dir()
        .then(|| version(&manifest().unwrap_or_default()))
}

fn manifest(path: &Path) -> Option<Value> {
    serde_json::from_str(&std::fs::read_to_string(path).ok()?).ok()
}

/// Каталог настроек приложения name.
pub fn application(name: &str) -> PathBuf {
    if cfg!(target_os = "macos") {
        home()
            .join("Library")
            .join("Application Support")
            .join(name)
    } else if cfg!(windows) {
        let usual = || home().join("AppData").join("Roaming");
        programs::folder("APPDATA").unwrap_or_else(usual).join(name)
    } else {
        home().join(".config").join(name)
    }
}

/// Версия расширения Бормотограф в Claude Desktop.
pub fn desktop_extension() -> Option<String> {
    let extensions = std::fs::read_dir(application("Claude").join("Claude Extensions")).ok()?;
    let manifests = extensions
        .flatten()
        .filter_map(|folder| manifest(&folder.path().join("manifest.json")));
    let ours = |manifest: &Value| manifest["name"] == "bormotograf";
    manifests
        .filter(ours)
        .map(|manifest| version(&manifest))
        .next()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn plugin_among_others() {
        let list =
            json!([1, {"id": "bormotograf@x"}, {"id": "bormo@bormotograf", "version": "0.14.0"}]);
        let found = plugin(&list).unwrap();
        assert_eq!(
            (&*found.id, &*found.version),
            ("bormo@bormotograf", "0.14.0")
        );
        assert_eq!(plugin(&json!([{"name": "bormo"}])).unwrap().version, "?");
        assert!(plugin(&json!([{"id": "bormo2"}])).is_none());
        assert!(plugin(&json!({"error": 1})).is_none());
    }
}
