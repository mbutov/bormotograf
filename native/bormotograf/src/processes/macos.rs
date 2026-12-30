//! macOS: перечень процессов из libproc, командные строки - из sysctl (KERN_PROCARGS2).

use std::ptr;

use super::Process;

/// Вид перечня proc_listpids: процессы пользователя (sys/proc_info.h).
const PROC_UID_ONLY: u32 = 4;
/// Перечень растёт между вопросом о размере и чтением: запас, процессов.
const SPARE: usize = 64;

pub fn list() -> Result<Vec<Process>, String> {
    let found = pids().map_err(|e| format!("перечень процессов: {e}"))?;
    Ok(found.into_iter().filter_map(process).collect())
}

fn pids() -> std::io::Result<Vec<i32>> {
    // SAFETY: getuid без условий.
    let me = unsafe { libc::getuid() };
    let list = |pids: &mut [i32]| {
        let size = i32::try_from(size_of_val(pids)).unwrap_or(i32::MAX);
        let buffer = match pids.len() {
            0 => ptr::null_mut(),
            _ => pids.as_mut_ptr().cast(),
        };
        // SAFETY: buffer - NULL (узнать размер) или живой массив в size байтов.
        let written = unsafe { libc::proc_listpids(PROC_UID_ONLY, me, buffer, size) };
        match usize::try_from(written) {
            Ok(written) if written > 0 => Ok(written / size_of::<i32>()),
            _ => Err(std::io::Error::last_os_error()),
        }
    };
    let mut pids = vec![0; list(&mut [])? + SPARE];
    let count = list(&mut pids)?;
    pids.truncate(count);
    Ok(pids)
}

/// None - процесс вышел, пока читали.
fn process(pid: i32) -> Option<Process> {
    let mut info = std::mem::MaybeUninit::<libc::proc_bsdinfo>::zeroed();
    let size = i32::try_from(size_of::<libc::proc_bsdinfo>()).ok()?;
    // SAFETY: info - живая структура в size байтов, нули для неё допустимы.
    let info = unsafe {
        let kind = libc::PROC_PIDTBSDINFO;
        let written = libc::proc_pidinfo(pid, kind, 0, info.as_mut_ptr().cast(), size);
        (written == size).then(|| info.assume_init())?
    };
    let started = arguments(pid).and_then(|block| parse(&block));
    let (program, words) = started.unwrap_or_else(|| {
        let name = info.pbi_comm.iter().map(|letter| letter.cast_unsigned());
        let name: Vec<u8> = name.take_while(|letter| *letter != 0).collect();
        let name = String::from_utf8_lossy(&name).into_owned();
        (name.clone(), vec![name])
    });
    Some(Process {
        pid: info.pbi_pid,
        parent: info.pbi_ppid,
        program,
        words,
    })
}

/// Блок KERN_PROCARGS2 процесса; None - процесс вышел или это зомби.
fn arguments(pid: i32) -> Option<Vec<u8>> {
    let mut name = [libc::CTL_KERN, libc::KERN_ARGMAX, 0];
    let mut limit = 0i32;
    let mut size = size_of::<i32>();
    // SAFETY: имя из двух чисел; limit - живая переменная в size байтов.
    let known = unsafe {
        let limit = ptr::from_mut(&mut limit).cast();
        libc::sysctl(name.as_mut_ptr(), 2, limit, &mut size, ptr::null_mut(), 0)
    };
    let mut block = vec![0u8; usize::try_from(limit).ok().filter(|_| known == 0)?];
    name = [libc::CTL_KERN, libc::KERN_PROCARGS2, pid];
    size = block.len();
    // SAFETY: имя из трёх чисел; block - живой буфер в size байтов.
    let read = unsafe {
        let block = block.as_mut_ptr().cast();
        libc::sysctl(name.as_mut_ptr(), 3, block, &mut size, ptr::null_mut(), 0)
    };
    block.truncate(size);
    (read == 0).then_some(block)
}

/// Путь программы и её командная строка. Блок: число слов, путь программы, нули до выравнивания,
/// слова, окружение.
fn parse(block: &[u8]) -> Option<(String, Vec<String>)> {
    let (count, rest) = block.split_first_chunk::<4>()?;
    let count = usize::try_from(i32::from_ne_bytes(*count)).ok()?;
    let text = |bytes: &[u8]| String::from_utf8_lossy(bytes).into_owned();
    let (program, rest) = rest.split_at(rest.iter().position(|byte| *byte == 0)?);
    let begin = rest.iter().position(|byte| *byte != 0)?;
    let words = rest[begin..].split(|byte| *byte == 0).take(count);
    Some((text(program), words.map(text).collect()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn words_of_block() {
        let mut block = 2i32.to_ne_bytes().to_vec();
        block.extend(b"/A B/bormotograf\0\0\0\0bormo\0say\0HOME=/x\0");
        let (program, words) = parse(&block).unwrap();
        assert_eq!(program, "/A B/bormotograf");
        assert_eq!(words, ["bormo", "say"]);
        assert_eq!(parse(&[1, 0]), None);
    }
}
