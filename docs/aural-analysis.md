# Rhythm, harmony and comparisons

> **In brief.** Once a recording has an `.aural` store (or from verified local
> audio), you can summarize competing tempos without collapsing half-time or
> double-time counts, check for metric aliasing ("tempo folds"), zoom out across
> contiguous phase segments and multi-bar/multi-meter phrase cycles when local
> cues are ambiguous, track gradual live or analog tempo drift, derive
> split-register and multi-scale harmonic hypotheses, compare two sibling
> editions bar by bar, and audit multi-source layers or transitions. Every
> output keeps its evidence label and never authorizes an automatic edit.

For the store format and build profiles, see
[inside an `.aural` store](aural-format.md). For authored scores, lyrics and
MIDI bridges, see [scores, passages and bridges](aural-scores-and-bridges.md).

## Rhythm, tempo folds and groove feel

Periodic recordings rarely have just one mathematically plausible beat grid.
A tempo detector can easily lock onto a `3:4`, `4:3`, `3:2` or `5:8`
subdivision — or confuse a backbeat with beat one. AURAL keeps those competing
readings visible instead of silently forcing one answer.

| Provider | Read only | What it measures |
|---|---|---|
| `aural_tempo_summary` | yes | Summarizes `rhythm.tempo` and cross-crop `rhythm.grid` hypotheses without pooling incompatible `1x`, `1/2x`, `2x` or `4:3` counting families; reports `recommended_bpm` and polyrhythm-safe drift classification |
| `check_tempo_fold_sanity`, `detect_tempo_fold_autocorr` | yes | Checks a candidate BPM against 1-, 2-, 4- and 8-bar percussive autocorrelation across `0.75x`, `1.0x`, `1.333x`, `1.5x` and `5:8` ratios to flag metric aliasing (`pocket.tempo-fold-check/v1`) |
| `aural_groove_feel`, `analyze_groove_feel_and_brightness` | yes | Measures `four_on_floor_score`, high-band (`1.4–9 kHz`) `triplet_ratio` and spectral `brightness_db` (`1.4–9 kHz` vs `40–140 Hz`, `pocket.aural-groove-feel/v1`) to distinguish straight, broken and swung/triplet feels |
| `score_bar1_beat1_parity`, `verify_kick_step0_lock` | yes | Scores quarter-note bar rotations (`q` in `0..3`) and checks low-band (`<= 140 Hz`) transient alignment at step 0 (`pocket.bar1-parity/v1`, `pocket.kick-step0-lock/v1`) |
| `scan_grid_phase_continuity` | yes | Scans rolling bar-grid phase continuity (`window_bars`, `hop_bars`, `beats_per_bar`) across a recording and flags discrete internal beat or turnaround phase resets (`pocket.grid-phase-continuity/v1`) |
| `resolve_cue_downbeat_zoom_out` | yes | Resolves a cue passage's Bar-1 Beat-1 (`q` in `0..3`) and step-0 phase by zooming out across its contiguous phase segment when cue-local parity confidence is low, with guards for syncopated/2-step patterns and half-time backbeats (`pocket.cue-downbeat-zoom/v1`) |
| `certify_recording_phrase_grid` | yes | Evaluates whole-recording Bar-1 Beat-1 (`1.1.1`), multi-bar phrase origin (`phrase_bars`) and competing `16`-, `14`- and `12`-step bar-cycle hypotheses (`4/4`, `7/8`, `3/4` / `6/8`) without mutating audio (`pocket.phrase-grid-certification/v1`, `automatic_edit_authorized: false`) |
| `estimate_phase_histogram_bpm` | yes | Estimates fine steady tempo (`0.005` BPM resolution) via a 48-bin low-band (`60–240 Hz`) attack-flux phase histogram within explicit `bpm_min` / `bpm_max` bounds so extreme tempos do not fold to half or double time (`pocket.phase-hist-bpm/v1`) |
| `lock_kick_and_clap_grid` | yes | Solves Beat-1 start time and two-endpoint linear warp anchors by pairing `80–260 Hz` low-end attack punch with `900–4500 Hz` Beat-2/Beat-4 backbeat parity (`pocket.kick-clap-grid-lock/v1`) |
| `compute_drift_tracked_warps` | yes | Computes segmented multi-point warp markers (`segment_bars`, `max_segment_correction_ms`) tracking gradual live-performance, tape or vinyl tempo drift across long spans (`pocket.drift-tracked-warps/v1`) |
| `aural_cue_candidates` | yes | Ranks evolving groove-sustaining windows using Beat-1 energy gates, spectral novelty and optional harmonic fit (`pocket.aural-cue-candidates/v1`) |
| `compute_beat_locked_warps`, `compute_zero_phase_grid_lock` | yes | Computes adaptive beat-locked warp markers and zero-phase Beat-1 drift diagnostics from AURAL evidence or local audio |
| `analyze_grid_stability` | yes | Evaluates phrase-by-phrase beat-folded onset stability (`pocket.grid-stability/v1`) across any recording — reporting steady-BPM linear drift (`linear_drift_ms`, `implied_bpm`), sub-sine-immune `200–6000 Hz` percussive attack drift and masking (`perc_implied_bpm`, `sub_sine_masking`), mid-recording or outro offbeat/rubato breakdown shifts, Beat-2/Beat-4 mid-high (`800–5500 Hz`) backbeat vs. low-band sub-bloom phase divergence (`backbeat_sub_divergence`), and advisory `recommended_trim_beats` (`automatic_edit_authorized: false`) |

