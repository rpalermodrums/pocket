# Architecture

Pocket is a local Python package. The `pocket` command line and the optional
`pocket-mcp` server call the same functions that Python code does. They are
three doors into one implementation, not three implementations. No hosted
service, model download or running DAW is needed for the core tools.

Pocket's goal is an agentic toolkit for music across practice, composition and
performance. The design choices below follow from one principle: **a musical
decision should rest on evidence you can inspect, and every experiment should be
reversible.** For a gentler introduction to the vocabulary, read
[key ideas](concepts.md) first.

The [musical context layer](musical-context.md) is the foundation for explicit
clocks, authored anchors and repeated occurrences. Its original-rate practice
renderer shares signal-evidence code with the Ableton audition adapter. Provider
discovery (`capabilities_list`) always describes what is actually installed.

## Records and clocks

An **asset** identifies exact file bytes and decoded sample metadata. An analysis **region** keeps its original-source frame bounds. A **Thread** describes saved clip and control intent, with separate arrangement beats and source positions. A **handle** identifies an immutable compressed snapshot and the saved project/dependency versions that make it applicable. A **trial** binds its sources, explicit variation, generated output bytes and scoped listener feedback.

Source seconds are not arrangement seconds. A clip's physical start is not necessarily its musical cue. Warped source mappings use the saved markers; natural passages use the supported tempo map. Unsupported mapping cases return an explicit unknown instead of an approximate answer disguised as exact.

JSON schema identifiers mark the record family/version. The package uses validated provider functions and generated-fixture regression tests rather than a separate schema compiler. Changes to output contracts need tests and a version decision. Native trial manifests are now v2; query/summary/handle records introduce their own v1 families, while Peek's additive evidence retains its v1 family and records analysis version 1.1.2.

## Provider boundaries

- `assets.py`: stable file hashing and decoded metadata. Identical bytes retain identity after renaming; clean/explicit versions cannot collapse by title.
- `peek.py` and `rhythm_continuity.py`: bounded signal evidence, independent band-phase modes, crop refits, local phase/count warnings and tonal content. Scores are heuristic; no automatic edit follows them.
- `aural_*.py` ([AURAL](aural.md)): portable SQLite (`pocket.aural/v1`) whole-recording stores covering extended signal bands, ITU-R BS.1770-4 loudness, drum-band transients, tempo-fold checks, groove feel and brightness, Bar-1 parity, split-register chroma/jazz chord hypotheses, cross-edition comparisons, multi-deck handoff and remix layer audits, live capture sealing, and bidirectional bridges to Pocket Core artifacts.
- `musical_context.py`, `practice_render.py` and `practice_review_server.py`: source-bound clocks, occurrences, anchors, exact practice renders, browser previews and the loopback listening review page.
- `material.py`, `midi_*.py`, `harmony_*.py`, `midi_reference_render.py` and `sample_material.py`: immutable rational-time MIDI material, enharmonic spelling, harmony progressions, deterministic voicing proposals, pure NumPy/SciPy reference synthesis, playable sample zones and recorded MIDI performance extraction.
- `stem_isolation.py` and `stem_sam_runner.py`: deterministic zero-phase EQ/Mid-Side stem carving and optional isolated-subprocess SAM Audio / custom-adapter separation with Metal/MLX preflight and untouched raw stems.
- `dsp_adapters.py`: explicit, versioned offline resampling (`catmull_rom_cubic/v1`, `libsoxr_28bit/v1`), pitch-preserving time-stretching (`librubberband_mixed_formant/v1`), quantized bar-aligned pre-roll warping and optional `pedalboard_dsp/v1` chains.
- `thread.py` and `timing.py`: read saved Live XML, resolve active source references and supported source/arrangement mappings. Stock control inspection does not evaluate device DSP.
- `thread_queries.py` and `source_frames.py`: immutable snapshot handles, bounded timestamp queries, explicit omission budgets and inward conversion to complete source frames. Queries verify the snapshot, ALS and dependency versions; unsupported mappings remain unknown.
- `set_build_als.py` and `set_audition.py`: offline declarative `.als` set builder (tempo terraces, two-endpoint overlap phase/slope lock, four-band register handoffs, native EQ8/Warp/BassMono tuning) and transition-window audition staging/review.
- `stitch.py`, `feedback.py`, `baste.py` (`devices/baste/`) and `pipette.py`: transition trials, scoped listener feedback, fresh read-only live observation through the Max for Live device, and explicit kept-trial promotion with collected-reference-only child rewrites.
- `record_bag.py`, `weave.py`, `whisker.py`, `acquisition.py`, `spotify_bridge.py`, `music_embeddings.py`, `workspace_server.py` and `shuttle*.py`: sealed record bags (including AURAL-enriched bags), deterministic and exploratory set planning, revision-checked next-record sessions, groove-feel chapter clustering, strict recording acquisition, optional Spotify/CLAP adapters and experimental Serato live play.
- `cli.py`, `mcp_server.py` and `capabilities.py`: the common tool surface and live discovery (`capabilities_list`). Python, CLI and MCP call the same public providers with validated schemas and opt-in `pocket.error/v2`/`v3` structured errors.

