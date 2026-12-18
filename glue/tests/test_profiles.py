"""Step 2 tests: library import, families, picks, stats cache, profile build determinism, coverage,
playback capture logic (fake player + fake capture on a virtual clock), RAM-only guarantee, resume,
local-file matching, one-off profiles."""
import copy
import csv
import json
import os
import subprocess
import sys
from pathlib import Path

import jsonschema
import numpy as np
import pytest
import soundfile as sf

from tk_glue.analysis import StreamingAnalyzer, analyze_file
from tk_glue.profiles import builder, library
from tk_glue.profiles.builder import StatsCache, build_profile, coverage_report, profile_bytes
from tk_glue.profiles.config import PROFILE_SCHEMA, STATS_SCHEMA, Paths
from tk_glue.profiles.loopback import OVERFLOW, CaptureRejected, CaptureSettings, capture_track
from tk_glue.profiles.builder import cache_key_for_spotify
from tk_glue.profiles.runner import build_family_profiles, build_oneoff, run_job
from tk_glue.profiles.sources import match_local_files, scan_music

ROOT = Path(__file__).resolve().parents[2]
VEC = ROOT / "shared" / "test_vectors" / "generated"
REAL_CSV = Path(os.environ.get("TK_LIKED_CSV", r"C:\Users\aidan\Downloads\Liked_Songs (1).csv"))
PSCHEMA = json.loads(PROFILE_SCHEMA.read_text())
SSCHEMA = json.loads(STATS_SCHEMA.read_text())
REPORT = {}


# ================================================================ library / families / picks
HEADER = ["Track URI", "ISRC", "Track Name", "Album Name", "Artist Name(s)", "Release Date", "Duration (ms)", "Popularity",
          "Explicit", "Added By", "Added At", "Genres", "Record Label", "Danceability", "Energy", "Key", "Loudness", "Mode",
          "Speechiness", "Acousticness", "Instrumentalness", "Liveness", "Valence", "Tempo", "Time Signature"]


def row(i, title="Song", album="Album", artists="A", year=2020, genres="", loud=-6.0, live=0.1, speech=0.05, dur=200000,
        label="L"):
    r = np.random.default_rng(i)
    return [f"spotify:track:t{i:05d}", f"ISRC{i:05d}", title, album, artists, f"{year}-01-01", dur, 1, "false", "u",
            "2026-01-01T00:00:00Z", genres, label, *np.round(r.uniform(0, 1, 2), 3), 0, loud, 1, speech,
            *np.round(r.uniform(0, 1, 2), 3), live, round(float(r.uniform(0, 1)), 3), 120, 4]


@pytest.fixture
def small_csv(tmp_path):
    p = tmp_path / "liked.csv"
    rows = []
    i = 0
    for fam_tag in ["djent", "metalcore", "rock", "emo", "hip hop", "drill", "hyperpop", "jazz"]:
        for k in range(40):
            i += 1
            rows.append(row(i, title=f"S{i}", artists=f"{fam_tag}-artist{k % 30}", year=1990 + (k % 35), genres=fam_tag,
                            loud=-6 - (k % 5) * 0.5))
    rows.append(row(900, title="Song (Live at Wembley)", artists="djent-artist0", genres="djent"))
    rows.append(row(901, title="Song", album="Live in Tokyo", artists="djent-artist0", genres="djent"))
    rows.append(row(902, title="Live Forever", artists="djent-artist99", genres="djent"))           # not live
    rows.append(row(903, title="Quiet", artists="djent-artist98", genres="djent", loud=-40.0))     # loudness outlier
    rows.append(row(904, title="Intro", artists="djent-artist97", genres="djent", dur=40000))      # too short
    rows.append(row(905, title="Tie", artists="X", genres="jazz,djent"))                           # tie -> first tag
    rows.append(row(906, title="Majority", artists="Y", genres="rock,jazz,soul"))                  # 2 vs 1 -> jazz family
    rows.append(row(907, title="NoTags", artists="djent-artist1;Feat Guy", genres=""))             # artist method
    rows.append(row(908, title="NoTags2", artists="Unknown", genres="", label="L"))
    with open(p, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh); w.writerow(HEADER); w.writerows(rows)
    return p


