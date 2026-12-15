# Chalk: multi-part transcription and notation

> **In brief.** Chalk marks out the parts, notes and written notation of a
> recording without cutting the cloth. Feed it aligned multitrack stems or a
> single stereo mix — using local [SAM Audio](stems.md) when source separation
> is needed — and Chalk separates, labels, transcribes, quantizes and engraves
> each part onto its own staff and MIDI track inside an immutable
> [AURAL](aural.md) edition. Machine output stays a reviewable **hypothesis**
> until you explicitly promote it to an authored score.
>
> **Reach for it when** you want multi-staff MusicXML, ABC and multi-track
> Standard MIDI (including GM Channel 10 drums, grand-staff piano and
> transposing horns) from local audio. **You need** a local WAV or FLAC file.
> Deterministic monophonic, polyphonic and drum transcription work with zero ML
> dependencies; SAM Audio separation and optional learned note models use your
> own local Python runtimes and checkpoints.

## Providers at a glance

Every Chalk provider is registered in the dedicated `chalk` capability domain and callable identically from Python (`from pocket_music import chalk_transcribe`), CLI (`pocket chalk-transcribe --spec args.json`), MCP (`chalk_transcribe`) and [Clasp](clasp.md):

| Provider | Read only | What it does |
|---|---|---|
| `chalk_separate` | no | Orchestrate multi-part [SAM Audio](stems.md) separation (`peel`, `hybrid` or `parallel`) or explicit opt-in deterministic HPSS + stereo-azimuth + register splitting into a fresh directory with hallucination gating, reconstruction audits and an AURAL `pocket.aural-stems/v1` manifest |
| `chalk_transcribe` | no | Transcribe a recording (single mix + separation plan, aligned multitrack stems or an existing `.aural` edition) into a new immutable `.aural` edition holding raw `pitch.note` hypotheses, musical profile (tempo, swing/straight feel, meter, key, jazz chord changes, instrumentation and style hypotheses), role/clef classifications, tuning offset, cross-stem bleed ledger, conflicts and a quantized multi-staff draft score (`pocket.chalk-transcription/v1`) |
| `chalk_inspect` | yes | Inspect a Chalk `.aural` edition: musical profile, chord changes, part roster, roles, clefs, tuning offset, note counts, suppressed bleed count, unresolved conflicts and quantization residuals |
| `chalk_export` | no | Export the full ensemble and each individual part from a Chalk draft to performed Standard MIDI (`.mid`, with GM Channel 10 for percussion), Bar-1-Beat-1 quantized Standard MIDI (`score_quantized.mid` for DAWs such as Ableton Live), ABC (`.abc`), MusicXML 4.0 (`.musicxml`, ready for MuseScore) and optional PDF (`export_pdf=True`) / native MuseScore `.mscz` (`export_mscz=True`) via local MuseScore CLI in a fresh directory with explicit `basis="hypothesis"` provenance |
| `chalk_promote` | no | Promote a reviewed Chalk draft with explicit caller attribution (and optional part overrides) into an authored `pocket.aural-score/v1` child edition, optionally bridging into Pocket Core [MIDI material](midi.md) |

## Multi-part source separation with SAM Audio (`chalk_separate`)

When you start from a mixed stereo recording, Chalk uses Pocket's isolated offline `stem_separate_sam` boundary with three selectable strategies:

- **`peel` (default):** Sequential residual peeling (for example `drums → bass → piano → lead`). Removing drums and bass first keeps broadband transients and low harmonics out of upper-register stems, and preserves `unassigned_residual` energy share for auditing.
- **`hybrid`:** Peels drums/percussion first to build a drum-free tonal residual, then extracts every pitched part in parallel from that tonal residual.
- **`parallel`:** Prompts every part directly from the mix (useful when parts carry explicit temporal span `anchors`).

Built-in ensemble presets (`jazz_quartet`, `rock_band`, `piano_vocal`, `drums_bass_lead`, `electronic_stems`) supply ready-made prompts and staff defaults, or you can pass custom `parts` with any SAM text prompts, roles, clefs, GM programs and transpositions.

