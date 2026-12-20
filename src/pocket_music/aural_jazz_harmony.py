# SPDX-License-Identifier: AGPL-3.0-only
"""Anti-aliased multi-rate Brown-Puckette CQT/VQT split-register chroma and extended jazz chord DSP.

Producer: pocket.harmony.jazz-chords/v1
Pure NumPy/SciPy, deterministic, zero new dependencies.
"""
from __future__ import annotations

import functools
import json
import math
from fractions import Fraction

import numpy as np
import soundfile as sf
from scipy import sparse
from scipy.ndimage import median_filter
from scipy.signal import resample_poly

from .errors import PocketError
from .harmony_model import pitch_class_to_spelling, validate_key_context, validate_structured_chord

PRODUCER_BASE = "pocket.harmony.jazz-chords/v1"
PITCH_NAMES = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")

_F_MIN = 36.70809598967594  # D1 (MIDI 26)
_BINS_PER_OCT = 24          # 50-cent (half-semitone) resolution
_N_OCTAVES = 6.2            # up to ~2700 Hz (> E7)
_N_BINS = int(round(_N_OCTAVES * _BINS_PER_OCT))
_VQT_GAMMA = 0.75           # Small VQT offset preserving semitone selectivity down to D1/Eb1 (2.18 Hz spacing)
_HOP = 512                  # ~42.7 ms at 12000 Hz
_RMS_FLOOR_DB = -55.0
_FLATNESS_MAX = 0.65
_MIN_SCORE = 0.52

# Smooth register crossover across C3..F3 [130.81, 174.61) Hz eliminates the former [130.8, 164.8) Hz dead zone:
# Bass fundamentals: [36.7, 174.6) Hz (D1..F3); Upper harmony: [130.8, 2637) Hz (C3..E7).
_CROSSOVER_LO_HZ = 130.8127826502993  # C3 (MIDI 48)
_CROSSOVER_HI_HZ = 174.61411571650194  # F3 (MIDI 53)
_BASS_HI_HZ = _CROSSOVER_HI_HZ
_UPPER_LO_HZ = _CROSSOVER_LO_HZ
_UPPER_HI_HZ = 2637.02045530296
_HARMONIC_WEIGHTS = (1.0, 0.7, 0.4, 0.2)

# 11 fixed templates (12th is 7alt scored with dynamic top-2 altered projection + P5/9 discount)
_BASE_TEMPLATES: dict[str, tuple[tuple[int, float], ...]] = {
    "maj": ((0, 1.0), (4, 0.85), (7, 0.90)),
    "min": ((0, 1.0), (3, 0.85), (7, 0.90)),
    "maj7": ((0, 1.0), (4, 0.90), (7, 0.70), (11, 0.85)),
    "m7": ((0, 1.0), (3, 0.90), (7, 0.70), (10, 0.85)),
    "7": ((0, 1.0), (4, 0.95), (7, 0.60), (10, 0.95)),
    "m7b5": ((0, 1.0), (3, 0.90), (6, 0.90), (10, 0.85)),
    "dim7": ((0, 1.0), (3, 0.90), (6, 0.90), (9, 0.90)),
    "m_maj7": ((0, 1.0), (3, 0.90), (7, 0.70), (11, 0.90)),
    "6": ((0, 1.0), (4, 0.85), (7, 0.75), (9, 0.80)),
    "m6": ((0, 1.0), (3, 0.90), (7, 0.75), (9, 0.85)),
    "7sus4": ((0, 1.0), (5, 0.90), (7, 0.70), (10, 0.90)),
}


def _build_unit_templates() -> list[tuple[int, str, np.ndarray, np.ndarray | None, frozenset[int]]]:
    bank: list[tuple[int, str, np.ndarray, np.ndarray | None, frozenset[int]]] = []
    for root in range(12):
        for quality, pairs in _BASE_TEMPLATES.items():
            vec = np.zeros(12, dtype=np.float64)
            rl_vec = np.zeros(12, dtype=np.float64)
            pcs = set()
            for iv, w in pairs:
                pc = (root + iv) % 12
                vec[pc] = w
                if iv != 0:
                    rl_vec[pc] = w
                pcs.add(pc)
            vec /= float(np.linalg.norm(vec))
            # 4-note seventh/sixth qualities commonly omit the root from upper voicings when bass supplies root.
            rl_unit: np.ndarray | None = None
            if len(pairs) >= 4 and float(np.linalg.norm(rl_vec)) > 1e-12:
                rl_unit = rl_vec / float(np.linalg.norm(rl_vec))
            bank.append((root, quality, vec, rl_unit, frozenset(pcs)))
    return bank


