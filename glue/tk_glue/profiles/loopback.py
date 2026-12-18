"""Playback analysis: a player (Spotify Web API, or a local test player) plays one track and the default
output device is captured through WASAPI loopback into the analysis core.

RAM ONLY. Captured audio goes straight from the capture callback into a bounded in-memory queue and then
into StreamingAnalyzer.process(). It is never written anywhere. Only the stats dict leaves this module.

Track boundaries come from the player API: each poll gives (capture position now, playback progress), so
track start = position - progress*fs. The median of the first estimates is frozen, and only samples in
[start + trim, start + duration - trim] are analyzed (trim = 2 s by default).

A take is rejected (with a reason) on: an ad, the track changing or stopping early, a capture overflow,
capture falling behind the wall clock (missing audio), playback progress drifting from the capture clock
(buffering stall), or a long run of digital silence inside the analyzed window (a dropout).
"""
from __future__ import annotations

import math
import queue
import statistics
import threading
import time
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from ..analysis import StreamingAnalyzer

OVERFLOW = 0x2   # paInputOverflow


class CaptureRejected(Exception):
    def __init__(self, reason: str, retryable: bool = True):
        super().__init__(reason)
        self.reason, self.retryable = reason, retryable


@dataclass
class CaptureSettings:
    trim_s: float = 2.0
    poll_s: float = 0.25
    max_drift_s: float = 0.5          # playback progress vs capture clock
    max_capture_lag_s: float = 0.5    # capture clock vs wall clock
    max_zero_run_s: float = 8.0       # digital silence inside the analyzed window. Was 1.5 s, but songs with
                                      # deliberate silent breaks were rejected; real stalls are caught by the drift check
    start_timeout_s: float = 15.0
    pending_max_s: float = 12.0
    stop_grace_s: float = 3.0         # a pause must last this long to count as "stopped"
    gain: float = 1.0                 # linear correction from calibration (and test attenuation)


# ---------------------------------------------------------------- real WASAPI loopback capture
class WasapiLoopback:
    """Default render endpoint's loopback via PyAudioWPatch (callback -> bounded in-RAM queue)."""

    def __init__(self, device_name: str | None = None, block: int = 1024, max_queue_s: float = 30.0):
        import pyaudiowpatch as pa
        self._pa_mod = pa
        self.p = pa.PyAudio()
        if device_name:
            devs = [d for d in self.p.get_loopback_device_info_generator() if device_name.lower() in d["name"].lower()]
            if not devs:
                raise RuntimeError("no loopback device matching " + device_name)
            self.dev = devs[0]
        else:
            self.dev = self.p.get_default_wasapi_loopback()
        self.sample_rate = int(self.dev["defaultSampleRate"])
        self.dev_channels = int(self.dev["maxInputChannels"])
        self.channels = min(2, self.dev_channels)
        self.block = block
        self.q = queue.Queue(maxsize=max(4, int(max_queue_s * self.sample_rate / block)))
        self._pos = 0
        self._lock = threading.Lock()
        self.overflowed = False
        self.stream = None

    @property
    def device_name(self):
        return self.dev["name"]

    def _cb(self, in_data, frame_count, time_info, status):
        x = np.frombuffer(in_data, dtype=np.float32).reshape(-1, self.dev_channels)[:, :self.channels].copy()
        with self._lock:
            idx = self._pos
            self._pos += frame_count
        try:
            self.q.put_nowait((x, idx, status))
        except queue.Full:
            self.overflowed = True
        return (None, self._pa_mod.paContinue)

    def start(self):
        self.stream = self.p.open(format=self._pa_mod.paFloat32, channels=self.dev_channels, rate=self.sample_rate,
                                  input=True, input_device_index=self.dev["index"], frames_per_buffer=self.block,
                                  stream_callback=self._cb)
        self.stream.start_stream()

    def position(self) -> int:
        with self._lock:
            return self._pos

    def read(self, timeout: float):
        try:
            x, idx, status = self.q.get(timeout=timeout)
        except queue.Empty:
            return None
        if self.overflowed:            # reported once, then cleared (it used to stick and fail every later song)
            self.overflowed = False
            status |= OVERFLOW
        return x, idx, status

    def reset(self) -> int:
        """Drop whatever queued up while nobody was reading (between songs, during waits) and clear the overflow
        flag. Called at the start of every take. Returns the number of blocks dropped."""
        n = 0
        while True:
            try:
                self.q.get_nowait()
                n += 1
            except queue.Empty:
                break
        self.overflowed = False
        return n

    def stop(self):
        if self.stream is not None:
            self.stream.stop_stream()
            self.stream.close()
            self.stream = None

    def close(self):
        self.stop()
        self.p.terminate()


