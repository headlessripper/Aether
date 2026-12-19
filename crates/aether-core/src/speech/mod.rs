//! Speech manager: one thread that owns the voice worker and the audio output.
//! It blocks completely while idle (no timers), and ticks every 30 ms only while speaking.

pub mod arbiter;
pub mod player;
pub mod worker;

use arbiter::{Arbiter, Device};
use crossbeam_channel::{Receiver, Sender, select, unbounded};
use player::Player;
use std::time::{Duration, Instant};
use worker::{Worker, WorkerMsg};

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum State {
    Idle,
    /// Request sent, waiting for the first audio.
    Starting,
    Speaking,
    Paused,
}

pub enum Cmd {
    /// `barge`: stop when the user starts talking (OpenVox barge-in in the worker).
    Speak { text: String, voice: String, speed: f32, barge: bool },
    Stop,
    TogglePause,
    /// Start the worker and load the model ahead of a likely request.
    Warm,
    Configure { python: String, idle_minutes: u32, compute: String },
    Shutdown,
}

#[derive(Debug)]
pub enum Event {
    State(State),
    /// First audio of a request arrived, after this many ms, on this device.
    FirstAudio { ms: u64, device: String },
    Voices(Vec<String>),
    /// The user spoke over Aether, and reading stopped.
    BargeIn,
    Error(String),
}

#[derive(Clone)]
pub struct Speech {
    tx: Sender<Cmd>,
}

impl Speech {
    pub fn start(events: impl Fn(Event) + Send + 'static, python: String, idle_minutes: u32, compute: String) -> Speech {
        let (tx, rx) = unbounded();
        std::thread::Builder::new()
            .name("speech".into())
            .spawn(move || Manager::new(Box::new(events), python, idle_minutes, compute).run(rx))
            .expect("speech thread");
        Speech { tx }
    }

    pub fn send(&self, cmd: Cmd) {
        let _ = self.tx.send(cmd);
    }
}

struct Manager {
    events: Box<dyn Fn(Event) + Send>,
    python: String,
    idle_minutes: u32,
    compute: String,
    worker: Option<Worker>,
    worker_tx: Sender<WorkerMsg>,
    worker_rx: Receiver<WorkerMsg>,
    job: Option<windows::Win32::Foundation::HANDLE>,
    gpu_runtime: bool,
    player: Option<Player>,
    player_idle_since: Option<Instant>,
    arbiter: Arbiter,
    next_id: u64,
    current: Option<Current>,
    state: State,
}

struct Current {
    id: u64,
    device: Device,
    asked_at: Instant,
    got_audio: bool,
    finished: bool,
    barge: bool,
    /// Seconds of this request's audio handed to the player so far.
    pushed_s: f32,
    last_report: Option<Instant>,
}

impl Manager {
    fn new(events: Box<dyn Fn(Event) + Send>, python: String, idle_minutes: u32, compute: String) -> Manager {
        let (worker_tx, worker_rx) = unbounded();
        Manager {
            events,
            python,
            idle_minutes,
            compute,
            worker: None,
            worker_tx,
            worker_rx,
            job: worker::kill_on_close_job(),
            gpu_runtime: false,
            player: None,
            player_idle_since: None,
            arbiter: Arbiter::load(),
            next_id: 0,
            current: None,
            state: State::Idle,
        }
    }

    fn set_state(&mut self, s: State) {
        if self.state != s {
            self.state = s;
            (self.events)(Event::State(s));
        }
    }

    fn run(mut self, rx: Receiver<Cmd>) {
        loop {
            let busy = self.current.is_some() || self.player.is_some();
            let tick = Duration::from_millis(30);
            let quit = if busy {
                select! {
                    recv(rx) -> c => match c { Ok(c) => self.on_cmd(c), Err(_) => true },
                    recv(self.worker_rx) -> m => { if let Ok(m) = m { self.on_worker(m) } false },
                    default(tick) => { self.on_tick(); false },
                }
            } else {
                select! {
                    recv(rx) -> c => match c { Ok(c) => self.on_cmd(c), Err(_) => true },
                    recv(self.worker_rx) -> m => { if let Ok(m) = m { self.on_worker(m) } false },
                }
            };
            if quit {
                break;
            }
        }
        self.worker = None; // Drop asks it to quit
    }

