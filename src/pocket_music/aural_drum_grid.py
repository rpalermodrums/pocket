# SPDX-License-Identifier: AGPL-3.0-only
"""Drum-band transient detection, cross-crop grid reconciliation, and safe tempo summaries."""

from __future__ import annotations

import json
import math
import numbers
from pathlib import Path
from statistics import median

import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfilt, sosfiltfilt

from .assets import identify_audio
from .aural_harmony import (
    _compute_chroma_vector,
    _parse_key,
    classify_harmonic_relation,
    estimate_tonal_hypotheses,
)
from .aural_store import _reader
from .errors import PocketError

DRUM_BANDS_PRODUCER = "pocket.rhythm.drum-bands/v1"
GRID_RECONCILE_PRODUCER = "pocket.rhythm.grid-reconcile/v1"
PHRASE_PRODUCER = "pocket.rhythm.phrase-grid/v1"
GRID_LAYER = "rhythm.grid"
PHRASE_LAYER = "rhythm.phrase"
LEGACY_GRID_LAYER = "x.pocket.grid_hypothesis"
CORE_GRID_LAYER = "rhythm.grid"
EDGE_METHOD = "butter2_causal_rms_onset_edge/v1"
NORMALIZATION_SCOPE = "whole_recording"

DRUM_BANDS = {
    "kick_attack": (45.0, 125.0),
    "snare_clap": (800.0, 4500.0),
}
_MIN_SPACING_SEC = {
    "kick_attack": 0.14,
    "snare_clap": 0.10,
}
_VALID_STYLES = (None, "four_on_floor", "syncopated", "breakbeat", "jungle", "footwork", "singeli")
_QUIET_AMP = 10.0 ** (-55.0 / 20.0)
CUE_CANDIDATES_SCHEMA = "pocket.aural-cue-candidates/v1"
TEMPO_FOLD_CHECK_SCHEMA = "pocket.tempo-fold-check/v1"
GROOVE_FEEL_SCHEMA = "pocket.aural-groove-feel/v1"
BAR1_PARITY_SCHEMA = "pocket.bar1-parity/v1"
KICK_STEP0_LOCK_SCHEMA = "pocket.kick-step0-lock/v1"
_CUE_OUTRO_FADE_DBFS = -26.0
_CUE_OUTRO_SAFETY_MARGIN_SEC = 5.0
_CUE_BEAT1_R05_MIN_DBFS = -25.0
_CUE_BEAT1_R20_MIN_DBFS = -23.5
_CUE_NOVELTY_CHECKPOINTS = (0.12, 0.38, 0.64, 0.88)


def _moving_mean(x: np.ndarray, width: int) -> np.ndarray:
    if width <= 1 or len(x) == 0:
        return x.astype(np.float64, copy=False)
    cs = np.empty(len(x) + 1, dtype=np.float64)
    cs[0] = 0.0
    np.cumsum(x, dtype=np.float64, out=cs[1:])
    half = width // 2
    idx = np.arange(len(x))
    lo = np.maximum(0, idx - half)
    hi = np.minimum(len(x), lo + width)
    return (cs[hi] - cs[lo]) / np.maximum(1, hi - lo)


def _detect_band_attacks(
    pcm: np.ndarray,
    rate: int,
    band_name: str,
    limits: tuple[float, float],
) -> list[dict]:
    low_hz, high_hz = limits
    if high_hz >= rate / 2.0 or len(pcm) < max(32, round(rate * 0.05)):
        return []
    # Use causal 2nd-order Butterworth for zero pre-ringing so rising-edge refinement
    # never shifts onsets earlier than the true physical attack.
    sos = butter(2, [low_hz, high_hz], btype="bandpass", fs=rate, output="sos")
    filtered = sosfilt(sos, pcm, axis=0)
    # Average channel power so anti-phase stereo retains its full energy.
    power = np.mean(filtered**2, axis=1)
    win = max(1, round(rate * 0.010))
    hop = max(1, round(rate * 0.002))
    rms_full = np.sqrt(np.maximum(0.0, _moving_mean(power, win)))
    env = rms_full[::hop]
    if len(env) < 4:
        return []

    global_max = float(np.max(env))
    if global_max < _QUIET_AMP:
        return []

    flux = np.maximum(0.0, np.diff(env, prepend=env[0]))
    flux_max = float(np.max(flux))
    if flux_max <= 0.0:
        return []

    med_flux = float(np.median(flux))
    threshold = max(_QUIET_AMP * 0.25, med_flux * 3.0 + 0.08 * flux_max)
    min_dist = max(1, round(_MIN_SPACING_SEC[band_name] * rate / hop))

    # Pick local maxima above threshold separated by min_dist hops.
    candidates = np.flatnonzero(flux >= threshold)
    peaks: list[int] = []
    for idx in candidates:
        left = max(0, int(idx) - 2)
        right = min(len(flux), int(idx) + 3)
        if flux[idx] < np.max(flux[left:right]):
            continue
        if peaks and (int(idx) - peaks[-1]) < min_dist:
            if flux[idx] > flux[peaks[-1]]:
                peaks[-1] = int(idx)
        else:
            peaks.append(int(idx))

    if not peaks:
        return []

    # Refine each peak backward to the earliest rising transient edge in native frames.
    fine_win = max(1, round(rate * 0.002))
    fine_env = np.sqrt(np.maximum(0.0, _moving_mean(power, fine_win)))
    pre_frames = round(rate * 0.025)
    post_frames = round(rate * 0.008)

    raw_events: list[tuple[int, float]] = []
    for p_hop in peaks:
        center = min(len(fine_env) - 1, p_hop * hop)
        lo = max(0, center - pre_frames)
        hi = min(len(fine_env), center + post_frames + 1)
        seg = fine_env[lo:hi]
        if len(seg) == 0:
            continue
        local_rel_peak = int(np.argmax(seg))
        peak_amp = float(seg[local_rel_peak])
        if peak_amp < _QUIET_AMP:
            continue
        edge_thresh = 0.15 * peak_amp
        edge_rel = local_rel_peak
        while edge_rel > 0 and seg[edge_rel - 1] >= edge_thresh:
            edge_rel -= 1
        frame_pos = lo + edge_rel
        if raw_events and (frame_pos - raw_events[-1][0]) < round(_MIN_SPACING_SEC[band_name] * rate):
            if peak_amp > raw_events[-1][1]:
                raw_events[-1] = (frame_pos, peak_amp)
        else:
            raw_events.append((frame_pos, peak_amp))

    if not raw_events:
        return []

    max_event_amp = max(amp for _, amp in raw_events)
    events = []
    for frame_pos, peak_amp in raw_events:
        rel = peak_amp / max_event_amp if max_event_amp > 0.0 else 0.0
        events.append(
            {
                "frame": int(frame_pos),
                "band": band_name,
                "strength_relative": round(float(rel), 6),
                "peak_dbfs": round(float(20.0 * math.log10(max(peak_amp, 1e-12))), 4),
                "edge_method": EDGE_METHOD,
                "normalization_scope": NORMALIZATION_SCOPE,
            }
        )
    return events


def _estimate_window_bpm(times: np.ndarray, min_bpm: float = 55.0, max_bpm: float = 210.0) -> float | None:
    if len(times) < 5:
        return None
    diffs = []
    for step in (1, 2, 3):
        if len(times) > step:
            d = times[step:] - times[:-step]
            valid = d[(d >= 60.0 / max_bpm) & (d <= 60.0 / min_bpm)]
            if len(valid):
                diffs.append(valid)
    if not diffs:
        return None
    all_d = np.concatenate(diffs)
    if len(all_d) < 4:
        return None
    # Histogram in BPM space with 0.5 BPM bins.
    bpms = 60.0 / all_d
    edges = np.arange(min_bpm, max_bpm + 0.5, 0.5)
    hist, _ = np.histogram(bpms, bins=edges)
    # Smooth slightly across adjacent 0.5 BPM bins.
    smooth = np.convolve(hist, [0.25, 0.5, 0.25], mode="same")
    best_bin = int(np.argmax(smooth))
    if smooth[best_bin] < 2.0:
        return None
    center_bpm = float(edges[best_bin] + 0.25)
    near = bpms[np.abs(bpms - center_bpm) <= 2.5]
    if len(near) < 3:
        return None
    return float(np.median(near))


def _fold_to_club_range(bpm: float, bpm_hint: float | None = None) -> float:
    if bpm_hint is not None:
        best = bpm
        best_err = abs(bpm - bpm_hint)
        for mult in (0.5, 2.0 / 3.0, 0.75, 1.0, 4.0 / 3.0, 1.5, 2.0):
            cand = bpm * mult
            if 30.0 <= cand <= 360.0 and abs(cand - bpm_hint) < best_err:
                best = cand
                best_err = abs(cand - bpm_hint)
        return best
    while bpm < 75.0:
        bpm *= 2.0
    while bpm > 192.0:
        bpm *= 0.5
    return bpm


_METRICAL_RATIOS = (0.5, 2.0 / 3.0, 0.75, 1.0, 4.0 / 3.0, 1.5, 2.0)


def _phasor_coherence_grid(
    times: np.ndarray,
    weights: np.ndarray,
    cand_bpms: np.ndarray,
    *,
    window_sec: float | None = None,
) -> np.ndarray:
    """Vectorized complex-phasor coherence R(bpm) in [0, 1], optionally averaged over overlapping windows."""
    if len(times) < 3 or len(cand_bpms) == 0:
        return np.zeros(len(cand_bpms), dtype=np.float64)
    w = np.maximum(weights, 1e-6)
    freqs = cand_bpms / 60.0
    if window_sec is None or (times[-1] - times[0]) <= window_sec * 1.25:
        phases = 2.0 * math.pi * np.outer(freqs, times)
        c = np.cos(phases) @ w
        s = np.sin(phases) @ w
        return np.hypot(c, s) / max(float(np.sum(w)), 1e-12)

    t0 = float(times[0])
    t_end = float(times[-1])
    step = 0.5 * window_sec
    acc = np.zeros(len(cand_bpms), dtype=np.float64)
    n_win = 0
    cur = t0
    while cur < t_end - 0.25 * window_sec:
        mask = (times >= cur) & (times < cur + window_sec)
        if int(np.sum(mask)) >= 4:
            seg_t = times[mask]
            seg_w = w[mask]
            phases = 2.0 * math.pi * np.outer(freqs, seg_t)
            c = np.cos(phases) @ seg_w
            s = np.sin(phases) @ seg_w
            acc += np.hypot(c, s) / max(float(np.sum(seg_w)), 1e-12)
            n_win += 1
        cur += step
    if n_win == 0:
        return _phasor_coherence_grid(times, w, cand_bpms, window_sec=None)
    return acc / float(n_win)


def _refine_bpm_complex_phasor(
    kick_times: np.ndarray,
    kick_weights: np.ndarray,
    snare_times: np.ndarray,
    snare_weights: np.ndarray,
    seed_bpm: float,
    *,
    drift_class: str = "constant_grid",
    search_half_width: float = 2.2,
) -> tuple[float, float]:
    """Refine a candidate BPM to ~0.002 BPM via joint kick+snare complex-phasor coherence."""
    if len(kick_times) < 4:
        return float(seed_bpm), 0.0
    if len(snare_times) >= 4:
        joint_t = np.concatenate([kick_times, snare_times])
        joint_w = np.concatenate([kick_weights, 0.55 * snare_weights])
        order = np.argsort(joint_t)
        joint_t = joint_t[order]
        joint_w = joint_w[order]
    else:
        joint_t = kick_times
        joint_w = kick_weights

    win_sec = None if drift_class == "constant_grid" else 30.0
    lo = max(25.0, float(seed_bpm) - search_half_width)
    hi = min(380.0, float(seed_bpm) + search_half_width)
    coarse = np.linspace(lo, hi, max(45, round((hi - lo) / 0.05) + 1))
    c_scores = _phasor_coherence_grid(joint_t, joint_w, coarse, window_sec=win_sec)
    use_split = False
    if len(snare_times) >= 4 and float(np.max(c_scores)) < 0.25:
        use_split = True
        r_kick_c = _phasor_coherence_grid(kick_times, kick_weights, coarse, window_sec=win_sec)
        r_snare_c = _phasor_coherence_grid(snare_times, snare_weights, coarse, window_sec=win_sec)
        c_scores = np.maximum(c_scores, 0.65 * r_kick_c + 0.35 * r_snare_c)
    best_coarse = float(coarse[int(np.argmax(c_scores))])

    f_lo = max(25.0, best_coarse - 0.12)
    f_hi = min(380.0, best_coarse + 0.12)
    fine = np.linspace(f_lo, f_hi, 121)
    f_scores = _phasor_coherence_grid(joint_t, joint_w, fine, window_sec=win_sec)
    if use_split:
        r_kick_f = _phasor_coherence_grid(kick_times, kick_weights, fine, window_sec=win_sec)
        r_snare_f = _phasor_coherence_grid(snare_times, snare_weights, fine, window_sec=win_sec)
        f_scores = np.maximum(f_scores, 0.65 * r_kick_f + 0.35 * r_snare_f)
    best_idx = int(np.argmax(f_scores))
    return float(fine[best_idx]), float(f_scores[best_idx])


