//! Spoken alerts: Aether says it out loud when something needs you soon.
//!
//! Watched every 30 seconds, all from cheap Windows calls:
//! - battery, while unplugged: at 20 %, 10 % and 5 % (each said once; plugging in resets them)
//! - the system drive nearly full: under 5 GB free (at most every 12 hours; urgent under 1 GB)
//! - memory nearly full: 95 % in use for a minute (at most every 30 minutes)
//!
//! Each alert is also a tray notification. Unless it's urgent, it waits while Aether is reading to
//! you or a full-screen app (a game, a presentation) is in front. Turned off by `spoken_alerts: false`.

use std::time::{Duration, Instant};

use windows::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;
use windows::Win32::System::Power::{GetSystemPowerStatus, SYSTEM_POWER_STATUS};
use windows::Win32::System::SystemInformation::{GlobalMemoryStatusEx, MEMORYSTATUSEX};
use windows::core::HSTRING;

#[derive(Debug, Clone, PartialEq)]
pub struct Alert {
    pub key: &'static str,
    pub title: String,
    pub text: String,
    pub urgent: bool,
}

/// One reading of the PC. `None` where Windows couldn't say.
#[derive(Debug, Clone, Default)]
pub struct Probe {
    /// (percent, on battery, minutes left) when the PC has a battery.
    pub battery: Option<(u8, bool, Option<u32>)>,
    /// Free bytes on the system drive, and its letter.
    pub disk_free: Option<(u64, char)>,
    pub memory_load: Option<u32>,
}

#[derive(Default)]
pub struct Watch {
    battery_said: Option<u8>,
    disk_said: Option<Instant>,
    memory_high: u32,
    memory_said: Option<Instant>,
}

const BATTERY_STEPS: [u8; 3] = [20, 10, 5];
const GB: u64 = 1 << 30;

impl Watch {
    pub fn check(&mut self, p: &Probe, now: Instant) -> Vec<Alert> {
        let mut out = Vec::new();

        if let Some((pct, unplugged, minutes)) = p.battery {
            if !unplugged {
                self.battery_said = None;
            } else if let Some(step) = BATTERY_STEPS.iter().copied().filter(|s| pct <= *s).min() {
                if self.battery_said.is_none_or(|said| step < said) {
                    self.battery_said = Some(step);
                    let left = minutes.filter(|m| *m > 0 && *m < 24 * 60).map(|m| {
                        if m >= 90 { format!(", about {} hours left", (m + 30) / 60) } else { format!(", about {m} minutes left") }
                    }).unwrap_or_default();
                    let (title, advice, urgent) = match step {
                        20 => ("Battery low", "Plug in soon.", false),
                        10 => ("Battery very low", "Plug in now.", true),
                        _ => ("Battery almost empty", "Plug in now, or save your work: the PC will go to sleep soon.", true),
                    };
                    out.push(Alert { key: "battery", title: title.into(), text: format!("Battery at {pct} percent{left}. {advice}"), urgent });
                }
            }
        }

        if let Some((free, drive)) = p.disk_free {
            let due = self.disk_said.is_none_or(|t| now.duration_since(t) > Duration::from_secs(12 * 3600));
            if free < 5 * GB && due {
                self.disk_said = Some(now);
                let amount = if free < GB { format!("{} megabytes", free / (1 << 20)) } else { format!("{:.1} gigabytes", free as f64 / GB as f64) };
                out.push(Alert {
                    key: "disk",
                    title: format!("Drive {drive}: almost full"),
                    text: format!("Your {drive} drive is almost full: {amount} left. Windows and your apps may stop working properly. Empty the Recycle Bin or delete large files you don't need."),
                    urgent: free < GB,
                });
            }
        }

        if let Some(load) = p.memory_load {
            self.memory_high = if load >= 95 { self.memory_high + 1 } else { 0 };
            let due = self.memory_said.is_none_or(|t| now.duration_since(t) > Duration::from_secs(30 * 60));
            if self.memory_high >= 2 && due {
                self.memory_said = Some(now);
                out.push(Alert {
                    key: "memory",
                    title: "Memory almost full".into(),
                    text: format!("Memory is {load} percent full, so the PC will slow down. Closing apps or browser tabs you're not using will help."),
                    urgent: false,
                });
            }
        }
        out
    }
}

