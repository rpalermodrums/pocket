# SPDX-License-Identifier: AGPL-3.0-only
"""Fast transition-window audition loop bridging set_build_als, aural_handoff_batch, and branch diffs."""

from __future__ import annotations

import copy
import gc
import gzip
import hashlib
import itertools
import json
import math
import os
import platform
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import butter, fftconvolve, sosfilt, sosfiltfilt

from .assets import identify_audio, sha256_file
from .aural_handoff import aural_handoff_batch
from .clasp import enforce_clasp_read_path
from .errors import PocketError

PLAN_SCHEMA = "pocket.set-audition-plan/v1"
REVIEW_SCHEMA = "pocket.set-audition-review/v1"
DELIVERY_VERIFY_SCHEMA = "pocket.render-delivery/v1"
TRANSITION_STRUCTURE_SCHEMA = "pocket.transition-structure/v1"
HANDOFF_MANIFEST_SCHEMA = "pocket.aural-handoff-manifest/v1"
_GIB2_BYTES = 2_147_483_647  # Signed 32-bit byte-offset cliff for FLAC / macOS CoreAudio
_SAFE_FLAC_WARN_BYTES = 2_097_152_000  # 2,000 MiB warning threshold
_VALID_BAND_PROFILES = ("v1", "four_band")
_VALID_STAGING_MODES = ("default", "open_master")
_VALID_ENVELOPE_PROFILES = ("strict", "cohesive")
_VALID_DSP_PROFILES = (
    "catmull_rom_cubic/v1",
    "libsoxr_28bit/v1",
    "librubberband_mixed_formant/v1",
    "pedalboard_dsp/v1",
)
_FOUR_BAND_MODES = (
    "harmonic_weave",
    "stem_handoff",
    "chapter_breath",
    "subdivision_pivot",
    "tight_hat_breakbeat",
    "rotary_groove_blend",
    "breakbeat_quick_blend",
    "melodic_cadence_handoff",
    "isolator_dub_wash",
)
_SHORT_OVERLAP_FOUR_BAND_MODES = (
    "melodic_cadence_handoff",
    "isolator_dub_wash",
)
_DEFAULT_HPF_HZ = 32.0
_HANDOFF_HPF_HZ = 240.0


def _uses_4band_overlap(style: str | None, overlap_beats: float) -> bool:
    if not style or style not in _FOUR_BAND_MODES:
        return False
    return overlap_beats >= 4.0 or (style in _SHORT_OVERLAP_FOUR_BAND_MODES and overlap_beats > 0.0)


def _group_send_throws(
    rev_spec,
    del_spec,
    *,
    default_rev_level: float = 0.24,
    default_dly_level: float = 0.22,
) -> list[tuple[float, float, float, float]]:
    """Group reverb and delay send throws by their exact beat intervals without discarding mismatched timelines."""
    rev_items = ([rev_spec] if isinstance(rev_spec, dict) else list(rev_spec)) if rev_spec else []
    del_items = ([del_spec] if isinstance(del_spec, dict) else list(del_spec)) if del_spec else []
    grouped: dict[tuple[float, float], list[float]] = {}
    for r_it in rev_items:
        key = (round(float(r_it["rel_start_beat"]), 6), round(float(r_it["rel_end_beat"]), 6))
        entry = grouped.setdefault(key, [0.0, 0.0])
        entry[0] = max(entry[0], float(r_it.get("level", default_rev_level)))
    for d_it in del_items:
        key = (round(float(d_it["rel_start_beat"]), 6), round(float(d_it["rel_end_beat"]), 6))
        entry = grouped.setdefault(key, [0.0, 0.0])
        entry[1] = max(entry[1], float(d_it.get("level", default_dly_level)))
    return [(k[0], k[1], v[0], v[1]) for k, v in grouped.items()]


