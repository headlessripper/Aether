//! UI Automation: read the app's real text, with line positions.
//!
//! For a dragged box we take the text range from the box's first corner to its last,
//! snap it to whole lines, and keep only lines that actually sit inside the box (so a
//! box over one column of a two-column page does not read the other column). A fast path
//! skips line-by-line work when everything in the range is already inside the box.

use super::Rect;
use windows::Win32::Foundation::CloseHandle;
use windows::Win32::System::Com::{
    CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED, CoCreateInstance, CoInitializeEx,
};
use windows::Win32::System::Threading::{
    OpenProcess, PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION, QueryFullProcessImageNameW,
};
use windows::Win32::UI::Accessibility::*;
use windows::core::{Interface, PWSTR};

fn automation() -> Option<IUIAutomation> {
    unsafe {
        let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
        let auto: IUIAutomation = CoCreateInstance(&CUIAutomation8, None, CLSCTX_INPROC_SERVER)
            .or_else(|_| CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER))
            .ok()?;
        if let Ok(a2) = auto.cast::<IUIAutomation2>() {
            let _ = a2.SetConnectionTimeout(400);
            let _ = a2.SetTransactionTimeout(600);
        }
        Some(auto)
    }
}

pub fn process_name(pid: u32) -> Option<String> {
    unsafe {
        let h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid).ok()?;
        let mut buf = [0u16; 520];
        let mut size = buf.len() as u32;
        let ok = QueryFullProcessImageNameW(h, PROCESS_NAME_WIN32, PWSTR(buf.as_mut_ptr()), &mut size).is_ok();
        let _ = CloseHandle(h);
        if !ok {
            return None;
        }
        let path = String::from_utf16_lossy(&buf[..size as usize]);
        path.rsplit('\\').next().map(|s| s.to_lowercase())
    }
}

/// Walks up from an element to the nearest ancestor that exposes the Text pattern.
fn text_pattern(auto: &IUIAutomation, el: &IUIAutomationElement) -> Option<(IUIAutomationTextPattern, Rect)> {
    unsafe {
        let walker = auto.ControlViewWalker().ok()?;
        let mut cur = el.clone();
        for _ in 0..10 {
            if let Ok(tp) = cur.GetCurrentPatternAs::<IUIAutomationTextPattern>(UIA_TextPatternId) {
                let bounds = cur.CurrentBoundingRectangle().map(Rect::from_win).unwrap_or_default();
                return Some((tp, bounds));
            }
            match walker.GetParentElement(&cur) {
                Ok(p) => cur = p,
                Err(_) => break,
            }
        }
        None
    }
}

fn text_of(range: &IUIAutomationTextRange, max: i32) -> String {
    unsafe { range.GetText(max).map(|b| b.display().to_string()).unwrap_or_default() }
}


/// Selected text in the focused app, and that app's name.
pub fn selection() -> (String, Option<String>) {
    let Some(auto) = automation() else { return (String::new(), None) };
    unsafe {
        let Ok(focused) = auto.GetFocusedElement() else { return (String::new(), None) };
        let app = focused.CurrentProcessId().ok().and_then(|p| process_name(p as u32));
        let Some((tp, _)) = text_pattern(&auto, &focused) else { return (String::new(), app) };
        let Ok(ranges) = tp.GetSelection() else { return (String::new(), app) };
        let mut text = String::new();
        for i in 0..ranges.Length().unwrap_or(0) {
            if let Ok(r) = ranges.GetElement(i) {
                if !text.is_empty() {
                    text.push('\n');
                }
                text.push_str(&text_of(&r, 2_000_000));
            }
        }
        (text, app)
    }
}

