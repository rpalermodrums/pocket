# Offline Live set builder and audition

> **In brief.** Build a complete Ableton Live `.als` set offline from a
> declarative slot spec (`set_build_als`), with tempo terraces, two-endpoint
> overlap phase checks, Bar-1 Beat-1 parity verification, four-band DJ-deck
> register handoffs and native EQ8/Warp/BassMono tuning. Then stage fast
> transition-window audition plans (`set_audition_plan`) and run single-hash
> physical transition audits (`set_audition_review`). Saved sets describe
> control intent, renders establish physical output, and human listening stays
> a separate attributed record.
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
  window renders, breath/fermata pauses (`gap_before_beats > 0`) before a slot,
  third-deck auxiliary clips (`aux_clips`) with full offline render parity
  (`unwarped=True` free-time bridges across tempo jumps, `lpf_hz` / `lpf_cuts` /
  `hpf_cuts`, `reverb_throw` / `delay_throw` send throws and `duck_main_mids_db`
  main-deck midrange ducking), optional `loudness_mode="headroom_contour"` /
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

## Tempo terraces, phase lock, parity and pre-warped media

Four standalone helpers back `set_build_als` and are independently callable
from Python, CLI and MCP:

| Provider | Read only | What it does |
|---|---|---|
| `build_continuous_tempo_curve` | yes | Builds a piecewise-linear master tempo curve with multi-track tempo terraces, pre-overlap solo glides, constant-BPM overlap plateaus and optional `metric_mod_indices` |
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
  full-set audition renders (`render_full_set=True`, supporting open
  crest-preserving headroom at `-18.0 dBFS` RMS / `-1.50 dBFS` ceiling and an
  explicit `dsp_profile`). Pass `reconcile_als=True` after saving human tweaks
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
