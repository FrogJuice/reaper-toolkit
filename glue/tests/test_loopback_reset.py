"""An overflow while nobody reads (between songs) must not fail later takes (2026-11-22 marathon: 62 songs lost)."""
import queue

import numpy as np

from tk_glue.profiles.loopback import OVERFLOW, WasapiLoopback


def _cap(maxsize=4):
    c = WasapiLoopback.__new__(WasapiLoopback)   # no audio device needed
    import threading
    c.q, c._pos, c._lock, c.overflowed, c.dev_channels, c.channels = queue.Queue(maxsize=maxsize), 0, threading.Lock(), False, 2, 2
    c._pa_mod = type("pa", (), {"paContinue": 0})
    return c


def _push(c, n):
    for _ in range(n):
        c._cb(np.zeros((16, 2), np.float32).tobytes(), 16, None, 0)


def test_overflow_is_reported_once_then_cleared():
    c = _cap()
    _push(c, 6)                       # 2 blocks dropped
    assert c.overflowed
    assert c.read(0.01)[2] & OVERFLOW
    assert not c.read(0.01)[2] & OVERFLOW


def test_reset_drops_stale_audio_and_clears_overflow():
    c = _cap()
    _push(c, 10)
    assert c.reset() == 4 and not c.overflowed and c.read(0.01) is None
    _push(c, 2)
    assert all(not c.read(0.01)[2] & OVERFLOW for _ in range(2))
    assert c.position() == 12 * 16   # sample clock keeps counting dropped blocks (gap detection still works)


def test_run_job_does_not_take_over_a_busy_spotify(tmp_path):
    from tk_glue.profiles.config import Paths
    from tk_glue.profiles.runner import run_job

    class Busy:
        def is_busy(self):
            return True

    paths = Paths(tmp_path / "p", tmp_path / "l").ensure()
    picks = [{"family": 1, "uri": "spotify:track:x", "artist": "a", "title": "t", "duration_ms": 60000}]
    s = run_job(paths, picks, {}, Busy(), object(), log=lambda *_: None)
    assert s["busy"] and s["stopped_early"] and s["failed"] == 0
    import json
    st = json.loads((paths.library / "job_state.json").read_text())
    assert st["tracks"]["spotify:track:x"]["attempts"] == 0


def test_take_uses_the_players_duration_when_the_library_is_longer():
    """Library says 60 s, Spotify plays a 57 s version: the take must finish, not report 'stopped before the end'."""
    from tk_glue.profiles.loopback import CaptureSettings, capture_track
    fs, blk = 8000, 400
    real_s = 57.0
    clock = {"t": 0.0}

    class Cap:
        sample_rate, channels = fs, 2
        def __init__(self): self.pos = 0
        def position(self): return self.pos
        def read(self, timeout):
            clock["t"] += blk / fs
            x = (0.1 * np.random.default_rng(self.pos).standard_normal((blk, 2))).astype(np.float32)
            i = self.pos; self.pos += blk
            return x, i, 0

    class Player:
        def play(self, uri): self.t0 = clock["t"]
        def pause(self): pass
        def state(self):
            prog = clock["t"] - self.t0
            playing = prog < real_s
            return {"uri": "u" if playing else None, "is_playing": playing, "type": "track",
                    "progress_ms": int(prog * 1000), "duration_ms": int(real_s * 1000)}

    r = capture_track("u", 60000, Player(), Cap(), {"id": "u"}, CaptureSettings(poll_s=0.25), clock=lambda: clock["t"])
    assert abs(r.quality["analyzed_s"] - (real_s - 4)) < 0.5


def test_take_resumes_once_when_spotify_pauses_right_after_starting():
    """Port Noir case: playing, then 'paused' 0.5 s in. The take resumes it and starts over instead of failing."""
    from tk_glue.profiles.loopback import CaptureSettings, capture_track
    fs, blk, real_s = 8000, 400, 40.0
    clock = {"t": 0.0}

    class Cap:
        sample_rate, channels = fs, 2
        def __init__(self): self.pos = 0
        def position(self): return self.pos
        def read(self, timeout):
            clock["t"] += blk / fs
            x = (0.1 * np.random.default_rng(self.pos).standard_normal((blk, 2))).astype(np.float32)
            i = self.pos; self.pos += blk
            return x, i, 0

    class Player:
        resumes = 0
        def play(self, uri): self.t0, self.paused_at, self.offset = clock["t"], None, 0.0
        def pause(self): pass
        def resume(self):
            Player.resumes += 1
            self.offset += clock["t"] - self.paused_at   # progress continues from where it paused
            self.paused_at = None
        def state(self):
            prog = clock["t"] - self.t0 - self.offset
            if Player.resumes == 0 and prog >= 0.5 and self.paused_at is None:
                self.paused_at = clock["t"]
            if self.paused_at is not None:
                return {"uri": "u", "is_playing": False, "type": "track", "progress_ms": 500, "duration_ms": int(real_s * 1000)}
            return {"uri": "u" if prog < real_s else None, "is_playing": prog < real_s, "type": "track",
                    "progress_ms": int(prog * 1000), "duration_ms": int(real_s * 1000)}

    r = capture_track("u", int(real_s * 1000), Player(), Cap(), {"id": "u"}, CaptureSettings(), clock=lambda: clock["t"])
    assert Player.resumes == 1 and abs(r.quality["analyzed_s"] - (real_s - 4)) < 0.5


def test_take_presses_play_when_the_song_loads_paused():
    """Limerent Death case: the right song is loaded but stays paused at 0.2 s. The take presses play."""
    from tk_glue.profiles.loopback import CaptureSettings, capture_track
    fs, blk, real_s = 8000, 400, 30.0
    clock = {"t": 0.0}

    class Cap:
        sample_rate, channels = fs, 2
        def __init__(self): self.pos = 0
        def position(self): return self.pos
        def read(self, timeout):
            clock["t"] += blk / fs
            x = (0.1 * np.random.default_rng(self.pos).standard_normal((blk, 2))).astype(np.float32)
            i = self.pos; self.pos += blk
            return x, i, 0

    class Player:
        def play(self, uri): self.t0 = None
        def pause(self): pass
        def resume(self): self.t0 = clock["t"]
        def state(self):
            if self.t0 is None:
                return {"uri": "u", "is_playing": False, "type": "track", "progress_ms": 223, "duration_ms": int(real_s * 1000)}
            prog = clock["t"] - self.t0
            return {"uri": "u" if prog < real_s else None, "is_playing": prog < real_s, "type": "track",
                    "progress_ms": int(prog * 1000), "duration_ms": int(real_s * 1000)}

    r = capture_track("u", int(real_s * 1000), Player(), Cap(), {"id": "u"}, CaptureSettings(), clock=lambda: clock["t"])
    assert abs(r.quality["analyzed_s"] - (real_s - 4)) < 0.5
