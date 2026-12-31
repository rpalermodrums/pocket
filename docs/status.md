# Status and direction

> **In brief.** Pocket is free and open source under AGPL-3.0-only
> ([licensing](../LICENSING.md)), public and in early development
> (`0.6.0`). Most of the toolkit — AURAL whole-recording stores, Chalk
> transcription and notation, Clasp local micro-app hosting, musical context
> and practice review, harmony and MIDI tools, stem isolation and explicit
> offline DSP — works locally with no DAW required. Ableton Live adapters are
> optional and narrowly qualified.

The current tagged version is `0.6.0`, following `0.5.0` (Pocket's first
release under AGPL-3.0-only; `0.4.0` was the last release under the MIT
License). The [changelog](../CHANGELOG.md) and
[0.6 release notes](releases/0.6.0.md) summarize what landed in this milestone. Pocket hasn't been published to
a package index yet, so install it from a checkout as described in
[your first experiment](getting-started.md). Its distribution name is
`pocket-music`; the unrelated package named `pocket` on PyPI is a different
project.

## Available now

**AURAL evidence backbone (no DAW needed).** Portable `.aural` SQLite editions
(`pocket.aural/v1`) store whole-recording signal bands, ITU-R BS.1770-4
loudness, drum/onset grids, tempo-fold and phrase grid-stability checks
(`analyze_grid_stability`), rolling phase-continuity scans, cue downbeat
zoom-out and multi-meter (`16`/`14`/`12`-step) phrase-grid certification
(`scan_grid_phase_continuity`, `resolve_cue_downbeat_zoom_out`,
`certify_recording_phrase_grid`), 48-bin phase-histogram BPM, kick/clap grid
lock and segmented analog/vinyl drift-tracked warp markers
(`estimate_phase_histogram_bpm`, `lock_kick_and_clap_grid`,
`compute_drift_tracked_warps`), groove feel, split-register chord hypotheses,
multi-scale tonal context zoom-out (`resolve_tonal_context_zoom_out`) and
integer semitone pitch-shift rankings (`recommend_harmonic_pitch_shift`),
bar-by-bar sibling edition comparisons, authored polyphonic scores (with MIDI,
ABC and MusicXML 4.0 export), timed lyrics/annotations, multi-source
layer/overlap-flam/handoff audits (`aural_layer_audit`, `measure_overlap_flams`,
`aural_handoff`), live capture sealing and bidirectional bridges with Pocket's
MIDI and harmony stores. See [what AURAL is](aural.md).

**Bounded audio analysis, transcription and stems (no DAW needed).**
[Peek](peek.md) inspects single bounded passages without writing files.
[Chalk](chalk.md) orchestrates multi-part source separation, role/clef
classification, monophonic/polyphonic/drum transcription (`tonal_focus`,
`horns_focus`, SHA-256-verified & crop-rebased `aural_reconcile`), feel-aware
MDL quantization and grand-staff engraving into `.aural` hypothesis editions
and MusicXML/ABC/MIDI/PDF exports before explicit human promotion.
[Stem isolation](stems.md) provides zero-phase EQ/Mid-Side carving
(`stem_extract_eq`) and isolated offline SAM Audio / custom-adapter separation
(`stem_model_inspect`, `stem_separate_sam`).

**Practice, listening and review (no DAW needed).**
[Musical context and practice](musical-context.md) binds exact recording
passages, named clocks, repeated occurrences, internal cues, attributed
interpretations, literal edits, join envelopes and exact audio comparisons.
`pocket practice-review` serves a local browser page for listening to
comparisons — including practice renders, context revisions and deterministic
MIDI reference audio — and saving attributed reports pinned to the exact audio
and interval heard. Chromium is currently the only browser qualified for the
preview format; see [practice review](practice-review.md).

**MIDI, harmony and playable sample zones (no DAW needed).**
[Harmony, voicings and reference synthesis](harmony.md) authors rational-time
chord progressions, enharmonic spellings, constrained voicings alongside
`no_addition`, and deterministic NumPy/SciPy reference audio.
[MIDI and sound tools](midi.md) cover immutable MIDI material, edits with
locks, phrase structure, control curves, per-note expression plans and sound
plans. [Playable sample zones](playable-materials.md) cut exact source-frame
pad kits and recover recorded MIDI takes.

