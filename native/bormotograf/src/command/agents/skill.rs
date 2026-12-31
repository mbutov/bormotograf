//! Скилл bormo у агентов: поставить, обновить, показать (#168, #175).
//!
//! Скилл лежит в самом пакете (skill/SKILL.md, в репозитории - skills/bormo), а у программы без
//! Python - в ней самой (#237): у каждой версии bormo свой, ровно под её ключи. Копии ищутся в общих каталогах скиллов; каталоги внутри проектов ведут
//! сами проекты.
//!
//! Копия старше заменяется той, что в пакете. Прежняя сохраняется, только если её правили: она не
//! совпадает со скиллом ни одного выпуска (released-skills.txt, #228). Более новые копии и чужой
//! скилл с тем же именем не трогаются.

use std::collections::BTreeSet;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use sha2::Digest;

use super::{NAME, backup, scan};
use crate::disk::{self, Access};
use crate::entry::Entry;
use crate::personal::{home, short_path};
use crate::programs;
use crate::version::Version;

const FILE: &str = "SKILL.md";
const OWN: &str = include_str!("../../../../../skills/bormo/SKILL.md");
const OWN_RELEASED: &str = include_str!("../../../../../src/bormotograf/released-skills.txt");
const RESTART: &str = "агент подхватит скилл в новой сессии; дальше его обновляет bormo update";

/// Скилл этой версии bormo.
pub struct Packaged {
    pub text: String,
    pub version: String,
    /// Отпечатки SHA-256 скиллов всех выпусков.
    released: BTreeSet<String>,
}

/// Копия скилла у агента.
#[derive(Deserialize, Serialize)]
pub struct Installed {
    /// Каталог, как он назван.
    folder: PathBuf,
    /// Сам файл, без ссылок.
    file: PathBuf,
    version: Option<String>,
}

/// Чем кончилась замена копии.
struct Outcome {
    line: String,
    is_updated: bool,
}

impl Packaged {
    /// Скилл этого bormo.
    pub fn of(entry: &Entry) -> Option<Self> {
        match &entry.python {
            Some(python) => Self::load(&python.package),
            None => Some(Self::new(OWN.into(), OWN_RELEASED)),
        }
    }

    /// Из каталога пакета bormotograf, а в исходниках - из skills/bormo.
    pub fn load(package: &Path) -> Option<Self> {
        let inside = package.join("skill").join(FILE);
        let source = || {
            let root = package.parent()?.parent()?;
            Some(root.join("skills").join(NAME).join(FILE))
        };
        let read = |path: PathBuf| std::fs::read_to_string(path).ok();
        let text = read(inside).or_else(|| read(source()?))?;
        let list = package.join("released-skills.txt");
        Some(Self::new(
            text,
            &std::fs::read_to_string(list).unwrap_or_default(),
        ))
    }

    /// released - released-skills.txt: "ВЕРСИЯ ОТПЕЧАТОК" строками.
    fn new(text: String, released: &str) -> Self {
        let lines = released.lines().filter(|line| !line.starts_with('#'));
        let digests = lines.filter_map(|line| Some(line.split_whitespace().nth(1)?.to_owned()));
        Self {
            version: version(&text).unwrap_or("?").to_owned(),
            text,
            released: digests.collect(),
        }
    }

    /// Копию правили или поставили не из выпуска.
    pub fn is_edited(&self, file: &Path) -> bool {
        let digest = std::fs::read(file).map(|text| {
            let digest = sha2::Sha256::digest(text);
            digest.iter().map(|byte| format!("{byte:02x}")).collect()
        });
        digest.map_or(true, |digest: String| !self.released.contains(&digest))
    }

    /// Обновить копию, если она старше.
    fn refresh(&self, copy: &Installed) -> Outcome {
        let is_current = parsed(copy.version.as_deref()) >= Version::parse(&self.version);
        if is_current && let Some(version) = &copy.version {
            let place = short_path(&copy.folder);
            return Outcome {
                line: format!("скилл {place}: версия {version}, обновлять не нужно"),
                is_updated: false,
            };
        }
        let line = copy.replace(&self.text, &self.version, self.is_edited(&copy.file));
        Outcome {
            is_updated: line.is_ok(),
            line: line.unwrap_or_else(|failure| failure),
        }
    }
}

