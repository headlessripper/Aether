//! Aether Studio's backend: reads and writes Aether's settings, talks to the running core,
//! and reports live resource use. The UI is React + shadcn/ui in src/.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde::Serialize;
use serde_json::Value;
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::Mutex;
use tauri::{AppHandle, Emitter, Manager};
use windows::Win32::Foundation::{CloseHandle, LPARAM, WPARAM};
use windows::Win32::System::DataExchange::COPYDATASTRUCT;
use windows::Win32::System::Diagnostics::ToolHelp::{CreateToolhelp32Snapshot, PROCESSENTRY32W, Process32FirstW, Process32NextW, TH32CS_SNAPPROCESS};
use windows::Win32::System::ProcessStatus::{GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS_EX};
use windows::Win32::System::Threading::{OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION};
use windows::Win32::UI::WindowsAndMessaging::{FindWindowW, SendMessageTimeoutW, SMTO_ABORTIFHUNG, WM_COPYDATA};
use windows::core::w;

/// Must match aether-core's `app::COPYDATA_COMMAND`.
const COPYDATA_COMMAND: usize = 0xAE7E;

fn config_dir() -> PathBuf {
    PathBuf::from(std::env::var("APPDATA").unwrap_or_default()).join("Zashiron").join("Aether")
}

fn local_dir() -> PathBuf {
    PathBuf::from(std::env::var("LOCALAPPDATA").unwrap_or_default()).join("Zashiron").join("Aether")
}

fn settings_path() -> PathBuf {
    config_dir().join("settings.json")
}

/// Sends a JSON command to the running core. False when Aether isn't running.
fn send_to_core(cmd: &Value) -> bool {
    let bytes = cmd.to_string().into_bytes();
    unsafe {
        let Ok(hwnd) = FindWindowW(w!("AetherCoreWindow"), None) else { return false };
        let cds = COPYDATASTRUCT { dwData: COPYDATA_COMMAND, cbData: bytes.len() as u32, lpData: bytes.as_ptr() as *mut _ };
        let mut result = 0usize;
        let ok = SendMessageTimeoutW(hwnd, WM_COPYDATA, WPARAM(0), LPARAM(&cds as *const _ as isize), SMTO_ABORTIFHUNG, 2000, Some(&mut result));
        ok.0 != 0 && result != 0
    }
}

#[tauri::command]
fn get_settings() -> Value {
    std::fs::read_to_string(settings_path()).ok().and_then(|s| serde_json::from_str(&s).ok()).unwrap_or(Value::Object(Default::default()))
}

/// Merges `patch` into settings.json (keeping fields Studio doesn't know about), writes it
/// atomically and asks the core to reload.
#[tauri::command]
fn save_settings(patch: Value) -> Result<bool, String> {
    let mut current = get_settings();
    if let (Some(cur), Some(p)) = (current.as_object_mut(), patch.as_object()) {
        for (k, v) in p {
            cur.insert(k.clone(), v.clone());
        }
    }
    let _ = std::fs::create_dir_all(config_dir());
    let tmp = settings_path().with_extension("json.tmp");
    let text = serde_json::to_string_pretty(&current).map_err(|e| e.to_string())?;
    std::fs::write(&tmp, text).map_err(|e| e.to_string())?;
    std::fs::rename(&tmp, settings_path()).map_err(|e| e.to_string())?;
    Ok(send_to_core(&serde_json::json!({"op": "reload"})))
}

#[tauri::command]
fn voices() -> Vec<String> {
    std::fs::read_to_string(local_dir().join("voices.json")).ok().and_then(|s| serde_json::from_str(&s).ok()).unwrap_or_default()
}

#[tauri::command]
fn preview(text: String, voice: String, speed: f32) -> bool {
    send_to_core(&serde_json::json!({"op": "speak", "text": text, "voice": voice, "speed": speed}))
}

#[tauri::command]
fn stop() -> bool {
    send_to_core(&serde_json::json!({"op": "stop"}))
}

#[derive(Serialize, Default)]
struct ProcessUse {
    running: bool,
    /// Working set, MB.
    mb: f64,
    /// Private (committed) memory, MB.
    private_mb: f64,
    count: u32,
}

