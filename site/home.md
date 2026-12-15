<div class="hero" markdown>
<div class="hero-copy" markdown>
<p class="eyebrow">The musical toolkit for agents</p>

# Composable tools for music

Pocket gives music makers and their AI agents a shared set of small, exact
tools for recordings, notation, MIDI, harmony and arrangements. Each one does a
single job, shows its evidence and leaves your originals untouched, so you can
compose them into whatever your music needs.

[Run your first experiment](../docs/getting-started.md){: .primary-link }
[Why Pocket](../docs/why-pocket.md){: .secondary-link }
[Explore the ecosystem](../docs/ecosystem.md){: .secondary-link }

<p class="hero-meta">Python 3.11+ · Command line · MCP · Free and open source (AGPL) · Early development</p>
</div>
<div class="hero-art"><img src="assets/pip.svg" width="300" height="300" alt="" fetchpriority="high"></div>
</div>

## Built to stay in the pocket

Music makers say a band is *in the pocket* when everyone is locked into the
time and every note sits where it should. Pocket brings that same care to the
details software usually glosses over.

<div class="principles" markdown>
<div class="principle" markdown>
**A recording is its bytes.**
Audio is identified by its exact content, not its title or filename, so one
master never quietly becomes another.
</div>
<div class="principle" markdown>
**Every clock has a name.**
Samples in a file, beats on a timeline, the pulse you tap and the bar one you
count are kept apart. Converting between them is always explicit.
</div>
<div class="principle" markdown>
**Evidence keeps its label.**
Measurements, a model's guesses, authored decisions and a person's listening
reports are separate records, and disagreements stay visible.
</div>
<div class="principle" markdown>
**Nothing is overwritten.**
Every edit is a new version with its lineage. Your recordings, projects and
earlier trials stay exactly as they were.
</div>
</div>

<section class="backbone" aria-labelledby="aural-backbone" markdown>
<p class="eyebrow">The evidence backbone</p>

## AURAL: one portable store for a whole recording {#aural-backbone}

Underneath Pocket sits **AURAL** (`pocket.aural/v1`): a self-contained SQLite
file pinned to a recording's exact bytes and integer sample frames. Build it
once, query signal bands, loudness, rhythm, harmony, transcriptions, scores or
listening notes across any stretch without re-decoding audio, and derive new
child editions without altering the original.

<div class="backbone-links" markdown>
<div class="card" markdown>
[What AURAL is](../docs/aural.md)
{: .card-title }

How `.aural` files keep coordinates, coverage and four evidence kinds apart.
</div>
<div class="card" markdown>
[Inside an .aural store](../docs/aural-format.md)
{: .card-title }

The SQLite layout, standard layers, build profiles and live capture sealing.
</div>
<div class="card" markdown>
[Rhythm, harmony & comparisons](../docs/aural-analysis.md)
{: .card-title }

Tempo folds, groove feel, chord hypotheses, edition diffs and signal audits.
</div>
<div class="card" markdown>
[Scores, passages & bridges](../docs/aural-scores-and-bridges.md)
{: .card-title }

Authored scores, MusicXML/ABC/MIDI export, timed lyrics and MIDI bridges.
</div>
</div>
</section>

## Meet the toolkit

The names come from the pocket itself: it's sewn with thread and stitches,
marked with chalk, and Pip, the field mouse who lives in it, peeks out and
feels the way with whiskers.

<p class="group-label">Audio analysis, transcription and stems · no DAW needed</p>

<div class="cards" markdown>
<div class="card" markdown>
[Peek](../docs/peek.md)
{: .card-title }

Look inside one bounded passage: attacks, pulse candidates, tempo drift and tonal hints.
</div>
<div class="card" markdown>
[Chalk](../docs/chalk.md)
{: .card-title }

Separate, label, transcribe, quantize and engrave multi-part recordings into AURAL and MusicXML.
</div>
<div class="card" markdown>
[Stem isolation](../docs/stems.md)
{: .card-title }

