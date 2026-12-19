# SPDX-License-Identifier: AGPL-3.0-only
"""Deterministic multi-part audio transcription engines and optional ML adapter boundary for Chalk.

Core engines are pure NumPy/SciPy (zero ML dependencies) and operate on exact source frames:
- Monophonic: YIN-CMNDF + Viterbi (`yin_viterbi`) and bleed-resilient VQT-Salience + Viterbi (`vqt_viterbi`)
- Polyphonic: Klapuri-style Iterative Harmonic Subtraction on B=36 sparse Brown-Puckette VQT (`iter_harm_sub_v1`)
- Drums: Orthogonal multiband spectral-decay kit classifier (`multiband_decay_v1`)
- Global tuning offset estimation (`estimate_global_tuning_cents`) and acoustic role classification (`classify_stem_role`)
- Optional ML adapters: tiled `basic_pitch_onnx_cpu_v1` wrapper and isolated `custom_subprocess_v1` hook.
"""
from __future__ import annotations

import functools
import json
import math
import os
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from scipy import fft, sparse
from scipy.ndimage import median_filter
from scipy.signal import butter, find_peaks, resample_poly, sosfilt, sosfiltfilt, stft

from .assets import identify_audio, sha256_file
from .errors import PocketError

VQT_MIDI_MIN = 24  # C1 (32.70 Hz)
VQT_MIDI_MAX = 103  # G7 (3135.96 Hz)
VQT_BINS_PER_SEMI = 3
VQT_BPO = 12 * VQT_BINS_PER_SEMI  # 36 bins/octave (33.3 cents/bin)
VQT_N_BINS = (VQT_MIDI_MAX - VQT_MIDI_MIN + 1) * VQT_BINS_PER_SEMI


@dataclass
class NoteCandidate:
    start_frame: int
    end_frame: int
    midi_note: int
    velocity: int
    confidence: float
    cents: float = 0.0
    stem_id: str = ""
    detector: str = ""
    is_drum: bool = False
    uncertainty: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_frame": int(self.start_frame),
            "end_frame": int(self.end_frame),
            "midi_note": int(self.midi_note),
            "velocity": int(self.velocity),
            "confidence": round(float(self.confidence), 4),
            "cents": round(float(self.cents), 2),
            "stem_id": self.stem_id,
            "detector": self.detector,
            "is_drum": bool(self.is_drum),
            **({"uncertainty": list(self.uncertainty)} if self.uncertainty else {}),
        }


def _to_mono(audio: np.ndarray) -> np.ndarray:
    arr = np.asarray(audio, dtype=np.float64)
    if arr.ndim == 1:
        return arr
    return np.mean(arr, axis=1)


@functools.lru_cache(maxsize=8)
def _build_vqt_kernel(ds_sr: float, n_fft: int, gamma: float = 0.65) -> tuple[sparse.csr_matrix, np.ndarray]:
    """Build and cache a sparse Brown-Puckette FFT-domain VQT kernel (B=36 bins/oct)."""
    f_min = 440.0 * (2.0 ** ((VQT_MIDI_MIN - 69.0) / 12.0))
    q_factor = 1.0 / (2.0 ** (1.0 / VQT_BPO) - 1.0)
    freqs = f_min * (2.0 ** (np.arange(VQT_N_BINS, dtype=np.float64) / VQT_BPO))
    rows: list[int] = []
    cols: list[int] = []
    vals: list[complex] = []
    half_n = n_fft // 2 + 1
    for k, fk in enumerate(freqs):
        if fk >= 0.47 * ds_sr:
            continue
        bw = fk / q_factor + gamma
        win_len = max(32, min(n_fft, round(ds_sr / bw)))
        atom = np.zeros(n_fft, dtype=np.complex128)
        start = (n_fft - win_len) // 2
        n_idx = np.arange(win_len, dtype=np.float64) - 0.5 * win_len
        window = np.hanning(win_len)
        window /= max(float(np.sum(window)), 1e-12)
        atom[start : start + win_len] = window * np.exp(1j * 2.0 * np.pi * fk * n_idx / ds_sr)
        spec_k = np.fft.fft(atom) / float(n_fft)
        pos = spec_k[:half_n].conj()
        peak = float(np.max(np.abs(pos)))
        if peak <= 0.0:
            continue
        keep = np.where(np.abs(pos) >= 0.004 * peak)[0]
        rows.extend([k] * len(keep))
        cols.extend(keep.tolist())
        vals.extend(pos[keep].tolist())
    mat = sparse.csr_matrix(
        (np.asarray(vals, dtype=np.complex128), (np.asarray(rows, dtype=np.int32), np.asarray(cols, dtype=np.int32))),
        shape=(VQT_N_BINS, half_n),
    )
    return mat, freqs


