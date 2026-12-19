//! Command-line modes, for tests, benchmarks and scripting:
//!   aether-core --say "text"                 speak and report latency
//!   aether-core --extract X Y W H            extract text from a screen rectangle (JSON)
//!   aether-core --extract-point X Y [--to-end]
//!   aether-core --selection                  the focused app's selected text

use crate::extract;
use crate::overlay::SelectionKind;
use crate::settings::Settings;
use crate::speech::{Cmd, Event, Speech, State};
use std::time::{Duration, Instant};
use windows::Win32::Foundation::RECT;

pub fn run(args: &[String]) -> i32 {
    let arg = |i: usize| args.get(i).map(String::as_str).unwrap_or("");
    let num = |i: usize| arg(i).parse::<i32>().unwrap_or(0);
    match arg(1) {
        "--say" => say(&args[2..].join(" "), false),
        // Like real use: the hotkey warms the voice while the user drags (~1.5 s), then reads.
        "--say-warm" => say(&args[2..].join(" "), true),
        // Speak with "stop when I speak" on, whatever the settings say (barge-in tests).
        "--say-barge" => {
            BARGE.store(true, std::sync::atomic::Ordering::Relaxed);
            say(&args[2..].join(" "), true)
        }
        "--extract" => {
            let r = RECT { left: num(2), top: num(3), right: num(2) + num(4), bottom: num(3) + num(5) };
            print_json(&extract::extract_rect(r, SelectionKind::Region));
            0
        }
        "--extract-point" => {
            let r = RECT { left: num(2), top: num(3), right: num(2) + 1, bottom: num(3) + 1 };
            let kind = if args.iter().any(|a| a == "--to-end") { SelectionKind::ToEnd } else { SelectionKind::Paragraph };
            print_json(&extract::extract_rect(r, kind));
            0
        }
        "--selection" => {
            print_json(&extract::selected_text());
            0
        }
        "--demo" => demo(arg(2)),
        other => {
            eprintln!("unknown option {other}");
            2
        }
    }
}

fn print_json(ex: &extract::Extraction) {
    println!("{}", serde_json::to_string_pretty(ex).unwrap_or_default());
}

static BARGE: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

fn say(text: &str, warm_first: bool) -> i32 {
    let s = Settings::load();
    let (tx, rx) = crossbeam_channel::unbounded();
    let speech = Speech::start(move |e| { let _ = tx.send(e); }, s.python.clone(), 1, s.compute.clone());
    if warm_first {
        speech.send(Cmd::Warm);
        std::thread::sleep(Duration::from_millis(1500));
    }
    let t0 = Instant::now();
    speech.send(Cmd::Speak { text: text.to_string(), voice: s.voice.clone(), speed: s.speed, barge: s.stop_by_voice || BARGE.load(std::sync::atomic::Ordering::Relaxed) });
    let mut spoke = false;
    loop {
        match rx.recv_timeout(Duration::from_secs(120)) {
            Ok(Event::FirstAudio { ms, device }) => {
                println!("first audio after {ms} ms on {device}");
                spoke = true;
            }
            Ok(Event::State(State::Idle)) if spoke => break,
            Ok(Event::BargeIn) => {
                println!("barge-in: stopped because someone spoke");
            }
            Ok(Event::Error(e)) => {
                eprintln!("error: {e}");
                return 1;
            }
            Ok(_) => {}
            Err(_) => {
                eprintln!("timed out");
                return 1;
            }
        }
    }
    println!("finished after {:.2} s", t0.elapsed().as_secs_f32());
    speech.send(Cmd::Shutdown);
    std::thread::sleep(Duration::from_millis(300));
    0
}

