//! The capture overlay. Freezes the screen (one BitBlt), shows it dimmed, and lets the user
//! drag a box, click a paragraph, or Shift+click to read to the end. The frozen frame is what
//! OCR later reads, so what the user saw is exactly what gets read.
//!
//! Drawing is plain GDI and only repaints the area that changed, so dragging stays smooth even
//! on several 4K monitors.

use crate::capture::{self, Dib, Image};
use std::cell::RefCell;
use crate::ui::gfx::{self, Align, Font, Painter, R, theme};
use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, POINT, RECT, WPARAM};
use windows::Win32::Graphics::Gdi::{
    BeginPaint, BitBlt, CreateCompatibleDC, DeleteDC, EndPaint, GetMonitorInfoW,
    IntersectRect, InvalidateRect, MONITOR_DEFAULTTONEAREST, MONITORINFO,
    MonitorFromPoint, PAINTSTRUCT, SRCCOPY, SelectObject, UnionRect,
};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::HiDpi::GetDpiForMonitor;
use windows::Win32::UI::HiDpi::MDT_EFFECTIVE_DPI;
use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetKeyState, ReleaseCapture, SetCapture, SetFocus, VK_ESCAPE, VK_SHIFT,
};
use windows::Win32::UI::WindowsAndMessaging::{
    CS_HREDRAW, CS_VREDRAW, CreateWindowExW, DefWindowProcW, DestroyWindow, GetCursorPos,
    IDC_CROSS, LoadCursorW, RegisterClassW, SW_SHOW, SetForegroundWindow, ShowWindow, WM_ERASEBKGND,
    WM_KEYDOWN, WM_KILLFOCUS, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEMOVE, WM_PAINT, WM_RBUTTONUP,
    WNDCLASSW, WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_POPUP,
};
use windows::core::w;

/// What the user asked to read.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum SelectionKind {
    /// A dragged box.
    Region,
    /// A click: the paragraph under the point.
    Paragraph,
    /// Shift+click: from the point to the end of the document.
    ToEnd,
}

pub struct Selection {
    pub kind: SelectionKind,
    /// The box (Region) or a 1×1 rect at the click point (Paragraph/ToEnd), in screen pixels.
    pub rect: RECT,
    /// Pixels of the box, or of a band around the click point, from the frozen frame.
    pub image: Option<Image>,
}


struct State {
    hwnd: HWND,
    bright: Dib,
    dim: Dib,
    origin: POINT,
    start: Option<POINT>,
    current: POINT,
    hint: RECT,
    scale: f32,
    done: Option<Box<dyn FnOnce(Option<Selection>)>>,
}

thread_local! {
    static STATE: RefCell<Option<State>> = const { RefCell::new(None) };
}

pub fn is_open() -> bool {
    STATE.with(|s| s.borrow().is_some())
}

fn dpi_scale_at(p: POINT) -> f32 {
    unsafe {
        let mon = MonitorFromPoint(p, MONITOR_DEFAULTTONEAREST);
        let (mut x, mut y) = (96u32, 96u32);
        if GetDpiForMonitor(mon, MDT_EFFECTIVE_DPI, &mut x, &mut y).is_ok() {
            x as f32 / 96.0
        } else {
            1.0
        }
    }
}

fn monitor_rect_at(p: POINT) -> RECT {
    unsafe {
        let mon = MonitorFromPoint(p, MONITOR_DEFAULTTONEAREST);
        let mut info = MONITORINFO { cbSize: std::mem::size_of::<MONITORINFO>() as u32, ..Default::default() };
        let _ = GetMonitorInfoW(mon, &mut info);
        info.rcMonitor
    }
}