def compute_vqt(audio: np.ndarray, sr: int, hop_sec: float = 0.015) -> tuple[np.ndarray, np.ndarray, float, int]:
    """Compute magnitude VQT (n_frames, VQT_N_BINS) with anti-aliased decimation toward 16 kHz."""
    mono = _to_mono(audio)
    target_sr = 16000
    if sr > 18000:
        g = math.gcd(sr, target_sr)
        up, down = target_sr // g, sr // g
        ds = resample_poly(mono, up, down).astype(np.float64)
        ds_sr = sr * (up / down)
    else:
        ds = mono
        ds_sr = float(sr)

    n_fft = 4096
    hop = max(1, round(hop_sec * ds_sr))
    kernel, freqs = _build_vqt_kernel(ds_sr, n_fft)

    pad = n_fft // 2
    padded = np.pad(ds, (pad, pad))
    n_frames = max(1, 1 + (len(ds) - 1) // hop)
    spec = np.empty((n_frames, VQT_N_BINS), dtype=np.float64)
    for i in range(n_frames):
        c = i * hop
        frame = padded[c : c + n_fft]
        if len(frame) < n_fft:
            frame = np.pad(frame, (0, n_fft - len(frame)))
        spec[i] = np.abs(kernel.dot(np.fft.rfft(frame)))
    return spec, freqs, ds_sr, hop


def estimate_global_tuning_cents(vqt_mag: np.ndarray) -> float:
    """Estimate global tuning deviation in [-50, +50] cents relative to A4=440 Hz from VQT peaks."""
    if vqt_mag.size == 0:
        return 0.0
    mean_spec = np.mean(vqt_mag, axis=0)
    lo = (40 - VQT_MIDI_MIN) * VQT_BINS_PER_SEMI
    hi = min(len(mean_spec) - 1, (84 - VQT_MIDI_MIN) * VQT_BINS_PER_SEMI)
    sub = mean_spec[lo:hi]
    if len(sub) < 6 or float(np.max(sub)) <= 1e-7:
        return 0.0
    pks, _ = find_peaks(sub, height=0.12 * float(np.max(sub)), distance=2)
    if len(pks) == 0:
        return 0.0
    cos_sum = 0.0
    sin_sum = 0.0
    for p in pks:
        k = lo + int(p)
        if 1 <= k < len(mean_spec) - 1:
            a = math.log(mean_spec[k - 1] + 1e-12)
            b = math.log(mean_spec[k] + 1e-12)
            c = math.log(mean_spec[k + 1] + 1e-12)
            denom = a - 2.0 * b + c
            delta = 0.5 * (a - c) / denom if abs(denom) > 1e-12 else 0.0
            k_ref = k + max(-0.5, min(0.5, delta))
        else:
            k_ref = float(k)
        semi_pos = k_ref / float(VQT_BINS_PER_SEMI)
        ang = 2.0 * math.pi * (semi_pos - round(semi_pos))
        w = float(mean_spec[k])
        cos_sum += w * math.cos(ang)
        sin_sum += w * math.sin(ang)
    if cos_sum == 0.0 and sin_sum == 0.0:
        return 0.0
    cents = (math.atan2(sin_sum, cos_sum) / (2.0 * math.pi)) * 100.0
    return round(float(max(-50.0, min(50.0, cents))), 2)


def _shift_vqt_for_tuning(vqt_mag: np.ndarray, tuning_cents: float) -> np.ndarray:
    if abs(tuning_cents) < 4.0:
        return vqt_mag
    shift_bins = (tuning_cents / 100.0) * VQT_BINS_PER_SEMI
    b_count = vqt_mag.shape[1]
    src_x = np.arange(b_count, dtype=np.float64) + shift_bins
    idx0 = np.clip(np.floor(src_x).astype(np.int32), 0, b_count - 1)
    idx1 = np.clip(idx0 + 1, 0, b_count - 1)
    frac = np.clip(src_x - idx0, 0.0, 1.0)[None, :]
    return vqt_mag[:, idx0] * (1.0 - frac) + vqt_mag[:, idx1] * frac


def _vqt_onset_flux(vqt_mag: np.ndarray) -> np.ndarray:
    log_m = np.log1p(100.0 * vqt_mag)
    diff = np.maximum(0.0, np.diff(log_m, axis=0, prepend=log_m[:1]))
    return np.sum(diff, axis=1)


def _detect_onset_frames(flux: np.ndarray, hop_sec: float, min_gap_sec: float = 0.075, thresh_mult: float = 2.2) -> set[int]:
    if len(flux) < 4:
        return set()
    fmax = float(np.max(flux))
    if fmax <= 1e-9:
        return set()
    med = float(np.median(flux))
    mad = float(np.median(np.abs(flux - med))) + 1e-9
    thresh = max(med + thresh_mult * 1.4826 * mad, 0.12 * fmax)
    dist = max(1, round(min_gap_sec / hop_sec))
    flux_padded = np.concatenate(([0.0, 0.0], flux))
    peaks, _ = find_peaks(flux_padded, height=thresh, distance=dist, prominence=0.06 * fmax)
    return {int(p) - 2 for p in peaks if int(p) >= 2}


def _velocity_from_rms(audio_mono: np.ndarray, start_f: int, end_f: int) -> int:
    seg = audio_mono[start_f : min(len(audio_mono), max(start_f + 1, end_f))]
    if seg.size == 0:
        return 64
    rms = float(np.sqrt(np.mean(seg * seg)))
    db = 20.0 * math.log10(max(rms, 1e-6))
    vel = round(28 + (db + 48.0) * (92.0 / 42.0))
    return max(20, min(124, vel))


def _harmonic_offsets_bins(n_harmonics: int = 8) -> list[tuple[int, int]]:
    return [(h, round(VQT_BPO * math.log2(h))) for h in range(1, n_harmonics + 1)]


# ---------------------------------------------------------------------------
# MONOPHONIC TRANSCRIPTION (YIN-Viterbi and Bleed-Resilient VQT-Viterbi)
# ---------------------------------------------------------------------------

def _yin_cmndf(frame: np.ndarray, lag_hi: int) -> np.ndarray:
    n = len(frame)
    w = n - lag_hi
    if w < 16:
        return np.ones(lag_hi + 1, dtype=np.float64)
    x0 = frame[:w]
    nfft = fft.next_fast_len(n + w, real=True)
    corr = fft.irfft(fft.rfft(frame, nfft) * np.conj(fft.rfft(x0, nfft)), nfft)[: lag_hi + 1]
    cs = np.concatenate(([0.0], np.cumsum(frame * frame)))
    e0 = cs[w]
    e_tau = cs[w : w + lag_hi + 1] - cs[: lag_hi + 1]
    d = np.maximum(0.0, e0 + e_tau - 2.0 * corr)
    cmndf = np.ones(lag_hi + 1, dtype=np.float64)
    running = np.cumsum(d[1:])
    taus = np.arange(1, lag_hi + 1, dtype=np.float64)
    cmndf[1:] = d[1:] * taus / np.maximum(running, 1e-18)
    return cmndf


def _transcribe_mono_yin_viterbi(
    audio: np.ndarray,
    sr: int,
    *,
    min_midi: int,
    max_midi: int,
    stem_id: str,
    frame_offset: int,
    tuning_cents: float | None,
) -> tuple[list[NoteCandidate], dict[str, Any]]:
    mono = _to_mono(audio)
    target_sr = 16000
    g = math.gcd(sr, target_sr)
    up, down = target_sr // g, sr // g
    ds = resample_poly(mono, up, down).astype(np.float64) if sr > 18000 else mono
    ds_sr = sr * (up / down) if sr > 18000 else float(sr)

    f_lo = 440.0 * (2.0 ** ((min_midi - 69.0) / 12.0))
    f_hi = 440.0 * (2.0 ** ((max_midi - 69.0) / 12.0))
    if f_lo > 55.0 and len(ds) > 64:
        sos_hp = butter(4, max(25.0, 0.85 * f_lo), btype="highpass", fs=ds_sr, output="sos")
        ds = sosfiltfilt(sos_hp, ds)

    hop_sec = 0.010
    hop = max(1, round(hop_sec * ds_sr))
    lag_lo = max(4, math.floor(ds_sr / (f_hi * 1.06)))
    lag_hi = math.ceil(ds_sr / (f_lo * 0.94))
    win = max(round(0.065 * ds_sr), int(lag_hi * 2.2))

    vqt_raw, _, _, _ = compute_vqt(audio, sr, hop_sec=hop_sec)
    est_cents = estimate_global_tuning_cents(vqt_raw) if tuning_cents is None else float(tuning_cents)
    b_lo = max(0, (min_midi - VQT_MIDI_MIN) * VQT_BINS_PER_SEMI)
    b_hi = min(vqt_raw.shape[1], (min(VQT_MIDI_MAX, max_midi + 24) - VQT_MIDI_MIN + 1) * VQT_BINS_PER_SEMI)
    flux = _vqt_onset_flux(vqt_raw[:, b_lo:b_hi])
    onset_frames = _detect_onset_frames(flux, hop_sec, min_gap_sec=0.075, thresh_mult=2.2)

    n_frames = min(len(vqt_raw), max(1, 1 + (len(ds) - 1) // hop))
    n_pitches = max_midi - min_midi + 1
    n_states = n_pitches + 1
    emit_logp = np.full((n_frames, n_states), -18.0, dtype=np.float64)
    raw_midi = np.full(n_frames, np.nan, dtype=np.float64)
    rms_arr = np.zeros(n_frames, dtype=np.float64)

    padded = np.pad(ds, (win // 2, win // 2))
    global_rms = float(np.sqrt(np.mean(ds * ds))) + 1e-9
    rms_floor = max(0.004, 0.035 * global_rms)

    for t in range(n_frames):
        seg = padded[t * hop : t * hop + win]
        if len(seg) < win:
            seg = np.pad(seg, (0, win - len(seg)))
        seg = seg - np.mean(seg)
        rms = float(np.sqrt(np.mean(seg * seg)))
        rms_arr[t] = rms
        if rms < rms_floor:
            emit_logp[t, 0] = 0.0
            continue
        cmndf = _yin_cmndf(seg, lag_hi)
        sub = cmndf[lag_lo : lag_hi + 1]
        minima, _ = find_peaks(-sub)
        candidates: list[tuple[float, float]] = []
        for idx in minima:
            tau = lag_lo + int(idx)
            val = float(cmndf[tau])
            if val < 0.42:
                if 1 <= tau < len(cmndf) - 1:
                    a, b, c = cmndf[tau - 1], cmndf[tau], cmndf[tau + 1]
                    denom = a - 2.0 * b + c
                    delta = 0.5 * (a - c) / denom if abs(denom) > 1e-12 else 0.0
                    tau_ref = tau + max(-0.5, min(0.5, delta))
                else:
                    tau_ref = float(tau)
                hz = ds_sr / tau_ref
                m_cont = 69.0 + 12.0 * math.log2(hz / 440.0) - est_cents / 100.0
                candidates.append((m_cont, val))
        if not candidates:
            best_idx = int(np.argmin(sub))
            val = float(sub[best_idx])
            if val < 0.45:
                hz = ds_sr / float(lag_lo + best_idx)
                candidates.append((69.0 + 12.0 * math.log2(hz / 440.0) - est_cents / 100.0, val))
        if not candidates:
            emit_logp[t, 0] = -0.2
            continue

        best_val = min(v for _, v in candidates)
        emit_logp[t, 0] = -1.2 if best_val > 0.25 else -6.0
        first_good = False
        for m_cont, val in candidates:
            m_int = round(m_cont)
            if min_midi <= m_int <= max_midi:
                score = -(val * 12.0)
                if not first_good and val < 0.18:
                    score += 1.6
                    first_good = True
                score -= 1.5 * abs(m_cont - m_int)
                s_idx = 1 + (m_int - min_midi)
                if score > emit_logp[t, s_idx]:
                    emit_logp[t, s_idx] = score
                    if np.isnan(raw_midi[t]) or val == best_val:
                        raw_midi[t] = m_cont + est_cents / 100.0

    dp = np.full((n_frames, n_states), -1e9, dtype=np.float64)
    bp = np.zeros((n_frames, n_states), dtype=np.int32)
    dp[0] = emit_logp[0]
    states = np.arange(n_states)
    trans = np.full((n_states, n_states), -4.5, dtype=np.float64)
    np.fill_diagonal(trans, 0.0)
    trans[0, 1:] = -2.2
    trans[1:, 0] = -2.0
    for a in range(1, n_states):
        for b in range(1, n_states):
            d = abs(a - b)
            trans[a, b] = 0.0 if d == 0 else (-3.0 if d <= 2 else (-6.0 if d == 12 else -4.2))
    onset_trans = trans.copy()
    onset_trans[1:, 1:] = -0.6
    np.fill_diagonal(onset_trans, 0.0)

    for t in range(1, n_frames):
        tr = onset_trans if t in onset_frames else trans
        scores = dp[t - 1][:, None] + tr
        prev = np.argmax(scores, axis=0)
        dp[t] = scores[prev, states] + emit_logp[t]
        bp[t] = prev

    path = np.zeros(n_frames, dtype=np.int32)
    path[-1] = int(np.argmax(dp[-1]))
    for t in range(n_frames - 2, -1, -1):
        path[t] = bp[t + 1, path[t + 1]]

    notes: list[NoteCandidate] = []
    i = 0
    while i < n_frames:
        if path[i] == 0:
            i += 1
            continue
        st = int(path[i])
        midi_p = min_midi + (st - 1)
        j = i + 1
        while j < n_frames and path[j] == st:
            if j in onset_frames and (j - i) * hop_sec >= 0.08:
                pre_rms = float(np.min(rms_arr[max(i, j - 3) : j + 1]))
                post_rms = float(np.max(rms_arr[j : min(n_frames, j + 5)]))
                if post_rms > 1.12 * pre_rms or flux[j] > 0.25 * float(np.max(flux)):
                    break
            j += 1
        if (j - i) * hop_sec >= 0.065:
            pk_rms = float(np.max(rms_arr[i:j]))
            end_j = j
            while end_j > i + 4 and rms_arr[end_j - 1] < 0.16 * pk_rms:
                end_j -= 1
            sf_i = round(i * hop_sec * sr)
            ef_i = min(len(mono), round(end_j * hop_sec * sr))
            valid_c = raw_midi[i:end_j]
            valid_c = valid_c[np.isfinite(valid_c)]
            cents = float(100.0 * (np.median(valid_c) - midi_p)) if len(valid_c) else est_cents
            cents = max(-50.0, min(50.0, cents))
            conf = float(np.clip(1.0 - np.mean(np.maximum(0.0, -emit_logp[i:end_j, st])) / 8.0, 0.2, 0.99))
            notes.append(
                NoteCandidate(
                    start_frame=frame_offset + sf_i,
                    end_frame=frame_offset + max(sf_i + 1, ef_i),
                    midi_note=midi_p,
                    velocity=_velocity_from_rms(mono, sf_i, ef_i),
                    confidence=round(conf, 3),
                    cents=round(cents, 1),
                    stem_id=stem_id,
                    detector="pocket.chalk.mono_yin_viterbi/v1",
                )
            )
        i = j
    return notes, {"detector": "pocket.chalk.mono_yin_viterbi/v1", "tuning_cents": est_cents}


def _transcribe_mono_vqt_viterbi(
    audio: np.ndarray,
    sr: int,
    *,
    min_midi: int,
    max_midi: int,
    stem_id: str,
    frame_offset: int,
    tuning_cents: float | None,
) -> tuple[list[NoteCandidate], dict[str, Any]]:
    hop_sec = 0.010
    mono = _to_mono(audio)
    vqt_raw, _, _, _ = compute_vqt(audio, sr, hop_sec=hop_sec)
    est_cents = estimate_global_tuning_cents(vqt_raw) if tuning_cents is None else float(tuning_cents)
    vqt_mag = _shift_vqt_for_tuning(vqt_raw, est_cents)
    n_frames, b_count = vqt_mag.shape

    n_pitches = max_midi - min_midi + 1
    n_states = n_pitches + 1
    h_offs = _harmonic_offsets_bins(6)

    sal = np.zeros((n_frames, n_pitches), dtype=np.float64)
    for p_idx in range(n_pitches):
        midi_p = min_midi + p_idx
        b0 = (midi_p - VQT_MIDI_MIN) * VQT_BINS_PER_SEMI
        if not (0 <= b0 < b_count):
            continue
        f0_e = np.max(vqt_mag[:, max(0, b0 - 1) : min(b_count, b0 + 2)], axis=1)
        s_col = np.zeros(n_frames, dtype=np.float64)
        w_sum = 0.0
        for h, off in h_offs:
            bk = b0 + off
            if bk < b_count:
                w = 1.0 / (h ** 0.7)
                he = np.max(vqt_mag[:, max(0, bk - 1) : min(b_count, bk + 2)], axis=1)
                s_col += w * np.minimum(he, 1.35 * f0_e)
                w_sum += w
        if w_sum > 0:
            sal[:, p_idx] = s_col / w_sum

    gmax = float(np.max(sal)) if sal.size else 0.0
    if gmax <= 1e-6:
        return [], {"detector": "pocket.chalk.mono_vqt_viterbi/v1", "tuning_cents": est_cents}
    sal_n = sal / gmax

    b_lo = max(0, (min_midi - VQT_MIDI_MIN) * VQT_BINS_PER_SEMI)
    b_hi = min(b_count, (min(VQT_MIDI_MAX, max_midi + 24) - VQT_MIDI_MIN + 1) * VQT_BINS_PER_SEMI)
    flux = _vqt_onset_flux(vqt_mag[:, b_lo:b_hi])
    onset_frames = _detect_onset_frames(flux, hop_sec, min_gap_sec=0.075, thresh_mult=2.2)

    emit = np.full((n_frames, n_states), -12.0, dtype=np.float64)
    for t in range(n_frames):
        peak = float(np.max(sal_n[t]))
        if peak < 0.14:
            emit[t, 0] = 0.0
        else:
            emit[t, 0] = -4.0 * peak
            emit[t, 1:] = 6.0 * (sal_n[t] - peak)

    trans = np.full((n_states, n_states), -4.0, dtype=np.float64)
    np.fill_diagonal(trans, 0.0)
    trans[0, 1:] = -1.8
    trans[1:, 0] = -1.8
    onset_trans = trans.copy()
    onset_trans[1:, 1:] = -0.4
    np.fill_diagonal(onset_trans, 0.0)

    dp = np.full((n_frames, n_states), -1e9, dtype=np.float64)
    bp = np.zeros((n_frames, n_states), dtype=np.int32)
    dp[0] = emit[0]
    states = np.arange(n_states)
    for t in range(1, n_frames):
        tr = onset_trans if t in onset_frames else trans
        sc = dp[t - 1][:, None] + tr
        prev = np.argmax(sc, axis=0)
        dp[t] = sc[prev, states] + emit[t]
        bp[t] = prev

    path = np.zeros(n_frames, dtype=np.int32)
    path[-1] = int(np.argmax(dp[-1]))
    for t in range(n_frames - 2, -1, -1):
        path[t] = bp[t + 1, path[t + 1]]

    notes: list[NoteCandidate] = []
    i = 0
    while i < n_frames:
        if path[i] == 0:
            i += 1
            continue
        st = int(path[i])
        midi_p = min_midi + (st - 1)
        col = sal_n[:, st - 1]
        j = i + 1
        while j < n_frames and path[j] == st:
            if j in onset_frames and (j - i) * hop_sec >= 0.08:
                pre_v = float(np.min(col[max(i, j - 3) : j + 1]))
                post_v = float(np.max(col[j : min(n_frames, j + 4)]))
                if post_v > 1.08 * pre_v and post_v > 0.22:
                    break
            j += 1
        if (j - i) * hop_sec >= 0.065:
            pk = float(np.max(col[i:j]))
            end_j = j
            while end_j > i + 4 and col[end_j - 1] < 0.16 * pk:
                end_j -= 1
            sf_i = round(i * hop_sec * sr)
            ef_i = min(len(mono), round(end_j * hop_sec * sr))
            notes.append(
                NoteCandidate(
                    start_frame=frame_offset + sf_i,
                    end_frame=frame_offset + max(sf_i + 1, ef_i),
                    midi_note=midi_p,
                    velocity=_velocity_from_rms(mono, sf_i, ef_i),
                    confidence=round(float(np.clip(pk, 0.2, 0.99)), 3),
                    cents=round(est_cents, 1),
                    stem_id=stem_id,
                    detector="pocket.chalk.mono_vqt_viterbi/v1",
                )
            )
        i = j
    return notes, {"detector": "pocket.chalk.mono_vqt_viterbi/v1", "tuning_cents": est_cents}


def transcribe_monophonic(
    audio: np.ndarray,
    sr: int,
    *,
    mode: str = "yin_viterbi",
    min_midi: int = 28,
    max_midi: int = 96,
    stem_id: str = "",
    frame_offset: int = 0,
    tuning_cents: float | None = None,
) -> tuple[list[NoteCandidate], dict[str, Any]]:
    """Transcribe a monophonic stem using either YIN-Viterbi (clean solo) or VQT-Viterbi (bleed-resilient)."""
    if mode == "vqt_viterbi":
        return _transcribe_mono_vqt_viterbi(
            audio, sr, min_midi=min_midi, max_midi=max_midi, stem_id=stem_id, frame_offset=frame_offset, tuning_cents=tuning_cents
        )
    if mode == "yin_viterbi":
        return _transcribe_mono_yin_viterbi(
            audio, sr, min_midi=min_midi, max_midi=max_midi, stem_id=stem_id, frame_offset=frame_offset, tuning_cents=tuning_cents
        )
    raise PocketError(f"Unsupported monophonic mode {mode!r}; expected 'yin_viterbi' or 'vqt_viterbi'")


# ---------------------------------------------------------------------------
# POLYPHONIC TRANSCRIPTION (Klapuri-style Iterative Harmonic Subtraction on VQT)
# ---------------------------------------------------------------------------

def transcribe_polyphonic(
    audio: np.ndarray,
    sr: int,
    *,
    min_midi: int = 33,
    max_midi: int = 96,
    max_polyphony: int = 6,
    stem_id: str = "",
    frame_offset: int = 0,
    tuning_cents: float | None = None,
    onset_thresh: float = 0.22,
    sustain_thresh: float = 0.13,
    min_dur_sec: float = 0.08,
) -> tuple[list[NoteCandidate], dict[str, Any]]:
    """Polyphonic transcription via Klapuri-style iterative harmonic comb subtraction on B=36 VQT."""
    hop_sec = 0.015
    mono = _to_mono(audio)
    vqt_raw, _, _, _ = compute_vqt(audio, sr, hop_sec=hop_sec)
    est_cents = estimate_global_tuning_cents(vqt_raw) if tuning_cents is None else float(tuning_cents)
    vqt_mag = _shift_vqt_for_tuning(vqt_raw, est_cents)
    n_frames, b_count = vqt_mag.shape
    n_pitches = max_midi - min_midi + 1
    act = np.zeros((n_frames, n_pitches), dtype=np.float64)

    h_offs = _harmonic_offsets_bins(8)
    harm_specs = []
    for p_idx in range(n_pitches):
        midi_p = min_midi + p_idx
        b0 = (midi_p - VQT_MIDI_MIN) * VQT_BINS_PER_SEMI
        bins = []
        weights = []
        for h, off in h_offs:
            bk = b0 + off
            if 0 <= bk < b_count:
                bins.append(bk)
                weights.append(1.0 / (h ** 0.72))
        harm_specs.append((b0, np.array(bins, dtype=np.int32), np.array(weights, dtype=np.float64)))

    global_peak = float(np.max(vqt_mag)) if vqt_mag.size else 0.0
    if global_peak <= 1e-6:
        return [], {"detector": "pocket.chalk.iter_harm_sub/v1", "tuning_cents": est_cents}
    # Relative -28 dB floor (with -100 dBFS digital-silence guard) so -20..-35 dBFS studio/reference renders preserve full polyphony.
    frame_floor = max(1e-5, 0.04 * global_peak)

    for t in range(n_frames):
        res = vqt_mag[t].copy()
        if float(np.max(res)) < frame_floor:
            continue
        picked: set[int] = set()
        for _ in range(max_polyphony):
            best_score = 0.0
            best_p = -1
            best_f0_amp = 0.0
            for p_idx, (b0, h_bins, h_w) in enumerate(harm_specs):
                if p_idx in picked or len(h_bins) == 0:
                    continue
                f0_lo, f0_hi = max(0, b0 - 1), min(b_count, b0 + 2)
                f0_amp = float(np.max(res[f0_lo:f0_hi]))
                if f0_amp < frame_floor:
                    continue
                h_amps = np.array([float(np.max(res[max(0, bk - 1) : min(b_count, bk + 2)])) for bk in h_bins])
                capped = np.minimum(h_amps, 1.35 * f0_amp)
                sal = float(np.dot(capped, h_w)) / float(np.sum(h_w[: min(4, len(h_w))]))
                if len(h_amps) >= 2 and f0_amp < 0.22 * h_amps[1]:
                    sal *= 0.45
                if sal > best_score:
                    best_score = sal
                    best_p = p_idx
                    best_f0_amp = f0_amp
            if best_p < 0 or best_score < frame_floor * 1.4:
                break
            picked.add(best_p)
            act[t, best_p] = best_score
            _, h_bins, _ = harm_specs[best_p]
            prev_env = best_f0_amp * 1.15
            for idx_h, bk in enumerate(h_bins):
                h_num = idx_h + 1
                half_w = 3 if bk < 72 else 2
                sigma = 1.25 if bk < 72 else 0.88
                lo_k, hi_k = max(0, bk - half_w), min(b_count, bk + half_w + 1)
                local_amp = float(np.max(res[max(0, bk - 1) : min(b_count, bk + 2)]))
                expected_cap = min(prev_env * (0.88 if h_num > 1 else 1.0), best_f0_amp * (1.05 / (h_num ** 0.55)))
                sub_amp = min(local_amp, expected_cap) if h_num > 1 else local_amp
                prev_env = max(sub_amp, best_f0_amp * (0.25 / h_num))
                offsets = np.arange(lo_k, hi_k) - bk
                res[lo_k:hi_k] = np.maximum(0.0, res[lo_k:hi_k] - sub_amp * np.exp(-0.5 * (offsets / sigma) ** 2))

    # Onset-gated note tracking with re-articulation and +/-1 semitone sidelobe suppression
    if not np.any(act > 0):
        return [], {"detector": "pocket.chalk.iter_harm_sub/v1", "tuning_cents": est_cents}
    norm_scale = max(float(np.percentile(act[act > 0], 98)), 1e-6)
    a = np.clip(act / norm_scale, 0.0, 2.0)

    global_flux = _vqt_onset_flux(vqt_mag)
    global_onsets = _detect_onset_frames(global_flux, hop_sec, min_gap_sec=0.080, thresh_mult=2.0)
    min_frames = max(2, round(min_dur_sec / hop_sec))
    gap_tol = max(1, round(0.045 / hop_sec))

    notes: list[NoteCandidate] = []
    for p_idx in range(n_pitches):
        midi_p = min_midi + p_idx
        col = a[:, p_idx]
        if float(np.max(col)) < onset_thresh:
            continue
        b0 = (midi_p - VQT_MIDI_MIN) * VQT_BINS_PER_SEMI
        f0_env = np.max(vqt_mag[:, max(0, b0 - 1) : min(b_count, b0 + 2)], axis=1) if 0 <= b0 < b_count else col
        t = 0
        while t < n_frames:
            if col[t] < onset_thresh:
                t += 1
                continue
            start_t = t
            end_t = t + 1
            below = 0
            peak_val = float(col[t])
            while end_t < n_frames:
                if (end_t - start_t) * hop_sec >= 0.14 and end_t in global_onsets:
                    pre_f0 = float(np.min(f0_env[max(start_t, end_t - 3) : end_t + 1]))
                    post_f0 = float(np.max(f0_env[end_t : min(n_frames, end_t + 4)]))
                    post_col = float(np.max(col[end_t : min(n_frames, end_t + 4)]))
                    if post_col >= onset_thresh and post_f0 > 1.08 * pre_f0:
                        break
                if col[end_t] < sustain_thresh:
                    below += 1
                    if below > gap_tol:
                        end_t -= below
                        break
                else:
                    below = 0
                    peak_val = max(peak_val, float(col[end_t]))
                end_t += 1
            if end_t - start_t >= min_frames:
                sf_i = round(start_t * hop_sec * sr)
                ef_i = min(len(mono), round(end_t * hop_sec * sr))
                notes.append(
                    NoteCandidate(
                        start_frame=frame_offset + sf_i,
                        end_frame=frame_offset + max(sf_i + 1, ef_i),
                        midi_note=midi_p,
                        velocity=_velocity_from_rms(mono, sf_i, ef_i),
                        confidence=round(float(np.clip(peak_val * 0.85, 0.2, 0.99)), 3),
                        cents=round(est_cents, 1),
                        stem_id=stem_id,
                        detector="pocket.chalk.iter_harm_sub/v1",
                    )
                )
            t = max(end_t, start_t + 1)

    tol_f = round(0.055 * sr)
    filtered: list[NoteCandidate] = []
    for i_n, n in enumerate(notes):
        is_skirt = any(
            i_n != j_n
            and abs(n.midi_note - m.midi_note) == 1
            and abs(n.start_frame - m.start_frame) <= tol_f
            and n.confidence < 0.52 * m.confidence
            for j_n, m in enumerate(notes)
        )
        if not is_skirt:
            filtered.append(n)
    filtered.sort(key=lambda n: (n.start_frame, n.midi_note))
    return filtered, {"detector": "pocket.chalk.iter_harm_sub/v1", "tuning_cents": est_cents}


# ---------------------------------------------------------------------------
# DRUM KIT TRANSCRIPTION (Simultaneous Multiband Spectral-Decay Classifier)
# ---------------------------------------------------------------------------

def _band_onsets(mono: np.ndarray, sr: int, lo_hz: float, hi_hz: float | None, min_gap_sec: float, thresh_rel: float) -> list[tuple[int, float]]:
    nyq = 0.48 * sr
    if hi_hz is None:
        sos = butter(3, min(lo_hz, nyq * 0.9), btype="highpass", fs=sr, output="sos")
    else:
        sos = butter(3, [lo_hz, min(hi_hz, nyq)], btype="bandpass", fs=sr, output="sos")
    y = sosfilt(sos, mono)
    hop = max(1, round(0.002 * sr))
    win = max(1, round(0.008 * sr))
    cs = np.concatenate(([0.0], np.cumsum(y * y)))
    idx = np.arange(0, max(0, len(y) - win), hop)
    if len(idx) < 4:
        return []
    env = np.sqrt(np.maximum(0.0, (cs[idx + win] - cs[idx]) / win))
    if float(np.max(env)) < 0.006:
        return []
    flux = np.maximum(0.0, np.diff(env, prepend=0.0))
    fmax = float(np.max(flux))
    if fmax <= 1e-9:
        return []
    thresh = max(0.002, thresh_rel * fmax)
    dist = max(1, round(min_gap_sec / 0.002))
    flux_pad = np.concatenate(([0.0, 0.0], flux, [0.0]))
    peaks_pad, _ = find_peaks(flux_pad, height=thresh, distance=dist, prominence=thresh * 0.45)
    hits = []
    for p_raw in peaks_pad:
        p = int(p_raw) - 2
        if not (0 <= p < len(flux)):
            continue
        e = p
        while e > 0 and flux[e - 1] > 0.2 * flux[p] and (p - e) < 8:
            e -= 1
        hits.append((int(idx[e]), float(np.max(env[e : min(len(env), e + 15)]))))
    return hits


def transcribe_drums(
    audio: np.ndarray,
    sr: int,
    *,
    stem_id: str = "drums",
    frame_offset: int = 0,
) -> tuple[list[NoteCandidate], dict[str, Any]]:
    """Transcribe simultaneous Kick (36), Snare (38), Closed HH (42), Open HH (46), and Crash (49)."""
    mono = _to_mono(audio)
    notes: list[NoteCandidate] = []

    # 1. Kick (35-130 Hz)
    for f, _ in _band_onsets(mono, sr, 35.0, 130.0, min_gap_sec=0.11, thresh_rel=0.18):
        seg = mono[f : min(len(mono), f + int(0.08 * sr))]
        if len(seg) < 64:
            continue
        spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)))) ** 2
        freqs = np.fft.rfftfreq(len(seg), 1.0 / sr)
        e_sub = float(np.sum(spec[(freqs >= 35) & (freqs < 130)]))
        e_snare = float(np.sum(spec[(freqs >= 150) & (freqs < 380)]))
        if e_sub >= 0.9 * e_snare:
            notes.append(
                NoteCandidate(
                    start_frame=frame_offset + f,
                    end_frame=frame_offset + min(len(mono), f + int(0.10 * sr)),
                    midi_note=36,
                    velocity=_velocity_from_rms(mono, f, f + int(0.06 * sr)),
                    confidence=0.9,
                    stem_id=stem_id,
                    detector="pocket.chalk.drums_multiband/v1",
                    is_drum=True,
                )
            )

    # 2. Snare (180-3200 Hz body + wire burst)
    for f, _ in _band_onsets(mono, sr, 180.0, 3200.0, min_gap_sec=0.10, thresh_rel=0.22):
        seg = mono[f : min(len(mono), f + int(0.07 * sr))]
        if len(seg) < 64:
            continue
        spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)))) ** 2
        freqs = np.fft.rfftfreq(len(seg), 1.0 / sr)
        e_body = float(np.sum(spec[(freqs >= 150) & (freqs < 450)]))
        e_wire = float(np.sum(spec[(freqs >= 1200) & (freqs < 5500)]))
        e_hi = float(np.sum(spec[freqs >= 6500]))
        if e_wire > 0.12 * (e_body + e_wire + e_hi) and e_body > 0.06 * (e_wire + 1e-12):
            notes.append(
                NoteCandidate(
                    start_frame=frame_offset + f,
                    end_frame=frame_offset + min(len(mono), f + int(0.10 * sr)),
                    midi_note=38,
                    velocity=_velocity_from_rms(mono, f, f + int(0.06 * sr)),
                    confidence=0.88,
                    stem_id=stem_id,
                    detector="pocket.chalk.drums_multiband/v1",
                    is_drum=True,
                )
            )

    # 3. Cymbal / Hi-hat (> 6000 Hz, next-onset-bounded decay + 3.2-5.6kHz splash)
    hat_hits = _band_onsets(mono, sr, 6000.0, None, min_gap_sec=0.075, thresh_rel=0.12)
    sos_hi = butter(4, min(6000.0, 0.45 * sr), btype="highpass", fs=sr, output="sos")
    y_hi = sosfilt(sos_hi, mono)
    snare_frames = [n.start_frame - frame_offset for n in notes if n.midi_note == 38]

    for h_idx, (f, _) in enumerate(hat_hits):
        next_f = hat_hits[h_idx + 1][0] - int(0.012 * sr) if h_idx + 1 < len(hat_hits) else len(y_hi)
        atk_end = min(len(y_hi), next_f, f + int(0.032 * sr))
        tail_lo = min(len(y_hi), f + int(0.075 * sr))
        tail_hi = min(len(y_hi), next_f, f + int(0.200 * sr))
        pre_lo = max(0, f - int(0.025 * sr))
        seg_pre = y_hi[pre_lo:f] if f > pre_lo + 16 else np.zeros(0)
        seg_atk = y_hi[f:atk_end]
        seg_tail = y_hi[tail_lo:tail_hi] if tail_hi > tail_lo + 32 else np.zeros(0)
        e_pre = float(np.mean(seg_pre * seg_pre)) if seg_pre.size else 0.0
        e_atk = float(np.mean(seg_atk * seg_atk)) if seg_atk.size else 0.0
        e_tail = float(np.mean(seg_tail * seg_tail)) if seg_tail.size else 0.0
        if e_atk <= 1e-7:
            continue

        seg_full = mono[f : min(len(mono), f + int(0.045 * sr))]
        spec = np.abs(np.fft.rfft(seg_full * np.hanning(len(seg_full)))) ** 2
        freqs = np.fft.rfftfreq(len(seg_full), 1.0 / sr)
        e_crash_mid = float(np.sum(spec[(freqs >= 3200) & (freqs < 5600)]))
        e_hat_hi = float(np.sum(spec[freqs >= 6400]))
        # Subtract pre-onset ringing cymbal floor (e.g. from a preceding crash) so CHH isn't misread as OHH!
        tail_ratio = max(0.0, e_tail - 0.75 * e_pre) / (max(1e-12, e_atk - 0.5 * e_pre) + 1e-12)

        near_snare = any(abs(f - sf_i) <= int(0.025 * sr) for sf_i in snare_frames)
        if near_snare and e_hat_hi < 0.14 * (e_crash_mid + e_hat_hi + 1e-12):
            continue

        if not near_snare and e_crash_mid > 0.35 * e_hat_hi and tail_ratio > 0.22:
            midi_d, dur_f = 49, int(0.25 * sr)
        elif tail_ratio > 0.16:
            midi_d, dur_f = 46, int(0.20 * sr)
        else:
            midi_d, dur_f = 42, int(0.08 * sr)
        notes.append(
            NoteCandidate(
                start_frame=frame_offset + f,
                end_frame=frame_offset + min(len(mono), f + dur_f),
                midi_note=midi_d,
                velocity=_velocity_from_rms(mono, f, f + int(0.04 * sr)),
                confidence=0.86,
                stem_id=stem_id,
                detector="pocket.chalk.drums_multiband/v1",
                is_drum=True,
            )
        )

    notes.sort(key=lambda n: (n.start_frame, n.midi_note))
    return notes, {"detector": "pocket.chalk.drums_multiband/v1", "tuning_cents": 0.0}


