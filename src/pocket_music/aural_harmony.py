# SPDX-License-Identifier: AGPL-3.0-only
"""Whole-track HPSS harmonic chroma, beat-synchronous chord/key timelines, and direct overlap dissonance."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.ndimage import median_filter

from .aural_signal import validate_preloaded_pcm
from .aural_store import _reader
from .errors import PocketError

CHROMA_LAYER = "harmony.chroma"
CHROMA_PROFILE_PRODUCER = "pocket.harmony.chroma-profile/v1"
COMPATIBILITY_SCHEMA = "pocket.aural-harmonic-compatibility/v1"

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

# Krumhansl-Schmuckler tonal hierarchy templates (universal pitch-class reference).
_MAJ_PROF = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88], dtype=np.float64)
_MIN_PROF = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17], dtype=np.float64)
_MAJ_SCALE_MASK = np.array([1, 0, 1, 0, 1, 1, 0, 1, 0, 1, 0, 1], dtype=np.float64)
_TRIAD_MAJ = np.array([1.0, 0.0, 0.0, 0.0, 0.85, 0.0, 0.0, 0.90, 0.0, 0.0, 0.0, 0.0], dtype=np.float64)
_TRIAD_MIN = np.array([1.0, 0.0, 0.0, 0.85, 0.0, 0.0, 0.0, 0.90, 0.0, 0.0, 0.0, 0.0], dtype=np.float64)

_COF_MAJ_POS = {0: 0, 7: 1, 2: 2, 9: 3, 4: 4, 11: 5, 6: 6, 1: -5, 8: -4, 3: -3, 10: -2, 5: -1}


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
    """Compute harmonic-only (HPSS horizontal median-filtered), bin-mean, log-compressed chroma frames.

    Returns (times_sec, chromas[n_frames, 12]) where each row is non-negative and L1-normalized.
    """
    mono = np.mean(pcm, axis=1) if pcm.ndim == 2 else pcm.astype(np.float64, copy=False)
    if len(mono) < 256:
        return np.zeros(0, dtype=np.float64), np.zeros((0, 12), dtype=np.float64)

    stride = max(1, round(rate / 12000.0))
    ds = mono[::stride]
    ds_sr = rate / float(stride)
    win = min(8192, len(ds))
    if win < 256:
        return np.zeros(0, dtype=np.float64), np.zeros((0, 12), dtype=np.float64)
    hop = max(512, win // 4)
    starts = list(range(0, max(1, len(ds) - win + 1), hop))
    if len(starts) > max_frames:
        idx = np.linspace(0, len(starts) - 1, max_frames, dtype=int)
        starts = [starts[int(i)] for i in idx]

    freqs = np.fft.rfftfreq(win, 1.0 / ds_sr)
    valid = (freqs >= f_lo) & (freqs <= min(f_hi, ds_sr * 0.45))
    if not np.any(valid):
        return np.zeros(0, dtype=np.float64), np.zeros((0, 12), dtype=np.float64)
    f_sel = freqs[valid]
    pc = np.round(69.0 + 12.0 * np.log2(np.maximum(f_sel, 1e-6) / 440.0)).astype(int) % 12
    hann = np.hanning(win)

    n_f = len(starts)
    spec = np.empty((len(f_sel), n_f), dtype=np.float64)
    times = np.empty(n_f, dtype=np.float64)
    for j, s0 in enumerate(starts):
        seg = ds[s0 : s0 + win]
        times[j] = (s0 + 0.5 * win) / ds_sr
        if len(seg) < win:
            spec[:, j] = 0.0
        else:
            spec[:, j] = np.abs(np.fft.rfft(seg * hann))[valid]

    # Horizontal median filter suppresses percussive kick/snare/clap impulses while keeping sustained harmony.
    if n_f >= 5:
        h_spec = median_filter(spec, size=(1, min(7, n_f)))
    else:
        h_spec = spec

    scale_ref = max(float(np.percentile(h_spec, 95)), 1e-9)
    h_log = np.log1p(12.0 * h_spec / scale_ref)

    # Mean per pitch class eliminates FFT bin-density bias across octaves.
    pc_masks = [pc == k for k in range(12)]
    chromas = np.zeros((n_f, 12), dtype=np.float64)
    for k in range(12):
        if np.any(pc_masks[k]):
            chromas[:, k] = np.mean(h_log[pc_masks[k]], axis=0)

    # Remove broadband floor per frame and L1-normalize.
    chromas = np.maximum(0.0, chromas - np.min(chromas, axis=1, keepdims=True))
    row_sums = np.sum(chromas, axis=1, keepdims=True)
    nonzero = row_sums[:, 0] > 1e-12
    chromas[nonzero] /= row_sums[nonzero]
    return times, chromas


def _compute_chroma_vector(pcm: np.ndarray, rate: int) -> np.ndarray:
    """Whole-span HPSS harmonic-only, bin-density-normalized chroma vector (L2-normalized)."""
    _times, frames = _compute_hpss_frame_chromas(pcm, rate)
    if len(frames) == 0:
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
    out = []
    for rank, item in enumerate(scored[:top_k], start=1):
        out.append({"rank": rank, **item})
    return out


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
    key_votes: dict[str, float] = {}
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
                    key_votes[top["key"]] = key_votes.get(top["key"], 0.0) + float(top["correlation"])

    # Whole-track harmonic profile weighted across all bars (resistant to single-bar melody spikes).
    if bar_vecs:
        consensus = np.median(np.vstack(bar_vecs), axis=0)
        if float(np.linalg.norm(consensus)) <= 1e-12:
            consensus = np.mean(np.vstack(bar_vecs), axis=0)
        consensus /= max(float(np.linalg.norm(consensus)), 1e-12)
    else:
        consensus = np.mean(frames, axis=0)
        consensus /= max(float(np.linalg.norm(consensus)), 1e-12)

    consensus_hyps = estimate_tonal_hypotheses(consensus, top_k=3)
    # Check if two distinct key-signature regions each hold >= 25% of section votes.
    total_vote = sum(key_votes.values())
    distinct_strong = [
        k for k, v in sorted(key_votes.items(), key=lambda x: -x[1]) if total_vote > 0 and v / total_vote >= 0.25
    ]
    modulation_detected = False
    if len(distinct_strong) >= 2:
        rel = classify_harmonic_relation(distinct_strong[0], distinct_strong[1])
        modulation_detected = rel["cof_distance"] >= 2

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


def classify_harmonic_relation(key_a: str, key_b: str) -> dict:
    """Classify the universal harmonic relation and tension level between two tonal centers."""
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


def assess_chroma_dissonance(pcp_a: list[float] | np.ndarray, pcp_b: list[float] | np.ndarray) -> dict:
    """Measure label-free acoustic dissonance between two overlapping pitch-class distributions.

    Combines shared 7-note diatonic scale coverage (can both tracks live inside one diatonic
    collection?) with excess simultaneous minor-2nd (+/- 1 semitone) clash energy.
    """
    va = np.maximum(0.0, np.asarray(pcp_a, dtype=np.float64))
    vb = np.maximum(0.0, np.asarray(pcp_b, dtype=np.float64))
    sa, sb = float(np.sum(va)), float(np.sum(vb))
    if sa <= 1e-12 or sb <= 1e-12:
        return {
            "shared_diatonic_fit": 1.0,
            "cross_semitone_roughness": 0.0,
            "excess_roughness": 0.0,
            "acoustic_clash": False,
        }
    pa = va / sa
    pb = vb / sb
    combined = 0.5 * (pa + pb)
    best_diatonic = max(float(np.dot(combined, np.roll(_MAJ_SCALE_MASK, r))) for r in range(12))

    def _rough(x: np.ndarray, y: np.ndarray) -> float:
        return float(sum(x[k] * (y[(k - 1) % 12] + y[(k + 1) % 12]) for k in range(12)))

    cross_r = _rough(pa, pb)
    self_r = 0.5 * (_rough(pa, pa) + _rough(pb, pb))
    excess_r = cross_r - self_r
    # Acoustic clash triggers when the combined harmonic content either breaks a single 7-note
    # diatonic collection with excess minor-2nd beating OR drives heavy simultaneous minor-2nd grinding.
    acoustic_clash = bool(
        (best_diatonic < 0.78 and excess_r > 0.035)
        or (excess_r > 0.12 and best_diatonic < 0.90)
    )
    return {
        "shared_diatonic_fit": round(best_diatonic, 4),
        "cross_semitone_roughness": round(cross_r, 4),
        "excess_roughness": round(excess_r, 4),
        "acoustic_clash": acoustic_clash,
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
    p = Path(audio_path).expanduser().resolve()
    if not p.is_file():
        raise PocketError(f"Audio path does not exist: {audio_path}")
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
            }
        af.seek(f0)
        pcm = af.read(f1 - f0, dtype="float64", always_2d=True)

    mono = np.mean(pcm, axis=1)
    stride = max(1, round(sr / 12000.0))
    ds = mono[::stride]
    ds_sr = sr / float(stride)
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
    return {
        "start_sec": round(f0 / float(sr), 4),
        "end_sec": round(f1 / float(sr), 4),
        "top_key": top["key"] if top else None,
        "tonal_confidence": conf,
        "tonal_rms_dbfs": tonal_dbfs,
        "tonal_salient": salient,
        "pitch_class_profile": [round(float(v), 6) for v in chroma],
        "tonal_hypotheses": hyps,
    }


def aural_harmonic_compatibility(*, aural_path_a: str, aural_path_b: str) -> dict:
    """Compare tonal centers, chroma cosine similarity, and direct acoustic dissonance between two AURAL editions."""
    p_a = str(Path(aural_path_a).expanduser().resolve())
    p_b = str(Path(aural_path_b).expanduser().resolve())
    prof_a = read_chroma_profile(p_a)
    prof_b = read_chroma_profile(p_b)
    if prof_a is None or prof_b is None:
        raise PocketError("Both AURAL files require a pocket.harmony.chroma-profile/v1 record (use profile='dj_prep')")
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
