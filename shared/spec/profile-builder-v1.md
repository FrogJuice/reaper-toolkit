# Profile builder v1 (Step 2)

Implementation: `glue/tk_glue/profiles/`. Input formats: `track_stats.v1`. Output: `profile.v1`.

## Families
`shared/config/families.v1.json` maps Spotify genre tags to 8 families. Each tag maps to one family: an exact
tag match comes first, then keyword substrings in the listed order. A track goes to the family with the
most mapped tags. A tie goes to the family whose tag comes first in the track's tag list. Tracks with no
mapped tags are "untagged".

### Untagged suggestions (for your confirmation, never applied silently)
1. **artist:** one of the track's artists appears on tagged tracks. The suggestion is that artist's
   majority family, and confidence is the share of that artist's tracks in it.
2. **label:** the record label has at least 3 tagged tracks. The suggestion is the label's majority family.
3. **knn:** the 15 nearest tagged tracks, measured on standardized Spotify audio features (danceability,
   energy, loudness, speechiness, acousticness, instrumentalness, valence). Confidence is the vote share.

Suggestions only count once you confirm them in `untagged_review.csv`. You can also run
`picks --accept-confident X` to accept every suggestion with confidence of X or more.

## Representative picks (per family, default 25)
**Exclusions:**
- Live recordings: a title or album pattern such as "(Live", "Live at/from/in", "Unplugged" or
  "In Concert", or Spotify Liveness above 0.8.
- Tracks shorter than 90 s.
- Speechiness above 0.66 (spoken word or skits).
- Loudness outliers: Spotify Loudness more than 3 × 1.4826 × MAD from the family median.
- Tracks you have rejected.

**Selection** is greedy and deterministic:
- The score is the distance to the family's median feature vector.
- Release years are split into 5 quantile bins, visited round-robin.
- Within a bin, the pick is the track whose artist has the fewest picks so far, then the lowest score,
  then the lowest URI.
- No artist gets more than 2 picks.

## Playback analysis (Spotify Web API + WASAPI loopback)
- **Audio stays in RAM.** It goes from the capture callback into a bounded queue and then into the
  analyzer. Nothing is written to disk. Only stats are stored.
- **Track boundaries** come from the API. For each poll, track start = capture position − progress × fs.
  The median of the first estimates is used. The analyzed window is [start + 2 s, start + duration − 2 s].
- **A take is rejected** on any of these:
  - an ad;
  - the track changing or stopping early;
  - capture overflow;
  - capture falling more than 0.5 s behind the wall clock (missing audio);
  - playback progress drifting more than 0.5 s from the capture clock (buffering);
  - more than 1.5 s of digital silence inside the window.

  Rejected tracks are retried on later runs, up to 3 attempts.
- **Calibration:** three tones at 100 Hz, 1 kHz and 10 kHz are played on the default output and captured
  back. The run is refused if their gains differ by more than 0.2 dB, which means something is colouring
  the output (an EQ or audio enhancement). The mean gain is corrected.
- **Spotify state:** the API sets Spotify's volume to 100%, shuffle off and repeat off. The prefs file is
  checked for normalization, EQ, crossfade and quality settings.
- **Resumable:** the job saves its state after every track and walks the families round-robin.

## Profile aggregation (deterministic)
- Entries are sorted by cache key. Numbers are rounded to 4 decimals. `created` is the newest
  `analyzed_at` among the inputs, so rebuilding from the cache is byte-identical.
- `spectrum.rel_db_*` is each band's power minus the track's integrated loudness. The mean and population
  std are taken across tracks. `rel_db_within_std` is the mean of the per-track std_db.
- **Band confidence** is the product of three factors:
  - availability share;
  - a spread term: 1 at a track-to-track std of 3 dB or less, falling linearly to 0 at 12 dB;
  - above 16 kHz, a codec term: 1 − 0.75 × the playback share.
- **Reliability** (family profiles only): `low` below 15 analyzed tracks, otherwise `ok`.

## Era profiles

- Each song's mastering era comes from its release year:
  - `classic`: before 2000;
  - `loudness-war`: 2000–2014;
  - `streaming`: 2015 and later.
- `build` writes one family profile per family covering all years. It also writes an era profile for each family and era with **at least 15 analysed songs**:
  - `kind: family`, the same `family_id`, plus an `era` object (`id`, `label`, `from_year`, `to_year`);
  - file name `family-N-<name>-<era label>.profile.json`.
- Picks come from `approved_picks.json`, `extended_picks.json` and `era_picks.json`. A song in several of these files counts once.
- Loudness outliers are judged within each era, so a quiet 1970s master isn't dropped for being quieter than a 2020 one.
- `marathon --eras` plays songs first from family/era groups below 25 analysed songs that have at least 15 picks. It interleaves across groups so they fill evenly.