impl Installed {
    /// Копия в каталоге скиллов skills; None - скилла bormo там нет.
    fn at(skills: &Path) -> Option<Self> {
        let folder = skills.join(NAME);
        let text = std::fs::read_to_string(folder.join(FILE)).ok()?;
        is_ours(&text).then(|| Self {
            file: disk::resolved(&folder.join(FILE)),
            version: version(&text).map(str::to_owned),
            folder,
        })
    }

    /// Скилл, который разрабатывают: версия .dev или копия лежит в git-репозитории ниже домашнего
    /// каталога: сам домашний каталог бывает репозиторием настроек.
    fn is_development(&self) -> bool {
        let version = self.version.as_deref().unwrap_or_default();
        let home = disk::resolved(&home());
        let folders = self.file.ancestors().skip(1);
        let mut inner = folders.take_while(|folder| **folder != home);
        version.contains("dev") || inner.any(|folder| folder.join(".git").exists())
    }

    /// Заменить текстом версии version; is_edited - прежний сохранить. Строка итога.
    pub fn replace(&self, text: &str, version: &str, is_edited: bool) -> Result<String, String> {
        let place = short_path(&self.folder);
        let known = self.version.as_deref();
        let failed = |e: std::io::Error| {
            let reason = disk::reason(&self.file, &e);
            format!("скилл {place}: не обновлён: {reason}")
        };
        let name = format!("SKILL-{}", known.unwrap_or("unknown"));
        let saved = is_edited.then(|| backup(&self.file, &name)).transpose();
        let saved = saved.map_err(failed)?;
        disk::write_whole(&self.file, text, Access::Same).map_err(failed)?;
        let line = format!("скилл {place}: {} -> {version}", known.unwrap_or("?"));
        Ok(match saved {
            None => line,
            Some(saved) => format!(
                "{line}; прежний не совпадает со скиллом выпусков bormo (правили?) - сохранён, \
                 чтобы не потерять правки: {}",
                short_path(&saved)
            ),
        })
    }

    /// Строка, когда заменить нечем: в пакете версии target скилла нет.
    pub fn left(&self, target: &str) -> String {
        format!(
            "скилл {}: версия {} новее bormo {target}, а в его пакете скилла нет - вернуть \
             версию: bormo update",
            short_path(&self.folder),
            self.version.as_deref().unwrap_or("?")
        )
    }
}

/// Заголовок скилла: до второй черты.
fn head(text: &str) -> &str {
    text.split("\n---").next().unwrap_or_default()
}

/// Скилл bormo, а не чужой в каталоге с тем же именем.
fn is_ours(text: &str) -> bool {
    let mut names = head(text).lines().filter_map(|x| x.strip_prefix("name:"));
    names
        .next()
        .is_some_and(|x| x.trim().trim_matches('"') == NAME)
}

/// metadata.version скилла.
fn version(text: &str) -> Option<&str> {
    let mut lines = head(text).lines();
    if lines.next()?.trim() != "---" {
        return None;
    }
    let version = lines.find_map(|line| line.trim().strip_prefix("version:"))?;
    let version = version.trim().trim_matches('"');
    version
        .starts_with(|c: char| c.is_ascii_digit())
        .then_some(version)
}

fn parsed(version: Option<&str>) -> Option<Version> {
    version.and_then(Version::parse)
}

/// Каталог настроек Claude Code; его может не быть.
pub fn claude_folder() -> PathBuf {
    programs::folder("CLAUDE_CONFIG_DIR").unwrap_or_else(|| home().join(".claude"))
}

/// Каталог настроек Codex.
pub fn codex_folder() -> PathBuf {
    programs::folder("CODEX_HOME").unwrap_or_else(|| home().join(".codex"))
}

/// Общий каталог скиллов: его читают Codex, OpenCode и другие агенты.
pub fn shared_skills() -> PathBuf {
    home().join(".agents").join("skills")
}

