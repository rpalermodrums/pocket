# Companion suites: Apps, Amadeus, Barry, Kiln and DSP-Lab

> **In brief.** Pocket and [AURAL](aural.md) anchor a wider, seven-part musical
> software ecosystem built around one long-term aim: an **ever-evolving,
> genre-agnostic suite of tools that gives music makers superpowers — leveling
> you up to produce incredible music on a computer while staying in flow.**
> Every project stays small, focused and decoupled, exchanging work strictly
> through open audio, `.aural` SQLite, MIDI 1.0/2.0, MPE, notation, sample-kit
> and plain-text synth preset files rather than cross-repository code imports.

For an interactive, zoomable signal schematic across all seven repositories —
complete with drill-down sub-charts, playable Web Audio labs and a searchable
76-component atlas — open the **[Ecosystem & interactive map](ecosystem.md)**
or download the
**[8-sheet Landscape Architecture Atlas PDF](../assets/musical-ecosystem-architecture-atlas.pdf)**.

## Why a decoupled suite instead of one monolith

Music software often tries to cram every concern into one giant program: audio
bytes blur into track titles, sample frames collapse into musical bars, model
guesses overwrite your own edits in place, and expressive sound engines stay
locked inside opaque plugin binaries. When everything lives in one monolith,
switching tasks breaks your creative momentum — and pairing an AI agent or a
focused browser bench with your project becomes brittle.

This ecosystem takes the opposite path. It splits musical computing into
**two complementary hemispheres** separated by a **zero-coupling open artifact
seam**:

1. **Hemisphere A — Recording evidence, provenance, transcription and local workbenches**
   ([AURAL](aural.md) → Pocket & [Chalk](chalk.md) → [Clasp](clasp.md) →
   **Pocket-Apps**). Treats recorded audio bytes, multi-clock coordinates,
   multi-part transcription drafts, Ableton Live 12 `.als` projects and human
   listening reports as immutable, auditable records.
2. **Hemisphere B — Algebraic music theory, jazz geometry, zero-sample sound design and real-time DSP**
   (**Amadeus** → **Barry**, **Kiln** and **DSP-Lab**). Clean-room,
   permissively licensed engines built from mathematical and physical first
   principles — exact pitch lattices, counterpoint and harmonic solvers,
   sixteenth-note and swing improvisation studios, waveguide/modal/formant
   synthesizers and zero-allocation C++20/Rust real-time audio processors.

Because the two hemispheres meet only over standard files and local protocols,
each project keeps its own language, release cadence and license without
entangling any other tool.

## All seven pillars at a glance

