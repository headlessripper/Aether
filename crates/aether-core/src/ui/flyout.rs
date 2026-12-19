//! The tray flyout: Aether's quick panel, replacing the plain Windows menu. A dark glass card
//! in the shadcn/ui style with the main actions, voice and speed, and the ease-of-access
//! switches. Mouse and keyboard (arrows, Enter, Esc) both work.

use super::gfx::{self, Align, Color, Font, Painter, R, WindowTarget, glyph, theme};
use super::window;
use crate::speech::State;
use std::cell::RefCell;
use std::rc::Rc;
use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, POINT, RECT, WPARAM};
use windows::Win32::Graphics::Gdi::{BeginPaint, EndPaint, InvalidateRect, PAINTSTRUCT};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::HiDpi::GetDpiForWindow;
use windows::Win32::UI::Input::KeyboardAndMouse::{TME_LEAVE, TRACKMOUSEEVENT, TrackMouseEvent, VK_DOWN, VK_ESCAPE, VK_LEFT, VK_RETURN, VK_RIGHT, VK_SPACE, VK_TAB, VK_UP};
use windows::Win32::UI::WindowsAndMessaging::*;
use windows::core::w;

pub const WIDTH: f32 = 296.0;
const PAD: f32 = 6.0;
const ROW: f32 = 32.0;
pub const SPEEDS: [f32; 12] = [0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.3, 1.4, 1.5, 1.75, 2.0];

#[derive(Clone)]
pub struct Model {
    pub state: State,
    pub voice: String,
    pub voices: Vec<String>,
    pub speed: f32,
    pub hotkey_read: String,
    pub hotkey_selection: String,
    pub hotkey_pause: String,
    pub hotkey_voice: String,
    pub triple_click: bool,
    pub stop_by_voice: bool,
    pub start_with_windows: bool,
    pub glass: bool,
}

#[derive(Clone, Debug, PartialEq)]
pub enum Action {
    ReadArea,
    ReadSelection,
    TogglePause,
    Stop,
    SetVoice(String),
    SetSpeed(f32),
    ToggleTripleClick,
    ToggleStopByVoice,
    ToggleStartup,
    OpenStudio,
    Talk,
    Quit,
}

#[derive(Clone, Copy, PartialEq)]
enum Page {
    Main,
    Voices,
}

#[derive(Clone, Debug, PartialEq)]
enum Hit {
    Act(Action, bool), // the action, and whether it closes the panel
    OpenVoices,
    Back,
}

