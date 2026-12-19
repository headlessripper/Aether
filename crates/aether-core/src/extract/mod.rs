//! Extraction: the exact text the user pointed at, in reading order, read from the screen.
//!
//! Reading uses OCR only (Windows OCR on the frozen pixels), so it reads what is visible and
//! nothing else: UI Automation also returned hidden text, accessibility labels and off-screen
//! content that wasn't part of what the user meant. Word boxes let a selection snap to whole
//! words and lines. UI Automation is still used for "read selected text", where the app's
//! own selection is exactly what the user meant. (`fuse` and the ink map stay for agents.)

pub mod clean;

pub mod layout;
pub mod ocr;
pub mod uia;

use crate::capture::Image;
use crate::overlay::{Selection, SelectionKind};
use serde::Serialize;
use std::time::{Duration, Instant};
use windows::Win32::Foundation::RECT;

/// A line of text with its position on screen.
#[derive(Clone, Debug, Serialize)]
pub struct Line {
    pub rect: Rect,
    pub text: String,
    pub source: Source,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Serialize)]
pub struct Rect {
    pub x: f32,
    pub y: f32,
    pub w: f32,
    pub h: f32,
}

impl Rect {
    pub fn from_win(r: RECT) -> Rect {
        Rect { x: r.left as f32, y: r.top as f32, w: (r.right - r.left) as f32, h: (r.bottom - r.top) as f32 }
    }
    pub fn right(&self) -> f32 {
        self.x + self.w
    }
    pub fn bottom(&self) -> f32 {
        self.y + self.h
    }
    pub fn cx(&self) -> f32 {
        self.x + self.w / 2.0
    }
    pub fn cy(&self) -> f32 {
        self.y + self.h / 2.0
    }
    pub fn contains(&self, x: f32, y: f32) -> bool {
        x >= self.x && x <= self.right() && y >= self.y && y <= self.bottom()
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
pub enum Source {

    Ocr,
}

#[derive(Clone, Debug, Default, Serialize)]
pub struct Extraction {
    pub text: String,
    /// "uia", "ocr", "uia+ocr", or "" when nothing was found.
    pub method: String,
    /// The app the text came from (executable name), for per-app memory.
    pub app: Option<String>,
    pub ms_total: u64,
    pub ms_uia: Option<u64>,
    pub ms_ocr: Option<u64>,
    /// Share of visible text that UI Automation covered (0–1), when measured.
    pub uia_coverage: Option<f32>,
    pub notes: Vec<String>,
    /// The lines that were read, with their screen positions (for highlighting and agents).
    pub lines: Vec<Line>,
}

/// UI Automation gets this long before OCR alone is used. Busy apps can stall UIA calls.
const UIA_BUDGET: Duration = Duration::from_millis(700);

/// Runs a full extraction for a selection. Call from a worker thread (it blocks).
///
/// Reading is OCR-only: it reads exactly what is visible on screen, and nothing an app keeps
/// off-screen, hidden or in accessibility labels. (Read selected text still asks the app.)
pub fn extract(sel: &Selection, snap_lines: bool) -> Extraction {
    let t0 = Instant::now();
    let mut out = Extraction { app: app_at(sel.rect.left, sel.rect.top), ..Default::default() };

    // Clicking reads within the window under the cursor, never the windows beside it.
    let image = match sel.kind {
        SelectionKind::Region => sel.image.clone(),
        _ => sel.image.as_ref().and_then(|img| match crate::capture::window_rect_at(sel.rect.left, sel.rect.top) {
            Some(win) => img.crop(win),
            None => Some(img.clone()),
        }),
    };
    let Some(image) = image else {
        out.ms_total = t0.elapsed().as_millis() as u64;
        return out;
    };
    let t = Instant::now();
    let ocr_lines = ocr::recognize_words(&image);
    out.ms_ocr = Some(t.elapsed().as_millis() as u64);
    let sel_rect = Rect::from_win(sel.rect);

    let lines: Vec<Line> = match sel.kind {
        SelectionKind::Region => layout::reading_order(lines_in_box(&ocr_lines, sel_rect, snap_lines)),
        SelectionKind::Paragraph => layout::paragraph_at(&as_lines(&ocr_lines), (sel_rect.x, sel_rect.y)),
        SelectionKind::ToEnd => layout::from_paragraph_to_end(&as_lines(&ocr_lines), (sel_rect.x, sel_rect.y)),
    };
    out.text = clean::tidy(&layout::join_ocr(&lines));
    if !out.text.is_empty() {
        out.method = "ocr".into();
    }
    out.lines = lines;
    out.ms_total = t0.elapsed().as_millis() as u64;
    out
}

fn as_lines(ocr: &[ocr::OcrLine]) -> Vec<Line> {
    ocr.iter()
        .map(|l| Line { rect: l.rect, text: l.words.iter().map(|w| w.1.as_str()).collect::<Vec<_>>().join(" "), source: Source::Ocr })
        .collect()
}

/// The text a dragged box means. A line counts when the box covers at least half its height
/// (with snapping) or its middle (without). Within a line, a word counts when its middle is in
/// the box, so a box that cuts through a word reads it whole rather than as a fragment.
pub fn lines_in_box(ocr: &[ocr::OcrLine], b: Rect, snap: bool) -> Vec<Line> {
    let mut out = Vec::new();
    for line in ocr {
        let r = line.rect;
        let covered = (r.bottom().min(b.bottom()) - r.y.max(b.y)).max(0.0);
        let inside = if snap { covered >= 0.5 * r.h } else { b.contains(r.x + r.w / 2.0, r.cy()) || covered >= 0.5 * r.h };
        if !inside {
            continue;
        }
        let words: Vec<&(Rect, String)> = line.words.iter().filter(|(w, _)| w.cx() >= b.x && w.cx() <= b.right()).collect();
        if words.is_empty() {
            continue;
        }
        let (l, rr) = (words.iter().map(|w| w.0.x).fold(f32::MAX, f32::min), words.iter().map(|w| w.0.right()).fold(f32::MIN, f32::max));
        out.push(Line {
            rect: Rect { x: l, y: r.y, w: rr - l, h: r.h },
            text: words.iter().map(|w| w.1.as_str()).collect::<Vec<_>>().join(" "),
            source: Source::Ocr,
        });
    }
    out
}

/// The executable of the window at a point, for per-app voices.
fn app_at(x: i32, y: i32) -> Option<String> {
    use windows::Win32::Foundation::POINT;
    use windows::Win32::UI::WindowsAndMessaging::{GA_ROOT, GetAncestor, GetWindowThreadProcessId, WindowFromPoint};
    unsafe {
        let hwnd = GetAncestor(WindowFromPoint(POINT { x, y }), GA_ROOT);
        let mut pid = 0u32;
        GetWindowThreadProcessId(hwnd, Some(&mut pid));
        if pid == 0 { None } else { uia::process_name(pid) }
    }
}

/// Reads the text currently selected in the focused app (no clipboard involved).
pub fn selected_text() -> Extraction {
    let t0 = Instant::now();
    let (tx, rx) = crossbeam_channel::bounded(1);
    std::thread::spawn(move || {
        let _ = tx.send(uia::selection());
    });
    let mut out = Extraction::default();
    if let Ok((text, app)) = rx.recv_timeout(UIA_BUDGET) {
        out.text = clean::tidy(&text);
        out.app = app;
        if !out.text.is_empty() {
            out.method = "uia".into();
        }
    }
    out.ms_total = t0.elapsed().as_millis() as u64;
    out
}

/// For tests and the agent API: extract from a screen rectangle without the overlay.
pub fn extract_rect(rect: RECT, kind: SelectionKind) -> Extraction {
    let image: Option<Image> = match kind {
        SelectionKind::Region => crate::capture::grab_image(RECT { left: rect.left - 160, top: rect.top - 12, right: rect.right + 160, bottom: rect.bottom + 12 }),
        _ => crate::capture::grab_image(RECT {
            left: rect.left - 900,
            top: rect.top - 260,
            right: rect.left + 900,
            bottom: rect.top + 260,
        }),
    };
    extract(&Selection { kind, rect, image }, true)
}

#[cfg(test)]
mod tests {
    use super::*;
    use ocr::OcrLine;

    /// A line of 60-px-wide words at height y.
    fn ocr_line(y: f32, words: &[&str]) -> OcrLine {
        let words: Vec<(Rect, String)> = words.iter().enumerate().map(|(i, w)| (Rect { x: i as f32 * 70.0, y, w: 60.0, h: 20.0 }, w.to_string())).collect();
        OcrLine { rect: Rect { x: 0.0, y, w: words.len() as f32 * 70.0 - 10.0, h: 20.0 }, words }
    }

    #[test]
    fn a_box_reads_whole_words_never_fragments() {
        let page = [ocr_line(0.0, &["The", "quick", "brown", "fox"]), ocr_line(30.0, &["jumps", "over", "the", "dog"])];
        // From the middle of "quick" (x 100) to the middle of "brown" (x 170), both lines.
        let b = Rect { x: 100.0, y: 0.0, w: 70.0, h: 50.0 };
        let got: Vec<String> = lines_in_box(&page, b, true).into_iter().map(|l| l.text).collect();
        assert_eq!(got, ["quick brown", "over the"]);
    }

    #[test]
    fn lines_the_box_barely_touches_are_left_out() {
        let page = [ocr_line(0.0, &["Kept"]), ocr_line(30.0, &["Skipped"])];
        // Covers line 2 for only 5 of its 20 px.
        let b = Rect { x: 0.0, y: 0.0, w: 100.0, h: 35.0 };
        let got: Vec<String> = lines_in_box(&page, b, true).into_iter().map(|l| l.text).collect();
        assert_eq!(got, ["Kept"]);
    }
}
