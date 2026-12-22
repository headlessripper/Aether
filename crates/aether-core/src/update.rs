//! Updates from GitHub Releases (headlessripper/Aether).
//!
//! A release is a tag `vX.Y.Z` with two assets:
//!   Aether-X.Y.Z-win-x64.zip          the install folder's files (exes, voice\ code, ...)
//!   Aether-X.Y.Z-win-x64.zip.sha256   its SHA-256 (GitHub's own asset digest is used when present)
//! `scripts\make-release.ps1` builds both.
//!
//! Check: once a day (and on demand from Studio), compare the latest release with this build.
//! Download: curl.exe (in Windows since 1803) to %LOCALAPPDATA%\Zashiron\Aether\updates, verify the
//! hash, unpack with tar.exe. Install: rename each file being replaced to `*.old-update` (Windows lets a
//! running exe or DLL be renamed), copy the new one in, start the new core and quit. Any failure puts
//! the old files back. The `.old-update` files go at the next start.
//!
//! State for Studio is in %LOCALAPPDATA%\Zashiron\Aether\update.json.

use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::Mutex;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

pub const REPO: &str = "headlessripper/Aether";
pub const CURRENT: &str = env!("CARGO_PKG_VERSION");
const DAY: u64 = 24 * 3600;

#[derive(Serialize, Deserialize, Clone, Debug, Default, PartialEq)]
pub struct State {
    pub current: String,
    /// none | checking | available | downloading | ready | installing | error
    pub state: String,
    pub latest: String,
    pub notes: String,
    pub page: String,
    pub asset: String,
    pub size: u64,
    pub done: u64,
    pub error: String,
    pub checked_at: u64,
    /// Can this copy install updates? (Not a development build.)
    pub installable: bool,
    #[serde(default)]
    pub notified: String,
    #[serde(skip)]
    pub url: String,
    #[serde(skip)]
    pub sha256: String,
}

static STATE: Mutex<Option<State>> = Mutex::new(None);
static BUSY: AtomicBool = AtomicBool::new(false);

fn now() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0)
}

fn dir() -> PathBuf {
    crate::paths::local_dir().join("updates")
}

fn state_path() -> PathBuf {
    crate::paths::local_dir().join("update.json")
}

pub fn state() -> State {
    let mut g = STATE.lock().unwrap();
    if g.is_none() {
        let mut s: State = std::fs::read_to_string(state_path()).ok().and_then(|t| serde_json::from_str(&t).ok()).unwrap_or_default();
        s.current = CURRENT.into();
        s.installable = install_dir().is_some();
        if matches!(s.state.as_str(), "checking" | "downloading" | "installing") || version_newer(&s.latest, CURRENT) != Some(true) {
            // Interrupted, or already on that version.
            if s.state != "error" {
                s.state = if version_newer(&s.latest, CURRENT) == Some(true) { "available".into() } else { "none".into() };
            }
        }
        *g = Some(s);
    }
    g.clone().unwrap()
}

fn set(f: impl FnOnce(&mut State)) -> State {
    state();
    let mut g = STATE.lock().unwrap();
    let s = g.as_mut().unwrap();
    f(s);
    let _ = std::fs::create_dir_all(crate::paths::local_dir());
    let _ = std::fs::write(state_path(), serde_json::to_string_pretty(s).unwrap_or_default());
    s.clone()
}

/// `a` newer than `b`? None when either isn't a version.
pub fn version_newer(a: &str, b: &str) -> Option<bool> {
    fn parse(v: &str) -> Option<Vec<u64>> {
        let v = v.trim().trim_start_matches(['v', 'V']);
        let core = v.split(['-', '+']).next()?;
        let parts: Option<Vec<u64>> = core.split('.').map(|p| p.parse().ok()).collect();
        parts.filter(|p| !p.is_empty() && p.len() <= 4)
    }
    let (mut x, mut y) = (parse(a)?, parse(b)?);
    let n = x.len().max(y.len());
    x.resize(n, 0);
    y.resize(n, 0);
    Some(x > y)
}

/// The folder this copy runs from, if it's an installed copy. A development build (in `target\`,
/// inside a Cargo workspace) is never overwritten, unless AETHER_UPDATE_DIR names a folder to update.
pub fn install_dir() -> Option<PathBuf> {
    if let Some(d) = std::env::var_os("AETHER_UPDATE_DIR") {
        return Some(PathBuf::from(d));
    }
    let exe = crate::paths::exe_path();
    let dir = exe.parent()?.to_path_buf();
    let mut p: Option<&Path> = Some(&dir);
    for _ in 0..4 {
        let d = p?;
        if d.join("Cargo.toml").exists() {
            return None;
        }
        p = d.parent();
    }
    Some(dir)
}