| Pillar | Layer / role | Core coordinates & model | Primary surfaces | License |
|---|---|---|---|---|
| **[AURAL](aural.md)** | Layer 1 portable recording evidence backbone (`pocket.aural/v1`) | Complete-file SHA-256 identity, half-open integer `[start_frame, end_frame)` intervals and four separated evidence kinds (`measurement`, `hypothesis`, `authored`, `listener`) | Portable `.aural` SQLite editions and 40+ query, zoom-out, drift-warp, enrichment, score, diff and handoff providers | AGPL-3.0-only + Apache-2.0 |
| **Pocket** | Layer 2 composable toolkit for recordings, [Chalk](chalk.md) transcription, MIDI, Ableton Live 12 and crates | Explicit multi-clock conversions (`frames`, `seconds`, rational `arrangement_qn`, onset/pulse/bar one) over immutable artifact stores | Python, `pocket` CLI, `pocket-mcp` (236 MCP registrations across 176 capabilities) and `pocket clasp` | AGPL-3.0-only + Apache-2.0 *(your music is exempt)* |
| **[Clasp](clasp.md) & Pocket-Apps** | Layer 3 loopback gateway (`127.0.0.1`) + Layer 4 zero-build browser workbenches | Draft 2020-12 strict JSON validation, workspace path guards, CSRF/CSP protection and HTTP `206` byte-range audio streaming | `pocket clasp --apps-dir` mounting 8 vanilla ES-module workbenches (`aural-lens`, `harmony-bench`, `jazz-ear`, `stem-bench`, `pad-kit`, `set-audit`, `explorer`, `audio-check`) | Clasp: AGPL-3.0 · Pocket-Apps: MIT |
| **Amadeus (`v1.0.0`)** | Algebraic music theory, four-century corpus, xenharmonics, score I/O, ML and DAW MIDI-FX | 4-byte `SL₂(ℤ)` `(fifths, octaves)` spelled pitch lattice, `i128` rational time, `5..128`-EDO MOS/CPS tunings and hierarchical `Score` v2 DOM | 16 Rust crates, CLI, `amadeus_py` (`PyO3`), `@amadeus-music/sdk` (WASM/TS), 6-bus `AudioWorklet`, 60 fps CLAP/VST3 + MTS-ESP and 10 `amadeus-mcp` tools | MIT OR Apache-2.0 |
| **Barry (`v1.0.0`)** | Formalized Barry Harris sixth-diminished & `Q₄` harmonic superset and live improvisation studios | `SL₂(ℤ)` + 48-vertex `Q₄` diminished hypercube, Bipolar `{-1, 0, +1}⁴` Monk borrows, Scales of Chords and rhythmic-parity bebop grammar | 12 Rust crates (`barry` → `amadeus`), CLI, `barry_py`, `@barry-music/sdk`, 16 offline-PWA studios (incl. WebRTC MIDI 2.0 Jam Room), `@barry-jazz/strudel`, CLAP/VST3, Tauri v2 and 10 `barry-mcp` tools | MIT OR Apache-2.0 |
| **Kiln (`v0.5.0`)** | Zero-sample physical, waveguide, modal and formant sound-design lab and patch optimizer | 48 kHz physical exciters/resonators, normalized `PatchSpec [0, 1]ᴰ` unit vectors and Multi-Resolution STFT acoustic evaluation | 11 synthesis engines, `kiln` CLI, CMA-ES `kiln match`, Vital 1.5.5 ↔ Serum 2 translator, `.sfz` v2 sample baker, native Rust `KilnSynth.clap/.vst3`, `<3 ms` `AudioWorklet` and `kiln-mcp` | MIT *(optional VST host isolated)* |
| **DSP-Lab (Waves 1–7)** | Twin C++20 & Rust real-time audio engine, offline Kaiser/phase-vocoder kernels and DAW qualification fixtures | Dual-clock `hardware_frames` + integer rational `arrangement_milli_qn` transport, wait-free SPSC rings and `< 1e-7` C++20/Rust sample parity | Zero-allocation MPE `PolySynth`, 8×8 FDN stereo FX, 16-zone choke sampler, CoreAudio/`cpal`/JUCE 8/CLAP/VST3, 28-bit Kaiser sinc & phase vocoder, BS.1770-4 AURAL kernels and Gates `E3`–`E9` | Clean-room zero-dep cores |

## Pocket-Apps: eight focused browser workbenches over Clasp

**[Pocket-Apps](https://github.com/rpalermodrums/pocket-apps)** (`MIT`) is the
reference Layer-4 micro-application suite for [Clasp](clasp.md). Every app uses
plain HTML, CSS (`pocket-ui.css`) and ES modules with zero build step, zero
external CDNs and zero direct Python imports — communicating strictly through
`/clasp/v1/client.mjs` on `127.0.0.1`:

```sh
pocket clasp --workspace ./my-music --apps-dir ../pocket-apps/apps --open
```

- **`aural-lens` (`v0.2`):** Multi-lane zoomable `.aural` edition canvas with
  synchronized HTTP `206` audio playback, live `aural_contrast` before/after cue
  probing, `aural_groove_feel` readouts and a colour-coded four-basis SQLite
  record inspector.
- **`harmony-bench`:** Side-by-side chord-progression voicing workbench across
  Pocket's four deterministic profiles (`no_addition`, `shell_3_7`,
  `drop2_closed`, `rootless_type_a_b`), keeping `winner_selected: false` until
  you audition reference renders and record an attributed human listening report.
- **`jazz-ear`:** Eight-module progressive jazz ear-training studio with SM-2
  spaced-repetition review, 40-skill functional and sixth-diminished drill
  catalog, Grand Staff SVG notation and Clasp reference synthesis audition.