#[derive(Serialize)]
struct Status {
    core: ProcessUse,
    voice: ProcessUse,
    studio: ProcessUse,
    device_stats: Value,
    settings_path: String,
    log_dir: String,
}

fn memory(pid: u32) -> (f64, f64) {
    unsafe {
        let Ok(h) = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) else { return (0.0, 0.0) };
        let mut c = PROCESS_MEMORY_COUNTERS_EX { cb: std::mem::size_of::<PROCESS_MEMORY_COUNTERS_EX>() as u32, ..Default::default() };
        let ok = GetProcessMemoryInfo(h, &mut c as *mut _ as *mut _, c.cb).is_ok();
        let _ = CloseHandle(h);
        if ok { (c.WorkingSetSize as f64 / 1048576.0, c.PrivateUsage as f64 / 1048576.0) } else { (0.0, 0.0) }
    }
}

struct Proc {
    pid: u32,
    parent: u32,
    name: String,
}

fn processes() -> Vec<Proc> {
    let mut out = Vec::new();
    unsafe {
        let Ok(snap) = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) else { return out };
        let mut e = PROCESSENTRY32W { dwSize: std::mem::size_of::<PROCESSENTRY32W>() as u32, ..Default::default() };
        let mut more = Process32FirstW(snap, &mut e).is_ok();
        while more {
            let len = e.szExeFile.iter().position(|&c| c == 0).unwrap_or(e.szExeFile.len());
            out.push(Proc { pid: e.th32ProcessID, parent: e.th32ParentProcessID, name: String::from_utf16_lossy(&e.szExeFile[..len]).to_lowercase() });
            more = Process32NextW(snap, &mut e).is_ok();
        }
        let _ = CloseHandle(snap);
    }
    out
}

/// A process and all its descendants (Studio's WebView2 processes are its children).
fn tree_use(all: &[Proc], roots: &[u32]) -> ProcessUse {
    let mut ids: Vec<u32> = roots.to_vec();
    let mut i = 0;
    while i < ids.len() {
        let p = ids[i];
        ids.extend(all.iter().filter(|c| c.parent == p && !ids.contains(&c.pid)).map(|c| c.pid).collect::<Vec<_>>());
        i += 1;
    }
    let mut u = ProcessUse::default();
    for id in ids {
        let (ws, private) = memory(id);
        u.mb += ws;
        u.private_mb += private;
        u.count += 1;
    }
    u.running = u.count > 0;
    u
}

#[tauri::command]
fn status() -> Status {
    let all = processes();
    let core_pids: Vec<u32> = all.iter().filter(|p| p.name == "aether-core.exe").map(|p| p.pid).collect();
    let mut core = ProcessUse::default();
    for pid in &core_pids {
        let (ws, private) = memory(*pid);
        core.mb += ws;
        core.private_mb += private;
        core.count += 1;
    }
    core.running = core.count > 0;
    // The voice worker is the core's Python child.
    let voice_pids: Vec<u32> = all.iter().filter(|p| core_pids.contains(&p.parent) && p.name.starts_with("python")).map(|p| p.pid).collect();
    let voice = if voice_pids.is_empty() { ProcessUse::default() } else { tree_use(&all, &voice_pids) };
    let studio = tree_use(&all, &[std::process::id()]);
    let read = |f: &str| std::fs::read_to_string(local_dir().join(f)).ok().and_then(|s| serde_json::from_str::<Value>(&s).ok()).unwrap_or(Value::Null);
    let device_stats = serde_json::json!({"voice": read("device-stats.json"), "llm": read("device-stats-llm.json")});
    Status {
        core,
        voice,
        studio,
        device_stats,
        settings_path: settings_path().display().to_string(),
        log_dir: local_dir().join("logs").display().to_string(),
    }
}

#[tauri::command]
fn open_folder(which: String) {
    let path = match which.as_str() {
        "logs" => local_dir().join("logs"),
        "recordings" => {
            let p = local_dir().join("recordings");
            let _ = std::fs::create_dir_all(&p);
            p
        }
        _ => config_dir(),
    };
    let _ = std::process::Command::new("explorer.exe").arg(path).spawn();
}

