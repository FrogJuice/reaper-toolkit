"""Analysis sources for the profile builder: owned local files (preferred) and matching them to liked tracks."""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from ..analysis import analyze_file

AUDIO_EXT = {".wav", ".flac", ".aif", ".aiff", ".ogg", ".mp3"}   # what libsndfile (via soundfile) can decode


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\s*[\(\[](feat|ft|with)\.?[^\)\]]*[\)\]]", "", s)
    s = re.sub(r"\s+-\s+(\d{4} )?remaster(ed)?.*$", "", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def read_tags(path: Path) -> dict:
    """ISRC / artist / title from the file's tags (mutagen), falling back to an 'Artist - Title' filename."""
    out = {}
    try:
        import mutagen
        m = mutagen.File(str(path), easy=True)
        if m is not None and m.tags is not None:
            for k in ("isrc", "artist", "title"):
                v = m.tags.get(k)
                if v:
                    out[k] = v[0] if isinstance(v, list) else str(v)
    except Exception:
        pass
    if "title" not in out:
        stem = path.stem
        if " - " in stem:
            a, t = stem.split(" - ", 1)
            out.setdefault("artist", re.sub(r"^\d+\.?\s*", "", a))
            out["title"] = t
    return out


def scan_music(dirs) -> list[dict]:
    files = []
    for d in dirs:
        for p in sorted(Path(d).rglob("*")):
            if p.suffix.lower() in AUDIO_EXT and p.is_file():
                files.append({"path": p, **read_tags(p)})
    return files


def match_local_files(tracks, files) -> dict[str, Path]:
    """track uri -> local file. ISRC match first, then normalized artist+title."""
    by_isrc = {f["isrc"].upper(): f["path"] for f in files if f.get("isrc")}
    by_name = {}
    for f in files:
        if f.get("title") and f.get("artist"):
            by_name.setdefault(_norm(f["artist"]) + "|" + _norm(f["title"]), f["path"])
    out = {}
    for t in tracks:
        if t.isrc and t.isrc.upper() in by_isrc:
            out[t.uri] = by_isrc[t.isrc.upper()]
            continue
        for a in t.artists:
            p = by_name.get(_norm(a) + "|" + _norm(t.title))
            if p:
                out[t.uri] = p
                break
    return out


def analyze_local(path: Path, meta: dict | None = None) -> dict:
    """Streams the file from disk through the analysis core. Stats only; nothing is written."""
    src = {"kind": "file", "path": str(path)}
    for k, v in (meta or {}).items():
        if v not in (None, ""):
            src[k] = v
    return analyze_file(str(path), source=src)
