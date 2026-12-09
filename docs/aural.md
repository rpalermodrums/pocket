# AURAL: the evidence backbone

> **In brief.** AURAL is Pocket's portable, time-indexed store for everything
> measured, hypothesized, authored or heard about a recording. It packages
> signal levels, spectral bands, loudness, rhythm, harmony, transcription,
> scores, lyrics and listening notes into one self-contained `.aural` SQLite
> file (`pocket.aural/v1`) pinned to the recording's exact bytes and integer
> sample frames. Build it once, query any stretch without re-decoding audio,
> and derive child editions without ever altering the original.
>
> **Reach for it when** your work spans a full recording, compares two versions
> or bridges audio with notation, MIDI or arrangements. For a quick, zero-file
> check of one bounded passage, use [Peek](peek.md). **You need** a local WAV
> or FLAC file (or any format your installed libsndfile reads).

Most music software re-decodes audio on every pass, flattens competing musical
readings into a single "BPM" or "key" tag, and mixes facts with guesses.
AURAL takes the opposite approach: one portable database per recording where
every observation carries **where** it occurred, **who** produced it, **how
much** of the recording was actually analyzed, and **what kind of evidence**
it is.

## How an `.aural` store works

Four rules hold across every `.aural` file and every tool built on top of it:

| Rule | What it guarantees |
|---|---|
| **Pinned to exact bytes** | Every store records the audio file's complete SHA-256 hash and native sample rate. Renaming a file never breaks identity, and two different masters can never be confused. |
| **Exact integer frames** | Every row sits on a half-open source frame interval `[start_frame, end_frame)` at the recording's native sample rate. Divide by `source.sample_rate` for seconds. Nothing is silently resampled or rounded. |
| **Explicit layers and coverage** | Evidence is organized into named layers (`signal.window`, `rhythm.attack`, `harmony.chord`, `pitch.note`, `structure.phrase`, and more). Every layer records its **coverage** interval: zero rows inside an uncovered span never means silence or absence. |
| **Four separated evidence kinds** | Every record declares one `basis`, enforced by SQLite itself: `measurement`, `hypothesis`, `authored` or `listener`. Disagreements stay visible, and a signal check never turns into a musical verdict. |

Because `.aural` files are immutable editions, adding richer analysis, a
[Chalk](chalk.md) transcription, an authored score or timed lyrics always
writes a **new child `.aural` file** that remembers its parent. Your original
recording and earlier editions stay untouched.

## Build and query your first store

Every AURAL provider is callable identically from Python, the `pocket` CLI
(`pocket aural-build --spec args.json`) and MCP (`aural_build`):

```python
from pocket_music import aural_build, aural_inspect, aural_query, aural_validate

receipt = aural_build(
    path="recording.wav",
    output_path="private/recording.aural",
    profile="musical",
)
summary = aural_inspect(path="private/recording.aural")
windows = aural_query(
    path="private/recording.aural",
    layer="signal.window",
    start_frame=0,
    end_frame=480000,
    limit=32,
)
check = aural_validate(path="private/recording.aural")
```

`aural_build` defaults to `profile="musical"`, which computes whole-recording
signal bands, ITU-R BS.1770-4 loudness and tiled rhythm, chroma and repetition
evidence in one step. Use `profile="signal"` when you only want fast broadband,
spectral-band and loudness measurements, or `profile="dj_prep"` for single-pass
percussive beat-grid and phrase prep.

## How the rest of Pocket builds on AURAL

AURAL is the shared evidence layer connecting Pocket's tools:

- **[Chalk](chalk.md)** separates, transcribes, quantizes and engraves
  multi-part recordings into `.aural` editions (`pitch.note` hypotheses and
  multi-staff draft scores) before promoting reviewed drafts into authored
  scores.
- **[Harmony](harmony.md) and [MIDI](midi.md)** bridge directly to and from
  `.aural` files via `aural_to_material` and `material_to_aural_score`, keeping
  audio measurements, chord progressions and symbolic notes aligned.
- **[Stem isolation](stems.md)** can snap EQ-carved crop boundaries to measured
  AURAL transients without altering the source recording.
- **[Record bags](record-bag.md)** and the
  **[offline set builder](set-builder.md)** can enrich entries and audit
  transitions using verified `.aural` files while keeping listener verdicts
  separate.

## Read the AURAL guides

| Guide | What it covers |
|---|---|
| [Inside an `.aural` store](aural-format.md) | The SQLite schema, standard layers, build profiles, core query/audit providers and live capture sealing |
| [Rhythm, harmony and comparisons](aural-analysis.md) | Tempo summaries, tempo-fold checks, groove feel, downbeat parity, split-register chord hypotheses, bar-by-bar edition diffs and multi-source signal audits |
| [Scores, passages and bridges](aural-scores-and-bridges.md) | Authored polyphonic scores, MIDI/ABC/MusicXML export, timed lyrics and notes, and bidirectional Pocket Core bridges |

## What AURAL does not claim

- A pulse fit can still be a half-time, double-time or subdivision reading.
- Chroma aggregates octaves and overtones; naming a key, chord or played note
  requires an explicit authored claim.
- Spectral band energy in a stereo mix cannot identify which instrument or
  track produced a sound unless separate stem or track prints are supplied.
- Clean `aural_render_audit`, `aural_layer_audit` or `aural_handoff` receipts
  are physical signal checks, never human listening approval.
