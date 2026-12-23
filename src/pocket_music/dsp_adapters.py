# SPDX-License-Identifier: AGPL-3.0-only
"""Explicit, versioned offline DSP adapters (libsoxr, librubberband, Catmull-Rom cubic, optional pedalboard).

All adapters are strictly opt-in and never modify source recordings in place:
- No implicit resampling, normalization, fades, or crop expansion.
- Deterministic binary discovery across PATH and standard macOS/Linux bin directories.
- Clean capability refusal (PocketError) when an explicit strict adapter/extra is unavailable.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

from .assets import identify_audio, sha256_file
from .errors import PocketError

SCHEMA_CAPABILITIES = "pocket.dsp-capabilities/v1"
SCHEMA_RESAMPLE = "pocket.dsp-resample/v1"
SCHEMA_WARP = "pocket.dsp-warp/v1"
SCHEMA_PREROLL_WARP = "pocket.dsp-preroll-warp/v1"

PROFILE_LIBSOXR_28BIT = "libsoxr_28bit/v1"
PROFILE_LIBRUBBERBAND_MIXED_FORMANT = "librubberband_mixed_formant/v1"
PROFILE_CATMULL_ROM_CUBIC = "catmull_rom_cubic/v1"
PROFILE_PEDALBOARD_DSP = "pedalboard_dsp/v1"

_RESAMPLE_PROFILES = (PROFILE_LIBSOXR_28BIT, PROFILE_CATMULL_ROM_CUBIC)
_WARP_PROFILES = (PROFILE_LIBRUBBERBAND_MIXED_FORMANT,)
_EFFECT_PROFILES = (PROFILE_PEDALBOARD_DSP,)
_ALL_PROFILES = (*_RESAMPLE_PROFILES, *_WARP_PROFILES, *_EFFECT_PROFILES)

_TOOL_NAMES = ("ffmpeg", "ffprobe", "rubberband")
_MIN_TEMPO_RATIO = 0.25
_MAX_TEMPO_RATIO = 4.0
_MIN_PITCH_RATIO = 0.25
_MAX_PITCH_RATIO = 4.0
_VALID_TRANSIENTS = ("crisp", "mixed", "smooth")
_VALID_FORMANTS = ("shifted", "preserved")
_VALID_WINDOWS = ("standard", "short", "long")
_VALID_DETECTORS = ("compound", "percussive", "soft")
_VALID_PITCHQ = ("speed", "quality", "consistency")


def _tool_search_dirs() -> tuple[Path, ...]:
    return (
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        Path.home() / ".local" / "bin",
    )


def _find_executable(executable: str) -> str | None:
    if not isinstance(executable, str) or not executable.strip():
        return None
    if os.sep in executable or (os.altsep and os.altsep in executable):
        candidate = Path(executable).expanduser()
        return str(candidate) if candidate.is_file() and os.access(candidate, os.X_OK) else None
    found = shutil.which(executable)
    if found:
        return found
    for directory in _tool_search_dirs():
        candidate = directory / executable
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def discover_external_tools() -> dict[str, str | None]:
    """Deterministically discover DSP binaries across PATH and standard user/system bin dirs."""
    return {name: _find_executable(name) for name in _TOOL_NAMES}


def _probe_ffmpeg_filters(ffmpeg_path: str | None) -> tuple[bool, bool]:
    if not ffmpeg_path:
        return False, False
    try:
        proc = subprocess.run(
            [ffmpeg_path, "-hide_banner", "-filters"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False, False
    if proc.returncode != 0:
        return False, False
    txt = proc.stdout or ""
    has_aresample = "aresample" in txt
    has_rubberband = "rubberband" in txt
    has_soxr = has_aresample
    if has_aresample:
        try:
            help_proc = subprocess.run(
                [ffmpeg_path, "-hide_banner", "-h", "filter=aresample"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if help_proc.returncode == 0 and help_proc.stdout:
                # Confirm ffmpeg was built with libsoxr or exposes resampler options.
                conf_proc = subprocess.run(
                    [ffmpeg_path, "-hide_banner", "-version"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                ver_txt = conf_proc.stdout or ""
                if "--enable-libsoxr" in ver_txt:
                    has_soxr = True
                elif "--disable-libsoxr" in ver_txt:
                    has_soxr = False
        except (OSError, subprocess.TimeoutExpired):
            pass
    return has_soxr, has_rubberband


def _pedalboard_available() -> tuple[bool, str | None]:
    if "pedalboard" in sys.modules and sys.modules["pedalboard"] is None:
        return False, None
    try:
        spec = importlib.util.find_spec("pedalboard")
    except (ImportError, ValueError):
        return False, None
    if spec is None:
        return False, None
    try:
        ver = importlib.metadata.version("pedalboard")
    except importlib.metadata.PackageNotFoundError:
        ver = None
    return True, ver


def _require_pedalboard():
    if "pedalboard" in sys.modules and sys.modules["pedalboard"] is None:
        raise PocketError(
            "Optional pedalboard DSP adapter is unavailable; install pocket-music[dsp] to enable pedalboard_dsp/v1"
        )
    try:
        import pedalboard  # type: ignore[import-not-found]
    except ImportError as exc:
        raise PocketError(
            "Optional pedalboard DSP adapter is missing; install pocket-music[dsp] to enable pedalboard_dsp/v1"
        ) from exc
    if pedalboard is None:
        raise PocketError(
            "Optional pedalboard DSP adapter is unavailable; install pocket-music[dsp] to enable pedalboard_dsp/v1"
        )
    return pedalboard


def list_dsp_profiles() -> dict[str, dict]:
    """Return all versioned DSP profiles and their current runtime availability."""
    tools = discover_external_tools()
    ffmpeg_path = tools.get("ffmpeg")
    has_soxr, has_rb = _probe_ffmpeg_filters(ffmpeg_path)
    pb_avail, pb_ver = _pedalboard_available()

    return {
        PROFILE_LIBSOXR_28BIT: {
            "profile": PROFILE_LIBSOXR_28BIT,
            "kind": "resample",
            "available": bool(ffmpeg_path and has_soxr),
            "backend": "ffmpeg_libsoxr",
            "requires": ["ffmpeg (libsoxr)"],
            "description": "28-bit mastering-grade polyphase sinc sample-rate conversion via ffmpeg libsoxr.",
        },
        PROFILE_LIBRUBBERBAND_MIXED_FORMANT: {
            "profile": PROFILE_LIBRUBBERBAND_MIXED_FORMANT,
            "kind": "time_stretch",
            "available": bool(ffmpeg_path and has_rb),
            "backend": "ffmpeg_librubberband",
            "requires": ["ffmpeg (librubberband)"],
            "description": "Pitch- and formant-preserving phase-vocoder time-stretching via ffmpeg librubberband.",
        },
        PROFILE_CATMULL_ROM_CUBIC: {
            "profile": PROFILE_CATMULL_ROM_CUBIC,
            "kind": "resample",
            "available": True,
            "backend": "numpy_catmull_rom",
            "requires": [],
            "description": "Deterministic 4-point Catmull-Rom cubic interpolation requiring zero external binaries.",
        },
        PROFILE_PEDALBOARD_DSP: {
            "profile": PROFILE_PEDALBOARD_DSP,
            "kind": "effects",
            "available": pb_avail,
            "backend": "pedalboard",
            "requires": ["pocket-music[dsp] (pedalboard)"],
            "version": pb_ver,
            "description": "Optional Spotify pedalboard offline effect chain adapter ([dsp] extra).",
        },
    }


def inspect_dsp_capabilities() -> dict:
    """Inspect external DSP binaries, optional packages, and versioned DSP profiles."""
    tools = discover_external_tools()
    ffmpeg_path = tools.get("ffmpeg")
    ffprobe_path = tools.get("ffprobe")
    rubberband_path = tools.get("rubberband")
    has_soxr, has_rb = _probe_ffmpeg_filters(ffmpeg_path)
    pb_avail, pb_ver = _pedalboard_available()
    profiles = list_dsp_profiles()

    return {
        "schema": SCHEMA_CAPABILITIES,
        "ffmpeg": {
            "available": bool(ffmpeg_path),
            "path": ffmpeg_path,
            "soxr": has_soxr,
            "rubberband": has_rb,
        },
        "ffprobe": {
            "available": bool(ffprobe_path),
            "path": ffprobe_path,
        },
        "rubberband": {
            "available": bool(rubberband_path),
            "path": rubberband_path,
        },
        "pedalboard": {
            "available": pb_avail,
            "version": pb_ver,
            "extra": "dsp",
            "status": "available" if pb_avail else "requires_optional_setup",
        },
        "scipy": {
            "available": True,
            "version": importlib.metadata.version("scipy"),
        },
        "soundfile": {
            "available": True,
            "version": importlib.metadata.version("soundfile"),
        },
        "profiles": profiles,
    }


def discover_dsp_adapters() -> dict:
    """Alias for inspect_dsp_capabilities() exposing structured DSP adapter status."""
    return inspect_dsp_capabilities()


def _validate_pcm_array(pcm: np.ndarray) -> tuple[np.ndarray, bool]:
    arr = np.asarray(pcm)
    if arr.dtype == np.bool_ or arr.dtype.kind not in ("f", "i", "u"):
        raise PocketError("PCM audio must be a numeric array")
    arr_f = np.asarray(arr, dtype=np.float64)
    if arr_f.ndim not in (1, 2):
        raise PocketError("PCM audio must be 1D or 2D (frames, channels)")
    if arr_f.shape[0] < 1:
        raise PocketError("PCM audio must contain at least 1 sample frame")
    if arr_f.ndim == 2 and arr_f.shape[1] < 1:
        raise PocketError("PCM audio must have at least 1 channel")
    if not np.all(np.isfinite(arr_f)):
        raise PocketError("PCM audio must contain only finite samples (non-NaN/Inf)")
    was_1d = arr_f.ndim == 1
    return (arr_f[:, None] if was_1d else arr_f), was_1d


def _validate_positive_rate(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0 or value > 768000:
        raise PocketError(f"{name} must be an integer sample rate in (0, 768000]")
    return value


def _catmull_rom_resample_2d(pcm_2d: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    n_in = len(pcm_2d)
    n_out = max(1, round(n_in * float(sr_out) / float(sr_in)))
    if n_in == 1:
        return np.repeat(pcm_2d, n_out, axis=0)
    idx = np.arange(n_out, dtype=np.float64) * (float(sr_in) / float(sr_out))
    idx = np.clip(idx, 0.0, float(n_in - 1))
    i1 = np.floor(idx).astype(np.int64)
    t = (idx - i1)[:, None]
    p0 = pcm_2d[np.clip(i1 - 1, 0, n_in - 1)]
    p1 = pcm_2d[np.clip(i1, 0, n_in - 1)]
    p2 = pcm_2d[np.clip(i1 + 1, 0, n_in - 1)]
    p3 = pcm_2d[np.clip(i1 + 2, 0, n_in - 1)]
    t2 = t * t
    t3 = t2 * t
    return 0.5 * (
        (2.0 * p1)
        + (-p0 + p2) * t
        + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * t2
        + (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * t3
    )


def _run_ffmpeg_filter_pcm(
    ffmpeg_path: str,
    pcm_2d: np.ndarray,
    sr_in: int,
    af_filter: str,
    *,
    sr_out: int | None = None,
) -> tuple[np.ndarray, int]:
    with tempfile.TemporaryDirectory(prefix="pocket_dsp_") as td:
        td_p = Path(td)
        in_wav = td_p / "in.wav"
        out_wav = td_p / "out.wav"
        sf.write(str(in_wav), pcm_2d, sr_in, subtype="DOUBLE")
        cmd = [
            ffmpeg_path,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(in_wav),
            "-af",
            af_filter,
        ]
        if sr_out is not None:
            cmd.extend(["-ar", str(sr_out)])
        cmd.extend(["-c:a", "pcm_f64le", str(out_wav)])
        try:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PocketError(f"ffmpeg DSP execution failed: {exc}") from exc
        if proc.returncode != 0 or not out_wav.is_file():
            err_tail = (proc.stderr or "").strip()[-400:]
            raise PocketError(f"ffmpeg DSP filter failed ({proc.returncode}): {err_tail or 'unknown error'}")
        out_2d, actual_sr = sf.read(str(out_wav), dtype="float64", always_2d=True)
        return out_2d, int(actual_sr)


def resample_pcm_profile(
    pcm: np.ndarray,
    sr_in: int,
    sr_out: int,
    *,
    profile: str = PROFILE_CATMULL_ROM_CUBIC,
) -> tuple[np.ndarray, int]:
    """Explicitly resample PCM using a versioned DSP profile."""
    if profile not in _RESAMPLE_PROFILES:
        raise PocketError(f"Unsupported or unknown resampling profile: {profile}")
    pcm_2d, was_1d = _validate_pcm_array(pcm)
    sr_in_i = _validate_positive_rate(sr_in, "sr_in")
    sr_out_i = _validate_positive_rate(sr_out, "sr_out")

    if profile == PROFILE_LIBSOXR_28BIT:
        ffmpeg_path = discover_external_tools().get("ffmpeg")
        if not ffmpeg_path:
            raise PocketError("ffmpeg binary unavailable for libsoxr_28bit/v1 resampling")
        has_soxr, _ = _probe_ffmpeg_filters(ffmpeg_path)
        if not has_soxr:
            raise PocketError("ffmpeg build does not expose libsoxr aresample filter")
        if sr_in_i == sr_out_i:
            out_2d = pcm_2d.copy()
            actual_sr = sr_out_i
        else:
            af = f"aresample={sr_out_i}:resampler=soxr:precision=28"
            out_2d, actual_sr = _run_ffmpeg_filter_pcm(
                ffmpeg_path, pcm_2d, sr_in_i, af, sr_out=sr_out_i
            )
    else:
        if sr_in_i == sr_out_i:
            out_2d = pcm_2d.copy()
        else:
            out_2d = _catmull_rom_resample_2d(pcm_2d, sr_in_i, sr_out_i)
        actual_sr = sr_out_i

    return (out_2d[:, 0] if was_1d else out_2d), actual_sr


def time_stretch_pcm_profile(
    pcm: np.ndarray,
    sample_rate: int,
    *,
    tempo_ratio: float,
    pitch_ratio: float = 1.0,
    profile: str = PROFILE_LIBRUBBERBAND_MIXED_FORMANT,
    transients: str = "crisp",
    formant: str = "preserved",
    window: str = "standard",
    detector: str = "compound",
    pitchq: str = "quality",
) -> np.ndarray:
    """Explicitly time-stretch PCM using a versioned phase-vocoder DSP profile."""
    if profile not in _WARP_PROFILES:
        raise PocketError(f"Unsupported or unknown time-stretch profile: {profile}")
    pcm_2d, was_1d = _validate_pcm_array(pcm)
    sr_i = _validate_positive_rate(sample_rate, "sample_rate")

    if isinstance(tempo_ratio, bool) or not isinstance(tempo_ratio, (int, float)):
        raise PocketError("tempo_ratio must be a finite numeric ratio")
    t_ratio = float(tempo_ratio)
    if not math.isfinite(t_ratio) or not (_MIN_TEMPO_RATIO <= t_ratio <= _MAX_TEMPO_RATIO):
        raise PocketError(
            f"tempo_ratio {t_ratio} out of safe range [{_MIN_TEMPO_RATIO}, {_MAX_TEMPO_RATIO}]"
        )

    if isinstance(pitch_ratio, bool) or not isinstance(pitch_ratio, (int, float)):
        raise PocketError("pitch_ratio must be a finite numeric ratio")
    p_ratio = float(pitch_ratio)
    if not math.isfinite(p_ratio) or not (_MIN_PITCH_RATIO <= p_ratio <= _MAX_PITCH_RATIO):
        raise PocketError(
            f"pitch_ratio {p_ratio} out of safe range [{_MIN_PITCH_RATIO}, {_MAX_PITCH_RATIO}]"
        )

    if transients not in _VALID_TRANSIENTS:
        raise PocketError(f"transients must be one of {_VALID_TRANSIENTS}")
    if formant not in _VALID_FORMANTS:
        raise PocketError(f"formant must be one of {_VALID_FORMANTS}")
    if window not in _VALID_WINDOWS:
        raise PocketError(f"window must be one of {_VALID_WINDOWS}")
    if detector not in _VALID_DETECTORS:
        raise PocketError(f"detector must be one of {_VALID_DETECTORS}")
    if pitchq not in _VALID_PITCHQ:
        raise PocketError(f"pitchq must be one of {_VALID_PITCHQ}")

    ffmpeg_path = discover_external_tools().get("ffmpeg")
    if not ffmpeg_path:
        raise PocketError("ffmpeg binary unavailable for librubberband_mixed_formant/v1 warping")
    _, has_rb = _probe_ffmpeg_filters(ffmpeg_path)
    if not has_rb:
        raise PocketError("ffmpeg build does not include the librubberband filter")

    if abs(t_ratio - 1.0) <= 1e-9 and abs(p_ratio - 1.0) <= 1e-9:
        out_2d = pcm_2d.copy()
    else:
        af = (
            f"rubberband=tempo={t_ratio:.8f}:pitch={p_ratio:.8f}:"
            f"transients={transients}:detector={detector}:window={window}:"
            f"pitchq={pitchq}:formant={formant}:channels=together"
        )
        out_2d, _ = _run_ffmpeg_filter_pcm(ffmpeg_path, pcm_2d, sr_i, af)

    return out_2d[:, 0] if was_1d else out_2d


def apply_effect_profile(
    pcm: np.ndarray,
    sample_rate: int,
    *,
    profile: str = PROFILE_PEDALBOARD_DSP,
    chain: list[dict] | None = None,
) -> np.ndarray:
    """Apply an explicit optional pedalboard effect chain ([dsp] extra)."""
    if profile not in _EFFECT_PROFILES:
        raise PocketError(f"Unsupported or unknown effect profile: {profile}")
    pcm_2d, was_1d = _validate_pcm_array(pcm)
    sr_i = _validate_positive_rate(sample_rate, "sample_rate")
    pb = _require_pedalboard()

    effects = []
    if chain is None:
        effects.append(pb.Gain(gain_db=0.0))
    else:
        if not isinstance(chain, list):
            raise PocketError("effect chain must be a list of effect specs")
        for spec in chain:
            if not isinstance(spec, dict) or "type" not in spec:
                raise PocketError("Each effect spec in chain must be a dict with 'type'")
            etype = str(spec["type"])
            if etype == "gain":
                effects.append(pb.Gain(gain_db=float(spec.get("gain_db", 0.0))))
            elif etype == "highpass":
                effects.append(pb.HighpassFilter(cutoff_frequency_hz=float(spec.get("cutoff_hz", 30.0))))
            elif etype == "lowpass":
                effects.append(pb.LowpassFilter(cutoff_frequency_hz=float(spec.get("cutoff_hz", 18000.0))))
            elif etype == "limiter":
                effects.append(
                    pb.Limiter(
                        threshold_db=float(spec.get("threshold_db", -1.5)),
                        release_ms=float(spec.get("release_ms", 100.0)),
                    )
                )
            elif etype == "compressor":
                effects.append(
                    pb.Compressor(
                        threshold_db=float(spec.get("threshold_db", -16.0)),
                        ratio=float(spec.get("ratio", 1.5)),
                        attack_ms=float(spec.get("attack_ms", 10.0)),
                        release_ms=float(spec.get("release_ms", 100.0)),
                    )
                )
            else:
                raise PocketError(f"Unsupported pedalboard effect type: {etype}")

    board = pb.Pedalboard(effects)
    # pedalboard operates on float32 with shape (channels, samples)
    in_f32 = np.ascontiguousarray(pcm_2d.T, dtype=np.float32)
    out_f32 = board.process(in_f32, float(sr_i))
    out_2d = np.asarray(out_f32.T, dtype=np.float64)
    return out_2d[:, 0] if was_1d else out_2d


def _prepare_output_path(input_path: str, output_path: str) -> tuple[Path, Path]:
    if not isinstance(input_path, str) or not input_path.strip():
        raise PocketError("input_path must be a non-empty string")
    if not isinstance(output_path, str) or not output_path.strip():
        raise PocketError("output_path must be a non-empty string")
    in_p = Path(input_path).expanduser().resolve()
    out_p = Path(output_path).expanduser().resolve()
    if not in_p.is_file():
        raise PocketError(f"Input audio file does not exist: {input_path}")
    if out_p == in_p:
        raise PocketError("output_path must not overwrite input_path")
    if out_p.exists():
        raise PocketError(f"output_path already exists; choose a fresh path: {output_path}")
    out_p.parent.mkdir(parents=True, exist_ok=True)
    return in_p, out_p


def resample_audio(
    input_path: str,
    output_path: str,
    *,
    target_sr: int,
    profile: str = PROFILE_LIBSOXR_28BIT,
    subtype: str = "PCM_24",
) -> dict:
    """Explicitly resample an audio file to a new output path using a versioned DSP profile."""
    in_p, out_p = _prepare_output_path(input_path, output_path)
    target_sr_i = _validate_positive_rate(target_sr, "target_sr")
    src_asset = identify_audio(str(in_p))
    pcm, sr_in = sf.read(str(in_p), dtype="float64", always_2d=True)
    out_pcm, sr_out = resample_pcm_profile(pcm, int(sr_in), target_sr_i, profile=profile)
    sf.write(str(out_p), out_pcm, sr_out, subtype=subtype)
    out_asset = identify_audio(str(out_p))
    return {
        "schema": SCHEMA_RESAMPLE,
        "profile": profile,
        "source_path": str(in_p),
        "source_sha256": src_asset["sha256"],
        "output_path": str(out_p),
        "output_sha256": out_asset["sha256"],
        "sample_rate_in": int(sr_in),
        "sample_rate_out": int(sr_out),
        "frames_in": len(pcm),
        "frames_out": len(out_pcm),
        "channels": int(out_pcm.shape[1]),
    }


def warp_audio(
    input_path: str,
    output_path: str,
    *,
    src_bpm: float,
    target_bpm: float,
    target_sr: int | None = None,
    profile: str = PROFILE_LIBRUBBERBAND_MIXED_FORMANT,
    resample_profile: str = PROFILE_LIBSOXR_28BIT,
    subtype: str = "PCM_24",
) -> dict:
    """Explicitly time-stretch an audio file to a new output path while preserving pitch."""
    in_p, out_p = _prepare_output_path(input_path, output_path)
    for name, val in (("src_bpm", src_bpm), ("target_bpm", target_bpm)):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
            raise PocketError(f"{name} must be a finite number")
        if not 20.0 <= float(val) <= 400.0:
            raise PocketError(f"{name} must be in [20, 400]")

    src_asset = identify_audio(str(in_p))
    pcm, sr_in = sf.read(str(in_p), dtype="float64", always_2d=True)
    work_sr = int(sr_in)
    if target_sr is not None:
        target_sr_i = _validate_positive_rate(target_sr, "target_sr")
        if target_sr_i != work_sr:
            pcm, work_sr = resample_pcm_profile(pcm, work_sr, target_sr_i, profile=resample_profile)

    tempo_ratio = float(target_bpm) / float(src_bpm)
    warped = time_stretch_pcm_profile(pcm, work_sr, tempo_ratio=tempo_ratio, profile=profile)
    sf.write(str(out_p), warped, work_sr, subtype=subtype)
    out_asset = identify_audio(str(out_p))
    return {
        "schema": SCHEMA_WARP,
        "profile": profile,
        "resample_profile": resample_profile if target_sr is not None and int(target_sr) != int(sr_in) else None,
        "source_path": str(in_p),
        "source_sha256": src_asset["sha256"],
        "output_path": str(out_p),
        "output_sha256": out_asset["sha256"],
        "src_bpm": float(src_bpm),
        "target_bpm": float(target_bpm),
        "tempo_ratio": round(tempo_ratio, 8),
        "sample_rate": work_sr,
        "frames_out": len(warped),
        "channels": int(warped.shape[1]),
    }


def quantized_pre_roll_beats(
    start_sec: float,
    src_bpm: float,
    *,
    preferred_pre_beats: int = 8,
    beats_per_bar: int = 4,
) -> dict:
    """IMP-35: Choose an exact integer-bar pre-roll in beats (never a fixed-second offset)."""
    if isinstance(start_sec, bool) or not isinstance(start_sec, (int, float)) or not math.isfinite(start_sec):
        raise PocketError("start_sec must be a finite number")
    if float(start_sec) < 0.0:
        raise PocketError("start_sec must be >= 0.0")
    if isinstance(src_bpm, bool) or not isinstance(src_bpm, (int, float)) or not math.isfinite(src_bpm):
        raise PocketError("src_bpm must be a finite number")
    if not 20.0 <= float(src_bpm) <= 400.0:
        raise PocketError("src_bpm must be in [20, 400]")
    if isinstance(preferred_pre_beats, bool) or not isinstance(preferred_pre_beats, int) or preferred_pre_beats < 0:
        raise PocketError("preferred_pre_beats must be a non-negative integer")
    if isinstance(beats_per_bar, bool) or not isinstance(beats_per_bar, int) or beats_per_bar < 1:
        raise PocketError("beats_per_bar must be a positive integer")

    src_spb = 60.0 / float(src_bpm)
    max_bar_beats = (preferred_pre_beats // beats_per_bar) * beats_per_bar
    pre_beats = 0
    for cand in range(max_bar_beats, 0, -beats_per_bar):
        if float(start_sec) + 1e-9 >= float(cand) * src_spb:
            pre_beats = cand
            break
    pre_roll_sec = float(pre_beats) * src_spb
    read_start_sec = max(0.0, float(start_sec) - pre_roll_sec)
    return {
        "pre_beats": int(pre_beats),
        "pre_roll_sec": round(pre_roll_sec, 8),
        "read_start_sec": round(read_start_sec, 8),
        "src_bpm": float(src_bpm),
        "beats_per_bar": int(beats_per_bar),
    }


def build_preroll_warp_markers(
    pre_beats: float,
    play_bpm: float,
    total_duration_sec: float,
    *,
    step_beats: float = 4.0,
) -> list[list[float]]:
    """IMP-35: Build dense explicit warp_markers anchored bit-exactly at beat=pre_beats -> pre_beats * 60 / play_bpm."""
    if isinstance(pre_beats, bool) or not isinstance(pre_beats, (int, float)) or not math.isfinite(pre_beats):
        raise PocketError("pre_beats must be a finite number")
    if float(pre_beats) < 0.0:
        raise PocketError("pre_beats must be >= 0")
    if isinstance(play_bpm, bool) or not isinstance(play_bpm, (int, float)) or not math.isfinite(play_bpm):
        raise PocketError("play_bpm must be a finite number")
    if not 20.0 <= float(play_bpm) <= 400.0:
        raise PocketError("play_bpm must be in [20, 400]")
    if (
        isinstance(total_duration_sec, bool)
        or not isinstance(total_duration_sec, (int, float))
        or not math.isfinite(total_duration_sec)
        or float(total_duration_sec) <= 0.0
    ):
        raise PocketError("total_duration_sec must be a positive finite number")
    if isinstance(step_beats, bool) or not isinstance(step_beats, (int, float)) or float(step_beats) <= 0.0:
        raise PocketError("step_beats must be positive")

    play_spb = 60.0 / float(play_bpm)
    total_beats = float(total_duration_sec) / play_spb
    pb = float(pre_beats)
    step = float(step_beats)

    beats_list: list[float] = [0.0]
    if pb > 1e-6:
        b = step
        while b < pb - 1e-6:
            beats_list.append(b)
            b += step
        if pb <= total_beats + 1e-6:
            beats_list.append(pb)
    b = pb + step
    while b < total_beats - 1e-4:
        beats_list.append(b)
        b += step
    if total_beats > beats_list[-1] + 1e-4:
        beats_list.append(total_beats)

    markers: list[list[float]] = []
    for beat_val in beats_list:
        sec_val = beat_val * play_spb
        if markers and (sec_val <= markers[-1][0] + 1e-7 or beat_val <= markers[-1][1] + 1e-7):
            continue
        markers.append([round(sec_val, 8), round(beat_val, 8)])

    if len(markers) < 2:
        markers = [[0.0, 0.0], [round(float(total_duration_sec), 8), round(total_beats, 8)]]
    return markers


def warp_slice_with_quantized_preroll(
    input_path: str,
    output_path: str,
    *,
    start_sec: float,
    duration_beats: float,
    src_bpm: float,
    play_bpm: float,
    preferred_pre_beats: int = 8,
    beats_per_bar: int = 4,
    tail_pad_beats: float = 24.0,
    target_sr: int | None = 48000,
    profile: str = PROFILE_LIBRUBBERBAND_MIXED_FORMANT,
    resample_profile: str = PROFILE_LIBSOXR_28BIT,
    step_beats: float = 4.0,
    subtype: str = "PCM_24",
) -> dict:
    """IMP-35: Pre-warp an audio slice using an exact integer-bar pre-roll and dense explicit warp_markers.

    Preserves Bar-1 Beat-1 parity (IMP-31) bit-exactly at loop_start_beat = float(pre_beats) and
    new_start_sec = pre_beats * 60.0 / play_bpm without re-snapping to a fresh .aural grid.
    """
    in_p, out_p = _prepare_output_path(input_path, output_path)
    if isinstance(duration_beats, bool) or not isinstance(duration_beats, (int, float)) or float(duration_beats) <= 0.0:
        raise PocketError("duration_beats must be a positive finite number")
    if isinstance(tail_pad_beats, bool) or not isinstance(tail_pad_beats, (int, float)) or float(tail_pad_beats) < 0.0:
        raise PocketError("tail_pad_beats must be >= 0")
    for name, val in (("src_bpm", src_bpm), ("play_bpm", play_bpm)):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
            raise PocketError(f"{name} must be a finite number")
        if not 20.0 <= float(val) <= 400.0:
            raise PocketError(f"{name} must be in [20, 400]")

    pre_info = quantized_pre_roll_beats(
        float(start_sec),
        float(src_bpm),
        preferred_pre_beats=preferred_pre_beats,
        beats_per_bar=beats_per_bar,
    )
    pre_beats = int(pre_info["pre_beats"])
    pre_s = float(pre_info["pre_roll_sec"])
    read_s0 = float(pre_info["read_start_sec"])

    src_spb = 60.0 / float(src_bpm)
    play_spb = 60.0 / float(play_bpm)
    need_src_s = pre_s + (float(duration_beats) + float(tail_pad_beats)) * src_spb

    info = sf.info(str(in_p))
    sr_in = int(info.samplerate)
    f0 = max(0, round(read_s0 * sr_in))
    f1 = min(int(info.frames), f0 + max(1, round(need_src_s * sr_in)))
    if f1 <= f0 + 16:
        raise PocketError("Requested slice window extends beyond or is too short in source audio")

    src_sha = sha256_file(str(in_p))
    pcm, _ = sf.read(str(in_p), start=f0, stop=f1, dtype="float64", always_2d=True)
    if pcm.shape[1] == 1:
        pcm = np.repeat(pcm, 2, axis=1)

    work_sr = sr_in
    if target_sr is not None:
        target_sr_i = _validate_positive_rate(target_sr, "target_sr")
        if target_sr_i != work_sr:
            pcm, work_sr = resample_pcm_profile(pcm, work_sr, target_sr_i, profile=resample_profile)

    tempo_ratio = float(play_bpm) / float(src_bpm)
    if abs(tempo_ratio - 1.0) > 1e-9:
        warped = time_stretch_pcm_profile(pcm, work_sr, tempo_ratio=tempo_ratio, profile=profile)
    else:
        warped = pcm

    sf.write(str(out_p), warped, work_sr, subtype=subtype)
    out_sha = sha256_file(str(out_p))
    out_dur_s = len(warped) / float(work_sr)
    warp_markers = build_preroll_warp_markers(
        pre_beats,
        float(play_bpm),
        out_dur_s,
        step_beats=step_beats,
    )
    new_start_s = float(pre_beats) * play_spb

    return {
        "schema": SCHEMA_PREROLL_WARP,
        "profile": profile,
        "source_path": str(in_p),
        "source_sha256": src_sha,
        "output_path": str(out_p),
        "output_sha256": out_sha,
        "src_bpm": float(src_bpm),
        "play_bpm": float(play_bpm),
        "tempo_ratio": round(tempo_ratio, 8),
        "pre_beats": pre_beats,
        "pre_roll_sec": round(pre_s, 8),
        "read_start_sec": round(read_s0, 8),
        "loop_start_beat": float(pre_beats),
        "new_start_sec": round(new_start_s, 8),
        "duration_beats": float(duration_beats),
        "sample_rate": work_sr,
        "frames": len(warped),
        "channels": int(warped.shape[1]),
        "warp_markers": warp_markers,
        "resnap_allowed": False,
    }