def test_family_vote_rules(small_csv):
    tr = library.read_liked_csv(small_csv)
    fam = library.Families()
    library.assign_families(tr, fam)
    by = {t.title: t for t in tr}
    assert by["Tie"].family == 8          # jazz listed first wins the 1-1 tie
    assert by["Majority"].family == 8     # jazz + soul beat rock
    assert by["NoTags"].family is None
    assert by["NoTags"].artists == ["djent-artist1", "Feat Guy"]   # ';' separates artists


def test_live_detection(small_csv):
    tr = {t.title: t for t in library.read_liked_csv(small_csv)}
    assert tr["Song (Live at Wembley)"].is_live()
    assert [t for t in library.read_liked_csv(small_csv) if t.album == "Live in Tokyo"][0].is_live()
    assert not tr["Live Forever"].is_live()


def test_untagged_suggestions(small_csv, tmp_path):
    tr = library.read_liked_csv(small_csv)
    fam = library.Families()
    library.assign_families(tr, fam)
    sug = {s["track"].title: s for s in library.suggest_untagged(tr)}
    assert sug["NoTags"]["method"] == "artist" and sug["NoTags"]["family"] == 1
    assert sug["NoTags2"]["method"] in ("label", "knn")
    rv = tmp_path / "u.csv"
    library.write_untagged_review(list(sug.values()), fam, rv)
    rows = list(csv.DictReader(open(rv, encoding="utf-8")))
    for r in rows:
        if r["title"] == "NoTags":
            r["confirmed_family"] = "2"
    with open(rv, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=rows[0].keys()); w.writeheader(); w.writerows(rows)
    conf = library.read_confirmations(rv)
    library.assign_families(tr, fam, conf)
    t = [t for t in tr if t.title == "NoTags"][0]
    assert t.family == 2 and t.family_source == "confirmed"


def test_picks_rules_small(small_csv):
    tr = library.read_liked_csv(small_csv)
    fam = library.Families()
    library.assign_families(tr, fam)
    ap = library.make_all_picks(tr, fam, library.PickRules())
    picked = {p["track"].title for p in ap[1]["picks"]}
    assert not picked & {"Song (Live at Wembley)", "Quiet", "Intro"}
    assert ap[1]["excluded"]["live"] == 2
    for r in ap.values():
        assert len(r["picks"]) <= 25
        arts = [p["track"].artist for p in r["picks"]]
        assert max(arts.count(a) for a in arts) <= 2


@pytest.mark.skipif(not REAL_CSV.exists(), reason="user's liked-songs CSV not present")
def test_real_library_picks():
    tr = library.read_liked_csv(REAL_CSV)
    fam = library.Families()
    s = library.assign_families(tr, fam)
    ap = library.make_all_picks(tr, fam, library.PickRules())
    tr2 = library.read_liked_csv(REAL_CSV)
    library.assign_families(tr2, fam)
    ap2 = library.make_all_picks(tr2, fam, library.PickRules())
    rep = {}
    for fid, r in ap.items():
        picks = [p["track"] for p in r["picks"]]
        assert [t.uri for t in picks] == [p["track"].uri for p in ap2[fid]["picks"]]   # deterministic
        assert len(picks) == 25
        assert not any(t.is_live() for t in picks)
        arts = [t.artist.lower() for t in picks]
        assert max(arts.count(a) for a in arts) <= 2
        years = [t.year for t in picks if t.year]
        rep[fid] = {"artists": len(set(arts)), "years": [min(years), max(years)], "eligible": r["eligible"]}
    REPORT["real_picks"] = rep
    REPORT["real_family_counts"] = s["by_family"]
    REPORT["untagged"] = s["untagged"]


# ================================================================ builder / cache / determinism
@pytest.fixture(scope="module")
def base_stats():
    return [analyze_file(str(VEC / n)) for n in ("pink_stereo_48k.wav", "ebu3341_5.wav", "pink_stereo_44k.wav")]


