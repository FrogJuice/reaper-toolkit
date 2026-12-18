"""Profile builder CLI.

  python -m tk_glue.profiles import --csv "C:/path/Liked_Songs.csv"   # families + untagged suggestions
  python -m tk_glue.profiles picks [--accept-confident 0.9]           # writes picks_review.csv for approval
  python -m tk_glue.profiles approve                                  # applies your yes/no edits
  python -m tk_glue.profiles analyze [--music-dir D] [--playback] [--until 07:30]
  python -m tk_glue.profiles build                                    # family + era profiles, coverage report
  python -m tk_glue.profiles marathon --hours 8 --extended --eras     # unattended playback; --eras fills era profiles first
  python -m tk_glue.profiles oneoff --name "X" [--file F]... [--track spotify:track:ID]...
  python -m tk_glue.profiles agree --file owned.flac --track spotify:track:ID  # file vs loopback
  python -m tk_glue.profiles spotify-login | preflight | calibrate

Workspace: <profiles_dir>/../library (no audio, ever).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .builder import StatsCache, cache_key_for_spotify, format_coverage
from .config import load_paths, config_path, write_json_atomic
from .library import (Families, PickRules, assign_families, eligible, select_picks, knn_holdout_accuracy, label_holdout_accuracy,
                      make_all_picks, read_confirmations, read_liked_csv, read_picks_review, suggest_untagged,
                      write_picks_review, write_untagged_review)
from .runner import build_family_profiles, build_oneoff, load_json, parse_until, round_robin, run_job
from .sources import match_local_files, scan_music


def _settings(paths):
    return load_json(paths.library / "settings.json", {})


def _tracks(paths, accept=None):
    st = _settings(paths)
    if "csv" not in st:
        sys.exit("run 'import --csv PATH' first")
    tracks = read_liked_csv(st["csv"])
    fam = Families()
    conf = read_confirmations(paths.library / "untagged_review.csv", accept if accept is not None else st.get("accept_confident"))
    summary = assign_families(tracks, fam, conf)
    return tracks, fam, summary


def cmd_import(a, paths):
    st = _settings(paths)
    st["csv"] = str(Path(a.csv).resolve())
    write_json_atomic(paths.library / "settings.json", st)
    tracks, fam, summary = _tracks(paths)
    sugg = suggest_untagged(tracks)
    review = paths.library / "untagged_review.csv"
    if review.exists() and not a.overwrite_review:
        print(f"Kept your existing {review.name} (use --overwrite-review to regenerate it).")
    else:
        write_untagged_review(sugg, fam, review)
    lab_acc, lab_n = label_holdout_accuracy(tracks)
    out = {**summary, "unmapped_tags": summary["unmapped_tags"][:50],
           "untagged_suggestions": {m: sum(1 for s in sugg if s["method"] == m) for m in ("artist", "label", "knn")},
           "suggestion_accuracy_on_tagged": {"knn_5fold": round(knn_holdout_accuracy(tracks), 3),
                                             "label_leave_one_out": round(lab_acc, 3), "label_n": lab_n}}
    write_json_atomic(paths.library / "library_summary.json", out)
    print(json.dumps({k: v for k, v in out.items() if k != "unmapped_tags"}, indent=1))
    print(f"Untagged tracks with suggested families: {review}")


def cmd_picks(a, paths):
    if a.accept_confident is not None:
        st = _settings(paths); st["accept_confident"] = a.accept_confident
        write_json_atomic(paths.library / "settings.json", st)
    tracks, fam, _ = _tracks(paths, a.accept_confident)
    rejected = set(load_json(paths.library / "rejected_picks.json", []))
    allp = make_all_picks(tracks, fam, PickRules(per_family=a.per_family), rejected)
    write_picks_review(allp, paths.library / "picks_review.csv")
    lines = ["# Representative picks for approval", ""]
    for fid, r in allp.items():
        lines.append(f"## {fid}. {r['name']}: {len(r['picks'])} picks from {r['eligible']} eligible ({r['in_family']} in family)")
        lines.append("Excluded: " + (", ".join(f"{k}: {v}" for k, v in r["excluded"].items()) or "none"))
        lines.append("")
        for n, p in enumerate(r["picks"], 1):
            t = p["track"]
            lines.append(f"{n}. {', '.join(t.artists)} - {t.title} ({t.year}) [{t.features['Loudness']:.1f} dB]")
        lines.append("")
    (paths.library / "picks_review.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(l for l in lines if l.startswith("##")))
    print(f"\nReview: {paths.library / 'picks_review.csv'}  (set approved=no to drop; then run 'approve')")


def cmd_approve(a, paths):
    approved, rejected = read_picks_review(paths.library / "picks_review.csv")
    if rejected:
        prev = set(load_json(paths.library / "rejected_picks.json", []))
        write_json_atomic(paths.library / "rejected_picks.json", sorted(prev | rejected))
        print(f"{len(rejected)} picks rejected; regenerating with replacements. Review picks_review.csv again, then rerun 'approve'.")
        return cmd_picks(argparse.Namespace(accept_confident=None, per_family=a.per_family), paths)
    tracks, _, _ = _tracks(paths)
    by_uri = {t.uri: t for t in tracks}
    out = []
    for r in approved:
        t = by_uri[r["track_uri"]]
        out.append({"family": int(r["family"]), "uri": t.uri, "artist": ", ".join(t.artists), "title": t.title,
                    "year": t.year, "isrc": t.isrc, "duration_ms": t.duration_ms})
    write_json_atomic(paths.library / "approved_picks.json", out)
    print(f"Approved {len(out)} picks -> approved_picks.json")


def _player_and_capture(a, paths):
    from .loopback import CaptureSettings, WasapiLoopback, calibrate
    from .spotify_api import SpotifyPlayer, check_prefs, read_spotify_prefs
    cfg = json.loads(config_path().read_text(encoding="utf-8"))
    mode = getattr(a, "player", "auto")
    use_api = mode == "api" or (mode == "auto" and cfg.get("spotify_client_id"))
    if mode == "api" and not cfg.get("spotify_client_id"):
        sys.exit(f"Add \"spotify_client_id\" to {config_path()} (see docs/step2-spotify-setup.md), or use --player smtc")
    if use_api:
        player = SpotifyPlayer(cfg["spotify_client_id"])
    else:   # no Client ID needed: the Spotify app via Windows media controls
        from .smtc_player import SmtcPlayer
        tracks, _, _ = _tracks(paths)
        player = SmtcPlayer({t.uri: (t.title, ", ".join(t.artists)) for t in tracks})
    print("BEFORE STARTING: in the Spotify app turn OFF 'Normalize volume', OFF crossfade and the equalizer, and set\n"
          "streaming quality to the highest option. Close other apps that make sound (they would be captured too).")
    probs = check_prefs(read_spotify_prefs())
    live = player.live_volume() if hasattr(player, "live_volume") else None
    if live is not None:   # the live slider beats the prefs file, which Spotify writes with a delay
        probs = [p for p in probs if "volume slider" not in p]
        print(f"Spotify volume slider (live): {100 * live:.0f}%")
        if live < 0.999:
            probs.append(f"Spotify's volume slider is at {100 * live:.0f}%: drag it to the maximum")
    for p in probs:
        print("  PROBLEM:", p)
    prep = player.prepare()
    print("Spotify device:", prep)
    cap = WasapiLoopback(a.device)
    if prep.get("status") == "playing" and hasattr(player, "pause"):
        from .loopback import local_audio_level
        lvl = local_audio_level(cap)
        if lvl > 1e-4:
            # Playing on THIS PC at start: left over from a run that was killed mid-song (it never got to pause).
            print(f"Spotify is playing on this PC at start (level {lvl:.3f}): left over from an interrupted run; pausing it",
                  flush=True)
            player.pause()
        else:
            # Playing somewhere else (Spotify Connect, e.g. a phone): that's the user listening. Wait, don't take over.
            print("Spotify is playing on another device: waiting until it stops (checking every 5 minutes)", flush=True)
            import time as _t
            while player.prepare().get("status") == "playing":
                stop = paths.library / "STOP"
                if stop.exists():
                    sys.exit("STOP file found")
                _t.sleep(300)
    print("Calibrating capture level (three -60 dBFS tones, inaudible, on", cap.device_name + ")...")
    cal = calibrate(cap, amplitude_pow2=10)
    print(json.dumps(cal, indent=1))
    if not cal["ok"]:
        sys.exit("Calibration failed: the output path changes the signal (an audio enhancement/EQ?) or nothing was captured.")
    if probs and not a.ignore_prefs:
        if a.yes:   # unattended: never start with settings that would skew the measurements
            sys.exit("Not starting: fix the Spotify settings above (or pass --ignore-prefs).")
        if input("Spotify settings problems above. Type 'yes' to start anyway: ").strip().lower() != "yes":
            sys.exit("cancelled")
    elif not a.yes:
        if input("Type 'yes' to start playback analysis: ").strip().lower() != "yes":
            sys.exit("cancelled")
    cap.start()
    return player, cap, CaptureSettings(gain=cal["correction_linear"])


def _extended(paths, approved):
    """More picks per family with the same rules (spread over artists/years, no live recordings, no loudness
    outliers, no rejected picks), up to 4 per artist. Saved once to extended_picks.json; approved_picks.json is untouched."""
    from .library import PickRules, make_all_picks
    path = paths.library / "extended_picks.json"
    ext = load_json(path, None)
    if ext is None:
        tracks, fam, _ = _tracks(paths)
        excl = {x["uri"] for x in approved} | set(load_json(paths.library / "rejected_picks.json", []))
        allp = make_all_picks(tracks, fam, PickRules(per_family=200, max_per_artist=4), excl)
        ext = []
        for fid, r in allp.items():
            for rank, pk in enumerate(r["picks"]):
                t = pk["track"]
                ext.append({"family": fid, "uri": t.uri, "artist": ", ".join(t.artists), "title": t.title, "year": t.year,
                            "isrc": t.isrc, "duration_ms": t.duration_ms, "rank": rank, "extended": True})
        write_json_atomic(path, ext)
    return ext


ERA_TARGET = 25   # songs per family and era; an era profile needs 15 analysed (some always fail or are unplayable)


def _era_picks(paths, approved, extended):
    """Extra picks so every family/era with enough liked songs can get its own era profile: per family and era with
    at least 15 eligible songs, picks from that era (same rules as the other picks) until ERA_TARGET songs from it
    are picked in total. Saved once to era_picks.json; the other pick files are untouched."""
    from .builder import ERAS, RELIABLE_MIN_TRACKS, era_of
    path = paths.library / "era_picks.json"
    out = load_json(path, None)
    if out is not None:
        return out
    tracks, fam, _ = _tracks(paths)
    by_uri = {t.uri: t for t in tracks}
    have = {}
    for x in approved + extended:
        e = era_of(x.get("year") or getattr(by_uri.get(x["uri"]), "year", None))
        if e:
            have[(x["family"], e["id"])] = have.get((x["family"], e["id"]), 0) + 1
    excl = {x["uri"] for x in approved + extended} | set(load_json(paths.library / "rejected_picks.json", []))
    rules = PickRules(per_family=ERA_TARGET, max_per_artist=4)
    out = []
    for fid in sorted(fam.names):
        pool, _ = eligible(tracks, fid, rules, excl)
        for era in ERAS:
            ep = [t for t in pool if (era_of(t.year) or {}).get("id") == era["id"]]
            need = ERA_TARGET - have.get((fid, era["id"]), 0)
            if need <= 0 or len(ep) + have.get((fid, era["id"]), 0) < RELIABLE_MIN_TRACKS:
                continue
            for rank, pk in enumerate(select_picks(ep, PickRules(per_family=need, max_per_artist=4))):
                t = pk["track"]
                out.append({"family": fid, "uri": t.uri, "artist": ", ".join(t.artists), "title": t.title, "year": t.year,
                            "isrc": t.isrc, "duration_ms": t.duration_ms, "rank": rank, "era": era["id"]})
    write_json_atomic(path, out)
    return out


def _era_first(paths, picks):
    """--eras: the not-yet-analysed picks from family/era buckets that are below ERA_TARGET analysed songs but can
    reach an era profile (15+ picked), interleaved across buckets so they fill up evenly (run_job skips repeats)."""
    from .builder import RELIABLE_MIN_TRACKS, era_of
    cache = StatsCache(paths.cache)
    buckets, seen = {}, set()
    for x in picks:
        e = era_of(x.get("year"))
        if e is None or x["uri"] in seen:
            continue
        seen.add(x["uri"])
        buckets.setdefault((x["family"], e["id"]), []).append(x)
    queues = []
    for key, xs in sorted(buckets.items()):
        done = sum(1 for x in xs if cache.has(cache_key_for_spotify(x["uri"])))
        todo = [x for x in xs if not cache.has(cache_key_for_spotify(x["uri"]))]
        if done < ERA_TARGET and len(xs) >= RELIABLE_MIN_TRACKS:
            queues.append(todo[:ERA_TARGET - done + 3])   # a few spares for songs that fail
    out = []
    for i in range(max((len(q) for q in queues), default=0)):
        out += [q[i] for q in queues if i < len(q)]
    return out


def _all_picks(paths):
    approved = load_json(paths.library / "approved_picks.json", [])
    return (approved + load_json(paths.library / "extended_picks.json", [])
            + load_json(paths.library / "era_picks.json", []))


def _write_build(paths, picks):
    _, fam, _ = _tracks(paths)
    profiles, cov, written, era_txt = build_family_profiles(paths, picks, fam.names)
    txt = format_coverage(cov)
    (paths.library / "coverage.md").write_text(
        "# Coverage\n\n" + txt + "\n\nLOW = fewer than 15 analyzed tracks.\n\n## By mastering era\n\n"
        "Analysed of picked songs per family and release era. (profile) = an era profile was written (15 or more "
        "analysed).\n\n" + era_txt + "\n", encoding="utf-8")
    print(txt)
    print()
    print(era_txt)
    for w in written:
        print("wrote", w)


def cmd_marathon(a, paths):
    """Long unattended playback analysis: approved picks first, then extended picks interleaved by family.
    Stops at --hours, when everything is done, or when <library>/STOP exists (checked between tracks). After 5
    failures in a row it pauses 10 minutes and tries again. Builds the family profiles at the end."""
    import time as _t
    approved = load_json(paths.library / "approved_picks.json", None)
    if approved is None:
        sys.exit("no approved picks yet")
    extras = _extended(paths, approved) if a.extended else []
    eras = _era_picks(paths, approved, extras if a.extended else load_json(paths.library / "extended_picks.json", []))         if a.eras else []
    allp = approved + extras + eras

    def order(_):
        base = round_robin(approved) + sorted(extras, key=lambda x: (x["rank"], x["family"]))
        if not a.eras:
            return base
        return _era_first(paths, base + eras) + base

    deadline = _t.time() + a.hours * 3600
    stop_file = paths.library / "STOP"
    if sys.platform == "win32":   # keep the PC AND the screen awake (an idle lock could stop UI Automation)
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001 | 0x00000002)
        # Scheduled tasks start at below-normal priority, which starved the loopback capture (0.75 s behind the wall
        # clock on every song). Above-normal keeps the audio callback fed.
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x00008000)
    a.yes, a.music_dir = True, None
    total_h = sum(x["duration_ms"] for x in allp) / 3.6e6
    print(f"marathon: {len(approved)} approved + {len(extras)} extended + {len(eras)} era picks ({total_h:.1f} h of audio), "
          f"until {_t.strftime('%Y-%m-%d %H:%M', _t.localtime(deadline))}. Stop early: create {stop_file}", flush=True)
    player, cap, settings = _player_and_capture(a, paths)
    try:
        while _t.time() < deadline:
            s = run_job(paths, allp, {}, player, cap, settings, deadline, max_consecutive_failures=5, stop_file=stop_file,
                        order=order)
            print(_t.strftime("%H:%M"), json.dumps(s), flush=True)
            if s["stop_file"] or not s["stopped_early"] or not (s["breaker"] or s.get("busy")):
                break
            print("waiting 10 minutes before retrying (" + ("Spotify in use" if s.get("busy") else "Spotify closed or busy?") + ")",
                  flush=True)
            t0 = _t.time()
            while _t.time() - t0 < 600 and not stop_file.exists() and _t.time() < deadline:
                _t.sleep(10)
            try:
                print("Spotify:", player.prepare(), flush=True)
            except Exception as e:
                print("Spotify not ready:", e, flush=True)
    finally:
        try:
            player.pause()
        except Exception:
            pass
        cap.close()
    _write_build(paths, _all_picks(paths))


def cmd_analyze(a, paths):
    approved = load_json(paths.library / "approved_picks.json", None)
    if approved is None:
        sys.exit("no approved picks yet: run 'picks' then 'approve'")
    local = {}
    if a.music_dir:
        tracks, _, _ = _tracks(paths)
        want = {x["uri"] for x in approved}
        local = match_local_files([t for t in tracks if t.uri in want], scan_music(a.music_dir))
        print(f"{len(local)} approved picks matched to local files")
    player = cap = settings = None
    if a.playback:
        if sys.platform == "win32":   # keep the PC from sleeping mid-run (released when the process exits)
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
        player, cap, settings = _player_and_capture(a, paths)
    try:
        s = run_job(paths, approved, local, player, cap, settings, parse_until(a.until))
    finally:
        if cap:
            cap.close()
    print(json.dumps(s, indent=1))


def cmd_build(a, paths):
    """Family profiles from every analysed pick (approved, extended and era picks) plus the era profiles."""
    _write_build(paths, _all_picks(paths))


def cmd_oneoff(a, paths):
    cache = StatsCache(paths.cache)
    entries = []
    for uri in a.track or []:
        e = cache.get(cache_key_for_spotify(uri))
        if e is None:
            sys.exit(f"{uri} has not been analyzed yet (add it via a local file, or analyze it with playback first)")
        entries.append(e)
    prof, path = build_oneoff(paths, a.name, a.file or [], entries)
    print("wrote", path)


def cmd_agree(a, paths):
    """File vs Spotify-loopback agreement on a track you own: analyze the file (same 2 s trims), capture the
    same track from Spotify, report the differences. Writes library/agreement_<id>.json (stats only)."""
    import soundfile as sf
    from ..analysis import StreamingAnalyzer
    from .loopback import capture_track
    player, cap, settings = _player_and_capture(a, paths)
    info = sf.info(a.file)
    st = player._call("GET", "/tracks/" + a.track.rsplit(":", 1)[-1])
    try:
        res = capture_track(a.track, st["duration_ms"], player, cap, {"id": a.track}, settings)
    finally:
        cap.close()
    an = StreamingAnalyzer(info.samplerate, info.channels)
    with sf.SoundFile(a.file) as f:
        f.seek(int(2 * info.samplerate))
        left = info.frames - int(4 * info.samplerate)
        for blk in f.blocks(blocksize=65536, dtype="float64", always_2d=True, frames=left):
            an.process(blk.T)
    r, s2 = an.stats(), res.stats
    bands = [(c, x, y) for c, x, y in zip(r["spectrum"]["band_centers_hz"], r["spectrum"]["power_db"], s2["spectrum"]["power_db"])
             if x is not None and y is not None]
    out = {"track": a.track, "file": a.file, "file_rate": info.samplerate, "capture_rate": s2["sample_rate"],
           "file_duration_s": round(info.duration, 3), "spotify_duration_s": st["duration_ms"] / 1000,
           "diff_integrated_lu": s2["loudness"]["integrated_lufs"] - r["loudness"]["integrated_lufs"],
           "diff_lra_lu": (s2["loudness"]["lra_lu"] or 0) - (r["loudness"]["lra_lu"] or 0),
           "diff_true_peak_db": s2["peak"]["true_peak_dbtp"] - r["peak"]["true_peak_dbtp"],
           "band_diff_db": {str(round(c)): round(y - x, 3) for c, x, y in bands},
           "take_quality": res.quality}
    write_json_atomic(paths.library / f"agreement_{a.track.rsplit(':', 1)[-1]}.json", out)
    print(json.dumps({k: v for k, v in out.items() if k != "band_diff_db"}, indent=1))
    lo = [abs(v) for c, v in out["band_diff_db"].items() if float(c) <= 16000]
    print(f"band diff up to 16 kHz: max {max(lo):.2f} dB, mean {sum(lo) / len(lo):.2f} dB")


def cmd_login(a, paths):
    from .spotify_api import SpotifyPlayer
    cfg = json.loads(config_path().read_text(encoding="utf-8"))
    SpotifyPlayer(cfg["spotify_client_id"]).login()
    print("Logged in.")


def cmd_preflight(a, paths):
    from .spotify_api import check_prefs, read_spotify_prefs
    p = read_spotify_prefs()
    print(json.dumps(p, indent=1))
    for x in check_prefs(p) or ["no problems found in the Spotify prefs file"]:
        print("-", x)


def cmd_calibrate(a, paths):
    from .loopback import WasapiLoopback, calibrate
    cap = WasapiLoopback(a.device)
    try:
        print(json.dumps(calibrate(cap), indent=1))
    finally:
        cap.close()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="tk_glue.profiles")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("import"); p.add_argument("--csv", required=True); p.add_argument("--overwrite-review", action="store_true")
    p = sub.add_parser("picks"); p.add_argument("--accept-confident", type=float); p.add_argument("--per-family", type=int, default=25)
    p = sub.add_parser("approve"); p.add_argument("--per-family", type=int, default=25)
    p = sub.add_parser("analyze"); p.add_argument("--music-dir", action="append"); p.add_argument("--playback", action="store_true")
    m = sub.add_parser("marathon"); m.add_argument("--hours", type=float, required=True)
    m.add_argument("--extended", action="store_true"); m.add_argument("--eras", action="store_true"); m.add_argument("--device"); m.add_argument("--ignore-prefs", action="store_true")
    m.add_argument("--player", choices=["auto", "smtc", "api"], default="auto")
    p.add_argument("--player", choices=["auto", "smtc", "api"], default="auto",
                   help="playback control: smtc = Spotify app via Windows media controls (no Client ID); api = Web API; "
                        "auto = api if a Client ID is configured, else smtc")
    p.add_argument("--until"); p.add_argument("--device"); p.add_argument("--yes", action="store_true")
    p.add_argument("--ignore-prefs", action="store_true")
    sub.add_parser("build")
    p = sub.add_parser("oneoff"); p.add_argument("--name", required=True); p.add_argument("--file", action="append")
    p.add_argument("--track", action="append")
    p = sub.add_parser("agree"); p.add_argument("--file", required=True); p.add_argument("--track", required=True)
    p.add_argument("--device"); p.add_argument("--yes", action="store_true"); p.add_argument("--ignore-prefs", action="store_true")
    sub.add_parser("spotify-login"); sub.add_parser("preflight")
    p = sub.add_parser("calibrate"); p.add_argument("--device")
    a = ap.parse_args(argv)
    paths = load_paths().ensure()
    {"import": cmd_import, "picks": cmd_picks, "approve": cmd_approve, "analyze": cmd_analyze, "build": cmd_build,
     "oneoff": cmd_oneoff, "agree": cmd_agree, "spotify-login": cmd_login, "preflight": cmd_preflight, "calibrate": cmd_calibrate,
     "marathon": cmd_marathon}[a.cmd](a, paths)


if __name__ == "__main__":
    main()
