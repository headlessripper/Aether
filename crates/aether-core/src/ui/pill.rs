//! The reading bar: a small glass pill at the bottom of the screen while Aether reads, with
//! Pause/Resume and Stop, so nobody needs to remember a shortcut. It never takes focus.

use super::gfx::{Align, Font, Painter, R, WindowTarget, glyph, theme};
use super::window;
use crate::speech::State;
use std::cell::RefCell;
use std::rc::Rc;
use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, POINT, RECT, WPARAM};
use windows::Win32::Graphics::Gdi::{BeginPaint, EndPaint, InvalidateRect, PAINTSTRUCT};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::HiDpi::GetDpiForWindow;
use windows::Win32::UI::Input::KeyboardAndMouse::{TME_LEAVE, TRACKMOUSEEVENT, TrackMouseEvent};
use windows::Win32::UI::WindowsAndMessaging::*;
use windows::core::w;

const W: f32 = 212.0;
const H: f32 = 44.0;
const TIMER: usize = 1;

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum PillAction {
    TogglePause,
    Stop,
}

struct St {
    hwnd: HWND,
    state: State,
    hover: Option<PillAction>,
    tracking: bool,
    phase: f32,
    glass: bool,
    target: WindowTarget,
    on_action: Rc<dyn Fn(PillAction)>,
}

thread_local! {
    static ST: RefCell<Option<St>> = const { RefCell::new(None) };
}

fn buttons() -> [(PillAction, R); 2] {
    [(PillAction::TogglePause, R::new(W - 74.0, 8.0, 28.0, 28.0)), (PillAction::Stop, R::new(W - 40.0, 8.0, 28.0, 28.0))]
}

/// Shows, updates or hides the bar for a reading state.
pub fn set_state(state: State, glass: bool, on_action: impl Fn(PillAction) + 'static) {
    if state == State::Idle {
        hide();
        return;
    }
    let existing = ST.with(|s| {
        let mut g = s.borrow_mut();
        let st = g.as_mut()?;
        st.state = state;
        Some(st.hwnd)
    });
    if let Some(h) = existing {
        unsafe {
            let _ = InvalidateRect(Some(h), None, false);
        }
        return;
    }
    unsafe {
        let instance = GetModuleHandleW(None).unwrap_or_default();
        let class = WNDCLASSW {
            lpfnWndProc: Some(wndproc),
            hInstance: instance.into(),
            lpszClassName: w!("AetherReadingBar"),
            hCursor: LoadCursorW(None, IDC_ARROW).unwrap_or_default(),
            ..Default::default()
        };
        RegisterClassW(&class);
        // Bottom centre of the screen the user is working on.
        let mut cursor = POINT::default();
        let _ = GetCursorPos(&mut cursor);
        let work = window::work_area_at(cursor);
        let scale = window::dpi_at(cursor) as f32 / 96.0;
        let (w, h) = ((W * scale) as i32, (H * scale) as i32);
        let x = (work.left + work.right) / 2 - w / 2;
        let y = work.bottom - h - (20.0 * scale) as i32;
        let Ok(hwnd) = CreateWindowExW(
            WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE,
            w!("AetherReadingBar"),
            w!("Aether is reading"),
            WS_POPUP,
            x,
            y,
            w,
            h,
            None,
            None,
            Some(instance.into()),
            None,
        ) else {
            return;
        };
        let glass = window::style_panel(hwnd, glass);
        ST.with(|s| {
            *s.borrow_mut() = Some(St {
                hwnd,
                state,
                hover: None,
                tracking: false,
                phase: 0.0,
                glass,
                target: WindowTarget::new(hwnd),
                on_action: Rc::new(on_action),
            })
        });
        let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
        SetTimer(Some(hwnd), TIMER, 50, None);
    }
}

pub fn hide() {
    if let Some(h) = ST.with(|s| s.borrow_mut().take().map(|st| st.hwnd)) {
        unsafe {
            let _ = DestroyWindow(h);
        }
    }
}