# ---------------------------------------------------------------------------
# ACOUSTIC ROLE & INSTRUMENT METADATA CLASSIFIER
# ---------------------------------------------------------------------------

def classify_stem_role(
    audio: np.ndarray,
    sr: int,
    *,
    prompt_hint: str | None = None,
    detected_notes: list[NoteCandidate] | None = None,
) -> dict[str, Any]:
    """Classify a stem's role, transcription mode, clef, layout, and GM program."""
    mono = _to_mono(audio)
    hint = (prompt_hint or "").lower()

    n_seg = min(len(mono), 4 * sr)
    seg = mono[:n_seg] if n_seg >= 64 else np.pad(mono, (0, max(0, 64 - len(mono))))
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)))) ** 2
    freqs = np.fft.rfftfreq(len(seg), 1.0 / sr)
    total_e = float(np.sum(spec)) + 1e-18
    e_low = float(np.sum(spec[(freqs >= 30) & (freqs < 180)])) / total_e
    e_hi = float(np.sum(spec[freqs >= 5000])) / total_e

    f_stft, _, z_mat = stft(seg, fs=sr, nperseg=min(1024, len(seg)), noverlap=min(768, len(seg) // 2))
    mag = np.abs(z_mat)
    h_mat = median_filter(mag, size=(1, min(13, mag.shape[1])))
    p_mat = median_filter(mag, size=(min(13, mag.shape[0]), 1))
    hi_mask = f_stft >= 300.0
    e_h_hi = float(np.sum(h_mat[hi_mask] ** 2))
    e_p_hi = float(np.sum(p_mat[hi_mask] ** 2))
    perc_ratio_hi = e_p_hi / (e_h_hi + e_p_hi + 1e-18)
    feats = {"e_low": round(e_low, 3), "e_hi": round(e_hi, 3), "perc_ratio_hi": round(perc_ratio_hi, 3)}

    if any(k in hint for k in ("drum", "perc", "kit", "beat", "kick", "snare", "hat", "cymbal")) or (
        not hint and (perc_ratio_hi > 0.55 or (e_hi > 0.08 and perc_ratio_hi > 0.35))
    ):
        return {
            "role": "drums",
            "transcriber_mode": "drums",
            "clef": "percussion",
            "layout": "percussion",
            "midi_program": 0,
            "transpose_chromatic": 0,
            "transpose_diatonic": 0,
            "min_midi": 35,
            "max_midi": 81,
            "features": feats,
        }
    if any(k in hint for k in ("bass", "sub", "contrabass", "upright")) or (not hint and e_low > 0.42):
        return {
            "role": "bass",
            "transcriber_mode": "monophonic",
            "clef": "bass",
            "layout": "single_staff",
            "midi_program": 32,
            "transpose_chromatic": 0,
            "transpose_diatonic": 0,
            "min_midi": 28,
            "max_midi": 60,
            "features": feats,
        }
    if any(k in hint for k in ("piano", "grand", "keys", "keyboard")):
        return {
            "role": "keys",
            "transcriber_mode": "polyphonic",
            "clef": "grand",
            "layout": "grand_staff",
            "midi_program": 0,
            "transpose_chromatic": 0,
            "transpose_diatonic": 0,
            "min_midi": 28,
            "max_midi": 96,
            "features": feats,
        }
    if any(k in hint for k in ("rhodes", "epiano", "guitar", "chord", "organ", "synth", "pad", "strings")):
        prog = 4 if ("rhodes" in hint or "epiano" in hint) else 24 if "guitar" in hint else 48 if "string" in hint else 0
        return {
            "role": "harmony",
            "transcriber_mode": "polyphonic",
            "clef": "treble",
            "layout": "single_staff",
            "midi_program": prog,
            "transpose_chromatic": 0,
            "transpose_diatonic": 0,
            "min_midi": 36,
            "max_midi": 96,
            "features": feats,
        }
    if any(k in hint for k in ("viola",)):
        return {
            "role": "melody",
            "transcriber_mode": "monophonic",
            "clef": "alto",
            "layout": "single_staff",
            "midi_program": 41,
            "transpose_chromatic": 0,
            "transpose_diatonic": 0,
            "min_midi": 48,
            "max_midi": 84,
            "features": feats,
        }
    if any(k in hint for k in ("cello", "trombone", "bassoon")):
        prog = 42 if "cello" in hint else 57 if "trombone" in hint else 70
        return {
            "role": "melody",
            "transcriber_mode": "monophonic",
            "clef": "bass",
            "layout": "single_staff",
            "midi_program": prog,
            "transpose_chromatic": 0,
            "transpose_diatonic": 0,
            "min_midi": 36,
            "max_midi": 76,
            "features": feats,
        }
    if any(k in hint for k in ("sax", "horn", "trumpet", "flute", "vocal", "voice", "lead", "melody", "violin", "solo", "clarinet")):
        tc, td = 0, 0
        if "bb" in hint or "b-flat" in hint or "tenor sax" in hint or "trumpet" in hint or "clarinet" in hint:
            tc, td = -2, -1
        elif "eb" in hint or "e-flat" in hint or "alto sax" in hint:
            tc, td = -9, -5
        prog = 66 if "tenor" in hint else 65 if "sax" in hint else 73 if "flute" in hint else 56 if "trumpet" in hint else 52
        return {
            "role": "melody",
            "transcriber_mode": "monophonic",
            "clef": "treble",
            "layout": "single_staff",
            "midi_program": prog,
            "transpose_chromatic": tc,
            "transpose_diatonic": td,
            "min_midi": 48,
            "max_midi": 96,
            "features": feats,
        }

    # Unlabeled pitched refinement if notes are supplied: check polyphony & register span
    if detected_notes:
        pitches = [n.midi_note for n in detected_notes]
        mean_p = sum(pitches) / len(pitches)
        span = max(pitches) - min(pitches)
        # Estimate average overlap polyphony
        overlaps = 0
        for i_n, n in enumerate(detected_notes):
            overlaps += sum(
                1 for j_n, m in enumerate(detected_notes)
                if i_n != j_n and m.start_frame < n.end_frame and n.start_frame < m.end_frame
            )
        avg_poly = 1.0 + overlaps / max(1, len(detected_notes))
        if avg_poly < 1.25:
            clef = "bass" if mean_p < 52 else "treble"
            return {
                "role": "bass" if mean_p < 52 else "melody",
                "transcriber_mode": "monophonic",
                "clef": clef,
                "layout": "single_staff",
                "midi_program": 32 if mean_p < 52 else 73,
                "transpose_chromatic": 0,
                "transpose_diatonic": 0,
                "min_midi": 28 if mean_p < 52 else 48,
                "max_midi": 64 if mean_p < 52 else 96,
                "features": {**feats, "avg_poly": round(avg_poly, 2), "mean_midi": round(mean_p, 1)},
            }
        layout = "grand_staff" if (span >= 22 and min(pitches) < 55 and max(pitches) >= 64) else "single_staff"
        return {
            "role": "keys" if layout == "grand_staff" else "harmony",
            "transcriber_mode": "polyphonic",
            "clef": "grand" if layout == "grand_staff" else ("bass" if mean_p < 52 else "treble"),
            "layout": layout,
            "midi_program": 0,
            "transpose_chromatic": 0,
            "transpose_diatonic": 0,
            "min_midi": 28,
            "max_midi": 96,
            "features": {**feats, "avg_poly": round(avg_poly, 2), "mean_midi": round(mean_p, 1)},
        }

    return {
        "role": "pitched",
        "transcriber_mode": "polyphonic",
        "clef": "treble",
        "layout": "single_staff",
        "midi_program": 0,
        "transpose_chromatic": 0,
        "transpose_diatonic": 0,
        "min_midi": 36,
        "max_midi": 96,
        "features": feats,
    }


# ---------------------------------------------------------------------------
# OPTIONAL ML ADAPTERS: Tiled Basic Pitch ONNX & Isolated Custom Subprocess
# ---------------------------------------------------------------------------

def _resolve_basic_pitch_declaration(ml_config: dict) -> dict:
    """Resolve either an explicit declaration dict or {executable_path, weights_path} into a strict declaration."""
    if isinstance(ml_config.get("declaration"), dict):
        return ml_config["declaration"]
    exe_p = ml_config.get("executable_path")
    wt_p = ml_config.get("weights_path")
    if not exe_p or not wt_p:
        raise PocketError(
            "basic_pitch_onnx_cpu_v1 requires ml_config.declaration or ml_config.{executable_path, weights_path}"
        )
    exe_abs = os.path.abspath(os.path.expanduser(str(exe_p)))
    wt_abs = os.path.abspath(os.path.expanduser(str(wt_p)))
    return {
        "adapter": "basic_pitch_onnx_cpu_v1",
        "executable": {"path": exe_abs, "sha256": sha256_file(exe_abs)},
        "weights": {"path": wt_abs, "sha256": sha256_file(wt_abs)},
        "expected_profile": ml_config.get("expected_profile"),
    }


def transcribe_with_basic_pitch_tiled(
    audio_path: str,
    *,
    declaration: dict,
    store_root: str | None = None,
    request_id: str = "chalk-bp",
    start_frame: int = 0,
    end_frame: int | None = None,
    stem_id: str = "",
    window_sec: float = 16.0,
    overlap_sec: float = 2.0,
    min_midi: int | None = None,
    max_midi: int | None = None,
    monophonic_role: str | None = None,  # "bass" | "melody" | None
) -> tuple[list[NoteCandidate], dict[str, Any]]:
    """Run Pocket's qualified basic_pitch_onnx_cpu_v1 across arbitrary-length audio via overlap tiling."""
    from .audio_note_hypotheses import audio_note_hypotheses, audio_note_model_inspect, load_note_hypotheses
    from .audio_note_projection_v2 import SETTINGS as V2_SETTINGS

    src = Path(audio_path).expanduser().resolve()
    asset = identify_audio(src)
    sr = asset["sample_rate"]
    total = asset["frames"]
    stop = total if end_frame is None else end_frame
    if not (0 <= start_frame < stop <= total):
        raise PocketError("Invalid [start_frame, end_frame) bounds for Basic Pitch tiling")
    if not (4.0 <= window_sec <= 20.0) or not (0.0 <= overlap_sec < window_sec / 2.0):
        raise PocketError("window_sec must be in [4, 20] and overlap_sec < window_sec / 2")

    win_f = round(window_sec * sr)
    step_f = max(int(2 * sr), round((window_sec - overlap_sec) * sr))
    tiles: list[tuple[int, int]] = []
    cur = start_frame
    while cur < stop:
        hi = min(stop, cur + win_f)
        if hi - cur < 2 * sr and cur > start_frame:
            cur = max(start_frame, stop - 2 * sr)
            hi = stop
        if hi - cur < 2 * sr:
            raise PocketError("basic_pitch_onnx_cpu_v1 requires at least 2.0 seconds of audio")
        tiles.append((cur, hi))
        if hi >= stop:
            break
        cur += step_f

    # Decode slice once (for staging FLOAT32 tiles + realistic RMS velocity estimation)
    pcm_seg, _ = sf.read(str(src), start=start_frame, stop=stop, dtype="float64", always_2d=True)
    mono_seg = _to_mono(pcm_seg)
    # Check if source can be passed directly (mono/stereo PCM_16/FLOAT WAV at 22050/44100/48000 Hz)
    direct_ok = (
        asset.get("format") == "WAV"
        and asset.get("subtype") in ("PCM_16", "FLOAT")
        and asset.get("channels") in (1, 2)
        and sr in (22050, 44100, 48000)
    )

    raw_notes: list[NoteCandidate] = []
    tile_handles = []
    tmp_ctx = tempfile.TemporaryDirectory(prefix="pocket-chalk-bp-") if store_root is None else None
    stage_ctx = tempfile.TemporaryDirectory(prefix="pocket-chalk-bp-stage-")
    eff_store = tmp_ctx.name if tmp_ctx is not None else store_root
    try:
        # Qualify model ONCE per call and reuse inspected handle across all tiles!
        insp = audio_note_model_inspect(
            store_root=eff_store,
            request_id=f"{request_id[:52]}.inspect",
            declaration=declaration,
            qualification="synthetic_onnx_cpu_v1",
        )
        model_handle = insp["artifacts"]["model"]

        for idx, (lo, hi) in enumerate(tiles):
            if direct_ok:
                tile_path = src
                tile_sha = asset["sha256"]
                tile_start = lo
                frame_shift = 0
            else:
                tile_path = Path(stage_ctx.name) / f"tile_{idx}.wav"
                tile_arr = pcm_seg[lo - start_frame : hi - start_frame, : min(2, pcm_seg.shape[1])].astype(np.float32)
                sf.write(str(tile_path), tile_arr, sr, subtype="FLOAT")
                tile_sha = sha256_file(tile_path)
                tile_start = 0
                frame_shift = lo
            res = audio_note_hypotheses(
                store_root=eff_store,
                request_id=f"{request_id[:56]}.bp{idx}",
                source={
                    "path": str(tile_path),
                    "expected_sha256": tile_sha,
                    "start_frame": tile_start,
                    "frames": hi - lo,
                    "source_origin": "user_recording",
                },
                model={"kind": "inspected", "model": model_handle},
                settings=dict(V2_SETTINGS),
                attribution={
                    "actor": "chalk_basic_pitch_tiled",
                    "actor_kind": "agent",
                    "statement": f"Tiled basic_pitch_onnx_cpu_v1 window {idx} [{lo}, {hi})",
                    "uncertainty": ["Uncalibrated learned note hypotheses; overlap-merged across tiles."],
                },
            )
            handle = res["artifacts"]["hypotheses"]
            tile_handles.append(handle)
            rec = load_note_hypotheses(handle, eff_store)
            for row in rec["annotations"]:
                ann = row["annotation"]
                if ann.get("kind") != "note_hypothesis":
                    continue
                midi_p = int(ann["midi_note"])
                if min_midi is not None and midi_p < min_midi:
                    continue
                if max_midi is not None and midi_p > max_midi:
                    continue
                sf_i = int(ann["start_frame"]) + frame_shift
                ef_i = int(ann["end_frame_exclusive"]) + frame_shift
                vel = _velocity_from_rms(mono_seg, max(0, sf_i - start_frame), min(len(mono_seg), ef_i - start_frame))
                raw_notes.append(
                    NoteCandidate(
                        start_frame=sf_i,
                        end_frame=ef_i,
                        midi_note=midi_p,
                        velocity=vel,
                        confidence=0.82,
                        cents=float(ann.get("cents", 0.0)),
                        stem_id=stem_id,
                        detector="basic_pitch_onnx_cpu_v1",
                        uncertainty=["Uncalibrated Basic Pitch ONNX hypothesis"],
                    )
                )
    finally:
        stage_ctx.cleanup()
        if tmp_ctx is not None:
            tmp_ctx.cleanup()

    # Deduplicate notes falling inside tile overlap zones (same MIDI pitch within +/-45ms)
    tol = round(0.045 * sr)
    raw_notes.sort(key=lambda n: (n.midi_note, n.start_frame))
    merged: list[NoteCandidate] = []
    for n in raw_notes:
        if merged and merged[-1].midi_note == n.midi_note and abs(merged[-1].start_frame - n.start_frame) <= tol:
            merged[-1].end_frame = max(merged[-1].end_frame, n.end_frame)
            merged[-1].velocity = max(merged[-1].velocity, n.velocity)
            continue
        merged.append(n)
    merged.sort(key=lambda n: (n.start_frame, n.midi_note))

    # On monophonic bass/melody stems, Basic Pitch often fires harmonic overtones (+12/+19/+24 semitones)
    # simultaneously with the true fundamental; collapse simultaneous chords cleanly by role.
    if monophonic_role in ("bass", "melody") and len(merged) > 1:
        kept_mono: list[NoteCandidate] = []
        i = 0
        while i < len(merged):
            j = i + 1
            while j < len(merged) and (merged[j].start_frame - merged[i].start_frame) <= tol:
                j += 1
            grp = merged[i:j]
            if len(grp) == 1:
                chosen = grp[0]
            elif monophonic_role == "bass":
                # Keep lowest strong fundamental (suppress +12/+19/+24 harmonic overtones above it)
                grp_sorted = sorted(grp, key=lambda n: (n.midi_note, -n.velocity))
                chosen = grp_sorted[0]
            else:
                # Melody: prefer strongest/upper note unless it is an octave/12th overtone with lower velocity
                grp_sorted = sorted(grp, key=lambda n: (-n.velocity, -n.midi_note))
                chosen = grp_sorted[0]
            # Enforce non-overlapping monophonic line cleanly
            if kept_mono and kept_mono[-1].end_frame > chosen.start_frame:
                if chosen.start_frame > kept_mono[-1].start_frame + tol:
                    kept_mono[-1].end_frame = chosen.start_frame
                else:
                    i = j
                    continue
            kept_mono.append(chosen)
            i = j
        merged = kept_mono

    return merged, {
        "detector": "basic_pitch_onnx_cpu_v1",
        "tiles": len(tiles),
        "hypothesis_handles": tile_handles if store_root is not None else [],
        "tuning_cents": 0.0,
    }


def transcribe_with_custom_subprocess(
    audio_path: str,
    *,
    executable_path: str,
    runner_path: str,
    checkpoint_path: str | None = None,
    start_frame: int = 0,
    end_frame: int | None = None,
    stem_id: str = "",
    options: dict | None = None,
    timeout_sec: int = 300,
) -> tuple[list[NoteCandidate], dict[str, Any]]:
    """Run an explicit local isolated transcription runner (e.g. YourMT3+, MuScriptor, ADTOF) offline."""
    exe = Path(os.path.abspath(os.path.expanduser(executable_path)))
    runner = Path(runner_path).expanduser().resolve()
    src = Path(audio_path).expanduser().resolve()
    if not exe.is_file() or not os.access(str(exe), os.X_OK):
        raise PocketError("executable_path must point to an executable Python runtime")
    if not runner.is_file():
        raise PocketError("runner_path does not exist")
    asset = identify_audio(src)
    stop = asset["frames"] if end_frame is None else end_frame
    if not (0 <= start_frame < stop <= asset["frames"]):
        raise PocketError("Invalid [start_frame, end_frame) bounds for custom transcription runner")

    with tempfile.TemporaryDirectory(prefix="pocket-chalk-runner-") as td:
        req_p = Path(td) / "request.json"
        resp_p = Path(td) / "response.json"
        payload = {
            "mode": "transcribe",
            "audio_path": str(src),
            "source_sha256": asset["sha256"],
            "sample_rate": asset["sample_rate"],
            "start_frame": start_frame,
            "end_frame": stop,
            "stem_id": stem_id,
            "checkpoint_path": str(Path(checkpoint_path).expanduser().resolve()) if checkpoint_path else None,
            "options": options or {},
        }
        req_p.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP")}
        env.update({"PYTHONDONTWRITEBYTECODE": "1", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"})
        try:
            proc = subprocess.run(
                [str(exe), "-B", str(runner), str(req_p), str(resp_p)],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout_sec,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise PocketError(f"Custom transcription runner exceeded {timeout_sec}s timeout") from exc
        if proc.returncode != 0 or not resp_p.is_file():
            raise PocketError(f"Custom transcription runner failed (exit={proc.returncode})")
        resp = json.loads(resp_p.read_text(encoding="utf-8"))
        if not isinstance(resp, dict) or resp.get("status") != "ok":
            raise PocketError(f"Custom transcription runner refused: {resp.get('error', 'unknown error')}")
        out_notes: list[NoteCandidate] = []
        det_name = str(resp.get("detector") or "custom_subprocess_v1")
        for row in resp.get("notes", []):
            sf_i = int(row["start_frame"])
            ef_i = int(row["end_frame"])
            if not (start_frame <= sf_i < ef_i <= stop):
                continue
            out_notes.append(
                NoteCandidate(
                    start_frame=sf_i,
                    end_frame=ef_i,
                    midi_note=max(0, min(127, int(row["midi_note"]))),
                    velocity=max(1, min(127, int(row.get("velocity", 88)))),
                    confidence=float(row.get("confidence", 0.75)),
                    cents=float(row.get("cents", 0.0)),
                    stem_id=str(row.get("stem_id") or stem_id),
                    detector=det_name,
                    is_drum=bool(row.get("is_drum", False)),
                    uncertainty=list(row.get("uncertainty", [])),
                )
            )
        out_notes.sort(key=lambda n: (n.start_frame, n.midi_note))
        return out_notes, {
            "detector": det_name,
            "tuning_cents": float(resp.get("tuning_cents", 0.0)),
            "runner_meta": resp.get("meta") or {},
        }


def _collapse_monophonic_overtones(
    notes: list[NoteCandidate],
    sr: int,
    *,
    role: str = "bass",  # "bass" | "melody"
    tol_ms: float = 48.0,
) -> list[NoteCandidate]:
    """Collapse simultaneous harmonic overtones and enforce octave continuity on a monophonic bass or lead line."""
    if len(notes) <= 1:
        return list(notes)
    tol = round(tol_ms * sr / 1000.0)
    ordered = sorted(notes, key=lambda n: (n.start_frame, n.midi_note))
    kept: list[NoteCandidate] = []
    prev_midi: int | None = None
    i = 0
    while i < len(ordered):
        j = i + 1
        while j < len(ordered) and (ordered[j].start_frame - ordered[i].start_frame) <= tol:
            j += 1
        grp = ordered[i:j]
        if len(grp) == 1:
            chosen = grp[0]
        elif role == "bass":
            # Prefer strong lower fundamental, using octave continuity to prevent random Bb1 <-> Bb2 jumps!
            def _bass_key(n: NoteCandidate, _prev: int | None = prev_midi) -> tuple[float, int]:
                cont = abs(n.midi_note - _prev) * 0.03 if _prev is not None else 0.0
                # Mild preference for typical upright/electric bass core (MIDI 36..50)
                reg_pen = 0.12 if n.midi_note < 33 else (0.10 if n.midi_note > 50 else 0.0)
                return (-(n.confidence - cont - reg_pen), n.midi_note)

            chosen = min(grp, key=_bass_key)
        else:
            # Melody skyline: pick highest strong note
            chosen = max(grp, key=lambda n: (n.midi_note, n.confidence))

        if kept and kept[-1].end_frame > chosen.start_frame:
            if chosen.start_frame > kept[-1].start_frame + tol:
                kept[-1].end_frame = chosen.start_frame
            else:
                i = j
                continue
        kept.append(chosen)
        prev_midi = chosen.midi_note
        i = j

    # Post-pass cleanup: merge harmonic pre-attacks (bass +12 overtone attacking <160ms before fundamental)
    # and same-pitch micro-retriggers (<120ms split on the attack transient).
    cleaned: list[NoteCandidate] = []
    idx = 0
    while idx < len(kept):
        cur = kept[idx]
        if idx + 1 < len(kept):
            nxt = kept[idx + 1]
            cur_dur = (cur.end_frame - cur.start_frame) / float(sr)
            gap_s = (nxt.start_frame - cur.start_frame) / float(sr)
            if role == "bass" and (cur.midi_note - nxt.midi_note) == 12 and cur_dur <= 0.16 and gap_s <= 0.17:
                nxt.start_frame = cur.start_frame
                idx += 1
                continue
            if cur.midi_note == nxt.midi_note and cur_dur <= 0.12 and (nxt.start_frame - cur.end_frame) <= round(0.03 * sr):
                nxt.start_frame = cur.start_frame
                nxt.confidence = max(cur.confidence, nxt.confidence)
                idx += 1
                continue
        cleaned.append(cur)
        idx += 1
    return cleaned


def unwrap_monophonic_octaves_viterbi(
    notes: list[NoteCandidate],
    sr: int,
    *,
    role: str = "bass",
) -> list[NoteCandidate]:
    """Use Viterbi voice-leading continuity to repair isolated ±12 octave glitches on monophonic lines."""
    if len(notes) < 3:
        return notes
    ordered = sorted(notes, key=lambda n: n.start_frame)
    med = float(np.median([n.midi_note for n in ordered]))
    if role == "bass":
        lo_lim, hi_lim = 31, 52
        core_lo, core_hi = 34, 48
        shift_pen = 4.6
    else:
        lo_lim = max(48, round(med) - 16)
        hi_lim = min(96, round(med) + 16)
        core_lo, core_hi = round(med) - 10, round(med) + 10
        shift_pen = 8.5

    cands_list: list[list[int]] = []
    for n in ordered:
        cs = [p for p in (n.midi_note - 12, n.midi_note, n.midi_note + 12) if lo_lim <= p <= hi_lim]
        if n.midi_note not in cs:
            cs.append(n.midi_note)
        cands_list.append(sorted(set(cs)))

    n_len = len(ordered)
    dp: list[list[float]] = []
    back: list[list[int]] = []
    for i in range(n_len):
        m_orig = ordered[i].midi_note
        cands = cands_list[i]
        row_dp = [0.0] * len(cands)
        row_bk = [0] * len(cands)
        dt_sec = (ordered[i].start_frame - ordered[i - 1].start_frame) / float(sr) if i > 0 else 0.0
        phrase_scale = 0.35 if dt_sec > 1.5 else 1.0
        for ci, p in enumerate(cands):
            emit = (0.0 if p == m_orig else shift_pen) + (2.4 if (p < core_lo or p > core_hi) else 0.0)
            if i == 0:
                row_dp[ci] = emit
            else:
                best_v = float("inf")
                best_k = 0
                prev_cands = cands_list[i - 1]
                prev_dp = dp[i - 1]
                for pi, pp in enumerate(prev_cands):
                    d = abs(p - pp)
                    step_c = float(d) if d <= 7 else (7.0 + 1.8 * (d - 7.0))
                    val = prev_dp[pi] + phrase_scale * step_c + emit
                    if val < best_v:
                        best_v = val
                        best_k = pi
                row_dp[ci] = best_v
                row_bk[ci] = best_k
        dp.append(row_dp)
        back.append(row_bk)

    idx_best = int(np.argmin(dp[-1]))
    chosen = [0] * n_len
    for i in range(n_len - 1, -1, -1):
        chosen[i] = cands_list[i][idx_best]
        idx_best = back[i][idx_best]

    out: list[NoteCandidate] = []
    for n, p in zip(ordered, chosen):
        if p != n.midi_note:
            out.append(
                NoteCandidate(
                    start_frame=n.start_frame,
                    end_frame=n.end_frame,
                    midi_note=p,
                    velocity=n.velocity,
                    confidence=n.confidence,
                    cents=n.cents,
                    stem_id=n.stem_id,
                    detector=n.detector,
                    is_drum=n.is_drum,
                    uncertainty=[*n.uncertainty, "octave_unwrapped_viterbi"],
                )
            )
        else:
            out.append(n)
    return out


def split_tonal_notes_to_parts(
    notes: list[NoteCandidate],
    sr: int,
    *,
    bass_max_midi: int = 51,
    lead_min_midi: int = 64,
    min_confidence: float = 0.34,
) -> dict[str, list[NoteCandidate]]:
    """Split a drum-free polyphonic tonal transcription into clean Lead Melody, Harmony/Comping, and Bass parts."""
    tol = round(0.055 * sr)
    active = [n for n in notes if not n.is_drum and n.confidence >= min_confidence]
    if not active:
        return {"lead": [], "harmony": [], "bass": []}

    raw_bass = [n for n in active if n.midi_note <= bass_max_midi]
    raw_upper = [n for n in active if n.midi_note > bass_max_midi]

    # 1. Clean monophonic Bass with octave continuity (Viterbi voice-leading)
    bass_collapsed = [
        NoteCandidate(
            start_frame=n.start_frame,
            end_frame=n.end_frame,
            midi_note=n.midi_note,
            velocity=n.velocity,
            confidence=n.confidence,
            cents=n.cents,
            stem_id="bass",
            detector=n.detector,
            uncertainty=list(n.uncertainty),
        )
        for n in _collapse_monophonic_overtones(raw_bass, sr, role="bass", tol_ms=55.0)
    ]
    bass_notes = unwrap_monophonic_octaves_viterbi(bass_collapsed, sr, role="bass")

    # Adaptive lead threshold if the piece lives in a lower register (e.g., flute/alto/cello)
    upper_high = [n for n in raw_upper if n.midi_note >= lead_min_midi]
    eff_lead_min = lead_min_midi if len(upper_high) >= max(4, len(raw_upper) // 6) else max(56, lead_min_midi - 6)

    # 2. Group simultaneous upper notes into onset clusters -> skyline Lead + deduplicated inner Harmony
    raw_upper.sort(key=lambda n: (n.start_frame, -n.midi_note))
    lead_raw: list[NoteCandidate] = []
    harm_notes: list[NoteCandidate] = []

    def _active_bass_pc(frame: int) -> int:
        for bn in bass_notes:
            if bn.start_frame - tol <= frame <= bn.end_frame:
                return bn.midi_note % 12
        return -1

    i = 0
    while i < len(raw_upper):
        j = i + 1
        while j < len(raw_upper) and (raw_upper[j].start_frame - raw_upper[i].start_frame) <= tol:
            j += 1
        grp = sorted(raw_upper[i:j], key=lambda n: (-n.midi_note, -n.confidence))
        lead_cands = [n for n in grp if n.midi_note >= eff_lead_min]
        chosen_lead = lead_cands[0] if lead_cands else None
        if chosen_lead is not None:
            lead_raw.append(
                NoteCandidate(
                    start_frame=chosen_lead.start_frame,
                    end_frame=chosen_lead.end_frame,
                    midi_note=chosen_lead.midi_note,
                    velocity=chosen_lead.velocity,
                    confidence=chosen_lead.confidence,
                    cents=chosen_lead.cents,
                    stem_id="lead",
                    detector=chosen_lead.detector,
                    uncertainty=list(chosen_lead.uncertainty),
                )
            )
        b_pc = _active_bass_pc(grp[0].start_frame)
        for n in grp:
            if n is chosen_lead:
                continue
            # Suppress pure octave shadow of Lead (-12) or Bass (+12 in low-mid register)
            if chosen_lead is not None and (chosen_lead.midi_note - n.midi_note) == 12:
                continue
            if b_pc == (n.midi_note % 12) and n.midi_note <= 60:
                continue
            harm_notes.append(
                NoteCandidate(
                    start_frame=n.start_frame,
                    end_frame=n.end_frame,
                    midi_note=n.midi_note,
                    velocity=n.velocity,
                    confidence=n.confidence,
                    cents=n.cents,
                    stem_id="harmony",
                    detector=n.detector,
                    uncertainty=list(n.uncertainty),
                )
            )
        i = j

    lead_notes = unwrap_monophonic_octaves_viterbi(
        _collapse_monophonic_overtones(lead_raw, sr, role="melody", tol_ms=48.0),
        sr,
        role="melody",
    )
    return {"lead": lead_notes, "harmony": harm_notes, "bass": bass_notes}


_HORN_FAMILY_BOUNDS: dict[str, tuple[int, int]] = {
    "flute": (58, 96),
    "piccolo": (70, 103),
    "clarinet": (50, 88),
    "oboe": (58, 91),
    "bassoon": (34, 72),
    "woodwinds": (46, 96),
    "trumpet": (52, 86),
    "saxophone": (44, 84),
    "alto_sax": (49, 82),
    "tenor_sax": (44, 77),
    "bari_sax": (36, 69),
    "trombone": (38, 72),
    "brass": (38, 86),
    "horns": (38, 86),
}


def _horn_voice_meta(family: str, v_idx: int, total_v: int, med_midi: float) -> tuple[str, str, int]:
    """Return (display_name, clef, gm_midi_program) for one separated horn/woodwind voice."""
    fam = family.lower().strip()
    if fam in ("flute", "piccolo"):
        if v_idx == 0:
            return ("Flute 1" if total_v > 1 else "Flute"), "treble", 73
        if med_midi < 66.0:
            return (f"Clarinet {v_idx}" if total_v > 2 else "Clarinet"), "treble", 71
        return f"Flute {v_idx + 1}", "treble", 73
    if fam == "clarinet":
        return (f"Clarinet {v_idx + 1}" if total_v > 1 else "Clarinet"), "treble", 71
    if fam == "woodwinds":
        if med_midi >= 74.0:
            return (f"Flute {v_idx + 1}" if v_idx > 0 else "Flute"), "treble", 73
        if med_midi >= 60.0:
            return (f"Clarinet {v_idx + 1}" if v_idx > 0 else "Clarinet"), "treble", 71
        return "Bassoon", ("bass" if med_midi < 55.0 else "treble"), 70
    if fam == "tenor_sax":
        return (f"Tenor Sax {v_idx + 1}" if total_v > 1 else "Tenor Sax"), "treble", 66
    if fam == "alto_sax":
        return (f"Alto Sax {v_idx + 1}" if total_v > 1 else "Alto Sax"), "treble", 65
    if fam == "bari_sax":
        return (f"Baritone Sax {v_idx + 1}" if total_v > 1 else "Baritone Sax"), "bass", 67
    if fam == "saxophone":
        if med_midi >= 68.0:
            return (f"Alto Sax {v_idx + 1}" if total_v > 1 and v_idx > 0 else "Alto Sax"), "treble", 65
        if med_midi >= 54.0:
            return (f"Tenor Sax {v_idx + 1}" if total_v > 1 and v_idx > 0 else "Tenor Sax"), "treble", 66
        return "Baritone Sax", "bass", 67
    if fam == "trumpet":
        return (f"Trumpet {v_idx + 1}" if total_v > 1 else "Trumpet"), "treble", 56
    if fam == "trombone":
        clef = "bass" if med_midi <= 63.0 else "tenor"
        return (f"Trombone {v_idx + 1}" if total_v > 1 else "Trombone"), clef, 57
    # Generic "horns" / "brass": infer instrument by tessitura
    if med_midi >= 72.0:
        return (f"Trumpet {v_idx + 1}" if total_v > 1 else "Trumpet"), "treble", 56
    if med_midi >= 61.0:
        return (f"Alto Sax {v_idx + 1}" if v_idx == 0 else f"Tenor Sax {v_idx}"), "treble", (65 if v_idx == 0 else 66)
    return (f"Trombone {v_idx + 1}" if total_v > 1 else "Trombone"), "bass", 57


def split_horn_section_voices(
    notes: list[NoteCandidate],
    sr: int,
    *,
    instrument_family: str = "horns",
    stem_id_prefix: str = "horn",
    max_voices: int = 3,
    min_confidence: float = 0.32,
) -> list[dict[str, Any]]:
    """Split an isolated horn/woodwind stem's note detections into clean monophonic horn voices.

    Distinguishes single-horn +12 overtone doubling from genuine multi-horn harmony, suppresses
    out-of-range bleed, allocates voices with pitch-continuity voice leading, and applies Viterbi
    octave-continuity unwrapping per voice.
    """
    fam = instrument_family.lower().strip()
    lo_m, hi_m = _HORN_FAMILY_BOUNDS.get(fam, (38, 88))
    active = [n for n in notes if not n.is_drum and n.confidence >= min_confidence and lo_m <= n.midi_note <= hi_m]
    if not active:
        return []

    tol = round(0.045 * sr)
    active.sort(key=lambda n: (n.start_frame, -n.midi_note))

    # Build simultaneous onset clusters (deduplicating identical MIDI pitches inside one cluster)
    clusters: list[list[NoteCandidate]] = []
    i = 0
    while i < len(active):
        j = i + 1
        while j < len(active) and (active[j].start_frame - active[i].start_frame) <= tol:
            j += 1
        by_p: dict[int, NoteCandidate] = {}
        for n in active[i:j]:
            if n.midi_note not in by_p or n.confidence > by_p[n.midi_note].confidence:
                by_p[n.midi_note] = n
        clusters.append(sorted(by_p.values(), key=lambda x: -x.midi_note))
        i = j

    # Classify Solo Horn (pure monophonic or +12 overtone only) vs. Genuine Multi-Horn Section
    non_oct_multi = 0
    for cl in clusters:
        if len(cl) >= 2 and not (len(cl) == 2 and (cl[0].midi_note - cl[1].midi_note) == 12):
            non_oct_multi += 1

    # Also treat dense 4+ note chord bursts on a solo trumpet stem (e.g. brief ukulele/piano bleed during rests)
    # carefully: keep at most max_voices per cluster and suppress weak +12 overtones.
    is_multi_horn = (max_voices > 1) and (non_oct_multi >= max(4, round(0.14 * len(clusters))))

    if not is_multi_horn:
        # Solo horn: collapse +12 overtone pairs by preferring the true fundamental when comparable/stronger!
        solo_raw: list[NoteCandidate] = []
        for cl in clusters:
            if len(cl) == 2 and (cl[0].midi_note - cl[1].midi_note) == 12:
                hi_n, lo_n = cl[0], cl[1]
                chosen = lo_n if lo_n.confidence >= hi_n.confidence - 0.08 else hi_n
            else:
                chosen = max(cl, key=lambda x: (x.confidence, x.midi_note))
            solo_raw.append(
                NoteCandidate(
                    start_frame=chosen.start_frame,
                    end_frame=chosen.end_frame,
                    midi_note=chosen.midi_note,
                    velocity=chosen.velocity,
                    confidence=chosen.confidence,
                    cents=chosen.cents,
                    stem_id=f"{stem_id_prefix}_1",
                    detector=chosen.detector,
                    uncertainty=list(chosen.uncertainty),
                )
            )
        cleaned = unwrap_monophonic_octaves_viterbi(
            _collapse_monophonic_overtones(solo_raw, sr, role="melody", tol_ms=42.0),
            sr,
            role="melody",
        )
        if not cleaned:
            return []
        med = float(np.median([n.midi_note for n in cleaned]))
        name, clef, prog = _horn_voice_meta(fam, 0, 1, med)
        return [{
            "id": f"{stem_id_prefix}_1",
            "name": name,
            "role": "melody",
            "clef": clef,
            "midi_program": prog,
            "transcriber_mode": "monophonic",
            "median_midi": round(med, 1),
            "notes": cleaned,
        }]

    # Multi-horn section: clean weak +12 overtone ghosts inside >=3-note clusters, then pick n_voices (2 or 3)
    cleaned_clusters: list[list[NoteCandidate]] = []
    for cl in clusters:
        p_map = {n.midi_note: n for n in cl}
        kept_cl = []
        for n in cl:
            # Drop weak +12 harmonic ghost when fundamental is noticeably stronger in a dense cluster
            fund = p_map.get(n.midi_note - 12)
            if len(cl) >= 3 and fund is not None and n.confidence < fund.confidence - 0.10:
                continue
            kept_cl.append(n)
        kept_cl.sort(key=lambda x: (-x.confidence, -x.midi_note))
        kept_cl = sorted(kept_cl[:max_voices], key=lambda x: -x.midi_note)
        if kept_cl:
            cleaned_clusters.append(kept_cl)

    n_3plus = sum(1 for cl in cleaned_clusters if len(cl) >= 3)
    n_voices = min(max_voices, 3 if (max_voices >= 3 and n_3plus >= max(6, round(0.18 * len(cleaned_clusters)))) else 2)

    # Initialize running voice pitch centers from top-to-bottom quantiles of active pitches
    all_pitches = sorted(n.midi_note for cl in cleaned_clusters for n in cl)
    centers = [
        float(np.percentile(all_pitches, 100.0 * (n_voices - v - 0.5) / n_voices))
        for v in range(n_voices)
    ]
    voices_raw: list[list[NoteCandidate]] = [[] for _ in range(n_voices)]

    # Pre-identify contiguous solo monophonic runs (>= 3 consecutive single-note clusters where
    # no earlier multi-note cluster sustains into the run) so solo horn phrases stay continuously
    # on Voice 1 (Lead Horn) instead of ping-ponging across staves by pitch register.
    solo_run_mask = [False] * len(cleaned_clusters)
    ov_tol = round(0.055 * sr)
    idx_r = 0
    while idx_r < len(cleaned_clusters):
        if len(cleaned_clusters[idx_r]) != 1:
            idx_r += 1
            continue
        end_r = idx_r
        while end_r < len(cleaned_clusters) and len(cleaned_clusters[end_r]) == 1:
            end_r += 1
        if end_r - idx_r >= 3:
            # Verify no prior multi-note cluster sustains meaningfully into the start of this solo run
            run_start_f = cleaned_clusters[idx_r][0].start_frame
            prior_multi_end = max(
                (n.end_frame for prev_cl in cleaned_clusters[:idx_r] if len(prev_cl) >= 2 for n in prev_cl),
                default=0,
            )
            if prior_multi_end <= run_start_f + ov_tol:
                for k_r in range(idx_r, end_r):
                    solo_run_mask[k_r] = True
        idx_r = end_r

    from itertools import combinations

    for cl_idx, cl in enumerate(cleaned_clusters):
        cl_use = sorted(cl[:n_voices], key=lambda x: -x.midi_note)
        k = len(cl_use)
        if k == 1 and solo_run_mask[cl_idx]:
            chosen_vs = (0,)
        elif k == n_voices:
            chosen_vs = tuple(range(n_voices))
        else:
            # Choose ordered subset of k voices minimizing pitch-continuity distance to running centers
            best_vs = tuple(range(k))
            best_cost = float("inf")
            for comb in combinations(range(n_voices), k):
                cost = sum(abs(cl_use[idx].midi_note - centers[v]) for idx, v in enumerate(comb))
                # Mild preference for upper voice on ties (lead line carries solo pickups)
                cost += 0.25 * sum(comb)
                if cost < best_cost:
                    best_cost = cost
                    best_vs = comb
            chosen_vs = best_vs
        for n, v in zip(cl_use, chosen_vs):
            voices_raw[v].append(
                NoteCandidate(
                    start_frame=n.start_frame,
                    end_frame=n.end_frame,
                    midi_note=n.midi_note,
                    velocity=n.velocity,
                    confidence=n.confidence,
                    cents=n.cents,
                    stem_id=f"{stem_id_prefix}_{v + 1}",
                    detector=n.detector,
                    uncertainty=list(n.uncertainty),
                )
            )
            centers[v] = 0.70 * centers[v] + 0.30 * float(n.midi_note)

    out_parts: list[dict[str, Any]] = []
    for v_idx, v_list in enumerate(voices_raw):
        cleaned = unwrap_monophonic_octaves_viterbi(
            _collapse_monophonic_overtones(v_list, sr, role="melody", tol_ms=42.0),
            sr,
            role="melody",
        )
        if not cleaned:
            continue
        med = float(np.median([n.midi_note for n in cleaned]))
        name, clef, prog = _horn_voice_meta(fam, v_idx, n_voices, med)
        out_parts.append({
            "id": f"{stem_id_prefix}_{v_idx + 1}",
            "name": name,
            "role": "melody" if v_idx == 0 else "harmony",
            "clef": clef,
            "midi_program": prog,
            "transcriber_mode": "monophonic",
            "median_midi": round(med, 1),
            "notes": cleaned,
        })
    return out_parts


def transcribe_audio_notes(
    *,
    audio_path: str | None = None,
    pcm: np.ndarray | None = None,
    sample_rate: int | None = None,
    mode: str = "auto",  # "auto" | "monophonic" | "monophonic_bleed_resilient" | "polyphonic" | "drums"
    backend: str = "deterministic",  # "deterministic" | "basic_pitch_onnx_cpu_v1" | "custom_subprocess_v1"
    start_frame: int = 0,
    end_frame: int | None = None,
    prompt_hint: str | None = None,
    stem_id: str = "part_1",
    min_midi: int | None = None,
    max_midi: int | None = None,
    tuning_cents: float | None = None,
    ml_config: dict | None = None,
) -> dict[str, Any]:
    """Transcribe notes from one audio file or PCM array using deterministic DSP or an explicit ML backend."""
    if pcm is not None:
        if sample_rate is None or sample_rate <= 0:
            raise PocketError("sample_rate is required when passing in-memory pcm")
        arr = np.asarray(pcm, dtype=np.float64)
        sr = int(sample_rate)
        stop = len(arr) if end_frame is None else end_frame
        if not (0 <= start_frame < stop <= len(arr)):
            raise PocketError("Invalid [start_frame, end_frame) bounds")
        seg = arr[start_frame:stop]
        source_meta = {"frames": len(arr), "sample_rate": sr, "start_frame": start_frame, "end_frame": stop}
    elif audio_path is not None:
        src = Path(audio_path).expanduser().resolve()
        asset = identify_audio(src)
        sr = asset["sample_rate"]
        stop = asset["frames"] if end_frame is None else end_frame
        if not (0 <= start_frame < stop <= asset["frames"]):
            raise PocketError("Invalid [start_frame, end_frame) bounds")
        seg, read_sr = sf.read(str(src), start=start_frame, stop=stop, dtype="float64", always_2d=True)
        if read_sr != sr or len(seg) == 0:
            raise PocketError("Decoded audio frame window mismatch")
        source_meta = {
            "path": str(src),
            "sha256": asset["sha256"],
            "frames": asset["frames"],
            "sample_rate": sr,
            "start_frame": start_frame,
            "end_frame": stop,
        }
    else:
        raise PocketError("Supply either audio_path or pcm")

    role_info = classify_stem_role(seg, sr, prompt_hint=prompt_hint)
    effective_mode = role_info["transcriber_mode"] if mode == "auto" else mode
    lo_m = role_info["min_midi"] if min_midi is None else int(min_midi)
    hi_m = role_info["max_midi"] if max_midi is None else int(max_midi)

    if backend == "basic_pitch_onnx_cpu_v1":
        if audio_path is None or not isinstance(ml_config, dict):
            raise PocketError(
                "basic_pitch_onnx_cpu_v1 requires audio_path and ml_config(declaration or executable_path+weights_path)"
            )
        bp_decl = _resolve_basic_pitch_declaration(ml_config)
        base_req = str(ml_config.get("request_id") or "chalk-bp")
        bp_mono_role: str | None = None
        if effective_mode != "polyphonic" and role_info["role"] == "bass":
            bp_mono_role = "bass"
        elif effective_mode in ("monophonic", "monophonic_bleed_resilient") and role_info["role"] == "melody":
            bp_mono_role = "melody"
        notes, diag = transcribe_with_basic_pitch_tiled(
            audio_path,
            declaration=bp_decl,
            store_root=ml_config.get("store_root"),
            request_id=f"{base_req[:42]}.{stem_id[:12]}",
            start_frame=start_frame,
            end_frame=stop,
            stem_id=stem_id,
            window_sec=float(ml_config.get("window_sec", 16.0)),
            overlap_sec=float(ml_config.get("overlap_sec", 2.0)),
            min_midi=lo_m,
            max_midi=hi_m,
            monophonic_role=bp_mono_role,
        )
    elif backend == "basic_pitch_onnx_full_v1":
        if audio_path is None or not isinstance(ml_config, dict):
            raise PocketError(
                "basic_pitch_onnx_full_v1 requires audio_path and ml_config(executable_path, weights_path)"
            )
        exe_p = ml_config.get("executable_path") or (ml_config.get("declaration") or {}).get("executable", {}).get("path")
        wt_p = ml_config.get("weights_path") or ml_config.get("checkpoint_path") or (ml_config.get("declaration") or {}).get("weights", {}).get("path")
        if not exe_p or not wt_p:
            raise PocketError("basic_pitch_onnx_full_v1 requires ml_config.executable_path and ml_config.weights_path")
        bp_runner = str(Path(__file__).with_name("chalk_bp_runner.py"))
        raw_bp_notes, diag = transcribe_with_custom_subprocess(
            audio_path,
            executable_path=str(exe_p),
            runner_path=bp_runner,
            checkpoint_path=str(wt_p),
            start_frame=start_frame,
            end_frame=stop,
            stem_id=stem_id,
            options=ml_config.get("options"),
            timeout_sec=int(ml_config.get("timeout_sec", 300)),
        )
        notes = [n for n in raw_bp_notes if lo_m <= n.midi_note <= hi_m]
        if effective_mode != "polyphonic" and role_info["role"] == "bass":
            notes = unwrap_monophonic_octaves_viterbi(
                _collapse_monophonic_overtones(notes, sr, role="bass", tol_ms=55.0), sr, role="bass"
            )
        elif effective_mode in ("monophonic", "monophonic_bleed_resilient") and role_info["role"] == "melody":
            notes = unwrap_monophonic_octaves_viterbi(
                _collapse_monophonic_overtones(notes, sr, role="melody", tol_ms=48.0), sr, role="melody"
            )
    elif backend == "custom_subprocess_v1":
        if audio_path is None or not isinstance(ml_config, dict):
            raise PocketError("custom_subprocess_v1 requires audio_path and ml_config(executable_path, runner_path)")
        notes, diag = transcribe_with_custom_subprocess(
            audio_path,
            executable_path=ml_config["executable_path"],
            runner_path=ml_config["runner_path"],
            checkpoint_path=ml_config.get("checkpoint_path"),
            start_frame=start_frame,
            end_frame=stop,
            stem_id=stem_id,
            options=ml_config.get("options"),
            timeout_sec=int(ml_config.get("timeout_sec", 300)),
        )
    elif backend == "deterministic":
        if effective_mode == "drums":
            notes, diag = transcribe_drums(seg, sr, stem_id=stem_id, frame_offset=start_frame)
        elif effective_mode == "monophonic":
            notes, diag = transcribe_monophonic(
                seg, sr, mode="yin_viterbi", min_midi=lo_m, max_midi=hi_m, stem_id=stem_id, frame_offset=start_frame, tuning_cents=tuning_cents
            )
        elif effective_mode == "monophonic_bleed_resilient":
            notes, diag = transcribe_monophonic(
                seg, sr, mode="vqt_viterbi", min_midi=lo_m, max_midi=hi_m, stem_id=stem_id, frame_offset=start_frame, tuning_cents=tuning_cents
            )
        elif effective_mode == "polyphonic":
            notes, diag = transcribe_polyphonic(
                seg, sr, min_midi=lo_m, max_midi=hi_m, stem_id=stem_id, frame_offset=start_frame, tuning_cents=tuning_cents
            )
        else:
            raise PocketError(f"Unsupported transcription mode {effective_mode!r}")
    else:
        raise PocketError(f"Unsupported transcription backend {backend!r}")

    # Refine unlabeled pitched stem role using detected notes (monophonic melody vs polyphonic keys!)
    if prompt_hint is None and role_info["role"] == "pitched" and notes:
        role_info = classify_stem_role(seg, sr, prompt_hint=None, detected_notes=notes)

    return {
        "schema": "pocket.chalk-notes/v1",
        "stem_id": stem_id,
        "backend": backend,
        "mode": effective_mode,
        "source": source_meta,
        "role": role_info,
        "diagnostics": diag,
        "notes": [n.to_dict() for n in notes],
        "note_count": len(notes),
    }
