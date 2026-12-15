# Scores, passages and bridges

> **In brief.** An `.aural` file doesn't stop at signal measurements. You can
> embed authored polyphonic scores (and export them to Standard MIDI, ABC and
> MusicXML), attach and search timed lyrics or listening notes, bridge back and
> forth with Pocket's immutable MIDI and harmony stores, and build multi-part
> transcriptions with [Chalk](chalk.md) — all pinned to the exact source
> recording frames.

For the file layout and build profiles, see
[inside an `.aural` store](aural-format.md). For signal, rhythm and harmony
analysis, see [rhythm, harmony and comparisons](aural-analysis.md).

## Authored scores (`aural_score_attach`, `aural_score_export`)

When you have an authored performance and written score for a recording,
`aural_score_attach` embeds a validated `pocket.aural-score/v1` document into
a new child `.aural` edition. Its notes are indexed into `pitch.note`, its chord
symbols into `harmony.chord`, and its rehearsal or form marks into
`structure.phrase` — all labeled `basis="authored"`.

A score supports:

- Multiple parts (monophonic or polyphonic onset groups, grand-staff keyboards,
  transposing instruments and unpitched percussion).
- Explicit key signatures, meters, tempo markings, chord-symbol tracks and
  rehearsal/form marks.
- Both performed timing (exact source frames) and written notation values.

`aural_score_export` exports the full ensemble and each individual part from an
`.aural` edition into a fresh output directory as:

- **Standard MIDI (`.mid`)** — performed timing (and GM Channel 10 for drums)
- **ABC notation (`.abc`)**
- **MusicXML 4.0 (`.musicxml`)** — ready to open in notation editors such as
  MuseScore

```python
from pocket_music import aural_score_attach, aural_score_export

scored = aural_score_attach(
    path="private/recording.aural",
    score_path="private/score.json",
    output_path="private/recording-scored.aural",
)
exported = aural_score_export(
    path=scored["path"],
    output_dir="private/score-export",
)
```

## Timed passages, lyrics and listening notes

`aural_passage_attach` embeds attributed, frame-timed text passages — sung
lyrics, listener observations or structural annotations — into a new child
edition. `aural_passage_search` searches across them (`field="lyric"`,
`"feedback"` or `"annotation"`, optionally filtered by `part`, `language` or
frame range) and returns every match with its cited `[start_frame, end_frame)`
interval and attribution.

```python
from pocket_music import aural_passage_attach, aural_passage_search

with_lyrics = aural_passage_attach(
    path="private/recording.aural",
    passages_path="private/lyrics.json",
    output_path="private/recording-lyrics.aural",
)
hits = aural_passage_search(
    path=with_lyrics["path"],
    query="bridge",
    field="lyric",
)
```

## Bridging AURAL with Pocket's MIDI and harmony stores

AURAL stores are organized around a single recording's sample clock. Pocket's
[MIDI material](midi.md), [harmony progressions](harmony.md) and
[musical time](musical-context.md) stores are organized around rational
arrangement quarter notes (`arrangement_qn`). Two bridge providers move cleanly
between them without losing provenance:

| Provider | Direction | What it does |
|---|---|---|
| `aural_to_material` | `.aural` → Pocket store | Projects verified AURAL score or layer evidence into immutable `pocket.material/v1`, `pocket.time-map/v1`, `pocket.harmony-progression/v1` and `pocket.material-structure/v1` artifacts |
| `material_to_aural_score` | Pocket store → `.aural` | Attaches a Pocket Core MIDI material revision, time map and optional harmony progression to an unscored `.aural` edition as a validated `pocket.aural-score/v1` polyphonic score |

```python
from pocket_music import aural_to_material, material_to_aural_score

projected = aural_to_material(
    aural_path="private/recording-scored.aural",
    store_root="private/store",
    request_id="bridge-to-material-1",
)
```

Once projected into a Pocket store, you can spell notes with `material_spell`,
edit with locks via `midi_transform`, propose voicings with
`harmony_voicing_propose`, or synthesize A/B listening audio with
`midi_reference_render` and [practice review](practice-review.md).

## How Chalk and other tools connect to AURAL

- **[Chalk](chalk.md)** writes its multi-part transcription drafts directly as
  `.aural` editions (`pocket.chalk-transcription/v1`) with raw `pitch.note`
  hypotheses, inferred chord changes, bleed ledgers and draft notation. When a
  person reviews a draft and calls `chalk_promote`, Chalk writes an authored
  `pocket.aural-score/v1` child edition and can bridge it straight into Pocket
  Core MIDI material.
- **[Record bags](record-bag.md)** can call `create_aural_record_bag` to fill
  missing acoustic fields from verified `.aural` files without overwriting
  caller annotations or listener notes.
- **[Stem isolation](stems.md)** can snap EQ-carved boundaries to measured
  AURAL transients without modifying the source audio.

## What these bridges do not claim

- Exporting MusicXML, ABC or MIDI preserves the score's declared basis: a
  hypothesis draft stays labeled as a hypothesis until explicitly promoted with
  attribution.
- Quantizing performed frames onto a rational arrangement clock checks explicit
  error bounds (`max_error_frames`) and refuses silent distortion when timing
  cannot be mapped cleanly.
