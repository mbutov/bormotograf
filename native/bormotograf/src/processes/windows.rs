//! Windows: перечень процессов - снимок ToolHelp, командная строка - NtQueryInformationProcess.
//!
//! Чужой процесс без прав администратора не открыть, и в перечень он не попадает.

use std::ffi::c_void;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};

use windows::Wdk::System::Threading::{NtQueryInformationProcess, ProcessCommandLineInformation};
use windows::Win32::Foundation::{HANDLE, HLOCAL, LocalFree, UNICODE_STRING};
use windows::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, PROCESSENTRY32W, Process32FirstW, Process32NextW, TH32CS_SNAPPROCESS,
};
use windows::Win32::System::Threading::{OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION};
use windows::Win32::UI::Shell::CommandLineToArgvW;
use windows::core::HSTRING;

use super::Process;

/// Командная строка Windows не длиннее 32767 знаков, перед ней - её описание.
const LINE_BYTES: usize = 2 * 32768 + size_of::<UNICODE_STRING>();

pub fn list() -> Result<Vec<Process>, String> {
    let own = entries().map_err(|e| format!("перечень процессов: {e}"))?;
    let own = own.into_iter().filter_map(|entry| {
        let name = &entry.szExeFile;
        let end = name.iter().position(|letter| *letter == 0);
        Some(Process {
            pid: entry.th32ProcessID,
            parent: entry.th32ParentProcessID,
            program: String::from_utf16_lossy(&name[..end.unwrap_or(name.len())]),
            words: words(&command_line(entry.th32ProcessID)?),
        })
    });
    Ok(own.collect())
}

fn entries() -> windows::core::Result<Vec<PROCESSENTRY32W>> {
    // SAFETY: снимок создан здесь же и принадлежит только OwnedHandle.
    let snapshot =
        unsafe { OwnedHandle::from_raw_handle(CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)?.0) };
    let snapshot = HANDLE(snapshot.as_raw_handle());
    let mut entry = PROCESSENTRY32W {
        dwSize: size_of::<PROCESSENTRY32W>() as u32,
        ..Default::default()
    };
    let mut found = Vec::new();
    // SAFETY: снимок жив до конца функции, entry - живая структура со своим размером.
    let mut next = unsafe { Process32FirstW(snapshot, &mut entry) };
    while next.is_ok() {
        found.push(entry);
        // SAFETY: как выше.
        next = unsafe { Process32NextW(snapshot, &mut entry) };
    }
    Ok(found)
}

/// Командная строка процесса; None - он чужой или уже вышел.
fn command_line(pid: u32) -> Option<String> {
    // u64 - ради выравнивания UNICODE_STRING в начале ответа
    let mut answer = vec![0u64; LINE_BYTES.div_ceil(8)];
    // SAFETY: описатель открыт здесь же и принадлежит только OwnedHandle; answer - живой буфер, его
    // размер передан; при успехе он начинается с UNICODE_STRING, чей текст лежит в нём же.
    unsafe {
        let process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid).ok()?;
        let process = OwnedHandle::from_raw_handle(process.0);
        let mut size = 0;
        NtQueryInformationProcess(
            HANDLE(process.as_raw_handle()),
            ProcessCommandLineInformation,
            answer.as_mut_ptr().cast::<c_void>(),
            size_of_val(answer.as_slice()) as u32,
            &mut size,
        )
        .ok()
        .ok()?;
        let line = &*answer.as_ptr().cast::<UNICODE_STRING>();
        let letters = std::slice::from_raw_parts(line.Buffer.0, usize::from(line.Length) / 2);
        Some(String::from_utf16_lossy(letters))
    }
}

/// Слова командной строки по правилам Windows.
fn words(line: &str) -> Vec<String> {
    if line.is_empty() {
        return Vec::new(); // CommandLineToArgvW вернула бы путь этого процесса
    }
    let mut count = 0;
    // SAFETY: строка с нулём в конце живёт до конца вызова; ответ - count строк, освобождается один
    // раз, после чтения.
    unsafe {
        let words = CommandLineToArgvW(&HSTRING::from(line), &mut count);
        if words.is_null() {
            return Vec::new();
        }
        let list = std::slice::from_raw_parts(words, usize::try_from(count).unwrap_or(0));
        let list = list
            .iter()
            .map(|word| String::from_utf16_lossy(word.as_wide()));
        let list = list.collect();
        LocalFree(Some(HLOCAL(words.cast())));
        list
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quoted_words() {
        let line = r#""C:\Program Files\bormo.exe" say "раз два" --speed 1"#;
        let expected = [
            r"C:\Program Files\bormo.exe",
            "say",
            "раз два",
            "--speed",
            "1",
        ];
        assert_eq!(words(line), expected);
        assert!(words("").is_empty());
    }

    #[test]
    fn system_process_is_not_own() {
        assert_eq!(command_line(4), None); // System
    }
}