def synth_entries(base_stats, n, kind="file", fam_seed=0):
    """n deterministic cache entries derived from real analyzer outputs (levels shifted per track)."""
    out = []
    for i in range(n):
        s = copy.deepcopy(base_stats[i % len(base_stats)])
        d = ((i * 7 + fam_seed) % 11 - 5) * 0.37
        s["loudness"]["integrated_lufs"] += d
        s["spectrum"]["power_db"] = [None if v is None else v + d + 0.1 * ((i + b) % 3) for b, v in enumerate(s["spectrum"]["power_db"])]
        s["source"] = {"kind": kind, "id": f"spotify:track:x{fam_seed}_{i}", "title": f"T{i}", "artist": f"A{i}"}
        out.append({"format": "tk.stats_cache_entry", "version": 1, "key": f"spotify-x{fam_seed}_{i:03d}",
                    "analyzed_at": f"2026-11-19T0{i % 10}:00:00Z", "stats": s})
    return out


def test_profile_schema_and_values(base_stats):
    es = synth_entries(base_stats, 20)
    p = build_profile(es, "Test family", "family", family_id=3)
    jsonschema.validate(p, PSCHEMA)
    assert p["track_count"] == 20 and p["reliability"] == "ok"
    assert p["created"] == "2026-11-19T09:00:00Z"
    m = p["loudness"]["integrated_lufs"]
    vals = [e["stats"]["loudness"]["integrated_lufs"] for e in es]
    assert abs(m["mean"] - np.mean(vals)) < 1e-4 and abs(m["std"] - np.std(vals)) < 1e-4


def test_rebuild_from_cache_identical(base_stats, tmp_path):
    """Write entries to a cache, build, rebuild (in-process and in a fresh process, with keys inserted in a
    different order): JSON must be byte-identical."""
    cache = StatsCache(tmp_path / "cache")
    es = synth_entries(base_stats, 25)
    for e in es:
        builder.write_json_atomic(cache._path(e["key"]), e)
    load = lambda: [cache.get(k) for k in cache.keys()]
    b1 = profile_bytes(build_profile(load(), "Fam", "family", family_id=1))
    b2 = profile_bytes(build_profile(list(reversed(load())), "Fam", "family", family_id=1))
    code = ("import json,sys;from tk_glue.profiles.builder import *;c=StatsCache(sys.argv[1]);"
            "sys.stdout.buffer.write(profile_bytes(build_profile([c.get(k) for k in c.keys()],'Fam','family',family_id=1)))")
    b3 = subprocess.run([sys.executable, "-c", code, str(tmp_path / "cache")], capture_output=True, check=True,
                        cwd=ROOT / "glue").stdout
    assert b1 == b2 == b3
    REPORT["rebuild_identical_bytes"] = len(b1)


def test_coverage_reliability_flag(base_stats):
    names = {i: f"F{i}" for i in range(1, 9)}
    fam = {1: synth_entries(base_stats, 25, fam_seed=1), 2: synth_entries(base_stats, 15, fam_seed=2),
           3: synth_entries(base_stats, 14, fam_seed=3), 4: synth_entries(base_stats, 3, fam_seed=4)}
    rows = {r["family"]: r for r in coverage_report(fam, names, {i: 25 for i in range(1, 9)})}
    assert rows[1]["reliability"] == "ok" and rows[2]["reliability"] == "ok"
    assert rows[3]["reliability"] == "low" and rows[4]["reliability"] == "low"
    assert rows[5]["reliability"] == "none" and rows[5]["analyzed"] == 0
    assert build_profile(fam[3], "x", "family", family_id=3)["reliability"] == "low"
    REPORT["coverage_example"] = builder.format_coverage(coverage_report(fam, names, {i: 25 for i in range(1, 9)}))