def _classify_drift(
    kick_times: np.ndarray,
    duration_sec: float,
    bpm_hint: float | None,
    *,
    kick_weights: np.ndarray | None = None,
    snare_times: np.ndarray | None = None,
    snare_weights: np.ndarray | None = None,
    ref_bpm: float | None = None,
) -> tuple[str, list[float]]:
    if len(kick_times) < 4:
        return "unresolved", []
    if duration_sec < 24.0:
        return "constant_grid", []

    if ref_bpm is not None and math.isfinite(ref_bpm) and 30.0 <= ref_bpm <= 360.0:
        kw = kick_weights if kick_weights is not None else np.ones(len(kick_times), dtype=np.float64)
        if snare_times is not None and len(snare_times) >= 4:
            sw = snare_weights if snare_weights is not None else np.ones(len(snare_times), dtype=np.float64)
            jt = np.concatenate([kick_times, snare_times])
            jw = np.concatenate([kw, 0.55 * sw])
            ord_idx = np.argsort(jt)
            jt = jt[ord_idx]
            jw = jw[ord_idx]
        else:
            jt = kick_times
            jw = kw

        win_sec = 20.0
        step_sec = 10.0
        scan = np.linspace(max(25.0, ref_bpm - 4.5), min(380.0, ref_bpm + 4.5), 91)
        local_bpms: list[float] = []
        t = 0.0
        while t + win_sec <= duration_sec + 1e-6:
            mask = (jt >= t) & (jt < t + win_sec)
            if int(np.sum(mask)) >= 5:
                scores = _phasor_coherence_grid(jt[mask], jw[mask], scan, window_sec=None)
                best_i = int(np.argmax(scores))
                if float(scores[best_i]) >= 0.55:
                    local_bpms.append(float(scan[best_i]))
            t += step_sec
        if len(local_bpms) < 3:
            return "constant_grid", local_bpms
        aligned = list(local_bpms)
    else:
        win_sec = 20.0
        step_sec = 10.0
        local_bpms = []
        t = 0.0
        while t + win_sec <= duration_sec + 1e-6:
            seg = kick_times[(kick_times >= t) & (kick_times < t + win_sec)]
            est = _estimate_window_bpm(seg)
            if est is not None:
                local_bpms.append(_fold_to_club_range(est, bpm_hint))
            t += step_sec
        if len(local_bpms) < 3:
            return "constant_grid", local_bpms
        ref = float(median(local_bpms))
        aligned = [
            min((b * m for m in _METRICAL_RATIOS), key=lambda c: abs(c - ref))
            for b in local_bpms
        ]

    if len(aligned) >= 4:
        smoothed = [
            float(median(aligned[max(0, i - 1) : min(len(aligned), i + 2)]))
            for i in range(len(aligned))
        ]
    else:
        smoothed = list(aligned)
    span = max(smoothed) - min(smoothed)
    if span <= 1.2:
        return "constant_grid", aligned
    diffs = np.diff(smoothed)
    max_step = float(np.max(np.abs(diffs)))
    same_sign = abs(sum(1 if d > 0.1 else (-1 if d < -0.1 else 0) for d in diffs))
    if same_sign >= max(2, len(diffs) // 2) and max_step < span * 0.7:
        return "live_rubato", aligned
    return "piecewise_drift", aligned


def _fit_candidate_grid(
    kick_times: np.ndarray,
    kick_weights: np.ndarray,
    snare_times: np.ndarray,
    snare_weights: np.ndarray,
    initial_bpm: float,
    rate: int,
    total_frames: int,
    drift_class: str,
    beats_per_bar: int,
) -> dict:
    # Complex-phasor joint kick+snare refinement runs before drift gating so
    # syncopated, broken-beat, and live-drummer tracks never stall on coarse 0.5 BPM bins.
    phasor_bpm, _ = _refine_bpm_complex_phasor(
        kick_times,
        kick_weights,
        snare_times,
        snare_weights,
        initial_bpm,
        drift_class=drift_class,
    )
    period = 60.0 / phasor_bpm
    # Phase estimation across leading 30s, whole track, and second half via wrapped-phase
    # histograms (never circular-mean bypass, which locks bimodal rhythms onto empty midpoints).
    lead_mask = kick_times <= (kick_times[0] + 30.0)
    lead_t = kick_times[lead_mask] if int(np.sum(lead_mask)) >= 4 else kick_times
    lead_w = kick_weights[lead_mask] if int(np.sum(lead_mask)) >= 4 else kick_weights
    if len(snare_times) >= 4:
        s_lead_mask = snare_times <= (kick_times[0] + 30.0)
        s_lt = snare_times[s_lead_mask] if int(np.sum(s_lead_mask)) >= 4 else snare_times
        s_lw = snare_weights[s_lead_mask] if int(np.sum(s_lead_mask)) >= 4 else snare_weights
    else:
        s_lt = snare_times
        s_lw = snare_weights

    def _hist_peaks(
        k_t: np.ndarray,
        k_w: np.ndarray,
        s_t: np.ndarray,
        s_w: np.ndarray,
    ) -> list[float]:
        if len(s_t) >= 4:
            h_t = np.concatenate([k_t, s_t])
            h_w = np.concatenate([k_w, 0.75 * s_w])
        else:
            h_t = k_t
            h_w = k_w
        if len(h_t) == 0:
            return []
        rem = ((h_t + 0.5 * period) % period) - 0.5 * period
        n_bins = max(16, round(period / 0.008))
        hist, edges = np.histogram(rem, bins=n_bins, range=(-0.5 * period, 0.5 * period), weights=h_w)
        smooth = np.roll(hist, 1) * 0.25 + hist * 0.5 + np.roll(hist, -1) * 0.25
        peaks: list[float] = []
        for idx in np.argsort(-smooth, kind="mergesort"):
            b_idx = int(idx)
            center = 0.5 * (edges[b_idx] + edges[b_idx + 1])
            dist = ((rem - center + 0.5 * period) % period) - 0.5 * period
            near = np.abs(dist) <= min(0.030, 0.14 * period)
            cand_o = (center + float(np.median(dist[near]))) % period if np.any(near) else (center % period)
            if all(
                abs(((cand_o - prev_o + 0.5 * period) % period) - 0.5 * period) >= 0.08 * period
                for prev_o in peaks
            ):
                peaks.append(cand_o)
                if len(peaks) >= 4:
                    break
        return peaks

    cand_origins: list[float] = []
    window_sets: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = [
        (lead_t, lead_w, s_lt, s_lw),
        (kick_times, kick_weights, snare_times, snare_weights),
    ]
    mid_t = 0.5 * float(kick_times[0] + kick_times[-1])
    late_k_mask = kick_times >= mid_t
    if int(np.sum(late_k_mask)) >= 4 and int(np.sum(late_k_mask)) < len(kick_times):
        late_s_mask = snare_times >= mid_t
        window_sets.append(
            (
                kick_times[late_k_mask],
                kick_weights[late_k_mask],
                snare_times[late_s_mask] if int(np.sum(late_s_mask)) >= 4 else snare_times,
                snare_weights[late_s_mask] if int(np.sum(late_s_mask)) >= 4 else snare_weights,
            )
        )
    for w_kt, w_kw, w_st, w_sw in window_sets:
        for cand_o in _hist_peaks(w_kt, w_kw, w_st, w_sw):
            if all(
                abs(((cand_o - prev_o + 0.5 * period) % period) - 0.5 * period) >= 0.004 * period
                for prev_o in cand_origins
            ):
                cand_origins.append(cand_o)

    if cand_origins:
        half_shift = (cand_origins[0] + 0.5 * period) % period
        if all(
            abs(((half_shift - prev_o + 0.5 * period) % period) - 0.5 * period) >= 0.004 * period
            for prev_o in cand_origins
        ):
            cand_origins.append(half_shift)
    else:
        cand_origins = [0.0]

    best_origin = cand_origins[0]
    best_phase_key = (-1.0, -1.0, -1000.0)
    k_eval_t = kick_times if drift_class == "constant_grid" else lead_t
    k_eval_w = kick_weights if drift_class == "constant_grid" else lead_w
    kw_tot = max(float(np.sum(k_eval_w)), 1e-12)
    s_eval_t = snare_times if drift_class == "constant_grid" else s_lt
    s_eval_w = snare_weights if drift_class == "constant_grid" else s_lw
    sw_tot = max(float(np.sum(s_eval_w)), 1e-12)
    for cand_o in cand_origins:
        eval_p = period
        eval_o = cand_o
        if drift_class == "constant_grid":
            for tol_sec in (min(0.045, 0.22 * eval_p), min(0.025, 0.15 * eval_p)):
                idxs = np.round((kick_times - eval_o) / eval_p)
                resids = kick_times - (eval_o + idxs * eval_p)
                inliers = np.abs(resids) <= tol_sec
                if int(np.sum(inliers)) < 6:
                    break
                x = idxs[inliers]
                y = kick_times[inliers]
                w = kick_weights[inliers]
                if float(np.ptp(x)) < 2.0:
                    break
                w_sum = float(np.sum(w))
                x_bar = float(np.sum(w * x) / w_sum)
                y_bar = float(np.sum(w * y) / w_sum)
                denom = float(np.sum(w * (x - x_bar) ** 2))
                if denom > 0.0:
                    slope = float(np.sum(w * (x - x_bar) * (y - y_bar)) / denom)
                    if 0.96 * eval_p <= slope <= 1.04 * eval_p:
                        eval_p = slope
                        eval_o = y_bar - eval_p * x_bar
        k_res_ms = np.abs(k_eval_t - (eval_o + np.round((k_eval_t - eval_o) / eval_p) * eval_p)) * 1000.0
        inl_mask = k_res_ms <= (18.0 if drift_class == "constant_grid" else 25.0)
        k_inl = float(np.sum(k_eval_w[inl_mask]) / kw_tot)
        k_med_ms = float(np.median(k_res_ms[inl_mask])) if np.any(inl_mask) else 999.0
        if len(snare_times) >= 4 and k_inl >= 0.10:
            s_res_ms = np.abs(s_eval_t - (eval_o + np.round((s_eval_t - eval_o) / eval_p) * eval_p)) * 1000.0
            s_inl = float(np.sum(s_eval_w[s_res_ms <= 25.0]) / sw_tot)
            phase_sc = k_inl + 0.55 * s_inl
        else:
            phase_sc = k_inl
        phase_key = (round(phase_sc, 6), round(k_inl, 6), -round(k_med_ms, 3))
        if phase_key > best_phase_key:
            best_phase_key = phase_key
            best_origin = cand_o
    origin = best_origin

    # Two-pass weighted OLS refinement over inlier beat indices for constant grids.
    refined_bpm = phasor_bpm
    if drift_class == "constant_grid":
        for tol_sec in (min(0.045, 0.22 * period), min(0.025, 0.15 * period)):
            indices = np.round((kick_times - origin) / period)
            resids = kick_times - (origin + indices * period)
            inliers = np.abs(resids) <= tol_sec
            if int(np.sum(inliers)) < 6:
                break
            x = indices[inliers]
            y = kick_times[inliers]
            w = kick_weights[inliers]
            if float(np.ptp(x)) < 2.0:
                break
            w_sum = float(np.sum(w))
            x_bar = float(np.sum(w * x) / w_sum)
            y_bar = float(np.sum(w * y) / w_sum)
            denom = float(np.sum(w * (x - x_bar) ** 2))
            if denom > 0.0:
                slope = float(np.sum(w * (x - x_bar) * (y - y_bar)) / denom)
                if 0.96 * period <= slope <= 1.04 * period:
                    period = slope
                    origin = y_bar - period * x_bar
                    refined_bpm = 60.0 / period

    # Wrap origin into [0, period)
    origin = origin % period
    origin_frame = max(0, min(total_frames - 1, round(origin * rate)))
    origin_sec = origin_frame / rate

    # Measure final residuals against kick attacks.
    final_indices = np.round((kick_times - origin_sec) / period)
    final_resids_ms = np.abs(kick_times - (origin_sec + final_indices * period)) * 1000.0
    close_mask = final_resids_ms <= min(40.0, 0.25 * period * 1000.0)
    inlier_mask = final_resids_ms <= 15.0
    inlier_fraction = float(np.mean(inlier_mask)) if len(final_resids_ms) else 0.0

    measured = final_resids_ms[close_mask] if np.any(close_mask) else final_resids_ms
    med_ms = float(np.median(measured)) if len(measured) else 0.0
    p95_ms = float(np.percentile(measured, 95)) if len(measured) else 0.0
    max_ms = float(np.max(measured)) if len(measured) else 0.0

    # Bar-rotation slot energy shares (never certifying beat 1).
    kick_slots = np.zeros(beats_per_bar, dtype=np.float64)
    for t_val, w_val, r_ms in zip(kick_times, kick_weights, final_resids_ms):
        if r_ms <= 25.0:
            slot = round((t_val - origin_sec) / period) % beats_per_bar
            kick_slots[slot] += float(w_val)
    kick_total = float(np.sum(kick_slots))
    kick_shares = [round(float(v / kick_total), 4) if kick_total > 0 else 0.0 for v in kick_slots]

    snare_slots = np.zeros(beats_per_bar, dtype=np.float64)
    if len(snare_times):
        s_idx = np.round((snare_times - origin_sec) / period)
        s_res_ms = np.abs(snare_times - (origin_sec + s_idx * period)) * 1000.0
        for idx_val, w_val, r_ms in zip(s_idx, snare_weights, s_res_ms):
            if r_ms <= 30.0:
                snare_slots[int(idx_val) % beats_per_bar] += float(w_val)
    snare_total = float(np.sum(snare_slots))
    snare_shares = [round(float(v / snare_total), 4) if snare_total > 0 else 0.0 for v in snare_slots]

    rotations = []
    for k in range(beats_per_bar):
        rotations.append(
            {
                "bar_offset_beats": k,
                "kick_beat_shares": [kick_shares[(k + i) % beats_per_bar] for i in range(beats_per_bar)],
                "snare_beat_shares": [snare_shares[(k + i) % beats_per_bar] for i in range(beats_per_bar)],
            }
        )

    return {
        "bpm": round(float(refined_bpm), 4),
        "origin_frame": origin_frame,
        "origin_seconds": round(float(origin_sec), 6),
        "median_residual_ms": round(med_ms, 3),
        "p95_residual_ms": round(p95_ms, 3),
        "max_residual_ms": round(max_ms, 3),
        "inlier_fraction": round(inlier_fraction, 4),
        "drift_class": drift_class,
        "beats_per_bar": beats_per_bar,
        "bar_phase_status": "unresolved",
        "automatic_edit_authorized": False,
        "bar_rotations": rotations,
    }


def reconcile_grid_hypotheses(
    kick_events: list[dict],
    snare_events: list[dict],
    sample_rate: int,
    total_frames: int,
    *,
    bpm_hint: float | None = None,
    style_family: str | None = None,
    beats_per_bar: int = 4,
) -> list[dict]:
    """Reconcile whole-recording grid hypotheses from drum-band attack measurements."""
    if style_family not in _VALID_STYLES:
        raise PocketError(f"Unsupported style_family: {style_family}")
    if bpm_hint is not None and (
        type(bpm_hint) not in (int, float) or not math.isfinite(bpm_hint) or not 20.0 <= bpm_hint <= 400.0
    ):
        raise PocketError("bpm_hint must be a finite number in [20, 400]")
    if type(beats_per_bar) is not int or not 2 <= beats_per_bar <= 12:
        raise PocketError("beats_per_bar must be an integer in [2, 12]")
    if len(kick_events) < 4:
        return []

    kick_times = np.array([e["frame"] / sample_rate for e in kick_events], dtype=np.float64)
    kick_weights = np.array([e["strength_relative"] for e in kick_events], dtype=np.float64)
    snare_times = np.array([e["frame"] / sample_rate for e in snare_events], dtype=np.float64)
    snare_weights = np.array([e["strength_relative"] for e in snare_events], dtype=np.float64)
    duration_sec = total_frames / sample_rate

    # 1. Estimate nominal 1x pulse first using joint kick+snare windowed phasor sweep + IOI seeds.
    base_est = _estimate_window_bpm(kick_times)
    if len(snare_times) >= 4:
        jt = np.concatenate([kick_times, snare_times])
        jw = np.concatenate([kick_weights, 0.55 * snare_weights])
        ord_idx = np.argsort(jt)
        jt, jw = jt[ord_idx], jw[ord_idx]
    else:
        jt, jw = kick_times, kick_weights

    seed_pool: list[tuple[float, float]] = []
    if bpm_hint is not None:
        seed_pool.append((float(bpm_hint), 0.0))
        if base_est is not None:
            seed_pool.append((_fold_to_club_range(base_est, bpm_hint), 0.01))
        max_hint_mult_bpm = 360.0 if float(bpm_hint) > 205.0 else 205.0
        for mult in (0.5, 0.75, 1.5, 2.0, 4.0 / 3.0, 2.0 / 3.0):
            cand_h = float(bpm_hint) * mult
            if 30.0 <= cand_h <= max_hint_mult_bpm:
                seed_pool.append((cand_h, 0.03))
    if base_est is not None:
        raw_folded = _fold_to_club_range(base_est, None)
        seed_pool.append((raw_folded, 0.0))
        for mult in (0.5, 0.75, 1.5, 2.0, 4.0 / 3.0, 2.0 / 3.0):
            seed_pool.append((_fold_to_club_range(raw_folded * mult, None), 0.02))
    if len(snare_times) >= 4:
        joint_est = _estimate_window_bpm(jt)
        if joint_est is not None:
            jf = _fold_to_club_range(joint_est, None)
            seed_pool.append((jf, 0.015))
            for mult in (0.5, 0.75, 1.5, 2.0):
                seed_pool.append((_fold_to_club_range(jf * mult, None), 0.03))

    if not seed_pool:
        return []

    cand_records: list[dict] = []
    seen_cands: list[float] = []
    for cand_seed, prior_pen in seed_pool:
        c_bpm = float(cand_seed)
        if any(abs(c_bpm - prev) < 0.8 for prev in seen_cands):
            continue
        seen_cands.append(c_bpm)
        refined_c, phasor_r = _refine_bpm_complex_phasor(
            kick_times,
            kick_weights,
            snare_times,
            snare_weights,
            c_bpm,
            drift_class="live_rubato",
            search_half_width=1.5,
        )
        c_fit = _fit_candidate_grid(
            kick_times,
            kick_weights,
            snare_times,
            snare_weights,
            refined_c,
            sample_rate,
            total_frames,
            "live_rubato",
            beats_per_bar,
        )
        fit_bpm = float(c_fit["bpm"])
        p_c = 60.0 / fit_bpm
        orig_c = float(c_fit["origin_seconds"])
        sub2_step = p_c / 2.0
        sub2_err_ms = np.abs((kick_times - orig_c) - np.round((kick_times - orig_c) / sub2_step) * sub2_step) * 1000.0
        w_tot = max(float(np.sum(kick_weights)), 1e-9)
        subdiv2_inlier = float(np.sum(kick_weights[sub2_err_ms <= max(16.0, 90.0 * sub2_step)]) / w_tot)
        sub_step = p_c / 4.0
        sub_err_ms = np.abs((kick_times - orig_c) - np.round((kick_times - orig_c) / sub_step) * sub_step) * 1000.0
        subdiv4_inlier = float(np.sum(kick_weights[sub_err_ms <= max(14.0, 120.0 * sub_step)]) / w_tot)
        if len(snare_times) >= 4:
            sn_err_ms = np.abs((snare_times - orig_c) - np.round((snare_times - orig_c) / p_c) * p_c) * 1000.0
            sw_tot = max(float(np.sum(snare_weights)), 1e-9)
            snare_inlier = float(np.sum(snare_weights[sn_err_ms <= 22.0]) / sw_tot)
        else:
            snare_inlier = float(c_fit["inlier_fraction"])
        k_span_lo = math.floor((float(kick_times[0]) - orig_c) / p_c)
        k_span_hi = math.ceil((float(kick_times[-1]) - orig_c) / p_c)
        n_span_beats = max(1, k_span_hi - k_span_lo + 1)
        k_beat_idx = np.round((kick_times - orig_c) / p_c)
        k_beat_err = np.abs(kick_times - (orig_c + k_beat_idx * p_c))
        on_beat_idx = k_beat_idx[k_beat_err <= 0.030].astype(np.int64)
        beat_occ = min(1.0, len(set(on_beat_idx.tolist())) / float(n_span_beats))
        cand_records.append(
            {
                "bpm": fit_bpm,
                "phasor_r": float(phasor_r),
                "inlier": float(c_fit["inlier_fraction"]),
                "subdiv2": subdiv2_inlier,
                "subdiv4": subdiv4_inlier,
                "snare_inlier": snare_inlier,
                "beat_occ": beat_occ,
                "prior_pen": prior_pen,
            }
        )

    strong_low_pulses = [
        c
        for c in cand_records
        if c["bpm"] < 160.0
        and (
            (c["inlier"] >= 0.70 and c["snare_inlier"] >= 0.70 and c["beat_occ"] >= 0.70)
            or (c["inlier"] >= 0.85 and c["beat_occ"] >= 0.85)
        )
    ]
    has_strong_low_pulse = bool(strong_low_pulses)
    best_pulse = cand_records[0]["bpm"]
    best_pulse_score = -1e9
    is_fast_style = style_family in ("jungle", "footwork", "singeli")
    hint_tol = max(2.5, 0.03 * float(bpm_hint)) if bpm_hint is not None else 0.0
    for cand in cand_records:
        fit_bpm = cand["bpm"]
        matches_hint = (
            bpm_hint is not None
            and abs(fit_bpm - float(bpm_hint)) <= hint_tol
            and (cand["inlier"] >= 0.20 or cand["phasor_r"] >= 0.45)
        )
        hint_bonus = 0.18 if matches_hint else 0.0
        if matches_hint:
            range_pen = 0.0
        elif fit_bpm >= 230.0:
            range_pen = 0.78
        elif fit_bpm > 205.0:
            range_pen = 0.45
        elif fit_bpm < 72.0 or fit_bpm > 195.0:
            range_pen = 0.06
        else:
            range_pen = 0.0
        double_low_pen = 0.0
        if (
            not is_fast_style
            and not matches_hint
            and fit_bpm >= 145.0
            and cand["beat_occ"] <= 0.60
            and any(
                low["bpm"] >= 72.0
                and low["inlier"] >= 0.85
                and low["beat_occ"] >= 0.85
                and abs(fit_bpm / low["bpm"] - 2.0) <= 0.05
                for low in strong_low_pulses
            )
        ):
            double_low_pen = 0.40 if style_family == "four_on_floor" else 0.36
        high_prior = 0.0
        if (
            160.0 <= fit_bpm <= 190.0
            and style_family != "four_on_floor"
            and (not has_strong_low_pulse or is_fast_style)
            and (
                (
                    cand["subdiv4"] >= 0.65
                    and cand["inlier"] >= 0.18
                    and (cand["snare_inlier"] >= 0.45 or len(snare_times) < 4)
                )
                or (is_fast_style and cand["inlier"] >= 0.30 and cand["snare_inlier"] >= 0.70)
            )
        ):
            high_prior = 0.20 if is_fast_style else 0.16
        p_score = (
            0.35 * cand["phasor_r"]
            + 0.20 * cand["inlier"]
            + 0.10 * cand["subdiv2"]
            + 0.05 * cand["subdiv4"]
            + 0.20 * cand["snare_inlier"]
            + 0.10 * cand["beat_occ"]
            + high_prior
            + hint_bonus
            - cand["prior_pen"]
            - range_pen
            - double_low_pen
        )
        if p_score > best_pulse_score:
            best_pulse_score = p_score
            best_pulse = fit_bpm
    base_bpm = best_pulse

    # 2. Classify drift around the resolved nominal pulse so syncopation/breakdowns do not trigger false drift.
    drift_class, local_bpms = _classify_drift(
        kick_times,
        duration_sec,
        bpm_hint,
        kick_weights=kick_weights,
        snare_times=snare_times,
        snare_weights=snare_weights,
        ref_bpm=base_bpm,
    )

    families: list[tuple[str, float]] = [("1x", base_bpm)]
    if base_bpm * 0.5 >= 30.0:
        families.append(("1/2x", base_bpm * 0.5))
    if base_bpm * 2.0 <= 360.0:
        families.append(("2x", base_bpm * 2.0))
    if base_bpm * (4.0 / 3.0) <= 360.0:
        families.append(("4:3", base_bpm * (4.0 / 3.0)))

    hypotheses = []
    strong_1x_low = False
    for family, cand_bpm in families:
        fit = _fit_candidate_grid(
            kick_times,
            kick_weights,
            snare_times,
            snare_weights,
            cand_bpm,
            sample_rate,
            total_frames,
            drift_class,
            beats_per_bar,
        )
        _, fam_phasor_r = _refine_bpm_complex_phasor(
            kick_times,
            kick_weights,
            snare_times,
            snare_weights,
            float(fit["bpm"]),
            drift_class=drift_class,
            search_half_width=0.15,
        )
        if family == "1x" and fit["bpm"] < 155.0 and fit["inlier_fraction"] >= 0.85:
            p_1x = 60.0 / float(fit["bpm"])
            orig_1x = float(fit["origin_seconds"])
            k_span_lo_1x = math.floor((float(kick_times[0]) - orig_1x) / p_1x)
            k_span_hi_1x = math.ceil((float(kick_times[-1]) - orig_1x) / p_1x)
            n_span_1x = max(1, k_span_hi_1x - k_span_lo_1x + 1)
            k_idx_1x = np.round((kick_times - orig_1x) / p_1x)
            k_err_1x = np.abs(kick_times - (orig_1x + k_idx_1x * p_1x))
            on_1x = k_idx_1x[k_err_1x <= 0.030].astype(np.int64)
            occ_1x = min(1.0, len(set(on_1x.tolist())) / float(n_span_1x))
            if occ_1x >= 0.85:
                strong_1x_low = True
        if family == "2x":
            if fit["bpm"] >= 230.0:
                density_penalty = 0.78
            elif fit["bpm"] > 195.0:
                density_penalty = 0.68
            elif fit["bpm"] > 175.0:
                density_penalty = 0.25
            else:
                density_penalty = 0.18
            if strong_1x_low and not is_fast_style:
                density_penalty = max(density_penalty, 0.35)
        elif family == "4:3":
            if fit["bpm"] >= 230.0:
                density_penalty = 0.78
            elif fit["bpm"] > 195.0:
                density_penalty = 0.45
            elif fit["bpm"] > 165.0:
                density_penalty = 0.12
            else:
                density_penalty = 0.06
        elif family == "1/2x":
            density_penalty = 0.08 if fit["bpm"] < 65.0 else 0.02
        else:
            density_penalty = 0.0
        if drift_class == "constant_grid":
            if len(snare_times) >= 4:
                p_f = 60.0 / float(fit["bpm"])
                orig_f = float(fit["origin_seconds"])
                sn_err_ms = np.abs((snare_times - orig_f) - np.round((snare_times - orig_f) / p_f) * p_f) * 1000.0
                sw_tot = max(float(np.sum(snare_weights)), 1e-9)
                fam_snare_inlier = float(np.sum(snare_weights[sn_err_ms <= 22.0]) / sw_tot)
                base_support = 0.70 * float(fit["inlier_fraction"]) + 0.30 * fam_snare_inlier
            else:
                base_support = float(fit["inlier_fraction"])
        else:
            base_support = 0.65 * float(fam_phasor_r) + 0.35 * float(fit["inlier_fraction"])
        density_adjusted_score = round(float(base_support - density_penalty), 4)
        hypotheses.append(
            {
                "candidate_id": f"grid:{family}",
                "counting_family": family,
                "density_penalty": round(float(density_penalty), 4),
                "density_adjusted_score": density_adjusted_score,
                "phasor_coherence": round(float(fam_phasor_r), 4),
                **({"style_family": style_family} if style_family is not None else {}),
                **({"local_window_bpms": [round(b, 3) for b in local_bpms]} if local_bpms else {}),
                **fit,
            }
        )

    # Rank by density-adjusted score first so 2x/4:3 cannot win solely by shortening the period,
    # then raw inlier support, tightest median residual, and 1x on exact ties.
    family_tie = {"1x": 0, "4:3": 1, "1/2x": 2, "2x": 3}
    hypotheses.sort(
        key=lambda h: (
            -h["density_adjusted_score"],
            -h["inlier_fraction"],
            h["median_residual_ms"],
            family_tie.get(h["counting_family"], 9),
        )
    )
    for rank, item in enumerate(hypotheses, start=1):
        item["rank"] = rank
    if hypotheses:
        hypotheses[0]["tempo_fold_check"] = check_tempo_fold_sanity(
            candidate_bpm=float(hypotheses[0]["bpm"]),
            kick_events=kick_events,
            snare_events=snare_events,
            sample_rate=sample_rate,
            total_frames=total_frames,
        )
    return hypotheses


def write_drum_band_grid(
    audio_path: str,
    source: dict,
    writer,
    *,
    bpm_hint: float | None = None,
    style_family: str | None = None,
    beats_per_bar: int = 4,
    preloaded_pcm: tuple[np.ndarray, int] | None = None,
) -> dict:
    """Measure drum-band attacks and write cross-crop grid hypotheses to an AURAL writer."""
    rate = source["sample_rate"]
    frames = source["frames"]
    channels = source.get("channels")
    if preloaded_pcm is None:
        pcm, read_rate = sf.read(audio_path, dtype="float64", always_2d=True)
        if read_rate != rate or len(pcm) != frames or (channels is not None and pcm.shape[1] != channels):
            raise PocketError("Decoded audio geometry does not match identified source")
    else:
        if not isinstance(preloaded_pcm, (tuple, list)) or len(preloaded_pcm) != 2:
            raise PocketError("preloaded_pcm must be a (pcm, sample_rate) pair")
        raw_pcm, read_rate = preloaded_pcm
        if isinstance(read_rate, bool) or not isinstance(read_rate, numbers.Integral):
            raise PocketError("Decoded audio geometry does not match identified source")
        read_rate = int(read_rate)
        arr = np.asarray(raw_pcm)
        if arr.dtype.kind != "f":
            raise PocketError("Preloaded PCM must be floating-point audio")
        if arr.ndim == 1 and (channels is None or channels == 1):
            arr = arr[:, None]
        if arr.ndim != 2 or arr.shape[1] < 1:
            raise PocketError("Decoded audio geometry does not match identified source")
        pcm = np.asarray(arr, dtype=np.float64)
        if read_rate != rate or len(pcm) != frames or (channels is not None and pcm.shape[1] != channels):
            raise PocketError("Decoded audio geometry does not match identified source")
    if not np.all(np.isfinite(pcm)):
        raise PocketError("Drum-band analysis requires finite audio samples")

    writer.cover("rhythm.attack", DRUM_BANDS_PRODUCER, 0, frames)
    by_band: dict[str, list[dict]] = {}
    for band_name, limits in DRUM_BANDS.items():
        events = _detect_band_attacks(pcm, rate, band_name, limits)
        by_band[band_name] = events
        for ev in events:
            pos = ev["frame"]
            payload = {k: v for k, v in ev.items() if k != "frame"}
            writer.record("rhythm.attack", DRUM_BANDS_PRODUCER, "measurement", pos, pos + 1, payload)

    hypotheses = reconcile_grid_hypotheses(
        by_band.get("kick_attack", []),
        by_band.get("snare_clap", []),
        rate,
        frames,
        bpm_hint=bpm_hint,
        style_family=style_family,
        beats_per_bar=beats_per_bar,
    )
    writer.cover(GRID_LAYER, GRID_RECONCILE_PRODUCER, 0, frames)
    for hyp in hypotheses:
        writer.record(GRID_LAYER, GRID_RECONCILE_PRODUCER, "hypothesis", 0, frames, hyp)

    phrase_hyp = _build_phrase_hypothesis(
        pcm,
        rate,
        frames,
        by_band.get("kick_attack", []),
        by_band.get("snare_clap", []),
        hypotheses[0] if hypotheses else None,
        beats_per_bar=beats_per_bar,
    )
    writer.cover(PHRASE_LAYER, PHRASE_PRODUCER, 0, frames)
    if phrase_hyp is not None:
        writer.record(PHRASE_LAYER, PHRASE_PRODUCER, "hypothesis", 0, frames, phrase_hyp)

    return {
        "drum_band_attacks": {band: len(evs) for band, evs in by_band.items()},
        "grid_layer": GRID_LAYER,
        "grid_hypotheses": len(hypotheses),
        "phrase_layer": PHRASE_LAYER,
        "phrase_hypothesis": phrase_hyp,
        "top_hypothesis": (
            {
                "candidate_id": hypotheses[0]["candidate_id"],
                "counting_family": hypotheses[0]["counting_family"],
                "bpm": hypotheses[0]["bpm"],
                "origin_frame": hypotheses[0]["origin_frame"],
                "median_residual_ms": hypotheses[0]["median_residual_ms"],
                "density_adjusted_score": hypotheses[0]["density_adjusted_score"],
                "drift_class": hypotheses[0]["drift_class"],
            }
            if hypotheses
            else None
        ),
    }


def _infer_backbeat_shift(
    snare_times: np.ndarray,
    snare_weights: np.ndarray,
    origin_sec: float,
    period: float,
) -> tuple[int, float, float, float]:
    even_energy = 0.0
    odd_energy = 0.0
    if len(snare_times):
        s_idx = np.round((snare_times - origin_sec) / period)
        s_res_ms = np.abs(snare_times - (origin_sec + s_idx * period)) * 1000.0
        for idx_val, w_val, r_ms in zip(s_idx, snare_weights, s_res_ms):
            if r_ms <= 35.0:
                if int(idx_val) % 2 == 0:
                    even_energy += float(w_val)
                else:
                    odd_energy += float(w_val)
    shift = 1 if (even_energy > 0.0 and even_energy > odd_energy * 1.15) else 0
    hi = max(even_energy, odd_energy)
    lo = min(even_energy, odd_energy)
    if hi <= 0.0:
        ratio = 1.0
    elif lo <= 1e-6:
        ratio = 99.0
    else:
        ratio = min(99.0, hi / lo)
    return shift, round(float(ratio), 4), round(float(even_energy), 4), round(float(odd_energy), 4)


def _build_phrase_hypothesis(
    pcm: np.ndarray,
    rate: int,
    frames: int,
    kick_events: list[dict],
    snare_events: list[dict],
    top_hypothesis: dict | None,
    *,
    beats_per_bar: int = 4,
) -> dict | None:
    if top_hypothesis is None:
        return None
    bpm = float(top_hypothesis["bpm"])
    if bpm <= 0.0:
        return None
    period = 60.0 / bpm
    origin_sec = float(top_hypothesis["origin_seconds"])
    kick_times = np.array([e["frame"] / rate for e in kick_events], dtype=np.float64)
    kick_weights = np.array([e["strength_relative"] for e in kick_events], dtype=np.float64)
    snare_times = np.array([e["frame"] / rate for e in snare_events], dtype=np.float64)
    snare_weights = np.array([e["strength_relative"] for e in snare_events], dtype=np.float64)
    shift, ratio, even_e, odd_e = _infer_backbeat_shift(snare_times, snare_weights, origin_sec, period)

    # Precompute cumulative low-end (35-160 Hz) and mid/high (400-8000 Hz) band power once so
    # structural step changes also break Beat-1 vs Beat-3 ties on symmetrical 4-on-the-floor grooves.
    cs_low: np.ndarray | None = None
    cs_mid: np.ndarray | None = None
    boundary_slots = np.zeros(beats_per_bar, dtype=np.float64)
    if rate > 400 and frames > round(rate * period * beats_per_bar * 4):
        sos_low = butter(2, [35.0, 160.0], btype="bandpass", fs=rate, output="sos")
        low = sosfilt(sos_low, pcm, axis=0)
        low_power = np.mean(low * low, axis=1)
        cs_low = np.empty(len(low_power) + 1, dtype=np.float64)
        cs_low[0] = 0.0
        np.cumsum(low_power, dtype=np.float64, out=cs_low[1:])

        hi_top = min(8000.0, rate * 0.45)
        sos_mid = butter(2, [400.0, hi_top], btype="bandpass", fs=rate, output="sos")
        mid = sosfilt(sos_mid, pcm, axis=0)
        mid_power = np.mean(mid * mid, axis=1)
        cs_mid = np.empty(len(mid_power) + 1, dtype=np.float64)
        cs_mid[0] = 0.0
        np.cumsum(mid_power, dtype=np.float64, out=cs_mid[1:])

        half_bar = max(1, beats_per_bar // 2)
        total_beats_scan = math.floor((frames / float(rate) - origin_sec) / period)
        for b_i in range(half_bar, max(half_bar, total_beats_scan - half_bar)):
            t_s = origin_sec + b_i * period
            f0 = max(0, min(frames, round((t_s - half_bar * period) * rate)))
            f1 = max(0, min(frames, round(t_s * rate)))
            f2 = max(0, min(frames, round((t_s + half_bar * period) * rate)))
            if f1 > f0 and f2 > f1:
                l_pre = 20.0 * math.log10(math.sqrt(max((cs_low[f1] - cs_low[f0]) / (f1 - f0), 1e-18)))
                l_post = 20.0 * math.log10(math.sqrt(max((cs_low[f2] - cs_low[f1]) / (f2 - f1), 1e-18)))
                m_pre = 20.0 * math.log10(math.sqrt(max((cs_mid[f1] - cs_mid[f0]) / (f1 - f0), 1e-18)))
                m_post = 20.0 * math.log10(math.sqrt(max((cs_mid[f2] - cs_mid[f1]) / (f2 - f1), 1e-18)))
                step_db = abs(l_post - l_pre) + 0.75 * abs(m_post - m_pre)
                if step_db >= 4.0:
                    boundary_slots[b_i % beats_per_bar] += step_db ** 2

    # 1. Rank 4-beat bar-phase hypotheses using backbeat + kick + Beat-1 high accent + structural boundary alignment.
    kick_slots = np.zeros(beats_per_bar, dtype=np.float64)
    if len(kick_times):
        k_idx = np.round((kick_times - origin_sec) / period)
        k_res_ms = np.abs(kick_times - (origin_sec + k_idx * period)) * 1000.0
        for idx_val, w_val, r_ms in zip(k_idx, kick_weights, k_res_ms):
            if r_ms <= 30.0:
                kick_slots[int(idx_val) % beats_per_bar] += float(w_val)
    snare_slots = np.zeros(beats_per_bar, dtype=np.float64)
    if len(snare_times):
        s_idx = np.round((snare_times - origin_sec) / period)
        s_res_ms = np.abs(snare_times - (origin_sec + s_idx * period)) * 1000.0
        for idx_val, w_val, r_ms in zip(s_idx, snare_weights, s_res_ms):
            if r_ms <= 35.0:
                snare_slots[int(idx_val) % beats_per_bar] += float(w_val)

    high_slots = np.zeros(beats_per_bar, dtype=np.float64)
    if rate > 10000 and frames > round(rate * period * beats_per_bar):
        sos_hi = butter(2, [4000.0, min(11000.0, rate * 0.45)], btype="bandpass", fs=rate, output="sos")
        hi_sig = sosfilt(sos_hi, pcm, axis=0)
        hi_pow = np.mean(hi_sig * hi_sig, axis=1)
        win_f = max(1, round(0.060 * rate))
        cs_hi = np.empty(len(hi_pow) + 1, dtype=np.float64)
        cs_hi[0] = 0.0
        np.cumsum(hi_pow, dtype=np.float64, out=cs_hi[1:])
        total_beats = math.floor((frames / float(rate) - origin_sec) / period)
        for b_i in range(max(0, total_beats)):
            f0 = round((origin_sec + b_i * period) * rate)
            f1 = min(frames, f0 + win_f)
            if 0 <= f0 < f1:
                high_slots[b_i % beats_per_bar] += math.sqrt(max((cs_hi[f1] - cs_hi[f0]) / (f1 - f0), 0.0))

    k_norm = kick_slots / max(float(np.sum(kick_slots)), 1e-9)
    s_norm = snare_slots / max(float(np.sum(snare_slots)), 1e-9)
    h_norm = high_slots / max(float(np.sum(high_slots)), 1e-9)
    has_bounds = float(np.sum(boundary_slots)) > 1e-6
    b_norm = boundary_slots / float(np.sum(boundary_slots)) if has_bounds else np.full(beats_per_bar, 1.0 / beats_per_bar)

    bar_phase_hyps: list[dict] = []
    for off in range(beats_per_bar):
        beat1_kick = float(k_norm[off])
        backbeat_snare = (
            float(s_norm[(off + 1) % beats_per_bar] + s_norm[(off + 3) % beats_per_bar])
            if beats_per_bar == 4
            else float(s_norm[(off + 1) % beats_per_bar])
        )
        beat1_high = float(h_norm[off])
        boundary_accent = float(b_norm[off])
        score = round(
            0.40 * backbeat_snare + 0.25 * beat1_kick + 0.15 * beat1_high + 0.20 * boundary_accent,
            4,
        )
        bar_phase_hyps.append(
            {
                "bar_offset_beats": off,
                "score": score,
                "beat1_kick_share": round(beat1_kick, 4),
                "backbeat_snare_share": round(backbeat_snare, 4),
                "beat1_high_accent_share": round(beat1_high, 4),
                "boundary_accent_share": round(boundary_accent, 4),
            }
        )
    bar_phase_hyps.sort(key=lambda item: (-item["score"], item["bar_offset_beats"]))
    for r_i, item in enumerate(bar_phase_hyps, start=1):
        item["rank"] = r_i

    # 2. Scan 4-bar & 8-bar candidate boundaries anchored on top bar_phase hypothesis.
    boundaries: list[dict] = []
    phrase_downbeat_hyps: list[dict] = []
    if cs_low is not None and cs_mid is not None and frames > round(rate * period * beats_per_bar * 8):
        step_4bar = 4 * beats_per_bar
        top_bar_off = int(bar_phase_hyps[0]["bar_offset_beats"]) if bar_phase_hyps else int(shift)
        base_sec = origin_sec + top_bar_off * period
        duration_sec = frames / float(rate)
        mod8_scores = {0: 0.0, 4: 0.0}
        b = step_4bar
        while True:
            t_sec = base_sec + b * period
            pre_sec = t_sec - step_4bar * period
            post_sec = t_sec + step_4bar * period
            if post_sec > duration_sec:
                break
            if pre_sec >= 0.0:
                f0 = max(0, min(frames, round(pre_sec * rate)))
                f1 = max(0, min(frames, round(t_sec * rate)))
                f2 = max(0, min(frames, round(post_sec * rate)))
                if f1 > f0 and f2 > f1:
                    pre_low = 20.0 * math.log10(math.sqrt(max((cs_low[f1] - cs_low[f0]) / (f1 - f0), 1e-18)))
                    post_low = 20.0 * math.log10(math.sqrt(max((cs_low[f2] - cs_low[f1]) / (f2 - f1), 1e-18)))
                    low_delta = post_low - pre_low

                    pre_mid = 20.0 * math.log10(math.sqrt(max((cs_mid[f1] - cs_mid[f0]) / (f1 - f0), 1e-18)))
                    post_mid = 20.0 * math.log10(math.sqrt(max((cs_mid[f2] - cs_mid[f1]) / (f2 - f1), 1e-18)))
                    mid_delta = post_mid - pre_mid

                    novelty_db = abs(low_delta) + 0.6 * abs(mid_delta)
                    bar_num = b // beats_per_bar
                    mod8_scores[bar_num % 8] = mod8_scores.get(bar_num % 8, 0.0) + novelty_db

                    if abs(low_delta) >= 6.0 or abs(mid_delta) >= 4.5:
                        direction = (
                            "drop_in"
                            if (low_delta >= 6.0 or (abs(low_delta) < 6.0 and mid_delta > 0.0))
                            else "drop_out"
                        )
                        boundaries.append(
                            {
                                "frame": f1,
                                "seconds": round(t_sec, 4),
                                "beat_index": int(b),
                                "bar_index": int(bar_num),
                                "low_end_delta_db": round(low_delta, 3),
                                "mid_high_delta_db": round(mid_delta, 3),
                                "combined_novelty_db": round(novelty_db, 3),
                                "direction": direction,
                            }
                        )
            b += step_4bar

        total_mod8 = mod8_scores[0] + mod8_scores[4]
        if total_mod8 > 0.0:
            for phase_bar in (0, 4):
                phrase_downbeat_hyps.append(
                    {
                        "phrase_bar_offset": phase_bar,
                        "novelty_share": round(mod8_scores[phase_bar] / total_mod8, 4),
                        "aggregate_novelty_db": round(mod8_scores[phase_bar], 3),
                    }
                )
            phrase_downbeat_hyps.sort(key=lambda item: (-item["novelty_share"], item["phrase_bar_offset"]))
            for r_i, item in enumerate(phrase_downbeat_hyps, start=1):
                item["rank"] = r_i

    return {
        "reference_bpm": round(bpm, 4),
        "reference_origin_frame": int(top_hypothesis["origin_frame"]),
        "beats_per_bar": beats_per_bar,
        "backbeat_beat1_shift": int(shift),
        "backbeat_energy_ratio": ratio,
        "snare_even_energy": even_e,
        "snare_odd_energy": odd_e,
        "bar_phase_hypotheses": bar_phase_hyps,
        "phrase_downbeat_hypotheses": phrase_downbeat_hyps,
        "phrase_boundaries": boundaries,
        "bar_phase_status": "hypothesis",
        "automatic_edit_authorized": False,
    }


def compute_beat_locked_warps(
    aural_path: str,
    *,
    nominal_bpm: float | None = None,
    step_beats: int | str = 16,
    snap_backbeat: bool = True,
    start_sec: float = 0.0,
    end_sec: float | None = None,
    relative_to_start: bool = False,
) -> dict:
    """Build kick_attack-locked multi-point WarpMarkers with 3-pass median residual centering."""
    auto_step = step_beats == "auto"
    if not auto_step and (type(step_beats) is not int or step_beats < 2):
        raise PocketError("step_beats must be an integer >= 2 or 'auto'")
    with _reader(aural_path) as (db, meta):
        rate = int(meta["source"]["sample_rate"])
        total_frames = int(meta["source"]["frames"])
        duration_sec = total_frames / float(rate)

        kicks: list[float] = []
        kick_w: list[float] = []
        snares: list[float] = []
        snare_w: list[float] = []
        for row in db.execute(
            "SELECT start_frame,value FROM records WHERE layer='rhythm.attack' ORDER BY start_frame,id"
        ):
            val = json.loads(row["value"])
            band = val.get("band")
            if band == "kick_attack":
                kicks.append(row["start_frame"] / float(rate))
                kick_w.append(float(val.get("strength_relative", 1.0)))
            elif band == "snare_clap":
                snares.append(row["start_frame"] / float(rate))
                snare_w.append(float(val.get("strength_relative", 1.0)))

        grid_hyps = []
        for layer_name in (CORE_GRID_LAYER, LEGACY_GRID_LAYER):
            for row in db.execute(
                "SELECT value FROM records WHERE layer=? ORDER BY id", (layer_name,)
            ):
                grid_hyps.append(json.loads(row["value"]))
        grid_hyps.sort(key=lambda h: h.get("rank", 999))

        phrase_rec = None
        row = db.execute(
            "SELECT value FROM records WHERE layer=? ORDER BY id LIMIT 1", (PHRASE_LAYER,)
        ).fetchone()
        if row is not None:
            phrase_rec = json.loads(row["value"])

    if nominal_bpm is not None:
        bpm = float(nominal_bpm)
    elif grid_hyps:
        bpm = float(grid_hyps[0]["bpm"])
    else:
        raise PocketError("compute_beat_locked_warps requires nominal_bpm or a rhythm.grid hypothesis")
    if not math.isfinite(bpm) or bpm <= 0.0:
        raise PocketError("Resolved BPM must be a positive finite number")
    period = 60.0 / bpm
    top_drift_class = str(grid_hyps[0].get("drift_class", "constant_grid")) if grid_hyps else "constant_grid"

    all_kicks = np.array(kicks, dtype=np.float64)
    all_kw = np.array(kick_w, dtype=np.float64)
    strong_mask = all_kw >= 0.35
    if int(np.sum(strong_mask)) >= 12:
        kick_arr = all_kicks[strong_mask]
        kw_arr = all_kw[strong_mask] ** 2
    elif int(np.sum(all_kw >= 0.20)) >= 8:
        m20 = all_kw >= 0.20
        kick_arr = all_kicks[m20]
        kw_arr = all_kw[m20] ** 2
    else:
        kick_arr = all_kicks
        kw_arr = np.maximum(all_kw, 0.05) ** 2

    def _mode_phase_delta(times: np.ndarray, weights: np.ndarray, ref_s: float, p: float) -> tuple[float, float]:
        """Find dominant wrapped phase residual in [-p/2, +p/2) via weighted histogram (immune to 180-deg cancellation)."""
        if len(times) == 0:
            return 0.0, 0.0
        rem = ((times - ref_s + 0.5 * p) % p) - 0.5 * p
        n_bins = max(16, round(p / 0.008))
        hist, edges = np.histogram(rem, bins=n_bins, range=(-0.5 * p, 0.5 * p), weights=weights)
        smooth = np.roll(hist, 1) * 0.25 + hist * 0.5 + np.roll(hist, -1) * 0.25
        best = int(np.argmax(smooth))
        center = 0.5 * (edges[best] + edges[best + 1])
        dist = ((rem - center + 0.5 * p) % p) - 0.5 * p
        near = np.abs(dist) <= min(0.030, 0.14 * p)
        if not np.any(near):
            return 0.0, 0.0
        share = float(np.sum(weights[near]) / max(float(np.sum(weights)), 1e-12))
        delta = float(center + np.median(dist[near]))
        return delta, share

    if len(kick_arr) >= 4:
        lead_n = min(24, len(kick_arr))
        d0, _ = _mode_phase_delta(kick_arr[:lead_n], kw_arr[:lead_n], 0.0, period)
        origin_sec = d0 % period
    elif grid_hyps:
        origin_sec = float(grid_hyps[0].get("origin_seconds", 0.0)) % period
    else:
        origin_sec = 0.0

    shift = 0
    if snap_backbeat:
        if phrase_rec is not None and "backbeat_beat1_shift" in phrase_rec and (
            nominal_bpm is None or abs(float(phrase_rec.get("reference_bpm", 0.0)) - bpm) < 1.0
        ):
            shift = int(phrase_rec["backbeat_beat1_shift"])
        elif snares:
            shift, _, _, _ = _infer_backbeat_shift(
                np.array(snares, dtype=np.float64),
                np.array(snare_w, dtype=np.float64),
                origin_sec,
                period,
            )
        origin_sec = (origin_sec + shift * period) % (2.0 * period)

    lo_sec = max(0.0, float(start_sec))
    hi_sec = duration_sec if end_sec is None else min(duration_sec, float(end_sec))
    if hi_sec <= lo_sec:
        raise PocketError("end_sec must be greater than start_sec")

    if len(kick_arr) < 4:
        resolved_step = 16 if auto_step else int(step_beats)
        markers = [(lo_sec, lo_sec / period), (hi_sec, hi_sec / period)]
        if relative_to_start:
            b0 = markers[0][1]
            markers = [(s - lo_sec, b - b0) for s, b in markers]
        return {
            "bpm": round(bpm, 4),
            "origin_seconds": round(origin_sec, 6),
            "backbeat_beat1_shift": shift,
            "step_beats": resolved_step,
            "step_beats_mode": "auto" if auto_step else "fixed",
            "warp_markers": [[round(s, 8), round(b, 8)] for s, b in markers],
            "median_locked_residual_ms": 0.0,
        }

    in_span = kick_arr[(kick_arr >= lo_sec) & (kick_arr <= hi_sec)]

    def _build_for_step(sb: int) -> tuple[list[tuple[float, float]], float]:
        first_idx = math.ceil((lo_sec - origin_sec) / period)
        last_idx = math.floor((hi_sec - origin_sec) / period)
        if last_idx <= first_idx:
            last_idx = first_idx + sb
        anchor_indices = list(range(first_idx, last_idx + 1, sb))
        if anchor_indices[-1] < last_idx:
            anchor_indices.append(last_idx)

        half_win_sec = 0.55 * sb * period
        max_step_shift = min(0.085, 0.18 * period)
        raw_anchors: list[tuple[float, float]] = []
        prev_s: float | None = None
        prev_b: int | None = None
        for beat_idx in anchor_indices:
            if prev_s is None or prev_b is None:
                nominal_s = origin_sec + beat_idx * period
            else:
                nominal_s = prev_s + (beat_idx - prev_b) * period
            if nominal_s < lo_sec - period or nominal_s > hi_sec + period:
                continue
            w_mask = (kick_arr >= nominal_s - half_win_sec) & (kick_arr <= nominal_s + half_win_sec)
            win_kicks = kick_arr[w_mask]
            local_s = nominal_s
            if len(win_kicks) >= 3:
                for tol in (min(0.085, 0.18 * period), min(0.042, 0.12 * period), min(0.020, 0.07 * period)):
                    resids = ((win_kicks - local_s + 0.5 * period) % period) - 0.5 * period
                    inliers = resids[np.abs(resids) <= tol]
                    if len(inliers) >= 3:
                        cand = local_s + float(np.median(inliers))
                        if abs(cand - nominal_s) <= max_step_shift:
                            local_s = cand
            clamped_s = max(0.0, min(duration_sec, local_s))
            raw_anchors.append((clamped_s, float(beat_idx)))
            prev_s = clamped_s
            prev_b = beat_idx

        out_markers: list[tuple[float, float]] = []
        for s_val, b_val in raw_anchors:
            if not out_markers or (s_val > out_markers[-1][0] + 1e-4 and b_val > out_markers[-1][1] + 1e-4):
                out_markers.append((s_val, b_val))
        if len(out_markers) < 2:
            out_markers = [(lo_sec, lo_sec / period), (hi_sec, hi_sec / period)]

        sec_pts = np.array([m[0] for m in out_markers], dtype=np.float64)
        beat_pts = np.array([m[1] for m in out_markers], dtype=np.float64)
        if len(in_span):
            mapped_beats = np.interp(in_span, sec_pts, beat_pts)
            beat_err = np.abs(mapped_beats - np.round(mapped_beats))
            on_beat = beat_err[beat_err <= 0.22]
            measured_err = on_beat if len(on_beat) >= 4 else beat_err
            med_ms = float(np.median(measured_err) * period * 1000.0)
        else:
            med_ms = 0.0
        return out_markers, med_ms

    if auto_step:
        candidates = (16, 8) if top_drift_class == "constant_grid" else (8, 4, 12, 16, 24)
        best_step = candidates[0]
        markers, med_resid_ms = _build_for_step(best_step)
        if top_drift_class == "constant_grid":
            m8, r8 = _build_for_step(8)
            if r8 + 1.5 < med_resid_ms:
                best_step, markers, med_resid_ms = 8, m8, r8
        else:
            for sb in candidates[1:]:
                cand_m, cand_r = _build_for_step(sb)
                if cand_r + 0.25 < med_resid_ms:
                    best_step, markers, med_resid_ms = sb, cand_m, cand_r
        resolved_step = best_step
    else:
        resolved_step = int(step_beats)
        markers, med_resid_ms = _build_for_step(resolved_step)

    sec_pts = np.array([m[0] for m in markers], dtype=np.float64)
    beat_pts = np.array([m[1] for m in markers], dtype=np.float64)
    if relative_to_start:
        b_start = float(np.interp(lo_sec, sec_pts, beat_pts))
        rel_markers: list[tuple[float, float]] = [(0.0, 0.0)]
        for s_val, b_val in markers:
            rs = s_val - lo_sec
            rb = b_val - b_start
            if rs > 1e-4 and rb > 1e-4 and rs <= (hi_sec - lo_sec) + 1e-4:
                rel_markers.append((rs, rb))
        end_rs = hi_sec - lo_sec
        end_rb = float(np.interp(hi_sec, sec_pts, beat_pts)) - b_start
        if end_rs > rel_markers[-1][0] + 1e-4 and end_rb > rel_markers[-1][1] + 1e-4:
            rel_markers.append((end_rs, end_rb))
        markers = rel_markers

    return {
        "bpm": round(bpm, 4),
        "origin_seconds": round(origin_sec, 6),
        "backbeat_beat1_shift": int(shift),
        "step_beats": int(resolved_step),
        "step_beats_mode": "auto" if auto_step else "fixed",
        "warp_markers": [[round(s, 8), round(b, 8)] for s, b in markers],
        "median_locked_residual_ms": round(med_resid_ms, 3),
    }


def compute_zero_phase_grid_lock(
    audio_path: str,
    *,
    nominal_bpm: float,
    step_beats: int = 16,
    snap_backbeat: bool = True,
    bpm_search_half_width: float = 0.40,
    drift_threshold_ms: float = 12.0,
    quantize_step_beats: int | None = None,
    quantize_spans_sec: list[tuple[float, float]] | None = None,
) -> dict:
    """Lock WarpMarkers to zero-phase 1 ms physical kick/snare attack edges (immune to causal filter lag).

    For steady electronic/DAW tracks (half-to-half phase drift <= drift_threshold_ms and no explicit
    quantize_step_beats), emits evenly-spaced strictly linear WarpMarkers with zero local anchor wander.
    For acoustic/live-drummer/unquantized tracks (or when quantize_step_beats is set to 1, 2, or 4),
    runs a joint kick + backbeat-snare Viterbi/DP beat tracker to quantize part (quantize_spans_sec)
    or all of the track cleanly onto the Ableton beat grid.
    """
    if not math.isfinite(nominal_bpm) or nominal_bpm <= 0.0:
        raise PocketError("compute_zero_phase_grid_lock requires a positive finite nominal_bpm")
    pcm, sr = sf.read(audio_path, dtype="float64", always_2d=True)
    total_frames = len(pcm)
    duration_sec = total_frames / float(sr)
    if total_frames < max(256, round(sr * 2.0)) or sr < 16000:
        period = 60.0 / float(nominal_bpm)
        return {
            "bpm": round(float(nominal_bpm), 4),
            "origin_seconds": 0.0,
            "grid_mode": "global_linear",
            "half_drift_ms": 0.0,
            "backbeat_beat1_shift": 0,
            "beat1_vs_beat3_shift": 0,
            "phrase4_offset_beats": 0,
            "subdivision_shift_16ths": 0,
            "warp_markers": [[0.0, 0.0], [round(duration_sec, 8), round(duration_sec / period, 8)]],
            "median_locked_residual_ms": 0.0,
        }

    # Zero-phase 4th-order bandpass: kick punch [50, 220] Hz (consistent physical reference across all tracks)
    # plus high-band [1200, 8000] Hz solely for backbeat snare/clap Beat-1 parity.
    sos_lo = butter(4, [50.0, 220.0], btype="bandpass", fs=sr, output="sos")
    hi_top = min(8000.0, sr * 0.45)
    sos_hi = butter(4, [1200.0, hi_top], btype="bandpass", fs=sr, output="sos")
    lo_p = np.mean(sosfiltfilt(sos_lo, pcm, axis=0) ** 2, axis=1)
    hi_p = np.mean(sosfiltfilt(sos_hi, pcm, axis=0) ** 2, axis=1)

    hop = max(1, round(sr * 0.001))  # 1 ms resolution
    hop_sec = hop / float(sr)
    n_hops = len(lo_p) // hop
    lo_pow_1ms = np.mean(lo_p[: n_hops * hop].reshape(n_hops, hop), axis=1)
    hi_pow_1ms = np.mean(hi_p[: n_hops * hop].reshape(n_hops, hop), axis=1)
    # 7 ms zero-phase RMS smoothing removes 100-140 Hz half-cycle rectification ripple without shifting onsets.
    k_sm = np.ones(7, dtype=np.float64) / 7.0
    lo_env = np.sqrt(np.maximum(0.0, np.convolve(lo_pow_1ms, k_sm, mode="same")))
    hi_env = np.sqrt(np.maximum(0.0, np.convolve(hi_pow_1ms, k_sm, mode="same")))

    # Pure kick-punch onset-edge flux guarantees identical physical timing across dub, minimal, and broken techno.
    flux = np.maximum(0.0, np.diff(np.log1p(20.0 * lo_env / max(float(np.max(lo_env)), 1e-9)), prepend=0.0))
    hi_flux = np.maximum(0.0, np.diff(np.log1p(20.0 * hi_env / max(float(np.max(hi_env)), 1e-9)), prepend=0.0))

    def _fold_peak(vec: np.ndarray, test_bpm: float, offset_hops: int = 0) -> tuple[float, float]:
        p_hops = (60.0 / test_bpm) / hop_sec
        n_bins = max(8, round(p_hops))
        idx = np.floor((np.arange(len(vec)) + offset_hops) % p_hops).astype(np.int64)
        idx = np.clip(idx, 0, n_bins - 1)
        hist = np.bincount(idx, weights=vec, minlength=n_bins)
        sm = np.roll(hist, 1) * 0.25 + hist * 0.5 + np.roll(hist, -1) * 0.25
        pk = int(np.argmax(sm))
        sharp = float(sm[pk] / max(float(np.mean(sm)), 1e-12))
        return sharp, pk * hop_sec

    best_b, best_s, best_o = float(nominal_bpm), -1.0, 0.0
    hw = max(0.05, float(bpm_search_half_width))
    for tb in np.arange(nominal_bpm - hw, nominal_bpm + hw + 1e-6, 0.02):
        s, o = _fold_peak(flux, float(tb))
        if s > best_s:
            best_s, best_b, best_o = s, float(tb), o
    for tb in np.arange(best_b - 0.03, best_b + 0.0301, 0.001):
        s, o = _fold_peak(flux, float(tb))
        if s > best_s:
            best_s, best_b, best_o = s, float(tb), o

    period = 60.0 / best_b

    # 16th-note subdivision phase disambiguator: on syncopated UK-bass / broken-techno tracks
    # (e.g., kick/sub accented on the 2nd or 4th 16th note), lo_flux alone can lock onto +/- 1/16
    # or +1/8. Resolve the true Beat-1 16th-note slot using joint LO + HI (hi-hat/snare) 8th-note
    # metric structure plus a gentle first-audible-transient anchor bonus.
    t_h = np.arange(len(flux), dtype=np.float64) * hop_sec
    ph = ((t_h - best_o) / period) % 1.0
    sub_lo = [
        float(np.mean(flux[((ph >= q * 0.25 - 0.04) & (ph < q * 0.25 + 0.04)) | ((q == 0) & (ph >= 0.96))]))
        for q in range(4)
    ]
    sub_hi = [
        float(np.mean(hi_flux[((ph >= q * 0.25 - 0.04) & (ph < q * 0.25 + 0.04)) | ((q == 0) & (ph >= 0.96))]))
        for q in range(4)
    ]
    n_lo = [v / max(sum(sub_lo), 1e-9) for v in sub_lo]
    n_hi = [v / max(sum(sub_hi), 1e-9) for v in sub_hi]
    amp_peak = np.max(np.abs(pcm), axis=1)
    first_s = float(int(np.argmax(amp_peak > 0.025 * max(float(np.max(amp_peak)), 1e-9)))) / float(sr)

    sub_scores = []
    for q in range(4):
        cand_o = (best_o + q * 0.25 * period) % period
        d_first_ms = abs((((first_s - cand_o + 0.5 * period) % period) - 0.5 * period) * 1000.0)
        first_bonus = 0.10 * math.exp(-((d_first_ms / 18.0) ** 2)) if first_s < 1.0 else 0.0
        sc = (
            0.35 * n_lo[q]
            + 0.30 * n_hi[q]
            + 0.18 * n_lo[(q + 2) % 4]
            + 0.17 * n_hi[(q + 2) % 4]
            + first_bonus
        )
        sub_scores.append((q, sc))
    best_q, best_q_sc = max(sub_scores, key=lambda x: x[1])
    subdivision_shift_16ths = 0
    if best_q != 0 and best_q_sc >= sub_scores[0][1] + 0.02:
        best_o = (best_o + best_q * 0.25 * period) % period
        subdivision_shift_16ths = best_q if best_q <= 2 else best_q - 4

    # Compare phase across thirds [0..1/3], [1/3..2/3], [2/3..1] modulo 16th-note grid (period / 4)
    # so syncopated breakbeat/electro tracks whose loudest kick shifts by 1/16 or 1/8 across sections
    # stay on global_linear while genuine tempo ramps / live drummers still trigger zero_phase_multi.
    third = len(flux) // 3
    if duration_sec >= 15.0 and third > int(4.0 / hop_sec):
        _, o1 = _fold_peak(flux[:third], best_b, offset_hops=0)
        _, o2 = _fold_peak(flux[third : 2 * third], best_b, offset_hops=third)
        _, o3 = _fold_peak(flux[2 * third :], best_b, offset_hops=2 * third)
        sub_p = period / 4.0
        d12 = abs(((o2 - o1 + 0.5 * sub_p) % sub_p) - 0.5 * sub_p) * 1000.0
        d23 = abs(((o3 - o2 + 0.5 * sub_p) % sub_p) - 0.5 * sub_p) * 1000.0
        d13 = abs(((o3 - o1 + 0.5 * sub_p) % sub_p) - 0.5 * sub_p) * 1000.0
        half_drift_ms = float(max(d12, d23, d13))
    else:
        half_drift_ms = 0.0

    shift = 0
    b13_shift = 0
    phrase4_offset = 0
    if snap_backbeat:
        even_hi = 0.0
        odd_hi = 0.0
        n_b = int((duration_sec - best_o) / period)
        win_h = max(2, round(0.020 / hop_sec))
        for k in range(n_b):
            c = round((best_o + k * period) / hop_sec)
            lo_h = max(0, c - win_h)
            hi_h = min(len(hi_flux), c + win_h + 1)
            val = float(np.sum(hi_flux[lo_h:hi_h]))
            if k % 2 == 0:
                even_hi += val
            else:
                odd_hi += val
        if even_hi > odd_hi * 1.15:
            shift = 1
            best_o = (best_o + period) % (2.0 * period)

        # Whole-track multi-scale self-similarity & harmonic-rhythm Beat-1 / 4-bar-phrase solver.
        # Combines (1) 4-beat, 16-beat (4-bar), and 32-beat (8-bar) self-similarity checkerboard novelty
        # across timbre + chroma + RMS (capturing arrangement drop-ins/drop-outs & loop resets) with
        # (2) per-beat harmonic chord-change novelty so Beat 1 vs Beat 3 is solved from whole-track form.
        n_b4 = min(480, int((duration_sec - best_o) / period) - 1)
        if n_b4 >= 16:
            mono = np.mean(pcm, axis=1)
            nfft = 4096
            freqs = np.fft.rfftfreq(nfft, 1.0 / sr)
            v_ch = (freqs >= 55.0) & (freqs <= 2400.0)
            pc_ch = np.round(69.0 + 12.0 * np.log2(freqs[v_ch] / 440.0)).astype(int) % 12
            pc_masks = [pc_ch == p for p in range(12)]
            band_edges = ((40.0, 120.0), (120.0, 300.0), (300.0, 800.0), (800.0, 2000.0), (2000.0, 5000.0), (5000.0, min(12000.0, sr * 0.45)))
            band_masks = [(freqs >= lo_f) & (freqs < hi_f) for lo_f, hi_f in band_edges]
            hann_c = np.hanning(nfft)

            feat_rows = []
            chroma_rows = []
            b_ids = []
            for k in range(n_b4):
                f0 = round((best_o + k * period) * sr)
                f1 = min(total_frames, round((best_o + (k + 1) * period) * sr))
                if f0 < 0 or f1 - f0 < 512:
                    continue
                seg = mono[f0:f1]
                if len(seg) >= nfft:
                    spec = np.abs(np.fft.rfft(seg[:nfft] * hann_c))
                else:
                    pad = np.zeros(nfft, dtype=np.float64)
                    pad[: len(seg)] = seg
                    spec = np.abs(np.fft.rfft(pad * hann_c))
                spec_ch = spec[v_ch]
                ch = np.array([float(np.mean(spec_ch[m])) if np.any(m) else 0.0 for m in pc_masks], dtype=np.float64)
                ch_norm = ch / max(float(np.linalg.norm(ch)), 1e-9)
                timbre = np.array([math.log1p(100.0 * float(np.mean(spec[m]))) if np.any(m) else 0.0 for m in band_masks], dtype=np.float64)
                rms_v = math.log1p(50.0 * float(np.sqrt(np.mean(seg * seg))))
                row = np.concatenate([ch_norm, 0.5 * timbre / max(float(np.linalg.norm(timbre)), 1e-9), [0.35 * rms_v]])
                row /= max(float(np.linalg.norm(row)), 1e-9)
                feat_rows.append(row)
                chroma_rows.append(ch_norm)
                b_ids.append(k)

            m_len = len(feat_rows)
            if m_len >= 12:
                F = np.vstack(feat_rows)
                C = np.vstack(chroma_rows)
                S = F @ F.T  # Beat-synchronous cosine self-similarity matrix

                def _checkerboard_novelty(S_mat: np.ndarray, half_w: int) -> np.ndarray:
                    n_m = S_mat.shape[0]
                    nov = np.zeros(n_m, dtype=np.float64)
                    if n_m < 2 * half_w + 1:
                        return nov
                    g = np.exp(-0.5 * (np.arange(half_w) / max(half_w * 0.5, 1.0)) ** 2)
                    w_mat = np.outer(g[::-1], g[::-1])
                    w_sum = max(float(np.sum(w_mat)), 1e-9)
                    for i in range(half_w, n_m - half_w):
                        b_pre = S_mat[i - half_w : i, i - half_w : i]
                        b_post = S_mat[i : i + half_w, i : i + half_w]
                        b_cross = S_mat[i - half_w : i, i : i + half_w]
                        # High novelty = coherent pre-block & post-block that differ from each other.
                        same = 0.5 * (float(np.sum(b_pre * w_mat)) + float(np.sum(b_post * w_mat))) / w_sum
                        cross = float(np.sum(b_cross * np.outer(g[::-1], g))) / w_sum
                        nov[i] = max(0.0, same - cross)
                    mx = float(np.max(nov))
                    return nov / mx if mx > 1e-9 else nov

                nov_4 = _checkerboard_novelty(S, 4)
                nov_16 = _checkerboard_novelty(S, 16) if m_len >= 34 else np.zeros(m_len)
                nov_32 = _checkerboard_novelty(S, 32) if m_len >= 66 else np.zeros(m_len)
                # Harmonic chord-change novelty (1-beat & 2-beat contrast)
                h_nov = np.zeros(m_len, dtype=np.float64)
                for i in range(2, m_len - 1):
                    d1 = float(np.linalg.norm(C[i] - C[i - 1]))
                    d2 = float(np.linalg.norm(0.5 * (C[i] + C[i + 1]) - 0.5 * (C[i - 2] + C[i - 1])))
                    h_nov[i] = 0.4 * d1 + 0.6 * d2
                if float(np.max(h_nov)) > 1e-9:
                    h_nov /= float(np.max(h_nov))

                # Peak-emphasize multi-scale structural novelty (^2) so true section boundaries dominate.
                joint_nov = 0.35 * (nov_16 ** 2) + 0.25 * (nov_32 ** 2) + 0.20 * (nov_4 ** 2) + 0.20 * h_nov
                mod4_sc = np.zeros(4, dtype=np.float64)
                mod4_cnt = np.zeros(4, dtype=np.float64)
                for i in range(2, m_len - 1):
                    sl = b_ids[i] % 4
                    mod4_sc[sl] += float(joint_nov[i])
                    mod4_cnt[sl] += 1.0
                mod4_sc /= np.maximum(mod4_cnt, 1.0)
                # Guard against false Beat-1 -> Beat-3 flips on studio masters whose first audible
                # transient lands directly on Beat 0 (within 35 ms): require a strong >= 1.25x
                # structural margin to override a direct Bar-1 Beat-1 file start.
                d_first_b0_ms = abs(first_s - best_o) * 1000.0
                b13_thresh = 1.25 if (first_s < 0.60 and d_first_b0_ms <= 35.0) else 1.12
                if mod4_sc[2] > mod4_sc[0] * b13_thresh:
                    b13_shift = 2
                    best_o = (best_o + 2.0 * period) % (4.0 * period)

                # Resolve 4-bar (16-beat) phrase downbeat offset relative to the resolved Beat 1.
                if m_len >= 34:
                    p_nov = 0.60 * (nov_16 ** 2) + 0.40 * (nov_32 ** 2)
                    mod16_sc = {0: 0.0, 4: 0.0, 8: 0.0, 12: 0.0}
                    for i in range(16, m_len - 16):
                        rel_b = (b_ids[i] - b13_shift) % 16
                        if rel_b in mod16_sc:
                            mod16_sc[rel_b] += float(p_nov[i])
                    phrase4_offset = max(mod16_sc.items(), key=lambda kv: kv[1])[0]

    # Measure true tempo drift via quarter-window BPM span (immune to breakdowns & syncopation).
    # Electronic/DAW tracks have span <= 0.35 BPM and MUST stay strictly global_linear (std = 0.00 BPM).
    # Genuine live drummers (e.g. 1973 soul/funk) have span > 0.35 BPM and get smooth 8-beat tracking.
    q_len = len(flux) // 4
    q_bpms: list[float] = []
    if duration_sec >= 24.0 and q_len > int(4.0 / hop_sec):
        for qi in range(4):
            seg = flux[qi * q_len : (qi + 1) * q_len]
            qb, qs = best_b, -1.0
            for tb in np.arange(best_b - 2.0, best_b + 2.01, 0.05):
                sc, _ = _fold_peak(seg, float(tb))
                if sc > qs:
                    qs, qb = sc, float(tb)
            q_bpms.append(qb)
    q_bpm_span = float(max(q_bpms) - min(q_bpms)) if len(q_bpms) == 4 else 0.0

    sb = max(4, int(step_beats))
    n_total_beats = max(sb, math.floor((duration_sec - best_o) / period))
    anchor_beats = list(range(0, n_total_beats + 1, sb))
    if anchor_beats[-1] < n_total_beats:
        anchor_beats.append(n_total_beats)

    is_live_drummer = q_bpm_span > 0.35
    do_quantize = (quantize_step_beats is not None) or is_live_drummer
    if not do_quantize:
        grid_mode = "global_linear"
        markers = [(best_o + b_idx * period, float(b_idx)) for b_idx in anchor_beats]
    else:
        # Smooth multi-beat live tracker (default 8 beats = 2 bars): tracks real live-drummer rubato
        # via windowed joint kick+snare phase folding so local tempo glides smoothly (std < 1 BPM)
        # with ZERO beat-to-beat cassette warble.
        q_step = max(4, int(quantize_step_beats)) if quantize_step_beats is not None else 8
        grid_mode = "zero_phase_quantized" if quantize_step_beats is not None else "zero_phase_multi"

        f_scale = max(float(np.percentile(flux, 98)), 1e-9)
        h_scale = max(float(np.percentile(hi_flux, 98)), 1e-9)
        joint_flux = 0.65 * np.clip(flux / f_scale, 0.0, 2.0) + 0.35 * np.clip(hi_flux / h_scale, 0.0, 2.0)

        emit_beats = list(range(0, n_total_beats + 1, q_step))
        if emit_beats[-1] < n_total_beats:
            emit_beats.append(n_total_beats)

        markers = []
        prev_s = best_o
        prev_b = 0
        local_period = period
        for b_idx in emit_beats:
            if b_idx == 0:
                local_s = best_o
            else:
                db = b_idx - prev_b
                nom_s = prev_s + db * local_period
                # Fold joint kick+snare flux over a 16-beat window centered at nom_s to measure true phase delta.
                w_half = round(max(4.0, 0.75 * q_step) * local_period / hop_sec)
                c_hop = round(nom_s / hop_sec)
                w_lo = max(0, c_hop - w_half)
                w_hi = min(len(joint_flux), c_hop + w_half)
                local_s = nom_s
                if w_hi - w_lo > int(2.0 * local_period / hop_sec):
                    # Check local BPM inside window (+/- 2.5%) for smooth rubato tracking.
                    loc_bpm = 60.0 / local_period
                    _, o_loc = _fold_peak(joint_flux[w_lo:w_hi], loc_bpm, offset_hops=w_lo)
                    # Phase error modulo 1 beat (local_period)
                    delta = ((o_loc - (nom_s % local_period) + 0.5 * local_period) % local_period) - 0.5 * local_period
                    # Clamp phase correction to +/- 22 ms per step so tempo never warbles.
                    max_corr = min(0.022, 0.03 * db * local_period)
                    if abs(delta) <= 0.055:
                        local_s = nom_s + float(np.clip(delta, -max_corr, max_corr))
                if nom_s >= duration_sec - 0.10:
                    break
                local_s = max(0.0, min(duration_sec, local_s))
                step_p = (local_s - prev_s) / float(db)
                if 0.96 * period <= step_p <= 1.04 * period:
                    local_period = 0.65 * local_period + 0.35 * step_p
            if not markers or (local_s > markers[-1][0] + 1e-4 and float(b_idx) > markers[-1][1] + 1e-4):
                markers.append((local_s, float(b_idx)))
                prev_s = local_s
                prev_b = b_idx

    sec_pts = np.array([m[0] for m in markers], dtype=np.float64)
    beat_pts = np.array([m[1] for m in markers], dtype=np.float64)
    thresh = float(np.percentile(flux, 95))
    n_check = int(beat_pts[-1])
    errs_ms = []
    for k in range(4, max(4, n_check - 2)):
        t_b = float(np.interp(float(k), beat_pts, sec_pts))
        c = round(t_b / hop_sec)
        seg = flux[max(0, c - 25) : min(len(flux), c + 25)]
        if len(seg) == 50 and float(np.max(seg)) > thresh:
            d_ms = abs(int(np.argmax(seg)) - 25) * hop_sec * 1000.0
            if d_ms <= 20.0:
                errs_ms.append(d_ms)
    med_resid_ms = float(np.median(errs_ms)) if errs_ms else 0.0

    return {
        "bpm": round(float(best_b), 4),
        "origin_seconds": round(float(best_o), 6),
        "grid_mode": grid_mode,
        "half_drift_ms": round(float(half_drift_ms), 3),
        "backbeat_beat1_shift": int(shift),
        "beat1_vs_beat3_shift": int(b13_shift),
        "phrase4_offset_beats": int(phrase4_offset),
        "subdivision_shift_16ths": int(subdivision_shift_16ths),
        "warp_markers": [[round(s, 8), round(b, 8)] for s, b in markers],
        "median_locked_residual_ms": round(float(med_resid_ms), 3),
    }


def _cluster_bpms(values: list[float], rel_tol: float = 0.02) -> list[dict]:
    if not values:
        return []
    ordered = sorted(values)
    clusters: list[list[float]] = []
    for val in ordered:
        if clusters and abs(val - clusters[-1][0]) / max(clusters[-1][0], 1e-6) <= rel_tol:
            clusters[-1].append(val)
        else:
            clusters.append([val])
    out = [
        {
            "bpm_median": round(float(median(c)), 4),
            "bpm_min": round(float(min(c)), 4),
            "bpm_max": round(float(max(c)), 4),
            "count": len(c),
        }
        for c in clusters
    ]
    out.sort(key=lambda item: (-item["count"], item["bpm_median"]))
    return out


def _select_recommended_bpm(grid_hypotheses: list[dict]) -> float | None:
    if not grid_hypotheses:
        return None
    strong_low_1x = any(
        h.get("counting_family") == "1x"
        and type(h.get("bpm")) in (int, float)
        and float(h["bpm"]) < 160.0
        and float(h.get("inlier_fraction", 0.0)) >= 0.85
        for h in grid_hypotheses
    )
    best_bpm: float | None = None
    best_key: tuple[float, float, float, float] | None = None
    for h in grid_hypotheses:
        raw_bpm = h.get("bpm")
        if type(raw_bpm) not in (int, float) or not math.isfinite(raw_bpm) or float(raw_bpm) <= 0.0:
            continue
        bpm = float(raw_bpm)
        fam = h.get("counting_family")
        inlier = float(h.get("inlier_fraction", 0.0))
        coherence = float(h.get("phasor_coherence", 0.0))
        score = float(h.get("density_adjusted_score", 0.0))
        style = h.get("style_family")
        if fam in ("2x", "4:3") and bpm >= 230.0:
            orig_pen = float(h.get("density_penalty", 0.0))
            if orig_pen < 0.78:
                score -= 0.78 - orig_pen
        inlier_min = 0.30 if style in ("jungle", "footwork", "singeli") else 0.40
        if (
            160.0 <= bpm <= 190.0
            and style != "four_on_floor"
            and inlier >= inlier_min
            and coherence >= 0.25
            and (not strong_low_1x or style in ("jungle", "footwork", "singeli"))
        ):
            score += 0.14 if style in ("jungle", "footwork", "singeli") else 0.10
        key = (
            score,
            inlier,
            -float(h.get("median_residual_ms", 999.0)),
            -float(h.get("rank", 999)),
        )
        if best_key is None or key > best_key:
            best_key = key
            best_bpm = round(bpm, 4)
    return best_bpm


def aural_tempo_summary(*, path: str) -> dict:
    """Summarize rhythm.tempo and grid hypotheses without pooling incompatible counting families."""
    with _reader(path) as (db, meta):
        selected_bpms: list[float] = []
        alternative_bpms: list[float] = []
        local_bpms: list[float] = []
        authored_tempos: list[dict] = []

        for row in db.execute(
            "SELECT producer,basis,start_frame,end_frame,value FROM records "
            "WHERE layer='rhythm.tempo' ORDER BY start_frame,id"
        ):
            value = json.loads(row["value"])
            if row["basis"] == "authored":
                authored_tempos.append(
                    {
                        "producer": row["producer"],
                        "start_frame": row["start_frame"],
                        "end_frame": row["end_frame"],
                        "bpm": value.get("bpm"),
                        "count_unit": value.get("count_unit"),
                    }
                )
                continue
            kind = value.get("kind")
            bpm = value.get("bpm")
            if type(bpm) not in (int, float) or not math.isfinite(bpm) or bpm <= 0:
                continue
            if kind == "selected_pulse_grid":
                selected_bpms.append(float(bpm))
            elif kind == "counting_alternatives":
                alternative_bpms.append(float(bpm))
            elif kind == "local_window":
                local_bpms.append(float(bpm))

        grid_hypotheses: list[dict] = []
        for layer_name in (CORE_GRID_LAYER, LEGACY_GRID_LAYER):
            for row in db.execute(
                "SELECT producer,basis,start_frame,end_frame,value FROM records "
                "WHERE layer=? ORDER BY start_frame,id",
                (layer_name,),
            ):
                val = json.loads(row["value"])
                grid_hypotheses.append(
                    {
                        "layer": layer_name,
                        "producer": row["producer"],
                        "basis": row["basis"],
                        **val,
                    }
                )
        grid_hypotheses.sort(key=lambda h: h.get("rank", 999))

        selected_clusters = _cluster_bpms(selected_bpms)
        alternative_clusters = _cluster_bpms(alternative_bpms)
        local_clusters = _cluster_bpms(local_bpms)

        ambiguity = False
        if len(selected_clusters) >= 2 and selected_clusters[1]["count"] >= 0.5 * selected_clusters[0]["count"]:
            ambiguity = True
        if len(grid_hypotheses) >= 2:
            top_inlier = grid_hypotheses[0].get("inlier_fraction", 0.0)
            second_inlier = grid_hypotheses[1].get("inlier_fraction", 0.0)
            if top_inlier > 0 and second_inlier >= 0.85 * top_inlier:
                ambiguity = True

        recommended_bpm = _select_recommended_bpm(grid_hypotheses)
        if recommended_bpm is None and selected_clusters:
            recommended_bpm = round(float(selected_clusters[0]["bpm_median"]), 4)

        tempo_fold_check: dict | None = None
        if recommended_bpm is not None:
            k_evs: list[dict] = []
            s_evs: list[dict] = []
            for row in db.execute(
                "SELECT start_frame,value FROM records WHERE layer='rhythm.attack' ORDER BY start_frame,id"
            ):
                val = json.loads(row["value"])
                band = val.get("band")
                ev = {"frame": int(row["start_frame"]), "strength_relative": float(val.get("strength_relative", 1.0))}
                if band == "kick_attack":
                    k_evs.append(ev)
                elif band == "snare_clap":
                    s_evs.append(ev)
            if len(k_evs) + len(s_evs) >= 4:
                tempo_fold_check = check_tempo_fold_sanity(
                    candidate_bpm=float(recommended_bpm),
                    kick_events=k_evs,
                    snare_events=s_evs,
                    sample_rate=int(meta["source"]["sample_rate"]),
                    total_frames=int(meta["source"]["frames"]),
                )

        return {
            "schema": "pocket.aural-tempo-summary/v1",
            "source": meta["source"],
            "recording_id": meta["recording_id"],
            "recommended_bpm": recommended_bpm,
            "counting_ambiguity": ambiguity,
            "tempo_fold_check": tempo_fold_check,
            "peek_selected_clusters": selected_clusters,
            "peek_counting_alternative_clusters": alternative_clusters,
            "peek_local_window_clusters": local_clusters,
            "grid_hypotheses": grid_hypotheses,
            "authored_tempos": authored_tempos,
        }


def _merge_spans(spans: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if not spans:
        return []
    ordered = sorted((float(a), float(b)) for a, b in spans if b > a)
    merged: list[tuple[float, float]] = []
    for lo, hi in ordered:
        if not merged or lo > merged[-1][1]:
            merged.append((lo, hi))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
    return merged


def _span_overlap_sec(spans: list[tuple[float, float]], lo: float, hi: float) -> float:
    if hi <= lo or not spans:
        return 0.0
    tot = 0.0
    for s0, s1 in spans:
        if s1 <= lo:
            continue
        if s0 >= hi:
            break
        tot += min(s1, hi) - max(s0, lo)
    return tot


def _derive_dropout_spans_from_low_windows(
    low_windows: list[tuple[float, float, float | None]],
    *,
    drop_db: float = 12.0,
    min_duration_sec: float = 4.0,
    active_floor_dbfs: float = -55.0,
) -> list[tuple[float, float]]:
    valid_dbs = [
        10.0 * math.log10(p)
        for _, _, p in low_windows
        if p is not None and p > 0.0 and 10.0 * math.log10(p) >= active_floor_dbfs
    ]
    if not valid_dbs:
        return []
    threshold_db = float(np.median(valid_dbs)) - drop_db
    spans: list[tuple[float, float]] = []
    cur_start: float | None = None
    cur_end: float | None = None
    for lo, hi, p in low_windows:
        db = 10.0 * math.log10(p) if (p is not None and p > 0.0) else -120.0
        if db <= threshold_db:
            if cur_start is None:
                cur_start = lo
            cur_end = hi
        else:
            if cur_start is not None and cur_end is not None and (cur_end - cur_start) >= min_duration_sec:
                spans.append((cur_start, cur_end))
            cur_start = None
            cur_end = None
    if cur_start is not None and cur_end is not None and (cur_end - cur_start) >= min_duration_sec:
        spans.append((cur_start, cur_end))
    return _merge_spans(spans)


def _compute_direct_low_windows(pcm: np.ndarray, rate: int) -> list[tuple[float, float, float | None]]:
    width = max(1, (rate + 9) // 10)
    frames = len(pcm)
    if frames < 2:
        return []
    first = (35 * width + rate - 1) // rate
    end = (180 * width + rate - 1) // rate
    has_band = 2 * 180 <= rate and first < end
    out: list[tuple[float, float, float | None]] = []
    for start in range(0, frames, width):
        stop = min(frames, start + width)
        w = stop - start
        if w < 2 or w * 50 < rate or not has_band:
            out.append((start / float(rate), stop / float(rate), None))
            continue
        seg = pcm[start:stop]
        spec = np.fft.rfft(seg, axis=0) / w
        power = (spec.real**2 + spec.imag**2).mean(axis=1)
        power[1 : (None if w % 2 else -1)] *= 2
        b_lo = (35 * w + rate - 1) // rate
        b_hi = (180 * w + rate - 1) // rate
        band_p = float(np.sum(power[b_lo:b_hi])) if 2 * 180 <= rate and b_lo < b_hi else None
        out.append((start / float(rate), stop / float(rate), band_p))
    return out


def _harmonic_adjustment(rel: dict) -> float:
    friction = rel.get("friction_level")
    if friction == "consonant":
        return 3.0
    if friction == "high_friction":
        return -8.0
    if rel.get("relation") == "distant_chromatic":
        return -0.5
    return 0.0


def aural_cue_candidates(
    path: str | None = None,
    *,
    aural_path: str | None = None,
    audio_path: str | None = None,
    duration_beats: int | None = 352,
    native_bpm: float | None = None,
    min_start_sec: float = 8.0,
    prev_out_key: str | None = None,
    next_in_key: str | None = None,
    max_candidates: int = 5,
) -> dict:
    """Rank 16-beat phrase-aligned cue windows from read-only AURAL evidence and/or audio."""
    if duration_beats is not None and (type(duration_beats) is not int or not 16 <= duration_beats <= 4096):
        raise PocketError("duration_beats must be an integer in [16, 4096] or None")
    if native_bpm is not None and (
        type(native_bpm) not in (int, float)
        or not math.isfinite(native_bpm)
        or not 20.0 <= float(native_bpm) <= 400.0
    ):
        raise PocketError("native_bpm must be a finite number in [20, 400]")
    if (
        type(min_start_sec) not in (int, float)
        or not math.isfinite(min_start_sec)
        or float(min_start_sec) < 0.0
    ):
        raise PocketError("min_start_sec must be a non-negative finite number")
    if type(max_candidates) is not int or not 1 <= max_candidates <= 32:
        raise PocketError("max_candidates must be an integer in [1, 32]")
    if prev_out_key is not None:
        _parse_key(prev_out_key)
    if next_in_key is not None:
        _parse_key(next_in_key)

    for label, raw_p in (("path", path), ("aural_path", aural_path), ("audio_path", audio_path)):
        if raw_p is not None and (not isinstance(raw_p, str) or not raw_p.strip()):
            raise PocketError(f"{label} must be a non-empty file path string")
    if path is None and aural_path is None and audio_path is None:
        raise PocketError("At least one of path, aural_path, or audio_path must be provided")

    resolved_aural: str | None = None
    resolved_audio: str | None = None
    if path is not None:
        p = Path(path).expanduser().resolve()
        if not p.is_file():
            raise PocketError(f"Input file does not exist: {path}")
        is_sqlite = False
        try:
            with p.open("rb") as fh:
                is_sqlite = fh.read(16) == b"SQLite format 3\x00"
        except OSError as exc:
            raise PocketError(f"Cannot read input file {path}: {exc}") from exc
        if p.suffix.lower() == ".aural" or is_sqlite:
            if aural_path is not None:
                raise PocketError("Cannot pass both an AURAL path and aural_path")
            resolved_aural = str(p)
            if audio_path is not None:
                resolved_audio = str(Path(audio_path).expanduser().resolve())
        else:
            if audio_path is not None:
                raise PocketError("Cannot pass both an audio path and audio_path")
            resolved_audio = str(p)
            if aural_path is not None:
                resolved_aural = str(Path(aural_path).expanduser().resolve())
    else:
        if aural_path is not None:
            resolved_aural = str(Path(aural_path).expanduser().resolve())
        if audio_path is not None:
            resolved_audio = str(Path(audio_path).expanduser().resolve())

    if resolved_aural is not None and not Path(resolved_aural).is_file():
        raise PocketError(f"AURAL file does not exist: {resolved_aural}")
    if resolved_audio is not None and not Path(resolved_audio).is_file():
        raise PocketError(f"Audio file does not exist: {resolved_audio}")

    if resolved_aural is not None and resolved_audio is not None:
        input_mode = "aural_and_audio"
    elif resolved_aural is not None:
        input_mode = "aural"
    else:
        input_mode = "audio"

    recording_id: str | None = None
    source_meta: dict
    rate: int
    frames: int
    channels: int
    resolved_bpm: float | None = float(native_bpm) if native_bpm is not None else None
    bpm_source: str = "caller_override" if native_bpm is not None else ""
    grid_origin = 0.0
    bar_offset = 0
    beats_per_bar = 4
    drop_in_boundaries: list[float] = []
    kick_times_list: list[float] = []
    dropouts: list[tuple[float, float]] = []
    has_dropout_cov = False
    chroma_profile: dict | None = None
    peek_chroma_rows: list[tuple[float, float, list[float]]] = []
    sig_windows: list[tuple[float, float, float, float, float]] = []
    low_windows_raw: list[tuple[float, float, float | None]] = []

    if resolved_aural is not None:
        with _reader(resolved_aural) as (db, meta):
            recording_id = meta["recording_id"]
            source_meta = {
                k: meta["source"][k]
                for k in ("sample_rate", "channels", "frames", "sha256")
                if k in meta["source"]
            }
            rate = int(source_meta["sample_rate"])
            frames = int(source_meta["frames"])
            channels = int(source_meta["channels"])

            if resolved_audio is not None:
                asset = identify_audio(resolved_audio)
                if asset["sha256"] != source_meta["sha256"]:
                    raise PocketError("Audio file bytes do not match AURAL source identity")
                if (
                    int(asset["sample_rate"]) != rate
                    or int(asset["frames"]) != frames
                    or int(asset["channels"]) != channels
                ):
                    raise PocketError("Audio file geometry does not match AURAL source metadata")

            grid_hyps: list[dict] = []
            for layer_name in (CORE_GRID_LAYER, LEGACY_GRID_LAYER):
                for row in db.execute(
                    "SELECT value FROM records WHERE layer=? ORDER BY id", (layer_name,)
                ):
                    grid_hyps.append(json.loads(row["value"]))
            grid_hyps.sort(key=lambda h: h.get("rank", 999))

            selected_bpms: list[float] = []
            for row in db.execute(
                "SELECT basis,value FROM records WHERE layer='rhythm.tempo' ORDER BY start_frame,id"
            ):
                if row["basis"] == "authored":
                    continue
                val = json.loads(row["value"])
                if val.get("kind") == "selected_pulse_grid":
                    b_val = val.get("bpm")
                    if type(b_val) in (int, float) and math.isfinite(b_val) and float(b_val) > 0.0:
                        selected_bpms.append(float(b_val))
            selected_clusters = _cluster_bpms(selected_bpms)

            if resolved_bpm is None:
                rec_bpm = _select_recommended_bpm(grid_hyps)
                if rec_bpm is not None:
                    resolved_bpm = rec_bpm
                    bpm_source = "rhythm.grid"
                    chosen = min(grid_hyps, key=lambda h: abs(float(h.get("bpm", 0.0)) - rec_bpm))
                    grid_origin = float(chosen.get("origin_seconds", 0.0))
                    beats_per_bar = int(chosen.get("beats_per_bar", 4))
                elif selected_clusters:
                    resolved_bpm = float(selected_clusters[0]["bpm_median"])
                    bpm_source = "rhythm.tempo"
                elif resolved_audio is None:
                    raise PocketError(
                        "AURAL file has no rhythm.grid or rhythm.tempo hypothesis and native_bpm was not provided"
                    )
            elif grid_hyps:
                grid_origin = float(grid_hyps[0].get("origin_seconds", 0.0))
                beats_per_bar = int(grid_hyps[0].get("beats_per_bar", 4))

            phrase_row = db.execute(
                "SELECT value FROM records WHERE layer=? ORDER BY id LIMIT 1", (PHRASE_LAYER,)
            ).fetchone()
            if phrase_row is not None:
                phrase_rec = json.loads(phrase_row["value"])
                bar_hyps = phrase_rec.get("bar_phase_hypotheses") or []
                if bar_hyps:
                    bar_offset = int(bar_hyps[0].get("bar_offset_beats", 0))
                for b_item in phrase_rec.get("phrase_boundaries") or []:
                    if b_item.get("direction") == "drop_in" and type(b_item.get("seconds")) in (int, float):
                        drop_in_boundaries.append(float(b_item["seconds"]))

            for row in db.execute(
                "SELECT start_frame,value FROM records WHERE layer='rhythm.attack' ORDER BY start_frame,id"
            ):
                val = json.loads(row["value"])
                if val.get("band") == "kick_attack":
                    kick_times_list.append(row["start_frame"] / float(rate))

            if resolved_audio is None:
                for row in db.execute(
                    "SELECT start_frame,end_frame,value FROM records WHERE layer='signal.window' ORDER BY start_frame,id"
                ):
                    val = json.loads(row["value"])
                    t0 = row["start_frame"] / float(rate)
                    t1 = row["end_frame"] / float(rate)
                    ms = float(val.get("mean_square") or 0.0)
                    lp = val.get("low_power")
                    mp = val.get("mid_power")
                    hp = val.get("high_power")
                    low_val = float(lp) if lp is not None else ms
                    mid_val = (float(mp) + 0.625 * float(hp or 0.0)) if mp is not None else ms
                    sig_windows.append((t0, t1, ms, mid_val, low_val))
                    low_windows_raw.append((t0, t1, float(lp) if lp is not None else None))

            has_dropout_cov = (
                db.execute(
                    "SELECT 1 FROM coverage WHERE layer='x.pocket.low_end_dropouts' LIMIT 1"
                ).fetchone()
                is not None
            )
            if has_dropout_cov:
                for row in db.execute(
                    "SELECT start_frame,end_frame FROM records "
                    "WHERE layer='x.pocket.low_end_dropouts' ORDER BY start_frame,id"
                ):
                    dropouts.append((row["start_frame"] / float(rate), row["end_frame"] / float(rate)))
                dropouts = _merge_spans(dropouts)
            elif low_windows_raw:
                dropouts = _derive_dropout_spans_from_low_windows(low_windows_raw)

            chroma_row = db.execute(
                "SELECT value FROM records WHERE layer='harmony.chroma' AND producer=? ORDER BY id LIMIT 1",
                ("pocket.harmony.chroma-profile/v1",),
            ).fetchone()
            if chroma_row is not None:
                chroma_profile = json.loads(chroma_row["value"])
            else:
                for row in db.execute(
                    "SELECT start_frame,end_frame,value FROM records "
                    "WHERE layer='harmony.chroma' ORDER BY start_frame,id"
                ):
                    val = json.loads(row["value"])
                    pce = val.get("pitch_class_energy")
                    if isinstance(pce, list) and len(pce) == 12:
                        peek_chroma_rows.append(
                            (row["start_frame"] / float(rate), row["end_frame"] / float(rate), pce)
                        )

    pcm: np.ndarray | None = None
    if resolved_audio is not None:
        try:
            pcm, read_rate = sf.read(resolved_audio, dtype="float64", always_2d=True)
        except (OSError, RuntimeError) as exc:
            raise PocketError(f"Cannot decode audio file {resolved_audio}: {exc}") from exc
        if resolved_aural is None:
            asset = identify_audio(resolved_audio)
            source_meta = {
                k: asset[k] for k in ("sample_rate", "channels", "frames", "sha256")
            }
            rate = int(asset["sample_rate"])
            frames = int(asset["frames"])
            channels = int(asset["channels"])
        if read_rate != rate or len(pcm) != frames or pcm.shape[1] != channels:
            raise PocketError("Decoded audio geometry does not match identified source")
        if not np.all(np.isfinite(pcm)):
            raise PocketError("Cue analysis requires finite audio samples")
        if resolved_bpm is None or not kick_times_list:
            kicks = _detect_band_attacks(pcm, rate, "kick_attack", DRUM_BANDS["kick_attack"])
            if not kick_times_list:
                kick_times_list = [e["frame"] / float(rate) for e in kicks]
            if resolved_bpm is None:
                snares = _detect_band_attacks(pcm, rate, "snare_clap", DRUM_BANDS["snare_clap"])
                hyps = reconcile_grid_hypotheses(kicks, snares, rate, frames)
                if not hyps:
                    raise PocketError("Could not resolve a rhythmic grid from audio (fewer than 4 kick attacks)")
                resolved_bpm = float(hyps[0]["bpm"])
                bpm_source = "direct_audio_grid"
                grid_origin = float(hyps[0].get("origin_seconds", 0.0))
                beats_per_bar = int(hyps[0].get("beats_per_bar", 4))
        if not dropouts and not has_dropout_cov and pcm is not None:
            dropouts = _derive_dropout_spans_from_low_windows(_compute_direct_low_windows(pcm, rate))

    assert resolved_bpm is not None
    dur_s = frames / float(rate)
    spb = 60.0 / float(resolved_bpm)
    bar_sec = beats_per_bar * spb
    bar_origin_sec = (grid_origin + bar_offset * spb) % bar_sec if bar_sec > 0.0 else 0.0

    # Prepare O(1) energy query functions for direct audio or O(log N) for .aural signal.window.
    if pcm is not None:
        broad_p = np.mean(pcm * pcm, axis=1)
        cs_broad = np.empty(frames + 1, dtype=np.float64)
        cs_broad[0] = 0.0
        np.cumsum(broad_p, dtype=np.float64, out=cs_broad[1:])

        mid_hi = min(4500.0, rate * 0.45)
        if mid_hi > 180.0 and frames >= 32:
            sos_mid = butter(4, [180.0, mid_hi], btype="bandpass", fs=rate, output="sos")
            mid_sig = sosfilt(sos_mid, pcm, axis=0)
            mid_p = np.mean(mid_sig * mid_sig, axis=1)
            cs_mid = np.empty(frames + 1, dtype=np.float64)
            cs_mid[0] = 0.0
            np.cumsum(mid_p, dtype=np.float64, out=cs_mid[1:])
        else:
            cs_mid = cs_broad

        if rate * 0.45 > 140.0 and frames >= 32:
            sos_low = butter(4, 140.0, btype="lowpass", fs=rate, output="sos")
            low_sig = sosfilt(sos_low, pcm, axis=0)
            low_p = np.mean(low_sig * low_sig, axis=1)
            cs_low = np.empty(frames + 1, dtype=np.float64)
            cs_low[0] = 0.0
            np.cumsum(low_p, dtype=np.float64, out=cs_low[1:])
        else:
            cs_low = cs_broad

        def _slice_db(cs: np.ndarray, t0: float, t1: float) -> float:
            if frames <= 0:
                return -120.0
            f0 = min(max(0, frames - 1), max(0, round(t0 * rate)))
            f1 = min(frames, max(f0 + 1, round(t1 * rate)))
            avg = max((float(cs[f1]) - float(cs[f0])) / float(f1 - f0), 1e-12)
            return 10.0 * math.log10(avg)

        def _broad_db(t0: float, t1: float) -> float:
            return _slice_db(cs_broad, t0, t1)

        def _mid_db(t0: float, t1: float) -> float:
            return _slice_db(cs_mid, t0, t1)

        def _low_db(t0: float, t1: float) -> float:
            return _slice_db(cs_low, t0, t1)
    else:
        if not sig_windows:
            raise PocketError("AURAL file has no signal.window records for cue evaluation")
        w_t0 = np.array([w[0] for w in sig_windows], dtype=np.float64)
        w_t1 = np.array([w[1] for w in sig_windows], dtype=np.float64)
        w_broad = np.array([w[2] for w in sig_windows], dtype=np.float64)
        w_mid = np.array([w[3] for w in sig_windows], dtype=np.float64)
        w_low = np.array([w[4] for w in sig_windows], dtype=np.float64)

        def _win_db(arr: np.ndarray, t0: float, t1: float) -> float:
            lo_i = max(0, int(np.searchsorted(w_t1, t0, side="right")))
            hi_i = min(len(w_t0), int(np.searchsorted(w_t0, t1, side="left")))
            if hi_i <= lo_i:
                return -120.0
            ov = np.maximum(0.0, np.minimum(w_t1[lo_i:hi_i], t1) - np.maximum(w_t0[lo_i:hi_i], t0))
            tot_ov = float(np.sum(ov))
            if tot_ov <= 1e-12:
                return -120.0
            avg = max(float(np.dot(ov, arr[lo_i:hi_i]) / tot_ov), 1e-12)
            return 10.0 * math.log10(avg)

        def _broad_db(t0: float, t1: float) -> float:
            return _win_db(w_broad, t0, t1)

        def _mid_db(t0: float, t1: float) -> float:
            return _win_db(w_mid, t0, t1)

        def _low_db(t0: float, t1: float) -> float:
            return _win_db(w_low, t0, t1)

    # 1. Backward outro fade-out trimming (-26.0 dBFS with 5s safety margin).
    valid_end_s = max(0.0, dur_s - _CUE_OUTRO_SAFETY_MARGIN_SEC)
    while valid_end_s > 16.0 * spb:
        seg_lo = max(0.0, valid_end_s - 2.0)
        if _broad_db(seg_lo, valid_end_s) >= _CUE_OUTRO_FADE_DBFS:
            break
        valid_end_s -= 2.0
    eff_outro_thresh = _CUE_OUTRO_FADE_DBFS
    scan_hi = max(0.0, dur_s - _CUE_OUTRO_SAFETY_MARGIN_SEC)
    if scan_hi > 16.0 * spb:
        # Uniformly quiet active tracks (< -26 dBFS but >= -55 dBFS) trim relative to body quantile.
        n_probes = min(32, max(4, int(scan_hi // 2.0)))
        probe_pts = np.linspace(0.0, max(0.0, scan_hi - 2.0), n_probes)
        probe_dbs = [
            _broad_db(float(t0), min(scan_hi, float(t0) + 2.0)) for t0 in probe_pts
        ]
        active_probes = [db for db in probe_dbs if db >= -55.0]
        if active_probes:
            body_ref_db = float(np.percentile(active_probes, 65))
            if valid_end_s <= 16.0 * spb or body_ref_db < _CUE_OUTRO_FADE_DBFS:
                eff_outro_thresh = min(_CUE_OUTRO_FADE_DBFS, body_ref_db - 8.0)
                valid_end_s = scan_hi
                while valid_end_s > 16.0 * spb:
                    seg_lo = max(0.0, valid_end_s - 2.0)
                    if _broad_db(seg_lo, valid_end_s) >= eff_outro_thresh:
                        break
                    valid_end_s -= 2.0
    if (
        spb <= 1.0
        and valid_end_s > 16.0 * spb + 1.0
        and _broad_db(max(0.0, valid_end_s - 1.0), valid_end_s) < eff_outro_thresh
    ):
        valid_end_s -= 1.0
    valid_end_s = max(0.0, min(dur_s, valid_end_s))

    # 2. Usable start & 16-beat aligned window length.
    if valid_end_s - float(min_start_sec) >= 16.0 * spb:
        eff_min_s = float(min_start_sec)
    elif valid_end_s >= 16.0 * spb:
        eff_min_s = 0.0
    else:
        raise PocketError("Recording duration is too short for a 16-beat phrase-aligned cue window")

    max_avail_b = int(((valid_end_s - eff_min_s) / spb) // 16) * 16
    if max_avail_b < 16:
        raise PocketError("Recording duration is too short for a 16-beat phrase-aligned cue window")

    # Precompute chroma helper for window_in_key / window_out_key when needed.
    direct_chroma_frames: tuple[np.ndarray, np.ndarray] | None = None
    if pcm is not None and (prev_out_key is not None or next_in_key is not None):
        from .aural_harmony import _compute_hpss_frame_chromas

        direct_chroma_frames = _compute_hpss_frame_chromas(pcm, rate, max_frames=420)

    chroma_bar_dur = (4.0 * 60.0 / float(resolved_bpm)) if (40.0 <= float(resolved_bpm) <= 240.0) else 2.0

    def _span_key(t0: float, t1: float, *, force_pcm: bool = False) -> str | None:
        if chroma_profile is not None:
            sec_keys = chroma_profile.get("section_keys") or []
            best_k: str | None = None
            best_score = -1.0
            for sec in sec_keys:
                s0 = float(sec.get("start_bar", 0)) * chroma_bar_dur
                s1 = float(sec.get("end_bar", 0)) * chroma_bar_dur
                ov = min(t1, s1) - max(t0, s0)
                if ov > 0.0:
                    sc = ov * float(sec.get("correlation", 0.0))
                    if sc > best_score:
                        best_score = sc
                        best_k = sec.get("key")
            return best_k or chroma_profile.get("top_key")
        if peek_chroma_rows:
            acc = np.zeros(12, dtype=np.float64)
            for s0, s1, pce in peek_chroma_rows:
                ov = min(t1, s1) - max(t0, s0)
                if ov > 0.0:
                    acc += ov * np.asarray(pce, dtype=np.float64)
            if float(np.linalg.norm(acc)) > 1e-12:
                hyps = estimate_tonal_hypotheses(acc, top_k=1)
                return hyps[0]["key"] if hyps else None
            return None
        if pcm is not None and (direct_chroma_frames is not None or force_pcm):
            if direct_chroma_frames is not None:
                c_times, c_frames = direct_chroma_frames
                mask = (c_times >= t0) & (c_times < t1)
                if np.any(mask):
                    vec = np.mean(c_frames[mask], axis=0)
                    hyps = estimate_tonal_hypotheses(vec, top_k=1)
                    if hyps:
                        return hyps[0]["key"]
            f0 = max(0, min(frames, round(t0 * rate)))
            f1 = max(f0 + 256, min(frames, round(t1 * rate)))
            if f1 <= frames:
                vec = _compute_chroma_vector(pcm[f0:f1], rate)
                hyps = estimate_tonal_hypotheses(vec, top_k=1)
                return hyps[0]["key"] if hyps else None
        return None

    kick_arr = np.sort(np.asarray(kick_times_list, dtype=np.float64))

    def _opening_features(ct: float, span_limit_s: float) -> dict:
        step_s = (
            bar_sec
            if (span_limit_s >= 8.0 * bar_sec and bar_sec > 0.0)
            else (0.5 * bar_sec if bar_sec > 0.0 else 1.0)
        )
        n_open = min(8, max(4, round(span_limit_s / max(step_s, 0.25))))
        open_bars = [
            _mid_db(ct + i * step_s, min(dur_s, ct + (i + 1) * step_s))
            for i in range(n_open)
        ]
        open_broad = [
            _broad_db(ct + i * step_s, min(dur_s, ct + (i + 1) * step_s))
            for i in range(n_open)
        ]
        open_low = [
            _low_db(ct + i * step_s, min(dur_s, ct + (i + 1) * step_s))
            for i in range(n_open)
        ]
        bar_diffs = np.abs(np.diff(open_bars))
        open_med_diff = float(np.median(bar_diffs)) if len(bar_diffs) else 0.0
        entry_prefix_med = (
            float(np.median(bar_diffs[:2])) if len(bar_diffs) >= 2 else open_med_diff
        )
        entry_early_med = (
            float(np.median(bar_diffs[:4])) if len(bar_diffs) >= 4 else open_med_diff
        )
        entry_min_diff = (
            float(np.min(bar_diffs[:2])) if len(bar_diffs) >= 2 else open_med_diff
        )

        hb_s = 0.5 * bar_sec if bar_sec > 0.0 else 1.0
        hb_mids = [
            _mid_db(ct + j * hb_s, min(dur_s, ct + (j + 1) * hb_s))
            for j in range(4)
        ]
        prefix_2hb_std = float(np.std(hb_mids[:2]))
        prefix_3hb_std = float(np.std(hb_mids[:3]))
        prefix_4hb_std = float(np.std(hb_mids))
        prefix_2hb_mean = float(np.mean(hb_mids[:2]))
        pre_sub_std = 99.0
        pre_sub_mean = prefix_2hb_mean
        sub_raw_drop = 0.0
        sub_persist_drop = 0.0
        if bar_sec > 0.0 and ct >= bar_sec:
            pre_hbs = [
                _mid_db(ct - 2.0 * hb_s, ct - hb_s),
                _mid_db(ct - hb_s, ct),
            ]
            qb0 = _mid_db(ct, min(dur_s, ct + spb))
            eb0 = _mid_db(ct, min(dur_s, ct + 0.5 * spb))
            pre_qb_std = float(np.std(pre_hbs + [qb0]))
            pre_eb_std = float(np.std(pre_hbs + [eb0]))
            if pre_qb_std <= pre_eb_std:
                pre_sub_std = pre_qb_std
                sub_src = qb0
                pre_sub_mean = float(np.mean(pre_hbs + [qb0]))
            else:
                pre_sub_std = pre_eb_std
                sub_src = eb0
                pre_sub_mean = float(np.mean(pre_hbs + [eb0]))
            sub_raw_drop = sub_src - float(np.min(hb_mids[1:]))
            sub_persist_drop = sub_src - float(np.max(hb_mids[2:]))

        peak_lim = min(5, max(1, len(open_bars) - 1))
        peak_idx = int(np.argmax(open_bars[:peak_lim]))
        post_after_peak = open_bars[peak_idx + 1 :]
        raw_drop = (
            (open_bars[peak_idx] - float(np.min(post_after_peak)))
            if post_after_peak
            else 0.0
        )
        ext_bars = list(open_bars)
        if step_s > 0.0 and span_limit_s >= 12.0 * step_s:
            for i in range(n_open, 12):
                if ct + (i + 0.5) * step_s <= dur_s:
                    ext_bars.append(
                        _mid_db(ct + i * step_s, min(dur_s, ct + (i + 1) * step_s))
                    )
        post_recovery = ext_bars[peak_idx + 2 :]
        recovers = bool(
            post_recovery and (float(np.max(post_recovery)) >= open_bars[peak_idx] - 2.2)
        )
        cycle_4bar_periodic = (
            len(open_bars) >= 8
            and float(np.ptp(open_bars[:4])) >= 1.2
            and float(np.max(np.abs(np.asarray(open_bars[:4]) - np.asarray(open_bars[4:8])))) <= 1.2
        )
        cycle_2bar_periodic = (
            len(open_bars) >= 6
            and float(np.ptp(open_bars[:2])) >= 1.2
            and float(np.max(np.abs(np.asarray(open_bars[:2]) - np.asarray(open_bars[2:4])))) <= 1.2
            and float(np.max(np.abs(np.asarray(open_bars[:2]) - np.asarray(open_bars[4:6])))) <= 1.2
        )
        cycle_8bar_periodic = (
            len(ext_bars) >= 12
            and float(np.ptp(ext_bars[:8])) >= 1.5
            and float(np.max(np.abs(np.asarray(ext_bars[:4]) - np.asarray(ext_bars[8:12])))) <= 1.2
        )
        is_periodic_open = cycle_4bar_periodic or cycle_2bar_periodic or cycle_8bar_periodic
        hb_raw_drop = hb_mids[0] - float(np.min(hb_mids[1:]))
        hb_persist_drop = hb_mids[0] - float(np.max(hb_mids[2:]))
        hb_drop_by_bar2 = max(
            hb_mids[0] - float(np.min(hb_mids[2:])),
            (open_bars[0] - open_bars[1]) if len(open_bars) >= 2 else 0.0,
        )
        pre_flat_cliff = (
            pre_sub_std < 0.12
            and sub_raw_drop >= 2.5
            and sub_persist_drop >= 2.2
        )
        is_flat_prefix = (
            (entry_prefix_med < 0.22)
            or (prefix_4hb_std < 0.04)
            or (
                (
                    (
                        (
                            prefix_3hb_std < 0.12
                            or (prefix_2hb_std < 0.12 and hb_drop_by_bar2 >= 2.2)
                        )
                        and (hb_raw_drop >= 2.5 or raw_drop >= 2.5)
                    )
                    or pre_flat_cliff
                )
                and not is_periodic_open
            )
        )

        eff_hb_raw = max(hb_raw_drop, sub_raw_drop) if (pre_flat_cliff and not is_periodic_open) else hb_raw_drop
        eff_hb_persist = (
            max(hb_persist_drop, sub_persist_drop)
            if (pre_flat_cliff and not is_periodic_open)
            else hb_persist_drop
        )
        hb_drop_raw = max(0.0, min(eff_hb_raw, eff_hb_persist) - 2.5)
        breath_scale = 0.45 if (recovers and entry_prefix_med >= 0.35) else 1.0
        bar_drop = max(0.0, raw_drop - 2.0) * breath_scale
        hb_drop = hb_drop_raw * breath_scale
        open_step_down = max(bar_drop, hb_drop)
        non_periodic_drop = (
            0.0
            if (is_periodic_open or (recovers and not is_flat_prefix))
            else max(max(0.0, raw_drop - 2.0), hb_drop_raw)
        )

        b_peak_idx = int(np.argmax(open_broad[:peak_lim]))
        b_post = open_broad[b_peak_idx + 1 :]
        b_raw_drop = (open_broad[b_peak_idx] - float(np.min(b_post))) if b_post else 0.0
        b_rec = bool(
            open_broad[b_peak_idx + 2 :]
            and float(np.max(open_broad[b_peak_idx + 2 :])) >= open_broad[b_peak_idx] - 2.2
        )
        b_pref_std = float(np.std(open_broad[: max(2, b_peak_idx + 1)]))
        broad_step_down = max(0.0, b_raw_drop - 2.5) if (not b_rec and b_pref_std < 0.5) else 0.0

        l_peak_idx = int(np.argmax(open_low[:peak_lim]))
        l_post = open_low[l_peak_idx + 1 :]
        l_raw_drop = (open_low[l_peak_idx] - float(np.min(l_post))) if l_post else 0.0
        l_rec = bool(
            open_low[l_peak_idx + 2 :]
            and float(np.max(open_low[l_peak_idx + 2 :])) >= open_low[l_peak_idx] - 2.5
        )
        l_pref_std = float(np.std(open_low[: max(2, l_peak_idx + 1)]))
        low_step_down = max(0.0, l_raw_drop - 3.5) if (not l_rec and l_pref_std < 0.6) else 0.0

        open_step_up = 0.0
        if not is_periodic_open and len(open_bars) >= 4:
            for split_k in range(2, len(open_bars)):
                pre = open_bars[:split_k]
                post = open_bars[split_k:]
                if float(np.std(pre)) < 0.45 and float(np.ptp(pre)) < 1.1:
                    up_med = float(np.median(post)) - float(np.median(pre))
                    up_min = float(np.min(post)) - float(np.max(pre))
                    if up_med >= 3.0 and up_min >= 1.5 and prefix_4hb_std < 0.35:
                        open_step_up = max(open_step_up, up_med - 2.5)

        open_first_std = float(np.std(open_bars[:4]))
        open_all_std = float(np.std(open_bars))
        open_six_std = float(np.std(open_bars[: min(6, len(open_bars))]))
        open_bar_max_diff = float(np.max(bar_diffs[:4])) if len(bar_diffs) else 0.0
        return {
            "open_med_diff": open_med_diff,
            "entry_prefix_med": entry_prefix_med,
            "entry_early_med": entry_early_med,
            "entry_min_diff": entry_min_diff,
            "prefix_2hb_std": prefix_2hb_std,
            "prefix_3hb_std": prefix_3hb_std,
            "prefix_4hb_std": prefix_4hb_std,
            "prefix_2hb_mean": prefix_2hb_mean,
            "pre_sub_std": pre_sub_std,
            "pre_sub_mean": pre_sub_mean,
            "open_step_down": open_step_down,
            "non_periodic_drop": non_periodic_drop,
            "broad_step_down": broad_step_down,
            "low_step_down": low_step_down,
            "open_step_up": open_step_up,
            "is_periodic_open": is_periodic_open,
            "is_flat_prefix": is_flat_prefix,
            "open_first_std": open_first_std,
            "open_all_std": open_all_std,
            "open_six_std": open_six_std,
            "open_bar_max_diff": open_bar_max_diff,
            "peak_mid": float(open_bars[peak_idx]),
        }

    def _eff_cliff(of_dict: dict) -> float:
        return max(
            float(of_dict["non_periodic_drop"]),
            float(of_dict["open_step_up"]),
            0.7 * float(of_dict["broad_step_down"]),
            0.6 * float(of_dict["low_step_down"]),
        )

    def _evaluate_candidate(ct: float, cand_beats: int, *, sustained_ref_beats: int | None = None) -> dict:
        win_s = cand_beats * spb
        end_t = min(valid_end_s, ct + win_s)
        r05 = _broad_db(ct, min(dur_s, ct + 0.5))
        r20 = _broad_db(ct, min(dur_s, ct + 2.0))
        entry_gate_passed = bool(r05 >= _CUE_BEAT1_R05_MIN_DBFS and r20 >= _CUE_BEAT1_R20_MIN_DBFS)

        mids: list[float] = []
        los: list[float] = []
        for frac in _CUE_NOVELTY_CHECKPOINTS:
            chk_t = ct + frac * win_s
            chk_t = max(0.0, min(max(0.0, dur_s - 2.5), chk_t))
            chk_end = min(dur_s, chk_t + 2.5)
            mids.append(_mid_db(chk_t, chk_end))
            los.append(_low_db(chk_t, chk_end))

        mid_std = float(np.std(mids))
        mid_mean = float(np.mean(mids))
        low_mean = float(np.mean(los))
        evo_mids: list[float] = []
        for frac in (0.06, 0.18, 0.30, 0.42, 0.54, 0.66, 0.78, 0.90):
            chk_t = ct + frac * win_s
            chk_t = max(0.0, min(max(0.0, dur_s - 2.0), chk_t))
            evo_mids.append(_mid_db(chk_t, min(dur_s, chk_t + 2.0)))
        evo_sorted = sorted(evo_mids)
        trimmed_mid_std = float(np.std(evo_sorted[1:-1])) if len(evo_sorted) >= 6 else mid_std
        evo_med_diff = float(np.median(np.abs(np.diff(evo_mids))))

        early_span = min(36.0, max(4.0, 0.25 * win_s))
        early_step = early_span / 6.0
        early_mids = [
            _mid_db(ct + i * early_step, min(dur_s, ct + (i + 1) * early_step))
            for i in range(6)
        ]
        early_med_diff = float(np.median(np.abs(np.diff(early_mids))))

        of = _opening_features(ct, win_s)
        eff_cliff = _eff_cliff(of)
        is_flat_prefix = bool(of["is_flat_prefix"])
        open_first_std = float(of["open_first_std"])
        static_open_pen = 0.0
        if trimmed_mid_std >= 0.8:
            raw_pen = (
                max(0.0, 0.35 - float(of["entry_prefix_med"])) * 28.0
                + max(0.0, 0.45 - float(of["entry_early_med"])) * 14.0
                + max(0.0, 0.20 - float(of["entry_min_diff"])) * 10.0
                + max(0.0, 0.12 - float(of["prefix_4hb_std"])) * 18.0
                + max(0.0, 0.06 - float(of["prefix_2hb_std"])) * 20.0
            )
            if bool(of["is_periodic_open"]) and eff_cliff <= 1.0 and float(of["open_all_std"]) >= 0.65:
                static_open_pen = 0.0
            elif (
                float(of["open_bar_max_diff"]) >= 0.8
                and eff_cliff <= 1.0
                and float(of["open_all_std"]) >= 0.65
                and float(of["open_six_std"]) >= 0.45
            ):
                static_open_pen = 0.25 * raw_pen
            else:
                static_open_pen = raw_pen
                if not is_flat_prefix and eff_cliff <= 1.0:
                    static_open_pen += max(0.0, 0.65 - open_first_std) * 6.0
                elif is_flat_prefix and eff_cliff > 1.0:
                    static_open_pen += 6.0
            if float(of["open_six_std"]) < 0.25 and not bool(of["is_periodic_open"]):
                static_open_pen = max(static_open_pen, 18.0)

        open_evo_bonus = (
            min(open_first_std, 2.5) * 0.8 + min(float(of["open_med_diff"]), 2.0) * 1.2
            if (not is_flat_prefix and eff_cliff <= 1.0)
            else 0.0
        )
        early_eff = 0.0 if (is_flat_prefix or eff_cliff > 1.0) else early_med_diff * 1.0

        intro_deficit = max(0.0, float(np.median(mids[1:])) - mids[0] - 4.0)
        capped_mid = min(mid_mean, -18.0)
        capped_low = min(low_mean, -18.0)
        capped_entry = min(r05, r20, -20.0)
        evolution_score = (
            trimmed_mid_std * 1.8
            + evo_med_diff * 1.5
            + early_eff
            + open_evo_bonus
            + capped_mid * 0.40
            + capped_low * 0.25
            + capped_entry * 0.25
            - 1.2 * intro_deficit
            - 1.8 * eff_cliff
            - static_open_pen
        )

        entry_guard_hi = min(end_t, ct + max(2.0, min(8.0, 16.0 * spb)))
        outro_guard_lo = max(ct, end_t - max(2.0, min(12.0, 16.0 * spb)))
        entry_ov = _span_overlap_sec(dropouts, ct, entry_guard_hi)
        outro_ov = _span_overlap_sec(dropouts, outro_guard_lo, end_t)
        total_ov = _span_overlap_sec(dropouts, ct, end_t)

        dropout_adj = (
            (-25.0 - 2.0 * entry_ov if entry_ov > 0.0 else 0.0)
            + (-20.0 - 2.0 * outro_ov if outro_ov > 0.0 else 0.0)
            - 0.5 * total_ov
        )

        kick_adj = 0.0
        if len(kick_arr) >= 4:
            k_in_lo = int(np.searchsorted(kick_arr, ct, side="left"))
            k_in_hi = int(np.searchsorted(kick_arr, min(end_t, ct + 16.0 * spb), side="right"))
            k_out_lo = int(np.searchsorted(kick_arr, max(ct, end_t - 16.0 * spb), side="left"))
            k_out_hi = int(np.searchsorted(kick_arr, end_t, side="right"))
            in_kicks = k_in_hi - k_in_lo
            out_kicks = k_out_hi - k_out_lo
            if in_kicks >= 2 and out_kicks >= 2:
                kick_adj = 1.0
            elif in_kicks == 0 or out_kicks == 0:
                kick_adj = -6.0

        phrase_aligned = any(abs(b_sec - ct) <= 1.0 * spb for b_sec in drop_in_boundaries)
        phrase_adj = 1.5 if phrase_aligned else 0.0

        in_slice_end = min(end_t, ct + 16.0 * spb)
        out_slice_start = max(ct, end_t - 16.0 * spb)
        w_in_key = _span_key(ct, in_slice_end) if prev_out_key is not None else None
        w_out_key = _span_key(out_slice_start, end_t) if next_in_key is not None else None
        prev_rel = classify_harmonic_relation(prev_out_key, w_in_key) if (prev_out_key and w_in_key) else None
        next_rel = classify_harmonic_relation(w_out_key, next_in_key) if (next_in_key and w_out_key) else None
        harmony_adj = (
            (_harmonic_adjustment(prev_rel) if prev_rel is not None else 0.0)
            + (_harmonic_adjustment(next_rel) if next_rel is not None else 0.0)
        )

        sustained_bonus = (
            24.0 * (cand_beats / float(max(sustained_ref_beats, 16)))
            if sustained_ref_beats is not None
            else 0.0
        )
        score = evolution_score + dropout_adj + kick_adj + phrase_adj + harmony_adj + sustained_bonus

        start_frame = max(0, min(frames - 1, round(ct * rate)))
        end_frame = max(start_frame + 1, min(frames, round(end_t * rate)))
        return {
            "start_sec": round(float(ct), 4),
            "end_sec": round(float(end_t), 4),
            "start_frame": start_frame,
            "end_frame": end_frame,
            "duration_beats": int(cand_beats),
            "duration_sec": round(float(end_t - ct), 4),
            "score": round(float(score), 4),
            "evolution_score": round(float(evolution_score), 4),
            "spectral_mid_std_db": round(float(mid_std), 4),
            "spectral_mid_mean_dbfs": round(float(mid_mean), 4),
            "spectral_low_mean_dbfs": round(float(low_mean), 4),
            "entry_rms_05s_dbfs": round(float(r05), 4),
            "entry_rms_20s_dbfs": round(float(r20), 4),
            "entry_gate_passed": entry_gate_passed,
            "dropout_free": bool(total_ov <= 0.0),
            "entry_dropout_overlap_sec": round(float(entry_ov), 4),
            "outro_dropout_overlap_sec": round(float(outro_ov), 4),
            "total_dropout_overlap_sec": round(float(total_ov), 4),
            "phrase_aligned": bool(phrase_aligned),
            "window_in_key": w_in_key,
            "window_out_key": w_out_key,
            "prev_harmonic_relation": prev_rel,
            "next_harmonic_relation": next_rel,
        }

    def _snapped_start(base_s: float, max_start_s: float) -> float:
        if bar_sec > 0.0:
            k_bar = math.ceil((base_s - bar_origin_sec - 1e-6) / bar_sec)
            cand_s = bar_origin_sec + k_bar * bar_sec
            if base_s <= cand_s <= max_start_s:
                return cand_s
        return base_s

    step_s = 4.0 * bar_sec if bar_sec > 0.0 else 16.0 * spb
    evaluated: list[dict] = []
    if duration_beats is not None:
        aligned_desired = max(16, (duration_beats // 16) * 16)
        use_b = min(aligned_desired, max_avail_b)
        win_dur_s = use_b * spb
        max_start_s = max(eff_min_s, valid_end_s - win_dur_s)

        starts: list[float] = []
        cur_s = _snapped_start(eff_min_s, max_start_s)
        while cur_s <= max_start_s + 1e-6:
            starts.append(cur_s)
            cur_s += step_s
        for b_sec in drop_in_boundaries:
            if eff_min_s <= b_sec <= max_start_s and not any(
                abs(b_sec - s) < 2.0 * spb for s in starts
            ):
                starts.append(b_sec)
        if not starts:
            starts = [eff_min_s]
        starts.sort()

        all_cands = [_evaluate_candidate(ct, use_b) for ct in starts]
        gated = [c for c in all_cands if c["entry_gate_passed"]]
        if gated:
            evaluated = gated
        else:
            if max(c["entry_rms_20s_dbfs"] for c in all_cands) < -55.0:
                raise PocketError("No active audio above -55.0 dBFS found for cue placement")
            evaluated = all_cands
    else:
        # Auto dancefloor-sustaining mode: pick longest 16-beat aligned span covering active evolving body.
        scan_starts: list[float] = []
        cur_s = _snapped_start(eff_min_s, valid_end_s - 16.0 * spb)
        while cur_s <= valid_end_s - 16.0 * spb + 1e-6:
            scan_starts.append(cur_s)
            cur_s += step_s
        if not scan_starts:
            scan_starts = [eff_min_s]

        active_starts: list[float] = []
        max_r20 = -120.0
        for ct in scan_starts:
            r05 = _broad_db(ct, min(dur_s, ct + 0.5))
            r20 = _broad_db(ct, min(dur_s, ct + 2.0))
            max_r20 = max(max_r20, r20)
            if r05 >= _CUE_BEAT1_R05_MIN_DBFS and r20 >= _CUE_BEAT1_R20_MIN_DBFS:
                active_starts.append(ct)

        if not active_starts:
            if max_r20 < -55.0:
                raise PocketError("No active audio above -55.0 dBFS found for cue placement")
            active_starts = [eff_min_s]

        first_active = active_starts[0]
        for ct in active_starts:
            if _span_overlap_sec(dropouts, ct, min(valid_end_s, ct + max(2.0, min(8.0, 16.0 * spb)))) == 0.0:
                first_active = ct
                break

        max_span_s = valid_end_s - first_active
        body_starts = [ct for ct in active_starts if ct >= first_active]
        block_mids = [
            _mid_db(ct, min(valid_end_s, ct + 16.0 * spb))
            for ct in body_starts
        ]
        ref_span_s = max(10.0, 8.0 * bar_sec)
        ref_stds: list[float] = []
        block_stds: list[float] = []
        block_open: list[dict] = []
        for ct in body_starts:
            r_hi = min(valid_end_s, ct + ref_span_s)
            r_w = max(0.5, (r_hi - ct) / 4.0)
            r_vals = [
                _mid_db(ct + j * r_w, min(valid_end_s, ct + (j + 1) * r_w))
                for j in range(4)
                if ct + j * r_w < r_hi
            ]
            ref_stds.append(float(np.std(r_vals)) if len(r_vals) >= 2 else 0.0)

            b_hi = min(valid_end_s, ct + 16.0 * spb)
            sub_w = max(0.25, 0.5 * bar_sec)
            sub_vals = [
                _mid_db(ct + j * sub_w, min(b_hi, ct + (j + 1) * sub_w))
                for j in range(8)
                if ct + j * sub_w < b_hi - 1e-6
            ]
            block_stds.append(float(np.std(sub_vals)) if len(sub_vals) >= 2 else 0.0)
            block_open.append(_opening_features(ct, max(6.0, valid_end_s - ct)))

        body_evo_ref = float(np.percentile(ref_stds, 75)) if ref_stds else 0.0
        body_std_med = float(np.median(block_stds)) if block_stds else 0.0
        evo_mids = [
            m
            for m, s, of in zip(block_mids, block_stds, block_open)
            if s >= 0.45 and _eff_cliff(of) < 1.5
        ]
        non_cliff_mids = [
            m
            for m, of in zip(block_mids, block_open)
            if _eff_cliff(of) < 1.5
        ]
        if evo_mids:
            body_mid_ref = float(np.median(evo_mids))
        elif non_cliff_mids:
            tail_start = len(non_cliff_mids) // 3 if len(non_cliff_mids) >= 6 else 0
            body_mid_ref = float(np.median(non_cliff_mids[tail_start:]))
        else:
            body_mid_ref = float(np.median(block_mids)) if block_mids else -120.0

        trim_idx = 0
        last_static_mid: float | None = None
        while (
            trim_idx + 1 < len(body_starts)
            and (valid_end_s - body_starts[trim_idx + 1]) >= max(64.0 * spb, 0.35 * max_span_s)
        ):
            of = block_open[trim_idx]
            is_quiet = block_mids[trim_idx] < body_mid_ref - 4.0
            is_loud_static_intro = (
                block_stds[trim_idx] < 0.45 and block_mids[trim_idx] > body_mid_ref + 3.0
            )
            is_static = body_evo_ref >= 0.65 and (
                block_stds[trim_idx] < min(0.45, 0.45 * max(body_std_med, body_evo_ref))
                or (
                    ref_stds[trim_idx] < min(0.25, 0.30 * body_evo_ref)
                    and float(of["open_med_diff"]) < 0.30
                )
            )
            npd = float(of["non_periodic_drop"])
            osu = float(of["open_step_up"])
            bsd = float(of["broad_step_down"])
            lsd = float(of["low_step_down"])
            is_cliff_straddle = (
                npd >= 2.0
                or (body_evo_ref >= 0.65 and npd >= 1.5)
                or osu >= 2.0
                or bsd >= 2.0
                or lsd >= 2.0
            )
            if (
                is_cliff_straddle
                and npd >= 1.5
                and not bool(of["is_flat_prefix"])
                and osu < 2.0
                and bsd < 2.0
                and lsd < 2.0
            ):
                ct_cur = body_starts[trim_idx]
                la_lo = ct_cur + 8.0 * bar_sec
                la_hi = min(valid_end_s, la_lo + 24.0)
                if la_hi - la_lo >= bar_sec > 0.0:
                    later_bars = [
                        _mid_db(t_la, min(valid_end_s, t_la + bar_sec))
                        for t_la in np.arange(la_lo, la_hi - bar_sec + 1e-6, bar_sec)
                    ]
                    if later_bars and max(later_bars) >= float(of["peak_mid"]) - 2.2:
                        is_cliff_straddle = False
            is_plateau_straddle = (
                last_static_mid is not None
                and (
                    (
                        min(float(of["prefix_2hb_std"]), float(of["prefix_3hb_std"])) < 0.12
                        and abs(float(of["prefix_2hb_mean"]) - last_static_mid) <= 0.6
                    )
                    or (
                        float(of["pre_sub_std"]) < 0.12
                        and abs(float(of["pre_sub_mean"]) - last_static_mid) <= 0.6
                    )
                )
            )
            if (
                is_quiet
                or is_loud_static_intro
                or is_static
                or is_cliff_straddle
                or is_plateau_straddle
            ):
                last_static_mid = (
                    block_mids[trim_idx]
                    if (is_quiet or is_loud_static_intro or is_static)
                    else None
                )
                trim_idx += 1
            else:
                break

        trimmed_start = body_starts[trim_idx] if body_starts else first_active
        trim_limit = trimmed_start + min(
            max(16.0 * spb, step_s), 0.15 * max_span_s
        )
        cand_starts = [ct for ct in body_starts if trimmed_start <= ct <= trim_limit]
        if len(cand_starts) > 8:
            idx = np.linspace(0, len(cand_starts) - 1, 8, dtype=int)
            cand_starts = [cand_starts[int(i)] for i in idx]
        for b_sec in drop_in_boundaries:
            if (
                trimmed_start <= b_sec <= trim_limit
                and not any(abs(b_sec - s) < 2.0 * spb for s in cand_starts)
            ):
                cand_starts.append(b_sec)
        cand_starts = sorted(set(cand_starts))

        ref_b = max(16, int(((valid_end_s - trimmed_start) / spb) // 16) * 16)
        for ct in cand_starts:
            span_b = int(((valid_end_s - ct) / spb) // 16) * 16
            if span_b >= 16:
                evaluated.append(_evaluate_candidate(ct, span_b, sustained_ref_beats=ref_b))
        if not evaluated:
            evaluated = [_evaluate_candidate(eff_min_s, max_avail_b, sustained_ref_beats=max_avail_b)]
        use_b = evaluated[0]["duration_beats"]

    evaluated.sort(
        key=lambda c: (
            -c["score"],
            c["entry_dropout_overlap_sec"],
            c["outro_dropout_overlap_sec"],
            abs(c["start_sec"] - eff_min_s),
        )
    )
    top_candidates = evaluated[:max_candidates]
    for rank, item in enumerate(top_candidates, start=1):
        item["rank"] = rank
        if item["window_in_key"] is None:
            item["window_in_key"] = _span_key(
                item["start_sec"], min(item["end_sec"], item["start_sec"] + 16.0 * spb), force_pcm=True
            )
        if item["window_out_key"] is None:
            item["window_out_key"] = _span_key(
                max(item["start_sec"], item["end_sec"] - 16.0 * spb), item["end_sec"], force_pcm=True
            )

    if duration_beats is None and top_candidates:
        use_b = int(top_candidates[0]["duration_beats"])

    return {
        "schema": CUE_CANDIDATES_SCHEMA,
        "input_mode": input_mode,
        "source": {
            **source_meta,
            "duration_sec": round(float(dur_s), 4),
        },
        "recording_id": recording_id,
        "resolved_bpm": round(float(resolved_bpm), 4),
        "bpm_source": bpm_source,
        "bar_origin_sec": round(float(bar_origin_sec), 6),
        "requested_duration_beats": duration_beats,
        "aligned_duration_beats": int(use_b),
        "valid_end_sec": round(float(valid_end_s), 4),
        "trimmed_outro_sec": round(float(max(0.0, dur_s - valid_end_s)), 4),
        "outro_fade_threshold_dbfs": _CUE_OUTRO_FADE_DBFS,
        "entry_gate_thresholds_dbfs": {
            "r05_min": _CUE_BEAT1_R05_MIN_DBFS,
            "r20_min": _CUE_BEAT1_R20_MIN_DBFS,
        },
        "total_candidates_evaluated": len(evaluated),
        "candidates": top_candidates,
        "low_end_dropouts": [
            {
                "start_sec": round(float(s0), 4),
                "end_sec": round(float(s1), 4),
                "duration_sec": round(float(s1 - s0), 4),
            }
            for s0, s1 in dropouts
        ],
        "evidence_status": "hypothesis",
        "automatic_edit_authorized": False,
    }


def _validate_bpm_value(val: float, name: str = "native_bpm") -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        raise PocketError(f"{name} must be a finite number")
    fval = float(val)
    if not 20.0 <= fval <= 400.0:
        raise PocketError(f"{name} must be in [20, 400]")
    return fval


def _load_mono_audio_slice(
    source: str | Path | np.ndarray,
    *,
    start_sec: float = 0.0,
    duration_sec: float | None = None,
    sample_rate: int | None = None,
) -> tuple[np.ndarray, int]:
    if isinstance(start_sec, bool) or not isinstance(start_sec, (int, float)) or not math.isfinite(start_sec):
        raise PocketError("start_sec must be a finite number")
    s0_sec = float(start_sec)
    if s0_sec < 0.0:
        raise PocketError("start_sec must be >= 0.0")
    if duration_sec is not None and (
        isinstance(duration_sec, bool)
        or not isinstance(duration_sec, (int, float))
        or not math.isfinite(duration_sec)
        or float(duration_sec) <= 0.0
    ):
        raise PocketError("duration_sec must be a positive finite number")

    if isinstance(source, (str, Path)):
        p = Path(source).expanduser().resolve()
        if not p.is_file():
            raise PocketError(f"Audio file does not exist: {source}")
        try:
            info = sf.info(str(p))
            sr = int(info.samplerate)
            f0 = max(0, min(int(info.frames), round(s0_sec * sr)))
            if duration_sec is not None:
                f1 = min(int(info.frames), f0 + max(1, round(float(duration_sec) * sr)))
            else:
                f1 = int(info.frames)
            if f1 <= f0:
                raise PocketError("Audio slice is empty after start_sec")
            pcm, read_sr = sf.read(str(p), start=f0, stop=f1, dtype="float64", always_2d=True)
        except (OSError, RuntimeError) as exc:
            raise PocketError(f"Cannot decode audio file {source}: {exc}") from exc
        if not np.all(np.isfinite(pcm)):
            raise PocketError("Audio contains non-finite samples")
        return np.mean(pcm, axis=1), int(read_sr)

    arr = np.asarray(source)
    if arr.dtype == np.bool_ or arr.dtype.kind not in ("f", "i", "u"):
        raise PocketError("PCM audio must be a numeric array")
    arr_f = np.asarray(arr, dtype=np.float64)
    if arr_f.ndim not in (1, 2) or len(arr_f) < 1:
        raise PocketError("PCM audio must be a non-empty 1D or 2D array")
    if not np.all(np.isfinite(arr_f)):
        raise PocketError("Audio contains non-finite samples")
    if sample_rate is None or isinstance(sample_rate, bool) or not isinstance(sample_rate, int) or sample_rate <= 0:
        raise PocketError("sample_rate must be a positive integer when passing a PCM array")
    sr = int(sample_rate)
    mono = arr_f if arr_f.ndim == 1 else np.mean(arr_f, axis=1)
    f0 = max(0, min(len(mono), round(s0_sec * sr)))
    f1 = len(mono) if duration_sec is None else min(len(mono), f0 + max(1, round(float(duration_sec) * sr)))
    if f1 <= f0:
        raise PocketError("PCM slice is empty after start_sec")
    return mono[f0:f1], sr


def _percussive_odf_from_mono(mono: np.ndarray, sr: int, hop_sec: float = 0.005) -> tuple[np.ndarray, float]:
    hop = max(1, round(sr * hop_sec))
    actual_hop_sec = hop / float(sr)
    nb = len(mono) // hop
    if nb < 16:
        return np.zeros(max(1, nb), dtype=np.float64), actual_hop_sec

    parts: list[np.ndarray] = []
    weights: list[float] = []
    if sr > 500:
        sos_lo = butter(3, [40.0, min(200.0, sr * 0.45)], btype="bandpass", fs=sr, output="sos")
        lo = sosfilt(sos_lo, mono)
        lr = np.sqrt(np.mean(lo[: nb * hop].reshape(nb, hop) ** 2, axis=1) + 1e-12)
        lo_odf = np.maximum(0.0, np.diff(lr, prepend=lr[0]))
        lo_peak = float(np.max(lo_odf))
        if lo_peak > 1e-9:
            parts.append(lo_odf / lo_peak)
            weights.append(0.65)
    if sr > 2200:
        sos_hi = butter(3, [800.0, min(4500.0, sr * 0.45)], btype="bandpass", fs=sr, output="sos")
        hi = sosfilt(sos_hi, mono)
        hr = np.sqrt(np.mean(hi[: nb * hop].reshape(nb, hop) ** 2, axis=1) + 1e-12)
        hi_odf = np.maximum(0.0, np.diff(hr, prepend=hr[0]))
        hi_peak = float(np.max(hi_odf))
        if hi_peak > 1e-9:
            parts.append(hi_odf / hi_peak)
            weights.append(0.35)

    if not parts:
        return np.zeros(nb, dtype=np.float64), actual_hop_sec
    w_sum = sum(weights)
    comb = np.zeros(nb, dtype=np.float64)
    for part, w in zip(parts, weights):
        comb += (w / w_sum) * part
    return comb, actual_hop_sec


def _percussive_odf_from_events(
    kick_events: list[dict],
    snare_events: list[dict],
    sr: int,
    total_frames: int,
    hop_sec: float = 0.005,
) -> tuple[np.ndarray, float]:
    dur_s = max(1.0, total_frames / float(sr))
    nb = max(16, math.ceil(dur_s / hop_sec))
    env = np.zeros(nb, dtype=np.float64)
    sigma_bins = 0.010 / hop_sec
    rad = max(1, math.ceil(3.0 * sigma_bins))
    offs = np.arange(-rad, rad + 1)
    gauss = np.exp(-0.5 * (offs / max(sigma_bins, 0.5)) ** 2)

    for ev_list, band_w in ((kick_events, 1.0), (snare_events, 0.75)):
        for ev in ev_list:
            c = round((float(ev["frame"]) / float(sr)) / hop_sec)
            amp = band_w * float(ev.get("strength_relative", 1.0))
            lo = max(0, c - rad)
            hi = min(nb, c + rad + 1)
            if hi > lo:
                g_lo = lo - (c - rad)
                g_hi = g_lo + (hi - lo)
                env[lo:hi] += amp * gauss[g_lo:g_hi]
    return env, hop_sec


def _ratio_label(ratio: float) -> str:
    if abs(ratio - 0.75) < 1e-3:
        return "0.75x"
    if abs(ratio - 1.0) < 1e-3:
        return "1.00x"
    if abs(ratio - (4.0 / 3.0)) < 1e-3:
        return "1.333x"
    if abs(ratio - 1.5) < 1e-3:
        return "1.50x"
    if abs(ratio - 0.625) < 1e-3:
        return "0.625x"
    if abs(ratio - 1.6) < 1e-3:
        return "1.60x"
    return f"{ratio:.3f}x"


def _fold_type_for_ratio(ratio: float) -> str | None:
    if abs(ratio - (4.0 / 3.0)) < 1e-3:
        return "3:4"
    if abs(ratio - 0.75) < 1e-3:
        return "4:3"
    if abs(ratio - 1.5) < 1e-3:
        return "2:3"
    if abs(ratio - (2.0 / 3.0)) < 1e-3:
        return "3:2"
    if abs(ratio - 1.6) < 1e-3:
        return "5:8"
    if abs(ratio - 0.625) < 1e-3:
        return "8:5"
    return f"ratio_{ratio:.3f}x"


def _evaluate_fold_autocorr(
    odf: np.ndarray,
    hop_sec: float,
    candidate_bpm: float,
    *,
    ratios: tuple[float, ...] = (0.75, 1.0, 4.0 / 3.0, 1.5),
    include_5_8: bool = True,
    threshold: float = 0.12,
) -> dict:
    r0 = float(np.dot(odf, odf))
    dur_s = len(odf) * hop_sec
    tol_bins = max(1, round(0.020 / hop_sec))

    def _score_one(ratio: float) -> tuple[float, dict[str, float]]:
        test_bpm = candidate_bpm * ratio
        if test_bpm < 20.0 or test_bpm > 400.0 or r0 <= 1e-12:
            return 0.0, {"1b": 0.0, "2b": 0.0, "4b": 0.0, "8b": 0.0}
        beat_sec = 60.0 / test_bpm
        lag_vals: dict[str, float] = {}
        active: list[float] = []
        for k in (1, 2, 4, 8):
            lag_sec = k * beat_sec
            key = f"{k}b"
            if lag_sec >= 0.80 * dur_s:
                lag_vals[key] = 0.0
                continue
            center_lag = round(lag_sec / hop_sec)
            best_c = 0.0
            for d in range(-tol_bins, tol_bins + 1):
                lag = center_lag + d
                if 1 <= lag < len(odf):
                    c = float(np.dot(odf[:-lag], odf[lag:]) / r0)
                    best_c = max(best_c, c)
            lag_vals[key] = round(min(1.0, max(0.0, best_c)), 4)
            active.append(lag_vals[key])
        mean_sc = float(sum(active) / len(active)) if active else 0.0
        return round(mean_sc, 4), lag_vals

    ratio_scores: dict[str, float] = {}
    lag_breakdown: dict[str, dict[str, float]] = {}
    cand_results: list[tuple[float, float, str]] = []
    for r in ratios:
        lbl = _ratio_label(float(r))
        sc, lbd = _score_one(float(r))
        ratio_scores[lbl] = sc
        lag_breakdown[lbl] = lbd
        cand_results.append((float(r), sc, lbl))

    score_1x = ratio_scores.get("1.00x", _score_one(1.0)[0])

    extended_scores: dict[str, float] = {}
    if include_5_8:
        for ext_r in (0.625, 1.6):
            if any(abs(ext_r - r) < 1e-3 for r in ratios):
                continue
            lbl = _ratio_label(ext_r)
            sc, lbd = _score_one(ext_r)
            extended_scores[lbl] = sc
            lag_breakdown[lbl] = lbd
            # Flag 5:8 / 8:5 only when 1.00x is clearly weak or extended ratio decisively dominates.
            if score_1x < 0.45 or (sc - score_1x) > (threshold + 0.05):
                cand_results.append((ext_r, sc, lbl))

    non_1x = [(r, sc, lbl) for r, sc, lbl in cand_results if abs(r - 1.0) >= 1e-3]
    if non_1x:
        best_alt_r, best_alt_sc, best_alt_lbl = max(non_1x, key=lambda x: x[1])
    else:
        best_alt_r, best_alt_sc, best_alt_lbl = 1.0, score_1x, "1.00x"

    delta = round(best_alt_sc - score_1x, 4)
    fold_flagged = bool(delta > float(threshold))
    recommended_ratio = best_alt_r if fold_flagged else 1.0
    suggested_bpm = round(candidate_bpm * recommended_ratio, 4)
    fold_type = _fold_type_for_ratio(best_alt_r) if fold_flagged else None

    return {
        "schema": TEMPO_FOLD_CHECK_SCHEMA,
        "candidate_bpm": round(candidate_bpm, 4),
        "threshold": round(float(threshold), 4),
        "score_1x": round(score_1x, 4),
        "best_alt_ratio": round(best_alt_r, 4),
        "best_alt_label": best_alt_lbl,
        "best_alt_score": round(best_alt_sc, 4),
        "delta": delta,
        "fold_flagged": fold_flagged,
        "fold_type": fold_type,
        "recommended_ratio": round(recommended_ratio, 4),
        "suggested_bpm": suggested_bpm,
        "ratio_scores": ratio_scores,
        **({"extended_ratio_scores": extended_scores} if extended_scores else {}),
        "lag_breakdown": lag_breakdown,
    }


def detect_tempo_fold_autocorr(
    source: str | Path | np.ndarray,
    candidate_bpm: float,
    *,
    start_sec: float = 0.0,
    duration_sec: float | None = None,
    sample_rate: int | None = None,
    threshold: float = 0.12,
    ratios: tuple[float, ...] = (0.75, 1.0, 4.0 / 3.0, 1.5),
    include_5_8: bool = True,
) -> dict:
    """IMP-27: 1b+2b+4b+8b percussive autocorrelation fold check across (0.75x, 1.00x, 1.333x, 1.50x)."""
    bpm = _validate_bpm_value(candidate_bpm, "candidate_bpm")
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not math.isfinite(threshold):
        raise PocketError("threshold must be a finite number")
    if isinstance(source, (str, Path)):
        p = Path(source).expanduser().resolve()
        if not p.is_file():
            raise PocketError(f"Input file does not exist: {source}")
        is_sqlite = False
        try:
            with p.open("rb") as fh:
                is_sqlite = fh.read(16) == b"SQLite format 3\x00"
        except OSError as exc:
            raise PocketError(f"Cannot read input file {source}: {exc}") from exc
        if p.suffix.lower() == ".aural" or is_sqlite:
            return check_tempo_fold_sanity(
                candidate_bpm=bpm,
                aural_path=str(p),
                threshold=float(threshold),
                ratios=ratios,
                include_5_8=include_5_8,
            )

    mono, sr = _load_mono_audio_slice(
        source, start_sec=start_sec, duration_sec=duration_sec, sample_rate=sample_rate
    )
    odf, hop_sec = _percussive_odf_from_mono(mono, sr)
    return _evaluate_fold_autocorr(
        odf, hop_sec, bpm, ratios=ratios, include_5_8=include_5_8, threshold=float(threshold)
    )


def check_tempo_fold_sanity(
    *,
    candidate_bpm: float,
    audio_path: str | None = None,
    aural_path: str | None = None,
    pcm: np.ndarray | None = None,
    sample_rate: int | None = None,
    kick_events: list[dict] | None = None,
    snare_events: list[dict] | None = None,
    total_frames: int | None = None,
    start_sec: float = 0.0,
    duration_sec: float | None = None,
    threshold: float = 0.12,
    ratios: tuple[float, ...] = (0.75, 1.0, 4.0 / 3.0, 1.5),
    include_5_8: bool = True,
) -> dict:
    """IMP-27: Check candidate BPM against 1b+2b+4b+8b percussive autocorrelation from audio, AURAL, or events."""
    bpm = _validate_bpm_value(candidate_bpm, "candidate_bpm")
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not math.isfinite(threshold):
        raise PocketError("threshold must be a finite number")

    if pcm is not None:
        return detect_tempo_fold_autocorr(
            pcm,
            bpm,
            start_sec=start_sec,
            duration_sec=duration_sec,
            sample_rate=sample_rate,
            threshold=float(threshold),
            ratios=ratios,
            include_5_8=include_5_8,
        )
    if audio_path is not None:
        return detect_tempo_fold_autocorr(
            audio_path,
            bpm,
            start_sec=start_sec,
            duration_sec=duration_sec,
            threshold=float(threshold),
            ratios=ratios,
            include_5_8=include_5_8,
        )
    if kick_events is not None:
        if sample_rate is None or total_frames is None or sample_rate <= 0 or total_frames <= 0:
            raise PocketError("sample_rate and total_frames must be positive ints when passing kick_events")
        odf, hop_sec = _percussive_odf_from_events(
            kick_events, snare_events or [], int(sample_rate), int(total_frames)
        )
        return _evaluate_fold_autocorr(
            odf, hop_sec, bpm, ratios=ratios, include_5_8=include_5_8, threshold=float(threshold)
        )
    if aural_path is not None:
        with _reader(aural_path) as (db, meta):
            sr = int(meta["source"]["sample_rate"])
            frames = int(meta["source"]["frames"])
            k_evs: list[dict] = []
            s_evs: list[dict] = []
            for row in db.execute(
                "SELECT start_frame,value FROM records WHERE layer='rhythm.attack' ORDER BY start_frame,id"
            ):
                val = json.loads(row["value"])
                band = val.get("band")
                ev = {
                    "frame": int(row["start_frame"]),
                    "strength_relative": float(val.get("strength_relative", 1.0)),
                }
                if band == "kick_attack":
                    k_evs.append(ev)
                elif band == "snare_clap":
                    s_evs.append(ev)
        odf, hop_sec = _percussive_odf_from_events(k_evs, s_evs, sr, frames)
        return _evaluate_fold_autocorr(
            odf, hop_sec, bpm, ratios=ratios, include_5_8=include_5_8, threshold=float(threshold)
        )
    raise PocketError("check_tempo_fold_sanity requires pcm, audio_path, aural_path, or kick_events")


def _compute_triplet_and_feel_from_mono(
    mono: np.ndarray,
    sr: int,
    native_bpm: float,
) -> dict:
    hop = max(1, round(sr * 0.005))  # 5 ms frames
    hop_sec = hop / float(sr)
    nb = len(mono) // hop
    if nb < 32:
        return {
            "four_on_floor_score": 0.0,
            "triplet_ratio": 0.5,
            "brightness_db": 0.0,
            "straight_energy": 0.0,
            "triplet_energy": 0.0,
            "active_subdivision_energy": False,
        }

    # 1. Low band [40, 140] Hz for brightness denominator and [40, 160] Hz for kick anchor & 4-on-floor ACF.
    if sr > 400:
        sos_low_b = butter(3, [40.0, min(140.0, sr * 0.45)], btype="bandpass", fs=sr, output="sos")
        low_b_sig = sosfilt(sos_low_b, mono)
        e_low = float(np.mean(low_b_sig**2))

        sos_lo = butter(3, [40.0, min(160.0, sr * 0.45)], btype="bandpass", fs=sr, output="sos")
        lo = sosfilt(sos_lo, mono)
        lr = np.sqrt(np.mean(lo[: nb * hop].reshape(nb, hop) ** 2, axis=1) + 1e-12)
        lo_odf = np.maximum(0.0, np.diff(lr, prepend=lr[0]))
    else:
        e_low = float(np.mean(mono**2))
        lo_odf = np.zeros(nb, dtype=np.float64)

    # 2. High band [1400, 9000] Hz for brightness numerator and straight-16th vs triplet subdivision detector.
    if sr > 3200:
        hi_top = min(9000.0, sr * 0.45)
        sos_hi = butter(3, [1400.0, hi_top], btype="bandpass", fs=sr, output="sos")
        hi = sosfilt(sos_hi, mono)
        e_high = float(np.mean(hi**2))
        hr = np.sqrt(np.mean(hi[: nb * hop].reshape(nb, hop) ** 2, axis=1) + 1e-12)
        hi_odf = np.maximum(0.0, np.diff(hr, prepend=hr[0]))
    else:
        e_high = 0.0
        hi_odf = np.zeros(nb, dtype=np.float64)

    if e_low <= 1e-15 and e_high <= 1e-15:
        brightness_db = 0.0
    else:
        brightness_db = 10.0 * math.log10(max(e_high, 1e-18) / max(e_low, 1e-18))

    # 3. four_on_floor_score: normalized 1-beat lag autocorrelation of low-band kick ODF.
    r0_lo = float(np.dot(lo_odf, lo_odf))
    fof_score = 0.0
    if r0_lo > 1e-9:
        lag_1b = round((60.0 / native_bpm) / hop_sec)
        tol = max(1, round(0.020 / hop_sec))
        for d in range(-tol, tol + 1):
            lag = lag_1b + d
            if 1 <= lag < len(lo_odf):
                c = float(np.dot(lo_odf[:-lag], lo_odf[lag:]) / r0_lo)
                fof_score = max(fof_score, c)
    fof_score = min(1.0, max(0.0, fof_score))

    # 4. triplet_ratio (IMP-28): phase-invariant Beat-1-anchored [0.333, 0.667] vs [0.25, 0.50, 0.75] energy.
    t = np.arange(nb, dtype=np.float64) * hop_sec
    w = 2.0 * math.pi * (native_bpm / 60.0)
    lo_sum = float(np.sum(lo_odf))
    phi_0 = 0.0
    if lo_sum > 1e-6:
        z_beat = complex(np.sum(lo_odf * np.exp(-1j * w * t)))
        if abs(z_beat) / lo_sum >= 0.12:
            phi_0 = (math.atan2(z_beat.imag, z_beat.real) / (2.0 * math.pi)) % 1.0
        elif float(np.sum(hi_odf)) > 1e-6:
            z_hi = complex(np.sum(hi_odf * np.exp(-1j * w * t)))
            phi_0 = (math.atan2(z_hi.imag, z_hi.real) / (2.0 * math.pi)) % 1.0
    elif float(np.sum(hi_odf)) > 1e-6:
        z_hi = complex(np.sum(hi_odf * np.exp(-1j * w * t)))
        phi_0 = (math.atan2(z_hi.imag, z_hi.real) / (2.0 * math.pi)) % 1.0

    phase = np.mod(t * (native_bpm / 60.0) + phi_0, 1.0)
    tol_p = 0.042
    straight_mask = (
        (np.abs(phase - 0.25) < tol_p)
        | (np.abs(phase - 0.50) < tol_p)
        | (np.abs(phase - 0.75) < tol_p)
    )
    triplet_mask = (np.abs(phase - (1.0 / 3.0)) < tol_p) | (np.abs(phase - (2.0 / 3.0)) < tol_p)
    e_str = float(np.sum(hi_odf[straight_mask]))
    e_tri = float(np.sum(hi_odf[triplet_mask]))
    denom = e_str + e_tri
    if denom <= 1e-9:
        triplet_ratio = 0.5
        active_sub = False
    else:
        triplet_ratio = min(1.0, max(0.0, e_tri / denom))
        active_sub = True

    return {
        "four_on_floor_score": round(fof_score, 4),
        "triplet_ratio": round(triplet_ratio, 4),
        "brightness_db": round(brightness_db, 3),
        "straight_energy": round(e_str, 6),
        "triplet_energy": round(e_tri, 6),
        "active_subdivision_energy": active_sub,
    }


def compute_triplet_ratio(
    source: str | Path | np.ndarray,
    *,
    native_bpm: float,
    start_sec: float = 0.0,
    duration_sec: float = 20.0,
    sample_rate: int | None = None,
) -> float:
    """IMP-28: Measure high-band (1.4-9 kHz) beat-phase triplet_ratio in [0.0, 1.0].

    Values <= 0.36 indicate straight-16th subdivisions; >= 0.56 indicate triplet/shuffle feel.
    """
    bpm = _validate_bpm_value(native_bpm, "native_bpm")
    mono, sr = _load_mono_audio_slice(
        source, start_sec=start_sec, duration_sec=duration_sec, sample_rate=sample_rate
    )
    res = _compute_triplet_and_feel_from_mono(mono, sr, bpm)
    return float(res["triplet_ratio"])


def analyze_groove_feel_and_brightness(
    path: str | None = None,
    *,
    audio_path: str | None = None,
    aural_path: str | None = None,
    pcm: np.ndarray | None = None,
    sample_rate: int | None = None,
    native_bpm: float | None = None,
    start_sec: float = 0.0,
    duration_sec: float | None = 20.0,
) -> dict:
    """IMP-29: Measure four_on_floor_score, triplet_ratio, and brightness_db (1.4-9 kHz vs 40-140 Hz)."""
    resolved_audio = audio_path
    resolved_aural = aural_path
    if path is not None:
        p = Path(path).expanduser().resolve()
        if not p.is_file():
            raise PocketError(f"Input file does not exist: {path}")
        if p.suffix.lower() == ".aural":
            resolved_aural = str(p)
        else:
            resolved_audio = str(p)

    bpm = _validate_bpm_value(native_bpm, "native_bpm") if native_bpm is not None else None
    if bpm is None and resolved_aural is not None:
        summary = aural_tempo_summary(path=resolved_aural)
        if summary.get("recommended_bpm") is not None:
            bpm = float(summary["recommended_bpm"])

    if pcm is not None:
        mono, sr = _load_mono_audio_slice(
            pcm, start_sec=start_sec, duration_sec=duration_sec, sample_rate=sample_rate
        )
    elif resolved_audio is not None:
        mono, sr = _load_mono_audio_slice(
            resolved_audio, start_sec=start_sec, duration_sec=duration_sec
        )
    else:
        raise PocketError("analyze_groove_feel_and_brightness requires audio_path/path or pcm")

    if bpm is None:
        pcm_2d = mono[:, None]
        kicks = _detect_band_attacks(pcm_2d, sr, "kick_attack", DRUM_BANDS["kick_attack"])
        snares = _detect_band_attacks(pcm_2d, sr, "snare_clap", DRUM_BANDS["snare_clap"])
        hyps = reconcile_grid_hypotheses(kicks, snares, sr, len(mono))
        if not hyps:
            raise PocketError("Could not resolve native_bpm from audio; pass native_bpm explicitly")
        bpm = float(hyps[0]["bpm"])

    metrics = _compute_triplet_and_feel_from_mono(mono, sr, bpm)
    tri = metrics["triplet_ratio"]
    fof = metrics["four_on_floor_score"]

    if not metrics["active_subdivision_energy"]:
        sub_class = "neutral"
    elif tri <= 0.36:
        sub_class = "straight_16th"
    elif tri >= 0.56:
        sub_class = "triplet_shuffle"
    else:
        sub_class = "neutral"

    if sub_class == "triplet_shuffle":
        feel_class = "triplet_shuffle"
    elif fof >= 0.22:
        feel_class = "four_on_floor"
    elif fof <= 0.05:
        feel_class = "broken_syncopated"
    else:
        feel_class = "straight_groove"

    return {
        "schema": GROOVE_FEEL_SCHEMA,
        "native_bpm": round(bpm, 4),
        "start_sec": round(float(start_sec), 4),
        "duration_sec": round(len(mono) / float(sr), 4),
        "four_on_floor_score": fof,
        "triplet_ratio": tri,
        "brightness_db": metrics["brightness_db"],
        "straight_energy": metrics["straight_energy"],
        "triplet_energy": metrics["triplet_energy"],
        "active_subdivision_energy": metrics["active_subdivision_energy"],
        "subdivision_class": sub_class,
        "feel_class": feel_class,
        "evidence_status": "measurement",
        "automatic_edit_authorized": False,
    }


def aural_groove_feel(
    path: str | None = None,
    *,
    audio_path: str | None = None,
    aural_path: str | None = None,
    pcm: np.ndarray | None = None,
    sample_rate: int | None = None,
    native_bpm: float | None = None,
    start_sec: float = 0.0,
    duration_sec: float | None = 20.0,
) -> dict:
    """IMP-29: Public entry point for pure-measurement groove feel & brightness analysis."""
    return analyze_groove_feel_and_brightness(
        path=path,
        audio_path=audio_path,
        aural_path=aural_path,
        pcm=pcm,
        sample_rate=sample_rate,
        native_bpm=native_bpm,
        start_sec=start_sec,
        duration_sec=duration_sec,
    )


def _zero_phase_beat_origin(mono: np.ndarray, sr: int, bpm: float) -> float:
    period = 60.0 / bpm
    hop = max(1, round(sr * 0.001))
    hop_sec = hop / float(sr)
    nb = len(mono) // hop
    if nb < 16 or sr <= 350:
        return 0.0
    sos_lo = butter(4, [40.0, min(140.0, sr * 0.45)], btype="bandpass", fs=sr, output="sos")
    lo_p = sosfiltfilt(sos_lo, mono) ** 2
    lo_1ms = np.mean(lo_p[: nb * hop].reshape(nb, hop), axis=1)
    k_sm = np.ones(7, dtype=np.float64) / 7.0
    lo_env = np.sqrt(np.maximum(0.0, np.convolve(lo_1ms, k_sm, mode="same")))
    mx = max(float(np.max(lo_env)), 1e-9)
    flux = np.maximum(0.0, np.diff(np.log1p(20.0 * lo_env / mx), prepend=0.0))
    p_hops = period / hop_sec
    n_bins = max(8, round(p_hops))
    idx = np.clip(np.floor(np.arange(len(flux)) % p_hops).astype(np.int64), 0, n_bins - 1)
    hist = np.bincount(idx, weights=flux, minlength=n_bins)
    sm = np.roll(hist, 1) * 0.25 + hist * 0.5 + np.roll(hist, -1) * 0.25
    pk = int(np.argmax(sm))
    return float((pk * hop_sec) % period)


def verify_kick_step0_lock(
    source: str | Path | np.ndarray,
    *,
    native_bpm: float,
    beat1_sec: float = 0.0,
    window_sec: float = 16.0,
    max_offset_ms: float = 15.0,
    sample_rate: int | None = None,
) -> dict:
    """IMP-31: Verify zero-phase low-band (<=140 Hz) kick onset lands on step 0 (not step 1 / offbeat 16th)."""
    bpm = _validate_bpm_value(native_bpm, "native_bpm")
    if isinstance(beat1_sec, bool) or not isinstance(beat1_sec, (int, float)) or not math.isfinite(beat1_sec):
        raise PocketError("beat1_sec must be a finite number")
    b1_s = float(beat1_sec)
    if b1_s < 0.0:
        raise PocketError("beat1_sec must be >= 0.0")
    if isinstance(max_offset_ms, bool) or not isinstance(max_offset_ms, (int, float)) or float(max_offset_ms) <= 0.0:
        raise PocketError("max_offset_ms must be positive")

    period = 60.0 / bpm
    slice_start = max(0.0, b1_s - 0.5 * period)
    slice_dur = float(window_sec) + (b1_s - slice_start)
    mono, sr = _load_mono_audio_slice(
        source, start_sec=slice_start, duration_sec=slice_dur, sample_rate=sample_rate
    )
    rel_beat1 = b1_s - slice_start

    hop = max(1, round(sr * 0.001))  # 1 ms resolution
    hop_sec = hop / float(sr)
    nb = len(mono) // hop
    if nb < 16 or sr <= 350:
        return {
            "schema": KICK_STEP0_LOCK_SCHEMA,
            "native_bpm": round(bpm, 4),
            "beat1_sec": round(b1_s, 6),
            "locked_step": 0,
            "step0_locked": False,
            "kick_offset_ms": 0.0,
            "step_energies": [0.0, 0.0, 0.0, 0.0],
            "step0_energy_share": 0.0,
            "diagnostic": "no_low_band_kicks",
        }

    sos_lo = butter(4, [40.0, min(140.0, sr * 0.45)], btype="bandpass", fs=sr, output="sos")
    lo_p = sosfiltfilt(sos_lo, mono) ** 2
    lo_1ms = np.mean(lo_p[: nb * hop].reshape(nb, hop), axis=1)
    k_sm = np.ones(7, dtype=np.float64) / 7.0
    lo_env = np.sqrt(np.maximum(0.0, np.convolve(lo_1ms, k_sm, mode="same")))
    mx = float(np.max(lo_env))
    if mx <= 1e-8:
        return {
            "schema": KICK_STEP0_LOCK_SCHEMA,
            "native_bpm": round(bpm, 4),
            "beat1_sec": round(b1_s, 6),
            "locked_step": 0,
            "step0_locked": False,
            "kick_offset_ms": 0.0,
            "step_energies": [0.0, 0.0, 0.0, 0.0],
            "step0_energy_share": 0.0,
            "diagnostic": "no_low_band_kicks",
        }
    flux = np.maximum(0.0, np.diff(np.log1p(20.0 * lo_env / mx), prepend=0.0))
    total_flux = float(np.sum(flux))
    if total_flux <= 1e-9:
        return {
            "schema": KICK_STEP0_LOCK_SCHEMA,
            "native_bpm": round(bpm, 4),
            "beat1_sec": round(b1_s, 6),
            "locked_step": 0,
            "step0_locked": False,
            "kick_offset_ms": 0.0,
            "step_energies": [0.0, 0.0, 0.0, 0.0],
            "step0_energy_share": 0.0,
            "diagnostic": "no_low_band_kicks",
        }

    t_h = np.arange(nb, dtype=np.float64) * hop_sec
    phase = np.mod((t_h - rel_beat1) / period, 1.0)
    step_e: list[float] = []
    for step_idx in range(4):
        if step_idx == 0:
            mask = (phase < 0.08) | (phase >= 0.92)
        else:
            center = step_idx * 0.25
            mask = (phase >= center - 0.08) & (phase < center + 0.08)
        step_e.append(float(np.sum(flux[mask])))

    step_tot = sum(step_e)
    step_shares = [round(v / step_tot, 4) if step_tot > 0.0 else 0.0 for v in step_e]
    best_step = int(np.argmax(step_e)) if step_tot > 0.0 else 0

    # Wrapped phase histogram around rel_beat1 in [-period/2, +period/2) at 1 ms bins.
    rem = ((t_h - rel_beat1 + 0.5 * period) % period) - 0.5 * period
    n_bins = max(16, round(period / hop_sec))
    hist, edges = np.histogram(rem, bins=n_bins, range=(-0.5 * period, 0.5 * period), weights=flux)
    smooth = np.roll(hist, 1) * 0.25 + hist * 0.5 + np.roll(hist, -1) * 0.25
    pk = int(np.argmax(smooth))
    center_s = 0.5 * (float(edges[pk]) + float(edges[pk + 1]))
    near = np.abs(rem - center_s) <= 0.025
    offset_s = float(np.average(rem[near], weights=flux[near])) if (np.any(near) and float(np.sum(flux[near])) > 0.0) else center_s
    offset_ms = offset_s * 1000.0

    step0_locked = bool(best_step == 0 and abs(offset_ms) <= float(max_offset_ms))
    if step0_locked:
        diag = "ok"
    elif best_step != 0:
        diag = "offbeat_16th_lock"
    else:
        diag = "offset_exceeds_threshold"

    return {
        "schema": KICK_STEP0_LOCK_SCHEMA,
        "native_bpm": round(bpm, 4),
        "beat1_sec": round(b1_s, 6),
        "locked_step": best_step,
        "step0_locked": step0_locked,
        "kick_offset_ms": round(offset_ms, 3),
        "step_energies": step_shares,
        "step0_energy_share": step_shares[0],
        "diagnostic": diag,
    }


def score_bar1_beat1_parity(
    source: str | Path | np.ndarray,
    *,
    native_bpm: float,
    origin_seconds: float | None = None,
    start_sec: float = 0.0,
    duration_sec: float | None = None,
    sample_rate: int | None = None,
    beats_per_bar: int = 4,
    max_step0_offset_ms: float = 15.0,
) -> dict:
    """IMP-31: Score all quarter-note rotations q in {0..beats_per_bar-1} and lock Bar-1 Beat-1 + step 0."""
    bpm = _validate_bpm_value(native_bpm, "native_bpm")
    if isinstance(beats_per_bar, bool) or not isinstance(beats_per_bar, int) or not 2 <= beats_per_bar <= 12:
        raise PocketError("beats_per_bar must be an integer in [2, 12]")
    if origin_seconds is not None and (
        isinstance(origin_seconds, bool)
        or not isinstance(origin_seconds, (int, float))
        or not math.isfinite(origin_seconds)
        or float(origin_seconds) < 0.0
    ):
        raise PocketError("origin_seconds must be a non-negative finite number")

    mono, sr = _load_mono_audio_slice(
        source, start_sec=start_sec, duration_sec=duration_sec, sample_rate=sample_rate
    )
    period = 60.0 / bpm
    rel_origin = (
        (float(origin_seconds) - float(start_sec)) % period
        if origin_seconds is not None
        else _zero_phase_beat_origin(mono, sr, bpm)
    )

    hop = max(1, round(sr * 0.001))
    hop_sec = hop / float(sr)
    nb = len(mono) // hop
    dur_local = len(mono) / float(sr)

    if sr > 350 and nb >= 8:
        sos_lo = butter(4, [40.0, min(140.0, sr * 0.45)], btype="bandpass", fs=sr, output="sos")
        lo_p = sosfiltfilt(sos_lo, mono) ** 2
        lo_1ms = np.mean(lo_p[: nb * hop].reshape(nb, hop), axis=1)
        k_sm = np.ones(7, dtype=np.float64) / 7.0
        lo_env = np.sqrt(np.maximum(0.0, np.convolve(lo_1ms, k_sm, mode="same")))
        lo_flux = np.maximum(0.0, np.diff(np.log1p(20.0 * lo_env / max(float(np.max(lo_env)), 1e-9)), prepend=0.0))
    else:
        lo_flux = np.zeros(max(1, nb), dtype=np.float64)

    if sr > 2200 and nb >= 8:
        sos_hi = butter(4, [800.0, min(8000.0, sr * 0.45)], btype="bandpass", fs=sr, output="sos")
        hi_p = sosfiltfilt(sos_hi, mono) ** 2
        hi_1ms = np.mean(hi_p[: nb * hop].reshape(nb, hop), axis=1)
        k_sm = np.ones(7, dtype=np.float64) / 7.0
        hi_env = np.sqrt(np.maximum(0.0, np.convolve(hi_1ms, k_sm, mode="same")))
        hi_flux = np.maximum(0.0, np.diff(np.log1p(20.0 * hi_env / max(float(np.max(hi_env)), 1e-9)), prepend=0.0))
    else:
        hi_flux = np.zeros(max(1, nb), dtype=np.float64)

    kick_slots = np.zeros(beats_per_bar, dtype=np.float64)
    backbeat_slots = np.zeros(beats_per_bar, dtype=np.float64)
    boundary_slots = np.zeros(beats_per_bar, dtype=np.float64)
    n_beats = max(0, math.floor((dur_local - rel_origin) / period))
    pre_h = max(1, round(0.025 / hop_sec))
    post_h = max(2, round(0.045 / hop_sec))

    for b in range(n_beats):
        c_h = round((rel_origin + b * period) / hop_sec)
        h0 = max(0, c_h - pre_h)
        h1 = min(len(lo_flux), c_h + post_h + 1)
        if h1 > h0:
            slot = b % beats_per_bar
            kick_slots[slot] += float(np.sum(lo_flux[h0:h1]))
            backbeat_slots[slot] += float(np.sum(hi_flux[h0:h1]))

    if n_beats >= beats_per_bar * 4 and sr > 400:
        half_bar_f = max(1, round(0.5 * beats_per_bar * period * sr))
        band_p = np.abs(mono) ** 2
        cs = np.empty(len(band_p) + 1, dtype=np.float64)
        cs[0] = 0.0
        np.cumsum(band_p, dtype=np.float64, out=cs[1:])
        for b in range(beats_per_bar, n_beats - beats_per_bar):
            fc = round((rel_origin + b * period) * sr)
            f0 = max(0, fc - half_bar_f)
            f2 = min(len(mono), fc + half_bar_f)
            if fc > f0 and f2 > fc:
                e_pre = 10.0 * math.log10(max((cs[fc] - cs[f0]) / (fc - f0), 1e-18))
                e_post = 10.0 * math.log10(max((cs[f2] - cs[fc]) / (f2 - fc), 1e-18))
                step_db = abs(e_post - e_pre)
                if step_db >= 3.5:
                    boundary_slots[b % beats_per_bar] += step_db**2

    k_tot = float(np.sum(kick_slots))
    s_tot = float(np.sum(backbeat_slots))
    b_tot = float(np.sum(boundary_slots))
    k_norm = kick_slots / k_tot if k_tot > 1e-9 else np.full(beats_per_bar, 1.0 / beats_per_bar)
    s_norm = backbeat_slots / s_tot if s_tot > 1e-9 else np.full(beats_per_bar, 1.0 / beats_per_bar)
    b_norm = boundary_slots / b_tot if b_tot > 1e-9 else np.full(beats_per_bar, 1.0 / beats_per_bar)

    rotations: list[dict] = []
    for q in range(beats_per_bar):
        kick_on_q = float(k_norm[q])
        if beats_per_bar == 4:
            std_bb = float(s_norm[(q + 1) % 4] + s_norm[(q + 3) % 4])
            ht_bb = float(s_norm[(q + 2) % 4])
            is_halftime = bool(
                std_bb < 0.35 and ht_bb >= 0.45 and kick_on_q > float(k_norm[(q + 2) % 4]) + 0.05
            )
            bb_score = max(std_bb, 0.85 * ht_bb if is_halftime else 0.30 * ht_bb)
        else:
            std_bb = float(s_norm[(q + 1) % beats_per_bar])
            ht_bb = 0.0
            is_halftime = False
            bb_score = std_bb

        bound_sc = float(b_norm[q])
        total_sc = 0.45 * kick_on_q + 0.45 * bb_score + 0.10 * bound_sc
        rotations.append(
            {
                "q": q,
                "score": round(total_sc, 4),
                "kick_downbeat_share": round(kick_on_q, 4),
                "backbeat_24_share": round(std_bb, 4),
                "halftime_3_share": round(ht_bb, 4),
                "halftime_detected": is_halftime,
                "boundary_share": round(bound_sc, 4),
            }
        )

    best_rot = max(rotations, key=lambda r: (r["score"], -r["q"]))
    winning_q = int(best_rot["q"])
    rotations_ranked = sorted(rotations, key=lambda r: (-r["score"], r["q"]))
    bar_sec = beats_per_bar * period
    locked_rel = (rel_origin + winning_q * period) % bar_sec
    locked_beat1_sec = float(start_sec) + locked_rel

    step0_lock = verify_kick_step0_lock(
        mono,
        native_bpm=bpm,
        beat1_sec=locked_rel,
        window_sec=min(16.0, dur_local),
        max_offset_ms=max_step0_offset_ms,
        sample_rate=sr,
    )
    step0_lock["beat1_sec"] = round(locked_beat1_sec, 6)

    return {
        "schema": BAR1_PARITY_SCHEMA,
        "native_bpm": round(bpm, 4),
        "beats_per_bar": beats_per_bar,
        "origin_seconds": round(float(start_sec) + rel_origin, 6),
        "winning_q": winning_q,
        "aligned_to_q0": bool(winning_q == 0),
        "locked_bar1_beat1_sec": round(locked_beat1_sec, 6),
        "rotations": rotations_ranked,
        "kick_step0_lock": step0_lock,
        "step0_locked": bool(step0_lock["step0_locked"]),
        "evidence_status": "hypothesis",
        "automatic_edit_authorized": False,
    }
