//! Обратная связь: `bormo report` (#166).
//!
//! Собирает отчёт для задачи об ошибке в один файл Markdown (content.rs) и печатает ссылку на форму
//! задачи на GitHub (form.rs). Сам ничего не отправляет: файл прикладывает пользователь. `--idea` -
//! форма улучшения, без отчёта. Поля формы агент заполняет за пользователя ключами.

mod content;
mod form;

use std::path::PathBuf;

use super::Options;
use crate::entry::Entry;
use crate::stream::now;
use crate::terminal::{self, print};
use crate::{clock, disk, models};
use form::Form;

pub fn run(entry: &Entry, options: Options) -> Result<(), String> {
    let field = |name| options.text(name).unwrap_or_default();
    if options.is_set("idea") {
        let fields = [
            ("title", field("title")),
            ("goal", field("goal")),
            ("now", field("now")),
            ("idea", field("proposal")),
        ];
        let form = form::filled("enhancement", &fields);
        print(&format!("улучшение - форма задачи: {}\n", form.url));
        if fields[1..].iter().all(|(_, text)| text.is_empty()) {
            print("опишите, что хотите сделать, как это делается сейчас и что мешает\n");
        }
        finish(&form, options);
        return Ok(());
    }
    let path = written(entry, options.text("out"))?;
    let summary = content::summary(entry);
    let fields = [
        ("title", field("title")),
        ("what", field("what")),
        ("steps", field("steps")),
        ("environment", &summary),
    ];
    let form = form::filled("bug", &fields);
    print(&format!(
        "отчёт: {}\n\
         просмотрите его: текста фраз, звука и расшифровок там нет, но имена устройств бывают \
         личными\n\
         ошибка - форма задачи (приложите файл отчёта): {}\n",
        path.display(),
        form.url
    ));
    finish(&form, options);
    Ok(())
}

/// Собрать отчёт в файл: названный или в reports/ каталога bormo.
fn written(entry: &Entry, named: Option<&str>) -> Result<PathBuf, String> {
    let path = named.map_or_else(
        || {
            let name = format!("report-{}.md", clock::compact(now()));
            models::home().join("reports").join(name)
        },
        PathBuf::from,
    );
    let failed = |e: std::io::Error| {
        let reason = disk::reason(&path, &e);
        format!("не записать отчёт в {}: {reason}", path.display())
    };
    if let Some(folder) = path.parent().filter(|x| !x.as_os_str().is_empty()) {
        std::fs::create_dir_all(folder).map_err(failed)?;
    }
    std::fs::write(&path, content::build(entry)).map_err(failed)?;
    Ok(path)
}

/// Предупредить об обрезанных полях и открыть форму, если просили.
fn finish(form: &Form, options: Options) {
    if !form.cut.is_empty() {
        let cut = form.cut.join(", ");
        terminal::note(&format!(
            "не поместилось в адрес формы, обрезано: {cut} - допишите в форме"
        ));
    }
    if options.is_set("open") && !is_opened(&form.url) {
        terminal::note("браузер не открылся: откройте ссылку выше сами");
    }
}

/// Открыть адрес в браузере пользователя.
#[cfg(unix)]
fn is_opened(url: &str) -> bool {
    use crate::{process, programs};
    use std::process::Stdio;
    use std::time::Duration;

    /// Ждать отказа; первый запуск браузера возвращается, только когда его закроют.
    const REFUSAL: Duration = Duration::from_secs(3);
    let opener = if cfg!(target_os = "macos") {
        Some(PathBuf::from("/usr/bin/open"))
    } else {
        programs::which("xdg-open")
    };
    let line = opener.map(|opener| programs::line(&opener, &[url]));
    let Some(mut command) = line.and_then(|line| process::command(&line).ok()) else {
        return false;
    };
    command
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    process::detach(&mut command);
    let started = command.spawn();
    let done = started.and_then(|mut opener| process::wait(&mut opener, REFUSAL));
    done.is_ok_and(|status| status.is_none_or(|status| status.success()))
}

#[cfg(windows)]
fn is_opened(url: &str) -> bool {
    use windows::Win32::UI::Shell::ShellExecuteW;
    use windows::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;
    use windows::core::{HSTRING, w};

    /// Меньшие ответы - коды ошибок.
    const SUCCESS: usize = 32;
    // SAFETY: строки живут до конца вызова, окна-владельца и каталога нет.
    let answer = unsafe {
        ShellExecuteW(
            None,
            w!("open"),
            &HSTRING::from(url),
            None,
            None,
            SW_SHOWNORMAL,
        )
    };
    answer.0 as usize > SUCCESS
}