fn draw(p: &Painter, st: &St) {
    let full = R::new(0.0, 0.0, W, H);
    p.fill(full, 0.0, if st.glass { theme::POPOVER.alpha(0.88) } else { theme::POPOVER });
    // Live level bars (gentle motion while reading, still while paused).
    let reading = st.state == State::Speaking;
    for i in 0..4 {
        let t = st.phase + i as f32 * 1.3;
        let level = if reading { 0.35 + 0.65 * (0.5 + 0.5 * t.sin()) * (0.6 + 0.4 * (t * 0.37).cos()) } else { 0.3 };
        let bh = 3.0 + 12.0 * level;
        let x = 17.0 + i as f32 * 5.0;
        p.line((x, H / 2.0 - bh / 2.0), (x, H / 2.0 + bh / 2.0), 2.0, if reading { theme::FOREGROUND } else { theme::SUBTLE });
    }
    let label = match st.state {
        State::Starting => "Starting…",
        State::Paused => "Paused",
        _ => "Reading",
    };
    p.text(label, R::new(44.0, 0.0, 90.0, H), Font::Text, 12.5, 500, Align::Left, theme::FOREGROUND);
    for (action, r) in buttons() {
        let hot = st.hover == Some(action);
        if hot {
            p.fill(r, 6.0, theme::ACCENT_STRONG);
        }
        p.stroke(r, 6.0, 1.0, theme::BORDER);
        match action {
            PillAction::TogglePause => p.icon(if st.state == State::Paused { glyph::PLAY } else { glyph::PAUSE }, r, 12.0, theme::FOREGROUND),
            PillAction::Stop => p.stop_mark(r),
        }
    }
}

fn at(hwnd: HWND, lparam: LPARAM) -> Option<PillAction> {
    let scale = unsafe { GetDpiForWindow(hwnd) } as f32 / 96.0;
    let x = (lparam.0 & 0xFFFF) as i16 as f32 / scale;
    let y = ((lparam.0 >> 16) & 0xFFFF) as i16 as f32 / scale;
    buttons().into_iter().find(|(_, r)| r.contains(x, y)).map(|(a, _)| a)
}

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    match msg {
        WM_MOUSEACTIVATE => LRESULT(MA_NOACTIVATE as isize),
        WM_PAINT => {
            unsafe {
                let mut ps = PAINTSTRUCT::default();
                let _ = BeginPaint(hwnd, &mut ps);
                let dpi = GetDpiForWindow(hwnd) as f32;
                let mut rc = RECT::default();
                let _ = GetClientRect(hwnd, &mut rc);
                ST.with(|s| {
                    if let Some(st) = s.borrow_mut().as_mut() {
                        let mut target = std::mem::replace(&mut st.target, WindowTarget::new(hwnd));
                        target.draw(dpi, (rc.right as u32, rc.bottom as u32), |p| draw(p, st));
                        st.target = target;
                    }
                });
                let _ = EndPaint(hwnd, &ps);
            }
            LRESULT(0)
        }
        WM_TIMER => {
            ST.with(|s| {
                if let Some(st) = s.borrow_mut().as_mut() {
                    if st.state == State::Speaking {
                        st.phase += 0.35;
                        unsafe {
                            let _ = InvalidateRect(Some(hwnd), None, false);
                        }
                    }
                }
            });
            LRESULT(0)
        }
        WM_MOUSEMOVE => {
            let hit = at(hwnd, lparam);
            ST.with(|s| {
                if let Some(st) = s.borrow_mut().as_mut() {
                    if !st.tracking {
                        let mut tme = TRACKMOUSEEVENT { cbSize: std::mem::size_of::<TRACKMOUSEEVENT>() as u32, dwFlags: TME_LEAVE, hwndTrack: hwnd, dwHoverTime: 0 };
                        unsafe {
                            let _ = TrackMouseEvent(&mut tme);
                        }
                        st.tracking = true;
                    }
                    if st.hover != hit {
                        st.hover = hit;
                        unsafe {
                            let _ = InvalidateRect(Some(hwnd), None, false);
                        }
                    }
                }
            });
            LRESULT(0)
        }
        0x02A3 /* WM_MOUSELEAVE */ => {
            ST.with(|s| {
                if let Some(st) = s.borrow_mut().as_mut() {
                    st.tracking = false;
                    st.hover = None;
                }
            });
            unsafe {
                let _ = InvalidateRect(Some(hwnd), None, false);
            }
            LRESULT(0)
        }
        WM_LBUTTONUP => {
            if let Some(a) = at(hwnd, lparam) {
                let cb = ST.with(|s| s.borrow().as_ref().map(|st| st.on_action.clone()));
                if let Some(cb) = cb {
                    cb(a);
                }
            }
            LRESULT(0)
        }
        WM_DESTROY => {
            unsafe {
                let _ = KillTimer(Some(hwnd), TIMER);
            }
            LRESULT(0)
        }
        _ => unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) },
    }
}