/// Starts Aether if it isn't running (it lives next to Studio).
#[tauri::command]
fn start_core() -> bool {
    let Ok(exe) = std::env::current_exe() else { return false };
    let core = exe.with_file_name("aether-core.exe");
    std::process::Command::new(core).arg("--background").spawn().is_ok()
}

/// Finds a file shipped with Aether by walking up from Studio's folder (works installed and in a
/// development checkout).
fn find_shipped(relative: &str) -> Option<PathBuf> {
    if let Ok(cd) = std::env::current_dir() {
        if cd.join(relative).exists() {
            return Some(cd.join(relative));
        }
    }
    let exe = std::env::current_exe().ok()?;
    let mut dir = exe.parent();
    for _ in 0..5 {
        let d = dir?;
        if d.join(relative).exists() {
            return Some(d.join(relative));
        }
        dir = d.parent();
    }
    None
}

fn python() -> PathBuf {
    let configured = get_settings()["python"].as_str().unwrap_or("").to_string();
    if !configured.is_empty() {
        return PathBuf::from(configured);
    }
    find_shipped("voice/.venv/Scripts/python.exe").or_else(|| find_shipped("voice/python/python.exe")).unwrap_or_else(|| "python".into())
}

/// The agent process ("brain"): started when the Assistant page first needs it, events go to
/// the window as "brain" events, and it ends with Studio.
#[derive(Default)]
struct Brain {
    child: Option<Child>,
    stdin: Option<ChildStdin>,
}

fn spawn_python(app: &AppHandle, script: &str, args: &[&str], event: &'static str) -> Result<(Child, Option<ChildStdin>), String> {
    use std::os::windows::process::CommandExt;
    let script = find_shipped(script).ok_or(format!("{script} not found"))?;
    let mut child = Command::new(python())
        .arg("-X")
        .arg("utf8")
        .arg(&script)
        .args(args)
        .current_dir(script.parent().unwrap())
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .creation_flags(0x0800_0000)
        .spawn()
        .map_err(|e| e.to_string())?;
    let stdout = child.stdout.take().unwrap();
    let stdin = child.stdin.take();
    let stderr = child.stderr.take();
    let app_out = app.clone();
    std::thread::spawn(move || {
        for line in BufReader::new(stdout).lines().map_while(Result::ok) {
            if let Ok(v) = serde_json::from_str::<Value>(&line) {
                let _ = app_out.emit(event, v);
            }
        }
        let _ = app_out.emit(event, serde_json::json!({"ev": "exited"}));
    });
    if let Some(err_stream) = stderr {
        let app_err = app.clone();
        std::thread::spawn(move || {
            for line in BufReader::new(err_stream).lines().map_while(Result::ok) {
                eprintln!("[{event} stderr] {line}");
                if line.contains("Traceback") || line.contains("Error:") || line.contains("Exception:") {
                    let _ = app_err.emit(event, serde_json::json!({"ev": "error", "text": line}));
                }
            }
        });
    }
    Ok((child, stdin))
}

#[tauri::command]
fn brain_send(app: AppHandle, state: tauri::State<Mutex<Brain>>, msg: Value) -> Result<(), String> {
    let mut b = state.lock().unwrap();
    let alive = b.child.as_mut().map(|c| c.try_wait().ok().flatten().is_none()).unwrap_or(false);
    if !alive {
        let (child, stdin) = spawn_python(&app, "voice/aether_brain.py", &[], "brain")?;
        b.child = Some(child);
        b.stdin = stdin;
    }
    let stdin = b.stdin.as_mut().ok_or("no stdin")?;
    writeln!(stdin, "{msg}").map_err(|e| e.to_string())?;
    stdin.flush().map_err(|e| e.to_string())
}

/// Your words for dictation (names, terms), in the voice engine's vocabulary file.
#[tauri::command]
fn get_words() -> Value {
    std::fs::read_to_string(local_dir().join("voice-vocab.json")).ok().and_then(|s| serde_json::from_str(&s).ok()).unwrap_or(Value::Array(vec![]))
}

#[tauri::command]
fn save_words(words: Value) -> Result<(), String> {
    if !words.is_array() {
        return Err("expected a list".into());
    }
    let dir = local_dir();
    std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let tmp = dir.join("voice-vocab.json.tmp");
    std::fs::write(&tmp, serde_json::to_string_pretty(&words).unwrap()).map_err(|e| e.to_string())?;
    std::fs::rename(&tmp, dir.join("voice-vocab.json")).map_err(|e| e.to_string())
}

