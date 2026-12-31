# Stem isolation

> **In brief.** Extract a focused stem from a bounded passage of a local
> recording. Start with deterministic Mid/Side and Butterworth EQ carving
> (`stem_extract_eq`), which introduces zero neural artifacts when a clean
> spectral pocket exists. When a dense mix requires source separation, inspect
> and run a local offline model (`stem_model_inspect`, `stem_separate_sam`, `stem_separate_fission`) in
> an isolated subprocess with reconstruction auditing and untouched raw stems.
>
> **Reach for it when** you need an isolated vocal, percussion layer or musical
> phrase from a local recording for transcription, practice study, arranging
> or a mix handoff. **You need** a local audio file; ML separation also needs your own
> separately installed Python runtime and model checkpoint. Pocket never
> downloads weights or installs ML libraries on its own.

## Deterministic EQ and Mid/Side carving (`stem_extract_eq`)

When the target sound sits cleanly in a frequency or stereo pocket — such as a
center-panned vocal hook, an upper percussion break or a sub-free chord phrase
— deterministic filtering avoids neural phase artifacts completely.

```python
from pocket_music.stem_isolation import stem_extract_eq

receipt = stem_extract_eq(
    source_path="recording.wav",
    output_path="private/stems/vocal-hook.wav",
    start_frame=480000,
    end_frame=960000,
    hpf_hz=240.0,
    lpf_hz=8500.0,
    side_attenuation_db=6.0,
    zero_phase=True,
    peak_ceiling_dbfs=-1.0,
)
```

- **Zero-phase default:** Uses cascaded Butterworth high-pass (`hpf_hz`,
  `hpf_order`) and low-pass (`lpf_hz`, `lpf_order`) filters, optional Mid/Side
  focus (`side_attenuation_db`) and an optional parametric presence bell
  (`presence_hz`, `presence_gain_db`, `presence_q`).
- **Optional AURAL attack snapping:** Pass `aural_path` with
  `snap_to_attack=True` (and optional `nominal_bpm`, `snap_window_ms`) to align
  the crop boundary to a nearby measured transient without altering the source
  file.
- **Sealed acoustic receipt (`pocket.stem-extract/v1`):** Records complete
  source SHA-256, exact `[start_frame, end_frame)` bounds, filter settings,
  output hash, RMS and sample peak (`peak_ceiling_dbfs`, `subtype="PCM_24"`).
  Refuses existing output paths.

## Optional offline ML separation (`stem_model_inspect`, `stem_separate_sam`)

When dense overlapping instruments prevent clean EQ carving, Pocket provides a
formalized offline separation boundary for Meta's SAM Audio (`sam_audio_v1`) or
a custom local adapter (`custom_subprocess_v1`):

| Provider | Read only | Purpose |
|---|---|---|
| `stem_model_inspect` | yes | Inspect an explicit local Python executable, checkpoint path (and optional `expected_checkpoint_sha256`), adapter and device (`auto`, `metal`, `cpu`) offline (`pocket.stem-model-inspect/v1`) |
| `stem_separate_sam` | no | Run text-prompted (`prompt`, optional timed `anchors`) target and residual separation in an isolated subprocess and write sealed outputs to a fresh `output_dir` (`pocket.stem-separation/v1`) |

### Safety, preflight and raw-stem preservation

- **Isolated Metal/MLX preflight:** On Apple Silicon, native Metal/MLX driver
  incompatibilities can terminate a process with `SIGTRAP`. Pocket probes the
  selected runtime in an isolated subprocess before separation so a driver
  crash fails cleanly with diagnostic evidence instead of crashing your main
  Python or MCP server process, and supports explicit CPU fallback
  (`device="cpu"`).
- **Reconstruction auditing:** Every separation audits the extracted target and
  residual stems against the exact source passage (`source_frame` alignment,
  finite samples, peak/RMS levels and residual reconstruction error).