# ---------------------------------------------------------------- core capture loop
@dataclass
class TakeResult:
    stats: dict
    quality: dict = field(default_factory=dict)


def capture_track(uri: str, duration_ms: int, player, capture, source_meta: dict,
                  settings: CaptureSettings = CaptureSettings(), clock=time.monotonic) -> TakeResult:
    """Plays one track through `player`, captures via `capture`, returns stats. Raises CaptureRejected."""
    fs = capture.sample_rate
    C = capture.channels
    s = settings
    dur_s = duration_ms / 1000.0
    if dur_s <= 2 * s.trim_s + 5:
        raise CaptureRejected(f"too short ({dur_s:.1f} s) to trim {s.trim_s} s at each end", retryable=False)
    an = StreamingAnalyzer(fs, C)

    estimates = []
    start_est = None
    a0 = a1 = None                # analyzed window [a0, a1) in capture samples
    pending = deque()
    pending_n = 0
    fed = 0
    zero_run = max_zero_run = 0
    drift0 = None
    max_drift = 0.0
    wall0 = pos0 = None
    max_lag = 0.0
    seen_playing = False
    last_prog = 0.0
    stopped_since = None          # Spotify sometimes reports a pause for a moment right after starting a song
    resumed = False
    start_kicks = 0               # our song is loaded but sits paused (the play press didn't take): press play

    # The capture runs for the whole job but is only read during a take: audio queued between songs is stale, and
    # an overflow that happened while nobody was reading says nothing about this take.
    if hasattr(capture, "reset"):
        capture.reset()
    t_play = clock()
    player.play(uri)
    next_poll = t_play

    def feed(x, idx):
        nonlocal fed, zero_run, max_zero_run
        lo, hi = max(idx, a0), min(idx + len(x), a1)
        if hi <= lo:
            return
        seg = x[lo - idx:hi - idx].astype(np.float64)
        if s.gain != 1.0:
            seg *= s.gain
        # digital-silence runs (exact zeros on all channels)
        z = ~np.any(seg != 0.0, axis=1)
        if z.all():
            zero_run += len(z)
        else:
            nz = np.flatnonzero(~z)
            zero_run += int(nz[0])
            max_zero_run = max(max_zero_run, zero_run)
            zero_run = len(z) - 1 - int(nz[-1])
        max_zero_run = max(max_zero_run, zero_run)
        an.process(seg.T)
        fed += hi - lo

    try:
        while True:
            item = capture.read(timeout=0.05)
            now = clock()
            if item is not None:
                x, idx, status = item
                if status & OVERFLOW:
                    raise CaptureRejected("dropout: capture buffer overflow")
                if a0 is None:
                    pending.append((x, idx))
                    pending_n += len(x)
                    while pending and pending_n > s.pending_max_s * fs:
                        old, _ = pending.popleft()
                        pending_n -= len(old)
                else:
                    feed(x, idx)

            if now >= next_poll:
                next_poll = now + s.poll_s
                st = player.state()
                pos = capture.position()
                if st.get("type") == "ad":
                    raise CaptureRejected("ad playing")
                if st.get("uri") == uri and st.get("is_playing"):
                    seen_playing = True
                    stopped_since = None
                    prog = st["progress_ms"] / 1000.0
                    if a0 is None:
                        estimates.append(pos - prog * fs)
                        if prog >= s.trim_s * 0.6 or len(estimates) >= 4:
                            start_est = statistics.median(estimates)
                            # The player knows the length of the version actually playing; the library's duration can
                            # be a few seconds longer (relinked/remastered versions), which made the song end before
                            # the analysed window did ("stopped before the end").
                            pd = (st.get("duration_ms") or 0) / 1000.0
                            if 0.5 * dur_s <= pd <= 1.05 * dur_s and pd > 2 * s.trim_s + 5:
                                dur_s = pd
                            a0 = int(round(start_est + s.trim_s * fs))
                            a1 = int(round(start_est + (dur_s - s.trim_s) * fs))
                            for px, pidx in pending:
                                feed(px, pidx)
                            pending.clear()
                            pending_n = 0
                            wall0, pos0 = now, pos
                    else:
                        pd = (st.get("duration_ms") or 0) / 1000.0     # may only become right after the first polls
                        if 0.5 * dur_s <= pd < dur_s - 0.05 and pd > 2 * s.trim_s + 5:
                            dur_s = pd
                            a1 = max(a0 + 1, int(round(start_est + (dur_s - s.trim_s) * fs)))
                        last_prog = prog
                        lag = (now - wall0) - (pos - pos0) / fs
                        max_lag = max(max_lag, lag)
                        if lag > s.max_capture_lag_s:
                            raise CaptureRejected(f"dropout: capture {lag:.2f} s behind wall clock (missing audio)")
                        drift = prog - (pos - start_est) / fs
                        if drift0 is None:
                            drift0 = drift
                        max_drift = max(max_drift, abs(drift - drift0))
                        if abs(drift - drift0) > s.max_drift_s:
                            raise CaptureRejected(f"dropout: playback drifted {drift - drift0:+.2f} s from capture (buffering?)")
                elif seen_playing and (a1 is None or capture.position() < a1):
                    what = "changed to another track" if st.get("uri") not in (None, uri) else "stopped"
                    if what == "stopped":
                        if stopped_since is None:
                            stopped_since = now
                        if now - stopped_since < s.stop_grace_s:
                            continue
                        if not resumed and hasattr(player, "resume") and fed < 30 * fs:
                            # Paused early in the song: resume once and start this take over cleanly.
                            resumed = True
                            player.resume()
                            an = StreamingAnalyzer(fs, C)
                            estimates.clear()
                            start_est = a0 = a1 = None
                            pending.clear()
                            pending_n = fed = zero_run = max_zero_run = 0
                            drift0, max_drift, wall0, pos0, max_lag = None, 0.0, None, None, 0.0
                            seen_playing, stopped_since, last_prog = False, None, 0.0
                            dur_s = duration_ms / 1000.0
                            t_play = now
                            continue
                    raise CaptureRejected(f"interrupted: playback {what} before the end (at {last_prog:.1f} s of "
                                          f"{dur_s:.1f} s; player says {(st.get('duration_ms') or 0) / 1000:.1f} s, "
                                          f"status {'playing' if st.get('is_playing') else 'not playing'}, "
                                          f"now {st.get('title', '?')!r})")
                elif (not seen_playing and st.get("uri") == uri and not st.get("is_playing") and start_kicks < 2
                      and now - t_play > 4.0 * (start_kicks + 1) and hasattr(player, "resume")):
                    start_kicks += 1
                    player.resume()
                elif not seen_playing and now - t_play > s.start_timeout_s:
                    raise CaptureRejected("playback did not start")

            if a1 is not None and fed >= a1 - a0:
                break
            if now - t_play > dur_s + s.start_timeout_s + 10:
                raise CaptureRejected("timeout waiting for the end of the track")
            if max_zero_run > s.max_zero_run_s * fs:
                raise CaptureRejected(f"dropout: {max_zero_run / fs:.1f} s of digital silence inside the track")
    finally:
        try:
            player.pause()
        except Exception:
            pass
        pending.clear()

    quality = {"trim_s": s.trim_s, "analyzed_s": round(fed / fs, 3), "gain_db": round(20 * math.log10(s.gain), 4),
               "max_drift_s": round(max_drift, 3), "max_capture_lag_s": round(max_lag, 3),
               "max_zero_run_s": round(max_zero_run / fs, 3), "start_estimates": len(estimates),
               "sample_rate": fs}
    src = {"kind": "playback", **{k: v for k, v in source_meta.items() if v not in (None, "")}, "playback_quality": quality}
    return TakeResult(an.stats(src), quality)


