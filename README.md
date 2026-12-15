<p align="center"><img src="assets/pocket.svg" alt="Pocket: Pip the field mouse tucked into a record sleeve, beside the Pocket wordmark." width="960"></p>

<p align="center"><strong>The musical toolkit for agents.</strong><br>
Composable tools for recordings, notation, MIDI, harmony and arrangements. Use them from Python, the command line or an AI agent.</p>

<p align="center">
<a href="https://github.com/rpalermodrums/pocket/actions/workflows/tests.yml"><img src="https://github.com/rpalermodrums/pocket/actions/workflows/tests.yml/badge.svg?branch=main" alt="Tests"></a>
<a href="LICENSING.md"><img src="https://img.shields.io/badge/license-AGPL--3.0--only-254f70" alt="License: AGPL-3.0-only"></a>
<img src="https://img.shields.io/badge/python-3.11%2B-254f70" alt="Python 3.11 or later">
</p>

<p align="center">
<a href="https://rpalermodrums.github.io/pocket/">Website</a> ·
<a href="docs/why-pocket.md">Why Pocket</a> ·
<a href="docs/getting-started.md">Your first experiment</a> ·
<a href="docs/aural.md">AURAL</a> ·
<a href="docs/architecture.md">Architecture</a> ·
<a href="docs/README.md">All guides</a>
</p>

---

Music makers talk about playing *in the pocket*: locked into the time, where
everything feels right. Pocket is a set of tools built to be just as exact about
time. It keeps track of which recording you mean, which clock a position
belongs to, and who said what about the result.

Each tool does one small job, shows its evidence and leaves your originals
untouched. Underneath them sits **[AURAL](docs/aural.md)**, a portable SQLite
evidence store (`pocket.aural/v1`) that binds signal measurements, rhythm,
harmony, transcriptions, scores and listening notes to a recording's exact
bytes and sample frames.

Pocket is genre-agnostic, open source and in early development.

## Why Pocket

- **A recording is its bytes.** Audio is identified by its exact content, not
  by its title or filename, so one master never quietly becomes another.
- **Every clock has a name.** Sample positions in a file, beats on a timeline,
  the pulse you tap and the bar one you count are kept apart. Converting
  between them is always explicit.
- **Evidence keeps its label.** Measurements, a model's guesses, authored
  decisions and a person's listening reports are separate records, and
  disagreements stay visible.
- **Nothing is overwritten.** Every edit is a new version with its lineage.
  Your recordings, projects and earlier trials stay exactly as they were.

## Quick start

With Python 3.11 or later:

```sh
git clone https://github.com/rpalermodrums/pocket.git && cd pocket
python3 -m venv .venv && source .venv/bin/activate
python -m pip install -e .
python examples/practice_context.py private/first-practice
pocket context-resolve --spec private/first-practice/resolve-spec.json
```

Pocket makes a short test recording, repeats two passages, renders an
alternative and works out exactly where a cue lands on the second pass
(`{"n": 5, "d": 2}`, or 5/2 quarter notes). No DAW, model, login or download is
needed. [Your first experiment](docs/getting-started.md) walks through every
step.

## The toolkit

### Backbone, analysis and transcription

| Tool | What it's for | Needs |
|---|---|---|
| [AURAL](docs/aural.md) | Pocket's evidence backbone: package whole-recording signal, loudness, rhythm, harmony, scores, lyrics and signal audits into one portable `.aural` SQLite file | Local audio |
| [Clasp](docs/clasp.md) | Local loopback gateway (`pocket clasp`) exposing schema-validated, workspace-scoped providers, byte-range audio streaming and `--app-dir` / `--apps-dir` micro-app hosting | Local workspace |
| [Peek](docs/peek.md) | Look inside one bounded passage: attacks, pulse candidates, tempo drift and tonal hints, with no files written | Local audio |
| [Chalk](docs/chalk.md) | Separate, label, transcribe, quantize and engrave multi-part recordings into `.aural` editions and multi-staff MusicXML, ABC and MIDI | Local audio; own model for ML separation |
| [Stem isolation](docs/stems.md) | Carve stems with zero-phase EQ/Mid-Side filtering or run isolated offline SAM Audio separation | Local audio; own model for ML |
| [Explicit DSP adapters](docs/dsp-adapters.md) | Opt-in versioned resampling, pitch-preserving time-stretching, quantized pre-roll warping and offline effects | Optional `ffmpeg` or `dsp` extra |

### Practice, harmony and MIDI