- **Opt-in `trim_and_polish`:** Disabled by default (`trim_and_polish=False`).
  When enabled, Pocket writes a separate silence-trimmed, high-pass-cleaned
  derivative (`polish_threshold_dbfs`, `polish_hpf_hz`, `polish_target_rms_dbfs`,
  `polish_peak_ceiling_dbfs`) while leaving the raw model target and residual
  stems completely untouched.

## Multi-stem separation in one pass (`stem_separate_fission`)

`stem_separate_fission` runs Meta's Stem Fission (`stem_fission_v1`, models
`v1-Small`, `v1-Large` and `dereverb-v1-Large`) in the same isolated, offline
subprocess boundary. One call writes `vocals`, `drums`, `bass` and `other` (or
`vocals` and `reverb`) plus an optional exact `residual` into a fresh
`output_dir`, with a multi-stem reconstruction audit
(`pocket.stem-fission/v1`). The same operation is available as `pocket
stem-separate-fission --spec` and as an MCP tool.

- **Apple Silicon:** `dtype="auto"` uses `bfloat16` on Metal (MPS) and CUDA and
  `float32` on CPU. Pocket sets `PYTORCH_ENABLE_MPS_FALLBACK=1` for the runner
  (an existing value in your environment wins).
- **Chunked overlap-add:** Clips longer than `chunk_seconds` (default `30.0`)
  are separated in bounded chunks that share `overlap_seconds` (default `1.5`)
  and are joined with complementary raised-cosine crossfades, so large models
  never need one oversized tensor. Output length equals input length exactly.
  The receipt's `chunking` record lists the chunk count and sizes; pass
  `chunk_seconds=null` for a single pass. Seams are only as clean as the model
  is consistent between chunks, so audition the boundaries.

## Phrase and sub-band stem sculpting (`stem_sculpt_windows`)

`stem_sculpt_windows` is deterministic DSP, not a model. It reduces material
inside explicit time windows of a stem you already have, for example an
embedded vocal chop below 3.2 kHz in a percussion stem, while everything else
keeps its exact samples.

- **Windows:** `{start_sec, end_sec, attenuation, fade_sec}` or beat-mapped
  `{start_beat, end_beat, ...}` with `bpm` and `source_start_sec`.
  `attenuation` is the fraction of the extracted band removed (`1.0` removes it).
  Windows must not overlap.
- **Phase-exact:** Inside a window the output is `stem - band(stem) * envelope`,
  where `band` is zero-phase (forward/backward Butterworth) and `band_hz` of
  `[0, 3200]` selects the low sub-band (omit it to act on the whole stem).
  Content above the band keeps its phase. The raised-cosine envelope is exactly
  zero at both window edges, so every sample outside the windows is bit-identical
  to the input stem.
- **Optional extras:** `compensatory_gain_db` applies a flat gain to what remains
  inside the windows, and `dub_throws` add delayed, optionally band-limited
  repeats of a captured span. Throw landing spans are declared as modified
  regions in the receipt.
- **Receipt (`pocket.stem-sculpt/v1`):** records `outside_window_max_abs_diff`
  (measured on the written file), `window_rms_delta_db`, the exact modified frame
  span, and per-window stem/band energy and neighbouring-context levels. The
  `source_path` mix must match the stem's sample rate and frame count and is
  used for identity and mix-level context; nothing is resampled. `output_path`
  must be fresh and integer formats refuse to clip.

## What stem isolation does not claim

- Pocket never installs PyTorch, MLX or SAM Audio, and never downloads model
  checkpoints. You choose and pin your local executable and checkpoint SHA-256.
- Window sculpting measures sample differences; it does not judge whether a
  chop, vocal or hat is musically better removed.
- Low reconstruction error or clean peak/RMS numbers are technical signal
  measurements, not proof that a stem is free of bleed, phasing or audible
  artifacts. Listen to the extracted WAV before using it in a mix or practice
  loop.
