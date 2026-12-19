//! Windows' built-in OCR (Windows.Media.Ocr): ships with Windows, no model to load, fast.
//! Small text is upscaled 2× and light-on-dark text is inverted first, which noticeably
//! improves accuracy on screen text.

use super::Rect;
use crate::capture::Image;
use windows::Graphics::Imaging::{BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap};
use windows::Media::Ocr::OcrEngine;
use windows::Security::Cryptography::CryptographicBuffer;
use windows::Win32::System::WinRT::{RO_INIT_MULTITHREADED, RoInitialize};

/// Prepared pixels plus how they map back to the screen.
struct Prepared {
    bgra: Vec<u8>,
    w: i32,
    h: i32,
    scale: f32,
}

fn prepare(img: &Image, max_dim: i32) -> Prepared {
    let longest = img.w.max(img.h);
    // 2x helps small text a lot, but OCR time grows with pixels: only for small boxes.
    let scale: f32 = if longest * 2 <= max_dim && img.w * img.h <= 400_000 {
        2.0
    } else if longest > max_dim {
        max_dim as f32 / longest as f32
    } else {
        1.0
    };
    // Mean brightness decides whether to invert (OCR prefers dark text on light).
    let mut sum: u64 = 0;
    let mut n: u64 = 0;
    let mut y = 0;
    while y < img.h {
        let mut x = 0;
        while x < img.w {
            sum += img.luma(x, y) as u64;
            n += 1;
            x += 4;
        }
        y += 4;
    }
    let invert = n > 0 && sum / n < 110;

    let w = ((img.w as f32 * scale).round() as i32).max(1);
    let h = ((img.h as f32 * scale).round() as i32).max(1);
    let mut out = vec![255u8; (w * h * 4) as usize];
    for oy in 0..h {
        // Bilinear sample from the source.
        let sy = ((oy as f32 + 0.5) / scale - 0.5).clamp(0.0, (img.h - 1) as f32);
        let y0 = sy.floor() as i32;
        let y1 = (y0 + 1).min(img.h - 1);
        let fy = sy - y0 as f32;
        for ox in 0..w {
            let sx = ((ox as f32 + 0.5) / scale - 0.5).clamp(0.0, (img.w - 1) as f32);
            let x0 = sx.floor() as i32;
            let x1 = (x0 + 1).min(img.w - 1);
            let fx = sx - x0 as f32;
            let o = ((oy * w + ox) * 4) as usize;
            for c in 0..3 {
                let p = |x: i32, y: i32| img.bgra[((y * img.w + x) * 4) as usize + c] as f32;
                let top = p(x0, y0) * (1.0 - fx) + p(x1, y0) * fx;
                let bot = p(x0, y1) * (1.0 - fx) + p(x1, y1) * fx;
                let v = (top * (1.0 - fy) + bot * fy).round() as u8;
                out[o + c] = if invert { 255 - v } else { v };
            }
            out[o + 3] = 255;
        }
    }
    Prepared { bgra: out, w, h, scale }
}

/// Runs OCR on an image and returns lines in screen coordinates. Empty on any failure.
/// A recognised line with its words, in screen pixels.
#[derive(Clone, Debug)]
pub struct OcrLine {
    pub rect: Rect,
    pub words: Vec<(Rect, String)>,
}

pub fn recognize_words(img: &Image) -> Vec<OcrLine> {
    match try_recognize(img) {
        Ok(lines) => lines,
        Err(e) => {
            crate::warn!("windows ocr failed: {e}");
            Vec::new()
        }
    }
}

fn try_recognize(img: &Image) -> windows::core::Result<Vec<OcrLine>> {
    unsafe {
        let _ = RoInitialize(RO_INIT_MULTITHREADED);
    }
    let engine = OcrEngine::TryCreateFromUserProfileLanguages()?;
    let max_dim = OcrEngine::MaxImageDimension().unwrap_or(2600) as i32;
    let p = prepare(img, max_dim);
    let buffer = CryptographicBuffer::CreateFromByteArray(&p.bgra)?;
    let bitmap = SoftwareBitmap::CreateCopyWithAlphaFromBuffer(
        &buffer,
        BitmapPixelFormat::Bgra8,
        p.w,
        p.h,
        BitmapAlphaMode::Premultiplied,
    )?;
    let result = engine.RecognizeAsync(&bitmap)?.join()?;
    let mut lines = Vec::new();
    for line in result.Lines()? {
        let text = line.Text()?.to_string_lossy();
        if text.trim().is_empty() {
            continue;
        }
        let s = p.scale;
        let to_screen = |x: f32, y: f32, w: f32, h: f32| Rect { x: img.x as f32 + x / s, y: img.y as f32 + y / s, w: w / s, h: h / s };
        let (mut l, mut t, mut r, mut b) = (f32::MAX, f32::MAX, f32::MIN, f32::MIN);
        let mut words = Vec::new();
        for word in line.Words()? {
            let br = word.BoundingRect()?;
            l = l.min(br.X);
            t = t.min(br.Y);
            r = r.max(br.X + br.Width);
            b = b.max(br.Y + br.Height);
            words.push((to_screen(br.X, br.Y, br.Width, br.Height), word.Text()?.to_string_lossy()));
        }
        if l > r {
            continue;
        }
        lines.push(OcrLine { rect: to_screen(l, t, r - l, b - t), words });
    }
    Ok(lines)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn small_images_are_upscaled_and_dark_ones_inverted() {
        let img = Image { x: 0, y: 0, w: 10, h: 10, bgra: vec![0u8; 400] };
        let p = prepare(&img, 2600);
        assert_eq!((p.w, p.h, p.scale), (20, 20, 2.0));
        assert_eq!(p.bgra[0], 255, "black background inverted to white");
    }

    #[test]
    fn huge_images_are_shrunk_to_the_engine_limit() {
        let img = Image { x: 0, y: 0, w: 5200, h: 100, bgra: vec![255u8; 5200 * 100 * 4] };
        let p = prepare(&img, 2600);
        assert_eq!(p.w, 2600);
    }
}
