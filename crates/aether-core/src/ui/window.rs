//! Window chrome shared by Aether's panels: dark mode, rounded corners, a hairline border and
//! the Windows 11 acrylic backdrop, falling back to solid when transparency is off.

use windows::Win32::Foundation::{COLORREF, HWND, POINT, RECT};
use windows::Win32::Graphics::Dwm::*;
use windows::Win32::Graphics::Gdi::{GetMonitorInfoW, MONITOR_DEFAULTTONEAREST, MONITORINFO, MonitorFromPoint};
use windows::Win32::System::Registry::{HKEY_CURRENT_USER, RRF_RT_REG_DWORD, RegGetValueW};
use windows::Win32::UI::Controls::MARGINS;
use windows::core::w;

/// Whether Windows' "Transparency effects" are on (and so glass is allowed).
pub fn transparency_enabled() -> bool {
    let mut value: u32 = 1;
    let mut size = 4u32;
    unsafe {
        let _ = RegGetValueW(
            HKEY_CURRENT_USER,
            w!("Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize"),
            w!("EnableTransparency"),
            RRF_RT_REG_DWORD,
            None,
            Some(&mut value as *mut u32 as *mut _),
            Some(&mut size),
        );
    }
    value != 0
}

/// Styles a popup as an Aether panel. Returns whether glass is in use (then the panel should
/// paint a translucent background; otherwise an opaque one).
pub fn style_panel(hwnd: HWND, want_glass: bool) -> bool {
    let glass = want_glass && transparency_enabled();
    unsafe {
        let dark: i32 = 1;
        let _ = DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, &dark as *const _ as *const _, 4);
        let corner = DWMWCP_ROUND;
        let _ = DwmSetWindowAttribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, &corner as *const _ as *const _, 4);
        let border = COLORREF(0x0040_3A2E); // #2E3A40-ish hairline (BGR)
        let _ = DwmSetWindowAttribute(hwnd, DWMWA_BORDER_COLOR, &border as *const _ as *const _, 4);
        if glass {
            let backdrop = DWMSBT_TRANSIENTWINDOW; // acrylic
            let _ = DwmSetWindowAttribute(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, &backdrop as *const _ as *const _, 4);
            let m = MARGINS { cxLeftWidth: -1, cxRightWidth: -1, cyTopHeight: -1, cyBottomHeight: -1 };
            let _ = DwmExtendFrameIntoClientArea(hwnd, &m);
        }
    }
    glass
}

/// The work area (screen minus taskbar) of the monitor nearest a point.
pub fn work_area_at(p: POINT) -> RECT {
    unsafe {
        let mon = MonitorFromPoint(p, MONITOR_DEFAULTTONEAREST);
        let mut mi = MONITORINFO { cbSize: std::mem::size_of::<MONITORINFO>() as u32, ..Default::default() };
        let _ = GetMonitorInfoW(mon, &mut mi);
        mi.rcWork
    }
}

/// DPI of the monitor nearest a point.
pub fn dpi_at(p: POINT) -> u32 {
    use windows::Win32::UI::HiDpi::{GetDpiForMonitor, MDT_EFFECTIVE_DPI};
    unsafe {
        let mon = MonitorFromPoint(p, MONITOR_DEFAULTTONEAREST);
        let (mut x, mut y) = (96u32, 96u32);
        let _ = GetDpiForMonitor(mon, MDT_EFFECTIVE_DPI, &mut x, &mut y);
        x
    }
}

/// Where to open a panel of `size` (pixels) next to the tray: above a bottom taskbar, below a
/// top one, beside a side one, otherwise at the cursor. Always inside the work area.
pub fn place_near_tray(cursor: POINT, size: (i32, i32), gap: i32) -> POINT {
    let work = work_area_at(cursor);
    let (w, h) = size;
    let mut x = cursor.x - w / 2;
    let mut y = cursor.y - h - gap;
    if cursor.y >= work.bottom {
        y = work.bottom - h - gap;
    } else if cursor.y < work.top {
        y = work.top + gap;
    } else if cursor.x >= work.right {
        x = work.right - w - gap;
        y = cursor.y - h / 2;
    } else if cursor.x < work.left {
        x = work.left + gap;
        y = cursor.y - h / 2;
    }
    x = x.clamp(work.left + gap, (work.right - w - gap).max(work.left));
    y = y.clamp(work.top + gap, (work.bottom - h - gap).max(work.top));
    POINT { x, y }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn panels_stay_on_screen() {
        // Not dependent on the real monitor layout: only the clamping arithmetic.
        let p = place_near_tray(POINT { x: 100_000, y: 100_000 }, (300, 400), 12);
        let work = work_area_at(POINT { x: 100_000, y: 100_000 });
        assert!(p.x + 300 <= work.right && p.y + 400 <= work.bottom);
        assert!(p.x >= work.left && p.y >= work.top);
    }
}
