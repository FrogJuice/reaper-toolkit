"""Step 6: GLUE MIDI analysis on the planted-error fixtures (no REAPER needed)."""
from __future__ import annotations

import json

import pytest

import step6_fixtures as fx
from tk_glue import midi_analysis as ma


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    d = tmp_path_factory.mktemp("midi")
    truth = fx.build(d)
    tracks = {n: ma.read_mid(d / f) for n, f in truth["tracks"].items()}
    for n, v in tracks.items():
        for x in v:
            x.track = n
    return truth, tracks


def test_roundtrip_and_key(data):
    truth, tracks = data
    assert len(tracks["Keys"]) == 24 and len(tracks["Bass"]) == 32
    k = ma.detect_key([x for v in tracks.values() for x in v])
    assert k.name == "E minor" and k.confidence > 0.5


def test_flags_exact(data):
    truth, tracks = data
    k = ma.key_from_name("E minor")
    for name, notes in tracks.items():
        fl = ma.note_flags(notes, k, 100.0)
        planted = [p for p in truth["planted"] if p["track"] == name]
        got = sorted(f.value for f in fl if f.type == "timing")
        want = sorted(p["ms"] for p in planted if p["type"] == "timing")
        assert len(got) == len(want)
        assert all(abs(a - b) <= 0.32 for a, b in zip(got, want))  # 1 tick = 0.625 ms at 960 PPQ / 100 BPM
        assert sorted(f.note.pitch for f in fl if f.type == "out_of_key") == \
            sorted(p["pitch"] for p in planted if p["type"] == "out_of_key")


def test_clashes(data):
    truth, tracks = data
    cl = ma.clashes(tracks, 100.0)
    planted = [p for p in truth["planted"] if p["type"] == "clash"]
    lead = sorted((round(f.note.qn_start, 6), f.note.pitch) for f in cl if f.note.track == "Lead")
    assert lead == sorted((round(p["qn"], 6), p["pitch"]) for p in planted)
    assert sum(1 for f in cl if f.note.track == "Keys") == sum(len(p["partners"]) for p in planted)


def test_harmonic_minor_and_nearest():
    em = ma.key_from_name("E minor")
    assert ma.in_key(63, em)          # D# (raised 7th) allowed
    assert not ma.in_key(65, em)      # F
    assert ma.nearest_in_key(65, em) in (64, 66)


def test_sidecar_validates(data, tmp_path):
    import jsonschema
    from pathlib import Path
    truth, tracks = data
    for n, v in tracks.items():
        for x in v:
            x.track_guid = "{11111111-2222-3333-4444-555555555555}"
    js = [ma.flag_to_json(f, f"g{i:04d}", 100.0) for i, f in enumerate(ma.clashes(tracks, 100.0))]
    doc = ma.sidecar(js, "x.rpp", 100.0, "E minor")
    schema = json.loads((Path(__file__).resolve().parents[2] / "shared/spec/analysis.v1.schema.json").read_text())
    jsonschema.validate(doc, schema)
