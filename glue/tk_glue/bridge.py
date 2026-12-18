"""GLUE side of the file-based REAPER bridge (glue/bridge/tk_bridge.lua). No network.

    with Bridge() as b:            # dir = $TK_BRIDGE_DIR or %USERPROFILE%/.reaper-toolkit/bridge
        b.call("list_tracks")
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path


class BridgeError(RuntimeError):
    pass


def default_dir() -> Path:
    d = os.environ.get("TK_BRIDGE_DIR")
    if d:
        return Path(d)
    # Not under AppData: packaged apps (e.g. the Claude desktop app, which may launch the MCP server) see a private
    # copy of AppData, so a bridge folder there would not be shared with REAPER. Must match tk_bridge.lua.
    return Path(os.environ.get("USERPROFILE", ".")) / ".reaper-toolkit" / "bridge"


class Bridge:
    def __init__(self, directory: str | Path | None = None, timeout: float = 120.0):
        self.dir = Path(directory) if directory else default_dir()
        self.timeout = timeout
        (self.dir / "req").mkdir(parents=True, exist_ok=True)
        (self.dir / "resp").mkdir(parents=True, exist_ok=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def ready(self) -> bool:
        return (self.dir / "bridge.ready").exists()

    def wait_ready(self, timeout: float = 60.0) -> None:
        t0 = time.time()
        while not self.ready():
            if time.time() - t0 > timeout:
                raise BridgeError(f"bridge not running (no {self.dir / 'bridge.ready'}). Run tk_bridge.lua in REAPER.")
            time.sleep(0.1)

    def call(self, cmd: str, timeout: float | None = None, **args):
        rid = f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        req = self.dir / "req" / f"{rid}.json"
        tmp = req.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"cmd": cmd, "args": args}), encoding="utf-8")
        os.replace(tmp, req)
        resp = self.dir / "resp" / f"{rid}.json"
        t0, limit = time.time(), timeout or self.timeout
        while not resp.exists():
            if time.time() - t0 > limit:
                try:
                    req.unlink()
                except FileNotFoundError:
                    pass
                raise BridgeError(f"timeout waiting for '{cmd}' ({limit:.0f} s). Is tk_bridge.lua running in REAPER?")
            time.sleep(0.02)
        for _ in range(50):
            try:
                data = json.loads(resp.read_text(encoding="utf-8"))
                break
            except (json.JSONDecodeError, PermissionError):
                time.sleep(0.02)
        resp.unlink(missing_ok=True)
        if not data.get("ok"):
            raise BridgeError(f"{cmd}: {data.get('error')}")
        return data.get("result")