#[derive(Clone)]
enum Kind {
    Header,
    Section(&'static str),
    Separator,
    Row { icon: char, label: &'static str, keys: String },
    Value { icon: char, label: &'static str, value: String },
    Stepper { icon: char, label: &'static str, value: String },
    StepButton(char),
    Toggle { label: &'static str, hint: &'static str, on: bool },
    Footer(char, &'static str),
    StatusButton(char),
    VoiceItem { id: String, on: bool },
    BackHeader,
}

#[derive(Clone)]
struct Item {
    rect: R,
    kind: Kind,
    hit: Option<Hit>,
}

struct St {
    hwnd: HWND,
    model: Model,
    page: Page,
    scroll: f32,
    hover: Option<usize>,
    focus: Option<usize>,
    glass: bool,
    target: WindowTarget,
    on_action: Rc<dyn Fn(Action)>,
    tracking: bool,
}

thread_local! {
    static ST: RefCell<Option<St>> = const { RefCell::new(None) };
}

pub fn is_open() -> bool {
    ST.with(|s| s.borrow().is_some())
}

/// Shows the flyout near `anchor` (usually the cursor on the tray icon).
pub fn open(anchor: POINT, model: Model, on_action: impl Fn(Action) + 'static) {
    close();
    unsafe {
        let instance = GetModuleHandleW(None).unwrap_or_default();
        let class = WNDCLASSW {
            lpfnWndProc: Some(wndproc),
            hInstance: instance.into(),
            lpszClassName: w!("AetherFlyout"),
            hCursor: LoadCursorW(None, IDC_ARROW).unwrap_or_default(),
            ..Default::default()
        };
        RegisterClassW(&class);
        let dpi = window::dpi_at(anchor) as f32;
        let (_, h) = layout(&model, Page::Main, 0.0);
        let size = ((WIDTH * dpi / 96.0) as i32, (h * dpi / 96.0) as i32);
        let pos = window::place_near_tray(anchor, size, (12.0 * dpi / 96.0) as i32);
        let Ok(hwnd) = CreateWindowExW(
            WS_EX_TOOLWINDOW | WS_EX_TOPMOST,
            w!("AetherFlyout"),
            w!("Aether"),
            WS_POPUP,
            pos.x,
            pos.y,
            size.0,
            size.1,
            None,
            None,
            Some(instance.into()),
            None,
        ) else {
            return;
        };
        let glass = window::style_panel(hwnd, model.glass);
        ST.with(|s| {
            *s.borrow_mut() = Some(St {
                hwnd,
                model,
                page: Page::Main,
                scroll: 0.0,
                hover: None,
                focus: None,
                glass,
                target: WindowTarget::new(hwnd),
                on_action: Rc::new(on_action),
                tracking: false,
            })
        });
        let _ = ShowWindow(hwnd, SW_SHOW);
        let _ = SetForegroundWindow(hwnd);
    }
}

pub fn close() {
    let hwnd = ST.with(|s| s.borrow_mut().take().map(|st| st.hwnd));
    if let Some(h) = hwnd {
        unsafe {
            let _ = DestroyWindow(h);
        }
    }
}

/// Updates the panel when Aether's state changes while it is open (e.g. reading finished).
pub fn update(model: Model) {
    let hwnd = ST.with(|s| {
        let mut g = s.borrow_mut();
        let st = g.as_mut()?;
        st.model = model;
        Some(st.hwnd)
    });
    if let Some(h) = hwnd {
        resize(h);
    }
}

fn status(state: State) -> (&'static str, Color) {
    match state {
        State::Idle => ("Ready", theme::AURORA),
        State::Starting => ("Starting", theme::EMBER),
        State::Speaking => ("Reading", theme::BRAND),
        State::Paused => ("Paused", theme::EMBER),
    }
}

/// Friendly name for a Kokoro voice id: "af_heart" → ("Heart", "American English · female").
pub fn voice_label(id: &str) -> (String, String) {
    let mut parts = id.splitn(2, '_');
    let code = parts.next().unwrap_or("");
    let name = parts.next().unwrap_or(id);
    let mut c = code.chars();
    let lang = match c.next() {
        Some('a') => "American English",
        Some('b') => "British English",
        Some('e') => "Spanish",
        Some('f') => "French",
        Some('h') => "Hindi",
        Some('i') => "Italian",
        Some('j') => "Japanese",
        Some('p') => "Portuguese",
        Some('z') => "Mandarin",
        _ => "",
    };
    let gender = match c.next() {
        Some('f') => "female",
        Some('m') => "male",
        _ => "",
    };
    let mut pretty = name.replace('_', " ");
    if let Some(first) = pretty.get(0..1) {
        pretty = first.to_uppercase() + &pretty[1..];
    }
    let detail = match (lang.is_empty(), gender.is_empty()) {
        (false, false) => format!("{lang} · {gender}"),
        (false, true) => lang.to_string(),
        _ => String::new(),
    };
    (pretty, detail)
}

/// "1.0×", "1.25×".
pub fn speed_label(speed: f32) -> String {
    if ((speed * 100.0).round() as i32) % 10 != 0 { format!("{speed:.2}×") } else { format!("{speed:.1}×") }
}

fn speed_step(speed: f32, delta: i32) -> f32 {
    let i = SPEEDS.iter().position(|v| (v - speed).abs() < 0.03).map(|i| i as i32).unwrap_or_else(|| {
        SPEEDS.iter().position(|v| *v > speed).map(|i| i as i32 - (delta > 0) as i32).unwrap_or(SPEEDS.len() as i32 - 1)
    });
    SPEEDS[(i + delta).clamp(0, SPEEDS.len() as i32 - 1) as usize]
}

fn layout(m: &Model, page: Page, scroll: f32) -> (Vec<Item>, f32) {
    let mut items = Vec::new();
    let inner = WIDTH - 2.0 * PAD;
    let mut y = PAD;
    let push = |items: &mut Vec<Item>, h: f32, kind: Kind, hit: Option<Hit>, y: &mut f32| {
        items.push(Item { rect: R::new(PAD, *y, inner, h), kind, hit });
        *y += h;
    };
    match page {
        Page::Main => {
            push(&mut items, 40.0, Kind::Header, None, &mut y);
            if m.state != State::Idle {
                let paused = m.state == State::Paused;
                let x = PAD + inner - 2.0 * 28.0 - 6.0;
                items.push(Item {
                    rect: R::new(x, PAD + 6.0, 28.0, 28.0),
                    kind: Kind::StatusButton(if paused { glyph::PLAY } else { glyph::PAUSE }),
                    hit: Some(Hit::Act(Action::TogglePause, false)),
                });
                items.push(Item { rect: R::new(x + 30.0, PAD + 6.0, 28.0, 28.0), kind: Kind::StatusButton(glyph::STOP), hit: Some(Hit::Act(Action::Stop, false)) });
            }
            push(&mut items, 9.0, Kind::Separator, None, &mut y);
            push(&mut items, ROW, Kind::Row { icon: glyph::SELECT_AREA, label: "Read an area", keys: m.hotkey_read.clone() }, Some(Hit::Act(Action::ReadArea, true)), &mut y);
            push(&mut items, ROW, Kind::Row { icon: glyph::TEXT, label: "Read selected text", keys: m.hotkey_selection.clone() }, Some(Hit::Act(Action::ReadSelection, true)), &mut y);
            push(&mut items, ROW, Kind::Row { icon: glyph::PAUSE, label: "Pause or resume", keys: m.hotkey_pause.clone() }, Some(Hit::Act(Action::TogglePause, false)), &mut y);
            push(&mut items, ROW, Kind::Row { icon: '\u{E720}', label: "Talk to Aether", keys: m.hotkey_voice.clone() }, Some(Hit::Act(Action::Talk, true)), &mut y);
            push(&mut items, 9.0, Kind::Separator, None, &mut y);
            push(&mut items, ROW, Kind::Value { icon: glyph::VOICE, label: "Voice", value: voice_label(&m.voice).0 }, Some(Hit::OpenVoices), &mut y);
            push(&mut items, ROW, Kind::Stepper { icon: '\u{EC4A}', label: "Speed", value: speed_label(m.speed) }, None, &mut y);
            let cy = y - ROW / 2.0;
            let right = PAD + inner - 6.0;
            items.push(Item { rect: R::new(right - 24.0, cy - 12.0, 24.0, 24.0), kind: Kind::StepButton(glyph::ADD), hit: Some(Hit::Act(Action::SetSpeed(speed_step(m.speed, 1)), false)) });
            items.push(Item { rect: R::new(right - 24.0 - 48.0 - 24.0, cy - 12.0, 24.0, 24.0), kind: Kind::StepButton(glyph::REMOVE), hit: Some(Hit::Act(Action::SetSpeed(speed_step(m.speed, -1)), false)) });
            push(&mut items, 9.0, Kind::Separator, None, &mut y);
            push(&mut items, 28.0, Kind::Section("Options"), None, &mut y);
            push(&mut items, 44.0, Kind::Toggle { label: "Triple-click to read", hint: "Opens drag-to-read anywhere", on: m.triple_click }, Some(Hit::Act(Action::ToggleTripleClick, false)), &mut y);
            push(&mut items, 44.0, Kind::Toggle { label: "Stop when I speak", hint: "Uses the microphone only while reading", on: m.stop_by_voice }, Some(Hit::Act(Action::ToggleStopByVoice, false)), &mut y);
            push(&mut items, 44.0, Kind::Toggle { label: "Start with Windows", hint: "Ready in the tray after you sign in", on: m.start_with_windows }, Some(Hit::Act(Action::ToggleStartup, false)), &mut y);
            push(&mut items, 9.0, Kind::Separator, None, &mut y);
            items.push(Item { rect: R::new(PAD, y, 150.0, ROW), kind: Kind::Footer(glyph::SETTINGS, "Aether Studio"), hit: Some(Hit::Act(Action::OpenStudio, true)) });
            items.push(Item { rect: R::new(PAD + inner - 72.0, y, 72.0, ROW), kind: Kind::Footer(glyph::POWER, "Quit"), hit: Some(Hit::Act(Action::Quit, true)) });
            y += ROW + PAD;
        }
        Page::Voices => {
            push(&mut items, 40.0, Kind::BackHeader, Some(Hit::Back), &mut y);
            push(&mut items, 9.0, Kind::Separator, None, &mut y);
            let list_top = y;
            let visible = VISIBLE;
            let mut ly = list_top - scroll;
            for v in &m.voices {
                let r = R::new(PAD, ly, inner, VOICE_ROW);
                if r.bottom() > list_top && r.y < list_top + visible {
                    items.push(Item { rect: r, kind: Kind::VoiceItem { id: v.clone(), on: *v == m.voice }, hit: Some(Hit::Act(Action::SetVoice(v.clone()), false)) });
                }
                ly += VOICE_ROW;
            }
            y = list_top + visible.min(m.voices.len() as f32 * VOICE_ROW) + PAD;
        }
    }
    (items, y)
}

const VOICE_ROW: f32 = 40.0;
const VISIBLE: f32 = 360.0;

fn max_scroll(m: &Model) -> f32 {
    (m.voices.len() as f32 * VOICE_ROW - VISIBLE).max(0.0)
}

fn draw(p: &Painter, st: &St, items: &[Item], height: f32) {
    let bg = if st.glass { theme::POPOVER.alpha(0.88) } else { theme::POPOVER };
    p.fill(R::new(0.0, 0.0, WIDTH, height), 0.0, bg);
    let m = &st.model;
    for (i, it) in items.iter().enumerate() {
        let hot = st.hover == Some(i) || st.focus == Some(i);
        let r = it.rect;
        let icon_box = R::new(r.x + 6.0, r.y, 22.0, r.h);
        match &it.kind {
            Kind::Header => {
                p.mark(r.x + 9.0, r.y + 11.0, 18.0, theme::FOREGROUND, theme::BRAND);
                p.text("Aether", R::new(r.x + 36.0, r.y, 80.0, r.h), Font::Display, 14.0, 600, Align::Left, theme::FOREGROUND);
                let (label, dot) = status(m.state);
                // Status sits at the right; while reading, the buttons take that place.
                let right = if m.state == State::Idle { r.right() - 8.0 } else { r.right() - 2.0 * 28.0 - 16.0 };
                let tw = gfx::measure(label, Font::Text, 12.0, 400);
                p.text(label, R::new(right - tw, r.y, tw + 2.0, r.h), Font::Text, 12.0, 400, Align::Left, theme::MUTED);
                p.circle(right - tw - 9.0, r.y + r.h / 2.0, 3.0, dot);
            }
            Kind::StatusButton(g) => {
                if hot {
                    p.fill(r, 6.0, theme::ACCENT_STRONG);
                }
                p.stroke(r, 6.0, 1.0, theme::BORDER);
                if *g == glyph::STOP {
                    p.stop_mark(r);
                } else {
                    p.icon(*g, r, 12.0, theme::FOREGROUND);
                }
            }
            Kind::Section(label) => {
                p.text(label, R::new(r.x + 8.0, r.y + 6.0, r.w, r.h - 6.0), Font::Text, 11.5, 500, Align::Left, theme::SUBTLE);
            }
            Kind::Separator => p.fill(R::new(0.0, r.y + 4.0, WIDTH, 1.0), 0.0, theme::BORDER),
            Kind::Row { icon, label, keys } => {
                if hot {
                    p.fill(r, 6.0, theme::ACCENT);
                }
                p.icon(*icon, icon_box, 14.0, if hot { theme::FOREGROUND } else { theme::MUTED });
                p.text(label, R::new(r.x + 36.0, r.y, 150.0, r.h), Font::Text, 13.0, 400, Align::Left, theme::FOREGROUND);
                p.kbd(keys, r.right() - 6.0, r.y + r.h / 2.0);
            }
            Kind::Value { icon, label, value } => {
                if hot {
                    p.fill(r, 6.0, theme::ACCENT);
                }
                p.icon(*icon, icon_box, 14.0, if hot { theme::FOREGROUND } else { theme::MUTED });
                p.text(label, R::new(r.x + 36.0, r.y, 100.0, r.h), Font::Text, 13.0, 400, Align::Left, theme::FOREGROUND);
                p.text(value, R::new(r.x + 110.0, r.y, r.w - 138.0, r.h), Font::Text, 13.0, 400, Align::Right, theme::MUTED);
                p.icon(glyph::CHEVRON_RIGHT, R::new(r.right() - 26.0, r.y, 20.0, r.h), 9.0, theme::SUBTLE);
            }
            Kind::Stepper { icon, label, value } => {
                p.icon(*icon, icon_box, 14.0, theme::MUTED);
                p.text(label, R::new(r.x + 36.0, r.y, 100.0, r.h), Font::Text, 13.0, 400, Align::Left, theme::FOREGROUND);
                let right = r.right() - 6.0;
                p.text(value, R::new(right - 24.0 - 48.0, r.y, 48.0, r.h), Font::Text, 12.5, 500, Align::Center, theme::FOREGROUND);
            }
            Kind::StepButton(g) => {
                if hot {
                    p.fill(r, 6.0, theme::ACCENT_STRONG);
                }
                p.stroke(r, 6.0, 1.0, theme::BORDER);
                p.icon(*g, r, 10.0, theme::FOREGROUND);
            }
            Kind::Toggle { label, hint, on } => {
                if hot {
                    p.fill(r, 6.0, theme::ACCENT);
                }
                p.text(label, R::new(r.x + 8.0, r.y + 5.0, r.w - 60.0, 19.0), Font::Text, 13.0, 400, Align::Left, theme::FOREGROUND);
                p.text(hint, R::new(r.x + 8.0, r.y + 23.0, r.w - 60.0, 15.0), Font::Text, 11.5, 400, Align::Left, theme::MUTED);
                p.switch(r.right() - 40.0, r.y + r.h / 2.0, *on);
            }
            Kind::Footer(g, label) => {
                if hot {
                    p.fill(r, 6.0, theme::ACCENT);
                }
                let c = if hot { theme::FOREGROUND } else { theme::MUTED };
                p.icon(*g, icon_box, 13.0, c);
                p.text(label, R::new(r.x + 34.0, r.y, r.w - 36.0, r.h), Font::Text, 12.5, 400, Align::Left, c);
            }
            Kind::BackHeader => {
                if hot {
                    p.fill(r, 6.0, theme::ACCENT);
                }
                p.icon(glyph::CHEVRON_LEFT, icon_box, 10.0, theme::MUTED);
                p.text("Voice", R::new(r.x + 34.0, r.y, 200.0, r.h), Font::Display, 14.0, 600, Align::Left, theme::FOREGROUND);
                let n = format!("{} voices", m.voices.len());
                p.text(&n, R::new(r.x, r.y, r.w - 10.0, r.h), Font::Text, 12.0, 400, Align::Right, theme::MUTED);
            }
            Kind::VoiceItem { id, on } => {
                if hot || *on {
                    p.fill(r, 6.0, if *on { theme::ACCENT_STRONG } else { theme::ACCENT });
                }
                let (name, detail) = voice_label(id);
                p.text(&name, R::new(r.x + 10.0, r.y + 3.0, r.w - 50.0, 19.0), Font::Text, 13.0, 400, Align::Left, theme::FOREGROUND);
                p.text(&detail, R::new(r.x + 10.0, r.y + 21.0, r.w - 50.0, 15.0), Font::Text, 11.5, 400, Align::Left, theme::MUTED);
                if *on {
                    p.icon(glyph::CHECK, R::new(r.right() - 30.0, r.y, 22.0, r.h), 11.0, theme::FOREGROUND);
                }
            }
        }
    }
}

fn resize(hwnd: HWND) {
    let h = ST.with(|s| s.borrow().as_ref().map(|st| layout(&st.model, st.page, st.scroll).1));
    let Some(h) = h else { return };
    unsafe {
        let dpi = GetDpiForWindow(hwnd) as f32;
        let mut r = RECT::default();
        let _ = GetWindowRect(hwnd, &mut r);
        let new_h = (h * dpi / 96.0) as i32;
        if new_h != r.bottom - r.top {
            // Keep the edge nearest the taskbar where it is.
            let anchor_bottom = r.bottom;
            let work = window::work_area_at(POINT { x: r.left, y: r.top });
            let top = if (work.bottom - anchor_bottom) < 40 { anchor_bottom - new_h } else { r.top };
            let _ = SetWindowPos(hwnd, None, r.left, top, r.right - r.left, new_h, SWP_NOZORDER | SWP_NOACTIVATE);
        }
        let _ = InvalidateRect(Some(hwnd), None, false);
    }
}

fn hit_at(x: f32, y: f32) -> Option<usize> {
    ST.with(|s| {
        let g = s.borrow();
        let st = g.as_ref()?;
        let (items, _) = layout(&st.model, st.page, st.scroll);
        // Later items sit on top (status buttons, speed chips).
        items.iter().enumerate().rev().find(|(_, it)| it.hit.is_some() && it.rect.contains(x, y)).map(|(i, _)| i)
    })
}

fn activate(index: usize) {
    let hit = ST.with(|s| {
        let g = s.borrow();
        let st = g.as_ref()?;
        let (items, _) = layout(&st.model, st.page, st.scroll);
        items.get(index).and_then(|i| i.hit.clone())
    });
    let Some(hit) = hit else { return };
    let hwnd = ST.with(|s| s.borrow().as_ref().map(|st| st.hwnd));
    match hit {
        Hit::OpenVoices | Hit::Back => {
            ST.with(|s| {
                if let Some(st) = s.borrow_mut().as_mut() {
                    st.page = if hit == Hit::Back { Page::Main } else { Page::Voices };
                    st.hover = None;
                    st.focus = None;
                    // Start the list at the selected voice.
                    st.scroll = 0.0;
                    if st.page == Page::Voices {
                        if let Some(i) = st.model.voices.iter().position(|v| *v == st.model.voice) {
                            st.scroll = ((i as f32 - 4.0) * 40.0).clamp(0.0, max_scroll(&st.model));
                        }
                    }
                }
            });
            if let Some(h) = hwnd {
                resize(h);
            }
        }
        Hit::Act(action, closes) => {
            // Reflect the change at once; the app persists it.
            ST.with(|s| {
                if let Some(st) = s.borrow_mut().as_mut() {
                    match &action {
                        Action::SetSpeed(v) => st.model.speed = *v,
                        Action::SetVoice(v) => st.model.voice = v.clone(),
                        Action::ToggleTripleClick => st.model.triple_click = !st.model.triple_click,
                        Action::ToggleStopByVoice => st.model.stop_by_voice = !st.model.stop_by_voice,
                        Action::ToggleStartup => st.model.start_with_windows = !st.model.start_with_windows,
                        _ => {}
                    }
                }
            });
            if closes {
                // Take the callback out first: the action may reopen windows.
                let cb = ST.with(|s| s.borrow_mut().take().map(|st| (st.hwnd, st.on_action)));
                if let Some((h, cb)) = cb {
                    unsafe {
                        let _ = DestroyWindow(h);
                    }
                    cb(action);
                }
            } else {
                let cb = ST.with(|s| s.borrow().as_ref().map(|st| st.on_action.clone()));
                if let Some(cb) = cb {
                    cb(action);
                }
                if let Some(h) = hwnd {
                    unsafe {
                        let _ = InvalidateRect(Some(h), None, false);
                    }
                }
            }
        }
    }
}

fn move_focus(delta: i32) {
    ST.with(|s| {
        let mut g = s.borrow_mut();
        let Some(st) = g.as_mut() else { return };
        let (items, _) = layout(&st.model, st.page, st.scroll);
        let focusable: Vec<usize> = items.iter().enumerate().filter(|(_, i)| i.hit.is_some()).map(|(i, _)| i).collect();
        if focusable.is_empty() {
            return;
        }
        let pos = st.focus.and_then(|f| focusable.iter().position(|&i| i == f));
        let next = match pos {
            None => if delta > 0 { 0 } else { focusable.len() - 1 },
            Some(p) => (p as i32 + delta).rem_euclid(focusable.len() as i32) as usize,
        };
        st.focus = Some(focusable[next]);
        st.hover = None;
        unsafe {
            let _ = InvalidateRect(Some(st.hwnd), None, false);
        }
    });
}

fn nudge_speed(delta: i32) {
    let speed = ST.with(|s| s.borrow().as_ref().map(|st| st.model.speed)).unwrap_or(1.0);
    let next = speed_step(speed, delta);
    let cb = ST.with(|s| {
        let mut g = s.borrow_mut();
        let st = g.as_mut()?;
        st.model.speed = next;
        unsafe {
            let _ = InvalidateRect(Some(st.hwnd), None, false);
        }
        Some(st.on_action.clone())
    });
    if let Some(cb) = cb {
        cb(Action::SetSpeed(next));
    }
}

fn dips(hwnd: HWND, lparam: LPARAM) -> (f32, f32) {
    let x = (lparam.0 & 0xFFFF) as i16 as f32;
    let y = ((lparam.0 >> 16) & 0xFFFF) as i16 as f32;
    let scale = unsafe { GetDpiForWindow(hwnd) } as f32 / 96.0;
    (x / scale, y / scale)
}

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    match msg {
        WM_PAINT => {
            unsafe {
                let mut ps = PAINTSTRUCT::default();
                let _ = BeginPaint(hwnd, &mut ps);
                let dpi = GetDpiForWindow(hwnd) as f32;
                let mut rc = RECT::default();
                let _ = GetClientRect(hwnd, &mut rc);
                ST.with(|s| {
                    if let Some(st) = s.borrow_mut().as_mut() {
                        let (items, h) = layout(&st.model, st.page, st.scroll);
                        let mut target = std::mem::replace(&mut st.target, WindowTarget::new(hwnd));
                        target.draw(dpi, (rc.right as u32, rc.bottom as u32), |p| draw(p, st, &items, h.max(rc.bottom as f32 * 96.0 / dpi)));
                        st.target = target;
                    }
                });
                let _ = EndPaint(hwnd, &ps);
            }
            LRESULT(0)
        }
        WM_MOUSEMOVE => {
            let (x, y) = dips(hwnd, lparam);
            let hit = hit_at(x, y);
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
                        st.focus = None;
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
                    unsafe {
                        let _ = InvalidateRect(Some(hwnd), None, false);
                    }
                }
            });
            LRESULT(0)
        }
        WM_LBUTTONUP => {
            let (x, y) = dips(hwnd, lparam);
            if let Some(i) = hit_at(x, y) {
                activate(i);
            }
            LRESULT(0)
        }
        WM_MOUSEWHEEL => {
            let delta = ((wparam.0 >> 16) & 0xFFFF) as i16 as f32;
            ST.with(|s| {
                if let Some(st) = s.borrow_mut().as_mut() {
                    if st.page == Page::Voices {
                        st.scroll = (st.scroll - delta / 120.0 * 80.0).clamp(0.0, max_scroll(&st.model));
                        unsafe {
                            let _ = InvalidateRect(Some(hwnd), None, false);
                        }
                    }
                }
            });
            LRESULT(0)
        }
        WM_KEYDOWN => {
            let vk = wparam.0 as u16;
            if vk == VK_ESCAPE.0 {
                let on_voices = ST.with(|s| s.borrow().as_ref().map(|st| st.page == Page::Voices).unwrap_or(false));
                if on_voices {
                    ST.with(|s| {
                        if let Some(st) = s.borrow_mut().as_mut() {
                            st.page = Page::Main;
                        }
                    });
                    resize(hwnd);
                } else {
                    close();
                }
            } else if vk == VK_DOWN.0 || vk == VK_TAB.0 {
                move_focus(1);
            } else if vk == VK_UP.0 {
                move_focus(-1);
            } else if vk == VK_LEFT.0 {
                nudge_speed(-1);
            } else if vk == VK_RIGHT.0 {
                nudge_speed(1);
            } else if vk == VK_RETURN.0 || vk == VK_SPACE.0 {
                if let Some(f) = ST.with(|s| s.borrow().as_ref().and_then(|st| st.focus)) {
                    activate(f);
                }
            }
            LRESULT(0)
        }
        WM_ACTIVATE => {
            if (wparam.0 & 0xFFFF) as u32 == WA_INACTIVE {
                // Clicked elsewhere: close, after this message is handled.
                unsafe {
                    let _ = PostMessageW(Some(hwnd), WM_CLOSE, WPARAM(0), LPARAM(0));
                }
            }
            LRESULT(0)
        }
        WM_CLOSE => {
            let ours = ST.with(|s| s.borrow().as_ref().map(|st| st.hwnd == hwnd).unwrap_or(false));
            if ours {
                close();
            } else {
                unsafe {
                    let _ = DestroyWindow(hwnd);
                }
            }
            LRESULT(0)
        }
        _ => unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) },
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn model() -> Model {
        Model {
            state: State::Idle,
            voice: "af_heart".into(),
            voices: (0..30).map(|i| format!("af_v{i}")).collect(),
            speed: 1.0,
            hotkey_read: "Ctrl+Alt+R".into(),
            hotkey_selection: "Ctrl+Alt+E".into(),
            hotkey_pause: "Ctrl+Alt+P".into(),
            hotkey_voice: "Ctrl+Alt+Space".into(),
            triple_click: true,
            stop_by_voice: false,
            start_with_windows: true,
            glass: true,
        }
    }

