# Offline Live set builder and audition

> **In brief.** Build a complete Ableton Live `.als` set offline from a
> declarative slot spec (`set_build_als`), with tempo terraces, speed-invariant
> metric-modulation portal warps, two-endpoint overlap phase checks, Bar-1
> Beat-1 parity verification, four-band DJ-deck register handoffs and native
> EQ8/Warp/BassMono tuning. Preflight seam energy and K-weighted perceptual slot
> loudness before rendering, stage transition-window and open-headroom full-set
> audition plans (`set_audition_plan`), run multi-cue (`set_audition_review`),
> multi-slice (`audit_complex_set_execution`) and five-axis post-render
> (`set_render_audit`) physical audits, and package `.cue` / `_TRACKLIST.md`
> deliverables (`set_export_deliverables`). Saved sets describe control intent,
> renders establish physical output, and human listening stays a separate
> attributed record.
>
> **Reach for it when** you want to assemble or revise a multi-track Ableton
> Live arrangement reproducibly and inspect every transition before opening
> Live. **You need** a saved template `.als`, local recordings (ideally with
> `.aural` stores from [AURAL](aural.md)), and optional `ffmpeg` (`libsoxr` /
> `librubberband`) if you use pre-warped slot media or rough audition renders.

Unlike [Stitch](stitch.md) (which copies an existing Live set to compare one
bounded transition), `set_build_als` writes a fresh Ableton Live `.als` project
and sealed `build_manifest.json` (`pocket.set-build/v1`) into a new directory
from an explicit list of slots. Original recordings, templates and earlier
builds are never modified.

## Build a set offline (`set_build_als`)

```python
from pocket_music.set_build_als import set_build_als

receipt = set_build_als(
    template_als_path="template.als",
    output_dir="private/my-set-v1",
    project_name="MySet-v1",
    slots=slots,
    tempo_bpm=124.0,
    bass_mono_hz=120.0,
)
```

Key capabilities and safety guards built into `set_build_als`:

- **Declarative slot choreography:** Places each track with parent-anchored
  arrangement automation (`inject_float_windows_preserve_edges` and
  `merge_bool_pulses` so adjacent transitions or multi-clip sends on a shared
  bus never wipe earlier automation knots), verified `WarpMode`, `BassMono`
  (`bass_mono_hz`), `Eq8` parameters (including optional `low_mid_carve_db`
  280 Hz mud cuts) and send-FX returns (`return_fx`) whose delay/echo timing
  tracks local arrangement tempo. Supports zero-copy hardlink media staging
  (`staging_mode="hardlink"`, falling back safely across volumes) or spliced
  window renders, sub-beat fine phase nudges (`phase_trim_sec`), explicit
  piecewise `warp_markers`, breath/fermata pauses (`gap_before_beats > 0`)
  before a slot, third- and fourth-deck auxiliary clips (`aux_clips`,
  auto-allocating `Deck C` and `Deck D` when concurrent layers overlap) with
  full offline render parity (`unwarped=True` free-time bridges across tempo
  jumps, `lpf_hz` / `lpf_cuts` / `hpf_cuts`, `reverb_throw` / `delay_throw`
  send throws and zero-phase `duck_main_mids_db` main-deck midrange ducking),
  optional `loudness_mode="headroom_contour"` /
  `target_lufs_curve` (staging clip gain from interior played-span active-body
  RMS within Ableton Live's `[0.15, 2.0]` `SampleVolume` ceiling while
  protecting full-span `p9995` peaks), sparse-intro-aware overlap exit holds
  (`sparse_intro_hold=True`, holding the outgoing deck fuller past swap when an
  incoming overlap opening is `>= 4 dB` quieter than its post-overlap body),
  and `branch_name` / `parent_set_sha256` lineage.