# ---------------------------------------------------------------- local test player (for the loopback agreement test)
class LocalFilePlayer:
    """Plays a WAV file to the default WASAPI output at gain 2**-attenuation_pow2, exposing the same state()
    shape as the Spotify player. Used to test the capture path end to end without Spotify.

    A power-of-two gain is exact in floating point, so multiplying the capture by 2**k restores the samples
    bit-exactly if the Windows mix path is transparent (no effects, no volume applied to loopback)."""

    def __init__(self, path, attenuation_pow2: int = 8, uri: str = "local:test"):
        import pyaudiowpatch as pa
        import soundfile as sf
        self.pa = pa
        self.p = pa.PyAudio()
        self.sf = sf.SoundFile(str(path))   # streamed from disk block by block
        self.uri = uri
        self.gain = 2.0 ** -attenuation_pow2
        wasapi = self.p.get_host_api_info_by_type(pa.paWASAPI)
        self.dev = self.p.get_device_info_by_index(wasapi["defaultOutputDevice"])
        self.t0 = None
        self.done = False
        self.stream = None
        self.frames_played = 0

    def _cb(self, in_data, frame_count, time_info, status):
        x = self.sf.read(frame_count, dtype="float32", always_2d=True)
        n = len(x)
        self.frames_played += n
        if n < frame_count:
            x = np.vstack([x, np.zeros((frame_count - n, x.shape[1]), np.float32)])
            self.done = True
        return ((x * np.float32(self.gain)).tobytes(), self.pa.paComplete if self.done else self.pa.paContinue)

    def play(self, uri):
        self.stream = self.p.open(format=self.pa.paFloat32, channels=self.sf.channels, rate=self.sf.samplerate,
                                  output=True, output_device_index=self.dev["index"], frames_per_buffer=512,
                                  stream_callback=self._cb)
        self.t0 = time.monotonic()
        self.stream.start_stream()

    def state(self):
        if self.t0 is None:
            return {"uri": None, "is_playing": False}
        playing = self.stream is not None and self.stream.is_active()
        return {"uri": self.uri, "is_playing": playing, "type": "track",
                "progress_ms": int((time.monotonic() - self.t0) * 1000), "duration_ms": int(self.sf.frames / self.sf.samplerate * 1000)}

    def pause(self):
        if self.stream is not None:
            self.stream.stop_stream()
            self.stream.close()
            self.stream = None

    def close(self):
        self.pause()
        self.sf.close()
        self.p.terminate()


