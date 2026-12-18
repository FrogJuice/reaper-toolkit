"""The Python and Lua sides of the bridge must agree on the default folder, and it must not be under AppData."""
import os
import re
from pathlib import Path

from tk_glue import bridge

LUA = Path(__file__).resolve().parents[1] / "bridge" / "tk_bridge.lua"


def test_default_dir_matches_lua_and_avoids_appdata(monkeypatch):
    monkeypatch.delenv("TK_BRIDGE_DIR", raising=False)
    d = bridge.default_dir()
    m = re.search(r'DIR = \(os\.getenv\("(\w+)"\) or "\."\) \.\. "([^"]+)"', LUA.read_text(encoding="utf-8"))
    assert m, "default folder line not found in tk_bridge.lua"
    lua_dir = Path(os.environ.get(m.group(1), ".") + m.group(2))
    assert d == lua_dir
    assert "appdata" not in str(d).lower()


def test_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("TK_BRIDGE_DIR", str(tmp_path))
    assert bridge.default_dir() == tmp_path