Guardrails run automatically without altering raw model stems:
- **Silent-chunk hallucination gating:** Detects frames where a generative stem outputs audio during mix silence or exceeds mix energy, writing a gated derivative while leaving raw `target.wav` and `residual.wav` untouched.
- **Cross-stem bleed arbitration:** During `chalk_transcribe`, simultaneous same-MIDI detections across separated pitched stems are compared by narrowband harmonic energy. Clear bleed (`>= 6 dB` margin) moves into an inspectable `suppressed_bleed` audit ledger; close ties (`< 6 dB`) stay as explicit `conflicts`.
- **No silent fallback:** If `mode="sam"` fails preflight, Chalk returns a structured `capability_refusal` receipt (`fallback_applied: false`) without creating a partial directory. For zero-ML separation, pass `mode="deterministic_hpss_register"` or `mode="deterministic_hpss_stereo_register"` (HPSS + stereo-azimuth Left/Center/Right + bass register split) explicitly.

## Musical profile, transcription, quantization and engraving (`chalk_transcribe`)

Before transcribing individual parts, Chalk can automatically infer (whenever not explicitly authored) a structured `musical_profile` hypothesis: leading-silence alignment (`origin_frame`), tempo and octave-fold candidates, broadband beat-phase swing vs. straight feel (`swing_ratio`), time signature (`3/4`, `4/4`, `5/4`, `6/8`), key signature, bar/half-bar extended jazz chord changes (`aural_jazz_harmony`), instrumentation/stereo layout and coarse style hypotheses. Extracted chord symbols are embedded directly in the score (`<harmony>` in MusicXML) and drive chord-aware enharmonic spelling.

Each stem is routed to a role-appropriate transcriber:

- **Monophonic pitched (`yin_viterbi` / `vqt_viterbi`):** YIN-CMNDF + Viterbi smoothing with spectral-flux re-articulation for solo stems, or bleed-resilient VQT harmonic-salience Viterbi automatically for separated stems.
- **Polyphonic pitched (`iter_harm_sub_v1`):** Klapuri-style iterative harmonic comb subtraction on a 36-bin/octave Brown-Puckette VQT with global tuning estimation (`±50 cents`), adaptive low-register mainlobe subtraction and chord re-articulation.
- **Drum kit (`multiband_decay_v1`):** Orthogonal sub/mid/high transient detection with pre-onset floor subtraction and next-onset-bounded decay separating simultaneous Kick (36), Snare (38), Closed Hi-Hat (42), Open Hi-Hat (46) and Crash (49).
- **Optional ML adapters:** Pass `backend="basic_pitch_onnx_cpu_v1"` for tiled Pocket-qualified Basic Pitch ONNX execution, `backend="basic_pitch_onnx_full_v1"` for continuous peak-normalized Basic Pitch ONNX with onset inference and melodia smoothing, or `backend="custom_subprocess_v1"` to plug in any local offline model runner.
- **Tonal-focus mode (`tonal_focus=True`):** When you want clean Lead Melody, Harmony/Comping and Bass staves (or Grand Piano for solo chordal works, plus optional `include_drums=True`) from a full mix without over-peeling unknown instrumentation, `tonal_focus=True` peels drums in a single SAM Audio pass, aligns Bar 1 Beat 1 to tonal/bass entry (preserving any preceding solo pickup measure), extracts chord symbols on the drum-free tonal mix, transcribes the full pitched spectrum once and splits it into single-voice staves with Viterbi octave continuity.
- **Horns & woodwinds mode (`horns_focus=True`):** When you want to skip bass and drums entirely and nail individual brass and woodwind parts, `horns_focus=True` uses the full mix for tempo, swing feel, Bar-1 alignment, key and chord symbols while isolating horn/woodwind stems (e.g. `horn_prompts=["saxophone"]`, `["trombone"]`, `["flute"]`, `["trumpet"]`) and splitting each isolated section into clean monophonic voices (`Alto Sax`, `Tenor Sax`, `Trombone 1/2`, `Flute 1/2`, `Trumpet`) with solo-overtone collapse, physical register bounds, solo-phrase Voice-1 continuity and voice-leading separation.
- **AURAL-first cross-referenced reconciliation (`aural_reconcile=True`, automatic in `horns_focus=True`):** Builds (or reuses via `parent_aural_path` / `aural_work_dir`, after verifying cached `.aural` `source.sha256`, sample rate and frame count against the exact audio bytes) a `dj_prep` master `.aural` store as the clock source of truth, builds per-stem and sibling-residual `.aural` stores for each separated stem, rebases `rhythm.attack` transients and beat-subdivision clocks onto cropped excerpt offsets (`offset_sec`), masks silent and coherent stem-to-residual fade/bleed windows via `signal.window` and STFT coherence, routes solo horns to 48 kHz pitch tracking cross-referenced with polyphonic note detections and `rhythm.attack` transients, verifies multi-horn detections against 48 kHz VQT fundamentals and snaps blurred onsets onto physical `rhythm.attack` frames before engraving.

