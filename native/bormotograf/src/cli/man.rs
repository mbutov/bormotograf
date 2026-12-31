//! Страница руководства bormo(1) и `bormo man` (#171).
//!
//! В Linux и macOS bormo кладёт страницу в share/man рядом со своим каталогом программ
//! (uv tool: ~/.local/bin -> ~/.local/share/man/man1), и `man bormo` находит её без настроек:
//! man ищет страницы рядом с каталогами PATH. Страницу другой версии переписывает любая команда.

use std::io::IsTerminal;
use std::path::{Path, PathBuf};
use std::process::Command as Program;
use std::time::{SystemTime, UNIX_EPOCH};

use super::commands::{self, ENVIRONMENT, FILES, GROUPS};
use super::table::{Command, Count};

use super::{DOCS, ISSUES, SUMMARY, help};
use crate::disk::{self, Access};
use crate::terminal::{self, print};

const ABOUT: &str = "Бормотограф распознаёт и синтезирует русскую речь на этом компьютере: \
                     голосовой разговор с агентом, расшифровка звонков по ходу и по записи с \
                     разметкой по говорящим, озвучка текста. Звук и текст никуда не \
                     отправляются, модели скачиваются при первом запуске.";
const MARK: &str = ".\\\" bormo ";
const DAY_S: u64 = 24 * 3600;

/// `bormo man`: страница через man, с is_source - её исходник, без man (Windows) - текст.
pub fn show(version: &str, is_source: bool) -> Result<u8, String> {
    let page = render(version, &today());
    if is_source {
        print(&page);
        return Ok(0);
    }
    if !cfg!(unix) || !has_man() {
        print(&plain());
        return Ok(0);
    }
    if !std::io::stdout().is_terminal() {
        print(&page);
        return Ok(0);
    }
    let file = std::env::temp_dir().join(format!("bormo-{}.1", crate::random_hex(8)?));
    std::fs::write(&file, page).map_err(|e| format!("{}: {e}", file.display()))?;
    let status = Program::new("man").arg(&file).status();
    let _ = std::fs::remove_file(&file);
    let status = status.map_err(|e| format!("man: {e}"))?;
    Ok(status
        .code()
        .and_then(|code| u8::try_from(code).ok())
        .unwrap_or(1))
}

/// Положить страницу рядом с программой bormo или обновить; не вышло - команде это не мешает.
pub fn refresh(program: &Path, version: &str) {
    if let Some(place) = place(program) {
        let _ = install(&place, version);
    }
}

/// Куда класть страницу; None - Windows или запустили не программой bormo.
fn place(program: &Path) -> Option<PathBuf> {
    let is_bormo = program.file_name().is_some_and(|name| name == "bormo");
    if !cfg!(unix) || !is_bormo || !program.is_file() {
        return None;
    }
    let program = std::path::absolute(program).ok()?;
    let folder = program.parent()?;
    if folder.file_name()? != "bin" {
        return None; // распакованный архив: каталог рядом - чужой
    }
    let root = folder.parent()?;
    Some(root.join("share/man/man1/bormo.1"))
}

fn install(place: &Path, version: &str) -> std::io::Result<()> {
    let current = std::fs::read_to_string(place).unwrap_or_default();
    if installed_version(&current) == Some(version) {
        return Ok(());
    }
    if let Some(folder) = place.parent() {
        std::fs::create_dir_all(folder)?;
    }
    disk::write_whole(place, &render(version, &today()), Access::Common)
}

/// Какая версия bormo создала страницу.
fn installed_version(page: &str) -> Option<&str> {
    let (version, _) = page.strip_prefix(MARK)?.split_once(':')?;
    Some(version)
}

fn has_man() -> bool {
    let folders = std::env::var_os("PATH").unwrap_or_default();
    std::env::split_paths(&folders).any(|folder| folder.join("man").is_file())
}

/// Вся справка текстом.
fn plain() -> String {
    let width = help::width(terminal::columns());
    let mut text = help::general(width);
    for command in commands::all() {
        text += "\n\n";
        text += &help::command(command, width);
    }
    text
}

/// Страница bormo(1) в roff.
fn render(version: &str, date: &str) -> String {
    let mut out = vec![
        format!("{MARK}{version}: создано bormo man, не править"),
        format!(
            ".TH BORMO 1 {date} \"bormo {}\" \"Команды пользователя\"",
            roff(version)
        ),
    ];
    // без переносов по слогам (ключи, имена моделей) и без растяжки пробелов: HY и AD - для
    // groff, он ставит выравнивание заново в каждом абзаце
    push(&mut out, &[".nr HY 0", ".nh", ".ds AD l", ".ad l"]);
    push(&mut out, &[".SH ИМЯ"]);
    out.push(format!("bormo \\- {}", roff(SUMMARY)));
    push(&mut out, &[".SH ОБЗОР", ".B bormo", ".I КОМАНДА"]);
    push(&mut out, &["[\\fIключи\\fR]", ".SH ОПИСАНИЕ"]);
    out.extend([roff(ABOUT), ".PP".into(), roff("Команды по группам:")]);
    for (group, commands) in GROUPS {
        let names: Vec<&str> = commands.iter().map(|command| command.name).collect();
        out.extend([".TP".into(), roff(group), roff(&names.join(", "))]);
    }
    push(&mut out, &[".SH КОМАНДЫ"]);
    for command in commands::all() {
        section(&mut out, command);
    }
    for (title, rows, font) in [("ОКРУЖЕНИЕ", ENVIRONMENT, 'B'), ("ФАЙЛЫ", FILES, 'I')]
    {
        out.push(format!(".SH {title}"));
        for (name, text) in rows {
            let name = format!("\\f{font}{}\\fR", roff(name));
            out.extend([".TP".into(), name, roff(text)]);
        }
    }
    push(&mut out, &[".SH ОШИБКИ"]);
    out.push(roff(&format!(
        "Сообщить об ошибке или предложить улучшение: bormo report, {ISSUES}"
    )));
    push(&mut out, &[".SH СМОТРИТЕ ТАКЖЕ"]);
    out.push(roff(&format!("Документация: {DOCS}")));
    out.join("\n") + "\n"
}