/// Whether you've enrolled your voice (the voiceprint file exists).
fn read_update() -> Value {
    let mut v: Value = std::fs::read_to_string(local_dir().join("update.json")).ok().and_then(|t| serde_json::from_str(&t).ok()).unwrap_or_else(|| serde_json::json!({}));
    v["studio_version"] = Value::from(env!("CARGO_PKG_VERSION"));
    v
}

/// The updater's state, written by the core (see crates/aether-core/src/update.rs).
#[tauri::command]
fn update_status() -> Value {
    let mut v = read_update();
    v["core_running"] = Value::from(unsafe { FindWindowW(w!("AetherCoreWindow"), None) }.is_ok());
    v
}

/// update_check | update_download | update_install, done by the core. After installing, Studio
/// restarts into the new version once the core reports it's in place.
#[tauri::command]
fn update_command(app: AppHandle, op: String) -> Result<bool, String> {
    if !matches!(op.as_str(), "update_check" | "update_download" | "update_install") {
        return Err("unknown update command".into());
    }
    let target = read_update()["latest"].as_str().unwrap_or("").to_string();
    if !send_to_core(&serde_json::json!({ "op": op })) {
        return Err("Aether isn't running. Start it, then try again.".into());
    }
    if op == "update_install" {
        let exe = std::env::current_exe().map_err(|e| e.to_string())?;
        std::thread::spawn(move || {
            for _ in 0..240 {
                std::thread::sleep(std::time::Duration::from_millis(500));
                let v = read_update();
                if v["state"] == "error" {
                    return;
                }
                if v["state"] == "none" && v["current"].as_str() == Some(target.as_str()) {
                    let _ = Command::new(&exe).spawn();
                    app.exit(0);
                    return;
                }
            }
        });
    }
    Ok(true)
}

#[tauri::command]
fn voiceprint_status() -> bool {
    local_dir().join("voiceprint.json").is_file()
}

/// Whether the GPU second pass for dictation can run (NVIDIA GPU + the Whisper model downloaded).
#[tauri::command]
fn second_pass_ready() -> bool {
    let home = std::env::var("USERPROFILE").unwrap_or_default();
    PathBuf::from(home).join(".cache/huggingface/hub/models--Systran--faster-distil-whisper-large-v3/snapshots").is_dir()
}

/// The speech recorder (Voice > Test speech recognition): started when that page opens, events
/// go to the window as "recorder" events, ended by "quit" or with Studio.
#[derive(Default)]
struct Recorder {
    child: Option<Child>,
    stdin: Option<ChildStdin>,
}

#[tauri::command]
fn recorder_send(app: AppHandle, state: tauri::State<Mutex<Recorder>>, msg: Value) -> Result<(), String> {
    let mut r = state.lock().unwrap();
    let alive = r.child.as_mut().map(|c| c.try_wait().ok().flatten().is_none()).unwrap_or(false);
    if !alive {
        if msg["op"] == "quit" {
            return Ok(());
        }
        let (child, stdin) = spawn_python(&app, "voice/aether_record.py", &[], "recorder")?;
        r.child = Some(child);
        r.stdin = stdin;
    }
    let stdin = r.stdin.as_mut().ok_or("no stdin")?;
    writeln!(stdin, "{msg}").map_err(|e| e.to_string())?;
    stdin.flush().map_err(|e| e.to_string())
}

/// How an MCP client starts Aether's bridge.
#[tauri::command]
fn mcp_info() -> Value {
    let script = find_shipped("voice/aether_mcp.py").map(|p| p.display().to_string()).unwrap_or_default();
    let appdata = std::env::var("APPDATA").unwrap_or_default();
    serde_json::json!({
        "python": python().display().to_string(),
        "script": script,
        "claude_desktop": PathBuf::from(appdata).join("Claude").is_dir(),
    })
}