Raw detections keep their exact unquantized `start_frame` / `end_frame` in `events` while Chalk's engraver builds readable written `notation`:
- **Beat-adaptive feel-aware MDL quantization:** Chooses binary (`1/4`, `1/8`, `1/16`) vs. ternary (`3:2` triplets and unequal quarter+eighth swing triplets) per beat, clusters strummed chord onsets and closes micro-gaps on legato and plucked-bass lines. Pass `swing_notation="realbook_eighth"` (automatic in `tonal_focus=True` on swung tunes) to engrave swung offbeats as standard beamed eighth notes with an italic *Swing* direction at Measure 1 instead of per-beat triplet brackets.
- **Grand-staff splitting & multi-voice allocation:** Dynamic-programming hand-span and continuity splitting onto treble + bass staves (`clef="grand"`), with simultaneous equal-duration notes grouped into chord stacks and staggered lines separated into voices.
- **Publication-grade ties, clefs and percussion:** Splits notes and rests across barlines, half-bar imaginary barlines and into standard single-notehead values (zero MusicXML duration-inference losses), with native support for `treble`, `bass`, `alto`, `tenor` and `percussion` (MusicXML `<unpitched>` + `x`/`circle-x` noteheads and GM Channel 10 MIDI).

```python
from pocket_music import chalk_export, chalk_promote, chalk_transcribe

draft = chalk_transcribe(
    output_path="quartet-chalk.aural",
    audio_path="quartet-mix.wav",
    title="Quartet Study",
    tempo_bpm=120.0,
    meter=[4, 4],
    key_signature={"fifths": -3, "mode": "major"},
    stems=[
        {"id": "tenor", "name": "Tenor Sax (Bb)", "path": "tenor.wav", "role": "melody", "transpose_chromatic": -2, "transpose_diatonic": -1},
        {"id": "piano", "name": "Grand Piano", "path": "piano.wav", "role": "keys", "clef": "grand"},
        {"id": "bass", "name": "Acoustic Bass", "path": "bass.wav", "role": "bass"},
        {"id": "drums", "name": "Drum Kit", "path": "drums.wav", "role": "drums"},
    ],
)

chalk_export(path=draft["path"], output_dir="quartet-draft-notation")

chalk_promote(
    path=draft["path"],
    output_path="quartet-score.aural",
    attribution={
        "actor": "arranger",
        "actor_kind": "human",
        "statement": "Auditioned parts and verified key, clefs and rhythm.",
    },
)
```

## What Chalk does not claim

- Automatic transcription, stem separation, inferred tempo and inferred key signatures are **hypotheses**, never verified musical truth or human listening approval.
- Dense mixes with overlapping same-family instruments can still produce bleed or missed inner voices; inspect `chalk_inspect` (`suppressed_bleed`, `conflicts`, `rms_onset_residual_ms`) and listen before calling `chalk_promote`.
- Pocket never downloads SAM Audio or transcription weights on its own.
