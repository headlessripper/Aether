//! The resident app: a hidden window that receives hotkeys, tray clicks, gestures and system
//! broadcasts, and connects the overlay, extraction, speech and Aether's panels. It sleeps in
//! GetMessage between events.

use crate::extract::{self, Extraction};
use crate::gestures;
use crate::overlay;
use crate::settings::{Hotkey, Settings};
use crate::speech::{self, Cmd, Speech, State};
use crate::speech::arbiter::Device;
use crate::tray::{self, Tray};
use crate::ui::flyout::{self, Action};
use crate::ui::pill::{self, PillAction};
use crossbeam_channel::{Receiver, Sender, unbounded};
use std::cell::RefCell;
use std::sync::OnceLock;
use std::sync::atomic::{AtomicIsize, Ordering};
use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, POINT, WPARAM};
use windows::Win32::System::DataExchange::COPYDATASTRUCT;
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::Input::KeyboardAndMouse::{RegisterHotKey, UnregisterHotKey};
use windows::Win32::UI::WindowsAndMessaging::*;
use windows::core::{PCWSTR, w};

pub const WM_AETHER_EVENT: u32 = WM_APP + 2;
pub const WM_AETHER_SHOW: u32 = WM_APP + 3;
pub const CLASS: PCWSTR = w!("AetherCoreWindow");
/// WM_COPYDATA tag for JSON commands from Aether Studio.
pub const COPYDATA_COMMAND: usize = 0xAE7E;

const HK_READ: i32 = 1;
const HK_SELECTION: i32 = 2;
const HK_PAUSE: i32 = 3;
const HK_VOICE: i32 = 4;
const HK_DICTATE: i32 = 5;
const TIMER_TRIPLE: usize = 7;

pub enum UiEvent {
    Extracted(Extraction),
    Alert(crate::alerts::Alert),
    /// A newer Aether was found (version).
    UpdateFound(String),
    /// The update is installed and the new core started: quit.
    UpdateInstalled(String),
    Speech(speech::Event),
}

static INBOX: OnceLock<(Sender<UiEvent>, Receiver<UiEvent>)> = OnceLock::new();
static MAIN_HWND: AtomicIsize = AtomicIsize::new(0);

fn inbox() -> &'static (Sender<UiEvent>, Receiver<UiEvent>) {
    INBOX.get_or_init(unbounded)
}

/// Sends an event to the UI thread from any thread.
pub fn post(ev: UiEvent) {
    let _ = inbox().0.send(ev);
    let h = MAIN_HWND.load(Ordering::Relaxed);
    if h != 0 {
        unsafe {
            let _ = PostMessageW(Some(HWND(h as *mut _)), WM_AETHER_EVENT, WPARAM(0), LPARAM(0));
        }
    }
}

struct App {
    hwnd: HWND,
    tray: Tray,
    settings: Settings,
    speech: Speech,
    state: State,
    voices: Vec<String>,
    taskbar_created: u32,
    triple_at: Option<POINT>,
    /// The "Hey Aether" listener (voice/aether_listen.py) while that's on.
    listener: Option<std::process::Child>,
}

thread_local! {
    static APP: RefCell<Option<App>> = const { RefCell::new(None) };
}

fn with_app<R>(f: impl FnOnce(&mut App) -> R) -> Option<R> {
    APP.with(|a| a.try_borrow_mut().ok().and_then(|mut g| g.as_mut().map(f)))
}

fn voices_cache() -> std::path::PathBuf {
    crate::paths::local_dir().join("voices.json")
}

