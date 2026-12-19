//! GPU or CPU, decided at the moment of each request from cheap signals, and learned from how
//! fast each device actually was on this machine. Nothing here runs between requests.
//!
//! One arbiter serves every model Aether runs ("workloads"): the voice, and the agent's
//! language model. Each workload learns its own speeds and states how much video memory it
//! needs; the signals (games, battery, free video memory) are shared.

use serde::{Deserialize, Serialize};
use windows::Win32::Graphics::Dxgi::{
    CreateDXGIFactory1, DXGI_ADAPTER_FLAG_SOFTWARE, DXGI_MEMORY_SEGMENT_GROUP_LOCAL,
    DXGI_QUERY_VIDEO_MEMORY_INFO, IDXGIAdapter3, IDXGIFactory1,
};
use windows::Win32::System::Power::{GetSystemPowerStatus, SYSTEM_POWER_STATUS};
use windows::Win32::UI::Shell::{
    QUNS_BUSY, QUNS_PRESENTATION_MODE, QUNS_RUNNING_D3D_FULL_SCREEN, SHQueryUserNotificationState,
};
use windows::core::Interface;

#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub enum Device {
    Cpu,
    Gpu,
}

impl Device {
    pub fn as_str(&self) -> &'static str {
        match self {
            Device::Cpu => "cpu",
            Device::Gpu => "gpu",
        }
    }
}

/// What the machine looks like right now.
#[derive(Clone, Debug, Default)]
pub struct Signals {
    /// The voice worker can run on a GPU (onnxruntime has a CUDA or DirectML provider).
    pub gpu_runtime: bool,
    /// Free video memory this process may use, in MB.
    pub vram_free_mb: Option<u64>,
    /// A full-screen game, presentation or busy state.
    pub fullscreen: bool,
    pub on_battery: bool,
}

/// Measured cost per unit of work, lower is faster: for the voice, seconds of compute per second
/// of audio; for the language model, seconds per 100 generated tokens.
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Stats {
    pub rtf_cpu: Option<f32>,
    pub rtf_gpu: Option<f32>,
    pub runs_cpu: u32,
    pub runs_gpu: u32,
}

pub struct Arbiter {
    pub stats: Stats,
    /// Which model this arbiter decides for: "voice" or "llm".
    pub workload: &'static str,
    /// Video memory the workload needs free before the GPU is considered.
    pub min_vram_mb: u64,
}

impl Arbiter {
    fn path_for(workload: &str) -> std::path::PathBuf {
        match workload {
            "voice" => crate::paths::local_dir().join("device-stats.json"),
            w => crate::paths::local_dir().join(format!("device-stats-{w}.json")),
        }
    }

    fn path(&self) -> std::path::PathBuf {
        Self::path_for(self.workload)
    }

    /// The voice (Kokoro): small, wants ~700 MB of video memory.
    pub fn load() -> Arbiter {
        Self::load_for("voice", 700)
    }

    pub fn load_for(workload: &'static str, min_vram_mb: u64) -> Arbiter {
        let stats = std::fs::read_to_string(Self::path_for(workload))
            .ok()
            .and_then(|t| serde_json::from_str(&t).ok())
            .unwrap_or_default();
        Arbiter { stats, workload, min_vram_mb }
    }

