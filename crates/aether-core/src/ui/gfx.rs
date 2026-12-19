//! Direct2D + DirectWrite drawing for Aether's own surfaces (flyout, reading bar, capture hint).
//! Anti-aliased shapes and text, styled like shadcn/ui's dark theme in the Aether palette.
//! Coordinates are DIPs: render targets are created at the window's DPI.

use std::cell::RefCell;
use std::collections::HashMap;
use windows::Win32::Foundation::{HWND, RECT};
use windows::Win32::Graphics::Direct2D::Common::*;
use windows::Win32::Graphics::Direct2D::*;
use windows::Win32::Graphics::DirectWrite::*;
use windows::Win32::Graphics::Dxgi::Common::DXGI_FORMAT_B8G8R8A8_UNORM;
use windows::Win32::Graphics::Gdi::HDC;
use windows::core::{HSTRING, Interface};
use windows_numerics::{Matrix3x2, Vector2};

#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Color(pub f32, pub f32, pub f32, pub f32);

impl Color {
    pub const fn hex(rgb: u32) -> Color {
        Color(((rgb >> 16) & 255) as f32 / 255.0, ((rgb >> 8) & 255) as f32 / 255.0, (rgb & 255) as f32 / 255.0, 1.0)
    }
    pub const fn alpha(self, a: f32) -> Color {
        Color(self.0, self.1, self.2, a)
    }
    fn d2d(self) -> D2D1_COLOR_F {
        D2D1_COLOR_F { r: self.0, g: self.1, b: self.2, a: self.3 }
    }
}

/// The palette: shadcn/ui's neutral (zinc) dark theme. Mostly monochrome; the Aether brand
/// colour appears only in small signals (the status dot, the selected voice).
pub mod theme {
    use super::Color;
    pub const BACKGROUND: Color = Color::hex(0x09090B); // zinc-950
    pub const POPOVER: Color = Color::hex(0x111113);
    pub const BORDER: Color = Color(1.0, 1.0, 1.0, 0.08); // ≈ zinc-800 on the popover
    pub const INPUT: Color = Color::hex(0x2A2A2E); // switch track, stepper buttons
    pub const FOREGROUND: Color = Color::hex(0xFAFAFA); // zinc-50
    pub const MUTED: Color = Color::hex(0xA1A1AA); // zinc-400
    pub const SUBTLE: Color = Color::hex(0x71717A); // zinc-500
    pub const ACCENT: Color = Color(1.0, 1.0, 1.0, 0.055); // hover
    pub const ACCENT_STRONG: Color = Color(1.0, 1.0, 1.0, 0.09);
    pub const PRIMARY: Color = Color::hex(0xFAFAFA); // shadcn primary is near-white
    pub const BRAND: Color = Color::hex(0x8B9BFF); // Ion, used sparingly
    pub const AURORA: Color = Color::hex(0x5EEAD4);
    pub const EMBER: Color = Color::hex(0xF5B971);
}

#[derive(Clone, Copy, PartialEq, Eq, Hash)]
pub enum Font {
    Text,
    Display,
    Icon,
}

#[derive(Clone, Copy, PartialEq, Eq, Hash)]
pub enum Align {
    Left,
    Center,
    Right,
}

struct Factories {
    d2d: ID2D1Factory,
    dw: IDWriteFactory,
    formats: HashMap<(Font, u32, i32, Align), IDWriteTextFormat>,
    icon_family: &'static str,
}

thread_local! {
    static F: RefCell<Option<Factories>> = const { RefCell::new(None) };
}

fn with<R>(f: impl FnOnce(&mut Factories) -> R) -> R {
    F.with(|cell| {
        let mut g = cell.borrow_mut();
        if g.is_none() {
            unsafe {
                let d2d: ID2D1Factory = D2D1CreateFactory(D2D1_FACTORY_TYPE_SINGLE_THREADED, None).expect("d2d");
                let dw: IDWriteFactory = DWriteCreateFactory(DWRITE_FACTORY_TYPE_SHARED).expect("dwrite");
                let icon_family = if has_family(&dw, "Segoe Fluent Icons") { "Segoe Fluent Icons" } else { "Segoe MDL2 Assets" };
                *g = Some(Factories { d2d, dw, formats: HashMap::new(), icon_family });
            }
        }
        f(g.as_mut().unwrap())
    })
}

