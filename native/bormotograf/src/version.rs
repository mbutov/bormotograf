//! Версии bormo: сравнение и выпуски на PyPI.

use std::collections::BTreeMap;
use std::time::Duration;

use serde_json::Value;

use crate::disk::Temporary;
use crate::fetch;

const YANKED: &str = "yanked";

/// X.Y.Z или X.Y.Z.devN: такая старше X.Y.Z.
#[derive(Clone, Copy, Debug, PartialEq, PartialOrd, Eq, Ord)]
pub struct Version {
    numbers: [u32; 3],
    is_release: bool,
}

impl Version {
    pub fn parse(text: &str) -> Option<Self> {
        let mut parts = text.splitn(4, '.');
        let mut number = || parts.next()?.parse().ok();
        let numbers = [number()?, number()?, number()?];
        let is_release = match parts.next() {
            None => true,
            Some(rest) if rest.starts_with("dev") => false,
            Some(_) => return None,
        };
        Some(Self {
            numbers,
            is_release,
        })
    }
}

/// Выпуски по порядку: версия и как она записана.
pub type Releases = BTreeMap<Version, String>;

/// Адрес, по которому PyPI отвечает о выпусках.
pub fn address() -> String {
    format!("{}/pypi/bormotograf/json", fetch::pypi())
}

/// Выпущенные версии; timeout - столько ждать очередного байта.
pub fn published(timeout: Duration) -> Result<Releases, String> {
    let folder = Temporary::new()?;
    let answer = folder.join("answer.json");
    fetch::from_web(&address(), &answer, None, timeout)?;
    let text = std::fs::read_to_string(&answer).map_err(|e| e.to_string())?;
    let answer: Value = serde_json::from_str(&text).map_err(|e| e.to_string())?;
    Ok(released(&answer))
}

/// Выпуски X.Y.Z из ответа PyPI, без отозванных.
fn released(answer: &Value) -> Releases {
    let releases = answer["releases"].as_object().into_iter().flatten();
    let released = releases.filter(|(_, files)| {
        let mut files = files.as_array().into_iter().flatten();
        files.any(|file| file[YANKED] != true)
    });
    let versions = released.filter_map(|(name, _)| Some((Version::parse(name)?, name.clone())));
    versions.filter(|(version, _)| version.is_release).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn releases_without_yanked() {
        let file = |yanked: bool| json!({"yanked": yanked});
        let answer = json!({"releases": {"0.9.0": [file(false)], "0.10.0": [file(true), file(false)],
            "0.11.0": [file(true)], "0.12.0": [], "0.13.0.dev1": [file(false)], "1.0rc1": [file(false)]}});
        let found: Vec<String> = released(&answer).into_values().collect();
        assert_eq!(found, ["0.9.0", "0.10.0"]);
        assert!(released(&json!({"releases": {}})).is_empty());
        assert!(released(&json!({})).is_empty());
    }

    #[test]
    fn versions_compared() {
        let version = |text| Version::parse(text).unwrap();
        assert!(version("0.10.0") > version("0.9.9"));
        assert!(version("0.3.0") > version("0.3.0.dev0"));
        assert!(version("0.3.0.dev0") > version("0.2.9"));
        assert_eq!(Version::parse("неизвестна"), None);
        assert_eq!(Version::parse("1.0"), None);
    }
}