/// Opens the overlay. `done` runs on the UI thread with the selection, or None if cancelled.
pub fn open(done: impl FnOnce(Option<Selection>) + 'static) {
    if is_open() {
        return;
    }
    let vs = capture::virtual_screen();
    let Some(bright) = capture::grab(vs) else {
        crate::warn!("screen capture failed");
        done(None);
        return;
    };
    let Some(mut dim) = Dib::new(bright.x, bright.y, bright.w, bright.h) else {
        done(None);
        return;
    };
    // Darken to ~55% for the frozen backdrop.
    for (d, s) in dim.pixels_mut().chunks_exact_mut(4).zip(bright.pixels().chunks_exact(4)) {
        d[0] = ((s[0] as u16 * 140) >> 8) as u8;
        d[1] = ((s[1] as u16 * 140) >> 8) as u8;
        d[2] = ((s[2] as u16 * 140) >> 8) as u8;
        d[3] = 255;
    }

    let mut cursor = POINT::default();
    unsafe {
        let _ = GetCursorPos(&mut cursor);
    }
    let scale = dpi_scale_at(cursor);
    let mon = monitor_rect_at(cursor);
    let (hw, hh) = hint_size();
    let hint_w = (hw * scale) as i32;
    let hint_h = (hh * scale) as i32;
    let hint_x = (mon.left + mon.right) / 2 - hint_w / 2;
    let hint_y = mon.top + (28.0 * scale) as i32;
    let hint = RECT { left: hint_x, top: hint_y, right: hint_x + hint_w, bottom: hint_y + hint_h };

    unsafe {
        let instance = GetModuleHandleW(None).unwrap_or_default();
        let class = WNDCLASSW {
            style: CS_HREDRAW | CS_VREDRAW,
            lpfnWndProc: Some(wndproc),
            hInstance: instance.into(),
            hCursor: LoadCursorW(None, IDC_CROSS).unwrap_or_default(),
            lpszClassName: w!("AetherOverlay"),
            ..Default::default()
        };
        RegisterClassW(&class); // fails harmlessly if already registered
        let hwnd = match CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
            w!("AetherOverlay"),
            w!("Aether capture"),
            WS_POPUP,
            vs.left,
            vs.top,
            vs.right - vs.left,
            vs.bottom - vs.top,
            None,
            None,
            Some(instance.into()),
            None,
        ) {
            Ok(h) => h,
            Err(e) => {
                crate::warn!("overlay window failed: {e}");
                done(None);
                return;
            }
        };
        STATE.with(|s| {
            *s.borrow_mut() = Some(State {
                hwnd,
                bright,
                dim,
                origin: POINT { x: vs.left, y: vs.top },
                start: None,
                current: cursor,
                hint,
                scale,
                done: Some(Box::new(done)),
            })
        });
        let _ = ShowWindow(hwnd, SW_SHOW);
        let _ = SetForegroundWindow(hwnd);
        let _ = SetFocus(Some(hwnd));
    }
}

fn norm(a: POINT, b: POINT) -> RECT {
    RECT { left: a.x.min(b.x), top: a.y.min(b.y), right: a.x.max(b.x) + 1, bottom: a.y.max(b.y) + 1 }
}

fn to_client(r: RECT, origin: POINT) -> RECT {
    RECT { left: r.left - origin.x, top: r.top - origin.y, right: r.right - origin.x, bottom: r.bottom - origin.y }
}

fn inflate(r: RECT, by: i32) -> RECT {
    RECT { left: r.left - by, top: r.top - by, right: r.right + by, bottom: r.bottom + by }
}

