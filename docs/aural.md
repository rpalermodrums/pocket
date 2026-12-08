# AURAL: whole-recording analysis

> **In brief.** AURAL packages measured signal, loudness, rhythm, harmony,
> score, lyric and handoff evidence for a whole recording into one portable
> `.aural` SQLite file (`pocket.aural/v1`). Build it once, query exact frame
> ranges without re-decoding audio, compare two sibling editions bar by bar, or
> audit a multi-deck handoff. Every row carries its evidence kind and source
> frame bounds, and nothing in an `.aural` store ever turns a measurement or
> hypothesis into a musical verdict.
>
> **Reach for it when** you want reusable whole-recording evidence across a
> track or full set, or when you want to bridge audio analysis with
> [record bags](record-bag.md), [MIDI material](midi.md) and the
> [offline set builder](set-builder.md). For a quick, zero-file check of one
> bounded passage, use [Peek](peek.md). **You need** a local WAV or FLAC file
> (or another format your installed libsndfile reads).

An `.aural` file is a self-contained SQLite database pinned to the recording's
complete-file SHA-256 and native sample rate. Every coordinate uses half-open
integer source frames `[start_frame, end_frame)`. Every layer records its
explicit **coverage**: zero rows inside an uncovered span never means absence.
Every record also separates four evidence kinds: `measurement`, `hypothesis`,
`authored` and `listener`. See [key ideas](concepts.md#four-kinds-of-evidence).

## Build and inspect a store

`aural_build` writes a new `.aural` file to a fresh `output_path` and never
overwrites an existing edition:

```python
from pocket_music.aural_build import aural_build
from pocket_music.aural_store import aural_inspect, aural_query

receipt = aural_build(
    path="recording.wav",
    output_path="recording.aural",
    profile="dj_prep",
    bpm_hint=128.0,
)
summary = aural_inspect(path="recording.aural")
page = aural_query(
    path="recording.aural",
    layer="signal.window",
    start_frame=0,
    end_frame=480000,
    limit=32,
)
```

Three build profiles match how much work you need:

| Profile | What it builds |
|---|---|
| `signal` | Whole-recording `signal.window` frames (`pocket.signal.rectangular/v1` or `v2`), `signal.loudness` (ITU-R BS.1770-4 K-weighted LUFS, gated RMS, `p9995_dbfs`, 4× oversampled true peak and crest factor) and `x.pocket.low_end_dropouts` |
| `musical` | Everything in `signal`, plus tiled [Peek](peek.md) crops indexed into `rhythm.attack`, `rhythm.tempo`, `rhythm.phase`, `harmony.chroma` and `structure.repeat` (with optional precomputed `track_map_paths`, `annotations_path` or `note_hypotheses`) |
| `dj_prep` | Single-pass decoding combining `pocket.signal.rectangular/v2` extended bands (`sub_power`, `low_mid_power`, `presence_power`, `brilliance_power`, `air_power`), `signal.loudness`, drum-band attacks (`kick_attack` 45–125 Hz, `snare_clap` 800–4500 Hz), cross-crop `rhythm.grid`, `rhythm.phrase` downbeat/phrase hypotheses and whole-track `harmony.chroma` |

## Core store and audit tools

Every provider is callable from Python, CLI (`pocket <hyphenated-name> --spec args.json`) and MCP (`<underscore_name>`):

| Provider | Read only | What it does |
|---|---|---|
| `aural_build` | no | Create a portable `.aural` edition at a fresh path |
| `aural_inspect` | yes | Report recording identity, evidence layers, producers, temporal coverage and optional vocabulary |
| `aural_query` | yes | Page through records in one layer overlapping `[start_frame, end_frame)` |
| `aural_detail` | yes | Open an embedded source document or record by JSON pointer |
| `aural_contrast` | yes | Compare measured broadband and band power across a `split_frame` boundary |
| `aural_render_audit` | yes | Audit `signal.window` levels, contiguous silence spans (`silence_threshold_db`, `min_silence_sec`) and slot transitions without silent fallbacks |
| `aural_validate` | yes | Verify interchange integrity, schema, coverage, coordinates and evidence links |

## Rhythm, tempo folds, groove feel and Bar-1 parity

Pocket keeps competing pulse families, groove feel and bar-phase rotations
visible instead of silently snapping to one guess.

| Provider | What it measures |
|---|---|
| `aural_tempo_summary` | Summarizes `rhythm.tempo` and cross-crop `rhythm.grid` hypotheses without pooling incompatible `1x`, `1/2x`, `2x` or `4:3` counting families; includes `recommended_bpm`, `160–190 BPM` prior scoring and polyrhythm-safe drift classification |
| `check_tempo_fold_sanity`, `detect_tempo_fold_autocorr` | Checks a candidate BPM against 1-, 2-, 4- and 8-bar percussive autocorrelation across `0.75x`, `1.0x`, `1.333x`, `1.5x` and `5:8` ratios to flag `3:4` or `5:8` tempo folds (`pocket.tempo-fold-check/v1`) |
| `aural_groove_feel`, `analyze_groove_feel_and_brightness` | Measures `four_on_floor_score`, high-band (`1.4–9 kHz`) `triplet_ratio` and spectral `brightness_db` (`1.4–9 kHz` vs `40–140 Hz`, `pocket.aural-groove-feel/v1`) to separate straight `4/4` and broken/shuffled grooves |
| `score_bar1_beat1_parity`, `verify_kick_step0_lock` | Scores all quarter-note bar rotations (`q` in `0..3`) and checks low-band (`<= 140 Hz`) kick alignment at step 0 (`pocket.bar1-parity/v1`, `pocket.kick-step0-lock/v1`) |
| `aural_cue_candidates` | Ranks evolving groove-sustaining cue windows using Beat-1 energy gates, spectral novelty and optional harmonic fit (`pocket.aural-cue-candidates/v1`) |
| `compute_beat_locked_warps`, `compute_zero_phase_grid_lock` | Computes adaptive beat-locked warp markers and zero-phase Beat-1 drift diagnostics from AURAL or local audio |

None of these tools authorizes an automatic edit or certifies musical beat one.
When a recording has syncopation, a picked-up intro or competing metric layers,
its hypotheses stay open for a person to confirm.

## Harmony, enrichment, scores and passages

You can derive child `.aural` editions without altering the parent file:

- **`aural_enrich`** creates a child edition with scoped pitch (`pitch.f0`),
  chord hypotheses (`harmony.chord` under `triad_v1` or `pocket.harmony.jazz-chords/v1`
  split-register CQT/VQT analysis with 12 extended jazz qualities and explicit
  abstention), acoustic change boundaries (`structure.boundary`), aligned stems
  and attributed annotations.
- **`aural_harmonic_compatibility`** compares whole-track chroma profiles
  between two `.aural` editions and classifies tonal-center relations
  (`pocket.aural-harmonic-compatibility/v1`). Chroma aggregates octaves and
  overtones; it is signal evidence, not a key proof or audition verdict.
- **`aural_compare_editions`** compares two sibling `.aural` editions bar by bar
  or slice by slice across chord symbols, split-register chroma, spectral bands
  and optional melody masking (`pocket.aural-compare/v1`).
- **`aural_score_attach`** and **`aural_score_export`** embed an authored
  polyphonic performance and written score (`pocket.aural-score/v1`) in a child
  edition and export the ensemble or individual parts to Standard MIDI, ABC and
  MusicXML.
- **`aural_passage_attach`** and **`aural_passage_search`** embed attributed,
  timed sung lines, listener feedback or annotations and search them with cited
  frame intervals.
- **`aural_to_material`** and **`material_to_aural_score`** bridge AURAL
  editions with Pocket's immutable [MIDI material](midi.md),
  [harmony progressions](harmony.md) and time-map stores in both directions.

## Handoff audits, layer audits and live capture sealing

| Provider | Purpose |
|---|---|
| `aural_handoff` | Measures one scored transition cue against aligned master and deck prints (`pocket.handoff-band-envelope/v2`: `sub_kick` 32–170 Hz, `low_mid` 180–500 Hz, `vocal_lead` 1000–4000 Hz, `hi_hat_air` 4800–12000 Hz, steep `<= 150 Hz` kick-flam lag, energy-weighted vocal masking, and optional comparison against a second rendition) |
| `aural_handoff_batch` | Audits multiple scored cues in one manifest while hashing each physical audio print only once |
| `aural_layer_audit` | Audits host audio against a proposed remix or overdub layer for sub-sixteenth phase lock, chroma clash, `300–3500 Hz` mid crowding, `< 125 Hz` sub-bass floor and groove preservation |
| `aural_live_read`, `aural_live_seal` | Tails committed live signal windows and declared gaps on a provisional capture clock (`pocket.signal.live-runs/v1`), then binds the finished capture to verified audio and seals a portable `.aural` edition |

## What AURAL does not claim

- A pulse fit can still be a half-time, double-time or subdivision reading.
- Chroma pools octaves and overtones; a named key, chord or played note
  requires an explicit authored claim.
- Spectral band energy in a stereo mix cannot identify which deck or instrument
  produced a sound unless separate deck prints are supplied.
- Clean `aural_render_audit`, `aural_handoff` or `aural_layer_audit` receipts
  are physical signal checks, never human listening approval.