def test_era_profiles(base_stats, tmp_path):
    """An era profile per family and mastering era with >= 15 analysed songs; the all-years family profile still
    uses every song; era boundaries are inclusive (1999 classic, 2000 and 2014 loudness war, 2015 streaming)."""
    assert builder.era_of(1999)["id"] == "classic" and builder.era_of(2000)["id"] == "loudness-war"
    assert builder.era_of(2014)["id"] == "loudness-war" and builder.era_of(2015)["id"] == "streaming"
    assert builder.era_of(None) is None and builder.era_of(0) is None
    paths = Paths(tmp_path / "p", tmp_path / "l").ensure()
    cache = StatsCache(paths.cache)
    es = synth_entries(base_stats, 41, fam_seed=7)
    years = [2020] * 20 + [1985] * 16 + [2008] * 5
    picks = []
    for i, (e, y) in enumerate(zip(es, years)):
        uri = f"spotify:track:era{i}"
        e["key"] = cache_key_for_spotify(uri)
        builder.write_json_atomic(cache._path(e["key"]), e)
        picks.append({"family": 1, "uri": uri, "artist": f"A{i}", "title": f"T{i}", "year": y, "duration_ms": 200000})
    picks.append(dict(picks[0]))                     # duplicate pick (approved + era list) counts once
    picks.append({"family": 1, "uri": "spotify:track:never", "year": 2008, "duration_ms": 1})   # not analysed
    profiles, cov, written, era_txt = build_family_profiles(paths, picks, {1: "One", 2: "Two"})
    assert profiles[1]["track_count"] == 41 and "era" not in profiles[1]
    assert profiles[(1, "streaming")]["track_count"] == 20 and profiles[(1, "classic")]["track_count"] == 16
    assert (1, "loudness-war") not in profiles                            # 5 < 15
    c = profiles[(1, "classic")]
    assert c["era"] == {"id": "classic", "label": "before 2000", "to_year": 1999} and c["reliability"] == "ok"
    assert {Path(w).name for w in written} == {"family-1-one.profile.json", "family-1-one-before-2000.profile.json",
                                               "family-1-one-2015-and-later.profile.json"}
    for w in written:
        jsonschema.validate(json.loads(Path(w).read_text(encoding="utf-8")), PSCHEMA)
    assert "| 1 | One | 16 of 16 (profile) | 5 of 6 | 20 of 20 (profile) |" in era_txt
    REPORT["era_coverage_example"] = era_txt


def test_loudness_outlier_judged_per_era():
    """A quiet 1970s master isn't an outlier just because the family is mostly loud modern masters."""
    from tk_glue.profiles.library import PickRules, Track, eligible
    def t(i, year, loud):
        tr = Track.__new__(Track)
        tr.__dict__.update(uri=f"spotify:track:o{i}", title=f"T{i}", artists=[f"A{i}"], year=year, duration_ms=200000,
                           family=1, tags=[], features={"Loudness": loud, "Speechiness": 0.05})
        tr.is_live = lambda: False
        return tr
    tracks = [t(i, 2020, -6.0 + 0.1 * (i % 5)) for i in range(30)] + [t(100 + i, 1975, -15.0 + 0.2 * i) for i in range(6)]
    keep, _ = eligible(tracks, 1, PickRules())
    assert sum(1 for x in keep if x.year == 1975) == 6


def test_playback_hf_confidence(base_stats):
    f = build_profile(synth_entries(base_stats, 20, "file"), "f", "set")
    p = build_profile(synth_entries(base_stats, 20, "playback"), "p", "set")
    assert p["analysis_source"] == "playback" and f["analysis_source"] == "file"
    for b, c in enumerate(p["band_centers_hz"]):
        if f["spectrum"]["confidence"][b] > 0:
            if c > 16000:
                assert p["spectrum"]["confidence"][b] <= 0.25 * f["spectrum"]["confidence"][b] + 1e-9
            else:
                assert p["spectrum"]["confidence"][b] == f["spectrum"]["confidence"][b]


# ================================================================ playback capture (fake world, virtual clock)
FS = 48000


def make_track(seconds=14, seed=1):
    rng = np.random.default_rng(seed)
    x = rng.standard_normal((seconds * FS, 2))
    from scipy.signal import lfilter
    x = lfilter([0.05], [1, -0.95], x, axis=0)          # brown-ish, music-like tilt
    return (x / np.max(np.abs(x)) * 0.5).astype(np.float32)


