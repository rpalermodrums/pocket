# Inside an .aural store

> **In brief.** An `.aural` file is a standard SQLite database with five small
> tables (`meta`, `layers`, `coverage`, `documents`, `records`) and a schema
> constraint that keeps measurements, hypotheses, authored decisions and
> listener notes apart. This page covers the file layout, build profiles, core
> query and audit tools, and how live captures are sealed into portable
> editions.

If you're new to AURAL, start with [what AURAL is](aural.md). For rhythm,
harmony and cross-edition tools, see
[rhythm, harmony and comparisons](aural-analysis.md).

## The five tables

Every `.aural` file (`pocket.aural/v1`, SQLite `application_id` `1096110657`,
`user_version` `1`) has the same compact layout:

| Table | Role |
|---|---|
| `meta` | Recording identity (`source.sha256`, `source.sample_rate`, channels, total frames), edition `recording_id`, parent lineage and vocabulary metadata |
| `layers` | Declared layer names (such as `signal.window` or `harmony.chord`), descriptions and maximum record span |
| `coverage` | Exact `[start_frame, end_frame)` intervals analyzed by each `(layer, producer)`. Queries report the covered union so uncovered gaps are never mistaken for absence |
| `documents` | Embedded complete evidence payloads (such as full [Peek](peek.md) reports, authored scores or stem manifests) referenced by record pointers |
| `records` | Time-indexed JSON records with `layer`, `producer`, `basis` (`measurement`, `hypothesis`, `authored` or `listener`), `start_frame` and `end_frame` |

Because `records` and `coverage` are indexed on `(layer, start_frame, ...)`,
agents and scripts can inspect any passage of an hour-long recording in
milliseconds without touching the original WAV or FLAC file.

## Standard layers

| Layer | Typical basis | What it holds |
|---|---|---|
| `signal.window` | `measurement` | Fixed-window broadband RMS, peak, stereo correlation, spectral centroid/flatness and band powers (`v1`: low/mid/high; `v2`: universal five-band `sub`, `low_mid`, `presence`, `brilliance`, `air`) |
| `signal.loudness` | `measurement` | Whole-recording and 16-second windowed ITU-R BS.1770-4 K-weighted LUFS, gated active RMS, sample peak, `p9995_dbfs`, 4× oversampled true peak and crest factor |
| `rhythm.attack` | `measurement` | Detected acoustic attacks or drum-band transients (`kick_attack` 45–125 Hz, `snare_clap` 800–4500 Hz) |
| `rhythm.tempo`, `rhythm.phase` | `hypothesis` | Candidate pulse rates, counting alternatives, local windows, drift and acoustic phase modes |
| `rhythm.grid`, `rhythm.phrase` | `hypothesis` | Cross-crop reconciled pulse grids (preserving competing `1x`, `1/2x`, `2x`, `4:3` families) and candidate bar/phrase boundaries |
| `harmony.chroma` | `measurement` / `hypothesis` | Pitch-class chroma energy profiles and optional tonal-center correlation hypotheses |
| `harmony.chord` | `hypothesis` / `authored` | Timed chord-symbol hypotheses (`triad_v1` or split-register `pocket.harmony.jazz-chords/v1`) or authored score chord tracks |
| `pitch.f0`, `pitch.note` | `hypothesis` / `authored` | Scoped fundamental frequency estimates, [Chalk](chalk.md) or learned note hypotheses, or embedded authored score notes |
| `structure.repeat`, `structure.boundary`, `structure.phrase` | `hypothesis` / `authored` | Recurring texture candidates, acoustic change points and rehearsal or form marks |
| `x.pocket.*` | varies | Pocket-specific extension layers such as `x.pocket.low_end_dropouts`, `x.pocket.handoff_measurements`, `x.pocket.live_capture` and `x.pocket.live_gap` |

## Build profiles (`aural_build`)

`aural_build` writes a new `.aural` edition to a fresh `output_path` and
refuses an existing path. Three profiles let you choose how much analysis to
run up front:

| Profile | Best for | What it computes |
|---|---|---|
| `musical` *(default)* | General music analysis, arranging, transcription prep and practice | Everything in `signal`, plus tiled [Peek](peek.md) crops indexed into `rhythm.attack`, `rhythm.tempo`, `rhythm.phase`, `harmony.chroma` and `structure.repeat`. Accepts optional `track_map_paths`, `annotations_path`, `note_hypotheses`, `include_drum_bands` and `signal_version="v2"` |
| `signal` | Fast loudness, dynamics and spectral checks on any recording | Whole-recording `signal.window` (`v1` or `v2`), `signal.loudness` (BS.1770-4 LUFS, true peak, crest factor) and `x.pocket.low_end_dropouts` |
| `dj_prep` | Single-pass rhythmic and beat-grid prep for beat-driven tracks | Single-pass decode combining `signal.window` v2 five-band spectra, `signal.loudness`, drum-band attacks (`kick_attack`, `snare_clap`), cross-crop `rhythm.grid`, `rhythm.phrase` and whole-track `harmony.chroma` |

## Core store and audit providers

Every provider is available from Python (`from pocket_music import ...`), the
CLI (`pocket <hyphenated-name> --spec args.json`) and MCP (`<underscore_name>`):

| Provider | Read only | What it does |
|---|---|---|
| `aural_build` | no | Create a portable `.aural` edition at a fresh path |
| `aural_inspect` | yes | Report recording identity, layers, producers, temporal coverage and optional vocabulary (`include_vocabulary=True`) |
| `aural_query` | yes | Page through records in one layer overlapping `[start_frame, end_frame)` with cursor pagination and reported covered frames |
| `aural_detail` | yes | Open an embedded source document or record by JSON pointer (`document_id` or `record_id` + `pointer`) |
| `aural_contrast` | yes | Compare measured broadband and band power across a `split_frame` boundary over `window_frames` |
| `aural_render_audit` | yes | Audit `signal.window` levels, contiguous silence spans (`silence_threshold_db`, `min_silence_sec`) and optional slot transitions without silent fallbacks |
| `aural_validate` | yes | Verify SQLite schema, interchange integrity, coverage bounds, coordinates and evidence links |

## Live capture sealing

When audio arrives from an in-flight recording stream rather than a finished
file, AURAL keeps a provisional capture clock separate from the final file
identity:

- **`aural_live_read`** tails committed `pocket.signal.live-runs/v1` signal
  windows and explicit `x.pocket.live_gap` records (where frames were dropped
  or paused) without extrapolating across gaps.
- **`aural_live_seal`** binds a finished capture to the verified output audio
  file's SHA-256 and writes a sealed, portable `.aural` edition at a fresh
  `output_path`.

Because every gap is recorded as an explicit uncovered interval on the clock,
downstream analysis never mistakes a capture dropout for musical silence.
