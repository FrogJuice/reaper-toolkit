"""GLUE MIDI analysis (Steps 6/7): off-grid notes, out-of-key notes, and clashes between MIDI tracks.

Same rules as the FLAG plugin (plugins/flag/FlagMidi.cpp), so both agree. Clashes need several tracks, which
FLAG (one track per instance) can't see, so FLAG gets them through the analysis sidecar.

Also a tiny Standard MIDI File reader/writer (no external dependencies).

CLI:
  python -m tk_glue.midi_analysis sidecar --map tracks.json --out project.tk-analysis.json [--bpm 120]
      [--types clash,timing,out_of_key] [--key auto|"E minor"] [--project path.rpp]
  tracks.json: [{"name": "Lead", "guid": "{...}", "mid": "lead.mid", "offset_qn": 0}, ...]
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import math
import struct
from dataclasses import dataclass, field
from pathlib import Path

NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
KK_MAJOR = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
KK_MINOR = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]
MAJOR = [1, 0, 1, 0, 1, 1, 0, 1, 0, 1, 0, 1]
MINOR = [1, 0, 1, 1, 0, 1, 0, 1, 1, 0, 1, 1]  # natural minor + raised 7th (harmonic minor)


def note_name(p: int) -> str:
    return f"{NOTE_NAMES[p % 12]}{p // 12 - 1}"


@dataclass
class Note:
    qn_start: float
    qn_end: float
    pitch: int
    velocity: int = 100
    channel: int = 0
    index: int = -1           # note index in the take/file (sorted by start, then pitch)
    track: str = ""
    track_guid: str = ""
    item_guid: str = ""
    take_guid: str = ""
    ticks_per_qn: float = 960.0
    t_start: float | None = None  # exact project times / tempo from REAPER (bridge); else derived from a constant bpm
    t_end: float | None = None
    bpm: float | None = None


@dataclass
class Key:
    tonic: int = 0
    minor: bool = False
    confidence: float = 0.0
    valid: bool = False

    @property
    def name(self) -> str:
        return f"{NAMES[self.tonic]} {'minor' if self.minor else 'major'}" if self.valid else "unknown"


def key_from_name(s: str) -> Key:
    parts = s.strip().split()
    t = NAMES.index(parts[0]) if parts[0] in NAMES else NOTE_NAMES.index(parts[0])
    return Key(t, len(parts) > 1 and parts[1].lower().startswith("min"), 1.0, True)


def _corr(h, prof, rot):
    ma, mb = sum(h) / 12, sum(prof) / 12
    num = da = db = 0.0
    for i in range(12):
        x, y = h[(i + rot) % 12] - ma, prof[i] - mb
        num += x * y; da += x * x; db += y * y
    return num / math.sqrt(da * db) if da > 0 and db > 0 else 0.0


def detect_key(notes: list[Note]) -> Key:
    """Krumhansl-Kessler, duration-weighted pitch classes. Same as FlagMidi.cpp detectKey."""
    h = [0.0] * 12
    for n in notes:
        h[n.pitch % 12] += max(0.0, n.qn_end - n.qn_start)
    if sum(h) <= 0 or len(notes) < 8:
        return Key()
    scores = []
    for idx in range(24):
        scores.append((_corr(h, KK_MAJOR if idx < 12 else KK_MINOR, idx % 12), idx))
    scores.sort(reverse=True)
    (r1, best), (r2, _) = scores[0], scores[1]
    conf = min(1.0, max(0.0, (r1 - r2) / 0.15 + 0.4)) * min(1.0, max(0.0, r1 / 0.6))
    return Key(best % 12, best >= 12, conf, True)


def in_key(pitch: int, k: Key) -> bool:
    d = (pitch - k.tonic) % 12
    return bool((MINOR if k.minor else MAJOR)[d])


def nearest_in_key(pitch: int, k: Key) -> int:
    for d in (1, 2):
        if in_key(pitch - d, k):
            return pitch - d
        if in_key(pitch + d, k):
            return pitch + d
    return pitch


# ---------------------------------------------------------------- flags
@dataclass
class MidiFlag:
    type: str            # timing / out_of_key / clash
    note: Note
    value: float         # ms (+ late), semitones (+ above nearest in-key), or clash interval in semitones
    unit: str
    confidence: float
    fix_kind: str = "none"
    fix_amount: float = 0.0
    fix_unit: str = ""
    detail: dict = field(default_factory=dict)


def tempo_ms_per_qn(bpm: float) -> float:
    return 60000.0 / bpm


def note_flags(notes: list[Note], key: Key | None, bpm: float, grid_per_quarter: float = 4, timing_ms: float = 15,
               check_key: bool = True) -> list[MidiFlag]:
    out = []
    for n in notes:
        g = round(n.qn_start * grid_per_quarter) / grid_per_quarter
        dev = (n.qn_start - g) * tempo_ms_per_qn(n.bpm or bpm)
        if abs(dev) > timing_ms:
            out.append(MidiFlag("timing", n, dev, "ms", 1.0, "midi_note_move", -(n.qn_start - g) * n.ticks_per_qn, "ppq",
                                {"note": note_name(n.pitch), "grid_qn": g, "bpm": bpm}))
        if check_key and key is not None and key.valid and not in_key(n.pitch, key):
            t = nearest_in_key(n.pitch, key)
            out.append(MidiFlag("out_of_key", n, n.pitch - t, "semitones", key.confidence, "midi_note_pitch", t - n.pitch,
                                "semitones", {"note": note_name(n.pitch), "key": key.name, "nearest": note_name(t)}))
    return out


CLASH_INTERVALS = (1, 13, 25)  # minor 2nd, minor 9th, minor 16th (a major 7th is a normal chord colour)
CLASH_MIN_OVERLAP_QN = 0.25    # ignore brief passing overlaps (a 16th note or less)


def clashes(tracks: dict[str, list[Note]], bpm: float) -> list[MidiFlag]:
    """Notes on DIFFERENT tracks that sound together for >= a 16th note at a minor-2nd/9th interval.
    Each clash gives one flag on each of the two notes (so each track's FLAG shows its side)."""
    out = []
    names = list(tracks)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            for n in tracks[a]:
                for m in tracks[b]:
                    ov = min(n.qn_end, m.qn_end) - max(n.qn_start, m.qn_start)
                    if ov < CLASH_MIN_OVERLAP_QN:
                        continue
                    iv = abs(n.pitch - m.pitch)
                    if iv not in CLASH_INTERVALS:
                        continue
                    conf = min(1.0, 0.6 + 0.4 * ov / 1.0)
                    for x, y, other in ((n, m, b), (m, n, a)):
                        out.append(MidiFlag("clash", x, float(iv), "semitones", conf, "none", 0.0, "",
                                            {"note": note_name(x.pitch), "clashing_track": other,
                                             "clashing_note": note_name(y.pitch), "overlap_qn": round(ov, 4),
                                             "clash_qn": round(max(n.qn_start, m.qn_start), 4)}))
    return out


# ---------------------------------------------------------------- SMF read/write (type 0/1, no tempo handling)
def _vlq(n: int) -> bytes:
    b = [n & 0x7F]
    n >>= 7
    while n:
        b.append(0x80 | (n & 0x7F))
        n >>= 7
    return bytes(reversed(b))


def write_mid(path: Path, notes: list[tuple[float, float, int, int]], ppq: int = 960, name: str = "") -> None:
    """notes: (qn_start, qn_end, pitch, velocity). Type 0, channel 0, no tempo event (REAPER uses the project tempo)."""
    ev = []
    for s, e, p, v in notes:
        ev.append((round(s * ppq), 1, 0x90, p, v))
        ev.append((round(e * ppq), 0, 0x80, p, 0))
    ev.sort(key=lambda x: (x[0], x[1]))
    data = bytearray()
    if name:
        nb = name.encode("ascii", "replace")
        data += b"\x00\xFF\x03" + _vlq(len(nb)) + nb
    last = 0
    for t, _, st, p, v in ev:
        data += _vlq(t - last) + bytes([st, p, v])
        last = t
    data += b"\x00\xFF\x2F\x00"
    path.write_bytes(b"MThd" + struct.pack(">IHHH", 6, 0, 1, ppq) + b"MTrk" + struct.pack(">I", len(data)) + bytes(data))


def read_mid(path: Path) -> list[Note]:
    """All notes of all tracks (type 0/1), positions in quarter notes. Ignores tempo (QN-based)."""
    b = Path(path).read_bytes()
    if b[:4] != b"MThd":
        raise ValueError("not a MIDI file")
    _, fmt, ntr, div = struct.unpack(">IHHH", b[4:14])
    if div & 0x8000:
        raise ValueError("SMPTE time division not supported")
    pos, notes, open_ = 14, [], {}
    for _ in range(ntr):
        while b[pos:pos + 4] != b"MTrk":
            pos += 8 + struct.unpack(">I", b[pos + 4:pos + 8])[0]
        ln = struct.unpack(">I", b[pos + 4:pos + 8])[0]
        p, end, t, run = pos + 8, pos + 8 + ln, 0, 0
        while p < end:
            d = 0
            while True:
                c = b[p]; p += 1
                d = (d << 7) | (c & 0x7F)
                if not c & 0x80:
                    break
            t += d
            st = b[p]
            if st == 0xFF:
                ln2 = 0; p += 2
                while True:
                    c = b[p]; p += 1
                    ln2 = (ln2 << 7) | (c & 0x7F)
                    if not c & 0x80:
                        break
                p += ln2
                continue
            if st in (0xF0, 0xF7):
                p += 1; ln2 = 0
                while True:
                    c = b[p]; p += 1
                    ln2 = (ln2 << 7) | (c & 0x7F)
                    if not c & 0x80:
                        break
                p += ln2
                continue
            if st & 0x80:
                run = st; p += 1
            hi, ch = run & 0xF0, run & 0x0F
            nd = 1 if hi in (0xC0, 0xD0) else 2
            d1 = b[p]; d2 = b[p + 1] if nd == 2 else 0
            p += nd
            if hi == 0x90 and d2 > 0:
                open_.setdefault((ch, d1), []).append((t, d2))
            elif hi == 0x80 or (hi == 0x90 and d2 == 0):
                lst = open_.get((ch, d1))
                if lst:
                    s, v = lst.pop(0)
                    notes.append(Note(s / div, t / div, d1, v, ch, ticks_per_qn=float(div)))
        pos = end
    notes.sort(key=lambda n: (n.qn_start, n.pitch))
    for i, n in enumerate(notes):
        n.index = i
    return notes


# ---------------------------------------------------------------- sidecar
def flag_to_json(f: MidiFlag, fid: str, bpm: float, offset_s: float = 0.0) -> dict:
    n = f.note
    spq = 60.0 / bpm
    d = {"id": fid, "track_guid": n.track_guid or "{00000000-0000-0000-0000-000000000000}", "track_name": n.track,
         "time_start_s": round(n.t_start if n.t_start is not None else offset_s + n.qn_start * spq, 6),
         "time_end_s": round(n.t_end if n.t_end is not None else offset_s + n.qn_end * spq, 6),
         "type": f.type, "source": "midi", "deviation": {"value": round(f.value, 3), "unit": f.unit},
         "confidence": round(f.confidence, 3), "detail": f.detail, "status": "open"}
    if n.item_guid:
        d["item_guid"] = n.item_guid
    if n.take_guid:
        d["take_guid"] = n.take_guid
    fix = {"kind": f.fix_kind}
    if f.fix_kind != "none":
        fix.update({"amount": round(f.fix_amount, 4), "unit": f.fix_unit, "midi_note_index": n.index})
    d["suggested_fix"] = fix
    return d


def sidecar(flags: list[dict], project: str, bpm: float, key: str | None = None, extra: dict | None = None) -> dict:
    doc = {"format": "tk.analysis", "version": 1,
           "generated": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "generator": "glue 0.1.0", "project": {"path": project, "tempo_bpm": bpm}, "flags": flags}
    if key:
        doc["project"]["key"] = key
    if extra:
        doc.update(extra)
    return doc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tk_glue.midi_analysis")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sidecar")
    s.add_argument("--map", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--bpm", type=float, default=120.0)
    s.add_argument("--types", default="clash")
    s.add_argument("--key", default="auto")
    s.add_argument("--project", default="")
    a = ap.parse_args(argv)
    tmap = json.loads(Path(a.map).read_text())
    base = Path(a.map).parent
    tracks: dict[str, list[Note]] = {}
    for t in tmap:
        notes = read_mid(base / t["mid"] if not Path(t["mid"]).is_absolute() else Path(t["mid"]))
        for n in notes:
            n.track, n.track_guid = t["name"], t["guid"]
            n.qn_start += t.get("offset_qn", 0.0); n.qn_end += t.get("offset_qn", 0.0)
            n.item_guid, n.take_guid = t.get("item_guid", ""), t.get("take_guid", "")
        tracks[t["name"]] = notes
    allnotes = [n for v in tracks.values() for n in v]
    key = detect_key(allnotes) if a.key == "auto" else key_from_name(a.key)
    types = set(a.types.split(","))
    flags: list[MidiFlag] = []
    if types & {"timing", "out_of_key"}:
        for v in tracks.values():
            flags += [f for f in note_flags(v, key, a.bpm) if f.type in types]
    if "clash" in types:
        flags += clashes(tracks, a.bpm)
    flags.sort(key=lambda f: (f.note.qn_start, f.note.track))
    js = [flag_to_json(f, f"g{i + 1:04d}", a.bpm) for i, f in enumerate(flags)]
    Path(a.out).write_text(json.dumps(sidecar(js, a.project or a.out, a.bpm, key.name), indent=1))
    print(f"{len(js)} flags, key {key.name} ({key.confidence:.2f}) -> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