- **`stem-bench` (`v0.2`):** Frame-accurate synchronized A/B Web Audio audition
  deck with live Mid/Side and Butterworth EQ curve overlays, FFT spectrum
  comparison, `libsoxr_28bit/v1` resampling, quantized pre-roll `librubberband`
  slice warping and `aural_layer_audit` phase/masking checks.
- **`pad-kit` (`v0.2`):** 16-pad sample-zone slicer (`sample_material_create`)
  with deterministic `audio_hypotheses` transient proposals, choke groups,
  16th-note and triplet step sequencing with MPC/hard swing, immutable revision
  history and playable SMF + WAV kit export (`playable_export`).
- **`set-audit` (`v0.2`):** Five-axis post-render DJ set triage and seam
  workbench (`set_render_audit` + `check_seam_energy`) with rhythm-profile-aware
  16-step kick/hat phase polar views, Beat-1 clap parity, synced seam-window
  Clasp audition and reviewable `phase_trim_ms` / `beat_shift` JSON export.
- **`explorer`:** Live schema-driven runner for every registered Pocket provider
  discovered from `GET /clasp/v1/capabilities`.
- **`audio-check`:** Minimal ~50-line MIT starter showing community developers
  how to build a new Clasp micro-app from scratch.

## Amadeus: algebraic music theory and four-century score engine

**[Amadeus](https://github.com/rpalermodrums/amadeus)** (`v1.0.0`,
`MIT OR Apache-2.0`) is a `#![forbid(unsafe_code)]` Rust workspace providing an
exact mathematical foundation for symbolic music across four centuries of
repertoire and microtonal tuning systems:

- **Exact pitch and time algebra (`amadeus-core`):** Represents spelled pitch as
  4-byte `SL₂(ℤ)` `(fifths, octaves)` lattice vectors and metric time as exact
  `i128` rationals, keeping `F♯` and `G♭` mathematically distinct across every
  transposition, inversion and tuning system.
- **Spelling, set theory and historical solvers:** Ships Meredith `PS13s1`
  pitch spelling, 24-state Viterbi modulating key tracking, all 224 Allen Forte
  set classes and 12-tone matrices, Fux five-species counterpoint (including
  florid fifth species), polynomial Viterbi figured-bass realization, Neo-Riemannian
  `P`/`L`/`R` Tonnetz pathfinding, Chew's 3D Spiral Array, Voice-Leading Spaces
  (`VoSA`) and GTTM / Schenkerian time-span reduction.
- **Xenharmonics and tuning (`amadeus-xenharmonic`):** General `5..128`-EDO
  lattices, Erv Wilson Moment of Symmetry (`MOS`) scales, Combination Product
  Sets (`CPS`), 5-limit and 7-limit Just Intonation, Baroque well-temperaments,
  Scala `.scl`/`.kbm` maps and live ODDSound `MTS-ESP` Master IPC broadcasting.
- **Corpus, notation, audio and plugins:** Encodes and decodes Standard MIDI,
  native MIDI 2.0 UMP (`.midi2`), microtonal MPE (`±0.35` cents), MusicXML 4.0,
  MEI 5.0, ABC 2.1, Humdrum `**kern`, RomanText (`.rntxt`) and LilyPond; ships a
  32-work four-century benchmark corpus (`amadeus-corpus`), polyphonic WAV-to-Score
  transcription (`amadeus-ml`), a `49.8 KB` 6-bus WASM `AudioWorklet`, native
  60 fps `amadeus-plug` CLAP/VST3 MIDI-FX, Python/TypeScript SDKs and 10
  `amadeus-mcp` tools.

## Barry: Barry Harris sixth-diminished geometry and live jam studios

**[Barry](https://github.com/rpalermodrums/barry)** (`v1.0.0`,
`MIT OR Apache-2.0`) builds cleanly *on top of* `amadeus-core` as a one-way
Rust superset dedicated to movement-first harmonic and melodic improvisation:

- **Proved `Q₄` diminished hypercube (`barry-core`):** Formalizes Barry Harris's
  three diminished seventh parents (`D₀`, `D₁`, `D₂`) and 16-vertex `Q₄`
  voice-lowering hypercube — mapping Hamming weight 1 to the "Four Brothers"
  dominant family, weight 2 to tonic Major 6th / relative Minor 7th (adjacent
  pairs) and `T₆` `Dom7♭5` (tritone pairs), and weight 3 to "Important Minor"
  `m6` / half-diminished `m7♭5` — plus Bipolar `{-1, 0, +1}⁴` Thelonious Monk
  retained-borrow voicings, Scales of Chords, Alan Kingstone guitar Drop-2 frames
  and rhythmic-parity bebop solo construction.
- **Dual-Lens comparative analysis:** Runs Amadeus's functional Roman-numeral /
  Neo-Riemannian lens and Barry's sixth-diminished / `ii → V` single-dominant
  collapse side by side on identical scores, MIDI files, `irealb://` playlists
  or Impro-Visor `.ls` lead sheets.
- **16 offline-PWA browser studios, Strudel bridge and DAW plugins:** Includes a
  sub-`2 KB/s` WebRTC MIDI 2.0 collaborative Jam Room (`jam.html`), continuous
  6-bus jazz radio and MPC pad chopper (`radio.html`), live Web MIDI Trading-4s
  coach with polyphonic CQT microphone voicing X-Ray (`practice.html`),
  `@barry-jazz/strudel` live-coding combinators, native 60 fps `barry-plug`
  CLAP/VST3 MIDI-FX, a `< 15 MB` Tauri v2 desktop companion and 10 `barry-mcp`
  tools.

## Kiln: zero-sample physical sound design and closed-loop evaluation

**Kiln** (`v0.5.0`, `MIT`) is a zero-sample sound-design laboratory and patch
optimizer that builds expressive instruments from physical exciters, waveguides,
modal resonators and animated formants rather than static sample libraries:

- **11 physical and hybrid synthesis engines:** Covers velocity-coupled electric
  piano tines with attack-only pickup bark (`velocity_rhodes`), pre-formant
  glottal breath choirs (`vocal_pad`), 78 Hz Helmholtz goblet drums and damped
  rawhide slaps (`hand_drums`), clockwork-to-glass modal morphs (`foley_morph`),
  phase-stitched club sub-kicks (`techno_kick`), bowed strings, brass waveguides,
  FM/west-coast folders and ensemble beds.
- **Quantitative acoustic ears (`kiln eval`) and CMA-ES patch matching (`kiln match`):**
  Measures Multi-Resolution STFT distance, 5-band spectral balance (matching
  AURAL's band vocabulary), velocity expressiveness (`pp → ff` centroid/attack
  monotonicity), crest factor, DC offset and sub mono correlation — and uses
  derivative-free CMA-ES over normalized `PatchSpec [0, 1]ᴰ` vectors to match
  any target WAV recording.
- **Open presets, sample baking and plugins:** Emits schema-validated Vital 1.5.5
  `.vital` JSON presets, translates patches between `PatchSpec`, Vital and
  optional Serum 2, bakes multi-velocity × round-robin `.sfz` v2 kits (`kiln bake`)
  ready for Pocket's [playable sample zones](playable-materials.md), compiles
  zero-dependency native Rust `KilnSynth.clap` / `.vst3` plugins, serves a
  `< 3 ms` 48 kHz browser `AudioWorklet` room and exposes `kiln-mcp`.

## DSP-Lab: real-time C++20/Rust floor and glass-box qualification

**DSP-Lab** (Waves 1–7 Complete) provides both the hard-real-time audio-thread
reference architecture and the deterministic "glass-box" qualification fixtures
for Pocket's native instrument and performance gates (`E3`–`E9`):

- **Twin zero-allocation C++20 & Rust cores (`< 1e-7` parity):** Implements
  every synthesis, filter, modulation, FDN reverb and sampler stage identically
  in C++20 (NEON/SSE2 SIMD, checked with Clang RealtimeSanitizer) and Rust
  (enforced by a custom zero-allocation `CountingAlloc` test harness), verifying
  sample-accurate parity below `1e-7` across languages.