fn finish(result: Option<(SelectionKind, RECT)>) {
    let taken = STATE.with(|s| s.borrow_mut().take());
    let Some(mut st) = taken else { return };
    unsafe {
        let _ = ReleaseCapture();
        let _ = DestroyWindow(st.hwnd);
    }
    let selection = result.map(|(kind, rect)| {
        let image = match kind {
            // A margin around the box so words it cuts through are read whole (then trimmed).
            SelectionKind::Region => {
                let s = st.scale;
                let (mx, my) = ((160.0 * s) as i32, (12.0 * s) as i32);
                st.bright.crop(RECT { left: rect.left - mx, top: rect.top - my, right: rect.right + mx, bottom: rect.bottom + my })
            }
            SelectionKind::ToEnd => {
                let s = st.scale;
                st.bright.crop(RECT { left: rect.left - (900.0 * s) as i32, top: rect.top - (260.0 * s) as i32, right: rect.left + (900.0 * s) as i32, bottom: i32::MAX / 2 })
            }
            _ => {
                // A band around the click point, for OCR when the app exposes no text.
                let s = st.scale;
                let band = RECT {
                    left: rect.left - (900.0 * s) as i32,
                    top: rect.top - (260.0 * s) as i32,
                    right: rect.left + (900.0 * s) as i32,
                    bottom: rect.top + (260.0 * s) as i32,
                };
                st.bright.crop(band)
            }
        };
        Selection { kind, rect, image }
    });
    let done = st.done.take();
    drop(st); // frees both full-screen bitmaps before extraction starts
    if let Some(done) = done {
        done(selection);
    }
}

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    let point = || {
        let x = (lparam.0 & 0xFFFF) as i16 as i32;
        let y = ((lparam.0 >> 16) & 0xFFFF) as i16 as i32;
        STATE.with(|s| {
            let o = s.borrow().as_ref().map(|st| st.origin).unwrap_or_default();
            POINT { x: x + o.x, y: y + o.y }
        })
    };
    match msg {
        WM_ERASEBKGND => LRESULT(1),
        WM_PAINT => {
            paint(hwnd);
            LRESULT(0)
        }
        WM_LBUTTONDOWN => {
            let p = point();
            STATE.with(|s| {
                if let Some(st) = s.borrow_mut().as_mut() {
                    st.start = Some(p);
                    st.current = p;
                }
            });
            unsafe {
                SetCapture(hwnd);
            }
            LRESULT(0)
        }
        WM_MOUSEMOVE => {
            let p = point();
            STATE.with(|s| {
                if let Some(st) = s.borrow_mut().as_mut() {
                    if let Some(start) = st.start {
                        let old = norm(start, st.current);
                        st.current = p;
                        let new = norm(start, p);
                        let mut dirty = RECT::default();
                        let pad = (8.0 * st.scale) as i32 + 4;
                        unsafe {
                            let _ = UnionRect(&mut dirty, &inflate(old, pad), &inflate(new, pad));
                            let _ = InvalidateRect(Some(hwnd), Some(&to_client(dirty, st.origin)), false);
                        }
                    }
                }
            });
            LRESULT(0)
        }
        WM_LBUTTONUP => {
            let p = point();
            let start = STATE.with(|s| s.borrow().as_ref().and_then(|st| st.start));
            if let Some(start) = start {
                let dragged = (p.x - start.x).abs() > 5 || (p.y - start.y).abs() > 5;
                let shift = unsafe { GetKeyState(VK_SHIFT.0 as i32) } < 0;
                let result = if dragged {
                    (SelectionKind::Region, norm(start, p))
                } else if shift {
                    (SelectionKind::ToEnd, RECT { left: p.x, top: p.y, right: p.x + 1, bottom: p.y + 1 })
                } else {
                    (SelectionKind::Paragraph, RECT { left: p.x, top: p.y, right: p.x + 1, bottom: p.y + 1 })
                };
                finish(Some(result));
            }
            LRESULT(0)
        }
        WM_RBUTTONUP => {
            finish(None);
            LRESULT(0)
        }
        WM_KEYDOWN if wparam.0 as u16 == VK_ESCAPE.0 => {
            finish(None);
            LRESULT(0)
        }
        WM_KILLFOCUS => {
            // Another window took focus (e.g. Alt+Tab): cancel rather than leave a frozen screen.
            let dragging = STATE.with(|s| s.borrow().as_ref().map(|st| st.start.is_some()).unwrap_or(false));
            if !dragging {
                finish(None);
            }
            LRESULT(0)
        }
        _ => unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) },
    }
}