- **Four-band DJ-deck register ownership:** Supports explicit transition styles
  — `harmonic_weave`, `rotary_groove_blend`, `stem_handoff`,
  `melodic_cadence_handoff`, `isolator_dub_wash`, `chapter_breath`,
  `harmonic_echo_clear` (alias `echo_tail_breath`, clearing tonal/bass tails via
  a timed high-pass and echo throw before an unaccompanied or acoustic entry),
  `subdivision_pivot` (with two-sided straight/triplet gating via
  `auto_subdivision_pivot`), `breakbeat_quick_blend` and `tight_hat_breakbeat`
  — keeping Low (`< 150 Hz`) and Mid (`250–3200 Hz`) register ownership clear
  across a phrase-locked Bar-1 swap rather than stacking competing low ends.
- **Dotted-rhythm metric modulations:** Declared `metric_mod_indices` support
  exact `4:3` (and related) tempo transitions with optional subtle high-passed
  dotted-16th rhythmic cueing leading into the new tempo's downbeat.
- **Safety checks before publishing:** Enforces sub-beat, integer-bar and
  endpoint clip guards, breakdown-collision checks (`allow_breakdown_collision=False`
  by default), entry and mid-seam energy-floor checks (`strict_energy_floor`),
  optional tempo-fold sanity gates (`strict_tempo_fold_check`), and automatic
  four-gate Live 12 XML verification ([`validate_als_integrity`](thread.md#offline-live-12-xml-integrity-check-validate_als_integrity)).

## Tempo terraces, portal warps, phase lock, parity and pre-warped media

Five standalone helpers back `set_build_als` and are independently callable
from Python, CLI, MCP and [Clasp](clasp.md):

| Provider | Read only | What it does |
|---|---|---|
| `build_continuous_tempo_curve` | yes | Builds a piecewise-linear master tempo curve with multi-track tempo terraces, pre-overlap solo glides, constant-BPM overlap plateaus and optional `metric_mod_indices` |
| `build_portal_speed_invariant_warps` | yes | Builds three-endpoint piecewise `WarpMarkers` (`pocket.portal-speed-invariant-warps/v1`) across an instant metric-modulation tempo portal (`pivot_rel_beat`, `bpm_pre`, `bpm_post`) so physical deck playback speed stays continuous without a mid-clip speed lurch |
| `solve_all_overlap_phases` | yes | Solves two-endpoint overlap phase and affine tempo-slope alignment across consecutive slots (`max_lag_ms=15.0`, dense `step_beats=4.0` markers) so beats stay locked across both halves of an overlap |
| `verify_bar1_beat1_parity` | yes | Scores quarter-note Bar-1 Beat-1 parity and low-band step-0 kick lock for a slot source before placement |
| `prepare_pitch_locked_slot_media` | no | Pre-warps a slot slice with beat-quantized integer-bar pre-roll (`quantized_pre_roll_beats`) and dense preserved Beat-1 warp markers (see [DSP adapters](dsp-adapters.md)) |

Finishing tempo glides during solo playback means overlapping decks always lock
at a single shared constant tempo across the entire transition window.

## Audition staging and multi-cue physical review

Once `set_build_als` writes `build_manifest.json`, pair it with
`set_audition_plan` and `set_audition_review`:

```python
from pocket_music.set_audition import set_audition_plan, set_audition_review

plan = set_audition_plan(
    build_manifest_path="private/my-set-v1/build_manifest.json",
    output_dir="private/my-set-v1/audition-plan",
    render_rough_preview=True,
    render_full_set=True,
    staging_mode="open_master",
)
review = set_audition_review(
    audition_plan_path=plan["audition_plan_path"],
    output_dir="private/my-set-v1/audition-review",
    bands_profile="four_band",
    flam_threshold_ms=12.0,
)
```

- **`set_audition_plan`** (`pocket.set-audition-plan/v1`): Extracts bounded
  transition windows (`pre_roll_beats`, `post_roll_beats`) from
  `build_manifest.json` and emits an `aural_handoff_batch` manifest
  (`pocket.aural-handoff-manifest/v1`). Works with official Ableton Live
  master/deck exports (`master_render_path`, `deck_render_paths`), master-only
  bounces (`master_only=True` when individual deck stems weren't exported), or
  opt-in offline rough transition previews (`render_rough_preview=True`) and
  full-set audition renders (`render_full_set=True`, supporting single-pass
  formant-preserved warping under `librubberband_mixed_formant/v1` and open
  crest-preserving headroom via `staging_mode="open_master"` at `-18.0 dBFS`
  RMS / `-1.50 dBFS` ceiling). Pass `reconcile_als=True` after saving human tweaks
  inside Ableton Live to parse updated `AudioTrack` clip `CurrentStart` /
  `CurrentEnd` bounds and `MainTrack` / `MasterTrack` tempo manual & automation
  points directly from the edited `.als` XML (refusing XML entity declarations,
  clip-count mismatches or reordered slots) so transition windows track actual
  edited timing, recording `als_reconciled: True`, `original_als_sha256` and
  `als_reconcile_summary` (`shifted_slot_count`, `tempo_reconciled`).
- **`set_audition_review`** (`pocket.set-audition-review/v1`): Runs single-hash
  multi-cue physical transition diagnostics (`aural_handoff_batch`) measuring
  four-band ownership, kick-flam lag (`flam_threshold_ms`), low-end collision,
  vocal masking, `master_only=True` broadband/four-band energy-hole and
  silence-gap checks (after verifying `master_render_sha256` against the
  physical bounce bytes), and optional branch-to-branch diffs
  (`compare_audition_plan_path`).
- **`verify_render_delivery`** (`pocket.render-delivery/v1`): Performs a
  read-only start-to-EOF delivery audit on a finished master or stem bounce —
  verifying expected duration, peak ceiling (`ceiling_dbfs`), dead interior or
  premature tail silence (`silence_floor_dbfs`, `max_interior_silence_sec`),
  zero non-finite samples, seam RMS/click step deltas (`seam_times_sec`), 32-bit
  FLAC `> 2 GiB` container safety, clean stream-accumulator resets on
  mid-stream `ffmpeg` fallback decoding, and optional macOS CoreAudio tail-seek
  decodability (`check_coreaudio_seek=True`).
- **`audit_transition_structure`** (`pocket.transition-structure/v1`): Runs a
  read-only per-bar (`ALL / SUB / HI`) structural and spectral-clash preflight
  directly on source slots before rendering — flagging delayed incoming dramatic
  downbeat drops (`delayed_incoming_drop`), outgoing late-overlap energy surges
  (`outgoing_late_surge_flag`), and simultaneous `> 5 kHz` upper-register
  percussion competition (`upper_register_competition_flag`), without
  authorizing automatic edits.
- **`measure_perceptual_slot_loudness`** (`pocket.perceptual-slot-loudness/v1`):
  Measures read-only ITU-R BS.1770 K-weighted plus stationary-bed (`p15`)
  perceptual loudness and `< 110 Hz` sub-over-body balance across planned slot
  spans — surfacing `uncalibrated_k_spread_db`, `excess_sub_flag`,
  `suggested_sub_shelf_db` and `suggested_gain_db` before rendering so heavy
  sub-bass tracks do not fool broadband RMS staging into muffling midrange and
  vocals (`automatic_edit_authorized: False`).
- **`check_seam_energy`** (`pocket.seam-energy-check/v1`): Runs a read-only
  source RMS preflight across planned transition exit/entry windows and
  `aux_clips` host spans (`low_rms_threshold_db`, `dip_below_body_db`) to catch
  beatless intros, quiet tails or mid-track breakdowns at transition seams
  before committing to a full render.
- **`audit_complex_set_execution`** (`pocket.complex-set-execution-audit/v1`):
  Audits `build_manifest.json` (plus an optional `rendered_wav_path` for
  post-swap sub-bass continuity) across four complex-arrangement axes:
  multi-slice (`overlap_slice_beats`) overlap chroma dissonance (catching
  mid-overlap chord clashes masked by single-vector averages), slice-by-slice
  third- and fourth-deck `aux_clips` consonance and cross-transition bridge
  coverage, mod-16 swap hypermeter alignment, and 4-beat physical deck-speed
  continuity across metric modulations (`speed_lurch_threshold_pct`).
- **`set_render_audit`** (`pocket.set-render-audit/v1`): Runs a read-only
  five-axis post-render physical DJ set audit over `build_dir`, `audition_dir`
  and the rendered WAV (with optional non-overwriting `json_out_path` report
  export): (1) 16-step `80–240 Hz` kick-punch and `5–14 kHz` hi-hat grid phase
  to detect half-beat (`8/16`) and sixteenth-note (`±1/16`) offsets, (2) Beat-1
  versus Beat-2/Beat-4 `1–4.5 kHz` backbeat parity, (3) mod-16 transition
  hypermeter and mid-slot discrete phase flips, (4) overlap tempo cohesion,
  beat-folded kick/percussive flam lag and mid-seam energy dips, and (5)
  rendered master RMS, crest factor, 4x oversampled true peak (`dBTP`) and
  isolated transient overs versus sustained mastering clipping. Supports
  rhythm-profile-aware grading (`four_on_floor`, `auto`, `broken_2step`,
  `halftime_beat3`, `amen_jungle`, `ambient_beatless` and per-slot
  `slot_rhythm_profiles`) and emits reviewable `phase_trim_ms` / `beat_shift`
  proposals without mutating audio. Three advisory-only dancefloor checks are
  on by default (each has a `check_*` switch): **`SECTION_PHASE_SHIFT`**
  compares the kick (or upbeat) beat phase in a slot's opening and closing
  quartile and, when they differ by about an eighth note (`0.40–0.60` beats,
  such as an extra half-beat inside a breakdown), reports the offset in beats
  and milliseconds with a proposed four-marker warp prescription (never
  applied); **`ABRUPT_ENDING_CUTOFF`** flags a master that is still above
  `-45 dBFS` RMS in its final `0.25 s`; and **`AUX_VOCAL_MUD_RISK`** flags two
  or more concurrent `aux_clips`, or a `duck_main_mids_db` of `-1.2` or deeper,
  over a primary slot's body window.
- **`set_master_render`** (`pocket.set-master/v1`): Writes a **new** club-mastered
  file from one stereo render (it never overwrites the source or an existing
  output). The chain is a `28 Hz` 4th-order subsonic high-pass; Mid/Side
  soundstage EQ (Mid low-punch peak near `54 Hz`, mud and box cuts near
  `255` / `430 Hz`, presence lift near `2.75 kHz`; Side mono-sub high-pass at
  `125 Hz`, mud cut near `310 Hz`, air shelf near `7.5 kHz`, and a small width
  trim) with a mono-PA correlation check (`min_mono_correlation`; the side is
  narrowed by up to `6 dB` if needed); glue compression whose detector is
  high-passed (`sidechain_hpf_hz`, default `135`) so sub-bass kicks do not pump
  the vocals; then K-weighted (BS.1770) loudness targeting (`target_lufs`,
  default `-8.75`), a soft-knee shaver and a 4x-oversampled lookahead true-peak
  limiter (`ceiling_dbtp`, default `-1.0`) with an optional cosine
  `tail_fade_sec`. The receipt reports `in_lufs`, `out_lufs`, `avg_vca_gr_db`,
  `max_vca_gr_db`, `max_tp_lim_gr_db`, `out_peak_dbtp`, `crest_db`,
  `mono_correlation_min` and a `pumping_warning` when the glue exceeds `4 dB`
  of gain reduction. These are measurements of the output file, not a listening
  verdict.
- **`set_export_deliverables`** (`pocket.set-deliverables/v1`): Packages
  non-overwriting post-render deliverables from `build_manifest.json` and
  `audition_plan.json` into a fresh `output_dir` — writing a sample-aligned
  `.cue` sheet, `_TRACKLIST.md` with transition timestamps and per-slot body RMS
  summary, and optional `ffmpeg` FLAC (`encode_flac=True`) and 320 kbps MP3
  (`encode_mp3=True`) encodes.

## Keeping evidence honest

- A generated `.als` file and `build_manifest.json` establish **declared
  control intent**; opening the `.als` in Ableton Live and exporting audio is
  still a supervised native step.
- An offline rough preview or full-set audition print is a fast diagnostic
  rendering under an explicit DSP profile, not a substitute for Ableton Live's
  own audio engine and native devices.
- Clean `set_audition_review` diagnostics record physical signal metrics only.
  `human_verdicts_recorded` remains `0` until a person listens to the actual
  rendered audio and records attributed feedback.