- **Expressive engines and dual-clock transport:** Ships a channel-isolated MPE
  `PolySynth` (PolyBLEP unison, 24 dB zero-delay-feedback Moog ladder, WDF diode
  clipper), an 8×8 Householder FDN stereo effect rack, a 16-zone Hermite
  `SampleZoneEngine` with choke groups and anti-click sustain/panic/seek fades,
  and an integer-rational dual-clock `MusicalTransport` (`hardware_frames` +
  `arrangement_milli_qn`, Gate `E9`) running across CoreAudio, `cpal`, JUCE 8,
  CLAP/VST3 and a `SharedArrayBuffer` `AudioWorklet`.
- **Offline precision DSP and AURAL measurement kernels:** Supplies zero-`ffmpeg`
  28-bit Kaiser sinc resampling, transient-reset phase-vocoder time-stretching,
  ITU-R BS.1770-4 loudness + 4× oversampled True-Peak `dBTP` measurement kernels
  compatible with `.aural` `measurement` rows, and a Layer-4 Clasp audition
  workbench.

## Five cross-ecosystem workflows that keep you in flow

1. **Recording → multi-part score → dual-lens reharmonization:** Build a
   portable `.aural` edition with `aural_build`, separate and transcribe stems
   with [Chalk](chalk.md) (`chalk_separate` → `chalk_transcribe` →
   `chalk_export`), then open the exported MusicXML 4.0 or MIDI in **Amadeus**
   and **Barry** to compare functional Roman-numeral voice leading against Barry
   Harris `Q₄` sixth-diminished voicings — without overwriting the original
   audio or draft score.
2. **Zero-sample sound design → playable pad kit → Ableton Live 12:** Sculpt or
   CMA-ES-match an acoustic percussion or Rhodes patch in **Kiln**, bake
   24-bit WAV zones (`kiln bake`), slice and sequence choke-group patterns in
   **Pocket-Apps `pad-kit`** over `pocket clasp`, and export a Drum Rack / SMF
   package with `playable_export` or audition it inside **DSP-Lab**'s
   `SampleZoneEngine`.
3. **Microtonal composition → MPE performance → AURAL acoustic verification:**
   Compose in 31-EDO, 5-limit Just Intonation or an Erv Wilson MOS scale in
   **Amadeus** (`amadeus-xenharmonic`), stream live `MTS-ESP` tuning or export
   `±0.35`-cent MPE MIDI into **DSP-Lab**'s channel-isolated `PolySynth`, seal
   the rendered 24-bit WAV into an `.aural` edition, and inspect its spectral
   balance and loudness in **`aural-lens`**.
4. **Blind voicing & stem comparison with human listening provenance:** Propose
   competing chord voicings in Pocket (`harmony_voicing_propose` +
   **`harmony-bench`**) or carve/warp stems in **`stem-bench`**, listen on
   synchronized Web Audio decks, and save an attributed `pocket.practice-feedback/v2`
   listening report so your own ears — never a heuristic score — pick what stays.
5. **Crate hygiene → declarative Live 12 set → physical delivery check:** Audit
   a local folder for byte duplicates and fake transcodes (`audit_crate_candidates`),
   enrich a [record bag](record-bag.md) from `.aural` editions, sketch routes
   with [Weave](weave.md), build a four-gate-verified Live 12 `.als` project
   (`set_build_als` + `validate_als_integrity`), reconcile human `.als` edits
   (`set_audition_plan(..., reconcile_als=True)`), and verify the final master
   bounce start-to-EOF with `verify_render_delivery`.

## What the ecosystem refuses to claim

- **No cross-repository hidden state or license bleed:** Permissively licensed
  engines (**Amadeus**, **Barry**, **Kiln**, **Pocket-Apps**) never import
  `pocket_music` internals, and Pocket never silently invokes external networks
  or unrequested model weights.
- **No automated musical taste:** Whether a number comes from AURAL's BS.1770-4
  loudness meter, Chalk's VQT harmonic transcriber, Kiln's Multi-Resolution STFT
  loss or Barry's `Q₄` voice-leading distance, it remains inspectable technical
  or theoretical evidence — never a substitute for listening.
