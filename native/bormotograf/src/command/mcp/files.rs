//! Файлы, которые называет агент: пути, новые файлы и начало длинной расшифровки.

use std::path::{Path, PathBuf};

use crate::{disk, personal};

pub const SOUND: [&str; 5] = [".wav", ".ogg", ".opus", ".mp3", ".m4a"];
pub const TEXT: [&str; 2] = [".txt", ".md"];
/// Начало расшифровки в ответе: часовой созвон в ответ инструмента не помещается (#71).
const PREVIEW_LINES: usize = 40;
const PREVIEW_CHARS: usize = 4000;

pub fn named(path: &str) -> PathBuf {
    disk::resolved(&personal::from_home(path))
}

pub fn has_kind(path: &Path, kinds: &[&str]) -> bool {
    let kind = path
        .extension()
        .map(|kind| kind.to_string_lossy().to_lowercase());
    kind.is_some_and(|kind| kinds.iter().any(|known| known[1..] == kind))
}

/// Файл для записи по просьбе агента: только нужные расширения и только новый (#46). Текст
/// расшифровок и звонка может просить агента записать что-то поверх чужого файла.
pub fn new(path: &str, kinds: &[&str]) -> Result<PathBuf, String> {
    let path = named(path);
    if !has_kind(&path, kinds) {
        return Err(format!("out: расширение {}", kinds.join(", ")));
    }
    if path.exists() {
        return Err(format!(
            "{} уже есть - выбрать другое имя, файлы bormo не перезаписывает",
            path.display()
        ));
    }
    Ok(path)
}

/// Ответ о расшифровке в файле target: короткая - целиком, длинная - начало и число строк.
pub fn preview(text: &str, target: &Path) -> String {
    let saved = format!("# сохранено в {}", target.display());
    if text.is_empty() {
        return format!("речи не найдено\n\n{saved}");
    }
    let lines: Vec<&str> = text.lines().collect();
    let mut size = 0;
    let fits = |(index, line): &(usize, &&str)| {
        size += line.chars().count() + 1;
        *index == 0 || (*index < PREVIEW_LINES && size <= PREVIEW_CHARS)
    };
    let shown = lines.iter().enumerate().take_while(fits).count();
    if shown == lines.len() {
        return format!("{text}\n\n{saved}");
    }
    format!(
        "{saved}: строк - {}, ниже первые {shown}, целиком - в файле\n\n{}\n...",
        lines.len(),
        lines[..shown].join("\n")
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disk::tests::temp_dir;

    #[test]
    fn only_new_files_of_known_kinds() {
        let folder = temp_dir("mcp-files");
        let path = |name: &str| folder.join(name).display().to_string();
        std::fs::write(path("заметки.txt"), "важное").unwrap();
        for (name, reason) in [
            ("заметки.txt", "уже есть"),
            (".bashrc", "расширение .txt, .md"),
            ("run.sh", "расширение .txt, .md"),
        ] {
            let refused = new(&path(name), &TEXT).unwrap_err();
            assert!(refused.contains(reason), "{refused}");
        }
        assert!(new(&path("звонок.MD"), &TEXT).is_ok());
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn long_transcript_shown_from_start() {
        let target = Path::new("x.txt");
        assert_eq!(
            preview("", target),
            "речи не найдено\n\n# сохранено в x.txt"
        );
        assert_eq!(preview("да\nнет", target), "да\nнет\n\n# сохранено в x.txt");
        let lines = |count: usize, line: &str| vec![line; count].join("\n");
        let shown = preview(&lines(500, "фраза"), target);
        let start =
            "# сохранено в x.txt: строк - 500, ниже первые 40, целиком - в файле\n\nфраза\n";
        assert!(
            shown.starts_with(start) && shown.ends_with("фраза\n..."),
            "{shown}"
        );
        let shown = preview(&lines(3, &"я".repeat(3000)), target);
        assert!(shown.contains("строк - 3, ниже первые 1,"));
        let whole = "я".repeat(9000);
        assert!(preview(&whole, target).starts_with(&whole));
    }
}
