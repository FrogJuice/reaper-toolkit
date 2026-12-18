"""Minimal Spotify Web API client for playback control (stdlib only).

Auth: Authorization Code with PKCE (no client secret). Redirect: http://127.0.0.1:<port>/callback
(Spotify does not accept 'localhost'). Needs a Spotify developer app you own (Premium is required for
Development Mode apps since Feb 2026) and its Client ID in config.json as "spotify_client_id".
Token cache: %APPDATA%/ReaperToolkit/spotify_token.json (local only, never synced or logged).

Used endpoints: GET /me/player, PUT /me/player/{play,pause,volume,shuffle,repeat}.
This client never requests or receives audio. Spotify only plays it in its own app.
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

API = "https://api.spotify.com/v1"
AUTH = "https://accounts.spotify.com/authorize"
TOKEN = "https://accounts.spotify.com/api/token"
SCOPES = "user-read-playback-state user-modify-playback-state user-read-currently-playing"


def token_path() -> Path:
    return Path(os.environ["APPDATA"]) / "ReaperToolkit" / "spotify_token.json"


class SpotifyPlayer:
    def __init__(self, client_id: str, port: int = 8765):
        self.client_id = client_id
        self.redirect = f"http://127.0.0.1:{port}/callback"
        self.port = port
        self.tok = json.loads(token_path().read_text()) if token_path().exists() else None
        self.device_id = None

    # ------------------------------------------------------------ auth
    def login(self):
        verifier = secrets.token_urlsafe(64)[:96]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(16)
        got = {}

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                got.update({k: v[0] for k, v in q.items()})
                self.send_response(200); self.end_headers()
                self.wfile.write(b"Reaper toolkit: Spotify login done. You can close this tab.")

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", self.port), H)
        th = threading.Thread(target=srv.handle_request, daemon=True)
        th.start()
        url = AUTH + "?" + urllib.parse.urlencode({
            "client_id": self.client_id, "response_type": "code", "redirect_uri": self.redirect, "scope": SCOPES,
            "state": state, "code_challenge_method": "S256", "code_challenge": challenge})
        print("Opening Spotify login in your browser. If it does not open, visit:\n" + url)
        webbrowser.open(url)
        th.join(timeout=300)
        srv.server_close()
        if got.get("state") != state or "code" not in got:
            raise RuntimeError("Spotify login failed or timed out: " + str(got.get("error", "no code")))
        self._token_request({"grant_type": "authorization_code", "code": got["code"], "redirect_uri": self.redirect,
                             "client_id": self.client_id, "code_verifier": verifier})

    def _token_request(self, form):
        req = urllib.request.Request(TOKEN, data=urllib.parse.urlencode(form).encode(),
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=20) as r:
            t = json.loads(r.read())
        t["expires_at"] = time.time() + t.get("expires_in", 3600) - 60
        if "refresh_token" not in t and self.tok:
            t["refresh_token"] = self.tok.get("refresh_token")
        self.tok = t
        token_path().parent.mkdir(parents=True, exist_ok=True)
        token_path().write_text(json.dumps(t))

    def _access(self):
        if not self.tok:
            raise RuntimeError("not logged in to Spotify: run 'python -m tk_glue.profiles spotify-login'")
        if time.time() > self.tok["expires_at"]:
            self._token_request({"grant_type": "refresh_token", "refresh_token": self.tok["refresh_token"],
                                 "client_id": self.client_id})
        return self.tok["access_token"]

    def _call(self, method, path, params=None, body=None, retries=4):
        url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
        data = json.dumps(body).encode() if body is not None else (b"" if method == "PUT" else None)
        for attempt in range(retries):
            req = urllib.request.Request(url, data=data, method=method,
                                         headers={"Authorization": "Bearer " + self._access(),
                                                  "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=15) as r:
                    raw = r.read()
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    time.sleep(float(e.headers.get("Retry-After", "2")))
                    continue
                if e.code == 401 and attempt == 0:
                    self.tok["expires_at"] = 0
                    continue
                if e.code in (500, 502, 503) and attempt < retries - 1:
                    time.sleep(1 + attempt)
                    continue
                raise RuntimeError(f"Spotify API {method} {path}: HTTP {e.code} {e.read()[:200]!r}")
            except urllib.error.URLError:
                if attempt < retries - 1:
                    time.sleep(1 + attempt)
                    continue
                raise
        raise RuntimeError(f"Spotify API {method} {path}: too many retries")

    # ------------------------------------------------------------ player interface used by capture_track
    def raw_state(self) -> dict | None:
        return self._call("GET", "/me/player", {"additional_types": "track,episode"})

    def state(self) -> dict:
        st = self.raw_state()
        if not st:
            return {"uri": None, "is_playing": False}
        item = st.get("item") or {}
        return {"uri": item.get("uri"), "is_playing": bool(st.get("is_playing")),
                "progress_ms": st.get("progress_ms") or 0, "duration_ms": item.get("duration_ms"),
                "type": st.get("currently_playing_type"), "device": (st.get("device") or {}).get("name"),
                "volume": (st.get("device") or {}).get("volume_percent")}

    def play(self, uri: str):
        params = {"device_id": self.device_id} if self.device_id else None
        self._call("PUT", "/me/player/play", params, {"uris": [uri], "position_ms": 0})

    def pause(self):
        st = self.raw_state()
        if st and st.get("is_playing"):
            self._call("PUT", "/me/player/pause")

    def prepare(self) -> dict:
        """Volume 100, shuffle off, repeat off on the active device (the Spotify app on this PC)."""
        st = self.raw_state()
        if not st or not st.get("device"):
            raise RuntimeError("no active Spotify device: open the Spotify app on this PC and play/pause once")
        self.device_id = st["device"]["id"]
        self._call("PUT", "/me/player/volume", {"volume_percent": 100, "device_id": self.device_id})
        self._call("PUT", "/me/player/shuffle", {"state": "false", "device_id": self.device_id})
        self._call("PUT", "/me/player/repeat", {"state": "off", "device_id": self.device_id})
        st = self.raw_state()
        return {"device": st["device"]["name"], "device_type": st["device"].get("type"),
                "volume_percent": st["device"].get("volume_percent"), "shuffle": st.get("shuffle_state"),
                "repeat": st.get("repeat_state")}


def read_spotify_prefs() -> dict:
    """Reads the desktop app's prefs file(s) to verify normalization/EQ/crossfade/quality before a run.
    Key meanings are inferred from observed prefs files, not documented by Spotify."""
    root = Path(os.environ["APPDATA"]) / "Spotify" / "Users"
    out = {}
    for f in sorted(root.glob("*-user/prefs")):
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                if k.startswith("audio.") or k == "app.player.volume":
                    out[k] = v.strip().strip('"')
    return out


def check_prefs(prefs: dict) -> list[str]:
    """Problems that would change what we measure. Spotify's default when a key is absent: normalization ON."""
    probs = []
    if prefs.get("audio.normalize_v2", "true") != "false":
        probs.append("Volume normalization is ON (Settings > Playback > 'Normalize volume': turn it off)")
    if prefs.get("audio.equalizer_v2") == "true":
        probs.append("Spotify's equalizer appears to be ON (Settings > Playback > Equalizer: turn it off)")
    if prefs.get("audio.crossfade_v2") == "true":
        probs.append("Crossfade is ON (Settings > Playback > Crossfade songs: turn it off)")
    vol = prefs.get("app.player.volume")
    if vol is not None and vol.isdigit() and int(vol) < 65535:
        probs.append(f"Spotify's volume slider is at {100 * int(vol) / 65535:.0f}% (drag it to the maximum; the level "
                     "measured from playback scales with it). Spotify saves this setting with a delay: if you just "
                     "changed it, quit and reopen Spotify so the check sees it")
    q = prefs.get("audio.play_bitrate_enumeration")
    if q is not None and q.isdigit() and int(q) < 4:
        probs.append(f"Streaming quality looks below maximum (enumeration {q}); set it to the highest option")
    return probs
