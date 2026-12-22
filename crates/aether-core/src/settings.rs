//! User settings, stored as JSON in %APPDATA%\Zashiron\Aether\settings.json.
//! Unknown or missing fields fall back to defaults, so older files keep working.

use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use windows::Win32::UI::Input::KeyboardAndMouse::{
    HOT_KEY_MODIFIERS, MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, MOD_WIN,
};

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(default)]
pub struct Settings {
    /// OpenVox voice id, e.g. "af_heart".
    pub voice: String,
    /// Reading speed, 0.5–2.0.
    pub speed: f32,
    pub start_with_windows: bool,
    pub show_tray_icon: bool,
    /// Hotkeys, written like "Ctrl+Alt+R".
    pub hotkey_read_region: String,
    pub hotkey_read_selection: String,
    pub hotkey_pause: String,
    /// Opens voice mode (talk to the assistant).
    pub hotkey_voice: String,
    /// Opens voice mode dictating into the app in front.
    pub hotkey_dictate: String,
    /// Listen for "Hey Aether" in the background (opens voice mode). Off by default: it keeps
    /// the microphone open, and Windows shows that it's in use.
    pub listen_wake: bool,
    /// Settings the core doesn't use itself (Studio's and the assistant's: web access, agent
    /// permissions, ...). Kept as they are, so saving here never drops them.
    #[serde(flatten)]
    pub extra: serde_json::Map<String, serde_json::Value>,
    /// Snap a dragged box to whole lines.
    pub snap_to_lines: bool,
    /// "auto", "cpu" or "gpu".
    pub compute: String,
    /// Minutes the voice model stays loaded after the last request. 0 = unload at once.
    pub voice_idle_minutes: u32,
    /// Path to the Python used for the voice worker. Empty = the bundled one.
    pub python: String,
    /// Triple-click anywhere opens the drag-to-read overlay.
    pub triple_click: bool,
    /// Stop reading when the user starts talking (OpenVox barge-in; uses the microphone
    /// only while Aether is speaking).
    pub stop_by_voice: bool,
    /// Esc stops reading (only watched while Aether is speaking; Esc still reaches the app).
    pub esc_stops: bool,
    /// The floating Pause / Stop bar while reading.
    pub show_reading_bar: bool,
    /// Glass (acrylic) behind Aether's panels; off = solid. Windows' own "Transparency
    /// effects" setting turns it off as well.
    pub glass: bool,
    /// Per-app preferences, keyed by executable name (lower case).
    pub apps: HashMap<String, AppProfile>,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct AppProfile {
    pub speed: Option<f32>,
    pub voice: Option<String>,
}

impl Default for Settings {
    fn default() -> Self {
        Settings {
            voice: "af_heart".into(),
            speed: 1.0,
            start_with_windows: true,
            show_tray_icon: true,
            hotkey_read_region: "Ctrl+Alt+R".into(),
            hotkey_read_selection: "Ctrl+Alt+E".into(),
            hotkey_pause: "Ctrl+Alt+P".into(),
            hotkey_voice: "Ctrl+Alt+Space".into(),
            hotkey_dictate: "Ctrl+Alt+D".into(),
            listen_wake: false,
            extra: serde_json::Map::new(),
            snap_to_lines: true,
            triple_click: true,
            stop_by_voice: false,
            esc_stops: true,
            show_reading_bar: true,
            glass: true,
            compute: "auto".into(),
            voice_idle_minutes: 5,
            python: String::new(),
            apps: HashMap::new(),
        }
    }
}

impl Settings {
    pub fn path() -> std::path::PathBuf {
        crate::paths::config_dir().join("settings.json")
    }

    pub fn load() -> Settings {
        match std::fs::read_to_string(Self::path()) {
            Ok(text) => serde_json::from_str(&text).unwrap_or_else(|e| {
                crate::warn!("settings.json is invalid ({e}); using defaults");
                Settings::default()
            }),
            Err(_) => Settings::default(),
        }
    }

