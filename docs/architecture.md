# Architecture

> **In brief.** Pocket is designed as a four-layer local ecosystem: **AURAL**
> (portable SQLite recording evidence), **Pocket** (the composable provider
> library for Python, CLI and MCP), **Clasp** (the thin local loopback gateway
> boundary where applications talk to the stack), and **Apps** (focused
> official and community micro-applications). Today, AURAL, Pocket and Clasp
> are built and usable locally, alongside Pocket's two built-in loopback pages
> and `--app-dir` / `--apps-dir` micro-app mounting.

Pocket's goal is an ever-evolving, genre-agnostic suite of tools that gives
music makers and their AI agents superpowers — leveling you up to produce
incredible music on a computer while staying in flow across analysis,
transcription, sound and stem work, composition, practice, arrangement and
performance. Every boundary below follows one rule: **a musical decision should
rest on evidence you can inspect, and every experiment should be reversible.**
For the broader motivation, read [Why Pocket](why-pocket.md); for everyday
vocabulary, read [Key ideas](concepts.md); and for how Pocket connects with the
wider seven-part musical ecosystem (**Pocket-Apps**, **Amadeus**, **Barry**,
**Kiln** and **DSP-Lab**), explore the
[Ecosystem & interactive map](ecosystem.md) and
[Companion suites](ecosystem-companions.md).

## The four-layer ecosystem

![The four-layer Pocket ecosystem: AURAL at the foundation, Pocket providers above it, Clasp (loopback-only local gateway boundary on 127.0.0.1) in the middle, and official and community micro-apps at the top.](../assets/ecosystem-layers.svg)

Each layer has a strict boundary so tools stay small, testable and replaceable:

### Layer 1 · AURAL *(built today)*

**[AURAL](aural.md)** (`pocket.aural/v1`) is the evidence backbone for whole
recordings. Each `.aural` file is a self-contained SQLite database pinned to a
recording's exact SHA-256 byte hash and native sample rate. Every row uses
half-open integer source frames `[start_frame, end_frame)`, declares explicit
temporal coverage, and enforces one of four evidence kinds (`measurement`,
`hypothesis`, `authored` or `listener`) at the database level. Enriching,
transcribing or scoring a recording writes a new immutable child edition
without modifying the parent.

### Layer 2 · Pocket *(built today)*

**Pocket** (`pocket_music`) is the local Python package of composable,
single-purpose providers. Python imports, the `pocket` CLI, the `pocket-mcp`
server and the loopback [Clasp](clasp.md) gateway are four doors into the exact
same functions — never separate implementations. Alongside AURAL editions, Pocket manages immutable
content-addressed **artifact stores** (`store_root/artifacts/<sha256>/`) with
idempotent request journals (`requests/<request_id>/`) for musical contexts,
MIDI material, harmony progressions, sample zones, practice renders and
listening reports. Live discovery (`capabilities_list`) always reports what is
actually installed on your machine.

### Layer 3 · Clasp *(built today)*

**[Clasp](clasp.md)** (`pocket.clasp/v1`) is the thin local loopback gateway
boundary where external applications interact with Pocket. Instead of importing
internal Python modules or mutating files on disk directly, micro-applications
send traffic through Clasp, which enforces the same contracts Pocket already
uses on CLI and MCP:

- Live capability discovery (`GET /clasp/v1/capabilities`) and explicit policy checks (`--read-only`, `--allow-domain`)
- Draft 2020-12 strict JSON Schema validation (`additionalProperties: false`, zero silent coercion) and idempotent `request_id` replay/conflict rules
- Explicit workspace path scoping (`--workspace`, including `:ro` roots and symlink escape checks) so an app can touch only authorized directories
- Attribution enforcement (keeping `actor_kind: "human"` vs. `"agent"` distinct, including agent-scoped bearer tokens that refuse human attribution)
- Structured `pocket.error/v3` refusals with corrective hints and read-only byte-range audio streaming inside authorized workspaces

> **Current status:** Clasp runs strictly on `127.0.0.1` via `pocket clasp`
> with zero extra runtime dependencies, serves a browser ES module SDK at
> `/clasp/v1/client.mjs`, and mounts single micro-apps via `--app-dir` or
> entire micro-app directories (such as a separate `pocket-apps` checkout) via
> `--apps-dir`. It is a local loopback boundary, not a remote HTTP service.

