# Spotify playback analysis: one-time setup

You only need this for tracks you don't own as files. Everything else works without it.

1. **Create a Spotify developer app.**
   - Go to https://developer.spotify.com/dashboard → Create app.
   - Redirect URI: `http://127.0.0.1:8765/callback`. Spotify rejects `localhost`.
   - API: Web API.

   Since February 2026, Spotify only allows Development Mode apps for owners with Premium.
2. **Add the Client ID to your toolkit config.** Edit `%APPDATA%\ReaperToolkit\config.json` and add
   `"spotify_client_id": "<your client id>"`. There is no client secret, because the login uses PKCE.
3. **Log in:** `python -m tk_glue.profiles spotify-login`. This opens your browser once. The token is
   stored in `%APPDATA%\ReaperToolkit\spotify_token.json`, which stays local and is not synced.
4. **Before each run, in the Spotify desktop app:**
   - Settings → Playback → **Normalize volume: off**.
   - **Equalizer: off.**
   - **Crossfade: off.**
   - Streaming quality: the highest option.
   - Close other apps that make sound. The capture records everything on the default output device.

   `python -m tk_glue.profiles preflight` checks Spotify's prefs file for normalization, EQ, crossfade and
   quality.
5. **Run:** `python -m tk_glue.profiles analyze --playback --until 07:30`
   - It plays one track at a time in the Spotify app at volume 100.
   - Your speakers will play it. Turn the monitors down: the capture is digital and unaffected.
   - You can stop it any time and rerun; it resumes where it stopped.

The toolkit never downloads, decrypts or stores Spotify audio. Spotify plays the audio in its own app. The
toolkit reads what the sound card is playing, analyzes it in memory, and keeps only the numbers.

## No Client ID: the Spotify app via Windows media controls (added 2026-11-20)
`analyze --playback` uses this route automatically when there is no `spotify_client_id` (or force it with
`--player smtc`). Code: `glue/tk_glue/profiles/smtc_player.py` and `scripts/lib/spotify-play-row.ps1`.

**How it starts and follows a song:**
- **Start:** it opens the song's `spotify:track:` link, which makes the Spotify app navigate to it. It then
  presses that song's own row button ("Play <title> by <artists>") through Windows UI Automation. Opening the link
  alone sometimes starts the song and sometimes just resumes whatever was loaded, which I measured.
- **Follow:** Windows' media session gives title, artist, playing/paused and position. The position updates every
  1–2 s with an exact timestamp and is extrapolated in between. The song is confirmed by matching title and
  artist against the liked-songs entry, and paused at the end (the pause is confirmed).
- **Audio:** captured to RAM by the loopback analyzer, the same as before. Nothing is ever written or downloaded.

**Before a run:**
- Normalization off, crossfade and EQ off, and the highest streaming quality. Your prefs file already shows all
  of these.
- **Spotify's own volume slider at maximum.** The Web API used to set this; the media controls can't. The run
  reads it from Spotify's prefs file (`app.player.volume`) and refuses to start below 100%. Spotify writes that
  file with a delay, so after moving the slider, quit and reopen Spotify.
- The Spotify app open on this PC. It will play audibly during the run, and anything else making sound would be
  captured too.

**Measured (2026-11-20):** two picks by different artists, shortened to 24 s each. Both were found and played,
20 s analysed each, playback-vs-capture drift ≤ 26 ms, no dropouts.
