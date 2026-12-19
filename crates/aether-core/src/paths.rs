//! Where Aether keeps its files. Everything is per user; nothing needs admin rights.

use std::path::{Path, PathBuf};

fn env_dir(var: &str) -> PathBuf {
    std::env::var_os(var).map(PathBuf::from).unwrap_or_else(std::env::temp_dir)
}

/// Roaming settings: %APPDATA%\Zashiron\Aether
pub fn config_dir() -> PathBuf {
    env_dir("APPDATA").join("Zashiron").join("Aether")
}

/// Machine-local state (logs, learned statistics): %LOCALAPPDATA%\Zashiron\Aether
pub fn local_dir() -> PathBuf {
    env_dir("LOCALAPPDATA").join("Zashiron").join("Aether")
}

pub fn log_dir() -> PathBuf {
    local_dir().join("logs")
}

pub fn exe_path() -> PathBuf {
    std::env::current_exe().unwrap_or_else(|_| PathBuf::from("aether-core.exe"))
}

/// Finds a file shipped next to the executable. In a development build the exe lives in
/// `target\<profile>`, so this also walks up a few folders to reach the repository root.
pub fn find_shipped(relative: &str) -> Option<PathBuf> {
    let exe = exe_path();
    let mut dir: Option<&Path> = exe.parent();
    for _ in 0..5 {
        let d = dir?;
        let candidate = d.join(relative);
        if candidate.exists() {
            return Some(candidate);
        }
        dir = d.parent();
    }
    None
}