def _text(value, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PocketError(f"set_audition {name} must be a nonempty string")
    return value


def _seg_seconds(b0: float, bpm0: float, b1: float, bpm1: float, b_end: float) -> float:
    """Exact analytic integral of 60 / bpm(b) over [b0, b_end] for linear BPM between (b0, bpm0) and (b1, bpm1)."""
    if b_end <= b0:
        return 0.0
    span = b1 - b0
    if span <= 1e-9 or abs(bpm1 - bpm0) < 1e-6:
        return (b_end - b0) * (60.0 / max(bpm0, 1.0))
    frac = (b_end - b0) / span
    bpm_end = bpm0 + (bpm1 - bpm0) * frac
    slope = (bpm1 - bpm0) / span
    return 60.0 * math.log(max(bpm_end, 1.0) / max(bpm0, 1.0)) / slope


def _parse_tempo_curve_point(pt: object) -> tuple[float, float]:
    """Parse a tempo_curve entry represented either as [beat, bpm] or {'beat': ..., 'bpm': ...}."""
    if isinstance(pt, dict):
        b_raw = pt.get("beat", pt.get("arr_beat", pt.get("time")))
        bpm_raw = pt.get("bpm", pt.get("tempo_bpm", pt.get("tempo", pt.get("value"))))
        if b_raw is None or bpm_raw is None:
            raise PocketError(
                "tempo_curve dict entries must provide 'beat' and 'bpm' numbers",
                code="invalid_arguments",
            )
    elif isinstance(pt, (list, tuple)) and len(pt) == 2:
        b_raw, bpm_raw = pt[0], pt[1]
    else:
        raise PocketError(
            "tempo_curve entries must be [beat, bpm] pairs or {'beat': ..., 'bpm': ...} dicts",
            code="invalid_arguments",
        )
    if (
        isinstance(b_raw, bool)
        or isinstance(bpm_raw, bool)
        or not isinstance(b_raw, (int, float))
        or not isinstance(bpm_raw, (int, float))
        or not (math.isfinite(float(b_raw)) and math.isfinite(float(bpm_raw)))
    ):
        raise PocketError("tempo_curve beat and bpm values must be finite numbers", code="invalid_arguments")
    return float(b_raw), float(bpm_raw)


def _beat_to_sec(beat: float, base_bpm: float, tempo_curve: list | None) -> float:
    """Integrate piecewise-linear tempo_curve (or constant base_bpm) to seconds."""
    if beat <= 0.0:
        return 0.0
    if not tempo_curve:
        return beat * (60.0 / base_bpm)
    pts = sorted(_parse_tempo_curve_point(pt) for pt in tempo_curve)
    if pts[0][0] > 0.0:
        pts.insert(0, (0.0, base_bpm))
    total_sec = 0.0
    prev_b, prev_bpm = pts[0]
    for cur_b, cur_bpm in pts[1:]:
        if cur_b >= beat:
            total_sec += _seg_seconds(prev_b, prev_bpm, cur_b, cur_bpm, beat)
            return total_sec
        total_sec += _seg_seconds(prev_b, prev_bpm, cur_b, cur_bpm, cur_b)
        prev_b, prev_bpm = cur_b, cur_bpm
    if beat > prev_b:
        total_sec += (beat - prev_b) * (60.0 / max(prev_bpm, 1.0))
    return total_sec


def _window_beat_vector(
    win_start_b: float,
    win_end_b: float,
    win_frames: int,
    base_bpm: float,
    tempo_curve: list | None,
) -> np.ndarray:
    """Build exact per-sample Arrangement beat coordinates across [win_start_b, win_end_b]."""
    if win_frames <= 1:
        return np.array([win_start_b], dtype=np.float64)
    if not tempo_curve:
        return np.linspace(win_start_b, win_end_b, win_frames, endpoint=False, dtype=np.float64)
    n_grid = max(64, math.ceil((win_end_b - win_start_b) * 4.0) + 1)
    b_grid = np.linspace(win_start_b, win_end_b, n_grid, dtype=np.float64)
    s_grid = np.array([_beat_to_sec(float(b), base_bpm, tempo_curve) for b in b_grid], dtype=np.float64)
    t_samples = np.linspace(s_grid[0], s_grid[-1], win_frames, endpoint=False, dtype=np.float64)
    return np.interp(t_samples, s_grid, b_grid)


def _beat_to_sec_on_warps_vec(b_clip: np.ndarray, warp_markers: list) -> np.ndarray:
    secs = np.array([float(m[0]) for m in warp_markers], dtype=np.float64)
    beats = np.array([float(m[1]) for m in warp_markers], dtype=np.float64)
    out = np.interp(b_clip, beats, secs)
    lo_mask = b_clip < beats[0]
    if np.any(lo_mask):
        slope0 = (secs[1] - secs[0]) / max(beats[1] - beats[0], 1e-9)
        out[lo_mask] = secs[0] + (b_clip[lo_mask] - beats[0]) * slope0
    hi_mask = b_clip > beats[-1]
    if np.any(hi_mask):
        slope1 = (secs[-1] - secs[-2]) / max(beats[-1] - beats[-2], 1e-9)
        out[hi_mask] = secs[-1] + (b_clip[hi_mask] - beats[-1]) * slope1
    return np.maximum(0.0, out)


def _cubic_resample_2ch(pcm: np.ndarray, idx: np.ndarray) -> np.ndarray:
    """4-point Catmull-Rom cubic interpolation for lossless-feel offline sample lookup."""
    n = len(pcm)
    if n < 4:
        return np.zeros((len(idx), 2), dtype=np.float64)
    i1 = np.floor(idx).astype(np.int64)
    t = (idx - i1)[:, None]
    p0 = pcm[np.clip(i1 - 1, 0, n - 1)]
    p1 = pcm[np.clip(i1, 0, n - 1)]
    p2 = pcm[np.clip(i1 + 1, 0, n - 1)]
    p3 = pcm[np.clip(i1 + 2, 0, n - 1)]
    t2 = t * t
    t3 = t2 * t
    return 0.5 * (
        (2.0 * p1)
        + (-p0 + p2) * t
        + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * t2
        + (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * t3
    )


def _apply_dsp_resample(pcm: np.ndarray, sr_in: int, sr_out: int, dsp_profile: str | None) -> np.ndarray:
    if sr_in == sr_out:
        return pcm
    if dsp_profile in ("libsoxr_28bit/v1", "librubberband_mixed_formant/v1", "catmull_rom_cubic/v1"):
        try:
            from .dsp_adapters import resample_pcm_profile

            prof = "libsoxr_28bit/v1" if dsp_profile == "libsoxr_28bit/v1" else "catmull_rom_cubic/v1"
            out, _ = resample_pcm_profile(pcm, sr_in, sr_out, profile=prof)
            return out
        except ImportError:
            pass
    n_out = max(1, round(len(pcm) * (sr_out / float(sr_in))))
    idx = np.linspace(0.0, max(0.0, float(len(pcm) - 1)), n_out)
    return _cubic_resample_2ch(pcm, idx)


def _time_stretch_pitch_locked(pcm: np.ndarray, sr: int, ratio: float) -> tuple[np.ndarray, str]:
    """Pitch-preserving time stretch via dsp_adapters / ffmpeg librubberband."""
    if abs(ratio - 1.0) <= 1e-4:
        return pcm, "bypass"
    try:
        from .dsp_adapters import time_stretch_pcm_profile

        out = time_stretch_pcm_profile(
            pcm,
            sr,
            tempo_ratio=ratio,
            profile="librubberband_mixed_formant/v1",
            transients="crisp",
            formant="preserved",
            window="standard",
            detector="compound",
            pitchq="quality",
        )
        return out, "librubberband_mixed_formant/v1"
    except (ImportError, PocketError, OSError, RuntimeError, ValueError):
        ffmpeg_bin = shutil.which("ffmpeg") or (
            "/opt/homebrew/bin/ffmpeg" if Path("/opt/homebrew/bin/ffmpeg").is_file() else None
        )
        if ffmpeg_bin is not None:
            flt = (
                f"rubberband=tempo={ratio:.6f}:pitch=1.000000:transients=crisp:"
                f"detector=compound:window=standard:pitchq=quality:formant=preserved:channels=together"
            )
            with tempfile.TemporaryDirectory() as td:
                tmp_in = Path(td) / "in.wav"
                tmp_out = Path(td) / "out.wav"
                sf.write(str(tmp_in), np.clip(pcm, -0.99, 0.99), sr, subtype="PCM_24")
                res = subprocess.run(
                    [
                        ffmpeg_bin,
                        "-y",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-i",
                        str(tmp_in),
                        "-af",
                        flt,
                        "-ar",
                        str(sr),
                        "-c:a",
                        "pcm_s24le",
                        str(tmp_out),
                    ],
                    capture_output=True,
                    check=False,
                )
                if res.returncode == 0 and tmp_out.is_file():
                    out, _ = sf.read(str(tmp_out), always_2d=True, dtype="float64")
                    if out.shape[1] == 1:
                        out = np.repeat(out, 2, axis=1)
                    return out[:, :2], "librubberband_mixed_formant/v1"
    # Fallback linear/cubic index warp if ffmpeg unavailable
    n_out = max(4, round(len(pcm) / ratio))
    idx = np.linspace(0.0, max(0.0, float(len(pcm) - 1)), n_out)
    return _cubic_resample_2ch(pcm, idx), "catmull_rom_cubic/v1"


def _decode_pitch_locked_slot_span(
    manifest_dir: Path,
    clip_obj: dict,
    b_sub: np.ndarray,
    default_bpm: float,
    sample_rate: int,
    *,
    gain_override: float | None = None,
    max_segment_ratio_spread: float = 0.058,
    min_stretch_deviation: float = 0.013,
) -> tuple[np.ndarray, bool, str | None, int]:
    """Piecewise pitch-locked decoding across constant plateaus and tempo glides.

    Partitions `b_sub` by instantaneous source playback speed `r = ds_src / dt` so every
    constant-BPM solo body AND every outgoing/incoming overlap plateau is time-stretched
    via `librubberband` (`pitch=1.0`, `formant=preserved`) at its exact local speed (`0.0 cents`),
    and any intermediate tempo glide steps cleanly with raised-cosine crossfades keeping pitch
    error below ~7 cents everywhere (eliminating varispeed microtonal clash across overlaps).
    """
    n_out = len(b_sub)
    if n_out == 0:
        return np.zeros((0, 2), dtype=np.float64), False, None, 0
    rel = clip_obj.get("collected_file")
    src = (manifest_dir / rel) if rel else None
    if src is None or not src.is_file():
        return np.zeros((n_out, 2), dtype=np.float64), False, None, 0

    c_start = float(clip_obj["arr_start_beat"])
    native_bpm = float(clip_obj.get("native_bpm", default_bpm))
    src_start_sec = float(clip_obj.get("source_start_sec", 0.0))
    sec_per_beat = 60.0 / max(native_bpm, 1.0)
    loop_start = float(clip_obj.get("loop_start_beat", src_start_sec / sec_per_beat))
    loop_end = float(clip_obj.get("loop_end_beat", loop_start + (float(clip_obj["arr_end_beat"]) - c_start)))
    loop_on = bool(clip_obj.get("loop_on", False))
    gain = float(gain_override) if gain_override is not None else float(clip_obj.get("gain_linear", 0.85))

    rel_b = b_sub - c_start
    if loop_on and loop_end > loop_start + 1e-6:
        b_clip = loop_start + np.mod(rel_b, loop_end - loop_start)
    else:
        b_clip = loop_start + rel_b

    info = sf.info(str(src))
    sr_in = int(info.samplerate)
    total_frames = int(info.frames)
    if total_frames < 4:
        return np.zeros((n_out, 2), dtype=np.float64), False, None, 0
    max_sec = total_frames / float(sr_in)

    wms = clip_obj.get("warp_markers")
    if not wms or len(wms) < 2:
        wms = [[0.0, 0.0], [max_sec, max_sec / sec_per_beat]]
    s_src = _beat_to_sec_on_warps_vec(b_clip, wms)

    # Estimate instantaneous speed ratio r = ds_src / dt in ~0.25s blocks (ignoring loop wrap jumps).
    blk = max(64, round(0.25 * sample_rate))
    edges = list(range(0, n_out, blk))
    if edges[-1] != n_out:
        edges.append(n_out)
    blk_ratios: list[float] = []
    for k0, k1 in itertools.pairwise(edges):
        if k1 <= k0 + 1:
            blk_ratios.append(1.0)
            continue
        b_diffs = np.diff(s_src[k0:k1])
        if np.all(b_diffs >= 0.0):
            ds = float(s_src[k1 - 1] - s_src[k0])
            dt = float(k1 - 1 - k0) / float(sample_rate)
            r = ds / max(dt, 1e-9)
        else:
            r = -1.0
        if r <= 0.25 or r >= 4.0:
            # Handle loop-wrap discontinuity inside block by taking median per-sample positive step
            diffs = b_diffs * float(sample_rate)
            pos = diffs[(diffs > 0.25) & (diffs < 4.0)]
            r = float(np.median(pos)) if len(pos) else 1.0
        blk_ratios.append(r)

    max_dev = max((abs(r - 1.0) for r in blk_ratios), default=0.0)
    if max_dev <= min_stretch_deviation:
        # Already within ~6 cents of native pitch everywhere — zero stretch needed.
        warped = _decode_warped_clip_span(
            manifest_dir,
            clip_obj,
            b_sub,
            default_bpm,
            dsp_profile="catmull_rom_cubic/v1",
            gain_override=gain,
        )
        return warped, False, "bypass", 0

    # Merge contiguous blocks whose speed ratio spread stays within max_segment_ratio_spread (~13c max, ~6.5c from mean).
    segments: list[tuple[int, int, float]] = []
    seg_i0 = edges[0]
    seg_r_min = blk_ratios[0]
    seg_r_max = blk_ratios[0]
    seg_rs = [blk_ratios[0]]
    for b_idx in range(1, len(blk_ratios)):
        r_cur = blk_ratios[b_idx]
        cand_min = min(seg_r_min, r_cur)
        cand_max = max(seg_r_max, r_cur)
        if cand_max - cand_min <= max_segment_ratio_spread:
            seg_r_min, seg_r_max = cand_min, cand_max
            seg_rs.append(r_cur)
        else:
            segments.append((seg_i0, edges[b_idx], float(np.median(seg_rs))))
            seg_i0 = edges[b_idx]
            seg_r_min = seg_r_max = r_cur
            seg_rs = [r_cur]
    segments.append((seg_i0, n_out, float(np.median(seg_rs))))

    xfade_n = min(round(0.016 * sample_rate), max(64, n_out // 16))
    out = np.zeros((n_out, 2), dtype=np.float64)
    w_sum = np.zeros(n_out, dtype=np.float64)
    backend_used: str | None = None
    stretched_count = 0

    for seg_idx, (k0, k1, _r_med) in enumerate(segments):
        p0 = max(0, k0 - (xfade_n if seg_idx > 0 else 0))
        p1 = min(n_out, k1 + (xfade_n if seg_idx + 1 < len(segments) else 0))
        seg_s = s_src[p0:p1]
        if len(seg_s) < 2:
            continue
        # Midpoint ratio minimizes max pitch excursion across smooth solo glides in a single unbroken pass;
        # when loop_on wraps seg_s backward inside a segment, compute ratio from positive forward steps.
        seg_diffs = np.diff(seg_s)
        if np.all(seg_diffs >= 0.0):
            dt_seg = max((len(seg_s) - 1) / float(sample_rate), 1e-6)
            r_seg = float(seg_s[-1] - seg_s[0]) / dt_seg
        else:
            step_rates = seg_diffs * float(sample_rate)
            valid_rates = step_rates[(step_rates > 0.25) & (step_rates < 4.0)]
            r_seg = float(np.mean(valid_rates)) if len(valid_rates) else _r_med
        if not math.isfinite(r_seg) or r_seg <= 0.25 or r_seg >= 4.0:
            r_seg = _r_med

        if abs(r_seg - 1.0) <= min_stretch_deviation and len(segments) == 1:
            f_pos = np.clip(seg_s * sr_in, 0.0, max(0.0, float(total_frames - 1)))
            f_min = max(0, math.floor(float(np.min(f_pos))) - 4)
            f_max = min(total_frames, math.ceil(float(np.max(f_pos))) + 5)
            raw_seg, _ = sf.read(str(src), start=f_min, frames=max(1, f_max - f_min), dtype="float64", always_2d=True)
            if raw_seg.shape[1] == 1:
                raw_seg = np.repeat(raw_seg, 2, axis=1)
            seg_pcm = _cubic_resample_2ch(raw_seg[:, :2], np.clip(f_pos - f_min, 0.0, max(0.0, float(len(raw_seg) - 1))))
        else:
            s_min_sec = float(np.min(seg_s))
            s_max_sec = float(np.max(seg_s))
            # Pad source read by 80 ms so rubberband transient buffers settle cleanly outside the kept span
            pad_src_s = 0.08
            read_s0 = max(0.0, s_min_sec - pad_src_s)
            read_s1 = min(max_sec, s_max_sec + pad_src_s)
            f_min = max(0, math.floor(read_s0 * sr_in))
            f_max = min(total_frames, math.ceil(read_s1 * sr_in))
            raw_seg, _ = sf.read(str(src), start=f_min, frames=max(4, f_max - f_min), dtype="float64", always_2d=True)
            if raw_seg.shape[1] == 1:
                raw_seg = np.repeat(raw_seg, 2, axis=1)
            stretched, bk = _time_stretch_pitch_locked(raw_seg[:, :2], sr_in, r_seg)
            backend_used = bk
            stretched_count += 1
            actual_read_s0 = f_min / float(sr_in)
            actual_read_dur_s = len(raw_seg) / float(sr_in)
            rel_frac = (seg_s - actual_read_s0) / max(actual_read_dur_s, 1e-9)
            q_idx = np.clip(rel_frac * max(0.0, float(len(stretched) - 1)), 0.0, max(0.0, float(len(stretched) - 1)))
            # Phase-align multi-segment boundary via local cross-correlation (±96 samples) to prevent comb notches
            if seg_idx > 0 and k0 > p0 and (k0 - p0) >= 64 and len(stretched) >= 64:
                ov_len = k0 - p0
                ref_mono = np.mean(out[p0:k0] / np.maximum(w_sum[p0:k0, None], 1e-6), axis=1)
                best_lag = 0
                best_corr = -1e18
                cand_init = _cubic_resample_2ch(stretched, q_idx[:ov_len])
                c_mono = np.mean(cand_init, axis=1)
                if float(np.std(ref_mono)) > 1e-5 and float(np.std(c_mono)) > 1e-5:
                    max_idx = len(stretched) - 1
                    max_lag = min(96, max(1, len(stretched) // 64))
                    for lag in range(-max_lag, max_lag + 1, 2):
                        q_sh = np.clip(q_idx[:ov_len] + lag, 0.0, float(max_idx))
                        idx_sh = np.clip(np.round(q_sh).astype(np.intp), 0, max_idx)
                        sh_m = 0.5 * (stretched[idx_sh, 0] + stretched[idx_sh, 1])
                        sh_norm = math.sqrt(float(np.dot(sh_m, sh_m)) + 1e-18)
                        corr = float(np.dot(ref_mono, sh_m)) / sh_norm
                        if corr > best_corr:
                            best_corr = corr
                            best_lag = lag
                    if best_lag != 0:
                        q_idx = np.clip(q_idx + best_lag, 0.0, float(max_idx))
            seg_pcm = _cubic_resample_2ch(stretched, q_idx)

        # Raised-cosine crossfade weights across overlapping segment edges
        w = np.ones(p1 - p0, dtype=np.float64)
        if seg_idx > 0 and k0 > p0:
            n_in = min(k0 - p0, len(w))
            u = np.linspace(0.0, 1.0, n_in, dtype=np.float64)
            w[:n_in] = 0.5 - 0.5 * np.cos(math.pi * u)
        if seg_idx + 1 < len(segments) and p1 > k1:
            n_out_f = min(p1 - k1, len(w))
            u = np.linspace(0.0, 1.0, n_out_f, dtype=np.float64)
            w[-n_out_f:] *= 0.5 + 0.5 * np.cos(math.pi * u)

        out[p0:p1] += seg_pcm * w[:, None]
        w_sum[p0:p1] += w

    valid = w_sum > 1e-9
    out[valid] /= w_sum[valid, None]
    return out * gain, (stretched_count > 0), backend_used or "bypass", stretched_count


def _decode_warped_clip_span(
    manifest_dir: Path,
    clip_obj: dict,
    b_sub: np.ndarray,
    default_bpm: float,
    *,
    dsp_profile: str | None = None,
    gain_override: float | None = None,
    prewarped_pcm_cache: dict[int, tuple[np.ndarray, int, float]] | None = None,
    slot_cache_key: int | None = None,
) -> np.ndarray:
    """Decode and warp exact source audio at Arrangement beats b_sub (Catmull-Rom / libsoxr / librubberband)."""
    n_out = len(b_sub)
    if n_out == 0:
        return np.zeros((0, 2), dtype=np.float64)
    rel = clip_obj.get("collected_file")
    src = (manifest_dir / rel) if rel else None
    if src is None or not src.is_file():
        return np.zeros((n_out, 2), dtype=np.float64)

    c_start = float(clip_obj["arr_start_beat"])
    native_bpm = float(clip_obj.get("native_bpm", default_bpm))
    src_start_sec = float(clip_obj.get("source_start_sec", 0.0))
    sec_per_beat = 60.0 / max(native_bpm, 1.0)
    loop_start = float(clip_obj.get("loop_start_beat", src_start_sec / sec_per_beat))
    loop_end = float(clip_obj.get("loop_end_beat", loop_start + (float(clip_obj["arr_end_beat"]) - c_start)))
    loop_on = bool(clip_obj.get("loop_on", False))

    rel_b = b_sub - c_start
    if loop_on and loop_end > loop_start + 1e-6:
        b_clip = loop_start + np.mod(rel_b, loop_end - loop_start)
    else:
        b_clip = loop_start + rel_b

    gain = float(gain_override) if gain_override is not None else float(clip_obj.get("gain_linear", 0.85))
    use_cubic = dsp_profile is not None

    if prewarped_pcm_cache is not None and slot_cache_key in prewarped_pcm_cache:
        pcm_pw, sr_pw, ratio_pw = prewarped_pcm_cache[slot_cache_key]
        total_frames = len(pcm_pw)
        max_sec = total_frames / float(sr_pw)
        wms = clip_obj.get("warp_markers")
        if not wms or len(wms) < 2:
            wms = [[0.0, 0.0], [max_sec * ratio_pw, (max_sec * ratio_pw) / sec_per_beat]]
        s_src = _beat_to_sec_on_warps_vec(b_clip, wms) / max(ratio_pw, 1e-6)
        f_pos = np.clip(s_src * sr_pw, 0.0, max(0.0, float(total_frames - 1)))
        warped = _cubic_resample_2ch(pcm_pw, f_pos)
        return warped * gain

    info = sf.info(str(src))
    sr = int(info.samplerate)
    total_frames = int(info.frames)
    if total_frames < 4:
        return np.zeros((n_out, 2), dtype=np.float64)
    max_sec = total_frames / float(sr)

    wms = clip_obj.get("warp_markers")
    if not wms or len(wms) < 2:
        wms = [[0.0, 0.0], [max_sec, max_sec / sec_per_beat]]

    s_src = _beat_to_sec_on_warps_vec(b_clip, wms)
    f_pos = np.clip(s_src * sr, 0.0, max(0.0, float(total_frames - 1)))
    f_min = max(0, math.floor(float(np.min(f_pos))) - 4)
    f_max = min(total_frames, math.ceil(float(np.max(f_pos))) + 5)
    if f_max <= f_min:
        return np.zeros((n_out, 2), dtype=np.float64)

    pcm, _ = sf.read(str(src), start=f_min, frames=f_max - f_min, dtype="float64", always_2d=True)
    if pcm.shape[1] == 1:
        pcm = np.repeat(pcm, 2, axis=1)
    elif pcm.shape[1] > 2:
        pcm = pcm[:, :2]

    q_idx = np.clip(f_pos - f_min, 0.0, max(0.0, float(len(pcm) - 1)))
    if use_cubic:
        warped = _cubic_resample_2ch(pcm, q_idx)
    else:
        x_idx = np.arange(len(pcm), dtype=np.float64)
        warped = np.column_stack([np.interp(q_idx, x_idx, pcm[:, 0]), np.interp(q_idx, x_idx, pcm[:, 1])])
    return warped * gain


def _decode_unwarped_aux_span(
    manifest_dir: Path,
    a_obj: dict,
    b_sub: np.ndarray,
    base_bpm: float,
    tempo_curve: list | None,
    sample_rate: int,
    *,
    dsp_profile: str | None = None,
) -> np.ndarray:
    """Decode an unwarped free-time aux clip at exact 1.000x natural speed & pitch."""
    n_out = len(b_sub)
    if n_out == 0:
        return np.zeros((0, 2), dtype=np.float64)
    src_path = manifest_dir / a_obj["collected_file"]
    info = sf.info(str(src_path))
    sr_in = int(info.samplerate)
    total_frames_in = int(info.frames)
    if total_frames_in <= 0:
        return np.zeros((n_out, 2), dtype=np.float64)

    a_start = float(a_obj["arr_start_beat"])
    t_clip_start = _beat_to_sec(a_start, base_bpm, tempo_curve)
    t_sub_start = _beat_to_sec(float(b_sub[0]), base_bpm, tempo_curve)
    rel_offset_s = max(0.0, t_sub_start - t_clip_start)
    src_start_s = float(a_obj.get("source_start_sec", 0.0)) + rel_offset_s
    t_src = src_start_s + (np.arange(n_out, dtype=np.float64) / float(sample_rate))

    allow_loop = bool(a_obj.get("allow_loop") or a_obj.get("loop_on"))
    dur_src_s = total_frames_in / float(sr_in)
    if allow_loop and dur_src_s > 0.05:
        raw_lo = a_obj.get("loop_start_sec")
        raw_hi = a_obj.get("loop_end_sec")
        if raw_lo is None and a_obj.get("loop_coordinate_unit") == "seconds":
            raw_lo = a_obj.get("loop_start_beat")
        if raw_hi is None and a_obj.get("loop_coordinate_unit") == "seconds":
            raw_hi = a_obj.get("loop_end_beat")
        loop_lo_s = max(0.0, min(dur_src_s, float(raw_lo if raw_lo is not None else a_obj.get("source_start_sec", 0.0))))
        loop_hi_s = max(loop_lo_s, min(dur_src_s, float(raw_hi if raw_hi is not None else dur_src_s)))
        loop_len_s = loop_hi_s - loop_lo_s
        if loop_len_s > 0.05:
            t_src = loop_lo_s + np.mod(t_src - loop_lo_s, loop_len_s)
        else:
            t_src = np.mod(t_src, dur_src_s)
        valid_mask = np.ones(n_out, dtype=bool)
    else:
        valid_mask = (t_src >= 0.0) & (t_src < dur_src_s)

    out = np.zeros((n_out, 2), dtype=np.float64)
    if not np.any(valid_mask):
        return out

    f_pos = t_src[valid_mask] * float(sr_in)
    f_min = max(0, math.floor(float(np.min(f_pos))) - 2)
    f_max = min(total_frames_in, math.ceil(float(np.max(f_pos))) + 3)
    with sf.SoundFile(str(src_path)) as sfh:
        sfh.seek(f_min)
        pcm = sfh.read(max(1, f_max - f_min), dtype="float64", always_2d=True)
    if pcm.shape[1] == 1:
        pcm = np.repeat(pcm, 2, axis=1)
    elif pcm.shape[1] > 2:
        pcm = pcm[:, :2]

    q_idx = np.clip(f_pos - f_min, 0.0, max(0.0, float(len(pcm) - 1)))
    use_cubic = dsp_profile in (None, "catmull_rom_cubic/v1", "soxr_hq_linear/v1", "librubberband_mixed_formant/v1")
    if use_cubic:
        decoded = _cubic_resample_2ch(pcm, q_idx)
    else:
        x_idx = np.arange(len(pcm), dtype=np.float64)
        decoded = np.column_stack([np.interp(q_idx, x_idx, pcm[:, 0]), np.interp(q_idx, x_idx, pcm[:, 1])])
    gain = float(a_obj.get("gain_linear", 0.85))
    out[valid_mask] = decoded * gain
    return out


def _aux_ducking_specs_for_slot(s_obj: dict, aux_clips: list[dict]) -> list[dict]:
    """Collect overlapping aux-clip duck_main_mids_db specifications relative to a main deck slot."""
    if not aux_clips:
        return []
    s_start = float(s_obj["arr_start_beat"])
    s_end = float(s_obj["arr_end_beat"])
    specs: list[dict] = []
    for a_obj in aux_clips:
        duck_db = a_obj.get("duck_main_mids_db")
        if duck_db is None:
            continue
        ov0 = max(s_start, float(a_obj["arr_start_beat"]))
        ov1 = min(s_end, float(a_obj["arr_end_beat"]))
        if ov1 > ov0:
            specs.append(
                {
                    "rel_start_beat": ov0 - s_start,
                    "rel_end_beat": ov1 - s_start,
                    "gain_db": float(duck_db),
                }
            )
    return specs


def render_aux_clip_span(
    manifest_dir: Path,
    a_obj: dict,
    b_sub: np.ndarray,
    base_bpm: float,
    tempo_curve: list | None,
    sample_rate: int,
    *,
    dsp_profile: str | None = None,
) -> tuple[np.ndarray, list[tuple[int, np.ndarray]], list[dict]]:
    """Render an aux/vocals 3rd-deck clip with full filter, pitch-lock/unwarped, and send-FX parity.

    Returns ``(dry_pcm, fx_tails, fx_events)`` where each item in ``fx_tails`` is
    ``(start_offset_frames_within_b_sub, wet_tail_pcm)`` so send tails can ring past the clip end.
    """
    n_sub = len(b_sub)
    if n_sub == 0:
        return np.zeros((0, 2), dtype=np.float64), [], []

    a_start = float(a_obj["arr_start_beat"])
    a_end = float(a_obj["arr_end_beat"])
    native_bpm = float(a_obj.get("native_bpm", base_bpm))

    if a_obj.get("unwarped"):
        pcm_sub = _decode_unwarped_aux_span(
            manifest_dir, a_obj, b_sub, base_bpm, tempo_curve, sample_rate, dsp_profile=dsp_profile
        )
    else:
        dur_s_play = max(0.1, n_sub / float(sample_rate))
        play_bpm = ((float(b_sub[-1]) - float(b_sub[0])) / dur_s_play) * 60.0 if n_sub > 1 else base_bpm
        if dsp_profile not in ("catmull_rom_cubic/v1", "libsoxr_28bit/v1") and (
            dsp_profile == "librubberband_mixed_formant/v1" or abs(play_bpm - native_bpm) > 0.65 or tempo_curve
        ):
            pcm_sub, _, _, _ = _decode_pitch_locked_slot_span(
                manifest_dir, a_obj, b_sub, base_bpm, sample_rate
            )
        else:
            pcm_sub = _decode_warped_clip_span(
                manifest_dir, a_obj, b_sub, base_bpm, dsp_profile=dsp_profile or "catmull_rom_cubic/v1"
            )
    pcm_sub = _clamp_outlier_spikes(pcm_sub)

    vol_lvl = float(a_obj.get("volume_linear", 0.85))
    vol = np.full(n_sub, vol_lvl, dtype=np.float64)
    fin_b = float(a_obj.get("fade_in_beats", 0.0))
    if fin_b > 0.0:
        in_m = b_sub < (a_start + fin_b)
        if np.any(in_m):
            vol[in_m] = vol_lvl * np.clip((b_sub[in_m] - a_start) / fin_b, 0.0, 1.0)
    fout_b = float(a_obj.get("fade_out_beats", 0.0))
    if fout_b > 0.0:
        out_m = b_sub > (a_end - fout_b)
        if np.any(out_m):
            vol[out_m] = vol_lvl * np.clip((a_end - b_sub[out_m]) / fout_b, 0.0, 1.0)

    base_hpf = float(a_obj["hpf_hz"]) if a_obj.get("hpf_hz") is not None else _DEFAULT_HPF_HZ
    hpf_vec = np.full(n_sub, base_hpf, dtype=np.float64)
    for cut in a_obj.get("hpf_cuts") or []:
        c0 = a_start + float(cut["rel_start_beat"])
        c1 = a_start + float(cut["rel_end_beat"])
        f_hz = float(cut["freq_hz"])
        cm = (b_sub >= c0) & (b_sub <= c1)
        hpf_vec[cm] = np.maximum(hpf_vec[cm], f_hz)
    if float(np.max(hpf_vec)) > 36.0:
        pcm_sub = _apply_piecewise_hpf(pcm_sub, hpf_vec, sample_rate)

    base_lpf = float(a_obj["lpf_hz"]) if a_obj.get("lpf_hz") is not None else 19000.0
    lpf_vec = np.full(n_sub, base_lpf, dtype=np.float64)
    for cut in a_obj.get("lpf_cuts") or []:
        c0 = a_start + float(cut["rel_start_beat"])
        c1 = a_start + float(cut["rel_end_beat"])
        f_hz = float(cut["freq_hz"])
        cm = (b_sub >= c0) & (b_sub <= c1)
        lpf_vec[cm] = np.minimum(lpf_vec[cm], f_hz)
    if float(np.min(lpf_vec)) < min(18000.0, sample_rate * 0.45):
        pcm_sub = _apply_piecewise_lpf(pcm_sub, lpf_vec, sample_rate)

    pcm_sub = _apply_mid_carve(pcm_sub, b_sub, a_start, a_end, a_obj.get("mid_gain_db"), sample_rate)
    dry_pcm = pcm_sub * vol[:, None]

    fx_tails: list[tuple[int, np.ndarray]] = []
    fx_events: list[dict] = []
    rev_spec = a_obj.get("reverb_throw")
    del_spec = a_obj.get("delay_throw")
    if rev_spec or del_spec:
        for rel_b0, rel_b1, rev_lvl, dly_lvl in _group_send_throws(
            rev_spec, del_spec, default_rev_level=0.24, default_dly_level=0.22
        ):
            ab0 = a_start + rel_b0
            ab1 = a_start + rel_b1
            li0 = int(np.searchsorted(b_sub, ab0, side="left"))
            li1 = int(np.searchsorted(b_sub, ab1, side="left"))
            if li1 > li0 + 64:
                t_span = max(0.1, (li1 - li0) / float(sample_rate))
                local_bpm = ((float(b_sub[li1 - 1]) - float(b_sub[li0])) / t_span) * 60.0
                if local_bpm < 30.0 or local_bpm > 260.0:
                    local_bpm = native_bpm
                seg_in = dry_pcm[li0:li1].copy()
                if len(seg_in) > 16:
                    w_env = np.linspace(0.0, 1.0, len(seg_in))[:, None]
                    fx_tail = _render_local_dub_accent(seg_in * w_env, local_bpm, sample_rate, rev_lvl, dly_lvl)
                    fx_tails.append((li0, fx_tail))
                    fx_events.append(
                        {
                            "aux_index": a_obj.get("index"),
                            "aux_lane": a_obj.get("lane", "aux"),
                            "kind": "aux_send_throw",
                            "arr_start_beat": round(ab0, 4),
                            "arr_end_beat": round(ab1, 4),
                            "local_bpm": round(local_bpm, 3),
                            "delay_ms": round(0.75 * 60000.0 / max(local_bpm, 1.0), 3),
                            "rev_level": rev_lvl,
                            "dly_level": dly_lvl,
                        }
                    )

    return dry_pcm, fx_tails, fx_events


def _apply_mid_carve(buf: np.ndarray, b_sub: np.ndarray, c_start: float, c_end: float, mid_spec, sr: int) -> np.ndarray:
    if mid_spec is None or len(buf) < 16 or sr <= 7500:
        return buf
    if isinstance(mid_spec, (int, float)):
        items = [{"rel_start_beat": 0.0, "rel_end_beat": c_end - c_start, "gain_db": float(mid_spec)}]
    elif isinstance(mid_spec, dict):
        items = [mid_spec]
    else:
        items = list(mid_spec)
    if not items:
        return buf
    sos_mid = butter(2, [500.0, min(3500.0, sr * 0.45)], btype="bandpass", fs=sr, output="sos")
    mid_band = sosfiltfilt(sos_mid, buf, axis=0) if len(buf) > 32 else sosfilt(sos_mid, buf, axis=0)
    scale = np.zeros(len(buf), dtype=np.float64)
    for item in items:
        b0 = c_start + float(item["rel_start_beat"])
        b1 = c_start + float(item["rel_end_beat"])
        g_lin = (10.0 ** (float(item["gain_db"]) / 20.0)) - 1.0
        mask = (b_sub >= b0) & (b_sub <= b1)
        scale[mask] = g_lin
    xfade = min(512, max(1, round(0.010 * sr)))
    if xfade > 1 and len(scale) > xfade * 2:
        kernel = np.ones(xfade, dtype=np.float64) / float(xfade)
        scale = np.convolve(scale, kernel, mode="same")
    return buf + mid_band * scale[:, None]


def _apply_piecewise_hpf(buf: np.ndarray, hpf_hz_vec: np.ndarray, sr: int) -> np.ndarray:
    """Apply 4-pole EQ8-like highpass filters across piecewise-constant cutoff regions with short crossfades."""
    if len(buf) < 16:
        return buf
    unique_freqs = sorted({round(float(f), 1) for f in hpf_hz_vec if float(f) > 36.0})
    if not unique_freqs:
        return buf
    out = buf.copy()
    xfade = min(64, max(1, round(0.004 * sr)))
    for f_hz in unique_freqs:
        if f_hz >= sr * 0.45:
            continue
        sos = butter(4, f_hz, btype="highpass", fs=sr, output="sos")
        filt = sosfilt(sos, buf, axis=0)
        mask = np.abs(hpf_hz_vec - f_hz) < 0.2
        if not np.any(mask):
            continue
        w = mask.astype(np.float64)
        if xfade > 1 and len(w) > xfade * 2:
            kernel = np.ones(xfade, dtype=np.float64) / float(xfade)
            w = np.convolve(w, kernel, mode="same")
        out = out * (1.0 - w[:, None]) + filt * w[:, None]
    return out


def _apply_piecewise_lpf(buf: np.ndarray, lpf_hz_vec: np.ndarray, sr: int) -> np.ndarray:
    if len(buf) < 16:
        return buf
    unique_freqs = sorted({round(float(f), 1) for f in lpf_hz_vec if float(f) < min(18000.0, sr * 0.45)})
    if not unique_freqs:
        return buf
    out = buf.copy()
    xfade = min(64, max(1, round(0.004 * sr)))
    for f_hz in unique_freqs:
        if f_hz <= 40.0 or f_hz >= sr * 0.45:
            continue
        sos = butter(4, f_hz, btype="lowpass", fs=sr, output="sos")
        filt = sosfilt(sos, buf, axis=0)
        mask = np.abs(lpf_hz_vec - f_hz) < 0.2
        if not np.any(mask):
            continue
        w = mask.astype(np.float64)
        if xfade > 1 and len(w) > xfade * 2:
            kernel = np.ones(xfade, dtype=np.float64) / float(xfade)
            w = np.convolve(w, kernel, mode="same")
        out = out * (1.0 - w[:, None]) + filt * w[:, None]
    return out


def _split_4bands(pcm: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Zero-phase complementary 4-band split (<135 Hz Sub, 135-360 Hz Body, 360-2600 Hz Mid, >2600 Hz Tops)."""
    nyq = 0.5 * sr
    flt = sosfiltfilt if len(pcm) > 32 else sosfilt
    sub = flt(butter(2, min(135.0, nyq * 0.8), btype="lowpass", fs=sr, output="sos"), pcm, axis=0)
    rem1 = pcm - sub
    low_mid = flt(butter(2, min(360.0, nyq * 0.85), btype="lowpass", fs=sr, output="sos"), rem1, axis=0)
    rem2 = rem1 - low_mid
    harm = flt(butter(2, min(2800.0, nyq * 0.9), btype="lowpass", fs=sr, output="sos"), rem2, axis=0)
    tops = rem2 - harm
    return sub, low_mid, harm, tops


def _cos_fade_in(p: np.ndarray, lo: float, hi: float) -> np.ndarray:
    u = np.clip((p - lo) / max(1e-6, hi - lo), 0.0, 1.0)
    return np.sin(0.5 * math.pi * u)


def _cos_fade_out(p: np.ndarray, lo: float, hi: float) -> np.ndarray:
    u = np.clip((p - lo) / max(1e-6, hi - lo), 0.0, 1.0)
    return np.cos(0.5 * math.pi * u)


def _apply_4band_slot_envelopes(
    pcm: np.ndarray,
    b_sub: np.ndarray,
    s_start: float,
    s_end: float,
    in_style: str | None,
    in_ov: float,
    in_sw_rel: float,
    out_style: str | None,
    out_ov: float,
    out_sw_rel: float,
    fout_beats: float,
    sr: int,
    *,
    stage_headroom: float = 0.85,
    in_has_explicit_mid: bool = False,
    out_has_explicit_mid: bool = False,
    envelope_profile: str = "strict",
) -> np.ndarray:
    """DJ-deck register-ownership 4-band choreography (IMP-23, IMP-28, IMP-32, IMP-34).

    - ``envelope_profile="strict"`` (default): strict zero-dry-overlap cuts on
      ``melodic_cadence_handoff`` and ``isolator_dub_wash``, sharp dark-highs on
      ``subdivision_pivot`` Bars 1-2.
    - ``envelope_profile="cohesive"``: zero-hole equal-power (sin/cos) crossfades across all
      overlap styles so Track A never drops out before Track B (or wet exhale tail) holds the floor.
    """
    if envelope_profile not in _VALID_ENVELOPE_PROFILES:
        raise PocketError(
            f"Unsupported envelope_profile {envelope_profile!r}; expected one of {_VALID_ENVELOPE_PROFILES}"
        )
    n = len(b_sub)
    if n == 0:
        return pcm
    g_sub = np.ones(n, dtype=np.float64)
    g_body = np.ones(n, dtype=np.float64)
    g_harm = np.ones(n, dtype=np.float64)
    g_tops = np.ones(n, dtype=np.float64)

    cohesive = envelope_profile == "cohesive"
    # Non-owner mid gain (-14 dB = 0.20 strict / -10.5 dB = 0.30 cohesive, or 0.56 if explicit mid_gain_db applied)
    base_tuck = 0.30 if cohesive else 0.20
    in_tuck = 0.56 if in_has_explicit_mid else base_tuck
    out_tuck = 0.56 if out_has_explicit_mid else base_tuck

    if _uses_4band_overlap(in_style, in_ov):
        m = b_sub < (s_start + in_ov)
        if np.any(m):
            p = np.clip((b_sub[m] - s_start) / max(in_ov, 1e-6), 0.0, 1.0)
            p_sw = float(np.clip(in_sw_rel / max(in_ov, 1e-6), 0.15, 0.90))
            if in_style in ("harmonic_weave", "rotary_groove_blend"):
                if cohesive:
                    g_tops[m] = _cos_fade_in(p, 0.0, min(0.30, p_sw * 0.65))
                    g_body[m] = _cos_fade_in(p, max(0.0, p_sw - 0.14), min(1.0, p_sw + 0.12))
                    g_sub[m] = _cos_fade_in(p, max(0.0, p_sw - 0.07), min(1.0, p_sw + 0.07))
                    g_harm[m] = in_tuck * _cos_fade_in(p, 0.0, 0.15) + (1.0 - in_tuck) * _cos_fade_in(
                        p, max(0.0, p_sw - 0.08), min(1.0, p_sw + 0.08)
                    )
                else:
                    g_tops[m] = _cos_fade_in(p, 0.0, min(0.28, p_sw * 0.6))
                    g_body[m] = _cos_fade_in(p, max(0.0, p_sw - 0.16), min(1.0, p_sw + 0.08))
                    g_sub[m] = _cos_fade_in(p, max(0.0, p_sw - 0.06), min(1.0, p_sw + 0.06))
                    g_harm[m] = in_tuck * _cos_fade_in(p, 0.0, 0.15) + (1.0 - in_tuck) * _cos_fade_in(
                        p, max(0.0, p_sw - 0.06), min(1.0, p_sw + 0.06)
                    )
            elif in_style == "stem_handoff":
                if cohesive:
                    g_tops[m] = _cos_fade_in(p, 0.0, min(0.30, p_sw * 0.65))
                    g_body[m] = _cos_fade_in(p, max(0.0, p_sw - 0.14), min(1.0, p_sw + 0.12))
                    g_sub[m] = _cos_fade_in(p, max(0.0, p_sw - 0.07), min(1.0, p_sw + 0.07))
                    g_harm[m] = in_tuck * _cos_fade_in(p, 0.0, 0.15) + (1.0 - in_tuck) * _cos_fade_in(
                        p, max(0.0, p_sw - 0.08), min(1.0, p_sw + 0.08)
                    )
                else:
                    g_tops[m] = _cos_fade_in(p, 0.0, min(0.25, p_sw * 0.5))
                    g_body[m] = _cos_fade_in(p, max(0.0, p_sw - 0.14), min(1.0, p_sw + 0.06))
                    g_sub[m] = _cos_fade_in(p, max(0.0, p_sw - 0.05), min(1.0, p_sw + 0.05))
                    g_harm[m] = in_tuck * _cos_fade_in(p, 0.0, 0.12) + (1.0 - in_tuck) * _cos_fade_in(
                        p, max(0.0, p_sw - 0.05), min(1.0, p_sw + 0.05)
                    )
            elif in_style == "subdivision_pivot":
                if cohesive:
                    p_b3 = min(0.45, 8.0 / max(in_ov, 1.0)) if in_ov >= 16.0 else 0.38
                    w_b3 = _cos_fade_in(p, max(0.0, p_b3 - 0.06), min(1.0, p_b3 + 0.08))
                    w_sw = _cos_fade_in(p, max(0.0, p_sw - 0.08), min(1.0, p_sw + 0.08))
                    g_tops[m] = w_b3
                    g_harm[m] = 0.70 * w_b3 + 0.30 * w_sw
                    g_body[m] = 0.60 * w_b3 + 0.40 * w_sw
                    g_sub[m] = w_sw
                else:
                    p_b3 = min(0.45, 8.0 / max(in_ov, 1.0)) if in_ov >= 16.0 else 0.40
                    p_exit = max(p_b3 + 0.15, p_sw)
                    w_b3 = _cos_fade_in(p, p_b3 - 0.03, p_b3 + 0.05)
                    w_sw = _cos_fade_in(p, p_exit - 0.04, min(1.0, p_exit + 0.03))
                    g_tops[m] = w_b3
                    g_harm[m] = w_b3
                    g_body[m] = 0.55 * w_b3 + 0.45 * w_sw
                    g_sub[m] = w_sw
            elif in_style == "melodic_cadence_handoff":
                if cohesive:
                    g_tops[m] = _cos_fade_in(p, max(0.0, p_sw - 0.16), min(1.0, p_sw + 0.04))
                    g_harm[m] = _cos_fade_in(p, max(0.0, p_sw - 0.08), min(1.0, p_sw + 0.08))
                    g_body[m] = _cos_fade_in(p, max(0.0, p_sw - 0.08), min(1.0, p_sw + 0.08))
                    g_sub[m] = _cos_fade_in(p, max(0.0, p_sw - 0.04), min(1.0, p_sw + 0.04))
                else:
                    micro = min(0.04, 0.5 / max(in_ov, 1.0))
                    w_in = _cos_fade_in(p, max(0.0, p_sw - micro), min(1.0, p_sw + micro))
                    g_sub[m], g_body[m], g_harm[m], g_tops[m] = w_in, w_in, w_in, w_in
            elif in_style == "isolator_dub_wash":
                if cohesive:
                    g_tops[m] = _cos_fade_in(p, max(0.0, p_sw - 0.18), min(1.0, p_sw + 0.06))
                    g_harm[m] = _cos_fade_in(p, max(0.0, p_sw - 0.14), min(1.0, p_sw + 0.08))
                    g_body[m] = _cos_fade_in(p, max(0.0, p_sw - 0.10), min(1.0, p_sw + 0.08))
                    g_sub[m] = _cos_fade_in(p, max(0.0, p_sw - 0.04), min(1.0, p_sw + 0.04))
                else:
                    bloom = min(0.12, 1.5 / max(in_ov, 1.0))
                    w_in = _cos_fade_in(p, p_sw, min(1.0, p_sw + bloom))
                    g_sub[m], g_body[m], g_harm[m], g_tops[m] = w_in, w_in, w_in, w_in
            elif in_style == "tight_hat_breakbeat":
                p_b3 = min(0.45, 8.0 / max(in_ov, 1.0)) if in_ov >= 16.0 else 0.40
                w_sw = _cos_fade_in(p, max(0.0, p_sw - 0.05), min(1.0, p_sw + 0.05))
                g_tops[m] = 0.02 + 0.26 * _cos_fade_in(p, p_b3 - 0.04, p_b3 + 0.08) + 0.72 * w_sw
                g_body[m] = _cos_fade_in(p, max(0.0, p_sw - 0.15), min(1.0, p_sw + 0.06))
                g_sub[m] = w_sw
                g_harm[m] = in_tuck * _cos_fade_in(p, 0.0, 0.15) + (1.0 - in_tuck) * w_sw
            else:  # chapter_breath / breakbeat_quick_blend
                if cohesive:
                    g_tops[m] = _cos_fade_in(p, 0.0, 0.28)
                    g_body[m] = _cos_fade_in(p, max(0.0, p_sw - 0.12), min(1.0, p_sw + 0.08))
                    g_sub[m] = _cos_fade_in(p, max(0.0, p_sw - 0.06), min(1.0, p_sw + 0.06))
                    g_harm[m] = in_tuck * _cos_fade_in(p, 0.0, 0.15) + (1.0 - in_tuck) * _cos_fade_in(
                        p, max(0.0, p_sw - 0.08), min(1.0, p_sw + 0.08)
                    )
                else:
                    w = _cos_fade_in(p, 0.0, 0.30)
                    g_sub[m], g_body[m], g_harm[m], g_tops[m] = w, w, w, w
    elif in_style == "chapter_breath":
        att_b = 0.25 if cohesive else 0.5
        m = b_sub < (s_start + att_b)
        if np.any(m):
            w = _cos_fade_in(b_sub[m] - s_start, 0.0, att_b)
            g_sub[m], g_body[m], g_harm[m], g_tops[m] = w, w, w, w

    if _uses_4band_overlap(out_style, out_ov):
        b_out0 = s_end - out_ov
        m = b_sub >= b_out0
        if np.any(m):
            p = np.clip((b_sub[m] - b_out0) / max(out_ov, 1e-6), 0.0, 1.0)
            p_sw = float(np.clip(out_sw_rel / max(out_ov, 1e-6), 0.15, 0.90))
            if out_style in ("harmonic_weave", "rotary_groove_blend"):
                if cohesive:
                    g_sub[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.07), min(1.0, p_sw + 0.07))
                    g_body[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.12), min(1.0, p_sw + 0.16))
                    g_harm[m] *= (
                        out_tuck + (1.0 - out_tuck) * _cos_fade_out(p, max(0.0, p_sw - 0.08), min(1.0, p_sw + 0.08))
                    ) * _cos_fade_out(p, min(0.95, p_sw + 0.12), 1.0)
                    g_tops[m] *= _cos_fade_out(p, min(0.95, p_sw + 0.08), 1.0)
                else:
                    g_sub[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.06), min(1.0, p_sw + 0.06))
                    g_body[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.10), min(1.0, p_sw + 0.18))
                    g_harm[m] *= (
                        out_tuck + (1.0 - out_tuck) * _cos_fade_out(p, max(0.0, p_sw - 0.06), min(1.0, p_sw + 0.06))
                    ) * _cos_fade_out(p, min(0.95, p_sw + 0.12), 1.0)
                    g_tops[m] *= _cos_fade_out(p, min(0.95, p_sw + 0.08), 1.0)
            elif out_style == "stem_handoff":
                if cohesive:
                    g_sub[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.07), min(1.0, p_sw + 0.07))
                    g_body[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.12), min(1.0, p_sw + 0.16))
                    g_harm[m] *= (
                        out_tuck + (1.0 - out_tuck) * _cos_fade_out(p, max(0.0, p_sw - 0.08), min(1.0, p_sw + 0.08))
                    ) * _cos_fade_out(p, min(0.95, p_sw + 0.12), 1.0)
                    g_tops[m] *= _cos_fade_out(p, min(0.95, p_sw + 0.08), 1.0)
                else:
                    g_sub[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.05), min(1.0, p_sw + 0.05))
                    g_body[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.08), min(1.0, p_sw + 0.14))
                    g_harm[m] *= (
                        out_tuck + (1.0 - out_tuck) * _cos_fade_out(p, max(0.0, p_sw - 0.05), min(1.0, p_sw + 0.05))
                    ) * _cos_fade_out(p, min(0.95, p_sw + 0.10), 1.0)
                    g_tops[m] *= _cos_fade_out(p, min(0.95, p_sw + 0.08), 1.0)
            elif out_style == "subdivision_pivot":
                if cohesive:
                    p_b3 = min(0.45, 8.0 / max(out_ov, 1.0)) if out_ov >= 16.0 else 0.38
                    w_sw = _cos_fade_out(p, max(0.0, p_sw - 0.08), min(1.0, p_sw + 0.10))
                    g_tops[m] *= (0.45 + 0.55 * _cos_fade_out(p, 0.0, p_b3)) * _cos_fade_out(
                        p, max(0.0, p_sw - 0.06), min(1.0, p_sw + 0.14)
                    )
                    g_harm[m] *= (0.40 + 0.60 * _cos_fade_out(p, max(0.0, p_b3 - 0.06), min(1.0, p_b3 + 0.06))) * w_sw
                    g_body[m] *= w_sw
                    g_sub[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.08), min(1.0, p_sw + 0.08))
                else:
                    p_exit = max(0.55, p_sw)
                    p_b3 = min(0.45, 8.0 / max(out_ov, 1.0)) if out_ov >= 16.0 else 0.40
                    g_tops[m] *= 0.0
                    if out_has_explicit_mid:
                        g_harm[m] *= _cos_fade_out(p, max(0.0, p_b3 - 0.12), max(0.05, p_b3))
                    else:
                        g_harm[m] *= 0.25 * _cos_fade_out(p, max(0.0, p_exit - 0.05), min(1.0, p_exit + 0.02))
                    w_exit = _cos_fade_out(p, max(0.0, p_exit - 0.04), min(1.0, p_exit + 0.02))
                    g_body[m] *= w_exit
                    g_sub[m] *= w_exit
            elif out_style == "melodic_cadence_handoff":
                if cohesive:
                    g_sub[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.04), min(1.0, p_sw + 0.04))
                    g_body[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.08), min(1.0, p_sw + 0.14))
                    g_harm[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.08), min(1.0, p_sw + 0.16))
                    g_tops[m] *= _cos_fade_out(p, max(0.0, p_sw), min(1.0, p_sw + 0.20))
                else:
                    breath = min(0.14, 2.0 / max(out_ov, 1.0))
                    w_out = _cos_fade_out(p, max(0.0, p_sw - breath), min(1.0, p_sw + 0.01))
                    g_sub[m] *= w_out
                    g_body[m] *= w_out
                    g_harm[m] *= w_out
                    g_tops[m] *= w_out
            elif out_style == "isolator_dub_wash":
                if cohesive:
                    g_sub[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.28), min(1.0, p_sw + 0.02))
                    g_body[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.08), min(1.0, p_sw + 0.14))
                    g_harm[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.04), min(1.0, p_sw + 0.18))
                    g_tops[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.04), min(1.0, p_sw + 0.18))
                else:
                    breath = min(0.14, 1.5 / max(out_ov, 1.0))
                    w_dry = _cos_fade_out(p, max(0.0, p_sw - breath), min(1.0, p_sw + 0.01))
                    g_sub[m] *= _cos_fade_out(p, 0.0, max(0.08, 0.45 * p_sw))
                    g_body[m] *= _cos_fade_out(p, max(0.0, 0.15 * p_sw), max(0.20, 0.85 * p_sw))
                    g_harm[m] *= w_dry
                    g_tops[m] *= w_dry
            elif out_style == "tight_hat_breakbeat":
                w_sw = _cos_fade_out(p, max(0.0, p_sw - 0.05), min(1.0, p_sw + 0.05))
                g_sub[m] *= w_sw
                g_body[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.08), min(1.0, p_sw + 0.15))
                g_harm[m] *= (out_tuck + (1.0 - out_tuck) * w_sw) * _cos_fade_out(p, min(0.95, p_sw + 0.10), 1.0)
                g_tops[m] *= _cos_fade_out(p, min(0.95, p_sw + 0.05), 1.0)
            else:
                if cohesive:
                    g_sub[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.06), min(1.0, p_sw + 0.06))
                    g_body[m] *= _cos_fade_out(p, max(0.0, p_sw - 0.10), min(1.0, p_sw + 0.14))
                    g_harm[m] *= (
                        out_tuck + (1.0 - out_tuck) * _cos_fade_out(p, max(0.0, p_sw - 0.08), min(1.0, p_sw + 0.08))
                    ) * _cos_fade_out(p, min(0.95, p_sw + 0.10), 1.0)
                    g_tops[m] *= _cos_fade_out(p, min(0.95, p_sw + 0.08), 1.0)
                else:
                    w = _cos_fade_out(p, 0.20, 1.0)
                    g_sub[m] *= w
                    g_body[m] *= w
                    g_harm[m] *= w
                    g_tops[m] *= w
    elif cohesive and out_style == "chapter_breath":
        m = b_sub >= (s_end - 0.15)
        if np.any(m):
            w = _cos_fade_out(b_sub[m] - (s_end - 0.15), 0.0, 0.15)
            g_sub[m] *= w
            g_body[m] *= w
            g_harm[m] *= w
            g_tops[m] *= w
    elif fout_beats > 0.0:
        m = b_sub > (s_end - fout_beats)
        if np.any(m):
            w = _cos_fade_out(b_sub[m] - (s_end - fout_beats), 0.0, fout_beats)
            g_sub[m] *= w
            g_body[m] *= w
            g_harm[m] *= w
            g_tops[m] *= w

    in_end_b = s_start + (in_ov if _uses_4band_overlap(in_style, in_ov) else 1.0)
    out_start_b = s_end - max(out_ov if _uses_4band_overlap(out_style, out_ov) else (2.0 if cohesive else 0.0), fout_beats) - 1.0

    if in_end_b >= out_start_b:
        sub, body, harm, tops = _split_4bands(pcm, sr)
        return (sub * g_sub[:, None] + body * g_body[:, None] + harm * g_harm[:, None] + tops * g_tops[:, None]) * stage_headroom

    out = pcm * stage_headroom
    m_in = b_sub <= (in_end_b + 2.0)
    if np.any(m_in):
        sub, body, harm, tops = _split_4bands(pcm[m_in], sr)
        out[m_in] = (
            sub * g_sub[m_in, None] + body * g_body[m_in, None] + harm * g_harm[m_in, None] + tops * g_tops[m_in, None]
        ) * stage_headroom
    m_out = b_sub >= (out_start_b - 2.0)
    if np.any(m_out):
        sub, body, harm, tops = _split_4bands(pcm[m_out], sr)
        out[m_out] = (
            sub * g_sub[m_out, None] + body * g_body[m_out, None] + harm * g_harm[m_out, None] + tops * g_tops[m_out, None]
        ) * stage_headroom
    return out


def _render_local_dub_accent(
    pcm_tail: np.ndarray,
    local_bpm: float,
    sr: int,
    rev_lvl: float = 0.18,
    dly_lvl: float = 0.16,
    feedback: float = 0.32,
) -> np.ndarray:
    """IMP-24: Local-BPM-synced dotted-eighth delay (0.75 * 60/local_bpm) + short room tail."""
    tail_frames = round(4.0 * sr)
    ext = np.vstack([pcm_tail, np.zeros((tail_frames, 2), dtype=np.float64)])
    dly_out = np.zeros_like(ext)
    if dly_lvl > 0.0 and sr > 9500:
        d_s = 0.75 * (60.0 / max(40.0, min(240.0, local_bpm)))
        dl, dr = round(d_s * sr), round(d_s * 1.015 * sr)
        sos_bp = butter(2, [340.0, min(4600.0, sr * 0.45)], btype="bandpass", fs=sr, output="sos")
        sos_dk = butter(1, min(3000.0, sr * 0.45), btype="lowpass", fs=sr, output="sos")
        cl, cr = sosfilt(sos_bp, ext[:, 0]), sosfilt(sos_bp, ext[:, 1])
        g = dly_lvl
        for k in range(1, 6):
            ol, or_ = k * dl, k * dr
            if 0 < ol < len(ext):
                dly_out[ol:, 0] += g * cr[: len(ext) - ol]
            if 0 < or_ < len(ext):
                dly_out[or_:, 1] += g * cl[: len(ext) - or_]
            g *= feedback
            cl, cr = sosfilt(sos_dk, cr), sosfilt(sos_dk, cl)

    rev_out = np.zeros_like(ext)
    if rev_lvl > 0.0 and sr > 9800:
        ir_len = round(1.5 * sr)
        rng = np.random.default_rng(1208)
        t = np.arange(ir_len, dtype=np.float64) / sr
        ir = np.column_stack(
            [rng.standard_normal(ir_len) * np.exp(-t / 0.40), rng.standard_normal(ir_len) * np.exp(-t / 0.42)]
        )
        ir = sosfilt(butter(2, [280.0, min(4800.0, sr * 0.45)], btype="bandpass", fs=sr, output="sos"), ir, axis=0)
        ir /= np.sqrt(np.sum(ir**2, axis=0) + 1e-12) * 1.6
        rev_out = (
            np.column_stack(
                [
                    fftconvolve(ext[:, 0], ir[:, 0], mode="full")[: len(ext)],
                    fftconvolve(ext[:, 1], ir[:, 1], mode="full")[: len(ext)],
                ]
            )
            * rev_lvl
        )
    return dly_out + rev_out


def render_isolator_dub_wash_tail(
    pcm_feed: np.ndarray,
    local_bpm: float,
    sr: int,
    *,
    rev_lvl: float = 0.34,
    dly_lvl: float = 0.30,
    feedback: float = 0.54,
    tail_sec: float = 6.0,
    cymbal_swell_lvl: float = 0.0,
) -> np.ndarray:
    """Rotary-isolator dub-wash genre bridge for cross-era and dub-pop transitions.

    Band-isolates the outgoing feed (`[240 Hz, 4600 Hz]`), applies a rising rotary-send swell peaking
    at the dry cut, feeds a local-BPM dotted-eighth stereo ping-pong tape delay with progressive
    low-pass darkening plus a lush dark plate reverb tail, and optionally layers a subtle stereo
    shimmering cymbal/air swell peaking right at the dry handoff point (`len(pcm_feed)`).
    """
    feed = np.asarray(pcm_feed, dtype=np.float64)
    if feed.ndim == 1:
        feed = np.column_stack([feed, feed])
    n_in = len(feed)
    if n_in < 16 or sr <= 9800:
        return np.zeros((max(1, n_in), 2), dtype=np.float64)

    # Rising send swell peaking at the exact dry cut (n_in)
    p = np.linspace(0.0, 1.0, n_in, dtype=np.float64)
    send_env = (0.12 + 0.88 * (p**1.35)) * np.minimum(1.0, p / 0.04)
    # Soft 15 ms de-click at cut boundary
    fade_out_n = min(n_in // 4, max(8, round(0.015 * sr)))
    if fade_out_n > 1:
        send_env[-fade_out_n:] *= np.linspace(1.0, 0.0, fade_out_n)
    isolated = sosfilt(
        butter(3, [240.0, min(4600.0, sr * 0.44)], btype="bandpass", fs=sr, output="sos"),
        feed,
        axis=0,
    ) * send_env[:, None]

    tail_frames = max(round(2.0 * sr), round(max(1.0, tail_sec) * sr))
    ext = np.vstack([isolated, np.zeros((tail_frames, 2), dtype=np.float64)])

    # 1. Local-BPM dotted-eighth stereo ping-pong tape delay with progressive tap darkening
    dly_out = np.zeros_like(ext)
    if dly_lvl > 0.0:
        d_s = 0.75 * (60.0 / max(40.0, min(240.0, local_bpm)))
        dl, dr = max(1, round(d_s * sr)), max(1, round(d_s * 1.018 * sr))
        sos_dark = butter(2, min(2200.0, sr * 0.42), btype="lowpass", fs=sr, output="sos")
        cl, cr = ext[:, 0].copy(), ext[:, 1].copy()
        g = float(dly_lvl)
        for k in range(1, 10):
            ol, or_ = k * dl, k * dr
            if ol >= len(ext) and or_ >= len(ext):
                break
            if 0 < ol < len(ext):
                dly_out[ol:, 0] += g * cr[: len(ext) - ol]
            if 0 < or_ < len(ext):
                dly_out[or_:, 1] += g * cl[: len(ext) - or_]
            g *= feedback
            cl, cr = sosfilt(sos_dark, cr), sosfilt(sos_dark, cl)

    # 2. Dark lush stereo plate reverb (~2.6s decay, gently low-passed so it never clashes with Track B)
    rev_out = np.zeros_like(ext)
    if rev_lvl > 0.0:
        ir_len = min(tail_frames, round(3.2 * sr))
        rng = np.random.default_rng(2608)
        t = np.arange(ir_len, dtype=np.float64) / sr
        env_l = np.exp(-t / 0.85) * (1.0 - np.exp(-t / 0.018))
        env_r = np.exp(-t / 0.90) * (1.0 - np.exp(-t / 0.022))
        ir = np.column_stack([rng.standard_normal(ir_len) * env_l, rng.standard_normal(ir_len) * env_r])
        ir = sosfilt(butter(2, [260.0, min(2400.0, sr * 0.42)], btype="bandpass", fs=sr, output="sos"), ir, axis=0)
        ir /= np.sqrt(np.sum(ir**2, axis=0) + 1e-12) * 1.45
        rev_out = (
            np.column_stack(
                [
                    fftconvolve(ext[:, 0], ir[:, 0], mode="full")[: len(ext)],
                    fftconvolve(ext[:, 1], ir[:, 1], mode="full")[: len(ext)],
                ]
            )
            * float(rev_lvl)
        )

    wet = dly_out + rev_out

    # 3. Optional subtle stereo brushed-cymbal / air swell peaking right at n_in (Track B downbeat)
    if cymbal_swell_lvl > 0.0:
        sw_pre = min(n_in, round(min(4.0, 4.0 * (60.0 / max(60.0, local_bpm))) * sr))
        sw_post = min(tail_frames, round(2.4 * sr))
        sw_len = sw_pre + sw_post
        rng_c = np.random.default_rng(7712)
        raw_c = np.column_stack([rng_c.standard_normal(sw_len), rng_c.standard_normal(sw_len)])
        cym = sosfilt(
            butter(3, [3200.0, min(11500.0, sr * 0.46)], btype="bandpass", fs=sr, output="sos"),
            raw_c,
            axis=0,
        )
        # Normalize relative to the feed RMS so the shimmer sits tastefully in the mix pocket
        feed_rms = float(np.sqrt(np.mean(isolated**2)) + 1e-6)
        cym_rms = float(np.sqrt(np.mean(cym**2)) + 1e-9)
        cym *= (feed_rms / cym_rms) * float(cymbal_swell_lvl)
        t_pre = np.linspace(0.0, 1.0, sw_pre, dtype=np.float64) ** 2.6
        t_post = np.exp(-np.arange(sw_post, dtype=np.float64) / max(1.0, 0.55 * sr))
        cym_env = np.concatenate([t_pre, t_post])[:, None]
        start_c = n_in - sw_pre
        wet[start_c : start_c + sw_len] += cym * cym_env

    # Gentle tail fade-out over the final 0.5 s so the buffer closes cleanly at 0.0
    end_fade = min(len(wet) // 4, round(0.5 * sr))
    if end_fade > 1:
        wet[-end_fade:] *= np.linspace(1.0, 0.0, end_fade)[:, None]
    return wet


def _synth_metric_mod_shaker_cue(
    cue_dur_s: float,
    new_bpm: float,
    sr: int,
    *,
    style: str = "dotted_cadence_16th",
    hpf_hz: float = 2400.0,
    level: float = 0.16,
) -> np.ndarray:
    """IMP-33: Subtle, high-passed, velocity-sculpted new-tempo 16th-note shaker/hat cue with dotted cadence."""
    n = max(1, round(cue_dur_s * sr))
    buf = np.zeros((n, 2), dtype=np.float64)
    step_s = (60.0 / max(new_bpm, 20.0)) / 4.0  # Exact new-tempo 16th note (3/16 of old beat for 4:3)
    rng = np.random.default_rng(3304)
    hit_n = max(8, round(0.032 * sr))
    t_h = np.arange(hit_n, dtype=np.float64) / sr
    noise = rng.standard_normal(hit_n)
    if sr > hpf_hz * 2.2:
        noise = sosfilt(butter(3, hpf_hz, btype="highpass", fs=sr, output="sos"), noise)
    noise /= max(float(np.sqrt(np.mean(noise**2))), 1e-6)
    hit_env = np.exp(-t_h / 0.008) * np.minimum(1.0, t_h / 0.001)
    hit = noise * hit_env

    # Place 16th-note hits working backwards from cue end (Beat 1) so cadence lands cleanly on Beat 1!
    n_steps = max(1, math.floor(cue_dur_s / step_s))
    for k in range(n_steps):
        # k=0 is earliest, k=n_steps-1 is 16th right before Beat 1
        t_pos = cue_dur_s - (n_steps - k) * step_s
        if t_pos < 0.0:
            continue
        p0 = round(t_pos * sr)
        ramp = 0.25 + 0.75 * ((k + 1) / float(n_steps))
        if style == "dotted_cadence_16th":
            # Dotted-eighth / 3-sixteenth cadence accent pattern leading into Beat 1
            accent = 1.0 if ((n_steps - k) % 3 == 0) else 0.35
        else:
            accent = 1.0 if (k % 4 == 0) else 0.45
        gain = level * ramp * accent
        end_p = min(n, p0 + hit_n)
        if end_p > p0:
            seg = gain * hit[: end_p - p0]
            buf[p0:end_p, 0] += seg
            buf[p0:end_p, 1] += seg * 0.96
    return buf


def _clamp_outlier_spikes(pcm: np.ndarray, *, gain_scale: float = 1.0) -> np.ndarray:
    """IMP-25: Catch > p99.95 single-sample outlier spikes cleanly without clipping dynamic drum peaks."""
    if len(pcm) < 64:
        return pcm
    abs_p = np.abs(pcm)
    stride = 4 if len(pcm) >= 16384 else 1
    p9995 = float(np.percentile(abs_p[::stride], 99.95))
    peak = float(np.max(abs_p))
    ceil_m3 = (10.0 ** (-3.0 / 20.0)) * max(1.0, float(gain_scale))
    if peak > max(p9995 * 3.2, ceil_m3):
        lim = max(p9995 * 1.45, ceil_m3)
        return np.clip(pcm, -lim, lim)
    return pcm


def _audiophile_open_master(
    master: np.ndarray,
    sr: int,
    *,
    target_rms_db: float = -18.0,
) -> dict:
    """IMP-26: Open -18.0 dBFS RMS / -1.50 dBFS ceiling crest-preserving mastering chain.

    Chunked in-place execution keeps auxiliary RAM under ~45 MB even on 90–180 minute 48 kHz sets.
    """
    n = len(master)
    if n == 0:
        return {
            "raw_rms_dbfs": -120.0,
            "out_rms_dbfs": -120.0,
            "peak_dbfs": -120.0,
            "crest_factor_db": 0.0,
            "avg_vca_gr_db": 0.0,
            "max_vca_gr_db": 0.0,
        }

    hop = max(1, sr // 100)
    chunk_blks = 2000  # ~20s per chunk (< 16 MB float64 temporary buffer)
    chunk = hop * chunk_blks
    do_eq = sr > 260.0
    if do_eq:
        sos24 = butter(2, 24.0, btype="highpass", fs=sr, output="sos")
        sos115 = butter(4, 115.0, btype="highpass", fs=sr, output="sos")
        zi24 = np.zeros((sos24.shape[0], 2, 2), dtype=np.float64)
        zi115 = np.zeros((sos115.shape[0], 2), dtype=np.float64)

    stride = 16 if n >= 2_000_000 else (4 if n >= 16384 else 1)
    sum_sq = 0.0
    env_parts: list[np.ndarray] = []
    abs_samples: list[np.ndarray] = []

    for i0 in range(0, n, chunk):
        i1 = min(n, i0 + chunk)
        blk = master[i0:i1].astype(np.float64, copy=True)
        if do_eq:
            blk, zi24 = sosfilt(sos24, blk, axis=0, zi=zi24)
            mid = 0.5 * (blk[:, 0] + blk[:, 1])
            side, zi115 = sosfilt(sos115, 0.5 * (blk[:, 0] - blk[:, 1]), zi=zi115)
            blk[:, 0] = mid + side * 1.015
            blk[:, 1] = mid - side * 1.015
        sum_sq += float(np.sum(blk * blk))
        nb_c = (i1 - i0) // hop
        if nb_c > 0:
            tr_c = blk[: nb_c * hop].reshape(nb_c, hop, 2)
            env_parts.append(np.sqrt(np.mean(tr_c * tr_c, axis=(1, 2)) + 1e-12))
        abs_samples.append(np.abs(blk[::stride]).astype(np.float32, copy=False).ravel())
        master[i0:i1] = blk

    raw_rms_db = 20.0 * math.log10(math.sqrt(sum_sq / max(1, 2 * n) + 1e-24))
    makeup = 10.0 ** ((target_rms_db - raw_rms_db) / 20.0)
    ceil = 10.0 ** (-1.50 / 20.0)  # -1.50 dBFS = 0.841395

    all_abs = np.concatenate(abs_samples) if abs_samples else np.zeros(1, dtype=np.float32)
    p9995_pk = float(np.percentile(all_abs, 99.95)) * makeup
    del abs_samples, all_abs
    if p9995_pk > ceil * 1.12:
        makeup *= (ceil * 1.12) / p9995_pk

    # Gentle 1.12:1 safety glue above -11.0 dBFS
    if env_parts:
        env_rms = np.concatenate(env_parts) * makeup
    else:
        env_rms = np.array([math.sqrt(sum_sq / max(1, 2 * n) + 1e-12) * makeup], dtype=np.float64)
    del env_parts
    n_blk = len(env_rms)
    sm = np.empty_like(env_rms)
    cur = float(env_rms[0])
    for i, val in enumerate(env_rms):
        a = 0.08 if val > cur else 0.015
        cur += a * (val - cur)
        sm[i] = cur
    sm_db = 20.0 * np.log10(sm + 1e-12)
    over_db = np.maximum(0.0, sm_db - (-11.0))
    gr_db = over_db * (1.0 - 1.0 / 1.12)
    gr_lin = 10.0 ** (-gr_db / 20.0)
    blk_pos = np.arange(n_blk, dtype=np.float64) * hop

    thresh = 0.78
    head = ceil - thresh
    out_sum_sq = 0.0
    max_pk = 0.0
    for i0 in range(0, n, chunk):
        i1 = min(n, i0 + chunk)
        blk = master[i0:i1].astype(np.float64, copy=True)
        g_c = np.interp(np.arange(i0, i1, dtype=np.float64), blk_pos, gr_lin)
        blk *= (makeup * g_c)[:, None]
        mag = np.abs(blk)
        ov = mag > thresh
        if np.any(ov):
            blk[ov] = np.sign(blk[ov]) * (thresh + head * np.tanh((mag[ov] - thresh) / head))
        np.clip(blk, -ceil, ceil, out=blk)
        out_sum_sq += float(np.sum(blk * blk))
        c_pk = float(np.max(np.abs(blk))) if len(blk) else 0.0
        max_pk = max(max_pk, c_pk)
        master[i0:i1] = blk

    out_rms_db = 20.0 * math.log10(math.sqrt(out_sum_sq / max(1, 2 * n) + 1e-24))
    pk_db = 20.0 * math.log10(max(max_pk, 1e-12))
    return {
        "raw_rms_dbfs": round(raw_rms_db, 3),
        "out_rms_dbfs": round(out_rms_db, 3),
        "peak_dbfs": round(pk_db, 3),
        "crest_factor_db": round(pk_db - out_rms_db, 3),
        "avg_vca_gr_db": round(float(np.mean(gr_db)), 4),
        "max_vca_gr_db": round(float(np.max(gr_db)), 4),
    }


def _render_rough_preview_prints(
    manifest: dict,
    manifest_dir: Path,
    transitions: list[dict],
    preview_dir: Path,
    sample_rate: int,
    *,
    dsp_profile: str | None = None,
    envelope_profile: str | None = None,
) -> tuple[Path, dict[str, Path], list[dict]]:
    """Render warp-, cue-, and EQ-automation-accurate transition preview prints."""
    preview_dir.mkdir(parents=True, exist_ok=True)
    eff_profile = str(envelope_profile or manifest.get("envelope_profile") or "strict")
    if eff_profile not in _VALID_ENVELOPE_PROFILES:
        raise PocketError(
            f"Unsupported envelope_profile {eff_profile!r}; expected one of {_VALID_ENVELOPE_PROFILES}"
        )
    pad_sec = 1.0
    pad_frames = round(pad_sec * sample_rate)
    base_bpm = float(manifest.get("tempo_bpm", 124.0))
    tempo_curve = manifest.get("tempo_curve")
    opener_bloom_beats = float(manifest.get("opener_filter_bloom_beats", 0.0) or 0.0)
    slots = manifest.get("slots") or []
    aux_clips = manifest.get("aux_clips") or []

    deck_ids = ["A", "B"]
    for lane in ("aux", "vocals"):
        if any(a.get("lane") == lane for a in aux_clips):
            deck_ids.append(lane)

    segments_by_deck: dict[str, list[np.ndarray]] = {d: [] for d in deck_ids}
    cue_entries: list[dict] = []
    cursor_frame = 0

    for tr in transitions:
        win_start_b, win_end_b = float(tr["window_beats"][0]), float(tr["window_beats"][1])
        win_sec = max(2.0, tr["window_end_sec"] - tr["window_start_sec"])
        win_frames = round(win_sec * sample_rate)
        seg_frames = win_frames + 2 * pad_frames
        b_vec = _window_beat_vector(win_start_b, win_end_b, win_frames, base_bpm, tempo_curve)

        seg_map = {d: np.zeros((seg_frames, 2), dtype=np.float64) for d in deck_ids}

        # 1. Render all overlapping main slots with exact warp markers, DJ register-ownership 4-band / HPF / mid carves.
        for s_idx, s_obj in enumerate(slots):
            s_start = float(s_obj["arr_start_beat"])
            s_end = float(s_obj["arr_end_beat"])
            if s_end <= win_start_b or s_start >= win_end_b:
                continue
            deck = s_obj["deck"]
            mask = (b_vec >= s_start) & (b_vec < s_end)
            if not np.any(mask):
                continue
            b_sub = b_vec[mask]
            if dsp_profile == "librubberband_mixed_formant/v1":
                pcm_sub, _, _, _ = _decode_pitch_locked_slot_span(
                    manifest_dir, s_obj, b_sub, base_bpm, sample_rate
                )
            else:
                pcm_sub = _decode_warped_clip_span(
                    manifest_dir, s_obj, b_sub, base_bpm, dsp_profile=dsp_profile
                )

            mode = s_obj.get("transition_mode", "sculpt")
            next_slot = slots[s_idx + 1] if (s_idx + 1) < len(slots) else None
            next_mode = next_slot.get("transition_mode", "sculpt") if next_slot is not None else None
            in_ov = float(s_obj.get("overlap_from_prev", 0.0)) if s_idx > 0 else 0.0
            in_sw_rel = float(s_obj.get("swap_beats", 0.5 * in_ov)) if in_ov > 0 else 0.0
            out_ov = float(next_slot.get("overlap_from_prev", 0.0)) if next_slot is not None else 0.0
            out_sw_rel = float(next_slot.get("swap_beats", 0.5 * out_ov)) if out_ov > 0 else 0.0
            fout_b = float(s_obj.get("fade_out_beats", 0.0))

            aux_duck_specs = _aux_ducking_specs_for_slot(s_obj, aux_clips)
            pcm_pre_env = pcm_sub
            use_4b = (
                _uses_4band_overlap(mode if s_idx > 0 else None, in_ov)
                or _uses_4band_overlap(next_mode, out_ov)
            )
            if use_4b:
                in_style = mode if (s_idx > 0 and mode in _FOUR_BAND_MODES) else None
                out_style = next_mode if (next_slot is not None and next_mode in _FOUR_BAND_MODES) else None
                if s_obj.get("hpf_cuts"):
                    hpf_vec_4b = np.full(len(b_sub), _DEFAULT_HPF_HZ, dtype=np.float64)
                    for cut in s_obj["hpf_cuts"]:
                        cm = (b_sub >= s_start + float(cut["rel_start_beat"])) & (b_sub <= s_start + float(cut["rel_end_beat"]))
                        hpf_vec_4b[cm] = np.maximum(hpf_vec_4b[cm], float(cut["freq_hz"]))
                    pcm_sub = _apply_piecewise_hpf(pcm_sub, hpf_vec_4b, sample_rate)
                if s_obj.get("lpf_cuts"):
                    lpf_vec_4b = np.full(len(b_sub), 19000.0, dtype=np.float64)
                    for cut in s_obj["lpf_cuts"]:
                        cm = (b_sub >= s_start + float(cut["rel_start_beat"])) & (b_sub <= s_start + float(cut["rel_end_beat"]))
                        lpf_vec_4b[cm] = np.minimum(lpf_vec_4b[cm], float(cut["freq_hz"]))
                    pcm_sub = _apply_piecewise_lpf(pcm_sub, lpf_vec_4b, sample_rate)
                pcm_sub = _apply_mid_carve(pcm_sub, b_sub, s_start, s_end, s_obj.get("mid_gain_db"), sample_rate)
                if aux_duck_specs:
                    pcm_sub = _apply_mid_carve(pcm_sub, b_sub, s_start, s_end, aux_duck_specs, sample_rate)
                pcm_pre_env = pcm_sub
                pcm_sub = _apply_4band_slot_envelopes(
                    pcm_sub,
                    b_sub,
                    s_start,
                    s_end,
                    in_style,
                    in_ov,
                    in_sw_rel,
                    out_style,
                    out_ov,
                    out_sw_rel,
                    fout_b,
                    sample_rate,
                    stage_headroom=0.85,
                    in_has_explicit_mid=(s_obj.get("mid_gain_db") is not None),
                    out_has_explicit_mid=(s_obj.get("mid_gain_db") is not None),
                    envelope_profile=eff_profile,
                )
            else:
                vol = np.full(len(b_sub), 0.85, dtype=np.float64)
                if mode == "sculpt":
                    fin_b = float(
                        s_obj.get(
                            "fade_in_beats",
                            min(in_ov, 16.0) if in_ov > 0.0 else 0.0,
                        )
                    )
                    if fin_b > 0.0:
                        in_m = b_sub < (s_start + fin_b)
                        if np.any(in_m):
                            vol[in_m] = 0.20 + 0.65 * np.clip((b_sub[in_m] - s_start) / fin_b, 0.0, 1.0)
                if eff_profile == "cohesive" and s_idx > 0 and mode == "chapter_breath" and in_ov <= 0.0:
                    in_m = b_sub < (s_start + 0.15)
                    if np.any(in_m):
                        vol[in_m] *= np.clip((b_sub[in_m] - s_start) / 0.15, 0.0, 1.0)
                if fout_b > 0.0:
                    out_m = b_sub > (s_end - fout_b)
                    if np.any(out_m):
                        vol[out_m] = 0.85 * np.clip((s_end - b_sub[out_m]) / fout_b, 0.0, 1.0)
                if eff_profile == "cohesive" and next_slot is not None and next_mode == "chapter_breath" and out_ov <= 0.0:
                    out_m = b_sub > (s_end - 0.15)
                    if np.any(out_m):
                        vol[out_m] *= np.clip((s_end - b_sub[out_m]) / 0.15, 0.0, 1.0)
                if next_slot is not None and next_mode in ("hardcut", "stark", "chapter_breath"):
                    cut_b = float(next_slot["arr_start_beat"])
                    vol[b_sub >= cut_b] = 0.0

                hpf_vec = np.full(len(b_sub), _DEFAULT_HPF_HZ, dtype=np.float64)
                swap_b = float(s_obj.get("swap_beats", 0.0))
                if mode == "sculpt" and swap_b > 0.0:
                    sw_in = float(s_obj.get("swap_arr_beat", s_start + swap_b))
                    hpf_vec[b_sub < sw_in] = _HANDOFF_HPF_HZ
                if next_slot is not None and next_mode == "sculpt" and out_ov > 0.0 and out_sw_rel > 0.0:
                    sw_out = float(next_slot.get("swap_arr_beat", float(next_slot["arr_start_beat"]) + out_sw_rel))
                    hpf_vec[b_sub >= sw_out] = _HANDOFF_HPF_HZ
                for cut in s_obj.get("hpf_cuts") or []:
                    c0 = s_start + float(cut["rel_start_beat"])
                    c1 = s_start + float(cut["rel_end_beat"])
                    f_hz = float(cut["freq_hz"])
                    cm = (b_sub >= c0) & (b_sub <= c1)
                    hpf_vec[cm] = np.maximum(hpf_vec[cm], f_hz)

                pcm_sub = _apply_piecewise_hpf(pcm_sub, hpf_vec, sample_rate)
                lpf_vec = np.full(len(b_sub), 19000.0, dtype=np.float64)
                for cut in s_obj.get("lpf_cuts") or []:
                    c0 = s_start + float(cut["rel_start_beat"])
                    c1 = s_start + float(cut["rel_end_beat"])
                    f_hz = float(cut["freq_hz"])
                    cm = (b_sub >= c0) & (b_sub <= c1)
                    lpf_vec[cm] = np.minimum(lpf_vec[cm], f_hz)
                pcm_sub = _apply_piecewise_lpf(pcm_sub, lpf_vec, sample_rate)
                pcm_sub = _apply_mid_carve(pcm_sub, b_sub, s_start, s_end, s_obj.get("mid_gain_db"), sample_rate)
                if aux_duck_specs:
                    pcm_sub = _apply_mid_carve(pcm_sub, b_sub, s_start, s_end, aux_duck_specs, sample_rate)
                pcm_sub *= vol[:, None]

            if s_idx == 0 and opener_bloom_beats > 0.5:
                bm = b_sub < (s_start + opener_bloom_beats)
                if int(np.sum(bm)) > 64:
                    p_bl = np.clip((b_sub[bm] - s_start) / opener_bloom_beats, 0.0, 1.0)
                    w_sub = 0.5 - 0.5 * np.cos(np.pi * np.clip((p_bl - 0.35) / 0.65, 0.0, 1.0))
                    w_gain = (0.72 + 0.28 * (0.5 - 0.5 * np.cos(np.pi * p_bl))) * np.minimum(1.0, p_bl / 0.03)
                    seg_op = pcm_sub[bm].astype(np.float64)
                    low_op = sosfiltfilt(
                        butter(3, min(180.0, sample_rate * 0.4), btype="lowpass", fs=sample_rate, output="sos"),
                        seg_op,
                        axis=0,
                    )
                    hi_op = seg_op - low_op
                    pcm_sub[bm] = ((low_op * w_sub[:, None] + hi_op) * w_gain[:, None]).astype(pcm_sub.dtype)

            win_view = seg_map[deck][pad_frames : pad_frames + win_frames]
            win_view[mask] += pcm_sub

            # Automatic outgoing wet clouds: isolator_dub_wash (always) plus cohesive cadence & chapter_breath tails
            if next_slot is not None and next_mode == "isolator_dub_wash" and out_ov > 0.0:
                sw_out_b = float(next_slot.get("swap_arr_beat", float(next_slot["arr_start_beat"]) + out_sw_rel))
                wash_b0 = max(s_start, sw_out_b - min(12.0 if eff_profile == "cohesive" else 16.0, max(4.0, out_ov)))
                w_mask = (b_sub >= wash_b0) & (b_sub <= sw_out_b)
                if int(np.sum(w_mask)) > 64:
                    wi0_local = int(np.argmax(w_mask))
                    wi1_local = int(len(w_mask) - np.argmax(w_mask[::-1]))
                    seg_wash = pcm_pre_env[wi0_local:wi1_local] * 0.85
                    t_span_w = max(0.1, len(seg_wash) / float(sample_rate))
                    local_bpm_w = ((b_sub[wi1_local - 1] - b_sub[wi0_local]) / t_span_w) * 60.0
                    cym_lvl = float(next_slot.get("dub_wash_cymbal_swell", 0.0))
                    is_amb = eff_profile == "cohesive" and bool(next_slot.get("free_time_unwarped"))
                    wash_wet = render_isolator_dub_wash_tail(
                        seg_wash,
                        local_bpm_w,
                        sample_rate,
                        rev_lvl=0.52 if is_amb else (0.40 if eff_profile == "cohesive" else 0.36),
                        dly_lvl=0.38 if is_amb else (0.34 if eff_profile == "cohesive" else 0.30),
                        feedback=0.64 if is_amb else (0.56 if eff_profile == "cohesive" else 0.54),
                        tail_sec=9.5 if is_amb else (7.2 if eff_profile == "cohesive" else 6.0),
                        cymbal_swell_lvl=cym_lvl,
                    )
                    global_indices = np.flatnonzero(mask)
                    dst0 = pad_frames + int(global_indices[wi0_local])
                    take = min(len(wash_wet), len(seg_map[deck]) - dst0)
                    if take > 0:
                        seg_map[deck][dst0 : dst0 + take] += wash_wet[:take]
            elif eff_profile == "cohesive" and next_slot is not None and next_mode == "melodic_cadence_handoff" and out_ov >= 4.0:
                sw_out_b = float(next_slot.get("swap_arr_beat", float(next_slot["arr_start_beat"]) + out_sw_rel))
                wash_b0 = max(s_start, sw_out_b - 6.0)
                w_mask = (b_sub >= wash_b0) & (b_sub <= sw_out_b)
                if int(np.sum(w_mask)) > 64:
                    wi0_local = int(np.argmax(w_mask))
                    wi1_local = int(len(w_mask) - np.argmax(w_mask[::-1]))
                    seg_wash = pcm_pre_env[wi0_local:wi1_local] * 0.65
                    local_bpm_w = ((b_sub[wi1_local - 1] - b_sub[wi0_local]) / max(0.1, len(seg_wash) / float(sample_rate))) * 60.0
                    wash_wet = render_isolator_dub_wash_tail(
                        seg_wash, local_bpm_w, sample_rate, rev_lvl=0.28, dly_lvl=0.22, feedback=0.46, tail_sec=4.2
                    )
                    global_indices = np.flatnonzero(mask)
                    dst0 = pad_frames + int(global_indices[wi0_local])
                    take = min(len(wash_wet), len(seg_map[deck]) - dst0)
                    if take > 0:
                        seg_map[deck][dst0 : dst0 + take] += wash_wet[:take]
            elif eff_profile == "cohesive" and next_slot is not None and next_mode == "chapter_breath":
                wash_b0 = max(s_start, s_end - 6.0)
                w_mask = (b_sub >= wash_b0) & (b_sub <= s_end)
                if int(np.sum(w_mask)) > 64:
                    wi0_local = int(np.argmax(w_mask))
                    wi1_local = int(len(w_mask) - np.argmax(w_mask[::-1]))
                    seg_wash = pcm_pre_env[wi0_local:wi1_local] * 0.78
                    local_bpm_w = ((b_sub[wi1_local - 1] - b_sub[wi0_local]) / max(0.1, len(seg_wash) / float(sample_rate))) * 60.0
                    wash_wet = render_isolator_dub_wash_tail(
                        seg_wash, local_bpm_w, sample_rate, rev_lvl=0.42, dly_lvl=0.32, feedback=0.56, tail_sec=6.8
                    )
                    global_indices = np.flatnonzero(mask)
                    dst0 = pad_frames + int(global_indices[wi0_local])
                    take = min(len(wash_wet), len(seg_map[deck]) - dst0)
                    if take > 0:
                        seg_map[deck][dst0 : dst0 + take] += wash_wet[:take]

            # IMP-33: Render metric_mod_cue shaker/hat lead-in in rough preview as well as full-set render.
            mm_cue = s_obj.get("metric_mod_cue")
            if s_idx > 0 and isinstance(mm_cue, dict) and mm_cue.get("enabled", True):
                cue_beats = float(mm_cue.get("cue_beats", 4.0))
                cue_b0 = max(win_start_b, s_start - cue_beats)
                cue_mask = (b_vec >= cue_b0) & (b_vec < s_start)
                if np.any(cue_mask):
                    ci0 = int(np.argmax(cue_mask))
                    ci1 = int(len(cue_mask) - np.argmax(cue_mask[::-1]))
                    if ci1 > ci0 + 32:
                        cue_bpm = float(mm_cue.get("target_bpm", base_bpm))
                        cue_buf = _synth_metric_mod_shaker_cue(
                            (ci1 - ci0) / float(sample_rate),
                            cue_bpm,
                            sample_rate,
                            style=str(mm_cue.get("mode", mm_cue.get("style", "dotted_cadence_16th"))),
                            hpf_hz=float(mm_cue.get("hpf_hz", 2400.0)),
                            level=float(mm_cue.get("level", 0.16)),
                        )
                        win_view[ci0:ci1] += cue_buf[: ci1 - ci0]

        # 2. Render overlapping aux & vocals clips onto their respective physical lanes.
        has_active_vocal = False
        for a_obj in aux_clips:
            lane = a_obj.get("lane", "aux")
            if lane not in seg_map:
                continue
            a_start = float(a_obj["arr_start_beat"])
            a_end = float(a_obj["arr_end_beat"])
            if a_end <= win_start_b or a_start >= win_end_b:
                continue
            mask = (b_vec >= a_start) & (b_vec < a_end)
            if not np.any(mask):
                continue
            if lane == "vocals":
                has_active_vocal = True
            b_sub = b_vec[mask]
            pcm_sub, aux_fx_tails, _aux_fx_ev = render_aux_clip_span(
                manifest_dir,
                a_obj,
                b_sub,
                base_bpm,
                tempo_curve,
                sample_rate,
                dsp_profile=dsp_profile,
            )

            win_view = seg_map[lane][pad_frames : pad_frames + win_frames]
            win_view[mask] += pcm_sub
            if aux_fx_tails:
                global_indices = np.flatnonzero(mask)
                for off_f, tail_pcm in aux_fx_tails:
                    if off_f < len(global_indices):
                        dst0 = pad_frames + int(global_indices[off_f])
                        take = min(len(tail_pcm), len(seg_map[lane]) - dst0)
                        if take > 0:
                            seg_map[lane][dst0 : dst0 + take] += tail_pcm[:take]

        for d in deck_ids:
            segments_by_deck[d].append(seg_map[d])

        swap_rel_s = tr["swap_sec"] - tr["window_start_sec"]
        swap_off = max(1, min(win_frames - 2, round(swap_rel_s * sample_rate)))
        swap_frame = cursor_frame + pad_frames + swap_off

        ov_start_b, ov_end_b = float(tr["overlap_beats"][0]), float(tr["overlap_beats"][1])
        if tr.get("transition_mode") in ("sculpt", *_FOUR_BAND_MODES) and ov_end_b > ov_start_b + 0.5:
            ov_s0 = _beat_to_sec(ov_start_b, base_bpm, tempo_curve) - tr["window_start_sec"]
            ov_s1 = _beat_to_sec(ov_end_b, base_bpm, tempo_curve) - tr["window_start_sec"]
            ob_lo = cursor_frame + pad_frames + max(0, min(win_frames - 2, round(ov_s0 * sample_rate)))
            ob_hi = cursor_frame + pad_frames + max(
                ob_lo - (cursor_frame + pad_frames) + 2, min(win_frames, round(ov_s1 * sample_rate))
            )
        else:
            ob_lo = cursor_frame + pad_frames
            ob_hi = cursor_frame + pad_frames + win_frames

        cue_entries.append(
            {
                "id": tr["transition_id"],
                "frame": swap_frame,
                "producer": "pocket.set-audition/v1",
                "label": f"{tr['transition_id']}: {tr['outgoing_label']} -> {tr['incoming_label']}",
                "expected_low_before": tr["outgoing_deck"],
                "expected_low_after": tr["incoming_deck"],
                "overlap_bounds": [int(ob_lo), int(ob_hi)],
                **({"lead_deck_id": "vocals"} if has_active_vocal and "vocals" in deck_ids else {}),
            }
        )
        cursor_frame += seg_frames

    deck_paths: dict[str, Path] = {}
    deck_arrays: list[np.ndarray] = []
    for d in deck_ids:
        arr = np.concatenate(segments_by_deck[d], axis=0) if segments_by_deck[d] else np.zeros((sample_rate, 2))
        p = preview_dir / f"preview_deck_{d}.wav"
        sf.write(str(p), np.clip(arr, -0.99, 0.99), sample_rate, subtype="PCM_24")
        deck_paths[d] = p
        deck_arrays.append(arr)

    master_arr = np.sum(deck_arrays, axis=0)
    peak = float(np.max(np.abs(master_arr))) if master_arr.size else 0.0
    if peak > 0.98:
        master_arr = master_arr * (0.98 / peak)
    master_path = preview_dir / "preview_master.wav"
    sf.write(str(master_path), master_arr, sample_rate, subtype="PCM_24")
    return master_path, deck_paths, cue_entries


def _check_disk_space_for_render(out_dir: Path, total_frames: int, channels: int = 2, bytes_per_sample: int = 4) -> None:
    """Preflight free disk space before rendering a full-set WAV to avoid mid-render ENOSPC."""
    est_wav_bytes = int(total_frames) * int(channels) * int(bytes_per_sample)
    required_bytes = int(est_wav_bytes * 2.0) + (64 * 1024 * 1024)
    target = out_dir if out_dir.exists() else out_dir.parent
    usage = shutil.disk_usage(str(target))
    if usage.free < required_bytes:
        raise PocketError(
            f"Insufficient free disk space in {out_dir}: "
            f"{usage.free / (1024 ** 2):.1f} MiB free, need >= {required_bytes / (1024 ** 2):.1f} MiB "
            f"for {est_wav_bytes / (1024 ** 2):.1f} MiB rendered WAV + headroom",
            code="io_error",
        )


def _render_full_set_print(
    manifest: dict,
    manifest_dir: Path,
    out_dir: Path,
    sample_rate: int,
    *,
    staging_mode: str = "default",
    dsp_profile: str | None = None,
    envelope_profile: str | None = None,
) -> dict:
    """IMP-24 & IMP-26: Render continuous full-set offline audition WAV with local-BPM send FX & open staging."""
    out_dir.mkdir(parents=True, exist_ok=True)
    eff_profile = str(envelope_profile or manifest.get("envelope_profile") or "strict")
    if eff_profile not in _VALID_ENVELOPE_PROFILES:
        raise PocketError(
            f"Unsupported envelope_profile {eff_profile!r}; expected one of {_VALID_ENVELOPE_PROFILES}"
        )
    opener_bloom_beats = float(manifest.get("opener_filter_bloom_beats", 0.0) or 0.0)
    base_bpm = float(manifest.get("tempo_bpm", 124.0))
    tempo_curve = manifest.get("tempo_curve")
    total_beats = float(manifest["total_beats"])
    total_sec = _beat_to_sec(total_beats, base_bpm, tempo_curve)
    total_frames = max(1, round(total_sec * sample_rate))
    _check_disk_space_for_render(out_dir, total_frames)
    b_vec = _window_beat_vector(0.0, total_beats, total_frames, base_bpm, tempo_curve)

    master = np.zeros((total_frames, 2), dtype=np.float32)
    slots = manifest.get("slots") or []
    aux_clips = manifest.get("aux_clips") or []
    slot_gains: list[float] = []
    dub_fx_events: list[dict] = []
    pitch_preserved = False
    warping_backend: str | None = None
    prewarped_cache: dict[int, tuple[np.ndarray, int, float]] = {}

    for idx, s_obj in enumerate(slots):
        s_start = float(s_obj["arr_start_beat"])
        s_end = float(s_obj["arr_end_beat"])
        i0 = int(np.searchsorted(b_vec, s_start, side="left"))
        i1 = int(np.searchsorted(b_vec, s_end, side="left"))
        if i1 <= i0:
            raw_g = float(s_obj.get("gain_linear", 0.85))
            slot_gains.append(min(1.28, raw_g) if staging_mode == "open_master" else raw_g)
            continue

        raw_g = float(s_obj.get("gain_linear", 0.85))
        eff_g = round(min(1.28, max(0.30, raw_g)), 4) if staging_mode == "open_master" else raw_g
        slot_gains.append(eff_g)

        native_bpm = float(s_obj.get("native_bpm", base_bpm))
        dur_s_play = max(0.1, (i1 - i0) / float(sample_rate))
        play_bpm = ((s_end - s_start) / dur_s_play) * 60.0
        b_sub = b_vec[i0:i1]
        # Use piecewise pitch-locked decoding across tempo glides & overlap plateaus whenever
        # librubberband is requested OR any tempo deviation exceeds ~0.85% (~14 cents).
        if dsp_profile not in ("catmull_rom_cubic/v1", "libsoxr_28bit/v1") and (
            dsp_profile == "librubberband_mixed_formant/v1" or abs(play_bpm - native_bpm) > 0.65 or tempo_curve
        ):
            pcm, seg_pitch_locked, seg_bk, _seg_n = _decode_pitch_locked_slot_span(
                manifest_dir,
                s_obj,
                b_sub,
                base_bpm,
                sample_rate,
                gain_override=eff_g,
            )
            if seg_pitch_locked:
                pitch_preserved = True
                warping_backend = seg_bk
        else:
            pcm = _decode_warped_clip_span(
                manifest_dir,
                s_obj,
                b_sub,
                base_bpm,
                dsp_profile=dsp_profile or "catmull_rom_cubic/v1",
                gain_override=eff_g,
                prewarped_pcm_cache=prewarped_cache,
                slot_cache_key=idx,
            )
        pcm = _clamp_outlier_spikes(pcm, gain_scale=eff_g)

        mode = s_obj.get("transition_mode", "sculpt")
        next_slot = slots[idx + 1] if (idx + 1) < len(slots) else None
        next_mode = next_slot.get("transition_mode", "sculpt") if next_slot is not None else None
        in_ov = float(s_obj.get("overlap_from_prev", 0.0)) if idx > 0 else 0.0
        in_sw_rel = float(s_obj.get("swap_beats", 0.5 * in_ov)) if in_ov > 0 else 0.0
        out_ov = float(next_slot.get("overlap_from_prev", 0.0)) if next_slot is not None else 0.0
        out_sw_rel = float(next_slot.get("swap_beats", 0.5 * out_ov)) if out_ov > 0 else 0.0
        fout_b = float(s_obj.get("fade_out_beats", 0.0))

        pcm = _apply_mid_carve(pcm, b_sub, s_start, s_end, s_obj.get("mid_gain_db"), sample_rate)
        aux_duck_specs = _aux_ducking_specs_for_slot(s_obj, aux_clips)
        if aux_duck_specs:
            pcm = _apply_mid_carve(pcm, b_sub, s_start, s_end, aux_duck_specs, sample_rate)
        use_4b_full = (
            _uses_4band_overlap(mode if idx > 0 else None, in_ov)
            or _uses_4band_overlap(next_mode, out_ov)
        )
        if use_4b_full:
            if s_obj.get("hpf_cuts"):
                hpf_vec_4b = np.full(len(b_sub), _DEFAULT_HPF_HZ, dtype=np.float64)
                for cut in s_obj["hpf_cuts"]:
                    cm = (b_sub >= s_start + float(cut["rel_start_beat"])) & (b_sub <= s_start + float(cut["rel_end_beat"]))
                    hpf_vec_4b[cm] = np.maximum(hpf_vec_4b[cm], float(cut["freq_hz"]))
                pcm = _apply_piecewise_hpf(pcm, hpf_vec_4b, sample_rate)
            if s_obj.get("lpf_cuts"):
                lpf_vec_4b = np.full(len(b_sub), 19000.0, dtype=np.float64)
                for cut in s_obj["lpf_cuts"]:
                    cm = (b_sub >= s_start + float(cut["rel_start_beat"])) & (b_sub <= s_start + float(cut["rel_end_beat"]))
                    lpf_vec_4b[cm] = np.minimum(lpf_vec_4b[cm], float(cut["freq_hz"]))
                pcm = _apply_piecewise_lpf(pcm, lpf_vec_4b, sample_rate)
            in_style = mode if (idx > 0 and mode in _FOUR_BAND_MODES) else None
            out_style = next_mode if (next_slot is not None and next_mode in _FOUR_BAND_MODES) else None
            shaped = _apply_4band_slot_envelopes(
                pcm,
                b_sub,
                s_start,
                s_end,
                in_style,
                in_ov,
                in_sw_rel,
                out_style,
                out_ov,
                out_sw_rel,
                fout_b,
                sample_rate,
                stage_headroom=0.72 if staging_mode == "open_master" else 0.85,
                in_has_explicit_mid=(s_obj.get("mid_gain_db") is not None),
                out_has_explicit_mid=(s_obj.get("mid_gain_db") is not None),
                envelope_profile=eff_profile,
            )
        else:
            vol = np.full(len(b_sub), 0.72 if staging_mode == "open_master" else 0.85, dtype=np.float64)
            if mode == "sculpt" and in_ov > 0.0:
                fin_b = float(s_obj.get("fade_in_beats", min(in_ov, 16.0)))
                if fin_b > 0.0:
                    in_m = b_sub < (s_start + fin_b)
                    if np.any(in_m):
                        vol[in_m] *= 0.20 + 0.80 * np.clip((b_sub[in_m] - s_start) / fin_b, 0.0, 1.0)
            if eff_profile == "cohesive" and idx > 0 and mode == "chapter_breath" and in_ov <= 0.0:
                in_m = b_sub < (s_start + 0.15)
                if np.any(in_m):
                    vol[in_m] *= np.clip((b_sub[in_m] - s_start) / 0.15, 0.0, 1.0)
            if fout_b > 0.0:
                out_m = b_sub > (s_end - fout_b)
                if np.any(out_m):
                    vol[out_m] *= np.clip((s_end - b_sub[out_m]) / fout_b, 0.0, 1.0)
            if eff_profile == "cohesive" and next_slot is not None and next_mode == "chapter_breath" and out_ov <= 0.0:
                out_m = b_sub > (s_end - 0.15)
                if np.any(out_m):
                    vol[out_m] *= np.clip((s_end - b_sub[out_m]) / 0.15, 0.0, 1.0)
            if next_slot is not None and next_mode in ("hardcut", "stark", "chapter_breath"):
                vol[b_sub >= float(next_slot["arr_start_beat"])] = 0.0
            hpf_vec = np.full(len(b_sub), _DEFAULT_HPF_HZ, dtype=np.float64)
            if mode == "sculpt" and in_sw_rel > 0.0:
                sw_in = float(s_obj.get("swap_arr_beat", s_start + in_sw_rel))
                hpf_vec[b_sub < sw_in] = _HANDOFF_HPF_HZ
            if next_slot is not None and next_mode == "sculpt" and out_ov > 0.0 and out_sw_rel > 0.0:
                sw_out = float(next_slot.get("swap_arr_beat", float(next_slot["arr_start_beat"]) + out_sw_rel))
                hpf_vec[b_sub >= sw_out] = _HANDOFF_HPF_HZ
            shaped = _apply_piecewise_hpf(pcm, hpf_vec, sample_rate) * vol[:, None]

        if idx == 0 and opener_bloom_beats > 0.5:
            bm = b_sub < (s_start + opener_bloom_beats)
            if int(np.sum(bm)) > 64:
                p_bl = np.clip((b_sub[bm] - s_start) / opener_bloom_beats, 0.0, 1.0)
                w_sub = 0.5 - 0.5 * np.cos(np.pi * np.clip((p_bl - 0.35) / 0.65, 0.0, 1.0))
                w_gain = (0.72 + 0.28 * (0.5 - 0.5 * np.cos(np.pi * p_bl))) * np.minimum(1.0, p_bl / 0.03)
                seg_op = shaped[bm].astype(np.float64)
                low_op = sosfiltfilt(butter(3, min(180.0, sample_rate * 0.4), btype="lowpass", fs=sample_rate, output="sos"), seg_op, axis=0)
                hi_op = seg_op - low_op
                shaped[bm] = ((low_op * w_sub[:, None] + hi_op) * w_gain[:, None]).astype(shaped.dtype)

        master[i0:i1] += shaped

        # Automatic outgoing wet clouds: isolator_dub_wash (always) plus cohesive cadence & chapter_breath tails
        if next_slot is not None and next_mode == "isolator_dub_wash" and out_ov > 0.0:
            sw_out_b = float(next_slot.get("swap_arr_beat", float(next_slot["arr_start_beat"]) + out_sw_rel))
            wash_b0 = max(s_start, sw_out_b - min(12.0 if eff_profile == "cohesive" else 16.0, max(4.0, out_ov)))
            wi0 = int(np.searchsorted(b_vec, wash_b0, side="left"))
            wi1 = int(np.searchsorted(b_vec, sw_out_b, side="left"))
            if wi1 > wi0 + 64:
                seg_wash = pcm[max(0, wi0 - i0) : max(0, wi1 - i0)] * (
                    0.72 if staging_mode == "open_master" else 0.85
                )
                if len(seg_wash) > 64:
                    t_span_w = max(0.1, len(seg_wash) / float(sample_rate))
                    local_bpm_w = ((sw_out_b - wash_b0) / t_span_w) * 60.0
                    cym_lvl = float(next_slot.get("dub_wash_cymbal_swell", 0.0))
                    is_amb = eff_profile == "cohesive" and bool(next_slot.get("free_time_unwarped"))
                    wash_wet = render_isolator_dub_wash_tail(
                        seg_wash,
                        local_bpm_w,
                        sample_rate,
                        rev_lvl=0.52 if is_amb else (0.40 if eff_profile == "cohesive" else 0.36),
                        dly_lvl=0.38 if is_amb else (0.34 if eff_profile == "cohesive" else 0.30),
                        feedback=0.64 if is_amb else (0.56 if eff_profile == "cohesive" else 0.54),
                        tail_sec=9.5 if is_amb else (7.2 if eff_profile == "cohesive" else 6.0),
                        cymbal_swell_lvl=cym_lvl,
                    )
                    take = min(len(wash_wet), total_frames - wi0)
                    if take > 0:
                        master[wi0 : wi0 + take] += wash_wet[:take]
                        dub_fx_events.append(
                            {
                                "slot_index": idx + 1,
                                "kind": "isolator_dub_wash",
                                "arr_start_beat": round(wash_b0, 4),
                                "arr_end_beat": round(sw_out_b, 4),
                                "local_bpm": round(local_bpm_w, 3),
                                "delay_ms": round(0.75 * 60000.0 / max(local_bpm_w, 1.0), 3),
                                "cymbal_swell_lvl": cym_lvl,
                            }
                        )
        elif eff_profile == "cohesive" and next_slot is not None and next_mode == "melodic_cadence_handoff" and out_ov >= 4.0:
            sw_out_b = float(next_slot.get("swap_arr_beat", float(next_slot["arr_start_beat"]) + out_sw_rel))
            wash_b0 = max(s_start, sw_out_b - 6.0)
            wi0 = int(np.searchsorted(b_vec, wash_b0, side="left"))
            wi1 = int(np.searchsorted(b_vec, sw_out_b, side="left"))
            if wi1 > wi0 + 64:
                seg_wash = pcm[max(0, wi0 - i0) : max(0, wi1 - i0)] * 0.65
                if len(seg_wash) > 64:
                    local_bpm_w = ((sw_out_b - wash_b0) / max(0.1, len(seg_wash) / float(sample_rate))) * 60.0
                    wash_wet = render_isolator_dub_wash_tail(
                        seg_wash, local_bpm_w, sample_rate, rev_lvl=0.28, dly_lvl=0.22, feedback=0.46, tail_sec=4.2
                    )
                    take = min(len(wash_wet), total_frames - wi0)
                    if take > 0:
                        master[wi0 : wi0 + take] += wash_wet[:take]
                        dub_fx_events.append(
                            {
                                "slot_index": idx + 1,
                                "kind": "cohesive_cadence_tail",
                                "arr_start_beat": round(wash_b0, 4),
                                "arr_end_beat": round(sw_out_b, 4),
                                "local_bpm": round(local_bpm_w, 3),
                            }
                        )
        elif eff_profile == "cohesive" and next_slot is not None and next_mode == "chapter_breath":
            wash_b0 = max(s_start, s_end - 6.0)
            wi0 = int(np.searchsorted(b_vec, wash_b0, side="left"))
            wi1 = i1
            if wi1 > wi0 + 64:
                seg_wash = pcm[max(0, wi0 - i0) : max(0, wi1 - i0)] * 0.78
                if len(seg_wash) > 64:
                    local_bpm_w = ((s_end - wash_b0) / max(0.1, len(seg_wash) / float(sample_rate))) * 60.0
                    wash_wet = render_isolator_dub_wash_tail(
                        seg_wash, local_bpm_w, sample_rate, rev_lvl=0.42, dly_lvl=0.32, feedback=0.56, tail_sec=6.8
                    )
                    take = min(len(wash_wet), total_frames - wi0)
                    if take > 0:
                        master[wi0 : wi0 + take] += wash_wet[:take]
                        dub_fx_events.append(
                            {
                                "slot_index": idx + 1,
                                "kind": "cohesive_chapter_breath_tail",
                                "arr_start_beat": round(wash_b0, 4),
                                "arr_end_beat": round(s_end, 4),
                                "local_bpm": round(local_bpm_w, 3),
                            }
                        )

        # IMP-33: Optional metric modulation 16th-note dotted-rhythm shaker/hat lead-in cue
        mm_cue = s_obj.get("metric_mod_cue")
        if idx > 0 and isinstance(mm_cue, dict):
            cue_beats = float(mm_cue.get("cue_beats", 4.0))
            cue_b0 = max(0.0, s_start - cue_beats)
            ci0 = int(np.searchsorted(b_vec, cue_b0, side="left"))
            ci1 = i0
            if ci1 > ci0 + 32:
                cue_buf = _synth_metric_mod_shaker_cue(
                    (ci1 - ci0) / float(sample_rate),
                    play_bpm,
                    sample_rate,
                    style=str(mm_cue.get("style", "dotted_cadence_16th")),
                    hpf_hz=float(mm_cue.get("hpf_hz", 2400.0)),
                    level=float(mm_cue.get("level", 0.16)),
                )
                master[ci0:ci1] += cue_buf

        # IMP-24: Render local-BPM-synced send FX (reverb_throw / delay_throw) on independent timelines
        rev_spec = s_obj.get("reverb_throw")
        del_spec = s_obj.get("delay_throw")
        if rev_spec or del_spec:
            for rel_b0, rel_b1, rev_lvl, dly_lvl in _group_send_throws(
                rev_spec, del_spec, default_rev_level=0.18, default_dly_level=0.16
            ):
                ab0 = s_start + rel_b0
                ab1 = s_start + rel_b1
                ai0 = int(np.searchsorted(b_vec, ab0, side="left"))
                ai1 = int(np.searchsorted(b_vec, ab1, side="left"))
                if ai1 > ai0 + 64:
                    t_span = max(0.1, (ai1 - ai0) / float(sample_rate))
                    local_bpm = ((ab1 - ab0) / t_span) * 60.0
                    seg_in = shaped[max(0, ai0 - i0) : max(0, ai1 - i0)].copy()
                    if len(seg_in) > 16:
                        w_env = np.linspace(0.0, 1.0, len(seg_in))[:, None]
                        fx_tail = _render_local_dub_accent(seg_in * w_env, local_bpm, sample_rate, rev_lvl, dly_lvl)
                        take = min(len(fx_tail), total_frames - ai0)
                        master[ai0 : ai0 + take] += fx_tail[:take]
                        dub_fx_events.append(
                            {
                                "slot_index": idx + 1,
                                "arr_start_beat": round(ab0, 4),
                                "arr_end_beat": round(ab1, 4),
                                "local_bpm": round(local_bpm, 3),
                                "delay_ms": round(0.75 * 60000.0 / max(local_bpm, 1.0), 3),
                                "rev_level": rev_lvl,
                                "dly_level": dly_lvl,
                            }
                        )

    # Render aux & vocals onto full-set master with full pitch-lock/unwarped, filter, and send-FX parity
    for a_obj in aux_clips:
        a_start = float(a_obj["arr_start_beat"])
        a_end = float(a_obj["arr_end_beat"])
        ai0 = int(np.searchsorted(b_vec, a_start, side="left"))
        ai1 = int(np.searchsorted(b_vec, a_end, side="left"))
        if ai1 <= ai0:
            continue
        b_sub = b_vec[ai0:ai1]
        pcm_a, aux_fx_tails, aux_fx_ev = render_aux_clip_span(
            manifest_dir,
            a_obj,
            b_sub,
            base_bpm,
            tempo_curve,
            sample_rate,
            dsp_profile=dsp_profile,
        )
        master[ai0:ai1] += pcm_a
        for off_f, tail_pcm in aux_fx_tails:
            dst0 = ai0 + off_f
            take = min(len(tail_pcm), total_frames - dst0)
            if take > 0:
                master[dst0 : dst0 + take] += tail_pcm[:take]
        dub_fx_events.extend(aux_fx_ev)

    del b_vec
    gc.collect()

    if staging_mode == "open_master":
        master_stats = _audiophile_open_master(master, sample_rate, target_rms_db=-18.0)
    else:
        ceil = 10.0 ** (-1.50 / 20.0)
        pk = float(np.max(np.abs(master))) if len(master) else 0.0
        if pk > ceil:
            master *= float(ceil / pk)
        flat_m = master.reshape(-1)
        sum_sq_def = 0.0
        for c0 in range(0, flat_m.size, 2_000_000):
            sl_m = flat_m[c0 : c0 + 2_000_000]
            sum_sq_def += float(np.dot(sl_m, sl_m))
        rms_db = 20.0 * math.log10(math.sqrt(sum_sq_def / max(1, flat_m.size) + 1e-24))
        pk_db = 20.0 * math.log10(max(float(np.max(np.abs(master))), 1e-12))
        master_stats = {
            "out_rms_dbfs": round(rms_db, 3),
            "peak_dbfs": round(pk_db, 3),
            "crest_factor_db": round(pk_db - rms_db, 3),
        }

    full_path = out_dir / "full_set_render.wav"
    np.clip(master, -0.999, 0.999, out=master)
    sf.write(str(full_path), master, sample_rate, subtype="PCM_24")
    return {
        "full_set_render_path": str(full_path),
        "full_set_render_sha256": sha256_file(full_path),
        "slot_gains": slot_gains,
        "master_stats": master_stats,
        "dub_fx_events": dub_fx_events,
        "pitch_preserved": pitch_preserved,
        "warping_backend": warping_backend,
    }


def _find_tool(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for candidate in (f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}", f"/usr/bin/{name}"):
        if Path(candidate).is_file():
            return candidate
    return None


def _probe_audio_header(path: Path) -> tuple[int, int, float | None, str]:
    """Return (sample_rate, channels, header_duration_sec, format_name) via soundfile or ffprobe."""
    try:
        info = sf.info(str(path))
        if info.samplerate > 0 and info.channels > 0:
            dur = float(info.frames) / float(info.samplerate) if info.frames > 0 else None
            return int(info.samplerate), int(info.channels), dur, str(info.format or path.suffix.lstrip(".").upper())
    except (AttributeError, OSError, RuntimeError, ValueError):
        info = None
    ffprobe = _find_tool("ffprobe")
    if not ffprobe:
        raise PocketError(f"Cannot read audio header for {path.name} and ffprobe is unavailable")
    proc = subprocess.run(
        [ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise PocketError(f"ffprobe failed on {path.name}: {proc.stderr.strip()[:200]}")
    meta = json.loads(proc.stdout)
    streams = [s for s in (meta.get("streams") or []) if s.get("codec_type") == "audio"]
    if not streams:
        raise PocketError(f"No audio stream found in {path.name}")
    st = streams[0]
    sr = int(st["sample_rate"])
    ch = int(st["channels"])
    dur_raw = meta.get("format", {}).get("duration") or st.get("duration")
    dur = float(dur_raw) if dur_raw is not None else None
    fmt_name = str(st.get("codec_name") or path.suffix.lstrip(".")).upper()
    return sr, ch, dur, fmt_name


def _read_audio_span_f64(path: Path, start_sec: float, duration_sec: float, sr: int, ch: int) -> np.ndarray:
    """Read a stereo/multichannel float64 span [start_sec, start_sec + duration_sec] from audio."""
    start_s = max(0.0, float(start_sec))
    dur_s = max(0.0, float(duration_sec))
    if dur_s <= 0.0:
        return np.zeros((0, ch), dtype=np.float64)
    try:
        with sf.SoundFile(str(path)) as af:
            f0 = min(int(af.frames), round(start_s * af.samplerate))
            n_req = max(0, min(int(af.frames) - f0, round(dur_s * af.samplerate)))
            if n_req <= 0:
                return np.zeros((0, af.channels), dtype=np.float64)
            af.seek(f0)
            return af.read(n_req, dtype="float64", always_2d=True)
    except (OSError, RuntimeError, ValueError):
        af = None
    ffmpeg = _find_tool("ffmpeg")
    if not ffmpeg:
        return np.zeros((0, ch), dtype=np.float64)
    cmd = [
        ffmpeg, "-v", "error",
        "-ss", f"{start_s:.4f}", "-t", f"{dur_s:.4f}",
        "-i", str(path),
        "-f", "f64le", "-ac", str(ch), "-ar", str(sr), "pipe:1",
    ]
    raw = subprocess.run(cmd, capture_output=True, check=False).stdout
    n_frames = len(raw) // (8 * ch)
    if n_frames <= 0:
        return np.zeros((0, ch), dtype=np.float64)
    return np.frombuffer(raw[: n_frames * 8 * ch], dtype="<f8").reshape(n_frames, ch)


def _check_coreaudio_tail(path: Path, dur_s: float, silence_db: float) -> tuple[list[dict], list[str], dict]:
    """Run native macOS CoreAudio AVAudioFile tail-seek read verification."""
    errors: list[dict] = []
    warnings: list[str] = []
    info: dict = {"checked": False}
    if platform.system() != "Darwin":
        info["skipped_reason"] = "non_macos_host"
        return errors, warnings, info
    swift = _find_tool("swift")
    if not swift:
        warnings.append("CoreAudio tail-seek check skipped: swift CLI unavailable")
        info["skipped_reason"] = "swift_unavailable"
        return errors, warnings, info

    probe_times = [t for t in (dur_s - 120.0, dur_s - 60.0, dur_s - 15.0) if t > 2.0]
    if not probe_times:
        probe_times = [max(0.0, dur_s * 0.5)]
    times_swift = ", ".join(f"{t:.3f}" for t in probe_times)
    swift_code = f"""
import Foundation
import AVFoundation

let url = URL(fileURLWithPath: {json.dumps(str(path))})
do {{
    let file = try AVAudioFile(forReading: url)
    let sr = file.processingFormat.sampleRate
    let dur = Double(file.length) / sr
    var results: [[String: Any]] = []
    let cap = AVAudioFrameCount(max(1.0, min(sr * 2.0, Double(file.length))))
    let buf = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: cap)!
    for t in [{times_swift}] {{
        file.framePosition = AVAudioFramePosition(t * sr)
        let rem = max(0, file.length - file.framePosition)
        let toRead = AVAudioFrameCount(min(Int64(cap), rem))
        if toRead > 0 {{
            try file.read(into: buf, frameCount: toRead)
        }} else {{
            buf.frameLength = 0
        }}
        let n = Int(buf.frameLength)
        let chs = Int(file.processingFormat.channelCount)
        var sumSq: Double = 0
        var pk: Double = 0
        if let data = buf.floatChannelData, n > 0 {{
            for c in 0..<chs {{
                let ptr = data[c]
                for i in 0..<n {{
                    let v = Double(ptr[i])
                    sumSq += v * v
                    let a = abs(v)
                    if a > pk {{ pk = a }}
                }}
            }}
        }}
        let rms = (n > 0 && chs > 0) ? sqrt(sumSq / Double(n * chs)) : 0.0
        let rmsDb = 20.0 * log10(max(rms, 1e-12))
        let pkDb = 20.0 * log10(max(pk, 1e-12))
        results.append(["t": t, "frames": n, "rms_db": rmsDb, "peak_db": pkDb])
    }}
    let out: [String: Any] = ["ok": true, "length_frames": file.length, "sr": sr, "dur_s": dur, "probes": results]
    let jsonData = try JSONSerialization.data(withJSONObject: out)
    print(String(data: jsonData, encoding: .utf8)!)
}} catch {{
    let out: [String: Any] = ["ok": false, "error": String(describing: error)]
    let jsonData = try! JSONSerialization.data(withJSONObject: out)
    print(String(data: jsonData, encoding: .utf8)!)
}}
"""
    proc = subprocess.run([swift, "-e", swift_code], capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        warnings.append(f"CoreAudio AVAudioFile check unavailable: {proc.stderr.strip()[:200]}")
        return errors, warnings, info
    try:
        res = json.loads(proc.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError, TypeError) as exc:
        warnings.append(f"CoreAudio AVAudioFile parse error: {exc}")
        return errors, warnings, info
    info = {"checked": True, **res}
    if not res.get("ok"):
        errors.append({"check": "coreaudio_tail_seek", "message": f"AVAudioFile read failed: {res.get('error')}"})
        return errors, warnings, info
    ca_dur = float(res["dur_s"])
    if abs(ca_dur - dur_s) > 2.5:
        errors.append({
            "check": "coreaudio_duration_mismatch",
            "coreaudio_duration_sec": round(ca_dur, 3),
            "decoded_duration_sec": round(dur_s, 3),
            "message": f"CoreAudio duration {ca_dur:.2f}s disagrees with decoded duration {dur_s:.2f}s",
        })
    for pr in res.get("probes", []):
        if int(pr["frames"]) == 0 or float(pr["rms_db"]) <= silence_db:
            errors.append({
                "check": "coreaudio_tail_silent",
                "time_sec": round(float(pr["t"]), 3),
                "frames": int(pr["frames"]),
                "rms_dbfs": round(float(pr["rms_db"]), 2),
                "message": f"CoreAudio tail dead/silent at {float(pr['t']):.2f}s",
            })
    return errors, warnings, info


def verify_render_delivery(
    path: str,
    *,
    max_peak_dbfs: float = -1.0,
    silence_threshold_dbfs: float = -55.0,
    max_interior_silence_sec: float = 2.5,
    max_tail_silence_sec: float = 8.0,
    min_duration_sec: float | None = None,
    max_duration_sec: float | None = None,
    flac_32bit_safe: bool = True,
    coreaudio_tail_seek: bool = False,
    seams_sec: list[float] | None = None,
    max_seam_rms_delta_db: float = 3.0,
    max_seam_click_ratio: float = 1.8,
) -> dict:
    """Verify delivery-grade audio integrity across the entire decoded stream start-to-EOF.

    Checks full-PCM duration vs header, zero NaN/Inf samples, sample peak headroom (including MP3
    MDCT overshoot), 0.25s sub-window interior & tail silence, hottest-10s dynamic headroom,
    32-bit signed 2 GiB FLAC player/OS cliff, optional macOS CoreAudio tail-seek, and optional seams.
    Physical verification never certifies musical quality.
    """
    src = Path(_text(path, "path")).expanduser().resolve()
    if not src.is_file():
        raise PocketError(f"Audio render does not exist: {src}")
    for nm, val in (
        ("max_peak_dbfs", max_peak_dbfs),
        ("silence_threshold_dbfs", silence_threshold_dbfs),
        ("max_interior_silence_sec", max_interior_silence_sec),
        ("max_tail_silence_sec", max_tail_silence_sec),
        ("max_seam_rms_delta_db", max_seam_rms_delta_db),
        ("max_seam_click_ratio", max_seam_click_ratio),
    ):
        if type(val) not in (int, float) or not math.isfinite(val):
            raise PocketError(f"{nm} must be a finite number")
    if max_interior_silence_sec < 0.0 or max_tail_silence_sec < 0.0:
        raise PocketError("max_interior_silence_sec and max_tail_silence_sec must be >= 0")
    if type(flac_32bit_safe) is not bool or type(coreaudio_tail_seek) is not bool:
        raise PocketError("flac_32bit_safe and coreaudio_tail_seek must be booleans")

    file_size = int(src.stat().st_size)
    digest = sha256_file(src)
    sr, ch, header_dur_s, fmt_name = _probe_audio_header(src)

    errors: list[dict] = []
    warnings: list[str] = []

    if flac_32bit_safe and src.suffix.lower() == ".flac":
        if file_size >= _GIB2_BYTES:
            errors.append({
                "check": "flac_32bit_cliff",
                "file_size_bytes": file_size,
                "limit_bytes": _GIB2_BYTES,
                "message": "FLAC exceeds signed 32-bit 2 GiB offset limit (2,147,483,647 bytes); macOS CoreAudio may truncate tail",
            })
        elif file_size >= _SAFE_FLAC_WARN_BYTES:
            warnings.append(
                f"FLAC size ({file_size / (1024 ** 2):.1f} MiB) is within 50 MiB of the 2 GiB 32-bit CoreAudio cliff"
            )

    # Stream entire file in 10s chunks and evaluate 0.25s sub-windows start-to-EOF.
    sub_frames = max(1, round(sr * 0.25))
    chunk_frames = sub_frames * 40  # 10.0 seconds per chunk
    total_frames = 0
    nonfinite_samples = 0
    sum_sq_total = 0.0
    max_abs = 0.0
    hottest_10s_rms_db = -120.0
    sub_rms_db: list[float] = []
    rem = np.zeros((0, ch), dtype=np.float64)

    def _consume_block(block: np.ndarray) -> None:
        nonlocal total_frames, nonfinite_samples, sum_sq_total, max_abs, hottest_10s_rms_db, rem
        if block.size == 0:
            return
        finite_mask = np.isfinite(block)
        if not np.all(finite_mask):
            nonfinite_samples += int(block.size - int(np.sum(finite_mask)))
            block = np.where(finite_mask, block, 0.0)
        total_frames += len(block)
        sum_sq_total += float(np.sum(block * block))
        blk_pk = float(np.max(np.abs(block)))
        max_abs = max(max_abs, blk_pk)
        blk_rms = math.sqrt(float(np.mean(block * block)) + 1e-24)
        blk_db = 20.0 * math.log10(max(blk_rms, 1e-12))
        if len(block) >= sub_frames * 4 and blk_db > hottest_10s_rms_db:
            hottest_10s_rms_db = blk_db
        combined = np.vstack([rem, block]) if len(rem) > 0 else block
        n_subs = len(combined) // sub_frames
        if n_subs > 0:
            reshaped = combined[: n_subs * sub_frames].reshape(n_subs, sub_frames, ch)
            rms_vals = np.sqrt(np.mean(reshaped * reshaped, axis=(1, 2)) + 1e-24)
            sub_rms_db.extend((20.0 * np.log10(np.maximum(rms_vals, 1e-12))).tolist())
            rem = combined[n_subs * sub_frames :]
        else:
            rem = combined

    used_soundfile = False
    try:
        with sf.SoundFile(str(src)) as af:
            used_soundfile = True
            while True:
                blk = af.read(chunk_frames, dtype="float64", always_2d=True)
                if len(blk) == 0:
                    break
                _consume_block(blk)
    except (OSError, RuntimeError, ValueError):
        used_soundfile = False

    if not used_soundfile:
        # Reset all stream accumulators before restarting a complete decode via ffmpeg so any
        # chunks consumed before soundfile raised are never double-counted.
        total_frames = 0
        nonfinite_samples = 0
        sum_sq_total = 0.0
        max_abs = 0.0
        hottest_10s_rms_db = -120.0
        sub_rms_db.clear()
        rem = np.zeros((0, ch), dtype=np.float64)

        ffmpeg = _find_tool("ffmpeg")
        if not ffmpeg:
            raise PocketError(f"Cannot decode {src.name} with soundfile and ffmpeg is unavailable")
        cmd = [ffmpeg, "-v", "error", "-i", str(src), "-f", "f32le", "-ac", str(ch), "-ar", str(sr), "pipe:1"]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        bytes_per_chunk = chunk_frames * ch * 4
        assert proc.stdout is not None
        leftover = b""
        while True:
            raw = proc.stdout.read(bytes_per_chunk)
            if not raw:
                break
            buf = leftover + raw
            n_f = len(buf) // (4 * ch)
            used = n_f * 4 * ch
            leftover = buf[used:]
            if n_f > 0:
                arr = np.frombuffer(buf[:used], dtype="<f4").reshape(n_f, ch).astype(np.float64)
                _consume_block(arr)
        _, stderr_bytes = proc.communicate()
        if proc.returncode != 0:
            raise PocketError(f"ffmpeg decode failed on {src.name}: {stderr_bytes.decode('utf-8', 'replace')[:200]}")

    if len(rem) > 0:
        rms_rem = math.sqrt(float(np.mean(rem * rem)) + 1e-24)
        sub_rms_db.append(20.0 * math.log10(max(rms_rem, 1e-12)))

    decoded_dur_s = total_frames / float(sr) if sr > 0 else 0.0
    if total_frames == 0:
        errors.append({"check": "empty_audio", "message": "Decoded audio contains zero frames"})
    mean_rms = math.sqrt(sum_sq_total / max(float(total_frames * ch), 1.0))
    mean_rms_db = 20.0 * math.log10(max(mean_rms, 1e-12))
    peak_db = 20.0 * math.log10(max(max_abs, 1e-12))
    if hottest_10s_rms_db <= -119.0:
        hottest_10s_rms_db = mean_rms_db

    if nonfinite_samples > 0:
        errors.append({
            "check": "nonfinite_samples",
            "count": nonfinite_samples,
            "message": f"Decoded audio contains {nonfinite_samples} NaN/Inf samples",
        })
    if peak_db > float(max_peak_dbfs) + 1e-6:
        errors.append({
            "check": "peak_ceiling",
            "peak_dbfs": round(peak_db, 3),
            "max_peak_dbfs": float(max_peak_dbfs),
            "message": f"Sample peak {peak_db:.2f} dBFS exceeds ceiling {max_peak_dbfs:.2f} dBFS",
        })
    if header_dur_s is not None and abs(decoded_dur_s - header_dur_s) > 1.0:
        errors.append({
            "check": "truncated_stream",
            "decoded_duration_sec": round(decoded_dur_s, 3),
            "header_duration_sec": round(header_dur_s, 3),
            "message": f"Decoded PCM duration ({decoded_dur_s:.2f}s) disagrees with header ({header_dur_s:.2f}s)",
        })
    if min_duration_sec is not None and decoded_dur_s < float(min_duration_sec):
        errors.append({
            "check": "min_duration",
            "decoded_duration_sec": round(decoded_dur_s, 3),
            "min_duration_sec": float(min_duration_sec),
            "message": f"Duration {decoded_dur_s:.2f}s is below minimum {min_duration_sec:.2f}s",
        })
    if max_duration_sec is not None and decoded_dur_s > float(max_duration_sec):
        errors.append({
            "check": "max_duration",
            "decoded_duration_sec": round(decoded_dur_s, 3),
            "max_duration_sec": float(max_duration_sec),
            "message": f"Duration {decoded_dur_s:.2f}s exceeds maximum {max_duration_sec:.2f}s",
        })

    # Silence run analysis (leading, interior, trailing).
    sub_step = sub_frames / float(sr)
    silent_flags = [db <= float(silence_threshold_dbfs) for db in sub_rms_db]
    leading_silent_subs = 0
    for fl in silent_flags:
        if fl:
            leading_silent_subs += 1
        else:
            break
    tail_silent_subs = 0
    for fl in reversed(silent_flags):
        if fl:
            tail_silent_subs += 1
        else:
            break
    leading_silence_s = round(leading_silent_subs * sub_step, 3)
    tail_silence_s = round(tail_silent_subs * sub_step, 3)

    interior_runs: list[dict] = []
    max_interior_s = 0.0
    start_idx = leading_silent_subs
    end_idx = max(start_idx, len(silent_flags) - tail_silent_subs)
    run_start: int | None = None
    for idx in range(start_idx, end_idx):
        if silent_flags[idx]:
            if run_start is None:
                run_start = idx
        elif run_start is not None:
            run_s = (idx - run_start) * sub_step
            max_interior_s = max(max_interior_s, run_s)
            if run_s > float(max_interior_silence_sec) + 1e-9:
                interior_runs.append({
                    "start_sec": round(run_start * sub_step, 3),
                    "end_sec": round(idx * sub_step, 3),
                    "duration_sec": round(run_s, 3),
                })
            run_start = None
    if run_start is not None:
        run_s = (end_idx - run_start) * sub_step
        max_interior_s = max(max_interior_s, run_s)
        if run_s > float(max_interior_silence_sec) + 1e-9:
            interior_runs.append({
                "start_sec": round(run_start * sub_step, 3),
                "end_sec": round(end_idx * sub_step, 3),
                "duration_sec": round(run_s, 3),
            })

    if interior_runs:
        errors.append({
            "check": "interior_silence",
            "max_interior_silence_sec": round(max_interior_s, 3),
            "threshold_sec": float(max_interior_silence_sec),
            "spans": interior_runs[:10],
            "message": f"Contiguous interior silence ({max_interior_s:.2f}s) exceeds {max_interior_silence_sec:.2f}s",
        })
    if tail_silence_s > float(max_tail_silence_sec) + 1e-9:
        errors.append({
            "check": "tail_silence",
            "tail_silence_sec": tail_silence_s,
            "threshold_sec": float(max_tail_silence_sec),
            "message": f"Trailing dead silence ({tail_silence_s:.2f}s) exceeds {max_tail_silence_sec:.2f}s",
        })

    coreaudio_info: dict = {"checked": False}
    if coreaudio_tail_seek:
        ca_errs, ca_warns, coreaudio_info = _check_coreaudio_tail(src, decoded_dur_s, float(silence_threshold_dbfs))
        errors.extend(ca_errs)
        warnings.extend(ca_warns)

    seam_results: list[dict] = []
    if seams_sec:
        for s_t in seams_sec:
            st = float(s_t)
            seg = _read_audio_span_f64(src, st - 2.0, 4.0, sr, ch)
            if len(seg) < round(3.0 * sr):
                warnings.append(f"Seam at {st:.2f}s could not be read cleanly")
                continue
            mid = len(seg) // 2
            pre = seg[:mid]
            post = seg[mid:]
            rms_pre = 20.0 * math.log10(max(math.sqrt(float(np.mean(pre * pre))), 1e-12))
            rms_post = 20.0 * math.log10(max(math.sqrt(float(np.mean(post * post))), 1e-12))
            rms_delta = abs(rms_post - rms_pre)
            diffs = np.abs(np.diff(seg, axis=0))
            local_win = diffs[max(0, mid - 64) : min(len(diffs), mid + 64)]
            bg_ref = float(np.percentile(diffs, 99.0)) + 1e-9
            click_ratio = float(np.max(local_win)) / bg_ref if local_win.size > 0 else 0.0
            seam_ok = (rms_delta <= float(max_seam_rms_delta_db)) and (click_ratio <= float(max_seam_click_ratio))
            seam_entry = {
                "seam_sec": round(st, 3),
                "rms_pre_dbfs": round(rms_pre, 2),
                "rms_post_dbfs": round(rms_post, 2),
                "rms_delta_db": round(rms_delta, 2),
                "click_ratio": round(click_ratio, 3),
                "passed": seam_ok,
            }
            seam_results.append(seam_entry)
            if not seam_ok:
                errors.append({
                    "check": "seam_artifact",
                    **seam_entry,
                    "message": f"Seam at {st:.2f}s exceeded RMS delta or click ratio threshold",
                })

    return {
        "schema": DELIVERY_VERIFY_SCHEMA,
        "path": str(src),
        "sha256": digest,
        "format": fmt_name,
        "file_size_bytes": file_size,
        "sample_rate": sr,
        "channels": ch,
        "header_duration_sec": round(header_dur_s, 3) if header_dur_s is not None else None,
        "decoded_duration_sec": round(decoded_dur_s, 3),
        "nonfinite_samples": nonfinite_samples,
        "peak_dbfs": round(peak_db, 3),
        "mean_rms_dbfs": round(mean_rms_db, 3),
        "hottest_10s_rms_dbfs": round(hottest_10s_rms_db, 3),
        "leading_silence_sec": leading_silence_s,
        "max_interior_silence_sec": round(max_interior_s, 3),
        "tail_silence_sec": tail_silence_s,
        "interior_silence_spans": interior_runs,
        "coreaudio_tail_seek": coreaudio_info,
        "seam_checks": seam_results,
        "passed": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "read_only": True,
        "verdict_policy": "Delivery verification measures technical audio integrity only; never certifies musical quality.",
    }


def _measure_transition_energy_profile(
    master_path: Path,
    transitions: list[dict],
    base_bpm: float,
    tempo_curve: list | None,
    *,
    hole_threshold_db: float = -6.0,
    bump_threshold_db: float = 4.5,
) -> dict[str, dict]:
    """Scan 2-second sliding RMS inside each transition vs 8s pre/post reference windows on master audio."""
    sr, ch, _, _ = _probe_audio_header(master_path)
    results: dict[str, dict] = {}
    win_s = 2.0
    step_s = 0.25
    ref_pad_s = 8.0

    for tr in transitions:
        tid = tr["transition_id"]
        ov_b0, ov_b1 = tr["overlap_beats"]
        ov_s0 = _beat_to_sec(float(ov_b0), base_bpm, tempo_curve)
        ov_s1 = _beat_to_sec(float(ov_b1), base_bpm, tempo_curve)
        scan_s0 = ov_s0 if ov_s1 - ov_s0 >= 1.5 else max(0.0, float(tr["swap_sec"]) - 2.0)
        scan_s1 = ov_s1 if ov_s1 - ov_s0 >= 1.5 else float(tr["swap_sec"]) + 2.0

        read_s0 = max(0.0, scan_s0 - ref_pad_s)
        read_dur = (scan_s1 + ref_pad_s) - read_s0
        seg = _read_audio_span_f64(master_path, read_s0, read_dur, sr, ch)
        if len(seg) < round(sr * 1.0):
            results[tid] = {
                "pre_rms_dbfs": None,
                "post_rms_dbfs": None,
                "min_overlap_rms_dbfs": None,
                "max_overlap_rms_dbfs": None,
                "energy_dip_db": None,
                "overlap_bump_db": None,
                "energy_hole_flag": False,
                "energy_bump_flag": False,
            }
            continue

        def _slice_rms_db(
            t0: float,
            t1: float,
            *,
            _r0: float = read_s0,
            _seg: np.ndarray = seg,
        ) -> float | None:
            i0 = max(0, round((t0 - _r0) * sr))
            i1 = min(len(_seg), round((t1 - _r0) * sr))
            if i1 - i0 < max(16, round(0.1 * sr)):
                return None
            sl = _seg[i0:i1]
            return 20.0 * math.log10(max(math.sqrt(float(np.mean(sl * sl))), 1e-12))

        pre_db = _slice_rms_db(max(read_s0, scan_s0 - ref_pad_s), scan_s0)
        post_db = _slice_rms_db(scan_s1, scan_s1 + ref_pad_s)
        refs = [v for v in (pre_db, post_db) if v is not None]
        ref_db = float(np.mean(refs)) if refs else -18.0

        win_f = max(32, round(win_s * sr))
        step_f = max(16, round(step_s * sr))
        i_start = max(0, round((scan_s0 - read_s0) * sr))
        i_end = min(len(seg), round((scan_s1 - read_s0) * sr))
        slide_dbs: list[float] = []
        if i_end - i_start >= win_f:
            for pos in range(i_start, i_end - win_f + 1, step_f):
                sl = seg[pos : pos + win_f]
                slide_dbs.append(20.0 * math.log10(max(math.sqrt(float(np.mean(sl * sl))), 1e-12)))
        else:
            whole = _slice_rms_db(scan_s0, scan_s1)
            if whole is not None:
                slide_dbs.append(whole)

        if not slide_dbs:
            min_db = max_db = ref_db
        else:
            min_db = min(slide_dbs)
            max_db = max(slide_dbs)
        dip_db = round(min_db - ref_db, 2)
        bump_db = round(max_db - ref_db, 2)
        results[tid] = {
            "pre_rms_dbfs": round(pre_db, 2) if pre_db is not None else None,
            "post_rms_dbfs": round(post_db, 2) if post_db is not None else None,
            "min_overlap_rms_dbfs": round(min_db, 2),
            "max_overlap_rms_dbfs": round(max_db, 2),
            "energy_dip_db": dip_db,
            "overlap_bump_db": bump_db,
            "energy_hole_flag": bool(dip_db < float(hole_threshold_db)),
            "energy_bump_flag": bool(bump_db > float(bump_threshold_db)),
        }
    return results


def _verify_manifest_integrity(
    m_path: Path,
    manifest: dict,
    *,
    allow_als_mismatch: bool = False,
) -> tuple[bool, str | None]:
    """Verify build_manifest.json.sha256 sidecar and staged media/ALS digests against tampering."""
    sha_sidecar = m_path.parent / "build_manifest.json.sha256"
    if sha_sidecar.is_file():
        expected_digest = sha_sidecar.read_text(encoding="utf-8").strip().split()[0]
        actual_digest = hashlib.sha256(m_path.read_bytes()).hexdigest()
        if actual_digest != expected_digest:
            raise PocketError(
                f"Manifest integrity mismatch on {m_path}: build_manifest.json sha256 tampering detected"
            )
    collected = manifest.get("collected_media") or {}
    for name, entry in collected.items():
        if not isinstance(entry, dict):
            continue
        rel = entry.get("relative_path") or f"Samples/Imported/{name}"
        staged_p = m_path.parent / rel
        if staged_p.is_file():
            exp = entry.get("staged_sha256") or entry.get("sha256")
            if exp and sha256_file(staged_p) != exp:
                raise PocketError(f"Collected media integrity mismatch on {rel}")
    als_sha = manifest.get("als_sha256")
    als_p = Path(manifest["als_path"]) if manifest.get("als_path") else None
    if als_sha and als_p is not None and als_p.is_file():
        actual_als_sha = sha256_file(als_p)
        if actual_als_sha != als_sha:
            if not allow_als_mismatch:
                raise PocketError("ALS file sha256 digest mismatch against build_manifest.json")
            return True, actual_als_sha
    return False, als_sha


def _reconcile_manifest_from_als(
    als_path: Path,
    manifest: dict,
) -> tuple[dict, dict]:
    """Read edited .als arrangement clip bounds and master tempo so reconciled audition plans
    match actual edited clip placement and tempo rather than stale manifest timings."""
    try:
        payload = als_path.read_bytes()
        xml = gzip.decompress(payload) if payload[:2] == b"\x1f\x8b" else payload
        if b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
            raise PocketError("Cannot reconcile edited ALS: XML entity declarations are not supported")
        root = ET.fromstring(xml)
    except (OSError, EOFError, zlib.error, ET.ParseError) as exc:
        raise PocketError(f"Cannot read edited ALS for reconciliation: {exc}") from exc

    song = root.find("LiveSet")
    if root.tag != "Ableton" or song is None:
        raise PocketError("Cannot reconcile edited ALS: expected Ableton LiveSet document")

    audio_tracks = song.findall("Tracks/AudioTrack")
    if len(audio_tracks) < 2:
        raise PocketError("Cannot reconcile edited ALS: expected at least 2 AudioTrack decks")

    deck_clips: dict[str, list[tuple[float, float, str]]] = {"A": [], "B": []}
    for deck_key, tr in (("A", audio_tracks[0]), ("B", audio_tracks[1])):
        clips: list[tuple[float, float, str]] = []
        for clip in tr.findall("./DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events/AudioClip"):
            cs_el = clip.find("CurrentStart")
            ce_el = clip.find("CurrentEnd")
            if cs_el is None or ce_el is None or "Value" not in cs_el.attrib or "Value" not in ce_el.attrib:
                continue
            try:
                cs_v = float(cs_el.attrib["Value"])
                ce_v = float(ce_el.attrib["Value"])
            except ValueError as exc:
                raise PocketError(f"Cannot reconcile edited ALS: non-numeric clip bounds on deck {deck_key}") from exc
            if not (math.isfinite(cs_v) and math.isfinite(ce_v) and ce_v > cs_v):
                raise PocketError(f"Cannot reconcile edited ALS: invalid clip bounds [{cs_v}, {ce_v}] on deck {deck_key}")
            name_el = clip.find("Name")
            cname = name_el.attrib.get("Value", "") if name_el is not None else ""
            clips.append((cs_v, ce_v, cname))
        clips.sort(key=lambda item: (item[0], item[1]))
        deck_clips[deck_key] = clips

    reconciled = copy.deepcopy(manifest)
    slots = reconciled.get("slots") or []
    deck_indices: dict[str, list[int]] = {"A": [], "B": []}
    for idx, slot in enumerate(slots):
        dk = str(slot.get("deck", "A" if idx % 2 == 0 else "B"))
        if dk not in deck_indices:
            raise PocketError(f"Cannot reconcile edited ALS: unsupported deck {dk!r} on slot {idx + 1}")
        deck_indices[dk].append(idx)

    for dk in ("A", "B"):
        if len(deck_clips[dk]) != len(deck_indices[dk]):
            raise PocketError(
                f"Cannot reconcile edited ALS: deck {dk} has {len(deck_clips[dk])} arrangement clips "
                f"but build_manifest.json expects {len(deck_indices[dk])}"
            )

    shifted_slot_count = 0
    for dk in ("A", "B"):
        for slot_idx, (cs_v, ce_v, _) in zip(deck_indices[dk], deck_clips[dk]):
            slot = slots[slot_idx]
            old_s = float(slot["arr_start_beat"])
            old_e = float(slot["arr_end_beat"])
            if abs(cs_v - old_s) > 1e-4 or abs(ce_v - old_e) > 1e-4:
                shifted_slot_count += 1
            slot["arr_start_beat"] = cs_v
            slot["arr_end_beat"] = ce_v

    for idx in range(1, len(slots)):
        prev_s = slots[idx - 1]
        cur_s = slots[idx]
        if float(cur_s["arr_start_beat"]) < float(prev_s["arr_start_beat"]) - 1e-4:
            raise PocketError(
                f"Cannot reconcile edited ALS: slot {idx + 1} start ({cur_s['arr_start_beat']}) precedes "
                f"slot {idx} start ({prev_s['arr_start_beat']}); clip ordering diverged from build_manifest.json"
            )
        ov_start = float(cur_s["arr_start_beat"])
        ov_end = float(prev_s["arr_end_beat"])
        ov_beats = max(0.0, ov_end - ov_start)
        cur_s["overlap_from_prev"] = round(ov_beats, 6)
        mode = cur_s.get("transition_mode", "sculpt")
        if mode in ("hardcut", "stark", "chapter_breath") or ov_beats <= 0.0:
            cur_s["swap_arr_beat"] = ov_start
        else:
            prev_swap_rel = float(cur_s.get("swap_beats", 0.5 * ov_beats))
            if 0.0 < prev_swap_rel < ov_beats:
                cur_s["swap_arr_beat"] = ov_start + prev_swap_rel
            else:
                cur_s["swap_arr_beat"] = 0.5 * (ov_start + ov_end)

    # Reconcile MainTrack/MasterTrack tempo Manual & automation envelope.
    reconciled_bpm = float(reconciled.get("tempo_bpm", 124.0))
    reconciled_curve: list[list[float]] | None = None
    mt = song.find("MainTrack")
    if mt is None:
        mt = song.find("MasterTrack")
    if mt is not None:
        man_el = mt.find("./DeviceChain/Mixer/Tempo/Manual")
        if man_el is not None and "Value" in man_el.attrib:
            try:
                man_v = float(man_el.attrib["Value"])
                if math.isfinite(man_v) and 20.0 <= man_v <= 400.0:
                    reconciled_bpm = man_v
            except ValueError:
                pass
        at_el = mt.find("./DeviceChain/Mixer/Tempo/AutomationTarget")
        if at_el is not None and "Id" in at_el.attrib:
            tid = at_el.attrib["Id"]
            for env in mt.findall(".//AutomationEnvelopes/Envelopes/AutomationEnvelope"):
                pid = env.find("./EnvelopeTarget/PointeeId")
                if pid is not None and pid.attrib.get("Value") == tid:
                    raw_pts: list[tuple[float, float]] = []
                    for fe in env.findall("./Automation/Events/FloatEvent"):
                        if "Time" in fe.attrib and "Value" in fe.attrib:
                            t_v = float(fe.attrib["Time"])
                            b_v = float(fe.attrib["Value"])
                            if math.isfinite(t_v) and math.isfinite(b_v) and 20.0 <= b_v <= 400.0:
                                raw_pts.append((t_v, b_v))
                    raw_pts.sort(key=lambda p: p[0])
                    nonneg = [(t_v, b_v) for t_v, b_v in raw_pts if t_v >= 0.0]
                    neg = [(t_v, b_v) for t_v, b_v in raw_pts if t_v < 0.0]
                    if nonneg:
                        if nonneg[0][0] > 0.0 and neg:
                            nonneg.insert(0, (0.0, neg[-1][1]))
                        reconciled_curve = [[round(t_v, 6), round(b_v, 6)] for t_v, b_v in nonneg]
                    elif neg:
                        reconciled_bpm = neg[-1][1]
                    break

    tempo_changed = abs(reconciled_bpm - float(manifest.get("tempo_bpm", 124.0))) > 1e-4 or (
        reconciled_curve != manifest.get("tempo_curve")
    )
    reconciled["tempo_bpm"] = reconciled_bpm
    reconciled["tempo_curve"] = reconciled_curve
    summary = {
        "clips_reconciled": len(slots),
        "shifted_slot_count": shifted_slot_count,
        "tempo_reconciled": bool(tempo_changed),
        "tempo_bpm": reconciled_bpm,
        "tempo_points_count": len(reconciled_curve) if reconciled_curve else 0,
    }
    return reconciled, summary


def set_audition_plan(
    *,
    build_manifest_path: str,
    output_dir: str,
    pre_roll_beats: float = 8.0,
    post_roll_beats: float = 8.0,
    master_render_path: str | None = None,
    deck_render_paths: dict[str, str] | None = None,
    master_only: bool = False,
    reconcile_als: bool = False,
    render_rough_preview: bool = False,
    render_full_set: bool = False,
    staging_mode: str = "default",
    dsp_profile: str | None = None,
    envelope_profile: str | None = None,
) -> dict:
    """Extract transition audition windows from a set_build_als manifest and emit a handoff batch plan."""
    m_path = Path(_text(build_manifest_path, "build_manifest_path")).expanduser().resolve()
    if not m_path.is_file():
        raise PocketError("build_manifest_path does not exist")
    out_dir = Path(_text(output_dir, "output_dir")).expanduser().resolve()
    if out_dir.exists():
        raise PocketError("set_audition_plan output_dir already exists; choose a fresh directory")
    if type(render_rough_preview) is not bool:
        raise PocketError("render_rough_preview must be a boolean")
    if type(render_full_set) is not bool:
        raise PocketError("render_full_set must be a boolean")
    if type(master_only) is not bool:
        raise PocketError("master_only must be a boolean")
    if type(reconcile_als) is not bool:
        raise PocketError("reconcile_als must be a boolean")
    if staging_mode not in _VALID_STAGING_MODES:
        raise PocketError(f"Unsupported staging_mode {staging_mode!r}; expected one of {_VALID_STAGING_MODES}")
    if dsp_profile is not None and dsp_profile not in _VALID_DSP_PROFILES:
        raise PocketError(f"Unsupported dsp_profile {dsp_profile!r}; expected one of {_VALID_DSP_PROFILES}")
    if envelope_profile is not None and envelope_profile not in _VALID_ENVELOPE_PROFILES:
        raise PocketError(
            f"Unsupported envelope_profile {envelope_profile!r}; expected one of {_VALID_ENVELOPE_PROFILES}"
        )
    if type(pre_roll_beats) not in (int, float) or pre_roll_beats < 0.0:
        raise PocketError("pre_roll_beats must be >= 0")
    if type(post_roll_beats) not in (int, float) or post_roll_beats < 0.0:
        raise PocketError("post_roll_beats must be >= 0")

    manifest = json.loads(m_path.read_text(encoding="utf-8"))
    if manifest.get("schema") != "pocket.set-build/v1":
        raise PocketError("build_manifest_path must be a pocket.set-build/v1 manifest")
    als_reconciled, effective_als_sha = _verify_manifest_integrity(
        m_path, manifest, allow_als_mismatch=reconcile_als
    )
    als_reconcile_summary: dict | None = None
    if als_reconciled:
        als_p_rec = (
            enforce_clasp_read_path(manifest["als_path"], field_name="als_path")
            if manifest.get("als_path")
            else None
        )
        if als_p_rec is None or not als_p_rec.is_file():
            raise PocketError("reconcile_als=True requires an existing als_path in build_manifest.json")
        manifest, als_reconcile_summary = _reconcile_manifest_from_als(als_p_rec, manifest)
    slots = manifest.get("slots") or []
    if len(slots) < 2:
        raise PocketError("set_audition_plan requires at least 2 slots in build_manifest.json")

    base_bpm = float(manifest.get("tempo_bpm", 124.0))
    tempo_curve = manifest.get("tempo_curve")
    aux_clips = manifest.get("aux_clips") or []
    harmonic_transitions = {
        h.get("transition_id"): h for h in (manifest.get("harmonic_transitions") or []) if isinstance(h, dict)
    }

    collected = manifest.get("collected_media") or {}
    sr_candidates = [
        int(entry["sample_rate"])
        for entry in collected.values()
        if (
            isinstance(entry, dict)
            and not isinstance(entry.get("sample_rate"), bool)
            and isinstance(entry.get("sample_rate"), int)
            and entry["sample_rate"] > 0
        )
    ]
    sample_rate = max(sr_candidates) if sr_candidates else 48000

    transitions: list[dict] = []
    for idx in range(len(slots) - 1):
        out_s = slots[idx]
        in_s = slots[idx + 1]
        tid = f"T{idx + 1:02d}"
        mode = in_s.get("transition_mode", "sculpt")
        ov_start = float(in_s["arr_start_beat"])
        ov_end = float(out_s["arr_end_beat"])
        ov_end = max(ov_end, ov_start)
        if mode in ("hardcut", "stark", "chapter_breath"):
            swap_beat = ov_start
        elif "swap_arr_beat" in in_s and float(in_s["swap_arr_beat"]) > ov_start:
            swap_beat = float(in_s["swap_arr_beat"])
        else:
            swap_beat = 0.5 * (ov_start + ov_end)

        win_start_b = max(0.0, ov_start - float(pre_roll_beats))
        win_end_b = ov_end + float(post_roll_beats)

        win_start_s = _beat_to_sec(win_start_b, base_bpm, tempo_curve)
        win_end_s = _beat_to_sec(win_end_b, base_bpm, tempo_curve)
        swap_sec = _beat_to_sec(swap_beat, base_bpm, tempo_curve)

        overlapping_aux = [
            a["label"]
            for a in aux_clips
            if float(a["arr_start_beat"]) < win_end_b and float(a["arr_end_beat"]) > win_start_b
        ]
        transitions.append(
            {
                "transition_id": tid,
                "outgoing_slot_index": out_s["index"],
                "outgoing_deck": out_s["deck"],
                "outgoing_label": out_s["label"],
                "outgoing_groove_profile": out_s.get("groove_profile"),
                "incoming_slot_index": in_s["index"],
                "incoming_deck": in_s["deck"],
                "incoming_label": in_s["label"],
                "incoming_groove_profile": in_s.get("groove_profile"),
                "transition_mode": mode,
                "overlap_beats": [ov_start, ov_end],
                "window_beats": [win_start_b, win_end_b],
                "swap_beat": swap_beat,
                "window_start_sec": round(win_start_s, 4),
                "window_end_sec": round(win_end_s, 4),
                "swap_sec": round(swap_sec, 4),
                "swap_frame": round(swap_sec * sample_rate),
                "overlap_frames": [round(win_start_s * sample_rate), round(win_end_s * sample_rate)],
                "overlapping_aux": overlapping_aux,
                "metric_mod_cue": in_s.get("metric_mod_cue"),
                "metric_mod_cue_rendered": bool(
                    isinstance(in_s.get("metric_mod_cue"), dict)
                    and (render_rough_preview or render_full_set)
                ),
                **({"harmonic_relation": harmonic_transitions[tid]} if tid in harmonic_transitions else {}),
            }
        )

    out_dir.mkdir(parents=True, exist_ok=False)
    handoff_manifest_path: Path | None = None
    bound_master_path: Path | None = None
    bound_master_sha: str | None = None
    dsp_fidelity = "unbound_plan_only"
    eff_clock_id = str(effective_als_sha or manifest.get("als_sha256") or "0000000000000000")[:16]

    if master_only:
        if not master_render_path:
            raise PocketError("master_only=True requires master_render_path")
        if deck_render_paths is not None:
            raise PocketError("master_only=True cannot be combined with deck_render_paths")
        m_file = Path(master_render_path).expanduser().resolve()
        if not m_file.is_file():
            raise PocketError(f"master_render_path does not exist: {m_file}")
        sr_m, _, _, _ = _probe_audio_header(m_file)
        sample_rate = sr_m
        bound_master_path = m_file
        bound_master_sha = sha256_file(m_file)
        dsp_fidelity = "live_exported_master_only"
    elif master_render_path is not None or deck_render_paths is not None:
        if not master_render_path or not isinstance(deck_render_paths, dict) or len(deck_render_paths) < 2:
            raise PocketError("Binding Live renders requires master_render_path and at least 2 deck_render_paths")
        m_file = Path(master_render_path).expanduser().resolve()
        m_asset = identify_audio(m_file)
        sample_rate = m_asset["sample_rate"]
        bound_master_path = m_file
        bound_master_sha = m_asset["sha256"]
        decks_desc = []
        for d_id, d_path_str in sorted(deck_render_paths.items()):
            d_file = Path(d_path_str).expanduser().resolve()
            d_asset = identify_audio(d_file)
            decks_desc.append(
                {
                    "id": str(d_id),
                    "clock_id": eff_clock_id,
                    "rendition": manifest.get("branch_name", "main"),
                    "origin_frame": 0,
                    "path": str(d_file),
                    "sha256": d_asset["sha256"],
                }
            )
        cues = [
            {
                "id": tr["transition_id"],
                "frame": round(tr["swap_sec"] * sample_rate),
                "producer": "pocket.set-audition/v1",
                "label": f"{tr['transition_id']}: {tr['outgoing_label']} -> {tr['incoming_label']}",
                "expected_low_before": tr["outgoing_deck"],
                "expected_low_after": tr["incoming_deck"],
                "overlap_bounds": [
                    round(tr["window_start_sec"] * sample_rate),
                    round(tr["window_end_sec"] * sample_rate),
                ],
            }
            for tr in transitions
        ]
        handoff_doc = {
            "schema": HANDOFF_MANIFEST_SCHEMA,
            "clock_id": eff_clock_id,
            "rendition": manifest.get("branch_name", "main"),
            "alignment_producer": "pocket.set-audition/v1",
            "sample_rate": sample_rate,
            "deck_gain_basis": "common_print_gain",
            "master": {
                "id": "master",
                "clock_id": eff_clock_id,
                "rendition": manifest.get("branch_name", "main"),
                "origin_frame": 0,
                "path": str(m_file),
                "sha256": m_asset["sha256"],
            },
            "decks": decks_desc,
            "cues": cues,
        }
        handoff_manifest_path = out_dir / "handoff_batch_manifest.json"
        handoff_manifest_path.write_text(json.dumps(handoff_doc, indent=2, sort_keys=True), encoding="utf-8")
        dsp_fidelity = "live_exported_prints"
    elif render_rough_preview:
        m_file, d_files, cues = _render_rough_preview_prints(
            manifest,
            m_path.parent,
            transitions,
            out_dir / "rough_preview",
            sample_rate,
            dsp_profile=dsp_profile,
            envelope_profile=envelope_profile,
        )
        handoff_doc = {
            "schema": HANDOFF_MANIFEST_SCHEMA,
            "clock_id": eff_clock_id,
            "rendition": f"{manifest.get('branch_name', 'main')}_rough_preview",
            "alignment_producer": "pocket.set-audition/v1",
            "sample_rate": sample_rate,
            "deck_gain_basis": "common_print_gain",
            "master": {
                "id": "master",
                "clock_id": eff_clock_id,
                "rendition": f"{manifest.get('branch_name', 'main')}_rough_preview",
                "origin_frame": 0,
                "path": str(m_file),
                "sha256": sha256_file(m_file),
            },
            "decks": [
                {
                    "id": d_id,
                    "clock_id": eff_clock_id,
                    "rendition": f"{manifest.get('branch_name', 'main')}_rough_preview",
                    "origin_frame": 0,
                    "path": str(d_p),
                    "sha256": sha256_file(d_p),
                }
                for d_id, d_p in sorted(d_files.items())
            ],
            "cues": cues,
        }
        handoff_manifest_path = out_dir / "handoff_batch_manifest.json"
        handoff_manifest_path.write_text(json.dumps(handoff_doc, indent=2, sort_keys=True), encoding="utf-8")
        dsp_fidelity = f"offline_dsp_{dsp_profile}" if dsp_profile is not None else "preview_only_not_live_dsp"

    full_set_info: dict = {}
    if render_full_set:
        full_set_info = _render_full_set_print(
            manifest,
            m_path.parent,
            out_dir,
            sample_rate,
            staging_mode=staging_mode,
            dsp_profile=dsp_profile,
            envelope_profile=envelope_profile,
        )
        if full_set_info.get("pitch_preserved"):
            dsp_fidelity = "offline_dsp_librubberband_v1"
        elif dsp_profile is not None:
            dsp_fidelity = f"offline_dsp_{dsp_profile}"

    eff_env_profile = str(envelope_profile or manifest.get("envelope_profile") or "strict")
    plan = {
        "schema": PLAN_SCHEMA,
        "build_manifest_path": str(m_path),
        "project_name": manifest.get("project_name"),
        "branch_name": manifest.get("branch_name"),
        "als_sha256": effective_als_sha or manifest.get("als_sha256"),
        **(
            {
                "als_reconciled": True,
                "original_als_sha256": manifest.get("als_sha256"),
                **({"als_reconcile_summary": als_reconcile_summary} if als_reconcile_summary is not None else {}),
            }
            if als_reconciled
            else {}
        ),
        "tempo_bpm": base_bpm,
        "tempo_curve": tempo_curve,
        "sample_rate": sample_rate,
        "master_only": master_only,
        **({"master_render_path": str(bound_master_path), "master_render_sha256": bound_master_sha} if bound_master_path else {}),
        "dsp_fidelity": dsp_fidelity,
        "dsp_profile": dsp_profile,
        "staging_mode": staging_mode,
        "envelope_profile": eff_env_profile,
        "pre_roll_beats": float(pre_roll_beats),
        "post_roll_beats": float(post_roll_beats),
        "transition_count": len(transitions),
        "handoff_batch_manifest_path": str(handoff_manifest_path) if handoff_manifest_path else None,
        "sequencing_warnings": manifest.get("sequencing_warnings") or [],
        "tempo_fold_warnings": manifest.get("tempo_fold_warnings") or [],
        "transitions": transitions,
        **full_set_info,
    }
    plan_path = out_dir / "audition_plan.json"
    plan_bytes = json.dumps(plan, indent=2, sort_keys=True).encode("utf-8")
    plan_path.write_bytes(plan_bytes)
    plan["audition_plan_path"] = str(plan_path)
    plan["audition_plan_sha256"] = hashlib.sha256(plan_bytes).hexdigest()
    return plan


def _summarize_review_cues(
    batch_report: dict,
    plan: dict,
    energy_profiles: dict[str, dict] | None = None,
) -> list[dict]:
    plan_by_id = {t["transition_id"]: t for t in plan.get("transitions", [])}
    e_map = energy_profiles or {}
    out = []
    for cue_rep in batch_report.get("cues", []):
        cid = cue_rep["cue"]["id"]
        so = cue_rep.get("sustained_overlap") or {}
        pairs = so.get("kick_flam_pairs") or []
        flam_count = sum(int(p.get("flam_kicks", 0)) for p in pairs)
        med_lags = [p["median_lag_ms"] for p in pairs if p.get("median_lag_ms") is not None]
        vm = so.get("vocal_lead_masking") or {}
        tr_meta = plan_by_id.get(cid, {})
        ep = e_map.get(cid)
        out.append(
            {
                "transition_id": cid,
                "outgoing_label": tr_meta.get("outgoing_label"),
                "incoming_label": tr_meta.get("incoming_label"),
                "transition_mode": tr_meta.get("transition_mode"),
                "outgoing_groove_profile": tr_meta.get("outgoing_groove_profile"),
                "incoming_groove_profile": tr_meta.get("incoming_groove_profile"),
                "flam_detected": bool(so.get("flam_detected", False)),
                "flam_kick_count": flam_count,
                "kick_median_lag_ms": round(float(max(med_lags)), 3) if med_lags else None,
                "sub_kick_collision_fraction": so.get("sub_kick_collision_fraction"),
                "low_mid_buildup_fraction": so.get("low_mid_buildup_fraction"),
                "hi_hat_clash_fraction": so.get("hi_hat_clash_fraction"),
                "vocal_masking_fraction": vm.get("masking_fraction"),
                "low_ownership_before": cue_rep["low_ownership"]["before"]["comparison"],
                "low_ownership_after": cue_rep["low_ownership"]["after"]["comparison"],
                "harmonic_relation": tr_meta.get("harmonic_relation"),
                **(
                    {
                        "energy_dip_db": ep["energy_dip_db"],
                        "overlap_bump_db": ep["overlap_bump_db"],
                        "energy_hole_flag": ep["energy_hole_flag"],
                        "energy_bump_flag": ep["energy_bump_flag"],
                    }
                    if ep is not None
                    else {}
                ),
                # D3 human listening verdict is strictly separated from physical metrics.
                "human_verdict": None,
            }
        )
    return out


def set_audition_review(
    *,
    audition_plan_path: str,
    output_dir: str,
    compare_audition_plan_path: str | None = None,
    bands_profile: str = "four_band",
    flam_threshold_ms: float = 12.0,
) -> dict:
    """Run single-hash multi-cue physical auditioning on an audition_plan.json (plus optional branch diff)."""
    if bands_profile not in _VALID_BAND_PROFILES:
        raise PocketError(f"bands_profile must be one of {_VALID_BAND_PROFILES}")
    if type(flam_threshold_ms) not in (int, float) or not math.isfinite(flam_threshold_ms) or flam_threshold_ms <= 0:
        raise PocketError("flam_threshold_ms must be a positive finite number")
    plan_p = Path(_text(audition_plan_path, "audition_plan_path")).expanduser().resolve()
    if not plan_p.is_file():
        raise PocketError("audition_plan_path does not exist")
    out_dir = Path(_text(output_dir, "output_dir")).expanduser().resolve()
    if out_dir.exists():
        raise PocketError("set_audition_review output_dir already exists; choose a fresh directory")

    plan = json.loads(plan_p.read_text(encoding="utf-8"))
    if plan.get("schema") != PLAN_SCHEMA:
        raise PocketError("audition_plan_path must be a pocket.set-audition-plan/v1 document")

    base_bpm = float(plan.get("tempo_bpm", 124.0))
    tempo_curve = plan.get("tempo_curve")
    is_master_only = bool(plan.get("master_only"))
    hm_path = plan.get("handoff_batch_manifest_path")

    if is_master_only:
        m_path_str = plan.get("master_render_path") or plan.get("full_set_render_path")
        m_path_obj = (
            enforce_clasp_read_path(m_path_str, field_name="master_render_path")
            if isinstance(m_path_str, str) and m_path_str.strip()
            else None
        )
        if m_path_obj is None or not m_path_obj.is_file():
            raise PocketError("master_only audition_plan has no readable master_render_path")
        expected_master_sha = plan.get("master_render_sha256") or plan.get("full_set_render_sha256")
        if not expected_master_sha:
            raise PocketError("master_only audition_plan is missing master_render_sha256 binding")
        actual_master_sha = sha256_file(m_path_obj)
        if actual_master_sha != expected_master_sha:
            raise PocketError(
                f"Master render sha256 mismatch on {m_path_obj.name}: expected {expected_master_sha[:12]}, "
                f"got {actual_master_sha[:12]}; re-run set_audition_plan to bind the new render bytes"
            )
        energy_profiles = _measure_transition_energy_profile(
            m_path_obj, plan.get("transitions") or [], base_bpm, tempo_curve
        )
        delivery = verify_render_delivery(str(m_path_obj))
        cue_cards = []
        for tr in plan.get("transitions") or []:
            tid = tr["transition_id"]
            ep = energy_profiles.get(tid, {})
            cue_cards.append(
                {
                    "transition_id": tid,
                    "outgoing_label": tr.get("outgoing_label"),
                    "incoming_label": tr.get("incoming_label"),
                    "transition_mode": tr.get("transition_mode"),
                    "outgoing_groove_profile": tr.get("outgoing_groove_profile"),
                    "incoming_groove_profile": tr.get("incoming_groove_profile"),
                    "harmonic_relation": tr.get("harmonic_relation"),
                    "energy_dip_db": ep.get("energy_dip_db"),
                    "overlap_bump_db": ep.get("overlap_bump_db"),
                    "energy_hole_flag": bool(ep.get("energy_hole_flag", False)),
                    "energy_bump_flag": bool(ep.get("energy_bump_flag", False)),
                    "pre_rms_dbfs": ep.get("pre_rms_dbfs"),
                    "post_rms_dbfs": ep.get("post_rms_dbfs"),
                    "human_verdict": None,
                }
            )
        dips = [c["energy_dip_db"] for c in cue_cards if c["energy_dip_db"] is not None]
        bumps = [c["overlap_bump_db"] for c in cue_cards if c["overlap_bump_db"] is not None]
        out_dir.mkdir(parents=True, exist_ok=False)
        review = {
            "schema": REVIEW_SCHEMA,
            "audition_plan_path": str(plan_p),
            "project_name": plan.get("project_name"),
            "branch_name": plan.get("branch_name"),
            "als_sha256": plan.get("als_sha256"),
            "dsp_fidelity": plan.get("dsp_fidelity"),
            "master_only": True,
            "bands_profile": bands_profile,
            "flam_threshold_ms": flam_threshold_ms,
            "hashed_files_count": 1,
            "sequencing_warnings": plan.get("sequencing_warnings") or [],
            "tempo_fold_warnings": plan.get("tempo_fold_warnings") or [],
            "delivery_verification": delivery,
            "summary": {
                "transition_count": len(cue_cards),
                "energy_hole_count": sum(1 for c in cue_cards if c["energy_hole_flag"]),
                "energy_bump_count": sum(1 for c in cue_cards if c["energy_bump_flag"]),
                "worst_energy_dip_db": min(dips) if dips else None,
                "worst_overlap_bump_db": max(bumps) if bumps else None,
                "delivery_passed": delivery["passed"],
                "human_verdicts_recorded": 0,
            },
            "transitions": cue_cards,
            "verdict_policy": (
                "Physical master-only transition energy & delivery diagnostics never certify musical quality; "
                "record attributed D3 human listening verdicts (keep/drop/tweak) separately after auditioning."
            ),
        }
        (out_dir / "audition_review.json").write_text(json.dumps(review, indent=2, sort_keys=True), encoding="utf-8")
        return review

    hm_p = (
        enforce_clasp_read_path(hm_path, field_name="handoff_batch_manifest_path")
        if isinstance(hm_path, str) and hm_path.strip()
        else None
    )
    if hm_p is None or not hm_p.is_file():
        raise PocketError("audition_plan has no bound renders or rough preview; pass renders or render_rough_preview=True")

    batch = aural_handoff_batch(
        manifest_path=str(hm_p),
        bands_profile=bands_profile,
        flam_threshold_ms=flam_threshold_ms,
    )
    timeline_master = plan.get("master_render_path") or plan.get("full_set_render_path")
    energy_profiles: dict[str, dict] | None = None
    if isinstance(timeline_master, str) and timeline_master.strip():
        tm_p = enforce_clasp_read_path(timeline_master, field_name="master_render_path")
        if tm_p.is_file():
            energy_profiles = _measure_transition_energy_profile(
                tm_p, plan.get("transitions") or [], base_bpm, tempo_curve
            )
    cue_cards = _summarize_review_cues(batch, plan, energy_profiles=energy_profiles)

    out_dir.mkdir(parents=True, exist_ok=False)
    branch_diff = None
    if compare_audition_plan_path is not None:
        cmp_p = Path(_text(compare_audition_plan_path, "compare_audition_plan_path")).expanduser().resolve()
        if not cmp_p.is_file():
            raise PocketError("compare_audition_plan_path does not exist")
        cmp_plan = json.loads(cmp_p.read_text(encoding="utf-8"))
        cmp_hm = cmp_plan.get("handoff_batch_manifest_path")
        cmp_hm_p = (
            enforce_clasp_read_path(cmp_hm, field_name="handoff_batch_manifest_path")
            if isinstance(cmp_hm, str) and cmp_hm.strip()
            else None
        )
        if cmp_hm_p is None or not cmp_hm_p.is_file():
            raise PocketError("compare_audition_plan_path has no bound handoff_batch_manifest_path")
        cmp_batch = aural_handoff_batch(
            manifest_path=str(cmp_hm_p),
            bands_profile=bands_profile,
            flam_threshold_ms=flam_threshold_ms,
        )
        cmp_cards = {c["transition_id"]: c for c in _summarize_review_cues(cmp_batch, cmp_plan)}
        diffs = []
        resolved_flams = []
        new_flams = []
        for card in cue_cards:
            tid = card["transition_id"]
            other = cmp_cards.get(tid)
            if other is None:
                continue
            delta_flams = card["flam_kick_count"] - other["flam_kick_count"]
            if other["flam_detected"] and not card["flam_detected"]:
                resolved_flams.append(tid)
            elif not other["flam_detected"] and card["flam_detected"]:
                new_flams.append(tid)
            diffs.append(
                {
                    "transition_id": tid,
                    "candidate_flam_detected": card["flam_detected"],
                    "baseline_flam_detected": other["flam_detected"],
                    "delta_flam_kick_count": delta_flams,
                    "candidate_kick_median_lag_ms": card["kick_median_lag_ms"],
                    "baseline_kick_median_lag_ms": other["kick_median_lag_ms"],
                }
            )
        branch_diff = {
            "candidate_branch": plan.get("branch_name"),
            "baseline_branch": cmp_plan.get("branch_name"),
            "resolved_flams": resolved_flams,
            "new_flams": new_flams,
            "transitions": diffs,
        }
        (out_dir / "branch_diff.json").write_text(json.dumps(branch_diff, indent=2, sort_keys=True), encoding="utf-8")

    energy_summary: dict = {}
    if energy_profiles is not None:
        dips = [c["energy_dip_db"] for c in cue_cards if c.get("energy_dip_db") is not None]
        bumps = [c["overlap_bump_db"] for c in cue_cards if c.get("overlap_bump_db") is not None]
        energy_summary = {
            "energy_hole_count": sum(1 for c in cue_cards if c.get("energy_hole_flag")),
            "energy_bump_count": sum(1 for c in cue_cards if c.get("energy_bump_flag")),
            "worst_energy_dip_db": min(dips) if dips else None,
            "worst_overlap_bump_db": max(bumps) if bumps else None,
        }

    review = {
        "schema": REVIEW_SCHEMA,
        "audition_plan_path": str(plan_p),
        "project_name": plan.get("project_name"),
        "branch_name": plan.get("branch_name"),
        "als_sha256": plan.get("als_sha256"),
        "dsp_fidelity": plan.get("dsp_fidelity"),
        "bands_profile": bands_profile,
        "flam_threshold_ms": flam_threshold_ms,
        "hashed_files_count": batch["hashed_files_count"],
        "sequencing_warnings": plan.get("sequencing_warnings") or [],
        "tempo_fold_warnings": plan.get("tempo_fold_warnings") or [],
        "summary": {
            **batch["summary"],
            **energy_summary,
            "human_verdicts_recorded": 0,
        },
        "transitions": cue_cards,
        **({"branch_diff": branch_diff} if branch_diff is not None else {}),
        "verdict_policy": (
            "Physical handoff diagnostics never certify musical quality; record attributed D3 "
            "human listening verdicts (keep/drop/tweak) separately after auditioning."
        ),
    }
    (out_dir / "audition_review.json").write_text(json.dumps(review, indent=2, sort_keys=True), encoding="utf-8")
    return review


def _measure_bar_band_profile(
    audio_path: Path,
    start_sec: float,
    native_bpm: float,
    n_bars: int,
) -> list[dict]:
    """Measure per-bar (4-beat) ALL, SUB (<=120 Hz), and HI (>=5 kHz) RMS dBFS."""
    if n_bars <= 0:
        return []
    bsec = 60.0 / float(native_bpm)
    bar_s = 4.0 * bsec
    total_s = n_bars * bar_s
    with sf.SoundFile(str(audio_path)) as af:
        sr = int(af.samplerate)
        pad_s = 0.25
        t0 = max(0.0, start_sec - pad_s)
        t1 = min(float(af.frames) / float(sr), start_sec + total_s + pad_s)
        f0 = round(t0 * sr)
        f1 = round(t1 * sr)
        if f1 - f0 < max(128, round(0.25 * sr)):
            return []
        af.seek(f0)
        pcm = af.read(f1 - f0, dtype="float64", always_2d=True)
    mono = np.mean(pcm, axis=1)
    nyq = 0.5 * sr
    sub_cut = min(120.0, nyq * 0.4)
    sos_sub = butter(4, sub_cut, btype="lowpass", fs=sr, output="sos")
    sub = sosfiltfilt(sos_sub, mono) if len(mono) > 32 else mono
    hi_cut = min(5000.0, nyq * 0.80)
    if hi_cut >= 1500.0 and hi_cut < nyq * 0.95 and len(mono) > 32:
        sos_hi = butter(4, hi_cut, btype="highpass", fs=sr, output="sos")
        hi = sosfiltfilt(sos_hi, mono)
    else:
        hi = np.zeros_like(mono)

    def _rms(arr: np.ndarray) -> float:
        if len(arr) == 0:
            return -120.0
        return 20.0 * math.log10(max(math.sqrt(float(np.mean(arr * arr))), 1e-12))

    rows: list[dict] = []
    for bi in range(n_bars):
        bt = start_sec + bi * bar_s
        a = round((bt - t0) * sr)
        b = round((bt + bar_s - t0) * sr)
        if a < 0 or b > len(mono) or b <= a:
            continue
        rows.append({
            "bar": bi,
            "beat_offset": round(bi * 4.0, 3),
            "source_sec": round(bt, 4),
            "all_dbfs": round(_rms(mono[a:b]), 2),
            "sub_dbfs": round(_rms(sub[a:b]), 2),
            "hi_dbfs": round(_rms(hi[a:b]), 2),
        })
    return rows


def audit_transition_structure(
    slots: list[dict],
    *,
    scan_intro_bars: int = 10,
    drop_all_step_db: float = 5.0,
    drop_sub_step_db: float = 10.0,
    drop_min_all_dbfs: float = -22.0,
    outgoing_surge_db: float = 3.5,
    upper_hi_min_dbfs: float = -34.0,
    upper_hi_max_diff_db: float = 9.0,
    default_bpm: float = 124.0,
) -> dict:
    """Read-only structural and spectral-clash preflight across consecutive transition boundaries.

    Inspects per-bar (4-beat) ALL / SUB (<=120 Hz) / HI (>=5 kHz) energy directly from source
    recordings to flag three recurring DJ/arrangement traps before rendering:
      1. ``delayed_incoming_drop``: incoming track enters 1..N bars before a dramatic downbeat drop
         (surfaces exact bar/beat offset and source_sec so the builder can land on or align to it),
      2. ``outgoing_late_surge``: outgoing track surges back up late in an overlap while incoming
         is still quiet,
      3. ``upper_register_competition``: both tracks carry active >5 kHz percussion simultaneously
         across the overlap window.

    Strictly read-only and evidence-only; never mutates slot timing, overlap, or audio.
    """
    if not isinstance(slots, list) or len(slots) < 2:
        raise PocketError("audit_transition_structure requires a list of at least 2 slot dicts")
    if isinstance(scan_intro_bars, bool) or not isinstance(scan_intro_bars, int) or scan_intro_bars < 2:
        raise PocketError("scan_intro_bars must be an integer >= 2")
    if not (math.isfinite(drop_all_step_db) and drop_all_step_db > 0):
        raise PocketError("drop_all_step_db must be > 0")
    if not (math.isfinite(drop_sub_step_db) and drop_sub_step_db > 0):
        raise PocketError("drop_sub_step_db must be > 0")
    if not (math.isfinite(outgoing_surge_db) and outgoing_surge_db > 0):
        raise PocketError("outgoing_surge_db must be > 0")
    if not (math.isfinite(default_bpm) and 20.0 <= default_bpm <= 400.0):
        raise PocketError("default_bpm must be between 20 and 400")

    transitions: list[dict] = []
    for idx in range(len(slots) - 1):
        sa = slots[idx]
        sb = slots[idx + 1]
        if not isinstance(sa, dict) or not isinstance(sb, dict):
            raise PocketError("Each slot entry must be a dict")
        pa = Path(str(sa.get("source_path") or "")).expanduser().resolve()
        pb = Path(str(sb.get("source_path") or "")).expanduser().resolve()
        if not pa.is_file():
            raise PocketError(f"slot[{idx}].source_path not found: {pa}")
        if not pb.is_file():
            raise PocketError(f"slot[{idx + 1}].source_path not found: {pb}")

        bpm_a = float(sa.get("native_bpm") or default_bpm)
        bpm_b = float(sb.get("native_bpm") or default_bpm)
        dur_a_b = float(sa.get("duration_beats") or 32.0)
        dur_b_raw = sb.get("duration_beats")
        dur_b_b = float(dur_b_raw) if dur_b_raw is not None else 0.0
        ss_a = float(sa.get("source_start_sec", 0.0) or 0.0)
        ss_b = float(sb.get("source_start_sec", 0.0) or 0.0)
        ov_b = float(sb.get("overlap_from_prev", 0.0) or 0.0)

        # Bound intro scan to incoming slot's selected duration so unplayed events beyond
        # duration_beats are never flagged as delayed drops; measure full overlap coverage
        # independently of scan_intro_bars so long overlaps (e.g. 64b) are never truncated.
        dur_b_bars = max(1, math.floor(dur_b_b / 4.0 + 1e-6)) if dur_b_b > 0.0 else None
        intro_bars_n = min(scan_intro_bars, dur_b_bars) if dur_b_bars is not None else scan_intro_bars
        ov_bars = max(0, round(ov_b / 4.0))
        ov_in_bars_n = min(ov_bars, dur_b_bars) if (dur_b_bars is not None and ov_bars > 0) else ov_bars
        total_in_bars_n = max(intro_bars_n, ov_in_bars_n)
        all_in_bars = _measure_bar_band_profile(pb, ss_b, bpm_b, total_in_bars_n)
        in_bars = all_in_bars[:intro_bars_n]
        in_ov_bars = all_in_bars[:ov_in_bars_n] if ov_in_bars_n > 0 else []

        out_ov_bars: list[dict] = []
        if ov_bars > 0:
            out_start_s = ss_a + max(0.0, dur_a_b - ov_bars * 4.0) * (60.0 / bpm_a)
            out_ov_bars = _measure_bar_band_profile(pa, out_start_s, bpm_a, ov_bars)

        # 1. Delayed incoming dramatic drop detection (bars 1..intro_bars_n-1 within selected slot).
        delayed_drop: dict | None = None
        if len(in_bars) >= 2:
            best_score = 0.0
            for k in range(1, len(in_bars)):
                prev_all = in_bars[k - 1]["all_dbfs"]
                prev_sub = in_bars[k - 1]["sub_dbfs"]
                cur_all = in_bars[k]["all_dbfs"]
                cur_sub = in_bars[k]["sub_dbfs"]
                d_all = cur_all - prev_all
                d_sub = cur_sub - prev_sub
                if cur_all >= drop_min_all_dbfs and (d_all >= drop_all_step_db or d_sub >= drop_sub_step_db):
                    score = max(d_all, 0.5 * d_sub)
                    if score > best_score:
                        best_score = score
                        delayed_drop = {
                            "drop_bar_offset": k,
                            "drop_beats_offset": round(k * 4.0, 3),
                            "drop_source_sec": in_bars[k]["source_sec"],
                            "all_step_db": round(d_all, 2),
                            "sub_step_db": round(d_sub, 2),
                            "bar_all_dbfs": cur_all,
                            "bar_sub_dbfs": cur_sub,
                        }

        # 2. Outgoing late-overlap energy surge detection (uses full incoming overlap profile).
        outgoing_late_surge_flag = False
        outgoing_surge_delta_db = 0.0
        if len(out_ov_bars) >= 4:
            half = len(out_ov_bars) // 2
            early_out = float(np.mean([r["all_dbfs"] for r in out_ov_bars[:half]]))
            late_peak_out = max(r["all_dbfs"] for r in out_ov_bars[half:])
            outgoing_surge_delta_db = round(late_peak_out - early_out, 2)
            in_ov_slice = in_ov_bars[: len(out_ov_bars)]
            in_mean = float(np.mean([r["all_dbfs"] for r in in_ov_slice])) if in_ov_slice else -120.0
            if outgoing_surge_delta_db >= outgoing_surge_db and (late_peak_out - in_mean) >= 2.0:
                outgoing_late_surge_flag = True

        # 3. Simultaneous upper-register (>5 kHz) hat/cymbal competition across the full overlap.
        upper_comp_flag = False
        out_hi_med: float | None = None
        in_hi_med: float | None = None
        if ov_bars > 0 and out_ov_bars and in_ov_bars:
            n_cmp = min(len(out_ov_bars), len(in_ov_bars))
            out_hi_med = round(float(np.median([r["hi_dbfs"] for r in out_ov_bars[:n_cmp]])), 2)
            in_hi_med = round(float(np.median([r["hi_dbfs"] for r in in_ov_bars[:n_cmp]])), 2)
            if (
                min(out_hi_med, in_hi_med) >= upper_hi_min_dbfs
                and abs(out_hi_med - in_hi_med) <= upper_hi_max_diff_db
            ):
                upper_comp_flag = True

        transitions.append({
            "transition_id": f"T{idx + 1:02d}",
            "outgoing_index": idx,
            "incoming_index": idx + 1,
            "outgoing_label": sa.get("label") or pa.name,
            "incoming_label": sb.get("label") or pb.name,
            "overlap_beats": ov_b,
            "delayed_incoming_drop_flag": delayed_drop is not None,
            "delayed_incoming_drop": delayed_drop,
            "outgoing_late_surge_flag": outgoing_late_surge_flag,
            "outgoing_surge_delta_db": outgoing_surge_delta_db,
            "upper_register_competition_flag": upper_comp_flag,
            "outgoing_overlap_hi_dbfs": out_hi_med,
            "incoming_overlap_hi_dbfs": in_hi_med,
            "incoming_intro_bars": in_bars,
            "outgoing_overlap_bars": out_ov_bars,
        })

    return {
        "schema": TRANSITION_STRUCTURE_SCHEMA,
        "transition_count": len(transitions),
        "delayed_incoming_drop_count": sum(1 for t in transitions if t["delayed_incoming_drop_flag"]),
        "outgoing_late_surge_count": sum(1 for t in transitions if t["outgoing_late_surge_flag"]),
        "upper_register_competition_count": sum(1 for t in transitions if t["upper_register_competition_flag"]),
        "transitions": transitions,
        "automatic_edit_authorized": False,
        "read_only": True,
        "verdict_policy": (
            "Structural and spectral-clash transition preflight reports measured source energy only; "
            "never authorizes automatic cue, overlap, or EQ edits."
        ),
    }


PERCEPTUAL_SLOT_LOUDNESS_SCHEMA = "pocket.perceptual-slot-loudness/v1"


def measure_perceptual_slot_loudness(
    *,
    slots: list[dict],
    target_k_loudness_db: float = -23.5,
    max_sub_over_k_body_db: float = 5.5,
) -> dict:
    """Measure ITU-R BS.1770-inspired K-weighted + stationary-bed perceptual loudness and sub-to-mid balance.

    Prevents unweighted broadband sub-RMS calibration from over-boosting sub-light or chamber/breakbeat
    recordings by +5..+9 dB in the midrange (and dragging up vinyl/room noise floors) while burying
    sub-heavy recordings. Read-only measurement; never modifies audio or slot specs automatically.
    """
    if not isinstance(slots, list) or not slots:
        raise PocketError("slots must be a non-empty list of slot specifications")
    if isinstance(target_k_loudness_db, bool) or not isinstance(target_k_loudness_db, (int, float)) or not math.isfinite(target_k_loudness_db):
        raise PocketError("target_k_loudness_db must be a finite number")
    if isinstance(max_sub_over_k_body_db, bool) or not isinstance(max_sub_over_k_body_db, (int, float)) or not math.isfinite(max_sub_over_k_body_db):
        raise PocketError("max_sub_over_k_body_db must be a finite number")

    reports: list[dict] = []
    for idx, sl in enumerate(slots):
        if not isinstance(sl, dict):
            raise PocketError(f"slots[{idx}] must be a dict containing source_path")
        raw_sp = sl.get("source_path")
        if not isinstance(raw_sp, (str, Path)) or not str(raw_sp).strip():
            raise PocketError(f"slots[{idx}] must specify a non-empty string source_path")
        src_p = Path(raw_sp).expanduser().resolve()
        if not src_p.is_file():
            raise PocketError(f"slots[{idx}] source_path does not exist: {src_p}")
        try:
            inf = sf.info(str(src_p))
        except (OSError, RuntimeError) as exc:
            raise PocketError(f"slots[{idx}] unreadable audio source {src_p.name}: {exc}") from exc
        sr, total_frames = int(inf.samplerate), int(inf.frames)
        if sr < 8000 or total_frames < 256:
            raise PocketError(f"slots[{idx}] audio source too short or sample rate < 8000 Hz: {src_p.name}")

        raw_nbpm = sl.get("native_bpm")
        if raw_nbpm is None:
            nbpm = 128.0
        elif (
            isinstance(raw_nbpm, bool)
            or not isinstance(raw_nbpm, (int, float))
            or not math.isfinite(raw_nbpm)
            or float(raw_nbpm) <= 0.0
        ):
            raise PocketError(f"slots[{idx}] native_bpm must be a finite number > 0")
        else:
            nbpm = float(raw_nbpm)
        spb = 60.0 / nbpm

        raw_st = sl.get("source_start_sec")
        if raw_st is None:
            st_sec = 0.0
        elif (
            isinstance(raw_st, bool)
            or not isinstance(raw_st, (int, float))
            or not math.isfinite(raw_st)
            or float(raw_st) < 0.0
        ):
            raise PocketError(f"slots[{idx}] source_start_sec must be a finite number >= 0")
        else:
            st_sec = float(raw_st)

        raw_dur_b = sl.get("duration_beats")
        if raw_dur_b is None:
            dur_b = 64.0
        elif (
            isinstance(raw_dur_b, bool)
            or not isinstance(raw_dur_b, (int, float))
            or not math.isfinite(raw_dur_b)
            or float(raw_dur_b) <= 0.0
        ):
            raise PocketError(f"slots[{idx}] duration_beats must be a finite number > 0")
        else:
            dur_b = float(raw_dur_b)

        total_sec = total_frames / float(sr)
        start_frame = round(st_sec * sr)
        if st_sec >= total_sec or (total_frames - start_frame) < 128:
            raise PocketError(
                f"slots[{idx}] source_start_sec ({st_sec:.3f}s) is out of range for {src_p.name} ({total_sec:.3f}s)"
            )

        # Sample the active solo body when long enough; fall back to full available cue span on shorter fixtures.
        avail_b = max(0.0, (total_sec - st_sec) / spb)
        eff_dur_b = min(dur_b, avail_b)
        pad_b = 16.0 if eff_dur_b >= 64.0 else 0.0
        span_b = max(min(16.0, eff_dur_b), eff_dur_b - 2.0 * pad_b)
        t0 = st_sec + pad_b * spb
        t1 = min(total_sec, t0 + span_b * spb)
        f0 = max(start_frame, min(total_frames - 128, round(t0 * sr)))
        f1 = max(f0 + 128, min(total_frames, round(t1 * sr)))
        try:
            seg, _ = sf.read(str(src_p), start=f0, stop=f1, dtype="float64", always_2d=True)
        except (OSError, RuntimeError) as exc:
            raise PocketError(f"slots[{idx}] failed decoding audio span from {src_p.name}: {exc}") from exc
        mono = 0.5 * (seg[:, 0] + seg[:, 1]) if seg.shape[1] > 1 else seg[:, 0]
        if len(mono) < 128:
            raise PocketError(f"slots[{idx}] decoded body span has < 128 frames: {src_p.name}")

        broadband_rms_db = 20.0 * math.log10(math.sqrt(float(np.mean(mono ** 2)) + 1e-18))
        sos_sub = butter(2, min(110.0, sr * 0.20), btype="lowpass", fs=sr, output="sos")
        sos_pres = butter(2, min(1700.0, sr * 0.42), btype="highpass", fs=sr, output="sos")
        sub = sosfiltfilt(sos_sub, mono)
        body = mono - sub
        pres = sosfiltfilt(sos_pres, body)
        mid = body - pres

        e_sub = float(np.mean(sub ** 2)) + 1e-18
        e_mid = float(np.mean(mid ** 2)) + 1e-18
        e_pres = float(np.mean(pres ** 2)) + 1e-18
        e_k_body = e_mid + 1.58 * e_pres
        k_pow = 0.22 * e_sub + e_k_body
        k_raw_db = 10.0 * math.log10(max(k_pow, 1e-18))

        win = max(1, round(0.030 * sr))
        nw = len(body) // win
        bg_p15_db = k_raw_db - 15.0
        bed_penalty_db = 0.0
        if nw >= 10:
            f_pow = np.mean(body[: nw * win].reshape(nw, win) ** 2, axis=1) + 1e-18
            bg_p15_db = 10.0 * math.log10(float(np.percentile(f_pow, 15)))
            bg_rel_db = bg_p15_db - k_raw_db
            if bg_rel_db > -10.0:
                bed_penalty_db = min(2.0, 0.35 * (bg_rel_db + 10.0))
        k_perceptual_db = k_raw_db + bed_penalty_db
        sub_over_k_db = 10.0 * math.log10(e_sub / max(e_k_body, 1e-18))
        suggested_sub_shelf_db = (
            max(-6.5, round(float(max_sub_over_k_body_db) - sub_over_k_db, 2))
            if sub_over_k_db > float(max_sub_over_k_body_db)
            else 0.0
        )

        art_minus_mud_db = 0.0
        if sr > 3000:
            sos_mud = butter(2, [200.0, min(380.0, sr * 0.40)], btype="bandpass", fs=sr, output="sos")
            sos_art = butter(2, [min(1200.0, sr * 0.35), min(4500.0, sr * 0.43)], btype="bandpass", fs=sr, output="sos")
            e_mud = float(np.mean(sosfiltfilt(sos_mud, mono) ** 2)) + 1e-18
            e_art = float(np.mean(sosfiltfilt(sos_art, mono) ** 2)) + 1e-18
            art_minus_mud_db = 10.0 * math.log10(e_art / e_mud)

        suggested_gain_db = max(-9.0, min(9.0, float(target_k_loudness_db) - k_perceptual_db))
        reports.append({
            "slot_index": idx,
            "label": sl.get("label") or src_p.name,
            "source_path": str(src_p),
            "measured_span_sec": [round(t0, 4), round(t1, 4)],
            "broadband_rms_dbfs": round(broadband_rms_db, 3),
            "k_raw_dbfs": round(k_raw_db, 3),
            "stationary_bed_p15_dbfs": round(bg_p15_db, 3),
            "stationary_bed_penalty_db": round(bed_penalty_db, 3),
            "k_perceptual_dbfs": round(k_perceptual_db, 3),
            "sub_over_k_body_db": round(sub_over_k_db, 3),
            "articulation_minus_mud_db": round(art_minus_mud_db, 3),
            "excess_sub_flag": bool(sub_over_k_db > float(max_sub_over_k_body_db)),
            "suggested_sub_shelf_db": suggested_sub_shelf_db,
            "suggested_gain_db": round(suggested_gain_db, 3),
        })

    k_vals = [r["k_perceptual_dbfs"] for r in reports]
    return {
        "schema": PERCEPTUAL_SLOT_LOUDNESS_SCHEMA,
        "slot_count": len(reports),
        "target_k_loudness_db": float(target_k_loudness_db),
        "max_sub_over_k_body_db": float(max_sub_over_k_body_db),
        "uncalibrated_k_spread_db": round(max(k_vals) - min(k_vals), 3) if k_vals else 0.0,
        "excess_sub_slot_count": sum(1 for r in reports if r["excess_sub_flag"]),
        "slots": reports,
        "automatic_edit_authorized": False,
        "read_only": True,
    }


COMPLEX_EXECUTION_AUDIT_SCHEMA = "pocket.complex-set-execution-audit/v1"


def _clip_rel_beat_to_source_sec(clip: dict, rel_beat: float) -> float:
    if clip.get("unwarped") or clip.get("free_time_unwarped") or clip.get("loop_coordinate_unit") == "seconds":
        nbpm = float(clip.get("native_bpm") or 120.0)
        return float(clip.get("source_start_sec") or 0.0) + rel_beat * 60.0 / max(nbpm, 1.0)
    wms = clip.get("warp_markers")
    lsb = float(clip.get("loop_start_beat") or 0.0)
    eff_rel = max(0.0, float(rel_beat))
    if clip.get("loop_on"):
        leb = float(clip.get("loop_end_beat") or 0.0)
        if leb > lsb + 1e-6:
            span = leb - lsb
            rem = eff_rel % span
            eff_rel = span if (eff_rel > 0.0 and rem <= 1e-6) else rem
    if wms and len(wms) >= 2:
        secs = np.array([float(m[0]) for m in wms], dtype=np.float64)
        beats = np.array([float(m[1]) for m in wms], dtype=np.float64)
        b_q = lsb + eff_rel
        if b_q < beats[0]:
            sl0 = (secs[1] - secs[0]) / max(beats[1] - beats[0], 1e-9)
            return max(0.0, float(secs[0] + (b_q - beats[0]) * sl0))
        if b_q > beats[-1]:
            sl1 = (secs[-1] - secs[-2]) / max(beats[-1] - beats[-2], 1e-9)
            return max(0.0, float(secs[-1] + (b_q - beats[-1]) * sl1))
        return max(0.0, float(np.interp(b_q, beats, secs)))
    nbpm = float(clip.get("native_bpm") or 120.0)
    return float(clip.get("source_start_sec") or 0.0) + eff_rel * 60.0 / max(nbpm, 1.0)


def _resolve_manifest_clip_audio(build_dir: Path, clip: dict) -> Path:
    build_root = build_dir.resolve()
    cf = clip.get("collected_file")
    if isinstance(cf, str) and cf.strip():
        if os.path.isabs(cf):
            raise PocketError(
                f"Manifest collected_file must be relative to build directory: {cf!r}",
                code="invalid_arguments",
            )
        cand_cf = enforce_clasp_read_path(build_root / cf, field_name="collected_file")
        if not cand_cf.is_relative_to(build_root):
            raise PocketError(
                f"Manifest collected_file escapes build directory: {cf!r}",
                code="invalid_arguments",
            )
        if cand_cf.is_file():
            return cand_cf
    sp = clip.get("source_path")
    if isinstance(sp, str) and sp.strip():
        sp_raw = Path(sp).expanduser()
        sp_cand = enforce_clasp_read_path(
            sp_raw if sp_raw.is_absolute() else (build_root / sp_raw),
            field_name="source_path",
        )
        if sp_cand.is_file():
            return sp_cand
    raise PocketError(
        f"Could not resolve clip audio file for {clip.get('label', cf or sp)!r}",
        code="io_error",
    )


def audit_complex_set_execution(
    *,
    build_manifest_path: str,
    rendered_wav_path: str | None = None,
    overlap_slice_beats: float = 8.0,
    aux_slice_sec: float = 5.0,
    speed_lurch_threshold_pct: float = 4.0,
) -> dict:
    """Audit multi-slice overlap chroma, 3rd/4th-deck slice consonance, swap hypermeter, and deck speed lurches.

    Catches mid-overlap harmonic clashes that single-vector overlap averages mask, verifies every
    aux/vocals weave against all concurrently active spine decks (including cross-transition bridges),
    and detects unintended playback speed lurches across metric-modulation tempo portals.
    """
    from .aural_harmony import assess_chroma_dissonance, compute_audio_span_chroma

    if isinstance(overlap_slice_beats, bool) or not isinstance(overlap_slice_beats, (int, float)) or not math.isfinite(overlap_slice_beats) or overlap_slice_beats <= 0:
        raise PocketError("overlap_slice_beats must be > 0", code="invalid_arguments")
    if isinstance(aux_slice_sec, bool) or not isinstance(aux_slice_sec, (int, float)) or not math.isfinite(aux_slice_sec) or aux_slice_sec <= 0:
        raise PocketError("aux_slice_sec must be > 0", code="invalid_arguments")
    if isinstance(speed_lurch_threshold_pct, bool) or not isinstance(speed_lurch_threshold_pct, (int, float)) or not math.isfinite(speed_lurch_threshold_pct) or speed_lurch_threshold_pct <= 0:
        raise PocketError("speed_lurch_threshold_pct must be > 0", code="invalid_arguments")

    manifest_p = enforce_clasp_read_path(
        Path(_text(build_manifest_path, "build_manifest_path")).expanduser(),
        field_name="build_manifest_path",
    )
    if not manifest_p.is_file():
        raise PocketError(f"build_manifest_path does not exist: {manifest_p}", code="io_error")
    bm = json.loads(manifest_p.read_text(encoding="utf-8"))
    if not isinstance(bm, dict):
        raise PocketError("build_manifest_path must contain a JSON object", code="invalid_arguments")
    build_dir = manifest_p.parent
    slots = bm.get("slots") or []
    if not isinstance(slots, list) or not slots:
        raise PocketError("build_manifest.json contains no slots", code="invalid_arguments")
    aux_clips = bm.get("aux_clips") or []
    if not isinstance(aux_clips, list):
        raise PocketError("build_manifest.json aux_clips must be a list", code="invalid_arguments")
    base_bpm = float(bm.get("tempo_bpm") or 128.0)
    raw_tc = bm.get("tempo_curve")
    if raw_tc is not None and not isinstance(raw_tc, list):
        raise PocketError("build_manifest.json tempo_curve must be a list when present", code="invalid_arguments")
    tempo_curve = [_parse_tempo_curve_point(p) for p in raw_tc] if raw_tc else [(0.0, base_bpm)]

    sub_band: np.ndarray | None = None
    sr_render = 0
    dur_render_s = 0.0
    resolved_render_p: Path | None = None
    if rendered_wav_path is not None:
        resolved_render_p = enforce_clasp_read_path(
            Path(_text(rendered_wav_path, "rendered_wav_path")).expanduser(),
            field_name="rendered_wav_path",
        )
        if not resolved_render_p.is_file():
            raise PocketError(f"rendered_wav_path does not exist: {resolved_render_p}", code="io_error")
        pcm, sr_render = sf.read(str(resolved_render_p), dtype="float64", always_2d=True)
        mono = np.mean(pcm, axis=1)
        dur_render_s = len(mono) / float(sr_render)
        if sr_render > 400 and len(mono) > 64:
            hi_c = min(120.0, sr_render * 0.40)
            sub_band = sosfiltfilt(butter(3, [38.0, hi_c], btype="bandpass", fs=sr_render, output="sos"), mono)

    hard_flags: list[str] = []
    advisory_flags: list[str] = []
    tr_reports: list[dict] = []

    # Axis A & C: Multi-slice overlap chroma dissonance + swap hypermeter
    for idx in range(len(slots) - 1):
        sa, sb = slots[idx], slots[idx + 1]
        ov_st = float(sb["arr_start_beat"])
        ov_en = float(sa["arr_end_beat"])
        ov_b = max(0.0, ov_en - ov_st)
        sw_local = float(sb.get("swap_beats", ov_b * 0.5))
        sw_arr = ov_st + sw_local
        pa = _resolve_manifest_clip_audio(build_dir, sa)
        pb = _resolve_manifest_clip_audio(build_dir, sb)
        da_dur = float(sf.info(str(pa)).duration)
        db_dur = float(sf.info(str(pb)).duration)

        slice_clashes = 0
        worst_diat = 1.0
        worst_exc = -1.0
        if ov_b > 0.0:
            a0 = _clip_rel_beat_to_source_sec(sa, ov_st - float(sa["arr_start_beat"]))
            a1 = _clip_rel_beat_to_source_sec(sa, ov_en - float(sa["arr_start_beat"]))
            b0 = _clip_rel_beat_to_source_sec(sb, 0.0)
            b1 = _clip_rel_beat_to_source_sec(sb, ov_b)
            if (a1 - a0) >= 0.8 and (b1 - b0) >= 0.8 and a0 < da_dur - 0.5 and b0 < db_dur - 0.5:
                ca = compute_audio_span_chroma(str(pa), a0, min(a1, da_dur))
                cb = compute_audio_span_chroma(str(pb), b0, min(b1, db_dur))
                dfull = assess_chroma_dissonance(ca["pitch_class_profile"], cb["pitch_class_profile"])
                if dfull["acoustic_clash"]:
                    slice_clashes += 1
                worst_diat = min(worst_diat, float(dfull["shared_diatonic_fit"]))
                worst_exc = max(worst_exc, float(dfull["excess_roughness"]))

            step_b = float(overlap_slice_beats)
            k_b = 0.0
            while k_b + step_b <= ov_b + 0.01:
                sa0 = _clip_rel_beat_to_source_sec(sa, (ov_st + k_b) - float(sa["arr_start_beat"]))
                sa1 = _clip_rel_beat_to_source_sec(sa, (ov_st + k_b + step_b) - float(sa["arr_start_beat"]))
                sb0 = _clip_rel_beat_to_source_sec(sb, k_b)
                sb1 = _clip_rel_beat_to_source_sec(sb, k_b + step_b)
                if (sa1 - sa0) >= 0.8 and (sb1 - sb0) >= 0.8 and sa0 < da_dur - 0.5 and sb0 < db_dur - 0.5:
                    csa = compute_audio_span_chroma(str(pa), sa0, min(sa1, da_dur))
                    csb = compute_audio_span_chroma(str(pb), sb0, min(sb1, db_dur))
                    ds = assess_chroma_dissonance(csa["pitch_class_profile"], csb["pitch_class_profile"])
                    if ds["acoustic_clash"]:
                        slice_clashes += 1
                    worst_diat = min(worst_diat, float(ds["shared_diatonic_fit"]))
                    worst_exc = max(worst_exc, float(ds["excess_roughness"]))
                k_b += step_b

        flags: list[str] = []
        if slice_clashes > 0:
            flags.append(f"SLICE_CLASHES={slice_clashes}")
            hard_flags.append(f"T{idx + 1:02d}: SLICE_CLASHES={slice_clashes}")
        if ov_b >= 16.0 and (sw_arr % 16.0) > 1e-3 and abs((sw_arr % 16.0) - 16.0) > 1e-3:
            flags.append(f"SWAP_OFF16={sw_arr % 16.0:.2f}")
            advisory_flags.append(f"T{idx + 1:02d}: SWAP_OFF16={sw_arr % 16.0:.2f}")

        sub_pre_db = None
        sub_post_db = None
        if sub_band is not None and sr_render > 0:
            t_sw = _beat_to_sec(sw_arr, base_bpm, tempo_curve)
            t_pre = _beat_to_sec(max(0.0, sw_arr - 16.0), base_bpm, tempo_curve)
            t_post = _beat_to_sec(sw_arr + 16.0, base_bpm, tempo_curve)
            s_pre = sub_band[max(0, round(t_pre * sr_render)) : min(len(sub_band), round(t_sw * sr_render))]
            s_post = sub_band[max(0, round(t_sw * sr_render)) : min(len(sub_band), round(min(dur_render_s, t_post) * sr_render))]
            if len(s_pre) > 0:
                sub_pre_db = round(20.0 * math.log10(max(float(np.sqrt(np.mean(s_pre ** 2))), 1e-12)), 2)
            if len(s_post) > 0:
                sub_post_db = round(20.0 * math.log10(max(float(np.sqrt(np.mean(s_post ** 2))), 1e-12)), 2)
                if sub_post_db < -31.0 and (idx + 1) < (len(slots) - 1):
                    flags.append(f"WEAK_POST_SWAP_SUB={sub_post_db:.1f}dB")
                    advisory_flags.append(f"T{idx + 1:02d}: WEAK_POST_SWAP_SUB={sub_post_db:.1f}dB")

        tr_reports.append({
            "transition": f"T{idx + 1:02d}",
            "ov_beats": ov_b,
            "swap_arr_beat": sw_arr,
            "slice_clashes": slice_clashes,
            "min_diatonic_fit": round(worst_diat, 4),
            "max_excess_roughness": round(worst_exc, 4),
            "sub_pre_db": sub_pre_db,
            "sub_post_db": sub_post_db,
            "flags": flags,
        })

    # Axis B: 3rd/4th-deck aux_clips slice-by-slice consonance & cross-transition bridge coverage
    seam_beats = [float(slots[i]["arr_start_beat"]) for i in range(1, len(slots))]
    bridge_count = 0
    aux_reports: list[dict] = []
    for ai, ax in enumerate(aux_clips, start=1):
        ast = float(ax["arr_start_beat"])
        aen = float(ax["arr_end_beat"]) if ax.get("arr_end_beat") is not None else (ast + float(ax.get("duration_beats") or 0.0))
        adur_b = max(0.0, aen - ast)
        t_ast = _beat_to_sec(ast, base_bpm, tempo_curve)
        t_aen = _beat_to_sec(aen, base_bpm, tempo_curve)
        adur_s = max(0.5, t_aen - t_ast)
        ap_wav = _resolve_manifest_clip_audio(build_dir, ax)
        ax_dur = float(sf.info(str(ap_wav)).duration)
        ax_st_s = float(ax.get("source_start_sec") or 0.0)

        bridged_seams = [i + 1 for i, sb_b in enumerate(seam_beats) if (ast <= sb_b - 8.0 and aen >= sb_b + 8.0)]
        if bridged_seams:
            bridge_count += 1

        n_slices = max(1, math.floor(adur_s / float(aux_slice_sec)))
        ax_clashes = 0
        min_ax_diat = 1.0
        for si in range(n_slices):
            w_t0 = t_ast + si * float(aux_slice_sec)
            w_t1 = min(t_aen, w_t0 + float(aux_slice_sec)) if n_slices > 1 else t_aen
            if (w_t1 - w_t0) < 0.8:
                continue
            if ax.get("unwarped"):
                as0 = ax_st_s + (w_t0 - t_ast)
                as1 = ax_st_s + (w_t1 - t_ast)
            else:
                frac0 = (w_t0 - t_ast) / adur_s
                frac1 = (w_t1 - t_ast) / adur_s
                as0 = _clip_rel_beat_to_source_sec(ax, frac0 * adur_b)
                as1 = _clip_rel_beat_to_source_sec(ax, frac1 * adur_b)
            if as0 >= ax_dur - 0.8 or (as1 - as0) < 0.8:
                continue
            c_ax = compute_audio_span_chroma(str(ap_wav), as0, min(ax_dur, as1))
            if not c_ax["tonal_salient"]:
                continue
            b_mid = ast + ((0.5 * (w_t0 + w_t1) - t_ast) / adur_s) * adur_b
            for sl in slots:
                sst, sen = float(sl["arr_start_beat"]), float(sl["arr_end_beat"])
                if sst <= b_mid <= sen:
                    sp_wav = _resolve_manifest_clip_audio(build_dir, sl)
                    sp_dur = float(sf.info(str(sp_wav)).duration)
                    hs0 = _clip_rel_beat_to_source_sec(sl, max(0.0, b_mid - 4.0 - sst))
                    hs1 = _clip_rel_beat_to_source_sec(sl, min(sen - sst, b_mid + 4.0 - sst))
                    if (hs1 - hs0) >= 0.8 and hs0 < sp_dur - 0.5:
                        c_host = compute_audio_span_chroma(str(sp_wav), hs0, min(sp_dur, hs1))
                        d_ax = assess_chroma_dissonance(c_host["pitch_class_profile"], c_ax["pitch_class_profile"])
                        min_ax_diat = min(min_ax_diat, float(d_ax["shared_diatonic_fit"]))
                        if d_ax["acoustic_clash"]:
                            ax_clashes += 1

        ax_flags: list[str] = []
        if ax_clashes > 0:
            ax_flags.append(f"AUX_SLICE_CLASHES={ax_clashes}")
            hard_flags.append(f"AX{ai:02d} {ax.get('label', ai)}: AUX_SLICE_CLASHES={ax_clashes}")
        aux_reports.append({
            "index": ai,
            "label": ax.get("label", f"aux_{ai}"),
            "bridges_transitions": bridged_seams,
            "n_slices": n_slices,
            "min_diatonic_fit": round(min_ax_diat, 4),
            "slice_clashes": ax_clashes,
            "flags": ax_flags,
        })

    # Axis D: Deck playback speed continuity across metric modulations
    thresh_frac = float(speed_lurch_threshold_pct) / 100.0
    speed_lurches = 0
    slot_speed_reports: list[dict] = []
    for idx, sl in enumerate(slots, start=1):
        sst, sen = float(sl["arr_start_beat"]), float(sl["arr_end_beat"])
        ratios: list[float] = []
        b = sst
        while b + 4.0 <= sen + 0.01:
            t0 = _beat_to_sec(b, base_bpm, tempo_curve)
            t1 = _beat_to_sec(b + 4.0, base_bpm, tempo_curve)
            s0 = _clip_rel_beat_to_source_sec(sl, b - sst)
            s1 = _clip_rel_beat_to_source_sec(sl, (b + 4.0) - sst)
            if (t1 - t0) > 1e-5:
                ratios.append((s1 - s0) / (t1 - t0))
            b += 4.0
        max_step = 0.0
        if len(ratios) >= 2:
            max_step = max(
                abs(ratios[k + 1] - ratios[k]) / max(ratios[k], 1e-6)
                for k in range(len(ratios) - 1)
            )
        lurch = bool(max_step > thresh_frac)
        if lurch:
            speed_lurches += 1
            hard_flags.append(f"S{idx:02d} {sl.get('label', idx)}: DECK_SPEED_LURCH={max_step * 100.0:.2f}%")
        slot_speed_reports.append({
            "slot_index": idx,
            "label": sl.get("label", f"slot_{idx}"),
            "min_speed_ratio": round(min(ratios), 5) if ratios else 1.0,
            "max_speed_ratio": round(max(ratios), 5) if ratios else 1.0,
            "max_4b_step_pct": round(max_step * 100.0, 4),
            "speed_lurch_flag": lurch,
        })

    return {
        "schema": COMPLEX_EXECUTION_AUDIT_SCHEMA,
        "build_manifest_path": str(manifest_p),
        "rendered_wav_path": str(resolved_render_p) if resolved_render_p is not None else None,
        "hard_flags": hard_flags,
        "advisory_flags": advisory_flags,
        "transition_clash_count": sum(1 for t in tr_reports if t["slice_clashes"] > 0),
        "aux_clash_count": sum(1 for a in aux_reports if a["slice_clashes"] > 0),
        "cross_transition_bridge_count": bridge_count,
        "speed_lurch_count": speed_lurches,
        "transitions": tr_reports,
        "aux_clips": aux_reports,
        "slot_speeds": slot_speed_reports,
        "automatic_edit_authorized": False,
        "read_only": True,
    }
