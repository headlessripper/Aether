//! Notification-area icon. Picks the light or dark Æ to match the taskbar, and re-adds itself
//! when Explorer restarts.

use windows::Win32::Foundation::{HWND, LPARAM, WPARAM};
use windows::Win32::System::Registry::{HKEY_CURRENT_USER, RRF_RT_REG_DWORD, RegGetValueW};
use windows::Win32::UI::HiDpi::{GetDpiForWindow, GetSystemMetricsForDpi};
use windows::Win32::UI::Shell::{
    NIF_ICON, NIF_INFO, NIF_MESSAGE, NIF_SHOWTIP, NIF_TIP, NIIF_NOSOUND, NIIF_USER, NIM_ADD,
    NIM_DELETE, NIM_MODIFY, NIM_SETVERSION, NOTIFYICON_VERSION_4, NOTIFYICONDATAW,
    Shell_NotifyIconW,
};
use windows::Win32::UI::WindowsAndMessaging::{
    CreateIconFromResourceEx, DestroyIcon, HICON, LR_DEFAULTCOLOR, SM_CXSMICON,
    WM_APP,
};
use windows::core::w;

pub const WM_TRAY: u32 = WM_APP + 1;
const TRAY_ID: u32 = 1;

static ICON_DARK: &[u8] = include_bytes!("../../../brand/aether-tray-dark.ico");
static ICON_LIGHT: &[u8] = include_bytes!("../../../brand/aether-tray-light.ico");

pub struct Tray {
    hwnd: HWND,
    icon: HICON,
    added: bool,
    tip: String,
}

/// True when Windows uses the light theme for the taskbar.
fn taskbar_is_light() -> bool {
    let mut value: u32 = 0;
    let mut size = 4u32;
    let rc = unsafe {
        RegGetValueW(
            HKEY_CURRENT_USER,
            w!("Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize"),
            w!("SystemUsesLightTheme"),
            RRF_RT_REG_DWORD,
            None,
            Some(&mut value as *mut u32 as *mut _),
            Some(&mut size),
        )
    };
    rc.is_ok() && value == 1
}

/// Picks the PNG entry of an .ico file closest to (and not smaller than) `size`.
fn ico_entry(ico: &[u8], size: u32) -> Option<&[u8]> {
    let count = u16::from_le_bytes([ico[4], ico[5]]) as usize;
    let mut best: Option<(u32, &[u8])> = None;
    for i in 0..count {
        let e = 6 + i * 16;
        let dim = if ico[e] == 0 { 256 } else { ico[e] as u32 };
        let len = u32::from_le_bytes(ico[e + 8..e + 12].try_into().ok()?) as usize;
        let off = u32::from_le_bytes(ico[e + 12..e + 16].try_into().ok()?) as usize;
        let data = ico.get(off..off + len)?;
        let better = match best {
            None => true,
            Some((b, _)) => {
                (dim >= size && (b < size || dim < b)) || (b < size && dim > b)
            }
        };
        if better {
            best = Some((dim, data));
        }
    }
    best.map(|(_, d)| d)
}

fn load_icon(hwnd: HWND) -> HICON {
    let dpi = unsafe { GetDpiForWindow(hwnd) };
    let size = unsafe { GetSystemMetricsForDpi(SM_CXSMICON, dpi) }.max(16) as u32;
    let ico = if taskbar_is_light() { ICON_LIGHT } else { ICON_DARK };
    let data = ico_entry(ico, size).unwrap_or(&ico[ico.len() - 1..]);
    unsafe {
        CreateIconFromResourceEx(data, true, 0x0003_0000, size as i32, size as i32, LR_DEFAULTCOLOR)
            .unwrap_or_default()
    }
}

fn copy_wide(dst: &mut [u16], text: &str) {
    let mut n = 0;
    for (i, c) in text.encode_utf16().take(dst.len() - 1).enumerate() {
        dst[i] = c;
        n = i + 1;
    }
    dst[n] = 0;
}

