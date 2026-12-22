"""One microphone for all of Aether: a hub process captures it once into shared memory, with a sample
clock, and every part (voice mode, the "Hey Aether" listener, barge-in while reading, the recorder)
reads from there instead of opening the device again.

    stream = mic_hub.input_stream(samplerate=16000, channels=1, dtype="float32", blocksize=320, callback=cb)
    stream.start() ... stream.stop(); stream.close()

input_stream() has the sounddevice.InputStream interface that those parts already use. The hub starts
on first use (one per Windows session, guarded by a named mutex) and exits when no reader has checked
in for HUB_IDLE_S. If it can't start, or isn't 16 kHz mono float, input_stream() falls back to
opening the device directly, exactly as before.

Shared memory "Local\\AetherMicHub":
    0   u32  magic           12  u32  hub pid
    4   u32  sample rate     16  f64  hub heartbeat (time.time())
    8   u32  ring samples    24  u64  samples written in total (the clock)
    32  f64 x 16  reader heartbeats (slot per reader)
    160 float32 x ring samples
"""
from __future__ import annotations

import ctypes
import mmap
import os
import struct
import subprocess
import sys
import threading
import time

import numpy as np

NAME = "Local\\AetherMicHub"
MUTEX = "Local\\AetherMicHubOwner"
MAGIC = 0xAE7E0001
RATE = 16000
RING = RATE * 8          # 8 s of audio
SLOTS = 16
DATA = 32 + 8 * SLOTS
SIZE = DATA + 4 * RING
HUB_IDLE_S = 10.0
BLOCK = 320              # 20 ms

kernel32 = ctypes.windll.kernel32


def _map() -> mmap.mmap:
    return mmap.mmap(-1, SIZE, tagname=NAME)


def _hub_alive(m: mmap.mmap) -> bool:
    magic, = struct.unpack_from("<I", m, 0)
    beat, = struct.unpack_from("<d", m, 16)
    return magic == MAGIC and time.time() - beat < 1.0


# ---------------------------------------------------------------- the hub process
def run_hub() -> None:
    mutex = kernel32.CreateMutexW(None, True, MUTEX)
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS: another hub owns the mic
        return
    import sounddevice as sd
    m = _map()
    struct.pack_into("<IIIIdQ", m, 0, MAGIC, RATE, RING, os.getpid(), time.time(), 0)
    ring = np.frombuffer(m, dtype=np.float32, count=RING, offset=DATA)
    written = [0]

    def on_mic(indata, frames, t, status):
        x = indata[:, 0]
        pos = written[0] % RING
        n = len(x)
        first = min(n, RING - pos)
        ring[pos:pos + first] = x[:first]
        if first < n:
            ring[:n - first] = x[first:]
        written[0] += n
        struct.pack_into("<dQ", m, 16, time.time(), written[0])  # after the samples: readers never see a gap

    stream = sd.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=BLOCK, callback=on_mic)
    stream.start()
    started = time.time()
    try:
        while True:
            time.sleep(1.0)
            beats = struct.unpack_from(f"<{SLOTS}d", m, 32)
            if time.time() - started > HUB_IDLE_S and all(time.time() - b > HUB_IDLE_S for b in beats):
                break  # nobody is listening any more
            if not stream.active:
                break
    finally:
        stream.stop()
        stream.close()
        struct.pack_into("<d", m, 16, 0.0)
        kernel32.ReleaseMutex(mutex)


def _start_hub() -> None:
    exe = sys.executable
    if exe.lower().endswith("python.exe") and os.path.exists(exe[:-10] + "pythonw.exe"):
        exe = exe[:-10] + "pythonw.exe"
    subprocess.Popen([exe, os.path.abspath(__file__), "--hub"], cwd=os.path.dirname(os.path.abspath(__file__)),
                     creationflags=0x08000000 | 0x00000008 | 0x00004000,  # no window, detached, below normal
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)


# ---------------------------------------------------------------- readers
class HubStream:
    """Reads the hub's ring buffer and calls `callback(indata, frames, time_info, status)` per block,
    like sounddevice.InputStream. `time_info` is the hub's sample clock at the block's first sample."""

    def __init__(self, blocksize: int, callback, m: mmap.mmap):
        self.blocksize = blocksize or BLOCK
        self.callback = callback
        self.m = m
        self.ring = np.frombuffer(m, dtype=np.float32, count=RING, offset=DATA)
        self.slot = self._claim()
        self.active = False
        self._t = None

    def _claim(self) -> int:
        beats = struct.unpack_from(f"<{SLOTS}d", self.m, 32)
        now = time.time()
        free = [i for i, b in enumerate(beats) if now - b > HUB_IDLE_S]
        slot = free[0] if free else min(range(SLOTS), key=lambda i: beats[i])
        struct.pack_into("<d", self.m, 32 + 8 * slot, now)
        return slot

    def start(self) -> None:
        self.active = True
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def _run(self) -> None:
        _, read = struct.unpack_from("<dQ", self.m, 16)
        last_beat = 0.0
        while self.active:
            now = time.time()
            if now - last_beat > 1.0:
                struct.pack_into("<d", self.m, 32 + 8 * self.slot, now)
                last_beat = now
            beat, written = struct.unpack_from("<dQ", self.m, 16)
            if now - beat > 2.0:
                if not _hub_alive(self.m):
                    _start_hub()  # the hub went away (crash, device change): bring it back
                    time.sleep(0.5)
                    _, read = struct.unpack_from("<dQ", self.m, 16)
                    continue
            if written - read > RING - self.blocksize:
                read = written - self.blocksize  # fell far behind: skip to now
            while written - read >= self.blocksize and self.active:
                pos = read % RING
                n = self.blocksize
                if pos + n <= RING:
                    block = self.ring[pos:pos + n].copy()
                else:
                    block = np.concatenate([self.ring[pos:], self.ring[:n - (RING - pos)]])
                try:
                    self.callback(block[:, None], n, read, None)
                except Exception:
                    pass
                read += n
            time.sleep(0.008)

    def stop(self) -> None:
        self.active = False
        if self._t is not None and self._t is not threading.current_thread():
            self._t.join(timeout=1.0)

    def close(self) -> None:
        self.stop()
        struct.pack_into("<d", self.m, 32 + 8 * self.slot, 0.0)  # release the slot


def input_stream(samplerate=16000, channels=1, dtype="float32", blocksize=BLOCK, callback=None, **kw):
    """The hub's stream when it can serve this (16 kHz mono float); otherwise the device directly."""
    if samplerate == RATE and channels == 1 and dtype == "float32" and callback is not None \
            and not os.environ.get("AETHER_NO_MIC_HUB") and not kw:
        try:
            m = _map()
            if not _hub_alive(m):
                _start_hub()
                for _ in range(80):          # up to 8 s the first time: Python starting plus opening the device
                    time.sleep(0.1)
                    if _hub_alive(m):
                        break
            if _hub_alive(m):
                return HubStream(blocksize, callback, m)
        except Exception:
            pass
    import sounddevice as sd
    return sd.InputStream(samplerate=samplerate, channels=channels, dtype=dtype, blocksize=blocksize, callback=callback, **kw)


if __name__ == "__main__" and "--hub" in sys.argv:
    run_hub()