/// Скилл bormo стоит хотя бы в одном из каталогов скиллов.
pub fn is_in(skills: &[PathBuf]) -> bool {
    skills.iter().any(|skills| Installed::at(skills).is_some())
}

/// Копии скилла bormo в общих каталогах скиллов; одна и та же по ссылкам - один раз.
pub fn copies() -> Vec<Installed> {
    let usual = [
        ".agents",
        ".claude",
        ".config/opencode",
        ".codex",
        ".cursor",
        ".gemini",
        ".config/goose",
        ".kiro",
    ];
    let usual = usual.map(|folder| home().join(folder));
    let named = ["CLAUDE_CONFIG_DIR", "CODEX_HOME"].map(programs::folder);
    let folders = usual.into_iter().chain(named.into_iter().flatten());
    let mut seen = BTreeSet::new();
    folders
        .filter_map(|folder| Installed::at(&folder.join("skills")))
        .filter(|copy| seen.insert(copy.file.clone()))
        .collect()
}

/// Копии новее версии target, кроме разработки, и правили ли каждую: их заменяет откат
/// `bormo update ВЕРСИЯ` (#176).
pub fn newer(target: &str, packaged: Option<&Packaged>) -> Vec<(Installed, bool)> {
    let is_newer = |copy: &Installed| parsed(copy.version.as_deref()) > Version::parse(target);
    let found = copies()
        .into_iter()
        .filter(|copy| is_newer(copy) && !copy.is_development());
    let is_edited =
        |copy: &Installed| packaged.is_none_or(|packaged| packaged.is_edited(&copy.file));
    found
        .map(|copy| {
            let is_edited = is_edited(&copy);
            (copy, is_edited)
        })
        .collect()
}

/// Что стоит, строками; packaged - скилл этой версии.
pub fn status(packaged: Option<&Packaged>) -> Vec<String> {
    let copies = copies();
    if copies.is_empty() {
        let absent = "скилл bormo в общих каталогах скиллов: нет, поставить - bormo agents \
                      --install-skill";
        return vec![absent.into()];
    }
    let current = packaged.and_then(|packaged| Version::parse(&packaged.version));
    let line = |copy: &Installed| {
        let version = copy.version.as_deref();
        let real = copy.file.parent().unwrap_or(&copy.file);
        let link = match real == disk::resolved(&copy.folder) {
            true => String::new(),
            false => format!(" -> {}", short_path(real)),
        };
        let old = match parsed(version) < current {
            true => " (старше этой версии)",
            false => "",
        };
        let folder = short_path(&copy.folder);
        format!(
            "скилл: {folder}{link}, версия {}{old}",
            version.unwrap_or("?")
        )
    };
    copies.iter().map(line).collect()
}

/// Обновить копии: строки итога и обновлена ли хоть одна.
pub fn update(packaged: Option<&Packaged>) -> (Vec<String>, bool) {
    let copies = copies();
    let Some(packaged) = packaged else {
        let absent = |copy: &Installed| {
            let place = short_path(&copy.folder);
            format!("скилл {place}: копии скилла в пакете нет, не обновлён")
        };
        return (copies.iter().map(absent).collect(), false);
    };
    let outcomes: Vec<Outcome> = copies.iter().map(|copy| packaged.refresh(copy)).collect();
    let is_updated = outcomes.iter().any(|outcome| outcome.is_updated);
    (
        outcomes.into_iter().map(|outcome| outcome.line).collect(),
        is_updated,
    )
}

/// Поставить скилл агентам: в общий каталог и в каталог Claude Code, если он здесь есть.
pub fn install(packaged: Option<&Packaged>) -> Vec<String> {
    let Some(packaged) = packaged else {
        return vec!["копии скилла в пакете нет: поставить нечего".into()];
    };
    let shared = shared_skills();
    let mut lines = Vec::new();
    let mut is_changed = false;
    let mut put = |skills: &Path, reader: &str| {
        let outcome = packaged.put(skills, reader);
        is_changed |= outcome.is_updated;
        lines.push(outcome.line);
    };
    put(&shared, "общий каталог: Codex, OpenCode и другие агенты");
    let claude = claude_folder();
    let skills = claude.join("skills");
    let has_claude = claude.is_dir() || programs::which("claude").is_some();
    let is_shared = disk::resolved(&skills) == disk::resolved(&shared);
    if has_claude && !is_shared {
        match scan::claude_plugin() {
            None => put(&skills, "Claude Code"),
            Some(plugin) => lines.push(format!(
                "Claude Code: скилл даёт плагин {}, в {} не ставлю",
                plugin.id,
                short_path(&skills)
            )),
        }
    }
    if is_changed {
        lines.push(RESTART.into());
    }
    lines
}