Carve stems with zero-phase EQ/Mid-Side filtering or isolated offline ML separation.
</div>
<div class="card" markdown>
[DSP adapters](../docs/dsp-adapters.md)
{: .card-title }

Opt-in versioned resampling, pitch-preserving time-stretching, quantized pre-roll and effects.
</div>
</div>

<p class="group-label">Practice, harmony and MIDI · no DAW needed</p>

<div class="cards cards-3" markdown>
<div class="card" markdown>
[Context & practice](../docs/musical-context.md)
{: .card-title }

Mark passages and cues in a recording, render exact alternatives and compare them.
</div>
<div class="card" markdown>
[Practice review](../docs/practice-review.md)
{: .card-title }

Listen in your browser and save what you heard, pinned to the exact audio and moment.
</div>
<div class="card" markdown>
[Harmony & voicings](../docs/harmony.md)
{: .card-title }

Author chord progressions, enharmonic spellings, voicings and deterministic reference audio.
</div>
<div class="card" markdown>
[MIDI & sound](../docs/midi.md)
{: .card-title }

Create, edit, structure and export MIDI with explicit timing, locks and expression.
</div>
<div class="card" markdown>
[Sample zones](../docs/playable-materials.md)
{: .card-title }

Cut exact recording zones into pad triggers, export receiver kits and recover MIDI takes.
</div>
<div class="card" markdown>
[What's supported](../docs/midi-capabilities.md)
{: .card-title }

What runs standalone today, what's supervised inside Live, and what's still ahead.
</div>
</div>

<p class="group-label">Ableton Live · optional DAW adapters</p>

<div class="cards" markdown>
<div class="card" markdown>
[Thread](../docs/thread.md)
{: .card-title }

Follow the clips and sources through a saved set, down to the source sample.
</div>
<div class="card" markdown>
[Stitch](../docs/stitch.md)
{: .card-title }

Compare exact renders of a transition and pin notes to the span you heard.
</div>
<div class="card" markdown>
[Baste](../docs/baste.md)
{: .card-title }

Take a quick, read-only look at the session that's open right now.
</div>
<div class="card" markdown>
[Pipette](../docs/pipette.md)
{: .card-title }

Carry one kept trial into a new project without disturbing the original.
</div>
</div>

<p class="group-label">Sets and crates · planning and live play</p>

<div class="cards cards-3" markdown>
<div class="card" markdown>
[Record bags](../docs/record-bag.md)
{: .card-title }

Gather a sealed crate of records with attributed notes and optional AURAL enrichment.
</div>
<div class="card" markdown>
[Weave](../docs/weave.md)
{: .card-title }

Sketch several possible orders for a set, with waypoints and tempo arcs.
</div>
<div class="card" markdown>
[Whisker](../docs/whisker.md)
{: .card-title }

Propose what could come next, in a session you and an agent share.
</div>
<div class="card" markdown>
[Workspace](../docs/workspace.md)
{: .card-title }

A small local page for bags, routes and next-record choices.
</div>
<div class="card" markdown>
[Offline set builder](../docs/set-builder.md)
{: .card-title }

Assemble declarative `.als` DJ sets with tempo terraces and four-band handoffs, then audit cues.
</div>
<div class="card" markdown>
[Shuttle](../docs/shuttle.md)
{: .card-title }

Improvise from a crate with observed Serato controls and immediate hardware takeover.
</div>
</div>

Optional [recording acquisition](../docs/acquisition.md), [Spotify](../docs/spotify-bridge.md) and [music embeddings](../docs/music-embeddings.md) adapters are also available when you set them up explicitly.

## One tool, three ways in

Every provider is available from Python, from the `pocket` command, to an AI
agent over [MCP](../docs/agents.md), and to local micro-apps through
[Clasp](../docs/clasp.md). All four call the same function, so the answer never
depends on the interface you use.

<div class="three-ways" markdown>
<div markdown>
**Python**

```python
from pocket_music import context_resolve

context_resolve(
    store_root=store, context=context,
    anchor_id="internal-cue",
    occurrence_id="repeat",
    target_clock_id="practice",
    target_space="arrangement_qn",
)
```
</div>
<div markdown>
**Command line**

```sh
pocket context-resolve \
  --spec resolve-spec.json
```

The spec file holds the same arguments as JSON.
</div>
<div markdown>
**Agent (MCP)**

```text
tool:  context_resolve
input: the same JSON arguments
```

Your agent calls it for you and shows you the receipt.
</div>
</div>

## Try it in a couple of minutes

```sh
git clone https://github.com/rpalermodrums/pocket.git && cd pocket
python3 -m venv .venv && source .venv/bin/activate
python -m pip install -e .
python examples/practice_context.py private/first-practice
pocket context-resolve --spec private/first-practice/resolve-spec.json
```

Pocket makes a short test recording, repeats two passages, renders an
alternative and tells you exactly where a cue lands on the second pass:
`{"n": 5, "d": 2}`, or 5/2 quarter notes, the "and" of beat three. You don't
need a DAW, a model or an account.

[Walk through your first experiment](../docs/getting-started.md) · [Learn the key ideas](../docs/concepts.md) · [Connect an agent](../docs/agents.md) · [Browse the provider reference](../reference/index.md)

## The wider musical ecosystem

Pocket, [AURAL](../docs/aural.md) and [Clasp](../docs/clasp.md) anchor a wider,
seven-part open musical ecosystem. Rather than packing every musical concern
into one giant program, the suite connects across open file seams (`.aural`
SQLite, WAV, MIDI 1.0/2.0, MPE, MusicXML 4.0, `.sfz` and plain-text synth
presets) to focused companion projects: **Pocket-Apps** (six zero-build browser
workbenches over `pocket clasp`), **Amadeus** (exact `SL₂(ℤ)` algebraic music
theory, xenharmonics and four-century score intelligence), **Barry** (proved
Barry Harris `Q₄` sixth-diminished geometry and 16 improvisation studios),
**Kiln** (11 zero-sample physical/modal/formant synthesis engines and CMA-ES
patch matching) and **DSP-Lab** (twin zero-allocation real-time C++20 and Rust
audio engines with `< 1e-7` parity).

<div class="cards cards-3" markdown>
<div class="card" markdown>
[Interactive ecosystem map](../docs/ecosystem.md)
{: .card-title }

Pan, zoom and drill into 8 signal schematics, play 3 live Web Audio labs and search 73 tools, crates and apps.
</div>
<div class="card" markdown>
[Companion suites](../docs/ecosystem-companions.md)
{: .card-title }

How Pocket-Apps, Amadeus, Barry, Kiln and DSP-Lab fit together across zero-coupling open files.
</div>
<div class="card" markdown>
[8-sheet Architecture Atlas (PDF)](../assets/musical-ecosystem-architecture-atlas.pdf)
{: .card-title }

Printable landscape schematics covering the full ecosystem and each repository's internal sub-chart.
</div>
</div>

## Where it's heading

Pocket isn't built around a single end-state use case, genre, instrument or
DAW. Its four-layer [architecture](../docs/architecture.md) pairs the
[AURAL](../docs/aural.md) evidence backbone and Pocket's composable provider
library with **[Clasp](../docs/clasp.md)**, Pocket's loopback-only
(`127.0.0.1`) local gateway for focused official and community micro-apps.
Longer term, the aim is an ever-evolving, genre-agnostic suite of tools that
gives music makers superpowers — leveling you up to produce incredible music on
a computer while staying in flow. Today's foundation makes that possible: exact
time, a portable evidence backbone in AURAL, composable local tools for people
and agents, and experiments you can always undo.

[Why Pocket](../docs/why-pocket.md) · [Ecosystem](../docs/ecosystem.md) · [Architecture](../docs/architecture.md) · [Status and direction](../docs/status.md) · [Changelog](../CHANGELOG.md) · [Contributing](../CONTRIBUTING.md) · [GitHub](https://github.com/rpalermodrums/pocket)