pub fn run() {
    let settings = Settings::load();
    settings.save(); // writes defaults on first run, so the file is discoverable
    unsafe {
        let instance = GetModuleHandleW(None).unwrap_or_default();
        let class = WNDCLASSW {
            lpfnWndProc: Some(wndproc),
            hInstance: instance.into(),
            lpszClassName: CLASS,
            ..Default::default()
        };
        RegisterClassW(&class);
        // A hidden top-level window (not message-only), so it receives system broadcasts
        // such as theme changes and "Explorer restarted".
        let hwnd = CreateWindowExW(
            WS_EX_TOOLWINDOW, CLASS, w!("Aether"), WS_POPUP, 0, 0, 0, 0, None, None, Some(instance.into()), None,
        )
        .expect("main window");
        MAIN_HWND.store(hwnd.0 as isize, Ordering::Relaxed);
        gestures::set_target(hwnd);

        let speech = Speech::start(
            |e| post(UiEvent::Speech(e)),
            settings.python.clone(),
            settings.voice_idle_minutes,
            settings.compute.clone(),
        );
        let voices = std::fs::read_to_string(voices_cache())
            .ok()
            .and_then(|s| serde_json::from_str::<Vec<String>>(&s).ok())
            .filter(|v| !v.is_empty())
            .unwrap_or_else(|| {
                ["af_heart", "af_bella", "af_nicole", "af_sky", "am_michael", "am_adam", "bf_emma", "bf_isabella", "bm_george", "bm_lewis"]
                    .map(String::from)
                    .to_vec()
            });
        let mut app = App {
            hwnd,
            tray: Tray::new(hwnd),
            settings,
            speech,
            state: State::Idle,
            voices,
            taskbar_created: RegisterWindowMessageW(w!("TaskbarCreated")),
            triple_at: None,
            listener: None,
        };
        app.apply_settings();
        crate::startup::sync(app.settings.start_with_windows);
        APP.with(|a| *a.borrow_mut() = Some(app));
        crate::info!("aether-core running");
        first_run_setup();
        crate::alerts::start(|a| post(UiEvent::Alert(a)));
        let flag = |key: &'static str| move || Settings::load().extra.get(key).and_then(|v| v.as_bool()).unwrap_or(true);
        crate::update::start(flag("check_updates"), flag("auto_update_download"), |v| post(UiEvent::UpdateFound(v)));
        if std::env::args().any(|a| a == "--after-update") {
            with_app(|a| a.tray.notify("Aether updated", &format!("You're on Aether {}.", crate::update::CURRENT)));
        }
        // A new user: open Studio, which starts with onboarding (voice, shortcuts, microphone, your voice).
        if !with_app(|a| a.settings.extra.get("onboarded").and_then(|v| v.as_bool()).unwrap_or(false)).unwrap_or(true) {
            launch_studio(&[]);
        }

        let mut msg = MSG::default();
        while GetMessageW(&mut msg, None, 0, 0).as_bool() {
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        gestures::triple_click(false);
        gestures::esc_watch(false);
        flyout::close();
        pill::hide();
        if let Some(app) = APP.with(|a| a.borrow_mut().take()) {
            app.speech.send(Cmd::Shutdown);
            drop(app);
        }
        crate::info!("aether-core stopped");
    }
}

impl App {
    /// Starts or stops the "Hey Aether" listener to match the setting.
    fn sync_listener(&mut self) {
        let running = self.listener.as_mut().map(|c| c.try_wait().ok().flatten().is_none()).unwrap_or(false);
        if self.settings.listen_wake && !running {
            let Some(script) = crate::paths::find_shipped("voice/aether_listen.py") else { return };
            use std::os::windows::process::CommandExt;
            let python = speech::worker::python_path(&self.settings.python);
            match std::process::Command::new(python)
                .arg("-X").arg("utf8").arg(&script)
                .current_dir(script.parent().unwrap())
                .stdin(std::process::Stdio::null())
                .stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null())
                .creation_flags(0x0800_0000 | 0x0000_4000) // no window, below-normal priority
                .spawn()
            {
                Ok(child) => {
                    if let Some(job) = speech::worker::kill_on_close_job() {
                        use std::os::windows::io::AsRawHandle;
                        unsafe {
                            let _ = windows::Win32::System::JobObjects::AssignProcessToJobObject(job, windows::Win32::Foundation::HANDLE(child.as_raw_handle()));
                        }
                    }
                    crate::info!("listening for \"Hey Aether\"");
                    self.listener = Some(child);
                }
                Err(e) => crate::warn!("the Hey Aether listener didn't start: {e}"),
            }
        } else if !self.settings.listen_wake {
            if let Some(mut c) = self.listener.take() {
                let _ = c.kill();
                crate::info!("stopped listening for \"Hey Aether\"");
            }
        }
    }

    fn apply_settings(&mut self) {
        unsafe {
            for id in [HK_READ, HK_SELECTION, HK_PAUSE, HK_VOICE, HK_DICTATE] {
                let _ = UnregisterHotKey(Some(self.hwnd), id);
            }
            for (id, text) in [
                (HK_READ, &self.settings.hotkey_read_region),
                (HK_SELECTION, &self.settings.hotkey_read_selection),
                (HK_PAUSE, &self.settings.hotkey_pause),
                (HK_VOICE, &self.settings.hotkey_voice),
                (HK_DICTATE, &self.settings.hotkey_dictate),
            ] {
                match Hotkey::parse(text) {
                    Some(h) => {
                        if RegisterHotKey(Some(self.hwnd), id, h.modifiers, h.vk).is_err() {
                            crate::warn!("hotkey {text} is already taken by another app");
                            self.tray.notify("Hotkey unavailable", &format!("{text} is used by another app. Choose another in Aether Studio."));
                        }
                    }
                    None => crate::warn!("invalid hotkey in settings: {text}"),
                }
            }
        }
        if self.settings.show_tray_icon {
            self.tray.show();
        } else {
            self.tray.hide();
        }
        gestures::triple_click(self.settings.triple_click);
        self.sync_listener();
        self.speech.send(Cmd::Configure {
            python: self.settings.python.clone(),
            idle_minutes: self.settings.voice_idle_minutes,
            compute: self.settings.compute.clone(),
        });
    }

    fn save(&mut self) {
        self.settings.save();
        self.apply_settings();
    }

    fn busy(&self) -> bool {
        self.state != State::Idle
    }

    fn update_tip(&mut self) {
        let tip = match self.state {
            State::Idle => format!("Aether · click to read an area ({})", self.settings.hotkey_read_region),
            State::Starting => "Aether · starting…".to_string(),
            State::Speaking => "Aether · reading (click to stop)".to_string(),
            State::Paused => "Aether · paused".to_string(),
        };
        self.tray.set_tip(&tip);
    }

    fn model(&self) -> flyout::Model {
        flyout::Model {
            state: self.state,
            voice: self.settings.voice.clone(),
            voices: self.voices.clone(),
            speed: self.settings.speed,
            hotkey_read: self.settings.hotkey_read_region.clone(),
            hotkey_selection: self.settings.hotkey_read_selection.clone(),
            hotkey_pause: self.settings.hotkey_pause.clone(),
            hotkey_voice: self.settings.hotkey_voice.clone(),
            triple_click: self.settings.triple_click,
            stop_by_voice: self.settings.stop_by_voice,
            start_with_windows: self.settings.start_with_windows,
            glass: self.settings.glass,
        }
    }

    fn speak(&mut self, text: String, app: Option<&str>) {
        let (voice, speed) = self.settings.voice_for(app);
        self.speech.send(Cmd::Speak { text, voice, speed, barge: self.settings.stop_by_voice });
    }
}