impl Packaged {
    /// Поставить в каталог скиллов skills, который читает reader.
    fn put(&self, skills: &Path, reader: &str) -> Outcome {
        if let Some(copy) = Installed::at(skills) {
            return self.refresh(&copy);
        }
        let folder = skills.join(NAME);
        let place = short_path(&folder);
        let left = |line| Outcome {
            line,
            is_updated: false,
        };
        if folder.join(FILE).is_file() {
            return left(format!(
                "{place}: там другой скилл с именем {NAME}, не трогаю"
            ));
        }
        if folder.exists() {
            return left(format!(
                "{place}: каталог уже есть, но скилла bormo в нём нет - не трогаю"
            ));
        }
        let created = std::fs::create_dir_all(&folder);
        let file = folder.join(FILE);
        let written = created.and_then(|()| disk::write_whole(&file, &self.text, Access::Common));
        match written {
            Ok(()) => Outcome {
                line: format!(
                    "скилл поставлен: {place} ({reader}), версия {}",
                    self.version
                ),
                is_updated: true,
            },
            Err(e) => left(format!(
                "{place}: не поставлен: {}",
                disk::reason(&file, &e)
            )),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;

    fn text(name: &str, version: &str, body: &str) -> String {
        format!(
            "---\nname: {name}\ndescription: тест\nmetadata:\n  version: \"{version}\"\n---\n\n\
             version: 9.9.9\n{body}\n"
        )
    }

    #[test]
    fn own_skill_is_as_released() {
        let own = Packaged::new(OWN.into(), OWN_RELEASED);
        assert!(!own.text.contains('\r') && !OWN_RELEASED.contains('\r'));
        assert!(Version::parse(&own.version).is_some());
        assert!(own.released.len() > 1);
    }

    #[test]
    fn version_and_name_from_head() {
        assert_eq!(version(&text("bormo", "0.10.0", "")), Some("0.10.0"));
        assert_eq!(
            version("---\nversion: 0.15.0.dev0\n---\n"),
            Some("0.15.0.dev0")
        );
        assert_eq!(version("---\nname: bormo\n---\nversion: 1.0.0\n"), None);
        assert_eq!(version("version: 1.0.0\n"), None);
        assert!(is_ours(&text("bormo", "1.0.0", "")));
        assert!(is_ours("---\r\nname: \"bormo\"\r\n---\r\n"));
        assert!(!is_ours(&text("другой", "1.0.0", "name: bormo")));
    }

    /// Копию выпуска хранить незачем, а правленую - обязательно (#228).
    #[test]
    fn only_edited_copy_is_kept() {
        let package = temp_dir("skill");
        let released = text("bormo", "0.10.0", "выпуск");
        std::fs::create_dir(package.join("skill")).unwrap();
        std::fs::create_dir(package.join("commands")).unwrap();
        std::fs::write(
            package.join("skill").join(FILE),
            text("bormo", "0.13.0", "новый"),
        )
        .unwrap();
        let digest = crate::fetch::Hash::of(released.as_bytes());
        let list = format!("# выпуски\n0.10.0 {}\n", digest.text());
        std::fs::write(package.join("released-skills.txt"), list).unwrap();
        let packaged = Packaged::load(&package).unwrap();
        assert_eq!(packaged.version, "0.13.0");
        let file = package.join(FILE);
        std::fs::write(&file, &released).unwrap();
        assert!(!packaged.is_edited(&file));
        std::fs::write(&file, released + "правка").unwrap();
        assert!(packaged.is_edited(&file));
        assert!(packaged.is_edited(&package.join("нет")));
        std::fs::remove_dir_all(package).unwrap();
    }
}