fn has_family(dw: &IDWriteFactory, name: &str) -> bool {
    unsafe {
        let mut coll = None;
        if dw.GetSystemFontCollection(&mut coll, false).is_err() {
            return false;
        }
        let Some(coll) = coll else { return false };
        let (mut index, mut exists) = (0u32, windows::core::BOOL(0));
        coll.FindFamilyName(&HSTRING::from(name), &mut index, &mut exists).is_ok() && exists.as_bool()
    }
}

fn format(font: Font, size: f32, weight: i32, align: Align) -> IDWriteTextFormat {
    with(|f| {
        let key = (font, (size * 10.0) as u32, weight, align);
        if let Some(tf) = f.formats.get(&key) {
            return tf.clone();
        }
        let family = match font {
            Font::Text => "Segoe UI Variable Text",
            Font::Display => "Segoe UI Variable Display",
            Font::Icon => f.icon_family,
        };
        unsafe {
            let tf = f
                .dw
                .CreateTextFormat(
                    &HSTRING::from(family),
                    None,
                    DWRITE_FONT_WEIGHT(weight),
                    DWRITE_FONT_STYLE_NORMAL,
                    DWRITE_FONT_STRETCH_NORMAL,
                    size,
                    &HSTRING::from("en-us"),
                )
                .expect("text format");
            let _ = tf.SetTextAlignment(match align {
                Align::Left => DWRITE_TEXT_ALIGNMENT_LEADING,
                Align::Center => DWRITE_TEXT_ALIGNMENT_CENTER,
                Align::Right => DWRITE_TEXT_ALIGNMENT_TRAILING,
            });
            let _ = tf.SetParagraphAlignment(DWRITE_PARAGRAPH_ALIGNMENT_CENTER);
            let _ = tf.SetWordWrapping(DWRITE_WORD_WRAPPING_NO_WRAP);
            let trimming = DWRITE_TRIMMING { granularity: DWRITE_TRIMMING_GRANULARITY_CHARACTER, delimiter: 0, delimiterCount: 0 };
            if let Ok(sign) = f.dw.CreateEllipsisTrimmingSign(&tf) {
                let _ = tf.SetTrimming(&trimming, &sign);
            }
            f.formats.insert(key, tf.clone());
            tf
        }
    })
}

/// Width of `text` in DIPs.
pub fn measure(text: &str, font: Font, size: f32, weight: i32) -> f32 {
    let tf = format(font, size, weight, Align::Left);
    let wide: Vec<u16> = text.encode_utf16().collect();
    with(|f| unsafe {
        let Ok(layout) = f.dw.CreateTextLayout(&wide, &tf, 10_000.0, 1_000.0) else { return 0.0 };
        let mut m = DWRITE_TEXT_METRICS::default();
        let _ = layout.GetMetrics(&mut m);
        m.widthIncludingTrailingWhitespace
    })
}

fn props(dpi: f32) -> D2D1_RENDER_TARGET_PROPERTIES {
    D2D1_RENDER_TARGET_PROPERTIES {
        r#type: D2D1_RENDER_TARGET_TYPE_DEFAULT,
        pixelFormat: D2D1_PIXEL_FORMAT { format: DXGI_FORMAT_B8G8R8A8_UNORM, alphaMode: D2D1_ALPHA_MODE_PREMULTIPLIED },
        dpiX: dpi,
        dpiY: dpi,
        ..Default::default()
    }
}

/// A render target for a window, kept across paints.
pub struct WindowTarget {
    rt: Option<ID2D1HwndRenderTarget>,
    hwnd: HWND,
}

impl WindowTarget {
    pub fn new(hwnd: HWND) -> WindowTarget {
        WindowTarget { rt: None, hwnd }
    }

    /// Draws a frame with `draw`. `dpi` is the window's DPI; `px` its client size in pixels.
    pub fn draw(&mut self, dpi: f32, px: (u32, u32), draw: impl FnOnce(&Painter)) {
        if self.rt.is_none() {
            let hp = D2D1_HWND_RENDER_TARGET_PROPERTIES {
                hwnd: self.hwnd,
                pixelSize: D2D_SIZE_U { width: px.0, height: px.1 },
                presentOptions: D2D1_PRESENT_OPTIONS_NONE,
            };
            self.rt = with(|f| unsafe { f.d2d.CreateHwndRenderTarget(&props(dpi), &hp).ok() });
        }
        let Some(rt) = self.rt.clone() else { return };
        unsafe {
            let _ = rt.Resize(&D2D_SIZE_U { width: px.0, height: px.1 });
            rt.SetDpi(dpi, dpi);
            rt.BeginDraw();
            rt.Clear(Some(&Color(0.0, 0.0, 0.0, 0.0).d2d()));
            if let Some(p) = Painter::new(rt.cast().unwrap()) {
                draw(&p);
            }
            if rt.EndDraw(None, None).is_err() {
                self.rt = None; // device lost: recreate on the next paint
            }
        }
    }
}