fn start_capture() {
    flyout::close();
    let (busy, snap) = with_app(|a| (a.busy(), a.settings.snap_to_lines)).unwrap_or((false, true));
    if busy {
        with_app(|a| a.speech.send(Cmd::Stop));
        return;
    }
    if overlay::is_open() {
        return;
    }
    // Start loading the voice while the user is still dragging: hides the model load.
    with_app(|a| a.speech.send(Cmd::Warm));
    overlay::open(move |selection| {
        if let Some(sel) = selection {
            std::thread::spawn(move || {
                let ex = extract::extract(&sel, snap);
                post(UiEvent::Extracted(ex));
            });
        }
    });
}

fn read_selection() {
    flyout::close();
    with_app(|a| a.speech.send(Cmd::Warm));
    std::thread::spawn(|| post(UiEvent::Extracted(extract::selected_text())));
}

/// Is this point on one of Aether's own windows (flyout, reading bar)?
fn ours(p: POINT) -> bool {
    unsafe {
        let h = WindowFromPoint(p);
        let mut pid = 0u32;
        GetWindowThreadProcessId(h, Some(&mut pid));
        pid == std::process::id()
    }
}

fn on_state(s: State) {
    let Some((esc, bar, glass, model)) = with_app(|a| {
        a.state = s;
        a.update_tip();
        (a.settings.esc_stops, a.settings.show_reading_bar, a.settings.glass, a.model())
    }) else {
        return;
    };
    gestures::esc_watch(esc && s != State::Idle);
    if bar {
        pill::set_state(s, glass, |action| {
            with_app(|a| {
                a.speech.send(match action {
                    PillAction::TogglePause => Cmd::TogglePause,
                    PillAction::Stop => Cmd::Stop,
                })
            });
        });
    } else {
        pill::hide();
    }
    if flyout::is_open() {
        flyout::update(model);
    }
}

