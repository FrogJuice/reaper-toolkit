"""Stats cache (no audio) and profile building (tk.profile v1).

Determinism: build_profile() is a pure function of the cache entries it is given. Entries are sorted by
key, numbers are rounded to fixed decimals, and 'created' is the newest 'analyzed_at' among the inputs
(not the wall clock), so rebuilding from the same cache yields byte-identical JSON.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path

from ..analysis import BAND_CENTERS
from .config import write_json_atomic

PCTS = ["p5", "p10", "p25", "p50", "p75", "p90", "p95"]
RELIABLE_MIN_TRACKS = 15

# Mastering eras. The boundaries follow changes in mastering practice, not decades: before ~2000 masters were
# mostly far quieter with more dynamics; ~2000-2014 is the "loudness war" (brickwall limiting); from ~2015 the
# streaming services normalise loudness, and masters eased off again. A family profile mixes all of them; an era
# profile only uses songs released in that era.
ERAS = [
    {"id": "classic", "label": "before 2000", "from_year": None, "to_year": 1999},
    {"id": "loudness-war", "label": "2000-2014", "from_year": 2000, "to_year": 2014},
    {"id": "streaming", "label": "2015 and later", "from_year": 2015, "to_year": None},
]


def era_of(year) -> dict | None:
    """The mastering era a release year falls in (None if the year is unknown)."""
    if not year:
        return None
    for e in ERAS:
        if (e["from_year"] is None or year >= e["from_year"]) and (e["to_year"] is None or year <= e["to_year"]):
            return e
    return None
HF_LOW_CONF_HZ = 16000.0   # playback (lossy-codec) bands above this get low confidence
PLAYBACK_HF_CONF = 0.25    # confidence multiplier for those bands, scaled by the playback share
DECIMALS = 4


def cache_key_for_spotify(uri: str) -> str:
    return "spotify-" + uri.rsplit(":", 1)[-1]


def cache_key_for_file(path) -> str:
    """Stable per file content identity: sha1 of absolute path + size + mtime (no audio hashed)."""
    p = Path(path).resolve()
    st = p.stat()
    return "file-" + hashlib.sha1(f"{p}|{st.st_size}|{int(st.st_mtime)}".encode()).hexdigest()[:16]


class StatsCache:
    """One small JSON per analyzed track: {format, key, analyzed_at, stats(tk.track_stats v1)}."""

    def __init__(self, folder: Path):
        self.dir = Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_\-]+", key):
            raise ValueError("bad cache key " + key)
        return self.dir / f"{key}.json"

    def has(self, key) -> bool:
        return self._path(key).exists()

    def get(self, key) -> dict | None:
        p = self._path(key)
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def put(self, key: str, stats: dict, analyzed_at: str | None = None) -> dict:
        entry = {"format": "tk.stats_cache_entry", "version": 1, "key": key,
                 "analyzed_at": analyzed_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "stats": stats}
        write_json_atomic(self._path(key), entry)
        return entry

    def keys(self) -> list[str]:
        return sorted(p.stem for p in self.dir.glob("*.json"))


# ---------------------------------------------------------------- aggregation helpers
def _r(x):
    return None if x is None else round(float(x), DECIMALS)


def _stat(values) -> dict:
    v = [float(x) for x in values if x is not None]
    if not v:
        return {"mean": None, "std": None, "min": None, "max": None, "n": 0}
    m = math.fsum(v) / len(v)
    sd = math.sqrt(math.fsum((x - m) ** 2 for x in v) / len(v))
    return {"mean": _r(m), "std": _r(sd), "min": _r(min(v)), "max": _r(max(v)), "n": len(v)}


def band_confidence(n_avail: int, n_total: int, track_std: float | None, center_hz: float, playback_share: float) -> float:
    """0..1 = availability share x spread term x codec term.
    spread term: 1 at <= 3 dB track-to-track std, falling linearly to 0 at 12 dB.
    codec term: above 16 kHz, 1 - (1 - 0.25) * playback_share (lossy streams may low-pass or smear there)."""
    if n_total == 0 or n_avail == 0 or track_std is None:
        return 0.0
    c = n_avail / n_total
    c *= min(1.0, max(0.0, 1.0 - (track_std - 3.0) / 9.0))
    if center_hz > HF_LOW_CONF_HZ:
        c *= 1.0 - (1.0 - PLAYBACK_HF_CONF) * playback_share
    return round(c, 3)


def build_profile(entries: list[dict], name: str, kind: str, family_id: int | None = None,
                  description: str | None = None, era: dict | None = None) -> dict:
    """entries: stats-cache entries. kind: single | set | family."""
    if not entries:
        raise ValueError("no analyzed tracks")
    entries = sorted(entries, key=lambda e: e["key"])
    stats = [e["stats"] for e in entries]
    kinds = sorted({s["source"]["kind"] for s in stats})
    src_kind = kinds[0] if len(kinds) == 1 else "mixed"
    if src_kind not in ("file", "playback", "mixed"):
        src_kind = "file"   # render/live sources count as files for profile purposes
    n = len(stats)
    playback_share = sum(1 for s in stats if s["source"]["kind"] == "playback") / n

    I = [s["loudness"]["integrated_lufs"] for s in stats]
    rel_mean, rel_tstd, within, conf, w_mean, w_std = [], [], [], [], [], []
    for b, fc in enumerate(BAND_CENTERS):
        rel = [s["spectrum"]["power_db"][b] - i for s, i in zip(stats, I)
               if s["spectrum"]["available"][b] and s["spectrum"]["power_db"][b] is not None and i is not None]
        wd = [s["spectrum"]["width"][b] for s in stats if s["spectrum"]["available"][b] and s["spectrum"]["width"][b] is not None]
        sd = [s["spectrum"]["std_db"][b] for s in stats if s["spectrum"]["available"][b] and s["spectrum"]["std_db"][b] is not None]
        rs, ws = _stat(rel), _stat(wd)
        rel_mean.append(rs["mean"]); rel_tstd.append(rs["std"])
        within.append(_r(math.fsum(sd) / len(sd)) if sd else None)
        w_mean.append(ws["mean"]); w_std.append(ws["std"])
        conf.append(band_confidence(len(rel), n, rs["std"], fc, playback_share))

    pct = {}
    for p in PCTS:
        pct[p] = _stat([s["loudness"]["short_term_percentiles"][p] - i for s, i in zip(stats, I)
                        if s["loudness"]["short_term_percentiles"][p] is not None and i is not None])

    def src(e):
        s = e["stats"]["source"]
        d = {"id": e["key"], "analysis_source": "playback" if s["kind"] == "playback" else "file",
             "integrated_lufs": _r(e["stats"]["loudness"]["integrated_lufs"])}
        for k in ("title", "artist", "isrc", "year", "path"):
            if s.get(k) not in (None, ""):
                d[k] = s[k]
        return d

    prof = {
        "format": "tk.profile", "version": 1, "name": name,
        "created": max(e["analyzed_at"] for e in entries),
        "kind": kind,
    }
    if description:
        prof["description"] = description
    if family_id is not None:
        prof["family_id"] = family_id
    if era is not None:
        prof["era"] = {k: era[k] for k in ("id", "label", "from_year", "to_year") if era.get(k) is not None}
    prof.update({
        "analysis_source": src_kind,
        "sources": [src(e) for e in entries],
        "track_count": n,
        "band_centers_hz": [_r(c) for c in BAND_CENTERS],
        "spectrum": {"rel_db_mean": rel_mean, "rel_db_track_std": rel_tstd, "rel_db_within_std": within,
                     "confidence": conf},
        "width": {"mean": w_mean, "track_std": w_std},
        "loudness": {"integrated_lufs": _stat(I),
                     "lra_lu": _stat([s["loudness"]["lra_lu"] for s in stats]),
                     "max_short_term_lufs": _stat([s["loudness"]["max_short_term_lufs"] for s in stats]),
                     "short_term_percentiles": pct},
        "dynamics": {"crest_db": _stat([s["peak"]["crest_db"] for s in stats]),
                     "plr_db": _stat([s["peak"]["plr_db"] for s in stats])},
        "true_peak_dbtp": _stat([s["peak"]["true_peak_dbtp"] for s in stats]),
    })
    if kind == "family":
        prof["reliability"] = "ok" if n >= RELIABLE_MIN_TRACKS else "low"
    return prof


def profile_bytes(prof: dict) -> bytes:
    return (json.dumps(prof, indent=1, ensure_ascii=False) + "\n").encode("utf-8")


def save_profile(prof: dict, folder: Path) -> Path:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", prof["name"]).strip("-").lower() or "profile"
    path = Path(folder) / f"{slug}.profile.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(profile_bytes(prof))
    tmp.replace(path)
    return path


def coverage_report(family_entries: dict[int, list[dict]], names: dict[int, str], planned: dict[int, int]) -> list[dict]:
    """Per family: planned picks, analyzed, by source, reliability flag."""
    rows = []
    for fid in sorted(names):
        es = family_entries.get(fid, [])
        n = len(es)
        rows.append({"family": fid, "name": names[fid], "planned": planned.get(fid, 0), "analyzed": n,
                     "file": sum(1 for e in es if e["stats"]["source"]["kind"] != "playback"),
                     "playback": sum(1 for e in es if e["stats"]["source"]["kind"] == "playback"),
                     "reliability": "none" if n == 0 else ("ok" if n >= RELIABLE_MIN_TRACKS else "low")})
    return rows


def format_coverage(rows) -> str:
    out = ["| # | Family | Planned | Analyzed | File | Playback | Reliability |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        flag = r["reliability"].upper() if r["reliability"] != "ok" else "ok"
        out.append(f"| {r['family']} | {r['name']} | {r['planned']} | {r['analyzed']} | {r['file']} | {r['playback']} | {flag} |")
    return "\n".join(out)


def era_coverage(era_counts: dict[int, dict[str, int]], names: dict[int, str], planned: dict[int, dict[str, int]]) -> str:
    """Markdown table: analysed (planned) songs per family and era; an era profile exists where analysed >= 15."""
    head = "| # | Family | " + " | ".join(e["label"] for e in ERAS) + " |"
    out = [head, "|---|---|" + "---|" * len(ERAS)]
    for fid in sorted(names):
        cells = []
        for e in ERAS:
            n, pl = era_counts.get(fid, {}).get(e["id"], 0), planned.get(fid, {}).get(e["id"], 0)
            cells.append(f"{n} of {pl}" + (" (profile)" if n >= RELIABLE_MIN_TRACKS else ""))
        out.append(f"| {fid} | {names[fid]} | " + " | ".join(cells) + " |")
    return "\n".join(out)
