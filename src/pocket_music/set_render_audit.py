# SPDX-License-Identifier: AGPL-3.0-only
"""5-Axis post-render DJ set audit (half-beats, beat-1 parity, phrasing, weaves, levels).

Inspects a rendered DJ set (``full_set_render.wav``) together with its
``build_manifest.json``, ``audition_plan.json``, and staged clip audio.
Measurements and proposed trims remain strictly separate from listening verdicts
and never mutate audio or project files.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfiltfilt

from .errors import PocketError

SCHEMA = "pocket.set-render-audit/v1"
VALID_RHYTHM_PROFILES = ("four_on_floor", "dnb_twostep", "broken_beat", "halftime_beat3", "auto", "ambient_coda")


def _tc_pt(p: Any) -> tuple[float, float]:
    if isinstance(p, dict):
        return (float(p["beat"]), float(p["bpm"]))
    return (float(p[0]), float(p[1]))


def _make_tempo_helpers(bm: dict[str, Any]):
    tempo_curve = bm.get("tempo_curve") or []
    tc_pts = (
        sorted([_tc_pt(p) for p in tempo_curve], key=lambda x: x[0])
        if tempo_curve
        else [(0.0, float(bm.get("tempo_bpm", 122.0)))]
    )

    def beat_to_sec(b: float) -> float:
        if not tc_pts:
            return b * 60.0 / 122.0
        if b <= tc_pts[0][0]:
            return b * 60.0 / tc_pts[0][1]
        t = tc_pts[0][0] * 60.0 / tc_pts[0][1]
        for i in range(len(tc_pts) - 1):
            b0, r0 = tc_pts[i]
            b1, r1 = tc_pts[i + 1]
            if b <= b1:
                db = b - b0
                if abs(r1 - r0) < 1e-6 or b1 <= b0:
                    t += db * 60.0 / r0
                else:
                    rmid = r0 + (r1 - r0) * (db / (b1 - b0))
                    t += 60.0 * (b1 - b0) / (r1 - r0) * math.log(rmid / r0)
                return t
            if abs(r1 - r0) < 1e-6 or b1 <= b0:
                t += (b1 - b0) * 60.0 / r0
            else:
                t += 60.0 * (b1 - b0) / (r1 - r0) * math.log(r1 / r0)
        last_b, last_r = tc_pts[-1]
        t += (b - last_b) * 60.0 / last_r
        return t

    def bpm_at_beat(b: float) -> float:
        if b <= tc_pts[0][0]:
            return tc_pts[0][1]
        for i in range(len(tc_pts) - 1):
            b0, r0 = tc_pts[i]
            b1, r1 = tc_pts[i + 1]
            if b <= b1:
                if b1 <= b0:
                    return r0
                return r0 + (r1 - r0) * ((b - b0) / (b1 - b0))
        return tc_pts[-1][1]

    return beat_to_sec, bpm_at_beat


def _warp_beat_to_sec(beat_val: float, wms: list[list[float]]) -> float:
    bs = np.array([float(w[1]) for w in wms], dtype=np.float64)
    ts = np.array([float(w[0]) for w in wms], dtype=np.float64)
    return float(np.interp(beat_val, bs, ts))


def _rms_db(x: np.ndarray) -> float:
    if x.size == 0:
        return -120.0
    v = float(np.sqrt(np.mean(x * x) + 1e-24))
    return 20.0 * math.log10(max(v, 1e-12))


def _peak_db(x: np.ndarray) -> float:
    if x.size == 0:
        return -120.0
    v = float(np.max(np.abs(x)))
    return 20.0 * math.log10(max(v, 1e-12))


def _bandpass(x: np.ndarray, sr: int, lo: float, hi: float) -> np.ndarray:
    hi = min(hi, sr * 0.45)
    lo = max(10.0, min(lo, hi * 0.8))
    sos = butter(3, [lo, hi], btype="bandpass", fs=sr, output="sos")
    return sosfiltfilt(sos, x)


def _resolve_sample_path(build_dir: Path, slot_or_file: dict[str, Any] | str) -> Path:
    if isinstance(slot_or_file, dict):
        raw = slot_or_file.get("collected_file") or slot_or_file.get("source_path") or ""
    else:
        raw = slot_or_file
    raw_str = str(raw).strip()
    if not raw_str:
        raise PocketError("Manifest clip entry is missing collected_file/source_path", code="invalid_arguments")
    raw_p = Path(raw_str).expanduser()
    if raw_p.is_absolute() and raw_p.is_file():
        return raw_p.resolve()
    p = build_dir / raw_str
    if p.is_file():
        return p.resolve()
    p2 = build_dir / "Samples" / "Imported" / Path(raw_str).name
    if p2.is_file():
        return p2.resolve()
    return p


def _slot_index(entry: dict[str, Any], pos: int) -> int:
    if entry.get("index") is not None:
        return int(entry["index"])
    if entry.get("slot") is not None:
        return int(entry["slot"])
    return pos + 1


def _safe_sf_info(path: Path):
    if not path.is_file():
        raise PocketError(f"Audio file not found: {path}", code="io_error")
    try:
        return sf.info(str(path))
    except (OSError, sf.SoundFileError) as exc:
        raise PocketError(f"Cannot read audio file {path}: {exc}", code="io_error") from exc


def _safe_sf_read(path: Path, *, start: int | None = None, stop: int | None = None) -> np.ndarray:
    try:
        kwargs: dict[str, Any] = {"dtype": "float64", "always_2d": True}
        if start is not None:
            kwargs["start"] = start
        if stop is not None:
            kwargs["stop"] = stop
        pcm, _ = sf.read(str(path), **kwargs)
    except (OSError, sf.SoundFileError) as exc:
        raise PocketError(f"Cannot decode audio file {path}: {exc}", code="io_error") from exc
    if not np.all(np.isfinite(pcm)):
        raise PocketError(f"Audio contains non-finite samples: {path}", code="evidence_mismatch")
    return pcm


SECTION_SHIFT_MIN_BEATS = 0.40
SECTION_SHIFT_MAX_BEATS = 0.60
ENDING_TAIL_WINDOW_SEC = 2.0
ENDING_FINAL_WINDOW_SEC = 0.25
ENDING_CUTOFF_RMS_DB = -45.0
AUX_CONCURRENCY_LIMIT = 2
AUX_DUCK_MIDS_DB_LIMIT = -1.2


def _wrap_beat_phase(x: float) -> float:
    """Wrap a beat-phase difference into [-0.5, 0.5)."""
    return float((x + 0.5) % 1.0 - 0.5)


def _flux_phase(b: np.ndarray, w: np.ndarray) -> tuple[float | None, float, float]:
    """Weighted circular-mean beat phase (beats in [-0.5, 0.5)), coherence R and total weight."""
    tot = float(np.sum(w))
    if b.size == 0 or tot <= 1e-18:
        return None, 0.0, tot
    z = np.sum(w * np.exp(2j * np.pi * b)) / tot
    return float(np.angle(z) / (2.0 * np.pi)), float(abs(z)), tot


def _section_phase_report(b_rel: np.ndarray, f_punch: np.ndarray, f_hat: np.ndarray, dur_b: float, spb: float) -> dict[str, Any]:
    """Compare beat phase in the opening vs closing quartile of a slot (kick flux, hat flux fallback)."""
    q = dur_b / 4.0
    open_m = (b_rel >= 0.0) & (b_rel < q)
    close_m = (b_rel >= dur_b - q) & (b_rel < dur_b)
    report: dict[str, Any] = {"evaluated": False, "shifted": False}
    for name, flux in (("kick", f_punch), ("upbeat", f_hat)):
        w = flux**2
        p_o, r_o, t_o = _flux_phase(b_rel[open_m], w[open_m])
        p_c, r_c, t_c = _flux_phase(b_rel[close_m], w[close_m])
        if p_o is None or p_c is None or min(r_o, r_c) < 0.30:
            continue
        per_o, per_c = t_o / max(q, 1e-9), t_c / max(q, 1e-9)
        if min(per_o, per_c) < 0.1 * max(per_o, per_c):
            continue
        delta = _wrap_beat_phase(p_c - p_o)
        shifted = bool(SECTION_SHIFT_MIN_BEATS <= abs(delta) <= SECTION_SHIFT_MAX_BEATS)
        report = {
            "evaluated": True,
            "shifted": shifted,
            "source": name,
            "open_phase_beats": round(p_o, 3),
            "close_phase_beats": round(p_c, 3),
            "open_coherence": round(r_o, 2),
            "close_coherence": round(r_c, 2),
            "delta_beats": round(delta, 3),
            "delta_ms": round(delta * spb * 1000.0, 1),
        }
        if shifted:
            win_b, ref = 4.0, per_o
            boundary = None
            step = 1.0
            s0 = 0.0
            while s0 + win_b <= dur_b:
                m = (b_rel >= s0) & (b_rel < s0 + win_b)
                p_w, r_w, t_w = _flux_phase(b_rel[m], w[m])
                if (p_w is not None and r_w >= 0.5 and t_w / win_b >= 0.5 * ref
                        and abs(_wrap_beat_phase(p_w - p_o)) > 0.25):
                    boundary = int(round(s0))
                    break
                s0 += step
            if boundary is None:
                boundary = int(round(dur_b / 2.0))
            report["boundary_beat_approx"] = boundary
            report["warp_prescription"] = {
                "auto_applied": False,
                "note": "Four slot-relative warp markers that re-anchor the post-shift section by the measured offset; "
                        "verify by ear and with a re-render audit before applying.",
                "markers": [
                    {"source_beat": float(boundary - 8), "target_beat": float(boundary - 8), "role": "pre_anchor"},
                    {"source_beat": float(boundary), "target_beat": float(boundary), "role": "last_aligned_beat"},
                    {"source_beat": round(boundary + 1.0 + delta, 3), "target_beat": float(boundary + 1), "role": "absorb_shift"},
                    {"source_beat": round(boundary + 9.0 + delta, 3), "target_beat": float(boundary + 9), "role": "post_anchor"},
                ],
            }
        break
    return report


def _aux_vocal_mud_report(aux_clips: list[Any], body_b0: float, body_b1: float) -> dict[str, Any]:
    """Peak aux concurrency and deepest main-mid duck overlapping one primary body window."""
    spans: list[tuple[float, float, str, float | None]] = []
    for a in aux_clips:
        if not isinstance(a, dict) or a.get("arr_start_beat") is None or a.get("arr_end_beat") is None:
            continue
        lo = max(float(a["arr_start_beat"]), body_b0)
        hi = min(float(a["arr_end_beat"]), body_b1)
        if hi - lo < 1.0:
            continue
        duck = a.get("duck_main_mids_db")
        spans.append((lo, hi, str(a.get("lane", "aux")), float(duck) if isinstance(duck, (int, float)) else None))
    peak = 0
    for lo, _, _, _ in spans:
        peak = max(peak, sum(1 for l2, h2, _, _ in spans if l2 <= lo + 1e-9 < h2 - 1e-9))
    ducks = [d for *_, d in spans if d is not None]
    deepest = min(ducks) if ducks else None
    risky_concurrency = peak >= AUX_CONCURRENCY_LIMIT
    risky_duck = deepest is not None and deepest <= AUX_DUCK_MIDS_DB_LIMIT
    return {
        "max_concurrent_aux": peak,
        "deepest_duck_main_mids_db": deepest,
        "lanes": sorted({lane for _, _, lane, _ in spans}),
        "at_risk": bool(risky_concurrency or risky_duck),
        "reasons": [r for r, ok in (("concurrent_aux", risky_concurrency), ("duck_main_mids_db", risky_duck)) if ok],
    }


def _ending_report(full_mono: np.ndarray, sr: int) -> dict[str, Any]:
    n_tail = min(full_mono.size, round(ENDING_TAIL_WINDOW_SEC * sr))
    n_fin = min(full_mono.size, round(ENDING_FINAL_WINDOW_SEC * sr))
    final_rms = _rms_db(full_mono[full_mono.size - n_fin :]) if n_fin else -120.0
    tail_rms = _rms_db(full_mono[full_mono.size - n_tail :]) if n_tail else -120.0
    return {
        "tail_window_sec": ENDING_TAIL_WINDOW_SEC,
        "tail_rms_dbfs": round(tail_rms, 2),
        "final_0p25s_rms_dbfs": round(final_rms, 2),
        "abrupt_cutoff": bool(final_rms > ENDING_CUTOFF_RMS_DB),
    }


def analyze_clip_grid(
    audio_path: Path | str,
    start_s: float,
    dur_b: float,
    native_bpm: float,
    wms: list[list[float]] | None,
    lsb: float,
    section_phase: bool = False,
) -> dict[str, Any]:
    """Measure 16th-note kick/hat phase bins, fine kick drift, clap parity, and drops."""
    audio_path = Path(audio_path)
    inf = _safe_sf_info(audio_path)
    sr = int(inf.samplerate)
    spb = 60.0 / max(native_bpm, 1.0)
    dur_s = min(inf.duration - start_s, dur_b * spb)
    if dur_s < 4.0:
        return {"error": "too_short"}

    f0 = max(0, round(start_s * sr))
    f1 = min(inf.frames, round((start_s + dur_s) * sr))
    pcm = _safe_sf_read(audio_path, start=f0, stop=f1)
    m = np.mean(pcm, axis=1)

    hop = max(1, round(0.004 * sr))
    dt = hop / float(sr)

    b_sub = _bandpass(m, sr, 38.0, 120.0)
    b_punch = _bandpass(m, sr, 80.0, 260.0)
    b_clap = _bandpass(m, sr, 900.0, 4500.0)
    b_hat = _bandpass(m, sr, 5000.0, 11000.0)

    nf = len(m) // hop
    if nf < 16:
        return {"error": "too_short"}

    def env_flux(sig: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        e = np.sqrt(np.mean(sig[: nf * hop].reshape(nf, hop) ** 2, axis=1) + 1e-12)
        fl = np.maximum(0.0, np.diff(e, prepend=e[0]))
        return e, fl

    e_sub, f_sub = env_flux(b_sub)
    e_punch, f_punch = env_flux(b_punch)
    _, f_clap = env_flux(b_clap)
    _, f_hat = env_flux(b_hat)

    t_abs = start_s + np.arange(nf, dtype=np.float64) * dt
    if wms and len(wms) >= 2:
        ws = np.array([float(w[0]) for w in wms], dtype=np.float64)
        wb = np.array([float(w[1]) for w in wms], dtype=np.float64)
        b_rel = np.interp(t_abs, ws, wb) - lsb
    else:
        b_rel = (t_abs - start_s) / spb

    bin16 = np.floor(((b_rel + 1.0 / 32.0) % 1.0) * 16.0).astype(int) % 16
    h_punch = np.bincount(bin16, weights=f_punch, minlength=16)
    h_sub = np.bincount(bin16, weights=f_sub, minlength=16)
    h_hat = np.bincount(bin16, weights=f_hat, minlength=16)

    punch_peak_bin = int(np.argmax(h_punch))
    sub_peak_bin = int(np.argmax(h_sub))
    hat_peak_bin = int(np.argmax(h_hat))

    punch_on = float(h_punch[0] + 0.5 * (h_punch[15] + h_punch[1]))
    punch_off = float(h_punch[8] + 0.5 * (h_punch[7] + h_punch[9]))
    punch_on_off = punch_on / max(punch_off, 1e-12)

    hat_off = float(h_hat[8] + 0.5 * (h_hat[7] + h_hat[9]))
    hat_on = float(h_hat[0] + 0.5 * (h_hat[15] + h_hat[1]))
    hat_off_on = hat_off / max(hat_on, 1e-12)

    def fine_kick_ms(b_lo: float, b_hi: float) -> float | None:
        mask = (b_rel >= b_lo) & (b_rel < b_hi)
        if int(np.sum(mask)) < 200:
            return None
        b64 = np.floor(((b_rel[mask] + 1.0 / 128.0) % 1.0) * 64.0).astype(int) % 64
        hp = np.bincount(b64, weights=f_punch[mask], minlength=64)
        pk = int(np.argmax(hp))
        if pk > 32:
            pk -= 64
        return round(pk / 64.0 * spb * 1000.0, 1)

    kick_early_ms = fine_kick_ms(0.0, min(64.0, dur_b))
    kick_mid_ms = fine_kick_ms(64.0, min(192.0, dur_b))
    kick_late_ms = fine_kick_ms(max(0.0, dur_b - 64.0), dur_b)
    valid_kms = [v for v in (kick_early_ms, kick_mid_ms, kick_late_ms) if v is not None]
    kick_drift_ms = round(max(valid_kms) - min(valid_kms), 1) if len(valid_kms) >= 2 else 0.0
    kick_med_ms = float(np.median(valid_kms)) if valid_kms else 0.0

    n_beats_avail = math.floor(b_rel[-1])
    win_f = max(1, round(0.025 / dt))

    def clap_vals_over(b_start_i: int, b_end_i: int, beat_shift: float = 0.0) -> np.ndarray:
        vals = np.zeros(4, dtype=np.float64)
        cnts = np.zeros(4, dtype=np.float64)
        for bi in range(b_start_i, min(b_end_i, n_beats_avail)):
            idx = int(np.searchsorted(b_rel, float(bi) + beat_shift))
            lo_i = max(0, idx - win_f)
            hi_i = min(nf, idx + win_f + 1)
            if hi_i > lo_i:
                vals[bi % 4] += float(np.max(f_clap[lo_i:hi_i]))
                cnts[bi % 4] += 1.0
        return vals / np.maximum(cnts, 1.0)

    def clap_ratio_from_vals(vals: np.ndarray) -> float:
        return float((vals[1] + vals[3]) / max(vals[0] + vals[2], 1e-12))

    c_vals_full = clap_vals_over(0, n_beats_avail, 0.0)
    clap_full_grid = clap_ratio_from_vals(c_vals_full)
    clap_intro_grid = clap_ratio_from_vals(clap_vals_over(0, min(32, n_beats_avail), 0.0))
    punch_shift_b = (kick_med_ms / 1000.0) / spb if abs(kick_med_ms) > 15.0 else 0.0
    c_vals_aln = clap_vals_over(0, n_beats_avail, punch_shift_b)
    clap_full_aligned = clap_ratio_from_vals(c_vals_aln)

    # Full 16-sixteenth bar histogram (steps 0..15 across 4 beats) to distinguish genuine
    # 1.1.1-locked 2-step / half-time Beat-3 grooves from +0.5-beat upbeat errors.
    bar_step16 = np.floor(((b_rel + 0.125) % 4.0) * 4.0).astype(int) % 16
    h_bar16_punch = np.bincount(bar_step16, weights=f_punch, minlength=16)
    bar1_kick_ratio = float(h_bar16_punch[0]) / max(float(np.mean(h_bar16_punch)), 1e-12)
    halftime_beat3 = bool(
        c_vals_full[2] > 1.35 * max(c_vals_full[1], c_vals_full[3], 1e-12)
        and c_vals_full[2] > 1.25 * max(c_vals_full[0], 1e-12)
        and bar1_kick_ratio >= 1.25
    )
    twostep_bar1_locked = bool(
        bar1_kick_ratio >= 1.30 and (clap_full_grid >= 1.10 or halftime_beat3)
    )

    n_bars = n_beats_avail // 4
    bar_rms: list[float] = []
    bar_sub: list[float] = []
    for bar_i in range(n_bars):
        i0 = int(np.searchsorted(b_rel, float(bar_i * 4)))
        i1 = int(np.searchsorted(b_rel, float((bar_i + 1) * 4)))
        if i1 > i0:
            bar_rms.append(
                20.0 * math.log10(max(float(np.sqrt(np.mean(e_punch[i0:i1] ** 2) + e_sub[i0:i1].mean() ** 2 + 1e-24)), 1e-12))
            )
            bar_sub.append(20.0 * math.log10(max(float(np.sqrt(np.mean(e_sub[i0:i1] ** 2) + 1e-24)), 1e-12)))
        else:
            bar_rms.append(-120.0)
            bar_sub.append(-120.0)

    drops: list[dict[str, Any]] = []
    for bar_i in range(1, len(bar_sub)):
        d_sub = bar_sub[bar_i] - bar_sub[bar_i - 1]
        d_rms = bar_rms[bar_i] - bar_rms[bar_i - 1]
        if d_sub >= 3.5 or d_rms >= 3.0:
            b_pos = bar_i * 4
            drops.append(
                {
                    "beat": b_pos,
                    "mod16": b_pos % 16,
                    "d_sub_db": round(d_sub, 1),
                    "d_rms_db": round(d_rms, 1),
                }
            )

    result_grid: dict[str, Any] = {
        "punch_peak_bin": punch_peak_bin,
        "sub_peak_bin": sub_peak_bin,
        "hat_peak_bin": hat_peak_bin,
        "punch_on_off": round(punch_on_off, 2),
        "hat_off_on": round(hat_off_on, 2),
        "kick_early_ms": kick_early_ms,
        "kick_mid_ms": kick_mid_ms,
        "kick_late_ms": kick_late_ms,
        "kick_med_ms": round(kick_med_ms, 1),
        "kick_drift_ms": kick_drift_ms,
        "clap_ratio_full": round(clap_full_grid, 2),
        "clap_ratio_intro": round(clap_intro_grid, 2),
        "clap_ratio_aligned": round(clap_full_aligned, 2),
        "bar1_kick_ratio": round(bar1_kick_ratio, 2),
        "halftime_beat3_backbeat": halftime_beat3,
        "twostep_bar1_locked": twostep_bar1_locked,
        "drops": drops[:6],
    }
    if section_phase:
        result_grid["section_phase"] = _section_phase_report(b_rel, f_punch, f_hat, dur_b, spb)
    return result_grid


def propose_phase_trims(audit_report: dict[str, Any]) -> list[dict[str, Any]]:
    """Derive explicit, reviewable per-slot trim proposals from a 5-axis audit report.

    Does not mutate any manifest or audio file; returns deterministic trim
    candidates for human or declarative review.
    """
    proposals: list[dict[str, Any]] = []
    for track in audit_report.get("tracks") or []:
        grid = track.get("grid") or {}
        if "error" in grid:
            continue
        flags = track.get("flags") or []
        phase_trim_ms = 0.0
        beat_shift = 0
        reasons: list[str] = []

        kick_med = float(grid.get("kick_med_ms") or 0.0)
        if abs(kick_med) >= 5.0 and any(f.startswith(("KICK_EARLY_LATE=", "PUNCH_BIN=")) for f in flags):
            phase_trim_ms = round(kick_med, 1)
            reasons.append(f"kick_med_ms={kick_med:+.1f}")

        if any(f.startswith("CLAP_FLIP(") for f in flags):
            beat_shift = 1
            reasons.append(f"clap_ratio_aligned={grid.get('clap_ratio_aligned')}")

        if reasons:
            proposals.append(
                {
                    "slot_index": int(track["index"]),
                    "label": str(track["label"]),
                    "phase_trim_ms": phase_trim_ms,
                    "beat_shift": beat_shift,
                    "reasons": reasons,
                    "auto_applied": False,
                }
            )
    return proposals


def set_render_audit(
    build_dir: str,
    audition_dir: str,
    wav_path: str | None = None,
    rhythm_profile: str = "four_on_floor",
    slot_rhythm_profiles: dict[str, str] | None = None,
    json_out_path: str | None = None,
    check_section_phase: bool = True,
    check_ending: bool = True,
    check_aux_clutter: bool = True,
) -> dict[str, Any]:
    """Run a 5-axis post-render DJ set audit on a rendered master WAV.

    Checks: (0) sample-0 opener kick vs off-beat hat, (1) per-track 16th-note
    kick/hat phase, fine kick offset & BPM drift, beat-2/4 clap parity, mod-16
    phrasing, and body RMS consistency, (2) transition hypermeter, tempo ramp
    isolation, Deck A vs Deck B punch lag, and RMS/sub dips, and (3) aux/weave
    layer stretch, half-beat lock, and level bumps.

    ``rhythm_profile`` controls how syncopated styles are graded:
    ``four_on_floor`` (default), ``dnb_twostep``, ``broken_beat``,
    ``halftime_beat3``, ``auto``, or ``ambient_coda``. Optional
    ``slot_rhythm_profiles`` maps 1-based slot index strings (e.g.
    ``{"16": "ambient_coda"}``) to per-slot overrides.

    Three advisory-only dancefloor diagnostics are on by default and can be
    switched off individually: ``check_section_phase`` (``SECTION_PHASE_SHIFT``,
    an 8th-note beat-phase change between a slot's opening and closing quartile,
    with a proposed 4-marker warp prescription), ``check_ending`` (
    ``ABRUPT_ENDING_CUTOFF``, the master still audible in its last 0.25 s) and
    ``check_aux_clutter`` (``AUX_VOCAL_MUD_RISK``, concurrent aux clips or deep
    ``duck_main_mids_db`` over a primary body window). They never add hard flags.
    """
    if rhythm_profile not in VALID_RHYTHM_PROFILES:
        raise PocketError(
            f"rhythm_profile must be one of {VALID_RHYTHM_PROFILES}, got {rhythm_profile!r}",
            code="invalid_arguments",
        )
    if slot_rhythm_profiles is not None and not isinstance(slot_rhythm_profiles, dict):
        raise PocketError("slot_rhythm_profiles must be a dict mapping slot indices to profile names", code="invalid_arguments")
    slot_overrides = slot_rhythm_profiles or {}
    for k, v in slot_overrides.items():
        if v not in VALID_RHYTHM_PROFILES:
            raise PocketError(
                f"slot_rhythm_profiles[{k!r}] must be one of {VALID_RHYTHM_PROFILES}, got {v!r}",
                code="invalid_arguments",
            )

    out_p: Path | None = None
    if json_out_path is not None:
        if not isinstance(json_out_path, str) or not json_out_path.strip():
            raise PocketError("json_out_path must be a non-empty path string when supplied", code="invalid_arguments")
        raw_out = Path(json_out_path).expanduser()
        if raw_out.exists() or raw_out.is_symlink():
            raise PocketError(
                f"set_render_audit json_out_path already exists; refusing to overwrite: {raw_out}",
                code="invalid_request",
            )
        out_p = raw_out.resolve()
        if out_p.exists():
            raise PocketError(
                f"set_render_audit json_out_path already exists; refusing to overwrite: {out_p}",
                code="invalid_request",
            )

    b_dir = Path(build_dir).expanduser().resolve()
    a_dir = Path(audition_dir).expanduser().resolve()
    bm_path = b_dir / "build_manifest.json"
    ap_path = a_dir / "audition_plan.json"
    if not bm_path.is_file():
        raise PocketError(f"build_manifest.json not found in {b_dir}", code="io_error")
    if not ap_path.is_file():
        raise PocketError(f"audition_plan.json not found in {a_dir}", code="io_error")

    bm = json.loads(bm_path.read_text(encoding="utf-8"))
    ap = json.loads(ap_path.read_text(encoding="utf-8"))

    if wav_path is not None:
        if not isinstance(wav_path, str) or not wav_path.strip():
            raise PocketError("wav_path must be a non-empty path string when supplied", code="invalid_arguments")
        resolved_wav = Path(wav_path).expanduser().resolve()
        if not resolved_wav.is_file():
            raise PocketError(f"Rendered WAV not found: {resolved_wav}", code="io_error")
    else:
        resolved_wav = None
        for candidate_raw in (ap.get("full_set_render_path"), ap.get("master_render_path")):
            if isinstance(candidate_raw, str) and candidate_raw.strip():
                cand = Path(candidate_raw).expanduser().resolve()
                if cand.is_file():
                    resolved_wav = cand
                    break
        if resolved_wav is None:
            resolved_wav = (a_dir / "full_set_render.wav").resolve()
        if not resolved_wav.is_file():
            raise PocketError(f"Rendered WAV not found: {resolved_wav}", code="io_error")

    beat_to_sec, bpm_at_beat = _make_tempo_helpers(bm)

    w_inf = _safe_sf_info(resolved_wav)
    sr = int(w_inf.samplerate)
    full_pcm = _safe_sf_read(resolved_wav)
    full_mono = np.mean(full_pcm, axis=1)
    full_sub = _bandpass(full_mono, sr, 38.0, 120.0)
    full_hi = _bandpass(full_mono, sr, 5000.0, 11000.0)

    # 0. Opener Sample-0 Check
    b1_sub_pk = _peak_db(full_sub[: round(0.12 * sr)])
    b1_full_pk = _peak_db(full_mono[: round(0.08 * sr)])
    hat_off_pk = _peak_db(full_hi[round(0.20 * sr) : round(0.32 * sr)])
    opener_ok = bool(b1_sub_pk > hat_off_pk)

    slots = bm.get("slots") or []
    if not isinstance(slots, list) or not slots:
        raise PocketError("build_manifest.json must contain a non-empty 'slots' list", code="invalid_arguments")
    slot_by_idx = {_slot_index(s, pos): s for pos, s in enumerate(slots)}
    hard_flags: list[str] = []
    advisory_flags: list[str] = []
    track_results: list[dict[str, Any]] = []

    if not opener_ok and rhythm_profile == "four_on_floor":
        advisory_flags.append(f"OPENER_BLOOM_OR_HALFBEAT(sub={b1_sub_pk:.1f},hat={hat_off_pk:.1f})")

    default_bpm = float(bm.get("tempo_bpm", 122.0))

    # 1. All Main Tracks
    for pos, s in enumerate(slots):
        idx = _slot_index(s, pos)
        label = str(s.get("label") or f"Slot {idx}")
        prof = slot_overrides.get(str(idx), rhythm_profile)
        src_file = _resolve_sample_path(b_dir, s)
        unwarped_slot = bool(
            s.get("free_time_unwarped")
            or s.get("unwarped")
            or s.get("loop_coordinate_unit") == "seconds"
        )
        wms = s.get("warp_markers") or []
        lsb = float(s.get("loop_start_beat", 0.0))
        req_st = float(s.get("source_start_sec", 0.0))
        rend_st = _warp_beat_to_sec(lsb, wms) if (wms and not unwarped_slot) else req_st
        drift_ms = (rend_st - req_st) * 1000.0 if not unwarped_slot else 0.0
        arr_s = float(s["arr_start_beat"])
        arr_e = float(s["arr_end_beat"])
        dur_b = arr_e - arr_s
        nbpm = float(s.get("native_bpm") or default_bpm)
        ov_prev = float(s.get("overlap_from_prev", 0.0))
        ov_next = float(slots[pos + 1].get("overlap_from_prev", 0.0)) if pos + 1 < len(slots) else 0.0

        body_b0 = arr_s + ov_prev + 4.0
        body_b1 = arr_e - ov_next - 4.0
        if body_b1 <= body_b0 + 4.0:
            body_b0, body_b1 = arr_s + ov_prev, arr_e - ov_next
        t0 = max(0.0, beat_to_sec(body_b0))
        t1 = min(w_inf.duration, beat_to_sec(body_b1))
        seg = full_mono[round(t0 * sr) : round(t1 * sr)]
        seg_sub = full_sub[round(t0 * sr) : round(t1 * sr)]
        body_rms = _rms_db(seg)
        body_pk = _peak_db(seg)
        body_sub_rms = _rms_db(seg_sub)

        g = analyze_clip_grid(src_file, rend_st, dur_b, nbpm, wms, lsb, section_phase=check_section_phase and prof != "ambient_coda")
        flags: list[str] = []
        if abs(drift_ms) > 15.0:
            flags.append(f"START_DRIFT={drift_ms:+.1f}ms")
            hard_flags.append(f"S{idx:02d} {label}: START_DRIFT={drift_ms:+.1f}ms")

        if "error" not in g and prof != "ambient_coda":
            is_auto_twostep = prof == "auto" and bool(g.get("twostep_bar1_locked"))
            is_halftime_ok = prof in ("halftime_beat3", "dnb_twostep", "broken_beat") or (
                prof == "auto" and bool(g.get("halftime_beat3_backbeat"))
            )
            if g["punch_peak_bin"] not in (15, 0, 1):
                msg = f"PUNCH_BIN={g['punch_peak_bin']}"
                flags.append(msg)
                if prof == "four_on_floor" or (not is_auto_twostep and prof not in ("dnb_twostep", "broken_beat") and abs(g["kick_med_ms"]) > 22.0):
                    hard_flags.append(f"S{idx:02d} {label}: {msg} (kick={g['kick_med_ms']:+.1f}ms)")
                else:
                    advisory_flags.append(f"S{idx:02d} {label}: {msg} ({prof}, kick={g['kick_med_ms']:+.1f}ms)")
            elif abs(g["kick_med_ms"]) > 22.0:
                flags.append(f"KICK_EARLY_LATE={g['kick_med_ms']:+.1f}ms")
                hard_flags.append(f"S{idx:02d} {label}: KICK_OFFSET={g['kick_med_ms']:+.1f}ms")

            if g["kick_drift_ms"] > 18.0 and not is_auto_twostep:
                flags.append(f"BPM_DRIFT={g['kick_drift_ms']:.1f}ms")
                hard_flags.append(f"S{idx:02d} {label}: BPM_DRIFT={g['kick_drift_ms']:.1f}ms")

            if g["clap_ratio_aligned"] < 1.0:
                flags.append(f"CLAP_FLIP(aligned={g['clap_ratio_aligned']:.2f},grid={g['clap_ratio_full']:.2f})")
                if not is_halftime_ok:
                    hard_flags.append(f"S{idx:02d} {label}: CLAP_FLIP={g['clap_ratio_aligned']:.2f}")
                else:
                    advisory_flags.append(f"S{idx:02d} {label}: CLAP_FLIP={g['clap_ratio_aligned']:.2f} ({prof})")
            elif g["clap_ratio_full"] < 1.0:
                flags.append(f"CLAP_MASKED_BY_OFFSET(grid={g['clap_ratio_full']:.2f},aligned={g['clap_ratio_aligned']:.2f})")
                advisory_flags.append(f"S{idx:02d} {label}: CLAP_MASKED_BY_OFFSET")

            off16 = [d for d in g["drops"] if d["mod16"] != 0]
            if off16 and not any(d["mod16"] == 0 for d in g["drops"]):
                flags.append(f"DROPS_OFF16={[d['beat'] for d in off16[:3]]}")
                advisory_flags.append(f"S{idx:02d} {label}: DROPS_OFF16={[d['beat'] for d in off16[:3]]}")

        sec = g.get("section_phase") if "error" not in g else None
        if sec and sec.get("shifted"):
            flags.append(f"SECTION_PHASE_SHIFT({sec['delta_beats']:+.2f}b,{sec['delta_ms']:+.1f}ms)")
            advisory_flags.append(
                f"S{idx:02d} {label}: SECTION_PHASE_SHIFT open={sec['open_phase_beats']:+.2f}b "
                f"close={sec['close_phase_beats']:+.2f}b delta={sec['delta_beats']:+.2f}b ({sec['delta_ms']:+.1f}ms, {sec['source']}); "
                f"propose 4 warp markers near beat {sec['boundary_beat_approx']} (see tracks[].grid.section_phase.warp_prescription)"
            )
        aux_mud = None
        if check_aux_clutter:
            aux_mud = _aux_vocal_mud_report(bm.get("aux_clips") or [], body_b0, body_b1)
            if aux_mud["at_risk"]:
                duck_txt = aux_mud["deepest_duck_main_mids_db"]
                flags.append(f"AUX_VOCAL_MUD_RISK(concurrent_aux={aux_mud['max_concurrent_aux']},duck_main_mids_db={duck_txt})")
                advisory_flags.append(
                    f"S{idx:02d} {label}: AUX_VOCAL_MUD_RISK concurrent_aux={aux_mud['max_concurrent_aux']} "
                    f"deepest_duck_main_mids_db={duck_txt} lanes={aux_mud['lanes']}; thin the aux layers or soften the main-mid duck over the vocal"
                )

        if arr_s % 16 != 0:
            flags.append(f"ARR_MOD16={arr_s % 16:.0f}")
            hard_flags.append(f"S{idx:02d} {label}: ARR_MOD16={arr_s % 16:.0f}")
        if body_pk > -0.5:
            flags.append(f"PEAK_HOT={body_pk:.2f}dBFS")
            hard_flags.append(f"S{idx:02d} {label}: PEAK_HOT={body_pk:.2f}dBFS")

        track_results.append(
            {
                "index": idx,
                "label": label,
                "rhythm_profile": prof,
                "native_bpm": nbpm,
                "body_rms": round(body_rms, 2),
                "body_pk": round(body_pk, 2),
                "body_sub_rms": round(body_sub_rms, 2),
                "grid": g,
                "flags": flags,
                **({"aux_vocal_mud": aux_mud} if aux_mud is not None else {}),
            }
        )

    body_rmss = [r["body_rms"] for r in track_results]
    rms_median = round(float(np.median(body_rmss)), 2) if body_rmss else -120.0
    rms_spread = round(float(max(body_rmss) - min(body_rmss)), 2) if body_rmss else 0.0
    if rms_spread > 3.5:
        advisory_flags.append(f"TRACK_RMS_SPREAD={rms_spread:.2f}dB")

    # 2. All Transitions
    tr_results: list[dict[str, Any]] = []
    for tr_pos, tr in enumerate(ap.get("transitions") or []):
        tid = str(tr.get("transition_id") or tr.get("id") or f"T{tr_pos + 1:02d}")
        if tr.get("outgoing_slot_index") is not None:
            out_i = int(tr["outgoing_slot_index"])
            s_out = slot_by_idx.get(out_i) or (slots[out_i - 1] if 1 <= out_i <= len(slots) else None)
        elif tr.get("outgoing_index") is not None:
            raw_out = int(tr["outgoing_index"])
            if not (0 <= raw_out < len(slots)):
                raise PocketError(f"Transition {tid} outgoing_index {raw_out} out of range", code="invalid_arguments")
            s_out = slots[raw_out]
            out_i = _slot_index(s_out, raw_out)
        else:
            if tr_pos >= len(slots):
                raise PocketError(f"Transition {tid} missing outgoing slot reference", code="invalid_arguments")
            s_out = slots[tr_pos]
            out_i = _slot_index(s_out, tr_pos)

        if tr.get("incoming_slot_index") is not None:
            in_i = int(tr["incoming_slot_index"])
            s_in = slot_by_idx.get(in_i) or (slots[in_i - 1] if 1 <= in_i <= len(slots) else None)
        elif tr.get("incoming_index") is not None:
            raw_in = int(tr["incoming_index"])
            if not (0 <= raw_in < len(slots)):
                raise PocketError(f"Transition {tid} incoming_index {raw_in} out of range", code="invalid_arguments")
            s_in = slots[raw_in]
            in_i = _slot_index(s_in, raw_in)
        else:
            if tr_pos + 1 >= len(slots):
                raise PocketError(f"Transition {tid} missing incoming slot reference", code="invalid_arguments")
            s_in = slots[tr_pos + 1]
            in_i = _slot_index(s_in, tr_pos + 1)

        if s_out is None or s_in is None:
            raise PocketError(
                f"Transition {tid} references unknown slot ({out_i} -> {in_i})",
                code="invalid_arguments",
            )

        arr_start_b = float(s_in["arr_start_beat"])
        raw_ov = tr.get("overlap_beats")
        if isinstance(raw_ov, (list, tuple)) and len(raw_ov) == 2:
            arr_start_b = float(raw_ov[0])
            ov_b = max(0.0, float(raw_ov[1]) - float(raw_ov[0]))
        elif raw_ov is not None:
            ov_b = max(0.0, float(raw_ov))
        else:
            ov_b = max(0.0, float(s_out["arr_end_beat"]) - arr_start_b)
        sw_arr_b = float(
            tr["swap_beat"]
            if tr.get("swap_beat") is not None
            else s_in.get("swap_arr_beat", arr_start_b + 0.5 * ov_b)
        )
        mode = str(tr.get("transition_mode") or tr.get("mode") or s_in.get("transition_mode") or "sculpt")

        if ov_b <= 0.0:
            tr_results.append({"id": tid, "outgoing_slot_index": out_i, "incoming_slot_index": in_i, "mode": mode, "ov_b": 0.0, "flags": []})
            continue

        bpm_a = float(s_out.get("native_bpm") or default_bpm)
        bpm_b = float(s_in.get("native_bpm") or default_bpm)
        ramp_in_ov = abs(bpm_at_beat(arr_start_b + ov_b) - bpm_at_beat(arr_start_b))

        t_ov0 = beat_to_sec(arr_start_b)
        t_ov1 = beat_to_sec(arr_start_b + ov_b)
        pre0 = max(0.0, t_ov0 - 8.0)
        post1 = min(w_inf.duration, t_ov1 + 8.0)
        rms_pre = _rms_db(full_mono[round(pre0 * sr) : round(t_ov0 * sr)])
        rms_post = _rms_db(full_mono[round(t_ov1 * sr) : round(post1 * sr)])
        sub_pre = _rms_db(full_sub[round(pre0 * sr) : round(t_ov0 * sr)])
        sub_post = _rms_db(full_sub[round(t_ov1 * sr) : round(post1 * sr)])

        win_n = round(2.0 * sr)
        step_n = round(0.25 * sr)
        ov_seg = full_mono[round(t_ov0 * sr) : round(t_ov1 * sr)]
        ov_sub = full_sub[round(t_ov0 * sr) : round(t_ov1 * sr)]
        ov_pk = _peak_db(ov_seg)
        win_rmss = [_rms_db(ov_seg[k : k + win_n]) for k in range(0, max(1, len(ov_seg) - win_n + 1), step_n)]
        win_subs = [_rms_db(ov_sub[k : k + win_n]) for k in range(0, max(1, len(ov_sub) - win_n + 1), step_n)]
        dip_db = min(win_rmss) - min(rms_pre, rms_post)
        bump_db = max(win_rmss) - max(rms_pre, rms_post)
        sub_dip_db = min(win_subs) - min(sub_pre, sub_post)
        sub_bump_db = max(win_subs) - max(sub_pre, sub_post)

        spb_a, spb_b = 60.0 / bpm_a, 60.0 / bpm_b
        unwarped_a = bool(
            s_out.get("free_time_unwarped")
            or s_out.get("unwarped")
            or s_out.get("loop_coordinate_unit") == "seconds"
        )
        unwarped_b = bool(
            s_in.get("free_time_unwarped")
            or s_in.get("unwarped")
            or s_in.get("loop_coordinate_unit") == "seconds"
        )
        wms_a, wms_b = s_out.get("warp_markers") or [], s_in.get("warp_markers") or []
        lsb_a, lsb_b = float(s_out.get("loop_start_beat", 0.0)), float(s_in.get("loop_start_beat", 0.0))
        src_st_a = float(s_out.get("source_start_sec", 0.0))
        src_st_b = float(s_in.get("source_start_sec", 0.0))
        dur_a = float(s_out["arr_end_beat"]) - float(s_out["arr_start_beat"])
        t_a0 = _warp_beat_to_sec(lsb_a + dur_a - ov_b, wms_a) if (wms_a and not unwarped_a) else (src_st_a + (dur_a - ov_b) * spb_a)
        t_a1 = _warp_beat_to_sec(lsb_a + dur_a, wms_a) if (wms_a and not unwarped_a) else (src_st_a + dur_a * spb_a)
        t_b0 = _warp_beat_to_sec(lsb_b, wms_b) if (wms_b and not unwarped_b) else src_st_b
        t_b1 = _warp_beat_to_sec(lsb_b + ov_b, wms_b) if (wms_b and not unwarped_b) else (src_st_b + ov_b * spb_b)

        def punch_env_grid(fpath: Path, ts0: float, ts1: float, n_grid: int) -> np.ndarray:
            inf = _safe_sf_info(fpath)
            fsr = int(inf.samplerate)
            f0, f1 = max(0, round(ts0 * fsr)), min(inf.frames, round(ts1 * fsr))
            if f1 - f0 < fsr:
                return np.zeros(n_grid)
            pcm = _safe_sf_read(fpath, start=f0, stop=f1)
            p = _bandpass(np.mean(pcm, axis=1), fsr, 80.0, 260.0)
            hop = max(1, round(0.004 * fsr))
            nf = len(p) // hop
            e = np.sqrt(np.mean(p[: nf * hop].reshape(nf, hop) ** 2, axis=1) + 1e-12)
            fl = np.maximum(0.0, np.diff(e, prepend=e[0]))
            y = np.interp(np.linspace(0.0, 1.0, n_grid), np.linspace(0.0, 1.0, len(fl)), fl)
            y -= np.mean(y)
            sd = np.std(y)
            return y / sd if sd > 1e-9 else y

        ppb = 100
        n_grid = max(100, round(ov_b * ppb))
        env_a = punch_env_grid(_resolve_sample_path(b_dir, s_out), t_a0, t_a1, n_grid)
        env_b = punch_env_grid(_resolve_sample_path(b_dir, s_in), t_b0, t_b1, n_grid)
        max_lag = ppb // 2
        corrs = [
            (
                lag,
                float(np.mean(env_a[: n_grid - lag] * env_b[lag:]))
                if lag >= 0
                else float(np.mean(env_a[-lag:] * env_b[: n_grid + lag])),
            )
            for lag in range(-max_lag, max_lag + 1)
        ]
        best_lag_bins, best_corr = max(corrs, key=lambda x: x[1])
        best_lag_beats = best_lag_bins / float(ppb)
        best_lag_ms = best_lag_beats * (60.0 / bpm_at_beat(sw_arr_b)) * 1000.0

        flags = []
        if ov_b % 16 != 0:
            flags.append(f"OV_NON16={ov_b:.0f}b")
            hard_flags.append(f"{tid}: OV_NON16={ov_b:.0f}b")
        if ramp_in_ov > 0.10:
            flags.append(f"RAMP_IN_OV={ramp_in_ov:.2f}bpm")
            hard_flags.append(f"{tid}: RAMP_IN_OV={ramp_in_ov:.2f}bpm")
        tr_by_idx = {t["index"]: t for t in track_results}
        t_out_info = tr_by_idx.get(out_i, {})
        t_in_info = tr_by_idx.get(in_i, {})
        syncopated_handoff = (
            t_out_info.get("rhythm_profile") in ("dnb_twostep", "broken_beat")
            or t_in_info.get("rhythm_profile") in ("dnb_twostep", "broken_beat")
            or (
                t_out_info.get("rhythm_profile") == "auto"
                and bool((t_out_info.get("grid") or {}).get("twostep_bar1_locked"))
            )
            or (
                t_in_info.get("rhythm_profile") == "auto"
                and bool((t_in_info.get("grid") or {}).get("twostep_bar1_locked"))
            )
        )
        if abs(best_lag_beats) > 0.35 and best_corr > 0.20:
            flags.append(f"HALFBEAT_TENSION({best_lag_beats:+.2f}b,r={best_corr:.2f})")
            if syncopated_handoff:
                advisory_flags.append(f"{tid}: HALFBEAT_TENSION({best_lag_beats:+.2f}b)")
            else:
                hard_flags.append(f"{tid}: HALFBEAT_TENSION({best_lag_beats:+.2f}b)")
        elif abs(best_lag_ms) > 22.0 and best_corr > 0.18:
            flags.append(f"PUNCH_LAG={best_lag_ms:+.1f}ms(r={best_corr:.2f})")
            hard_flags.append(f"{tid}: PUNCH_LAG={best_lag_ms:+.1f}ms")
        if dip_db < -3.0:
            flags.append(f"RMS_DIP={dip_db:+.1f}dB")
            advisory_flags.append(f"{tid}: RMS_DIP={dip_db:+.1f}dB")
        if bump_db > 2.5:
            flags.append(f"RMS_BUMP={bump_db:+.1f}dB")
            advisory_flags.append(f"{tid}: RMS_BUMP={bump_db:+.1f}dB")
        if sub_dip_db < -5.5:
            flags.append(f"SUB_DIP={sub_dip_db:+.1f}dB")
            advisory_flags.append(f"{tid}: SUB_DIP={sub_dip_db:+.1f}dB")
        if sub_bump_db > 3.5:
            flags.append(f"SUB_BUMP={sub_bump_db:+.1f}dB")
            advisory_flags.append(f"{tid}: SUB_BUMP={sub_bump_db:+.1f}dB")
        if ov_pk > -0.5:
            flags.append(f"PEAK_HOT={ov_pk:.2f}dBFS")
            hard_flags.append(f"{tid}: PEAK_HOT={ov_pk:.2f}dBFS")

        tr_results.append(
            {
                "id": tid,
                "outgoing_slot_index": out_i,
                "incoming_slot_index": in_i,
                "mode": mode,
                "ov_b": ov_b,
                "overlap_start_sec": round(t_ov0, 3),
                "overlap_end_sec": round(t_ov1, 3),
                "punch_lag_ms": round(best_lag_ms, 1),
                "punch_corr": round(best_corr, 3),
                "dip_db": round(dip_db, 1),
                "bump_db": round(bump_db, 1),
                "sub_dip_db": round(sub_dip_db, 1),
                "sub_bump_db": round(sub_bump_db, 1),
                "peak_dbfs": round(ov_pk, 2),
                "flags": flags,
            }
        )

    # 3. All Aux / Weave Layers
    aux_clips = bm.get("aux_clips") or []
    aux_results: list[dict[str, Any]] = []
    for a_pos, a in enumerate(aux_clips):
        idx = _slot_index(a, a_pos)
        label = str(a.get("label") or f"Aux {idx}")
        lane = str(a.get("lane", "aux"))
        arr_s = float(a["arr_start_beat"])
        arr_e = float(a["arr_end_beat"])
        dur_b = arr_e - arr_s
        nbpm = float(a.get("native_bpm") or default_bpm)
        unwarped = bool(a.get("unwarped", False) or a.get("loop_coordinate_unit") == "seconds")
        wms = a.get("warp_markers") or []
        lsb = float(a.get("loop_start_beat", 0.0))
        req_st = float(a.get("source_start_sec", 0.0))
        rend_st = _warp_beat_to_sec(lsb, wms) if (wms and not unwarped) else req_st
        drift_ms = (rend_st - req_st) * 1000.0 if not unwarped else 0.0

        mbpm0 = bpm_at_beat(arr_s)
        stretch_pct = ((mbpm0 - nbpm) / nbpm) * 100.0 if (nbpm > 0 and not unwarped) else 0.0

        t0, t1 = beat_to_sec(arr_s), beat_to_sec(arr_e)
        pre_rms = _rms_db(full_mono[round(max(0.0, t0 - 6.0) * sr) : round(t0 * sr)])
        w_seg = full_mono[round(t0 * sr) : round(t1 * sr)]
        w_rms = _rms_db(w_seg)
        w_pk = _peak_db(w_seg)
        bump = w_rms - pre_rms

        g = None
        if not unwarped:
            src_file = _resolve_sample_path(b_dir, a)
            g = analyze_clip_grid(src_file, rend_st, min(dur_b, 64.0), nbpm, wms, lsb)

        flags = []
        if arr_s % 16 != 0:
            flags.append(f"ARR_MOD16={arr_s % 16:.0f}")
            advisory_flags.append(f"W{idx:02d} {label}: ARR_MOD16={arr_s % 16:.0f}")
        if not unwarped and abs(drift_ms) > 15.0:
            flags.append(f"START_DRIFT={drift_ms:+.1f}ms")
            hard_flags.append(f"W{idx:02d} {label}: START_DRIFT={drift_ms:+.1f}ms")
        if not unwarped and abs(stretch_pct) > 6.5:
            flags.append(f"STRETCH={stretch_pct:+.1f}%")
            advisory_flags.append(f"W{idx:02d} {label}: STRETCH={stretch_pct:+.1f}%")
        if g and "error" not in g and g["punch_peak_bin"] in (7, 8, 9):
            flags.append(f"WEAVE_HALFBEAT_BIN={g['punch_peak_bin']}")
            hard_flags.append(f"W{idx:02d} {label}: WEAVE_HALFBEAT_BIN={g['punch_peak_bin']}")
        if w_pk > -0.5:
            flags.append(f"PEAK_HOT={w_pk:.2f}dBFS")
            hard_flags.append(f"W{idx:02d} {label}: PEAK_HOT={w_pk:.2f}dBFS")
        if bump > 3.5:
            flags.append(f"LEVEL_BUMP={bump:+.1f}dB")
            advisory_flags.append(f"W{idx:02d} {label}: LEVEL_BUMP={bump:+.1f}dB")

        aux_results.append(
            {
                "index": idx,
                "label": label,
                "lane": lane,
                "unwarped": unwarped,
                "start_sec": round(t0, 3),
                "end_sec": round(t1, 3),
                "stretch_pct": round(stretch_pct, 2),
                "level_bump_db": round(bump, 2),
                "peak_dbfs": round(w_pk, 2),
                "flags": flags,
            }
        )

    ending = None
    if check_ending:
        ending = _ending_report(full_mono, sr)
        if ending["abrupt_cutoff"]:
            advisory_flags.append(
                f"ABRUPT_ENDING_CUTOFF(final_0.25s_rms={ending['final_0p25s_rms_dbfs']:.1f}dBFS>{ENDING_CUTOFF_RMS_DB:.0f}dBFS); "
                "the master is cut off mid-phrase instead of decaying to silence; add a tail or a clean fade"
            )

    result: dict[str, Any] = {
        "schema": SCHEMA,
        "wav_path": str(resolved_wav),
        "duration_sec": round(float(w_inf.duration), 3),
        "sample_rate": sr,
        "rhythm_profile": rhythm_profile,
        "opener_ok": opener_ok,
        "opener_metrics": {
            "sub_0_120ms_dbfs": round(b1_sub_pk, 2),
            "full_0_80ms_dbfs": round(b1_full_pk, 2),
            "off_hat_200_320ms_dbfs": round(hat_off_pk, 2),
        },
        "body_rms_median_dbfs": rms_median,
        "body_rms_spread_db": rms_spread,
        "hard_flag_count": len(hard_flags),
        "advisory_flag_count": len(advisory_flags),
        "hard_flags": hard_flags,
        "advisory_flags": advisory_flags,
        "tracks": track_results,
        "transitions": tr_results,
        "aux": aux_results,
        "musical_verdict": None,
    }
    if ending is not None:
        result["ending"] = ending
    result["proposed_trims"] = propose_phase_trims(result)

    if out_p is not None:
        out_p.parent.mkdir(parents=True, exist_ok=True)
        result["json_out_path"] = str(out_p)
        try:
            with out_p.open("x", encoding="utf-8") as fh:
                fh.write(json.dumps(result, indent=2))
        except FileExistsError as exc:
            raise PocketError(
                f"set_render_audit json_out_path already exists; refusing to overwrite: {out_p}",
                code="invalid_request",
            ) from exc

    return result
