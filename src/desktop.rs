use crate::snapshot::Result;
use std::path::Path;
use tao::{
    dpi::{LogicalSize, PhysicalSize},
    event::{Event, WindowEvent},
    event_loop::{ControlFlow, EventLoop},
    platform::run_return::EventLoopExtRunReturn,
    platform::windows::{IconExtWindows, WindowBuilderExtWindows},
    window::{Icon, WindowBuilder},
};
use webview2_com::Microsoft::Web::WebView2::Win32::{
    COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_LOW, ICoreWebView2_19,
};
use windows_core::Interface;
use wry::{NewWindowResponse, WebContext, WebViewBuilder};
use wry::{WebViewBuilderExtWindows, WebViewExtWindows};

pub fn launch(url: &str, profile: &Path, probe: bool, demo: bool) -> Result<()> {
    let mut events = EventLoop::new();
    // Resource 1 is the multi-resolution icon embedded by build.rs.
    let scale = events.primary_monitor().map_or(1., |m| m.scale_factor());
    let small = LogicalSize::new(16., 16.).to_physical(scale);
    let window = WindowBuilder::new()
        .with_window_icon(Some(Icon::from_resource(1, Some(small))?))
        .with_taskbar_icon(Some(Icon::from_resource(
            1,
            Some(PhysicalSize::new(256, 256)),
        )?))
        .with_title("Session Vault")
        .with_visible(!probe)
        .with_inner_size(LogicalSize::new(1400., 900.))
        .with_min_inner_size(LogicalSize::new(900., 620.))
        .build(&events)?;
    let mut context = WebContext::new(Some(profile.to_owned()));
    let home = url.split('#').next().unwrap().to_string();
    let view = WebViewBuilder::new_with_web_context(&mut context)
        .with_url(url)
        .with_incognito(true)
        .with_additional_browser_args("--disable-features=ElasticOverscroll")
        .with_devtools(false)
        .with_background_color((16, 23, 25, 255))
        .with_navigation_handler(move |dest| dest.split('#').next() == Some(&home))
        .with_new_window_req_handler(|_, _| NewWindowResponse::Deny)
        .with_download_started_handler(|_, _| false)
        .build(&window)?;
    // Ask the runtime to discard nonessential caches when supported.
    // SAFETY: the view is alive and this is the controller's apartment thread.
    if let Ok(core) = view.webview().cast::<ICoreWebView2_19>() {
        let _ =
            unsafe { core.SetMemoryUsageTargetLevel(COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_LOW) };
    }
    #[cfg(feature = "desktop-probe")]
    let mut inspector = Probe::new(demo);
    let _ = (&view, demo);
    events.run_return(|event, _, flow| {
        *flow = ControlFlow::Wait;
        if let Event::WindowEvent {
            event: WindowEvent::CloseRequested | WindowEvent::Destroyed,
            window_id,
            ..
        } = event
            && window_id == window.id()
        {
            // Tao's Windows runner checks Exit only after an idle/redraw turn.
            // Wake GetMessage even if the WebView keeps the queue active.
            *flow = ControlFlow::Exit;
            // SAFETY: this callback runs on the sole desktop UI thread. Let
            // run_return unwind normally so Wry can close its controller.
            unsafe { windows_sys::Win32::UI::WindowsAndMessaging::PostQuitMessage(0) };
            return;
        }
        #[cfg(feature = "desktop-probe")]
        if probe {
            inspector.tick(&view, flow)
        }
    });
    // Tao posts window destruction to the message loop, which has now ended.
    // Hide the host before draining the server and releasing profile handles.
    window.set_visible(false);
    #[cfg(feature = "desktop-probe")]
    if probe && !inspector.passed {
        return Err("desktop verification failed".into());
    }
    Ok(())
}

// Compiled out of the normal executable. Only a small numeric result can
// cross this test boundary, never rendered text, URLs, or form values.
#[cfg(feature = "desktop-probe")]
use std::{
    sync::{
        Arc,
        atomic::{AtomicU32, Ordering::Relaxed},
    },
    time::{Duration, Instant},
};
#[cfg(feature = "desktop-probe")]
struct Probe {
    bits: Arc<AtomicU32>,
    last: u32,
    start: Instant,
    next: Instant,
    done: Option<Instant>,
    passed: bool,
    demo: bool,
}
#[cfg(feature = "desktop-probe")]
impl Probe {
    fn new(demo: bool) -> Self {
        Self {
            bits: Arc::default(),
            last: 0,
            start: Instant::now(),
            next: Instant::now(),
            done: None,
            passed: false,
            demo,
        }
    }
    fn tick(&mut self, view: &wry::WebView, flow: &mut ControlFlow) {
        let now = Instant::now();
        let bits = self.bits.load(Relaxed);
        for (flag, name) in [(1, "list"), (2, "detail"), (4, "synced"), (8, "smoke")] {
            if bits & flag != 0 && self.last & flag == 0 {
                println!("{name}")
            }
        }
        self.last = bits;
        if bits & 7 == 7 && (!self.demo || bits & 8 != 0) {
            if self.done.get_or_insert(now).elapsed() >= Duration::from_secs(2) {
                self.passed = true;
                *flow = ControlFlow::Exit;
                return;
            }
        } else if self.start.elapsed() > Duration::from_secs(30) {
            eprintln!("probe incomplete, stage {}", bits >> 8);
            *flow = ControlFlow::Exit;
            return;
        }
        if now >= self.next {
            let bits = self.bits.clone();
            let js = if self.demo {
                include_str!("../tests/desktop_probe.js")
            } else {
                "Number(!!document.querySelector('.entry'))+2*Number(!!document.querySelector('.handoff'))+4*Number(!!document.querySelector('#sync')?.textContent.includes('已同步'))"
            };
            let _ = view.evaluate_script_with_callback(js, move |result| {
                if let Ok(n) = result.parse::<u32>() {
                    bits.store(n, Relaxed)
                }
            });
            self.next = now + Duration::from_millis(32);
        }
        *flow = ControlFlow::WaitUntil(self.next);
    }
}
