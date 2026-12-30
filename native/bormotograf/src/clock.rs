//! Местное время.

/// Время этой машины по секундам с 1970 года; None - вне календаря.
fn local(seconds: f64) -> Option<libc::tm> {
    let seconds = seconds.floor() as libc::time_t;
    let mut parts = std::mem::MaybeUninit::<libc::tm>::zeroed();
    // SAFETY: оба указателя - на живые локальные переменные; tm из нулей - допустимое значение, а при
    // успехе функция заполняет его целиком.
    unsafe {
        #[cfg(unix)]
        let is_known = !libc::localtime_r(&raw const seconds, parts.as_mut_ptr()).is_null();
        #[cfg(windows)]
        let is_known = libc::localtime_s(parts.as_mut_ptr(), &raw const seconds) == 0;
        is_known.then(|| parts.assume_init())
    }
}

/// ЧЧ:ММ:СС.
pub fn time(seconds: f64) -> String {
    local(seconds).map_or_else(String::new, |t| {
        format!("{:02}:{:02}:{:02}", t.tm_hour, t.tm_min, t.tm_sec)
    })
}

/// ГГГГ-ММ-ДДTЧЧ:ММ:СС.
pub fn stamp(seconds: f64) -> String {
    local(seconds).map_or_else(String::new, |t| {
        let (year, month, day) = (t.tm_year + 1900, t.tm_mon + 1, t.tm_mday);
        format!("{year:04}-{month:02}-{day:02}T{}", time(seconds))
    })
}

/// ГГГГММДД-ЧЧММСС: для имён файлов.
pub fn compact(seconds: f64) -> String {
    stamp(seconds).replace(['-', ':'], "").replace('T', "-")
}

/// ГГГГ-ММ-ДД-ЧЧММСС: то же, но дату легко прочесть.
pub fn dashed(seconds: f64) -> String {
    stamp(seconds).replace(':', "").replace('T', "-")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn seconds_go_on() {
        // пояса отличаются на целые минуты: секунды те же, что по всемирному времени
        assert_eq!(&time(1_798_618_446.9)[5..], ":06");
        assert_eq!(stamp(1_798_618_446.0).len(), 19);
        assert!(stamp(1_798_618_446.0).starts_with("2026-12-30T"));
        assert!(compact(1_798_618_446.0).starts_with("20261230-"));
        assert!(dashed(1_798_618_446.0).starts_with("2026-12-30-"));
    }
}
