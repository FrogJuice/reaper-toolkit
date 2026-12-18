"""Compares the REAPER demo renders with the offline tool output and the targets. Writes build/step3_demo.json."""
import json
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tk_glue.analysis import analyze_file  # noqa: E402

s3 = Path(sys.argv[1])
demo = s3 / "demo"
res = {}
kv = dict(l.split("=", 1) for l in (demo / "demo_result.txt").read_text().split() if "=" in l) if (demo / "demo_result.txt").exists() else {}
res["reaper_log"] = kv
files = {k: demo / f"{k}.wav" for k in ("demo_mastered", "demo_bypass", "demo_levelmatched")}
if not all(f.exists() for f in files.values()):
    res["error"] = "renders missing: " + ", ".join(k for k, f in files.items() if not f.exists())
    print(json.dumps(res, indent=1)); sys.exit(1)
st = {k: analyze_file(str(f)) for k, f in files.items()}
inp = analyze_file(str(s3 / "mix_48k.wav"))
off = json.loads((s3 / "report_mix_48k_-1.0.json").read_text())
prof = json.loads((s3 / "test-bright-wide.profile.json").read_text())
target = prof["loudness"]["integrated_lufs"]["mean"]

# alignment of the REAPER render vs the offline render (PDC check): cross-correlate a 4 s window
a, _ = sf.read(s3 / "out_mix_48k_-1.0.wav", dtype="float64")
b, _ = sf.read(files["demo_mastered"], dtype="float64")
seg = slice(10 * 48000, 14 * 48000)
x, y = a[seg, 0], b[:len(a), 0]
best = max(range(-2000, 2001, 1), key=lambda k: float(np.dot(x, y[seg.start + k: seg.stop + k])))
n = min(len(a), len(b))
resid = 10 * np.log10(np.mean((a[:n] - b[:n]) ** 2) / np.mean(a[:n] ** 2))
res.update({
    "target_lufs": target,
    "reaper_mastered_lufs": st["demo_mastered"]["loudness"]["integrated_lufs"],
    "reaper_mastered_true_peak_dbtp": st["demo_mastered"]["peak"]["true_peak_dbtp"],
    "offline_mastered_lufs": off["output_lufs"],
    "reaper_vs_offline_offset_samples": best,
    "reaper_vs_offline_residual_db": round(float(resid), 1),
    "bypass_lufs": st["demo_bypass"]["loudness"]["integrated_lufs"],
    "input_lufs": inp["loudness"]["integrated_lufs"],
    "levelmatched_lufs": st["demo_levelmatched"]["loudness"]["integrated_lufs"],
})
res["pass"] = bool(kv.get("done") == "1"
                   and abs(res["reaper_mastered_lufs"] - target) <= 0.5
                   and res["reaper_mastered_true_peak_dbtp"] <= -1.0 + 0.1
                   and best == 0
                   and abs(res["bypass_lufs"] - res["input_lufs"]) <= 0.05
                   and abs(res["levelmatched_lufs"] - res["bypass_lufs"]) <= 0.5)
(s3.parent / "step3_demo.json").write_text(json.dumps(res, indent=1))
print(json.dumps(res, indent=1))
sys.exit(0 if res["pass"] else 1)
