//! Прокси: из переменных окружения (HTTPS_PROXY, NO_PROXY), иначе - из настроек системы.
//!
//! Настройки Windows читает ureq (win-system-proxy), macOS - `scutil --proxy`.

use ureq::Proxy;

pub fn found() -> Option<Proxy> {
    let proxy = Proxy::try_from_env();
    #[cfg(target_os = "macos")]
    let proxy = proxy.or_else(|| {
        let line = ["/usr/sbin/scutil", "--proxy"].map(str::to_owned);
        let asked = crate::process::output(&line, Vec::new(), std::time::Duration::from_secs(5));
        let settings = String::from_utf8_lossy(&asked.ok()?.stdout).into_owned();
        Proxy::new(&address(&settings)?).ok()
    });
    proxy
}

/// Адрес прокси в ответе scutil: для https, без него - для http.
#[cfg(any(target_os = "macos", test))]
fn address(settings: &str) -> Option<String> {
    let value = |name: &str| {
        let mut pairs = settings.lines().filter_map(|line| line.split_once(" : "));
        pairs.find_map(|(key, value)| (key.trim() == name).then(|| value.trim()))
    };
    ["HTTPS", "HTTP"].iter().find_map(|scheme| {
        if value(&format!("{scheme}Enable")) != Some("1") {
            return None;
        }
        let host = value(&format!("{scheme}Proxy"))?;
        let port = value(&format!("{scheme}Port")).unwrap_or("80");
        Some(format!("http://{host}:{port}"))
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn macos_settings() {
        let settings = "<dictionary> {\n  ExceptionsList : <array> {\n    0 : *.local\n  }\n  \
            HTTPEnable : 1\n  HTTPPort : 3128\n  HTTPProxy : proxy.example.org\n  \
            HTTPSEnable : 0\n  HTTPSProxy : other\n}\n";
        assert_eq!(
            address(settings).as_deref(),
            Some("http://proxy.example.org:3128")
        );
        let settings = settings.replace("HTTPSEnable : 0", "HTTPSEnable : 1");
        assert_eq!(address(&settings).as_deref(), Some("http://other:80"));
        assert_eq!(address("<dictionary> {\n}\n"), None);
    }
}