fn hidden(cmd: &mut Command) -> &mut Command {
    use std::os::windows::process::CommandExt;
    cmd.creation_flags(0x0800_0000) // CREATE_NO_WINDOW
}

fn curl() -> PathBuf {
    let sys = std::env::var_os("SystemRoot").map(PathBuf::from).unwrap_or_else(|| PathBuf::from(r"C:\Windows"));
    let p = sys.join("System32").join("curl.exe");
    if p.exists() { p } else { PathBuf::from("curl.exe") }
}

fn tar() -> PathBuf {
    let sys = std::env::var_os("SystemRoot").map(PathBuf::from).unwrap_or_else(|| PathBuf::from(r"C:\Windows"));
    let p = sys.join("System32").join("tar.exe");
    if p.exists() { p } else { PathBuf::from("tar.exe") }
}

fn get_text(url: &str) -> Result<String, String> {
    let out = hidden(Command::new(curl()).args([
        "-sSfL",
        "--max-time",
        "30",
        "-H",
        "Accept: application/vnd.github+json",
        "-H",
        "User-Agent: Aether-Updater",
        url,
    ]))
    .output()
    .map_err(|e| format!("couldn't run curl: {e}"))?;
    if !out.status.success() {
        let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
        return Err(if err.contains("404") { "no releases yet".into() } else if err.is_empty() { "no connection".into() } else { err });
    }
    String::from_utf8(out.stdout).map_err(|e| e.to_string())
}

/// What a release offers this copy: (version, notes, page, zip url, size, sha256 or "", sha-file url or "").
pub fn parse_release(json: &str) -> Result<(String, String, String, String, String, u64, String, String), String> {
    let v: serde_json::Value = serde_json::from_str(json).map_err(|e| format!("bad release data: {e}"))?;
    let tag = v["tag_name"].as_str().ok_or("release has no tag")?.to_string();
    let version = tag.trim_start_matches(['v', 'V']).to_string();
    let notes = v["body"].as_str().unwrap_or("").to_string();
    let page = v["html_url"].as_str().unwrap_or("").to_string();
    let assets = v["assets"].as_array().cloned().unwrap_or_default();
    let zip = assets.iter().find(|a| {
        let n = a["name"].as_str().unwrap_or("").to_ascii_lowercase();
        n.ends_with(".zip") && n.contains("win") && n.contains("x64")
    });
    let (name, url, size, digest) = match zip {
        Some(a) => (
            a["name"].as_str().unwrap_or("").to_string(),
            a["browser_download_url"].as_str().unwrap_or("").to_string(),
            a["size"].as_u64().unwrap_or(0),
            a["digest"].as_str().and_then(|d| d.strip_prefix("sha256:")).unwrap_or("").to_ascii_lowercase(),
        ),
        None => Default::default(),
    };
    let sha_url = assets
        .iter()
        .find(|a| !name.is_empty() && a["name"].as_str() == Some(&format!("{name}.sha256")))
        .and_then(|a| a["browser_download_url"].as_str())
        .unwrap_or("")
        .to_string();
    Ok((version, notes, page, name, url, size, digest, sha_url))
}

/// Asks GitHub for the latest release. Returns the new state.
pub fn check() -> State {
    if BUSY.load(Ordering::SeqCst) {
        return state();
    }
    set(|s| {
        s.state = "checking".into();
        s.error.clear();
    });
    // AETHER_UPDATE_FEED: another releases/latest URL (testing, or a mirror).
    let feed = std::env::var("AETHER_UPDATE_FEED").unwrap_or_else(|_| format!("https://api.github.com/repos/{REPO}/releases/latest"));
    let result = get_text(&feed).and_then(|t| parse_release(&t));
    match result {
        Ok((version, notes, page, asset, url, size, digest, sha_url)) => {
            let newer = version_newer(&version, CURRENT) == Some(true);
            let mut sha = digest;
            if newer && sha.is_empty() && !sha_url.is_empty() {
                sha = get_text(&sha_url).map(|t| t.split_whitespace().next().unwrap_or("").to_ascii_lowercase()).unwrap_or_default();
            }
            let staged = newer && staged_dir(&version).join(".verified").exists();
            set(|s| {
                s.latest = version;
                s.notes = notes;
                s.page = page;
                s.asset = asset;
                s.url = url;
                s.size = size;
                s.sha256 = sha;
                s.checked_at = now();
                s.state = if !newer { "none" } else if staged { "ready" } else { "available" }.into();
            })
        }
        Err(e) => set(|s| {
            s.checked_at = now();
            if e == "no releases yet" {
                s.state = "none".into();
                s.latest.clear();
            } else {
                s.state = "error".into();
                s.error = format!("Couldn't check for updates: {e}");
            }
        }),
    }
}