class World:
    """Virtual clock + Spotify-like player + loopback capture of the same 'speaker' signal."""

    def __init__(self, audio, delay_s=0.3, events=None):
        self.t = 0.0
        self.audio = audio
        self.delay = delay_s
        self.ev = events or {}
        self.t_play = None
        self.pos = 0
        self.block = 1024
        self.sample_rate, self.channels = FS, 2
        self.paused = False

    # clock
    def clock(self):
        return self.t

    # player
    def play(self, uri):
        self.uri = uri
        self.t_play = self.t

    def pause(self):
        self.paused = True

    def _s0(self):
        return int(round((self.t_play + self.delay) * FS))

    def state(self):
        if self.t_play is None or self.t < self.t_play + self.delay:
            return {"uri": None, "is_playing": False}
        prog = self.t - self.t_play - self.delay
        if "stall" in self.ev and prog > self.ev["stall"][0]:
            prog = max(self.ev["stall"][0], prog - self.ev["stall"][1])
        if prog * FS >= len(self.audio):
            return {"uri": "spotify:track:next" if self.ev.get("autoplay") else None, "is_playing": bool(self.ev.get("autoplay")),
                    "progress_ms": 0, "type": "track"}
        if "change" in self.ev and prog > self.ev["change"]:
            return {"uri": "spotify:track:other", "is_playing": True, "progress_ms": 0, "type": "track"}
        return {"uri": self.uri, "is_playing": True, "progress_ms": int(prog * 1000), "type": self.ev.get("type", "track")}

    # capture
    def position(self):
        return self.pos

    def read(self, timeout):
        if "gap" in self.ev and self.ev["gap"][0] <= self.t < self.ev["gap"][0] + self.ev["gap"][1]:
            self.t += timeout          # time passes, no audio arrives
            return None
        x = np.zeros((self.block, 2), np.float32)
        if self.t_play is not None:
            s0 = self._s0()
            lo, hi = max(self.pos, s0), min(self.pos + self.block, s0 + len(self.audio))
            if hi > lo:
                x[lo - self.pos:hi - self.pos] = self.audio[lo - s0:hi - s0]
            if "silence" in self.ev:
                a, b = (int((self.t_play + self.delay + v) * FS) for v in (self.ev["silence"][0], sum(self.ev["silence"])))
                lo, hi = max(self.pos, a), min(self.pos + self.block, b)
                if hi > lo:
                    x[lo - self.pos:hi - self.pos] = 0
            if "stall" in self.ev:
                st, ln = self.ev["stall"]
                a, b = s0 + int(st * FS), s0 + int((st + ln) * FS)
                lo, hi = max(self.pos, a), min(self.pos + self.block, b)
                if hi > lo:
                    x[lo - self.pos:hi - self.pos] = 0
        idx = self.pos
        self.pos += self.block
        self.t += self.block / FS
        status = OVERFLOW if ("overflow" in self.ev and self.t > self.ev["overflow"]) else 0
        return x, idx, status


def run_world(audio, **kw):
    w = World(audio, **kw)
    return capture_track("spotify:track:abc", int(len(audio) / FS * 1000), w, w, {"id": "spotify:track:abc"},
                         CaptureSettings(), clock=w.clock), w


def test_capture_trims_exactly_and_matches_file_slice():
    audio = make_track()
    res, w = run_world(audio)
    ref = StreamingAnalyzer(FS, 2)
    ref.process(audio[2 * FS: len(audio) - 2 * FS].astype(np.float64).T)
    r = ref.stats()
    s = res.stats
    jsonschema.validate(s, SSCHEMA)
    assert s["samples"] == len(audio) - 4 * FS
    # The API reports whole milliseconds, so the window can sit up to ~1 ms (48 samples) off the ideal
    # [2 s, end - 2 s]; the length is exact. Stats must agree to well within measurement noise.
    assert abs(s["loudness"]["integrated_lufs"] - r["loudness"]["integrated_lufs"]) < 1e-3
    assert np.allclose([v for v in s["spectrum"]["power_db"] if v is not None],
                       [v for v in r["spectrum"]["power_db"] if v is not None], atol=0.01)
    REPORT["fake_capture_vs_slice"] = {"dI": abs(s["loudness"]["integrated_lufs"] - r["loudness"]["integrated_lufs"])}
    assert s["source"]["kind"] == "playback" and s["source"]["playback_quality"]["trim_s"] == 2.0
    assert w.paused