fn on_event(ev: UiEvent) {
    match ev {
        UiEvent::UpdateFound(version) => {
            let ready = crate::update::state().state == "ready";
            let body = if ready {
                format!("Aether {version} is downloaded. Open Studio > About to restart into it.")
            } else {
                format!("Aether {version} is available. Open Studio > About to get it.")
            };
            with_app(|a| a.tray.notify("Update available", &body));
        }
        UiEvent::UpdateInstalled(version) => {
            crate::info!("update: quitting so Aether {version} can start");
            unsafe { PostQuitMessage(0) };
        }
        UiEvent::Alert(alert) => {
            crate::info!("alert {}: {}", alert.key, alert.text);
            with_app(|a| {
                a.tray.notify(&alert.title, &alert.text);
                let spoken = a.settings.extra.get("spoken_alerts").and_then(|v| v.as_bool()).unwrap_or(true);
                if !spoken {
                    return;
                }
                // Not over something you're listening to or a game/presentation, unless it can't wait.
                let in_the_way = a.busy() || crate::speech::arbiter::signals(false).fullscreen;
                if alert.urgent || !in_the_way {
                    let (voice, speed) = a.settings.voice_for(None);
                    a.speech.send(Cmd::Speak { text: alert.text, voice, speed, barge: a.settings.stop_by_voice });
                }
            });
        }
        UiEvent::Extracted(ex) => {
            crate::info!(
                "extracted {} chars via '{}' from {:?} in {} ms (uia {:?} ms, ocr {:?} ms, coverage {:?}) {:?}",
                ex.text.chars().count(), ex.method, ex.app, ex.ms_total, ex.ms_uia, ex.ms_ocr, ex.uia_coverage, ex.notes
            );
            with_app(|a| {
                if ex.text.trim().is_empty() {
                    a.tray.notify("Nothing to read", "Aether couldn't find text there.");
                    return;
                }
                a.speak(ex.text, ex.app.as_deref());
            });
        }
        UiEvent::Speech(e) => match e {
            speech::Event::State(s) => on_state(s),
            speech::Event::Voices(v) => {
                if let Ok(json) = serde_json::to_string(&v) {
                    let _ = std::fs::create_dir_all(crate::paths::local_dir());
                    let _ = std::fs::write(voices_cache(), json);
                }
                with_app(|a| a.voices = v);
            }
            speech::Event::BargeIn => {}
            speech::Event::Error(msg) => {
                crate::warn!("speech: {msg}");
                with_app(|a| a.tray.notify("Aether couldn't speak", &msg));
            }
            speech::Event::FirstAudio { .. } => {}
        },
    }
}

pub fn open_studio() {
    launch_studio(&[]);
}

/// Voice mode: Studio's floating voice widget, without Studio's main window.
pub fn open_voice() {
    launch_studio(&["--voice"]);
}

pub fn open_dictation() {
    launch_studio(&["--voice", "--dictate"]);
}

fn launch_studio(args: &[&str]) {
    match crate::paths::find_shipped("aether-studio.exe") {
        Some(p) => {
            if let Err(e) = std::process::Command::new(&p).args(args).spawn() {
                crate::warn!("couldn't start aether studio: {e}");
            }
        }
        None => unsafe {
            use windows::Win32::UI::WindowsAndMessaging::{MB_ICONINFORMATION, MB_OK, MessageBoxW};
            crate::warn!("aether-studio.exe not found next to aether-core.exe");
            MessageBoxW(
                None,
                windows::core::w!("Aether Studio isn't installed with this copy of Aether. Reinstall Aether to get it back."),
                windows::core::w!("Aether"),
                MB_OK | MB_ICONINFORMATION,
            );
        },
    }
}

fn show_flyout(anchor: POINT) {
    // Pick up edits made to settings.json since last time (e.g. by Aether Studio).
    with_app(|a| {
        let fresh = Settings::load();
        if serde_json::to_string(&fresh).ok() != serde_json::to_string(&a.settings).ok() {
            a.settings = fresh;
            a.apply_settings();
        }
    });
    let Some((model, hwnd)) = with_app(|a| (a.model(), a.hwnd)) else { return };
    unsafe {
        let _ = SetForegroundWindow(hwnd);
    }
    flyout::open(anchor, model, on_flyout);
}

