/** Voice mode's audio, after Herzian Code's: the microphone (16 kHz PCM for Whistle) and the speaker (plays the
 * assistant's WAV chunks in order). Both expose live levels so the orb follows the real sound. */

const HEAR_RATE = 16000;

export type Levels = { low: number; high: number; rms: number };
export const SILENT: Levels = { low: 0, high: 0, rms: 0 };

/** Low (lowest third), high (top half) and overall level of a spectrum, each 0 to 1. */
export function bands(freq: Uint8Array): Levels {
  const n = freq.length;
  if (!n) return SILENT;
  const avg = (a: number, b: number) => { let s = 0; for (let i = a; i < b; i++) s += freq[i]; return b > a ? s / (b - a) / 255 : 0; };
  let sq = 0;
  for (let i = 0; i < n; i++) sq += (freq[i] / 255) ** 2;
  return { low: avg(0, Math.max(1, Math.floor(n / 3))), high: avg(Math.floor(n / 2), n), rms: Math.sqrt(sq / n) };
}

function rms(a: ArrayLike<number>): number {
  let s = 0;
  for (let i = 0; i < a.length; i++) s += a[i] * a[i];
  return Math.sqrt(s / Math.max(1, a.length));
}

function b64(bytes: Uint8Array): string {
  let out = "";
  for (let i = 0; i < bytes.length; i += 0x8000) out += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(out);
}

/** Float samples at `from` Hz -> 16-bit PCM at 16 kHz, base64. */
export function toPcm16(chunks: Float32Array[], from: number): { audio: string; rate: number; seconds: number } {
  const n = chunks.reduce((k, c) => k + c.length, 0);
  const all = new Float32Array(n);
  let o = 0;
  for (const c of chunks) { all.set(c, o); o += c.length; }
  const out = Math.floor((n * HEAR_RATE) / from);
  const pcm = new Int16Array(out);
  const step = from / HEAR_RATE;
  for (let i = 0; i < out; i++) {
    const x = i * step, j = Math.floor(x), f = x - j;
    const v = (all[j] ?? 0) * (1 - f) + (all[j + 1] ?? all[j] ?? 0) * f;
    pcm[i] = Math.max(-32768, Math.min(32767, Math.round(v * 32767)));
  }
  return { audio: b64(new Uint8Array(pcm.buffer)), rate: HEAR_RATE, seconds: out / HEAR_RATE };
}

/** The microphone: a level always, the samples while recording. */
export class Mic {
  private ctx: AudioContext;
  private stream: MediaStream;
  private proc: ScriptProcessorNode;
  private chunks: Float32Array[] = [];
  private recording = false;
  /** Smoothed loudness, 0..1-ish. */
  level = 0;
  /** Raw loudness of the latest block (for speech detection). */
  raw = 0;
  private spectrum: AnalyserNode;
  private freq = new Uint8Array(64);
  /** Low, high and overall level now, for the orb. */
  bands(): Levels { this.spectrum.getByteFrequencyData(this.freq); return bands(this.freq); }
  readonly rate: number;

  private constructor(ctx: AudioContext, stream: MediaStream) {
    this.ctx = ctx;
    this.stream = stream;
    this.rate = ctx.sampleRate;
    const src = ctx.createMediaStreamSource(stream);
    this.proc = ctx.createScriptProcessor(2048, 1, 1);
    this.proc.onaudioprocess = e => {
      const d = e.inputBuffer.getChannelData(0);
      this.raw = rms(d);
      this.level = this.level * 0.7 + Math.min(1, this.raw * 6) * 0.3;
      if (this.recording) this.chunks.push(new Float32Array(d));
    };
    const sink = ctx.createGain();
    sink.gain.value = 0;                                   // the processor must reach the destination to run; silently
    this.spectrum = ctx.createAnalyser();
    this.spectrum.fftSize = 128;
    src.connect(this.spectrum);
    src.connect(this.proc);
    this.proc.connect(sink);
    sink.connect(ctx.destination);
  }