def local_audio_level(capture: WasapiLoopback, seconds: float = 2.0) -> float:
    """Peak level on the loopback over a short window (0 = nothing is playing on this PC)."""
    capture.start()
    try:
        capture.reset()
        peak, t_end = 0.0, time.monotonic() + seconds
        while time.monotonic() < t_end:
            it = capture.read(0.1)
            if it is not None:
                peak = max(peak, float(np.abs(it[0]).max()))
        return peak
    finally:
        capture.stop()


# ---------------------------------------------------------------- calibration
def calibrate(capture: WasapiLoopback, amplitude_pow2: int = 10, tones=(100.0, 1000.0, 10000.0), tone_s: float = 0.6,
              gap_s: float = 0.2) -> dict:
    """Plays three short tones (default -60 dBFS, inaudible; power-of-two level so it is exact) on the default output while capturing its loopback.
    Measures the capture chain's gain per tone. A spread between tones means an audio 'enhancement'
    (EQ/APO such as Nahimic or Waves) is coloring the output. Returns gain correction and diagnostics."""
    import pyaudiowpatch as pa
    fs = capture.sample_rate
    amp = 2.0 ** -amplitude_pow2
    n_t, n_g = int(tone_s * fs), int(gap_s * fs)
    fade = int(0.02 * fs)
    env = np.ones(n_t)
    env[:fade] = np.linspace(0, 1, fade)
    env[-fade:] = np.linspace(1, 0, fade)
    segs = [np.zeros(n_g)]
    for f in tones:
        segs += [amp * env * np.sin(2 * np.pi * f * np.arange(n_t) / fs), np.zeros(n_g)]
    sig = np.concatenate(segs).astype(np.float32)
    stereo = np.repeat(sig[:, None], 2, axis=1)

    p = capture.p
    wasapi = p.get_host_api_info_by_type(pa.paWASAPI)
    out_dev = p.get_device_info_by_index(wasapi["defaultOutputDevice"])
    got = []
    capture.start()
    try:
        time.sleep(0.2)
        while capture.read(0.01) is not None:
            pass
        st = p.open(format=pa.paFloat32, channels=2, rate=fs, output=True, output_device_index=out_dev["index"])
        st.write(stereo.tobytes())
        time.sleep(0.3)
        st.stop_stream(); st.close()
        # Collect for a bounded time: waiting for the queue to go quiet hung forever when something else (e.g.
        # Spotify left playing by a killed run) kept the loopback busy.
        t_end = time.monotonic() + 1.5
        while time.monotonic() < t_end:
            item = capture.read(0.3)
            if item is None:
                break
            got.append(item[0][:, 0].astype(np.float64))
    finally:
        capture.stop()
    y = np.concatenate(got) if got else np.zeros(0)
    if len(y) < len(sig):
        return {"ok": False, "error": "captured too little audio (is the default output device the one being captured?)"}
    # align by cross-correlation of envelopes (coarse), then measure each tone's RMS in its steady middle
    from scipy.signal import correlate
    corr = correlate(np.abs(y), np.abs(sig.astype(np.float64)), mode="valid", method="fft")
    off = int(np.argmax(corr))
    res = []
    for i, f in enumerate(tones):
        a = off + n_g + i * (n_t + n_g) + fade * 3
        b = a + n_t - fade * 6
        seg = y[a:b]
        ref = sig[n_g + i * (n_t + n_g) + fade * 3: n_g + i * (n_t + n_g) + n_t - fade * 3].astype(np.float64)
        g = 10 * math.log10(max(np.mean(seg ** 2), 1e-30) / np.mean(ref ** 2))
        res.append(round(g, 3))
    # residual: what remains after removing the best-fit scaled reference -> other sounds or processing
    ref_full = sig.astype(np.float64)
    seg = y[off:off + len(ref_full)]
    k = float(np.dot(seg, ref_full) / np.dot(ref_full, ref_full))
    resid = seg - k * ref_full
    resid_db = 10 * math.log10(max(np.mean(resid ** 2), 1e-30) / np.mean(ref_full ** 2))
    spread = max(res) - min(res)
    mean_gain = sum(res) / len(res)
    return {"ok": spread <= 0.2 and abs(mean_gain) < 20, "tone_gains_db": dict(zip([str(int(t)) for t in tones], res)),
            "spread_db": round(spread, 3), "gain_db": round(mean_gain, 3),
            "correction_linear": 10 ** (-mean_gain / 20), "residual_db": round(resid_db, 1),
            "device": capture.device_name, "sample_rate": fs}