_TEMPLATE_BANK = _build_unit_templates()


@functools.lru_cache(maxsize=8)
def _cqt_kernel(ds_sr: float, n_fft: int, f_min: float = _F_MIN, bpo: int = _BINS_PER_OCT, n_bins: int = _N_BINS, gamma: float = _VQT_GAMMA):
    """Build and cache a Brown-Puckette sparse FFT-domain VQT/CQT kernel (CSR matrix)."""
    q_factor = 1.0 / (2.0 ** (1.0 / bpo) - 1.0)
    freqs = f_min * (2.0 ** (np.arange(n_bins, dtype=np.float64) / bpo))
    rows_idx: list[int] = []
    cols_idx: list[int] = []
    vals: list[complex] = []

    half_n = n_fft // 2 + 1
    for k, fk in enumerate(freqs):
        if fk >= 0.48 * ds_sr:
            continue
        bw = fk / q_factor + gamma
        win_len = int(round(ds_sr / bw))
        win_len = max(16, min(n_fft, win_len))
        # Center the atom inside n_fft
        atom = np.zeros(n_fft, dtype=np.complex128)
        start = (n_fft - win_len) // 2
        n_idx = np.arange(win_len, dtype=np.float64) - 0.5 * win_len
        window = np.hanning(win_len)
        window /= max(float(np.sum(window)), 1e-12)
        atom[start : start + win_len] = window * np.exp(1j * 2.0 * np.pi * fk * n_idx / ds_sr)
        spec_k = np.fft.fft(atom) / float(n_fft)
        # Keep only positive-frequency bins (real input rfft symmetry) above threshold
        pos = spec_k[:half_n].conj()
        peak = float(np.max(np.abs(pos)))
        if peak <= 0.0:
            continue
        keep = np.where(np.abs(pos) >= 0.005 * peak)[0]
        rows_idx.extend([k] * len(keep))
        cols_idx.extend(keep.tolist())
        vals.extend(pos[keep].tolist())

    mat = sparse.csr_matrix(
        (np.asarray(vals, dtype=np.complex128), (np.asarray(rows_idx, dtype=np.int32), np.asarray(cols_idx, dtype=np.int32))),
        shape=(n_bins, half_n),
    )
    return mat, freqs


def _decimate_anti_aliased(mono: np.ndarray, rate: int) -> tuple[np.ndarray, float]:
    """Anti-aliased polyphase decimation toward ~12000 Hz (never unfiltered stride)."""
    if rate <= 12500:
        return mono.astype(np.float64, copy=False), float(rate)
    target = 11025 if rate % 11025 == 0 else 12000
    ratio = Fraction(target, rate).limit_denominator(64)
    ds = resample_poly(mono, ratio.numerator, ratio.denominator).astype(np.float64, copy=False)
    return ds, float(rate) * float(ratio)