fn paint(hwnd: HWND) {
    STATE.with(|s| {
        let guard = s.borrow();
        let Some(st) = guard.as_ref() else { return };
        unsafe {
            let mut ps = PAINTSTRUCT::default();
            let hdc = BeginPaint(hwnd, &mut ps);
            let area = ps.rcPaint;
            let mem = CreateCompatibleDC(Some(hdc));

            // 1. dimmed frozen frame
            let old = SelectObject(mem, st.dim.bitmap.into());
            let _ = BitBlt(hdc, area.left, area.top, area.right - area.left, area.bottom - area.top,
                Some(mem), area.left, area.top, SRCCOPY);

            // 2. the selection at full brightness
            if let Some(start) = st.start {
                let sel = to_client(norm(start, st.current), st.origin);
                let mut clip = RECT::default();
                if IntersectRect(&mut clip, &sel, &area).as_bool() {
                    SelectObject(mem, st.bright.bitmap.into());
                    let _ = BitBlt(hdc, clip.left, clip.top, clip.right - clip.left, clip.bottom - clip.top,
                        Some(mem), clip.left, clip.top, SRCCOPY);
                }
            }
            SelectObject(mem, old);
            let _ = DeleteDC(mem);

            // 3. brackets and the hint bar, anti-aliased, over the pixels just drawn
            let hint = to_client(st.hint, st.origin);
            let sel = st.start.map(|start| to_client(norm(start, st.current), st.origin));
            gfx::draw_on_dc(hdc, area, st.scale, |p| {
                if let Some(sel) = sel {
                    draw_brackets(p, sel, st.scale);
                }
                draw_hint(p, hint, st.scale);
            });
            let _ = EndPaint(hwnd, &ps);
        }
    });
}

/// Ion corner brackets around the selection (client pixels in, DIPs drawn).
fn draw_brackets(p: &Painter, r: RECT, scale: f32) {
    let (l, t, rr, b) = (r.left as f32 / scale, r.top as f32 / scale, r.right as f32 / scale, r.bottom as f32 / scale);
    let len = 20.0f32.min((rr - l) / 3.0).min((b - t) / 3.0).max(3.0);
    let c = theme::FOREGROUND;
    for (p0, p1, p2) in [
        ((l, t + len), (l, t), (l + len, t)),
        ((rr - len, t), (rr, t), (rr, t + len)),
        ((rr, b - len), (rr, b), (rr - len, b)),
        ((l + len, b), (l, b), (l, b - len)),
    ] {
        p.line(p0, p1, 2.5, c);
        p.line(p1, p2, 2.5, c);
    }
}

/// The hint bar's pieces: plain words and key chips.
const HINT: &[(&str, bool)] = &[
    ("Drag over text to read it", false),
    ("·", false),
    ("Click a paragraph", false),
    ("·", false),
    ("Shift-click to read to the end", false),
    ("Esc", true),
];

fn hint_piece_width(text: &str, key: bool) -> f32 {
    if key { gfx::measure(text, Font::Text, 11.0, 400) + 12.0 } else { gfx::measure(text, Font::Text, 12.5, 400) }
}

/// Size of the hint bar in DIPs.
pub fn hint_size() -> (f32, f32) {
    let gap = 6.0;
    let content: f32 = HINT.iter().map(|(t, k)| hint_piece_width(t, *k)).sum::<f32>() + gap * (HINT.len() as f32 - 1.0);
    (14.0 + 16.0 + 12.0 + content + 14.0, 40.0)
}

/// The hint bar, a shadcn-style glass pill (client pixels in, DIPs drawn).
fn draw_hint(p: &Painter, r: RECT, scale: f32) {
    let box_ = R::new(r.left as f32 / scale, r.top as f32 / scale, (r.right - r.left) as f32 / scale, (r.bottom - r.top) as f32 / scale);
    p.fill(box_, 10.0, theme::POPOVER.alpha(0.96));
    p.stroke(box_, 10.0, 1.0, theme::BORDER);
    p.mark(box_.x + 14.0, box_.y + (box_.h - 16.0) / 2.0, 16.0, theme::FOREGROUND, theme::BRAND);
    let mut x = box_.x + 14.0 + 16.0 + 12.0;
    let cy = box_.y + box_.h / 2.0;
    for (text, key) in HINT {
        let w = hint_piece_width(text, *key);
        if *key {
            p.kbd(text, x + w, cy);
        } else {
            let color = if *text == "·" { theme::SUBTLE } else { theme::MUTED };
            p.text(text, R::new(x, box_.y, w + 2.0, box_.h), Font::Text, 12.5, 400, Align::Left, color);
        }
        x += w + 6.0;
    }
}