    fn ensure_worker(&mut self) -> bool {
        if let Some(w) = self.worker.as_mut() {
            if w.alive() {
                return true;
            }
        }
        self.worker = None;
        let idle = (self.idle_minutes.max(0) * 60).max(15);
        match Worker::spawn(&self.python, idle, self.job, self.worker_tx.clone()) {
            Ok(w) => {
                self.worker = Some(w);
                true
            }
            Err(e) => {
                crate::warn!("{e}");
                (self.events)(Event::Error(e));
                false
            }
        }
    }

    fn on_cmd(&mut self, cmd: Cmd) -> bool {
        match cmd {
            Cmd::Speak { text, voice, speed, barge } => self.speak(text, voice, speed, barge),
            Cmd::Stop => self.stop(),
            Cmd::TogglePause => {
                if let Some(p) = self.player.as_ref() {
                    let now_paused = !p.is_paused();
                    p.set_paused(now_paused);
                    self.set_state(if now_paused { State::Paused } else { State::Speaking });
                }
            }
            Cmd::Warm => {
                if self.ensure_worker() {
                    let device = self.pick_device();
                    if let Some(w) = self.worker.as_mut() {
                        w.send(&serde_json::json!({"op": "warm", "device": device.as_str()}));
                    }
                }
            }
            Cmd::Configure { python, idle_minutes, compute } => {
                let restart = python != self.python || idle_minutes != self.idle_minutes;
                self.python = python;
                self.idle_minutes = idle_minutes;
                self.compute = compute;
                if restart && self.current.is_none() {
                    self.worker = None;
                }
            }
            Cmd::Shutdown => return true,
        }
        false
    }

    fn pick_device(&self) -> Device {
        let signals = arbiter::signals(self.gpu_runtime);
        let (device, why) = self.arbiter.choose(&self.compute, &signals);
        crate::info!("compute: {} ({why})", device.as_str());
        device
    }

    fn speak(&mut self, text: String, voice: String, speed: f32, barge: bool) {
        self.stop();
        if text.trim().is_empty() {
            return;
        }
        if !self.ensure_worker() {
            return;
        }
        let device = self.pick_device();
        self.next_id += 1;
        let id = self.next_id;
        let msg = serde_json::json!({
            "op": "speak", "id": id, "text": text, "voice": voice, "speed": speed, "device": device.as_str(), "barge": barge
        });
        let sent = self.worker.as_mut().map(|w| w.send(&msg)).unwrap_or(false);
        if !sent {
            // The worker died between checks (idle exit): start a fresh one once.
            self.worker = None;
            if !self.ensure_worker() || !self.worker.as_mut().unwrap().send(&msg) {
                (self.events)(Event::Error("voice worker is not responding".into()));
                return;
            }
        }
        self.current = Some(Current {
            id,
            device,
            asked_at: Instant::now(),
            got_audio: false,
            finished: false,
            barge,
            pushed_s: 0.0,
            last_report: None,
        });
        self.set_state(State::Starting);
    }

    fn stop(&mut self) {
        if let Some(cur) = self.current.take() {
            if let Some(w) = self.worker.as_mut() {
                w.send(&serde_json::json!({"op": "cancel", "id": cur.id}));
            }
        }
        if let Some(p) = self.player.as_mut() {
            p.clear();
            p.set_paused(false);
        }
        self.player_idle_since = Some(Instant::now());
        self.set_state(State::Idle);
    }