fn on_flyout(action: Action) {
    match action {
        Action::ReadArea => start_capture(),
        Action::ReadSelection => read_selection(),
        Action::TogglePause => {
            with_app(|a| a.speech.send(Cmd::TogglePause));
        }
        Action::Stop => {
            with_app(|a| a.speech.send(Cmd::Stop));
        }
        Action::SetVoice(v) => {
            with_app(|a| {
                a.settings.voice = v;
                a.save();
            });
        }
        Action::SetSpeed(s) => {
            with_app(|a| {
                a.settings.speed = s;
                a.save();
            });
        }
        Action::ToggleTripleClick => {
            with_app(|a| {
                a.settings.triple_click = !a.settings.triple_click;
                a.save();
            });
        }
        Action::ToggleStopByVoice => {
            with_app(|a| {
                a.settings.stop_by_voice = !a.settings.stop_by_voice;
                a.save();
            });
        }
        Action::ToggleStartup => {
            with_app(|a| {
                a.settings.start_with_windows = !a.settings.start_with_windows;
                crate::startup::set_enabled(a.settings.start_with_windows);
                a.save();
            });
        }
        Action::OpenStudio => open_studio(),
        Action::Talk => open_voice(),
        Action::Quit => unsafe { PostQuitMessage(0) },
    }
}

/// JSON commands from Aether Studio (WM_COPYDATA). The named-pipe bus replaces this in the
/// agents stage; the commands stay the same.
fn on_command(json: &str) -> isize {
    let Ok(v) = serde_json::from_str::<serde_json::Value>(json) else { return 0 };
    // The arbiter answers with a number: 1 = CPU, 2 = GPU.
    match v["op"].as_str().unwrap_or("") {
        "device" => return choose_device(&v),
        "device_record" => {
            let workload: &'static str = if v["workload"].as_str() == Some("voice") { "voice" } else { "llm" };
            let mut arb = speech::arbiter::Arbiter::load_for(workload, 0);
            let device = if v["device"].as_str() == Some("gpu") { Device::Gpu } else { Device::Cpu };
            arb.record_cost(device, v["cost"].as_f64().unwrap_or(0.0) as f32, v["weight"].as_f64().unwrap_or(0.3) as f32);
            return 1;
        }
        _ => {}
    }
    let handled = match v["op"].as_str().unwrap_or("") {
        "reload" => {
            with_app(|a| {
                let before_startup = a.settings.start_with_windows;
                a.settings = Settings::load();
                if a.settings.start_with_windows != before_startup {
                    crate::startup::set_enabled(a.settings.start_with_windows);
                }
                a.apply_settings();
            });
            true
        }
        "speak" => {
            let text = v["text"].as_str().unwrap_or("").to_string();
            with_app(|a| {
                let voice = v["voice"].as_str().map(String::from).unwrap_or_else(|| a.settings.voice.clone());
                let speed = v["speed"].as_f64().map(|s| s as f32).unwrap_or(a.settings.speed);
                a.speech.send(Cmd::Speak { text, voice, speed, barge: false });
            });
            true
        }
        "stop" => {
            with_app(|a| a.speech.send(Cmd::Stop));
            true
        }
        "read_area" => {
            start_capture();
            true
        }
        "update_check" => crate::update::job(|| {
            let s = crate::update::check();
            if s.state == "available" && Settings::load().extra.get("auto_update_download").and_then(|v| v.as_bool()).unwrap_or(true) && s.installable {
                if let Err(e) = crate::update::download() {
                    crate::update::fail(e);
                }
            }
        }),
        "update_download" => crate::update::job(|| {
            if let Err(e) = crate::update::download() {
                crate::update::fail(e);
            }
        }),
        "update_install" => crate::update::job(|| match crate::update::install() {
            Ok(v) => post(UiEvent::UpdateInstalled(v)),
            Err(e) => crate::update::fail(e),
        }),
        _ => false,
    };
    handled as isize
}

/// On first run, downloads the agent's models in the background (low priority, hidden).
/// setup_models.py is resumable and verifies every file, so a later start finishes the job.
fn first_run_setup() {
    let ready = crate::paths::find_shipped("models/.ready").is_some() || crate::paths::local_dir().join("models").join(".ready").exists();
    if ready {
        return;
    }
    let Some(script) = crate::paths::find_shipped("voice/setup_models.py") else { return };
    let python = crate::speech::worker::python_path(&with_app(|a| a.settings.python.clone()).unwrap_or_default());
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    const BELOW_NORMAL_PRIORITY_CLASS: u32 = 0x0000_4000;
    match std::process::Command::new(python)
        .arg(script)
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .creation_flags(CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS)
        .spawn()
    {
        Ok(_) => crate::info!("first run: downloading the agent's models in the background"),
        Err(e) => crate::warn!("first-run setup didn't start: {e}"),
    }
}