/// Adds Aether to Claude Desktop's MCP servers (the user clicked Add). Keeps a backup of the file.
#[tauri::command]
fn add_to_claude_desktop() -> Result<String, String> {
    let dir = PathBuf::from(std::env::var("APPDATA").map_err(|e| e.to_string())?).join("Claude");
    if !dir.is_dir() {
        return Err("Claude Desktop isn't installed for this user.".into());
    }
    let path = dir.join("claude_desktop_config.json");
    let mut cfg: Value = std::fs::read_to_string(&path).ok().and_then(|s| serde_json::from_str(&s).ok()).unwrap_or_else(|| serde_json::json!({}));
    if path.exists() {
        let _ = std::fs::copy(&path, dir.join("claude_desktop_config.json.bak"));
    }
    let script = find_shipped("voice/aether_mcp.py").ok_or("aether_mcp.py wasn't found")?;
    if !cfg.is_object() {
        cfg = serde_json::json!({});
    }
    let servers = cfg.as_object_mut().unwrap().entry("mcpServers").or_insert_with(|| serde_json::json!({}));
    servers["aether"] = serde_json::json!({ "command": python().display().to_string(), "args": [script.display().to_string()] });
    std::fs::write(&path, serde_json::to_string_pretty(&cfg).unwrap()).map_err(|e| e.to_string())?;
    Ok("Added. Restart Claude Desktop to connect it.".into())
}

/// Progress of the first-run download (written by setup_models.py).
#[tauri::command]
fn setup_status() -> Value {
    let ready = find_shipped("models/.ready").is_some() || local_dir().join("models").join(".ready").exists();
    let voice_gpu = find_shipped("models/voice-gpu/.ready").is_some() || local_dir().join("models").join("voice-gpu").join(".ready").exists();
    let progress = std::fs::read_to_string(local_dir().join("setup.json")).ok().and_then(|s| serde_json::from_str::<Value>(&s).ok()).unwrap_or(Value::Null);
    serde_json::json!({"ready": ready, "voice_gpu": voice_gpu, "progress": progress})
}

#[tauri::command]
fn start_setup(app: AppHandle, voice_gpu: Option<bool>) -> Result<(), String> {
    let args: &[&str] = if voice_gpu.unwrap_or(false) { &["--voice-gpu"] } else { &[] };
    spawn_python(&app, "voice/setup_models.py", args, "setup").map(|_| ())
}

/// Voice mode is its own small floating window, like the drag-to-read selector: it opens on its
/// own (hotkey, tray, or the Assistant's button) without Studio's main window.
/// How the voice widget was asked to open: talk or dictate, and a request already spoken
/// ("Hey Aether, <request>").
#[derive(Default, Clone, Serialize)]
struct Launch {
    mode: String,
    ask: String,
}

fn launch_from(argv: &[String]) -> Launch {
    let mode = if argv.iter().any(|a| a == "--dictate") {
        "dictate"
    } else if argv.iter().any(|a| a == "--talk") {
        "talk"
    } else {
        "smart"
    };
    let ask = argv.iter().position(|a| a == "--ask").and_then(|i| argv.get(i + 1)).cloned().unwrap_or_default();
    Launch { mode: mode.into(), ask }
}

#[tauri::command]
fn take_launch(state: tauri::State<Mutex<Launch>>) -> Launch {
    std::mem::take(&mut *state.lock().unwrap())
}

fn open_voice(app: &AppHandle, launch: Launch) {
    let dictate = launch.mode == "dictate";
    if let Some(w) = app.get_webview_window("voice") {
        let _ = w.show();
        if !dictate {
            let _ = w.set_focus();
        }
        let _ = app.emit_to("voice", "voice_again", launch);
        return;
    }
    *app.state::<Mutex<Launch>>().lock().unwrap() = launch;
    match tauri::WebviewWindowBuilder::new(app, "voice", tauri::WebviewUrl::App("index.html".into()))
        .title("Aether Voice")
        .inner_size(380.0, 480.0)
        .resizable(false)
        .decorations(false)
        // Opaque, with the system's rounded corners and shadow: WebGL (the orb) draws wrongly in a
        // transparent WebView2 window.
        .transparent(false)
        .shadow(true)
        .background_color(tauri::window::Color(15, 15, 18, 255))
        .always_on_top(true)
        .skip_taskbar(true)
        .center()
        // Dictating: the app you're typing into keeps the keyboard.
        .focused(!dictate)
        .build()
    {
        Ok(w) => allow_microphone(&w),
        Err(e) => eprintln!("voice window: {e}"),
    }
}

