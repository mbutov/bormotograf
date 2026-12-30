//! Windows: экраны из EnumDisplayMonitors.

use windows::Win32::Foundation::{LPARAM, RECT};
use windows::Win32::Graphics::Gdi::{
    EnumDisplayMonitors, GetMonitorInfoW, HDC, HMONITOR, MONITORINFO, MONITORINFOEXW,
};
use windows::Win32::UI::HiDpi::{
    DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, SetProcessDpiAwarenessContext,
};
use windows::core::BOOL;

use super::Screen;

pub fn is_wayland() -> bool {
    false
}

pub fn problem() -> Option<String> {
    None
}

pub fn list() -> Result<Vec<Screen>, String> {
    let mut found: Vec<Screen> = Vec::new();
    // SAFETY: found живёт до конца перечисления, а оно вызывает add только внутри этого вызова.
    unsafe {
        // размеры в настоящих пикселях, а не уменьшенные масштабом Windows; второй раз - отказ
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        let data = LPARAM((&raw mut found).expose_provenance().cast_signed());
        EnumDisplayMonitors(None, None, Some(add), data)
            .ok()
            .map_err(|e| format!("перечень экранов: {e}"))?;
    }
    found.sort_by(|a, b| a.name.cmp(&b.name));
    Ok(found)
}

extern "system" fn add(monitor: HMONITOR, _dc: HDC, _frame: *mut RECT, data: LPARAM) -> BOOL {
    let mut info = MONITORINFOEXW::default();
    info.monitorInfo.cbSize = size_of::<MONITORINFOEXW>() as u32;
    // SAFETY: info - живая структура, чей размер указан в cbSize; data - адрес found из list.
    unsafe {
        if GetMonitorInfoW(monitor, (&raw mut info).cast::<MONITORINFO>()).as_bool() {
            let found =
                std::ptr::with_exposed_provenance_mut::<Vec<Screen>>(data.0.cast_unsigned());
            (*found).push(screen(&info));
        }
    }
    true.into()
}

fn screen(info: &MONITORINFOEXW) -> Screen {
    let frame = info.monitorInfo.rcMonitor;
    let name = &info.szDevice;
    let end = name.iter().position(|letter| *letter == 0);
    let name = String::from_utf16_lossy(&name[..end.unwrap_or(name.len())]);
    Screen {
        name: name.trim_start_matches(['\\', '.']).into(),
        width: (frame.right - frame.left).unsigned_abs(),
        height: (frame.bottom - frame.top).unsigned_abs(),
        x: frame.left,
        y: frame.top,
    }
}
