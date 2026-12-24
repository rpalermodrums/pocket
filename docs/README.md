# Pocket guides

Every guide here stands on its own, organized from the **Pocket** overview and
the **AURAL** evidence backbone through analysis, practice, MIDI, Ableton Live
and set planning. If you're new, start with **Why Pocket** and **Your first
experiment**.

## Pocket

- [Why Pocket](why-pocket.md): the why, what and who — why Pocket exists, who
  it's built for and how the four-layer ecosystem fits together.
- [Your first experiment](getting-started.md): install Pocket and run a complete
  example in a few minutes, with no DAW, model or account.
- [Key ideas](concepts.md): stores, AURAL editions, clocks, occurrences and the
  four kinds of evidence, in plain terms, plus a glossary.
- [Use Pocket with an agent](agents.md): connect an AI assistant over MCP and
  give it the playbook.
- [Clasp: local gateway](clasp.md): run Pocket's loopback gateway boundary for
  official and community micro-apps with workspace scoping, strict schemas and
  `pocket.error/v3`.

## Musical ecosystem

How Pocket, AURAL and Clasp connect across open file seams to the wider
seven-part musical toolkit.

- [Ecosystem & interactive map](ecosystem.md): pan, zoom and drill into all
  eight signal-flow schematics, play three live Web Audio labs, search the
  73-component tool/crate/app atlas and inspect the seven-pillar matrix.
- [Companion suites](ecosystem-companions.md): prose guide to **Pocket-Apps**,
  **Amadeus**, **Barry**, **Kiln** and **DSP-Lab**, the two-hemisphere
  zero-coupling open artifact seam and five cross-ecosystem workflows.
- [8-sheet Landscape Architecture Atlas (PDF)](../assets/musical-ecosystem-architecture-atlas.pdf):
  printable landscape diagrams for the full ecosystem and each repository's
  internal sub-chart.

## AURAL

Pocket's portable, time-indexed SQLite store (`pocket.aural/v1`) for
whole-recording evidence.

- [What AURAL is](aural.md): why `.aural` files exist, the four rules they
  enforce and how the rest of Pocket builds on them.
- [Inside an `.aural` store](aural-format.md): the five SQLite tables, standard
  layers, build profiles (`musical`, `signal`, `dj_prep`), core query/audit
  tools and live capture sealing.
- [Rhythm, harmony and comparisons](aural-analysis.md): tempo summaries,
  tempo-fold checks, groove feel, grid stability, downbeat parity,
  split-register chord hypotheses, semitone pitch-shift ranking, bar-by-bar
  edition diffs and multi-source layer/flam/handoff audits.
- [Scores, passages and bridges](aural-scores-and-bridges.md): authored
  polyphonic scores, Standard MIDI/ABC/MusicXML export, timed lyrics and
  bidirectional bridges with Pocket Core MIDI and harmony stores.

## Audio analysis and transcription

These work anywhere Python runs. No DAW is needed.

- [Peek](peek.md): look inside one bounded passage of a recording — attacks,
  pulse candidates, tempo drift and tonal hints — without writing files or
  deciding beat one.
- [Chalk](chalk.md): separate, label, transcribe, quantize and engrave
  multi-part recordings into `.aural` hypothesis editions and multi-staff
  MusicXML, ABC and MIDI exports.
- [Stem isolation](stems.md): carve stems with deterministic Mid/Side and
  Butterworth EQ, or run isolated offline SAM Audio / custom-adapter separation
  with reconstruction auditing and untouched raw stems.
- [Explicit offline DSP adapters](dsp-adapters.md): opt-in versioned resampling,
  pitch-preserving time-stretching, quantized bar-aligned pre-roll warping and
  optional `pedalboard` effect chains.

## Practice and listening

- [Musical context and practice](musical-context.md): mark passages, clocks and
  cues in a recording, render exact alternatives, compare them and keep
  attributed reports.
- [Practice review](practice-review.md): a local browser page for listening to a
  comparison and saving what you heard, pinned to the exact audio and interval.

## MIDI, harmony and sound

- [Harmony, voicings and reference synthesis](harmony.md): author rational-time
  chord progressions, attach enharmonic spellings, propose constrained voicings
  alongside `no_addition`, and render deterministic reference audio for
  [practice review](practice-review.md).