def test_capture_tolerates_api_latency_offset():
    """Progress reported 150 ms late: window shifts by 150 ms but stays inside the track."""
    audio = make_track()
    w = World(audio)
    orig = w.state
    w.state = lambda: {**orig(), "progress_ms": max(0, orig().get("progress_ms", 0) - 150)} if orig().get("is_playing") else orig()
    res = capture_track("spotify:track:abc", int(len(audio) / FS * 1000), w, w, {}, CaptureSettings(), clock=w.clock)
    assert abs(res.stats["samples"] - (len(audio) - 4 * FS)) <= 1


@pytest.mark.parametrize("events,needle", [
    ({"type": "ad"}, "ad playing"),
    ({"change": 6.0}, "interrupted"),
    ({"stall": (5.0, 1.2)}, "drifted"),
    ({"gap": (6.0, 1.0)}, "behind wall clock"),
    ({"overflow": 7.0}, "overflow"),
    ({"silence": (2.5, 8.5)}, "digital silence"),
])
def test_capture_rejects(events, needle):
    with pytest.raises(CaptureRejected) as e:
        run_world(make_track(), events=events)
    assert needle in e.value.reason


def test_capture_accepts_a_short_deliberate_silent_break():
    """2 s of exact zeros while playback keeps time is part of the song (not a dropout): accepted."""
    res, _ = run_world(make_track(), events={"silence": (5.0, 2.0)})
    assert res.stats["samples"] == 10 * FS


def test_capture_autoplay_after_end_is_fine():
    res, _ = run_world(make_track(), events={"autoplay": True})
    assert res.stats["samples"] == 10 * FS


def test_capture_never_writes_audio(monkeypatch, tmp_path):
    """RAM-only: any attempt to open a file for writing, or call soundfile/wave writers, fails the test."""
    import builtins, wave
    real_open = builtins.open

    def guarded_open(f, mode="r", *a, **k):
        if any(c in mode for c in "wax+"):
            raise AssertionError(f"capture tried to write {f}")
        return real_open(f, mode, *a, **k)
    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(sf, "write", lambda *a, **k: (_ for _ in ()).throw(AssertionError("sf.write")))
    monkeypatch.setattr(wave, "open", lambda *a, **k: (_ for _ in ()).throw(AssertionError("wave.open")))
    before = {p for p in tmp_path.rglob("*")}
    monkeypatch.chdir(tmp_path)
    res, _ = run_world(make_track())
    assert {p for p in tmp_path.rglob("*")} == before
    # the only output is stats: no array longer than the 70-bin histogram
    def longest(o):
        if isinstance(o, dict):
            return max([longest(v) for v in o.values()] or [0])
        if isinstance(o, list):
            return max([len(o)] + [longest(v) for v in o])
        return 0
    assert longest(res.stats) <= 70


# ================================================================ job: resume, cache, outputs
def test_job_resumes_and_writes_only_stats(tmp_path, monkeypatch):
    paths = Paths(tmp_path / "profiles", tmp_path / "library").ensure()
    approved = [{"family": 1 + (i % 2), "uri": f"spotify:track:job{i}", "artist": f"A{i}", "title": f"T{i}", "year": 2020,
                 "isrc": "", "duration_ms": 12000} for i in range(4)]
    audio = make_track(12)
    worlds = []

    class Factory:
        """Fresh fake world per track; crash (KeyboardInterrupt) on the 3rd track of the first run."""
        def __init__(self, crash_at=None):
            self.n, self.crash_at = 0, crash_at
            self.sample_rate, self.channels = FS, 2

        def play(self, uri):
            self.n += 1
            if self.crash_at and self.n == self.crash_at:
                raise KeyboardInterrupt
            self.w = World(audio); worlds.append(self.w); self.w.play(uri)

        def __getattr__(self, k):
            if k == "w":
                raise AttributeError(k)
            return getattr(self.w, k)

    f1 = Factory(crash_at=3)
    s1 = run_job(paths, approved, {}, f1, f1, CaptureSettings(), clock=lambda: f1.w.t if hasattr(f1, "w") else 0.0,
                 log=lambda *a: None)
    assert s1["analyzed"] == 2 and s1["stopped_early"]
    f2 = Factory()
    s2 = run_job(paths, approved, {}, f2, f2, CaptureSettings(), clock=lambda: f2.w.t if hasattr(f2, "w") else 0.0,
                 log=lambda *a: None)
    assert s2["cached"] == 2 and s2["analyzed"] == 2 and f2.n == 2
    files = [p for p in paths.library.rglob("*") if p.is_file()]
    assert all(p.suffix == ".json" for p in files)
    assert max(p.stat().st_size for p in files) < 64 * 1024
    st = json.loads((paths.library / "job_state.json").read_text())
    assert all(v["status"] == "done" for v in st["tracks"].values())
    profiles, cov, written, _ = build_family_profiles(paths, approved, {1: "One", 2: "Two"})
    assert len(written) == 2 and all(r["reliability"] == "low" for r in cov)   # 2 tracks each < 15
    for w in written:
        jsonschema.validate(json.loads(w.read_text()), PSCHEMA)


