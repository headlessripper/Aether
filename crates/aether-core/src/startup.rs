//! Start with Windows: one value under HKCU\...\Run. Per user, no admin rights needed.

use windows::Win32::Foundation::ERROR_SUCCESS;
use windows::Win32::System::Registry::{
    HKEY, HKEY_CURRENT_USER, KEY_READ, KEY_SET_VALUE, REG_SZ, RegCloseKey, RegDeleteValueW,
    RegOpenKeyExW, RegQueryValueExW, RegSetValueExW,
};
use windows::core::w;

const RUN_KEY: windows::core::PCWSTR = w!("Software\\Microsoft\\Windows\\CurrentVersion\\Run");
const VALUE: windows::core::PCWSTR = w!("Aether");

fn command_line() -> String {
    format!("\"{}\" --background", crate::paths::exe_path().display())
}

fn open(access: windows::Win32::System::Registry::REG_SAM_FLAGS) -> Option<HKEY> {
    let mut key = HKEY::default();
    let rc = unsafe { RegOpenKeyExW(HKEY_CURRENT_USER, RUN_KEY, None, access, &mut key) };
    (rc == ERROR_SUCCESS).then_some(key)
}

/// Turns start-with-Windows on or off, pointing at the currently running executable.
pub fn set_enabled(enabled: bool) {
    let Some(key) = open(KEY_SET_VALUE) else {
        crate::warn!("could not open the Run key");
        return;
    };
    unsafe {
        if enabled {
            let wide: Vec<u16> = command_line().encode_utf16().chain(Some(0)).collect();
            let bytes = std::slice::from_raw_parts(wide.as_ptr() as *const u8, wide.len() * 2);
            let rc = RegSetValueExW(key, VALUE, None, REG_SZ, Some(bytes));
            if rc != ERROR_SUCCESS {
                crate::warn!("could not register for startup: {rc:?}");
            }
        } else {
            let _ = RegDeleteValueW(key, VALUE);
        }
        let _ = RegCloseKey(key);
    }
}

/// True if the Run entry exists and points at this executable.
pub fn is_enabled() -> bool {
    let Some(key) = open(KEY_READ) else { return false };
    let mut buf = vec![0u16; 1024];
    let mut size = (buf.len() * 2) as u32;
    let rc = unsafe {
        RegQueryValueExW(key, VALUE, None, None, Some(buf.as_mut_ptr() as *mut u8), Some(&mut size))
    };
    unsafe {
        let _ = RegCloseKey(key);
    }
    if rc != ERROR_SUCCESS {
        return false;
    }
    let len = (size as usize / 2).saturating_sub(1);
    let stored = String::from_utf16_lossy(&buf[..len.min(buf.len())]);
    stored.eq_ignore_ascii_case(&command_line())
}

/// Keeps the Run entry in step with the setting (the exe may have moved after an update).
pub fn sync(enabled: bool) {
    if enabled != is_enabled() || enabled {
        set_enabled(enabled);
    }
}