    fn on_worker(&mut self, msg: WorkerMsg) {
        let (h, samples) = match msg {
            WorkerMsg::Exited => {
                crate::info!("voice worker exited");
                self.worker = None;
                if self.current.take().is_some() {
                    (self.events)(Event::Error("the voice worker stopped unexpectedly".into()));
                    self.set_state(State::Idle);
                }
                return;
            }
            WorkerMsg::Frame(h, s) => (h, s),
        };
        match h.kind.as_str() {
            "hello" => {
                self.gpu_runtime = h.providers.iter().any(|p| p.contains("CUDA") || p.contains("Dml"));
                crate::info!("voice worker ready: providers {:?}", h.providers);
                if !h.voices.is_empty() {
                    (self.events)(Event::Voices(h.voices));
                }
            }
            "ready" => crate::info!("voice model loaded on {} in {} ms", h.device, h.load_ms),
            "audio" => {
                let Some(cur) = self.current.as_mut() else { return };
                if cur.id != h.id {
                    return; // audio from a cancelled request
                }
                if self.player.is_none() {
                    match Player::new() {
                        Ok(p) => self.player = Some(p),
                        Err(e) => {
                            (self.events)(Event::Error(format!("audio output: {e}")));
                            self.stop();
                            return;
                        }
                    }
                }
                let first = !cur.got_audio;
                cur.got_audio = true;
                cur.pushed_s += samples.len() as f32 / h.sr.max(1) as f32;
                let ms = cur.asked_at.elapsed().as_millis() as u64;
                self.player.as_mut().unwrap().push(&samples, h.sr);
                self.player_idle_since = None;
                if first {
                    crate::info!("first audio after {ms} ms on {}", h.device);
                    (self.events)(Event::FirstAudio { ms, device: h.device.clone() });
                    if self.state != State::Paused {
                        self.set_state(State::Speaking);
                    }
                }
            }
            "end" => {
                if let Some(cur) = self.current.as_mut() {
                    if cur.id == h.id {
                        cur.finished = true;
                        let device = if h.device == "gpu" { Device::Gpu } else { Device::Cpu };
                        self.arbiter.record(device, h.audio_s, h.synth_s);
                        let _ = cur.device;
                    }
                }
            }
            "barge" => {
                if self.current.as_ref().map(|c| c.id == h.id).unwrap_or(false) {
                    crate::info!("barge-in: the user spoke, stopping");
                    self.stop();
                    (self.events)(Event::BargeIn);
                }
            }
            "error" => {
                crate::warn!("voice worker error: {}", h.message);
                if self.current.as_ref().map(|c| c.id == h.id).unwrap_or(false) {
                    self.current = None;
                    (self.events)(Event::Error(h.message));
                    self.set_state(State::Idle);
                }
            }
            _ => {}
        }
    }

    fn on_tick(&mut self) {
        // Barge-in: tell the worker how much has actually reached the speakers, so its echo
        // canceller removes exactly that sound from the microphone.
        if let (Some(cur), Some(p)) = (self.current.as_mut(), self.player.as_ref()) {
            if cur.barge && cur.got_audio && cur.last_report.map(|t| t.elapsed() >= Duration::from_millis(60)).unwrap_or(true) {
                let played = if p.is_paused() { None } else { Some((cur.pushed_s - p.pending_seconds()).max(0.0)) };
                if let (Some(played), Some(w)) = (played, self.worker.as_mut()) {
                    w.send(&serde_json::json!({"op": "played", "id": cur.id, "s": played}));
                }
                cur.last_report = Some(Instant::now());
            }
        }
        let drained = self.player.as_ref().map(|p| p.pending() == 0).unwrap_or(true);
        if let Some(cur) = self.current.as_ref() {
            if cur.finished && drained {
                self.current = None;
                self.player_idle_since = Some(Instant::now());
                self.set_state(State::Idle);
            }
        }
        // Release the audio device a couple of seconds after speech ends.
        if self.current.is_none() {
            if let Some(since) = self.player_idle_since {
                if since.elapsed() > Duration::from_secs(2) {
                    self.player = None;
                    self.player_idle_since = None;
                }
            } else if self.player.is_some() {
                self.player_idle_since = Some(Instant::now());
            }
        }
    }
}