- [MIDI and sound tools](midi.md): import, generate, edit, structure and export
  MIDI material with explicit timing, locks and expression. Also covers audio
  hypotheses, control curves and sound plans.
- [Playable sample zones](playable-materials.md): prepare exact sample zones,
  editable trigger patterns and receiver packages for manual loading, then
  recover a recorded MIDI phrase back into triggers.
- [What's supported](midi-capabilities.md): what works on its own, what works
  under supervision inside Ableton Live, and what's still on the roadmap.

## Ableton Live

Optional adapters for Ableton Live 12. Each guide lists its setup.

- [Thread](thread.md): read a saved set, map arrangement time to source frames,
  and run four-gate offline Live 12 `.als` XML integrity checks.
- [Stitch](stitch.md): compare exact renders of a transition, and prepare a
  single controlled change as a separate Live project.
- [Listening notes](feedback.md): find earlier notes about a Stitch trial,
  scoped to the exact audio and span.
- [Baste](baste.md): take a read-only look at the session that's open right now.
- [Pipette](pipette.md): carry one explicitly kept trial into a new project,
  with the original left untouched.

## Sets and crates

Specialized tools for planning, building and playing DJ sets and crates of
records. They propose and audit; you decide.

- [Choosing records](selection-interfaces.md): how the selection tools fit
  together, with command-line and MCP examples.
- [Record bags](record-bag.md): a sealed crate of records with attributed notes
  and optional AURAL acoustic enrichment.
- [Weave](weave.md): sketch several possible orders for a set, with waypoints,
  tempo arcs and harmonic character.
- [Whisker](whisker.md): propose what could come next, in a session you and an
  agent share, with groove-feel chapter clustering.
- [Local workspace](workspace.md): a small browser page for bags, routes and
  next-record choices.
- [Offline Live set builder](set-builder.md): assemble a declarative `.als` DJ
  set with tempo terraces, two-endpoint overlap phase checks and four-band
  register handoffs, stage and audit transition windows, and verify bounce
  delivery (`verify_render_delivery`).
- [Shuttle](shuttle.md): improvise from a crate with observed Serato controls
  and hardware takeover (experimental macOS profile).

## Optional connections

Each of these needs its own setup and is never used unless you ask for it.

- [Recording acquisition](acquisition.md): fetch one explicitly chosen,
  authorized recording URL (or bounded archival excerpt) with strict checks, or
  scan local folders read-only for byte duplicates and crate hygiene
  (`audit_crate_candidates`).
- [Spotify](spotify-bridge.md): import a playlist's catalog, or create a new
  private playlist from a reviewed plan.
- [Music embeddings](music-embeddings.md): an optional local model for coarse
  "sounds like" retrieval.

## Reference

- [Provider reference](https://rpalermodrums.github.io/pocket/reference/): every
  callable provider, with its Python signature, CLI command and MCP input
  schema, generated from the installed package.
- [Contracts and errors](contracts.md): export machine-readable contracts,
  choose machine errors and retry safely.
- [Architecture](architecture.md): how the library is organized and why.
- [Name changes](compatibility.md): earlier tool names and the aliases that
  still work.
- [Agent skill](../skills/pocket/SKILL.md): the working guide Pocket gives to AI
  agents.

## Project

- [Status and direction](status.md), [changelog](../CHANGELOG.md) and release
  notes for [0.6](releases/0.6.0.md), [0.5](releases/0.5.0.md),
  [0.4](releases/0.4.0.md) and [0.2](releases/0.2.0.md).
- [Contributing](../CONTRIBUTING.md), [code of conduct](../CODE_OF_CONDUCT.md)
  and [security](../SECURITY.md).
- [Licensing](../LICENSING.md): Pocket is free to use, including commercially,
  and your music is yours.
- [Maintaining the website](site-maintenance.md).

Runnable examples live in [`examples/`](https://github.com/rpalermodrums/pocket/tree/main/examples).
They generate their own test material or take a recording you supply.

Pages named `on-deck`, `set-map`, `set-workshop`, `track-map` and
`transition-lab` are short redirects kept for old links. See
[name changes](compatibility.md).
