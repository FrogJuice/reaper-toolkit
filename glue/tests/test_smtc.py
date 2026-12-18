"""Spotify-via-Windows-media-controls player: matching, ad detection, prefs checks (no Spotify needed)."""
from __future__ import annotations

from tk_glue.profiles import smtc_player as sp
from tk_glue.profiles.spotify_api import check_prefs


def test_same_track_matching():
    assert sp.same_track("A Dream in Static (feat. Daniel Tompkins)", "Earthside, Daniel Tompkins",
                         "A Dream in Static (feat. Daniel Tompkins)", "Earthside, Daniel Tompkins")
    assert sp.same_track("A Dream in Static (feat. Daniel Tompkins)", "Earthside, Daniel Tompkins", "A Dream in Static", "Earthside")
    assert sp.same_track("Outcry", "Dream Theater", "Outcry - 2011 Remaster", "Dream Theater")
    assert sp.same_track("Beyoncé", "X", "Beyonce", "X")
    assert not sp.same_track("Outcry", "Dream Theater", "Puzzle Box", "Haken")
    assert not sp.same_track("Intro", "Band A", "Intro", "Band B")


class FakePlayer(sp.SmtcPlayer):
    def __init__(self, meta, raw):
        self.meta, self._raw, self.current = meta, raw, None

    def raw(self):
        return self._raw


def test_state_identifies_our_track_and_ads():
    uri = "spotify:track:abc"
    p = FakePlayer({uri: ("Outcry", "Dream Theater")},
                   {"title": "Outcry", "artist": "Dream Theater", "status": sp.PLAYING, "position_s": 12.5, "end_s": 684.2, "app": "Spotify.exe"})
    p.current = uri
    st = p.state()
    assert st["uri"] == uri and st["is_playing"] and st["progress_ms"] == 12500 and st["type"] == "track"
    p._raw = {**p._raw, "title": "Puzzle Box", "artist": "Haken"}
    assert p.state()["uri"] == "other:Puzzle Box"
    p._raw = {**p._raw, "title": "Advertisement", "artist": ""}
    assert p.state()["type"] == "ad"
    p._raw = {**p._raw, "title": "", "artist": ""}          # Spotify switching tracks: not an ad, just not ours yet
    assert p.state()["type"] == "track" and p.state()["uri"] == "other:"
    p._raw = None
    assert p.state() == {"uri": None, "is_playing": False}


def test_prefs_volume_check():
    ok = {"audio.normalize_v2": "false", "audio.play_bitrate_enumeration": "5", "app.player.volume": "65535"}
    assert check_prefs(ok) == []
    probs = check_prefs({**ok, "app.player.volume": "48622"})
    assert len(probs) == 1 and "74%" in probs[0]


def test_non_latin_titles_match():
    from tk_glue.profiles.smtc_player import same_track
    jp = "\u30c8\u30fc\u30ad\u30e7\u30fc\u30ec\u30ae\u30fc"
    assert same_track(jp, "Masayoshi Takanaka", jp, "Masayoshi Takanaka")
    assert not same_track(jp, "Masayoshi Takanaka", "\u30d6\u30eb\u30fc\u30e9\u30b0\u30fc\u30f3", "Masayoshi Takanaka")
    assert same_track("Beyoncé", "x", "Beyonce", "x")
