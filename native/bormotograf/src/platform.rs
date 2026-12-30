//! Система этой машины - для отчёта об ошибке.

/// Название, выпуск и процессор: "Linux 6.12.1 x86_64".
#[cfg(unix)]
pub fn name() -> String {
    let mut found = std::mem::MaybeUninit::<libc::utsname>::zeroed();
    // SAFETY: uname заполняет живую локальную переменную; utsname из нулей - пустые строки, они и
    // останутся при сбое.
    let found = unsafe {
        libc::uname(found.as_mut_ptr());
        found.assume_init()
    };
    let text = |field: &[libc::c_char]| {
        // SAFETY: поля utsname - строки с нулём в конце внутри своего массива.
        let text = unsafe { std::ffi::CStr::from_ptr(field.as_ptr()) };
        text.to_string_lossy().into_owned()
    };
    [&found.sysname[..], &found.release, &found.machine]
        .map(text)
        .join(" ")
}

/// Название, выпуск и процессор: "Windows 10.0.26100 x86_64".
#[cfg(windows)]
pub fn name() -> String {
    use windows::Wdk::System::SystemServices::RtlGetVersion;
    use windows::Win32::System::SystemInformation::OSVERSIONINFOW;
    let mut found = OSVERSIONINFOW {
        dwOSVersionInfoSize: size_of::<OSVERSIONINFOW>() as u32,
        ..Default::default()
    };
    // SAFETY: found - живая локальная переменная с заполненным размером.
    let _ = unsafe { RtlGetVersion(&mut found) }; // не вышло - нули
    let (major, minor, build) = (
        found.dwMajorVersion,
        found.dwMinorVersion,
        found.dwBuildNumber,
    );
    format!("Windows {major}.{minor}.{build} {}", std::env::consts::ARCH)
}

#[cfg(test)]
mod tests {
    #[test]
    fn name_of_three_words() {
        let name = super::name();
        assert_eq!(name.split(' ').count(), 3, "{name}");
    }
}