fn staged_dir(version: &str) -> PathBuf {
    dir().join(format!("Aether-{version}"))
}

fn sha256_file(path: &Path) -> std::io::Result<String> {
    use sha2::{Digest, Sha256};
    use std::io::Read;
    let mut f = std::fs::File::open(path)?;
    let mut h = Sha256::new();
    let mut buf = vec![0u8; 1 << 20];
    loop {
        let n = f.read(&mut buf)?;
        if n == 0 {
            break;
        }
        h.update(&buf[..n]);
    }
    Ok(h.finalize().iter().map(|b| format!("{b:02x}")).collect())
}

/// Downloads, verifies and unpacks the latest release. Blocking; run it on a thread.
pub fn download() -> Result<PathBuf, String> {
    let s = state();
    if version_newer(&s.latest, CURRENT) != Some(true) {
        return Err("Aether is up to date.".into());
    }
    let staged = staged_dir(&s.latest);
    if staged.join(".verified").exists() {
        set(|s| s.state = "ready".into());
        return Ok(staged);
    }
    let s = if s.url.is_empty() { check() } else { s };
    if s.url.is_empty() {
        return Err(format!("Release {} has no Windows download.", s.latest));
    }
    if s.sha256.len() != 64 {
        return Err(format!("Release {} has no checksum, so it can't be checked. Not installing it.", s.latest));
    }
    std::fs::create_dir_all(dir()).map_err(|e| e.to_string())?;
    let zip = dir().join(&s.asset);
    let part = dir().join(format!("{}.part", s.asset));
    set(|x| {
        x.state = "downloading".into();
        x.done = 0;
        x.error.clear();
    });
    let mut child = hidden(Command::new(curl()).args(["-sSfL", "--retry", "3", "-C", "-", "-H", "User-Agent: Aether-Updater", "-o"]).arg(&part).arg(&s.url))
        .spawn()
        .map_err(|e| format!("couldn't run curl: {e}"))?;
    let status = loop {
        if let Some(st) = child.try_wait().map_err(|e| e.to_string())? {
            break st;
        }
        let done = std::fs::metadata(&part).map(|m| m.len()).unwrap_or(0);
        set(|x| x.done = done);
        std::thread::sleep(Duration::from_millis(500));
    };
    if !status.success() {
        return Err("The download stopped. It will continue from where it was next time.".into());
    }
    let got = sha256_file(&part).map_err(|e| e.to_string())?;
    if got != s.sha256 {
        let _ = std::fs::remove_file(&part);
        return Err("The download didn't match its checksum, so it was thrown away.".into());
    }
    let _ = std::fs::remove_file(&zip);
    std::fs::rename(&part, &zip).map_err(|e| e.to_string())?;
    let _ = std::fs::remove_dir_all(&staged);
    std::fs::create_dir_all(&staged).map_err(|e| e.to_string())?;
    let out = hidden(Command::new(tar()).arg("-xf").arg(&zip).arg("-C").arg(&staged)).output().map_err(|e| format!("couldn't unpack: {e}"))?;
    if !out.status.success() {
        return Err(format!("couldn't unpack the update: {}", String::from_utf8_lossy(&out.stderr).trim()));
    }
    // A zip with one top folder (Aether-X.Y.Z\...) is unpacked from inside it.
    let root = single_subdir(&staged).unwrap_or(staged.clone());
    if !root.join("aether-core.exe").exists() {
        return Err("The update doesn't contain aether-core.exe.".into());
    }
    std::fs::write(staged.join(".verified"), &s.sha256).map_err(|e| e.to_string())?;
    let _ = std::fs::remove_file(&zip);
    set(|x| {
        x.state = "ready".into();
        x.done = x.size;
    });
    Ok(staged)
}

fn single_subdir(d: &Path) -> Option<PathBuf> {
    if d.join("aether-core.exe").exists() {
        return None;
    }
    let entries: Vec<PathBuf> = std::fs::read_dir(d).ok()?.flatten().map(|e| e.path()).filter(|p| !p.file_name().unwrap().to_string_lossy().starts_with('.')).collect();
    match entries.as_slice() {
        [one] if one.join("aether-core.exe").exists() => Some(one.clone()),
        _ => None,
    }
}

