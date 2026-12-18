"""Step 5: FLAG analysis core through tk_flag_cli (the same core as the VST3). Skipped if the CLI isn't built
(scripts/build-plugins.ps1). Uses the seed-1 fixtures only, so it runs in seconds."""
from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

import pytest

import step5_eval as ev
import step5_fixtures as fx

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "build" / "plugins-release" / "flag" / "tk_flag_cli.exe"
pytestmark = pytest.mark.skipif(not CLI.exists(), reason="tk_flag_cli not built")


@pytest.fixture(scope="module")
def fixtures(tmp_path_factory):
    out = tmp_path_factory.mktemp("flag")
    old = fx.SEEDS
    fx.SEEDS = (1,)
    try:
        fx.build(out)
    finally:
        fx.SEEDS = old
    return out


def run(fixtures: Path, name: str, *extra: str) -> dict:
    truth = json.loads((fixtures / f"{name}.truth.json").read_text())
    out = fixtures / f"{name}.{'_'.join(extra) or 'default'}.json"
    subprocess.run([str(CLI), str(fixtures / f"{name}.wav"), "--bpm", str(truth["bpm"]), "--grid", "4", *extra,
                    "--out", str(out)], check=True)
    return json.loads(out.read_text())


@pytest.mark.parametrize("name", ["lead_s1", "bass_s1", "vocal_s1"])
def test_mono_precision_recall(fixtures, name):
    truth = json.loads((fixtures / f"{name}.truth.json").read_text())
    s = ev.score(truth, ev.norm_flags(run(fixtures, name)))
    for kind, rmin in (("pitch", 0.9), ("timing", 0.8)):
        p, r = ev.pr(s[kind])
        assert p >= 0.9 and r >= rmin, (kind, s[kind])


def test_drums_timing_and_no_pitch_flags(fixtures):
    truth = json.loads((fixtures / "drums_s1.truth.json").read_text())
    s = ev.score(truth, ev.norm_flags(run(fixtures, "drums_s1")))
    assert s["pitch"]["fp"] == 0
    p, r = ev.pr(s["timing"])
    assert p >= 0.9 and r >= 0.8


def test_chords_are_low_confidence(fixtures):
    doc = run(fixtures, "chords_s1")
    assert not [f for f in doc["flags"] if f["type"] == "pitch"]
    assert sum(o["poly"] for o in doc["onsets"]) >= 0.85 * len(doc["onsets"])
    assert all(o["confidence"] < 0.5 for o in doc["onsets"] if o["poly"])


def test_block_size_does_not_change_results(fixtures):
    a = run(fixtures, "lead_s1", "--block", "64")
    b = run(fixtures, "lead_s1", "--block", "4096")
    assert len(a["flags"]) == len(b["flags"])
    for x, y in zip(a["flags"], b["flags"]):
        assert x["type"] == y["type"] and abs(x["t0"] - y["t0"]) < 1e-6 and abs(x["value"] - y["value"]) < 1e-6


def test_a4_retunes_pitch_flags(fixtures):
    base = run(fixtures, "lead_s1", "--pitch", "0", "--minconf", "0")
    tuned = run(fixtures, "lead_s1", "--pitch", "0", "--minconf", "0", "--a4", "442")
    shift = 1200 * math.log2(442 / 440)  # 7.85 cents
    p0 = [f for f in base["flags"] if f["type"] == "pitch"]
    p1 = [f for f in tuned["flags"] if f["type"] == "pitch"]
    assert len(p0) == len(p1) > 0
    for x, y in zip(p0, p1):
        d = (x["value"] - shift) - y["value"]
        d = (d + 50) % 100 - 50  # notes near +-50 c may change their nearest note
        assert abs(d) < 1e-6
