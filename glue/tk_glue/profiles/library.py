"""Liked-songs CSV import, genre-family assignment, untagged suggestions and representative picks.

Everything here is deterministic: same CSV + same families file -> same output, byte for byte.
Only metadata is used (tags, artists, years and the CSV's Spotify audio-feature columns). No audio.
"""
from __future__ import annotations

import csv
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .config import FAMILIES_FILE

FEATURES = ["Danceability", "Energy", "Loudness", "Speechiness", "Acousticness", "Instrumentalness", "Valence"]

# Live-recording detection. Title/album patterns are deliberately narrow so "Live Forever" or
# "Live Wire" are not excluded; Spotify's own Liveness > 0.8 ("strong likelihood the track is live")
# catches the rest.
_LIVE_TITLE = re.compile(r"[\(\[\-–—]\s*live\b|\blive (at|from|in|on|session|version|recording|performance)\b|"
                         r"\bunplugged\b|\bin concert\b|\blive\s*[\)\]]", re.I)
_LIVE_ALBUM = re.compile(r"^live\b|\blive$|\blive (at|from|in)\b|\bunplugged\b|\bin concert\b|\(live\)", re.I)


@dataclass
class Track:
    uri: str
    isrc: str
    title: str
    album: str
    artists: list[str]
    year: int | None
    duration_ms: int
    tags: list[str]
    features: dict[str, float]
    liveness: float
    label: str = ""
    family: int | None = None          # from tags (or confirmed suggestion)
    family_source: str = ""            # "tags" | "confirmed" | ""
    tag_votes: dict = field(default_factory=dict)

    @property
    def id(self) -> str:
        return self.uri.rsplit(":", 1)[-1]

    @property
    def artist(self) -> str:
        return self.artists[0] if self.artists else ""

    def is_live(self) -> bool:
        return bool(_LIVE_TITLE.search(self.title) or _LIVE_ALBUM.search(self.album) or self.liveness > 0.8)


def _f(v: str) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return float("nan")


def read_liked_csv(path) -> list[Track]:
    """Reads an Exportify-style liked-songs CSV (columns as in the user's export)."""
    out = []
    with open(path, encoding="utf-8-sig", newline="") as fh:
        for r in csv.DictReader(fh):
            year = None
            m = re.match(r"(\d{4})", r.get("Release Date") or "")
            if m:
                year = int(m.group(1))
            out.append(Track(
                uri=r["Track URI"], isrc=(r.get("ISRC") or "").strip(), title=r["Track Name"], album=r["Album Name"],
                artists=[a.strip() for a in (r["Artist Name(s)"] or "").split(";") if a.strip()],
                label=(r.get("Record Label") or "").strip(),
                year=year, duration_ms=int(float(r["Duration (ms)"] or 0)),
                tags=[g.strip().lower() for g in (r.get("Genres") or "").split(",") if g.strip()],
                features={k: _f(r.get(k)) for k in FEATURES}, liveness=_f(r.get("Liveness")),
            ))
    return out


# ---------------------------------------------------------------- families
class Families:
    def __init__(self, path: Path = FAMILIES_FILE):
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        self.names = {f["id"]: f["name"] for f in d["families"]}
        self.exact = {t: f["id"] for f in d["families"] for t in f["tags"]}
        self.keywords = [(k, fid) for k, fid in d["keyword_order"]]

    def tag_family(self, tag: str) -> int | None:
        if tag in self.exact:
            return self.exact[tag]
        for k, fid in self.keywords:
            if k in tag:
                return fid
        return None

    def vote(self, tags: list[str]) -> tuple[int | None, dict]:
        votes, first = Counter(), {}
        for i, t in enumerate(tags):
            fid = self.tag_family(t)
            if fid is not None:
                votes[fid] += 1
                first.setdefault(fid, i)
        if not votes:
            return None, {}
        top = max(votes.values())
        winner = min((fid for fid, n in votes.items() if n == top), key=lambda f: first[f])
        return winner, dict(sorted(votes.items()))