### Layer 4 · Apps *(local pages and `--apps-dir` mounts today; broader ecosystem growing)*

**Apps** are small, focused interfaces built for one musical job — official
tools maintained alongside Pocket as well as community-built micro-applications
(such as an AURAL edition explorer, chord-voicing bench, stem audition bench,
pad-kit slicer or transcription reviewer). Because an app sends all musical
traffic through Clasp, it stays lightweight, UI-focused and free of duplicated
DSP, clock math or store-validation logic.

Today, Pocket ships two narrow, single-purpose loopback pages directly inside
this repository, and mounts external micro-app suites on `127.0.0.1` through
`pocket clasp --apps-dir`:

- [`pocket practice-review`](practice-review.md) — play a retained comparison
  and save attributed human listening reports.
- [`pocket workspace`](workspace.md) — browse a record bag, compare Weave
  routes and run a shared Whisker session.
- [`pocket clasp --apps-dir ...`](clasp.md#mounting-a-community-micro-app) — host
  focused browser micro-apps over the `pocket.clasp/v1` loopback boundary.

Both pages preview how focused micro-apps keep listening and authoring clear
without turning Pocket into a monolith.

## How recordings and evidence flow

![Evidence flow in Pocket: untouched original audio, MIDI and Live sets feed immutable AURAL editions and artifact stores with four separated evidence kinds, producing new child editions, exports, renders and attributed human listening without overwriting originals.](../assets/evidence-flow.svg)

Four invariants hold across every subsystem:

- **Untouched originals:** Recordings, MIDI files, saved Live sets and prior
  trials are never edited in place.
- **Explicit clocks:** Source frames, source seconds, arrangement quarter notes
  (`arrangement_qn`), pulse, bar one and phrase start never silently collapse
  into one another. Converting arrangement queries to source frames snaps at
  most 0.1 sample of floating-point overshoot at a file endpoint and otherwise
  rounds inward, recording every adjustment.
- **Four separated evidence kinds:** Measurements, algorithmic hypotheses,
  authored decisions and human listening reports stay distinct across both
  `.aural` editions and artifact stores.
- **Versioned contracts:** Every record family carries an explicit schema
  identifier (such as `pocket.aural/v1` or `pocket.practice-render/v1`). Output
  contract changes require regression tests and an explicit version decision.

## Subsystems and module boundaries

| Subsystem | Key modules | Responsibility |
|---|---|---|
| **Identity & contracts** | `assets.py`, `artifact_store.py`, `capabilities.py`, `cli.py`, `mcp_server.py`, `error_contracts.py` | Complete-file SHA-256 audio identity, immutable stores, request journals, live `capabilities_list` discovery, Python/CLI/MCP parity and opt-in `v2`/`v3` structured errors |
| **Clasp local gateway** | `clasp.py`, `clasp_schemas.py`, `loopback.py`, `web/clasp/*` | Loopback-only (`127.0.0.1`) schema-validated gateway (`pocket.clasp/v1`), workspace path/symlink scoping, human-vs-agent attribution policy, read-only byte-range workspace audio streaming, `/clasp/v1/client.mjs` SDK and `--app-dir` / `--apps-dir` static micro-app mounting |
| **AURAL backbone** | `aural_store.py`, `aural_build.py`, `aural_signal.py`, `aural_drum_grid.py`, `aural_harmony.py`, `aural_jazz_harmony.py`, `aural_enrich.py`, `aural_compare.py`, `aural_score.py`, `aural_score_export.py`, `aural_passages.py`, `aural_handoff.py`, `aural_live.py`, `aural_bridge.py`, `aural_tools.py` | Portable `.aural` SQLite editions covering v1/v2 spectral bands, ITU-R BS.1770-4 loudness, rhythm grids, tempo-fold & grid-stability checks, groove feel, split-register chord hypotheses & semitone pitch-shift ranking, bar-by-bar edition diffs, authored polyphonic scores, MIDI/ABC/MusicXML export, timed passages, multi-source layer/flam/handoff audits, live capture sealing and bidirectional Pocket Core bridges |
| **Bounded audio inspection & hypotheses** | `peek.py`, `rhythm_continuity.py`, `audio_regions.py`, `audio_hypotheses.py`, `audio_pulse_hypotheses.py`, `audio_note_hypotheses.py`, `audio_hypothesis_jobs.py` | Zero-file bounded passage analysis, streaming region captures, deterministic and optional local-model pulse/note hypotheses, attributed corrections and owned cancellable POSIX workers |
| **Chalk transcription & notation** | `chalk.py`, `chalk_separation.py`, `chalk_analysis.py`, `chalk_dsp.py`, `chalk_reconcile.py`, `chalk_engrave.py`, `chalk_bp_runner.py` | Dedicated `chalk` domain: multi-part separation orchestration with hallucination gating and bleed arbitration, musical profile inference, monophonic/polyphonic/drum transcription (`tonal_focus`, `horns_focus`), SHA-256-verified & crop-rebased AURAL reconciliation, feel-aware MDL quantization, grand-staff engraving, MusicXML/ABC/MIDI/PDF export and explicit promotion to authored scores |
| **Stem isolation & offline DSP** | `stem_isolation.py`, `stem_sam_runner.py`, `dsp_adapters.py` | Deterministic zero-phase EQ/Mid-Side stem carving, isolated-subprocess SAM Audio / custom-adapter separation with Metal/MLX preflight, and opt-in versioned resampling, pitch-preserving time-stretching, quantized pre-roll warping and optional `pedalboard` effects |
| **Musical context & practice review** | `musical_context.py`, `time_maps.py`, `interpretations.py`, `context_edits.py`, `practice_audio.py`, `practice_comparisons.py`, `practice_envelopes.py`, `practice_previews.py`, `practice_review.py` | Source-bound clocks, occurrences, internal anchors, exact original-rate practice renders, join envelopes, declared PCM16 browser previews and the loopback listening review page |
| **MIDI, harmony & sample zones** | `material.py`, `midi_*.py`, `harmony_*.py`, `midi_reference_render.py`, `curves.py`, `sample_material.py`, `performance.py`, `instrument_*.py` | Immutable rational-time MIDI material, enharmonic spelling, chord progressions, deterministic voicing proposals, pure NumPy/SciPy reference synthesis, control curves, per-note expression plans, playable sample zones and recorded MIDI performance extraction |
| **Ableton Live adapters** | `thread.py`, `thread_queries.py`, `source_frames.py`, `stitch.py`, `feedback.py`, `baste.py`, `pipette.py`, `native_candidates.py`, `native_midi.py` | Read saved `.als` sets, run four-gate Live 12 `.als` XML integrity checks (`validate_als_integrity`), map arrangement time to complete inward source frames, run transition trials with scoped feedback, observe open sessions read-only via Max for Live, promote kept trials, and run narrowly qualified supervised MIDI read/write workflows |
| **Sets, crates & optional adapters** | `record_bag.py`, `weave.py`, `whisker.py`, `workspace.py`, `set_build_als.py`, `set_audition.py`, `shuttle*.py`, `acquisition.py`, `spotify_bridge.py`, `music_embeddings.py` | Sealed record bags (including AURAL enrichment & `audit_crate_candidates` byte-SHA hygiene), route planning, revision-checked next-record sessions, local workspace UI, offline `.als` DJ-set building, reconciled/master-only audition review & bounce delivery checks (`verify_render_delivery`), experimental Serato live play, strict recording acquisition and optional Spotify/CLAP adapters |

## Native boundaries and local-first privacy

- **Supervised native steps:** Ableton Live adapters collect active
  dependencies, verify declared XML rewrites through readback, and keep
  artifact validity, signal disposition, loading observation, export
  observation and listening verdicts as five separate records.
- **Local-first by default:** Analysis and project outputs can contain local
  paths; keep them in an ignored working folder such as `private/`. Core
  providers make no network requests, never upload audio and never download
  models. An MCP server runs with your user account's local file access, so
  connect only trusted agents.

## Built on

Pocket stands on a lean core plus explicitly opt-in tools:

- **Core:** Python 3.11+ standard library (including SQLite for `.aural`
  editions), [NumPy](https://numpy.org/), [SciPy](https://scipy.org/) and
  [soundfile](https://github.com/bastibe/python-soundfile) (libsndfile).
- **Optional Python extras:** The
  [official MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)
  (`[agent]`), [Mido](https://github.com/mido/mido) (`[midi]`) and
  [Pedalboard](https://spotify.github.io/pedalboard/) (`[dsp]`).
- **Optional external CLIs:** [FFmpeg](https://ffmpeg.org/) (`libsoxr` /
  `librubberband`) for high-precision offline [DSP adapters](dsp-adapters.md)
  and [acquisition](acquisition.md), and local MuseScore CLI for optional
  [Chalk](chalk.md) PDF / `.mscz` engraving exports.
- **Optional DAW host:** Ableton Live 12 and Max for Live for Pocket's optional
  Live adapters and bundled Max devices.
- **Optional local model adapters:** [BeatThis](https://github.com/CPJKU/beat_this)
  (learned pulse), [Basic Pitch](https://github.com/spotify/basic-pitch) (note
  hypotheses), [LAION CLAP](https://huggingface.co/laion/clap-htsat-unfused)
  (music embeddings) and local [SAM Audio](stems.md) (stem separation) run in
  isolated environments you set up yourself. Pocket's note decoders adapt part
  of Basic Pitch under its Apache-2.0 license, bundled alongside them.

Core tests generate their own synthetic audio and MIDI fixtures at runtime.
Third-party recordings and model weights are never committed to Git.

## Connecting to the wider musical ecosystem

Pocket's four layers anchor the evidence-and-gateway half of a broader
seven-part open musical ecosystem. Rather than coupling everything into a single
monolith, **AURAL + Pocket + Clasp + Pocket-Apps** connect to three specialized
synthesis, DSP and music-theory suites across open, zero-coupling file seams
(Standard MIDI, MIDI 2.0, MPE, MusicXML 4.0, ABC notation, rational-time chord
progressions, PCM WAV stems, `.sfz` v2 kits and `.aural` SQLite editions):

- **[Pocket-Apps](ecosystem-companions.md#pocket-apps-eight-focused-browser-workbenches-over-clasp):**
  Eight focused zero-build browser micro-applications (`aural-lens`,
  `harmony-bench`, `jazz-ear`, `stem-bench`, `pad-kit`, `set-audit`, `explorer`
  and `audio-check`) mounted on `127.0.0.1` via `pocket clasp --apps-dir`
  (`MIT`).
- **[Amadeus](ecosystem-companions.md#amadeus-algebraic-music-theory-and-four-century-score-engine):**
  Exact `SL₂(ℤ)` algebraic pitch, harmony, counterpoint, xenharmonics and
  four-century score intelligence across Rust, WebAssembly, Python and DAW
  MIDI-FX (`MIT OR Apache-2.0`).
- **[Barry](ecosystem-companions.md#barry-barry-harris-sixth-diminished-geometry-and-live-jam-studios):**
  Formalized Barry Harris sixth-diminished and `Q₄` harmonic geometry plus 16
  offline-PWA Web MIDI improvisation studios built cleanly atop `amadeus-core`
  (`MIT OR Apache-2.0`).
- **[Kiln](ecosystem-companions.md#kiln-zero-sample-physical-sound-design-and-closed-loop-evaluation):**
  Zero-sample physical, waveguide, modal and formant synthesis, Multi-Resolution
  STFT evaluation and CMA-ES patch matching (`MIT`).
- **[DSP-Lab](ecosystem-companions.md#dsp-lab-real-time-c20rust-floor-and-glass-box-qualification):**
  Twin zero-allocation real-time C++20 and Rust audio engines, zero-drift
  dual-clock transport, offline precision DSP kernels and glass-box DAW
  qualification fixtures.

Explore every node, signal wire and playable browser lab in the
[Ecosystem & interactive map](ecosystem.md), or read the deep-dive guide to all
seven pillars in [Companion suites](ecosystem-companions.md).

## Evolving the architecture

Every new capability is judged by whether it gives a music maker stronger
creative leverage in flow — helping you hear, shape or decide something faster
without blurring evidence boundaries. See [Status and direction](status.md) and
[What's supported](midi-capabilities.md) for what exists today, what is
narrowly qualified inside Ableton Live, and what remains ahead.