def _compute_cqt_spectrogram(mono: np.ndarray, rate: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """Return (times_sec, cqt_mag[n_bins, n_frames], freqs_hz, ds_sr)."""
    ds, ds_sr = _decimate_anti_aliased(mono, rate)
    n_fft = 8192
    if len(ds) < 64:
        return np.zeros(0), np.zeros((_N_BINS, 0)), np.zeros(_N_BINS), ds_sr
    # Pad edges symmetrically so short slices still evaluate cleanly
    pad = n_fft // 2
    padded = np.pad(ds, (pad, pad), mode="constant")
    starts = np.arange(0, len(ds), _HOP, dtype=np.int64)
    if len(starts) == 0:
        starts = np.array([0], dtype=np.int64)
    times = starts / ds_sr

    kernel, freqs = _cqt_kernel(ds_sr, n_fft)
    n_frames = len(starts)
    frames_mat = np.empty((n_frames, n_fft), dtype=np.float64)
    for j, s0 in enumerate(starts):
        frames_mat[j] = padded[s0 : s0 + n_fft]
    rfft_mat = np.fft.rfft(frames_mat, axis=1)  # (n_frames, half_n)
    cqt_complex = kernel.dot(rfft_mat.T)        # (n_bins, n_frames)
    cqt_mag = np.abs(cqt_complex)
    return times, cqt_mag, freqs, ds_sr


def _estimate_tuning_cents(cqt_mag: np.ndarray, freqs: np.ndarray) -> float:
    """Estimate global tuning offset in [-50, +50] cents using sub-semitone bin energy in E3..E7."""
    upper_mask = (freqs >= _UPPER_LO_HZ) & (freqs <= _UPPER_HI_HZ)
    if not np.any(upper_mask) or cqt_mag.shape[1] == 0:
        return 0.0
    mean_spec = np.mean(cqt_mag, axis=1)
    # Bins are spaced by 50 cents starting at D1 (exact MIDI 26 -> even indices are 0 cents, odd are +50 cents).
    # Measure circular mean phase over the 2-bin-per-semitone cycle.
    idx = np.where(upper_mask)[0]
    energies = mean_spec[idx]
    total = float(np.sum(energies))
    if total <= 1e-12:
        return 0.0
    angles = (idx % 2) * np.pi
    # Also compute weighted offset relative to nearest integer semitone via parabolic peaks on local maxima
    peaks = []
    for k in idx:
        if 0 < k < len(mean_spec) - 1 and mean_spec[k] > mean_spec[k - 1] and mean_spec[k] >= mean_spec[k + 1]:
            denom = mean_spec[k - 1] - 2.0 * mean_spec[k] + mean_spec[k + 1]
            delta = 0.5 * (mean_spec[k - 1] - mean_spec[k + 1]) / denom if abs(denom) > 1e-15 else 0.0
            delta = float(np.clip(delta, -0.5, 0.5))
            # k + delta in half-semitones; fractional semitone offset in [-0.5, 0.5]
            semi_pos = 0.5 * (k + delta)
            semi_err = semi_pos - round(semi_pos)
            peaks.append((semi_err * 100.0, float(mean_spec[k])))
    if not peaks:
        return 0.0
    w_sum = sum(w for _, w in peaks)
    if w_sum <= 1e-12:
        return 0.0
    est = sum(c * w for c, w in peaks) / w_sum
    return round(float(np.clip(est, -50.0, 50.0)), 2)


def _peel_cqt_harmonics(spec_bins: np.ndarray, *, bpo: int = _BINS_PER_OCT) -> np.ndarray:
    """Peel h=2..5 harmonic overtones low-to-high on a 1D CQT slice so 3f/5f partials do not inject phantom fifths/thirds."""
    clean = np.asarray(spec_bins, dtype=np.float64).copy()
    n_bins = len(clean)
    if n_bins < bpo + 4:
        return clean
    max_mag = float(np.max(clean))
    if max_mag <= 1e-12:
        return clean
    h_specs = (
        (bpo, 0.50),
        (int(round(bpo * math.log2(3.0))), 0.30),
        (2 * bpo, 0.16),
        (int(round(bpo * math.log2(5.0))), 0.08),
    )
    lobe_offs = np.arange(-2, 3, dtype=np.int32)
    lobe_shape = np.exp(-0.5 * (lobe_offs.astype(np.float64) / 0.88) ** 2)
    floor = 0.05 * max_mag
    for k in range(1, n_bins - bpo):
        e0 = float(clean[k])
        if e0 < floor or e0 < float(clean[k - 1]) or e0 < float(clean[k + 1]):
            continue
        for off, ratio in h_specs:
            kh = k + off
            if kh >= n_bins:
                break
            local_pk = float(np.max(clean[max(0, kh - 1) : min(n_bins, kh + 2)]))
            sub_amp = min(local_pk, ratio * e0)
            if sub_amp <= 0.0:
                continue
            for d_i, w_l in zip(lobe_offs, lobe_shape):
                idx = int(kh + d_i)
                if 0 <= idx < n_bins:
                    clean[idx] = max(0.0, clean[idx] - sub_amp * float(w_l))
    return clean


def _fold_cqt_to_chroma(
    spec_bins: np.ndarray,
    freqs: np.ndarray,
    lo_hz: float,
    hi_hz: float,
    tuning_cents: float,
    *,
    crossover_taper: str | None = None,
) -> np.ndarray:
    """Fold CQT bins in [lo_hz, hi_hz) into 12-bin pitch-class chroma (C..B) using tuning-adjusted MIDI."""
    mask = (freqs >= lo_hz) & (freqs < hi_hz)
    chroma = np.zeros(12, dtype=np.float64)
    if not np.any(mask):
        return chroma
    f_sel = freqs[mask]
    mags = spec_bins[mask].astype(np.float64, copy=True)
    if crossover_taper == "upper":
        in_x = (f_sel >= _CROSSOVER_LO_HZ) & (f_sel < _CROSSOVER_HI_HZ)
        if np.any(in_x):
            frac = (f_sel[in_x] - _CROSSOVER_LO_HZ) / (_CROSSOVER_HI_HZ - _CROSSOVER_LO_HZ)
            mags[in_x] *= 0.5 * (1.0 - np.cos(np.pi * np.clip(frac, 0.0, 1.0)))
    elif crossover_taper == "bass":
        in_x = (f_sel >= _CROSSOVER_LO_HZ) & (f_sel < _CROSSOVER_HI_HZ)
        if np.any(in_x):
            frac = (f_sel[in_x] - _CROSSOVER_LO_HZ) / (_CROSSOVER_HI_HZ - _CROSSOVER_LO_HZ)
            mags[in_x] *= 0.5 * (1.0 + np.cos(np.pi * np.clip(frac, 0.0, 1.0)))
    midi_f = 69.0 + 12.0 * np.log2(f_sel / 440.0) - (tuning_cents / 100.0)
    nearest = np.rint(midi_f).astype(int)
    dist = np.abs(midi_f - nearest)
    weights = np.exp(-0.5 * (dist / 0.25) ** 2)
    pcs = nearest % 12
    for pc in range(12):
        sel = pcs == pc
        if np.any(sel):
            w_sum = float(np.sum(weights[sel]))
            if w_sum > 1e-12:
                chroma[pc] = float(np.sum(mags[sel] * weights[sel]) / w_sum)
    return chroma


def _bass_harmonic_salience(mean_spec: np.ndarray, freqs: np.ndarray, tuning_cents: float) -> tuple[np.ndarray, bool]:
    """Compute h=1..4 harmonic-salience weighted bass pitch-class distribution for D1..F3 fundamentals.

    Returns (salience_l1_12, weak_fundamental_risk).
    """
    bass_idx = np.where((freqs >= _F_MIN * 0.98) & (freqs < _BASS_HI_HZ))[0]
    sal_pc = np.zeros(12, dtype=np.float64)
    h1_total = 0.0
    h3_total = 0.0
    n_bins = len(mean_spec)
    if len(bass_idx) == 0:
        return sal_pc, False
    core_bass_idx = np.where((freqs >= _F_MIN * 0.98) & (freqs < _CROSSOVER_LO_HZ))[0]
    max_bass_h1 = float(np.max(mean_spec[bass_idx]))
    has_deep_bass = bool(len(core_bass_idx) and float(np.max(mean_spec[core_bass_idx])) >= 0.45 * max_bass_h1)
    # Compute bin-level harmonic salience first, then fold local peaks only so mainlobe skirts don't smear adjacent semitones.
    sal_bins = np.zeros(len(bass_idx), dtype=np.float64)
    for pos, k in enumerate(bass_idx):
        val_h1 = float(mean_spec[k])
        h1_total += val_h1
        if val_h1 < 0.20 * max_bass_h1:
            sal_bins[pos] = 0.0
            continue
        score = 0.0
        for h_idx, w in enumerate(_HARMONIC_WEIGHTS, start=1):
            kh = k + int(round(_BINS_PER_OCT * math.log2(h_idx)))
            if 0 <= kh < n_bins:
                val = float(mean_spec[kh])
                score += w * val
                if h_idx == 3:
                    h3_total += val
        sal_bins[pos] = score
    for pos, k in enumerate(bass_idx):
        sc = float(sal_bins[pos])
        if sc <= 0.0:
            continue
        left = float(sal_bins[pos - 1]) if pos > 0 else 0.0
        right = float(sal_bins[pos + 1]) if pos + 1 < len(sal_bins) else 0.0
        if sc < left or sc < right:
            continue
        fk = float(freqs[k])
        if fk >= _CROSSOVER_LO_HZ:
            frac = min(1.0, max(0.0, (fk - _CROSSOVER_LO_HZ) / (_CROSSOVER_HI_HZ - _CROSSOVER_LO_HZ)))
            taper = 0.5 * (1.0 + math.cos(math.pi * frac))
            # When a real D1..B2 bass fundamental is already present, suppress C3..F3 overtone/tenor takeover.
            if has_deep_bass:
                taper *= 0.35
            sc *= taper
            if sc <= 0.0:
                continue
        midi_f = 69.0 + 12.0 * np.log2(fk / 440.0) - (tuning_cents / 100.0)
        nearest = int(round(midi_f))
        pc = nearest % 12
        if sc > sal_pc[pc]:
            sal_pc[pc] = sc
    s = float(np.sum(sal_pc))
    if s > 1e-12:
        sal_pc /= s
    weak_fund = bool(h3_total > 1.8 * max(h1_total, 1e-9))
    return sal_pc, weak_fund


def _score_jazz_chords(
    upper_chroma: np.ndarray,
    bass_salience: np.ndarray,
    bass_salient: bool,
    key_context: dict | None,
) -> list[dict]:
    """Score 144 jazz chord templates (12 roots x 12 qualities) with cardinality-fair L2 cosine + bass/rootless salience."""
    u_norm = float(np.linalg.norm(upper_chroma))
    if u_norm <= 1e-12:
        return []
    u = upper_chroma / u_norm
    bass_top_pc = int(np.argmax(bass_salience)) if bass_salient else -1
    bass_top_mass = float(bass_salience[bass_top_pc]) if bass_salient else 0.0

    scored: list[dict] = []
    # 11 fixed templates (supporting both rooted and root-in-bass/rootless upper structures)
    for root, quality, t_unit, t_rl_unit, core_pcs in _TEMPLATE_BANK:
        cos_rooted = float(np.dot(u, t_unit))
        bass_root_mass = float(bass_salience[root]) if bass_salient else 0.0
        cos_upper = cos_rooted
        if bass_salient and bass_root_mass >= 0.38 and t_rl_unit is not None:
            cos_rl = float(np.dot(u, t_rl_unit))
            cos_upper = max(cos_rooted, 0.98 * cos_rl)
        total = (0.78 * cos_upper + 0.22 * bass_root_mass) if bass_salient else cos_upper
        slash_pc = None
        if bass_salient and bass_top_mass >= 0.40 and bass_top_pc != root:
            slash_pc = bass_top_pc
            # Reward genuine pedal/slash chords without letting upper subsets hijack a clear bass-rooted 7th chord
            slash_bonus = 0.14 if bass_top_pc in core_pcs else 0.16
            total = max(total, 0.78 * cos_rooted + slash_bonus * bass_top_mass)
        # Detect prominent upper tensions outside core_pcs
        tensions_pc = [
            int((root + iv) % 12)
            for iv in (1, 2, 3, 6, 8, 9)
            if (root + iv) % 12 not in core_pcs and u[(root + iv) % 12] >= 0.30
        ]
        scored.append(
            {
                "root": root,
                "quality": quality,
                "score": round(total, 4),
                "cos_upper": round(cos_upper, 4),
                "bass_root_mass": round(bass_root_mass, 4),
                "slash_bass_pc": slash_pc,
                "detected_tension_pcs": sorted(set(tensions_pc)),
            }
        )

    # 12th quality: 7alt = core shell [0, 4, 10] + top-2 active altered tones in {1, 3, 6, 8} - 0.12*(u[r+7]+u[r+2])
    for root in range(12):
        alt_ivs = (1, 3, 6, 8)
        alt_ranked = sorted(alt_ivs, key=lambda iv: -u[(root + iv) % 12])[:2]
        t_vec = np.zeros(12, dtype=np.float64)
        rl_vec = np.zeros(12, dtype=np.float64)
        for iv, w in ((0, 0.90), (4, 1.0), (10, 1.0)):
            t_vec[(root + iv) % 12] = w
            if iv != 0:
                rl_vec[(root + iv) % 12] = w
        for iv in alt_ranked:
            t_vec[(root + iv) % 12] = 0.70
            rl_vec[(root + iv) % 12] = 0.70
        t_unit = t_vec / float(np.linalg.norm(t_vec))
        rl_unit = rl_vec / float(np.linalg.norm(rl_vec))
        bass_root_mass = float(bass_salience[root]) if bass_salient else 0.0
        raw_cos = float(np.dot(u, t_unit))
        if bass_salient and bass_root_mass >= 0.38:
            raw_cos = max(raw_cos, 0.98 * float(np.dot(u, rl_unit)))
        nat_penalty = 0.12 * float(u[(root + 7) % 12] + u[(root + 2) % 12])
        cos_upper = max(0.0, raw_cos - nat_penalty)
        total = (0.78 * cos_upper + 0.22 * bass_root_mass) if bass_salient else cos_upper
        slash_pc = bass_top_pc if (bass_salient and bass_top_mass >= 0.40 and bass_top_pc != root) else None
        scored.append(
            {
                "root": root,
                "quality": "7alt",
                "score": round(total, 4),
                "cos_upper": round(cos_upper, 4),
                "bass_root_mass": round(bass_root_mass, 4),
                "slash_bass_pc": slash_pc,
                "detected_tension_pcs": sorted((root + iv) % 12 for iv in alt_ranked if u[(root + iv) % 12] >= 0.22),
            }
        )

    scored.sort(key=lambda item: (-item["score"], -item["bass_root_mass"], item["root"], item["quality"]))
    out: list[dict] = []
    for item in scored[:3]:
        root_sp = pitch_class_to_spelling(item["root"], key_context=key_context)
        bass_sp = pitch_class_to_spelling(item["slash_bass_pc"], key_context=key_context) if item["slash_bass_pc"] is not None else None
        if bass_sp == root_sp:
            bass_sp = None
        chord_obj = validate_structured_chord(
            {
                "kind": "chord",
                "root": root_sp,
                "quality": item["quality"],
                "bass": bass_sp,
            }
        )
        out.append(
            {
                "chord": chord_obj,
                "label": chord_obj["symbol"],
                "score": item["score"],
                "cos_upper": item["cos_upper"],
                "bass_root_mass": item["bass_root_mass"],
                "slash_bass_detected": bass_sp is not None,
                "detected_tension_pcs": item["detected_tension_pcs"],
            }
        )
    return out


def _resolve_slices(start: int, end: int, rate: int, beat_grid: dict | None, db=None) -> tuple[list[tuple[int, int]], str]:
    if beat_grid is None:
        win_frames = max(1, int(round(1.0 * rate)))
        return [(lo, min(end, lo + win_frames)) for lo in range(start, end, win_frames)], "fixed_window"

    if not isinstance(beat_grid, dict):
        raise PocketError("beat_grid must be an object", code="invalid_arguments")
    mode = beat_grid.get("mode", "fixed_window")
    if mode == "fixed_window":
        w_sec = beat_grid.get("window_sec", 1.0)
        if isinstance(w_sec, bool) or not isinstance(w_sec, (int, float)) or not (0.25 <= float(w_sec) <= 4.0):
            raise PocketError("beat_grid.window_sec must lie in [0.25, 4.0]", code="invalid_arguments")
        win_frames = max(1, int(round(float(w_sec) * rate)))
        return [(lo, min(end, lo + win_frames)) for lo in range(start, end, win_frames)], "fixed_window"
    if mode == "beat_grid_frames":
        frames = beat_grid.get("frames")
        step = beat_grid.get("beats_per_slice", 1)
        if (
            not isinstance(frames, list)
            or len(frames) < 2
            or any(isinstance(f, bool) or not isinstance(f, int) for f in frames)
            or any(b <= a for a, b in zip(frames, frames[1:]))
        ):
            raise PocketError("beat_grid.frames requires >= 2 strictly increasing integer frames", code="invalid_arguments")
        if isinstance(step, bool) or not isinstance(step, int) or not (1 <= step <= 16):
            raise PocketError("beat_grid.beats_per_slice must be an integer in [1, 16]", code="invalid_arguments")
        selected = frames[::step]
        if selected[-1] != frames[-1]:
            selected.append(frames[-1])
        slices = []
        for a, b in zip(selected, selected[1:]):
            lo, hi = max(start, a), min(end, b)
            if lo < hi:
                slices.append((lo, hi))
        if not slices:
            raise PocketError("beat_grid_frames produced no slices inside [start_frame, end_frame)", code="invalid_arguments")
        return slices, "beat_grid_frames"
    if mode == "from_edition_layer":
        if db is None:
            raise PocketError("from_edition_layer requires an open parent AURAL edition", code="invalid_arguments")
        layer = beat_grid.get("layer", "structure.phrase")
        producer = beat_grid.get("producer")
        if producer is not None:
            rows = db.execute(
                "SELECT start_frame, end_frame FROM records WHERE layer=? AND producer=? AND start_frame<? AND end_frame>? ORDER BY start_frame",
                (layer, producer, end, start),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT start_frame, end_frame FROM records WHERE layer=? AND basis='authored' AND start_frame<? AND end_frame>? ORDER BY start_frame",
                (layer, end, start),
            ).fetchall()
        if not rows:
            raise PocketError(
                f"No matching boundaries found in edition layer {layer!r} for from_edition_layer slicing",
                code="invalid_arguments",
            )
        slices = [(max(start, int(r[0])), min(end, int(r[1]))) for r in rows if max(start, int(r[0])) < min(end, int(r[1]))]
        return slices, "from_edition_layer"
    raise PocketError("beat_grid.mode must be 'fixed_window', 'beat_grid_frames', or 'from_edition_layer'", code="invalid_arguments")


def analyze_jazz_harmony(
    audio_path,
    rate: int,
    start: int,
    end: int,
    writer,
    scope: str = "master",
    origin: int = 0,
    *,
    beat_grid: dict | None = None,
    key_context: dict | None = None,
    parent_db=None,
    evidence_ref: dict | None = None,
) -> dict:
    """Analyze split-register CQT/VQT chroma and extended jazz chord hypotheses into an AURAL writer."""
    kc = validate_key_context(key_context) if key_context is not None else None
    producer = f"{PRODUCER_BASE}/{scope}"

    with sf.SoundFile(audio_path) as src:
        if src.samplerate != rate or not (0 <= start < end <= len(src)):
            raise PocketError("Jazz harmony analysis requires matching sample rate and valid interval", code="invalid_arguments")
        src.seek(start)
        pcm = src.read(end - start, dtype="float64", always_2d=True)
    if len(pcm) != end - start or not np.isfinite(pcm).all():
        raise PocketError("Jazz harmony analysis requires complete finite audio samples", code="invalid_arguments")

    mono = np.mean(pcm, axis=1)
    times, cqt_mag, freqs, ds_sr = _compute_cqt_spectrogram(mono, rate)
    tuning_cents = _estimate_tuning_cents(cqt_mag, freqs)

    # Apply light 5-frame (~213 ms) HPSS horizontal median filter on upper-register bins ONLY
    upper_mask = (freqs >= _UPPER_LO_HZ) & (freqs < _UPPER_HI_HZ)
    upper_cqt = cqt_mag.copy()
    if upper_cqt.shape[1] >= 5 and np.any(upper_mask):
        upper_cqt[upper_mask] = median_filter(upper_cqt[upper_mask], size=(1, 5))

    slices, grid_mode = _resolve_slices(start, end, rate, beat_grid, db=parent_db)

    chroma_count = 0
    chord_count = 0
    abstained_count = 0
    slice_records: list[dict] = []

    for sl_idx, (lo, hi) in enumerate(slices):
        rel_t0 = (lo - start) / float(rate)
        rel_t1 = (hi - start) / float(rate)
        dur_sec = rel_t1 - rel_t0
        seg = mono[lo - start : hi - start]
        rms = float(np.sqrt(np.mean(seg * seg))) if len(seg) else 0.0
        rms_db = round(20.0 * math.log10(max(rms, 1e-12)), 2)

        f_mask = (times >= rel_t0) & (times < rel_t1)
        if not np.any(f_mask):
            # Nearest frame fallback for very short slice
            nearest_f = int(np.argmin(np.abs(times - 0.5 * (rel_t0 + rel_t1)))) if len(times) else -1
            if nearest_f < 0:
                abstained_count += 1
                continue
            raw_slice_spec = cqt_mag[:, nearest_f]
            upper_slice_spec = upper_cqt[:, nearest_f]
        else:
            raw_slice_spec = np.mean(cqt_mag[:, f_mask], axis=1)
            upper_slice_spec = np.mean(upper_cqt[:, f_mask], axis=1)

        # Spectral flatness over upper CQT magnitudes
        u_mags = upper_slice_spec[upper_mask]
        if len(u_mags) and float(np.mean(u_mags)) > 1e-12:
            flatness = float(np.exp(np.mean(np.log(np.maximum(u_mags, 1e-12)))) / float(np.mean(u_mags)))
        else:
            flatness = 1.0

        # Raw bass chroma (measurement) + harmonic salience bass distribution (for chord hypothesis)
        bass_chroma_raw = _fold_cqt_to_chroma(
            raw_slice_spec, freqs, _F_MIN * 0.98, _BASS_HI_HZ, tuning_cents, crossover_taper="bass"
        )
        b_norm = float(np.linalg.norm(bass_chroma_raw))
        bass_chroma_unit = (bass_chroma_raw / b_norm) if b_norm > 1e-12 else bass_chroma_raw

        bass_sal, weak_fund = _bass_harmonic_salience(raw_slice_spec, freqs, tuning_cents)
        bass_mask = freqs < _BASS_HI_HZ
        if np.any(bass_mask):
            f_b = freqs[bass_mask]
            b_mags = raw_slice_spec[bass_mask].astype(np.float64, copy=True)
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
        bass_db = round(20.0 * math.log10(max(bass_energy, 1e-12)), 2)
        bass_salient = bool(
            bass_db >= _RMS_FLOOR_DB
            and float(np.sum(bass_sal)) > 0.5
            and max_bass_mag >= 0.08 * max_upper_mag
        )

        # Preserve raw unpeeled upper chroma alongside harmonic-peeled upper chroma (for chord hypotheses)
        u_unpeeled = _fold_cqt_to_chroma(
            upper_slice_spec, freqs, _UPPER_LO_HZ, _UPPER_HI_HZ, tuning_cents, crossover_taper="upper"
        )
        u_unp_norm = float(np.linalg.norm(u_unpeeled))
        raw_upper_chroma_unit = (u_unpeeled / u_unp_norm) if u_unp_norm > 1e-12 else u_unpeeled

        # Peel h=2..5 overtones across full-band spectrum (removing bass 3f/5f & mid-voice 3f ghosts) before folding
        full_for_peel = raw_slice_spec.copy()
        full_for_peel[upper_mask] = upper_slice_spec[upper_mask]
        peeled_spec = _peel_cqt_harmonics(full_for_peel)
        u_raw = _fold_cqt_to_chroma(
            peeled_spec, freqs, _UPPER_LO_HZ, _UPPER_HI_HZ, tuning_cents, crossover_taper="upper"
        )
        u_ref = max(float(np.max(u_raw)), 1e-9)
        u_log = np.log1p(12.0 * u_raw / u_ref)
        u_log = np.maximum(0.0, u_log - float(np.min(u_log)))
        u_norm = float(np.linalg.norm(u_log))
        upper_chroma_unit = (u_log / u_norm) if u_norm > 1e-12 else u_log

        sub_82_energy = float(np.mean(raw_slice_spec[freqs < 82.41])) if np.any(freqs < 82.41) else 0.0
        low_unc = {
            "short_slice_sub_82hz": bool(dur_sec < 0.70 and sub_82_energy > 1e-4),
            "weak_fundamental_risk": weak_fund,
        }

        m_lo, m_hi = origin + lo, origin + hi
        chroma_payload = {
            "pitch_class_order": list(PITCH_NAMES),
            "bass_chroma": [round(float(x), 6) for x in bass_chroma_unit],
            "upper_chroma": [round(float(x), 6) for x in upper_chroma_unit],
            "raw_upper_chroma": [round(float(x), 6) for x in raw_upper_chroma_unit],
            "bass_salient": bass_salient,
            "bass_rms_dbfs": bass_db,
            "upper_rms_dbfs": rms_db,
            "spectral_flatness": round(flatness, 4),
            "tuning_offset_cents": tuning_cents,
            "low_register_uncertainty": low_unc,
            "grid_mode": grid_mode,
            "scope": scope,
            **(evidence_ref or {}),
        }
        writer.record("harmony.chroma", producer, "measurement", m_lo, m_hi, chroma_payload)
        chroma_count += 1

        if rms_db < _RMS_FLOOR_DB or flatness > _FLATNESS_MAX:
            abstained_count += 1
            slice_records.append({"slice_index": sl_idx, "status": "abstained", "reason": "silence_or_unpitched"})
            continue

        candidates = _score_jazz_chords(upper_chroma_unit, bass_sal, bass_salient, kc)
        if not candidates or candidates[0]["score"] < _MIN_SCORE:
            abstained_count += 1
            slice_records.append({"slice_index": sl_idx, "status": "abstained", "reason": "low_template_score"})
            continue

        top = candidates[0]
        margin = round(top["score"] - candidates[1]["score"], 4) if len(candidates) > 1 else top["score"]
        chord_payload = {
            "label": top["label"],
            "chord": top["chord"],
            "candidates": candidates,
            "margin": margin,
            "ambiguous": bool(margin < 0.05),
            "bass_salient": bass_salient,
            "low_register_uncertainty": low_unc,
            "grid_mode": grid_mode,
            "scope": scope,
            "automatic_edit_authorized": False,
            **(evidence_ref or {}),
        }
        writer.record("harmony.chord", producer, "hypothesis", m_lo, m_hi, chord_payload)
        chord_count += 1
        slice_records.append({"slice_index": sl_idx, "status": "hypothesis", "label": top["label"], "score": top["score"]})

    writer._layer("harmony.chroma")
    writer._layer("harmony.chord")
    if slices:
        cov_lo = origin + slices[0][0]
        cov_hi = origin + slices[-1][1]
        writer.cover("harmony.chroma", producer, cov_lo, cov_hi)
        writer.cover("harmony.chord", producer, cov_lo, cov_hi)

    return {
        "method": PRODUCER_BASE,
        "scope": scope,
        "grid_mode": grid_mode,
        "tuning_offset_cents": tuning_cents,
        "counts": {
            "harmony.chroma": chroma_count,
            "harmony.chord": chord_count,
            "abstained_slices": abstained_count,
        },
        "dsp_parameters": {
            "decimated_sample_rate_hz": ds_sr,
            "f_min_hz": _F_MIN,
            "bins_per_octave": _BINS_PER_OCT,
            "vqt_gamma_hz": _VQT_GAMMA,
            "bass_band_hz": [_F_MIN, _BASS_HI_HZ],
            "upper_band_hz": [_UPPER_LO_HZ, _UPPER_HI_HZ],
            "harmonic_salience_weights": list(_HARMONIC_WEIGHTS),
        },
    }