def assign_families(tracks: list[Track], fam: Families, confirmed: dict[str, int] | None = None) -> dict:
    """Sets track.family from tags; applies user-confirmed families for untagged tracks. Returns a summary."""
    unmapped = Counter()
    for t in tracks:
        t.family, t.tag_votes = fam.vote(t.tags)
        t.family_source = "tags" if t.family else ""
        for g in t.tags:
            if fam.tag_family(g) is None:
                unmapped[g] += 1
        if t.family is None and confirmed and t.uri in confirmed:
            t.family, t.family_source = confirmed[t.uri], "confirmed"
    return {"tracks": len(tracks),
            "by_family": {fid: sum(1 for t in tracks if t.family == fid) for fid in sorted(fam.names)},
            "untagged": sum(1 for t in tracks if not t.tags),
            "tagged_but_unmapped": sum(1 for t in tracks if t.tags and not t.tag_votes),
            "unmapped_tags": unmapped.most_common()}


# ---------------------------------------------------------------- untagged suggestions
def _feature_matrix(tracks):
    X = np.array([[t.features[k] for k in FEATURES] for t in tracks], dtype=float)
    return X


def _standardize(Xref, *others):
    mu = np.nanmean(Xref, axis=0)
    sd = np.nanstd(Xref, axis=0)
    sd[sd == 0] = 1.0
    f = lambda X: np.nan_to_num((X - mu) / sd)
    return (f(Xref),) + tuple(f(X) for X in others)


def knn_vote(Xref, yref, Xq, k=15):
    """Majority vote among the k nearest tagged tracks (Euclidean on standardized features).
    Returns (family, share). Ties -> lowest family id. Chunked to bound memory."""
    fam, share = [], []
    for i in range(0, len(Xq), 512):
        d = ((Xq[i:i + 512, None, :] - Xref[None, :, :]) ** 2).sum(-1)
        idx = np.argsort(d, axis=1, kind="stable")[:, :k]
        for row in yref[idx]:
            c = Counter(row.tolist())
            top = max(c.values())
            f = min(x for x, n in c.items() if n == top)
            fam.append(int(f)); share.append(top / k)
    return fam, share


LABEL_MIN_TRACKS = 3


def suggest_untagged(tracks: list[Track], k=15) -> list[dict]:
    """For tracks with no family: (1) an artist on the track also appears on tagged tracks -> that artist's
    majority family; else (2) the record label has >= LABEL_MIN_TRACKS tagged tracks -> the label's majority
    family; else (3) k-nearest tagged tracks on Spotify audio features."""
    tagged = [t for t in tracks if t.family_source == "tags"]
    todo = [t for t in tracks if t.family is None]
    by_artist = defaultdict(Counter)
    for t in tagged:
        for a in t.artists:
            by_artist[a.lower()][t.family] += 1
    Xref, Xq = _standardize(_feature_matrix(tagged), _feature_matrix(todo)) if todo else (None, None)
    yref = np.array([t.family for t in tagged])
    kf, ks = knn_vote(Xref, yref, Xq, k) if todo else ([], [])
    out = []
    by_label = defaultdict(Counter)
    for t in tagged:
        if t.label:
            by_label[t.label.lower()][t.family] += 1
    for t, f_knn, s_knn in zip(todo, kf, ks):
        c = Counter()
        for a in t.artists:
            c.update(by_artist.get(a.lower(), {}))
        lc = by_label.get(t.label.lower(), Counter()) if t.label else Counter()
        if c:
            top = max(c.values())
            f = min(x for x, n in c.items() if n == top)
            out.append({"track": t, "family": f, "confidence": round(top / sum(c.values()), 3), "method": "artist"})
        elif sum(lc.values()) >= LABEL_MIN_TRACKS:
            top = max(lc.values())
            f = min(x for x, n in lc.items() if n == top)
            out.append({"track": t, "family": f, "confidence": round(top / sum(lc.values()), 3), "method": "label"})
        else:
            out.append({"track": t, "family": f_knn, "confidence": round(s_knn, 3), "method": "knn"})
    return out