    /// `policy` is the user's setting: "auto", "cpu" or "gpu".
    pub fn choose(&self, policy: &str, s: &Signals) -> (Device, &'static str) {
        match policy {
            "cpu" => return (Device::Cpu, "set to CPU"),
            "gpu" if s.gpu_runtime => return (Device::Gpu, "set to GPU"),
            "gpu" => return (Device::Cpu, "set to GPU, but no GPU runtime is installed"),
            _ => {}
        }
        if !s.gpu_runtime {
            return (Device::Cpu, "no GPU runtime");
        }
        if s.fullscreen {
            return (Device::Cpu, "a full-screen app is using the GPU");
        }
        if s.on_battery {
            return (Device::Cpu, "on battery");
        }
        if s.vram_free_mb.map(|m| m < self.min_vram_mb).unwrap_or(false) {
            return (Device::Cpu, "GPU memory is low");
        }
        match (self.stats.rtf_cpu, self.stats.rtf_gpu) {
            (Some(c), Some(g)) if g < c * 0.85 => (Device::Gpu, "GPU measured faster here"),
            (Some(_), Some(_)) => (Device::Cpu, "CPU measured as fast or faster here"),
            (_, None) => (Device::Gpu, "measuring the GPU once"),
            (None, Some(_)) => (Device::Cpu, "measuring the CPU once"),
        }
    }

    /// Records one finished request and saves the statistics.
    pub fn record(&mut self, device: Device, audio_s: f32, compute_s: f32) {
        if self.update(device, audio_s, compute_s) {
            if let Some(dir) = self.path().parent() {
                let _ = std::fs::create_dir_all(dir);
            }
            if let Ok(t) = serde_json::to_string_pretty(&self.stats) {
                let _ = std::fs::write(self.path(), t);
            }
        }
    }

    /// Folds one measurement into the running average. Short clips are noisy, so they
    /// count for less (and clips under 0.3 s are ignored). Returns false if ignored.
    pub fn update(&mut self, device: Device, audio_s: f32, compute_s: f32) -> bool {
        if audio_s < 0.3 {
            return false;
        }
        self.update_cost(device, compute_s / audio_s, (audio_s / 10.0).clamp(0.15, 0.5));
        true
    }

    /// Records a measured cost directly (lower is faster), weighted by `alpha`, and saves.
    pub fn record_cost(&mut self, device: Device, cost: f32, alpha: f32) {
        if !(cost.is_finite() && cost > 0.0) {
            return;
        }
        self.update_cost(device, cost, alpha.clamp(0.1, 0.6));
        if let Some(dir) = self.path().parent() {
            let _ = std::fs::create_dir_all(dir);
        }
        if let Ok(t) = serde_json::to_string_pretty(&self.stats) {
            let _ = std::fs::write(self.path(), t);
        }
    }

    fn update_cost(&mut self, device: Device, rtf: f32, alpha: f32) {
        let (slot, runs) = match device {
            Device::Cpu => (&mut self.stats.rtf_cpu, &mut self.stats.runs_cpu),
            Device::Gpu => (&mut self.stats.rtf_gpu, &mut self.stats.runs_gpu),
        };
        *slot = Some(match *slot {
            Some(old) => old * (1.0 - alpha) + rtf * alpha,
            None => rtf,
        });
        *runs += 1;
    }
}

/// A GPU with enough dedicated memory to be worth using, and that isn't a software adapter.
pub fn has_gpu(min_dedicated_mb: u64) -> bool {
    unsafe {
        let Ok(factory) = CreateDXGIFactory1::<IDXGIFactory1>() else { return false };
        let mut i = 0;
        while let Ok(adapter) = factory.EnumAdapters1(i) {
            i += 1;
            if let Ok(desc) = adapter.GetDesc1() {
                if desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE.0 as u32 == 0 && desc.DedicatedVideoMemory as u64 / (1024 * 1024) >= min_dedicated_mb {
                    return true;
                }
            }
        }
        false
    }
}

/// Reads the signals. Each call costs well under a millisecond.
pub fn signals(gpu_runtime: bool) -> Signals {
    let mut s = Signals { gpu_runtime, ..Default::default() };
    unsafe {
        if let Ok(state) = SHQueryUserNotificationState() {
            s.fullscreen = state == QUNS_RUNNING_D3D_FULL_SCREEN || state == QUNS_PRESENTATION_MODE || state == QUNS_BUSY;
        }
        let mut power = SYSTEM_POWER_STATUS::default();
        if GetSystemPowerStatus(&mut power).is_ok() {
            s.on_battery = power.ACLineStatus == 0;
        }
    }
    if gpu_runtime {
        s.vram_free_mb = vram_free_mb();
    }
    s
}