/// Shows one of Aether's panels for 8 seconds, for design review and screenshots:
/// `--demo flyout | pill | paused | overlay`.
fn demo(which: &str) -> i32 {
    use crate::ui::{flyout, pill, window};
    use windows::Win32::Foundation::POINT;
    use windows::Win32::UI::WindowsAndMessaging::*;
    let s = Settings::load();
    let work = window::work_area_at(POINT { x: 0, y: 0 });
    let voices: Vec<String> = ["af_heart", "af_bella", "af_nicole", "af_sky", "am_michael", "am_adam", "bf_emma", "bm_george"].map(String::from).to_vec();
    let model = flyout::Model {
        state: State::Speaking,
        voice: s.voice.clone(),
        voices,
        speed: s.speed,
        hotkey_read: s.hotkey_read_region.clone(),
        hotkey_selection: s.hotkey_read_selection.clone(),
        hotkey_pause: s.hotkey_pause.clone(),
        hotkey_voice: s.hotkey_voice.clone(),
        triple_click: s.triple_click,
        stop_by_voice: s.stop_by_voice,
        start_with_windows: s.start_with_windows,
        glass: s.glass,
    };
    match which {
        "flyout" => flyout::open(POINT { x: work.right - 200, y: work.bottom + 10 }, model, |a| println!("action {a:?}")),
        "pill" => pill::set_state(State::Speaking, s.glass, |a| println!("action {a:?}")),
        "paused" => pill::set_state(State::Paused, s.glass, |a| println!("action {a:?}")),
        "overlay" => crate::overlay::open(|sel| println!("selection {:?}", sel.map(|s| s.rect))),
        _ => {
            eprintln!("--demo flyout | pill | paused | overlay");
            return 2;
        }
    }
    let class = match which {
        "flyout" => "AetherFlyout",
        "overlay" => "AetherOverlay",
        _ => "AetherReadingBar",
    };
    let shot = std::env::var("AETHER_DEMO_SHOT").ok();
    unsafe {
        let done = SetTimer(None, 0, if which == "overlay" { 2500 } else { 8000 }, None);
        let snap = SetTimer(None, 0, 1200, None);
        let mut msg = MSG::default();
        while GetMessageW(&mut msg, None, 0, 0).as_bool() {
            if msg.message == WM_TIMER && msg.hwnd.is_invalid() && msg.wParam.0 == snap {
                let _ = KillTimer(None, snap);
                if let (Some(path), Ok(h)) = (shot.as_deref(), FindWindowW(&windows::core::HSTRING::from(class), None)) {
                    let mut r = windows::Win32::Foundation::RECT::default();
                    let _ = GetWindowRect(h, &mut r);
                    let pad = 28;
                    let area = windows::Win32::Foundation::RECT { left: r.left - pad, top: r.top - pad, right: r.right + pad, bottom: r.bottom + pad };
                    if let Some(img) = crate::capture::grab_image(area) {
                        let _ = write_bmp(path, &img);
                        println!("saved {path} ({}x{})", img.w, img.h);
                    }
                }
                continue;
            }
            if msg.message == WM_TIMER && msg.hwnd.is_invalid() && msg.wParam.0 == done {
                break;
            }
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
    0
}

/// A 32-bit top-down BMP (no extra dependencies).
fn write_bmp(path: &str, img: &crate::capture::Image) -> std::io::Result<()> {
    let data = img.bgra.len() as u32;
    let mut out = Vec::with_capacity(54 + data as usize);
    out.extend_from_slice(b"BM");
    out.extend_from_slice(&(54 + data).to_le_bytes());
    out.extend_from_slice(&[0; 4]);
    out.extend_from_slice(&54u32.to_le_bytes());
    out.extend_from_slice(&40u32.to_le_bytes());
    out.extend_from_slice(&img.w.to_le_bytes());
    out.extend_from_slice(&(-img.h).to_le_bytes());
    out.extend_from_slice(&1u16.to_le_bytes());
    out.extend_from_slice(&32u16.to_le_bytes());
    out.extend_from_slice(&[0; 4]);
    out.extend_from_slice(&data.to_le_bytes());
    out.extend_from_slice(&[0; 16]);
    out.extend_from_slice(&img.bgra);
    std::fs::write(path, out)
}