fn files_under(root: &Path) -> Vec<PathBuf> {
    let mut out = Vec::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(d) = stack.pop() {
        for e in std::fs::read_dir(&d).into_iter().flatten().flatten() {
            let p = e.path();
            if p.is_dir() {
                stack.push(p);
            } else if p.file_name().map(|n| n != ".verified").unwrap_or(false) {
                out.push(p.strip_prefix(root).unwrap().to_path_buf());
            }
        }
    }
    out
}

fn old_name(p: &Path) -> PathBuf {
    let mut s = p.as_os_str().to_owned();
    s.push(".old-update");
    PathBuf::from(s)
}

/// Swaps the staged files into `install`. On any failure, puts every replaced file back.
pub fn apply(staged_root: &Path, install: &Path) -> Result<usize, String> {
    let files = files_under(staged_root);
    let mut done: Vec<(PathBuf, bool)> = Vec::new(); // (target, had an old file)
    let undo = |done: &[(PathBuf, bool)]| {
        for (t, had_old) in done.iter().rev() {
            let _ = std::fs::remove_file(t);
            if *had_old {
                let _ = std::fs::rename(old_name(t), t);
            }
        }
    };
    for rel in &files {
        let target = install.join(rel);
        let step = (|| -> std::io::Result<bool> {
            if let Some(parent) = target.parent() {
                std::fs::create_dir_all(parent)?;
            }
            let old = old_name(&target);
            let _ = std::fs::remove_file(&old);
            let had_old = target.exists();
            if had_old {
                std::fs::rename(&target, &old)?;
            }
            if let Err(e) = std::fs::copy(staged_root.join(rel), &target) {
                if had_old {
                    let _ = std::fs::rename(&old, &target);
                }
                return Err(e);
            }
            Ok(had_old)
        })();
        match step {
            Ok(had_old) => done.push((target, had_old)),
            Err(e) => {
                undo(&done);
                return Err(format!("couldn't replace {}: {e}", rel.display()));
            }
        }
    }
    Ok(files.len())
}

/// Removes the `.old-update` files a previous update left (they were in use then).
pub fn clean_old() {
    let Some(install) = install_dir() else { return };
    for rel in files_under(&install) {
        if rel.extension().map(|e| e == "old-update").unwrap_or(false) {
            let _ = std::fs::remove_file(install.join(rel));
        }
    }
    // Staged copies of versions now installed.
    for e in std::fs::read_dir(dir()).into_iter().flatten().flatten() {
        let name = e.file_name().to_string_lossy().to_string();
        if let Some(v) = name.strip_prefix("Aether-") {
            if version_newer(v, CURRENT) != Some(true) {
                let _ = std::fs::remove_dir_all(e.path());
            }
        }
    }
}

/// Installs the downloaded update and starts the new core. The caller quits right after `Ok`.
pub fn install() -> Result<String, String> {
    let Some(install) = install_dir() else {
        return Err("This is a development build; updates install only in an installed copy of Aether.".into());
    };
    let staged = download()?;
    let root = single_subdir(&staged).unwrap_or(staged.clone());
    let version = state().latest;
    set(|s| s.state = "installing".into());
    let n = apply(&root, &install)?;
    crate::info!("update: installed {version} ({n} files) into {}", install.display());
    let core = install.join("aether-core.exe");
    hidden(Command::new(core).arg("--after-update")).spawn().map_err(|e| format!("installed, but couldn't restart Aether: {e}"))?;
    set(|s| {
        s.state = "none".into();
        s.current = version.clone();
    });
    Ok(version)
}

/// Runs `f` on a worker thread unless an update job is already running.
pub fn job(f: impl FnOnce() + Send + 'static) -> bool {
    if BUSY.swap(true, Ordering::SeqCst) {
        return false;
    }
    std::thread::spawn(move || {
        f();
        BUSY.store(false, Ordering::SeqCst);
    });
    true
}

pub fn fail(e: String) {
    crate::warn!("update: {e}");
    set(|s| {
        s.state = "error".into();
        s.error = e;
    });
}