/// Reads the PC. Well under a millisecond.
pub fn probe() -> Probe {
    let mut p = Probe::default();
    unsafe {
        let mut power = SYSTEM_POWER_STATUS::default();
        // BatteryFlag 128: no battery; 255: unknown. BatteryLifePercent 255: unknown.
        if GetSystemPowerStatus(&mut power).is_ok() && power.BatteryFlag & 128 == 0 && power.BatteryFlag != 255 && power.BatteryLifePercent <= 100 {
            let minutes = (power.BatteryLifeTime != u32::MAX).then(|| power.BatteryLifeTime / 60);
            p.battery = Some((power.BatteryLifePercent, power.ACLineStatus == 0, minutes));
        }
        let drive = std::env::var("SystemDrive").ok().and_then(|d| d.chars().next()).unwrap_or('C');
        let mut free = 0u64;
        if GetDiskFreeSpaceExW(&HSTRING::from(format!("{drive}:\\")), Some(&mut free), None, None).is_ok() {
            p.disk_free = Some((free, drive));
        }
        let mut mem = MEMORYSTATUSEX { dwLength: std::mem::size_of::<MEMORYSTATUSEX>() as u32, ..Default::default() };
        if GlobalMemoryStatusEx(&mut mem).is_ok() {
            p.memory_load = Some(mem.dwMemoryLoad);
        }
    }
    p
}

/// Watches in the background and hands each alert to `send`.
pub fn start(send: impl Fn(Alert) + Send + 'static) {
    std::thread::Builder::new()
        .name("alerts".into())
        .spawn(move || {
            let mut watch = Watch::default();
            std::thread::sleep(Duration::from_secs(20)); // let startup settle
            loop {
                for a in watch.check(&probe(), Instant::now()) {
                    send(a);
                }
                std::thread::sleep(Duration::from_secs(30));
            }
        })
        .ok();
}

#[cfg(test)]
mod tests {
    use super::*;

    fn bat(pct: u8, unplugged: bool) -> Probe {
        Probe { battery: Some((pct, unplugged, Some(25))), ..Default::default() }
    }

    #[test]
    fn battery_steps_once_each_and_reset_on_plugging_in() {
        let mut w = Watch::default();
        let t = Instant::now();
        assert!(w.check(&bat(35, true), t).is_empty());
        let a = w.check(&bat(20, true), t);
        assert_eq!(a.len(), 1);
        assert_eq!(a[0].text, "Battery at 20 percent, about 25 minutes left. Plug in soon.");
        assert!(!a[0].urgent);
        assert!(w.check(&bat(19, true), t).is_empty());
        assert!(w.check(&bat(15, true), t).is_empty());
        let a = w.check(&bat(9, true), t);
        assert!(a[0].urgent && a[0].title == "Battery very low");
        assert!(w.check(&bat(8, false), t).is_empty()); // plugged in
        assert_eq!(w.check(&bat(8, true), t)[0].title, "Battery very low"); // unplugged again: said again
        assert_eq!(w.check(&bat(4, true), t)[0].title, "Battery almost empty");
    }

    #[test]
    fn jumping_straight_to_low_says_the_lowest_step_only() {
        let mut w = Watch::default();
        let a = w.check(&bat(7, true), Instant::now());
        assert_eq!(a.len(), 1);
        assert_eq!(a[0].title, "Battery very low");
    }

    #[test]
    fn plugged_in_or_no_battery_is_quiet() {
        let mut w = Watch::default();
        assert!(w.check(&bat(3, false), Instant::now()).is_empty());
        assert!(w.check(&Probe::default(), Instant::now()).is_empty());
    }

    #[test]
    fn disk_alert_repeats_after_twelve_hours_only() {
        let mut w = Watch::default();
        let t = Instant::now();
        let p = Probe { disk_free: Some((3 * GB, 'C')), ..Default::default() };
        let a = w.check(&p, t);
        assert_eq!(a[0].title, "Drive C: almost full");
        assert!(a[0].text.contains("3.0 gigabytes") && !a[0].urgent);
        assert!(w.check(&p, t + Duration::from_secs(3600)).is_empty());
        assert_eq!(w.check(&p, t + Duration::from_secs(13 * 3600)).len(), 1);
        let tiny = Probe { disk_free: Some((300 << 20, 'C')), ..Default::default() };
        let mut w = Watch::default();
        let a = w.check(&tiny, t);
        assert!(a[0].urgent && a[0].text.contains("300 megabytes"));
        assert!(w.check(&Probe { disk_free: Some((50 * GB, 'C')), ..Default::default() }, t).is_empty());
    }

    #[test]
    fn memory_needs_two_high_readings() {
        let mut w = Watch::default();
        let t = Instant::now();
        let high = Probe { memory_load: Some(97), ..Default::default() };
        assert!(w.check(&high, t).is_empty());
        assert_eq!(w.check(&high, t).len(), 1);
        assert!(w.check(&high, t).is_empty()); // not again for 30 minutes
        assert!(w.check(&Probe { memory_load: Some(60), ..Default::default() }, t).is_empty());
    }
}

#[cfg(test)]
mod live {
    #[test]
    #[ignore = "reads this PC"]
    fn print_probe() {
        println!("{:?}", super::probe());
    }
}
