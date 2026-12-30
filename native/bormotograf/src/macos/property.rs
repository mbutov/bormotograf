//! Свойства объектов Core Audio и коды ошибок.

use std::ffi::c_void;
use std::mem::{MaybeUninit, size_of};
use std::ptr::NonNull;

use objc2_core_audio::{
    AudioObjectGetPropertyData, AudioObjectHasProperty, AudioObjectID, AudioObjectPropertyAddress,
    AudioObjectPropertySelector, AudioObjectSetPropertyData, kAudioObjectPropertyElementMain,
    kAudioObjectPropertyScopeGlobal,
};

/// Ошибка Core Audio: код четырьмя буквами, если он из букв ('!dev'), иначе числом.
pub fn check(status: i32, what: &str) -> Result<(), String> {
    if status == 0 {
        return Ok(());
    }
    let bytes = status.to_be_bytes();
    let code = if bytes.iter().all(|b| b.is_ascii_graphic() || *b == b' ') {
        format!("'{}'", String::from_utf8_lossy(&bytes))
    } else {
        status.to_string()
    };
    Err(format!("{what}: ошибка Core Audio {code}"))
}

/// Значение свойства selector объекта object; qualifier - уточнение (например, pid).
///
/// # Safety
/// T - тип значения этого свойства по документации Core Audio.
pub unsafe fn get<T, Q>(
    object: AudioObjectID,
    selector: AudioObjectPropertySelector,
    qualifier: Option<&Q>,
    what: &str,
) -> Result<T, String> {
    let address = AudioObjectPropertyAddress {
        mSelector: selector,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain,
    };
    // SAFETY: T - по условию get.
    unsafe { read(object, &address, qualifier, what) }
}

/// Есть ли у объекта свойство address.
pub fn has(object: AudioObjectID, address: &AudioObjectPropertyAddress) -> bool {
    // SAFETY: address живёт до конца вызова.
    unsafe { AudioObjectHasProperty(object, NonNull::from(address)) }
}

/// Записать значение свойства address.
///
/// # Safety
/// T - тип значения этого свойства по документации Core Audio.
pub unsafe fn set<T>(
    object: AudioObjectID,
    address: &AudioObjectPropertyAddress,
    value: &T,
    what: &str,
) -> Result<(), String> {
    // SAFETY: address и value живут до конца вызова, размер - у T, уточнения нет.
    let status = unsafe {
        AudioObjectSetPropertyData(
            object,
            NonNull::from(address),
            0,
            std::ptr::null(),
            size_of::<T>() as u32,
            NonNull::from(value).cast(),
        )
    };
    check(status, what)
}

/// Значение свойства address, как get.
///
/// # Safety
/// T - тип значения этого свойства по документации Core Audio.
pub unsafe fn read<T, Q>(
    object: AudioObjectID,
    address: &AudioObjectPropertyAddress,
    qualifier: Option<&Q>,
    what: &str,
) -> Result<T, String> {
    let mut value = MaybeUninit::<T>::zeroed();
    let mut size = size_of::<T>() as u32;
    let (qualifier_size, qualifier_data) = match qualifier {
        Some(q) => (size_of::<Q>() as u32, q as *const Q as *const c_void),
        None => (0, std::ptr::null()),
    };
    // SAFETY: address и size живут до конца вызова, value - место под одно T (размер передан в
    // size), qualifier - размером Q или NULL с нулём.
    let status = unsafe {
        AudioObjectGetPropertyData(
            object,
            NonNull::from(address),
            qualifier_size,
            qualifier_data,
            NonNull::from(&mut size),
            NonNull::new_unchecked(value.as_mut_ptr().cast()),
        )
    };
    check(status, what)?;
    // SAFETY: check выше: Core Audio вернул успех и записал значение свойства; T - его тип по
    // документации (условие read).
    Ok(unsafe { value.assume_init() })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn codes() {
        assert!(check(0, "x").is_ok());
        assert_eq!(
            check(0x21646576, "старт").unwrap_err(),
            "старт: ошибка Core Audio '!dev'"
        );
        assert_eq!(
            check(-50, "старт").unwrap_err(),
            "старт: ошибка Core Audio -50"
        );
    }
}