/// Daily check. `notify(version)` is called once per new version found. When `auto` returns true the
/// update is downloaded in the background too (installing still waits for you).
pub fn start(enabled: impl Fn() -> bool + Send + 'static, auto: impl Fn() -> bool + Send + 'static, notify: impl Fn(String) + Send + 'static) {
    std::thread::spawn(move || {
        clean_old();
        std::thread::sleep(Duration::from_secs(90));
        loop {
            let due = now().saturating_sub(state().checked_at) >= DAY;
            if enabled() && due && !BUSY.swap(true, Ordering::SeqCst) {
                let s = check();
                if matches!(s.state.as_str(), "available" | "ready") && s.notified != s.latest {
                    let v = s.latest.clone();
                    set(|x| x.notified = v.clone());
                    if auto() && s.state == "available" && install_dir().is_some() {
                        if let Err(e) = download() {
                            fail(e);
                        }
                    }
                    notify(s.latest);
                }
                BUSY.store(false, Ordering::SeqCst);
            }
            std::thread::sleep(Duration::from_secs(3600));
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn versions() {
        assert_eq!(version_newer("v0.2.0", "0.1.0"), Some(true));
        assert_eq!(version_newer("0.1.0", "0.1.0"), Some(false));
        assert_eq!(version_newer("0.1.10", "0.1.9"), Some(true));
        assert_eq!(version_newer("1.0", "0.9.9"), Some(true));
        assert_eq!(version_newer("0.1.0-beta", "0.1.0"), Some(false));
        assert_eq!(version_newer("nightly", "0.1.0"), None);
    }

    #[test]
    fn release_json() {
        let j = r#"{"tag_name":"v0.2.0","body":"Faster.","html_url":"https://github.com/x/y/releases/tag/v0.2.0",
          "assets":[{"name":"Aether-0.2.0-win-x64.zip","browser_download_url":"https://d/zip","size":123,"digest":"sha256:ABCD"},
                    {"name":"Aether-0.2.0-win-x64.zip.sha256","browser_download_url":"https://d/sha"}]}"#;
        let (v, notes, _, name, url, size, digest, sha_url) = parse_release(j).unwrap();
        assert_eq!((v.as_str(), notes.as_str(), name.as_str(), url.as_str(), size), ("0.2.0", "Faster.", "Aether-0.2.0-win-x64.zip", "https://d/zip", 123));
        assert_eq!(digest, "abcd");
        assert_eq!(sha_url, "https://d/sha");
    }

    #[test]
    fn apply_swaps_and_rolls_back() {
        let base = std::env::temp_dir().join(format!("aether-update-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        let (new, inst) = (base.join("new"), base.join("inst"));
        std::fs::create_dir_all(new.join("voice")).unwrap();
        std::fs::create_dir_all(inst.join("voice")).unwrap();
        std::fs::write(new.join("aether-core.exe"), "new core").unwrap();
        std::fs::write(new.join("voice").join("a.py"), "new a").unwrap();
        std::fs::write(inst.join("aether-core.exe"), "old core").unwrap();
        std::fs::write(inst.join("keep.txt"), "mine").unwrap();
        assert_eq!(apply(&new, &inst).unwrap(), 2);
        assert_eq!(std::fs::read_to_string(inst.join("aether-core.exe")).unwrap(), "new core");
        assert_eq!(std::fs::read_to_string(inst.join("voice").join("a.py")).unwrap(), "new a");
        assert_eq!(std::fs::read_to_string(inst.join("aether-core.exe.old-update")).unwrap(), "old core");
        assert_eq!(std::fs::read_to_string(inst.join("keep.txt")).unwrap(), "mine");

        // A file that can't be placed (a file where its folder should be): everything goes back.
        std::fs::write(new.join("aether-core.exe"), "newer core").unwrap();
        std::fs::create_dir_all(new.join("zz")).unwrap();
        std::fs::write(new.join("zz").join("x"), "x").unwrap();
        std::fs::write(inst.join("zz"), "a file, not a folder").unwrap();
        assert!(apply(&new, &inst).is_err());
        assert_eq!(std::fs::read_to_string(inst.join("aether-core.exe")).unwrap(), "new core");
        let _ = std::fs::remove_dir_all(&base);
    }
}

#[cfg(test)]
mod live {
    /// cargo test -p aether-core live_check -- --ignored --nocapture
    #[test]
    #[ignore]
    fn live_check() {
        let s = super::check();
        println!("{s:?}");
        assert_ne!(s.state, "checking");
    }

    /// With AETHER_UPDATE_FEED at a local test release and AETHER_UPDATE_DIR at a scratch install:
    /// check, download, verify, unpack, swap.
    #[test]
    #[ignore]
    fn live_download_and_apply() {
        let s = super::check();
        println!("check: {} {} {}", s.state, s.latest, s.error);
        assert_eq!(s.state, "available");
        let staged = super::download().expect("download");
        let root = super::single_subdir(&staged).unwrap_or(staged.clone());
        let n = super::apply(&root, &super::install_dir().unwrap()).expect("apply");
        println!("replaced {n} files from {}", staged.display());
    }
}
