"""Step 1 tests: Python + C++ analysis cores on shared vectors.

Checks: schema validity, expected values (EBU-synth/sines/pink), C++ vs Python agreement,
both vs reference meters (libebur128 via pyebur128; pyloudnorm), block-size invariance,
and bounded memory on long streams.
"""
import json
import math
import subprocess
import sys
import tracemalloc
from pathlib import Path

import jsonschema
import numpy as np
import pyebur128 as ebu
import pyloudnorm
import pytest
import soundfile as sf

from tk_glue.analysis import StreamingAnalyzer, analyze_file

ROOT = Path(__file__).resolve().parents[2]
VEC = ROOT / "shared" / "test_vectors" / "generated"
CLI = ROOT / "build" / "plugins-release" / "tk_analyze.exe"
SCHEMA = json.loads((ROOT / "shared" / "spec" / "track_stats.v1.schema.json").read_text())

if not (VEC / "manifest.json").exists():
    subprocess.run([sys.executable, str(ROOT / "shared" / "test_vectors" / "generate.py")], check=True)
MANIFEST = json.loads((VEC / "manifest.json").read_text())
NAMES = [m["name"] for m in MANIFEST]
BY_NAME = {m["name"]: m for m in MANIFEST}

# Agreement tolerances, C++ vs Python (spec section "Tolerances")
TOL = {"lufs": 0.01, "tp": 0.01, "band": 0.01, "width": 1e-4, "std": 0.01}
REPORT = {}  # collected for the summary printout


