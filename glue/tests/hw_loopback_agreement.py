"""Hardware check (not part of the default pytest run): the real WASAPI loopback capture path agrees with
file analysis. Plays a test vector through the default output at -60 dB (2**-10, exact in float), so it is
effectively inaudible, captures it back via loopback with the same capture_track() used for Spotify, undoes
the attenuation and compares the stats with analysing the same file region directly.

Writes build/step2_hw_report.json. Exit code 0 = pass."""
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "glue"))
from tk_glue.analysis import StreamingAnalyzer                          # noqa: E402
from tk_glue.profiles.loopback import (CaptureSettings, LocalFilePlayer,  # noqa: E402
                                       WasapiLoopback, calibrate, capture_track)
import soundfile as sf                                                   # noqa: E402

ATT = 10
VEC = ROOT / "shared" / "test_vectors" / "generated" / "pink_stereo_48k.wav"


def main():
    cap = WasapiLoopback()
    rep = {"device": cap.device_name, "device_rate": cap.sample_rate}
    cal = calibrate(cap, amplitude_pow2=10)
    rep["calibration"] = cal
    info = sf.info(str(VEC))
    if info.samplerate != cap.sample_rate:
        rep["error"] = f"device runs at {cap.sample_rate} Hz, vector is {info.samplerate} Hz"
        print(json.dumps(rep, indent=1)); return 2
    gain = (2.0 ** ATT) * (cal["correction_linear"] if cal.get("ok") else 1.0)
    player = LocalFilePlayer(VEC, attenuation_pow2=ATT)
    cap.start()
    try:
        res = capture_track(player.uri, int(info.frames / info.samplerate * 1000), player, cap, {"id": "test"},
                            CaptureSettings(gain=gain))
    finally:
        cap.close(); player.close()
    x, fs = sf.read(str(VEC), dtype="float64", always_2d=True)
    ref = StreamingAnalyzer(fs, 2)
    ref.process(x[2 * fs: len(x) - 2 * fs].T)
    r, s = ref.stats(), res.stats
    bands = [(c, a, b) for c, a, b in zip(r["spectrum"]["band_centers_hz"], r["spectrum"]["power_db"], s["spectrum"]["power_db"])
             if a is not None and b is not None and 30 <= c <= 16000]
    rep["take_quality"] = res.quality
    rep["diff"] = {"integrated_lu": s["loudness"]["integrated_lufs"] - r["loudness"]["integrated_lufs"],
                   "lra_lu": (s["loudness"]["lra_lu"] or 0) - (r["loudness"]["lra_lu"] or 0),
                   "true_peak_db": s["peak"]["true_peak_dbtp"] - r["peak"]["true_peak_dbtp"],
                   "band_max_abs_db_30_16k": max(abs(b - a) for _, a, b in bands),
                   "width_max_abs": max(abs(p - q) for p, q in zip(r["spectrum"]["width"], s["spectrum"]["width"]) if p is not None and q is not None)}
    d = rep["diff"]
    rep["pass"] = bool(cal.get("ok") and abs(d["integrated_lu"]) <= 0.1 and d["band_max_abs_db_30_16k"] <= 0.25
                       and abs(d["true_peak_db"]) <= 0.2)
    (ROOT / "build").mkdir(exist_ok=True)
    (ROOT / "build" / "step2_hw_report.json").write_text(json.dumps(rep, indent=1))
    print(json.dumps(rep, indent=1))
    return 0 if rep["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