def label_holdout_accuracy(tracks: list[Track]) -> tuple[float, int]:
    """Leave-one-out: how often the label-majority rule reproduces a tagged track's family. (accuracy, n tested)"""
    tagged = [t for t in tracks if t.family_source == "tags" and t.label]
    by_label = defaultdict(Counter)
    for t in tagged:
        by_label[t.label.lower()][t.family] += 1
    hits = n = 0
    for t in tagged:
        c = by_label[t.label.lower()].copy()
        c[t.family] -= 1
        if sum(c.values()) >= LABEL_MIN_TRACKS:
            top = max(c.values())
            n += 1
            hits += min(x for x, v in c.items() if v == top) == t.family
    return (hits / n if n else 0.0), n


def knn_holdout_accuracy(tracks: list[Track], k=15, folds=5) -> float:
    """How often feature-kNN reproduces the tag-derived family on tagged tracks (k-fold, deterministic)."""
    tagged = [t for t in tracks if t.family_source == "tags"]
    X = _feature_matrix(tagged)
    y = np.array([t.family for t in tagged])
    hits = 0
    for f in range(folds):
        test = np.arange(len(tagged)) % folds == f
        Xr, Xq = _standardize(X[~test], X[test])
        pred, _ = knn_vote(Xr, y[~test], Xq, k)
        hits += int((np.array(pred) == y[test]).sum())
    return hits / len(tagged)


def write_untagged_review(suggestions, fam: Families, path: Path):
    """CSV for the user: fill 'confirmed_family' (1-8, or 0 to leave out). Blank = not used."""
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["track_uri", "artist", "title", "year", "suggested_family", "suggested_name", "confidence", "method",
                    "confirmed_family"])
        for s in sorted(suggestions, key=lambda s: (s["family"], -s["confidence"], s["track"].artist.lower(), s["track"].uri)):
            t = s["track"]
            w.writerow([t.uri, ", ".join(t.artists), t.title, t.year or "", s["family"], fam.names[s["family"]],
                        s["confidence"], s["method"], ""])


