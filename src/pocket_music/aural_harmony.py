# SPDX-License-Identifier: AGPL-3.0-only
"""Whole-track HPSS harmonic chroma, beat-synchronous chord/key timelines, and direct overlap dissonance."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.ndimage import median_filter
from scipy.signal import butter, sosfiltfilt

from .aural_signal import validate_preloaded_pcm
from .aural_store import _reader
from .errors import PocketError

CHROMA_LAYER = "harmony.chroma"
CHROMA_PROFILE_PRODUCER = "pocket.harmony.chroma-profile/v1"
COMPATIBILITY_SCHEMA = "pocket.aural-harmonic-compatibility/v1"
TONAL_ZOOM_SCHEMA = "pocket.tonal-context-zoom/v1"

PITCH_NAMES = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")
_PITCH_TO_PC = {
    "C": 0,
    "B#": 0,
    "C#": 1,
    "Db": 1,
    "D": 2,
    "D#": 3,
    "Eb": 3,
    "E": 4,
    "Fb": 4,
    "F": 5,
    "E#": 5,
    "F#": 6,
    "Gb": 6,
    "G": 7,
    "G#": 8,
    "Ab": 8,
    "A": 9,
    "A#": 10,
    "Bb": 10,
    "B": 11,
    "Cb": 11,
}

# Balanced major/minor tonal hierarchy templates (exact permutation across 3rd/6th/7th so mean,
# variance, and root/2nd/4th/5th weights are identical; mode is decided strictly by 3rd, 6th, 7th).
_MAJ_PROF = np.array(
    [6.35, 2.20, 3.50, 2.30, 4.65, 3.90, 2.40, 5.05, 2.40, 3.85, 2.45, 3.15], dtype=np.float64
)
_MIN_PROF = np.array(
    [6.35, 2.20, 3.50, 4.65, 2.30, 3.90, 2.40, 5.05, 3.85, 2.40, 3.15, 2.45], dtype=np.float64
)
_MAJ_SCALE_MASK = np.array([1, 0, 1, 0, 1, 1, 0, 1, 0, 1, 0, 1], dtype=np.float64)
_TRIAD_MAJ = np.array([1.0, 0.0, 0.0, 0.0, 0.85, 0.0, 0.0, 0.90, 0.0, 0.0, 0.0, 0.0], dtype=np.float64)
_TRIAD_MIN = np.array([1.0, 0.0, 0.0, 0.85, 0.0, 0.0, 0.0, 0.90, 0.0, 0.0, 0.0, 0.0], dtype=np.float64)

_COF_MAJ_POS = {0: 0, 7: 1, 2: 2, 9: 3, 4: 4, 11: 5, 6: 6, 1: -5, 8: -4, 3: -3, 10: -2, 5: -1}


def _decimate_anti_aliased(
    mono: np.ndarray, rate: int, target_sr: float = 16000.0
) -> tuple[np.ndarray, float]:
    """Lowpass-filter and decimate mono PCM toward target_sr without high-frequency foldback aliasing."""
    stride = max(1, round(rate / target_sr))
    ds_sr = rate / float(stride)
    if stride > 1 and len(mono) >= 64:
        sos = butter(6, 0.44 * ds_sr, btype="lowpass", fs=rate, output="sos")
        filtered = sosfiltfilt(sos, mono)
        return filtered[::stride], ds_sr
    return mono[::stride], ds_sr


def _key_signature_cof(pc: int, mode: str) -> int:
    """Circle-of-fifths key-signature position in [-5, +6] (relative maj/min share identical position)."""
    rel_maj = (pc + 3) % 12 if mode == "min" else pc
    return _COF_MAJ_POS[rel_maj]


def _compute_hpss_frame_chromas(
    pcm: np.ndarray,
    rate: int,
    *,
    max_frames: int = 360,
    f_lo: float = 55.0,
    f_hi: float = 2400.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute anti-aliased, HPSS harmonic-reinforced, equal-octave locally-whitened chroma frames.

    Returns (times_sec, chromas[n_frames, 12]) where each active row is non-negative and L1-normalized,
    and broadband-noise / sub-threshold frames are zeroed to avoid pitch-class hallucination.
    """
    mono = np.mean(pcm, axis=1) if pcm.ndim == 2 else pcm.astype(np.float64, copy=False)
    if len(mono) < 256:
        return np.zeros(0, dtype=np.float64), np.zeros((0, 12), dtype=np.float64)

    ds, ds_sr = _decimate_anti_aliased(mono, rate, target_sr=16000.0)
    win = min(8192, len(ds))
    if win < 256:
        return np.zeros(0, dtype=np.float64), np.zeros((0, 12), dtype=np.float64)
    hop = max(512, win // 4)
    starts = list(range(0, max(1, len(ds) - win + 1), hop))
    if len(starts) > max_frames:
        idx = np.linspace(0, len(starts) - 1, max_frames, dtype=int)
        starts = [starts[int(i)] for i in idx]

    freqs = np.fft.rfftfreq(win, 1.0 / ds_sr)
    hi_cap = min(float(f_hi), ds_sr * 0.42)
    lo_cap = max(float(f_lo), 32.7)
    if hi_cap <= lo_cap * 1.9:
        return np.zeros(0, dtype=np.float64), np.zeros((0, 12), dtype=np.float64)

    # Pool across all exact integer octaves fitting inside [lo_cap, hi_cap]
    # (default: 5 complete octaves C2..B6, MIDI 36..95, 65.4..1975.5 Hz) so every pitch
    # class 0..11 spans the exact same number of semitones and octaves.
    m_min = max(24, math.ceil(69.0 + 12.0 * math.log2(lo_cap / 440.0)))
    m_start = max(36, m_min) if lo_cap <= 66.0 else m_min
    m_hi_limit = math.floor(69.0 + 12.0 * math.log2(hi_cap / 440.0))
    n_octaves = (m_hi_limit - m_start + 1) // 12
    if n_octaves < 1:
        return np.zeros(0, dtype=np.float64), np.zeros((0, 12), dtype=np.float64)
    n_semi = n_octaves * 12

    # Pad 6 semitones on both sides for boundary-free 1-octave local median whitening,
    # plus 19 semitones above the top margin to read 2nd (+12) and 3rd (+19) harmonics.
    pad = 6
    m_lo_all = m_start - pad
    n_core_pad = n_semi + 2 * pad
    n_ext = n_core_pad + 19

    semi_masks: list[np.ndarray | None] = []
    nyq_safe = ds_sr * 0.46
    for k in range(n_ext):
        m = m_lo_all + k
        fc = 440.0 * (2.0 ** ((m - 69.0) / 12.0))
        lo = fc * (2.0 ** (-0.42 / 12.0))
        hi = fc * (2.0 ** (0.42 / 12.0))
        if hi > nyq_safe or lo <= 0.0:
            semi_masks.append(None)
            continue
        mask = (freqs >= lo) & (freqs <= hi)
        if np.any(mask):
            semi_masks.append(np.nonzero(mask)[0])
        else:
            semi_masks.append(np.array([int(np.argmin(np.abs(freqs - fc)))], dtype=int))

    hann = np.hanning(win)
    n_f = len(starts)
    semi_spec = np.zeros((n_ext, n_f), dtype=np.float64)
    frame_peaks = np.zeros(n_f, dtype=np.float64)
    times = np.empty(n_f, dtype=np.float64)
    for j, s0 in enumerate(starts):
        seg = ds[s0 : s0 + win]
        times[j] = (s0 + 0.5 * win) / ds_sr
        if len(seg) < win:
            continue
        mag = np.abs(np.fft.rfft(seg * hann))
        frame_peaks[j] = float(np.max(mag))
        for k, idxs in enumerate(semi_masks):
            if idxs is not None:
                semi_spec[k, j] = float(np.sqrt(np.mean(mag[idxs] ** 2)))

    # Horizontal median filter suppresses percussive impulses while keeping sustained harmony.
    if n_f >= 5:
        h_semi = median_filter(semi_spec, size=(1, min(7, n_f)))
    else:
        h_semi = semi_spec

    # Additive harmonic-reinforced fundamental salience clamped by s1 so high-register tones
    # can never inject subharmonic ghosts into silent lower semitones, while suppressing unplayed
    # 5th-harmonic major-3rd overtones (5f) on harmonic-rich bass/synths.
    s1 = h_semi[:n_core_pad]
    s2 = h_semi[12 : n_core_pad + 12]
    s3 = h_semi[19 : n_core_pad + 19]
    h3 = np.minimum(s1, np.cbrt(s1 * s2 * s3))
    s_eff = 0.10 * s1 + 0.90 * h3

    # Relative -40 dB dynamic-range floor prevents Hann-window sidelobes of out-of-band pure tones
    # from appearing salient over an artificial numerical-zero floor.
    dyn_floor = np.maximum(frame_peaks * 1e-2, 1e-12)[None, :]
    semi_db = 20.0 * np.log10(np.maximum(s_eff, dyn_floor))
    floor_db = median_filter(semi_db, size=(13, 1), mode="nearest")
    diff_db = (semi_db - floor_db)[pad : pad + n_semi]
    sal = np.maximum(0.0, diff_db - 2.0)

    chromas = np.zeros((n_f, 12), dtype=np.float64)
    for k in range(n_semi):
        chromas[:, (m_start + k) % 12] += sal[k]

    # Gate broadband-noise and percussive-only frames (whose fluctuations stay below 3.5 dB total
    # salience) and L1-normalize active tonal frames.
    row_sums = np.sum(chromas, axis=1, keepdims=True)
    active = row_sums[:, 0] >= 3.5
    chromas[active] /= row_sums[active]
    chromas[~active] = 0.0
    return times, chromas


def _compute_chroma_vector(pcm: np.ndarray, rate: int) -> np.ndarray:
    """Whole-span HPSS harmonic-only, equal-octave locally-whitened chroma vector (L2-normalized)."""
    _times, frames = _compute_hpss_frame_chromas(pcm, rate)
    if len(frames) == 0:
        return np.zeros(12, dtype=np.float64)
    active_frac = float(np.mean(np.sum(frames, axis=1) > 1e-12))
    if active_frac < 0.08:
        return np.zeros(12, dtype=np.float64)
    vec = np.mean(frames, axis=0)
    norm = float(np.linalg.norm(vec))
    if norm <= 1e-18:
        return np.zeros(12, dtype=np.float64)
    return vec / norm


def _estimate_chord_label(pcp: np.ndarray) -> tuple[str | None, float]:
    if len(pcp) != 12 or float(np.linalg.norm(pcp)) <= 1e-12:
        return None, 0.0
    u = pcp / float(np.linalg.norm(pcp))
    best_label = None
    best_sc = -1.0
    for r in range(12):
        for mode, tmpl in (("maj", _TRIAD_MAJ), ("min", _TRIAD_MIN)):
            t = np.roll(tmpl, r)
            sc = float(np.dot(u, t / float(np.linalg.norm(t))))
            if sc > best_sc:
                best_sc = sc
                best_label = f"{PITCH_NAMES[r]} {mode}"
    return best_label, round(best_sc, 3)


def estimate_tonal_hypotheses(chroma: np.ndarray, top_k: int = 3) -> list[dict]:
    """Rank Krumhansl-Schmuckler tonal-center hypotheses from a 12-bin chroma vector."""
    if len(chroma) != 12 or float(np.linalg.norm(chroma)) <= 1e-12:
        return []
    c_zero = chroma - float(np.mean(chroma))
    c_norm = float(np.linalg.norm(c_zero))
    if c_norm <= 1e-12:
        return []
    c_unit = c_zero / c_norm

    scored: list[dict] = []
    for root in range(12):
        for mode, prof in (("maj", _MAJ_PROF), ("min", _MIN_PROF)):
            rolled = np.roll(prof, root)
            p_zero = rolled - float(np.mean(rolled))
            p_unit = p_zero / float(np.linalg.norm(p_zero))
            corr = float(np.dot(c_unit, p_unit))
            scored.append(
                {
                    "key": f"{PITCH_NAMES[root]} {mode}",
                    "root_pitch_class": root,
                    "root_name": PITCH_NAMES[root],
                    "mode": mode,
                    "correlation": round(corr, 4),
                }
            )
    scored.sort(key=lambda item: -item["correlation"])
    specificity = _tonal_specificity_metrics(chroma, scored)
    out = []
    for rank, item in enumerate(scored[:top_k], start=1):
        out.append({"rank": rank, **item, **specificity})
    return out


# Tonal-specificity thresholds: a key estimate is "low specificity" (sparse, monophonic, drone-like
# or modally ambiguous material) when any of these hold. They describe how well the evidence
# separates hypotheses; they never turn a hypothesis into an edit.
_LOW_SPECIFICITY_MARGIN = 0.055
_LOW_SPECIFICITY_MODE_CERTAINTY = 0.22
_LOW_SPECIFICITY_CONFIDENCE = 0.52
_ACTIVE_PEAK_FRACTION = 0.12
_SPARSE_ACTIVE_PITCH_CLASSES = 3


def _mode_certainty(p: np.ndarray, root: int) -> float:
    """How strongly 3rd/6th/7th pitch classes (not bare root+5th) separate major from minor at ``root``."""
    major = p[(root + 4) % 12] + 0.5 * p[(root + 9) % 12] + 0.5 * p[(root + 11) % 12]
    minor = p[(root + 3) % 12] + 0.5 * p[(root + 8) % 12] + 0.5 * p[(root + 10) % 12]
    mass = float(major + minor)
    if mass <= 1e-12:
        return 0.0
    # A tiny amount of modal evidence is not certainty: saturate once ~15% of L1 mass is modal color.
    return float(abs(major - minor) / mass * min(1.0, mass / 0.15))


def _tonal_specificity_metrics(chroma: np.ndarray, ranked: list[dict]) -> dict:
    """Specificity of a ranked tonal-hypothesis list: margin, modal certainty, active pitch-class count."""
    p = np.maximum(0.0, np.asarray(chroma, dtype=np.float64))
    total = float(np.sum(p))
    if total <= 1e-12 or not ranked:
        return {
            "hypothesis_margin": 0.0,
            "mode_certainty": 0.0,
            "active_pitch_cardinality": 0,
            "effective_pitch_cardinality": 0.0,
            "low_tonal_specificity": True,
        }
    p = p / total
    margin = (
        round(float(ranked[0]["correlation"]) - float(ranked[1]["correlation"]), 4)
        if len(ranked) >= 2
        else 0.0
    )
    mode_cert = round(_mode_certainty(p, int(ranked[0]["root_pitch_class"])), 4)
    nz = p[p > 1e-12]
    effective = float(math.exp(-float(np.sum(nz * np.log(nz)))))
    active = int(np.count_nonzero(p >= _ACTIVE_PEAK_FRACTION * float(np.max(p))))
    conf = float(ranked[0]["correlation"])
    return {
        "hypothesis_margin": margin,
        "mode_certainty": mode_cert,
        "active_pitch_cardinality": active,
        "effective_pitch_cardinality": round(effective, 3),
        "low_tonal_specificity": bool(
            margin < _LOW_SPECIFICITY_MARGIN
            or mode_cert < _LOW_SPECIFICITY_MODE_CERTAINTY
            or conf < _LOW_SPECIFICITY_CONFIDENCE
            # Sparse/monophonic: <= 3 active pitch classes fit many diatonic collections at once
            # (F-A-C reads as F maj, A min, C maj, Bb maj...), however sharp one correlation looks.
            or active <= _SPARSE_ACTIVE_PITCH_CLASSES
        ),
    }


def compute_harmonic_timeline(
    pcm: np.ndarray,
    rate: int,
    *,
    bpm: float | None = None,
    origin_sec: float = 0.0,
) -> dict:
    """Build a whole-track bar-synchronous chord & rolling 8-bar tonal-center timeline."""
    duration_sec = len(pcm) / float(rate)
    times, frames = _compute_hpss_frame_chromas(pcm, rate, max_frames=420)
    if len(frames) == 0:
        return {
            "bar_duration_sec": 2.0,
            "bars": [],
            "section_keys": [],
            "consensus_chroma": [0.0] * 12,
            "consensus_hypotheses": [],
            "modulation_detected": False,
        }

    bar_sec = (4.0 * 60.0 / float(bpm)) if (bpm is not None and 40.0 <= float(bpm) <= 240.0) else 2.0
    n_bars = max(1, math.floor((duration_sec - origin_sec) / bar_sec))
    bars: list[dict] = []
    bar_vecs: list[np.ndarray] = []
    for b_i in range(n_bars):
        t0 = origin_sec + b_i * bar_sec
        t1 = min(duration_sec, t0 + bar_sec)
        mask = (times >= t0) & (times < t1)
        if not np.any(mask):
            continue
        vec = np.mean(frames[mask], axis=0)
        s = float(np.sum(vec))
        if s > 1e-12:
            vec = vec / s
        chord, c_conf = _estimate_chord_label(vec)
        bar_vecs.append(vec)
        bars.append(
            {
                "bar_index": b_i,
                "start_sec": round(t0, 3),
                "end_sec": round(t1, 3),
                "chord": chord,
                "chord_confidence": c_conf,
            }
        )

    # Rolling 8-bar section tonal centers (step 4 bars) to detect modulations and compute consensus.
    section_keys: list[dict] = []
    win_bars = min(8, len(bar_vecs))
    step_bars = max(1, win_bars // 2)
    sig_votes: dict[int, float] = {}
    if win_bars >= 2:
        for i in range(0, len(bar_vecs) - win_bars + 1, step_bars):
            sec_vec = np.mean(bar_vecs[i : i + win_bars], axis=0)
            hyps = estimate_tonal_hypotheses(sec_vec, top_k=1)
            if hyps:
                top = hyps[0]
                section_keys.append(
                    {
                        "start_bar": bars[i]["bar_index"],
                        "end_bar": bars[i + win_bars - 1]["bar_index"] + 1,
                        "key": top["key"],
                        "correlation": top["correlation"],
                    }
                )
                if top["correlation"] >= 0.35:
                    cof_pos = _key_signature_cof(top["root_pitch_class"], top["mode"])
                    sig_votes[cof_pos] = sig_votes.get(cof_pos, 0.0) + float(top["correlation"])

    # Whole-track harmonic profile averaged across L1-normalized active bars so melodic 3rds/6ths
    # present in 20-45% of bars are preserved rather than zeroed out by a per-bin median.
    active_bar_vecs = [v for v in bar_vecs if float(np.sum(v)) > 1e-12]
    if active_bar_vecs:
        consensus = np.mean(np.vstack(active_bar_vecs), axis=0)
        norm = float(np.linalg.norm(consensus))
        if norm > 1e-12:
            consensus /= norm
    else:
        consensus = np.mean(frames, axis=0)
        norm = float(np.linalg.norm(consensus))
        if norm > 1e-12:
            consensus /= norm

    consensus_hyps = estimate_tonal_hypotheses(consensus, top_k=3)
    # Check if two distinct key-signature regions each hold >= 25% of section votes.
    total_vote = sum(sig_votes.values())
    distinct_strong = [
        cof
        for cof, v in sorted(sig_votes.items(), key=lambda x: -x[1])
        if total_vote > 0 and v / total_vote >= 0.25
    ]
    modulation_detected = any(
        min(abs(ca - cb) % 12, 12 - (abs(ca - cb) % 12)) >= 2
        for idx_a, ca in enumerate(distinct_strong)
        for cb in distinct_strong[idx_a + 1 :]
    )

    return {
        "bar_duration_sec": round(bar_sec, 4),
        "bar_count": len(bars),
        "section_keys": section_keys[:32],
        "consensus_chroma": [round(float(v), 6) for v in consensus],
        "consensus_hypotheses": consensus_hyps,
        "modulation_detected": modulation_detected,
    }


def write_chroma_profile(
    audio_path: str,
    source: dict,
    writer,
    *,
    bpm: float | None = None,
    origin_sec: float = 0.0,
    preloaded_pcm: tuple[np.ndarray, int] | None = None,
) -> dict:
    """Measure whole-recording HPSS harmonic chroma, bar timeline, and tonal hypotheses into an AURAL writer."""
    rate = int(source["sample_rate"])
    frames = int(source["frames"])
    channels = source.get("channels")
    if preloaded_pcm is None:
        pcm, read_rate = sf.read(audio_path, dtype="float64", always_2d=True)
        if read_rate != rate or len(pcm) != frames or (channels is not None and pcm.shape[1] != channels):
            raise PocketError("Decoded audio geometry does not match identified source")
        if not np.all(np.isfinite(pcm)):
            raise PocketError("Harmony chroma analysis requires finite audio samples")
    else:
        pcm, _ = validate_preloaded_pcm(
            preloaded_pcm,
            sample_rate=rate,
            channels=channels,
            frames=frames,
            check_finite=True,
            context="harmony chroma analysis",
        )

    timeline = compute_harmonic_timeline(pcm, rate, bpm=bpm, origin_sec=origin_sec)
    chroma = np.array(timeline["consensus_chroma"], dtype=np.float64)
    hyps = timeline["consensus_hypotheses"]
    top = hyps[0] if hyps else None
    payload = {
        "chroma_method": "hpss_log_mean/v2",
        "pitch_class_order": list(PITCH_NAMES),
        "pitch_class_profile": [round(float(v), 6) for v in chroma],
        "top_key": top["key"] if top else None,
        "tonal_confidence": top["correlation"] if top else 0.0,
        "tonal_hypotheses": hyps,
        "section_keys": timeline["section_keys"],
        "modulation_detected": timeline["modulation_detected"],
        "key_status": "hypothesis",
        "automatic_edit_authorized": False,
    }
    writer.cover(CHROMA_LAYER, CHROMA_PROFILE_PRODUCER, 0, frames)
    writer.record(CHROMA_LAYER, CHROMA_PROFILE_PRODUCER, "hypothesis", 0, frames, payload)
    return {
        "layer": CHROMA_LAYER,
        "producer": CHROMA_PROFILE_PRODUCER,
        "top_key": payload["top_key"],
        "tonal_confidence": payload["tonal_confidence"],
        "modulation_detected": payload["modulation_detected"],
    }


def _parse_key(label: str) -> tuple[int, str]:
    if not isinstance(label, str) or not label.strip():
        raise PocketError("Key label must be a nonempty string like 'E min' or 'B maj'")
    parts = label.strip().split()
    if len(parts) != 2 or parts[0] not in _PITCH_TO_PC or parts[1] not in ("maj", "min"):
        raise PocketError(f"Unsupported key label {label!r}; expected '<Pitch> <maj|min>'")
    return _PITCH_TO_PC[parts[0]], parts[1]


def classify_harmonic_relation(key_a: str | None, key_b: str | None) -> dict:
    """Classify the universal harmonic relation and tension level between two tonal centers.

    Null-safe: if either span is atonal/percussive (None), returns relation='atonal' with
    friction_level='neutral' instead of raising an error.
    """
    if key_a is None or key_b is None:
        return {
            "key_a": key_a,
            "key_b": key_b,
            "relation": "atonal",
            "semitone_distance": None,
            "cof_distance": None,
            "friction_level": "neutral",
            "note": "One or both spans lack a salient tonal center (atonal/percussive); no tonal clash asserted.",
        }
    pc_a, mode_a = _parse_key(key_a)
    pc_b, mode_b = _parse_key(key_b)
    diff = (pc_b - pc_a) % 12
    dist = min(diff, 12 - diff)
    raw_cof = abs(_key_signature_cof(pc_b, mode_b) - _key_signature_cof(pc_a, mode_a)) % 12
    cof_dist = min(raw_cof, 12 - raw_cof)

    # Exact lock or relative major/minor (e.g. D min <-> F maj: F is +3 from D, cof_dist == 0).
    is_relative = (mode_a == "min" and mode_b == "maj" and diff == 3) or (
        mode_a == "maj" and mode_b == "min" and diff == 9
    )
    if (pc_a == pc_b and mode_a == mode_b) or is_relative:
        relation = "lock"
        friction = "consonant"
        note = "Same tonal center or exact relative major/minor"
    elif pc_a == pc_b and mode_a != mode_b:
        relation = "parallel_split_third"
        friction = "intentional_tension"
        note = "Parallel major/minor (split-3rd blues/Monk tension)"
    elif dist == 5 and mode_a == mode_b:
        relation = "dominant_subdominant"
        friction = "consonant"
        note = "Perfect 4th / 5th circle-of-fifths neighbor"
    elif dist == 1:
        relation = "semitone_clash"
        friction = "high_friction"
        note = "Adjacent semitone root clash; carve mids or use hardcut/stark transition"
    elif dist == 5 and mode_a != mode_b:
        relation = "key_signature_clash"
        friction = "high_friction"
        note = f"Cross-mode 4th/5th ({cof_dist} steps on Circle of Fifths); carve mids or use hardcut"
    elif dist == 2:
        relation = "whole_step_modal"
        friction = "intentional_tension"
        note = "Whole-step modal lift/drop (Dorian/Mixolydian color)"
    elif dist == 6:
        relation = "tritone_monk_tension"
        friction = "intentional_tension"
        note = "Tritone substitution / angular jazz tension"
    else:
        relation = "distant_chromatic"
        friction = "intentional_tension"
        note = f"Chromatic mediant ({dist} semitones); audition for harmonic clarity"

    return {
        "key_a": f"{PITCH_NAMES[pc_a]} {mode_a}",
        "key_b": f"{PITCH_NAMES[pc_b]} {mode_b}",
        "relation": relation,
        "semitone_distance": dist,
        "cof_distance": cof_dist,
        "friction_level": friction,
        "note": note,
    }


def _shift_chroma_continuous(vec: np.ndarray, shift_cents: float) -> np.ndarray:
    """Linearly interpolate a 12-bin pitch-class distribution by a continuous cent offset."""
    if abs(shift_cents) <= 1e-6:
        return vec.copy()
    semitones = float(shift_cents) / 100.0
    base = math.floor(semitones)
    frac = semitones - base
    v0 = np.roll(vec, base % 12)
    if frac <= 1e-6:
        return v0
    v1 = np.roll(vec, (base + 1) % 12)
    return (1.0 - frac) * v0 + frac * v1


# Color-tone / split-third detection. Shared root+fifth drones soak up ~half of an L1 chroma
# distribution and a solo melodist's *sequential* chromatic steps are not a simultaneous clash, so
# the plain peak/excess-roughness tests miss decks that share F+C but disagree on 3rd/6th color.
_SPLIT_TONIC_MIN = 0.16
_SPLIT_TONIC_RANKED_MIN = 0.12
_SPLIT_WEAK_MIN = 0.05
_SPLIT_STRONG_MIN = 0.07
_SPLIT_STRONG_RATIO = 1.8
_SPLIT_WEAK_RATIO = 0.5
_COLOR_PEAK_FRACTION = 0.22
_COLOR_CLASH_MIN = 0.012
_COLOR_CLASH_STRONG = 0.04
_COLOR_DIATONIC_MAX = 0.86
_COLOR_MAX_EFFECTIVE_CARDINALITY = 10.0


def _effective_cardinality(p: np.ndarray) -> float:
    nz = p[p > 1e-12]
    if len(nz) == 0:
        return 0.0
    return float(math.exp(-float(np.sum(nz * np.log(nz)))))


def _is_tonic_candidate(p: np.ndarray, r: int) -> bool:
    if p[r] >= _SPLIT_TONIC_MIN:
        return True
    top2 = np.argsort(-p)[:2]
    return bool(r in top2 and p[r] >= _SPLIT_TONIC_RANKED_MIN)


def _asserts(p: np.ndarray, strong: int, weak: int) -> bool:
    """``p`` asserts the ``strong`` pitch class over the contradicting ``weak`` one."""
    return bool(p[strong] >= _SPLIT_STRONG_MIN and p[strong] >= _SPLIT_STRONG_RATIO * p[weak])


def _present(p: np.ndarray, pc: int, other: int) -> bool:
    """``p`` carries pitch class ``pc`` audibly, even if ``other`` is also played (melodic inflection)."""
    return bool(p[pc] >= _SPLIT_WEAK_MIN and p[pc] >= _SPLIT_WEAK_RATIO * p[other])


def _split_third_conflict(pa: np.ndarray, pb: np.ndarray) -> dict:
    """Cross-deck split 3rd (maj vs min over a shared tonic) or b2/M2, b6/M6 contradiction."""
    found: list[dict] = []
    for r in range(12):
        if not (_is_tonic_candidate(pa, r) and _is_tonic_candidate(pb, r)):
            continue
        # b2/M2 and b6/M6 are only contradictory when r is the shared *dominant* tonic of both decks;
        # a fifth that merely happens to be strong (D min vs G min) is a diatonic neighbor, not a clash.
        shared_peak = bool(int(np.argmax(pa)) == r and int(np.argmax(pb)) == r)
        for label, lo_i, hi_i in (("third", 3, 4), ("second", 1, 2), ("sixth", 8, 9)):
            if label != "third" and not shared_peak:
                continue
            lo, hi = (r + lo_i) % 12, (r + hi_i) % 12
            for x, y, xn, yn in ((pa, pb, "a", "b"), (pb, pa, "b", "a")):
                # One deck asserts a degree; the other deck audibly plays the contradicting degree.
                # Both polarities: x plays flat / y asserts natural, and x plays natural / y asserts flat.
                for played, asserted in (
                    (lo, hi),
                    (hi, lo),
                ):
                    if _present(x, played, asserted) and _asserts(y, asserted, played):
                        found.append(
                            {
                                "tonic": PITCH_NAMES[r],
                                "degree": label,
                                "playing_deck": xn,
                                "asserting_deck": yn,
                                "played_pitch_class": PITCH_NAMES[played],
                                "asserted_pitch_class": PITCH_NAMES[asserted],
                                "strength": round(float(min(x[played], y[asserted])), 4),
                            }
                        )
    return {"conflict": bool(found), "details": found}


def _shared_drone_pc_pair(pa: np.ndarray, pb: np.ndarray) -> tuple[int, int] | None:
    best: tuple[float, int] | None = None
    for r in range(12):
        f = (r + 7) % 12
        mn = min(pa[r], pa[f], pb[r], pb[f])
        if mn >= 0.07 and (best is None or mn > best[0]):
            best = (mn, r)
    if best is None:
        return None
    return best[1], (best[1] + 7) % 12


def _color_tone_semitone_clash(pa: np.ndarray, pb: np.ndarray) -> float:
    """Simultaneous cross-deck minor-2nd energy between *exclusive* color tones.

    Strips the shared root+fifth drone, keeps only residual peaks (>= 22% of the strongest residual
    bin), and cancels pitch classes both decks play so shared scale tones are not counted. No
    self-roughness is subtracted: a melody's sequential chromatic steps never cancel a simultaneous
    clash with the other deck.
    """
    drone = _shared_drone_pc_pair(pa, pb)
    ra, rb = pa.copy(), pb.copy()
    if drone is not None:
        for pc in drone:
            ra[pc] = 0.0
            rb[pc] = 0.0
    for v in (ra, rb):
        peak = float(np.max(v))
        if peak > 1e-12:
            v[v < _COLOR_PEAK_FRACTION * peak] = 0.0
    ea = np.maximum(0.0, ra - rb)
    eb = np.maximum(0.0, rb - ra)
    return float(sum(ea[k] * (eb[(k - 1) % 12] + eb[(k + 1) % 12]) for k in range(12)))


def assess_chroma_dissonance(
    pcp_a: list[float] | np.ndarray,
    pcp_b: list[float] | np.ndarray,
    *,
    shift_cents_a: float = 0.0,
    shift_cents_b: float = 0.0,
    min_tonal_confidence_threshold: float = 0.06,
) -> dict:
    """Measure label-free acoustic dissonance between two overlapping pitch-class distributions.

    Combines shared 7-note diatonic scale coverage (can both tracks live inside one diatonic
    collection?), excess simultaneous minor-2nd (+/- 1 semitone) clash energy, prominent
    pitch-class semitone collisions (catching melodic semitone clashes even when each track's
    internal diatonic roughness is high), microtonal varispeed detuning clash when either
    deck is shifted by a fractional semitone, and normalized entropy tonal-confidence gating
    so atonal/percussive spans do not trigger false-positive harmonic clashes.
    """
    va = np.maximum(0.0, np.asarray(pcp_a, dtype=np.float64))
    vb = np.maximum(0.0, np.asarray(pcp_b, dtype=np.float64))
    sa, sb = float(np.sum(va)), float(np.sum(vb))
    if sa <= 1e-12 or sb <= 1e-12:
        return {
            "shared_diatonic_fit": 1.0,
            "cross_semitone_roughness": 0.0,
            "excess_roughness": 0.0,
            "peak_semitone_clash": 0.0,
            "relative_detune_cents": 0.0,
            "microtonal_detune_clash": False,
            "split_third_conflict": False,
            "split_third_details": [],
            "color_tone_semitone_clash": 0.0,
            "tonal_confidence_a": 0.0,
            "tonal_confidence_b": 0.0,
            "gated_by_low_tonality": True,
            "acoustic_clash": False,
        }
    pa = _shift_chroma_continuous(va / sa, shift_cents_a)
    pb = _shift_chroma_continuous(vb / sb, shift_cents_b)
    pa = pa / max(float(np.sum(pa)), 1e-12)
    pb = pb / max(float(np.sum(pb)), 1e-12)

    def _tonal_conf(p: np.ndarray) -> float:
        nz = p[p > 1e-12]
        ent = -float(np.sum(nz * np.log(nz)))
        return max(0.0, min(1.0, 1.0 - ent / math.log(12.0)))

    tc_a = _tonal_conf(pa)
    tc_b = _tonal_conf(pb)
    low_tonality = min(tc_a, tc_b) < float(min_tonal_confidence_threshold)

    combined = 0.5 * (pa + pb)
    best_diatonic = max(float(np.dot(combined, np.roll(_MAJ_SCALE_MASK, r))) for r in range(12))

    def _rough(x: np.ndarray, y: np.ndarray) -> float:
        return float(sum(x[k] * (y[(k - 1) % 12] + y[(k + 1) % 12]) for k in range(12)))

    cross_r = _rough(pa, pb)
    self_r = 0.5 * (_rough(pa, pa) + _rough(pb, pb))
    excess_r = cross_r - self_r

    # Prominent pitch-class minor-2nd collision: only counts strong tonal bins (>= 0.10 share)
    # colliding at +/- 1 semitone, catching real melodic semitone clashes masked by rich self_r.
    peak_a = np.where(pa >= 0.10, pa, 0.0)
    peak_b = np.where(pb >= 0.10, pb, 0.0)
    peak_semitone_clash = _rough(peak_a, peak_b)

    # Fractional-semitone (microtonal) detuning between decks (e.g., +35c to +84c from varispeed).
    rel_shift = abs(float(shift_cents_a) - float(shift_cents_b))
    mod_100 = rel_shift % 100.0
    relative_detune_cents = min(mod_100, 100.0 - mod_100)
    microtonal_detune_clash = bool(relative_detune_cents >= 18.0)

    # Acoustic clash triggers on:
    # 1. Original excess minor-2nd beating outside a diatonic collection, OR
    # 2. Prominent minor-2nd pitch-class collisions with positive excess roughness (catches
    #    rich melodic semitone clashes like E maj vs Eb min without false-firing on broadband percussion), OR
    # 3. Microtonal varispeed detuning (>= 18 cents modulo 100c) between overlapping tonal decks, OR
    # 4. Split-third / b2-M2 / b6-M6 contradiction over a shared tonic, or simultaneous semitone
    #    clash between exclusive color tones once the shared root+fifth drone is removed. Both are
    #    skipped for near-flat (noise-like) distributions.
    tonal_enough = (
        _effective_cardinality(pa) <= _COLOR_MAX_EFFECTIVE_CARDINALITY
        and _effective_cardinality(pb) <= _COLOR_MAX_EFFECTIVE_CARDINALITY
    )
    split = _split_third_conflict(pa, pb) if tonal_enough else {"conflict": False, "details": []}
    split_third_conflict = bool(split["conflict"])
    color_clash = _color_tone_semitone_clash(pa, pb) if tonal_enough else 0.0
    color_clash_fires = bool(
        color_clash >= _COLOR_CLASH_STRONG
        or (color_clash >= _COLOR_CLASH_MIN and best_diatonic < _COLOR_DIATONIC_MAX)
    )
    raw_clash = bool(
        (best_diatonic < 0.78 and excess_r > 0.035)
        or (excess_r > 0.12 and best_diatonic < 0.90)
        or (peak_semitone_clash >= 0.085 and excess_r >= 0.012 and best_diatonic < 0.86)
        or microtonal_detune_clash
        or split_third_conflict
        or color_clash_fires
    )
    gated_by_low_tonality = bool(low_tonality and not microtonal_detune_clash)
    acoustic_clash = False if gated_by_low_tonality else raw_clash
    return {
        "shared_diatonic_fit": round(best_diatonic, 4),
        "cross_semitone_roughness": round(cross_r, 4),
        "excess_roughness": round(excess_r, 4),
        "peak_semitone_clash": round(peak_semitone_clash, 4),
        "relative_detune_cents": round(relative_detune_cents, 2),
        "microtonal_detune_clash": microtonal_detune_clash,
        "split_third_conflict": split_third_conflict,
        "split_third_details": split["details"],
        "color_tone_semitone_clash": round(color_clash, 4),
        "tonal_confidence_a": round(tc_a, 4),
        "tonal_confidence_b": round(tc_b, 4),
        "gated_by_low_tonality": gated_by_low_tonality,
        "acoustic_clash": acoustic_clash,
    }


def recommend_harmonic_pitch_shift(
    host_pcp: list[float] | np.ndarray,
    layer_pcp: list[float] | np.ndarray,
    *,
    max_shift_semitones: int = 6,
    shift_penalty_per_st: float = 0.015,
    host_shift_cents: float = 0.0,
) -> dict:
    """Rank integer semitone transpositions of a layer chroma against a host chroma with natural-pitch bias.

    Applies a small-shift naturalness penalty (-shift_penalty_per_st * |semitones|) so clean
    0/±1/±2 st solutions win over extreme stretches. Emits an evidence-only recommendation;
    never mutates audio or forces a shift.
    """
    if isinstance(max_shift_semitones, bool) or not isinstance(max_shift_semitones, int) or max_shift_semitones < 0 or max_shift_semitones > 12:
        raise PocketError("max_shift_semitones must be an integer in [0, 12]")
    if type(shift_penalty_per_st) not in (int, float) or not math.isfinite(shift_penalty_per_st) or shift_penalty_per_st < 0:
        raise PocketError("shift_penalty_per_st must be a finite number >= 0")

    candidates: list[dict] = []
    baseline_diss: dict | None = None
    for st in range(-max_shift_semitones, max_shift_semitones + 1):
        diss = assess_chroma_dissonance(
            host_pcp,
            layer_pcp,
            shift_cents_a=float(host_shift_cents),
            shift_cents_b=float(st * 100.0),
        )
        if st == 0:
            baseline_diss = diss
        clash_bonus = 0.0 if diss["acoustic_clash"] else 1.0
        score = (
            clash_bonus
            + float(diss["shared_diatonic_fit"])
            - 1.5 * max(0.0, float(diss["excess_roughness"]))
            - 1.2 * float(diss["peak_semitone_clash"])
            - float(shift_penalty_per_st) * abs(st)
        )
        candidates.append({
            "shift_semitones": st,
            "score": round(score, 5),
            "acoustic_clash": diss["acoustic_clash"],
            "shared_diatonic_fit": diss["shared_diatonic_fit"],
            "excess_roughness": diss["excess_roughness"],
            "peak_semitone_clash": diss["peak_semitone_clash"],
        })

    # Deterministic tie-break: highest score, then smallest |shift|, then 0/positive.
    candidates.sort(key=lambda c: (-c["score"], abs(c["shift_semitones"]), c["shift_semitones"]))
    best = candidates[0]
    best_diss = assess_chroma_dissonance(
        host_pcp,
        layer_pcp,
        shift_cents_a=float(host_shift_cents),
        shift_cents_b=float(best["shift_semitones"] * 100.0),
    )
    return {
        "recommended_shift_semitones": int(best["shift_semitones"]),
        "max_shift_semitones": max_shift_semitones,
        "shift_penalty_per_st": float(shift_penalty_per_st),
        "baseline_dissonance": baseline_diss,
        "recommended_dissonance": best_diss,
        "candidates": candidates,
        "verdict_policy": "Pitch-shift recommendation is measured chroma evidence only; apply explicitly if desired.",
    }


def measure_upper_band_tonality(
    audio_path: str,
    start_sec: float = 0.0,
    end_sec: float | None = None,
    *,
    cutoff_hz: float = 2800.0,
    max_hz: float = 7500.0,
) -> dict:
    """Measure harmonicity/tonality of the upper band (>2800 Hz) to distinguish pitched guitars/vocals/synths from hi-hats.

    Returns median spectral tonality (1 - spectral_flatness in [cutoff_hz, max_hz]),
    upper-band RMS in dBFS, and `melodic_upper_band` boolean. Pure signal measurement,
    never a listening verdict.
    """
    p = Path(audio_path).expanduser().resolve()
    if not p.is_file():
        raise PocketError(f"Audio path does not exist: {audio_path}")
    with sf.SoundFile(str(p)) as af:
        sr = int(af.samplerate)
        total_frames = int(af.frames)
        f0 = max(0, min(total_frames, round(max(0.0, float(start_sec)) * sr)))
        f1 = total_frames if end_sec is None else max(f0, min(total_frames, round(float(end_sec) * sr)))
        if f1 - f0 < 2048 or sr < 8000:
            return {
                "start_sec": round(f0 / float(max(sr, 1)), 4),
                "end_sec": round(f1 / float(max(sr, 1)), 4),
                "cutoff_hz": float(cutoff_hz),
                "upper_band_tonality": 0.0,
                "upper_band_rms_dbfs": -120.0,
                "melodic_upper_band": False,
            }
        af.seek(f0)
        pcm = af.read(f1 - f0, dtype="float64", always_2d=True)

    mono = np.mean(pcm, axis=1)
    hi_edge = min(float(max_hz), sr * 0.45)
    lo_edge = min(float(cutoff_hz), hi_edge * 0.85)
    if lo_edge >= hi_edge - 50.0:
        return {
            "start_sec": round(f0 / float(sr), 4),
            "end_sec": round(f1 / float(sr), 4),
            "cutoff_hz": float(cutoff_hz),
            "upper_band_tonality": 0.0,
            "upper_band_rms_dbfs": -120.0,
            "melodic_upper_band": False,
        }
    hi = sosfiltfilt(butter(4, lo_edge, btype="highpass", fs=sr, output="sos"), mono)
    upper_rms = math.sqrt(float(np.mean(hi * hi)) + 1e-24)
    upper_dbfs = round(20.0 * math.log10(max(upper_rms, 1e-12)), 2)

    hop = 2048
    win = np.hanning(hop)
    freqs = np.fft.rfftfreq(hop, 1.0 / sr)
    # Evaluate strictly above the filter transition band so HPF rolloff never lowers noise flatness.
    eval_lo = min(hi_edge - 100.0, lo_edge * 1.15)
    fmask = (freqs >= eval_lo) & (freqs <= hi_edge)
    frame_specs: list[np.ndarray] = []
    if np.any(fmask):
        for k in range(0, len(hi) - hop + 1, hop // 2):
            seg = hi[k : k + hop]
            if float(np.mean(seg * seg)) < 1e-10:
                continue
            frame_specs.append((np.abs(np.fft.rfft(seg * win)) ** 2)[fmask] + 1e-18)

    # Welch-style 4-frame power averaging drives white-noise hi-hat flatness toward ~0.82
    # while keeping steady pitched guitar/vocal/synth harmonics razor-sharp (tonality > 0.65).
    flats: list[float] = []
    grp = 4
    if len(frame_specs) >= grp:
        for i in range(0, len(frame_specs) - grp + 1, grp):
            avg_spec = np.mean(frame_specs[i : i + grp], axis=0)
            gm = math.exp(float(np.mean(np.log(avg_spec))))
            am = float(np.mean(avg_spec))
            flats.append(gm / max(am, 1e-18))
    elif frame_specs:
        avg_spec = np.mean(frame_specs, axis=0)
        gm = math.exp(float(np.mean(np.log(avg_spec))))
        am = float(np.mean(avg_spec))
        flats.append(gm / max(am, 1e-18))

    tonality = round(max(0.0, min(1.0, 1.0 - float(np.median(flats)))), 4) if flats else 0.0
    melodic_upper = bool(tonality >= 0.50 and upper_dbfs >= -48.0)
    return {
        "start_sec": round(f0 / float(sr), 4),
        "end_sec": round(f1 / float(sr), 4),
        "cutoff_hz": float(cutoff_hz),
        "upper_band_tonality": tonality,
        "upper_band_rms_dbfs": upper_dbfs,
        "melodic_upper_band": melodic_upper,
    }


def detect_vocal_cutoff_risk(
    audio_path: str,
    *,
    cut_sec: float,
    body_start_sec: float = 0.0,
    body_end_sec: float | None = None,
    window_sec: float = 4.0,
) -> dict:
    """Measure center-channel vocal-band (320-3000 Hz) activity across an outgoing cut/swap point.

    Detects when an outgoing track is actively carrying strong center-panned vocal-band energy
    right up to `cut_sec` without a natural pre-cut drop-off/breath, risking a mid-phrase vocal cut.
    Pure deterministic signal measurement; never edits audio or claims a listening verdict.
    """
    p = Path(audio_path).expanduser().resolve()
    if not p.is_file():
        raise PocketError(f"Audio path does not exist: {audio_path}")
    with sf.SoundFile(str(p)) as af:
        sr = int(af.samplerate)
        total_frames = int(af.frames)
        if total_frames < 2048 or sr < 8000:
            return {
                "cut_sec": round(float(cut_sec), 4),
                "vocal_mid_dbfs": -120.0,
                "center_dominance_db": 0.0,
                "body_vocal_p75_dbfs": -120.0,
                "pre_cut_drop_db": 0.0,
                "vocal_cutoff_risk": False,
                "reason": "insufficient_audio",
            }
        b0 = max(0, min(total_frames, round(max(0.0, float(body_start_sec)) * sr)))
        b1 = (
            total_frames
            if body_end_sec is None
            else max(b0, min(total_frames, round(float(body_end_sec) * sr)))
        )
        # Bound body read around [max(0, cut_sec - 45), min(dur, cut_sec + 12)] for speed & accuracy
        c_f = max(0, min(total_frames, round(float(cut_sec) * sr)))
        w_f = max(int(sr * 1.0), round(float(window_sec) * sr))
        r0 = max(0, min(b0, c_f - int(45.0 * sr)))
        r1 = min(total_frames, max(b1, c_f + int(4.0 * sr)))
        # Keep memory bounded for very long recordings: max 90s span centered before cut_sec
        if r1 - r0 > int(90.0 * sr):
            r0 = max(0, c_f - int(80.0 * sr))
            r1 = min(total_frames, c_f + int(10.0 * sr))
        af.seek(r0)
        pcm = af.read(r1 - r0, dtype="float64", always_2d=True)

    if pcm.shape[1] == 1:
        mid = pcm[:, 0]
        side = np.zeros_like(mid)
    else:
        mid = 0.5 * (pcm[:, 0] + pcm[:, 1])
        side = 0.5 * (pcm[:, 0] - pcm[:, 1])

    sos_vox = butter(4, [320.0, min(3000.0, sr * 0.45)], btype="bandpass", fs=sr, output="sos")
    vm = sosfiltfilt(sos_vox, mid)
    vs = sosfiltfilt(sos_vox, side)

    # Frame-level vocal-band RMS (0.5s hop) across body for relative reference
    hop = max(1, int(0.5 * sr))
    n_hops = len(vm) // hop
    if n_hops < 2:
        return {
            "cut_sec": round(float(cut_sec), 4),
            "vocal_mid_dbfs": -120.0,
            "center_dominance_db": 0.0,
            "body_vocal_p75_dbfs": -120.0,
            "pre_cut_drop_db": 0.0,
            "vocal_cutoff_risk": False,
            "reason": "short_span",
        }
    hop_rms_db = 20.0 * np.log10(
        np.sqrt(np.mean(vm[: n_hops * hop].reshape(n_hops, hop) ** 2, axis=1) + 1e-24)
    )
    active_hops = hop_rms_db[hop_rms_db > -55.0]
    body_p75_db = float(np.percentile(active_hops, 75)) if len(active_hops) else -120.0

    # Cut window: [cut_sec - window_sec, cut_sec + 0.5s]
    rel_c = max(0, min(len(vm), c_f - r0))
    win_lo = max(0, rel_c - w_f)
    win_hi = min(len(vm), rel_c + int(0.5 * sr))
    if win_hi <= win_lo + int(0.25 * sr):
        return {
            "cut_sec": round(float(cut_sec), 4),
            "vocal_mid_dbfs": -120.0,
            "center_dominance_db": 0.0,
            "body_vocal_p75_dbfs": round(body_p75_db, 2),
            "pre_cut_drop_db": 0.0,
            "vocal_cutoff_risk": False,
            "reason": "cut_out_of_bounds",
        }

    vm_cut_db = 20.0 * math.log10(math.sqrt(float(np.mean(vm[win_lo:win_hi] ** 2)) + 1e-24))
    vs_cut_db = 20.0 * math.log10(math.sqrt(float(np.mean(vs[win_lo:win_hi] ** 2)) + 1e-24))
    center_dom_db = vm_cut_db - vs_cut_db

    # Compare the final 0.75s immediately straddling cut_sec against the earlier part of the window
    tail_lo = max(win_lo, rel_c - int(0.75 * sr))
    tail_hi = min(len(vm), rel_c + int(0.25 * sr))
    tail_db = 20.0 * math.log10(math.sqrt(float(np.mean(vm[tail_lo:tail_hi] ** 2)) + 1e-24))
    pre_cut_drop_db = vm_cut_db - tail_db  # positive = vocal dropped/breathed right before cut!

    # Risk triggers when strong center-dominant vocal energy is active right at cut_sec
    # (near the track's own active vocal level, >= +5.5 dB center dominance, and no >= 4.5 dB breath/drop).
    is_active_vocal = bool(
        vm_cut_db >= -30.0
        and tail_db >= max(-30.0, body_p75_db - 4.0)
        and center_dom_db >= 5.5
        and pre_cut_drop_db < 4.5
    )
    return {
        "cut_sec": round(float(cut_sec), 4),
        "vocal_mid_dbfs": round(vm_cut_db, 2),
        "tail_vocal_dbfs": round(tail_db, 2),
        "center_dominance_db": round(center_dom_db, 2),
        "body_vocal_p75_dbfs": round(body_p75_db, 2),
        "pre_cut_drop_db": round(pre_cut_drop_db, 2),
        "vocal_cutoff_risk": is_active_vocal,
        "reason": "active_center_vocal_across_cut" if is_active_vocal else "clear_or_post_cadence",
    }


def read_chroma_profile(aural_path: str) -> dict | None:
    """Read pocket.harmony.chroma-profile/v1 record from an AURAL file if present."""
    with _reader(aural_path) as (db, _meta):
        row = db.execute(
            "SELECT value FROM records WHERE layer=? AND producer=? ORDER BY id LIMIT 1",
            (CHROMA_LAYER, CHROMA_PROFILE_PRODUCER),
        ).fetchone()
        if row is None:
            return None
        return json.loads(row["value"])


def compute_audio_span_chroma(
    audio_path: str,
    start_sec: float = 0.0,
    end_sec: float | None = None,
) -> dict:
    """Measure HPSS harmonic pitch-class chroma, top tonal hypotheses, and 55-2400 Hz tonal salience."""
    if not isinstance(audio_path, (str, Path)) or not str(audio_path).strip():
        raise PocketError("audio_path must be a non-empty file path")
    if isinstance(start_sec, bool) or not isinstance(start_sec, (int, float)) or not math.isfinite(start_sec) or start_sec < 0.0:
        raise PocketError("start_sec must be a finite number >= 0.0")
    if end_sec is not None and (
        isinstance(end_sec, bool) or not isinstance(end_sec, (int, float)) or not math.isfinite(end_sec) or end_sec < 0.0
    ):
        raise PocketError("end_sec must be a finite number >= 0.0")
    p = Path(audio_path).expanduser().resolve()
    if not p.is_file():
        raise PocketError(f"Audio path does not exist: {audio_path}")
    try:
        with sf.SoundFile(str(p)) as af:
            sr = int(af.samplerate)
            total_frames = int(af.frames)
            f0 = max(0, min(total_frames, round(max(0.0, float(start_sec)) * sr)))
            f1 = total_frames if end_sec is None else max(f0, min(total_frames, round(float(end_sec) * sr)))
            if f1 - f0 < 256:
                return {
                    "start_sec": round(f0 / float(sr), 4),
                    "end_sec": round(f1 / float(sr), 4),
                    "top_key": None,
                    "tonal_confidence": 0.0,
                    "tonal_rms_dbfs": -120.0,
                    "tonal_salient": False,
                    "pitch_class_profile": [0.0] * 12,
                    "tonal_hypotheses": [],
                    "hypothesis_margin": 0.0,
                    "mode_certainty": 0.0,
                    "active_pitch_cardinality": 0,
                    "effective_pitch_cardinality": 0.0,
                    "low_tonal_specificity": True,
                }
            af.seek(f0)
            pcm = af.read(f1 - f0, dtype="float64", always_2d=True)
    except (OSError, RuntimeError) as exc:
        raise PocketError(f"Cannot decode audio file {audio_path}: {exc}") from exc
    if not np.all(np.isfinite(pcm)):
        raise PocketError("Audio contains non-finite samples")

    mono = np.mean(pcm, axis=1)
    ds, ds_sr = _decimate_anti_aliased(mono, sr, target_sr=12000.0)
    if len(ds) >= 256:
        spec = np.fft.rfft(ds * np.hanning(len(ds)))
        freqs = np.fft.rfftfreq(len(ds), 1.0 / ds_sr)
        band = (freqs >= 55.0) & (freqs <= min(2400.0, ds_sr * 0.45))
        band_ms = float(2.0 * np.sum(np.abs(spec[band]) ** 2) / (max(1, len(ds)) ** 2 * 0.375))
        tonal_dbfs = round(10.0 * math.log10(max(band_ms, 1e-12)), 2)
    else:
        tonal_dbfs = -120.0

    chroma = _compute_chroma_vector(pcm, sr)
    hyps = estimate_tonal_hypotheses(chroma, top_k=3)
    top = hyps[0] if hyps else None
    conf = float(top["correlation"]) if top else 0.0
    salient = bool(top is not None and conf >= 0.38 and tonal_dbfs >= -45.0)
    spec = _tonal_specificity_metrics(chroma, hyps)
    return {
        "start_sec": round(f0 / float(sr), 4),
        "end_sec": round(f1 / float(sr), 4),
        "top_key": top["key"] if top else None,
        "tonal_confidence": conf,
        "tonal_rms_dbfs": tonal_dbfs,
        "tonal_salient": salient,
        "pitch_class_profile": [round(float(v), 6) for v in chroma],
        "tonal_hypotheses": hyps,
        "hypothesis_margin": spec["hypothesis_margin"],
        "mode_certainty": spec["mode_certainty"],
        "active_pitch_cardinality": spec["active_pitch_cardinality"],
        "effective_pitch_cardinality": spec["effective_pitch_cardinality"],
        "low_tonal_specificity": spec["low_tonal_specificity"],
    }


_ZOOM_SHORT_SPAN_SEC = 12.0
_ZOOM_NEIGHBORHOOD_BARS = 16
_ZOOM_NEIGHBORHOOD_SEC = 32.0
_SCALE_COVERAGE_MIN = 0.85


def _scale_root(label: str) -> int:
    """Pitch class of the relative-major root, i.e. the diatonic collection a key label lives in."""
    pc, mode = _parse_key(label)
    return (pc + 3) % 12 if mode == "min" else pc


def _diatonic_candidate_keys(chroma: np.ndarray, min_coverage: float = _SCALE_COVERAGE_MIN) -> list[dict]:
    """Every diatonic collection (as maj + relative min labels) holding >= ``min_coverage`` of active pitch-class energy.

    Sparse melodies (2-4 pitch classes) are compatible with many keys; this keeps all of them
    instead of letting one noisy Krumhansl correlation pick for them.
    """
    p = np.maximum(0.0, np.asarray(chroma, dtype=np.float64))
    if len(p) != 12 or float(np.sum(p)) <= 1e-12:
        return []
    active = np.where(p >= _ACTIVE_PEAK_FRACTION * float(np.max(p)), p, 0.0)
    active = active / float(np.sum(active))
    out: list[dict] = []
    for r in range(12):
        cov = float(np.dot(active, np.roll(_MAJ_SCALE_MASK, r)))
        if cov >= min_coverage:
            for key in (f"{PITCH_NAMES[r]} maj", f"{PITCH_NAMES[(r + 9) % 12]} min"):
                out.append({"key": key, "scale_coverage": round(cov, 4), "scale_root_pitch_class": r})
    out.sort(key=lambda item: -item["scale_coverage"])
    return out


def _sections_in_seconds(timeline: dict, origin_sec: float) -> list[dict]:
    bar_sec = float(timeline.get("bar_duration_sec") or 2.0)
    out = []
    for sec in timeline.get("section_keys", []):
        out.append(
            {
                **sec,
                "start_sec": round(origin_sec + int(sec["start_bar"]) * bar_sec, 4),
                "end_sec": round(origin_sec + int(sec["end_bar"]) * bar_sec, 4),
            }
        )
    return out


def _overlapping_sections(sections: list[dict], t0: float, t1: float) -> list[dict]:
    hit = [s for s in sections if s["end_sec"] > t0 and s["start_sec"] < t1]
    if hit or not sections:
        return hit
    mid = 0.5 * (t0 + t1)
    return [min(sections, key=lambda s: abs(0.5 * (s["start_sec"] + s["end_sec"]) - mid))]


def _distinct_key_signatures(sections: list[dict]) -> bool:
    cofs = sorted({_key_signature_cof(*_parse_key(s["key"])) for s in sections})
    return any(
        min(abs(a - b) % 12, 12 - (abs(a - b) % 12)) >= 2 for i, a in enumerate(cofs) for b in cofs[i + 1 :]
    )


def resolve_tonal_context_zoom_out(
    audio_path: str,
    start_sec: float = 0.0,
    end_sec: float | None = None,
    *,
    bpm: float | None = None,
    origin_sec: float = 0.0,
) -> dict:
    """Resolve a span's tonal context, zooming out when the local span is too sparse to name a key.

    A short or monophonic span (a solo melody on 2-4 pitch classes, a bare root+fifth drone) cannot
    separate major from minor, so a lone local Krumhansl pick is a weak hypothesis. When local
    specificity is low (or the span is under 12 s) this widens to a +/-16-bar (or +/-32 s without a
    BPM) neighborhood and to the whole-track harmonic timeline, keeps every diatonic collection that
    contains >= 85% of the local active pitch-class energy, and intersects those with the zoomed-out
    section keys. Result is a hypothesis only; it never authorizes an edit.
    """
    if not isinstance(audio_path, (str, Path)) or not str(audio_path).strip():
        raise PocketError("audio_path must be a non-empty file path")
    if isinstance(start_sec, bool) or not isinstance(start_sec, (int, float)) or not math.isfinite(start_sec) or start_sec < 0.0:
        raise PocketError("start_sec must be a finite number >= 0.0")
    if end_sec is not None and (
        isinstance(end_sec, bool)
        or not isinstance(end_sec, (int, float))
        or not math.isfinite(end_sec)
        or float(end_sec) <= float(start_sec)
    ):
        raise PocketError("end_sec must be a finite number > start_sec")
    if bpm is not None and (
        isinstance(bpm, bool) or not isinstance(bpm, (int, float)) or not math.isfinite(bpm) or not 20.0 <= float(bpm) <= 400.0
    ):
        raise PocketError("bpm must be null or a finite number in [20, 400]")
    if isinstance(origin_sec, bool) or not isinstance(origin_sec, (int, float)) or not math.isfinite(origin_sec) or origin_sec < 0.0:
        raise PocketError("origin_sec must be a finite number >= 0.0")

    p = Path(audio_path).expanduser().resolve()
    if not p.is_file():
        raise PocketError(f"Audio path does not exist: {audio_path}")
    try:
        info = sf.info(str(p))
    except (OSError, RuntimeError) as exc:
        raise PocketError(f"Cannot decode audio file {audio_path}: {exc}") from exc
    if info.samplerate <= 0 or info.frames <= 0:
        raise PocketError(f"Audio file is empty: {audio_path}")
    duration = float(info.frames) / float(info.samplerate)
    if float(start_sec) >= duration:
        raise PocketError("start_sec is at or beyond the end of the audio")
    if float(origin_sec) >= duration:
        raise PocketError("origin_sec is at or beyond the end of the audio")
    t0 = float(start_sec)
    t1 = duration if end_sec is None else max(t0, min(duration, float(end_sec)))

    local = compute_audio_span_chroma(str(p), t0, t1)
    needs_zoom = bool(local["low_tonal_specificity"] or (t1 - t0) < _ZOOM_SHORT_SPAN_SEC)
    local_chroma = np.array(local["pitch_class_profile"], dtype=np.float64)
    candidates = _diatonic_candidate_keys(local_chroma)

    zoom_level = "local"
    zoom_chroma = local_chroma
    neighborhood: dict | None = None
    timeline: dict | None = None
    sections: list[dict] = []
    governing: dict | None = None
    spans_modulation = False
    intersection_empty = False
    neighborhood_span = None

    if needs_zoom:
        pad = (
            _ZOOM_NEIGHBORHOOD_BARS * 4.0 * 60.0 / float(bpm)
            if (bpm is not None and 40.0 <= float(bpm) <= 240.0)
            else _ZOOM_NEIGHBORHOOD_SEC
        )
        n0, n1 = max(0.0, t0 - pad), min(duration, t1 + pad)
        neighborhood_span = [round(n0, 4), round(n1, 4)]
        neighborhood = compute_audio_span_chroma(str(p), n0, n1)
        try:
            pcm, rate = sf.read(str(p), dtype="float32", always_2d=True)
        except (OSError, RuntimeError) as exc:
            raise PocketError(f"Cannot decode audio file {audio_path}: {exc}") from exc
        if not np.all(np.isfinite(pcm)):
            raise PocketError("Audio contains non-finite samples")
        timeline = compute_harmonic_timeline(pcm, int(rate), bpm=bpm, origin_sec=origin_sec)
        del pcm
        sections = _sections_in_seconds(timeline, origin_sec)

        nb_chroma = np.array(neighborhood["pitch_class_profile"], dtype=np.float64)
        if not neighborhood["low_tonal_specificity"]:
            zoom_level, zoom_chroma = "neighborhood", nb_chroma
        else:
            zoom_level = "full_timeline"
            consensus = np.array(timeline.get("consensus_chroma") or [0.0] * 12, dtype=np.float64)
            zoom_chroma = consensus if float(np.sum(consensus)) > 1e-12 else nb_chroma

        local_sections = _overlapping_sections(sections, t0, t1)
        if local_sections:
            governing = max(
                local_sections,
                key=lambda s: (min(s["end_sec"], t1) - max(s["start_sec"], t0), s["correlation"]),
            )
            spans_modulation = bool(len(local_sections) >= 2 and _distinct_key_signatures(local_sections))

        # Intersect sparse-note-compatible diatonic collections with the zoomed-out section keys:
        # prefer sections near the span; fall back to every section only if none of those match.
        near = _overlapping_sections(sections, neighborhood_span[0], neighborhood_span[1])
        for ctx in (near, sections):
            ctx_roots = {_scale_root(s["key"]) for s in ctx}
            if candidates and ctx_roots:
                kept = [c for c in candidates if c["scale_root_pitch_class"] in ctx_roots]
                if kept:
                    candidates = kept
                    intersection_empty = False
                    break
                intersection_empty = True

    zoom_hyps = estimate_tonal_hypotheses(zoom_chroma, top_k=24)
    by_key = {h["key"]: h for h in zoom_hyps}
    nb_by_key: dict[str, dict] = {}
    if zoom_level == "full_timeline" and neighborhood is not None:
        # The whole-track consensus can sit far from a modulating span; also weigh the neighborhood.
        nb_by_key = {
            h["key"]: h
            for h in estimate_tonal_hypotheses(
                np.array(neighborhood["pitch_class_profile"], dtype=np.float64), top_k=24
            )
        }

    def _score(key: str) -> float:
        z = float(by_key[key]["correlation"])
        return 0.5 * (z + float(nb_by_key[key]["correlation"])) if key in nb_by_key else z

    resolved_top: str | None = None
    resolved_conf = 0.0
    basis = "none"
    scored_candidates = [c for c in candidates if c["key"] in by_key]
    if scored_candidates:
        resolved_top = max(scored_candidates, key=lambda c: _score(c["key"]))["key"]
        resolved_conf = _score(resolved_top)
        basis = "diatonic_candidates_intersected_with_sections" if needs_zoom else "diatonic_candidates_local"
    elif governing is not None:
        # Dense/chromatic local material fits no single diatonic collection: defer to the section key.
        resolved_top = governing["key"]
        resolved_conf = float(governing["correlation"])
        basis = "governing_section_key"
    elif zoom_hyps:
        resolved_top = zoom_hyps[0]["key"]
        resolved_conf = float(zoom_hyps[0]["correlation"])
        basis = "zoom_hypothesis"
    resolved_conf = max(0.0, resolved_conf)
    low_final = bool(zoom_hyps[0]["low_tonal_specificity"]) if zoom_hyps else True

    return {
        "schema": TONAL_ZOOM_SCHEMA,
        "audio_path": str(p),
        "start_sec": round(t0, 4),
        "end_sec": round(t1, 4),
        "local_chroma": local,
        "neighborhood_span_sec": neighborhood_span,
        "neighborhood_chroma": neighborhood,
        "zoom_level_used": zoom_level,
        "resolved_top_key": resolved_top,
        "resolved_confidence": round(resolved_conf, 4),
        "resolution_basis": basis,
        "candidate_keys": [
            {**c, "zoom_correlation": by_key[c["key"]]["correlation"] if c["key"] in by_key else None}
            for c in candidates
        ],
        "candidate_intersection_empty": intersection_empty,
        "governing_section_key": governing["key"] if governing else None,
        "governing_section": governing,
        "spans_internal_modulation": spans_modulation,
        "timeline_modulation_detected": bool(timeline["modulation_detected"]) if timeline else None,
        "timeline_consensus_hypotheses": list(timeline["consensus_hypotheses"]) if timeline else [],
        "zoom_hypotheses": zoom_hyps[:3],
        "low_tonal_specificity": bool(local["low_tonal_specificity"]),
        "low_tonal_specificity_after_zoom": low_final,
        "evidence_status": "hypothesis",
        "automatic_edit_authorized": False,
    }


def aural_harmonic_compatibility(*, aural_path_a: str, aural_path_b: str) -> dict:
    """Compare tonal centers, chroma cosine similarity, and direct acoustic dissonance between two AURAL editions."""
    p_a = str(Path(aural_path_a).expanduser().resolve())
    p_b = str(Path(aural_path_b).expanduser().resolve())
    prof_a = read_chroma_profile(p_a)
    prof_b = read_chroma_profile(p_b)
    if prof_a is None or prof_b is None:
        raise PocketError(
            "Both AURAL files require a pocket.harmony.chroma-profile/v1 record (use profile='dj_prep')"
        )
    vec_a = np.array(prof_a["pitch_class_profile"], dtype=np.float64)
    vec_b = np.array(prof_b["pitch_class_profile"], dtype=np.float64)
    denom = float(np.linalg.norm(vec_a) * np.linalg.norm(vec_b))
    cosine = round(float(np.dot(vec_a, vec_b) / denom), 4) if denom > 1e-12 else 0.0
    key_a = prof_a.get("top_key")
    key_b = prof_b.get("top_key")
    rel = classify_harmonic_relation(key_a, key_b) if (key_a and key_b) else None
    diss = assess_chroma_dissonance(vec_a, vec_b)
    return {
        "schema": COMPATIBILITY_SCHEMA,
        "aural_path_a": p_a,
        "aural_path_b": p_b,
        "chroma_cosine_similarity": cosine,
        "tonal_confidence_a": prof_a.get("tonal_confidence", 0.0),
        "tonal_confidence_b": prof_b.get("tonal_confidence", 0.0),
        "harmonic_relation": rel,
        "acoustic_dissonance": diss,
        "automatic_edit_authorized": False,
    }


def __getattr__(name: str):
    if name == "aural_layer_audit":
        from .aural_handoff import aural_layer_audit as _aural_layer_audit

        globals()[name] = _aural_layer_audit
        return _aural_layer_audit
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
