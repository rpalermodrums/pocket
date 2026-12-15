# SPDX-License-Identifier: AGPL-3.0-only
"""Verify co-rendered master/deck prints and examine attributed handoff cues."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from itertools import combinations, pairwise
from pathlib import Path
from typing import NamedTuple

import numpy as np
import soundfile as sf
from scipy.ndimage import gaussian_filter1d, median_filter
from scipy.signal import butter, hilbert, sosfilt, sosfiltfilt

from .assets import sha256_file
from .aural_harmony import (
    assess_chroma_dissonance,
    classify_harmonic_relation,
    compute_audio_span_chroma,
    estimate_tonal_hypotheses,
)
from .errors import PocketError

_METHOD = "pocket.handoff-band-envelope/v1"
_METHOD_V2 = "pocket.handoff-band-envelope/v2"
_BANDS = {"low": (32, 170), "upper": (1800, 7500)}
_FOUR_BANDS = {
    "sub_kick": (32, 170),
    "low_mid": (180, 500),
    "vocal_lead": (1000, 4000),
    "hi_hat_air": (4800, 12000),
}
_BAND_PROFILES = {"v1": _BANDS, "four_band": _FOUR_BANDS}
_QUIET = 1e-6  # mean square at -60 dBFS
_ACTIVE_KICK_PEAK_DB = -45.0
_ACTIVE_CELL_DB = -55.0
_OWNER_MARGIN_DB = 3.0
_CROSSING_FRACTION = 0.06
_KICK_PRE_LPF_HZ = 150.0
_KICK_PRE_LPF_ORDER = 8
_KICK_DOM_LOW_HZ = (45.0, 125.0)
_KICK_DOM_MID_HZ = (175.0, 800.0)
_KICK_LOW_OVER_MID_MIN_DB = -6.0
_KICK_TRANSIENT_MIN_RISE_DB = 3.0
_KICK_TRANSIENT_MIN_DECAY_DB = 2.0
_KICK_EDGE_MIN_DECAY_DB = 6.0
_VOCAL_LEAD_ACTIVE_DB = -38.0
_AUX_LANE_IDS = frozenset({"aux", "vocals"})
_LAYER_AUDIT_SCHEMA = "pocket.aural-layer-audit/v1"


class _Manifest(NamedTuple):
    folder: Path
    data: dict
    prints: list
    cue: dict
    digest: str


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise PocketError(f"Handoff {name} must be a nonempty string")
    return value


def _frame(value, name):
    if type(value) is not int or not -(2**63) <= value < 2**63:
        raise PocketError(f"Handoff {name} must be a signed integer frame")
    return value


def _load_manifest_data(manifest_path):
    path = Path(_text(manifest_path, "manifest path")).expanduser().resolve()
    data = path.read_bytes()
    manifest = json.loads(data)
    if not isinstance(manifest, dict) or manifest.get("schema") != "pocket.aural-handoff-manifest/v1":
        raise PocketError("Expected a pocket.aural-handoff-manifest/v1 document")
    for field in ("clock_id", "rendition", "alignment_producer"):
        _text(manifest.get(field), field)
    rate = _frame(manifest.get("sample_rate"), "sample_rate")
    if rate <= 340:
        raise PocketError("Handoff requires a sample rate above the low band's Nyquist limit (340 Hz)")
    if manifest.get("deck_gain_basis") != "common_print_gain":
        raise PocketError("Deck comparisons require explicitly declared common_print_gain")
    decks = manifest.get("decks")
    if not isinstance(decks, list) or len(decks) < 2:
        raise PocketError("Handoff requires at least two physical deck prints")
    prints = [manifest.get("master"), *decks]
    ids = set()
    for item in prints:
        if not isinstance(item, dict):
            raise PocketError("Each master or deck must be a print descriptor")
        identifier = _text(item.get("id"), "print id")
        if identifier in ids:
            raise PocketError("Master and deck ids must be distinct")
        ids.add(identifier)
        if item.get("clock_id") != manifest["clock_id"] or item.get("rendition") != manifest["rendition"]:
            raise PocketError("Every print must belong to the declared clock and rendition")
        _frame(item.get("origin_frame"), "origin_frame")
        _text(item.get("path"), "print path")
        if not re.fullmatch("[0-9a-f]{64}", _text(item.get("sha256"), "print SHA-256")):
            raise PocketError("Each print needs its expected lowercase encoded SHA-256")

    cues = manifest.get("cues")
    if not isinstance(cues, list) or not cues:
        raise PocketError("Handoff requires at least one attributed cue")
    lookup = {}
    deck_ids = {item["id"] for item in decks}
    cue_fields = (
        "id",
        "frame",
        "producer",
        "label",
        "expected_low_before",
        "expected_low_after",
        "overlap_bounds",
        "lead_deck_id",
    )
    cleaned_cues = []
    for entry in cues:
        if not isinstance(entry, dict):
            raise PocketError("Expected a cue object")
        key = _text(entry.get("id"), "cue id")
        if key in lookup:
            raise PocketError("Cue ids must be distinct")
        _frame(entry.get("frame"), "cue frame")
        _text(entry.get("producer"), "cue producer")
        for field in ("expected_low_before", "expected_low_after", "lead_deck_id"):
            if entry.get(field) is not None and entry[field] not in deck_ids:
                raise PocketError(f"Handoff {field} must name a physical deck")
        if "overlap_bounds" in entry and entry["overlap_bounds"] is not None:
            ob = entry["overlap_bounds"]
            if (
                not isinstance(ob, list)
                or len(ob) != 2
                or any(type(v) is not int for v in ob)
                or ob[0] >= ob[1]
            ):
                raise PocketError("Cue overlap_bounds must be a [start_frame, end_frame] integer pair")
        if "label" in entry:
            _text(entry["label"], "cue label")
        if len(entry["producer"]) > 160 or len(entry.get("label", entry["id"])) > 4096:
            raise PocketError("Cue producer or label exceeds the AURAL annotation vocabulary")
        cleaned = {k: entry[k] for k in cue_fields if k in entry}
        lookup[key] = cleaned
        cleaned_cues.append(cleaned)
    return path.parent, manifest, prints, lookup, cleaned_cues, hashlib.sha256(data).hexdigest()


def _manifest(manifest_path, cue_id):
    folder, manifest, prints, lookup, cleaned_cues, digest = _load_manifest_data(manifest_path)
    if cue_id is None and len(cleaned_cues) == 1:
        cue = cleaned_cues[0]
    elif isinstance(cue_id, str) and cue_id in lookup:
        cue = lookup[cue_id]
    else:
        raise PocketError("Select an existing cue_id for this handoff")
    return _Manifest(folder, manifest, prints, cue, digest)


def _stamp(stream):
    st = os.fstat(stream.fileno())
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _read_print_range(folder, item, rate, start_clock, end_clock, verified):
    """Verify encoded SHA-256 (cached per open-file stamp) and decode [start_clock, end_clock)."""
    path = folder / Path(item["path"]).expanduser()
    local_start = start_clock - item["origin_frame"]
    local_end = end_clock - item["origin_frame"]
    length = local_end - local_start
    with path.open("rb") as stream:
        stamp = _stamp(stream)
        if stamp not in verified:
            verified[stamp] = hashlib.file_digest(stream, "sha256").hexdigest()
        if verified[stamp] != item["sha256"]:
            raise PocketError(f"Handoff encoded SHA-256 mismatch for print {item['id']}")
        stream.seek(0)
        with sf.SoundFile(stream) as audio:
            if audio.samplerate != rate:
                raise PocketError(f"Print {item['id']} has a different sample clock rate")
            if local_start < 0 or local_end > audio.frames:
                raise PocketError(
                    f"Print {item['id']} lacks the requested analysis context [{local_start}, {local_end})"
                )
            audio.seek(local_start)
            pcm = audio.read(length, dtype="float64", always_2d=True)
            if len(pcm) != length or not np.all(np.isfinite(pcm)):
                raise PocketError(f"Print {item['id']} contains incomplete or nonfinite audio")
            info = {k: item[k] for k in ("id", "origin_frame", "sha256")}
            info.update(frames=audio.frames, channels=audio.channels)
        if _stamp(stream) != stamp:
            raise PocketError(f"Print {item['id']} changed during handoff analysis")
    return info, pcm


def _read_print(folder, item, rate, cue, radius, verified):
    info, pcm = _read_print_range(folder, item, rate, cue - radius, cue + radius, verified)
    info["cue_source_frame"] = cue - item["origin_frame"]
    return info, pcm


def _db(power):
    return 10 * math.log10(power) if power > 0 else None


def _coherence(pcms, center, rate):
    # Common linear deck gains can coexist with a different overall master gain.
    radius = round(rate / 4)
    passages = [x[center - radius : center + radius] for x in pcms]
    mix = passages[0] - passages[0].mean(axis=0)
    summed = np.sum(passages[1:], axis=0)
    summed -= summed.mean(axis=0)
    master_power = float(np.mean(mix**2))
    sum_power = float(np.mean(summed**2))
    if max(master_power, sum_power) < _QUIET:
        return {"status": "quiet", "zero_lag_correlation": None}
    if min(master_power, sum_power) == 0:
        raise PocketError(
            "Active audio without a matching master or deck sum; common-clock comparison unsupported"
        )
    corr = float(np.clip(np.mean(mix * summed) / math.sqrt(master_power * sum_power), -1, 1))
    if corr < 0.50:
        raise PocketError(
            f"Master and deck sum do not corroborate the declared local alignment (r={corr:.3f})"
        )
    return {"status": "locally_supported", "zero_lag_correlation": corr}


def _band_readback(samples, rate, center, cue, edges, limits):
    if limits[1] >= rate / 2:
        return {"status": "outside_source_bandwidth"}
    sos = butter(2, limits, btype="bandpass", fs=rate, output="sos")
    y = sosfiltfilt(sos, samples, axis=0)
    # Average energy over channels; antiphase stereo retains its full power.
    power = np.mean(y**2, axis=1)

    def mean_power(left, right):
        return float(np.mean(power[center + round(left * rate / 1000) : center + round(right * rate / 1000)]))

    cells = np.array([power[center + a : center + b].mean() for a, b in pairwise(edges)])
    peak = float(cells.max())
    threshold = max(_QUIET, _CROSSING_FRACTION * peak)

    def landmark(i):
        frame = int((edges[i] + edges[i + 1]) // 2)
        return {
            "offset_frames": frame,
            "offset_ms": 1000 * frame / rate,
            "clock_frame": cue + frame,
            "bin_offset_frames": [int(edges[i]), int(edges[i + 1])],
        }

    above = np.flatnonzero(cells >= threshold)
    crossing, rise = None, None
    if not len(above):
        status = "below_floor"
    else:
        status = "already_active" if above[0] == 0 else "crossing"
        if above[0] > 0:
            crossing = landmark(above[0])
        increases = np.diff(cells)
        i = int(np.argmax(increases)) + 1
        if increases[i - 1] >= threshold:
            rise = landmark(i)
    return {
        "status": status,
        "pre_dbfs": _db(mean_power(-155, -45)),
        "post_dbfs": _db(mean_power(42, 152)),
        "peak_bin_dbfs": _db(peak),
        "threshold_dbfs": _db(threshold),
        "first_crossing": crossing,
        "strongest_rise": rise,
    }


def _ownership(levels, band_key, field, expected=None):
    ranked = sorted(
        (
            (value[band_key][field], k)
            for k, value in levels.items()
            if band_key in value and value[band_key].get(field) is not None
        ),
        reverse=True,
    )
    margin = ranked[0][0] - ranked[1][0] if len(ranked) >= 2 else None
    owner = None
    if not ranked or ranked[0][0] < -60:
        status = "quiet"
    elif margin is not None and margin < _OWNER_MARGIN_DB:
        status = "shared_or_unresolved"
    else:
        status, owner = "dominant", ranked[0][1]
    agreement = (
        "no_expectation"
        if expected is None
        else "unresolved"
        if owner is None
        else ("matches" if owner == expected else "differs")
    )
    return {
        "status": status,
        "dominant_deck": owner,
        "runner_up_margin_db": margin,
        "expected_deck": expected,
        "comparison": agreement,
    }


def _sos_filter(sos: np.ndarray, pcm: np.ndarray, *, zero_phase: bool = True) -> np.ndarray:
    if zero_phase and len(pcm) > 40:
        return sosfiltfilt(sos, pcm, axis=0)
    return sosfilt(sos, pcm, axis=0)


def _rms_dbfs(arr: np.ndarray) -> float:
    if len(arr) == 0:
        return -120.0
    ms = float(np.mean(np.square(arr, dtype=np.float64)))
    return 10.0 * math.log10(max(ms, 1e-12))


def _moving_mean_1d(x: np.ndarray, width: int) -> np.ndarray:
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


def _kick_transient_low_over_mid(pcm: np.ndarray, frame: int, rate: int) -> tuple[float, float]:
    """Return baseline-subtracted transient (excess_low_dbfs, low_over_mid_db) at a kick candidate."""
    if len(pcm) < 64 or rate <= 250:
        return -120.0, 0.0
    win_f = min(len(pcm), max(64, round(0.070 * rate)))
    nfft = 1 << max(8, (win_f * 2 - 1).bit_length())
    hann = np.hanning(win_f)[:, None]
    win_pow = max(float(np.sum(hann[:, 0] ** 2)), 1e-12)
    freqs = np.fft.rfftfreq(nfft, 1.0 / rate)
    m_low = (freqs >= _KICK_DOM_LOW_HZ[0]) & (freqs <= _KICK_DOM_LOW_HZ[1])
    mid_lo = 155.0
    mid_split_hz = 240.0
    mid_hi = min(_KICK_DOM_MID_HZ[1], 0.48 * rate)
    m_mid = (freqs >= mid_lo) & (freqs <= mid_hi)
    m_mid_lo = m_mid & (freqs < mid_split_hz)
    m_mid_hi = m_mid & (freqs >= mid_split_hz)

    def _ch_rms_spec(s0: int) -> np.ndarray:
        seg = pcm[s0 : s0 + win_f] * hann
        return np.sqrt(np.mean(np.abs(np.fft.rfft(seg, n=nfft, axis=0)) ** 2, axis=1))

    o0 = max(0, min(len(pcm) - win_f, frame - round(0.015 * rate)))
    sp_on = _ch_rms_spec(o0)
    bases: list[np.ndarray] = []
    pre_s = frame - round(0.085 * rate)
    if pre_s >= 0 and pre_s + win_f <= len(pcm):
        bases.append(_ch_rms_spec(pre_s))
    tail_s = frame + round(0.070 * rate)
    if tail_s + win_f <= len(pcm):
        bases.append(_ch_rms_spec(tail_s))
    scale = 2.0 / (nfft * win_pow)
    if bases:
        base_sp = np.minimum(bases[0], bases[1]) if len(bases) == 2 else bases[0]
        ex = np.maximum(0.0, sp_on - base_sp)
        ex_low_ms = float(np.sum(ex[m_low] ** 2)) * scale if np.any(m_low) else 0.0
        ex_mid_lo_ms = float(np.sum(ex[m_mid_lo] ** 2)) * scale if np.any(m_mid_lo) else 0.0
        if np.any(m_mid_hi):
            on_hi_ms = float(np.sum(sp_on[m_mid_hi] ** 2)) * scale
            base_hi_ms = min(float(np.sum(b[m_mid_hi] ** 2)) * scale for b in bases)
            ex_mid_hi_ms = max(0.0, on_hi_ms - base_hi_ms)
        else:
            ex_mid_hi_ms = 0.0
        ex_mid_ms = ex_mid_lo_ms + ex_mid_hi_ms
    else:
        ex_low_ms = float(np.sum(sp_on[m_low] ** 2)) * scale if np.any(m_low) else 0.0
        ex_mid_ms = float(np.sum(sp_on[m_mid] ** 2)) * scale if np.any(m_mid) else 0.0
    ex_low_db = 10.0 * math.log10(max(ex_low_ms, 1e-12))
    lom_db = 10.0 * math.log10(max(ex_low_ms, 1e-12) / max(ex_mid_ms, 1e-12))
    return ex_low_db, lom_db


def _detect_physical_kicks(pcm: np.ndarray, rate: int) -> tuple[list[int], dict[str, int]]:
    from .aural_drum_grid import _detect_band_attacks

    if len(pcm) < max(32, round(rate * 0.05)) or rate <= 250:
        return [], {"raw_candidates": 0, "rejected_mid_dominant": 0, "rejected_non_transient": 0}

    lpf_hz = min(_KICK_PRE_LPF_HZ, 0.45 * rate)
    sos_lp = butter(_KICK_PRE_LPF_ORDER, lpf_hz, btype="lowpass", fs=rate, output="sos")
    lp_pcm = sosfilt(sos_lp, pcm, axis=0)
    events = _detect_band_attacks(lp_pcm, rate, "kick_attack", _KICK_DOM_LOW_HZ)
    active = [e for e in events if e["peak_dbfs"] >= _ACTIVE_KICK_PEAK_DB]
    if not active:
        return [], {"raw_candidates": 0, "rejected_mid_dominant": 0, "rejected_non_transient": 0}

    sos_low = butter(4, list(_KICK_DOM_LOW_HZ), btype="bandpass", fs=rate, output="sos")
    y_low = _sos_filter(sos_low, pcm, zero_phase=True)
    p_low = np.mean(y_low**2, axis=1)
    sm_win = max(1, round(0.020 * rate))
    p_low_sm = _moving_mean_1d(p_low, sm_win)
    y_low_ca = sosfilt(sos_low, pcm, axis=0)
    p_low_ca = np.mean(y_low_ca**2, axis=1)
    p_low_ca_sm = _moving_mean_1d(p_low_ca, sm_win)

    has_mid_band = rate > 520
    pre_far = round(0.065 * rate)
    pre_near = round(0.015 * rate)
    post_frames = round(0.045 * rate)
    tail_near = round(0.070 * rate)
    tail_far = round(0.130 * rate)
    min_pre_len = max(8, round(0.015 * rate))
    min_tail_len = max(8, round(0.020 * rate))
    short_post = round(0.035 * rate)
    short_excl = round(0.025 * rate)
    short_trail = round(0.025 * rate)

    accepted: list[int] = []
    rejected_mid = 0
    rejected_transient = 0
    for ev in active:
        frame = int(ev["frame"])
        post0 = frame
        post1 = min(len(pcm), frame + post_frames)
        if post1 <= post0:
            rejected_transient += 1
            continue
        pre0 = max(0, frame - pre_far)
        pre1 = max(0, frame - pre_near)
        tail0 = min(len(pcm), frame + tail_near)
        tail1 = min(len(pcm), frame + tail_far)
        has_pre = (pre1 - pre0) >= min_pre_len
        has_tail = (tail1 - tail0) >= min_tail_len

        if not (has_pre or has_tail):
            s_post1 = min(len(pcm), frame + short_post)
            trail0 = len(pcm) - short_trail
            if trail0 >= frame + short_excl and s_post1 > frame and (len(pcm) - trail0) >= 8:
                s_pk_db = 10.0 * math.log10(max(float(np.max(p_low_ca_sm[frame:s_post1])), 1e-12))
                s_tr_db = 10.0 * math.log10(max(float(np.mean(p_low_ca[trail0:])), 1e-12))
                if (s_pk_db - s_tr_db) < 4.0:
                    rejected_transient += 1
                    continue
            else:
                rejected_transient += 1
                continue
        else:
            post_sm_pk_db = 10.0 * math.log10(max(float(np.max(p_low_sm[post0:post1])), 1e-12))
            ca_pk_db = 10.0 * math.log10(max(float(np.max(p_low_ca_sm[post0:post1])), 1e-12))
            if has_pre:
                pre_db = 10.0 * math.log10(max(float(np.mean(p_low[pre0:pre1])), 1e-12))
                if (post_sm_pk_db - pre_db) < _KICK_TRANSIENT_MIN_RISE_DB:
                    rejected_transient += 1
                    continue
            if has_tail:
                tail_db = 10.0 * math.log10(max(float(np.mean(p_low[tail0:tail1])), 1e-12))
                ca_tail_db = 10.0 * math.log10(max(float(np.mean(p_low_ca[tail0:tail1])), 1e-12))
                if (post_sm_pk_db - tail_db) < _KICK_TRANSIENT_MIN_DECAY_DB:
                    rejected_transient += 1
                    continue
                if has_pre and (ca_pk_db - ca_tail_db) < 1.4:
                    rejected_transient += 1
                    continue
                if not has_pre and (ca_pk_db - ca_tail_db) < 4.0:
                    rejected_transient += 1
                    continue

        if not has_mid_band:
            accepted.append(frame)
            continue
        ex_low_db, lom_db = _kick_transient_low_over_mid(pcm, frame, rate)
        if ex_low_db < -48.0:
            rejected_transient += 1
            continue
        if lom_db >= _KICK_LOW_OVER_MID_MIN_DB:
            accepted.append(frame)
        else:
            rejected_mid += 1
    return accepted, {
        "raw_candidates": len(active),
        "rejected_mid_dominant": rejected_mid,
        "rejected_non_transient": rejected_transient,
    }


def _pair_kick_flams(
    deck_a: str,
    deck_b: str,
    ka: list[int],
    kb: list[int],
    rate: int,
    max_pair_frames: int,
    flam_threshold_ms: float,
) -> dict:
    lags_ms: list[float] = []
    if ka and kb:
        arr_b = np.array(kb, dtype=np.int64)
        for fa in ka:
            diffs = arr_b - fa
            idx = int(np.argmin(np.abs(diffs)))
            if abs(int(diffs[idx])) <= max_pair_frames:
                lags_ms.append(abs(int(diffs[idx])) * 1000.0 / rate)
    flam_kicks = sum(1 for lag in lags_ms if lag >= flam_threshold_ms)
    detected = flam_kicks >= 2
    return {
        "decks": [deck_a, deck_b],
        "paired_kicks": len(lags_ms),
        "flam_kicks": flam_kicks,
        "median_lag_ms": round(float(np.median(lags_ms)), 3) if lags_ms else None,
        "max_lag_ms": round(float(np.max(lags_ms)), 3) if lags_ms else None,
        "flam_detected": detected,
    }


def _sustained_overlap_audit(
    folder,
    prints,
    rate,
    start_clock,
    end_clock,
    verified,
    *,
    lead_deck_id=None,
    flam_threshold_ms=12.0,
):
    deck_prints = prints[1:]
    deck_pcms: dict[str, np.ndarray] = {}
    for item in deck_prints:
        _, pcm = _read_print_range(folder, item, rate, start_clock, end_clock, verified)
        deck_pcms[item["id"]] = pcm

    if lead_deck_id is not None and lead_deck_id not in deck_pcms:
        raise PocketError(f"lead_deck_id {lead_deck_id!r} must name a physical deck in the manifest")

    # 1. Cross-deck physical kick-flam detection using <= 150 Hz steep LPF + low-over-mid gating.
    deck_kicks: dict[str, list[int]] = {}
    kick_stats: dict[str, dict[str, int]] = {}
    for deck_id, pcm in deck_pcms.items():
        frames, stats = _detect_physical_kicks(pcm, rate)
        deck_kicks[deck_id] = frames
        kick_stats[deck_id] = stats

    aux_lane_ids = [d for d in deck_pcms if d.lower() in _AUX_LANE_IDS]
    main_deck_ids = [d for d in deck_pcms if d.lower() not in _AUX_LANE_IDS]
    max_pair_frames = round(0.120 * rate)

    aux_sub_leakage: dict[str, dict] = {}
    for lane_id in aux_lane_ids:
        pcm = deck_pcms[lane_id]
        if rate > 250 and len(pcm) >= 8:
            sos_sub = butter(4, list(_KICK_DOM_LOW_HZ), btype="bandpass", fs=rate, output="sos")
            sub_dbfs = _rms_dbfs(_sos_filter(sos_sub, pcm, zero_phase=True))
        else:
            sub_dbfs = -120.0
        if rate > 520 and len(pcm) >= 8:
            mid_hi = min(_KICK_DOM_MID_HZ[1], 0.48 * rate)
            sos_mid = butter(4, [_KICK_DOM_MID_HZ[0], mid_hi], btype="bandpass", fs=rate, output="sos")
            mid_dbfs = _rms_dbfs(_sos_filter(sos_mid, pcm, zero_phase=True))
        else:
            mid_dbfs = -120.0
        phys_kicks = len(deck_kicks[lane_id])
        low_over_mid_db = sub_dbfs - mid_dbfs
        sub_leakage_detected = bool(phys_kicks >= 2 or sub_dbfs >= -38.0)
        highpassed = bool(
            phys_kicks == 0
            and not sub_leakage_detected
            and (
                sub_dbfs < _ACTIVE_KICK_PEAK_DB
                or (kick_stats[lane_id]["rejected_mid_dominant"] > 0 and low_over_mid_db <= -6.0)
            )
        )
        targets = main_deck_ids if main_deck_ids else [d for d in deck_pcms if d != lane_id]
        main_pair_reports = [
            _pair_kick_flams(
                lane_id,
                main_id,
                deck_kicks[lane_id],
                deck_kicks[main_id],
                rate,
                max_pair_frames,
                flam_threshold_ms,
            )
            for main_id in targets
        ]
        flam_against_main = any(p["flam_detected"] for p in main_pair_reports)
        aux_sub_leakage[lane_id] = {
            "sub_dbfs": round(sub_dbfs, 3),
            "mid_dbfs": round(mid_dbfs, 3),
            "low_over_mid_db": round(sub_dbfs - mid_dbfs, 3),
            "physical_kick_attacks": phys_kicks,
            "rejected_mid_attacks": kick_stats[lane_id]["rejected_mid_dominant"],
            "highpassed": highpassed,
            "sub_leakage_detected": sub_leakage_detected,
            "flam_against_main": flam_against_main,
            "main_pair_reports": main_pair_reports,
        }

    pair_reports: list[dict] = []
    if len(main_deck_ids) >= 2:
        for deck_a, deck_b in combinations(main_deck_ids, 2):
            pair_reports.append(
                _pair_kick_flams(
                    deck_a,
                    deck_b,
                    deck_kicks[deck_a],
                    deck_kicks[deck_b],
                    rate,
                    max_pair_frames,
                    flam_threshold_ms,
                )
            )
        for lane_id in aux_lane_ids:
            leak = aux_sub_leakage[lane_id]
            if not leak["highpassed"] and len(deck_kicks[lane_id]) >= 2 and leak["sub_leakage_detected"]:
                pair_reports.extend(leak["main_pair_reports"])
    else:
        for deck_a, deck_b in combinations(deck_pcms.keys(), 2):
            pair_reports.append(
                _pair_kick_flams(
                    deck_a,
                    deck_b,
                    deck_kicks[deck_a],
                    deck_kicks[deck_b],
                    rate,
                    max_pair_frames,
                    flam_threshold_ms,
                )
            )

    any_flam = any(p["flam_detected"] for p in pair_reports) or any(
        v["flam_against_main"] for v in aux_sub_leakage.values()
    )

    # 2. Sustained 4-band collision & vocal/lead masking across 0.5-second cells.
    cell_frames = max(1, round(rate * 0.5))
    total_len = end_clock - start_clock
    min_partial = max(1, round(0.05 * rate))
    rem_frames = total_len % cell_frames
    num_cells = max(1, total_len // cell_frames + (1 if (total_len > cell_frames and rem_frames >= min_partial) else 0))
    cell_durations = [min(total_len, (c + 1) * cell_frames) - c * cell_frames for c in range(num_cells)]
    cell_db: dict[str, dict[str, np.ndarray]] = {band: {} for band in _FOUR_BANDS}
    for band_name, limits in _FOUR_BANDS.items():
        if limits[1] >= rate / 2:
            continue
        filter_order = 4 if band_name == "sub_kick" else 2
        sos = butter(filter_order, limits, btype="bandpass", fs=rate, output="sos")
        for deck_id, pcm in deck_pcms.items():
            y = _sos_filter(sos, pcm, zero_phase=True)
            p = np.mean(y**2, axis=1)
            vals = np.full(num_cells, -120.0, dtype=np.float64)
            for c in range(num_cells):
                seg = p[c * cell_frames : min(total_len, (c + 1) * cell_frames)]
                mean_p = float(np.mean(seg)) if len(seg) else 0.0
                vals[c] = 10.0 * math.log10(mean_p) if mean_p > 1e-12 else -120.0
            cell_db[band_name][deck_id] = vals

    def _collision_fraction(band_name: str) -> float | None:
        decks_map = cell_db.get(band_name)
        if not decks_map:
            return None
        mat = np.stack(list(decks_map.values()), axis=0)  # (num_decks, num_cells)
        active_dur = 0
        colliding_dur = 0
        for c in range(num_cells):
            col = np.sort(mat[:, c])[::-1]
            if col[0] >= _ACTIVE_CELL_DB:
                dur_c = cell_durations[c]
                active_dur += dur_c
                if len(col) >= 2 and col[1] >= _ACTIVE_CELL_DB and (col[0] - col[1]) < _OWNER_MARGIN_DB:
                    colliding_dur += dur_c
        return round(colliding_dur / active_dur, 4) if active_dur else 0.0

    vocal_masking = None
    if lead_deck_id is not None and lead_deck_id in cell_db["vocal_lead"]:
        lead_vals = cell_db["vocal_lead"][lead_deck_id]
        other_ids = [d for d in deck_pcms if d != lead_deck_id]
        others = np.stack([cell_db["vocal_lead"][d] for d in other_ids], axis=0)
        margins: list[float] = []
        weights: list[float] = []
        masked_flags: list[bool] = []
        for c in range(num_cells):
            if lead_vals[c] >= _VOCAL_LEAD_ACTIVE_DB:
                best_other = float(np.max(others[:, c]))
                margin = float(lead_vals[c] - best_other)
                margins.append(margin)
                weights.append((10.0 ** (float(lead_vals[c]) / 10.0)) * (cell_durations[c] / cell_frames))
                masked_flags.append(margin < _OWNER_MARGIN_DB)
        masked_count = sum(1 for flag in masked_flags if flag)
        total_weight = float(sum(weights))
        masked_weight = float(sum(w for w, flag in zip(weights, masked_flags) if flag))
        frac = round(masked_weight / total_weight, 4) if total_weight > 0.0 else 0.0
        unweighted_frac = round(masked_count / len(margins), 4) if margins else 0.0
        vocal_masking = {
            "lead_deck_id": lead_deck_id,
            "active_lead_cells": len(margins),
            "masked_cells": masked_count,
            "masking_fraction": frac,
            "unweighted_masking_fraction": unweighted_frac,
            "active_threshold_dbfs": _VOCAL_LEAD_ACTIVE_DB,
            "weighting": "linear_band_power",
            "min_lead_margin_db": round(float(min(margins)), 3) if margins else None,
            "median_lead_margin_db": round(float(np.median(margins)), 3) if margins else None,
            "masked": frac > 0.25,
        }

    return {
        "clock_bounds": [start_clock, end_clock],
        "duration_sec": round(total_len / rate, 4),
        "cell_sec": 0.5,
        "flam_threshold_ms": flam_threshold_ms,
        "flam_detected": any_flam,
        "kick_flam_pairs": pair_reports,
        "kick_detection_filter": {
            "pre_lowpass_hz": _KICK_PRE_LPF_HZ,
            "pre_lowpass_order": _KICK_PRE_LPF_ORDER,
            "dominance_low_hz": list(_KICK_DOM_LOW_HZ),
            "dominance_mid_hz": list(_KICK_DOM_MID_HZ),
            "min_low_over_mid_db": _KICK_LOW_OVER_MID_MIN_DB,
        },
        "aux_sub_leakage": aux_sub_leakage,
        "sub_kick_collision_fraction": _collision_fraction("sub_kick"),
        "low_mid_buildup_fraction": _collision_fraction("low_mid"),
        "hi_hat_clash_fraction": _collision_fraction("hi_hat_air"),
        "vocal_lead_masking": vocal_masking,
    }


def _annotations(report):
    cue = report["cue"]
    master = report["prints"][0]
    provenance = {
        "method": report["method"],
        "manifest_sha256": report["manifest_sha256"],
        "clock_id": report["clock_id"],
        "rendition": report["rendition"],
        "clock_frame": cue["frame"],
        "cue_id": cue["id"],
    }

    def row(layer, basis, producer, value):
        local = master["cue_source_frame"]
        return {
            "layer": layer,
            "basis": basis,
            "producer": producer,
            "start_frame": local,
            "end_frame": local + 1,
            "value": {**provenance, **value},
        }

    return {
        "schema": "pocket.aural-annotations/v1",
        "source_sha256": master["sha256"],
        "records": [
            row("cue", "authored", cue["producer"], {**cue, "label": cue.get("label", cue["id"])}),
            row(
                "x.pocket.handoff_measurements",
                "measurement",
                report["method"],
                {
                    key: report[key]
                    for key in (
                        "measurements",
                        "measurement_windows_ms",
                        "bands_hz",
                        "prints",
                        "local_alignment",
                        "audition",
                    )
                },
            ),
            row(
                "x.pocket.handoff_low_ownership",
                "hypothesis",
                report["method"],
                {
                    "low_ownership": report["low_ownership"],
                    "margin_db": _OWNER_MARGIN_DB,
                    "minimum_dbfs": -60,
                },
            ),
        ],
    }


def _analyze(
    selected,
    include_annotations,
    verified,
    *,
    bands_profile="v1",
    overlap_bounds=None,
    overlap_window_sec=None,
    lead_deck_id=None,
    flam_threshold_ms=12.0,
):
    if bands_profile not in _BAND_PROFILES:
        raise PocketError("bands_profile must be 'v1' or 'four_band'")
    bands = _BAND_PROFILES[bands_profile]
    low_band_key = "low" if bands_profile == "v1" else "sub_kick"

    folder, manifest, prints, cue, digest = selected
    frame, rate = cue["frame"], manifest["sample_rate"]
    radius = round(rate / 2)
    reads = [_read_print(folder, item, rate, frame, radius, verified) for item in prints]
    infos = [info for info, _ in reads]
    pcms = [pcm for _, pcm in reads]
    if len({info["channels"] for info in infos}) != 1:
        raise PocketError("Handoff requires the same decoded channel layout on every print")
    coherence = _coherence(pcms, radius, rate)
    edges = np.rint(np.arange(-12, 28) * rate / 200).astype(int)
    levels = {
        info["id"]: {
            band: _band_readback(pcm, rate, radius, frame, edges, limits) for band, limits in bands.items()
        }
        for info, pcm in reads
    }
    deck_levels = {info["id"]: levels[info["id"]] for info in infos[1:]}
    ownership = {
        side: _ownership(deck_levels, low_band_key, key, cue.get("expected_low_" + side))
        for side, key in (("before", "pre_dbfs"), ("after", "post_dbfs"))
    }
    audition_start = max(frame - 2 * rate, *(i["origin_frame"] for i in infos))
    audition_end = min(frame + 2 * rate, *(i["origin_frame"] + i["frames"] for i in infos))
    audition = {
        "clock_bounds": [audition_start, audition_end],
        "source_bounds": {
            i["id"]: [audition_start - i["origin_frame"], audition_end - i["origin_frame"]] for i in infos
        },
    }

    effective_overlap = overlap_bounds if overlap_bounds is not None else cue.get("overlap_bounds")
    if effective_overlap is None and overlap_window_sec is not None:
        if type(overlap_window_sec) not in (int, float) or not math.isfinite(overlap_window_sec) or overlap_window_sec <= 0:
            raise PocketError("overlap_window_sec must be a positive finite number")
        half = round(overlap_window_sec * rate / 2.0)
        lo = max(frame - half, *(i["origin_frame"] for i in infos))
        hi = min(frame + half, *(i["origin_frame"] + i["frames"] for i in infos))
        if hi <= lo:
            raise PocketError("Requested overlap_window_sec has no common frames across prints")
        effective_overlap = [lo, hi]

    effective_lead = lead_deck_id if lead_deck_id is not None else cue.get("lead_deck_id")
    sustained = None
    if effective_overlap is not None:
        if (
            not isinstance(effective_overlap, (list, tuple))
            or len(effective_overlap) != 2
            or any(type(v) is not int for v in effective_overlap)
            or effective_overlap[0] >= effective_overlap[1]
        ):
            raise PocketError("overlap_bounds must be a [start_frame, end_frame] integer pair")
        sustained = _sustained_overlap_audit(
            folder,
            prints,
            rate,
            effective_overlap[0],
            effective_overlap[1],
            verified,
            lead_deck_id=effective_lead,
            flam_threshold_ms=flam_threshold_ms,
        )

    use_v2_method = bands_profile != "v1" or sustained is not None
    report = {
        "schema": "pocket.aural-handoff/v1",
        "method": _METHOD_V2 if use_v2_method else _METHOD,
        "manifest_sha256": digest,
        "clock_id": manifest["clock_id"],
        "rendition": manifest["rendition"],
        "sample_rate": rate,
        "alignment_producer": manifest["alignment_producer"],
        "local_alignment": coherence,
        "master_id": infos[0]["id"],
        "prints": infos,
        "cue": cue,
        "bands_hz": {k: list(v) for k, v in bands.items()},
        "measurement_windows_ms": {
            "context": [-500, 500],
            "search": [-60, 135],
            "bin": 5,
            "before": [-155, -45],
            "after": [42, 152],
        },
        "measurements": levels,
        "low_ownership": ownership,
        "audition": audition,
    }
    if bands_profile == "four_band":
        report["band_ownership"] = {
            band: {
                side: _ownership(deck_levels, band, key, cue.get("expected_low_" + side) if band == "sub_kick" else None)
                for side, key in (("before", "pre_dbfs"), ("after", "post_dbfs"))
            }
            for band in bands
        }
    if sustained is not None:
        report["sustained_overlap"] = sustained
    if include_annotations:
        report["annotations"] = _annotations(report)
    return report


def _check_pair(reference, candidate):
    if reference.data["rendition"] == candidate.data["rendition"]:
        raise PocketError("Handoff comparison requires distinct renditions")
    if any(reference.data[key] != candidate.data[key] for key in ("clock_id", "sample_rate")):
        raise PocketError("Handoff comparison requires a common clock and sample rate")
    if reference.cue["id"] != candidate.cue["id"] or reference.cue["frame"] != candidate.cue["frame"]:
        raise PocketError("Handoff comparison requires the same cue ID and common-clock frame")
    if {p["id"] for p in reference.data["decks"]} != {p["id"] for p in candidate.data["decks"]}:
        raise PocketError("Handoff comparison requires matching physical deck IDs")
    if any(
        reference.cue.get(key) != candidate.cue.get(key)
        for key in ("expected_low_before", "expected_low_after")
    ):
        raise PocketError("Handoff comparison requires matching expected deck roles")


def _compare(reference, candidate, bands_profile="v1"):
    rate = reference["sample_rate"]
    bands = _BAND_PROFILES[bands_profile]
    sides = {"reference": reference, "candidate": candidate}
    aligned = all(r["local_alignment"]["status"] == "locally_supported" for r in sides.values())

    def deltas(ref_id, candidate_id):
        result = {}
        for band in bands:
            lhs = reference["measurements"][ref_id][band]
            rhs = candidate["measurements"][candidate_id][band]
            row = {
                "status": "unresolved",
                "reference_status": lhs["status"],
                "candidate_status": rhs["status"],
            }
            if aligned and lhs["status"] == rhs["status"] == "crossing":
                delta = rhs["first_crossing"]["offset_frames"] - lhs["first_crossing"]["offset_frames"]
                row.update(status="measured", delta_frames=delta, delta_ms=1000 * delta / rate)
            result[band] = row
        return result

    begin = max(r["audition"]["clock_bounds"][0] for r in sides.values())
    end = min(r["audition"]["clock_bounds"][1] for r in sides.values())
    bounds = {
        side: {p["id"]: [begin - p["origin_frame"], end - p["origin_frame"]] for p in report["prints"]}
        for side, report in sides.items()
    }
    return {
        "schema": "pocket.aural-handoff-comparison/v1",
        "method": _METHOD_V2 if _METHOD_V2 in (reference["method"], candidate["method"]) else _METHOD,
        "clock_id": reference["clock_id"],
        "sample_rate": rate,
        "cue_id": reference["cue"]["id"],
        "cue_frame": reference["cue"]["frame"],
        "audition": {"clock_bounds": [begin, end], "source_bounds": bounds},
        "candidate_minus_reference": {
            "master": deltas(reference["master_id"], candidate["master_id"]),
            "decks": {p["id"]: deltas(p["id"], p["id"]) for p in reference["prints"][1:]},
        },
        **sides,
    }


def aural_handoff(
    *,
    manifest_path: str,
    cue_id: str | None = None,
    include_annotations: bool = False,
    compare_manifest_path: str | None = None,
    bands_profile: str = "v1",
    overlap_bounds: list[int] | None = None,
    overlap_window_sec: float | None = None,
    lead_deck_id: str | None = None,
    flam_threshold_ms: float = 12.0,
) -> dict:
    """Check an attributed cue and optionally compare its arrivals across two co-clocked renditions."""
    if type(include_annotations) is not bool:
        raise PocketError("include_annotations must be a boolean")
    if type(flam_threshold_ms) not in (int, float) or not math.isfinite(flam_threshold_ms) or flam_threshold_ms <= 0:
        raise PocketError("flam_threshold_ms must be a positive finite number")
    try:
        reference = _manifest(manifest_path, cue_id)
        verified = {}
        kwargs = {
            "bands_profile": bands_profile,
            "overlap_bounds": overlap_bounds,
            "overlap_window_sec": overlap_window_sec,
            "lead_deck_id": lead_deck_id,
            "flam_threshold_ms": flam_threshold_ms,
        }
        if compare_manifest_path is None:
            return _analyze(reference, include_annotations, verified, **kwargs)
        candidate = _manifest(compare_manifest_path, reference.cue["id"])
        _check_pair(reference, candidate)
        return _compare(
            _analyze(reference, include_annotations, verified, **kwargs),
            _analyze(candidate, include_annotations, verified, **kwargs),
            bands_profile=bands_profile,
        )
    except (OSError, RuntimeError, UnicodeError, ValueError, TypeError) as exc:
        if isinstance(exc, PocketError):
            raise
        raise PocketError(f"Cannot read handoff manifest or prints: {exc}") from exc


def aural_handoff_batch(
    *,
    manifest_path: str,
    cue_ids: list[str] | None = None,
    include_annotations: bool = False,
    bands_profile: str = "v1",
    overlap_window_sec: float | None = None,
    lead_deck_id: str | None = None,
    flam_threshold_ms: float = 12.0,
) -> dict:
    """Evaluate multiple cues in one manifest while hashing each distinct physical print once."""
    if type(include_annotations) is not bool:
        raise PocketError("include_annotations must be a boolean")
    if type(flam_threshold_ms) not in (int, float) or not math.isfinite(flam_threshold_ms) or flam_threshold_ms <= 0:
        raise PocketError("flam_threshold_ms must be a positive finite number")
    try:
        folder, manifest, prints, lookup, cleaned_cues, digest = _load_manifest_data(manifest_path)
        if cue_ids is None:
            selected_cues = cleaned_cues
        else:
            if not isinstance(cue_ids, list) or not cue_ids or any(not isinstance(c, str) for c in cue_ids):
                raise PocketError("cue_ids must be a nonempty list of cue ID strings")
            selected_cues = []
            for cid in cue_ids:
                if cid not in lookup:
                    raise PocketError(f"Unknown cue_id in batch request: {cid}")
                selected_cues.append(lookup[cid])

        verified = {}
        reports = []
        flam_cues = []
        low_mismatches = []
        masked_cues = []

        for cue in selected_cues:
            rep = _analyze(
                _Manifest(folder, manifest, prints, cue, digest),
                include_annotations,
                verified,
                bands_profile=bands_profile,
                overlap_window_sec=overlap_window_sec,
                lead_deck_id=lead_deck_id,
                flam_threshold_ms=flam_threshold_ms,
            )
            reports.append(rep)
            so = rep.get("sustained_overlap")
            if so and so.get("flam_detected"):
                flam_cues.append(cue["id"])
            if so and so.get("vocal_lead_masking") and so["vocal_lead_masking"].get("masked"):
                masked_cues.append(cue["id"])
            if any(
                rep["low_ownership"][side]["comparison"] == "differs"
                for side in ("before", "after")
            ):
                low_mismatches.append(cue["id"])

        use_v2_method = (
            bands_profile != "v1"
            or overlap_window_sec is not None
            or any(r.get("sustained_overlap") is not None for r in reports)
        )
        return {
            "schema": "pocket.aural-handoff-batch/v1",
            "method": _METHOD_V2 if use_v2_method else _METHOD,
            "manifest_sha256": digest,
            "clock_id": manifest["clock_id"],
            "rendition": manifest["rendition"],
            "sample_rate": manifest["sample_rate"],
            "hashed_files_count": len(verified),
            "summary": {
                "total_cues": len(reports),
                "flam_cues": flam_cues,
                "low_ownership_mismatches": low_mismatches,
                "masked_lead_cues": masked_cues,
            },
            "cues": reports,
        }
    except (OSError, RuntimeError, UnicodeError, ValueError, TypeError) as exc:
        if isinstance(exc, PocketError):
            raise
        raise PocketError(f"Cannot read handoff manifest or prints: {exc}") from exc


def _finite_float(
    value: object,
    name: str,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
    exclusive_min: bool = False,
    exclusive_max: bool = False,
) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise PocketError(f"{name} must be a finite number")
    fval = float(value)
    if min_val is not None and (fval <= min_val if exclusive_min else fval < min_val):
        op = ">" if exclusive_min else ">="
        raise PocketError(f"{name} must be {op} {min_val}")
    if max_val is not None and (fval >= max_val if exclusive_max else fval > max_val):
        op = "<" if exclusive_max else "<="
        raise PocketError(f"{name} must be {op} {max_val}")
    return fval


def _existing_audio_path(raw: object, label: str) -> Path:
    text = _text(raw, f"{label} path")
    path = Path(text).expanduser().resolve()
    if not path.is_file():
        raise PocketError(f"Audio path does not exist for {label}: {raw}")
    return path


def _estimate_odf_bpm(odf: np.ndarray, hop_sec: float) -> float | None:
    nb = len(odf)
    if nb * hop_sec < 2.5 or float(np.linalg.norm(odf)) <= 1e-9 or float(np.std(odf)) <= 1e-6:
        return None
    smoothed = gaussian_filter1d(odf, sigma=0.8)
    denom = float(np.dot(smoothed, smoothed))
    if denom <= 1e-12:
        return None
    lag_min = max(2, math.floor(60.0 / (210.0 * hop_sec)))
    lag_max = min(nb // 2, math.ceil(60.0 / (55.0 * hop_sec)))
    if lag_max < lag_min:
        return None
    lags = np.arange(lag_min, lag_max + 1, dtype=np.int64)
    acf = np.array([float(np.dot(smoothed[:-int(lag)], smoothed[int(lag):]) / denom) for lag in lags])
    best_idx = int(np.argmax(acf))
    best_val = float(acf[best_idx])
    if best_val < 0.22 or best_val <= float(np.median(acf)) + 0.10:
        return None

    chosen_idx = best_idx
    best_lag = int(lags[best_idx])
    for div in (3, 2):
        target = best_lag / div
        if target >= lag_min:
            lo = max(0, round(target) - lag_min - 2)
            hi = min(len(acf), round(target) - lag_min + 3)
            if hi > lo:
                sub_idx = lo + int(np.argmax(acf[lo:hi]))
                if float(acf[sub_idx]) >= 0.80 * best_val:
                    chosen_idx = sub_idx
                    break

    if 0 < chosen_idx < len(acf) - 1:
        y0, y1, y2 = float(acf[chosen_idx - 1]), float(acf[chosen_idx]), float(acf[chosen_idx + 1])
        curv = 2.0 * (y0 - 2.0 * y1 + y2)
        shift = max(-0.5, min(0.5, (y0 - y2) / curv)) if abs(curv) > 1e-12 else 0.0
    else:
        shift = 0.0
    refined_lag = float(lags[chosen_idx]) + shift
    return round(60.0 / (refined_lag * hop_sec), 3)


def _sustained_harmonic_chroma(mono: np.ndarray, rate: int) -> tuple[np.ndarray, str | None, float, float]:
    """Compute short-window HPSS sustained-only chroma resistant to 50-100 ms percussive bursts."""
    if len(mono) < 256:
        return np.zeros(12, dtype=np.float64), None, 0.0, -120.0
    from .aural_harmony import _decimate_anti_aliased

    ds, ds_sr = _decimate_anti_aliased(mono, rate, target_sr=16000.0)
    win = min(2048, len(ds))
    if win < 256:
        return np.zeros(12, dtype=np.float64), None, 0.0, -120.0
    hop = max(256, win // 4)
    starts = list(range(0, max(1, len(ds) - win + 1), hop))
    if len(starts) > 480:
        idx = np.linspace(0, len(starts) - 1, 480, dtype=int)
        starts = [starts[int(i)] for i in idx]

    freqs = np.fft.rfftfreq(win, 1.0 / ds_sr)
    valid = (freqs >= 55.0) & (freqs <= min(2400.0, ds_sr * 0.45))
    if not np.any(valid):
        return np.zeros(12, dtype=np.float64), None, 0.0, -120.0
    hann = np.hanning(win)
    full_spec = np.column_stack([np.abs(np.fft.rfft(ds[s : s + win] * hann)) for s in starts])
    h_full = median_filter(full_spec, size=(1, min(15, full_spec.shape[1]))) if full_spec.shape[1] >= 5 else full_spec
    h_band = h_full[valid]
    frame_ms = 2.0 * np.sum(h_band**2, axis=0) / (win**2 * 0.375)
    sust_dbfs = round(10.0 * math.log10(max(float(np.median(frame_ms)), 1e-12)), 2)

    # Equal-octave semitone pooling (5 complete octaves C2..B6) + local 1-octave median dB whitening.
    hi_cap = min(2400.0, ds_sr * 0.42)
    m_start = 36
    m_hi_limit = math.floor(69.0 + 12.0 * math.log2(max(hi_cap, 120.0) / 440.0))
    n_octaves = (m_hi_limit - m_start + 1) // 12
    if n_octaves < 1:
        return np.zeros(12, dtype=np.float64), None, 0.0, sust_dbfs
    n_semi = n_octaves * 12
    pad = 6
    n_core_pad = n_semi + 2 * pad
    nyq_safe = ds_sr * 0.46
    semi_spec = np.zeros((n_core_pad, full_spec.shape[1]), dtype=np.float64)
    for k in range(n_core_pad):
        m = m_start - pad + k
        fc = 440.0 * (2.0 ** ((m - 69.0) / 12.0))
        lo = fc * (2.0 ** (-0.42 / 12.0))
        hi = fc * (2.0 ** (0.42 / 12.0))
        if hi > nyq_safe or lo <= 0.0:
            continue
        mask = (freqs >= lo) & (freqs <= hi)
        if np.any(mask):
            semi_spec[k] = np.sqrt(np.mean(h_full[mask] ** 2, axis=0))
        else:
            b = int(np.argmin(np.abs(freqs - fc)))
            semi_spec[k] = h_full[b]

    frame_peaks = np.max(h_full, axis=0)
    dyn_floor = np.maximum(frame_peaks * 1e-2, 1e-12)[None, :]
    semi_db = 20.0 * np.log10(np.maximum(semi_spec, dyn_floor))
    floor_db = median_filter(semi_db, size=(13, 1), mode="nearest")
    sal = np.maximum(0.0, (semi_db - floor_db)[pad : pad + n_semi] - 2.0)

    chromas = np.zeros((full_spec.shape[1], 12), dtype=np.float64)
    for k in range(n_semi):
        chromas[:, (m_start + k) % 12] += sal[k]
    row_sums = np.sum(chromas, axis=1, keepdims=True)
    active = row_sums[:, 0] >= 3.5
    chromas[active] /= row_sums[active]
    chromas[~active] = 0.0

    vec = np.median(chromas, axis=0)
    norm = float(np.linalg.norm(vec))
    if norm <= 1e-12:
        return np.zeros(12, dtype=np.float64), None, 0.0, sust_dbfs
    unit = vec / norm
    hyps = estimate_tonal_hypotheses(unit, top_k=1)
    top_key = hyps[0]["key"] if hyps else None
    top_conf = float(hyps[0]["correlation"]) if hyps else 0.0
    return unit, top_key, top_conf, sust_dbfs


def _is_beat_periodic_peak(
    vals: np.ndarray,
    bin_mod: np.ndarray,
    best_bin: int,
    spb1: int,
    length_bins: int,
) -> bool:
    """Require >= 2 distinct beat periods contributing to the dominant folded phase bin."""
    tol = 3  # +/- 3 ms tolerance around best_bin
    dist = np.minimum((bin_mod - best_bin) % spb1, (best_bin - bin_mod) % spb1)
    mask = dist <= tol
    if not np.any(mask):
        return False
    beat_idx = np.arange(length_bins) // max(1, spb1)
    n_b = int(beat_idx[-1]) + 1
    per_beat = np.bincount(beat_idx[mask], weights=vals[mask], minlength=n_b)
    pk_b = float(np.max(per_beat)) if len(per_beat) else 0.0
    if pk_b <= 1e-12:
        return False
    return int(np.sum(per_beat >= 0.20 * pk_b)) >= 2


def _estimate_beat_phase(layer_m: np.ndarray, y_150: np.ndarray, sr: int, spb_f: int) -> int:
    """Estimate dominant spb_f-periodic beat/seam sample offset in [0, spb_f) for partial windows."""
    hop1 = max(1, round(0.001 * sr))
    nb1 = len(layer_m) // hop1
    spb1 = max(1, round(spb_f / hop1))
    if nb1 < 4 or spb1 < 4 or len(layer_m) < 2 * spb_f:
        return 0
    bin_mod = np.minimum(spb1 - 1, ((np.arange(nb1) * hop1) % spb_f) // hop1)
    rms1_raw = np.sqrt(np.mean(layer_m[: nb1 * hop1].reshape(nb1, hop1) ** 2, axis=1) + 1e-12)
    rms1_sm = gaussian_filter1d(rms1_raw, sigma=4.0)
    odf_g = np.maximum(0.0, np.diff(rms1_sm, prepend=rms1_sm[0]))
    fold_odf = np.bincount(bin_mod, weights=odf_g, minlength=spb1)
    med_odf = float(np.median(fold_odf))
    pk_odf = float(np.max(fold_odf))
    if pk_odf > 1e-12 and (med_odf <= 1e-15 or pk_odf / med_odf >= 3.0):
        best_b = int(np.argmax(fold_odf))
        if _is_beat_periodic_peak(odf_g, bin_mod, best_b, spb1, nb1):
            return (best_b * hop1) % spb_f

    if len(y_150) >= nb1 * hop1:
        d2_full = np.abs(np.diff(y_150, n=2, prepend=[y_150[0], y_150[0]]))
        d2_1 = np.max(d2_full[: nb1 * hop1].reshape(nb1, hop1), axis=1)
        fold_d2 = np.bincount(bin_mod, weights=d2_1, minlength=spb1)
        med_d2 = float(np.median(fold_d2))
        pk_d2 = float(np.max(fold_d2))
        if pk_d2 > 1e-12 and (med_d2 <= 1e-15 or pk_d2 / med_d2 >= 3.0):
            best_b2 = int(np.argmax(fold_d2))
            if _is_beat_periodic_peak(d2_1, bin_mod, best_b2, spb1, nb1):
                return (best_b2 * hop1) % spb_f
    return 0


def _audit_groove_disruption(layer_m: np.ndarray, sr: int, ref_bpm: float, length: int) -> dict:
    """Guard A: detect arbitrary cross-section splices, 1-beat stutters, and forced 3+3+2 re-triggering."""
    spb_sec = 60.0 / ref_bpm
    spb_f = max(1, round(spb_sec * sr))
    if length < max(256, round(1.0 * sr)) or length < 4 * spb_f:
        return {
            "cross_section_splice_detected": False,
            "splice_discontinuity_count": 0,
            "splice_discontinuity_rate_per_bar": 0.0,
            "stutter_repetition_detected": False,
            "max_3beat_stutter_corr": 0.0,
            "p25_1beat_corr": 0.0,
            "seam_accel_spikes": 0,
            "retrigger_332_detected": False,
            "max_bar_15b_corr": 0.0,
            "groove_disruption_detected": False,
        }

    # 1. Cross-section spectral splice rate via HPSS-smoothed multi-band cosine distance.
    win = max(128, round(0.040 * sr))
    hop = max(64, round(0.020 * sr))
    hop_s = hop / float(sr)
    splice_count = 0
    if length >= win:
        freqs = np.fft.rfftfreq(win, 1.0 / sr)
        hi_top = min(6000.0, 0.45 * sr)
        raw_bands = [
            (60.0, 125.0),
            (125.0, 250.0),
            (250.0, 500.0),
            (500.0, 1000.0),
            (1000.0, 2000.0),
            (2000.0, 3500.0),
            (3500.0, hi_top),
        ]
        valid_bands = [(lo, hi) for lo, hi in raw_bands if hi > lo]
        band_masks = [(freqs >= lo) & (freqs < hi) for lo, hi in valid_bands]
        if band_masks:
            band_centers = np.array([math.sqrt(lo * hi) for lo, hi in valid_bands], dtype=np.float64)
            hann = np.hanning(win)
            norm_den = float(win**2) * 0.375
            frames_view = np.lib.stride_tricks.sliding_window_view(layer_m, win)[::hop]
            n_frames = len(frames_view)
            band_pow = np.zeros((len(band_masks), n_frames), dtype=np.float64)
            chunk = 1024
            for i0 in range(0, n_frames, chunk):
                i1 = min(n_frames, i0 + chunk)
                mag2 = np.abs(np.fft.rfft(frames_view[i0:i1] * hann, axis=1)) ** 2
                for bi, mask in enumerate(band_masks):
                    if np.any(mask):
                        band_pow[bi, i0:i1] = 2.0 * np.sum(mag2[:, mask], axis=1) / norm_den

            h_pow = median_filter(band_pow, size=(1, min(15, n_frames))) if n_frames >= 3 else band_pow
            frms = np.sqrt(np.sum(band_pow, axis=0) + 1e-12)
            hop5 = max(1, round(0.005 * sr))
            nb5 = length // hop5
            rms5 = (
                np.sqrt(np.mean(layer_m[: nb5 * hop5].reshape(nb5, hop5) ** 2, axis=1) + 1e-12)
                if nb5 >= 2
                else np.ones(1, dtype=np.float64)
            )
            bar_hops = round(4.0 * spb_sec / hop_s)
            bar_spec_corr = 0.0
            if 0 < bar_hops < n_frames - 4:
                h_a = h_pow[:, :-bar_hops].ravel()
                h_b = h_pow[:, bar_hops:].ravel()
                nh_a, nh_b = float(np.linalg.norm(h_a)), float(np.linalg.norm(h_b))
                if nh_a > 1e-15 and nh_b > 1e-15:
                    bar_spec_corr = float(np.dot(h_a, h_b) / (nh_a * nh_b))

            def _span_pcp(s0: int, s1: int) -> np.ndarray | None:
                seg = layer_m[max(0, s0) : min(length, s1)]
                if len(seg) < 128:
                    return None
                w_n = min(len(seg), max(256, 1 << max(8, round(math.log2(0.17 * sr)))))
                fr = np.fft.rfftfreq(w_n, 1.0 / sr)
                val = (fr >= 55.0) & (fr <= min(2400.0, 0.45 * sr))
                if not np.any(val):
                    return None
                sp_v = np.abs(np.fft.rfft(seg[:w_n] * np.hanning(w_n)))[val]
                fs_v = fr[val]
                pc = np.round(69.0 + 12.0 * np.log2(np.maximum(fs_v, 1e-6) / 440.0)).astype(int) % 12
                pcp = np.zeros(12, dtype=np.float64)
                for k in range(12):
                    mask_k = pc == k
                    if np.any(mask_k):
                        pcp[k] = float(np.sum(sp_v[mask_k] ** 2))
                nrm = float(np.linalg.norm(pcp))
                return pcp / nrm if nrm > 1e-12 else None

            pre_a = round(0.30 / hop_s)
            pre_b = round(0.04 / hop_s)
            post_a = round(0.06 / hop_s)
            post_b = round(0.32 / hop_s)
            scores = np.zeros(n_frames, dtype=np.float64)
            for t_idx in range(n_frames):
                p0 = max(0, t_idx - pre_a)
                p1 = max(0, t_idx - pre_b)
                q0 = min(n_frames, t_idx + post_a)
                q1 = min(n_frames, t_idx + post_b)
                if p1 <= p0 or q1 <= q0:
                    continue
                pre_p = np.mean(h_pow[:, p0:p1], axis=1)
                post_p = np.mean(h_pow[:, q0:q1], axis=1)
                pre_db = 10.0 * math.log10(max(float(np.sum(pre_p)), 1e-12))
                post_db = 10.0 * math.log10(max(float(np.sum(post_p)), 1e-12))
                if min(pre_db, post_db) < -45.0:
                    continue
                n_pre = float(np.linalg.norm(pre_p))
                n_post = float(np.linalg.norm(post_p))
                if n_pre <= 1e-15 or n_post <= 1e-15:
                    continue
                cos_d = max(0.0, 1.0 - float(np.dot(pre_p, post_p)) / (n_pre * n_post))
                c_pre = float(np.sum(band_centers * pre_p) / (float(np.sum(pre_p)) + 1e-15))
                c_post = float(np.sum(band_centers * post_p) / (float(np.sum(post_p)) + 1e-15))
                oct_shift = abs(math.log2(max(c_post, 20.0) / max(c_pre, 20.0)))
                pre_peak = (
                    float(np.percentile(frms[max(0, t_idx - 20) : max(1, t_idx)], 90))
                    if t_idx > 0
                    else float(frms[0])
                )
                post_peak = (
                    float(np.percentile(frms[t_idx : min(n_frames, t_idx + 20)], 90))
                    if t_idx < n_frames
                    else float(frms[-1])
                )
                seam_min = float(np.min(frms[max(0, t_idx - 6) : min(n_frames, t_idx + 7)]))
                dip_db = 20.0 * math.log10(max(seam_min, 1e-12) / max(min(pre_peak, post_peak), 1e-12))
                if ((cos_d >= 0.25 and oct_shift >= 1.15) or (cos_d >= 0.60 and oct_shift >= 0.80)) and dip_db > -3.5:
                    if bar_spec_corr >= 0.85 and nb5 >= 16 and oct_shift < 1.80:
                        t_samp = t_idx * hop + win // 2
                        j5 = min(nb5 - 1, max(0, round(t_samp / hop5)))
                        r5_pre = (
                            float(np.percentile(rms5[max(0, j5 - 12) : max(1, j5 - 2)], 90))
                            if j5 > 2
                            else float(rms5[0])
                        )
                        r5_post = (
                            float(np.percentile(rms5[min(nb5 - 1, j5 + 2) : min(nb5, j5 + 12)], 90))
                            if j5 + 2 < nb5
                            else float(rms5[-1])
                        )
                        r5_min = float(np.min(rms5[max(0, j5 - 5) : min(nb5, j5 + 6)]))
                        dip5_db = 20.0 * math.log10(max(r5_min, 1e-12) / max(min(r5_pre, r5_post), 1e-12))
                        if dip5_db > -12.0:
                            p_a = _span_pcp(t_samp - round(0.35 * sr), t_samp - round(0.03 * sr))
                            p_b = _span_pcp(t_samp + round(0.03 * sr), t_samp + round(0.35 * sr))
                            cos_pc = float(np.dot(p_a, p_b)) if (p_a is not None and p_b is not None) else 0.0
                            if cos_pc >= 0.35:
                                continue
                    rms_d = abs(post_db - pre_db)
                    scores[t_idx] = 10.0 * cos_d + 0.25 * rms_d

            cands: list[tuple[float, int]] = []
            for t_idx in range(1, n_frames - 1):
                sc = float(scores[t_idx])
                if sc >= 2.5 and sc >= float(scores[t_idx - 1]) and sc >= float(scores[t_idx + 1]):
                    cands.append((sc, t_idx))
            cands.sort(key=lambda item: (-item[0], item[1]))
            min_sep = max(1, round(0.7 * spb_sec / hop_s))
            accepted_peaks: list[int] = []
            for _, t_idx in cands:
                if all(abs(t_idx - p) >= min_sep for p in accepted_peaks):
                    accepted_peaks.append(t_idx)
            splice_count = len(accepted_peaks)

    bars = length / (4.0 * spb_sec * sr)
    splice_rate = round(splice_count / max(bars, 0.5), 4)
    cross_section_splice_detected = bool(splice_rate >= 0.75 and splice_count >= 3)

    # 2. Causal 150-4000 Hz bandpass for 1-beat stutters & 3+3+2 re-triggering.
    hi150 = min(4000.0, 0.45 * sr)
    sos_150 = butter(3, [150.0, hi150], btype="bandpass", fs=sr, output="sos")
    y_150 = sosfilt(sos_150, layer_m)
    if hi150 > 300.0:
        sos_300 = butter(4, [300.0, hi150], btype="bandpass", fs=sr, output="sos")
        y_300 = sosfilt(sos_300, layer_m)
    else:
        y_300 = y_150
    y_sub_125 = sosfilt(butter(4, 125.0, btype="lowpass", fs=sr, output="sos"), layer_m)
    y_hp120 = sosfilt(butter(2, min(120.0, 0.25 * sr), btype="highpass", fs=sr, output="sos"), layer_m)
    p_hp120_1ms = _moving_mean_1d(y_hp120**2, max(2, round(0.0015 * sr)))
    ds_stride = max(1, round(sr / 8000.0))
    y_150_ds = y_150[::ds_stride]
    mid150_dbfs = _rms_dbfs(y_150)

    max_sh_stut = max(1, round(0.010 * sr))
    body_lo = min(spb_f // 4, round(0.065 * sr))
    body_hi = max(body_lo, spb_f - round(0.025 * sr))
    has_body_win = spb_f >= round(0.16 * sr) and (body_hi - body_lo) >= 16
    pre_off_a = round(0.045 * sr)
    pre_off_b = round(0.010 * sr)
    pre_fade_a = round(0.042 * sr)
    pre_fade_b = round(0.016 * sr)
    pre_early_a = round(0.055 * sr)
    pre_early_b = round(0.030 * sr)
    pre_late_a = round(0.025 * sr)
    post_off_2 = round(0.002 * sr)
    post_off_4 = round(0.004 * sr)
    post_off_5 = round(0.005 * sr)
    post_off_8 = round(0.008 * sr)
    post_off_16 = round(0.016 * sr)
    post_off_25 = round(0.025 * sr)
    post_off_45 = round(0.045 * sr)
    post_off_55 = round(0.055 * sr)
    post_off_95 = round(0.095 * sr)
    post_off_115 = round(0.115 * sr)
    win_half = round(0.024 * sr)
    seam_rad = round(0.012 * sr)

    def _scan_stutter_phase(phase_start: int, scan_end: int) -> tuple[list[float], list[float], int]:
        n_b = max(0, (scan_end - phase_start) // spb_f)
        bc_list: list[float] = []
        bdc_list: list[float] = []
        spikes = 0
        for b_idx in range(max(0, n_b - 1)):
            s_a = phase_start + b_idx * spb_f
            s_b = s_a + spb_f
            seg_a = y_150[s_a:s_b]
            seg_b = y_150[s_b : s_b + spb_f]
            na = float(np.linalg.norm(seg_a))
            nb_seg = float(np.linalg.norm(seg_b))
            if na > 1e-12 and nb_seg > 1e-12 and len(seg_a) > 0:
                sh_lim = min(max_sh_stut, len(seg_a) - 1)
                nfft = 1 << (2 * len(seg_a) - 1).bit_length()
                cc = np.fft.irfft(np.fft.rfft(seg_a, nfft) * np.conj(np.fft.rfft(seg_b, nfft)), n=nfft)
                best_cc = max(
                    [float(cc[0])]
                    + [float(cc[k]) for k in range(1, sh_lim + 1)]
                    + [float(cc[nfft - k]) for k in range(1, sh_lim + 1)]
                )
                bc = best_cc / (na * nb_seg)
            else:
                bc = 0.0
            bc_list.append(bc)

            if has_body_win:
                ba = seg_a[body_lo:body_hi]
                bb = seg_b[body_lo:body_hi]
                nba = float(np.linalg.norm(ba))
                nbb = float(np.linalg.norm(bb))
                if nba > 1e-12 and nbb > 1e-12:
                    sh_b = min(max_sh_stut, len(ba) - 1)
                    nfft_b = 1 << (2 * len(ba) - 1).bit_length()
                    cc_b = np.fft.irfft(np.fft.rfft(ba, nfft_b) * np.conj(np.fft.rfft(bb, nfft_b)), n=nfft_b)
                    best_ccb = max(
                        [float(cc_b[0])]
                        + [float(cc_b[k]) for k in range(1, sh_b + 1)]
                        + [float(cc_b[nfft_b - k]) for k in range(1, sh_b + 1)]
                    )
                    bdc = best_ccb / (nba * nbb)
                else:
                    bdc = 0.0
            else:
                bdc = bc
            bdc_list.append(bdc)

            if bc < 0.85 or bdc < 0.85:
                continue

            sf_idx = s_b
            p0 = max(0, sf_idx - pre_off_a)
            p1 = max(0, sf_idx - pre_off_b)
            pre_rms = _rms_dbfs(y_150[p0:p1]) if p1 > p0 else -120.0
            if pre_rms < -42.0:
                continue

            # Exempt clean 8th/16th single-note plucks via zero-lag sub-beat periodicity + decay.
            h_len = spb_f // 2
            q_len = spb_f // 4
            c_h = 0.0
            c_q = 0.0
            if h_len >= 16 and 2 * h_len <= len(seg_b):
                ha, hb = seg_b[:h_len], seg_b[h_len : 2 * h_len]
                nha, nhb = float(np.linalg.norm(ha)), float(np.linalg.norm(hb))
                if nha > 1e-12 and nhb > 1e-12:
                    c_h = float(np.dot(ha, hb) / (nha * nhb))
            if q_len >= 16 and 2 * q_len <= len(seg_b):
                qa, qb = seg_b[:q_len], seg_b[q_len : 2 * q_len]
                nqa, nqb = float(np.linalg.norm(qa)), float(np.linalg.norm(qb))
                if nqa > 1e-12 and nqb > 1e-12:
                    c_q = float(np.dot(qa, qb) / (nqa * nqb))
            is_subbeat_pluck = False
            if max(c_h, c_q) >= 0.88:
                note_len = q_len if c_q >= 0.88 else h_len
                a0 = round(0.006 * sr)
                a1 = min(note_len, post_off_25)
                e0 = max(0, note_len - post_off_25)
                e1 = note_len
                if a1 > a0 and e1 > e0:
                    decay_db = _rms_dbfs(seg_b[a0:a1]) - _rms_dbfs(seg_b[e0:e1])
                    is_subbeat_pluck = decay_db >= 4.0
            if is_subbeat_pluck:
                continue

            q_s0 = min(length, sf_idx + post_off_2)
            q_s1 = min(length, sf_idx + post_off_45)
            pre_sub = float(np.sqrt(np.mean(y_sub_125[p0:p1] ** 2))) if p1 > p0 else 0.0
            post_sub = float(np.sqrt(np.mean(y_sub_125[q_s0:q_s1] ** 2))) if q_s1 > q_s0 else 0.0
            is_kick_onset = (post_sub > pre_sub * 2.5) and (_rms_dbfs(y_sub_125[q_s0:q_s1]) >= -30.0)

            seam_hit = False
            # Stage 3: 1 ms causal HPF (> 120 Hz) V-shaped de-click fade notch check.
            pre_l0 = max(0, sf_idx - pre_fade_a)
            pre_l1 = max(0, sf_idx - pre_fade_b)
            if is_kick_onset:
                ks0 = max(0, sf_idx - round(0.015 * sr))
                ks1 = min(length, sf_idx + round(0.015 * sr))
                sub_seg = np.abs(y_sub_125[ks0:ks1])
                sub_pk = float(np.max(sub_seg)) if len(sub_seg) else 0.0
                hits = np.flatnonzero(sub_seg >= 0.15 * sub_pk) if sub_pk > 1e-12 else np.empty(0, dtype=int)
                k_onset = ks0 + int(hits[0]) if len(hits) else sf_idx
                sw0 = max(0, k_onset - round(0.012 * sr))
                sw1 = min(length, k_onset + round(0.0005 * sr))
                pw0 = min(length, sf_idx + post_off_55)
                pw1 = min(length, sf_idx + post_off_95)
            else:
                sw0 = max(0, sf_idx - round(0.015 * sr))
                sw1 = min(length, sf_idx + round(0.015 * sr))
                pw0 = min(length, sf_idx + pre_fade_b)
                pw1 = min(length, sf_idx + post_off_45)
            if (pre_l1 - pre_l0) >= 8 and (sw1 - sw0) >= 4 and (pw1 - pw0) >= 8:
                pre_db_curve = 10.0 * np.log10(np.maximum(p_hp120_1ms[pre_l0:pre_l1], 1e-12))
                s_db_curve = 10.0 * np.log10(np.maximum(p_hp120_1ms[sw0:sw1], 1e-12))
                post_db_curve = 10.0 * np.log10(np.maximum(p_hp120_1ms[pw0:pw1], 1e-12))
                s_min = float(np.min(s_db_curve))
                if (
                    (s_min - float(np.percentile(pre_db_curve, 10))) <= -6.0
                    and (float(np.percentile(post_db_curve, 25)) - s_min) >= 8.0
                    and (float(np.percentile(post_db_curve, 75)) - s_min) >= 9.0
                ):
                    seam_hit = True

            # Stage 4a: Hard/crossfade splice acceleration check for non-kick seams.
            if not seam_hit and not is_kick_onset:
                q04_end = min(length, sf_idx + post_off_4)
                q08_beg = min(length, sf_idx + post_off_8)
                q16_end = min(length, sf_idx + post_off_16)
                q25_end = min(length, sf_idx + post_off_25)
                pe0, pe1 = max(0, sf_idx - pre_early_a), max(0, sf_idx - pre_early_b)
                pl0, pl1 = max(0, sf_idx - pre_late_a), sf_idx
                r_0_4 = float(np.sqrt(np.mean(y_150[sf_idx:q04_end] ** 2))) if q04_end > sf_idx else 0.0
                r_8_16 = float(np.sqrt(np.mean(y_150[q08_beg:q16_end] ** 2))) if q16_end > q08_beg else 0.0
                post_pk = _rms_dbfs(y_150[sf_idx:q25_end]) if q25_end > sf_idx else -120.0
                pre_early = _rms_dbfs(y_150[pe0:pe1]) if pe1 > pe0 else -120.0
                pre_late = _rms_dbfs(y_150[pl0:pl1]) if pl1 > pl0 else -120.0
                clean_slow_qtr_pluck = bool(
                    (post_pk - pre_rms) >= 8.0
                    and (pre_late - pre_early) <= -0.5
                    and r_8_16 > 1e-12
                    and r_0_4 < 0.65 * r_8_16
                )
                if not clean_slow_qtr_pluck:
                    w0 = max(0, sf_idx - win_half)
                    w1 = min(length, sf_idx + win_half)
                    seam_seg = y_150[w0:w1]
                    if len(seam_seg) >= 6:
                        d2 = np.abs(np.diff(seam_seg, n=2))
                        c_idx = sf_idx - w0 - 1
                        c0 = max(0, c_idx - seam_rad)
                        c1 = min(len(d2), c_idx + seam_rad + 1)
                        if c1 > c0:
                            med_d2 = float(np.median(d2))
                            seam_max_d2 = float(np.max(d2[c0:c1]))
                            if seam_max_d2 / (med_d2 + 1e-12) >= 12.0:
                                b_body0 = sf_idx + round(0.020 * sr)
                                b_body1 = sf_idx + spb_f - round(0.020 * sr)
                                if (b_body1 - b_body0) >= 6:
                                    body_max_d2 = float(np.max(np.abs(np.diff(y_150[b_body0:b_body1], n=2))))
                                    if seam_max_d2 >= 3.5 * body_max_d2:
                                        seam_hit = True
                                else:
                                    seam_hit = True

            # Stage 4b: Post-kick sustained step (y_300) & 8 kHz AR(16) cross-kick phase mismatch.
            if not seam_hit:
                sust0 = min(length, sf_idx + post_off_55)
                sust1 = min(length, sf_idx + post_off_115)
                if p1 > p0 and sust1 > sust0:
                    r_pre_3 = _rms_dbfs(y_300[p0:p1])
                    r_sust_3 = _rms_dbfs(y_300[sust0:sust1])
                    if r_pre_3 >= -42.0 and 1.5 <= (r_sust_3 - r_pre_3) <= 8.0:
                        seam_hit = True

            if not seam_hit and is_kick_onset:
                tr0 = max(0, round((sf_idx - post_off_55) / ds_stride))
                tr1 = max(0, round((sf_idx - post_off_5) / ds_stride))
                te0 = min(len(y_150_ds), round((sf_idx + post_off_55) / ds_stride))
                te1 = min(len(y_150_ds), round((sf_idx + post_off_95) / ds_stride))
                p_ar = 16
                if (tr1 - tr0) >= (p_ar + 16) and (te1 - te0) >= 16 and te0 > tr1:
                    tr_seg = y_150_ds[tr0:tr1]
                    te_seg = y_150_ds[te0:te1]
                    tr_std = float(np.std(tr_seg))
                    if tr_std > 1e-6 and float(np.std(te_seg)) > 1e-6:
                        tr_n = tr_seg / tr_std
                        te_n = te_seg / tr_std
                        x_ar = np.lib.stride_tricks.sliding_window_view(tr_n[:-1], p_ar)[:, ::-1]
                        y_ar = tr_n[p_ar:]
                        w_ar = np.linalg.solve(x_ar.T @ x_ar + 1e-6 * np.eye(p_ar), x_ar.T @ y_ar)
                        buf = list(tr_n[-p_ar:])
                        stable = True
                        for _ in range(te1 - tr1):
                            nxt = float(np.dot(w_ar, buf[-p_ar:][::-1]))
                            if not math.isfinite(nxt) or abs(nxt) > 1e4:
                                stable = False
                                break
                            buf.append(nxt)
                        if stable:
                            pred = np.asarray(buf[p_ar + (te0 - tr1) :], dtype=np.float64)
                            n_p = float(np.linalg.norm(pred))
                            n_t = float(np.linalg.norm(te_n))
                            if n_p > 1e-9 and n_t > 1e-9:
                                ar_err = 1.0 - float(np.dot(pred, te_n) / (n_p * n_t))
                                if ar_err >= 0.14:
                                    seam_hit = True

            if seam_hit:
                spikes += 1
        return bc_list, bdc_list, spikes

    phase0 = _estimate_beat_phase(layer_m, y_150, sr, spb_f)
    beat_corr, body_corr, seam_accel_spikes = _scan_stutter_phase(phase0, length)

    if len(beat_corr) >= 3:
        max_3beat_stutter_corr = max(min(beat_corr[k : k + 3]) for k in range(len(beat_corr) - 2))
        max_3beat_body_corr = max(min(body_corr[k : k + 3]) for k in range(len(body_corr) - 2))
    else:
        max_3beat_stutter_corr = 0.0
        max_3beat_body_corr = 0.0
    p25_1beat_corr = float(np.percentile(beat_corr, 25)) if beat_corr else 0.0
    stutter_repetition_detected = bool(
        mid150_dbfs >= -45.0
        and max_3beat_stutter_corr >= 0.88
        and max_3beat_body_corr >= 0.88
        and (
            seam_accel_spikes >= 2
            or ((max_3beat_stutter_corr - p25_1beat_corr) >= 0.30 and seam_accel_spikes >= 1)
        )
    )
    if not stutter_repetition_detected and mid150_dbfs >= -45.0 and len(beat_corr) >= 2:
        run_start: int | None = None
        for k in range(len(beat_corr) + 1):
            is_hi = k < len(beat_corr) and beat_corr[k] >= 0.85 and body_corr[k] >= 0.85
            if is_hi:
                if run_start is None:
                    run_start = k
            elif run_start is not None:
                if (k - run_start) >= 2:
                    r0 = max(0, phase0 + run_start * spb_f - spb_f)
                    r1 = min(length, phase0 + (k + 1) * spb_f + spb_f)
                    ph_sub = _estimate_beat_phase(layer_m[r0:r1], y_150[r0:r1], sr, spb_f)
                    ph_abs = (r0 + ph_sub) % spb_f
                    if min((ph_abs - phase0) % spb_f, (phase0 - ph_abs) % spb_f) > round(0.004 * sr):
                        bc_s, bdc_s, sp_s = _scan_stutter_phase(r0 + ph_sub, r1)
                        if len(bc_s) >= 3:
                            m3s = max(min(bc_s[j : j + 3]) for j in range(len(bc_s) - 2))
                            m3bs = max(min(bdc_s[j : j + 3]) for j in range(len(bdc_s) - 2))
                            if m3s >= 0.88 and m3bs >= 0.88 and (sp_s >= 2 or ((m3s - p25_1beat_corr) >= 0.30 and sp_s >= 1)):
                                max_3beat_stutter_corr = max(max_3beat_stutter_corr, m3s)
                                seam_accel_spikes = max(seam_accel_spikes, sp_s)
                                stutter_repetition_detected = True
                                break
                run_start = None

    # 3. Forced 3+3+2 re-triggering (including beat-2/half-beat shifted phases within each bar).
    hop10 = max(1, round(0.010 * sr))
    nb10 = length // hop10
    if nb10 >= 4:
        rms10 = np.sqrt(np.mean(y_150[: nb10 * hop10].reshape(nb10, hop10) ** 2, axis=1) + 1e-12)
        odf10 = np.maximum(0.0, np.diff(rms10))
        odf_pk_ratio = float(np.max(odf10)) / (float(np.mean(rms10)) + 1e-12) if len(odf10) else 0.0
    else:
        odf_pk_ratio = 0.0

    bar_f = 4 * spb_f
    n_bars_int = length // bar_f
    f15 = round(1.5 * spb_f)
    f10 = spb_f
    max_bar_15b_corr = 0.0
    retrigger_332_detected = False
    for bar_idx in range(n_bars_int):
        for ph in (0.0, 0.5, 1.0):
            b0 = bar_idx * bar_f + round(ph * spb_f)
            if b0 + 2 * f15 > length or b0 + 2 * f10 > length or f15 <= 0 or f10 <= 0:
                continue
            c15_a = y_150[b0 : b0 + f15]
            c15_b = y_150[b0 + f15 : b0 + 2 * f15]
            n1, n2 = float(np.linalg.norm(c15_a)), float(np.linalg.norm(c15_b))
            rw15 = float(np.dot(c15_a, c15_b) / (n1 * n2)) if (n1 > 1e-12 and n2 > 1e-12) else 0.0
            max_bar_15b_corr = max(max_bar_15b_corr, rw15)

            c10_a = y_150[b0 : b0 + f10]
            c10_b = y_150[b0 + f10 : b0 + 2 * f10]
            m1, m2 = float(np.linalg.norm(c10_a)), float(np.linalg.norm(c10_b))
            rw10 = float(np.dot(c10_a, c10_b) / (m1 * m2)) if (m1 > 1e-12 and m2 > 1e-12) else 0.0
            if mid150_dbfs >= -45.0 and odf_pk_ratio >= 0.20 and rw15 >= 0.70 and rw10 < 0.45:
                retrigger_332_detected = True

    groove_disruption_detected = bool(
        cross_section_splice_detected or stutter_repetition_detected or retrigger_332_detected
    )
    return {
        "cross_section_splice_detected": cross_section_splice_detected,
        "splice_discontinuity_count": int(splice_count),
        "splice_discontinuity_rate_per_bar": round(float(splice_rate), 4),
        "stutter_repetition_detected": stutter_repetition_detected,
        "max_3beat_stutter_corr": round(float(max_3beat_stutter_corr), 4),
        "p25_1beat_corr": round(float(p25_1beat_corr), 4),
        "seam_accel_spikes": int(seam_accel_spikes),
        "retrigger_332_detected": retrigger_332_detected,
        "max_bar_15b_corr": round(float(max_bar_15b_corr), 4),
        "groove_disruption_detected": groove_disruption_detected,
    }


def _smooth_attack_envelope_ok(
    layer_m: np.ndarray,
    y_sub_125: np.ndarray,
    layer_mid250_dbfs: float,
    use_mask: np.ndarray,
    pks: list[int],
    hop10: int,
    sr: int,
) -> bool:
    """Return True when retriggered onsets exhibit >= 2 ms ramp rather than 0 ms tremolo step jumps."""
    if not pks or len(layer_m) < max(32, round(0.030 * sr)) or len(use_mask) == 0:
        return False
    sub_rms = _rms_dbfs(y_sub_125)
    src = (
        sosfilt(butter(2, 110.0, btype="highpass", fs=sr, output="sos"), layer_m)
        if sub_rms >= layer_mid250_dbfs - 10.0
        else layer_m
    )
    hop_f = max(1, round(0.00025 * sr))
    w5 = max(8, round(0.0050 * sr))
    w10 = max(12, round(0.0100 * sr))
    w45 = max(4, round(0.0045 * sr))
    if len(src) <= w10 + w45 + 32 * hop_f:
        return False

    ana = np.abs(hilbert(src))
    cana = np.concatenate([[0.0], np.cumsum(ana)])
    nf5 = (len(src) - w5) // hop_f + 1
    starts5 = np.arange(nf5) * hop_f
    h5 = (cana[starts5 + w5] - cana[starts5]) / float(w5)

    sq = src**2
    csq = np.concatenate([[0.0], np.cumsum(sq)])
    nf10 = (len(src) - w10) // hop_f + 1
    starts10 = np.arange(nf10) * hop_f
    e10 = np.sqrt(np.maximum(0.0, (csq[starts10 + w10] - csq[starts10]) / float(w10)) + 1e-12)
    ph45 = np.max(np.lib.stride_tricks.sliding_window_view(np.abs(src), w45)[::hop_f], axis=1)

    idx10 = np.minimum(len(use_mask) - 1, (starts10 + w10 // 2) // hop10)
    k_mask_f = use_mask[idx10]

    d25 = max(1, round(0.0025 / (hop_f / sr)))
    pre10_h = max(4, round(0.0100 / (hop_f / sr)))
    rad_pre = max(12, round(0.025 / (hop_f / sr)))
    rad_lo = max(6, round(0.015 / (hop_f / sr)))
    rad_hi = max(6, round(0.015 / (hop_f / sr)))
    rad_mask_pre = max(12, round(0.025 / (hop_f / sr)))
    rad_mask_post = max(5, round(0.010 / (hop_f / sr)))
    off45 = (w10 - w45) // hop_f
    pad_pre4 = max(2, round(0.004 / (hop_f / sr)))
    pad_post6 = max(2, round(0.006 / (hop_f / sr)))
    hop_f_ms = (hop_f / float(sr)) * 1000.0

    fwds45: list[float] = []
    fwds45_hi: list[float] = []
    jh5s: list[float] = []
    h_pdrops: list[float] = []
    for k_i in pks:
        cf = round((k_i * hop10 + hop10 // 2) / hop_f)
        if cf < rad_pre + 30 or cf + rad_hi + 30 >= min(len(e10), len(ph45)):
            continue
        if not np.all(k_mask_f[max(0, cf - rad_mask_pre) : min(nf10, cf + rad_mask_post)]):
            continue
        pkh = (cf - rad_lo) + int(np.argmax(h5[cf - rad_lo : cf + rad_hi]))
        lbh = max(0, pkh - rad_pre)
        mnh = lbh + int(np.argmin(h5[lbh : pkh + 1]))
        sph = float(h5[pkh] - h5[mnh])
        if sph > 1e-9 and pkh > mnh + d25:
            jh5s.append(float(np.max(h5[mnh + d25 : pkh + 1] - h5[mnh : pkh + 1 - d25])) / sph)
            if mnh >= pre10_h and h5[pkh] > 1e-9:
                h_pdrops.append(float(h5[mnh - pre10_h] - h5[mnh]) / float(h5[pkh]))

        pk10 = (cf - rad_lo) + int(np.argmax(e10[cf - rad_lo : cf + rad_hi]))
        lb0 = max(0, pk10 - rad_pre)
        mn10 = lb0 + int(np.argmin(e10[lb0 : pk10 + 1]))
        s0_45 = max(0, mn10 + off45 - pad_pre4)
        s1_45 = min(len(ph45), pk10 + off45 + pad_post6)
        seg45 = ph45[s0_45:s1_45]
        if len(seg45) <= 4:
            continue
        pk_i4 = int(np.argmax(seg45))
        mn_i4 = int(np.argmin(seg45[: pk_i4 + 1])) if pk_i4 > 0 else 0
        lo4, hi4 = float(seg45[mn_i4]), float(seg45[pk_i4])
        sp4 = hi4 - lo4
        if sp4 <= 1e-9:
            continue
        i20 = i50 = i75 = i85 = None
        for idx_s in range(mn_i4, pk_i4 + 1):
            if i20 is None and seg45[idx_s] >= lo4 + 0.20 * sp4:
                i20 = idx_s
            if i50 is None and seg45[idx_s] >= lo4 + 0.50 * sp4:
                i50 = idx_s
            if i20 is not None and i75 is None and seg45[idx_s] >= lo4 + 0.75 * sp4:
                i75 = idx_s
            if i50 is not None and i85 is None and seg45[idx_s] >= lo4 + 0.85 * sp4:
                i85 = idx_s
        if i20 is not None and i75 is not None:
            fwds45.append((i75 - i20) * hop_f_ms)
        if i50 is not None and i85 is not None:
            fwds45_hi.append((i85 - i50) * hop_f_ms)

    if not fwds45 or not fwds45_hi or not jh5s:
        return False
    p10_fwd = float(np.percentile(fwds45, 10))
    p25_fwd = float(np.percentile(fwds45, 25))
    p50_fwd = float(np.median(fwds45))
    p25_hi = float(np.percentile(fwds45_hi, 25))
    p50_jh5 = float(np.median(jh5s))
    med_h_pdrop = float(np.median(h_pdrops)) if h_pdrops else 0.0

    # Carrier-beat notch guard: reject 1 ms ramped tremolos whose ph45 20->75% stretches across
    # a beat lobe while 50->85% stays near-instantaneous and pre-onset analytic decay is flat.
    if p50_fwd >= 2.0 and p25_hi < 0.45 and p50_jh5 >= 0.55 and med_h_pdrop < 0.025:
        return False

    jh5_ok = (p50_jh5 < 0.62) or (p50_jh5 < 0.64 and med_h_pdrop >= 0.025)
    return bool(
        jh5_ok
        and (
            (p10_fwd >= 0.70 and p25_fwd >= 0.70)
            or (p10_fwd >= 0.44 and p50_fwd >= 0.48)
        )
    )


def _audit_tremolo_gating(layer_m: np.ndarray, sr: int, ref_bpm: float) -> dict:
    """Guard B: detect rapid 250-3500 Hz midrange tremolo/gating fighting the beat pocket."""
    hi250 = min(3500.0, 0.45 * sr)
    sos_m250 = butter(2, [250.0, hi250], btype="bandpass", fs=sr, output="sos")
    y_m250 = _sos_filter(sos_m250, layer_m, zero_phase=True)
    layer_mid250_dbfs = _rms_dbfs(y_m250)

    hop10 = max(1, round(0.010 * sr))
    nb250 = len(y_m250) // hop10
    if nb250 < 10 or layer_mid250_dbfs < -80.0:
        return {
            "tremolo_gating_detected": False,
            "dominant_mod_cycles_per_beat": 0.0,
            "tremolo_mod_index": 0.0,
            "tremolo_depth_db": 0.0,
            "mid250_duty_fraction": 0.0,
        }

    env250 = np.sqrt(np.mean(y_m250[: nb250 * hop10].reshape(nb250, hop10) ** 2, axis=1) + 1e-12)
    env_sm = median_filter(env250, size=min(3, len(env250)))

    sos_sub = butter(4, 125.0, btype="lowpass", fs=sr, output="sos")
    y_sub_125 = _sos_filter(sos_sub, layer_m, zero_phase=True)
    sub_hop = np.sqrt(np.mean(y_sub_125[: nb250 * hop10].reshape(nb250, hop10) ** 2, axis=1) + 1e-12)
    k_mask = np.ones(nb250, dtype=bool)
    mask_pre_hops = max(1, round(0.030 * sr / hop10))
    mask_post_hops = max(1, round(0.105 * sr / hop10))
    kick_post_w = round(0.045 * sr)
    for hi in range(nb250):
        pre_s = float(np.mean(sub_hop[max(0, hi - 4) : max(0, hi - 1)])) if hi >= 2 else 0.0
        q0 = hi * hop10
        q1 = min(len(y_sub_125), q0 + kick_post_w)
        if sub_hop[hi] > pre_s * 2.5 and _rms_dbfs(y_sub_125[q0:q1]) >= -24.0:
            k_mask[max(0, hi - mask_pre_hops) : min(nb250, hi + mask_post_hops)] = False
    use_mask = k_mask if int(np.sum(k_mask)) >= max(10, nb250 // 2) else np.ones(nb250, dtype=bool)
    unmasked_idx = np.flatnonzero(use_mask)
    env_eval = env_sm[use_mask]
    env_raw = env250[use_mask]

    p95 = float(np.percentile(env_eval, 95))
    p90 = float(np.percentile(env_eval, 90))
    p10 = float(np.percentile(env_eval, 10))
    duty_frac = float(np.mean(env_eval >= 0.12 * p90)) if p90 > 1e-12 else 0.0
    tremolo_depth_db = 20.0 * math.log10(max(p90, 1e-9) / max(p10, 1e-9)) if p90 > p10 else 0.0
    t_sec = (unmasked_idx.astype(np.float64) + 0.5) * (hop10 / float(sr))
    t_b = t_sec * (ref_bpm / 60.0)
    mfs = np.linspace(0.5, 4.5, 81)

    def _mod_stats(arr: np.ndarray) -> tuple[float, float, float]:
        m_env = float(np.mean(arr))
        cent = arr - m_env
        amps = np.array(
            [2.0 * abs(complex(np.mean(cent * np.exp(-2j * math.pi * mf * t_b)))) / (m_env + 1e-12) for mf in mfs]
        )
        pk_idx = int(np.argmax(amps))
        dom = float(mfs[pk_idx])
        m_idx = float(amps[pk_idx])
        h_mod = (
            2.0
            * math.sqrt(
                sum(
                    abs(complex(np.mean(cent * np.exp(-2j * math.pi * (h * dom) * t_b)))) ** 2
                    for h in (1, 2, 3, 4)
                )
            )
            / (m_env + 1e-12)
        )
        return dom, m_idx, h_mod

    dominant_mod, mod_index, harm_mod = _mod_stats(env_eval)
    use_raw_env = False
    if dominant_mod >= 2.5:
        dominant_mod, mod_index, harm_mod = _mod_stats(env_raw)
        use_raw_env = True
    else:
        dom_raw, mod_raw, harm_raw = _mod_stats(env_raw)
        if dom_raw >= 2.5 and mod_raw > mod_index:
            dominant_mod, mod_index, harm_mod = dom_raw, mod_raw, harm_raw
            use_raw_env = True

    # Inspect spectral steadiness and tonality across modulated peaks to separate
    # stationary chop/tremolo gates from melodic arpeggios and percussive breaks.
    hop_sec_m = hop10 / float(sr)
    win_s = min(len(y_m250), max(64, round(0.040 * sr)))
    win_hops = max(1, math.ceil((win_s / 2) / hop10))
    freqs_m = np.fft.rfftfreq(win_s, 1.0 / sr)
    fmask_m = (freqs_m >= 250.0) & (freqs_m <= hi250)
    hann_m = np.hanning(win_s)
    win_long = min(len(y_m250), max(64, round(0.200 * sr)))
    freqs_long = np.fft.rfftfreq(win_long, 1.0 / sr)
    fmask_long = (freqs_long >= 250.0) & (freqs_long <= hi250)
    pc_idx = (
        np.round(12.0 * np.log2(freqs_long[fmask_long] / 440.0)).astype(int) % 12
        if np.any(fmask_long)
        else np.zeros(0, dtype=int)
    )
    hann_long = np.hanning(win_long)

    min_dist = max(2, round(0.6 * (60.0 / (ref_bpm * max(dominant_mod, 0.5))) / hop_sec_m))
    pk_thresh = max(0.35 * p90, p10 + 0.30 * max(0.0, p95 - p10))
    pks: list[int] = []
    for j in range(1, nb250 - 1):
        if not np.all(use_mask[max(0, j - win_hops) : min(nb250, j + win_hops + 1)]):
            continue
        if env_sm[j] >= pk_thresh and env_sm[j] >= env_sm[j - 1] and env_sm[j] >= env_sm[j + 1]:
            if not pks or (j - pks[-1]) >= min_dist:
                pks.append(j)
            elif env_sm[j] > env_sm[pks[-1]]:
                pks[-1] = j
    if len(pks) < 2:
        pks = []
        for j in range(1, len(env_eval) - 1):
            if env_eval[j] >= pk_thresh and env_eval[j] >= env_eval[j - 1] and env_eval[j] >= env_eval[j + 1]:
                orig_i = int(unmasked_idx[j])
                if not pks or (orig_i - pks[-1]) >= min_dist:
                    pks.append(orig_i)
                elif env_eval[j] > env_sm[pks[-1]]:
                    pks[-1] = orig_i
    specs: list[np.ndarray] = []
    flats: list[float] = []
    chromas: list[np.ndarray] = []
    if np.any(fmask_m):
        for k_i in pks:
            c_f = k_i * hop10 + hop10 // 2
            s0 = max(0, min(len(y_m250) - win_s, c_f - win_s // 2))
            sp = np.abs(np.fft.rfft(y_m250[s0 : s0 + win_s] * hann_m))[fmask_m]
            norm_sp = float(np.linalg.norm(sp))
            if norm_sp > 1e-12:
                specs.append(sp / norm_sp)
                pw = np.maximum(sp**2, 1e-18)
                flats.append(float(np.exp(np.mean(np.log(pw))) / np.mean(pw)))
            if np.any(fmask_long):
                s0_l = max(0, min(len(y_m250) - win_long, c_f - win_long // 2))
                sp_l = np.abs(np.fft.rfft(y_m250[s0_l : s0_l + win_long] * hann_long))[fmask_long]
                ch = np.bincount(pc_idx, weights=sp_l**2, minlength=12).astype(np.float64)
                nch = float(np.linalg.norm(ch))
                if nch > 1e-12:
                    chromas.append(ch / nch)
    adj_sims = [float(np.dot(specs[i], specs[i + 1])) for i in range(len(specs) - 1)]
    med_sim = float(np.median(adj_sims)) if adj_sims else 0.0
    adj_csims = [float(np.dot(chromas[i], chromas[i + 1])) for i in range(len(chromas) - 1)]
    med_chroma_sim = float(np.median(adj_csims)) if adj_csims else 0.0
    med_flat = float(np.median(flats)) if flats else 1.0
    if pks:
        pk_src = env250 if use_raw_env else env_sm
        p10_src = float(np.percentile(env_raw, 10)) if use_raw_env else p10
        pk_med = float(np.median(pk_src[pks]))
        db_pk = 20.0 * math.log10(max(pk_med, 1e-9) / max(p10_src, 1e-9)) if pk_med > p10_src else 0.0
        tremolo_depth_db = max(tremolo_depth_db, db_pk)

    env_macro = np.convolve(np.pad(env250, 1, mode="edge"), np.array([0.25, 0.5, 0.25]), mode="valid")
    consec_mask = use_mask[:-1] & use_mask[1:]
    de = np.diff(env_macro)[consec_mask] if np.any(consec_mask) else np.diff(env_macro)
    pos_de = de[de > 0.0]
    neg_de = -de[de < 0.0]
    pos_p90 = float(np.percentile(pos_de, 90)) if len(pos_de) else 0.0
    neg_p90 = float(np.percentile(neg_de, 90)) if len(neg_de) else 0.0
    asymmetric_pluck = bool(
        duty_frac >= 0.20
        and neg_p90 > 1e-9
        and (pos_p90 / neg_p90) >= 1.50
    )
    med_env_cyc_corr = 0.0
    smooth_attack = False
    if asymmetric_pluck:
        cyc_hops_f = max(4.0, (60.0 / (ref_bpm * max(dominant_mod, 0.5))) / hop_sec_m)
        cyc_h = max(4, round(cyc_hops_f))
        n_cyc = int(nb250 / cyc_hops_f)
        has_kick_mask = not bool(np.all(use_mask))
        min_ov = max(3, cyc_h // 3) if has_kick_mask else max(3, cyc_h // 2)
        cyc_corrs: list[float] = []
        for step_cyc in ((1, max(1, round(dominant_mod))) if has_kick_mask else (1,)):
            for c_i in range(max(0, n_cyc - step_cyc)):
                s_a = round(c_i * cyc_hops_f)
                s_b = round((c_i + step_cyc) * cyc_hops_f)
                if s_a + cyc_h > nb250 or s_b + cyc_h > nb250:
                    continue
                ca = env_sm[s_a : s_a + cyc_h]
                cb = env_sm[s_b : s_b + cyc_h]
                cm = use_mask[s_a : s_a + cyc_h] & use_mask[s_b : s_b + cyc_h]
                if int(np.sum(cm)) >= min_ov:
                    ca_m, cb_m = ca[cm], cb[cm]
                    na, nb_c = float(np.linalg.norm(ca_m)), float(np.linalg.norm(cb_m))
                    if na > 1e-12 and nb_c > 1e-12:
                        cyc_corrs.append(float(np.dot(ca_m, cb_m)) / (na * nb_c))
            if cyc_corrs:
                break
        med_env_cyc_corr = float(np.median(cyc_corrs)) if cyc_corrs else 0.0
        if med_env_cyc_corr >= 0.85:
            smooth_attack = _smooth_attack_envelope_ok(
                layer_m, y_sub_125, layer_mid250_dbfs, use_mask, pks, hop10, sr
            )
    clean_retriggered_pluck = bool(asymmetric_pluck and med_env_cyc_corr >= 0.85 and smooth_attack)

    sim_ok = (med_sim >= 0.70) or (med_chroma_sim >= 0.65)
    flat_ok = med_flat < 0.030
    if (
        not flat_ok
        and med_flat < 0.18
        and sim_ok
        and mod_index >= 0.45
        and harm_mod >= 0.55
        and tremolo_depth_db >= 6.0
    ):
        sw_h = min(len(y_m250), max(256, 1 << max(8, math.ceil(math.log2(0.080 * sr)))))
        sh_h = max(64, sw_h // 2)
        if len(y_m250) >= sw_h:
            starts_h = np.arange(0, len(y_m250) - sw_h + 1, sh_h)
            c_hops = np.minimum(nb250 - 1, (starts_h + sw_h // 2) // hop10)
            keep_h = use_mask[c_hops]
            frames_h = np.lib.stride_tricks.sliding_window_view(y_m250, sw_h)[::sh_h]
            if int(np.sum(keep_h)) >= 3:
                frames_h = frames_h[keep_h]
            fr_h = np.fft.rfftfreq(sw_h, 1.0 / sr)
            vm_h = (fr_h >= 250.0) & (fr_h <= hi250)
            if np.any(vm_h) and len(frames_h) >= 1:
                sp_h = np.abs(np.fft.rfft(frames_h * np.hanning(sw_h), axis=1))[:, vm_h].T
                h_sp = median_filter(sp_h, size=(1, min(9, sp_h.shape[1]))) if sp_h.shape[1] >= 3 else sp_h
                mp_h = np.maximum(np.mean(h_sp**2, axis=1), 1e-18)
                hpss_flat = float(np.exp(np.mean(np.log(mp_h))) / np.mean(mp_h))
                flat_ok = hpss_flat < 0.09

    duty_ok = (duty_frac >= 0.40) or (duty_frac >= 0.15 and mod_index >= 0.80 and med_flat < 0.020)
    hrat_min = 1.22 if use_raw_env else 1.15
    mod_ok = (mod_index >= 0.35) or (harm_mod >= 0.355 and harm_mod >= hrat_min * mod_index)
    detected = bool(
        layer_mid250_dbfs >= -48.0
        and duty_ok
        and 1.4 <= dominant_mod <= 4.5
        and mod_ok
        and tremolo_depth_db >= 5.0
        and sim_ok
        and flat_ok
        and not clean_retriggered_pluck
    )
    return {
        "tremolo_gating_detected": detected,
        "dominant_mod_cycles_per_beat": round(dominant_mod, 4),
        "tremolo_mod_index": round(mod_index, 4),
        "tremolo_depth_db": round(float(tremolo_depth_db), 3),
        "mid250_duty_fraction": round(duty_frac, 4),
    }


def _sustained_upper_harmonic_stats(mono: np.ndarray, sr: int) -> tuple[float, float, float, float, float, int]:
    """Compute sustained HPSS centroid, 2.6-8 kHz dBFS, flatness, 300-2600 Hz dBFS, and upper peak count."""
    sw = min(len(mono), max(256, 1 << max(8, round(math.log2(0.0213 * sr)))))
    if sw < 64:
        return 20.0, -120.0, 1.0, 1.0, -120.0, 0
    sh = max(64, sw // 2)
    freqs = np.fft.rfftfreq(sw, 1.0 / sr)
    hi_lim = min(8000.0, 0.45 * sr)
    valid = (freqs >= 80.0) & (freqs <= hi_lim)
    if not np.any(valid):
        return 20.0, -120.0, 1.0, 1.0, -120.0, 0
    f_sel = freqs[valid]
    hann_s = np.hanning(sw)
    frames_view = np.lib.stride_tricks.sliding_window_view(mono, sw)[::sh]
    n_frames = len(frames_view)
    if n_frames == 0:
        return 20.0, -120.0, 1.0, 1.0, -120.0, 0

    sp = np.empty((len(f_sel), n_frames), dtype=np.float64)
    chunk = 2048
    for i0 in range(0, n_frames, chunk):
        i1 = min(n_frames, i0 + chunk)
        sp[:, i0:i1] = np.abs(np.fft.rfft(frames_view[i0:i1] * hann_s, axis=1))[:, valid].T

    h_sp = median_filter(sp, size=(1, min(9, n_frames))) if n_frames >= 3 else sp
    mean_p = np.mean(h_sp**2, axis=1)
    tot_p = float(np.sum(mean_p))
    cent_hz = float(np.sum(f_sel * mean_p) / tot_p) if tot_p > 1e-18 else 20.0

    norm_den = float(sw**2) * 0.375
    up_mask = (f_sel >= 2600.0) & (f_sel <= hi_lim)
    if np.any(up_mask):
        up_p = mean_p[up_mask]
        up_ms = 2.0 * float(np.sum(up_p)) / norm_den
        up_dbfs = 10.0 * math.log10(max(up_ms, 1e-12))
        up_pos = np.maximum(up_p, 1e-18)
        up_flat = float(np.exp(np.mean(np.log(up_pos))) / np.mean(up_pos)) if float(np.mean(up_p)) > 1e-18 else 1.0
    else:
        up_dbfs = -120.0
        up_flat = 1.0

    air_mask = (f_sel >= 3500.0) & (f_sel <= hi_lim)
    if np.any(air_mask):
        air_p = mean_p[air_mask]
        air_pos = np.maximum(air_p, 1e-18)
        air_flat = float(np.exp(np.mean(np.log(air_pos))) / np.mean(air_pos)) if float(np.mean(air_p)) > 1e-18 else 1.0
    else:
        air_flat = 1.0

    mid_mask = (f_sel >= 300.0) & (f_sel <= min(2600.0, hi_lim))
    if np.any(mid_mask):
        mid_ms = 2.0 * float(np.sum(mean_p[mid_mask])) / norm_den
        sust_mid_dbfs = 10.0 * math.log10(max(mid_ms, 1e-12))
    else:
        sust_mid_dbfs = -120.0

    sh_mask = (f_sel >= 1300.0) & (f_sel <= min(6500.0, hi_lim))
    n_upper_peaks = 0
    if np.any(sh_mask):
        sh_p = mean_p[sh_mask]
        sh_max = float(np.max(sh_p))
        if sh_max > 1e-18:
            thresh = 0.08 * sh_max
            if len(sh_p) == 1:
                n_upper_peaks = 1
            else:
                if sh_p[0] >= thresh and sh_p[0] > sh_p[1]:
                    n_upper_peaks += 1
                for idx_p in range(1, len(sh_p) - 1):
                    if sh_p[idx_p] >= thresh and sh_p[idx_p] >= sh_p[idx_p - 1] and sh_p[idx_p] >= sh_p[idx_p + 1]:
                        n_upper_peaks += 1
                if sh_p[-1] >= thresh and sh_p[-1] > sh_p[-2]:
                    n_upper_peaks += 1

    return cent_hz, up_dbfs, min(1.0, max(0.0, up_flat)), min(1.0, max(0.0, air_flat)), sust_mid_dbfs, n_upper_peaks


def _sustained_octave_mirror_stats(host_m: np.ndarray, layer_m: np.ndarray, sr: int) -> tuple[float, int]:
    """Measure SR-invariant log-frequency +12st sustained HPSS mirroring and fine-grid 1.3-6.5 kHz peaks."""
    n = min(len(host_m), len(layer_m))
    sw = max(256, min(n, 1 << max(8, round(math.log2(0.085 * sr)))))
    if n < sw or sw < 64:
        return 0.0, 0
    sh = max(128, sw // 2)
    freqs = np.fft.rfftfreq(sw, 1.0 / sr)
    hi_lim = min(8000.0, 0.45 * sr)
    valid = (freqs >= 80.0) & (freqs <= hi_lim)
    if not np.any(valid) or hi_lim <= 220.0:
        return 0.0, 0
    f_sel = freqs[valid]
    hann = np.hanning(sw)

    def _mean_hpss_pow(mono: np.ndarray) -> np.ndarray:
        frames_view = np.lib.stride_tricks.sliding_window_view(mono[:n], sw)[::sh]
        nf = len(frames_view)
        if nf == 0:
            return np.zeros(len(f_sel), dtype=np.float64)
        if nf > 400:
            idx = np.linspace(0, nf - 1, 400, dtype=int)
            frames_view = frames_view[idx]
            nf = len(frames_view)
        sp = np.empty((len(f_sel), nf), dtype=np.float64)
        chunk = 256
        for i0 in range(0, nf, chunk):
            i1 = min(nf, i0 + chunk)
            sp[:, i0:i1] = np.abs(np.fft.rfft(frames_view[i0:i1] * hann, axis=1))[:, valid].T
        h_sp = median_filter(sp, size=(1, min(9, nf))) if nf >= 3 else sp
        return np.mean(h_sp**2, axis=1)

    hp = _mean_hpss_pow(host_m)
    lp = _mean_hpss_pow(layer_m)

    bpo = 36
    n_oct = math.log2(hi_lim / 110.0)
    n_bins = max(bpo + 2, round(n_oct * bpo) + 1)
    f_log = 110.0 * (2.0 ** (np.arange(n_bins, dtype=np.float64) / float(bpo)))
    f_log = f_log[f_log <= hi_lim]
    if len(f_log) <= bpo:
        return 0.0, 0
    h_mag = np.interp(f_log, f_sel, np.sqrt(np.maximum(hp, 0.0)))
    l_mag = np.interp(f_log, f_sel, np.sqrt(np.maximum(lp, 0.0)))
    idx_220 = int(np.searchsorted(f_log, 220.0))
    if len(f_log) - idx_220 <= bpo:
        return 0.0, 0
    h_sub = h_mag[idx_220:-bpo]
    l_sub = l_mag[idx_220 + bpo :]
    nh = float(np.linalg.norm(h_sub))
    nl = float(np.linalg.norm(l_sub))
    c12 = float(np.dot(h_sub, l_sub) / (nh * nl)) if (nh > 1e-12 and nl > 1e-12) else 0.0

    sh_mask = (f_sel >= 1300.0) & (f_sel <= min(6500.0, hi_lim))
    n_pks_fine = 0
    if np.any(sh_mask):
        sh_p = lp[sh_mask]
        sh_max = float(np.max(sh_p))
        if sh_max > 1e-18:
            thresh = 0.08 * sh_max
            if len(sh_p) == 1:
                n_pks_fine = 1
            else:
                if sh_p[0] >= thresh and sh_p[0] > sh_p[1]:
                    n_pks_fine += 1
                for idx_p in range(1, len(sh_p) - 1):
                    if sh_p[idx_p] >= thresh and sh_p[idx_p] >= sh_p[idx_p - 1] and sh_p[idx_p] >= sh_p[idx_p + 1]:
                        n_pks_fine += 1
                if sh_p[-1] >= thresh and sh_p[-1] > sh_p[-2]:
                    n_pks_fine += 1
    return c12, n_pks_fine


def _aligned_band_similarity(
    h_band: np.ndarray,
    l_band: np.ndarray,
    sr: int,
    max_lag_ms: float,
) -> tuple[float, float, float]:
    """Compute lag-aligned correlation and orthogonal residual (fraction & dBFS) within +/- max_lag_ms."""
    n_len = len(h_band)
    if n_len < 4 or float(np.linalg.norm(h_band)) <= 1e-12 or float(np.linalg.norm(l_band)) <= 1e-12:
        return 0.0, 1.0, -120.0

    max_sh_s = min(n_len // 4, max(0, round(max_lag_ms * 0.001 * sr)))
    best_sh = 0
    if max_sh_s > 0:
        nfft = 1 << (2 * n_len - 1).bit_length()
        cc = np.fft.irfft(np.fft.rfft(l_band, nfft) * np.conj(np.fft.rfft(h_band, nfft)), n=nfft)
        best_cc = float(cc[0])
        for k in range(1, max_sh_s + 1):
            v_pos = float(cc[k])
            if v_pos > best_cc:
                best_cc = v_pos
                best_sh = k
            v_neg = float(cc[nfft - k])
            if v_neg > best_cc:
                best_cc = v_neg
                best_sh = -k

    if best_sh == 0:
        h_ov, l_ov = h_band, l_band
    elif best_sh > 0:
        h_ov, l_ov = h_band[:-best_sh], l_band[best_sh:]
    else:
        h_ov, l_ov = h_band[-best_sh:], l_band[:best_sh]

    hh = float(np.dot(h_ov, h_ov))
    ll = float(np.dot(l_ov, l_ov))
    if hh <= 1e-18 or ll <= 1e-18:
        return 0.0, 1.0, -120.0
    hl = float(np.dot(h_ov, l_ov))
    corr_aligned = max(0.0, min(1.0, hl / math.sqrt(hh * ll)))
    alpha = max(0.0, hl / hh)
    resid = l_ov - alpha * h_ov
    resid_frac = float(np.dot(resid, resid)) / ll
    return corr_aligned, resid_frac, _rms_dbfs(resid)


def _match_rational_fold(obs_bpm: float | None, ref_bpm: float | None) -> str | None:
    if obs_bpm is None or ref_bpm is None or ref_bpm <= 0.0:
        return None
    ratio = obs_bpm / ref_bpm
    rational_folds = (
        ("2x", 2.0),
        ("0.5x", 0.5),
        ("4:3", 4.0 / 3.0),
        ("3:4", 0.75),
        ("3:2", 1.5),
        ("2:3", 2.0 / 3.0),
    )
    best_err = 1.0
    matched: str | None = None
    for label, r_target in rational_folds:
        err = abs(ratio - r_target) / r_target
        if err <= 0.035 and err < best_err:
            best_err = err
            matched = label
    return matched


def _audit_bpm_fold(
    *,
    o_layer: np.ndarray,
    layer_rms: np.ndarray,
    hop_sec: float,
    source_bpm: float | None,
    layer_bpm: float | None,
    low_bpm: float | None = None,
    host_bpm: float | None,
    bpm_arg: float | None,
    ref_bpm: float,
    grid_aligned: bool,
) -> dict:
    """Guard D: detect unaligned source BPM folds (2x, 0.5x, 4:3, 3:4, 3:2, 2:3) vs aligned octave meter."""
    target_bpm = host_bpm if (bpm_arg is None and host_bpm is not None) else ref_bpm
    layer_rhythmic = False
    if len(layer_rms) >= 8:
        r_sm = gaussian_filter1d(layer_rms, sigma=2.5)
        mean_r = float(np.mean(r_sm))
        if mean_r > 1e-9:
            odf_sm = np.maximum(0.0, np.diff(r_sm))
            if len(odf_sm) and (float(np.percentile(odf_sm, 99)) / mean_r) >= 0.025:
                layer_rhythmic = True

    has_target = (bpm_arg is not None) or (host_bpm is not None)
    fold_relation: str | None = None
    layer_fold: str | None = None
    source_fold: str | None = None
    obs_bpm: float | None = None

    if has_target and target_bpm > 0.0:
        if layer_rhythmic and layer_bpm is not None:
            layer_fold = _match_rational_fold(layer_bpm, target_bpm)
        if source_bpm is None and layer_fold not in (None, "2x", "0.5x"):
            low_matches_target = bool(
                low_bpm is not None and abs(low_bpm - target_bpm) / max(target_bpm, 1e-6) <= 0.035
            )
            acf_target = 0.0
            nb = len(o_layer)
            lag_t = round(60.0 / (target_bpm * hop_sec))
            if nb * hop_sec >= 2.5 and 2 <= lag_t < nb and float(np.std(o_layer)) > 1e-6:
                sm_o = gaussian_filter1d(o_layer, sigma=0.8)
                den_o = float(np.dot(sm_o, sm_o))
                if den_o > 1e-12:
                    acf_target = float(np.dot(sm_o[:-lag_t], sm_o[lag_t:]) / den_o)
            if low_matches_target or (
                low_bpm is None and layer_fold in ("4:3", "3:4") and grid_aligned and acf_target >= 0.18
            ):
                layer_fold = None
                layer_bpm = low_bpm if low_matches_target else target_bpm
        if layer_fold is None and layer_rhythmic and (2.0 * target_bpm > 210.0) and not grid_aligned:
            nb = len(o_layer)
            if nb * hop_sec >= 2.5 and float(np.std(o_layer)) > 1e-6:
                smoothed = gaussian_filter1d(o_layer, sigma=0.8)
                denom = float(np.dot(smoothed, smoothed))
                lag_1x = round(60.0 / (target_bpm * hop_sec))
                lag_2x = round(60.0 / (2.0 * target_bpm * hop_sec))
                if denom > 1e-12 and 2 <= lag_2x < lag_1x < nb:
                    acf_1x = float(np.dot(smoothed[:-lag_1x], smoothed[lag_1x:]) / denom)
                    acf_2x = float(np.dot(smoothed[:-lag_2x], smoothed[lag_2x:]) / denom)
                    if acf_2x >= 0.30 and acf_2x >= 0.90 * acf_1x:
                        layer_fold = "2x"
        if source_bpm is not None:
            source_fold = _match_rational_fold(source_bpm, target_bpm)

        if layer_fold is not None and source_fold is not None:
            if layer_fold not in ("2x", "0.5x"):
                fold_relation = layer_fold
                obs_bpm = layer_bpm if layer_bpm is not None else 2.0 * target_bpm
            elif source_fold not in ("2x", "0.5x"):
                fold_relation = source_fold
                obs_bpm = source_bpm
            else:
                fold_relation = layer_fold
                obs_bpm = layer_bpm if layer_bpm is not None else 2.0 * target_bpm
        elif layer_fold is not None:
            fold_relation = layer_fold
            obs_bpm = layer_bpm if layer_bpm is not None else 2.0 * target_bpm
        elif source_fold is not None:
            fold_relation = source_fold
            obs_bpm = source_bpm
        else:
            obs_bpm = layer_bpm if (layer_rhythmic and layer_bpm is not None) else source_bpm
    else:
        obs_bpm = source_bpm if source_bpm is not None else (layer_bpm if layer_rhythmic else None)
        if source_bpm is not None and layer_rhythmic and layer_bpm is not None and source_bpm > 0.0:
            pair_fold = _match_rational_fold(layer_bpm, source_bpm)
            if pair_fold is not None:
                fold_relation = pair_fold
                obs_bpm = layer_bpm

    source_conflicts_with_layer = bool(
        source_bpm is not None
        and layer_rhythmic
        and layer_bpm is not None
        and abs(source_bpm - layer_bpm) / max(layer_bpm, 1e-6) > 0.035
    )
    aligned_octave_meter = bool(
        has_target
        and fold_relation in ("2x", "0.5x")
        and grid_aligned
        and layer_fold in ("2x", "0.5x")
        and not source_conflicts_with_layer
        and (source_fold is None or source_fold in ("2x", "0.5x"))
    )
    unaligned_bpm_fold = bool(fold_relation is not None and not aligned_octave_meter)
    return {
        "source_bpm_arg": round(source_bpm, 3) if source_bpm is not None else None,
        "target_bpm": round(float(target_bpm), 3),
        "observed_bpm": round(float(obs_bpm), 3) if obs_bpm is not None else None,
        "fold_relation": fold_relation,
        "aligned_octave_meter": aligned_octave_meter,
        "unaligned_bpm_fold": unaligned_bpm_fold,
        "grid_aligned": bool(grid_aligned),
    }


def aural_layer_audit(
    *,
    host_path: str,
    layer_path: str,
    bpm: float | None = None,
    source_bpm: float | None = None,
    start_sec: float = 0.0,
    end_sec: float | None = None,
    host_start_sec: float | None = None,
    layer_start_sec: float | None = None,
    duration_sec: float | None = None,
    max_lag_ms: float = 15.0,
    max_delta_bpm: float = 1.0,
    sub_sixteenth_beat_cap: float = 0.19,
    min_corr_gain: float = 0.065,
    max_mid_crowding_db: float = 3.0,
    min_sub_floor_dbfs: float = -40.0,
) -> dict:
    """Audit host vs. stem or remix layer for phase lock, chroma clash, register crowding, sub floor, and remix guards."""
    host_p = _existing_audio_path(host_path, "host")
    layer_p = _existing_audio_path(layer_path, "layer")
    bpm_f = _finite_float(bpm, "bpm", min_val=20.0, max_val=400.0) if bpm is not None else None
    source_bpm_f = _finite_float(source_bpm, "source_bpm", min_val=20.0, max_val=400.0) if source_bpm is not None else None
    start_f = _finite_float(start_sec, "start_sec", min_val=0.0)
    host_start_f = (
        _finite_float(host_start_sec, "host_start_sec", min_val=0.0)
        if host_start_sec is not None
        else start_f
    )
    layer_start_f = (
        _finite_float(layer_start_sec, "layer_start_sec", min_val=0.0)
        if layer_start_sec is not None
        else (0.0 if host_start_sec is not None else start_f)
    )
    dur_f = (
        _finite_float(duration_sec, "duration_sec", min_val=0.5)
        if duration_sec is not None
        else None
    )
    end_f = (
        _finite_float(end_sec, "end_sec", min_val=start_f, exclusive_min=True)
        if end_sec is not None
        else None
    )
    max_lag_f = _finite_float(max_lag_ms, "max_lag_ms", min_val=0.0, exclusive_min=True)
    max_delta_f = _finite_float(max_delta_bpm, "max_delta_bpm", min_val=0.0, exclusive_min=True)
    sub_cap_f = _finite_float(
        sub_sixteenth_beat_cap,
        "sub_sixteenth_beat_cap",
        min_val=0.0,
        max_val=0.25,
        exclusive_min=True,
        exclusive_max=True,
    )
    min_gain_f = _finite_float(
        min_corr_gain,
        "min_corr_gain",
        min_val=0.0,
        max_val=1.0,
        exclusive_min=True,
        exclusive_max=True,
    )
    max_mid_f = _finite_float(max_mid_crowding_db, "max_mid_crowding_db", min_val=0.0, exclusive_min=True)
    min_sub_f = _finite_float(min_sub_floor_dbfs, "min_sub_floor_dbfs", min_val=-120.0, max_val=0.0)

    host_sha256 = sha256_file(host_p)
    layer_sha256 = sha256_file(layer_p)

    try:
        with sf.SoundFile(str(host_p)) as host_af, sf.SoundFile(str(layer_p)) as layer_af:
            host_sr = int(host_af.samplerate)
            layer_sr = int(layer_af.samplerate)
            if host_sr <= 0 or layer_sr <= 0 or host_af.channels <= 0 or layer_af.channels <= 0:
                raise PocketError("Audio files must have positive sample_rate and channel count")
            if host_sr != layer_sr:
                raise PocketError(
                    f"Host and layer sample_rate mismatch ({host_sr} Hz vs {layer_sr} Hz); no implicit resampling"
                )
            sr = host_sr
            if sr <= 7000:
                raise PocketError(f"Audio sample_rate ({sr} Hz) is below 300-3500 Hz audit Nyquist limit")
            f0_host = round(host_start_f * sr)
            f0_layer = round(layer_start_f * sr)
            host_avail = int(host_af.frames) - f0_host
            layer_avail = int(layer_af.frames) - f0_layer
            avail = min(host_avail, layer_avail)
            if dur_f is not None:
                req_frames = round(dur_f * sr)
                length = min(avail, req_frames)
            elif end_f is not None and host_start_sec is None and layer_start_sec is None:
                length = min(avail, round(end_f * sr) - f0_host)
            else:
                length = avail
            min_frames = max(256, round(0.5 * sr))
            if f0_host < 0 or f0_layer < 0 or length < min_frames:
                raise PocketError("Host and layer lack sufficient overlapping audio frames (>= 0.5 s required)")
            host_af.seek(f0_host)
            layer_af.seek(f0_layer)
            host_pcm = host_af.read(length, dtype="float64", always_2d=True)
            layer_pcm = layer_af.read(length, dtype="float64", always_2d=True)
            if (
                len(host_pcm) != length
                or len(layer_pcm) != length
                or not np.all(np.isfinite(host_pcm))
                or not np.all(np.isfinite(layer_pcm))
            ):
                raise PocketError("Host or layer contains incomplete or nonfinite audio samples")
    except (OSError, RuntimeError, ValueError) as exc:
        if isinstance(exc, PocketError):
            raise
        raise PocketError(f"Cannot read host or layer audio: {exc}") from exc

    host_m = np.mean(host_pcm, axis=1)
    layer_m = np.mean(layer_pcm, axis=1)
    host_actual_start = round(f0_host / float(sr), 4)
    host_actual_end = round((f0_host + length) / float(sr), 4)
    layer_actual_start = round(f0_layer / float(sr), 4)
    layer_actual_end = round((f0_layer + length) / float(sr), 4)
    actual_start = host_actual_start
    actual_end = host_actual_end

    # 1. Sub-sixteenth (< 0.19 beat) phase lock & independent tempo match over 5 ms positive-flux ODF.
    hop_frames = max(1, round(sr * 0.005))
    hop_sec = hop_frames / float(sr)
    hop_ms = hop_sec * 1000.0
    nb = length // hop_frames

    def _odf_with_rms(mono: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        if nb < 2:
            return np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.float64)
        blocks = mono[: nb * hop_frames].reshape(nb, hop_frames)
        rms = np.sqrt(np.mean(blocks**2, axis=1) + 1e-12)
        return np.maximum(0.0, np.diff(rms, prepend=rms[0])), rms

    o_host, _ = _odf_with_rms(host_m)
    o_layer, layer_rms = _odf_with_rms(layer_m)
    host_bpm = _estimate_odf_bpm(o_host, hop_sec)
    layer_bpm = _estimate_odf_bpm(o_layer, hop_sec)
    delta_bpm = round(layer_bpm - host_bpm, 3) if (host_bpm is not None and layer_bpm is not None) else None
    tempo_matched = bool(abs(delta_bpm) <= max_delta_f) if delta_bpm is not None else None

    ref_bpm = bpm_f if bpm_f is not None else (host_bpm if host_bpm is not None else 120.0)
    spb_frames = (60.0 / ref_bpm) * sr
    cap_hops = int((sub_cap_f * spb_frames) // hop_frames)
    max_sh = max(3, min(round(0.115 * sr / hop_frames), cap_hops, max(3, nb // 4)))
    search_max_ms = round(max_sh * hop_ms, 3)

    norm_a = float(np.linalg.norm(o_host)) if len(o_host) else 0.0
    norm_b = float(np.linalg.norm(o_layer)) if len(o_layer) else 0.0
    if norm_a <= 1e-9 or norm_b <= 1e-9 or nb < (2 * max_sh + 10):
        zero_corr = 0.0
        best_corr = 0.0
        corr_gain = 0.0
        lag_ms = 0.0
        grid_aligned = False
        phase_locked = False
    else:
        ea = o_host / norm_a
        eb = o_layer / norm_b
        zero_corr = float(np.dot(ea, eb))
        best_sh = 0
        best_corr = zero_corr
        for sh in range(-max_sh, max_sh + 1):
            if sh == 0:
                corr = zero_corr
            elif sh > 0:
                corr = float(np.dot(ea[:-sh], eb[sh:]))
            else:
                corr = float(np.dot(ea[-sh:], eb[:sh]))
            if corr > best_corr:
                best_corr = corr
                best_sh = sh
        corr_gain = best_corr - zero_corr
        lag_ms = 0.0 if corr_gain < min_gain_f else round(best_sh * hop_ms, 3)
        ea_c_raw = o_host - float(np.mean(o_host))
        eb_c_raw = o_layer - float(np.mean(o_layer))
        nc_a = float(np.linalg.norm(ea_c_raw))
        nc_b = float(np.linalg.norm(eb_c_raw))
        if nc_a > 1e-12 and nc_b > 1e-12:
            ea_c = ea_c_raw / nc_a
            eb_c = eb_c_raw / nc_b
            if best_sh == 0:
                best_centered_corr = float(np.dot(ea_c, eb_c))
            elif best_sh > 0:
                best_centered_corr = float(np.dot(ea_c[:-best_sh], eb_c[best_sh:]))
            else:
                best_centered_corr = float(np.dot(ea_c[-best_sh:], eb_c[:best_sh]))
        else:
            best_centered_corr = 0.0
        grid_aligned = bool(
            best_corr >= 0.20
            and best_centered_corr >= 0.12
            and abs(lag_ms) <= max_lag_f
        )
        phase_locked = bool(grid_aligned and (tempo_matched is not False))

    # 2. Stem-vs-layer chroma clash gated by tonal salience on both spans.
    host_chroma = compute_audio_span_chroma(str(host_p), start_sec=host_actual_start, end_sec=host_actual_end)
    layer_chroma = compute_audio_span_chroma(str(layer_p), start_sec=layer_actual_start, end_sec=layer_actual_end)
    dissonance = assess_chroma_dissonance(
        host_chroma["pitch_class_profile"],
        layer_chroma["pitch_class_profile"],
    )
    harmonic_relation = (
        classify_harmonic_relation(host_chroma["top_key"], layer_chroma["top_key"])
        if (host_chroma["top_key"] is not None and layer_chroma["top_key"] is not None)
        else None
    )
    h_sust_pcp, h_sust_key, h_sust_conf, h_sust_db = _sustained_harmonic_chroma(host_m, sr)
    l_sust_pcp, l_sust_key, l_sust_conf, l_sust_db = _sustained_harmonic_chroma(layer_m, sr)
    host_salient = bool(host_chroma["tonal_salient"] or (h_sust_db >= -45.0 and h_sust_conf >= 0.55))
    layer_salient = bool(layer_chroma["tonal_salient"] or (l_sust_db >= -45.0 and l_sust_conf >= 0.55))
    both_tonal = bool(host_salient and layer_salient)
    high_friction = bool(
        harmonic_relation is not None and harmonic_relation["friction_level"] == "high_friction"
    )
    sustained_clash = False
    if both_tonal:
        sust_diss = assess_chroma_dissonance(h_sust_pcp, l_sust_pcp)
        sust_rel = (
            classify_harmonic_relation(h_sust_key, l_sust_key)
            if (h_sust_key is not None and l_sust_key is not None)
            else None
        )
        sustained_clash = bool(sust_diss["acoustic_clash"])
        if not dissonance["acoustic_clash"] and sust_diss["acoustic_clash"]:
            dissonance = sust_diss
        if not high_friction and sust_rel is not None and sust_rel["friction_level"] == "high_friction":
            harmonic_relation = sust_rel
            high_friction = True
        elif (
            not dissonance["acoustic_clash"]
            and not sustained_clash
            and h_sust_db >= -45.0
            and l_sust_db >= -45.0
            and h_sust_conf >= 0.55
            and l_sust_conf >= 0.55
            and sust_rel is not None
            and sust_rel["friction_level"] == "consonant"
        ):
            harmonic_relation = sust_rel
            high_friction = False
    chroma_clash = bool(both_tonal and (dissonance["acoustic_clash"] or high_friction or sustained_clash))

    # 3. 300-3500 Hz mid-band crowding delta.
    mix_m = host_m + layer_m
    sos_mid = butter(2, [300.0, 3500.0], btype="bandpass", fs=sr, output="sos")
    h_mid = _sos_filter(sos_mid, host_m, zero_phase=True)
    l_mid = _sos_filter(sos_mid, layer_m, zero_phase=True)
    m_mid = _sos_filter(sos_mid, mix_m, zero_phase=True)
    host_mid_dbfs = round(_rms_dbfs(h_mid), 3)
    layer_mid_dbfs = round(_rms_dbfs(l_mid), 3)
    combined_mid_dbfs = round(_rms_dbfs(m_mid), 3)
    mid_crowding_db = round(combined_mid_dbfs - host_mid_dbfs, 3)
    mid_crowded = bool(mid_crowding_db > max_mid_f)

    # 4. < 125 Hz sub-bass floor continuity over 2.0 s windows.
    sos_sub = butter(3, 125.0, btype="lowpass", fs=sr, output="sos")
    h_sub = _sos_filter(sos_sub, host_m, zero_phase=True)
    l_sub = _sos_filter(sos_sub, layer_m, zero_phase=True)
    m_sub = _sos_filter(sos_sub, mix_m, zero_phase=True)
    host_sub_dbfs = round(_rms_dbfs(h_sub), 3)
    layer_sub_dbfs = round(_rms_dbfs(l_sub), 3)
    combined_sub_dbfs = round(_rms_dbfs(m_sub), 3)

    win_frames = max(1, round(2.0 * sr))
    min_tail = max(256, round(0.5 * sr))
    win_dbs: list[float] = []
    if length < win_frames:
        win_dbs.append(_rms_dbfs(m_sub))
    else:
        for w0 in range(0, length, win_frames):
            seg = m_sub[w0 : min(length, w0 + win_frames)]
            if len(seg) == win_frames or (not win_dbs) or len(seg) >= min_tail:
                win_dbs.append(_rms_dbfs(seg))

    sub_floor_dbfs = round(float(min(win_dbs)), 3)
    sub_hollow_windows = sum(1 for v in win_dbs if v < min_sub_f)
    sub_floor_ok = bool(sub_floor_dbfs >= min_sub_f)
    sub_crowding_db = round(combined_sub_dbfs - host_sub_dbfs, 3)

    # 5. > 3500 Hz air/high register levels.
    rhythmically_misaligned = bool(corr_gain >= min_gain_f and abs(lag_ms) > max_lag_f)
    high_hi = min(12000.0, 0.45 * sr)
    if high_hi > 3550.0:
        sos_high = butter(2, [3500.0, high_hi], btype="bandpass", fs=sr, output="sos")
        h_high = _sos_filter(sos_high, host_m, zero_phase=True)
        l_high = _sos_filter(sos_high, layer_m, zero_phase=True)
        m_high = _sos_filter(sos_high, mix_m, zero_phase=True)
        host_high_dbfs: float | None = round(_rms_dbfs(h_high), 3)
        layer_high_dbfs: float | None = round(_rms_dbfs(l_high), 3)
        combined_high_dbfs: float | None = round(_rms_dbfs(m_high), 3)
        high_crowding_db: float | None = round(combined_high_dbfs - host_high_dbfs, 3)
        high_corr_aligned, high_resid_frac, _ = _aligned_band_similarity(
            h_high, l_high, sr, max_lag_f
        )
        high_identical_or_phase_locked = bool(
            not rhythmically_misaligned
            and high_corr_aligned >= 0.50
            and high_resid_frac <= 0.12
            and high_crowding_db <= 6.05
        )
    else:
        host_high_dbfs = None
        layer_high_dbfs = None
        combined_high_dbfs = None
        high_crowding_db = None
        high_identical_or_phase_locked = False

    # 6. Remix / layer-slicing regression guards (Guards A, B, C, D).
    guard_a = _audit_groove_disruption(layer_m, sr, ref_bpm, length)
    guard_b = _audit_tremolo_gating(layer_m, sr, ref_bpm)

    hc_cent, host_up_db, _, _, host_sust_mid_db, _ = _sustained_upper_harmonic_stats(host_m, sr)
    lc_cent, layer_up_db, layer_up_flat, layer_air_flat, layer_sust_mid_db, layer_upper_peaks = (
        _sustained_upper_harmonic_stats(layer_m, sr)
    )
    cent_shift_st = 12.0 * math.log2(max(lc_cent, 20.0) / max(hc_cent, 20.0))
    octave_mirror_corr, layer_upper_peaks_fine = _sustained_octave_mirror_stats(host_m, layer_m, sr)
    guard_c_base = (
        host_sust_mid_db >= -42.0
        and host_mid_dbfs >= -40.0
        and cent_shift_st >= 9.0
        and (layer_up_db < -60.0 or layer_up_flat < 0.25)
    )
    octave_mirror_shimmer = bool(
        octave_mirror_corr >= 0.72
        and max(layer_up_db, layer_sust_mid_db) >= -38.0
        and (mid_crowded or chroma_clash or max(layer_upper_peaks, layer_upper_peaks_fine) >= 4)
    )
    dense_upper_shimmer = bool(
        layer_up_db >= -38.0
        and (layer_up_db - host_up_db) >= 10.0
        and layer_up_flat < 0.25
        and min(layer_upper_peaks, layer_upper_peaks_fine) >= 4
        and (mid_crowded or chroma_clash or layer_up_db >= -26.0)
    )
    harmonic_shift_detected = bool(guard_c_base and (octave_mirror_shimmer or dense_upper_shimmer))

    mid_corr_aligned, mid_resid_frac, _ = _aligned_band_similarity(
        h_mid, l_mid, sr, max_lag_f
    )
    identical_or_phase_locked = bool(
        not rhythmically_misaligned
        and mid_corr_aligned >= 0.50
        and mid_resid_frac <= 0.12
        and mid_crowding_db <= 6.05
    )
    sub_register_clash = bool(
        host_sub_dbfs >= -32.0
        and layer_sub_dbfs >= -32.0
        and (not grid_aligned or combined_sub_dbfs < max(host_sub_dbfs, layer_sub_dbfs) - 1.5)
    )
    tonal_roughness = bool(both_tonal and dissonance.get("excess_roughness", 0.0) > 0.015)
    mid_register_clash = bool(
        mid_crowded
        and host_mid_dbfs >= -34.0
        and layer_mid_dbfs >= -34.0
        and not identical_or_phase_locked
        and (
            chroma_clash
            or tonal_roughness
            or (host_mid_dbfs >= -26.0 and layer_mid_dbfs >= -26.0)
        )
    )
    high_register_clash = bool(
        harmonic_shift_detected
        or (
            host_high_dbfs is not None
            and layer_high_dbfs is not None
            and high_crowding_db is not None
            and host_high_dbfs >= -36.0
            and layer_high_dbfs >= -36.0
            and high_crowding_db > 3.0
            and layer_air_flat < 0.25
            and not high_identical_or_phase_locked
        )
    )
    register_clash_detected = bool(sub_register_clash or mid_register_clash or high_register_clash)

    y_low_layer = sosfilt(butter(4, min(150.0, 0.45 * sr), btype="lowpass", fs=sr, output="sos"), layer_m)
    o_low_layer, _ = _odf_with_rms(y_low_layer)
    low_layer_bpm = _estimate_odf_bpm(o_low_layer, hop_sec) if _rms_dbfs(y_low_layer) >= -45.0 else None

    bpm_fold = _audit_bpm_fold(
        o_layer=o_layer,
        layer_rms=layer_rms,
        hop_sec=hop_sec,
        source_bpm=source_bpm_f,
        layer_bpm=layer_bpm,
        low_bpm=low_layer_bpm,
        host_bpm=host_bpm,
        bpm_arg=bpm_f,
        ref_bpm=ref_bpm,
        grid_aligned=grid_aligned,
    )
    groove_disruption_detected = bool(guard_a["groove_disruption_detected"])
    tremolo_gating_detected = bool(guard_b["tremolo_gating_detected"])
    unaligned_bpm_fold = bool(bpm_fold["unaligned_bpm_fold"])
    remix_guard_passed = bool(
        not (
            groove_disruption_detected
            or tremolo_gating_detected
            or harmonic_shift_detected
            or register_clash_detected
            or unaligned_bpm_fold
        )
    )

    recommended_host_mid_duck_db = 0.0
    if mid_crowding_db is not None and mid_crowding_db > 2.5:
        recommended_host_mid_duck_db = round(
            max(-3.5, min(-2.0, -(0.65 * (mid_crowding_db - 2.0) + 1.8))),
            2,
        )

    return {
        "schema": _LAYER_AUDIT_SCHEMA,
        "method": _LAYER_AUDIT_SCHEMA,
        "host_path": str(host_p),
        "layer_path": str(layer_p),
        "host_sha256": host_sha256,
        "layer_sha256": layer_sha256,
        "sample_rate": sr,
        "analyzed_span_sec": [actual_start, actual_end],
        "host_span_sec": [host_actual_start, host_actual_end],
        "layer_span_sec": [layer_actual_start, layer_actual_end],
        "reference_bpm": round(ref_bpm, 3),
        "host_bpm": host_bpm,
        "layer_bpm": layer_bpm,
        "delta_bpm": delta_bpm,
        "tempo_matched": tempo_matched,
        "lag_ms": lag_ms,
        "zero_lag_correlation": round(zero_corr, 4),
        "best_correlation": round(best_corr, 4),
        "correlation_gain": round(corr_gain, 4),
        "search_cap_beats": sub_cap_f,
        "search_max_ms": search_max_ms,
        "phase_locked": phase_locked,
        "host_top_key": host_chroma["top_key"],
        "layer_top_key": layer_chroma["top_key"],
        "host_tonal_salient": host_salient,
        "layer_tonal_salient": layer_salient,
        "harmonic_relation": harmonic_relation,
        "chroma_dissonance": dissonance,
        "chroma_clash": chroma_clash,
        "host_mid_dbfs": host_mid_dbfs,
        "layer_mid_dbfs": layer_mid_dbfs,
        "combined_mid_dbfs": combined_mid_dbfs,
        "mid_crowding_db": mid_crowding_db,
        "mid_crowded": mid_crowded,
        "recommended_host_mid_duck_db": recommended_host_mid_duck_db,
        "host_sub_dbfs": host_sub_dbfs,
        "layer_sub_dbfs": layer_sub_dbfs,
        "combined_sub_dbfs": combined_sub_dbfs,
        "sub_crowding_db": sub_crowding_db,
        "sub_floor_dbfs": sub_floor_dbfs,
        "sub_hollow_windows": sub_hollow_windows,
        "sub_window_count": len(win_dbs),
        "sub_floor_ok": sub_floor_ok,
        "host_high_dbfs": host_high_dbfs,
        "layer_high_dbfs": layer_high_dbfs,
        "combined_high_dbfs": combined_high_dbfs,
        "high_crowding_db": high_crowding_db,
        "groove_disruption_detected": groove_disruption_detected,
        "tremolo_gating_detected": tremolo_gating_detected,
        "harmonic_shift_detected": harmonic_shift_detected,
        "register_clash_detected": register_clash_detected,
        "unaligned_bpm_fold": unaligned_bpm_fold,
        "remix_guard_passed": remix_guard_passed,
        "remix_guards": {
            "cross_section_splice_detected": guard_a["cross_section_splice_detected"],
            "splice_discontinuity_count": guard_a["splice_discontinuity_count"],
            "splice_discontinuity_rate_per_bar": guard_a["splice_discontinuity_rate_per_bar"],
            "stutter_repetition_detected": guard_a["stutter_repetition_detected"],
            "max_3beat_stutter_corr": guard_a["max_3beat_stutter_corr"],
            "p25_1beat_corr": guard_a["p25_1beat_corr"],
            "seam_accel_spikes": guard_a["seam_accel_spikes"],
            "retrigger_332_detected": guard_a["retrigger_332_detected"],
            "max_bar_15b_corr": guard_a["max_bar_15b_corr"],
            "tremolo_gating_detected": tremolo_gating_detected,
            "dominant_mod_cycles_per_beat": guard_b["dominant_mod_cycles_per_beat"],
            "tremolo_mod_index": guard_b["tremolo_mod_index"],
            "tremolo_depth_db": guard_b["tremolo_depth_db"],
            "mid250_duty_fraction": guard_b["mid250_duty_fraction"],
            "harmonic_shift_detected": harmonic_shift_detected,
            "harmonic_centroid_shift_semitones": round(float(cent_shift_st), 3),
            "host_upper_harm_dbfs": round(float(host_up_db), 3),
            "layer_upper_harm_dbfs": round(float(layer_up_db), 3),
            "layer_upper_harm_flatness": round(float(layer_up_flat), 4),
            "register_clashes": {
                "sub_register_clash": sub_register_clash,
                "mid_register_clash": mid_register_clash,
                "high_register_clash": high_register_clash,
            },
            "bpm_fold": bpm_fold,
        },
        "thresholds": {
            "max_lag_ms": max_lag_f,
            "max_delta_bpm": max_delta_f,
            "sub_sixteenth_beat_cap": sub_cap_f,
            "min_corr_gain": min_gain_f,
            "max_mid_crowding_db": max_mid_f,
            "min_sub_floor_dbfs": min_sub_f,
        },
        "automatic_edit_authorized": False,
        "human_verdicts_recorded": 0,
        "verdict_policy": (
            "Physical layer audit metrics never authorize automatic edits or certify musical quality; "
            "record attributed human listening verdicts separately."
        ),
    }


GRID_STABILITY_SCHEMA = "pocket.grid-stability/v1"
OVERLAP_FLAM_SCHEMA = "pocket.overlap-flams/v1"


def _zero_phase_beat_folded_phase_ms(
    mono: np.ndarray,
    sr: int,
    bpm: float,
    *,
    low_band: bool = False,
    band: str | None = None,
    bins_per_beat: int = 240,
) -> tuple[float, float]:
    """Compute circular beat-folded onset peak phase in ms in [-beat_ms/2, +beat_ms/2] and peak contrast.

    ``band`` may be ``"low"`` (28-160 Hz), ``"perc"`` (200-6000 Hz, immune to rolling sub sine waves),
    or ``"full"`` (broadband). If ``band`` is omitted, ``low_band=True`` selects ``"low"``.
    """
    if len(mono) < max(256, round(0.5 * sr)):
        return 0.0, 0.0
    sig = mono.astype(np.float64, copy=False)
    eff_band = band if band is not None else ("low" if low_band else "full")
    if eff_band == "low":
        nyq = 0.5 * sr
        hi = min(160.0, nyq * 0.85)
        lo = min(28.0, hi * 0.4)
        sos = butter(4, [lo, hi], btype="bandpass", fs=sr, output="sos")
        if len(sig) > 32:
            sig = sosfiltfilt(sos, sig)
    elif eff_band == "perc":
        nyq = 0.5 * sr
        hi = min(6000.0, nyq * 0.85)
        lo = min(200.0, hi * 0.4)
        if hi > lo + 10.0 and len(sig) > 32:
            sos = butter(4, [lo, hi], btype="bandpass", fs=sr, output="sos")
            sig = sosfiltfilt(sos, sig)
    hop = max(1, round(sr * 0.002))  # 2 ms hop
    n_hops = len(sig) // hop
    if n_hops < 16:
        return 0.0, 0.0
    blk = sig[: n_hops * hop].reshape(n_hops, hop)
    rms = np.sqrt(np.mean(blk * blk, axis=1) + 1e-18)
    odf = np.maximum(0.0, np.diff(rms, prepend=rms[0]))
    if float(np.max(odf)) <= 1e-9:
        return 0.0, 0.0

    spb = 60.0 / float(bpm)
    beat_ms = spb * 1000.0
    times = (np.arange(n_hops, dtype=np.float64) * hop) / float(sr)
    frac = (times / spb) % 1.0
    idx = np.clip((frac * bins_per_beat).astype(int), 0, bins_per_beat - 1)
    hist = np.bincount(idx, weights=odf, minlength=bins_per_beat).astype(np.float64)
    # Light circular smoothing (~4 ms width) to stabilize sub-bin onset peaks.
    smooth = gaussian_filter1d(hist, sigma=max(1.0, bins_per_beat * 0.006), mode="wrap")
    mean_v = float(np.mean(smooth))
    max_v = float(np.max(smooth))
    contrast = (max_v / (mean_v + 1e-12)) if mean_v > 0 else 0.0
    peak_bin = int(np.argmax(smooth))
    phase_beats = peak_bin / float(bins_per_beat)
    if phase_beats > 0.5:
        phase_beats -= 1.0
    return phase_beats * beat_ms, contrast


def _zero_phase_backbeat_phase_ms(
    mono: np.ndarray,
    sr: int,
    bpm: float,
    *,
    bins_per_beat: int = 240,
) -> tuple[float, float]:
    """Compute circular 800-5500 Hz Beat-2/Beat-4 backbeat transient phase in ms and peak contrast."""
    if len(mono) < max(256, round(0.5 * sr)):
        return 0.0, 0.0
    sig = mono.astype(np.float64, copy=False)
    nyq = 0.5 * sr
    hi = min(5500.0, nyq * 0.85)
    lo = min(800.0, hi * 0.4)
    if hi <= lo + 10.0:
        return 0.0, 0.0
    sos = butter(4, [lo, hi], btype="bandpass", fs=sr, output="sos")
    if len(sig) > 32:
        sig = sosfiltfilt(sos, sig)
    hop = max(1, round(sr * 0.002))
    n_hops = len(sig) // hop
    if n_hops < 16:
        return 0.0, 0.0
    blk = sig[: n_hops * hop].reshape(n_hops, hop)
    rms = np.sqrt(np.mean(blk * blk, axis=1) + 1e-18)
    odf = np.maximum(0.0, np.diff(rms, prepend=rms[0]))
    if float(np.max(odf)) <= 1e-9:
        return 0.0, 0.0

    spb = 60.0 / float(bpm)
    beat_ms = spb * 1000.0
    total_bins = 2 * bins_per_beat
    times = (np.arange(n_hops, dtype=np.float64) * hop) / float(sr)
    frac_2b = (times / spb) % 2.0
    idx = np.clip((frac_2b * bins_per_beat).astype(int), 0, total_bins - 1)
    hist = np.bincount(idx, weights=odf, minlength=total_bins).astype(np.float64)
    smooth = gaussian_filter1d(hist, sigma=max(1.0, bins_per_beat * 0.006), mode="wrap")
    half_b = bins_per_beat // 2
    bb_win = smooth[half_b : half_b + bins_per_beat]
    mean_v = float(np.mean(bb_win))
    max_v = float(np.max(bb_win))
    contrast = (max_v / (mean_v + 1e-12)) if mean_v > 0 else 0.0
    peak_idx = int(np.argmax(bb_win))
    phase_beats = (peak_idx - half_b) / float(bins_per_beat)
    return phase_beats * beat_ms, contrast


def _wrap_phase_delta_ms(delta_ms: float, beat_ms: float) -> float:
    half = 0.5 * beat_ms
    return ((delta_ms + half) % beat_ms) - half


def analyze_grid_stability(
    audio_path: str,
    bpm: float,
    origin_sec: float,
    duration_beats: float,
    *,
    step_beats: float = 32.0,
    window_beats: float = 16.0,
    drift_warn_ms: float = 25.0,
    breakdown_jump_ms: float = 60.0,
    backbeat_divergence_ms: float = 60.0,
) -> dict:
    """Measure zero-phase beat-folded onset stability at every phrase from entry to exit.

    Genre-agnostic diagnostic that catches:
      1. Constant steady phase offsets (e.g. -40 ms early grids),
      2. Linear BPM drift (out_ms - in_ms) across long tracks,
      3. Mid-track or outro offbeat/half-beat breakdown shifts (emitting recommended_trim_beats),
      4. Macro Bar-1 off-kick anchors relative to crisp track start transients.

    Strictly read-only and evidence-only; never mutates audio or warp markers.
    """
    src = _existing_audio_path(audio_path, "audio")
    bpm_f = _finite_float(bpm, "bpm", min_val=20.0, max_val=400.0)
    origin_f = _finite_float(origin_sec, "origin_sec", min_val=0.0)
    dur_b = _finite_float(duration_beats, "duration_beats", min_val=4.0)
    step_b = _finite_float(step_beats, "step_beats", min_val=4.0)
    win_b = _finite_float(window_beats, "window_beats", min_val=4.0)
    drift_w = _finite_float(drift_warn_ms, "drift_warn_ms", min_val=1.0)
    jump_w = _finite_float(breakdown_jump_ms, "breakdown_jump_ms", min_val=5.0)
    bb_div_w = _finite_float(backbeat_divergence_ms, "backbeat_divergence_ms", min_val=10.0)

    digest = sha256_file(src)
    spb = 60.0 / bpm_f
    beat_ms = spb * 1000.0

    with sf.SoundFile(str(src)) as af:
        sr = int(af.samplerate)
        total_dur_s = float(af.frames) / float(sr)

        # Macro Bar-1 crisp-start check on first 8 seconds from file start.
        head_frames = min(int(af.frames), round(min(8.0, total_dur_s) * sr))
        af.seek(0)
        head_pcm = af.read(head_frames, dtype="float64", always_2d=True)
        head_m = np.mean(head_pcm, axis=1) if len(head_pcm) else np.zeros(0, dtype=np.float64)

        first_transient_sec: float | None = None
        if len(head_m) >= max(64, round(0.05 * sr)):
            blk_f = max(1, round(sr * 0.005))
            nb_h = len(head_m) // blk_f
            env_h = np.sqrt(np.mean(head_m[: nb_h * blk_f].reshape(nb_h, blk_f) ** 2, axis=1) + 1e-18)
            pk_h = float(np.max(env_h))
            if pk_h > 1e-4:
                hits = np.where(env_h >= 0.15 * pk_h)[0]
                if len(hits) > 0:
                    first_transient_sec = round(float(hits[0] * blk_f) / float(sr), 4)

        # Build phrase-aligned segment starts from 0 up to duration_beats, always covering final window.
        starts_b: list[float] = []
        b = 0.0
        while b + win_b <= dur_b + 1e-6:
            starts_b.append(b)
            b += step_b
        last_start = max(0.0, dur_b - win_b)
        if not starts_b or (last_start - starts_b[-1]) >= 2.0:
            starts_b.append(last_start)

        segments: list[dict] = []
        for sb in starts_b:
            eb = min(dur_b, sb + win_b)
            s_sec = origin_f + sb * spb
            e_sec = origin_f + eb * spb
            if s_sec >= total_dur_s - 0.5:
                break
            f0 = max(0, round(s_sec * sr))
            f1 = min(int(af.frames), round(e_sec * sr))
            if f1 - f0 < round(0.5 * sr):
                continue
            af.seek(f0)
            seg_pcm = af.read(f1 - f0, dtype="float64", always_2d=True)
            mono = np.mean(seg_pcm, axis=1)
            seg_rms_db = 20.0 * math.log10(max(math.sqrt(float(np.mean(mono * mono))), 1e-12))
            low_ph, low_c = _zero_phase_beat_folded_phase_ms(mono, sr, bpm_f, band="low")
            perc_ph, perc_c = _zero_phase_beat_folded_phase_ms(mono, sr, bpm_f, band="perc")
            full_ph, full_c = _zero_phase_beat_folded_phase_ms(mono, sr, bpm_f, band="full")
            bb_ph, bb_c = _zero_phase_backbeat_phase_ms(mono, sr, bpm_f)
            # Prefer low-band when it has clear percussive pulse; fall back to full-band on melodic/hat grooves.
            use_low = low_c >= 2.2
            chosen_ph = low_ph if use_low else full_ph
            chosen_c = low_c if use_low else full_c
            segments.append({
                "beat_start": round(sb, 3),
                "beat_end": round(eb, 3),
                "source_start_sec": round(s_sec, 4),
                "source_end_sec": round(min(e_sec, total_dur_s), 4),
                "rms_dbfs": round(seg_rms_db, 2),
                "low_phase_ms": round(low_ph, 2),
                "low_contrast": round(low_c, 3),
                "perc_phase_ms": round(perc_ph, 2),
                "perc_contrast": round(perc_c, 3),
                "full_phase_ms": round(full_ph, 2),
                "full_contrast": round(full_c, 3),
                "backbeat_phase_ms": round(bb_ph, 2),
                "backbeat_contrast": round(bb_c, 3),
                "phase_ms": round(chosen_ph, 2),
                "contrast": round(chosen_c, 3),
                "basis": "low_band" if use_low else "full_band",
                "active": bool(seg_rms_db > -45.0 and chosen_c >= 1.6),
            })

    active = [s for s in segments if s["active"]]
    if active:
        # Compute circular median via unit-circle mean + wrapped residuals.
        angles = np.array([2.0 * math.pi * (s["phase_ms"] / beat_ms) for s in active], dtype=np.float64)
        mean_ang = math.atan2(float(np.mean(np.sin(angles))), float(np.mean(np.cos(angles))))
        ref_ms = (mean_ang / (2.0 * math.pi)) * beat_ms
        wrapped_vals = [ref_ms + _wrap_phase_delta_ms(s["phase_ms"] - ref_ms, beat_ms) for s in active]
        median_offset_ms = float(np.median(wrapped_vals))
    else:
        median_offset_ms = 0.0

    # Detect breakdown / offbeat shift segments (e.g. outro half-beat breakdown shifts).
    breakdown_warnings: list[dict] = []
    stable_segments: list[tuple[float, float]] = []
    for s in active:
        dev = _wrap_phase_delta_ms(s["phase_ms"] - median_offset_ms, beat_ms)
        s["deviation_from_median_ms"] = round(dev, 2)
        if abs(dev) >= jump_w:
            breakdown_warnings.append({
                "beat_start": s["beat_start"],
                "beat_end": s["beat_end"],
                "phase_ms": s["phase_ms"],
                "deviation_from_median_ms": round(dev, 2),
                "is_outro_segment": bool(s["beat_end"] >= dur_b - step_b * 0.5),
            })
        else:
            stable_segments.append((0.5 * (s["beat_start"] + s["beat_end"]), median_offset_ms + dev))

    # Unwrapped linear BPM drift regression across non-breakdown active segments.
    linear_drift_ms = 0.0
    implied_bpm = bpm_f
    if len(stable_segments) >= 2:
        # Unwrap consecutive phase points to measure smooth linear drift cleanly.
        xs = np.array([p[0] for p in stable_segments], dtype=np.float64)
        ys_raw = [p[1] for p in stable_segments]
        ys = [ys_raw[0]]
        for val in ys_raw[1:]:
            ys.append(ys[-1] + _wrap_phase_delta_ms(val - ys[-1], beat_ms))
        ys_arr = np.array(ys, dtype=np.float64)
        slope_ms_per_beat = float(np.polyfit(xs, ys_arr, 1)[0])
        linear_drift_ms = slope_ms_per_beat * (float(xs[-1]) - float(xs[0]))
        # Positive slope means events arrive later relative to nominal grid -> actual tempo is slightly slower.
        actual_spb = spb + (slope_ms_per_beat / 1000.0)
        if actual_spb > 0.05:
            implied_bpm = 60.0 / actual_spb

    drift_warning = abs(linear_drift_ms) >= drift_w
    recommended_trim_beats: float | None = None
    outro_jumps = [w for w in breakdown_warnings if w["is_outro_segment"]]
    if outro_jumps:
        earliest_outro = min(w["beat_start"] for w in outro_jumps)
        if earliest_outro >= 16.0:
            recommended_trim_beats = round(earliest_outro, 3)

    macro_bar1_hint: dict | None = None
    if first_transient_sec is not None and origin_f >= first_transient_sec:
        beats_from_first = (origin_f - first_transient_sec) / spb
        frac_beat = beats_from_first - round(beats_from_first)
        if abs(frac_beat) >= 0.15 and beats_from_first <= 16.0:
            macro_bar1_hint = {
                "first_transient_sec": first_transient_sec,
                "origin_sec": round(origin_f, 4),
                "beats_from_first_transient": round(beats_from_first, 3),
                "fractional_beat_offset": round(frac_beat, 3),
                "flag": True,
                "note": "origin_sec sits at a non-integer beat offset from the crisp track start; verify Bar-1 Beat-1 downbeat.",
            }

    # Cross-check Beat-2/Beat-4 mid-high backbeat transients (800-5500 Hz) against low-band sub peak
    # to surface sub-bloom lag (e.g. +60..+140 ms sub swell after crisp percussive Beat-1/backbeat hits).
    both_active = [
        s for s in segments
        if s["rms_dbfs"] > -45.0 and s["low_contrast"] >= 2.0 and s["backbeat_contrast"] >= 2.0
    ]
    if both_active:
        def _circ_med_ms(vals: list[float]) -> float:
            ang = np.array([2.0 * math.pi * (v / beat_ms) for v in vals], dtype=np.float64)
            m_ang = math.atan2(float(np.mean(np.sin(ang))), float(np.mean(np.cos(ang))))
            ref = (m_ang / (2.0 * math.pi)) * beat_ms
            return float(np.median([ref + _wrap_phase_delta_ms(v - ref, beat_ms) for v in vals]))

        bb_med_ms = _circ_med_ms([s["backbeat_phase_ms"] for s in both_active])
        low_med_ms = _circ_med_ms([s["low_phase_ms"] for s in both_active])
        div_ms = _wrap_phase_delta_ms(low_med_ms - bb_med_ms, beat_ms)
        med_bb_c = float(np.median([s["backbeat_contrast"] for s in both_active]))
        med_low_c = float(np.median([s["low_contrast"] for s in both_active]))
        div_flag = bool(abs(div_ms) >= bb_div_w)
        backbeat_sub_divergence = {
            "flag": div_flag,
            "backbeat_phase_ms": round(bb_med_ms, 2),
            "low_phase_ms": round(low_med_ms, 2),
            "divergence_ms": round(div_ms, 2),
            "median_backbeat_contrast": round(med_bb_c, 3),
            "median_low_contrast": round(med_low_c, 3),
            "segments_compared": len(both_active),
            "threshold_ms": round(bb_div_w, 2),
            "note": (
                "Low-band sub peak diverges >= threshold from Beat-2/4 mid-high backbeat transients; "
                "verify whether sub-bass blooms behind the percussive grid before locking warps."
                if div_flag
                else "Low-band and Beat-2/4 mid-high backbeat transients align within threshold."
            ),
        }
    else:
        backbeat_sub_divergence = {
            "flag": False,
            "backbeat_phase_ms": None,
            "low_phase_ms": None,
            "divergence_ms": None,
            "median_backbeat_contrast": 0.0,
            "median_low_contrast": 0.0,
            "segments_compared": 0,
            "threshold_ms": round(bb_div_w, 2),
            "note": "Insufficient simultaneous low-band and Beat-2/4 backbeat contrast to compare.",
        }

    # Sub-sine-immune percussive attack band (200-6000 Hz) phase, drift, and masking diagnostics.
    # Rolling low-frequency sub sine waves (e.g. 35-55 Hz) can pull low-band onset peaks 20-60+ ms
    # away from the true crisp drum-attack grid; surface this divergence and percussive drift cleanly.
    perc_active = [s for s in segments if s["rms_dbfs"] > -45.0 and s["perc_contrast"] >= 2.0]
    perc_median_offset_ms = 0.0
    perc_linear_drift_ms = 0.0
    perc_implied_bpm = bpm_f
    if perc_active:
        p_ang = np.array([2.0 * math.pi * (s["perc_phase_ms"] / beat_ms) for s in perc_active], dtype=np.float64)
        p_mean_ang = math.atan2(float(np.mean(np.sin(p_ang))), float(np.mean(np.cos(p_ang))))
        p_ref_ms = (p_mean_ang / (2.0 * math.pi)) * beat_ms
        p_wrapped = [p_ref_ms + _wrap_phase_delta_ms(s["perc_phase_ms"] - p_ref_ms, beat_ms) for s in perc_active]
        perc_median_offset_ms = float(np.median(p_wrapped))
        p_stable = [
            (0.5 * (s["beat_start"] + s["beat_end"]), perc_median_offset_ms + _wrap_phase_delta_ms(s["perc_phase_ms"] - perc_median_offset_ms, beat_ms))
            for s in perc_active
            if abs(_wrap_phase_delta_ms(s["perc_phase_ms"] - perc_median_offset_ms, beat_ms)) < jump_w
        ]
        if len(p_stable) >= 2:
            px = np.array([p[0] for p in p_stable], dtype=np.float64)
            py_raw = [p[1] for p in p_stable]
            py = [py_raw[0]]
            for val in py_raw[1:]:
                py.append(py[-1] + _wrap_phase_delta_ms(val - py[-1], beat_ms))
            p_slope = float(np.polyfit(px, np.array(py, dtype=np.float64), 1)[0])
            perc_linear_drift_ms = p_slope * (float(px[-1]) - float(px[0]))
            p_spb = spb + (p_slope / 1000.0)
            if p_spb > 0.05:
                perc_implied_bpm = 60.0 / p_spb

    sub_perc_both = [
        s for s in segments
        if s["rms_dbfs"] > -45.0 and s["low_contrast"] >= 1.8 and s["perc_contrast"] >= 2.2
    ]
    if sub_perc_both:
        def _circ_med_ms2(vals: list[float]) -> float:
            ang = np.array([2.0 * math.pi * (v / beat_ms) for v in vals], dtype=np.float64)
            m_ang = math.atan2(float(np.mean(np.sin(ang))), float(np.mean(np.cos(ang))))
            ref = (m_ang / (2.0 * math.pi)) * beat_ms
            return float(np.median([ref + _wrap_phase_delta_ms(v - ref, beat_ms) for v in vals]))

        sp_low_ms = _circ_med_ms2([s["low_phase_ms"] for s in sub_perc_both])
        sp_perc_ms = _circ_med_ms2([s["perc_phase_ms"] for s in sub_perc_both])
        sp_div_ms = _wrap_phase_delta_ms(sp_perc_ms - sp_low_ms, beat_ms)
        sp_flag = bool(abs(sp_div_ms) >= 20.0)
        sub_sine_masking = {
            "flag": sp_flag,
            "low_phase_ms": round(sp_low_ms, 2),
            "perc_phase_ms": round(sp_perc_ms, 2),
            "divergence_ms": round(sp_div_ms, 2),
            "recommended_perc_origin_sec": round(max(0.0, origin_f + perc_median_offset_ms / 1000.0), 4),
            "recommended_perc_bpm": round(perc_implied_bpm, 4),
            "segments_compared": len(sub_perc_both),
            "threshold_ms": 20.0,
            "note": (
                "200-6000 Hz percussive drum attacks diverge >= 20 ms from <=160 Hz low-band peaks "
                "(rolling sub-bass wave may be masking the true transient downbeat)."
                if sp_flag
                else "Low-band and 200-6000 Hz percussive attacks align within 20 ms."
            ),
        }
    else:
        sub_sine_masking = {
            "flag": False,
            "low_phase_ms": None,
            "perc_phase_ms": round(perc_median_offset_ms, 2) if perc_active else None,
            "divergence_ms": None,
            "recommended_perc_origin_sec": round(max(0.0, origin_f + perc_median_offset_ms / 1000.0), 4) if perc_active else round(origin_f, 4),
            "recommended_perc_bpm": round(perc_implied_bpm, 4),
            "segments_compared": 0,
            "threshold_ms": 20.0,
            "note": "Insufficient simultaneous low-band and percussive-band contrast to test sub-sine masking.",
        }

    return {
        "schema": GRID_STABILITY_SCHEMA,
        "audio_path": str(src),
        "audio_sha256": digest,
        "sample_rate": sr,
        "declared_bpm": bpm_f,
        "origin_sec": round(origin_f, 4),
        "duration_beats": dur_b,
        "median_offset_ms": round(median_offset_ms, 2),
        "linear_drift_ms": round(linear_drift_ms, 2),
        "implied_bpm": round(implied_bpm, 4),
        "perc_median_offset_ms": round(perc_median_offset_ms, 2),
        "perc_linear_drift_ms": round(perc_linear_drift_ms, 2),
        "perc_implied_bpm": round(perc_implied_bpm, 4),
        "drift_warning": drift_warning,
        "perc_drift_warning": abs(perc_linear_drift_ms) >= drift_w,
        "breakdown_shift_warnings": breakdown_warnings,
        "recommended_trim_beats": recommended_trim_beats,
        "macro_bar1_hint": macro_bar1_hint,
        "backbeat_sub_divergence": backbeat_sub_divergence,
        "sub_sine_masking": sub_sine_masking,
        "segment_count": len(segments),
        "active_segment_count": len(active),
        "segments": segments,
        "automatic_edit_authorized": False,
        "read_only": True,
        "verdict_policy": "Grid stability metrics are measured evidence only; never authorize automatic warp or trim edits.",
    }


def _bar_folded_onset_envelope(
    audio_path: Path,
    start_sec: float,
    dur_sec: float,
    native_bpm: float,
    *,
    bins_per_bar: int = 960,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, float, float, float]:
    """Build 4-beat bar-folded full, mid-snare (500-3500 Hz), and percussive (200-6000 Hz)
    onset profiles, plus broadband RMS, mid-snare p99 dBFS, and upper-register (>5 kHz) RMS dBFS."""
    with sf.SoundFile(str(audio_path)) as af:
        sr = int(af.samplerate)
        f0 = max(0, round(start_sec * sr))
        f1 = min(int(af.frames), round((start_sec + dur_sec) * sr))
        if f1 - f0 < max(256, round(0.5 * sr)):
            z = np.zeros(bins_per_bar, dtype=np.float64)
            return z, z, z, -120.0, -120.0, -120.0
        af.seek(f0)
        pcm = af.read(f1 - f0, dtype="float64", always_2d=True)
    mono = np.mean(pcm, axis=1)
    rms_db = 20.0 * math.log10(max(math.sqrt(float(np.mean(mono * mono))), 1e-12))

    # Combine low-band (<= 160 Hz) and full-band positive flux so both 4/4 kicks and broken-beat snares lock.
    nyq = 0.5 * sr
    sos_low = butter(4, [min(28.0, nyq * 0.2), min(160.0, nyq * 0.85)], btype="bandpass", fs=sr, output="sos")
    low_m = sosfiltfilt(sos_low, mono) if len(mono) > 32 else mono
    mid_lo = min(500.0, nyq * 0.35)
    mid_hi = min(3500.0, nyq * 0.85)
    if mid_hi > mid_lo * 1.2 and len(mono) > 32:
        sos_mid = butter(4, [mid_lo, mid_hi], btype="bandpass", fs=sr, output="sos")
        mid_m = sosfiltfilt(sos_mid, mono)
    else:
        mid_m = mono
    perc_lo = min(200.0, nyq * 0.25)
    perc_hi = min(6000.0, nyq * 0.85)
    if perc_hi > perc_lo * 1.2 and len(mono) > 32:
        sos_perc = butter(4, [perc_lo, perc_hi], btype="bandpass", fs=sr, output="sos")
        perc_m = sosfiltfilt(sos_perc, mono)
    else:
        perc_m = mono
    hi_cut = min(5000.0, nyq * 0.80)
    if hi_cut >= 1500.0 and hi_cut < nyq * 0.95 and len(mono) > 32:
        sos_hi = butter(4, hi_cut, btype="highpass", fs=sr, output="sos")
        hi_m = sosfiltfilt(sos_hi, mono)
        hi_rms_db = 20.0 * math.log10(max(math.sqrt(float(np.mean(hi_m * hi_m))), 1e-12))
    else:
        hi_rms_db = -120.0
    mid_rms_db = 20.0 * math.log10(max(math.sqrt(float(np.mean(mid_m * mid_m))), 1e-12))
    w10 = max(1, round(sr * 0.010))
    n10 = len(mid_m) // w10
    if n10 >= 8:
        b10 = mid_m[: n10 * w10].reshape(n10, w10)
        r10 = np.sqrt(np.mean(b10 * b10, axis=1) + 1e-18)
        mid_p90_db = 20.0 * math.log10(max(float(np.percentile(r10, 99.0)), 1e-12))
    else:
        mid_p90_db = mid_rms_db

    hop = max(1, round(sr * 0.002))
    n_hops = len(mono) // hop
    if n_hops < 16:
        z = np.zeros(bins_per_bar, dtype=np.float64)
        return z, z, z, rms_db, mid_rms_db, hi_rms_db
    blk_f = mono[: n_hops * hop].reshape(n_hops, hop)
    blk_l = low_m[: n_hops * hop].reshape(n_hops, hop)
    blk_mid = mid_m[: n_hops * hop].reshape(n_hops, hop)
    blk_perc = perc_m[: n_hops * hop].reshape(n_hops, hop)
    rms_f = np.sqrt(np.mean(blk_f * blk_f, axis=1) + 1e-18)
    rms_l = np.sqrt(np.mean(blk_l * blk_l, axis=1) + 1e-18)
    rms_mid = np.sqrt(np.mean(blk_mid * blk_mid, axis=1) + 1e-18)
    rms_perc = np.sqrt(np.mean(blk_perc * blk_perc, axis=1) + 1e-18)
    odf_f = np.maximum(0.0, np.diff(rms_f, prepend=rms_f[0]))
    odf_l = np.maximum(0.0, np.diff(rms_l, prepend=rms_l[0]))
    odf_mid = np.maximum(0.0, np.diff(rms_mid, prepend=rms_mid[0]))
    odf_perc = np.maximum(0.0, np.diff(rms_perc, prepend=rms_perc[0]))
    if float(np.max(odf_f)) > 1e-9:
        odf_f = odf_f / float(np.max(odf_f))
    if float(np.max(odf_l)) > 1e-9:
        odf_l = odf_l / float(np.max(odf_l))
    if float(np.max(odf_mid)) > 1e-9:
        odf_mid = odf_mid / float(np.max(odf_mid))
    if float(np.max(odf_perc)) > 1e-9:
        odf_perc = odf_perc / float(np.max(odf_perc))
    odf = 0.55 * odf_l + 0.45 * odf_f

    bar_sec = 4.0 * (60.0 / float(native_bpm))
    times = (np.arange(n_hops, dtype=np.float64) * hop) / float(sr)
    frac = (times / bar_sec) % 1.0
    idx = np.clip((frac * bins_per_bar).astype(int), 0, bins_per_bar - 1)
    hist = np.bincount(idx, weights=odf, minlength=bins_per_bar).astype(np.float64)
    hist_mid = np.bincount(idx, weights=odf_mid, minlength=bins_per_bar).astype(np.float64)
    hist_perc = np.bincount(idx, weights=odf_perc, minlength=bins_per_bar).astype(np.float64)
    sigma = max(1.0, bins_per_bar * 0.002)
    return (
        gaussian_filter1d(hist, sigma=sigma, mode="wrap"),
        gaussian_filter1d(hist_mid, sigma=sigma, mode="wrap"),
        gaussian_filter1d(hist_perc, sigma=sigma, mode="wrap"),
        rms_db,
        mid_p90_db,
        hi_rms_db,
    )


def measure_overlap_flams(
    slots: list[dict],
    *,
    flam_threshold_ms: float = 18.0,
    minor_offset_ms: float = 10.0,
    max_search_ms: float = 120.0,
    default_bpm: float = 124.0,
) -> dict:
    """Measure direct Track-A-outro vs Track-B-intro beat-folded onset cross-correlation across overlaps.

    Genre-agnostic: works on 4/4 techno, broken-beat UK bass, electro, and jungle without assuming
    straight step-0 kicks. Emits evidence-only lag measurements and never auto-edits slot timing.
    """
    if not isinstance(slots, list) or len(slots) < 2:
        raise PocketError("measure_overlap_flams requires a list of at least 2 slot dicts")
    flam_thr = _finite_float(flam_threshold_ms, "flam_threshold_ms", min_val=1.0)
    minor_thr = _finite_float(minor_offset_ms, "minor_offset_ms", min_val=0.5)
    search_ms = _finite_float(max_search_ms, "max_search_ms", min_val=5.0, max_val=250.0)
    def_bpm = _finite_float(default_bpm, "default_bpm", min_val=20.0, max_val=400.0)

    bins_per_bar = 960
    overlaps: list[dict] = []
    for idx in range(len(slots) - 1):
        sa = slots[idx]
        sb = slots[idx + 1]
        if not isinstance(sa, dict) or not isinstance(sb, dict):
            raise PocketError("Each slot entry must be a dict")
        ov_beats = float(sb.get("overlap_from_prev", 0.0) or 0.0)
        if ov_beats <= 0.0:
            continue

        pa = _existing_audio_path(str(sa.get("source_path") or ""), f"slot[{idx}].source_path")
        pb = _existing_audio_path(str(sb.get("source_path") or ""), f"slot[{idx + 1}].source_path")
        bpm_a = float(sa.get("native_bpm") or def_bpm)
        bpm_b = float(sb.get("native_bpm") or def_bpm)
        ov_bpm = float(sb.get("arr_bpm") or sb.get("overlap_bpm") or bpm_b)

        dur_a_b = float(sa.get("duration_beats") or 32.0)
        src_start_a = float(sa.get("source_start_sec", 0.0) or 0.0)
        src_start_b = float(sb.get("source_start_sec", 0.0) or 0.0)

        outro_start_b = max(0.0, dur_a_b - ov_beats)
        outro_sec_a = src_start_a + outro_start_b * (60.0 / bpm_a)
        dur_sec_a = ov_beats * (60.0 / bpm_a)
        dur_sec_b = ov_beats * (60.0 / bpm_b)

        env_a, mid_a, perc_a, rms_a, mid_rms_a, hi_rms_a = _bar_folded_onset_envelope(
            pa, outro_sec_a, dur_sec_a, bpm_a, bins_per_bar=bins_per_bar
        )
        env_b, mid_b, perc_b, rms_b, mid_rms_b, hi_rms_b = _bar_folded_onset_envelope(
            pb, src_start_b, dur_sec_b, bpm_b, bins_per_bar=bins_per_bar
        )

        bar_ms = 4.0 * (60000.0 / ov_bpm)
        beat_ms = 60000.0 / ov_bpm
        ms_per_bin = bar_ms / float(bins_per_bar)
        max_shift_bins = max(1, min(bins_per_bar // 4, round(search_ms / ms_per_bin)))
        # Sub-16th-note bounded window (<= 14% of a beat) avoids 16th-note ghost-snare aliases on fast breaks.
        perc_search_ms = min(search_ms, max(20.0, 0.14 * beat_ms))
        perc_shift_bins = max(1, min(max_shift_bins, round(perc_search_ms / ms_per_bin)))

        ea = env_a - float(np.mean(env_a))
        eb = env_b - float(np.mean(env_b))
        na = float(np.linalg.norm(ea))
        nb = float(np.linalg.norm(eb))
        half_bar_swap_corr = 0.0
        beat1_beat3_swap_risk = False
        if na <= 1e-12 or nb <= 1e-12:
            best_lag_ms = 0.0
            best_corr = 0.0
            zero_corr = 0.0
            severity = "insufficient_signal"
        else:
            ea_n = ea / na
            eb_n = eb / nb
            zero_corr = float(np.dot(ea_n, eb_n))
            best_corr = zero_corr
            best_sh = 0
            # Positive shift means env_b arrives LATER than env_a by +sh bins -> shift B earlier (-lag_ms).
            for sh in range(-max_shift_bins, max_shift_bins + 1):
                c = float(np.dot(ea_n, np.roll(eb_n, -sh)))
                if c > best_corr:
                    best_corr = c
                    best_sh = sh
            best_lag_ms = round(best_sh * ms_per_bin, 2)
            # Check half-bar (Beat 1 <-> Beat 3, +/- 2 beats = bins_per_bar // 2) correlation vs aligned best_corr.
            half_bins = bins_per_bar // 2
            half_bar_swap_corr = max(
                float(np.dot(ea_n, np.roll(eb_n, -(half_bins + d))))
                for d in range(-max(1, round(15.0 / ms_per_bin)), max(1, round(15.0 / ms_per_bin)) + 1)
            )
            beat1_beat3_swap_risk = bool(
                half_bar_swap_corr > max(zero_corr, best_corr) + 0.08
                and half_bar_swap_corr >= 0.25
            )
            corr_gain = best_corr - zero_corr
            if corr_gain < 0.04 and best_corr < 0.25:
                severity = "weak_correlation"
            elif abs(best_lag_ms) >= flam_thr:
                severity = "flam_risk"
            elif abs(best_lag_ms) >= minor_thr:
                severity = "minor_offset"
            else:
                severity = "locked"

        # Sub-sine-immune percussive-band (200-6000 Hz) lag within sub-16th-note bounded window.
        pa_c = perc_a - float(np.mean(perc_a))
        pb_c = perc_b - float(np.mean(perc_b))
        n_pa = float(np.linalg.norm(pa_c))
        n_pb = float(np.linalg.norm(pb_c))
        if n_pa <= 1e-12 or n_pb <= 1e-12:
            perc_lag_ms = 0.0
            perc_zero_corr = 0.0
            perc_best_corr = 0.0
        else:
            pa_n = pa_c / n_pa
            pb_n = pb_c / n_pb
            perc_zero_corr = float(np.dot(pa_n, pb_n))
            perc_best_corr = perc_zero_corr
            perc_best_sh = 0
            for sh in range(-perc_shift_bins, perc_shift_bins + 1):
                c = float(np.dot(pa_n, np.roll(pb_n, -sh)))
                if c > perc_best_corr:
                    perc_best_corr = c
                    perc_best_sh = sh
            perc_lag_ms = round(perc_best_sh * ms_per_bin, 2)
        perc_flam_flag = bool(
            abs(perc_lag_ms) >= flam_thr and (perc_best_corr >= 0.25 or (perc_best_corr - perc_zero_corr) >= 0.04)
        )

        # Mid-range snare/clap transient competition check (500-3500 Hz).
        ma_c = mid_a - float(np.mean(mid_a))
        mb_c = mid_b - float(np.mean(mid_b))
        n_ma = float(np.linalg.norm(ma_c))
        n_mb = float(np.linalg.norm(mb_c))
        mid_zero_corr = float(np.dot(ma_c / n_ma, mb_c / n_mb)) if (n_ma > 1e-12 and n_mb > 1e-12) else 0.0
        mid_contrast_a = float(np.max(mid_a) / (float(np.mean(mid_a)) + 1e-12)) if float(np.mean(mid_a)) > 0 else 0.0
        mid_contrast_b = float(np.max(mid_b) / (float(np.mean(mid_b)) + 1e-12)) if float(np.mean(mid_b)) > 0 else 0.0
        # Both decks carry crisp mid-range snare/clap hits that do NOT lock together -> competing snares!
        mid_snare_collision = bool(
            mid_rms_a >= -30.0
            and mid_rms_b >= -30.0
            and mid_contrast_a >= 2.2
            and mid_contrast_b >= 2.2
            and mid_zero_corr < 0.35
        )
        # Upper-register (> 5 kHz) hat/ride/cymbal competition check across the overlap.
        upper_register_clash = bool(
            hi_rms_a >= -34.0
            and hi_rms_b >= -34.0
            and abs(hi_rms_a - hi_rms_b) <= 10.0
        )

        overlaps.append({
            "transition_id": f"T{idx + 1:02d}",
            "outgoing_index": idx,
            "incoming_index": idx + 1,
            "outgoing_label": sa.get("label") or pa.name,
            "incoming_label": sb.get("label") or pb.name,
            "overlap_beats": ov_beats,
            "overlap_bpm": round(ov_bpm, 3),
            "outgoing_rms_dbfs": round(rms_a, 2),
            "incoming_rms_dbfs": round(rms_b, 2),
            "flam_lag_ms": best_lag_ms,
            "zero_lag_corr": round(zero_corr, 4),
            "cross_corr_peak": round(best_corr, 4),
            "corr_gain": round(best_corr - zero_corr, 4),
            "perc_lag_ms": perc_lag_ms,
            "perc_zero_lag_corr": round(perc_zero_corr, 4),
            "perc_cross_corr_peak": round(perc_best_corr, 4),
            "perc_flam_flag": perc_flam_flag,
            "half_bar_swap_corr": round(half_bar_swap_corr, 4),
            "beat1_beat3_swap_risk": beat1_beat3_swap_risk,
            "outgoing_mid_snare_dbfs": round(mid_rms_a, 2),
            "incoming_mid_snare_dbfs": round(mid_rms_b, 2),
            "mid_snare_zero_corr": round(mid_zero_corr, 4),
            "mid_snare_collision_flag": mid_snare_collision,
            "outgoing_upper_hi_dbfs": round(hi_rms_a, 2),
            "incoming_upper_hi_dbfs": round(hi_rms_b, 2),
            "upper_register_clash_flag": upper_register_clash,
            "severity": severity,
            "suggested_incoming_origin_delta_ms": round(best_lag_ms, 2) if severity in ("flam_risk", "minor_offset") else 0.0,
        })

    return {
        "schema": OVERLAP_FLAM_SCHEMA,
        "overlap_count": len(overlaps),
        "flam_risk_count": sum(1 for o in overlaps if o["severity"] == "flam_risk"),
        "minor_offset_count": sum(1 for o in overlaps if o["severity"] == "minor_offset"),
        "locked_count": sum(1 for o in overlaps if o["severity"] == "locked"),
        "perc_flam_count": sum(1 for o in overlaps if o["perc_flam_flag"]),
        "beat1_beat3_swap_risk_count": sum(1 for o in overlaps if o["beat1_beat3_swap_risk"]),
        "mid_snare_collision_count": sum(1 for o in overlaps if o["mid_snare_collision_flag"]),
        "upper_register_clash_count": sum(1 for o in overlaps if o["upper_register_clash_flag"]),
        "genre_agnostic": True,
        "overlaps": overlaps,
        "automatic_edit_authorized": False,
        "read_only": True,
        "verdict_policy": "Direct outro-vs-intro cross-correlation measures rhythmic alignment evidence only; never auto-edits slots.",
    }
