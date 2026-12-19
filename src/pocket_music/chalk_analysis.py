# SPDX-License-Identifier: AGPL-3.0-only
"""Musical profile analysis for Chalk: tempo, swing/straight feel, meter, key,
extended jazz chord changes, instrumentation cues, and coarse style hypotheses.

Pure NumPy/SciPy, deterministic, zero ML dependencies. All outputs are explicitly
marked as algorithmic hypotheses (never conflated with ground truth or listening).
"""
from __future__ import annotations

import math
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from scipy.ndimage import median_filter
from scipy.signal import find_peaks, stft

from .assets import identify_audio
from .aural_harmony import _compute_chroma_vector, estimate_tonal_hypotheses
from .aural_jazz_harmony import (
    _BASS_HI_HZ,
    _CROSSOVER_HI_HZ,
    _CROSSOVER_LO_HZ,
    _FLATNESS_MAX,
    _MIN_SCORE,
    _RMS_FLOOR_DB,
    _UPPER_HI_HZ,
    _UPPER_LO_HZ,
    _bass_harmonic_salience,
    _compute_cqt_spectrogram,
    _estimate_tuning_cents,
    _fold_cqt_to_chroma,
    _peel_cqt_harmonics,
    _score_jazz_chords,
)
from .errors import PocketError
from .harmony_model import validate_key_context, validate_structured_chord

PROFILE_SCHEMA = "pocket.chalk-profile/v1"

_TONIC_TO_FIFTHS_MAJ = {
    "Cb": -7, "Gb": -6, "Db": -5, "Ab": -4, "Eb": -3, "Bb": -2, "F": -1,
    "C": 0, "G": 1, "D": 2, "A": 3, "E": 4, "B": 5, "F#": 6, "C#": 7,
    "G#": -4, "D#": -3, "A#": -2,
}
_TONIC_TO_FIFTHS_MIN = {
    "Ab": -7, "Eb": -6, "Bb": -5, "F": -4, "C": -3, "G": -2, "D": -1,
    "A": 0, "E": 1, "B": 2, "F#": 3, "C#": 4, "G#": 5, "D#": 6, "A#": 7,
    "Db": 4, "Gb": 3,
}
_MAJ_FIFTHS_TONIC = {
    -7: ("C", -1), -6: ("G", -1), -5: ("D", -1), -4: ("A", -1), -3: ("E", -1), -2: ("B", -1), -1: ("F", 0),
    0: ("C", 0), 1: ("G", 0), 2: ("D", 0), 3: ("A", 0), 4: ("E", 0), 5: ("B", 0), 6: ("F", 1), 7: ("C", 1),
}
_MIN_FIFTHS_TONIC = {
    -7: ("A", -1), -6: ("E", -1), -5: ("B", -1), -4: ("F", 0), -3: ("C", 0), -2: ("G", 0), -1: ("D", 0),
    0: ("A", 0), 1: ("E", 0), 2: ("B", 0), 3: ("F", 1), 4: ("C", 1), 5: ("G", 1), 6: ("D", 1), 7: ("A", 1),
}


def _to_mono(pcm: np.ndarray) -> np.ndarray:
    return np.mean(pcm, axis=1) if pcm.ndim == 2 else pcm


def detect_onset_origin_frame(
    pcm: np.ndarray,
    sr: int,
    *,
    threshold_dbfs: float = -42.0,
    min_silence_sec: float = 0.06,
) -> dict[str, Any]:
    """Detect leading silence before the first musical onset so Bar 1 aligns cleanly."""
    mono = _to_mono(pcm)
    if len(mono) < max(256, int(0.05 * sr)):
        return {"origin_frame": 0, "leading_silence_sec": 0.0, "trimmed": False}
    hop = max(64, round(0.005 * sr))  # ~5 ms frames
    n_fr = len(mono) // hop
    if n_fr < 4:
        return {"origin_frame": 0, "leading_silence_sec": 0.0, "trimmed": False}
    rms = np.sqrt(np.mean(mono[: n_fr * hop].reshape(n_fr, hop) ** 2, axis=1))
    peak_rms = float(np.max(rms))
    if peak_rms <= 1e-8:
        return {"origin_frame": 0, "leading_silence_sec": 0.0, "trimmed": False}
    thr = max(10.0 ** (threshold_dbfs / 20.0), peak_rms * 0.025)
    nz = np.where(rms >= thr)[0]
    if len(nz) == 0:
        return {"origin_frame": 0, "leading_silence_sec": 0.0, "trimmed": False}
    first_idx = int(nz[0])
    # Back up slightly to transient foot (up to 15 ms) while signal is descending
    back = max(0, first_idx - 3)
    while first_idx > back and rms[first_idx - 1] >= thr * 0.25:
        first_idx -= 1
    onset_frame = first_idx * hop
    silence_sec = onset_frame / float(sr)
    if silence_sec < min_silence_sec:
        return {"origin_frame": 0, "leading_silence_sec": round(silence_sec, 4), "trimmed": False}
    return {"origin_frame": int(onset_frame), "leading_silence_sec": round(silence_sec, 4), "trimmed": True}


def detect_tonal_bar1_frame(
    pcm: np.ndarray,
    sr: int,
    *,
    tempo_bpm: float,
    beat_phase_sec: float = 0.0,
    origin_frame: int = 0,
) -> dict[str, Any]:
    """Find the first beat on the beat grid where the tonal/rhythm-section Bar 1 begins
    (skipping drum-only count-ins and solo melodic pickups before bass entry) and measure
    any preceding melodic pickup duration."""
    mono = _to_mono(pcm)
    beat_sec = 60.0 / max(tempo_bpm, 20.0)
    max_scan = min(len(mono), origin_frame + round(24.0 * sr))
    seg = mono[origin_frame:max_scan]
    if len(seg) < max(2048, round(2.0 * beat_sec * sr)):
        return {"bar1_frame": origin_frame, "skipped_beats": 0, "has_pickup": False, "pickup_qn": [0, 1]}

    freqs, times, z_mat = stft(seg, fs=sr, nperseg=2048, noverlap=1536)
    mag = np.abs(z_mat)
    # Harmonic-only energy in 55..1800 Hz ignores hi-hat/stick count-ins completely!
    h_mag = median_filter(mag, size=(1, min(17, mag.shape[1])))
    tonal_band = (freqs >= 55.0) & (freqs <= 1800.0)
    bass_band = (freqs >= 45.0) & (freqs <= 200.0)
    tonal_rms = np.sqrt(np.mean(h_mag[tonal_band] ** 2, axis=0))
    bass_rms = np.sqrt(np.mean(h_mag[bass_band] ** 2, axis=0)) if np.any(bass_band) else np.zeros_like(tonal_rms)
    if len(tonal_rms) < 8 or float(np.max(tonal_rms)) <= 1e-8:
        return {"bar1_frame": origin_frame, "skipped_beats": 0, "has_pickup": False, "pickup_qn": [0, 1]}

    active_med = float(np.percentile(tonal_rms, 75))
    thr = max(active_med * 0.35, float(np.max(tonal_rms)) * 0.12)

    # Walk candidate beats starting at beat_phase_sec (relative to origin_frame)
    n_b = math.floor((times[-1] - beat_phase_sec) / beat_sec)
    bar1_beat = 0
    for b in range(max(1, n_b)):
        t0 = beat_phase_sec + b * beat_sec
        t1 = t0 + 0.85 * beat_sec
        mask = (times >= t0) & (times < t1)
        if np.any(mask) and float(np.mean(tonal_rms[mask])) >= thr:
            bar1_beat = b
            break

    # Check for solo melodic pickup before bass/rhythm-section entry:
    # If the track has a substantial bass part, and beat `bar1_beat` has weak bass (<42% of active bass p75)
    # while a beat 1..4 beats later enters with strong bass (>=65% of p75), anchor Bar 1 Beat 1 on bass entry!
    bass_p75 = float(np.percentile(bass_rms, 75))
    if bass_p75 >= active_med * 0.15 and bass_p75 > 1e-6:
        b_means: list[float] = []
        for b in range(bar1_beat, min(n_b, bar1_beat + 6)):
            t0 = beat_phase_sec + b * beat_sec
            t1 = t0 + 0.85 * beat_sec
            mask = (times >= t0) & (times < t1)
            b_means.append(float(np.mean(bass_rms[mask])) if np.any(mask) else 0.0)
        if b_means and b_means[0] < bass_p75 * 0.42:
            for offset in range(1, min(len(b_means), 5)):
                if b_means[offset] >= bass_p75 * 0.65:
                    bar1_beat += offset
                    break

    t_bar1 = beat_phase_sec + bar1_beat * beat_sec
    bar1_frame = int(origin_frame + round(t_bar1 * sr))

    # Inspect up to 3.5 beats BEFORE bar1_frame (in the full buffer, including before origin_frame)
    # to detect an 8th-note or multi-beat solo melodic pickup!
    has_pickup = False
    pickup_qn = [0, 1]
    pre_win_frames = min(bar1_frame, round(3.5 * beat_sec * sr))
    if pre_win_frames >= round(0.35 * beat_sec * sr):
        pre_start = bar1_frame - pre_win_frames
        pre_seg = mono[pre_start:bar1_frame]
        if len(pre_seg) >= 2048:
            pf, pt, pz = stft(pre_seg, fs=sr, nperseg=min(2048, len(pre_seg)), noverlap=min(1536, len(pre_seg) - 256))
            ph = median_filter(np.abs(pz), size=(1, min(11, pz.shape[1])))
            ptb = (pf >= 55.0) & (pf <= 1800.0)
            prms = np.sqrt(np.mean(ph[ptb] ** 2, axis=0))
            # Check activity right before Bar 1 (0.10..0.60 beats before bar1_frame)
            dt_end = (len(pre_seg) / float(sr)) - pt
            near_mask = (dt_end >= 0.10 * beat_sec) & (dt_end <= 0.60 * beat_sec)
            near_e = float(np.max(prms[near_mask])) if np.any(near_mask) else 0.0
            if near_e >= thr * 0.65:
                active_idx = np.where(prms >= thr * 0.55)[0]
                if len(active_idx) > 0:
                    first_t = float(pt[int(active_idx[0])])
                    span_beats = ((len(pre_seg) / float(sr)) - first_t) / beat_sec
                    # Snap span_beats up cleanly to half-beats in [0.5, 3.0]
                    half_steps = max(1, min(6, math.ceil(span_beats * 2.0 - 0.15)))
                    # Require silence or clear onset before the pickup (don't trigger on mid-phrase slice)
                    if first_t >= 0.15 * beat_sec or pre_start == 0:
                        has_pickup = True
                        f_pk = Fraction(half_steps, 2)
                        pickup_qn = [f_pk.numerator, f_pk.denominator]

    return {
        "bar1_frame": bar1_frame,
        "skipped_beats": int(bar1_beat),
        "has_pickup": has_pickup,
        "pickup_qn": pickup_qn,
    }


