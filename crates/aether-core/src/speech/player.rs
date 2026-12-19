//! Audio playback owned by the core (WASAPI through cpal), so stop and pause are instant and
//! never wait on the voice worker. The output stream exists only while speaking.

use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::{FromSample, SizedSample};
use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

pub struct Player {
    _stream: cpal::Stream,
    buf: Arc<Mutex<VecDeque<f32>>>,
    paused: Arc<AtomicBool>,
    pub rate: u32,
    channels: usize,
    resampler: Resampler,
}

impl Player {
    pub fn new() -> Result<Player, String> {
        let host = cpal::default_host();
        let device = host.default_output_device().ok_or("no audio output device")?;
        let supported = device.default_output_config().map_err(|e| e.to_string())?;
        let config = supported.config();
        let rate = config.sample_rate;
        let channels = config.channels as usize;
        let buf = Arc::new(Mutex::new(VecDeque::<f32>::with_capacity(rate as usize * 4)));
        let paused = Arc::new(AtomicBool::new(false));
        let stream = match supported.sample_format() {
            cpal::SampleFormat::F32 => build::<f32>(&device, config, buf.clone(), paused.clone()),
            cpal::SampleFormat::I16 => build::<i16>(&device, config, buf.clone(), paused.clone()),
            cpal::SampleFormat::U16 => build::<u16>(&device, config, buf.clone(), paused.clone()),
            cpal::SampleFormat::I32 => build::<i32>(&device, config, buf.clone(), paused.clone()),
            other => return Err(format!("unsupported sample format {other:?}")),
        }?;
        stream.play().map_err(|e| e.to_string())?;
        Ok(Player { _stream: stream, buf, paused, rate, channels, resampler: Resampler::default() })
    }

    /// Queues mono samples at `sr`, resampled to the device rate and spread over its channels.
    pub fn push(&mut self, mono: &[f32], sr: u32) {
        let out = self.resampler.process(mono, sr, self.rate);
        let mut b = self.buf.lock().unwrap();
        for s in out {
            for _ in 0..self.channels {
                b.push_back(s);
            }
        }
    }

    pub fn clear(&mut self) {
        self.buf.lock().unwrap().clear();
        self.resampler = Resampler::default();
    }

    pub fn pending(&self) -> usize {
        self.buf.lock().unwrap().len()
    }

    /// Seconds of audio queued but not yet played.
    pub fn pending_seconds(&self) -> f32 {
        self.pending() as f32 / (self.rate as f32 * self.channels.max(1) as f32)
    }

    pub fn set_paused(&self, p: bool) {
        self.paused.store(p, Ordering::Relaxed);
    }

    pub fn is_paused(&self) -> bool {
        self.paused.load(Ordering::Relaxed)
    }
}

fn build<T>(
    device: &cpal::Device,
    config: cpal::StreamConfig,
    buf: Arc<Mutex<VecDeque<f32>>>,
    paused: Arc<AtomicBool>,
) -> Result<cpal::Stream, String>
where
    T: SizedSample + FromSample<f32>,
{
    device
        .build_output_stream(
            config,
            move |data: &mut [T], _| {
                let silent = T::from_sample(0.0f32);
                if paused.load(Ordering::Relaxed) {
                    data.fill(silent);
                    return;
                }
                let mut b = buf.lock().unwrap();
                for s in data.iter_mut() {
                    *s = b.pop_front().map(T::from_sample).unwrap_or(silent);
                }
            },
            |e| crate::warn!("audio stream error: {e}"),
            None,
        )
        .map_err(|e| e.to_string())
}

/// Streaming linear resampler (OpenVox speaks at 24 kHz; devices usually run at 48 kHz).
#[derive(Default)]
pub struct Resampler {
    pos: f64,
    last: f32,
}

impl Resampler {
    pub fn process(&mut self, input: &[f32], from: u32, to: u32) -> Vec<f32> {
        if input.is_empty() {
            return vec![];
        }
        if from == to {
            self.last = *input.last().unwrap();
            return input.to_vec();
        }
        let step = from as f64 / to as f64;
        let n = input.len();
        let mut out = Vec::with_capacity((n as f64 / step) as usize + 2);
        // Virtual sequence: s[0] = last sample of the previous chunk, s[k] = input[k-1].
        while self.pos < n as f64 {
            let i = self.pos.floor() as usize;
            let f = (self.pos - i as f64) as f32;
            let a = if i == 0 { self.last } else { input[i - 1] };
            let b = input[i];
            out.push(a + (b - a) * f);
            self.pos += step;
        }
        self.pos -= n as f64;
        self.last = input[n - 1];
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn doubles_the_rate_and_stays_continuous_across_chunks() {
        let mut r = Resampler::default();
        let a = r.process(&[1.0, 1.0, 1.0, 1.0], 24_000, 48_000);
        let b = r.process(&[1.0, 1.0, 1.0, 1.0], 24_000, 48_000);
        assert_eq!(a.len() + b.len(), 16);
        // after the first interpolated sample everything is exactly 1.0
        assert!(a[2..].iter().chain(b.iter()).all(|s| (*s - 1.0).abs() < 1e-6));
    }

    #[test]
    fn passes_through_at_equal_rates() {
        let mut r = Resampler::default();
        assert_eq!(r.process(&[0.1, 0.2], 48_000, 48_000), vec![0.1, 0.2]);
    }
}