// async: creating a window from a synchronous command deadlocks on Windows (the window appears but its
// page never loads, then Studio stops responding). Async commands run off the main thread.
#[tauri::command]
async fn show_voice(app: AppHandle, mode: Option<String>) {
    open_voice(&app, Launch { mode: mode.unwrap_or_else(|| "smart".into()), ask: String::new() });
}

/// Closes the voice widget; Studio exits too when its main window isn't open, so nothing stays in memory.
#[tauri::command]
fn close_voice(app: AppHandle) {
    if let Some(w) = app.get_webview_window("voice") {
        let _ = w.close();
    }
    let main_open = app.get_webview_window("main").map(|w| w.is_visible().unwrap_or(false)).unwrap_or(false);
    if !main_open {
        app.exit(0);
    }
}

#[tauri::command]
fn show_studio(app: AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
    }
}

/// Studio was started with --voice (the Talk to Aether hotkey or tray item): open voice mode.
#[tauri::command]
fn wants_voice() -> bool {
    std::env::args().any(|a| a == "--voice")
}

/// Voice mode needs the microphone. Studio's own page gets it without the browser-style
/// "tauri.localhost wants to use your microphone" prompt; Windows' microphone privacy setting
/// still decides, and Windows still shows that the microphone is in use.
fn allow_microphone(window: &tauri::WebviewWindow) {
    let _ = window.with_webview(|wv| unsafe {
        use webview2_com::Microsoft::Web::WebView2::Win32::*;
        use webview2_com::PermissionRequestedEventHandler;
        let Ok(core) = wv.controller().CoreWebView2() else { return };
        let handler = PermissionRequestedEventHandler::create(Box::new(|_, args| {
            if let Some(args) = args {
                let mut kind = COREWEBVIEW2_PERMISSION_KIND::default();
                args.PermissionKind(&mut kind)?;
                if kind == COREWEBVIEW2_PERMISSION_KIND_MICROPHONE {
                    args.SetState(COREWEBVIEW2_PERMISSION_STATE_ALLOW)?;
                }
            }
            Ok(())
        }));
        let mut token = Default::default();
        let _ = core.add_PermissionRequested(&handler, &mut token);
    });
}

fn main() {
    tauri::Builder::default()
        .setup(|app| {
            let argv: Vec<String> = std::env::args().collect();
            let voice = argv.iter().any(|a| a == "--voice");
            if let Some(w) = app.get_webview_window("main") {
                allow_microphone(&w);
                if !voice {
                    let _ = w.show();
                }
            }
            if voice {
                open_voice(app.handle(), launch_from(&argv));
            }
            Ok(())
        })
        // One Studio at a time: a second launch focuses this one (and opens voice mode for --voice).
        .plugin(tauri_plugin_single_instance::init(|app, argv, _cwd| {
            if argv.iter().any(|a| a == "--voice") {
                open_voice(app, launch_from(&argv));
            } else if let Some(w) = app.get_webview_window("main") {
                let _ = w.unminimize();
                let _ = w.show();
                let _ = w.set_focus();
            }
        }))
        .manage(Mutex::new(Brain::default()))
        .manage(Mutex::new(Recorder::default()))
        .manage(Mutex::new(Launch::default()))
        .invoke_handler(tauri::generate_handler![get_settings, save_settings, voices, preview, stop, status, open_folder, start_core, brain_send, setup_status, start_setup, wants_voice, show_voice, close_voice, show_studio, mcp_info, add_to_claude_desktop, take_launch, recorder_send, get_words, save_words, second_pass_ready, voiceprint_status, update_status, update_command])
        .build(tauri::generate_context!())
        .expect("Aether Studio failed to start")
        .run(|app, event| {
            // The assistant process ends with Studio.
            if let tauri::RunEvent::Exit = event {
                if let Some(state) = app.try_state::<Mutex<Brain>>() {
                    if let Some(mut c) = state.lock().unwrap().child.take() {
                        let _ = c.kill();
                    }
                }
                if let Some(state) = app.try_state::<Mutex<Recorder>>() {
                    if let Some(mut c) = state.lock().unwrap().child.take() {
                        let _ = c.kill();
                    }
                }
            }
        });
}