impl Tray {
    pub fn new(hwnd: HWND) -> Tray {
        Tray { hwnd, icon: HICON::default(), added: false, tip: "Aether".into() }
    }

    fn data(&self) -> NOTIFYICONDATAW {
        let mut nid = NOTIFYICONDATAW {
            cbSize: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
            hWnd: self.hwnd,
            uID: TRAY_ID,
            uFlags: NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP,
            uCallbackMessage: WM_TRAY,
            hIcon: self.icon,
            ..Default::default()
        };
        copy_wide(&mut nid.szTip, &self.tip);
        nid
    }

    pub fn show(&mut self) {
        if self.icon.is_invalid() {
            self.icon = load_icon(self.hwnd);
        }
        let mut nid = self.data();
        unsafe {
            if self.added {
                let _ = Shell_NotifyIconW(NIM_MODIFY, &nid);
            } else if Shell_NotifyIconW(NIM_ADD, &nid).as_bool() {
                nid.Anonymous.uVersion = NOTIFYICON_VERSION_4;
                let _ = Shell_NotifyIconW(NIM_SETVERSION, &nid);
                self.added = true;
            }
        }
    }

    pub fn hide(&mut self) {
        if self.added {
            let nid = self.data();
            unsafe {
                let _ = Shell_NotifyIconW(NIM_DELETE, &nid);
            }
            self.added = false;
        }
    }

    /// Explorer restarted: the icon is gone and must be added again.
    pub fn readd(&mut self) {
        self.added = false;
        self.show();
    }

    /// Theme or DPI changed: reload the icon.
    pub fn refresh_icon(&mut self) {
        let old = self.icon;
        self.icon = load_icon(self.hwnd);
        if self.added {
            let nid = self.data();
            unsafe {
                let _ = Shell_NotifyIconW(NIM_MODIFY, &nid);
            }
        }
        if !old.is_invalid() {
            unsafe {
                let _ = DestroyIcon(old);
            }
        }
    }

    pub fn set_tip(&mut self, tip: &str) {
        if self.tip == tip {
            return;
        }
        self.tip = tip.to_string();
        if self.added {
            let nid = self.data();
            unsafe {
                let _ = Shell_NotifyIconW(NIM_MODIFY, &nid);
            }
        }
    }

    /// A quiet Windows notification (used when nothing could be read).
    pub fn notify(&self, title: &str, body: &str) {
        if !self.added {
            return;
        }
        let mut nid = self.data();
        nid.uFlags = NIF_INFO;
        nid.dwInfoFlags = NIIF_USER | NIIF_NOSOUND;
        nid.hBalloonIcon = self.icon;
        copy_wide(&mut nid.szInfoTitle, title);
        copy_wide(&mut nid.szInfo, body);
        unsafe {
            let _ = Shell_NotifyIconW(NIM_MODIFY, &nid);
        }
    }
}

impl Drop for Tray {
    fn drop(&mut self) {
        self.hide();
        if !self.icon.is_invalid() {
            unsafe {
                let _ = DestroyIcon(self.icon);
            }
        }
    }
}

/// Splits a NOTIFYICON_VERSION_4 callback into (event, x, y).
pub fn decode(wparam: WPARAM, lparam: LPARAM) -> (u32, i32, i32) {
    let event = (lparam.0 as u32) & 0xFFFF;
    let x = (wparam.0 as u32 & 0xFFFF) as i16 as i32;
    let y = ((wparam.0 as u32 >> 16) & 0xFFFF) as i16 as i32;
    (event, x, y)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn picks_closest_icon_size() {
        let d16 = ico_entry(ICON_DARK, 16).unwrap();
        let d20 = ico_entry(ICON_DARK, 20).unwrap();
        let d18 = ico_entry(ICON_DARK, 18).unwrap();
        assert_ne!(d16, d20);
        assert_eq!(d18, d20, "18 px rounds up to the 20 px drawing");
        assert!(ico_entry(ICON_DARK, 512).is_some(), "falls back to the largest");
    }
}
