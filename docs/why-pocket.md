# Why Pocket

> **In brief.** Pocket is an ever-evolving, open-source, genre-agnostic suite
> of tools built to give music makers superpowers — leveling you up to produce
> incredible music on a computer while staying in flow. Most music software
> hides time conversions, overwrites prior work, blurs facts with guesses and
> traps musical ideas inside monolithic apps. Pocket breaks that apart into
> small, inspectable tools for you and your AI agents on one portable evidence
> backbone ([AURAL](aural.md)), so you stay in creative motion without losing
> track of what changed or why.

The rest of these guides focus on the **how** — commands, inputs, profiles and
examples. This page covers the **why**, the **what** and the **who**.

## Why Pocket exists

Anyone who works seriously with recordings, notation, MIDI or arrangements hits
the same quiet frustrations:

- **Time gets blurred.** Sample positions in a file, beats on a timeline, the
  pulse you tap and the bar one you count are different clocks. Software that
  silently rounds, stretches or collapses them creates subtle drift and wrong
  downbeats that are painful to untangle later.
- **Facts and guesses look the same.** A detector's BPM tag, a model's pitch
  guess, an authored chord symbol and a person's opinion about a take often get
  stored in the same flat field. When a guess is wrong, you can't see what the
  tool actually measured or what alternatives it ruled out.
- **Experiments destroy their own trail.** Nudging a clip, re-quantizing notes
  or normalizing a bounce in place makes it hard to compare version A against
  version B honestly — or even prove which exact audio file a note referred to.
- **Monoliths resist composition and AI collaboration.** You shouldn't need to
  open a full DAW just to inspect a recording's loudness and groove, transcribe
  a passage, compare two chord voicings or run a blind A/B listening check. And
  if you work with an AI agent, the agent needs exact, auditable tools that
  refuse to guess rather than fragile screen-clicking over an opaque app.

Pocket takes its name from playing *in the pocket*: locked into the time, where
every detail sits where it should. Each tool does one clear job, states its
limits, refuses hidden processing and writes new versions with full lineage.

## What Pocket is

Pocket is not a DAW, a streaming service, a single-genre tool or an automated
taste engine. It is a **four-layer musical ecosystem** designed to stay small,
local and composable:

1. **[AURAL](aural.md) *(built today)*** — The portable SQLite evidence
   backbone (`pocket.aural/v1`) pinned to a recording's exact bytes and integer
   sample frames, keeping measurements, hypotheses, authored decisions and
   listening notes strictly separate.
2. **Pocket *(built today)*** — A local Python library of composable,
   single-purpose musical providers — exposed identically through Python, the
   `pocket` CLI, MCP and Clasp — plus immutable artifact stores covering audio
   inspection ([Peek](peek.md)), multi-part transcription and notation
   ([Chalk](chalk.md)), practice contexts and browser listening review, harmony
   and MIDI, playable sample zones, stem isolation, opt-in offline DSP, optional
   Ableton Live adapters and a dedicated corner for set planning.
3. **[Clasp](clasp.md) *(built today)*** — A thin local loopback gateway
   boundary (`pocket.clasp/v1`) so focused micro-applications can send
   schema-validated, workspace-scoped requests to Pocket without importing
   internal modules or bypassing store and attribution rules.
4. **Apps *(local pages and `--apps-dir` mounts today; broader ecosystem growing)*** — Small, focused
   official and community-built micro-applications (such as listening benches,
   voicing explorers, transcription reviewers or crate planners) that stay
   lightweight by talking to Pocket only through Clasp.

See [Architecture](architecture.md) for visual diagrams of all four layers and
how evidence flows through them.

## Who Pocket is for

Pocket is built for **music makers** in the widest sense — whether or not you
play a traditional instrument:

- **Producers, beatmakers and sound designers** who want exact sample zones,
  reproducible stems, opt-in DSP profiles and lossless A/B comparisons without
  hidden coloration.
- **Instrumentalists and vocalists** who want to loop and compare practice
  passages, transcribe recordings to clean sheet music with [Chalk](chalk.md),
  work with exact cues and tempo maps, or pin listening notes to the exact
  moment they heard.
- **Composers, arrangers and educators** who want rational-time chord
  progressions, enharmonic spellings, voicing comparisons, bar-by-bar edition
  diffs and MusicXML/ABC/MIDI exports that keep drafts distinct from authored
  scores.
- **Audio engineers and researchers** who want repeatable whole-recording
  signal, loudness, phase and masking measurements in a portable SQLite file.
- **Selectors and DJs** who want attributed record bags, route sketches,
  next-record proposals and reproducible set builds in Pocket's dedicated
  [Sets & crates](selection-interfaces.md) corner.
- **Tool builders and AI-agent workflows** who want one clean, contract-tested
  provider surface across Python, CLI and MCP — with machine-readable errors
  and zero cloud lock-in.

## What Pocket refuses to be

- **Never a musical judge.** A passing signal audit, high confidence score or
  clean render never means something sounds good. Human listening is always its
  own attributed record.
- **Never tied to one genre or host.** Core workflows run anywhere Python runs,
  with no DAW, model download or account required.
- **Never destructive.** Your recordings, projects and earlier experiments are
  never overwritten.
- **Never closed off.** Pocket's core is free and open source under AGPL-3.0,
  and [your music is completely yours](../LICENSING.md).

## Where to go next

- [Your first experiment](getting-started.md) — install Pocket and run a
  complete hands-on example in a few minutes.
- [Key ideas](concepts.md) — learn clocks, stores, AURAL editions and the four
  evidence kinds in plain language.
- [Architecture](architecture.md) — see the four-layer ecosystem and evidence
  flow diagrams.
- [Ecosystem & interactive map](ecosystem.md) — explore the zoomable signal
  schematics, playable Web Audio labs and [companion suites](ecosystem-companions.md)
  (**Pocket-Apps**, **Amadeus**, **Barry**, **Kiln** and **DSP-Lab**).
- [What AURAL is](aural.md) — explore the portable SQLite backbone underneath
  the toolkit.
- [Use Pocket with an agent](agents.md) — connect an MCP-capable AI assistant.