/// Free local video memory on the adapter with the most dedicated memory.
fn vram_free_mb() -> Option<u64> {
    unsafe {
        let factory: IDXGIFactory1 = CreateDXGIFactory1().ok()?;
        let mut best: Option<(u64, IDXGIAdapter3)> = None;
        let mut i = 0;
        while let Ok(adapter) = factory.EnumAdapters1(i) {
            i += 1;
            let Ok(desc) = adapter.GetDesc1() else { continue };
            if desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE.0 as u32 != 0 {
                continue;
            }
            let dedicated = desc.DedicatedVideoMemory as u64;
            if best.as_ref().map(|(d, _)| dedicated > *d).unwrap_or(true) {
                if let Ok(a3) = adapter.cast::<IDXGIAdapter3>() {
                    best = Some((dedicated, a3));
                }
            }
        }
        let (_, adapter) = best?;
        let mut info = DXGI_QUERY_VIDEO_MEMORY_INFO::default();
        adapter.QueryVideoMemoryInfo(0, DXGI_MEMORY_SEGMENT_GROUP_LOCAL, &mut info).ok()?;
        Some(info.Budget.saturating_sub(info.CurrentUsage) / (1024 * 1024))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn good() -> Signals {
        Signals { gpu_runtime: true, vram_free_mb: Some(3000), fullscreen: false, on_battery: false }
    }

    #[test]
    fn cpu_when_no_gpu_runtime() {
        let a = Arbiter { stats: Stats::default(), workload: "voice", min_vram_mb: 700 };
        assert_eq!(a.choose("auto", &Signals::default()).0, Device::Cpu);
    }

    #[test]
    fn explores_gpu_once_then_follows_measurements() {
        let mut a = Arbiter { stats: Stats { rtf_cpu: Some(0.2), ..Default::default() }, workload: "voice", min_vram_mb: 700 };
        assert_eq!(a.choose("auto", &good()).0, Device::Gpu, "no GPU data yet: try it");
        a.stats.rtf_gpu = Some(0.32); // like a 4 GB T1200: slower than its CPU
        assert_eq!(a.choose("auto", &good()).0, Device::Cpu);
        a.stats.rtf_gpu = Some(0.05);
        assert_eq!(a.choose("auto", &good()).0, Device::Gpu);
    }

    #[test]
    fn steps_aside_for_games_battery_and_low_memory() {
        let a = Arbiter { stats: Stats { rtf_cpu: Some(0.5), rtf_gpu: Some(0.05), ..Default::default() }, workload: "voice", min_vram_mb: 700 };
        assert_eq!(a.choose("auto", &Signals { fullscreen: true, ..good() }).0, Device::Cpu);
        assert_eq!(a.choose("auto", &Signals { on_battery: true, ..good() }).0, Device::Cpu);
        assert_eq!(a.choose("auto", &Signals { vram_free_mb: Some(200), ..good() }).0, Device::Cpu);
        assert_eq!(a.choose("cpu", &good()).0, Device::Cpu);
    }

    #[test]
    fn learning_moves_towards_new_measurements() {
        let mut a = Arbiter { stats: Stats::default(), workload: "voice", min_vram_mb: 700 };
        assert!(a.update(Device::Cpu, 5.0, 5.0));
        assert_eq!(a.stats.rtf_cpu, Some(1.0));
        assert!(a.update(Device::Cpu, 5.0, 1.0)); // rtf 0.2, weight 0.5
        assert!((a.stats.rtf_cpu.unwrap() - 0.6).abs() < 1e-6);
        assert!(!a.update(Device::Gpu, 0.1, 1.0), "tiny clips are ignored");
        assert_eq!(a.stats.runs_cpu, 2);
    }
}