/// Draws onto a GDI device context over what is already there (used by the capture overlay,
/// which keeps its frozen screenshot in GDI). `area` is the pixel rectangle to update; the
/// painter works in DIPs of the whole client area (pixels / `scale`).
pub fn draw_on_dc(hdc: HDC, area: RECT, scale: f32, draw: impl FnOnce(&Painter)) {
    let rt: Option<ID2D1DCRenderTarget> = with(|f| unsafe { f.d2d.CreateDCRenderTarget(&props(96.0 * scale)).ok() });
    let Some(rt) = rt else { return };
    unsafe {
        if rt.BindDC(hdc, &area).is_err() {
            return;
        }
        rt.BeginDraw();
        rt.SetTransform(&Matrix3x2::translation(-(area.left as f32) / scale, -(area.top as f32) / scale));
        if let Some(p) = Painter::new(rt.cast().unwrap()) {
            draw(&p);
        }
        let _ = rt.EndDraw(None, None);
    }
}

pub struct Painter {
    rt: ID2D1RenderTarget,
    brush: ID2D1SolidColorBrush,
    round: Option<ID2D1StrokeStyle>,
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct R {
    pub x: f32,
    pub y: f32,
    pub w: f32,
    pub h: f32,
}

impl R {
    pub const fn new(x: f32, y: f32, w: f32, h: f32) -> R {
        R { x, y, w, h }
    }
    pub fn contains(&self, px: f32, py: f32) -> bool {
        px >= self.x && px < self.x + self.w && py >= self.y && py < self.y + self.h
    }
    pub fn inset(&self, dx: f32, dy: f32) -> R {
        R { x: self.x + dx, y: self.y + dy, w: (self.w - 2.0 * dx).max(0.0), h: (self.h - 2.0 * dy).max(0.0) }
    }
    pub fn right(&self) -> f32 {
        self.x + self.w
    }
    pub fn bottom(&self) -> f32 {
        self.y + self.h
    }
    fn d2d(&self) -> D2D_RECT_F {
        D2D_RECT_F { left: self.x, top: self.y, right: self.x + self.w, bottom: self.y + self.h }
    }
}

impl Painter {
    fn new(rt: ID2D1RenderTarget) -> Option<Painter> {
        unsafe {
            rt.SetTextAntialiasMode(D2D1_TEXT_ANTIALIAS_MODE_GRAYSCALE); // no colour fringes on glass
            let brush = rt.CreateSolidColorBrush(&Color(1.0, 1.0, 1.0, 1.0).d2d(), None).ok()?;
            let round = with(|f| {
                let sp = D2D1_STROKE_STYLE_PROPERTIES {
                    startCap: D2D1_CAP_STYLE_ROUND,
                    endCap: D2D1_CAP_STYLE_ROUND,
                    lineJoin: D2D1_LINE_JOIN_ROUND,
                    ..Default::default()
                };
                f.d2d.CreateStrokeStyle(&sp, None).ok()
            });
            Some(Painter { rt, brush, round })
        }
    }

    fn paint(&self, c: Color) -> &ID2D1SolidColorBrush {
        unsafe { self.brush.SetColor(&c.d2d()) };
        &self.brush
    }

    pub fn fill(&self, r: R, radius: f32, c: Color) {
        let rr = D2D1_ROUNDED_RECT { rect: r.d2d(), radiusX: radius, radiusY: radius };
        unsafe { self.rt.FillRoundedRectangle(&rr, self.paint(c)) };
    }

    pub fn stroke(&self, r: R, radius: f32, width: f32, c: Color) {
        let h = width / 2.0;
        let rr = D2D1_ROUNDED_RECT { rect: r.inset(h, h).d2d(), radiusX: radius, radiusY: radius };
        unsafe { self.rt.DrawRoundedRectangle(&rr, self.paint(c), width, None) };
    }