| Tool | What it's for | Needs |
|---|---|---|
| [Musical context and practice](docs/musical-context.md) | Mark passages and cues, render exact alternatives, compare them | Nothing extra |
| [Practice review](docs/practice-review.md) | Listen in your browser and save what you heard, pinned to the exact audio | macOS or Linux |
| [Harmony, voicings and reference synthesis](docs/harmony.md) | Author rational-time chord progressions, enharmonic spellings, voicings and deterministic reference audio | Nothing extra |
| [MIDI and sound tools](docs/midi.md) | Create, edit, structure and export MIDI with explicit timing, locks and expression | `midi` extra for files |
| [Playable sample zones](docs/playable-materials.md) | Cut exact recording zones into pad triggers, export receiver kits and recover recorded MIDI takes | Local audio |

### Ableton Live adapters

| Tool | What it's for | Needs |
|---|---|---|
| [Thread](docs/thread.md) | Follow the clips and sources through a saved Ableton Live set and verify four-gate Live 12 `.als` XML integrity | A saved `.als` |
| [Stitch](docs/stitch.md) | Compare exact renders of a transition, with notes on what you heard | Rendered audio |
| [Baste](docs/baste.md) | Take a read-only look at the Live session that's open right now | Live 12 Suite, macOS |
| [Pipette](docs/pipette.md) | Carry one kept trial into a new project without disturbing the original | A Stitch trial |

### Sets and crates

| Tool | What it's for | Needs |
|---|---|---|
| [Weave](docs/weave.md) | Sketch several possible orders for a [record bag](docs/record-bag.md) | A record bag |
| [Whisker](docs/whisker.md) | Propose what could come next, in a session you share with an agent | A record bag |
| [Offline Live set builder](docs/set-builder.md) | Build a declarative `.als` DJ set with tempo terraces and four-band handoffs, stage transition audits and verify render delivery | A template `.als` |
| [Shuttle](docs/shuttle.md) | Improvise from a crate with observed Serato controls and hardware takeover | Experimental macOS / Serato / FLX4 profile |

The names come from the pocket itself: it's sewn with thread and stitches,
marked with chalk, and Pip, the field mouse who lives in it, peeks out and
feels the way with whiskers.

## Use it with an agent

```sh
python -m pip install -e '.[agent]'
```

`pocket-mcp` offers every tool to an MCP-capable AI assistant. It runs locally
over standard input and output, so nothing is hosted and no audio is uploaded.
Point your client at the executable in your virtual environment, then give
your agent [the Pocket skill](skills/pocket/SKILL.md). The
[agent guide](docs/agents.md) covers the setup, first requests to try and what
an agent can and can't do.

Python, the `pocket` command and MCP all call the same functions, so a result
never depends on the interface. [Contracts and errors](docs/contracts.md)
describes discovery, input schemas and machine-readable errors.

## Optional extras

```sh
python -m pip install -e '.[midi]'                # MIDI file import and export
python -m pip install -e '.[agent]'               # the MCP server
python -m pip install -e '.[dsp]'                 # optional pedalboard offline DSP chains
python -m pip install -e '.[agent,dev,midi,dsp]'  # everything the full test suite can use
```

Core workflows run entirely on your machine. The optional acquisition, Spotify
and model adapters each have their own explicit setup and network behavior, and
none of them runs unless you ask for it. Give Pocket access only to the files
you intend it to work with, and keep recordings, credentials and listening notes
out of Git.

## Where it's heading

Pocket isn't built around a single use case, genre, instrument or DAW. The
longer-term aim is an ever-evolving, genre-agnostic suite of tools that gives
music makers superpowers — leveling you up to produce incredible music on a
computer while staying in flow. New tools and micro-apps earn their place one
verified capability and honest musical evaluation at a time;
[Status and direction](docs/status.md) separates what exists today from what's
next.

## Project

- [Contributing](CONTRIBUTING.md): development setup and the rules that keep
  the evidence honest
- [Code of conduct](CODE_OF_CONDUCT.md)
- [Security](SECURITY.md): report vulnerabilities privately
- [Changelog](CHANGELOG.md)
- [Licensing](LICENSING.md): free to use, your music is yours, and the
  commercial license

## License

Pocket is free and open source under the
[GNU Affero General Public License, version 3](LICENSE) (AGPL-3.0-only), with
[additional permissions](LICENSE-EXCEPTION.md) that keep your music and
projects free of license conditions. Using Pocket is free, including for paid
gigs and releases. A commercial license is available for anyone who wants to
build a closed product on it. [Licensing](LICENSING.md) explains it all in plain
language.

Pocket 0.4.0 and earlier were released under the MIT License. The examples and
the agent skill remain MIT licensed, and bundled third-party code keeps its own
license notices; see [NOTICE](NOTICE). The repository license grants no rights
to recordings, models or other independently sourced material.
