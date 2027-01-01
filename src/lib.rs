mod ag;
mod demo;
#[cfg(windows)]
mod desktop;
mod evidence;
#[cfg(test)]
mod http_tests;
mod local;
mod logs;
mod model;
#[cfg(test)]
mod parity;
mod projects;
mod report;
mod server;
mod snapshot;
#[cfg(test)]
mod tests;
mod vault;

use server::Server;
use snapshot::Result;
use std::{sync::Arc, thread, time::Duration};
use vault::Vault;

#[derive(Default)]
struct Options {
    port: Option<u16>,
    desktop: bool,
    demo: bool,
    check: bool,
    open: bool,
    probe: bool,
}
fn options() -> Result<Options> {
    let mut a = Options::default();
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--port" => a.port = Some(args.next().ok_or("missing port")?.parse()?),
            "--desktop" => a.desktop = true,
            "--demo" => a.demo = true,
            "--check" => a.check = true,
            "--open" => a.open = true,
            #[cfg(feature = "desktop-probe")]
            "--probe" => a.probe = true,
            "--help" | "-h" => {
                println!("session-vault [--desktop | --open | --check] [--port PORT] [--demo]");
                std::process::exit(0)
            }
            _ => return Err("invalid option".into()),
        }
    }
    Ok(a)
}
fn browser(url: &str) -> Result<()> {
    #[cfg(windows)]
    {
        use windows_sys::Win32::UI::Shell::ShellExecuteW;
        let dest: Vec<_> = url.encode_utf16().chain([0]).collect();
        // SAFETY: only this process's loopback URL, terminated UTF-16.
        let rc = unsafe {
            ShellExecuteW(
                std::ptr::null_mut(),
                std::ptr::null(),
                dest.as_ptr(),
                std::ptr::null(),
                std::ptr::null(),
                1,
            )
        };
        snapshot::require(rc as isize > 32)?;
    }
    #[cfg(unix)]
    std::process::Command::new(if cfg!(target_os = "macos") {
        "open"
    } else {
        "xdg-open"
    })
    .arg(url)
    .spawn()?;
    Ok(())
}
fn run(opts: Options) -> Result<()> {
    let vault = Arc::new(Vault::new(vault::sources(), opts.demo));
    if opts.check {
        vault.scan();
        let q = vault.query("", false, false);
        snapshot::require(q["failed"] == false)?;
        for client in ["codex", "claude", "ag"] {
            let info = &q["report"][client];
            let rows = q["rows"]
                .as_array()
                .unwrap()
                .iter()
                .filter(|r| r["client"] == client)
                .collect::<Vec<_>>();
            let partial = rows
                .iter()
                .filter(|r| {
                    r["flags"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .any(|f| f == "partial")
                })
                .count();
            println!(
                "{client}: folders={} sessions={} partial={partial} skipped={}",
                info["folders"],
                rows.len(),
                info["skipped"]
            )
        }
        return Ok(());
    }
    let profile = if opts.desktop {
        let profile = vault.state.lock().unwrap().profile()?;
        // SAFETY: no threads, WebView or runtime have been started yet.
        unsafe { std::env::set_var("WEBVIEW2_USER_DATA_FOLDER", profile.path()) }
        Some(profile)
    } else {
        None
    };
    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .max_blocking_threads(4)
        .enable_all()
        .build()?;
    let port = opts.port.unwrap_or(if opts.desktop { 0 } else { 8765 });
    let listener = rt.block_on(tokio::net::TcpListener::bind(("127.0.0.1", port)))?;
    let host = listener.local_addr()?.to_string();
    let access = if opts.desktop || opts.open {
        local::random(32)
    } else {
        String::new()
    };
    let url = format!("http://{host}/#{access}");
    let router = Server {
        vault: vault.clone(),
        host: host.clone(),
        access,
    }
    .router();
    let (quit, shutdown) = tokio::sync::oneshot::channel::<()>();
    let service = rt.spawn(async move {
        axum::serve(listener, router)
            .with_graceful_shutdown(async {
                let _ = shutdown.await;
            })
            .await
    });
    let scan = vault.clone();
    let scanner = thread::Builder::new()
        .stack_size(4 << 20)
        .spawn(move || scan.run())?;
    let outcome = if let Some(profile) = profile.as_ref() {
        #[cfg(windows)]
        let result = desktop::launch(&url, profile.path(), opts.probe, opts.demo);
        #[cfg(not(windows))]
        let result: Result<()> = Err("desktop requires Windows".into());
        result
    } else {
        println!("Session Vault  http://{host}  (Ctrl+C to stop)");
        let opened = if opts.open { browser(&url) } else { Ok(()) };
        opened.and_then(|_| rt.block_on(tokio::signal::ctrl_c()).map_err(Into::into))
    };
    vault.stop();
    let _ = quit.send(());
    // An incomplete loopback request may outlive the desktop client. Give
    // in-flight responses a short grace period, then drop the runtime to
    // cancel socket I/O. Already running blocking file writes still finish.
    let served = rt.block_on(async {
        if opts.desktop {
            tokio::time::timeout(Duration::from_secs(1), service)
                .await
                .ok()
        } else {
            Some(service.await)
        }
    });
    drop(rt);
    scanner.join().map_err(|_| "scan failed")?;
    if let Some(profile) = profile {
        // WebView2 may still have handles open briefly after the controller closes.
        for _ in 0..40 {
            if std::fs::remove_dir_all(profile.path()).is_ok() || !profile.path().exists() {
                break;
            }
            thread::sleep(Duration::from_millis(50));
        }
        snapshot::require(!profile.path().try_exists()?)?;
    }
    if let Some(result) = served {
        result??;
    }
    outcome
}
pub fn start(desktop: bool) {
    std::panic::set_hook(Box::new(|_| {}));
    let Ok(mut opts) = options() else {
        eprintln!("Invalid arguments. Use --help.");
        std::process::exit(2)
    };
    opts.desktop |= desktop;
    let window = opts.desktop && !opts.probe && !opts.check;
    #[cfg(windows)]
    if window {
        unsafe {
            windows_sys::Win32::System::Console::FreeConsole();
        }
    }
    if run(opts).is_err() {
        let msg =
            "Session Vault could not start or finish. Check the port, local folders and WebView2.";
        #[cfg(windows)]
        if window {
            let msg: Vec<_> = msg.encode_utf16().chain([0]).collect();
            unsafe {
                windows_sys::Win32::UI::WindowsAndMessaging::MessageBoxW(
                    std::ptr::null_mut(),
                    msg.as_ptr(),
                    std::ptr::null(),
                    16,
                );
            }
        }
        eprintln!("{msg}");
        std::process::exit(1)
    }
}
