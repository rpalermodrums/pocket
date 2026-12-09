# Stem isolation

> **In brief.** Extract a focused stem from a bounded passage of a local
> recording. Start with deterministic Mid/Side and Butterworth EQ carving
> (`stem_extract_eq`), which introduces zero neural artifacts when a clean
> spectral pocket exists. When a dense mix requires source separation, inspect
> and run a local offline model (`stem_model_inspect`, `stem_separate_sam`) in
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

## What stem isolation does not claim

- Pocket never installs PyTorch, MLX or SAM Audio, and never downloads model
  checkpoints. You choose and pin your local executable and checkpoint SHA-256.
- Low reconstruction error or clean peak/RMS numbers are technical signal
  measurements, not proof that a stem is free of bleed, phasing or audible
  artifacts. Listen to the extracted WAV before using it in a mix or practice
  loop.
