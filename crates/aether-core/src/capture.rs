//! Screen pixels. One BitBlt of the whole virtual desktop into a DIB section: fast (a few ms),
//! works across monitors, and gives the overlay and OCR the exact same frozen frame.

use windows::Win32::Foundation::RECT;
use windows::Win32::Graphics::Gdi::{
    BI_RGB, BITMAPINFO, BITMAPINFOHEADER, BitBlt, CAPTUREBLT, CreateCompatibleDC,
    CreateDIBSection, DIB_RGB_COLORS, DeleteDC, DeleteObject, GetDC, HBITMAP, HDC, ReleaseDC,
    SRCCOPY, SelectObject,
};
use windows::Win32::UI::WindowsAndMessaging::{
    GetSystemMetrics, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN,
    SM_YVIRTUALSCREEN,
};

/// A BGRA image in screen coordinates (top-down rows).
#[derive(Clone)]
pub struct Image {
    pub x: i32,
    pub y: i32,
    pub w: i32,
    pub h: i32,
    pub bgra: Vec<u8>,
}

impl Image {
    #[inline]
    pub fn luma(&self, x: i32, y: i32) -> u8 {
        let i = ((y * self.w + x) * 4) as usize;
        let (b, g, r) = (self.bgra[i] as u32, self.bgra[i + 1] as u32, self.bgra[i + 2] as u32);
        ((r * 54 + g * 183 + b * 19) >> 8) as u8
    }

    /// The part of this image inside `r` (screen coordinates), if any.
    pub fn crop(&self, r: RECT) -> Option<Image> {
        let left = r.left.max(self.x);
        let top = r.top.max(self.y);
        let right = r.right.min(self.x + self.w);
        let bottom = r.bottom.min(self.y + self.h);
        if right - left < 8 || bottom - top < 8 {
            return None;
        }
        let (w, h) = (right - left, bottom - top);
        let mut bgra = Vec::with_capacity((w * h * 4) as usize);
        for y in top..bottom {
            let start = (((y - self.y) * self.w + (left - self.x)) * 4) as usize;
            bgra.extend_from_slice(&self.bgra[start..start + (w * 4) as usize]);
        }
        Some(Image { x: left, y: top, w, h, bgra })
    }
}

/// The visible bounds of the top-level window under a screen point (without the invisible
/// resize borders Windows 10/11 add around windows).
pub fn window_rect_at(x: i32, y: i32) -> Option<RECT> {
    use windows::Win32::Foundation::POINT;
    use windows::Win32::Graphics::Dwm::{DWMWA_EXTENDED_FRAME_BOUNDS, DwmGetWindowAttribute};
    use windows::Win32::UI::WindowsAndMessaging::{GA_ROOT, GetAncestor, GetWindowRect, WindowFromPoint};
    unsafe {
        let hwnd = WindowFromPoint(POINT { x, y });
        if hwnd.is_invalid() {
            return None;
        }
        let root = GetAncestor(hwnd, GA_ROOT);
        let mut r = RECT::default();
        if DwmGetWindowAttribute(root, DWMWA_EXTENDED_FRAME_BOUNDS, &mut r as *mut _ as *mut _, std::mem::size_of::<RECT>() as u32).is_err() {
            GetWindowRect(root, &mut r).ok()?;
        }
        Some(r)
    }
}

/// A DIB section that GDI can draw from and Rust can read.
pub struct Dib {
    pub bitmap: HBITMAP,
    pub bits: *mut u8,
    pub x: i32,
    pub y: i32,
    pub w: i32,
    pub h: i32,
}

impl Dib {
    pub fn new(x: i32, y: i32, w: i32, h: i32) -> Option<Dib> {
        let info = BITMAPINFO {
            bmiHeader: BITMAPINFOHEADER {
                biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                biWidth: w,
                biHeight: -h, // negative = top-down rows
                biPlanes: 1,
                biBitCount: 32,
                biCompression: BI_RGB.0,
                ..Default::default()
            },
            ..Default::default()
        };
        let mut bits = std::ptr::null_mut();
        let bitmap =
            unsafe { CreateDIBSection(None, &info, DIB_RGB_COLORS, &mut bits, None, 0) }.ok()?;
        Some(Dib { bitmap, bits: bits as *mut u8, x, y, w, h })
    }

