"""Spotify playback without a Client ID: the Spotify desktop app driven through Windows' media controls (SMTC).

- play(uri):  opens the spotify:track: link (Spotify navigates to the song), then presses that song's own row button
              ("Play <title> by <artists>") through Windows UI Automation. Measured: opening the link alone does NOT
              reliably start the song (Spotify often just resumes what was loaded).
- state():    reads Spotify's media session: title/artist (matched against the liked-songs entry to decide whether
              OUR track is playing), playing/paused, and position. Spotify updates the position every 1-2 s with
              an exact timestamp, so it is extrapolated between updates.
- pause():    the media session's pause.
Same interface as spotify_api.SpotifyPlayer, so capture_track() works unchanged. Audio is only ever captured to
RAM by the loopback analyzer (never written, never downloaded) - this module doesn't touch audio at all.

Limits (no Web API): Spotify's own volume can't be set or read live, only from its prefs file, which Spotify may
write late; shuffle/repeat don't matter because single tracks are played and paused at the end.
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import os
import re
import subprocess
import unicodedata
from pathlib import Path

PLAY_ROW_PS1 = Path(__file__).resolve().parents[3] / "scripts" / "lib" / "spotify-play-row.ps1"
VOLUME_PS1 = Path(__file__).resolve().parents[3] / "scripts" / "lib" / "spotify-volume.ps1"

PLAYING, PAUSED = 4, 5   # GlobalSystemMediaTransportControlsSessionPlaybackStatus


def _norm(s: str) -> str:
    # Drop accents but keep every script's letters (an ASCII-only filter turned Japanese titles into "" -> never matched)
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).casefold()
    s = re.sub(r"\(.*?\)|\[.*?\]|\s-\s.*$", " ", s)        # (feat. x), [remastered], " - Live"
    s = re.sub(r"\bfeat\.?\b.*$|\bft\.?\b.*$", " ", s)
    return re.sub(r"[\W_]+", " ", s).strip()


def same_track(want_title: str, want_artists: str, title: str, artist: str) -> bool:
    """Spotify's media title may add/drop '(feat. ...)' etc.; its artist field is all artists or the first."""
    t1, t2 = _norm(want_title), _norm(title)
    if not t1 or not t2 or not (t1 == t2 or t1.startswith(t2) or t2.startswith(t1)):
        return False
    wa = {_norm(x) for x in re.split(r",|&|;", want_artists or "") if _norm(x)}
    ga = {_norm(x) for x in re.split(r",|&|;", artist or "") if _norm(x)}
    return not wa or not ga or bool(wa & ga) or any(a in _norm(artist) for a in wa)


class SmtcPlayer:
    def __init__(self, meta_by_uri: dict[str, tuple[str, str]], app_prefix: str = "spotify"):
        """meta_by_uri: spotify:track:ID -> (title, artists) from the liked-songs CSV."""
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as M
        self._M = M
        self.meta = meta_by_uri
        self.app_prefix = app_prefix.lower()
        self.loop = asyncio.new_event_loop()
        self.mgr = self.loop.run_until_complete(M.request_async())
        self.current: str | None = None
        self.last_press = ""

    def _session(self):
        for s in self.mgr.get_sessions():
            if s.source_app_user_model_id.lower().startswith(self.app_prefix):
                return s
        return None

    def raw(self) -> dict | None:
        s = self._session()
        if s is None:
            return None
        info = s.get_playback_info()
        props = self.loop.run_until_complete(s.try_get_media_properties_async())
        tl = s.get_timeline_properties()
        status = int(info.playback_status)
        pos = tl.position.total_seconds()
        if status == PLAYING and tl.last_updated_time.year > 2000:
            age = (_dt.datetime.now(_dt.timezone.utc) - tl.last_updated_time).total_seconds()
            if 0 <= age < 30:
                pos += age
        end = tl.end_time.total_seconds()
        if end > 0:
            pos = min(pos, end)
        return {"title": props.title or "", "artist": props.artist or "", "status": status,
                "position_s": pos, "end_s": end, "app": s.source_app_user_model_id}

    # ------------------------------------------------------------ player interface used by capture_track
    def play(self, uri: str):
        if not uri.startswith("spotify:track:"):
            raise ValueError(f"not a Spotify track URI: {uri}")
        self.current = uri
        title = self.meta.get(uri, ("", ""))[0]
        for attempt in range(2):
            os.startfile(uri)   # Spotify navigates to the song
            r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PLAY_ROW_PS1),
                                "-Title", title], capture_output=True, text=True, timeout=30,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.last_press = r.stdout.strip()
            if r.returncode == 0:
                return
        # Not found: capture_track will report "playback did not start" and the job retries this track later.

    def state(self) -> dict:
        r = self.raw()
        if r is None:
            return {"uri": None, "is_playing": False}
        uri = None
        if self.current:
            title, artists = self.meta.get(self.current, ("", ""))
            uri = self.current if same_track(title, artists, r["title"], r["artist"]) else f"other:{r['title']}"
        # Free-tier ads publish "Advertisement"/"Spotify" as the title. (An empty title also appears for a moment while
        # Spotify switches tracks, so it is NOT treated as an ad: it simply isn't our track yet.)
        typ = "ad" if r["status"] == PLAYING and r["title"].lower() in ("advertisement", "spotify") else "track"
        return {"uri": uri, "is_playing": r["status"] == PLAYING, "progress_ms": int(r["position_s"] * 1000),
                "duration_ms": int(r["end_s"] * 1000), "type": typ, "title": r["title"], "artist": r["artist"]}

    def resume(self) -> None:
        """Resume the current song where it is (after Spotify paused it by itself right after starting)."""
        sess = self._session()
        if sess is not None:
            self.loop.run_until_complete(sess.try_play_async())

    def is_busy(self) -> bool:
        """True if Spotify is already playing before a take starts. Every take ends paused, so this means the user is
        listening (here or, through Spotify Connect, on another device): don't take playback away from them."""
        r = self.raw()
        return bool(r) and r["status"] == PLAYING

    def pause(self, confirm_s: float = 3.0) -> bool:
        """Pause and confirm (Spotify updates its media status a moment later); retry once. True = paused."""
        import time
        for _ in range(2):
            s = self._session()
            if s is None or int(s.get_playback_info().playback_status) != PLAYING:
                return True
            self.loop.run_until_complete(s.try_pause_async())
            t0 = time.monotonic()
            while time.monotonic() - t0 < confirm_s / 2:
                time.sleep(0.1)
                if int(s.get_playback_info().playback_status) != PLAYING:
                    return True
        return False

    def live_volume(self) -> float | None:
        """Spotify's volume slider (0..1) read live through UI Automation; None if it can't be read."""
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(VOLUME_PS1)],
                               capture_output=True, text=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return float(r.stdout.strip())
        except (ValueError, subprocess.SubprocessError, OSError):
            return None

    def prepare(self) -> dict:
        r = self.raw()
        if r is None:
            raise RuntimeError("Spotify isn't running (no Spotify media session): open the Spotify app on this PC")
        return {"device": "Spotify app via Windows media controls", "app": r["app"], "now": f"{r['artist']} - {r['title']}",
                "status": {PLAYING: "playing", PAUSED: "paused"}.get(r["status"], r["status"])}
