fn main() {
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows") {
        println!("cargo:rerun-if-changed=session_vault/mark.ico");
        winresource::WindowsResource::new()
            .set_icon("session_vault/mark.ico")
            .set("ProductName", "Session Vault")
            .set("FileDescription", "Session Vault")
            .compile()
            .expect("could not embed the Windows application icon");
    }
}
