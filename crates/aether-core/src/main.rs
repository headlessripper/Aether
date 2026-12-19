//! Aether core: the small resident process. See docs/ARCHITECTURE.md.
#![cfg_attr(not(test), windows_subsystem = "windows")]

mod app;
mod capture;
mod cli;
mod extract;
mod gestures;
mod log;
mod overlay;
mod paths;
mod settings;
mod speech;
mod startup;
mod tray;
mod ui;

use windows::Win32::Foundation::{ERROR_ALREADY_EXISTS, GetLastError, LPARAM, WPARAM};
use windows::Win32::System::Com::{COINIT_APARTMENTTHREADED, CoInitializeEx};
use windows::Win32::System::Console::{ATTACH_PARENT_PROCESS, AttachConsole, GetStdHandle, STD_OUTPUT_HANDLE};
use windows::Win32::System::Threading::CreateMutexW;
use windows::Win32::UI::HiDpi::{DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, SetProcessDpiAwarenessContext};
use windows::Win32::UI::WindowsAndMessaging::{FindWindowW, PostMessageW};
use windows::core::w;

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let cli_mode = args.get(1).map(|a| a.starts_with("--") && a != "--background").unwrap_or(false);
    if cli_mode {
        unsafe {
            // A GUI-subsystem exe has no console; borrow the parent's unless output is redirected.
            if GetStdHandle(STD_OUTPUT_HANDLE).map(|h| h.is_invalid() || h.0.is_null()).unwrap_or(true) {
                let _ = AttachConsole(ATTACH_PARENT_PROCESS);
            }
        }
    }
    log::init(cli_mode);
    unsafe {
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    }
    if cli_mode {
        unsafe {
            let _ = CoInitializeEx(None, windows::Win32::System::Com::COINIT_MULTITHREADED);
        }
        std::process::exit(cli::run(&args));
    }

    // One Aether per user session. A second launch asks the first to show its menu.
    let _mutex = unsafe { CreateMutexW(None, true, w!("Local\\Zashiron.Aether.Core")) };
    if unsafe { GetLastError() } == ERROR_ALREADY_EXISTS {
        unsafe {
            if let Ok(h) = FindWindowW(app::CLASS, None) {
                let _ = PostMessageW(Some(h), app::WM_AETHER_SHOW, WPARAM(0), LPARAM(0));
            }
        }
        return;
    }
    unsafe {
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
    }
    app::run();
}
