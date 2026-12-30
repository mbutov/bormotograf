//! Windows: команда bormo - цепочка процессов, и снятый не оставляет за собой следующих.
//!
//! Агент останавливает фоновую команду, снимая bormo.exe. Процессы дальше по цепочке система не
//! трогает, и `chat` слушал бы микрофон дальше.

use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::process::Child;

use windows::Win32::Foundation::HANDLE;
use windows::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
    JobObjectExtendedLimitInformation, SetInformationJobObject,
};
use windows::Win32::System::Threading::{
    INFINITE, OpenProcess, PROCESS_SYNCHRONIZE, WaitForSingleObject,
};

/// Код выхода вслед за снятым хозяином: его никто не увидит.
const ORPHAN: i32 = 1;

/// Выйти, когда закончится процесс pid; его уже нет - сразу.
pub fn exit_with(pid: u32) {
    // SAFETY: описатель открыт здесь же и принадлежит только OwnedHandle.
    let owner = unsafe {
        OpenProcess(PROCESS_SYNCHRONIZE, false, pid)
            .map(|process| OwnedHandle::from_raw_handle(process.0))
    };
    let Ok(owner) = owner else {
        std::process::exit(ORPHAN);
    };
    std::thread::spawn(move || {
        // SAFETY: описатель жив, пока жив owner.
        unsafe { WaitForSingleObject(HANDLE(owner.as_raw_handle()), INFINITE) };
        std::process::exit(ORPHAN);
    });
}

/// Снять child, когда этот процесс закончится как угодно: система закроет задание вместе с ним.
/// Процессы, которые запустил child, в задание не входят - иначе с командой кончался бы и фоновый
/// процесс.
pub fn hold(child: &Child) -> windows::core::Result<OwnedHandle> {
    let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
    limits.BasicLimitInformation.LimitFlags =
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK;
    // SAFETY: задание создано здесь же и принадлежит только OwnedHandle, limits - живая локальная
    // переменная, размер - её же, описатель процесса жив, пока жив child.
    unsafe {
        let job = OwnedHandle::from_raw_handle(CreateJobObjectW(None, None)?.0);
        let handle = HANDLE(job.as_raw_handle());
        SetInformationJobObject(
            handle,
            JobObjectExtendedLimitInformation,
            (&raw const limits).cast(),
            size_of_val(&limits) as u32,
        )?;
        AssignProcessToJobObject(handle, HANDLE(child.as_raw_handle()))?;
        Ok(job)
    }
}