def test_failed_take_recorded_and_retried(tmp_path):
    paths = Paths(tmp_path / "p", tmp_path / "l").ensure()
    approved = [{"family": 1, "uri": "spotify:track:r1", "artist": "A", "title": "T", "year": 2020, "isrc": "", "duration_ms": 12000}]
    w = World(make_track(12), events={"type": "ad"})
    s = run_job(paths, approved, {}, w, w, CaptureSettings(), clock=w.clock, log=lambda *a: None)
    st = json.loads((paths.library / "job_state.json").read_text())["tracks"]["spotify:track:r1"]
    assert s["failed"] == 1 and st["status"] == "failed" and st["reason"] == "ad playing" and st["attempts"] == 1
    w2 = World(make_track(12))
    s2 = run_job(paths, approved, {}, w2, w2, CaptureSettings(), clock=w2.clock, log=lambda *a: None)
    assert s2["analyzed"] == 1


# ================================================================ local files + one-off
def test_local_file_matching_and_oneoff(tmp_path):
    import mutagen.flac
    music = tmp_path / "music"; music.mkdir()
    x = make_track(10)
    sf.write(music / "a.flac", x, FS)
    m = mutagen.flac.FLAC(music / "a.flac"); m["isrc"] = "QZVEM1885039"; m["artist"] = "kurtains"; m["title"] = "x"; m.save()
    sf.write(music / "Some Artist - Some Song (feat. Z).wav", x, FS)
    tr = [library.Track("spotify:track:1", "QZVEM1885039", "for the first time", "", ["kurtains"], 2024, 1, [], {}, 0.1),
          library.Track("spotify:track:2", "", "Some Song", "", ["Other", "Some Artist"], 2024, 1, [], {}, 0.1),
          library.Track("spotify:track:3", "", "Missing", "", ["Nobody"], 2024, 1, [], {}, 0.1)]
    got = match_local_files(tr, scan_music([music]))
    assert got["spotify:track:1"].name == "a.flac" and got["spotify:track:2"].suffix == ".wav" and "spotify:track:3" not in got
    paths = Paths(tmp_path / "profiles", tmp_path / "library").ensure()
    prof, path = build_oneoff(paths, "My reference", files=[music / "a.flac"])
    assert prof["kind"] == "single" and path.exists()
    jsonschema.validate(prof, PSCHEMA)
    prof2, _ = build_oneoff(paths, "Two refs", files=[music / "a.flac", music / "Some Artist - Some Song (feat. Z).wav"])
    assert prof2["kind"] == "set" and prof2["track_count"] == 2
    p1 = profile_bytes(build_oneoff(paths, "Two refs", files=[music / "a.flac", music / "Some Artist - Some Song (feat. Z).wav"], write=False)[0])
    assert p1 == profile_bytes(prof2)   # second build comes from cache, identical


def test_zz_write_report():
    (ROOT / "build").mkdir(exist_ok=True)
    (ROOT / "build" / "step2_report.json").write_text(json.dumps(REPORT, indent=1))