**Explicit offline DSP adapters (opt-in).** Core Pocket stays lean
(`numpy`, `scipy`, `soundfile`) with zero implicit processing. Under named,
versioned profiles in [DSP adapters](dsp-adapters.md), Pocket supports
dependency-free Catmull-Rom cubic interpolation (`catmull_rom_cubic/v1`),
28-bit polyphase sinc resampling via `ffmpeg` `aresample` (`libsoxr` /
`libsoxr_28bit/v1`), pitch- and formant-preserving time-stretching via
`ffmpeg` `rubberband` (`librubberband_mixed_formant/v1`), quantized bar-aligned
pre-roll warping, and optional `pedalboard` offline effect chains via the
`pocket-music[dsp]` extra (`pedalboard_dsp/v1`). General MIR bundles such as
`librosa` stay out of core to keep dependencies light and measurements
reproducible across machines.

**Ableton Live adapters (optional, narrow and supervised).**
[Thread](thread.md) (including four-gate offline `.als` XML verification via
`validate_als_integrity`), [Stitch](stitch.md), [Baste](baste.md) and
[Pipette](pipette.md) work with Ableton Live 12 under explicit, narrow profiles.
Check `capabilities_list` and [what's supported](midi-capabilities.md) for what
is implemented vs. natively qualified on your environment.

**Sets, crates and live play (dedicated corner).**
[Record bags](record-bag.md) (including optional AURAL enrichment and read-only
`audit_crate_candidates` byte-SHA hygiene checks),
[Weave](weave.md), [Whisker](whisker.md), the local [workspace](workspace.md),
the [offline Live set builder and audition review](set-builder.md)
(`set_build_als`, `build_portal_speed_invariant_warps`,
`measure_perceptual_slot_loudness`, `check_seam_energy`, `set_audition_plan`,
`set_audition_review`, `audit_complex_set_execution`, `set_render_audit`,
`set_master_render`, `verify_render_delivery`, `set_export_deliverables`) and experimental
[Shuttle](shuttle.md) support crate planning, DJ-set construction and live
selection, alongside optional [recording acquisition](acquisition.md),
[Spotify](spotify-bridge.md) and [music embeddings](music-embeddings.md)
adapters.

**Clasp local gateway (no DAW needed).**
[Clasp](clasp.md) (`pocket clasp --workspace ...`) provides Pocket's thin
loopback-only (`127.0.0.1`) gateway boundary (`pocket.clasp/v1`) with strict
Draft 2020-12 input schema validation, explicit workspace path/symlink scoping,
read-only and domain policy flags, human-vs-agent attribution enforcement,
`pocket.error/v3` refusals, byte-range workspace audio streaming, a browser ES
module SDK (`/clasp/v1/client.mjs`), and `--app-dir` / `--apps-dir` micro-app
mounting.

## What's next

- Real-world evaluation by music makers of [practice review](practice-review.md),
  [Chalk](chalk.md) transcription accuracy across diverse ensembles, and
  [AURAL](aural.md) cross-edition workflows, recording attributed listening
  reports where tools help or fall short.
- Growing focused official and community **micro-applications** on top of
  [Clasp](clasp.md) (Layer 4, mounted via `--apps-dir` or `--app-dir`) so music
  makers can inspect AURAL editions, compare chord voicings, audition stems and
  explore providers directly in the browser.
- Expanding qualified native DAW and audio-derived profiles only where backed
  by explicit evidence (see [roadmap milestones](midi-capabilities.md#roadmap-milestones)).

The installed [provider reference](https://rpalermodrums.github.io/pocket/reference/)
and `capabilities_list` always take precedence over roadmap notes.

## Where it's heading

Pocket isn't built around a single destination use case, genre, instrument or
DAW. It's an ever-evolving, genre-agnostic suite of tools for making music —
spanning analysis, transcription, sound and stem work, composition, practice,
arrangement and performance.

The aim is to give music makers superpowers and level them up to produce
incredible music on a computer while staying in flow: removing the friction,
guesswork and bookkeeping that pull you out of the music, while keeping every
time conversion explicit, every experiment reversible and every creative choice
yours. Each new capability still has to earn its place through real design,
honest evidence and careful listening evaluation; offline checks, synthetic
tests and saved projects never stand in for musical judgment, and there is no
promise of universal DAW support or automatic taste.

## Evidence you can inspect

Public tests generate their own audio and MIDI at runtime. Provider contracts
come from the installed package and live MCP discovery. Real recordings and
listening notes stay on the machines of the people who made them. A signal
measurement, a transcription hypothesis, a saved project, a rendered file and
a human listening report each answer a different question, and none of them
stands in for another.