fn push(out: &mut Vec<String>, lines: &[&str]) {
    out.extend(lines.iter().map(|line| line.to_string()));
}

/// Раздел команды: строка запуска, описание, ключи, примеры.
fn section(out: &mut Vec<String>, command: &Command) {
    let name = command.name;
    let usage = roff(&help::usage_line(command));
    out.extend([
        format!(".SS {name}"),
        roff(command.summary),
        ".PP".into(),
        format!("\\fBbormo {name}\\fR {usage}"),
        ".PP".into(),
        roff(command.description),
    ]);
    for arg in command.args.iter().filter(|arg| !arg.is_hidden) {
        let head = if arg.long.is_none() {
            format!("\\fI{}\\fR", roff(&arg.metavar.concat()))
        } else {
            let names: Vec<String> = arg
                .names()
                .map(|name| format!("\\fB{}\\fR", roff(name)))
                .collect();
            let names = names.join(", ");
            match arg.count {
                Count::No => names,
                _ => format!("{names} \\fI{}\\fR", roff(&arg.placeholder())),
            }
        };
        out.extend([".TP".into(), head, roff(arg.help)]);
    }
    push(out, &[".PP", "Примеры:", ".RS", ".nf"]);
    out.extend(help::examples(command, "").lines().map(roff));
    push(out, &[".fi", ".RE", ".PP"]);
    out.push(roff(&format!("Подробнее: {DOCS}#{}", command.anchor)));
}

/// Текст для roff: обратная косая, дефисы ASCII (а не типографские), точка в начале строки.
fn roff(text: &str) -> String {
    let text = text.replace('\\', "\\e").replace('-', "\\-");
    if text.starts_with(['.', '\'']) {
        format!("\\&{text}")
    } else {
        text
    }
}

/// Сегодня по всемирному времени: ГГГГ-ММ-ДД.
fn today() -> String {
    let now = SystemTime::now().duration_since(UNIX_EPOCH);
    date(now.unwrap_or_default().as_secs() / DAY_S)
}

/// Дата по числу дней с 1970-01-01 (алгоритм civil_from_days Говарда Хиннанта).
fn date(days: u64) -> String {
    const ERA_DAYS: u64 = 146_097;
    const BEFORE_1970: u64 = 719_468;
    let days = days + BEFORE_1970;
    let (era, day) = (days / ERA_DAYS, days % ERA_DAYS);
    let year = (day - day / 1460 + day / 36_524 - day / 146_096) / 365;
    let day = day - (365 * year + year / 4 - year / 100);
    // год начинается с марта
    let month = (5 * day + 2) / 153;
    let day = day - (153 * month + 2) / 5 + 1;
    let (month, next) = if month < 10 {
        (month + 3, 0)
    } else {
        (month - 9, 1)
    };
    format!("{:04}-{month:02}-{day:02}", era * 400 + year + next)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dates() {
        assert_eq!(date(0), "1970-01-01");
        assert_eq!(date(11_016), "2000-02-29");
        assert_eq!(date(20_817), "2026-12-30");
        assert_eq!(date(20_819), "2027-01-01");
    }

    #[test]
    fn page() {
        let page = render("1.2.3", "2026-12-30");
        assert_eq!(installed_version(&page), Some("1.2.3"));
        assert!(page.contains("\\-\\-mute\\-mic"));
        let known = [
            ".TH", ".SH", ".SS", ".PP", ".TP", ".RS", ".RE", ".nf", ".fi", ".B", ".I", ".nh",
            ".ad", ".ds", ".nr",
        ];
        for line in page.lines().skip(1).filter(|l| l.starts_with(['.', '\''])) {
            assert!(
                known.iter().any(|macros| line.starts_with(macros)),
                "{line}"
            );
        }
    }

    #[cfg(unix)]
    #[test]
    fn only_other_version_rewritten() {
        let folder = disk::tests::temp_dir("man");
        let place = folder.join("share/man/man1/bormo.1");
        install(&place, "1.0.0").unwrap();
        std::fs::write(&place, format!("{MARK}1.0.0: своё")).unwrap();
        install(&place, "1.0.0").unwrap();
        let page = std::fs::read_to_string(&place).unwrap();
        assert!(page.ends_with("своё"));
        install(&place, "1.1.0").unwrap();
        let page = std::fs::read_to_string(&place).unwrap();
        assert_eq!(installed_version(&page), Some("1.1.0"));
        let left = std::fs::read_dir(place.parent().unwrap()).unwrap().count();
        assert_eq!(left, 1);
    }

    #[cfg(unix)]
    #[test]
    fn place_next_to_program() {
        let folder = disk::tests::temp_dir("man-place");
        let program = folder.join("bin/bormo");
        assert_eq!(place(&program), None);
        std::fs::create_dir_all(folder.join("bin")).unwrap();
        std::fs::write(&program, "").unwrap();
        assert_eq!(place(&program), Some(folder.join("share/man/man1/bormo.1")));
        let other = folder.join("bin/python");
        std::fs::write(&other, "").unwrap();
        assert_eq!(place(&other), None);
        let unpacked = folder.join("bormo");
        std::fs::write(&unpacked, "").unwrap();
        assert_eq!(place(&unpacked), None);
    }
}
