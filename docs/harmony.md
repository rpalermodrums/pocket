# Harmony, voicings and reference synthesis

> **In brief.** Keep chord progressions, enharmonic note spellings, voicing
> alternatives and quick reference audio renders as separate, inspectable
> artifacts on exact rational time. Pocket generates constrained jazz and
> voice-leading alternatives alongside an unchanged `no_addition` baseline,
> renders them to deterministic reference audio you can A/B in
> [practice review](practice-review.md), and reports transparent geometric
> measurements without claiming taste or choosing a winner.
>
> **Reach for it when** you want to sketch or revise a harmonic progression,
> compare voicing styles with voice-leading numbers, or audition MIDI ideas
> without opening a DAW. **You need** nothing beyond a base Pocket install.

Pocket separates harmonic intent from realized MIDI notes and from acoustic
renders. A chord progression (`pocket.harmony-progression/v1`) describes the
harmony on an `arrangement_qn` clock; a voicing proposal
(`pocket.harmony-voicing-proposals/v1`) turns that progression into bounded
[MIDI material](midi.md) alternatives; and a reference render
(`pocket.midi-reference-render/v1`) synthesizes deterministic audio so a person
can listen and record attributed feedback.

## Chord progressions on exact rational time

Every progression lives in an immutable artifact store with explicit
attribution, locks and parent lineage:

| Provider | Read only | What it does |
|---|---|---|
| `harmony_progression_create` | no | Create an immutable `pocket.harmony-progression/v1` artifact on a declared `arrangement_qn` clock (up to 4,096 chord spans and 256 key regions) |
| `harmony_progression_edit` | no | Publish a new revision with span replacements, diatonic transposition, key-region updates, field/span locks and parent lineage |
| `harmony_progression_query` | yes | Page through `summary`, `spans` or `key_regions`, optionally scoped to a `span_qn` interval |
| `harmony_progression_diff` | yes | Compare two revisions on matching clocks and return piecewise-constant chord diffs |

```python
from pocket_music.harmony_progression import (
    harmony_progression_create,
    harmony_progression_diff,
)
```

Every provider is also available on the CLI (`pocket harmony-progression-create --spec ...`)
and over MCP with the same underscore name.

## Enharmonic spelling (`material_spell`)

Standard MIDI note numbers do not distinguish `F#4` from `Gb4`. When written
spelling matters — for lead sheets, MusicXML/ABC export or human reading —
`material_spell` attaches or updates `written_pitch` spellings on notes of an
immutable material revision without altering timing, MIDI pitch or dynamics:

```python
from pocket_music.material import material_spell

spelled = material_spell(
    store_root=store,
    request_id="spell-chorus-1",
    material=material_handle,
    spellings=[{"note_id": "n-1", "written_pitch": {"step": "B", "alter": -1, "octave": 4}}],
    attribution={
        "actor": "arranger",
        "actor_kind": "human",
        "statement": "Spell chorus lead in F minor",
        "uncertainty": [],
    },
)
```

## Deterministic voicing proposals

`harmony_voicing_propose(store_root, request_id, definition)` takes a
progression revision and deterministically generates bounded voicing candidate
materials alongside the unchanged `no_addition` baseline.

Four versioned voicing profiles are built in:

| Profile | Voicing layout |
|---|---|
| `shell_3_7_plus_bass/v1` | Bass root plus guide-tone 3rd and 7th shell |
| `rootless_type_a_b/v1` | Rootless left-hand Type A and Type B jazz voicings |
| `drop2_closed/v1` | Drop-2 and closed-position block voicings |
| `quartal_modal/v1` | Stacked-fourth modal voicings |

Each candidate carries transparent geometric measurements (voice movement,
common tones, register span and spacing) as reproducible numbers. Pocket never
scores one voicing as "more musical" than another, and every candidate is a
standard immutable `pocket.material/v1` handle you can inspect with
`material_query`, edit with `midi_transform`, spell with `material_spell` or
export with `midi_export`.

## Deterministic reference synthesis and A/B review

When you want to hear a MIDI material or voicing comparison quickly without
configuring a DAW or SoundFont, use `midi_reference_render` and
`midi_reference_compare`:

```python
from pocket_music.midi_reference_render import (
    midi_reference_render,
    midi_reference_compare,
)

render = midi_reference_render(
    store_root=store,
    request_id="render-shell-v1",
    material=candidate_handle,
    time_map=time_map_handle,
    sample_rate=48000,
    channels=2,
    headroom_gain_db=-12.0,
)
```

- **Pure NumPy/SciPy synthesis:** Uses profile `deterministic-reference-synth/v1`
  with timbre preset `epiano_rhodes_trio_v1` at `22050`, `44100` or `48000` Hz
  (capped at 64 MiB per output), writing a `float64` WAV (`pocket.render-audio/v1`)
  with zero external binaries.
- **Explicit options:** Supports `headroom_gain_db`, `sustain_policy`
  (`ignore_cc64` by default), `release_tail_ms`, `origin_arrangement_qn` and an
  optional `mix_source_region` to audition a MIDI part over a captured audio
  passage.
- **Browser A/B listening:** `midi_reference_compare` binds a baseline render,
  one or more candidate renders, a musical question and an optional
  `progression_diff_summary` into a `pocket.midi-reference-comparison/v1`
  artifact. Open it directly in `pocket practice-review` (see
  [practice review](practice-review.md)) to listen and record attributed
  interval feedback.

## Bridging with AURAL

When your progression or voicing relates to an existing recording, you can move
cleanly between stores without losing provenance:

- [`aural_to_material`](aural-scores-and-bridges.md#bridging-aural-with-pockets-midi-and-harmony-stores)
  projects verified AURAL score or harmony layers into immutable Pocket Core
  material, time-map and progression artifacts.
- `material_to_aural_score` attaches a Pocket Core material, time-map and
  optional harmony progression to an unscored `.aural` edition as a validated
  polyphonic score ready for `aural_score_export` (MIDI, ABC, MusicXML).
- `aural_compare_editions` compares two sibling `.aural` editions bar by bar
  across chord symbols, chroma and optional melody masking.

## What these tools do not claim

- Reference synthesis is an honest, deterministic sketch for structural review
  — never exact-source PCM, never a substitute for your real instrument or DAW
  mix, and never a listening verdict.
- Geometric voice-leading metrics describe intervals and motion; a human
  listener decides whether a voicing fits the band or phrase.
- Existing explicit note-by-note [`revoice`](midi.md#explicit-revoicing-and-harmonic-alternatives)
  in `midi_transform` stays separate for direct edits to individual notes.