    #[test]
    fn names_voices_for_people() {
        assert_eq!(voice_label("af_heart"), ("Heart".into(), "American English · female".into()));
        assert_eq!(voice_label("bm_george"), ("George".into(), "British English · male".into()));
    }

    #[test]
    fn every_action_has_a_hit_target_inside_the_panel() {
        let (items, h) = layout(&model(), Page::Main, 0.0);
        let hits: Vec<_> = items.iter().filter_map(|i| i.hit.clone()).collect();
        assert!(hits.contains(&Hit::Act(Action::ReadArea, true)));
        assert!(hits.contains(&Hit::Act(Action::SetSpeed(1.1), false)));
        assert!(hits.contains(&Hit::Act(Action::SetSpeed(0.9), false)));
        assert!(hits.contains(&Hit::OpenVoices));
        for i in &items {
            assert!(i.rect.bottom() <= h && i.rect.right() <= WIDTH, "item outside the panel");
        }
    }

    #[test]
    fn speed_steps_through_the_list_and_stops_at_the_ends() {
        assert_eq!(speed_label(1.0), "1.0×");
        assert_eq!(speed_label(1.75), "1.75×");
        assert_eq!(speed_step(1.0, 1), 1.1);
        assert_eq!(speed_step(1.0, -1), 0.9);
        assert_eq!(speed_step(2.0, 1), 2.0);
        assert_eq!(speed_step(0.6, -1), 0.6);
        assert_eq!(speed_step(1.05, 1), 1.1); // an odd value from settings.json snaps to the list
    }

    #[test]
    fn voice_list_scrolls_within_its_height() {
        let m = model();
        let (_, h) = layout(&m, Page::Voices, 0.0);
        assert!(h < 460.0);
        assert!(max_scroll(&m) > 0.0);
    }
}
