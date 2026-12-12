//! Windows: иконка и сведения о версии в bormo-native.exe - их показывают
//! диспетчер задач, брандмауэр и список программ, бравших микрофон (#110).
//! macOS: ScreenCaptureKit связан слабо - помощник запускается и в macOS до 12.3,
//! где этого фреймворка нет (#113).

fn main() {
    println!("cargo:rerun-if-changed=assets/bormo-native.ico");
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("macos") {
        println!("cargo:rustc-link-arg=-Wl,-weak_framework,ScreenCaptureKit");
        return;
    }
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return;
    }
    let mut resource = winresource::WindowsResource::new();
    resource
        .set_icon("assets/bormo-native.ico")
        .set("ProductName", "Бормотограф")
        .set("FileDescription", "Бормотограф - нативный помощник")
        .set("CompanyName", "Maxim Butov")
        .set("LegalCopyright", "Maxim Butov, Apache-2.0");
    resource
        .compile()
        .expect("ресурсы Windows (иконка, версия): нужен rc.exe из Windows SDK");
}
