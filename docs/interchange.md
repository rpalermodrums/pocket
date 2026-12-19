# Standard interchange with companion engines

> **In brief.** Pocket and [AURAL](aural.md) exchange musical evidence, scores,
> MIDI materials and audio renders with permissively licensed companion tools —
> including **Amadeus**, **Barry**, **Kiln**, **DSP-Lab** and **Pocket-Apps** —
> strictly through open file formats and local protocols, with zero cross-repo
> source imports or license coupling.

Read [key ideas](concepts.md) for how Pocket separates byte identity, clocks,
algorithmic hypotheses and listener feedback, and see
[companion suites](ecosystem-companions.md) for an overview of all seven
projects.

## License and repository boundary

Pocket is licensed under `AGPL-3.0-only` (with your own music, `.aural` files,
renders and exported scores exempt), whereas symbolic theory, sound-design and
micro-app repositories such as **Pocket-Apps** (`MIT`), **Amadeus**
(`MIT OR Apache-2.0`), **Barry** (`MIT OR Apache-2.0`) and **Kiln** (`MIT`) are
permissively licensed.

To keep every project self-contained and legally decoupled:

- Permissive packages never import `pocket_music` Python modules or link against
  Pocket internals.
- Browser micro-apps mounted under [Clasp](clasp.md) talk only to Clasp's
  schema-validated JSON/HTTP loopback endpoints (`/clasp/v1/...`) under
  `Content-Security-Policy: default-src 'self'`.
- Cross-engine agentic workflows pass standard files and receipts identified by
  complete-file SHA-256 hashes.

## Canonical interchange contracts

| Artifact / format | Produced by Pocket via | Consumed by Pocket via | Preserved invariants |
|---|---|---|---|
| **PCM WAV (`.wav` + SHA-256)** | `midi_reference_render`, `practice_render`, `practice_preview`, `stem_extract_eq`, `chalk_separate`, `workspace_ingest_scratch_wav` | `identify_audio`, `aural_build`, `aural_enrich`, `chalk_transcribe`, `audio_region_capture` | Exact byte SHA-256 (`identify_audio`); zero implicit fades, resampling or normalization. |
| **MusicXML 4.0 (`.musicxml`) & ABC 2.1 (`.abc`)** | `aural_score_export`, `chalk_export` | External symbolic analyzers (`amadeus-mcp`, `barry-mcp`, notation editors); re-attached via `aural_score_attach` | Spelled `(step, alter, octave)` written pitches, clefs (incl. grand, alto, percussion), rational tuplets and structured chord symbols. |
| **Standard MIDI 1.0 (`.mid`)** | `midi_export`, `aural_score_export`, `chalk_export(..., export_quantized_midi=True)`, `playable_export` | `material_import`, `performance_import` | Explicit tempo/meter track, GM Ch. 10 percussion mapping and declared quantization basis (`hypothesis` vs. `authored`). |
| **Portable `.aural` SQLite (`pocket.aural/v1`)** | `aural_build`, `aural_enrich`, `chalk_transcribe`, `chalk_promote` | `aural_inspect`, `aural_query`, `aural_compare_editions`, `aural_to_material`, Clasp `aural-lens` | Half-open `[start_frame, end_frame)` coordinates and four separated evidence bases (`measurement`, `hypothesis`, `authored`, `listener`). |

## Browser Web Audio and live-take round-trip over Clasp

Interactive browser workbenches (such as ear-training studios, synthesis rooms
or live microphone/MIDI practice coaches) often generate or record short WAV
clips in Web Audio memory under Clasp's `connect-src 'self'` policy. To analyze
those clips with Pocket's AURAL and Chalk tools without overwriting user media:

1. **Ingest append-only scratch WAV bytes:** Encode the PCM16 or FLOAT32 WAV buffer
   as base64 and call `workspace_ingest_scratch_wav` with an explicit
   `source_origin` (`"synthesized_reference"` for deterministic browser renders
   or `"user_recording"` for live microphone/instrument takes) and attribution.
   Pocket validates finite samples, writes exclusively to
   `<store_root>/artifacts/<sha256>/capture.wav`, and returns an `identify_audio`
   receipt.
2. **Analyze with AURAL or Chalk:** Pass the returned `capture_path` (or
   `<store_root>/<store_relative_path>`) to `aural_build(..., include_polyphonic_notes=True)`,
   `aural_enrich(..., harmony_profile="jazz_v1")`, or
   `chalk_transcribe(..., backend="deterministic", tonal_focus=True)`.
   Unpulsed chords and isolated intervals automatically abstain from tempo/swing
   hallucination (`pulse_detected: false`, `tempo_bpm: null`), while polyphonic
   VQT harmonic subtraction extracts `pitch.note` hypotheses and split-register
   jazz chord candidates (`automatic_edit_authorized: false`).
3. **Compare or export to companion theory tools:** Export draft or promoted
   scores with `chalk_export` / `aural_score_export` to MusicXML 4.0 or SMF
   (`.mid`) for dual-lens Roman-numeral / sixth-diminished analysis in external
   theory engines, or record an attributed `pocket.practice-feedback/v2` human
   listening report via `practice_feedback`.
