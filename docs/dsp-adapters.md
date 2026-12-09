# Explicit offline DSP adapters

> **In brief.** Pocket refuses hidden resampling, time-stretching or audio
> effects inside its core tools. When you explicitly want offline sample-rate
> conversion, pitch-preserving time-stretching, quantized bar-aligned pre-roll
> warping or an offline effect chain, the DSP adapters run it under a named,
> versioned profile and write to a fresh file while keeping your original
> recording untouched.
>
> **Reach for it when** you need reproducible offline sample-rate conversion or
> pitch-locked tempo warping (for example, converting a 44.1 kHz recording to
> 48 kHz, matching tempo for a practice loop or preparing slot media for the
> [offline set builder](set-builder.md)), or when you want to inspect which
> local DSP backends are available. **You need** nothing extra for
> `catmull_rom_cubic/v1`, local `ffmpeg` (with `libsoxr` / `librubberband`) for
> the high-precision resampling and warping profiles, and `pip install -e '.[dsp]'`
> for optional `pedalboard` effects.

## Discovering installed backends and profiles

Core Pocket stays lean (`numpy`, `scipy`, `soundfile`). Optional binaries and
packages are discovered without installing anything or modifying your system:

```python
from pocket_music.dsp_adapters import (
    discover_dsp_adapters,
    inspect_dsp_capabilities,
    list_dsp_profiles,
)

caps = discover_dsp_adapters()
profiles = list_dsp_profiles()
```

Discovery checks `PATH` and standard macOS/Linux user and system bin
directories (`/opt/homebrew/bin`, `/usr/local/bin`, `~/.local/bin`) — the same
deterministic search exposed by `discover_external_tools()` for
[recording acquisition](acquisition.md). Unavailable profiles report their
missing prerequisite and refuse cleanly if requested.

## Versioned DSP profiles

| Profile | Backend | Purpose |
|---|---|---|
| `catmull_rom_cubic/v1` | Pure NumPy/SciPy (always available) | Dependency-free cubic interpolation fallback when `ffmpeg` is not installed |
| `libsoxr_28bit/v1` | `ffmpeg` `aresample` (`soxr`) | High-precision 28-bit polyphase sinc sample-rate conversion |
| `librubberband_mixed_formant/v1` | `ffmpeg` `rubberband` / Rubber Band Library | Pitch- and formant-preserving offline time-stretching |
| `pedalboard_dsp/v1` | Optional `pocket-music[dsp]` (`pedalboard`) | Declared offline audio effect chains when a full DAW render is unnecessary |

Install the optional effects extra when you want `pedalboard_dsp/v1`:

```sh
python -m pip install -e '.[dsp]'
```

## Resampling, time-stretching and quantized pre-roll warping

Every mutating provider refuses an existing `output_path`, writes explicit
format metadata (`subtype="PCM_24"` by default) and returns a sealed receipt
binding the source SHA-256, output SHA-256, exact profile ID and parameters.

| Provider | Read only | What it does |
|---|---|---|
| `discover_dsp_adapters`, `inspect_dsp_capabilities`, `list_dsp_profiles` | yes | Inspect local `ffmpeg` (`libsoxr`/`librubberband`), `rubberband`, optional `pedalboard` and profile availability (`pocket.dsp-capabilities/v1`) |
| `resample_audio` | no | Resample a local audio file to a fresh `output_path` at `target_sr` under an explicit `profile` (default `libsoxr_28bit/v1`, `pocket.dsp-resample/v1`) |
| `warp_audio` | no | Time-stretch a local audio file from `src_bpm` to `target_bpm` while preserving pitch (default `librubberband_mixed_formant/v1`, optional `target_sr` via `resample_profile`, `pocket.dsp-warp/v1`) |
| `quantized_pre_roll_beats` | yes | Compute an exact integer-bar pre-roll beat offset so pre-warped audio slices preserve Bar-1 Beat-1 parity |
| `build_preroll_warp_markers` | yes | Generate dense warp markers anchored bit-exactly at `pre_beats` for pre-warped audio |
| `warp_slice_with_quantized_preroll` | no | Pre-warp a bounded audio slice to a fresh path with integer-bar pre-roll, tail padding and dense explicit warp markers (`pocket.dsp-preroll-warp/v1`) |

```python
from pocket_music.dsp_adapters import resample_audio, warp_slice_with_quantized_preroll

resampled = resample_audio(
    "source-44k.wav",
    "private/dsp/source-48k.wav",
    target_sr=48000,
    profile="libsoxr_28bit/v1",
)

warped = warp_slice_with_quantized_preroll(
    "source-48k.wav",
    "private/dsp/slot-warped.wav",
    start_sec=32.0,
    duration_beats=128.0,
    src_bpm=126.0,
    play_bpm=128.0,
    preferred_pre_beats=8,
    beats_per_bar=4,
    target_sr=48000,
)
```

Why quantized pre-roll matters: when you slice and time-stretch a passage that
starts partway into a recording, an arbitrary pre-roll shifts the downbeat
phase inside the warped file. Rounding the pre-roll to an exact integer number
of bars (`quantized_pre_roll_beats`) and anchoring dense `warp_markers` at
`pre_beats` keeps Beat 1 aligned when the slice is loaded into an Ableton Live
set or audition renderer.

## What DSP adapters do not do

- They never run implicitly inside [Peek](peek.md), [AURAL](aural.md),
  [musical context](musical-context.md) or [Stitch](stitch.md).
- They apply no hidden normalization, limiting or fades.
- Choosing a high-precision profile is a technical processing choice, not a
  listening verdict on whether a time-stretched recording sounds transparent.
