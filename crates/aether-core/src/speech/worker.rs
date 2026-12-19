//! The OpenVox voice worker: a Python process started on first use. It exits by itself after
//! a few idle minutes (so idle Aether holds no model, RAM or VRAM), and it is tied to the core
//! with a job object, so it can never outlive the core, even after a crash.
//!
//! Protocol: core -> worker are JSON lines on stdin. Worker -> core are frames on stdout:
//! a little-endian u32 header length, a JSON header, then `bytes` of payload (f32 PCM).

use crossbeam_channel::Sender;
use serde::Deserialize;
use std::io::{BufReader, Read, Write};
use std::os::windows::io::AsRawHandle;
use std::os::windows::process::CommandExt;
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use windows::Win32::Foundation::HANDLE;
use windows::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation,
    SetInformationJobObject,
};

const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[derive(Debug, Deserialize, Default)]
#[serde(default)]
pub struct Header {
    #[serde(rename = "type")]
    pub kind: String,
    pub id: u64,
    pub sr: u32,
    pub bytes: usize,
    pub device: String,
    pub providers: Vec<String>,
    pub voices: Vec<String>,
    pub message: String,
    pub audio_s: f32,
    pub synth_s: f32,
    pub load_ms: u64,
}

pub enum WorkerMsg {
    Frame(Header, Vec<f32>),
    Exited,
}

pub struct Worker {
    child: Child,
    stdin: ChildStdin,
}

pub fn python_path(configured: &str) -> PathBuf {
    if !configured.is_empty() {
        return PathBuf::from(configured);
    }
    crate::paths::find_shipped("voice/.venv/Scripts/python.exe")
        .or_else(|| crate::paths::find_shipped("voice/python/python.exe"))
        .unwrap_or_else(|| PathBuf::from("python"))
}

/// A job object that kills every assigned process when the core exits.
pub fn kill_on_close_job() -> Option<HANDLE> {
    unsafe {
        let job = CreateJobObjectW(None, None).ok()?;
        let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformation,
            &info as *const _ as *const _,
            std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
        )
        .ok()?;
        Some(job)
    }
}

impl Worker {
    pub fn spawn(python: &str, idle_seconds: u32, job: Option<HANDLE>, tx: Sender<WorkerMsg>) -> Result<Worker, String> {
        let script = crate::paths::find_shipped("voice/aether_voice.py").ok_or("voice/aether_voice.py not found")?;
        let py = python_path(python);
        let mut child = Command::new(&py)
            .arg("-u")
            .arg(&script)
            .arg("--idle-seconds")
            .arg(idle_seconds.to_string())
            .env("PYTHONIOENCODING", "utf-8")
            .env("PYTHONDONTWRITEBYTECODE", "1")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .creation_flags(CREATE_NO_WINDOW)
            .spawn()
            .map_err(|e| format!("could not start {}: {e}", py.display()))?;
        if let Some(job) = job {
            unsafe {
                let _ = AssignProcessToJobObject(job, HANDLE(child.as_raw_handle()));
            }
        }
        let stdin = child.stdin.take().ok_or("no stdin")?;
        let stdout = child.stdout.take().ok_or("no stdout")?;
        let stderr = child.stderr.take().ok_or("no stderr")?;

        std::thread::spawn(move || {
            let mut r = BufReader::with_capacity(1 << 16, stdout);
            loop {
                let mut len = [0u8; 4];
                if r.read_exact(&mut len).is_err() {
                    break;
                }
                let n = u32::from_le_bytes(len) as usize;
                if n > 1 << 20 {
                    crate::warn!("voice worker sent a bad frame header");
                    break;
                }
                let mut head = vec![0u8; n];
                if r.read_exact(&mut head).is_err() {
                    break;
                }
                let header: Header = match serde_json::from_slice(&head) {
                    Ok(h) => h,
                    Err(e) => {
                        crate::warn!("voice worker header: {e}");
                        break;
                    }
                };
                let mut payload = vec![0u8; header.bytes];
                if header.bytes > 0 && r.read_exact(&mut payload).is_err() {
                    break;
                }
                let samples: Vec<f32> =
                    payload.chunks_exact(4).map(|c| f32::from_le_bytes([c[0], c[1], c[2], c[3]])).collect();
                if tx.send(WorkerMsg::Frame(header, samples)).is_err() {
                    break;
                }
            }
            let _ = tx.send(WorkerMsg::Exited);
        });
        std::thread::spawn(move || {
            let mut text = String::new();
            let mut r = BufReader::new(stderr);
            let mut buf = [0u8; 4096];
            while let Ok(n) = r.read(&mut buf) {
                if n == 0 {
                    break;
                }
                text.push_str(&String::from_utf8_lossy(&buf[..n]));
                while let Some(i) = text.find('\n') {
                    let line: String = text.drain(..=i).collect();
                    let line = line.trim_end();
                    if !line.is_empty() {
                        crate::log::write("VOICE", line);
                    }
                }
            }
        });
        crate::info!("voice worker started (pid {}) with {}", child.id(), py.display());
        Ok(Worker { child, stdin })
    }

    pub fn send(&mut self, json: &serde_json::Value) -> bool {
        let mut line = json.to_string();
        line.push('\n');
        self.stdin.write_all(line.as_bytes()).and_then(|_| self.stdin.flush()).is_ok()
    }

    pub fn alive(&mut self) -> bool {
        matches!(self.child.try_wait(), Ok(None))
    }
}

impl Drop for Worker {
    fn drop(&mut self) {
        let _ = self.send(&serde_json::json!({"op": "quit"}));
        // Give it a moment to exit cleanly, then make sure.
        for _ in 0..20 {
            if !self.alive() {
                return;
            }
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
        let _ = self.child.kill();
    }
}