    pub fn line(&self, a: (f32, f32), b: (f32, f32), width: f32, c: Color) {
        unsafe {
            self.rt.DrawLine(Vector2 { x: a.0, y: a.1 }, Vector2 { x: b.0, y: b.1 }, self.paint(c), width, self.round.as_ref())
        };
    }

    pub fn circle(&self, cx: f32, cy: f32, radius: f32, c: Color) {
        let e = D2D1_ELLIPSE { point: Vector2 { x: cx, y: cy }, radiusX: radius, radiusY: radius };
        unsafe { self.rt.FillEllipse(&e, self.paint(c)) };
    }

    pub fn text(&self, s: &str, r: R, font: Font, size: f32, weight: i32, align: Align, c: Color) {
        let tf = format(font, size, weight, align);
        let wide: Vec<u16> = s.encode_utf16().collect();
        unsafe {
            self.rt.DrawText(&wide, &tf, &r.d2d(), self.paint(c), D2D1_DRAW_TEXT_OPTIONS_CLIP, DWRITE_MEASURING_MODE_NATURAL)
        };
    }

    /// A Segoe Fluent Icons glyph centred in `r`.
    pub fn icon(&self, glyph: char, r: R, size: f32, c: Color) {
        self.text(&glyph.to_string(), r, Font::Icon, size, 400, Align::Center, c);
    }

    /// A shortcut like shadcn's `<Kbd>`: one quiet chip ("Ctrl Alt R"); returns its width.
    pub fn kbd(&self, label: &str, right: f32, cy: f32) -> f32 {
        let text = label.replace('+', " ");
        let w = measure(&text, Font::Text, 11.0, 400) + 12.0;
        let r = R::new(right - w, cy - 10.0, w, 20.0);
        self.fill(r, 4.0, Color(1.0, 1.0, 1.0, 0.05));
        self.text(&text, r, Font::Text, 11.0, 400, Align::Center, theme::SUBTLE);
        w
    }

    /// shadcn `Switch` (checked: light track, dark thumb; unchecked: dark track, light thumb).
    pub fn switch(&self, x: f32, cy: f32, on: bool) {
        let track = R::new(x, cy - 9.0, 32.0, 18.0);
        self.fill(track, 9.0, if on { theme::PRIMARY } else { theme::INPUT });
        let tx = if on { x + 23.0 } else { x + 9.0 };
        self.circle(tx, cy, 7.0, if on { theme::BACKGROUND } else { theme::MUTED });
    }

    /// A solid stop square centred in `r`.
    pub fn stop_mark(&self, r: R) {
        let s = 9.0;
        self.fill(R::new(r.x + (r.w - s) / 2.0, r.y + (r.h - s) / 2.0, s, s), 2.0, theme::FOREGROUND);
    }

    /// The Æ mark, drawn from the brand geometry (64-unit grid) into a square of `size`.
    pub fn mark(&self, x: f32, y: f32, size: f32, c: Color, accent: Color) {
        let s = size / 64.0;
        let p = |a: f32, b: f32| (x + a * s, y + b * s);
        let w = 6.0 * s;
        for (a, b) in [((8.0, 54.0), (28.0, 10.0)), ((28.0, 10.0), (54.0, 10.0)), ((28.0, 10.0), (28.0, 54.0)), ((28.0, 54.0), (54.0, 54.0))] {
            self.line(p(a.0, a.1), p(b.0, b.1), w, c);
        }
        self.line(p(17.0, 34.0), p(48.0, 34.0), w, accent);
    }
}

/// Fluent icon glyphs used by Aether's panels.
pub mod glyph {
    pub const SELECT_AREA: char = '\u{F407}'; // "Crop"-like region select
    pub const TEXT: char = '\u{E8D2}'; // text/paragraph
    pub const PLAY: char = '\u{E768}';
    pub const PAUSE: char = '\u{E769}';
    pub const STOP: char = '\u{E71A}'; // drawn as a solid square instead (Painter::stop_mark)
    pub const SETTINGS: char = '\u{E713}';
    pub const POWER: char = '\u{E7E8}';
    pub const CHEVRON_RIGHT: char = '\u{E76C}';
    pub const CHEVRON_LEFT: char = '\u{E76B}';
    pub const CHECK: char = '\u{E73E}';
    pub const ADD: char = '\u{E710}';
    pub const REMOVE: char = '\u{E738}';
    pub const VOICE: char = '\u{E767}'; // speaker
}
