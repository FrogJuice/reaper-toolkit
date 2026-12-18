"""Per-user toolkit config: %APPDATA%/ReaperToolkit/config.json (tk.config v1).

TK_CONFIG overrides the path (tests use it). The library workspace (stats cache, picks, job state) lives
where "library_dir" in the config says (default: <profiles_dir>/../library). Nothing in it holds audio.
"""
import json
import os
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
FAMILIES_FILE = REPO / "shared" / "config" / "families.v1.json"
PROFILE_SCHEMA = REPO / "shared" / "spec" / "profile.v1.schema.json"
STATS_SCHEMA = REPO / "shared" / "spec" / "track_stats.v1.schema.json"


def config_path() -> Path:
    if os.environ.get("TK_CONFIG"):
        return Path(os.environ["TK_CONFIG"])
    return Path(os.environ["APPDATA"]) / "ReaperToolkit" / "config.json"


@dataclass
class Paths:
    profiles: Path
    library: Path

    @property
    def cache(self) -> Path:
        return self.library / "stats_cache"

    def ensure(self):
        for p in (self.profiles, self.library, self.cache):
            p.mkdir(parents=True, exist_ok=True)
        return self


def load_paths() -> Paths:
    cfg = json.loads(config_path().read_text(encoding="utf-8"))
    prof = Path(cfg["profiles_dir"])
    lib = Path(cfg.get("library_dir") or (prof.parent / "library"))
    return Paths(prof, lib)


def write_json_atomic(path: Path, obj, indent=1):
    """Write JSON via a temp file + rename so an interrupted overnight run never leaves a torn file."""
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=indent, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)