    pub fn len(&self) -> usize {
        (self.w * self.h * 4) as usize
    }

    pub fn pixels(&self) -> &[u8] {
        unsafe { std::slice::from_raw_parts(self.bits, self.len()) }
    }

    pub fn pixels_mut(&mut self) -> &mut [u8] {
        unsafe { std::slice::from_raw_parts_mut(self.bits, self.len()) }
    }

    /// Copies a screen-coordinate rectangle out as an owned image (clamped to this DIB).
    pub fn crop(&self, r: RECT) -> Option<Image> {
        let left = r.left.max(self.x);
        let top = r.top.max(self.y);
        let right = r.right.min(self.x + self.w);
        let bottom = r.bottom.min(self.y + self.h);
        if right - left < 2 || bottom - top < 2 {
            return None;
        }
        let (w, h) = (right - left, bottom - top);
        let src = self.pixels();
        let mut bgra = Vec::with_capacity((w * h * 4) as usize);
        for row in top..bottom {
            let start = (((row - self.y) * self.w + (left - self.x)) * 4) as usize;
            bgra.extend_from_slice(&src[start..start + (w * 4) as usize]);
        }
        Some(Image { x: left, y: top, w, h, bgra })
    }
}

impl Drop for Dib {
    fn drop(&mut self) {
        unsafe {
            let _ = DeleteObject(self.bitmap.into());
        }
    }
}

pub fn virtual_screen() -> RECT {
    unsafe {
        let x = GetSystemMetrics(SM_XVIRTUALSCREEN);
        let y = GetSystemMetrics(SM_YVIRTUALSCREEN);
        RECT {
            left: x,
            top: y,
            right: x + GetSystemMetrics(SM_CXVIRTUALSCREEN),
            bottom: y + GetSystemMetrics(SM_CYVIRTUALSCREEN),
        }
    }
}

/// Captures a screen rectangle into a new DIB.
pub fn grab(r: RECT) -> Option<Dib> {
    let (w, h) = (r.right - r.left, r.bottom - r.top);
    if w <= 0 || h <= 0 {
        return None;
    }
    let dib = Dib::new(r.left, r.top, w, h)?;
    unsafe {
        let screen: HDC = GetDC(None);
        let mem = CreateCompatibleDC(Some(screen));
        let old = SelectObject(mem, dib.bitmap.into());
        let ok = BitBlt(mem, 0, 0, w, h, Some(screen), r.left, r.top, SRCCOPY | CAPTUREBLT).is_ok();
        SelectObject(mem, old);
        let _ = DeleteDC(mem);
        ReleaseDC(None, screen);
        ok.then_some(dib)
    }
}

/// Captures just one rectangle as an owned image (used by the agent API and tests).
pub fn grab_image(r: RECT) -> Option<Image> {
    let dib = grab(r)?;
    dib.crop(r)
}

#[cfg(test)]
mod crop_tests {
    use super::*;

    #[test]
    fn crop_keeps_screen_coordinates_and_pixels() {
        let (w, h) = (10, 10);
        let bgra: Vec<u8> = (0..w * h).flat_map(|i| [i as u8, 0, 0, 255]).collect();
        let img = Image { x: 100, y: 50, w, h, bgra };
        let c = img.crop(RECT { left: 102, top: 52, right: 200, bottom: 200 }).unwrap();
        assert_eq!((c.x, c.y, c.w, c.h), (102, 52, 8, 8));
        assert_eq!(c.bgra[0], 22); // row 2, column 2 of the original
        assert!(img.crop(RECT { left: 0, top: 0, right: 50, bottom: 50 }).is_none());
    }
}