    pub fn save(&self) {
        let path = Self::path();
        if let Some(dir) = path.parent() {
            let _ = std::fs::create_dir_all(dir);
        }
        // Write to a temp file and rename, so a crash never leaves a half-written file.
        let tmp = path.with_extension("json.tmp");
        if let Ok(text) = serde_json::to_string_pretty(self) {
            if std::fs::write(&tmp, text).is_ok() {
                let _ = std::fs::rename(&tmp, &path);
            }
        }
    }

    /// Speed and voice for a given app, falling back to the global ones.
    pub fn voice_for(&self, app: Option<&str>) -> (String, f32) {
        let profile = app.and_then(|a| self.apps.get(&a.to_lowercase()));
        let voice = profile.and_then(|p| p.voice.clone()).unwrap_or_else(|| self.voice.clone());
        let speed = profile.and_then(|p| p.speed).unwrap_or(self.speed);
        (voice, speed.clamp(0.5, 2.0))
    }
}

/// A parsed hotkey ready for RegisterHotKey.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Hotkey {
    pub modifiers: HOT_KEY_MODIFIERS,
    pub vk: u32,
}

impl Hotkey {
    pub fn parse(text: &str) -> Option<Hotkey> {
        let mut modifiers = MOD_NOREPEAT;
        let mut vk = None;
        for part in text.split('+').map(|p| p.trim().to_ascii_lowercase()) {
            match part.as_str() {
                "ctrl" | "control" => modifiers |= MOD_CONTROL,
                "alt" => modifiers |= MOD_ALT,
                "shift" => modifiers |= MOD_SHIFT,
                "win" | "windows" => modifiers |= MOD_WIN,
                "space" => vk = Some(0x20),
                "enter" => vk = Some(0x0D),
                "esc" | "escape" => vk = Some(0x1B),
                key if key.len() == 1 => {
                    let c = key.chars().next()?.to_ascii_uppercase();
                    if c.is_ascii_alphanumeric() {
                        vk = Some(c as u32);
                    } else {
                        return None;
                    }
                }
                key if key.starts_with('f') && key.len() <= 3 => {
                    let n: u32 = key[1..].parse().ok()?;
                    if (1..=24).contains(&n) {
                        vk = Some(0x70 + n - 1);
                    } else {
                        return None;
                    }
                }
                _ => return None,
            }
        }
        // A hotkey needs at least one modifier, or it would steal a plain key from every app.
        if modifiers == MOD_NOREPEAT {
            return None;
        }
        Some(Hotkey { modifiers, vk: vk? })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_hotkeys() {
        let h = Hotkey::parse("Ctrl+Alt+R").unwrap();
        assert_eq!(h.vk, 'R' as u32);
        assert_eq!(h.modifiers, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT);
        assert_eq!(Hotkey::parse("win+shift+f5").unwrap().vk, 0x74);
        assert!(Hotkey::parse("R").is_none(), "a bare key is refused");
        assert!(Hotkey::parse("Ctrl+Hyper+R").is_none());
    }

    #[test]
    fn per_app_profile_overrides() {
        let mut s = Settings::default();
        s.apps.insert("acrord32.exe".into(), AppProfile { speed: Some(1.4), voice: None });
        assert_eq!(s.voice_for(Some("AcroRd32.exe")), ("af_heart".to_string(), 1.4));
        assert_eq!(s.voice_for(Some("notepad.exe")), ("af_heart".to_string(), 1.0));
    }

    #[test]
    fn old_files_keep_working() {
        let s: Settings = serde_json::from_str(r#"{"speed": 1.2}"#).unwrap();
        assert_eq!(s.speed, 1.2);
        assert_eq!(s.voice, "af_heart");
    }
}

#[cfg(test)]
mod keep_unknown_tests {
    use super::Settings;

    #[test]
    fn saving_keeps_settings_the_core_does_not_know() {
        let text = r#"{"voice":"af_bella","allow_web":false,"agent_scopes":{"act":"ask"}}"#;
        let s: Settings = serde_json::from_str(text).unwrap();
        assert_eq!(s.voice, "af_bella");
        let back: serde_json::Value = serde_json::to_value(&s).unwrap();
        assert_eq!(back["allow_web"], serde_json::json!(false));
        assert_eq!(back["agent_scopes"]["act"], "ask");
    }
}