def cpp_stats(path, block=65536):
    out = subprocess.run([str(CLI), str(path), "--block", str(block)], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


@pytest.fixture(scope="session")
def results():
    assert CLI.exists(), "build tk_analyze first (scripts/build-plugins.ps1)"
    res = {}
    for m in MANIFEST:
        p = VEC / m["file"]
        res[m["name"]] = {"py": analyze_file(str(p)), "cpp": cpp_stats(p)}
    return res


def band_index(hz):
    from tk_glue.analysis import BAND_CENTERS
    return int(np.argmin([abs(math.log2(c / hz)) for c in BAND_CENTERS]))


def close(a, b, tol):
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= tol


# ------------------------------------------------------------------ schema
@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("impl", ["py", "cpp"])
def test_schema(results, name, impl):
    jsonschema.validate(results[name][impl], SCHEMA)


# ------------------------------------------------------------------ expected values
def _check_expect(s, exp):
    L, P, SP = s["loudness"], s["peak"], s["spectrum"]
    if "integrated_lufs" in exp:
        v, tol = exp["integrated_lufs"]
        assert close(L["integrated_lufs"], v, tol), (L["integrated_lufs"], v)
    if "lra_lu" in exp:
        v, tol = exp["lra_lu"]
        assert abs(L["lra_lu"] - v) <= tol, (L["lra_lu"], v)
    if "true_peak_dbtp" in exp:
        v, tol = exp["true_peak_dbtp"]
        lo, hi = (tol if isinstance(tol, list) else [-tol, tol])
        assert v + lo <= P["true_peak_dbtp"] <= v + hi, (P["true_peak_dbtp"], v)
    if "sample_peak_dbfs" in exp:
        v, tol = exp["sample_peak_dbfs"]
        assert abs(P["sample_peak_dbfs"] - v) <= tol
    if "band" in exp:
        b = band_index(exp["band"]["hz"])
        v, tol = exp["band"]["power_db"]
        assert abs(SP["power_db"][b] - v) <= tol, (SP["power_db"][b], v)
        if "width" in exp["band"]:
            v, tol = exp["band"]["width"]
            assert abs(SP["width"][b] - v) <= tol, (SP["width"][b], v)
    if "pink_flat" in exp:
        pf = exp["pink_flat"]
        idx = [i for i, c in enumerate(SP["band_centers_hz"]) if pf["from_hz"] <= c <= pf["to_hz"]]
        lv = np.array([SP["power_db"][i] for i in idx])
        dev = float(np.max(np.abs(lv - np.median(lv))))
        assert dev <= pf["max_dev_db"], dev
    if "width_all" in exp:
        v, tol = exp["width_all"]
        ws = [w for w, a in zip(SP["width"], SP["available"]) if a and w is not None and SP["band_centers_hz"][SP["width"].index(w)] > 40]
        assert all(abs(w - v) <= tol for w in ws), (min(ws), max(ws))
    if "frames" in exp:
        assert SP["frames"] == exp["frames"]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("impl", ["py", "cpp"])
def test_expected_values(results, name, impl):
    _check_expect(results[name][impl], BY_NAME[name]["expect"])


# ------------------------------------------------------------------ C++ vs Python
@pytest.mark.parametrize("name", NAMES)
def test_cpp_matches_python(results, name):
    a, b = results[name]["py"], results[name]["cpp"]
    worst = {}
    def chk(key, x, y, tol):
        if x is None or y is None:
            assert x is None and y is None, (key, x, y)
            return
        d = abs(x - y)
        worst[key] = max(worst.get(key, 0.0), d)
        assert d <= tol, (key, x, y)
    for k in ("integrated_lufs", "lra_lu", "max_momentary_lufs", "max_short_term_lufs"):
        chk(k, a["loudness"][k], b["loudness"][k], TOL["lufs"])
    for k, v in a["loudness"]["short_term_percentiles"].items():
        chk("st_" + k, v, b["loudness"]["short_term_percentiles"][k], TOL["lufs"])
    assert a["loudness"]["short_term_histogram"]["counts"] == b["loudness"]["short_term_histogram"]["counts"]
    for k in ("sample_peak_dbfs", "true_peak_dbtp", "rms_dbfs", "crest_db", "plr_db"):
        chk(k, a["peak"][k], b["peak"][k], TOL["tp"])
    assert a["spectrum"]["frames"] == b["spectrum"]["frames"]
    assert a["spectrum"]["available"] == b["spectrum"]["available"]
    for i in range(61):
        chk("band_power", a["spectrum"]["power_db"][i], b["spectrum"]["power_db"][i], TOL["band"])
        chk("band_width", a["spectrum"]["width"][i], b["spectrum"]["width"][i], TOL["width"])
        chk("band_std", a["spectrum"]["std_db"][i], b["spectrum"]["std_db"][i], TOL["std"])
    REPORT.setdefault("cpp_vs_py", {})[name] = worst


# ------------------------------------------------------------------ reference meters
def libebur128(path):
    x, fs = sf.read(path, dtype="float64", always_2d=True)
    mode = (ebu.MeasurementMode.MODE_I | ebu.MeasurementMode.MODE_LRA |
            ebu.MeasurementMode.MODE_TRUE_PEAK | ebu.MeasurementMode.MODE_SAMPLE_PEAK)
    st = ebu.R128State(x.shape[1], fs, mode)
    blk = 48000
    for i in range(0, len(x), blk):
        part = np.ascontiguousarray(x[i:i + blk]).reshape(-1)
        st.add_frames(part, len(part) // x.shape[1])
    I = ebu.get_loudness_global(st)
    return {"I": I if math.isfinite(I) else None, "LRA": ebu.get_loudness_range(st),
            "TP": 20 * math.log10(max(max(ebu.get_true_peak(st, c) for c in range(x.shape[1])), 1e-30)),
            "SP": 20 * math.log10(max(max(ebu.get_sample_peak(st, c) for c in range(x.shape[1])), 1e-30))}


@pytest.mark.parametrize("name", [n for n in NAMES if n != "silence_10s"])
def test_against_libebur128(results, name):
    ref = libebur128(VEC / BY_NAME[name]["file"])
    rep = {}
    for impl in ("py", "cpp"):
        s = results[name][impl]
        dI = abs(s["loudness"]["integrated_lufs"] - ref["I"])
        dL = abs((s["loudness"]["lra_lu"] or 0) - ref["LRA"])
        dT = s["peak"]["true_peak_dbtp"] - ref["TP"]
        dS = abs(s["peak"]["sample_peak_dbfs"] - ref["SP"])
        rep[impl] = {"dI": dI, "dLRA": dL, "dTP": dT, "dSP": dS}
        assert dI <= 0.02, (impl, dI)
        assert dL <= 0.15, (impl, dL)
        assert abs(dT) <= 0.15, (impl, dT)
        assert dS <= 1e-4
    REPORT.setdefault("vs_libebur128", {})[name] = rep["cpp"]


@pytest.mark.parametrize("name", [n for n in NAMES if n.startswith(("ebu3341", "pink", "sine"))])
def test_against_pyloudnorm(results, name):
    x, fs = sf.read(VEC / BY_NAME[name]["file"], dtype="float64")
    ref = pyloudnorm.Meter(fs).integrated_loudness(x)
    assert abs(results[name]["py"]["loudness"]["integrated_lufs"] - ref) <= 0.05


# ------------------------------------------------------------------ streaming properties
def test_block_size_invariance_python():
    p = VEC / "pink_stereo_44k.wav"
    ref = analyze_file(str(p), block=65536)
    for blk in (37, 1000, 4096):
        s = analyze_file(str(p), block=blk)
        assert abs(s["loudness"]["integrated_lufs"] - ref["loudness"]["integrated_lufs"]) < 1e-9
        assert abs(s["peak"]["true_peak_dbtp"] - ref["peak"]["true_peak_dbtp"]) < 1e-9
        assert np.allclose(s["spectrum"]["power_db"], ref["spectrum"]["power_db"], atol=1e-9)


def test_block_size_invariance_cpp():
    p = VEC / "ebu3341_5.wav"
    ref = cpp_stats(p, 65536)
    for blk in (1, 37, 4096):
        s = cpp_stats(p, blk)
        assert s["loudness"] == ref["loudness"] and s["peak"] == ref["peak"] and s["spectrum"] == ref["spectrum"]


def test_bounded_memory_python():
    """Peak traced memory must not grow with stream length (1 min vs 10 min)."""
    def run(seconds):
        rng = np.random.default_rng(0)
        an = StreamingAnalyzer(48000, 2)
        tracemalloc.start()
        for _ in range(int(seconds * 48000 / 65536)):
            an.process(rng.uniform(-0.1, 0.1, (2, 65536)))
        an.stats()
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        return peak / 2 ** 20
    short, long = run(60), run(600)
    REPORT["py_mem_mb"] = {"1min": round(short, 1), "10min": round(long, 1)}
    assert long < short * 1.1 + 1 and long < 64


def test_bounded_memory_cpp():
    """1 hour of synthetic stereo audio: peak working set at 10% vs end must be equal."""
    out = json.loads(subprocess.run([str(CLI), "--synthetic", "3600"], capture_output=True, text=True, check=True).stdout)
    REPORT["cpp_mem_mb"] = out
    assert out["peak_ws_mb_end"] <= out["peak_ws_mb_at_10pct"] + 0.5 and out["peak_ws_mb_end"] < 32


def test_zz_write_report():
    (ROOT / "build").mkdir(exist_ok=True)
    (ROOT / "build" / "step1_report.json").write_text(json.dumps(REPORT, indent=1))


@pytest.mark.parametrize("schema,example", [("profile.v1.schema.json", "profile.example.json"),
                                            ("analysis.v1.schema.json", "analysis.example.json")])
def test_format_examples_validate(schema, example):
    spec = ROOT / "shared" / "spec"
    jsonschema.validate(json.loads((spec / "examples" / example).read_text()), json.loads((spec / schema).read_text()))


def test_schema_rejects_bad_sidecar():
    spec = ROOT / "shared" / "spec"
    bad = json.loads((spec / "examples" / "analysis.example.json").read_text())
    bad["flags"][0]["type"] = "loudness"   # not an allowed flag type
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, json.loads((spec / "analysis.v1.schema.json").read_text()))