/// Asks the arbiter where a model should run. `workload` names its learned speeds,
/// `vram_mb` the video memory it needs, `gpu_runtime` whether the caller can use a GPU at all.
fn choose_device(v: &serde_json::Value) -> isize {
    let workload: &'static str = match v["workload"].as_str() {
        Some("llm") => "llm",
        _ => "voice",
    };
    let arb = speech::arbiter::Arbiter::load_for(workload, v["vram_mb"].as_u64().unwrap_or(1200));
    let gpu_runtime = v["gpu_runtime"].as_bool().unwrap_or(false) && speech::arbiter::has_gpu(2000);
    let signals = speech::arbiter::signals(gpu_runtime);
    let policy = with_app(|a| a.settings.compute.clone()).unwrap_or_else(|| "auto".into());
    let (device, why) = arb.choose(&policy, &signals);
    crate::info!("compute for {workload}: {} ({why})", device.as_str());
    if device == Device::Gpu { 2 } else { 1 }
}

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    match msg {
        WM_HOTKEY => {
            match wparam.0 as i32 {
                HK_READ => start_capture(),
                HK_VOICE => open_voice(),
                HK_DICTATE => open_dictation(),
                HK_SELECTION => read_selection(),
                HK_PAUSE => {
                    with_app(|a| a.speech.send(Cmd::TogglePause));
                }
                _ => {}
            }
            LRESULT(0)
        }
        WM_AETHER_EVENT => {
            while let Ok(ev) = inbox().1.try_recv() {
                on_event(ev);
            }
            LRESULT(0)
        }
        gestures::WM_AETHER_TRIPLE => {
            let p = gestures::point_from(lparam);
            if !overlay::is_open() && !ours(p) {
                // Triple-click opens the drag-to-read overlay. Wait for the third click's
                // button-up first, so the overlay doesn't receive it.
                with_app(|a| a.triple_at = Some(p));
                unsafe {
                    SetTimer(Some(hwnd), TIMER_TRIPLE, 160, None);
                }
            }
            LRESULT(0)
        }
        WM_TIMER if wparam.0 == TIMER_TRIPLE => {
            unsafe {
                let _ = KillTimer(Some(hwnd), TIMER_TRIPLE);
            }
            if with_app(|a| a.triple_at.take()).flatten().is_some() && !flyout::is_open() {
                start_capture();
            }
            LRESULT(0)
        }
        gestures::WM_AETHER_ESC => {
            with_app(|a| {
                if a.busy() && a.settings.esc_stops {
                    a.speech.send(Cmd::Stop);
                }
            });
            LRESULT(0)
        }
        WM_COPYDATA => {
            let cds = unsafe { &*(lparam.0 as *const COPYDATASTRUCT) };
            if cds.dwData == COPYDATA_COMMAND && !cds.lpData.is_null() {
                let bytes = unsafe { std::slice::from_raw_parts(cds.lpData as *const u8, cds.cbData as usize) };
                return LRESULT(on_command(&String::from_utf8_lossy(bytes)));
            }
            LRESULT(0)
        }
        WM_AETHER_SHOW => {
            // Aether was launched again: bring the icon back and show the panel.
            with_app(|a| {
                if !a.settings.show_tray_icon {
                    a.settings.show_tray_icon = true;
                    a.save();
                }
            });
            let mut p = POINT::default();
            unsafe {
                let _ = GetCursorPos(&mut p);
            }
            show_flyout(p);
            LRESULT(0)
        }
        tray::WM_TRAY => {
            let (event, x, y) = tray::decode(wparam, lparam);
            match event {
                // With NOTIFYICON_VERSION_4 a right-click arrives as WM_RBUTTONUP *and then*
                // WM_CONTEXTMENU (also sent for Shift+F10 / the menu key): act on the latter only.
                WM_CONTEXTMENU => show_flyout(POINT { x, y }),
                // NIN_SELECT (left click) / NIN_KEYSELECT (Enter/Space): read an area, the
                // main action (or stop, while reading). WM_LBUTTONUP also arrives for the same
                // click, so it is ignored.
                0x0400 | 0x0401 => start_capture(),
                _ => {}
            }
            LRESULT(0)
        }
        WM_SETTINGCHANGE | WM_DPICHANGED => {
            with_app(|a| a.tray.refresh_icon());
            LRESULT(0)
        }
        WM_ENDSESSION => {
            with_app(|a| a.speech.send(Cmd::Shutdown));
            LRESULT(0)
        }
        _ => {
            let taskbar = with_app(|a| a.taskbar_created).unwrap_or(0);
            if taskbar != 0 && msg == taskbar {
                with_app(|a| {
                    if a.settings.show_tray_icon {
                        a.tray.readd();
                    }
                });
                return LRESULT(0);
            }
            unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) }
        }
    }
}