The integer source-frame pair is the preferred boundary from a set query to Peek. The conversion snaps at most 0.1 sample of floating-point overshoot at a file endpoint, and otherwise rounds inward. It records every adjustment and never interprets mapping precision as certainty about a musical downbeat.

Native v2 preparation first collects supported active dependencies and proves the declared reference rewrites and media shift through XML rollback/readback. Validation after moving the project uses collected relative files and hashes. Render attachment preserves independent artifact, signal, loading and export labels. `ready_to_compare` requires usable expected signal and appropriate reported native observations; it never becomes a perceptual verdict.

Analysis and project outputs can contain local paths. Keep those in a local working directory outside the repository. The package never uploads audio. An MCP client runs with the filesystem access of the local server process; use it with trusted agents.

## Built on

Pocket stands on a small set of dependencies, each chosen for a specific job:

- [NumPy](https://numpy.org/), [SciPy](https://scipy.org/) and
  [soundfile](https://github.com/bastibe/python-soundfile) (with libsndfile)
  provide numerical and audio-file primitives.
- The [official MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)
  powers the optional agent interface.
- [Mido](https://github.com/mido/mido) handles optional Standard MIDI File
  import and export (`[midi]` extra).
- Optional [Pedalboard](https://spotify.github.io/pedalboard/) (`[dsp]` extra)
  and external [FFmpeg](https://ffmpeg.org/) (`libsoxr` / `librubberband`)
  power opt-in offline [DSP adapters](dsp-adapters.md) and
  [recording acquisition](acquisition.md).
- Ableton Live 12 and Max for Live are the first supported native hosts. Pocket
  reads and writes declared Live `.als` set structures and ships its own Max
  for Live devices.
- Optional model adapters run [BeatThis](https://github.com/CPJKU/beat_this)
  (learned pulse), [Basic Pitch](https://github.com/spotify/basic-pitch) (note
  hypotheses), [LAION CLAP](https://huggingface.co/laion/clap-htsat-unfused)
  (music embeddings) and local [SAM Audio](stems.md) (stem separation) in
  separate environments you set up yourself. Pocket's note decoders adapt part
  of Basic Pitch under its Apache-2.0 license, which is bundled alongside them.

Core tests generate their own material. Third-party recordings and model
weights are never test fixtures in Git.

## What comes next

Use Peek, Thread and Stitch on unfamiliar transitions, and record where each
tool's representation was useful, ambiguous or wrong. That evidence decides
what to build next: better beat and downbeat providers, selective note
transcription, symbolic music models, broader editing or deeper native
integration.

The test is whether a tool improves a musical choice or removes repeated work.
A plausible MIDI file, a more confident model or more infrastructure isn't
enough on its own.

[Baste](baste.md) observes a live session, and [Pipette](pipette.md) preserves
an explicitly kept saved candidate. Neither expands Stitch's editing or its Max
dependency collection. A future live writer will need its own separate
qualification.
