"""Console-less launcher for the long playback analysis (run with pythonw.exe from the scheduled task).

Why: twice (2026-11-23 02:16 and 11:25) the run was killed with 0xC000013A, the exit code of a console control
event (Ctrl+C / console close), both times within a minute of a Windows Software Protection maintenance event. A
process with no console can't receive console control events, so this launcher has none and starts the analysis
DETACHED (no console either), with its output going straight to the log file.

Usage: pythonw.exe marathon-launch.pyw [hours]       (default 10)
Same behaviour as marathon-analyze.ps1: removes <library>/STOP at start, log in <library>/logs/marathon-*.log.
"""
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
hours = sys.argv[1] if len(sys.argv) > 1 else "10"
cfg = json.loads((Path(os.environ["APPDATA"]) / "ReaperToolkit" / "config.json").read_text(encoding="utf-8"))
lib = Path(cfg.get("library_dir") or Path(cfg["profiles_dir"]).parent / "library")
logs = lib / "logs"
logs.mkdir(parents=True, exist_ok=True)
(lib / "STOP").unlink(missing_ok=True)
log = logs / f"marathon-{dt.datetime.now():%Y%m%d-%H%M}.log"
env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
with open(log, "a", encoding="utf-8") as f:
    f.write(f"=== start {dt.datetime.now():%Y-%m-%dT%H:%M:%S}, {hours} h (console-less launcher)\n")
    f.flush()
    # pythonw, not python: the venv's python.exe is a redirector that starts the real python.exe, which then got its
    # own console (and could again receive console control events). pythonw is a GUI-subsystem program: no console.
    p = subprocess.Popen([str(ROOT / "glue" / ".venv" / "Scripts" / "pythonw.exe"), "-m", "tk_glue.profiles", "marathon",
                          "--hours", hours, "--extended", "--eras"], cwd=str(ROOT / "glue"), env=env, stdin=subprocess.DEVNULL,
                         stdout=f, stderr=subprocess.STDOUT,
                         # Above normal explicitly: scheduled tasks start below normal, which starves the loopback
                         # capture ("capture N s behind wall clock"), and the run's own SetPriorityClass didn't stick here.
                         creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                         | subprocess.ABOVE_NORMAL_PRIORITY_CLASS)
    rc = p.wait()
    f.write(f"=== exit {rc} at {dt.datetime.now():%Y-%m-%dT%H:%M:%S}\n")
