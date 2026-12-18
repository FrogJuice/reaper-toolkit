"""Resumable analysis job and profile builds.

The job walks the approved picks round-robin across families (so a run cut short still covers every family
evenly), skips anything already in the stats cache, and saves its state after every track. Kill it at any
point and rerun: it continues where it stopped. Failed takes are retried on later runs (up to 3 attempts).
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

from .builder import (StatsCache, build_profile, cache_key_for_file, cache_key_for_spotify, coverage_report,
                      ERAS, RELIABLE_MIN_TRACKS, era_coverage, era_of, save_profile)
from .config import Paths, write_json_atomic
from .loopback import CaptureRejected, CaptureSettings, capture_track
from .sources import analyze_local

MAX_ATTEMPTS = 3


def load_json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def round_robin(approved: list[dict]) -> list[dict]:
    fams = {}
    for a in approved:
        fams.setdefault(a["family"], []).append(a)
    out, i = [], 0
    while any(i < len(v) for v in fams.values()):
        for f in sorted(fams):
            if i < len(fams[f]):
                out.append(fams[f][i])
        i += 1
    return out


def meta_of(a: dict) -> dict:
    return {"id": a["uri"], "title": a.get("title"), "artist": a.get("artist"), "isrc": a.get("isrc"),
            "year": a.get("year")}


def run_job(paths: Paths, approved: list[dict], local_files: dict, player=None, capture=None,
            settings: CaptureSettings | None = None, until: float | None = None, log=print, clock=time.monotonic,
            max_consecutive_failures: int | None = None, stop_file: Path | None = None, order=None) -> dict:
    """Returns a summary {analyzed, cached, failed, skipped_no_source, stopped_early}."""
    cache = StatsCache(paths.cache)
    state_path = paths.library / "job_state.json"
    state = load_json(state_path, {"format": "tk.profile_job", "version": 1, "tracks": {}})
    summary = {"analyzed": 0, "cached": 0, "failed": 0, "skipped_no_source": 0, "gave_up": 0, "stopped_early": False,
               "breaker": False, "stop_file": False, "busy": False}
    consecutive = 0
    try:
        for a in (order or round_robin)(approved):
            if stop_file is not None and stop_file.exists():
                summary["stopped_early"] = summary["stop_file"] = True
                log(f"Found {stop_file}; stopping. Rerun to continue.")
                break
            key = cache_key_for_spotify(a["uri"])
            rec = state["tracks"].setdefault(a["uri"], {"attempts": 0, "status": "pending"})
            if cache.has(key):
                rec["status"] = "done"
                summary["cached"] += 1
                continue
            if rec["attempts"] >= MAX_ATTEMPTS and rec["status"] == "failed":
                summary["gave_up"] += 1
                continue
            if until is not None and time.time() >= until:
                summary["stopped_early"] = True
                log("Reached the --until time; stopping. Rerun to continue.")
                break
            label = f"[fam {a['family']}] {a.get('artist')} - {a.get('title')}"
            try:
                if a["uri"] in local_files:
                    log(f"{label}: analyzing local file")
                    stats = analyze_local(Path(local_files[a["uri"]]), meta_of(a))
                elif player is not None and capture is not None:
                    if getattr(player, "is_busy", None) and player.is_busy():
                        summary["busy"] = summary["stopped_early"] = True
                        log("Spotify is already playing (you're listening?): not taking over; stopping this pass")
                        break
                    log(f"{label}: playback capture ({a['duration_ms'] / 1000:.0f} s)")
                    rec["attempts"] += 1
                    stats = capture_track(a["uri"], a["duration_ms"], player, capture, meta_of(a),
                                          settings or CaptureSettings(), clock=clock).stats
                else:
                    summary["skipped_no_source"] += 1
                    rec["status"] = "no_source"
                    continue
                cache.put(key, stats)
                rec.update(status="done", reason=None)
                summary["analyzed"] += 1
                consecutive = 0
            except CaptureRejected as e:
                rec.update(status="failed", reason=e.reason)
                if not e.retryable:
                    rec["attempts"] = MAX_ATTEMPTS
                summary["failed"] += 1
                log(f"{label}: SKIPPED ({e.reason})")
                consecutive += 1
                if max_consecutive_failures and consecutive >= max_consecutive_failures:
                    # Something general is wrong (Spotify closed/logged out, someone else playing): don't burn
                    # through the list; give these tracks their attempt back and let the caller wait and retry.
                    rec["attempts"] = max(0, rec["attempts"] - 1)
                    summary["breaker"] = summary["stopped_early"] = True
                    log(f"{consecutive} failures in a row: stopping this pass")
                    break
            finally:
                write_json_atomic(state_path, state)
    except KeyboardInterrupt:
        summary["stopped_early"] = True
        log("Interrupted; state saved. Rerun to continue.")
    finally:
        write_json_atomic(state_path, state)
    return summary


def build_family_profiles(paths: Paths, picks: list[dict], names: dict[int, str], write=True):
    """Family profiles from every analysed pick (approved, extended and era picks), plus an era profile for each
    family and mastering era with at least 15 analysed songs. Returns (profiles, coverage rows, written, era table);
    profiles maps family id -> all-era profile and (family id, era id) -> era profile."""
    cache = StatsCache(paths.cache)
    fam_entries, planned, written = {}, {}, []
    era_entries, era_planned, seen = {}, {}, set()
    for a in picks:
        if a["uri"] in seen:
            continue
        seen.add(a["uri"])
        fid = a["family"]
        planned[fid] = planned.get(fid, 0) + 1
        e = cache.get(cache_key_for_spotify(a["uri"]))
        era = era_of(a.get("year") or (e or {}).get("stats", {}).get("source", {}).get("year"))
        if era:
            era_planned.setdefault(fid, {})[era["id"]] = era_planned.get(fid, {}).get(era["id"], 0) + 1
        if e:
            fam_entries.setdefault(fid, []).append(e)
            if era:
                era_entries.setdefault((fid, era["id"]), []).append(e)
    profiles = {}
    for fid, es in sorted(fam_entries.items()):
        prof = build_profile(es, f"Family {fid} - {names[fid]}", "family", family_id=fid,
                             description=f"Built from {len(es)} liked tracks in family {fid}, all release years.")
        profiles[fid] = prof
        if write:
            written.append(save_profile(prof, paths.profiles))
    for era in ERAS:
        for fid in sorted(names):
            es = era_entries.get((fid, era["id"]), [])
            if len(es) < RELIABLE_MIN_TRACKS:
                continue   # too few songs from this era for a trustworthy target
            prof = build_profile(es, f"Family {fid} - {names[fid]} ({era['label']})", "family", family_id=fid,
                                 description=f"Built from {len(es)} liked tracks in family {fid} released {era['label']}.",
                                 era=era)
            profiles[(fid, era["id"])] = prof
            if write:
                written.append(save_profile(prof, paths.profiles))
    counts = {fid: {} for fid in names}
    for (fid, eid), es in era_entries.items():
        counts[fid][eid] = len(es)
    return profiles, coverage_report(fam_entries, names, planned), written, era_coverage(counts, names, era_planned)


def build_oneoff(paths: Paths, name: str, files=(), track_entries=(), write=True):
    """One-off profile from specific files (analyzed now, cached by file identity) and/or already-analyzed
    tracks (cache entries). kind = single for one source, else set."""
    cache = StatsCache(paths.cache)
    entries = list(track_entries)
    for f in files:
        key = cache_key_for_file(f)
        e = cache.get(key)
        if e is None:
            e = cache.put(key, analyze_local(Path(f), {"id": key, "title": Path(f).stem}))
        entries.append(e)
    prof = build_profile(entries, name, "single" if len(entries) == 1 else "set")
    return prof, (save_profile(prof, paths.profiles) if write else None)


def parse_until(hhmm: str | None) -> float | None:
    """'07:30' -> next occurrence as a unix time."""
    if not hhmm:
        return None
    h, m = map(int, hhmm.split(":"))
    now = datetime.now()
    t = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if t <= now:
        t = datetime.fromtimestamp(t.timestamp() + 86400)
    return t.timestamp()