  static async open(): Promise<Mic> {
    if (!navigator.mediaDevices?.getUserMedia) throw new Error("This app cannot reach a microphone.");
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } });
    const ctx = new AudioContext();
    if (ctx.state === "suspended") await ctx.resume().catch(() => {});
    return new Mic(ctx, stream);
  }

  start(): void { this.chunks = []; this.recording = true; }
  get isRecording(): boolean { return this.recording; }
  /** Seconds recorded so far. */
  get seconds(): number { return this.chunks.reduce((k, c) => k + c.length, 0) / this.rate; }
  /** Stop recording and hand over what was said. */
  take(): { audio: string; rate: number; seconds: number } {
    this.recording = false;
    const out = toPcm16(this.chunks, this.rate);
    this.chunks = [];
    return out;
  }
  /** What's been said so far, still recording (for live captions). */
  peek(): { audio: string; rate: number; seconds: number } { return toPcm16(this.chunks, this.rate); }
  cancel(): void { this.recording = false; this.chunks = []; }
  close(): void {
    this.recording = false;
    this.proc.onaudioprocess = null;
    this.stream.getTracks().forEach(t => t.stop());
    void this.ctx.close().catch(() => {});
  }
}

/** Plays speech chunks back to back, in order, and reports how loud it is right now. */
export class Speaker {
  private ctx: AudioContext | null = null;
  private analyser: AnalyserNode | null = null;
  private nextAt = 0;
  private sources = new Set<AudioBufferSourceNode>();
  private chain: Promise<void> = Promise.resolve();
  private buf = new Float32Array(128);
  private freq = new Uint8Array(64);
  private gen = 0;

  /** Create (or wake) the audio output now: call it inside a click, so the browser lets it play. */
  prime(): void { this.ensure(); }

  private ensure(): AudioContext {
    if (!this.ctx) {
      this.ctx = new AudioContext();
      this.analyser = this.ctx.createAnalyser();
      this.analyser.fftSize = 128;
      this.analyser.connect(this.ctx.destination);
    }
    if (this.ctx.state === "suspended") void this.ctx.resume().catch(() => {});
    return this.ctx;
  }

  /** Queue one WAV (base64) after whatever is playing. */
  play(wavB64: string): Promise<void> {
    const gen = this.gen;
    this.chain = this.chain.then(async () => {
      const ctx = this.ensure();
      const bin = atob(wavB64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      const audio = await ctx.decodeAudioData(bytes.buffer).catch(() => null);
      if (!audio || gen !== this.gen) return;
      const s = ctx.createBufferSource();
      s.buffer = audio;
      s.connect(this.analyser!);
      const at = Math.max(ctx.currentTime + 0.03, this.nextAt);
      s.start(at);
      this.nextAt = at + audio.duration;
      this.sources.add(s);
      s.onended = () => this.sources.delete(s);
    });
    return this.chain;
  }

  /** True while something is playing or queued to play. */
  get busy(): boolean { return !!this.ctx && this.ctx.currentTime < this.nextAt - 0.01; }
  /** Seconds until what is queued has played. */
  get remaining(): number { return this.ctx ? Math.max(0, this.nextAt - this.ctx.currentTime) : 0; }

  level(): number {
    if (!this.analyser || !this.busy) return 0;
    this.analyser.getFloatTimeDomainData(this.buf);
    return Math.min(1, rms(this.buf) * 5);
  }

  /** Low, high and overall level of what is playing, for the orb. */
  bands(): Levels {
    if (!this.analyser || !this.busy) return SILENT;
    this.analyser.getByteFrequencyData(this.freq);
    return bands(this.freq);
  }

  stop(): void {
    this.gen++;
    for (const s of this.sources) { try { s.stop(); } catch { /* already stopped */ } }
    this.sources.clear();
    this.nextAt = 0;
    this.chain = Promise.resolve();
  }
}
