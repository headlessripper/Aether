//! Ways to use Aether without remembering shortcuts:
//! - triple-click anywhere opens drag-to-read (a low-level mouse hook that only counts
//!   clicks; it never blocks or changes them);
//! - Esc stops reading (a keyboard hook installed only while Aether speaks; Esc still reaches
//!   the app).
//! Both hooks do a few integer comparisons and post a message: no work happens in the hook.

use std::sync::atomic::{AtomicIsize, AtomicU32, Ordering};
use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, POINT, WPARAM};
use windows::Win32::UI::Input::KeyboardAndMouse::VK_ESCAPE;
use windows::Win32::UI::WindowsAndMessaging::*;

pub const WM_AETHER_TRIPLE: u32 = WM_APP + 10;
pub const WM_AETHER_ESC: u32 = WM_APP + 11;

static TARGET: AtomicIsize = AtomicIsize::new(0);
static MOUSE_HOOK: AtomicIsize = AtomicIsize::new(0);
static KEY_HOOK: AtomicIsize = AtomicIsize::new(0);

// Click counting state (only touched on the hook thread, atomics keep it simple).
static LAST_TIME: AtomicU32 = AtomicU32::new(0);
static LAST_X: AtomicIsize = AtomicIsize::new(i32::MIN as isize);
static LAST_Y: AtomicIsize = AtomicIsize::new(0);
static COUNT: AtomicU32 = AtomicU32::new(0);

/// Where gesture messages are posted (the main window).
pub fn set_target(hwnd: HWND) {
    TARGET.store(hwnd.0 as isize, Ordering::Relaxed);
}

fn post(msg: u32, w: usize, l: isize) {
    let h = TARGET.load(Ordering::Relaxed);
    if h != 0 {
        unsafe {
            let _ = PostMessageW(Some(HWND(h as *mut _)), msg, WPARAM(w), LPARAM(l));
        }
    }
}

/// Counts a click at time `t` (ms) and position; returns true on the third quick click.
/// Pure, so it can be tested.
pub fn count_click(t: u32, x: i32, y: i32, max_gap_ms: u32, max_dist: i32) -> bool {
    let last_t = LAST_TIME.load(Ordering::Relaxed);
    let (lx, ly) = (LAST_X.load(Ordering::Relaxed) as i32, LAST_Y.load(Ordering::Relaxed) as i32);
    let near = (x as i64 - lx as i64).abs() <= max_dist as i64 && (y as i64 - ly as i64).abs() <= max_dist as i64;
    let quick = t.wrapping_sub(last_t) <= max_gap_ms;
    let n = if near && quick { COUNT.load(Ordering::Relaxed) + 1 } else { 1 };
    LAST_TIME.store(t, Ordering::Relaxed);
    LAST_X.store(x as isize, Ordering::Relaxed);
    LAST_Y.store(y as isize, Ordering::Relaxed);
    if n >= 3 {
        COUNT.store(0, Ordering::Relaxed); // a fourth click starts over
        true
    } else {
        COUNT.store(n, Ordering::Relaxed);
        false
    }
}

unsafe extern "system" fn mouse_proc(code: i32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    if code >= 0 && wparam.0 as u32 == WM_LBUTTONDOWN {
        let info = unsafe { &*(lparam.0 as *const MSLLHOOKSTRUCT) };
        let gap = unsafe { windows::Win32::UI::Input::KeyboardAndMouse::GetDoubleClickTime() };
        let dist = unsafe { GetSystemMetrics(SM_CXDOUBLECLK) }.max(4);
        if count_click(info.time, info.pt.x, info.pt.y, gap, dist) {
            let l = ((info.pt.y as u16 as isize) << 16) | (info.pt.x as u16 as isize);
            post(WM_AETHER_TRIPLE, 0, l);
        }
    }
    unsafe { CallNextHookEx(None, code, wparam, lparam) }
}

unsafe extern "system" fn key_proc(code: i32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    if code >= 0 && (wparam.0 as u32 == WM_KEYDOWN || wparam.0 as u32 == WM_SYSKEYDOWN) {
        let info = unsafe { &*(lparam.0 as *const KBDLLHOOKSTRUCT) };
        if info.vkCode == VK_ESCAPE.0 as u32 {
            post(WM_AETHER_ESC, 0, 0);
        }
    }
    unsafe { CallNextHookEx(None, code, wparam, lparam) }
}

fn set_hook(slot: &AtomicIsize, on: bool, kind: WINDOWS_HOOK_ID, proc: HOOKPROC) {
    let current = slot.load(Ordering::Relaxed);
    unsafe {
        if on && current == 0 {
            if let Ok(h) = SetWindowsHookExW(kind, proc, None, 0) {
                slot.store(h.0 as isize, Ordering::Relaxed);
            }
        } else if !on && current != 0 {
            let _ = UnhookWindowsHookEx(HHOOK(current as *mut _));
            slot.store(0, Ordering::Relaxed);
        }
    }
}

/// Installs or removes the triple-click hook. Call on the main (message loop) thread.
pub fn triple_click(on: bool) {
    set_hook(&MOUSE_HOOK, on, WH_MOUSE_LL, Some(mouse_proc));
}

/// Installs or removes the Esc hook. Call on the main thread; on only while speaking.
pub fn esc_watch(on: bool) {
    set_hook(&KEY_HOOK, on, WH_KEYBOARD_LL, Some(key_proc));
}

pub fn point_from(lparam: LPARAM) -> POINT {
    POINT { x: (lparam.0 & 0xFFFF) as i16 as i32, y: ((lparam.0 >> 16) & 0xFFFF) as i16 as i32 }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn three_quick_nearby_clicks_make_a_triple_click() {
        assert!(!count_click(1_000, 100, 100, 500, 4));
        assert!(!count_click(1_200, 101, 100, 500, 4));
        assert!(count_click(1_400, 102, 101, 500, 4));
        // slow clicks do not
        assert!(!count_click(5_000, 100, 100, 500, 4));
        assert!(!count_click(5_700, 100, 100, 500, 4));
        assert!(!count_click(6_400, 100, 100, 500, 4));
        // far-apart clicks do not
        assert!(!count_click(9_000, 100, 100, 500, 4));
        assert!(!count_click(9_100, 300, 100, 500, 4));
        assert!(!count_click(9_200, 500, 100, 500, 4));
    }
}