def _broadband_odf(mono: np.ndarray, sr: int, *, nperseg: int = 1024, hop: int = 256) -> tuple[np.ndarray, np.ndarray, float, np.ndarray, np.ndarray]:
    """Compute broadband log-spectral-flux onset detection function (50..6000 Hz)."""
    nperseg_eff = min(nperseg, max(256, len(mono) // 4))
    hop_eff = min(hop, nperseg_eff // 2)
    noverlap = nperseg_eff - hop_eff
    freqs, times, z_mat = stft(mono, fs=sr, nperseg=nperseg_eff, noverlap=noverlap)
    mag = np.log1p(10.0 * np.abs(z_mat))
    if mag.shape[1] < 4:
        return np.zeros(0), np.zeros(0), hop_eff / float(sr), freqs, np.abs(z_mat)
    flux = np.maximum(0.0, np.diff(mag, axis=1))
    band = (freqs >= 50.0) & (freqs <= min(6000.0, 0.45 * sr))
    if not np.any(band):
        band = np.ones(len(freqs), dtype=bool)
    odf = np.mean(flux[band], axis=0)
    win = max(5, round(0.15 * sr / hop_eff))
    local_mean = np.convolve(odf, np.ones(win) / float(win), mode="same")
    odf = np.maximum(0.0, odf - local_mean)
    dt = float(times[1] - times[0]) if len(times) > 1 else hop_eff / float(sr)
    return odf, times[1:], dt, freqs, np.abs(z_mat)


def _comb_bpm_from_odf(odf: np.ndarray, dt: float, *, min_bpm: float = 58.0, max_bpm: float = 210.0) -> tuple[float, float, list[dict[str, Any]]]:
    """Find best BPM and fold candidates via autocorrelation comb with parabolic refinement."""
    if len(odf) < 32 or float(np.sum(odf)) <= 1e-12:
        return 120.0, 0.0, []
    ac = np.correlate(odf, odf, mode="full")[len(odf) - 1 :]
    ac /= max(float(ac[0]), 1e-12)

    grid_bpms = np.arange(min_bpm, max_bpm + 0.01, 0.25)
    scores = np.zeros(len(grid_bpms), dtype=np.float64)
    raw_comb = np.zeros(len(grid_bpms), dtype=np.float64)
    for i, bpm in enumerate(grid_bpms):
        p = 60.0 / float(bpm) / dt
        c1 = float(ac[round(p)]) if round(p) < len(ac) else 0.0
        c2 = float(ac[round(2.0 * p)]) if round(2.0 * p) < len(ac) else 0.0
        c3 = float(ac[round(3.0 * p)]) if round(3.0 * p) < len(ac) else 0.0
        c4 = float(ac[round(4.0 * p)]) if round(4.0 * p) < len(ac) else 0.0
        comb = 1.0 * c1 + 0.70 * c2 + 0.35 * c3 + 0.50 * c4
        # Mild musical octave prior centered around 125 BPM so 120 beats 60/240 unless 60 is strongly favored
        prior = math.exp(-0.5 * (math.log2(float(bpm) / 125.0) / 0.62) ** 2)
        raw_comb[i] = comb
        scores[i] = comb * (0.76 + 0.24 * prior)

    best_idx = int(np.argmax(scores))
    best_bpm = float(grid_bpms[best_idx])
    best_sc = float(scores[best_idx])

    # Parabolic refinement around best_idx
    if 0 < best_idx < len(scores) - 1:
        denom = scores[best_idx - 1] - 2.0 * scores[best_idx] + scores[best_idx + 1]
        if abs(denom) > 1e-12:
            delta = float(np.clip(0.5 * (scores[best_idx - 1] - scores[best_idx + 1]) / denom, -0.5, 0.5))
            best_bpm = float(grid_bpms[best_idx]) + delta * 0.25

    # Prevent half-time collapse (e.g. 63.5 BPM instead of 127 BPM on blues/swing/latin):
    # if best_bpm < 82 and 2*best_bpm has a real beat-level autocorrelation peak, promote to 2*best_bpm.
    if best_bpm < 82.0 and 2.0 * best_bpm <= max_bpm:
        dbl_bpm = 2.0 * best_bpm
        lag_1 = round(60.0 / best_bpm / dt)
        lag_2 = round(60.0 / dbl_bpm / dt)
        dbl_idx = round((dbl_bpm - min_bpm) / 0.25)
        if (
            0 <= dbl_idx < len(scores)
            and lag_1 < len(ac)
            and lag_2 < len(ac)
            and float(ac[lag_2]) >= 0.48 * float(ac[lag_1])
            and float(scores[dbl_idx]) >= 0.65 * best_sc
        ):
            best_idx = dbl_idx
            best_bpm = float(grid_bpms[best_idx])
            best_sc = float(scores[best_idx])
            if 0 < best_idx < len(scores) - 1:
                denom = scores[best_idx - 1] - 2.0 * scores[best_idx] + scores[best_idx + 1]
                if abs(denom) > 1e-12:
                    delta = float(np.clip(0.5 * (scores[best_idx - 1] - scores[best_idx + 1]) / denom, -0.5, 0.5))
                    best_bpm = float(grid_bpms[best_idx]) + delta * 0.25

    # Check if snapping to nearest integer BPM is equally sharp (quantized DAW audio)
    nearest_int = round(best_bpm)
    snapped_bpm = best_bpm
    if abs(best_bpm - nearest_int) <= 0.35 and min_bpm <= nearest_int <= max_bpm:
        int_idx = round((nearest_int - min_bpm) / 0.25)
        if 0 <= int_idx < len(scores) and scores[int_idx] >= best_sc * 0.96:
            snapped_bpm = float(nearest_int)

    # Top distinct candidates (spaced by >= 4 BPM)
    order = np.argsort(-scores)
    cands: list[dict[str, Any]] = []
    for idx in order:
        b = float(grid_bpms[idx])
        if all(abs(b - c["bpm"]) >= 4.0 for c in cands):
            cands.append({"bpm": round(b, 2), "score": round(float(scores[idx]), 4), "raw_comb": round(float(raw_comb[idx]), 4)})
        if len(cands) >= 5:
            break
    return round(snapped_bpm, 2), round(best_bpm, 3), cands


def estimate_tempo_and_feel(
    pcm: np.ndarray,
    sr: int,
    *,
    origin_frame: int = 0,
    declared_bpm: float | None = None,
    max_analysis_sec: float = 120.0,
) -> dict[str, Any]:
    """Estimate tempo, stability, beat phase, and broadband swing vs. straight feel."""
    mono = _to_mono(pcm)
    seg = mono[origin_frame : min(len(mono), origin_frame + round(max_analysis_sec * sr))]
    if len(seg) < int(0.5 * sr):
        bpm = float(declared_bpm) if declared_bpm is not None else None
        return {
            "pulse_detected": declared_bpm is not None,
            "abstain_reason": None if declared_bpm is not None else "insufficient_duration",
            "onset_count": 0,
            "tempo_bpm": bpm,
            "fallback_clock_bpm": bpm if bpm is not None else 120.0,
            "raw_bpm": bpm,
            "tempo_candidates": [{"bpm": bpm, "score": 0.0}] if bpm is not None else [],
            "tempo_folds": {"half": round(bpm / 2.0, 2), "primary": bpm, "double": round(bpm * 2.0, 2)} if bpm is not None else None,
            "tempo_stability": "insufficient_duration",
            "beat_phase_sec": 0.0,
            "feel": "straight_8th" if declared_bpm is not None else "unpulsed",
            "is_swing": False,
            "swing_ratio": 0.5 if declared_bpm is not None else None,
            "swing_to_straight_ratio": 0.0,
            "subdivision_profile": {},
            "confidence": 0.0,
        }

    odf, t_odf, dt, odf_freqs, odf_stft_mag = _broadband_odf(seg, sr)
    # Count genuine musical attacks (either >= 2.4 dB broadband 30ms RMS jump OR >= 0.28 L1 pitch-class change),
    # which rejects < 2 dB intra-chord harmonic beating on sustained pads/ear-training chords while preserving legato lines.
    hop_a = max(1, round(0.010 * sr))
    win_a = max(hop_a * 2, round(0.035 * sr))
    onset_count = 1  # Leading musical entry at local origin counts as attack #1
    if len(seg) >= win_a + 3 * hop_a:
        n_a = 1 + (len(seg) - win_a) // hop_a
        idx_a = np.arange(n_a) * hop_a
        cs_a = np.concatenate(([0.0], np.cumsum(seg * seg)))
        rms_a = np.sqrt(np.maximum(0.0, (cs_a[idx_a + win_a] - cs_a[idx_a]) / float(win_a)))
        pk_a = max(float(np.max(rms_a)), 1e-12)
        rms_db_a = 20.0 * np.log10(np.maximum(rms_a, pk_a * 1e-3))
        d_db = np.maximum(0.0, rms_db_a[3:] - rms_db_a[:-3])
        amp_pks, _ = find_peaks(
            np.concatenate(([0.0], d_db, [0.0])),
            height=2.4,
            distance=max(1, round(0.11 / 0.010)),
            prominence=1.5,
        )
        attack_times = [float((int(p) - 1 + 3) * hop_a) / float(sr) for p in amp_pks]

        # Also count legato pitch-class transitions on STFT frames (active > -40 dB below peak)
        c_band = (odf_freqs >= 65.0) & (odf_freqs <= min(2400.0, 0.45 * sr))
        if np.any(c_band) and odf_stft_mag.shape[1] >= 8:
            sub_m = odf_stft_mag[c_band]
            pcs_b = np.rint(69.0 + 12.0 * np.log2(odf_freqs[c_band] / 440.0)).astype(int) % 12
            chr_m = np.zeros((12, sub_m.shape[1]), dtype=np.float64)
            for pc_i in range(12):
                sel_i = pcs_b == pc_i
                if np.any(sel_i):
                    chr_m[pc_i] = np.mean(sub_m[sel_i], axis=0)
            if chr_m.shape[1] >= 9:
                chr_m = median_filter(chr_m, size=(1, min(25, chr_m.shape[1])))
            col_s = np.sum(chr_m, axis=0)
            max_cs = max(float(np.max(col_s)), 1e-12)
            act_c = col_s >= 0.03 * max_cs
            chr_n = np.zeros_like(chr_m)
            chr_n[:, act_c] = chr_m[:, act_c] / np.maximum(col_s[act_c], 1e-12)
            step_c = max(2, round(0.080 / max(dt, 1e-4)))
            if chr_n.shape[1] > step_c + 2:
                both_act = act_c[step_c:] & act_c[:-step_c]
                l1_chg = np.sum(np.abs(chr_n[:, step_c:] - chr_n[:, :-step_c]), axis=0) * both_act
                c_pks, _ = find_peaks(
                    np.concatenate(([0.0], l1_chg, [0.0])),
                    height=0.38,
                    distance=max(1, round(0.16 / max(dt, 1e-4))),
                    prominence=0.22,
                )
                for cp in c_pks:
                    tc = float((int(cp) - 1 + step_c) * dt)
                    if all(abs(tc - ta) > 0.09 for ta in attack_times):
                        attack_times.append(tc)
        onset_count = 1 + len(attack_times)

    if declared_bpm is not None:
        bpm = float(declared_bpm)
        raw_bpm = bpm
        cands = [{"bpm": round(bpm, 2), "score": 1.0, "basis": "authored"}]
    else:
        bpm, raw_bpm, cands = _comb_bpm_from_odf(odf, dt)
        best_raw_comb = float(cands[0]["raw_comb"]) if cands else 0.0
        # Gate static sustained chords, 2-chord ear-training prompts, isolated intervals, and unpulsed pads
        # (< 4 musical attacks) so intra-chord harmonic beating never hallucinates 192 BPM or swing feel.
        if onset_count < 4 or best_raw_comb < 0.18:
            return {
                "pulse_detected": False,
                "abstain_reason": "insufficient_rhythmic_onsets",
                "onset_count": onset_count,
                "tempo_bpm": None,
                "fallback_clock_bpm": 120.0,
                "raw_bpm": None,
                "tempo_candidates": cands,
                "tempo_folds": None,
                "tempo_stability": "unpulsed_or_sustained",
                "chunk_bpms": [],
                "beat_phase_sec": 0.0,
                "feel": "unpulsed",
                "is_swing": False,
                "swing_ratio": None,
                "swing_to_straight_ratio": 0.0,
                "subdivision_profile": {},
                "confidence": 0.0,
            }

    # Check windowed tempo stability across 20s chunks if duration >= 40s
    stability = "steady"
    chunk_bpms: list[float] = []
    if len(seg) >= int(40.0 * sr) and declared_bpm is None:
        chunk_len = round(20.0 * sr / 256.0)
        for c0 in range(0, len(odf) - chunk_len + 1, chunk_len):
            cb, _, _ = _comb_bpm_from_odf(odf[c0 : c0 + chunk_len], dt)
            chunk_bpms.append(cb)
        if len(chunk_bpms) >= 2:
            # Measure ratio-normalized spread (tolerant of 2x/0.5x folds)
            diffs = []
            for cb in chunk_bpms:
                d_min = min(abs(cb - bpm), abs(cb * 2.0 - bpm), abs(cb * 0.5 - bpm))
                diffs.append(d_min)
            if max(diffs) > 3.5:
                stability = "variable_or_rubato"

    # Beat-phase 48-bin histogram anchored to argmax (beat 0)
    beat_sec = 60.0 / max(bpm, 20.0)
    n_bins = 48
    phase_bins = np.floor(((t_odf / beat_sec) % 1.0) * n_bins).astype(int) % n_bins
    hist = np.bincount(phase_bins, weights=odf, minlength=n_bins).astype(np.float64)
    ph_idx = int(np.argmax(hist))
    h = np.roll(hist, -ph_idx)
    h_sum = float(np.sum(h))
    if h_sum > 1e-12:
        h /= h_sum
    beat_phase_sec = (ph_idx / float(n_bins)) * beat_sec

    def _band(center_frac: float, hw: int = 2) -> float:
        c = round(center_frac * n_bins) % n_bins
        idx = [(c + d) % n_bins for d in range(-hw, hw + 1)]
        return float(np.sum(h[idx]))

    e_beat = _band(0.0, 2)
    e_16_1 = _band(0.25, 2)
    e_tri1 = _band(1.0 / 3.0, 2)
    e_8th = _band(0.50, 2)
    e_swg = _band(2.0 / 3.0, 2)
    e_16_3 = _band(0.75, 2)

    lo_b, hi_b = int(0.42 * n_bins), int(0.73 * n_bins)
    off_pk_bin = lo_b + int(np.argmax(h[lo_b : hi_b + 1]))
    off_pk_frac = off_pk_bin / float(n_bins)

    # Also evaluate feel at 0.5*bpm if bpm >= 145 (doubletime jazz can show straight at 2x or swing at 1x)
    sw_to_str = e_swg / max(e_8th, 1e-4)
    # Classify feel cleanly
    if e_swg > e_8th * 1.20 and 0.58 <= off_pk_frac <= 0.71 and e_16_1 < e_swg * 0.85:
        if e_tri1 >= e_swg * 0.55 and e_tri1 > e_16_1 * 1.25:
            feel = "compound_triplet"
        else:
            feel = "swing"
        is_swing = True
        conf = float(min(1.0, (e_swg - e_8th) / max(e_swg + e_8th, 1e-6)))
    elif e_tri1 > e_16_1 * 1.35 and e_swg > e_16_3 * 1.35 and e_swg > e_8th * 1.15:
        feel = "compound_triplet"
        is_swing = True
        conf = float(min(1.0, (e_swg + e_tri1 - e_8th) / max(e_swg + e_tri1 + e_8th, 1e-6)))
    elif (e_16_1 + e_16_3) > e_8th * 0.90 and (e_16_1 + e_16_3) > 0.16:
        feel = "straight_16th"
        is_swing = False
        conf = float(min(1.0, (e_8th + e_16_1 + e_16_3 - e_swg) / max(e_8th + e_16_1 + e_16_3 + e_swg, 1e-6)))
    else:
        feel = "straight_8th"
        is_swing = False
        conf = float(min(1.0, max(0.0, (e_8th - e_swg) / max(e_8th + e_swg, 1e-6))))

    return {
        "pulse_detected": True,
        "abstain_reason": None,
        "onset_count": onset_count,
        "tempo_bpm": round(bpm, 2),
        "raw_bpm": round(raw_bpm, 3),
        "tempo_candidates": cands,
        "tempo_folds": {
            "half": round(bpm / 2.0, 2),
            "primary": round(bpm, 2),
            "double": round(bpm * 2.0, 2),
        },
        "tempo_stability": stability,
        "chunk_bpms": [round(x, 1) for x in chunk_bpms],
        "beat_phase_sec": round(beat_phase_sec, 4),
        "feel": feel,
        "is_swing": is_swing,
        "swing_ratio": round(off_pk_frac, 3),
        "swing_to_straight_ratio": round(min(99.0, sw_to_str), 2),
        "subdivision_profile": {
            "beat": round(e_beat, 4),
            "sixteenth_1": round(e_16_1, 4),
            "triplet_1": round(e_tri1, 4),
            "straight_8th": round(e_8th, 4),
            "swing_8th": round(e_swg, 4),
            "sixteenth_3": round(e_16_3, 4),
        },
        "confidence": round(max(0.0, conf), 3),
    }


def estimate_meter_hypotheses(
    pcm: np.ndarray,
    sr: int,
    *,
    tempo_bpm: float,
    beat_phase_sec: float = 0.0,
    origin_frame: int = 0,
    feel: str = "straight_8th",
    max_analysis_sec: float = 120.0,
) -> dict[str, Any]:
    """Estimate time signature (3/4, 4/4, 5/4, 6/8) via beat-synchronous accent & harmonic-change autocorrelation."""
    mono = _to_mono(pcm)
    seg = mono[origin_frame : min(len(mono), origin_frame + round(max_analysis_sec * sr))]
    beat_sec = 60.0 / max(tempo_bpm, 20.0)
    odf, t_odf, dt, freqs, stft_mag = _broadband_odf(seg, sr)
    if len(odf) < 16 or len(seg) < int(4.0 * beat_sec * sr):
        return {
            "recommended_meter": [4, 4],
            "label": "4/4",
            "downbeat_offset_beats": 0,
            "hypotheses": [{"beats": 4, "beat_type": 4, "label": "4/4", "score": 0.0}],
            "autocorrelation": {},
        }

    # Coarse 12-bin chroma from STFT (65..2200 Hz) for harmonic-change periodicity
    c_mask = (freqs >= 65.0) & (freqs <= min(2200.0, 0.45 * sr))
    c_f = freqs[c_mask]
    c_pc = np.rint(69.0 + 12.0 * np.log2(c_f / 440.0)).astype(int) % 12
    sub_mag = stft_mag[c_mask]
    chroma = np.zeros((12, sub_mag.shape[1]), dtype=np.float64)
    for pc in range(12):
        sel = c_pc == pc
        if np.any(sel):
            chroma[pc] = np.mean(sub_mag[sel], axis=0)

    n_beats = int(np.floor((t_odf[-1] - beat_phase_sec) / beat_sec))
    if n_beats < 12:
        return {
            "recommended_meter": [4, 4],
            "label": "4/4",
            "downbeat_offset_beats": 0,
            "hypotheses": [{"beats": 4, "beat_type": 4, "label": "4/4", "score": 0.0}],
            "autocorrelation": {},
        }

    b_odf = np.zeros(n_beats, dtype=np.float64)
    b_chr = np.zeros((12, n_beats), dtype=np.float64)
    for bi in range(n_beats):
        bt0 = beat_phase_sec + bi * beat_sec
        bt1 = bt0 + beat_sec
        i0 = max(0, int((bt0 - 0.12 * beat_sec) / dt))
        i1 = min(len(odf), int((bt0 + 0.12 * beat_sec) / dt))
        if i1 > i0:
            b_odf[bi] = float(np.max(odf[i0:i1]))
        j0 = max(0, int(bt0 / dt))
        j1 = min(chroma.shape[1], int(bt1 / dt))
        if j1 > j0:
            v = np.mean(chroma[:, j0:j1], axis=1)
            vn = float(np.linalg.norm(v))
            b_chr[:, bi] = v / vn if vn > 1e-9 else 0.0

    h_chg = np.zeros(n_beats, dtype=np.float64)
    h_chg[1:] = np.linalg.norm(np.diff(b_chr, axis=1), axis=0)

    def _ac(seq: np.ndarray) -> dict[int, float]:
        x = seq - float(np.mean(seq))
        a = np.correlate(x, x, mode="full")[len(x) - 1 :]
        a /= max(float(a[0]), 1e-12)
        return {k: float(a[k]) if k < len(a) else 0.0 for k in (2, 3, 4, 5, 6, 8)}

    ao = _ac(b_odf)
    ah = _ac(h_chg)
    comb = {k: round(0.55 * ao[k] + 0.45 * ah[k], 4) for k in (2, 3, 4, 5, 6, 8)}

    # Score canonical meters: 4/4, 3/4, 6/8, 5/4
    # A strong 8-beat (2-bar) periodicity (e.g. 2-bar Latin clave or alternating bars) is classic 4/4!
    s4 = max(comb[4], 0.85 * comb[8]) + 0.20 * max(0.0, comb[8]) + 0.15 * max(0.0, comb[2])
    s3 = comb[3] + 0.35 * max(0.0, comb[6]) - 0.15 * max(0.0, comb[4])
    s5 = comb[5] - 0.15 * max(0.0, max(comb[4], comb[8]))
    # Distinguish 6/8 (compound duple: 6 beats with strong 3+6 and compound/triplet or fast tempo >= 145) vs 3/4
    is_compound_six = (feel == "compound_triplet" or tempo_bpm >= 145.0) and comb[6] >= comb[3] * 0.75

    hyps = [
        {"beats": 4, "beat_type": 4, "label": "4/4", "score": round(s4, 4)},
        {
            "beats": 6 if is_compound_six else 3,
            "beat_type": 8 if is_compound_six else 4,
            "label": "6/8" if is_compound_six else "3/4",
            "score": round(s3, 4),
        },
        {"beats": 5, "beat_type": 4, "label": "5/4", "score": round(s5, 4)},
    ]
    # Mild music-theoretic prior for 4/4 unless 3/4 or 5/4 clearly beats it
    ranked = sorted(
        hyps,
        key=lambda row: -(row["score"] + (0.08 if row["label"] == "4/4" else 0.0)),
    )
    best = ranked[0]
    if best["label"] in ("3/4", "6/8") and (comb[3] <= 0.15 or s3 <= s4 + 0.08):
        best = next(h for h in hyps if h["label"] == "4/4")
    if best["label"] == "5/4" and (comb[5] <= 0.25 or s5 <= max(s4, s3) + 0.12):
        best = next(h for h in hyps if h["label"] == "4/4")

    # Estimate downbeat offset (0 .. n_bar_beats - 1) within the bar
    bar_beats = 3 if best["label"] == "3/4" else (6 if best["label"] == "6/8" else best["beats"])
    downbeat_scores = []
    for off in range(bar_beats):
        idxs = np.arange(off, n_beats, bar_beats)
        sc = float(np.mean(0.50 * b_odf[idxs] + 0.50 * h_chg[idxs])) if len(idxs) else 0.0
        downbeat_scores.append(sc)
    downbeat_offset = int(np.argmax(downbeat_scores))

    return {
        "recommended_meter": [best["beats"], best["beat_type"]],
        "label": best["label"],
        "downbeat_offset_beats": downbeat_offset,
        "hypotheses": ranked,
        "autocorrelation": comb,
    }


def estimate_key_hypotheses(pcm: np.ndarray, sr: int, *, origin_frame: int = 0) -> dict[str, Any]:
    """Estimate top key/mode hypotheses using tonal pitch-class correlation over active audio."""
    mono = _to_mono(pcm)
    seg = mono[origin_frame:] if origin_frame < len(mono) - sr // 4 else mono
    chroma = _compute_chroma_vector(seg, sr)
    hyps = estimate_tonal_hypotheses(chroma)
    if not hyps:
        return {
            "recommended_key": {"fifths": 0, "mode": "major", "tonic": "C", "label": "C major", "score": 0.0},
            "hypotheses": [],
        }
    parsed = []
    for h in hyps[:4]:
        kstr = str(h.get("key") or "C major")
        parts = kstr.split()
        tonic = parts[0] if parts else "C"
        mode = "minor" if (len(parts) > 1 and parts[1].lower().startswith("min")) else "major"
        fifths = (_TONIC_TO_FIFTHS_MIN if mode == "minor" else _TONIC_TO_FIFTHS_MAJ).get(tonic, 0)
        parsed.append({
            "fifths": fifths,
            "mode": mode,
            "tonic": tonic,
            "label": f"{tonic} {mode}",
            "score": round(float(h.get("score", 0.0)), 4),
        })
    return {"recommended_key": parsed[0], "hypotheses": parsed}


def _fifths_to_key_context(ks: dict[str, Any]) -> dict[str, Any]:
    mode = str(ks.get("mode", "major"))
    fifths = int(ks.get("fifths", 0))
    if mode == "none":
        return validate_key_context({"tonic": {"step": "C", "alter": 0}, "mode": "atonal_none"})
    step, alter = (_MIN_FIFTHS_TONIC if mode == "minor" else _MAJ_FIFTHS_TONIC)[fifths]
    return validate_key_context({"tonic": {"step": step, "alter": alter}, "mode": mode})


_CHORD_WHITE_NORM = {("C", -1): ("B", 0), ("F", -1): ("E", 0), ("E", 1): ("F", 0), ("B", 1): ("C", 0)}
_SHARP_TO_FLAT = {("A", 1): ("B", -1), ("D", 1): ("E", -1), ("G", 1): ("A", -1), ("C", 1): ("D", -1)}
_RARE_QUALITIES = frozenset({"7alt", "m_maj7"})


def _clean_chord_spelling(chord: dict[str, Any], key_fifths: int) -> dict[str, Any]:
    if chord.get("kind") != "chord":
        return chord
    out = dict(chord)
    out.pop("symbol", None)
    for field in ("root", "bass"):
        sp = out.get(field)
        if not isinstance(sp, dict):
            continue
        pair = (sp["step"], sp["alter"])
        if abs(key_fifths) < 6 and pair in _CHORD_WHITE_NORM:
            st, al = _CHORD_WHITE_NORM[pair]
            out[field] = {"step": st, "alter": al}
        elif key_fifths <= 0 and pair in _SHARP_TO_FLAT:
            st, al = _SHARP_TO_FLAT[pair]
            out[field] = {"step": st, "alter": al}
    if out.get("bass") is not None and out["bass"] == out["root"]:
        out["bass"] = None
    return validate_structured_chord(out)


def _select_parsimonious_candidate(candidates: list[dict[str, Any]], key_fifths: int) -> dict[str, Any]:
    """Avoid exotic color chords (7alt, m_maj7) unless they clearly beat standard qualities."""
    scored = []
    for c in candidates:
        pen = 0.04 if c["chord"]["quality"] in _RARE_QUALITIES else 0.0
        clean_ch = _clean_chord_spelling(c["chord"], key_fifths)
        scored.append((c["score"] - pen, c["score"], {**c, "chord": clean_ch, "label": clean_ch["symbol"]}))
    scored.sort(key=lambda row: (-row[0], -row[1]))
    return scored[0][2]


def _qn_to_frame(target_qn: Fraction, tempo_map: list[tuple[Fraction, Fraction]], sr: int, origin_frame: int) -> int:
    sec = Fraction(0)
    for idx, (s_qn, bpm) in enumerate(tempo_map):
        if target_qn <= s_qn:
            break
        nxt = tempo_map[idx + 1][0] if idx + 1 < len(tempo_map) else target_qn
        seg_end = min(target_qn, nxt)
        if seg_end > s_qn:
            sec += (seg_end - s_qn) * Fraction(60) / bpm
    return origin_frame + round(float(sec) * sr)


def extract_chord_changes(
    pcm: np.ndarray,
    sr: int,
    *,
    origin_frame: int,
    tempo_map: list[tuple[Fraction, Fraction]],
    measures: list[dict[str, Any]],
    key_signature: dict[str, Any],
    beats_per_slice: int | None = None,
) -> dict[str, Any]:
    """Run split-register jazz VQT chord analysis on bar/half-bar slices and merge into score harmony."""
    mono = _to_mono(pcm)
    if len(mono) < max(256, int(0.5 * sr)) or not measures:
        return {"harmony": [], "slices": [], "tuning_offset_cents": 0.0, "summary": {}}

    kc = _fifths_to_key_context(key_signature)
    times, cqt_mag, freqs, _ = _compute_cqt_spectrogram(mono, sr)
    tuning_cents = _estimate_tuning_cents(cqt_mag, freqs)

    upper_mask = (freqs >= _UPPER_LO_HZ) & (freqs < _UPPER_HI_HZ)
    upper_cqt = cqt_mag.copy()
    if upper_cqt.shape[1] >= 5 and np.any(upper_mask):
        upper_cqt[upper_mask] = median_filter(upper_cqt[upper_mask], size=(1, 5))

    primary_bpm = float(tempo_map[0][1])
    full_bars = [m for m in measures if not m.get("pickup")]
    first_bar_qn = full_bars[0]["duration_qn"] if full_bars else measures[0]["duration_qn"]
    if beats_per_slice is not None:
        step_qn = Fraction(beats_per_slice, 1)
    elif first_bar_qn == Fraction(3, 1):
        step_qn = Fraction(3, 1)  # 1 chord per bar in 3/4
    elif primary_bpm >= 155.0:
        step_qn = first_bar_qn  # 1 chord per bar for uptempo tunes
    else:
        step_qn = Fraction(2, 1) if first_bar_qn >= Fraction(4, 1) else first_bar_qn

    # Build QN slices aligned strictly inside each full measure (never straddling barlines or pickups)
    qn_slices: list[tuple[Fraction, Fraction]] = []
    for m in measures:
        if m.get("pickup"):
            continue
        m0 = m["start_qn"]
        m1 = m0 + m["duration_qn"]
        cur = m0
        while cur < m1:
            nxt = min(m1, cur + step_qn)
            qn_slices.append((cur, nxt))
            cur = nxt

    raw_slices: list[dict[str, Any]] = []
    for q0, q1 in qn_slices:
        f0 = max(0, _qn_to_frame(q0, tempo_map, sr, origin_frame))
        f1 = min(len(mono), _qn_to_frame(q1, tempo_map, sr, origin_frame))
        if f1 <= f0 + 64:
            continue
        t0, t1 = f0 / float(sr), f1 / float(sr)
        seg = mono[f0:f1]
        rms = float(np.sqrt(np.mean(seg * seg)))
        rms_db = 20.0 * math.log10(max(rms, 1e-12))

        f_mask = (times >= t0) & (times < t1)
        if not np.any(f_mask):
            continue
        raw_spec = np.mean(cqt_mag[:, f_mask], axis=1)
        upper_spec = np.mean(upper_cqt[:, f_mask], axis=1)
        # Weight the downbeat portion (first 38% of slice) stronger for bass root estimation so
        # walking-bass passing tones on beats 3-4 don't hijack the chord root into awkward slash chords!
        downbeat_mask = (times >= t0) & (times < t0 + 0.38 * (t1 - t0))
        bass_spec = (
            (0.68 * np.mean(cqt_mag[:, downbeat_mask], axis=1) + 0.32 * raw_spec)
            if np.any(downbeat_mask)
            else raw_spec
        )

        u_mags = upper_spec[upper_mask]
        flatness = (
            float(np.exp(np.mean(np.log(np.maximum(u_mags, 1e-12)))) / float(np.mean(u_mags)))
            if len(u_mags) and float(np.mean(u_mags)) > 1e-12
            else 1.0
        )
        if rms_db < _RMS_FLOOR_DB or flatness > _FLATNESS_MAX:
            raw_slices.append({"start_qn": q0, "end_qn": q1, "chord": None, "label": None, "score": 0.0, "candidates": []})
            continue

        bass_sal, _ = _bass_harmonic_salience(bass_spec, freqs, tuning_cents)
        bass_mask = freqs < _BASS_HI_HZ
        if np.any(bass_mask):
            f_b = freqs[bass_mask]
            b_mags = bass_spec[bass_mask].astype(np.float64, copy=True)
            in_xb = (f_b >= _CROSSOVER_LO_HZ) & (f_b < _CROSSOVER_HI_HZ)
            if np.any(in_xb):
                frac_b = (f_b[in_xb] - _CROSSOVER_LO_HZ) / (_CROSSOVER_HI_HZ - _CROSSOVER_LO_HZ)
                b_mags[in_xb] *= 0.5 * (1.0 + np.cos(np.pi * np.clip(frac_b, 0.0, 1.0)))
            bass_energy = float(np.sqrt(np.sum(b_mags * b_mags)))
            max_bass_mag = float(np.max(b_mags))
        else:
            bass_energy = 0.0
            max_bass_mag = 0.0
        max_upper_mag = float(np.max(u_mags)) if len(u_mags) else 0.0
        bass_db = 20.0 * math.log10(max(bass_energy, 1e-12))
        bass_salient = bool(
            bass_db >= _RMS_FLOOR_DB
            and float(np.sum(bass_sal)) > 0.5
            and max_bass_mag >= 0.08 * max_upper_mag
        )

        full_for_peel = raw_spec.copy()
        full_for_peel[upper_mask] = upper_spec[upper_mask]
        peeled_spec = _peel_cqt_harmonics(full_for_peel)
        u_raw = _fold_cqt_to_chroma(
            peeled_spec, freqs, _UPPER_LO_HZ, _UPPER_HI_HZ, tuning_cents, crossover_taper="upper"
        )
        u_ref = max(float(np.max(u_raw)), 1e-9)
        u_log = np.log1p(12.0 * u_raw / u_ref)
        u_log = np.maximum(0.0, u_log - float(np.min(u_log)))
        u_norm = float(np.linalg.norm(u_log))
        upper_unit = (u_log / u_norm) if u_norm > 1e-12 else u_log

        candidates = _score_jazz_chords(upper_unit, bass_sal, bass_salient, kc)
        if not candidates or candidates[0]["score"] < _MIN_SCORE:
            raw_slices.append({"start_qn": q0, "end_qn": q1, "chord": None, "label": None, "score": 0.0, "candidates": []})
            continue
        kf = int(key_signature.get("fifths", 0))
        top = _select_parsimonious_candidate(candidates, kf)
        raw_slices.append({
            "start_qn": q0,
            "end_qn": q1,
            "chord": top["chord"],
            "label": top["label"],
            "score": top["score"],
            "candidates": [{"label": _clean_chord_spelling(c["chord"], kf)["symbol"], "score": c["score"]} for c in candidates],
        })

    # Merge consecutive identical chord labels into clean score harmony spans
    harmony: list[dict[str, Any]] = []
    for row in raw_slices:
        if row["chord"] is None:
            continue
        q0, q1 = row["start_qn"], row["end_qn"]
        if harmony and harmony[-1]["chord"]["symbol"] == row["label"]:
            prev_s = Fraction(*harmony[-1]["start_qn"])
            prev_d = Fraction(*harmony[-1]["duration_qn"])
            if prev_s + prev_d == q0:
                new_d = q1 - prev_s
                harmony[-1]["duration_qn"] = [new_d.numerator, new_d.denominator]
                continue
        dur = q1 - q0
        harmony.append({
            "id": f"h{len(harmony) + 1}",
            "start_qn": [q0.numerator, q0.denominator],
            "duration_qn": [dur.numerator, dur.denominator],
            "part_id": None,
            "chord": row["chord"],
        })

    # Summarize chord vocabulary for style classification
    detected = [r for r in raw_slices if r["chord"] is not None]
    qualities: dict[str, int] = {}
    unique_labels: list[str] = []
    slash_count = 0
    for r in detected:
        q = r["chord"]["quality"]
        qualities[q] = qualities.get(q, 0) + 1
        if r["chord"].get("bass") is not None:
            slash_count += 1
        if not unique_labels or unique_labels[-1] != r["label"]:
            unique_labels.append(r["label"])
    n_det = max(1, len(detected))
    ext_count = sum(v for k, v in qualities.items() if k not in ("maj", "min", "5"))
    dom7_count = qualities.get("7", 0) + qualities.get("7alt", 0) + qualities.get("7sus4", 0)

    return {
        "harmony": harmony,
        "tuning_offset_cents": tuning_cents,
        "slice_count": len(raw_slices),
        "detected_slice_count": len(detected),
        "summary": {
            "chord_change_count": len(harmony),
            "extended_chord_ratio": round(ext_count / n_det, 3),
            "dominant_7_ratio": round(dom7_count / n_det, 3),
            "slash_chord_ratio": round(slash_count / n_det, 3),
            "quality_counts": qualities,
            "progression_preview": unique_labels[:16],
        },
        "slices": [
            {
                "start_qn": [r["start_qn"].numerator, r["start_qn"].denominator],
                "end_qn": [r["end_qn"].numerator, r["end_qn"].denominator],
                "label": r["label"],
                "score": r["score"],
                "candidates": r["candidates"],
            }
            for r in raw_slices
        ],
    }


def estimate_instrumentation_and_style(
    pcm: np.ndarray,
    sr: int,
    *,
    tempo_info: dict[str, Any],
    meter_info: dict[str, Any],
    key_info: dict[str, Any],
    harmony_summary: dict[str, Any] | None = None,
    origin_frame: int = 0,
    max_analysis_sec: float = 60.0,
) -> dict[str, Any]:
    """Infer instrumentation presence/stereo layout and coarse style hypotheses from acoustic cues."""
    start = origin_frame
    # Skip quiet intro slightly if track is long so we observe the full ensemble
    dur_rem = (len(pcm) - start) / float(sr)
    if dur_rem > 45.0:
        start = min(len(pcm) - int(20.0 * sr), origin_frame + int(10.0 * sr))
    stop = min(len(pcm), start + round(max_analysis_sec * sr))
    seg = pcm[start:stop]
    mono = _to_mono(seg)
    if len(mono) < 2048:
        return {"instrumentation": {}, "stereo_layout": {}, "style_hypotheses": []}

    freqs, _, z_mono = stft(mono, fs=sr, nperseg=2048, noverlap=1536)
    mag = np.abs(z_mono)
    h_mag = median_filter(mag, size=(1, min(17, mag.shape[1])))
    p_mag = median_filter(mag, size=(min(17, mag.shape[0]), 1))
    # Margin-enhanced Wiener HPSS mask so stacked sustained chord partials (<400 Hz) don't masquerade as kick/tom energy.
    raw_pow = mag ** 2
    h_dom = (1.35 * h_mag) ** 2
    p_dom = p_mag ** 2
    m_perc = p_dom / np.maximum(h_dom + p_dom, 1e-24)
    p_pow = raw_pow * m_perc
    h_pow = raw_pow * (1.0 - m_perc)
    tot_pow = float(np.sum(raw_pow)) + 1e-18
    perc_ratio = float(np.sum(p_pow)) / tot_pow

    # Frequency band energy shares (harmonic vs percussive)
    b_lo = (freqs >= 35.0) & (freqs < 170.0)
    b_mid = (freqs >= 170.0) & (freqs < 1200.0)
    b_hi = (freqs >= 1200.0) & (freqs < 8000.0)
    b_cym = freqs >= 3000.0

    bass_harm_share = float(np.sum(h_pow[b_lo])) / max(float(np.sum(h_pow)), 1e-18)
    mid_harm_share = float(np.sum(h_pow[b_mid])) / max(float(np.sum(h_pow)), 1e-18)
    hi_harm_share = float(np.sum(h_pow[b_hi])) / max(float(np.sum(h_pow)), 1e-18)

    lo_perc_share = float(np.sum(p_pow[freqs < 200.0])) / tot_pow
    mid_perc_share = float(np.sum(p_pow[(freqs >= 200.0) & (freqs < 3000.0)])) / tot_pow
    hi_perc_share = float(np.sum(p_pow[b_cym])) / tot_pow

    h_spec = np.sum(h_pow, axis=1)
    harm_centroid_hz = float(np.sum(freqs * h_spec) / max(float(np.sum(h_spec)), 1e-18))

    # Stereo panorama analysis (Left / Center / Right)
    wide_share = 0.0
    left_share = 0.0
    center_share = 1.0
    right_share = 0.0
    if seg.ndim == 2 and seg.shape[1] >= 2:
        _, _, zl = stft(seg[:, 0], fs=sr, nperseg=2048, noverlap=1536)
        _, _, zr = stft(seg[:, 1], fs=sr, nperseg=2048, noverlap=1536)
        pl = np.abs(zl) ** 2
        pr = np.abs(zr) ** 2
        pt = pl + pr + 1e-18
        pan = (pr - pl) / pt
        upper_f = (freqs >= 170.0) & (freqs < 6000.0)
        w_u = pt[upper_f]
        p_u = pan[upper_f]
        thr = float(np.percentile(w_u, 85))
        sel = w_u >= thr
        if np.any(sel):
            wv = w_u[sel]
            pv = p_u[sel]
            w_tot = float(np.sum(wv)) + 1e-18
            left_share = float(np.sum(wv[pv < -0.22])) / w_tot
            right_share = float(np.sum(wv[pv > 0.22])) / w_tot
            center_share = max(0.0, 1.0 - left_share - right_share)
            wide_share = left_share + right_share

    # Instrumentation hypotheses (a single bass voice against 4-voice upper piano/Rhodes chords often carries ~4-7% total harmonic power)
    bass_peak_lo = float(np.max(h_spec[b_lo])) if np.any(b_lo) else 0.0
    mid_peak = float(np.max(h_spec[b_mid])) if np.any(b_mid) else 0.0
    bass_present = bool(bass_harm_share >= 0.075 or (bass_harm_share >= 0.032 and bass_peak_lo >= 0.12 * max(mid_peak, 1e-18)))
    if perc_ratio >= 0.19 and lo_perc_share >= 0.04 and (mid_perc_share >= 0.05 or hi_perc_share >= 0.004):
        perc_role = "drum_kit_or_full_percussion"
    elif perc_ratio >= 0.13 and (mid_perc_share >= 0.05 or hi_perc_share >= 0.004):
        perc_role = "hand_or_light_percussion"
    else:
        perc_role = "minimal_or_no_percussion"

    detected_parts: list[dict[str, Any]] = []
    if perc_role != "minimal_or_no_percussion":
        detected_parts.append({
            "role": "drums",
            "label": "Drum Kit" if perc_role == "drum_kit_or_full_percussion" else "Light/Hand Percussion",
            "confidence": round(min(1.0, perc_ratio / 0.28), 3),
            "cues": f"perc_ratio={perc_ratio:.2f}, lo_perc={lo_perc_share:.3f}, mid_perc={mid_perc_share:.3f}, hi_perc={hi_perc_share:.4f}",
        })
    if bass_present:
        detected_parts.append({
            "role": "bass",
            "label": "Bass (Acoustic/Electric)" if bass_harm_share < 0.35 else "Prominent Bass / Upright or Synth",
            "confidence": round(min(1.0, bass_harm_share / 0.25), 3),
            "cues": f"bass_harmonic_share={bass_harm_share:.2f}",
        })
    else:
        detected_parts.append({
            "role": "bass_absent",
            "label": "No prominent bass instrument detected",
            "confidence": round(min(1.0, max(0.0, (0.08 - bass_harm_share) / 0.08)), 3),
            "cues": f"bass_harmonic_share={bass_harm_share:.3f} (<0.075)",
        })

    if wide_share >= 0.20:
        detected_parts.append({
            "role": "harmony_stereo",
            "label": "Stereo-Panned Ensemble / Comping Parts (Keys/Guitar/Winds)",
            "confidence": round(min(1.0, wide_share / 0.45), 3),
            "cues": f"wide_stereo={wide_share:.0%} (L={left_share:.0%}, C={center_share:.0%}, R={right_share:.0%})",
        })
    if mid_harm_share >= 0.30:
        detected_parts.append({
            "role": "harmony",
            "label": "Mid-Register Harmony / Comping (Piano/Keys/Chords)",
            "confidence": round(min(1.0, mid_harm_share / 0.65), 3),
            "cues": f"mid_harmonic_share={mid_harm_share:.2f}",
        })
    if hi_harm_share >= 0.05 or harm_centroid_hz >= 480.0:
        timbre_hint = "Bright Lead (Trumpet/Flute/High Keys)" if harm_centroid_hz >= 700.0 else "Melodic Lead (Horn/Woodwind/Vocal/Lead)"
        detected_parts.append({
            "role": "melody",
            "label": timbre_hint,
            "confidence": round(min(1.0, max(hi_harm_share / 0.20, harm_centroid_hz / 900.0)), 3),
            "cues": f"harm_centroid={harm_centroid_hz:.0f}Hz, hi_harm_share={hi_harm_share:.2f}",
        })

    # Coarse style hypotheses (explicitly rule-based acoustic hypotheses)
    raw_tempo_bpm = tempo_info.get("tempo_bpm")
    pulse_detected = bool(tempo_info.get("pulse_detected", raw_tempo_bpm is not None))
    bpm = float(raw_tempo_bpm) if raw_tempo_bpm is not None else float(tempo_info.get("fallback_clock_bpm") or 120.0)
    feel = str(tempo_info.get("feel", "straight_8th"))
    is_swing = bool(tempo_info.get("is_swing", False)) and pulse_detected
    meter_lbl = str(meter_info.get("label", "4/4"))
    ext_ratio = float((harmony_summary or {}).get("extended_chord_ratio", 0.0))
    dom7_ratio = float((harmony_summary or {}).get("dominant_7_ratio", 0.0))

    styles: list[dict[str, Any]] = []
    if not pulse_detected:
        styles.append({
            "style": "sustained_or_rubato_harmony",
            "score": 0.80,
            "rationale": f"unpulsed / sustained audio (onsets={tempo_info.get('onset_count', 0)}); tempo & swing abstained",
        })
    else:
        if is_swing and dom7_ratio >= 0.28 and meter_lbl == "4/4":
            styles.append({"style": "jazz_blues_swing", "score": round(0.75 + 0.20 * min(1.0, dom7_ratio), 3), "rationale": f"swing ({tempo_info['swing_ratio']}), 4/4, dominant-7th heavy ({dom7_ratio:.0%})"})
        if is_swing and ext_ratio >= 0.35:
            styles.append({"style": "jazz_swing", "score": round(0.70 + 0.20 * min(1.0, ext_ratio), 3), "rationale": f"swing feel ({tempo_info['swing_ratio']}) with extended jazz harmony ({ext_ratio:.0%})"})
        if meter_lbl in ("3/4", "6/8"):
            lbl = "jazz_waltz_or_ballad" if ext_ratio >= 0.35 else "waltz_or_compound_lullaby"
            styles.append({"style": lbl, "score": 0.78, "rationale": f"{meter_lbl} meter at {bpm:.0f} BPM"})
        if not is_swing and bpm >= 135.0 and perc_role != "minimal_or_no_percussion" and ext_ratio >= 0.30:
            styles.append({"style": "latin_or_uptempo_straight_jazz", "score": round(0.74, 3), "rationale": f"straight feel at {bpm:.0f} BPM with percussion and extended harmony ({ext_ratio:.0%})"})
        if feel == "straight_16th" and meter_lbl == "4/4":
            styles.append({"style": "straight_groove_or_fusion", "score": 0.72, "rationale": f"straight 16th-note subdivision in 4/4 at {bpm:.0f} BPM"})
        if bpm >= 165.0:
            styles.append({"style": "uptempo_or_doubletime", "score": 0.68, "rationale": f"fast pulse ({bpm:.0f} BPM; half-time={bpm/2:.0f} BPM)"})
    if perc_role == "minimal_or_no_percussion" and not bass_present:
        styles.append({"style": "chamber_or_small_ensemble", "score": 0.66, "rationale": "light/absent percussion and bass"})
    if not styles:
        styles.append({"style": "straight_contemporary_ensemble" if not is_swing else "swing_ensemble", "score": 0.60, "rationale": f"{feel}, {meter_lbl}, {bpm:.0f} BPM"})
    styles.sort(key=lambda s: -s["score"])

    return {
        "instrumentation": {
            "bass_present": bass_present,
            "percussion_kind": perc_role,
            "detected_parts": detected_parts,
            "features": {
                "percussive_ratio": round(perc_ratio, 4),
                "bass_harmonic_share": round(bass_harm_share, 4),
                "mid_harmonic_share": round(mid_harm_share, 4),
                "high_harmonic_share": round(hi_harm_share, 4),
                "harmonic_centroid_hz": round(harm_centroid_hz, 1),
            },
        },
        "stereo_layout": {
            "wide_energy_share": round(wide_share, 4),
            "left_share": round(left_share, 4),
            "center_share": round(center_share, 4),
            "right_share": round(right_share, 4),
            "stereo_separable": bool(wide_share >= 0.18),
        },
        "style_hypotheses": styles[:4],
    }


def analyze_musical_profile(
    audio_path: str,
    *,
    start_frame: int = 0,
    end_frame: int | None = None,
    tempo_bpm: float | None = None,
    meter: list[int] | None = None,
    key_signature: dict[str, Any] | None = None,
    extract_harmony: bool = True,
    max_analysis_sec: float = 120.0,
) -> dict[str, Any]:
    """Run full Chalk musical profile (origin, tempo, swing/straight, meter, key, chords, instrumentation, style)."""
    src = Path(audio_path).expanduser().resolve()
    asset = identify_audio(src)
    sr = asset["sample_rate"]
    total = asset["frames"]
    stop = total if end_frame is None else end_frame
    if type(start_frame) is not int or not (0 <= start_frame < stop <= total):
        raise PocketError("Invalid [start_frame, end_frame) bounds for analyze_musical_profile")

    read_stop = min(stop, start_frame + round(max_analysis_sec * sr))
    pcm, _ = sf.read(str(src), start=start_frame, stop=read_stop, dtype="float64", always_2d=True)

    origin_info = detect_onset_origin_frame(pcm, sr) if start_frame == 0 else {"origin_frame": 0, "leading_silence_sec": 0.0, "trimmed": False}
    local_origin = origin_info["origin_frame"]

    tempo_info = estimate_tempo_and_feel(pcm, sr, origin_frame=local_origin, declared_bpm=tempo_bpm, max_analysis_sec=max_analysis_sec)
    eff_clock_bpm = float(tempo_info["tempo_bpm"]) if tempo_info.get("tempo_bpm") is not None else float(tempo_info.get("fallback_clock_bpm") or 120.0)
    meter_info = (
        {
            "recommended_meter": [int(meter[0]), int(meter[1])],
            "label": f"{int(meter[0])}/{int(meter[1])}",
            "downbeat_offset_beats": 0,
            "hypotheses": [{"beats": int(meter[0]), "beat_type": int(meter[1]), "label": f"{int(meter[0])}/{int(meter[1])}", "score": 1.0}],
            "autocorrelation": {},
        }
        if meter is not None
        else estimate_meter_hypotheses(
            pcm,
            sr,
            tempo_bpm=eff_clock_bpm,
            beat_phase_sec=tempo_info["beat_phase_sec"],
            origin_frame=local_origin,
            feel=tempo_info["feel"] if tempo_info.get("pulse_detected") else "straight_8th",
            max_analysis_sec=max_analysis_sec,
        )
    )
    key_info = (
        {
            "recommended_key": {**key_signature, "label": f"fifths={key_signature['fifths']} {key_signature['mode']}", "score": 1.0},
            "hypotheses": [],
        }
        if key_signature is not None
        else estimate_key_hypotheses(pcm, sr, origin_frame=local_origin)
    )

    harmony_res: dict[str, Any] | None = None
    if extract_harmony:
        beats, beat_type = meter_info["recommended_meter"]
        bar_qn = Fraction(4 * beats, beat_type)
        tm = [(Fraction(0), Fraction(str(round(eff_clock_bpm, 4))))]
        active_dur_sec = max(0.5, (len(pcm) - local_origin) / float(sr))
        total_qn = Fraction.from_float(active_dur_sec * eff_clock_bpm / 60.0).limit_denominator(1000)
        n_bars = max(1, math.ceil(float(total_qn / bar_qn)))
        measures = [
            {
                "number": b + 1,
                "start_qn": bar_qn * b,
                "duration_qn": bar_qn,
                "beats": beats,
                "beat_type": beat_type,
                "pickup": False,
            }
            for b in range(n_bars)
        ]
        ks = {"fifths": int(key_info["recommended_key"]["fifths"]), "mode": str(key_info["recommended_key"]["mode"])}
        harmony_res = extract_chord_changes(
            pcm,
            sr,
            origin_frame=local_origin,
            tempo_map=tm,
            measures=measures,
            key_signature=ks,
        )

    inst_style = estimate_instrumentation_and_style(
        pcm,
        sr,
        tempo_info=tempo_info,
        meter_info=meter_info,
        key_info=key_info,
        harmony_summary=(harmony_res or {}).get("summary"),
        origin_frame=local_origin,
    )

    return {
        "schema": PROFILE_SCHEMA,
        "basis": "hypothesis",
        "human_listening": "not_performed",
        "source": {"path": str(src), "sha256": asset["sha256"], "sample_rate": sr, "frames": total, "duration_sec": round(total / float(sr), 3)},
        "origin": {**origin_info, "master_origin_frame": start_frame + local_origin},
        "tempo_and_feel": tempo_info,
        "meter": meter_info,
        "key": key_info,
        "harmony": harmony_res["summary"] if harmony_res else None,
        "tuning_offset_cents": harmony_res["tuning_offset_cents"] if harmony_res else 0.0,
        **inst_style,
    }