def read_confirmations(path: Path, accept_min_confidence: float | None = None) -> dict[str, int]:
    """confirmed_family filled -> use it (0 = leave out). Optionally auto-accept suggestions at/above a confidence."""
    out = {}
    if not Path(path).exists():
        return out
    with open(path, encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            c = (r.get("confirmed_family") or "").strip()
            if c:
                if c != "0":
                    out[r["track_uri"]] = int(c)
            elif accept_min_confidence is not None and float(r["confidence"]) >= accept_min_confidence:
                out[r["track_uri"]] = int(r["suggested_family"])
    return out


# ---------------------------------------------------------------- picks
@dataclass
class PickRules:
    per_family: int = 25
    year_bins: int = 5
    max_per_artist: int = 2
    min_duration_s: float = 90.0     # skits/intros/interludes are not representative masters
    max_speechiness: float = 0.66    # Spotify: > 0.66 "probably made entirely of spoken words"
    loudness_mad_k: float = 3.0      # outlier if |L - median| > k * 1.4826 * MAD (per family and era)


def eligible(tracks: list[Track], fid: int, rules: PickRules, excluded: set[str] = frozenset()):
    """Returns (eligible tracks, {reason: count}) for one family."""
    pool = [t for t in tracks if t.family == fid]
    why = Counter()
    keep = []
    for t in pool:
        if t.uri in excluded:
            why["rejected by you"] += 1
        elif t.is_live():
            why["live"] += 1
        elif t.duration_ms < rules.min_duration_s * 1000:
            why["shorter than %ds" % rules.min_duration_s] += 1
        elif t.features["Speechiness"] > rules.max_speechiness:
            why["spoken word"] += 1
        else:
            keep.append(t)
    if keep:
        # Judged within each mastering era: a quiet 1975 master is normal for its time, not an outlier against a
        # family whose median is a 2020 master.
        from .builder import era_of
        groups = {}
        for t in keep:
            groups.setdefault((era_of(t.year) or {}).get("id"), []).append(t)
        out, ranges = [], []
        for g in groups.values():
            L = np.array([t.features["Loudness"] for t in g])
            med = float(np.median(L))
            mad = float(np.median(np.abs(L - med))) * 1.4826 or 1.0
            lo, hi = med - rules.loudness_mad_k * mad, med + rules.loudness_mad_k * mad
            out += [t for t in g if lo <= t.features["Loudness"] <= hi]
            ranges.append((lo, hi))
        n_out = len(keep) - len(out)
        if len(ranges) == 1:
            why["loudness outlier (outside %.1f..%.1f dB)" % ranges[0]] = n_out
        else:
            why["loudness outlier for its era"] = n_out
        keep = sorted(out, key=lambda t: t.uri)
    return keep, dict(why)


def select_picks(pool: list[Track], rules: PickRules) -> list[dict]:
    """Greedy, deterministic: closest to the family's feature median first, spread across release-year
    quantile bins (round robin) and artists (new artists before repeats, at most max_per_artist)."""
    if not pool:
        return []
    pool = sorted(pool, key=lambda t: t.uri)
    X = _feature_matrix(pool)
    Xs, = _standardize(X)
    med = np.median(Xs, axis=0)
    score = np.sqrt(((Xs - med) ** 2).sum(1))
    years = np.array([t.year or 0 for t in pool])
    known = years[years > 0]
    edges = np.unique(np.quantile(known, np.linspace(0, 1, rules.year_bins + 1)[1:-1])) if len(known) else np.array([])
    bins = np.searchsorted(edges, years, side="right")
    nb = len(edges) + 1
    used, per_artist, picks = set(), Counter(), []
    order = sorted(range(len(pool)), key=lambda i: (score[i], pool[i].uri))
    b = 0
    stalled = 0
    while len(picks) < min(rules.per_family, len(pool)) and stalled < nb:
        best = None
        for i in order:
            if i in used or bins[i] != b:
                continue
            a = pool[i].artist.lower()
            if per_artist[a] >= rules.max_per_artist:
                continue
            key = (per_artist[a], score[i], pool[i].uri)
            if best is None or key < best[0]:
                best = (key, i)
        if best is None:
            stalled += 1
        else:
            stalled = 0
            i = best[1]
            used.add(i)
            per_artist[pool[i].artist.lower()] += 1
            t = pool[i]
            picks.append({"track": t, "score": round(float(score[i]), 3), "year_bin": int(bins[i])})
        b = (b + 1) % nb
    return picks


def make_all_picks(tracks, fam: Families, rules: PickRules, excluded=frozenset()):
    res = {}
    for fid in sorted(fam.names):
        pool, why = eligible(tracks, fid, rules, excluded)
        res[fid] = {"name": fam.names[fid], "in_family": sum(1 for t in tracks if t.family == fid),
                    "eligible": len(pool), "excluded": why, "picks": select_picks(pool, rules)}
    return res


def write_picks_review(allpicks, path: Path):
    """CSV the user approves: set 'approved' to 'no' to drop a pick (the next-best replacement is added on 'approve')."""
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["family", "family_name", "rank", "track_uri", "artist", "title", "album", "year", "spotify_loudness_db",
                    "approved"])
        for fid, r in allpicks.items():
            for n, p in enumerate(r["picks"], 1):
                t = p["track"]
                w.writerow([fid, r["name"], n, t.uri, ", ".join(t.artists), t.title, t.album, t.year or "",
                            t.features["Loudness"], "yes"])


def read_picks_review(path: Path):
    with open(path, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    approved = [r for r in rows if (r["approved"] or "").strip().lower() not in ("no", "n", "0", "false")]
    rejected = {r["track_uri"] for r in rows} - {r["track_uri"] for r in approved}
    return approved, rejected