None of these providers certifies musical beat one. Syncopated intros, pickup
measures and metric modulations stay open hypotheses for a person to confirm.

## Enrichment and harmonic hypotheses (`aural_enrich`)

`aural_enrich` derives a **new child `.aural` edition** from an existing store
and its verified audio file, leaving the parent untouched:

```python
from pocket_music import aural_enrich

enriched = aural_enrich(
    path="private/recording.aural",
    audio_path="recording.wav",
    output_path="private/recording-harmony.aural",
    harmony_profile="jazz_v1",
)
```

Depending on the options you pass, `aural_enrich` adds:

- **Fundamental frequency (`pitch.f0`)** and **acoustic change boundaries
  (`structure.boundary`)** over the chosen `[start_frame, end_frame)` span.
- **Chord hypotheses (`harmony.chord`)** under either:
  - `triad_v1`: lightweight triad templates on chroma windows, or
  - `jazz_v1` (`pocket.harmony.jazz-chords/v1`): anti-aliased multi-rate
    Brown-Puckette CQT/VQT analysis with global tuning estimation, split
    bass (`36.7–130.8 Hz`) and upper-register (`164.8–2637 Hz`) chroma,
    12 extended chord qualities (144 templates), slash-bass detection,
    low-register uncertainty flags and explicit abstention when harmony is
    ambiguous.
- **Aligned stems** (`stems_path`) and **attributed annotations**
  (`annotations_path`).

## Comparing recordings and sibling editions

| Provider | Read only | What it compares |
|---|---|---|
| `aural_compare_editions` | yes | Compares two sibling `.aural` editions bar by bar or slice by slice (`score_measures`, `harmony_spans`, `fixed_seconds` or `explicit`) across chord symbols, split-register chroma, v2 spectral bands and optional melody masking (`pocket.aural-compare/v1`) |
| `aural_harmonic_compatibility` | yes | Compares whole-recording chroma profiles between two `.aural` editions and classifies tonal-center relationships (`pocket.aural-harmonic-compatibility/v1`, safely returning `"atonal"` / `"neutral"` on unpitched percussion or noise material) |
| `resolve_tonal_context_zoom_out` | yes | Resolves local versus multi-scale zoomed-out tonal context (`pocket.tonal-context-zoom/v1`) when a short or sparse passage has low tonal specificity (such as a bare root-and-fifth drone, monophonic riff or `<= 3` active pitch classes), intersecting candidate diatonic collections and flagging internal modulations (`automatic_edit_authorized: false`) |
| `recommend_harmonic_pitch_shift` | yes | Ranks integer semitone shifts (`semitone_range`, with naturalness penalty for larger transpositions) aligning a pitched layer against a host chroma profile without authorizing automatic pitch edits |

`aural_compare_editions` is useful whenever you are comparing two arrangements,
two takes, a reharmonization against an original, or two mastering revisions
anchored to the same musical grid.

## Multi-source layer and transition audits

When two audio sources overlap — whether an overdub over a backing track, a
layered instrumental part, or a transition between two tracks in a set — AURAL
measures physical alignment and spectral masking directly from audio prints:

| Provider | Read only | What it measures |
|---|---|---|
| `aural_layer_audit` | yes | Audits a host recording against a proposed overdub or layer (including independent `host_start_sec`, `layer_start_sec` and `duration_sec` offsets) for sub-sixteenth phase lock, chroma clash (including split-third modal contradictions over a shared tonic, exclusive color-tone semitone collisions and low-tonality percussion gating), `300–3500 Hz` midrange crowding (with `recommended_host_mid_duck_db`), `< 125 Hz` low-end continuity and groove preservation |
| `measure_overlap_flams` | yes | Cross-correlates beat-folded percussive envelopes across two overlapping passages (`pocket.overlap-flams/v1`) to measure `flam_lag_ms`, sub-sixteenth-bounded `200–6000 Hz` percussive lag (`perc_lag_ms`, `perc_flam_flag`), half-bar Beat-1/Beat-3 displacement (`beat1_beat3_swap_risk`), `500–3500 Hz` midrange transient collisions (`mid_snare_collision_flag`), and `> 5 kHz` simultaneous upper-register hat/cymbal competition (`upper_register_clash_flag`) |
| `aural_handoff` | yes | Measures a scored transition cue against aligned master and individual source/deck prints (`pocket.handoff-band-envelope/v2`: `sub_kick` 32–170 Hz, `low_mid` 180–500 Hz, `vocal_lead` 1000–4000 Hz, `hi_hat_air` 4800–12000 Hz, steep `<= 150 Hz` kick-flam lag, energy-weighted vocal masking and optional A/B comparison against a second rendition) |
| `aural_handoff_batch` | yes | Evaluates multiple scored cues in one manifest while hashing each physical audio print only once |

## What these analyses do not claim

- Tempo-fold checks, groove feel ratios and Beat-1 parity scores are heuristic
  measurements; they never override a music maker's count.
- Chroma similarity does not prove two recordings are in the same key or will
  sound good together.
- Passing a layer or handoff audit checks physical overlap, phase lag and
  spectral crowding — never whether a musical choice feels right.
