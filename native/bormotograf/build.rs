//! Windows: иконка и сведения о версии в bormotograf.exe - их показывают
//! диспетчер задач, брандмауэр и список программ, бравших микрофон (#110).
//! macOS: ScreenCaptureKit связан слабо - помощник запускается и в macOS до 12.3,
//! где этого фреймворка нет (#113).
//! x86_64 (Linux, macOS): __cpu_model для LAME, если его нет в библиотеках
//! компилятора (zig для manylinux2014, rustc для macOS), - src/files/cpu_model.c (#232).

fn main() {
    println!("cargo:rerun-if-changed=assets/bormotograf.ico");
    println!("cargo:rerun-if-changed=src/files/cpu_model.c");
    let target = |name: &str| std::env::var(format!("CARGO_CFG_TARGET_{name}")).unwrap_or_default();
    if target("ARCH") == "x86_64" && target("OS") != "windows" {
        cc::Build::new()
            .file("src/files/cpu_model.c")
            .compile("bormotograf_cpu_model");
    }
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("macos") {
        println!("cargo:rustc-link-arg=-Wl,-weak_framework,ScreenCaptureKit");
        return;
    }
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return;
    }
    let mut resource = winresource::WindowsResource::new();
    resource
        .set_icon("assets/bormotograf.ico")
        .set("ProductName", "Бормотограф")
        .set("FileDescription", "Бормотограф - нативный помощник")
        .set("CompanyName", "Maxim Butov")
        .set("LegalCopyright", "Maxim Butov, Apache-2.0");
    resource
        .compile()
        .expect("ресурсы Windows (иконка, версия): нужен rc.exe из Windows SDK");
}
