# SPDX-License-Identifier: AGPL-3.0-only
"""Route A offline Ableton Live (.als) set builder with sealed manifests and safety gates."""

from __future__ import annotations

import copy
import gzip
import hashlib
import itertools
import json
import math
import os
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfilt, sosfiltfilt

from .assets import identify_audio, sha256_file
from .aural_drum_grid import (
    analyze_groove_feel_and_brightness,
    compute_beat_locked_warps,
    compute_zero_phase_grid_lock,
    detect_tempo_fold_autocorr,
    score_bar1_beat1_parity,
)
from .aural_harmony import (
    assess_chroma_dissonance,
    classify_harmonic_relation,
    compute_audio_span_chroma,
    detect_vocal_cutoff_risk,
    measure_upper_band_tonality,
    read_chroma_profile,
)
from .aural_signal import DROPOUT_LAYER, measure_span_loudness
from .aural_store import aural_query
from .errors import PocketError
from .thread import inspect_set, validate_als_integrity

SCHEMA = "pocket.set-build/v1"
_DEFAULT_EQ8_HPF = 32.0
_DEFAULT_EQ8_LPF = 19000.0
_HANDOFF_HPF = 240.0
_COLLISION_HPF_MIN_HZ = 150.0
_VALID_ENVELOPE_PROFILES = ("strict", "cohesive")
_VALID_STAGING_MODES = ("copy", "hardlink")
_VALID_TRANSITION_MODES = (
    "sculpt",
    "hardcut",
    "stark",
    "harmonic_weave",
    "stem_handoff",
    "chapter_breath",
    "subdivision_pivot",
    "tight_hat_breakbeat",
    "rotary_groove_blend",
    "breakbeat_quick_blend",
    "melodic_cadence_handoff",
    "isolator_dub_wash",
    "harmonic_echo_clear",
    "leadin_mute_drop",
    "build_and_breath",
    "echo_tail_breath",
    "auto",
)
_WARP_MODE_MAP = {
    "beats": 0,
    "tones": 1,
    "texture": 2,
    "repitch": 3,
    "complex": 4,
    "complex_pro": 6,
}
_VALID_LOUDNESS_MODES = ("manual", "headroom_contour")
_DEFAULT_HEADROOM_TARGET_DB = -16.0


_LIVE_MAX_SAMPLE_VOLUME = 2.0
_SPARSE_INTRO_DEFICIT_DB = 4.0


def _compute_headroom_gain_linear(
    source_path: str,
    src_start_sec: float,
    duration_beats: float,
    native_bpm: float,
    target_db: float,
    *,
    overlap_in_beats: float = 0.0,
    overlap_out_beats: float = 0.0,
) -> tuple[float, dict]:
    """Compute post-fader peak-protected clip gain matching played-span active club-body RMS to target_db."""
    spb = 60.0 / native_bpm
    dur_s = duration_beats * spb
    full_end_sec = src_start_sec + dur_s
    meas_full = measure_span_loudness(source_path, src_start_sec, full_end_sec, compute_true_peak=False)

    # Measure active club body inside the interior played span (excluding leading/trailing overlap fades
    # when the remaining interior is at least 8 seconds), while protecting p9995 peaks over the full played span.
    lead_s = max(0.0, overlap_in_beats * spb)
    trail_s = max(0.0, overlap_out_beats * spb)
    if (dur_s - lead_s - trail_s) >= 8.0 and (lead_s > 0.0 or trail_s > 0.0):
        body_start_sec = src_start_sec + lead_s
        body_end_sec = full_end_sec - trail_s
        meas_body = measure_span_loudness(source_path, body_start_sec, body_end_sec, compute_true_peak=False)
    else:
        body_start_sec = src_start_sec
        body_end_sec = full_end_sec
        meas_body = meas_full

    raw_active_rms_db = float(meas_full["active_rms_dbfs"])
    body_rms_db = float(meas_body.get("body_rms_dbfs", meas_body["active_rms_dbfs"]))
    p9995_lin = max(float(meas_full["p9995_linear"]), 1e-6)
    desired_scale = 10.0 ** ((target_db - body_rms_db) / 20.0)
    base_gain = 0.85 * desired_scale
    post_fader_safe_max = 0.96 / (p9995_lin * 0.85)
    peak_protected = bool(base_gain > post_fader_safe_max)
    uncapped_gain = min(base_gain, post_fader_safe_max)
    sample_volume_clamped = bool(uncapped_gain > _LIVE_MAX_SAMPLE_VOLUME)
    gain_lin = float(np.clip(uncapped_gain, 0.15, _LIVE_MAX_SAMPLE_VOLUME))
    staged_rms_db = body_rms_db + 20.0 * math.log10(gain_lin / 0.85)
    return round(gain_lin, 4), {
        "raw_active_rms_dbfs": round(raw_active_rms_db, 3),
        "body_rms_dbfs": round(body_rms_db, 3),
        "body_span_sec": [round(body_start_sec, 3), round(body_end_sec, 3)],
        "integrated_lufs": meas_full["integrated_lufs"],
        "p9995_dbfs": meas_full["p9995_dbfs"],
        "crest_factor_db": meas_full["crest_factor_db"],
        "target_rms_dbfs": round(float(target_db), 3),
        "gain_linear": round(gain_lin, 4),
        "staged_rms_dbfs": round(float(staged_rms_db), 3),
        "peak_protected": peak_protected,
        "sample_volume_clamped": sample_volume_clamped,
    }


def _measure_sparse_intro_deficit_db(
    source_path: str,
    src_start_sec: float,
    overlap_beats: float,
    duration_beats: float,
    native_bpm: float,
) -> tuple[float, float, float] | None:
    """Compare incoming overlap opening RMS against its post-overlap body RMS.

    Returns (intro_rms_dbfs, body_rms_dbfs, deficit_db) or None when the clip has
    insufficient overlap or post-overlap body to evaluate reliably.
    """
    if overlap_beats < 4.0 or duration_beats <= overlap_beats + 4.0:
        return None
    spb = 60.0 / max(native_bpm, 1.0)
    ov_s = overlap_beats * spb
    dur_s = duration_beats * spb
    body_s = min(dur_s - ov_s, max(4.0 * spb, min(16.0 * spb, 12.0)))
    if ov_s < 1.0 or body_s < 1.0:
        return None
    try:
        with sf.SoundFile(source_path) as af:
            sr = int(af.samplerate)
            total = int(af.frames)
            f0 = max(0, min(total - 1, round(max(0.0, src_start_sec) * sr)))
            f_ov = max(f0 + 1, min(total, round((src_start_sec + ov_s) * sr)))
            f_body = max(f_ov + 1, min(total, round((src_start_sec + ov_s + body_s) * sr)))
            if (f_ov - f0) < int(0.5 * sr) or (f_body - f_ov) < int(0.5 * sr):
                return None
            af.seek(f0)
            intro_pcm = af.read(f_ov - f0, dtype="float64", always_2d=True)
            body_pcm = af.read(f_body - f_ov, dtype="float64", always_2d=True)
    except (OSError, sf.LibsndfileError):
        return None
    intro_ms = float(np.mean(intro_pcm * intro_pcm))
    body_ms = float(np.mean(body_pcm * body_pcm))
    intro_db = 10.0 * math.log10(max(intro_ms, 1e-12))
    body_db = 10.0 * math.log10(max(body_ms, 1e-12))
    # Ignore effectively silent post-overlap spans.
    if body_db < -40.0:
        return None
    return intro_db, body_db, body_db - intro_db


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise PocketError(f"set_build_als {name} must be a nonempty string")
    return value


def _set_envelope_points(track, target_id, points):
    envs = track.find("./AutomationEnvelopes/Envelopes")
    if envs is None:
        return
    for env in list(envs.findall("./AutomationEnvelope")):
        pid = env.find("./EnvelopeTarget/PointeeId")
        if pid is not None and pid.attrib.get("Value") == str(target_id):
            envs.remove(env)
    next_id = max((int(e.attrib.get("Id", "0")) for e in envs.findall("./AutomationEnvelope")), default=-1) + 1
    env_el = ET.SubElement(envs, "AutomationEnvelope", {"Id": str(next_id)})
    et_el = ET.SubElement(env_el, "EnvelopeTarget")
    ET.SubElement(et_el, "PointeeId", {"Value": str(target_id)})
    auto_el = ET.SubElement(env_el, "Automation")
    ev_el = ET.SubElement(auto_el, "Events")
    dedup = {round(float(t), 4): float(v) for t, v in points}
    sorted_pts = sorted(dedup.items(), key=lambda x: x[0])
    init_val = sorted_pts[0][1] if sorted_pts else 0.0
    ET.SubElement(ev_el, "FloatEvent", {"Id": "0", "Time": "-63072000", "Value": f"{init_val:.6f}"})
    for eid, (t, v) in enumerate(sorted_pts, start=1):
        ET.SubElement(ev_el, "FloatEvent", {"Id": str(eid), "Time": f"{t:.4f}", "Value": f"{v:.6f}"})
    ET.SubElement(auto_el, "AutomationTransformViewState")


def _eval_float_points(pts: list[tuple[float, float]], beat: float, default: float = 0.0) -> float:
    if not pts:
        return default
    if beat <= pts[0][0]:
        return pts[0][1]
    for (t0, v0), (t1, v1) in itertools.pairwise(pts):
        if beat <= t1:
            if t1 <= t0:
                return v1
            return v0 + (v1 - v0) * ((beat - t0) / (t1 - t0))
    return pts[-1][1]


def inject_float_windows_preserve_edges(
    track: ET.Element,
    target_id: str | int,
    windows: list[tuple[float, float, list[tuple[float, float]]]],
    *,
    default_value: float = 0.0,
) -> list[tuple[float, float]]:
    """Splice one or more float automation windows into a track envelope without clobbering surrounding points.

    Each window is (start_beat, end_beat, [(beat, value), ...]). Existing envelope points strictly
    inside [start_beat, end_beat] are replaced while edge boundary values just outside the window
    are preserved seamlessly so transition envelopes, live FX moves, and mid-ducking compose cleanly.
    """
    envs = track.find("./AutomationEnvelopes/Envelopes")
    if envs is None:
        return []
    existing: list[tuple[float, float]] = []
    for env in envs.findall("./AutomationEnvelope"):
        pid = env.find("./EnvelopeTarget/PointeeId")
        if pid is not None and pid.attrib.get("Value") == str(target_id):
            for fe in env.findall("./Automation/Events/FloatEvent"):
                t_val = float(fe.attrib["Time"])
                if t_val < -1000.0:
                    continue
                existing.append((t_val, float(fe.attrib["Value"])))
            break
    existing.sort(key=lambda x: x[0])

    pts = list(existing) if existing else [(0.0, float(default_value))]
    for w_start, w_end, w_pts in sorted(windows, key=lambda w: (float(w[0]), float(w[1]))):
        ws = float(w_start)
        we = float(w_end)
        if we < ws:
            raise PocketError(f"Automation window end_beat ({we}) must be >= start_beat ({ws})")
        edge_lo = _eval_float_points(pts, ws, default_value)
        edge_hi = _eval_float_points(pts, we, default_value)
        kept = [(t, v) for t, v in pts if t < ws - 1e-4 or t > we + 1e-4]
        kept.append((max(0.0, ws - 0.0625), edge_lo))
        for pt_t, pt_v in w_pts:
            kept.append((float(pt_t), float(pt_v)))
        kept.append((we + 0.0625, edge_hi))
        dedup = {round(t, 4): v for t, v in kept}
        pts = sorted(dedup.items(), key=lambda x: x[0])

    _set_envelope_points(track, target_id, pts)
    return pts


def merge_bool_pulses(
    track: ET.Element,
    target_id: str | int,
    new_pulses: list[tuple[float, float]],
    *,
    end_beat: float | None = None,
) -> list[tuple[float, bool]]:
    """Merge boolean on-intervals [(start_beat, end_beat), ...] into a track BoolEvent envelope."""
    envs = track.find("./AutomationEnvelopes/Envelopes")
    if envs is None:
        return []
    existing_intervals: list[tuple[float, float]] = []
    for env in list(envs.findall("./AutomationEnvelope")):
        pid = env.find("./EnvelopeTarget/PointeeId")
        if pid is not None and pid.attrib.get("Value") == str(target_id):
            cur_on: float | None = None
            for be in env.findall("./Automation/Events/BoolEvent"):
                t_val = float(be.attrib["Time"])
                if t_val < -1000.0:
                    continue
                is_true = be.attrib.get("Value", "false").lower() == "true"
                if is_true and cur_on is None:
                    cur_on = t_val
                elif not is_true and cur_on is not None:
                    existing_intervals.append((cur_on, t_val))
                    cur_on = None
            if cur_on is not None and end_beat is not None and float(end_beat) > cur_on:
                existing_intervals.append((cur_on, float(end_beat)))
            envs.remove(env)
            break

    all_iv = [(float(a), float(b)) for a, b in existing_intervals + list(new_pulses) if float(b) > float(a)]
    all_iv.sort(key=lambda x: (x[0], x[1]))
    merged: list[tuple[float, float]] = []
    for a, b in all_iv:
        if not merged or a > merged[-1][1] + 1e-4:
            merged.append((a, b))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))

    events: list[tuple[float, bool]] = [(0.0, False)]
    for a, b in merged:
        events.append((round(a, 4), True))
        events.append((round(b, 4), False))
    if end_beat is not None:
        eb = round(float(end_beat), 4)
        if not events or events[-1][0] < eb:
            events.append((eb, False))

    dedup_ev: dict[float, bool] = {}
    for t, flag in events:
        dedup_ev[round(t, 4)] = flag
    sorted_ev = sorted(dedup_ev.items(), key=lambda x: x[0])

    next_id = max((int(e.attrib.get("Id", "0")) for e in envs.findall("./AutomationEnvelope")), default=-1) + 1
    env_el = ET.SubElement(envs, "AutomationEnvelope", {"Id": str(next_id)})
    et_el = ET.SubElement(env_el, "EnvelopeTarget")
    ET.SubElement(et_el, "PointeeId", {"Value": str(target_id)})
    auto_el = ET.SubElement(env_el, "Automation")
    ev_el = ET.SubElement(auto_el, "Events")
    ET.SubElement(ev_el, "BoolEvent", {"Id": "0", "Time": "-63072000", "Value": "false"})
    for eid, (t, flag) in enumerate(sorted_ev, start=1):
        ET.SubElement(ev_el, "BoolEvent", {"Id": str(eid), "Time": f"{t:.4f}", "Value": "true" if flag else "false"})
    ET.SubElement(auto_el, "AutomationTransformViewState")
    return sorted_ev


def _load_dropouts_sec(slot: dict) -> list[tuple[float, float]]:
    spans: list[tuple[float, float]] = []
    if "low_end_dropouts_sec" in slot and slot["low_end_dropouts_sec"] is not None:
        for pair in slot["low_end_dropouts_sec"]:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2 or pair[0] >= pair[1]:
                raise PocketError("low_end_dropouts_sec entries must be [start_s, end_s] pairs")
            spans.append((float(pair[0]), float(pair[1])))
    if slot.get("aural_path"):
        aural_p = str(Path(slot["aural_path"]).expanduser().resolve())
        from .aural_store import aural_inspect

        info = aural_inspect(path=aural_p)
        rate = info["source"]["sample_rate"]
        total_frames = info["source"]["frames"]
        layer_names = {item["name"] for item in info["layers"]}
        if DROPOUT_LAYER in layer_names:
            cursor = None
            while True:
                page = aural_query(
                    path=aural_p,
                    layer=DROPOUT_LAYER,
                    start_frame=0,
                    end_frame=total_frames,
                    limit=128,
                    cursor=cursor,
                )
                for row in page["rows"]:
                    spans.append((row["start_frame"] / rate, row["end_frame"] / rate))
                cursor = page["next_cursor"]
                if cursor is None:
                    break
    return spans


def _check_breakdown_collisions(
    slot_label: str,
    src_start_sec: float,
    native_bpm: float,
    hpf_cuts: list[dict],
    dropouts_sec: list[tuple[float, float]],
    allow_breakdown_collision: bool,
) -> list[dict]:
    if not hpf_cuts or not dropouts_sec:
        return []
    sec_per_beat = 60.0 / native_bpm
    collisions = []
    for cut in hpf_cuts:
        freq = float(cut.get("freq_hz", 0.0))
        if freq < _COLLISION_HPF_MIN_HZ:
            continue
        rel_start = float(cut["rel_start_beat"])
        rel_end = float(cut["rel_end_beat"])
        cut_lo = src_start_sec + rel_start * sec_per_beat
        cut_hi = src_start_sec + rel_end * sec_per_beat
        for d_lo, d_hi in dropouts_sec:
            if cut_lo < d_hi and d_lo < cut_hi:
                collisions.append(
                    {
                        "slot": slot_label,
                        "cut_source_sec": [round(cut_lo, 3), round(cut_hi, 3)],
                        "dropout_source_sec": [round(d_lo, 3), round(d_hi, 3)],
                        "freq_hz": freq,
                    }
                )
    if collisions and not allow_breakdown_collision:
        first = collisions[0]
        raise PocketError(
            f"Automated HPF cut ({first['freq_hz']} Hz at {first['cut_source_sec']}s) on {slot_label} "
            f"collides with detected low-end dropout {first['dropout_source_sec']}s; "
            f"adjust the cut or pass allow_breakdown_collision=True explicitly"
        )
    return collisions


def _validate_warp_markers(markers: list) -> list[tuple[float, float]]:
    if not isinstance(markers, list) or len(markers) < 2:
        raise PocketError("warp_markers must be a list of at least two [sec_time, beat_time] pairs")
    out: list[tuple[float, float]] = []
    for pair in markers:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise PocketError("Each warp_marker must be a [sec_time, beat_time] pair")
        s_val = float(pair[0])
        b_val = float(pair[1])
        if not (math.isfinite(s_val) and math.isfinite(b_val)):
            raise PocketError("warp_markers values must be finite numbers")
        if out and (s_val <= out[-1][0] or b_val <= out[-1][1]):
            raise PocketError("warp_markers must be strictly increasing in both SecTime and BeatTime")
        out.append((s_val, b_val))
    return out


def _sec_to_beat_on_markers(sec: float, markers: list[tuple[float, float]]) -> float:
    secs = np.array([m[0] for m in markers], dtype=np.float64)
    beats = np.array([m[1] for m in markers], dtype=np.float64)
    if sec <= secs[0]:
        slope = (beats[1] - beats[0]) / max(secs[1] - secs[0], 1e-9)
        return float(beats[0] + (sec - secs[0]) * slope)
    if sec >= secs[-1]:
        slope = (beats[-1] - beats[-2]) / max(secs[-1] - secs[-2], 1e-9)
        return float(beats[-1] + (sec - secs[-1]) * slope)
    return float(np.interp(sec, secs, beats))


def _beat_to_sec_on_markers(beat: float, markers: list[list[float]] | list[tuple[float, float]]) -> float:
    secs = np.array([m[0] for m in markers], dtype=np.float64)
    beats = np.array([m[1] for m in markers], dtype=np.float64)
    if beat <= beats[0]:
        slope = (secs[1] - secs[0]) / max(beats[1] - beats[0], 1e-9)
        return max(0.0, float(secs[0] + (beat - beats[0]) * slope))
    if beat >= beats[-1]:
        slope = (secs[-1] - secs[-2]) / max(beats[-1] - beats[-2], 1e-9)
        return max(0.0, float(secs[-1] + (beat - beats[-1]) * slope))
    return max(0.0, float(np.interp(beat, beats, secs)))


def _arr_beat_to_source_sec(clip_meta: dict, arr_beat: float) -> float:
    """Map a single arrangement beat onto source seconds, wrapping modulo loop boundaries."""
    c_start = float(clip_meta["arr_start_beat"])
    l_start = float(clip_meta["loop_start_beat"])
    l_end = float(clip_meta["loop_end_beat"])
    wms = clip_meta["warp_markers"]
    rel = max(0.0, float(arr_beat) - c_start)
    b_pos = l_start + rel
    if clip_meta.get("loop_on") and l_end > l_start:
        span = l_end - l_start
        rem = rel % span
        b_pos = l_end if (rel > 0.0 and rem <= 1e-6) else (l_start + rem)
    return _beat_to_sec_on_markers(b_pos, wms)


def _arr_span_to_source_sec(clip_meta: dict, arr_lo: float, arr_hi: float) -> tuple[float, float]:
    c_start = float(clip_meta["arr_start_beat"])
    l_start = float(clip_meta["loop_start_beat"])
    l_end = float(clip_meta["loop_end_beat"])
    wms = clip_meta["warp_markers"]
    b_lo = l_start + max(0.0, arr_lo - c_start)
    b_hi = l_start + max(0.0, arr_hi - c_start)
    if clip_meta.get("loop_on") and l_end > l_start:
        span = l_end - l_start
        b_lo = l_start + ((b_lo - l_start) % span)
        b_hi = min(l_end, b_lo + max(1.0, arr_hi - arr_lo))
    return _beat_to_sec_on_markers(b_lo, wms), _beat_to_sec_on_markers(b_hi, wms)


def _densify_warp_markers(
    markers: list[tuple[float, float]] | list[list[float]],
    step_beats: float = 8.0,
) -> list[tuple[float, float]]:
    """Ensure dense multi-point warp markers (step_beats=4..8) preserving all original knots."""
    pts = [(float(m[0]), float(m[1])) for m in markers]
    if len(pts) >= 4:
        return pts
    out: list[tuple[float, float]] = [pts[0]]
    sb = max(2.0, float(step_beats))
    for i in range(len(pts) - 1):
        s0, b0 = pts[i]
        s1, b1 = pts[i + 1]
        db = b1 - b0
        ds = s1 - s0
        if db > sb + 1e-3 and ds > 1e-6:
            b = b0 + sb
            while b < b1 - 1e-3:
                frac = (b - b0) / db
                out.append((s0 + frac * ds, b))
                b += sb
        out.append((s1, b1))
    return out


def _build_clip(
    template_clip,
    *,
    clip_id: int,
    sample_path: Path,
    name: str,
    arr_start: float,
    arr_end: float,
    src_start_sec: float,
    native_bpm: float,
    sample_frames: int,
    sample_rate: int,
    gain_linear: float,
    allow_loop: bool,
    warp_markers: list[tuple[float, float]] | None = None,
    bar_align_beats: int = 1,
    bar_offset_beats: int = 0,
    warp_mode: str | None = None,
    is_aux: bool = False,
    is_warped: bool = True,
    real_duration_sec: float | None = None,
    snap_constant_tempo: bool = False,
):
    clip = copy.deepcopy(template_clip)
    clip.attrib["Id"] = str(clip_id)
    clip.attrib["Time"] = f"{arr_start:.6f}"
    dur_beats = arr_end - arr_start
    sec_per_beat = 60.0 / native_bpm
    max_sec = sample_frames / sample_rate

    if warp_mode is not None:
        if not isinstance(warp_mode, str) or warp_mode not in _WARP_MODE_MAP:
            raise PocketError(
                f"Unsupported warp_mode {warp_mode!r}; expected one of {tuple(_WARP_MODE_MAP)}"
            )
        wm_el = clip.find("./WarpMode")
        if wm_el is None:
            wm_el = ET.SubElement(clip, "WarpMode", {"Value": str(_WARP_MODE_MAP[warp_mode])})
        else:
            wm_el.attrib["Value"] = str(_WARP_MODE_MAP[warp_mode])

    unwarped_loop_start_s = 0.0
    unwarped_loop_end_s = 0.0
    unwarped_out_s = 0.0
    if not is_warped:
        eff_dur_sec = float(real_duration_sec) if real_duration_sec is not None else (dur_beats * sec_per_beat)
        needs_loop = (src_start_sec + eff_dur_sec) > max_sec + 0.05
        avail_sec = max(0.05, max(0.0, max_sec - src_start_sec))
        unwarped_loop_start_s = float(src_start_sec)
        unwarped_out_s = float(src_start_sec + eff_dur_sec)
        unwarped_loop_end_s = float(src_start_sec + avail_sec) if needs_loop else unwarped_out_s
        src_start_beat = unwarped_loop_start_s
        src_end_beat = unwarped_out_s
        raw_avail = avail_sec
    elif warp_markers is not None:
        raw_start_beat = _sec_to_beat_on_markers(src_start_sec, warp_markers)
        # IMP-14: Sub-beat phase markers near 0.0s (first_marker_beat in [0, 1)) must NOT skip
        # forward a full 4-beat bar via ceil(first_marker_beat).
        first_marker_beat = warp_markers[0][1]
        min_beat = 0 if (0.0 <= first_marker_beat < 1.0) else math.ceil(first_marker_beat - 1e-6)
        step = max(1, int(bar_align_beats))
        off = int(bar_offset_beats) % step
        snapped = round((raw_start_beat - off) / step) * step + off
        while snapped < min_beat:
            snapped += step
        if is_aux and allow_loop:
            snapped = max(0, round(max(0.0, raw_start_beat)))
        max_beat = _sec_to_beat_on_markers(max_sec, warp_markers)
        # IMP-26b: When source_start_sec has < 1 bar of tail margin and allow_loop=False,
        # guard bar-snapped src_end_beat within max_beat instead of falsely refusing.
        if not allow_loop and (snapped + dur_beats) > max_beat + 0.05:
            while snapped - step >= min_beat and (snapped + dur_beats) > max_beat + 0.05:
                snapped -= step
            if (snapped + dur_beats) > max_beat + 0.05 and (raw_start_beat + dur_beats) <= max_beat + 0.05:
                snapped = max(float(min_beat), float(raw_start_beat))
        src_start_beat = float(snapped)
        src_end_beat = src_start_beat + dur_beats
        needs_loop = src_end_beat > max_beat + 0.05
        raw_avail = max(4.0, max_beat - src_start_beat)
    else:
        raw_start_beat = src_start_sec / sec_per_beat
        max_beat_const = max_sec / sec_per_beat
        if (snap_constant_tempo or int(bar_offset_beats) != 0) and int(bar_align_beats) > 1 and not (is_aux and allow_loop):
            step = max(1, int(bar_align_beats))
            off = int(bar_offset_beats) % step
            snapped = round((raw_start_beat - off) / step) * step + off
            while snapped < 0:
                snapped += step
            if not allow_loop and (snapped + dur_beats) > max_beat_const + 0.05:
                while snapped - step >= 0 and (snapped + dur_beats) > max_beat_const + 0.05:
                    snapped -= step
                if (snapped + dur_beats) > max_beat_const + 0.05 and (raw_start_beat + dur_beats) <= max_beat_const + 0.05:
                    snapped = max(0.0, float(raw_start_beat))
            src_start_beat = float(snapped)
        else:
            src_start_beat = raw_start_beat
        src_end_beat = src_start_beat + dur_beats
        src_end_sec = src_end_beat * sec_per_beat
        needs_loop = src_end_sec > max_sec + 0.02
        raw_avail = max(4.0, max_beat_const - src_start_beat)

    # IMP-20: Enforce exact integer-bar loop spans on allow_loop=True aux_clips (and close beat spans)
    # so looped primitives stay locked to the arrangement grid across every repeat.
    if not is_warped:
        avail_beats = raw_avail
    elif allow_loop and (is_aux or needs_loop):
        nearest_bar4 = max(4.0, round(raw_avail / 4.0) * 4.0)
        if raw_avail >= 2.0 and abs(raw_avail - nearest_bar4) <= 1.25:
            avail_beats = float(nearest_bar4)
        elif abs(raw_avail - round(raw_avail)) <= 0.35:
            avail_beats = float(round(raw_avail))
        else:
            avail_beats = raw_avail
    else:
        avail_beats = float(round(raw_avail)) if abs(raw_avail - round(raw_avail)) <= 0.25 else raw_avail

    if needs_loop and not allow_loop:
        raise PocketError(
            f"Unintended clip loop refused on {name!r}: requested clip duration exceeds source {max_sec:.2f}s"
        )

    clip.find("./CurrentStart").attrib["Value"] = f"{arr_start:.6f}"
    clip.find("./CurrentEnd").attrib["Value"] = f"{arr_end:.6f}"
    loop = clip.find("./Loop")
    if not is_warped:
        # Ableton Live interprets LoopStart/LoopEnd/OutMarker/HiddenLoop* in seconds when IsWarped="false".
        loop.find("./LoopStart").attrib["Value"] = f"{unwarped_loop_start_s:.6f}"
        loop.find("./LoopEnd").attrib["Value"] = f"{unwarped_loop_end_s:.6f}"
        loop.find("./LoopOn").attrib["Value"] = "true" if needs_loop else "false"
        if loop.find("./StartRelative") is not None:
            loop.find("./StartRelative").attrib["Value"] = "0"
        if loop.find("./OutMarker") is not None:
            loop.find("./OutMarker").attrib["Value"] = f"{unwarped_out_s:.6f}"
        if loop.find("./HiddenLoopStart") is not None:
            loop.find("./HiddenLoopStart").attrib["Value"] = f"{unwarped_loop_start_s:.6f}"
        if loop.find("./HiddenLoopEnd") is not None:
            loop.find("./HiddenLoopEnd").attrib["Value"] = f"{unwarped_out_s:.6f}"
    else:
        loop.find("./LoopStart").attrib["Value"] = f"{src_start_beat:.6f}"
        if needs_loop:
            loop.find("./LoopEnd").attrib["Value"] = f"{src_start_beat + avail_beats:.6f}"
            loop.find("./LoopOn").attrib["Value"] = "true"
        else:
            loop.find("./LoopEnd").attrib["Value"] = f"{src_end_beat:.6f}"
            loop.find("./LoopOn").attrib["Value"] = "false"
        if loop.find("./StartRelative") is not None:
            loop.find("./StartRelative").attrib["Value"] = "0"
        if loop.find("./OutMarker") is not None:
            loop.find("./OutMarker").attrib["Value"] = f"{src_end_beat:.6f}"
        if loop.find("./HiddenLoopStart") is not None:
            loop.find("./HiddenLoopStart").attrib["Value"] = f"{src_start_beat:.6f}"
        if loop.find("./HiddenLoopEnd") is not None:
            loop.find("./HiddenLoopEnd").attrib["Value"] = f"{src_end_beat:.6f}"

    clip.find("./Name").attrib["Value"] = name
    if clip.find("./IsWarped") is not None:
        clip.find("./IsWarped").attrib["Value"] = "true" if is_warped else "false"
    if clip.find("./SampleVolume") is not None:
        clip.find("./SampleVolume").attrib["Value"] = f"{gain_linear:.6f}"

    fref = clip.find("./SampleRef/FileRef")
    if fref.find("./RelativePathType") is not None:
        fref.find("./RelativePathType").attrib["Value"] = "1"
    if fref.find("./RelativePath") is not None:
        fref.find("./RelativePath").attrib["Value"] = f"Samples/Imported/{sample_path.name}"
    if fref.find("./Path") is not None:
        fref.find("./Path").attrib["Value"] = str(sample_path)
    if fref.find("./OriginalFileSize") is not None:
        fref.find("./OriginalFileSize").attrib["Value"] = str(sample_path.stat().st_size)
    sref = clip.find("./SampleRef")
    if sref.find("./DefaultDuration") is not None:
        sref.find("./DefaultDuration").attrib["Value"] = str(sample_frames)
    if sref.find("./DefaultSampleRate") is not None:
        sref.find("./DefaultSampleRate").attrib["Value"] = str(sample_rate)

    if warp_markers is not None:
        base_warps = list(warp_markers)
    elif is_aux and allow_loop and needs_loop and src_start_beat == 0.0:
        base_warps = [(0.0, 0.0), (float(max_sec), float(avail_beats))]
    else:
        base_warps = [(0.0, 0.0), (float(max_sec), float(max_sec / sec_per_beat))]
    effective_warps = _densify_warp_markers(base_warps, step_beats=8.0)

    wm = clip.find("./WarpMarkers")
    if wm is not None:
        for child in list(wm):
            wm.remove(child)
        for idx, (s_val, b_val) in enumerate(effective_warps):
            ET.SubElement(wm, "WarpMarker", {"Id": str(idx), "SecTime": f"{s_val:.8f}", "BeatTime": f"{b_val:.8f}"})

    loop_end_val = unwarped_loop_end_s if not is_warped else (src_start_beat + avail_beats if needs_loop else src_end_beat)
    playback_meta = {
        "loop_start_beat": round(float(unwarped_loop_start_s if not is_warped else src_start_beat), 6),
        "loop_end_beat": round(float(loop_end_val), 6),
        "loop_on": bool(needs_loop),
        "loop_coordinate_unit": "seconds" if not is_warped else "source_pulses",
        **(
            {
                "loop_start_sec": round(float(unwarped_loop_start_s), 6),
                "loop_end_sec": round(float(unwarped_loop_end_s), 6),
            }
            if not is_warped
            else {}
        ),
        "warp_markers": [[round(float(s), 8), round(float(b), 8)] for s, b in effective_warps],
        **({"warp_mode": warp_mode} if warp_mode is not None else {}),
    }
    return clip, playback_meta


def _sanitize_template_filerefs(root, allowed_prefix: str) -> int:
    cleared = 0
    for fref in root.findall(".//FileRef"):
        p_el = fref.find("./Path")
        if p_el is not None:
            val = p_el.attrib.get("Value", "")
            if val and not val.startswith(allowed_prefix):
                p_el.attrib["Value"] = ""
                rp_el = fref.find("./RelativePath")
                if rp_el is not None:
                    rp_el.attrib["Value"] = ""
                cleared += 1
    return cleared


def _stage_media_file(
    src_path: Path,
    samples_dir: Path,
    asset: dict,
    fmt: str,
    *,
    staging_mode: str = "copy",
) -> tuple[Path, dict]:
    if fmt not in ("preserve", "wav24"):
        raise PocketError("staging_audio_format must be 'preserve' or 'wav24'")
    if staging_mode not in _VALID_STAGING_MODES:
        raise PocketError(f"staging_mode must be one of {_VALID_STAGING_MODES}")
    digest_prefix = asset["sha256"][:12]
    actual_mode = "copy"
    if fmt == "preserve":
        collected_name = f"{digest_prefix}_{src_path.name}"
        dst_sample = samples_dir / collected_name
        if not dst_sample.exists():
            if staging_mode == "hardlink":
                try:
                    os.link(src_path, dst_sample)
                    actual_mode = "hardlink"
                except OSError:
                    shutil.copy2(src_path, dst_sample)
                    actual_mode = "copy"
            else:
                shutil.copy2(src_path, dst_sample)
        else:
            actual_mode = staging_mode
        staged_sha = asset["sha256"]
        staged_subtype = asset.get("subtype")
    else:
        collected_name = f"{digest_prefix}_{src_path.stem}.wav"
        dst_sample = samples_dir / collected_name
        if not dst_sample.exists():
            pcm, sr = sf.read(str(src_path), dtype="float64", always_2d=True)
            if sr != asset["sample_rate"]:
                raise PocketError("Decoded sample rate mismatch during wav24 staging")
            sf.write(str(dst_sample), pcm, sr, subtype="PCM_24")
        staged_sha = sha256_file(dst_sample)
        staged_subtype = "PCM_24"
    return dst_sample, {
        "source_sha256": asset["sha256"],
        "staged_sha256": staged_sha,
        "staging_audio_format": fmt,
        "staging_mode": actual_mode,
        "staged_subtype": staged_subtype,
        "relative_path": f"Samples/Imported/{collected_name}",
        "frames": asset["frames"],
        "sample_rate": asset["sample_rate"],
    }


def _resolve_track_targets(tr) -> dict:
    vol_el = tr.find("./DeviceChain/Mixer/Volume/AutomationTarget")
    eq8 = tr.find("./DeviceChain/DeviceChain/Devices/Eq8")
    sg = tr.find("./DeviceChain/DeviceChain/Devices/StereoGain")
    sends = tr.findall("./DeviceChain/Mixer/Sends/TrackSendHolder")
    send_reverb = sends[0].find("./Send/AutomationTarget") if len(sends) > 0 else None
    send_delay = sends[1].find("./Send/AutomationTarget") if len(sends) > 1 else None
    return {
        "vol": vol_el.attrib["Id"] if vol_el is not None else None,
        "hp_freq": eq8.find("./Bands.0/ParameterA/Freq/AutomationTarget").attrib["Id"]
        if eq8 is not None and eq8.find("./Bands.0/ParameterA/Freq/AutomationTarget") is not None
        else None,
        "low_mid_gain": eq8.find("./Bands.1/ParameterA/Gain/AutomationTarget").attrib["Id"]
        if eq8 is not None and eq8.find("./Bands.1/ParameterA/Gain/AutomationTarget") is not None
        else None,
        "mid_gain": eq8.find("./Bands.2/ParameterA/Gain/AutomationTarget").attrib["Id"]
        if eq8 is not None and eq8.find("./Bands.2/ParameterA/Gain/AutomationTarget") is not None
        else None,
        "hi_gain": eq8.find("./Bands.3/ParameterA/Gain/AutomationTarget").attrib["Id"]
        if eq8 is not None and eq8.find("./Bands.3/ParameterA/Gain/AutomationTarget") is not None
        else None,
        "lp_freq": eq8.find("./Bands.7/ParameterA/Freq/AutomationTarget").attrib["Id"]
        if eq8 is not None and eq8.find("./Bands.7/ParameterA/Freq/AutomationTarget") is not None
        else None,
        "mute": sg.find("./Mute/AutomationTarget").attrib["Id"]
        if sg is not None and sg.find("./Mute/AutomationTarget") is not None
        else None,
        "send_reverb": send_reverb.attrib["Id"] if send_reverb is not None else None,
        "send_delay": send_delay.attrib["Id"] if send_delay is not None else None,
    }


def _validate_send_throw_spec(throws, name: str) -> list[dict] | dict | None:
    if throws is None:
        return None
    if not isinstance(throws, (dict, list)):
        raise PocketError(f"{name} must be a dict or list of throw specs")
    items = [throws] if isinstance(throws, dict) else list(throws)
    for item in items:
        if not isinstance(item, dict):
            raise PocketError(f"{name} entries must be dicts")
        if "rel_start_beat" not in item or "rel_end_beat" not in item:
            raise PocketError(f"{name} requires rel_start_beat and rel_end_beat")
        rs = item["rel_start_beat"]
        re_b = item["rel_end_beat"]
        if type(rs) not in (int, float) or type(re_b) not in (int, float):
            raise PocketError(f"{name} beat bounds must be numeric")
        if not (math.isfinite(rs) and math.isfinite(re_b)) or float(rs) < 0.0 or float(re_b) <= float(rs):
            raise PocketError(f"{name} invalid beat range: require 0 <= rel_start_beat < rel_end_beat")
        lvl = item.get("level", 0.45)
        if type(lvl) not in (int, float) or not math.isfinite(lvl) or not 0.0 <= float(lvl) <= 1.0:
            raise PocketError(f"{name} level must be in [0.0, 1.0], got {lvl!r}")
    return throws


def _validate_freq_cuts(cuts, name: str) -> list[dict]:
    if cuts is None:
        return []
    if not isinstance(cuts, list):
        raise PocketError(f"{name} must be a list of cut descriptors")
    for cut in cuts:
        if not isinstance(cut, dict):
            raise PocketError(f"{name} entries must be dicts")
        if "rel_start_beat" not in cut or "rel_end_beat" not in cut or "freq_hz" not in cut:
            raise PocketError(f"{name} requires rel_start_beat, rel_end_beat, and freq_hz")
        rs, re_b, freq = cut["rel_start_beat"], cut["rel_end_beat"], cut["freq_hz"]
        if type(rs) not in (int, float) or type(re_b) not in (int, float):
            raise PocketError(f"{name} beat bounds must be numeric")
        if not (math.isfinite(rs) and math.isfinite(re_b)) or float(rs) < 0.0 or float(re_b) <= float(rs):
            raise PocketError(f"{name} invalid beat range")
        if type(freq) not in (int, float) or not math.isfinite(freq) or not 0.0 < float(freq) <= 22000.0:
            raise PocketError(f"{name} freq_hz must be positive and <= 22000 Hz (below Nyquist), got {freq!r}")
    return list(cuts)


def _validate_mid_gain_spec(mid_spec, name: str):
    if mid_spec is None:
        return None
    if isinstance(mid_spec, (int, float)) and not isinstance(mid_spec, bool):
        if not math.isfinite(mid_spec) or not -48.0 <= float(mid_spec) <= 24.0:
            raise PocketError(f"{name} gain_db out of range [-48, 24]")
        return mid_spec
    if not isinstance(mid_spec, (dict, list)):
        raise PocketError(f"{name} must be a number, dict, or list")
    items = [mid_spec] if isinstance(mid_spec, dict) else list(mid_spec)
    for item in items:
        if not isinstance(item, dict):
            raise PocketError(f"{name} entries must be dicts")
        rs, re_b, gdb = item.get("rel_start_beat"), item.get("rel_end_beat"), item.get("gain_db")
        if type(rs) not in (int, float) or type(re_b) not in (int, float) or type(gdb) not in (int, float):
            raise PocketError(f"{name} fields must be numeric")
        if not (math.isfinite(rs) and math.isfinite(re_b) and math.isfinite(gdb)):
            raise PocketError(f"{name} fields must be finite")
        if float(rs) < 0.0 or float(re_b) <= float(rs):
            raise PocketError(f"{name} invalid beat range")
        if not -48.0 <= float(gdb) <= 24.0:
            raise PocketError(f"{name} gain_db out of range [-48, 24]")
    return mid_spec


def _validate_duck_main_mids_db(val) -> float | None:
    if val is None:
        return None
    if type(val) not in (int, float) or not math.isfinite(val) or not -36.0 <= float(val) <= 0.0:
        raise PocketError(f"duck_main_mids_db must be a finite gain in [-36.0, 0.0] dB, got {val!r}")
    return float(val)


def _validate_bass_mono_hz(val) -> float | None:
    if val is None:
        return None
    if type(val) not in (int, float) or not math.isfinite(val) or not 0.0 < float(val) <= 22000.0:
        raise PocketError(f"bass_mono_hz must be a positive frequency in (0, 22000] Hz, got {val!r}")
    return float(val)


def _append_send_throws(pts: list[tuple[float, float]], base_beat: float, throws) -> None:
    if not throws:
        return
    items = [throws] if isinstance(throws, dict) else list(throws)
    for item in items:
        t0 = base_beat + float(item["rel_start_beat"])
        t1 = base_beat + float(item["rel_end_beat"])
        lvl = float(item.get("level", 0.45))
        pts.extend([(max(0.0, t0 - 0.125), 0.0), (t0, lvl), (t1, lvl), (t1 + 0.5, 0.0)])


def _append_mid_carves(pts: list[tuple[float, float]], base_beat: float, end_beat: float, mid_spec) -> None:
    if mid_spec is None:
        return
    if isinstance(mid_spec, (int, float)):
        g = float(mid_spec)
        pts.extend([(max(0.0, base_beat - 0.125), 0.0), (base_beat, g), (end_beat, g), (end_beat + 0.125, 0.0)])
        return
    items = [mid_spec] if isinstance(mid_spec, dict) else list(mid_spec)
    for item in items:
        c0 = base_beat + float(item["rel_start_beat"])
        c1 = base_beat + float(item["rel_end_beat"])
        g = float(item["gain_db"])
        pts.extend([(max(0.0, c0 - 0.125), 0.0), (c0, g), (c1, g), (c1 + 0.125, 0.0)])


def _set_manual_xml(parent, tag_name: str, value: str) -> bool:
    el = parent.find(f"./{tag_name}/Manual")
    if el is None:
        el = parent.find(f"./{tag_name}")
    if el is not None and "Value" in el.attrib:
        el.attrib["Value"] = value
        return True
    return False


def _configure_bass_mono_and_returns(
    root,
    lane_map: dict,
    bass_mono_hz: float | None,
    return_fx: dict | None,
) -> None:
    if bass_mono_hz is not None:
        for tr in lane_map.values():
            sg = tr.find("./DeviceChain/DeviceChain/Devices/StereoGain")
            if sg is not None:
                _set_manual_xml(sg, "BassMono", "true")
                _set_manual_xml(sg, "BassMonoFrequency", f"{float(bass_mono_hz):.4g}")
    if return_fx is not None:
        if not isinstance(return_fx, dict):
            raise PocketError("return_fx must be a dict")
        returns = root.findall(".//Tracks/ReturnTrack")
        if not returns:
            raise PocketError("return_fx requested but template ALS is missing ReturnTrack elements")
        if "reverb" in return_fx and return_fx["reverb"] is not None:
            rev_cfg = return_fx["reverb"]
            if not isinstance(rev_cfg, dict):
                raise PocketError("return_fx['reverb'] must be a dict")
            rev_el = None
            for rt in returns:
                cand = rt.find("./DeviceChain/DeviceChain/Devices/Reverb")
                if cand is not None:
                    rev_el = cand
                    break
            if rev_el is None:
                raise PocketError("return_fx['reverb'] requested but template ALS is missing Reverb device")
            rev_map = {
                "decay_ms": "DecayTime",
                "pre_delay_ms": "PreDelay",
                "mix_direct": "MixDirect",
                "mix_diffuse": "MixDiffuse",
            }
            for k, v in rev_cfg.items():
                tag = rev_map.get(k)
                if tag is None:
                    raise PocketError(f"Unsupported return_fx reverb parameter {k!r}")
                if type(v) not in (int, float) or not math.isfinite(v):
                    raise PocketError(f"return_fx reverb {k} must be finite")
                _set_manual_xml(rev_el, tag, f"{float(v):.6g}")
        if "delay" in return_fx and return_fx["delay"] is not None:
            dly_cfg = return_fx["delay"]
            if not isinstance(dly_cfg, dict):
                raise PocketError("return_fx['delay'] must be a dict")
            dly_el = None
            for rt in returns:
                cand = rt.find("./DeviceChain/DeviceChain/Devices/Delay")
                if cand is not None:
                    dly_el = cand
                    break
            if dly_el is None:
                raise PocketError("return_fx['delay'] requested but template ALS is missing Delay device")
            for k, v in dly_cfg.items():
                if k == "ping_pong":
                    _set_manual_xml(dly_el, "DelayLine_PingPong", "true" if bool(v) else "false")
                elif k in ("feedback", "dry_wet"):
                    if type(v) not in (int, float) or not math.isfinite(v) or not 0.0 <= float(v) <= 1.0:
                        raise PocketError(f"return_fx delay {k} must be in [0.0, 1.0]")
                    tag = "Feedback" if k == "feedback" else "DryWet"
                    _set_manual_xml(dly_el, tag, f"{float(v):.6g}")
                else:
                    raise PocketError(f"Unsupported return_fx delay parameter {k!r}")


def _tempo_at_beat(beat: float, default_bpm: float, curve: list | None) -> float:
    if not curve:
        return float(default_bpm)
    pts = sorted(((float(p[0]), float(p[1])) for p in curve), key=lambda x: x[0])
    if beat <= pts[0][0]:
        return pts[0][1]
    for i in range(len(pts) - 1):
        b0, t0 = pts[i]
        b1, t1 = pts[i + 1]
        if b0 <= beat <= b1:
            if abs(b1 - b0) < 1e-9:
                return t1
            frac = (beat - b0) / (b1 - b0)
            return t0 + frac * (t1 - t0)
    return pts[-1][1]


def _seg_seconds_local(b0: float, bpm0: float, b1: float, bpm1: float, b_end: float) -> float:
    if b_end <= b0:
        return 0.0
    span = b1 - b0
    if span <= 1e-9 or abs(bpm1 - bpm0) < 1e-6:
        return (b_end - b0) * (60.0 / max(bpm0, 1.0))
    frac = (b_end - b0) / span
    bpm_end = bpm0 + (bpm1 - bpm0) * frac
    slope = (bpm1 - bpm0) / span
    return 60.0 * math.log(max(bpm_end, 1.0) / max(bpm0, 1.0)) / slope


def _beat_to_sec_local(beat: float, base_bpm: float, tempo_curve: list | None) -> float:
    if beat <= 0.0:
        return 0.0
    if not tempo_curve:
        return beat * (60.0 / base_bpm)
    pts = sorted((float(b), float(bpm)) for b, bpm in tempo_curve)
    if pts[0][0] > 0.0:
        pts.insert(0, (0.0, base_bpm))
    total_sec = 0.0
    prev_b, prev_bpm = pts[0]
    for cur_b, cur_bpm in pts[1:]:
        if cur_b >= beat:
            return total_sec + _seg_seconds_local(prev_b, prev_bpm, cur_b, cur_bpm, beat)
        total_sec += _seg_seconds_local(prev_b, prev_bpm, cur_b, cur_bpm, cur_b)
        prev_b, prev_bpm = cur_b, cur_bpm
    if beat > prev_b:
        total_sec += (beat - prev_b) * (60.0 / max(prev_bpm, 1.0))
    return total_sec


def _validate_tempo_curve_rules(
    slots: list[dict],
    slot_starts: list[tuple[float, float]],
    tempo_bpm: float,
    tempo_curve: list[tuple[float, float]] | None,
    metric_mod_indices: set[int],
    coupled_ramp_indices: set[int] | None = None,
) -> None:
    if not tempo_curve or len(tempo_curve) < 2:
        return
    coupled_set = set(coupled_ramp_indices or ())
    # 1. Check no abrupt step tempo jump occurs outside declared metric_mod_indices or gap_before_beats > 0.
    for k in range(len(tempo_curve) - 1):
        b0, t0 = tempo_curve[k]
        b1, t1 = tempo_curve[k + 1]
        if (b1 - b0) <= 0.25 and abs(t1 - t0) >= 2.0:
            matches_mod = any(
                (
                    i in metric_mod_indices
                    and (
                        abs(b1 - slot_starts[i][0]) <= 0.5
                        or abs(b1 - slot_starts[i - 1][1]) <= 0.5
                        or (slot_starts[i][0] - 0.5 <= b1 <= slot_starts[i - 1][1] + 0.5)
                    )
                )
                or (
                    float(slots[i].get("gap_before_beats", 0.0) or 0.0) > 0.0
                    and (slot_starts[i - 1][1] - 0.5 <= b1 <= slot_starts[i][0] + 0.5)
                )
                for i in range(1, len(slots))
            )
            if not matches_mod:
                raise PocketError(
                    f"Step tempo jump ({t0:.2f} -> {t1:.2f} BPM at beat {b1:.2f}) refused outside "
                    f"declared metric_mod_indices or gap_before_beats"
                )
    # 2. IMP-11 / IMP-30: Enforce constant-tempo plateau (0.00 BPM drift) across active overlaps,
    #    except at explicitly declared metric_mod_indices or coupled_ramp_indices (where both tracks
    #    enter locked at Track A's BPM and smoothly accelerate/decelerate together mid-transition).
    for i in range(1, len(slots)):
        if i in metric_mod_indices or i in coupled_set:
            continue
        mode = slots[i].get("transition_mode", "sculpt")
        ov = float(slots[i].get("overlap_from_prev", 0.0))
        if mode in ("hardcut", "stark", "chapter_breath") or ov <= 0.0:
            continue
        ov_start = slot_starts[i][0]
        ov_end = min(slot_starts[i - 1][1], ov_start + ov)
        if ov_end <= ov_start + 0.5:
            continue
        sample_beats = [ov_start + (ov_end - ov_start) * (m / 8.0) for m in range(9)]
        for kb, _ in tempo_curve:
            if ov_start <= kb <= ov_end:
                sample_beats.append(kb)
        bpms = [_tempo_at_beat(b, tempo_bpm, tempo_curve) for b in sample_beats]
        drift = max(bpms) - min(bpms)
        if drift > 0.15:
            raise PocketError(
                f"IMP-11/IMP-30 overlap tempo plateau violation on slot {i + 1}: "
                f"tempo_curve drifts by {drift:.3f} BPM inside overlap [{ov_start:.2f}, {ov_end:.2f}]"
            )


def build_continuous_tempo_curve(
    slots: list[dict],
    metric_mod_indices: list[int] | set[int] | None = None,
    *,
    tempo_terraces: list[dict] | None = None,
    slot_starts: list[tuple[float, float]] | None = None,
    total_beats: float | None = None,
    play_bpms: list[float] | None = None,
    settle_beats_before_overlap: float = 0.0,
    coupled_ramp_indices: list[int] | set[int] | None = None,
) -> list[list[float]]:
    """Build a continuous, lurch-free tempo curve with constant-BPM overlap plateaus & tempo terraces (IMP-11, IMP-30).

    - Finishes any smooth solo tempo glide BEFORE `st_next` (optionally settling at `play_bpms[i+1]` for
      `settle_beats_before_overlap` or per-slot `tempo_settle_beats` beats prior to Track B's entry so
      the outgoing track locks into the new tempo pocket well ahead of the transition).
    - Supports `coupled_ramp_indices` where both tracks enter locked at `play_bpms[i]` and smoothly ramp
      together to `play_bpms[i+1]` across the overlap window.
    - Supports multi-track tempo terraces / groove plateaus where consecutive tracks share a steady BPM.
    - Step tempo changes are allowed ONLY at declared `metric_mod_indices`.
    """
    if not isinstance(slots, list) or not slots:
        raise PocketError("build_continuous_tempo_curve requires a nonempty list of slots")
    if float(settle_beats_before_overlap) < 0.0:
        raise PocketError("settle_beats_before_overlap must be >= 0.0")
    n = len(slots)
    mod_set = {int(x) for x in (metric_mod_indices or ())}
    coupled_set = {int(x) for x in (coupled_ramp_indices or ())} - mod_set

    resolved_starts: list[tuple[float, float]] = []
    if slot_starts is not None:
        resolved_starts = [(float(s[0]), float(s[1])) for s in slot_starts]
    else:
        cur = 0.0
        for i, sl in enumerate(slots):
            ov_in = 0.0 if i == 0 else float(sl.get("overlap_in", sl.get("overlap_from_prev", 0.0)))
            if "arr_start" in sl or "arr_start_beat" in sl:
                st = float(sl.get("arr_start", sl.get("arr_start_beat", 0.0)))
            else:
                st = 0.0 if i == 0 else max(0.0, cur - ov_in)
            if "arr_end" in sl or "arr_end_beat" in sl:
                en = float(sl.get("arr_end", sl.get("arr_end_beat", st)))
            else:
                en = st + float(sl.get("duration_beats", 32.0))
            resolved_starts.append((st, en))
            cur = max(cur, en)

    resolved_total = float(total_beats) if total_beats is not None else max(e for _, e in resolved_starts)
    resolved_bpms: list[float] = (
        [float(b) for b in play_bpms]
        if play_bpms is not None
        else [float(sl.get("play_bpm", sl.get("native_bpm", 124.0))) for sl in slots]
    )
    if tempo_terraces:
        for terr in tempo_terraces:
            t_bpm = float(terr["bpm"])
            s_lo = int(terr.get("start_slot", 0))
            s_hi = int(terr.get("end_slot", s_lo))
            for k in range(max(0, s_lo), min(n, s_hi + 1)):
                resolved_bpms[k] = t_bpm

    pts: list[list[float]] = []

    def _add_pt(b: float, t: float) -> None:
        b = round(max(0.0, min(resolved_total, b)), 4)
        t = round(float(t), 4)
        if not pts or b > pts[-1][0] + 1e-4:
            pts.append([b, t])
        elif abs(b - pts[-1][0]) <= 1e-4:
            pts[-1][1] = t

    _add_pt(0.0, resolved_bpms[0])
    for i in range(n):
        st_i, en_i = resolved_starts[i]
        ov_in = 0.0 if i == 0 else float(slots[i].get("overlap_in", slots[i].get("overlap_from_prev", 0.0)))

        # Incoming overlap: rock-solid plateau at resolved_bpms[i] unless declared as a coupled ramp
        if i > 0:
            if i in coupled_set and ov_in > 0.0:
                _add_pt(st_i, resolved_bpms[i - 1])
                _add_pt(min(en_i, st_i + ov_in), resolved_bpms[i])
            else:
                _add_pt(st_i, resolved_bpms[i])
                if ov_in > 0.0:
                    _add_pt(min(en_i, st_i + ov_in), resolved_bpms[i])

        # Solo plateau anchor & smooth glide finishing BEFORE st_{i+1} (with optional early settle plateau)
        if i < n - 1:
            st_next = resolved_starts[i + 1][0]
            solo_start = min(st_next, st_i + ov_in)
            if (i + 1) in mod_set:
                _add_pt(max(solo_start, st_next - 0.02), resolved_bpms[i])
            elif (i + 1) in coupled_set:
                # Hold Track A's BPM all the way into st_next so both decks enter locked together and ramp mid-overlap
                _add_pt(st_next, resolved_bpms[i])
            elif abs(resolved_bpms[i + 1] - resolved_bpms[i]) <= 1e-6:
                # Tempo terrace / groove plateau: hold exact steady BPM
                _add_pt(st_next, resolved_bpms[i])
            else:
                solo_span = max(0.0, st_next - solo_start)
                req_settle = float(slots[i].get("tempo_settle_beats", settle_beats_before_overlap))
                eff_settle = min(max(0.0, req_settle), max(0.0, solo_span - 16.0)) if solo_span > 24.0 else 0.0
                glide_end = st_next - eff_settle
                glide_window = max(0.0, glide_end - solo_start)
                if glide_window > 8.0:
                    hold_until = solo_start + 0.35 * glide_window
                    _add_pt(hold_until, resolved_bpms[i])
                else:
                    _add_pt(solo_start, resolved_bpms[i])
                _add_pt(glide_end, resolved_bpms[i + 1])
                if eff_settle > 1e-4:
                    _add_pt(st_next, resolved_bpms[i + 1])

    _add_pt(resolved_total, resolved_bpms[-1])
    return pts


def _onset_env_span(wav_path: str, start_s: float, dur_s: float, target_sr: int = 16000, hop: int = 160) -> np.ndarray:
    info = sf.info(wav_path)
    sr = info.samplerate
    s0 = max(0, round(max(0.0, start_s) * sr))
    n = max(1, round(max(0.1, dur_s) * sr))
    s1 = min(info.frames, s0 + n)
    if s1 <= s0 + 64 or sr < 4000:
        return np.zeros(16, dtype=np.float64)
    y, _ = sf.read(wav_path, start=s0, stop=s1, always_2d=True, dtype="float64")
    mono = np.mean(y, axis=1)
    mono = sosfilt(butter(2, [60.0, min(2800.0, sr * 0.45)], btype="bandpass", fs=sr, output="sos"), mono)
    hop_sr = max(1, round(sr * (hop / target_sr)))
    nb = len(mono) // hop_sr
    if nb < 8:
        return np.zeros(16, dtype=np.float64)
    rms = np.sqrt(np.mean(mono[: nb * hop_sr].reshape(nb, hop_sr) ** 2, axis=1) + 1e-12)
    odf = np.maximum(0.0, np.diff(rms, prepend=rms[0]))
    norm = float(np.sqrt(np.sum(odf**2)) + 1e-12)
    return odf / norm


def _source_sec_at_clip_beat(slot: dict, rel_beat: float, default_bpm: float = 124.0) -> float:
    wm = slot.get("warp_markers") or []
    if len(wm) >= 2:
        src_beat = float(slot.get("loop_start_beat", 0.0)) + rel_beat
        return _beat_to_sec_on_markers(src_beat, wm)
    src0 = float(slot.get("source_start_sec", 0.0))
    bpm = float(slot.get("native_bpm", default_bpm))
    return max(0.0, src0 + rel_beat * (60.0 / max(bpm, 1.0)))


def _measure_overlap_lag(
    pa: str,
    pb: str,
    prev_slot: dict,
    cur_slot: dict,
    arr_st: float,
    prev_st: float,
    seg_off: float,
    win_b: float,
    tempo_bpm: float,
    tc: list | None,
    *,
    max_search_ms_override: float | None = None,
) -> tuple[float, float, float]:
    """Return `(best_lag_ms, gain_over_zero, zero_corr)` for overlap sub-window `[seg_off, seg_off + win_b]`."""
    dur_s = _beat_to_sec_local(arr_st + seg_off + win_b, tempo_bpm, tc) - _beat_to_sec_local(
        arr_st + seg_off, tempo_bpm, tc
    )
    sa = _source_sec_at_clip_beat(prev_slot, (arr_st - prev_st) + seg_off, tempo_bpm)
    da = _source_sec_at_clip_beat(prev_slot, (arr_st - prev_st) + seg_off + win_b, tempo_bpm) - sa
    sb = _source_sec_at_clip_beat(cur_slot, seg_off, tempo_bpm)
    db = _source_sec_at_clip_beat(cur_slot, seg_off + win_b, tempo_bpm) - sb
    ea = _onset_env_span(pa, sa, max(0.5, da))
    eb = _onset_env_span(pb, sb, max(0.5, db))
    grid_n = max(32, round(max(0.5, dur_s) * 100.0))
    ea = np.interp(np.linspace(0.0, 1.0, grid_n), np.linspace(0.0, 1.0, len(ea)), ea)
    eb = np.interp(np.linspace(0.0, 1.0, grid_n), np.linspace(0.0, 1.0, len(eb)), eb)
    ea /= float(np.sqrt(np.sum(ea**2)) + 1e-12)
    eb /= float(np.sqrt(np.sum(eb**2)) + 1e-12)
    z = float(np.dot(ea, eb))
    local_bpm = (win_b / max(0.1, dur_s)) * 60.0 if dur_s > 0.05 else float(tempo_bpm)
    beat_ms = 60000.0 / max(40.0, min(260.0, local_bpm))
    # Keep lag search strictly below one 16th-note (0.25 * beat_ms) so high-BPM breakbeats/jungle
    # never falsely alias onto syncopated 16th-note or dotted-16th ghost hits.
    if max_search_ms_override is not None:
        max_search_ms = max(20.0, float(max_search_ms_override))
    else:
        max_search_ms = max(40.0, min(85.0, 0.21 * beat_ms))
    max_sh = min(max(1, round(max_search_ms / 10.0)), grid_n // 4)
    bc, bl = z, 0.0
    for sh in range(-max_sh, max_sh + 1):
        c = z if sh == 0 else (float(np.dot(ea[sh:], eb[:-sh])) if sh > 0 else float(np.dot(ea[:sh], eb[-sh:])))
        if c > bc:
            bc, bl = c, sh * 10.0
    return bl, bc - z, z


def _max_beat_from_warps(wms: list[tuple[float, float]] | list[list[float]], max_s: float) -> float:
    return _sec_to_beat_on_markers(max_s, [(float(w[0]), float(w[1])) for w in wms])


def _apply_affine_overlap_shift(
    wms: list[list[float]],
    ls_b: float,
    dur_b: float,
    ov: float,
    dt1: float,
    dt2: float,
    max_s: float,
) -> list[list[float]] | None:
    """Apply an affine phase/slope warp shift across `[ls_b, ls_b + ov]`.

    - Smoothly tapers `dt` back to `0.0` across the solo body after `b_end` (`[b_end, b_recover]`) so
      exact-length clips (e.g. studio dubplates whose final warp marker sits at `duration`) never
      overflow `max_s`, and so Track B's outro remains untouched for transition `i+1`.
    - When `ls_b == 0.0` and a bounded negative shift (`-0.20 <= dt_a < 0`) would push `s[0] < 0`,
      keeps `b = 0.0` anchored at `s = 0.0` and ramps cleanly into `dt(b)` by `b_lead = min(1.0, 0.25 * ov)`.
    """
    if len(wms) < 2:
        return None
    b_start = ls_b
    b_end = ls_b + ov
    slope = (dt2 - dt1) / max(1.0, 0.5 * ov)
    dt_a = dt1 - slope * (0.25 * ov)
    dt_b = dt2 + slope * (0.25 * ov)
    last_b = float(wms[-1][1])
    use_recovery = (last_b - b_end) >= 8.0
    b_recover = min(last_b, b_end + max(32.0, 0.5 * (last_b - b_end))) if use_recovery else b_end

    # Ensure dense anchor points exist around boundary clamps/tapers.
    work_wms: list[tuple[float, float]] = [(float(w[0]), float(w[1])) for w in wms]
    need_lead_clamp = (
        float(work_wms[0][1]) <= ls_b + 1e-6
        and (float(work_wms[0][0]) + dt_a) < 0.0
        and abs(dt_a) <= 0.20
    )
    extra_beats: list[float] = []
    if need_lead_clamp:
        b_lead = b_start + min(1.0, max(0.25, 0.25 * ov))
        extra_beats.append(b_lead)
    if use_recovery and b_end < last_b - 1e-4:
        extra_beats.append(b_end)
        if b_recover < last_b - 1e-4:
            extra_beats.append(b_recover)
    if extra_beats:
        orig_wms = list(work_wms)
        existing_b = [b for _, b in orig_wms]
        min_b, terminal_b = existing_b[0], existing_b[-1]
        for eb in extra_beats:
            if min_b < eb < terminal_b and not any(abs(b - eb) <= 1e-4 for b in existing_b):
                es = _beat_to_sec_on_markers(eb, orig_wms)
                work_wms.append((es, eb))
                existing_b.append(eb)
        work_wms.sort(key=lambda x: x[1])

    b_lead = b_start + min(1.0, max(0.25, 0.25 * ov))
    cand = []
    last_idx = len(work_wms) - 1
    for k, (s_val, b_val) in enumerate(work_wms):
        if b_val <= b_start:
            dt = dt_a
        elif b_val <= b_end:
            dt = dt_a + (b_val - b_start) * slope
        elif use_recovery and b_val < b_recover:
            frac = (b_val - b_end) / max(1e-6, b_recover - b_end)
            dt = dt_b * (1.0 - frac)
        elif use_recovery:
            dt = 0.0
        else:
            dt = dt_b
        ns = round(float(s_val) + dt, 8)
        if b_val == work_wms[0][1] and ns < 0.0 and b_val <= ls_b + 1e-6:
            if need_lead_clamp:
                ns = 0.0
            else:
                return None
        elif need_lead_clamp and b_start < b_val < b_lead and ns <= 0.0:
            ns = round(max(1e-4, float(s_val) * 0.5), 8)
        if k == last_idx and ns >= max_s and float(s_val) <= max_s + 0.02 and dt <= 0.005:
            ns = round(max_s - 1e-4, 8)
        if 0.0 <= ns < max_s:
            cand.append([ns, float(b_val)])
    if (
        len(cand) < 2
        or math.ceil(cand[0][1] - 1e-6) > ls_b
        or _max_beat_from_warps(cand, max_s) < (ls_b + dur_b - 0.05)
        or not all(cand[k][0] < cand[k + 1][0] and cand[k][1] < cand[k + 1][1] for k in range(len(cand) - 1))
    ):
        return None
    return cand


def _apply_trailing_overlap_shift_track_a(
    prev_wms: list[list[float]],
    prev_ls: float,
    prev_dur_b: float,
    prev_ov_start_b: float,
    ov: float,
    dt1: float,
    dt2: float,
    max_s: float,
) -> list[list[float]] | None:
    """Shift Track A's trailing overlap `[prev_ov_start_b, prev_ov_start_b + ov]` safely even on exact-length files."""
    if len(prev_wms) < 2:
        return None
    slope = (dt2 - dt1) / max(1.0, 0.5 * ov)
    dt_a = dt1 - slope * (0.25 * ov)
    dt_b = dt2 + slope * (0.25 * ov)
    ov_end_b = prev_ov_start_b + ov
    work_wms: list[tuple[float, float]] = [(float(w[0]), float(w[1])) for w in prev_wms]
    need_tail_clamp = (float(work_wms[-1][0]) + dt_b) >= max_s and abs(dt_b) <= 0.20
    if need_tail_clamp:
        b_pen = ov_end_b - min(1.0, max(0.25, 0.25 * ov))
        existing_b = [b for _, b in work_wms]
        if existing_b[0] < b_pen < existing_b[-1] and not any(abs(b - b_pen) <= 1e-4 for b in existing_b):
            work_wms.append((_beat_to_sec_on_markers(b_pen, work_wms), b_pen))
            work_wms.sort(key=lambda x: x[1])

    cand_a: list[list[float]] = []
    last_idx = len(work_wms) - 1
    for k, (s_val, b_val) in enumerate(work_wms):
        if b_val < prev_ov_start_b - 4.0:
            dt = 0.0
        elif b_val < prev_ov_start_b:
            dt = dt_a * ((b_val - (prev_ov_start_b - 4.0)) / 4.0)
        elif b_val <= ov_end_b:
            dt = dt_a + (b_val - prev_ov_start_b) * slope
        else:
            dt = dt_b
        ns = round(float(s_val) + dt, 8)
        if need_tail_clamp and k == last_idx and ns >= max_s:
            ns = round(max_s - 0.001, 8)
        if 0.0 <= ns < max_s:
            cand_a.append([ns, float(b_val)])
    if (
        len(cand_a) >= 2
        and math.ceil(cand_a[0][1] - 1e-6) <= prev_ls
        and _max_beat_from_warps(cand_a, max_s) >= (prev_ls + prev_dur_b - 0.05)
        and all(
            cand_a[k][0] < cand_a[k + 1][0] and cand_a[k][1] < cand_a[k + 1][1]
            for k in range(len(cand_a) - 1)
        )
    ):
        return cand_a
    return None


def lock_slot_studio_grid(slot: dict, *, true_bpm: float | None = None) -> dict:
    """Anchor a studio-clocked slot to its exact Bar-1 kick/snare transient with constant-BPM warp markers.

    Leaves slots explicitly marked ``free_time_unwarped=True`` or ``pre_locked_dubplate=True`` unchanged.
    """
    if not isinstance(slot, dict):
        raise PocketError("lock_slot_studio_grid requires a slot dict")
    s = copy.deepcopy(slot)
    if s.get("free_time_unwarped") or s.get("pre_locked_dubplate"):
        return s

    wav_path = str(Path(_text(s.get("source_path"), "source_path")).expanduser().resolve())
    if not Path(wav_path).is_file():
        raise PocketError(f"lock_slot_studio_grid source_path not found: {wav_path}")
    inf = sf.info(wav_path)
    sr = int(inf.samplerate)
    dur_s = float(inf.duration)
    nbpm = float(true_bpm if true_bpm is not None else s.get("native_bpm", 124.0))
    if not (20.0 <= nbpm <= 400.0):
        raise PocketError(f"lock_slot_studio_grid native_bpm must be in [20, 400], got {nbpm}")
    s["native_bpm"] = round(nbpm, 4)
    spb = 60.0 / nbpm
    bar_s = 4.0 * spb

    st_s = max(0.0, float(s.get("source_start_sec", 0.0)))
    dur_b = float(s.get("duration_beats", 32.0))

    r0 = max(0.0, st_s - 4.0)
    r1 = min(dur_s, st_s + min(220.0, dur_b * spb + 4.0))
    f0 = round(r0 * sr)
    f1 = round(r1 * sr)
    if f1 - f0 < max(sr * 4, 2048):
        return s

    x, _ = sf.read(wav_path, start=f0, stop=f1, dtype="float64", always_2d=True)
    m = np.mean(x, axis=1)
    hop = max(1, round(0.004 * sr))
    dt_f = hop / float(sr)
    hi_top = min(4800.0, sr * 0.45)
    lo = sosfiltfilt(butter(3, [45.0, min(210.0, sr * 0.4)], btype="bandpass", fs=sr, output="sos"), m)
    hi = sosfiltfilt(butter(3, [min(900.0, hi_top * 0.5), hi_top], btype="bandpass", fs=sr, output="sos"), m)
    nf = len(lo) // hop
    if nf < 32:
        return s
    e_lo = np.sqrt(np.mean(lo[: nf * hop].reshape(nf, hop) ** 2, axis=1) + 1e-12)
    e_hi = np.sqrt(np.mean(hi[: nf * hop].reshape(nf, hop) ** 2, axis=1) + 1e-12)
    f_lo = np.maximum(0.0, np.diff(e_lo, prepend=e_lo[0]))
    f_hi = np.maximum(0.0, np.diff(e_hi, prepend=e_hi[0]))
    f_lo /= float(np.std(f_lo)) + 1e-9
    f_hi /= float(np.std(f_hi)) + 1e-9

    t_ax = r0 + np.arange(nf, dtype=np.float64) * dt_f
    n_bins_b = 80
    b_phase = ((t_ax % spb) / spb * n_bins_b).astype(int) % n_bins_b
    hist_lo = np.bincount(b_phase, weights=f_lo, minlength=n_bins_b)
    hist_all = np.bincount(b_phase, weights=f_lo + 0.55 * f_hi, minlength=n_bins_b)
    kern = np.array([0.25, 0.5, 0.25], dtype=np.float64)
    comb = np.convolve(np.pad(hist_lo + 0.6 * hist_all, 1, mode="wrap"), kern, mode="valid")
    beat_phi = (int(np.argmax(comb)) / float(n_bins_b)) * spb

    k_lo = math.ceil((r0 + 0.2 - beat_phi) / spb)
    k_hi = math.floor((r1 - 0.2 - beat_phi) / spb)
    bts = beat_phi + np.arange(k_lo, k_hi, dtype=np.float64) * spb
    if len(bts) >= 8:
        best_df, best_sc = 0.0, -1e9
        for df in np.arange(-0.016, 0.0165, 0.002):
            idxs = np.clip(np.round((bts + df - r0) / dt_f).astype(int), 0, nf - 1)
            sc = float(np.mean(f_lo[idxs] + 0.4 * f_hi[idxs]))
            if sc > best_sc:
                best_sc, best_df = sc, float(df)
        beat_phi = (beat_phi + best_df) % spb

    bar_scores: list[float] = []
    for offset in range(4):
        cand_bar0 = beat_phi + offset * spb
        n_bars = math.floor((r1 - 0.5 - cand_bar0) / bar_s)
        lo_bar = max(0, math.ceil((r0 + 0.2 - cand_bar0) / bar_s))
        if n_bars - lo_bar < 2:
            bar_scores.append(-1e9)
            continue
        b_starts = cand_bar0 + np.arange(lo_bar, n_bars, dtype=np.float64) * bar_s

        def _at(b_off: float, arr: np.ndarray, _starts: np.ndarray = b_starts) -> float:
            idxs = np.clip(np.round((_starts + b_off * spb - r0) / dt_f).astype(int), 0, nf - 1)
            return float(np.mean(arr[idxs]))

        sc_bar = (
            1.4 * _at(0.0, f_lo)
            + 0.5 * _at(2.0, f_lo)
            + 0.65 * (_at(1.0, f_hi) + _at(3.0, f_hi))
            - 0.35 * (_at(1.0, f_lo) + _at(3.0, f_lo))
        )
        bar_scores.append(sc_bar)
    best_off = int(np.argmax(bar_scores)) if max(bar_scores) > -1e8 else 0
    bar1_phi = (beat_phi + best_off * spb) % bar_s

    n_bar_idx = max(0, round((st_s - bar1_phi) / bar_s))
    snapped_st = bar1_phi + n_bar_idx * bar_s
    req_dur_s = dur_b * spb
    while snapped_st >= bar_s and (dur_s - snapped_st) < (req_dur_s + 0.1):
        snapped_st -= bar_s

    t_zero = beat_phi if beat_phi >= 0.002 else 0.0
    if (dur_s - st_s) >= (req_dur_s - 0.02) and (dur_s - t_zero) < req_dur_s:
        t_zero = max(0.0, min(t_zero, dur_s - req_dur_s))
    start_beat_idx = max(0, round((snapped_st - t_zero) / spb))
    while start_beat_idx > 0 and (dur_s - (t_zero + start_beat_idx * spb)) < req_dur_s:
        start_beat_idx -= 1
    snapped_st = t_zero + start_beat_idx * spb
    max_beats = max(4, math.floor((dur_s - t_zero - 0.01) / spb))
    wms = [[round(t_zero + b * spb, 8), float(b)] for b in range(0, max_beats + 1, 4)]
    if wms[-1][0] < dur_s - 0.02:
        wms.append([round(dur_s - 0.005, 8), round((dur_s - 0.005 - t_zero) / spb, 6)])

    s["source_start_sec"] = round(snapped_st, 6)
    s["loop_start_beat"] = float(start_beat_idx)
    s["warp_markers"] = wms
    s["studio_grid_locked"] = True
    return s


def _shift_warp_markers_uniform(
    wms: list[list[float]],
    dt_sec: float,
    max_s: float,
    ls_b: float,
    dur_b: float,
) -> list[list[float]] | None:
    """Uniformly shift warp markers by dt_sec while safely clamping 0.0s starts and exact-length ends."""
    if len(wms) < 2:
        return None
    work: list[tuple[float, float]] = [(float(w[0]), float(w[1])) for w in wms]
    if work[0][0] + dt_sec < 0.0 and len(work) >= 2:
        b_lead = work[0][1] + 1.0
        if b_lead < work[1][1] - 1e-3:
            s_lead = _beat_to_sec_on_markers(b_lead, work)
            work.insert(1, (s_lead, b_lead))
    if work[-1][0] + dt_sec >= max_s - 0.002 and len(work) >= 2:
        b_tail = work[-1][1] - 1.0
        if b_tail > work[-2][1] + 1e-3:
            s_tail = _beat_to_sec_on_markers(b_tail, work)
            work.insert(-1, (s_tail, b_tail))

    shifted: list[list[float]] = []
    last_idx = len(work) - 1
    for k, (s_val, b_val) in enumerate(work):
        ns = round(s_val + dt_sec, 8)
        if k == 0 and ns < 0.0:
            ns = 0.0
        elif k == last_idx and ns >= max_s - 0.002:
            ns = round(max_s - 0.002, 8)
        if 0.0 <= ns < max_s - 0.001:
            shifted.append([ns, b_val])
    if (
        len(shifted) < 2
        or math.ceil(shifted[0][1] - 1e-6) > ls_b
        or _max_beat_from_warps(shifted, max_s) < (ls_b + dur_b - 0.05)
        or not all(
            shifted[k][0] < shifted[k + 1][0] and shifted[k][1] < shifted[k + 1][1]
            for k in range(len(shifted) - 1)
        )
    ):
        return None
    return shifted


def solve_all_overlap_phases(
    slots: list[dict],
    *,
    tempo_bpm: float = 124.0,
    tempo_curve: list | None = None,
    max_lag_ms: float = 15.0,
    step_beats: float = 4.0,
    max_slope_pct: float = 0.015,
    wide_half_beat_pass: bool = False,
) -> list[dict]:
    """IMP-13 & IMP-30 loop_start_beat-aware two-endpoint full-overlap phase & tempo-slope solver.

    - Densifies warp_markers (`step_beats=4..8`) on every slot.
    - Measures beat-onset cross-correlation lag in BOTH halves (`lag_1` in `[0, ov/2]` and
      `lag_2` in `[ov/2, ov]`) plus quarter-overlap sub-windows.
    - Solves affine `(dt_start, dt_end)` warp corrections (shifting Track B with a smooth solo-body
      recovery taper, or Track A's trailing overlap with boundary-safe clamps for exact-length and
      `0.0s`-start clips), verifying `|lag_1| <= 15 ms`, `|lag_2| <= 15 ms`, and `|lag_2 - lag_1| <= 15 ms`.
    """
    if not isinstance(slots, list) or not slots:
        raise PocketError("solve_all_overlap_phases requires a nonempty list of slots")
    updated = json.loads(json.dumps(slots))

    # Populate dense warp_markers and arr_start_beat/loop_start_beat defaults.
    cur_end = 0.0
    for idx, sl in enumerate(updated):
        ov = 0.0 if idx == 0 else float(sl.get("overlap_from_prev", 0.0))
        if "arr_start_beat" not in sl:
            sl["arr_start_beat"] = 0.0 if idx == 0 else max(0.0, cur_end - ov)
        st = float(sl["arr_start_beat"])
        dur_b = float(sl.get("duration_beats", 32.0))
        sl.setdefault("arr_end_beat", st + dur_b)
        cur_end = max(cur_end, float(sl["arr_end_beat"]))
        sl.setdefault("loop_start_beat", float(sl.get("source_start_sec", 0.0)) * (float(sl.get("native_bpm", tempo_bpm)) / 60.0))
        raw_wms = sl.get("warp_markers")
        if raw_wms and len(raw_wms) >= 2:
            dense = _densify_warp_markers([(float(w[0]), float(w[1])) for w in raw_wms], step_beats=step_beats)
        else:
            inf = sf.info(str(sl["source_path"]))
            nbpm = float(sl.get("native_bpm", tempo_bpm))
            dense = _densify_warp_markers([(0.0, 0.0), (inf.duration, inf.duration * (nbpm / 60.0))], step_beats=step_beats)
        sl["warp_markers"] = [[round(s, 8), round(b, 6)] for s, b in dense]

    updated[0]["overlap_phase_verified"] = True
    updated[0]["post_shift_lag_ms"] = 0.0

    for i in range(1, len(updated)):
        prev_s = updated[i - 1]
        cur_s = updated[i]
        ov = float(cur_s.get("overlap_from_prev", 0.0))
        mode = cur_s.get("transition_mode", "sculpt")
        if mode in ("hardcut", "stark") or ov < 4.0:
            cur_s["overlap_phase_verified"] = True
            cur_s["post_shift_lag_ms"] = 0.0
            cur_s["lag_1_ms"] = 0.0
            cur_s["lag_2_ms"] = 0.0
            continue

        arr_st = float(cur_s["arr_start_beat"])
        prev_st = float(prev_s["arr_start_beat"])
        pa = str(prev_s["source_path"])
        pb = str(cur_s["source_path"])
        inf_a, inf_b = sf.info(pa), sf.info(pb)
        half = 0.5 * ov

        l1, g1, z1 = _measure_overlap_lag(pa, pb, prev_s, cur_s, arr_st, prev_st, 0.0, half, tempo_bpm, tempo_curve)
        l2, g2, z2 = _measure_overlap_lag(pa, pb, prev_s, cur_s, arr_st, prev_st, half, half, tempo_bpm, tempo_curve)
        pre_worst = l1 if abs(l1) >= abs(l2) else l2
        cur_s["pre_shift_lag_ms"] = round(float(pre_worst), 3)
        shifted_deck = None

        # Optional wide half-beat pre-pass (±0.48 * beat_ms, capped at 240 ms) to catch large
        # constant-BPM grid offsets (e.g. half-beat ±210 ms misalignment) before the canonical
        # subdivision-safe fine pass.
        if wide_half_beat_pass:
            ov_dur_s = max(
                0.5,
                _beat_to_sec_local(arr_st + ov, tempo_bpm, tempo_curve)
                - _beat_to_sec_local(arr_st, tempo_bpm, tempo_curve),
            )
            local_bpm_ov = (ov / ov_dur_s) * 60.0
            wide_ms = min(240.0, 0.48 * (60000.0 / max(40.0, min(260.0, local_bpm_ov))))
            ls_b_w = float(cur_s.get("loop_start_beat", 0.0))
            cur_dur_b_w = float(cur_s.get("duration_beats", float(cur_s["arr_end_beat"]) - arr_st))
            for _wpass in range(2):
                wl1, wg1, wz1 = _measure_overlap_lag(
                    pa, pb, prev_s, cur_s, arr_st, prev_st, 0.0, half, tempo_bpm, tempo_curve, max_search_ms_override=wide_ms
                )
                wl2, wg2, wz2 = _measure_overlap_lag(
                    pa, pb, prev_s, cur_s, arr_st, prev_st, half, half, tempo_bpm, tempo_curve, max_search_ms_override=wide_ms
                )
                wla, wga, _wza = _measure_overlap_lag(
                    pa, pb, prev_s, cur_s, arr_st, prev_st, 0.0, ov, tempo_bpm, tempo_curve, max_search_ms_override=wide_ms
                )
                if _wpass == 0:
                    w_pre_worst = wl1 if abs(wl1) >= abs(wl2) else wl2
                    cur_s["pre_shift_lag_ms"] = round(float(w_pre_worst), 3)
                if max(abs(wl1), abs(wl2)) <= max_lag_ms:
                    break
                if max(wg1, wg2, wga) < 0.03:
                    break
                w_base = wz1 + wz2
                w_best_score = w_base
                w_best_choice: tuple[str, list[list[float]]] | None = None
                cur_wms_w = cur_s["warp_markers"]
                prev_ls_w = float(prev_s.get("loop_start_beat", 0.0))
                prev_dur_b_w = float(prev_s.get("duration_beats", float(prev_s["arr_end_beat"]) - prev_st))
                prev_ov_start_b_w = prev_ls_w + (arr_st - prev_st)
                prev_wms_w = prev_s["warp_markers"]
                dt_cands_w = [
                    -wla / 1000.0,
                    +wla / 1000.0,
                    -0.5 * (wl1 + wl2) / 1000.0,
                    +0.5 * (wl1 + wl2) / 1000.0,
                    -wl1 / 1000.0,
                    +wl1 / 1000.0,
                ]
                for dt_u in dt_cands_w:
                    if abs(dt_u) < 0.005:
                        continue
                    cand_u = _shift_warp_markers_uniform(cur_wms_w, dt_u, inf_b.duration - 0.005, ls_b_w, cur_dur_b_w)
                    if cand_u is not None:
                        tw_u = dict(cur_s)
                        tw_u["warp_markers"] = cand_u
                        nl1_u, _ng1_u, nz1_u = _measure_overlap_lag(
                            pa, pb, prev_s, tw_u, arr_st, prev_st, 0.0, half, tempo_bpm, tempo_curve, max_search_ms_override=wide_ms
                        )
                        nl2_u, _ng2_u, nz2_u = _measure_overlap_lag(
                            pa, pb, prev_s, tw_u, arr_st, prev_st, half, half, tempo_bpm, tempo_curve, max_search_ms_override=wide_ms
                        )
                        if (nz1_u + nz2_u) > w_best_score + 0.02 and (abs(nl1_u) + abs(nl2_u)) < (abs(wl1) + abs(wl2)):
                            w_best_score = nz1_u + nz2_u
                            w_best_choice = ("B", cand_u)
                    cand_a_w = _apply_trailing_overlap_shift_track_a(
                        prev_wms_w, prev_ls_w, prev_dur_b_w, prev_ov_start_b_w, ov, dt_u, dt_u, inf_a.duration - 0.005
                    )
                    if cand_a_w is not None:
                        twa_u = dict(prev_s)
                        twa_u["warp_markers"] = cand_a_w
                        nl1_a, _ng1_a, nz1_a = _measure_overlap_lag(
                            pa, pb, twa_u, cur_s, arr_st, prev_st, 0.0, half, tempo_bpm, tempo_curve, max_search_ms_override=wide_ms
                        )
                        nl2_a, _ng2_a, nz2_a = _measure_overlap_lag(
                            pa, pb, twa_u, cur_s, arr_st, prev_st, half, half, tempo_bpm, tempo_curve, max_search_ms_override=wide_ms
                        )
                        if (nz1_a + nz2_a) > w_best_score + 0.02 and (abs(nl1_a) + abs(nl2_a)) < (abs(wl1) + abs(wl2)):
                            w_best_score = nz1_a + nz2_a
                            w_best_choice = ("A", cand_a_w)
                if w_best_choice is None:
                    break
                w_who, w_wms = w_best_choice
                shifted_deck = w_who
                if w_who == "B":
                    cur_s["warp_markers"] = w_wms
                    cur_s["source_start_sec"] = round(_beat_to_sec_on_markers(ls_b_w, w_wms), 6)
                else:
                    prev_s["warp_markers"] = w_wms
            l1, g1, z1 = _measure_overlap_lag(pa, pb, prev_s, cur_s, arr_st, prev_st, 0.0, half, tempo_bpm, tempo_curve)
            l2, g2, z2 = _measure_overlap_lag(pa, pb, prev_s, cur_s, arr_st, prev_st, half, half, tempo_bpm, tempo_curve)

        for _pass in range(2):
            if _pass > 0:
                l1, g1, z1 = _measure_overlap_lag(pa, pb, prev_s, cur_s, arr_st, prev_st, 0.0, half, tempo_bpm, tempo_curve)
                l2, g2, z2 = _measure_overlap_lag(pa, pb, prev_s, cur_s, arr_st, prev_st, half, half, tempo_bpm, tempo_curve)
            need_shift = (
                (abs(l1) > max_lag_ms and g1 >= 0.02)
                or (abs(l2) > max_lag_ms and g2 >= 0.02)
                or abs(l2 - l1) > max_lag_ms
            )
            if not need_shift:
                break

            base_score = z1 + z2
            ls_b = float(cur_s.get("loop_start_beat", 0.0))
            cur_dur_b = float(cur_s.get("duration_beats", float(cur_s["arr_end_beat"]) - arr_st))
            cur_wms = cur_s["warp_markers"]
            best_score = base_score
            best_choice: tuple[str, list[list[float]]] | None = None
            d1_s, d2_s = l1 / 1000.0, l2 / 1000.0
            half_dur_s = max(
                0.5,
                _beat_to_sec_local(arr_st + half, tempo_bpm, tempo_curve)
                - _beat_to_sec_local(arr_st, tempo_bpm, tempo_curve),
            )
            max_dt_diff = max(0.0, float(max_slope_pct)) * half_dur_s
            raw_dt_candidates = [
                (-d1_s, -d2_s),
                (+d1_s, +d2_s),
                (-0.5 * (d1_s + d2_s), -0.5 * (d1_s + d2_s)),
                (+0.5 * (d1_s + d2_s), +0.5 * (d1_s + d2_s)),
                (-d1_s, -d1_s),
                (+d1_s, +d1_s),
                (-d2_s, -d2_s),
                (+d2_s, +d2_s),
                (-d1_s, +d2_s),
                (+d1_s, -d2_s),
            ]
            # Reject unphysical affine slopes (> max_slope_pct local tempo distortion across overlap)
            dt_candidates = [(a, b) for a, b in raw_dt_candidates if abs(b - a) <= max_dt_diff + 1e-6]
            for dt1, dt2 in dt_candidates:
                cand_b = _apply_affine_overlap_shift(cur_wms, ls_b, cur_dur_b, ov, dt1, dt2, inf_b.duration - 0.005)
                if cand_b is not None:
                    tw = dict(cur_s)
                    tw["warp_markers"] = cand_b
                    nl1, _ng1, nz1 = _measure_overlap_lag(
                        pa, pb, prev_s, tw, arr_st, prev_st, 0.0, half, tempo_bpm, tempo_curve
                    )
                    nl2, _ng2, nz2 = _measure_overlap_lag(
                        pa, pb, prev_s, tw, arr_st, prev_st, half, half, tempo_bpm, tempo_curve
                    )
                    if (nz1 + nz2) > best_score + 0.02 and (abs(nl1) + abs(nl2)) <= (abs(l1) + abs(l2)) + 1e-6:
                        best_score = nz1 + nz2
                        best_choice = ("B", cand_b)

            if best_choice is None:
                prev_ls = float(prev_s.get("loop_start_beat", 0.0))
                prev_dur_b = float(prev_s.get("duration_beats", float(prev_s["arr_end_beat"]) - prev_st))
                prev_ov_start_b = prev_ls + (arr_st - prev_st)
                prev_wms = prev_s["warp_markers"]
                for dt1, dt2 in dt_candidates:
                    cand_a = _apply_trailing_overlap_shift_track_a(
                        prev_wms, prev_ls, prev_dur_b, prev_ov_start_b, ov, dt1, dt2, inf_a.duration - 0.005
                    )
                    if cand_a is not None:
                        twa = dict(prev_s)
                        twa["warp_markers"] = cand_a
                        nl1, _ng1, nz1 = _measure_overlap_lag(
                            pa, pb, twa, cur_s, arr_st, prev_st, 0.0, half, tempo_bpm, tempo_curve
                        )
                        nl2, _ng2, nz2 = _measure_overlap_lag(
                            pa, pb, twa, cur_s, arr_st, prev_st, half, half, tempo_bpm, tempo_curve
                        )
                        if (nz1 + nz2) > best_score + 0.02 and (abs(nl1) + abs(nl2)) <= (abs(l1) + abs(l2)) + 1e-6:
                            best_score = nz1 + nz2
                            best_choice = ("A", cand_a)

            if best_choice is None:
                break
            who, new_wms = best_choice
            shifted_deck = who
            if who == "B":
                cur_s["warp_markers"] = new_wms
                cur_s["source_start_sec"] = round(_beat_to_sec_on_markers(ls_b, new_wms), 6)
            else:
                prev_s["warp_markers"] = new_wms

        # Final two-endpoint + sub-window verification (IMP-30)
        fl1, fg1, fz1 = _measure_overlap_lag(
            pa, pb, prev_s, cur_s, arr_st, prev_st, 0.0, half, tempo_bpm, tempo_curve
        )
        fl2, fg2, fz2 = _measure_overlap_lag(
            pa, pb, prev_s, cur_s, arr_st, prev_st, half, half, tempo_bpm, tempo_curve
        )
        q_lags = []
        if ov >= 8.0:
            q_win = ov * 0.25
            for qk in range(4):
                ql, _qg, _qz = _measure_overlap_lag(
                    pa, pb, prev_s, cur_s, arr_st, prev_st, qk * q_win, q_win, tempo_bpm, tempo_curve
                )
                q_lags.append(ql)
        post_worst = fl1 if abs(fl1) >= abs(fl2) else fl2
        if q_lags:
            q_worst = max(q_lags, key=abs)
            if abs(q_worst) > abs(post_worst) + 5.0:
                post_worst = q_worst

        # Diagnostic check: require positive correlation evidence and detect out-of-window
        # genuine phase offsets (e.g., 120 ms offset when the safe window was 80 ms) so an
        # unmeasured offset is never falsely reported as verified alignment.
        has_corr_evidence = (fz1 + fg1) >= 0.05 and (fz2 + fg2) >= 0.05
        out_of_window_offset = False
        if not has_corr_evidence or fz1 < 0.08 or fz2 < 0.08:
            dl1, dg1, dz1 = _measure_overlap_lag(
                pa, pb, prev_s, cur_s, arr_st, prev_st, 0.0, half, tempo_bpm, tempo_curve, max_search_ms_override=160.0
            )
            dl2, dg2, dz2 = _measure_overlap_lag(
                pa, pb, prev_s, cur_s, arr_st, prev_st, half, half, tempo_bpm, tempo_curve, max_search_ms_override=160.0
            )
            if (
                (abs(dl1) > max_lag_ms and (dz1 + dg1) >= max(0.15, (fz1 + fg1) * 1.8))
                or (abs(dl2) > max_lag_ms and (dz2 + dg2) >= max(0.15, (fz2 + fg2) * 1.8))
            ):
                out_of_window_offset = True
                if abs(dl1) > abs(post_worst):
                    post_worst = dl1
                if abs(dl2) > abs(post_worst):
                    post_worst = dl2

        verified = bool(
            has_corr_evidence
            and not out_of_window_offset
            and abs(fl1) <= max_lag_ms
            and abs(fl2) <= max_lag_ms
            and abs(fl2 - fl1) <= max_lag_ms
            and (not q_lags or max(abs(q) for q in q_lags) <= max_lag_ms + 5.0)
        )
        cur_s["lag_1_ms"] = round(float(fl1), 3)
        cur_s["lag_2_ms"] = round(float(fl2), 3)
        if out_of_window_offset:
            cur_s["out_of_window_offset_detected"] = True
        cur_s["lag_slope_delta_ms"] = round(float(abs(fl2 - fl1)), 3)
        cur_s["post_shift_lag_ms"] = round(float(post_worst), 3)
        cur_s["overlap_phase_verified"] = verified
        cur_s["shifted_deck"] = shifted_deck

    return updated


def analyze_groove_feel(
    audio_path: str,
    bpm: float,
    *,
    start_sec: float = 0.0,
    duration_sec: float | None = None,
    origin_sec: float = 0.0,
) -> dict:
    """Measure four_on_floor_score, high-band triplet_ratio, and brightness_db (IMP-28, IMP-29, IMP-32)."""
    del origin_sec  # phase-invariant measurement via aural_drum_grid
    info = sf.info(audio_path)
    sr = int(info.samplerate)
    f0 = max(0, round(max(0.0, start_sec) * sr))
    f1 = (
        min(info.frames, f0 + round(max(1.0, duration_sec) * sr))
        if duration_sec is not None
        else min(info.frames, f0 + round(45.0 * sr))
    )
    if f1 <= f0 + max(64, sr // 4) or sr < 4000:
        return {"four_on_floor_score": 0.0, "triplet_ratio": 0.5, "brightness_db": 0.0}
    res = analyze_groove_feel_and_brightness(
        audio_path=audio_path,
        native_bpm=float(bpm),
        start_sec=float(start_sec),
        duration_sec=float(duration_sec) if duration_sec is not None else 45.0,
    )
    return {
        "four_on_floor_score": float(res["four_on_floor_score"]),
        "triplet_ratio": float(res["triplet_ratio"]),
        "brightness_db": float(res["brightness_db"]),
        "subdivision_class": res.get("subdivision_class"),
        "feel_class": res.get("feel_class"),
    }


def check_tempo_fold_sanity(
    audio_path: str,
    declared_bpm: float,
    *,
    start_sec: float = 0.0,
    duration_sec: float | None = None,
) -> dict:
    """IMP-27: 1b+2b+4b+8b percussive autocorrelation fold check across (0.75x, 1.00x, 1.333x, 1.50x)."""
    info = sf.info(audio_path)
    sr = int(info.samplerate)
    f0 = max(0, round(max(0.0, start_sec) * sr))
    span_s = min(40.0, info.duration - max(0.0, start_sec)) if duration_sec is None else min(40.0, float(duration_sec))
    f1 = min(info.frames, f0 + round(max(2.0, span_s) * sr))
    if f1 <= f0 + sr or sr < 4000:
        return {"fold_warning": False, "declared_bpm": declared_bpm, "best_ratio": 1.0, "scores": {}}

    res = detect_tempo_fold_autocorr(
        audio_path,
        float(declared_bpm),
        start_sec=float(start_sec),
        duration_sec=span_s,
    )
    return {
        "fold_warning": bool(res["fold_flagged"]),
        "declared_bpm": round(float(declared_bpm), 4),
        "best_ratio": round(float(res["recommended_ratio"] if res["fold_flagged"] else 1.0), 4),
        "best_alt_ratio": round(float(res["best_alt_ratio"]), 4),
        "suggested_bpm": round(float(res["suggested_bpm"]), 4),
        "fold_type": res.get("fold_type"),
        "score_1x": float(res["score_1x"]),
        "best_score": float(res["best_alt_score"] if res["fold_flagged"] else res["score_1x"]),
        "scores": res["ratio_scores"],
        "extended_ratio_scores": res.get("extended_ratio_scores", {}),
    }


def verify_bar1_beat1_parity(
    audio_path: str,
    bpm: float,
    *,
    origin_sec: float = 0.0,
    start_sec: float = 0.0,
    scan_sec: float = 32.0,
) -> dict:
    """IMP-31: Score quarter-note rotations q in {0..3} + sub-sixteenth kick step 0 lock."""
    info = sf.info(audio_path)
    sr = int(info.samplerate)
    f0 = max(0, round(max(0.0, start_sec) * sr))
    f1 = min(info.frames, f0 + round(max(2.0, scan_sec) * sr))
    if f1 <= f0 + sr or sr < 4000:
        return {
            "winning_q": 0,
            "q_scores": [0.0, 0.0, 0.0, 0.0],
            "step0_kick_offset_ms": 0.0,
            "step0_locked": True,
            "recommended_bar_offset_beats": 0,
        }
    res = score_bar1_beat1_parity(
        audio_path,
        native_bpm=float(bpm),
        origin_seconds=float(origin_sec),
        start_sec=float(start_sec),
        duration_sec=float(scan_sec),
    )
    q_map = {int(r["q"]): float(r["score"]) for r in res["rotations"]}
    q_scores = [q_map.get(q, 0.0) for q in range(4)]
    step0_off = float((res.get("kick_step0_lock") or {}).get("kick_offset_ms", 0.0))
    winning_q = int(res["winning_q"])
    return {
        "winning_q": winning_q,
        "q_scores": q_scores,
        "step0_kick_offset_ms": round(step0_off, 3),
        "step0_locked": bool(res.get("step0_locked", True)),
        "recommended_bar_offset_beats": winning_q,
        "locked_bar1_beat1_sec": res.get("locked_bar1_beat1_sec"),
    }


def prepare_pitch_locked_slot_media(
    output_dir: str | Path,
    source_path: str | Path,
    *,
    src_bpm: float,
    play_bpm: float,
    start_sec: float = 0.0,
    duration_beats: float = 64.0,
    pre_beats: int = 8,
    aural_path: str | Path | None = None,
) -> dict:
    """IMP-35: Pre-warp a slot slice with beat-quantized pre-roll (`pre_beats = 8`, never fixed 4.0s)
    and dense explicit `warp_markers` anchored at `beat = pre_beats -> t = pre_beats * 60 / play_bpm`
    so verified Beat-1 parity survives pre-warping bit-exactly without re-snapping to a fresh `.aural` grid.
    """
    src_p = Path(source_path).expanduser().resolve()
    if not src_p.is_file():
        raise PocketError(f"prepare_pitch_locked_slot_media source_path not found: {source_path}")
    src_spb = 60.0 / float(src_bpm)
    play_spb = 60.0 / float(play_bpm)
    eff_pre_beats = int(pre_beats) if start_sec >= float(pre_beats) * src_spb else (4 if start_sec >= 4.0 * src_spb else 0)

    if abs(float(play_bpm) - float(src_bpm)) <= 0.65:
        inf = sf.info(str(src_p))
        wms = _densify_warp_markers([(0.0, 0.0), (inf.duration, inf.duration / src_spb)], step_beats=4.0)
        return {
            "source_path": str(src_p),
            "aural_path": str(aural_path) if aural_path else None,
            "native_bpm": float(src_bpm),
            "source_start_sec": float(start_sec),
            "pre_beats": 0,
            "pre_roll_sec": 0.0,
            "warp_markers": [[round(s, 8), round(b, 6)] for s, b in wms],
            "skip_aural_resnap": False,
        }

    out_dir = Path(output_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    key_raw = f"imp35|{src_p.name}|{src_bpm:.3f}->{play_bpm:.3f}|{start_sec:.4f}|{duration_beats}|pb={eff_pre_beats}"
    hid = hashlib.sha1(key_raw.encode("utf-8")).hexdigest()[:12]
    out_wav = out_dir / f"pw_{hid}_{src_p.stem[:24]}.wav"

    try:
        from .dsp_adapters import warp_slice_with_quantized_preroll

        if out_wav.exists():
            out_wav.unlink()
        wres = warp_slice_with_quantized_preroll(
            str(src_p),
            str(out_wav),
            start_sec=float(start_sec),
            duration_beats=float(duration_beats),
            src_bpm=float(src_bpm),
            play_bpm=float(play_bpm),
            preferred_pre_beats=int(pre_beats),
            tail_pad_beats=16.0,
            target_sr=48000,
        )
        return {
            "source_path": str(out_wav),
            "aural_path": None,
            "native_bpm": float(play_bpm),
            "source_start_sec": float(wres["new_start_sec"]),
            "pre_beats": int(wres["pre_beats"]),
            "pre_roll_sec": float(wres["pre_roll_sec"]),
            "warp_markers": wres["warp_markers"],
            "skip_aural_resnap": True,
            "resnap_allowed": False,
            "warping_backend": wres.get("profile", "librubberband_mixed_formant/v1"),
        }
    except (ImportError, PocketError, OSError, RuntimeError, ValueError):
        # Cleanly fall back to pure-NumPy linear resampling when ffmpeg/rubberband is unavailable.
        pass

    pre_s = eff_pre_beats * src_spb
    new_start_s = round(eff_pre_beats * play_spb, 8)
    inf = sf.info(str(src_p))
    sr_in = int(inf.samplerate)
    read_s0 = max(0.0, float(start_sec) - pre_s)
    need_src_s = pre_s + (float(duration_beats) + 16.0) * src_spb + 2.0
    f0 = round(read_s0 * sr_in)
    f1 = min(inf.frames, f0 + round(need_src_s * sr_in))
    pcm, _ = sf.read(str(src_p), start=f0, stop=f1, always_2d=True, dtype="float64")
    if pcm.shape[1] == 1:
        pcm = np.repeat(pcm, 2, axis=1)

    ratio = float(play_bpm) / float(src_bpm)
    n_out = max(4, round(len(pcm) / ratio))
    idx_q = np.linspace(0.0, max(0.0, float(len(pcm) - 1)), n_out)
    x_in = np.arange(len(pcm), dtype=np.float64)
    warped_pcm = np.column_stack([np.interp(idx_q, x_in, pcm[:, 0]), np.interp(idx_q, x_in, pcm[:, 1])])
    sf.write(str(out_wav), np.clip(warped_pcm, -0.99, 0.99), sr_in, subtype="PCM_24")

    out_dur_s = len(warped_pcm) / float(sr_in)
    total_out_b = out_dur_s / play_spb
    anchor_beats = sorted(
        set([0.0, float(eff_pre_beats)] + [float(b) for b in range(0, math.floor(total_out_b) + 1, 4)] + [round(total_out_b, 6)])
    )
    explicit_wms = [[round(b * play_spb, 8), round(b, 6)] for b in anchor_beats if 0.0 <= b <= total_out_b + 1e-6]
    if len(explicit_wms) < 2:
        explicit_wms = [[0.0, 0.0], [round(out_dur_s, 8), round(total_out_b, 6)]]

    return {
        "source_path": str(out_wav),
        "aural_path": None,
        "native_bpm": float(play_bpm),
        "source_start_sec": new_start_s,
        "pre_beats": eff_pre_beats,
        "pre_roll_sec": round(pre_s, 6),
        "warp_markers": explicit_wms,
        "skip_aural_resnap": True,
        "resnap_allowed": False,
        "warping_backend": "numpy_linear_fallback",
    }


def _span_rms_db(audio_path: str, s0_sec: float, s1_sec: float) -> float:
    info = sf.info(audio_path)
    sr = int(info.samplerate)
    f0 = max(0, min(info.frames - 1, round(max(0.0, s0_sec) * sr)))
    f1 = min(info.frames, max(f0 + 1, round(s1_sec * sr)))
    if f1 <= f0:
        return -120.0
    pcm, _ = sf.read(audio_path, start=f0, stop=f1, always_2d=True, dtype="float64")
    rms = float(np.sqrt(np.mean(np.square(pcm)) + 1e-24))
    return 20.0 * math.log10(max(rms, 1e-12))


def _leading_silence_ms_and_cue(audio_path: str, start_sec: float, bpm: float, scan_sec: float = 0.6) -> tuple[float, float]:
    info = sf.info(audio_path)
    sr = int(info.samplerate)
    f0 = max(0, round(max(0.0, start_sec) * sr))
    f1 = min(info.frames, f0 + round(scan_sec * sr))
    if f1 <= f0:
        return scan_sec * 1000.0, start_sec
    pcm, _ = sf.read(audio_path, start=f0, stop=f1, always_2d=True, dtype="float64")
    win = max(1, round(0.025 * sr))
    n_w = len(pcm) // win
    thresh_lin = 10.0 ** (-55.0 / 20.0)
    silent_ms = 0.0
    for k in range(n_w):
        seg = pcm[k * win : (k + 1) * win]
        if float(np.sqrt(np.mean(seg * seg))) < thresh_lin:
            silent_ms += (win / float(sr)) * 1000.0
        else:
            break
    # Propose next bar-aligned active Beat-1 cue if silent at start
    spb = 60.0 / max(bpm, 1.0)
    bar_s = 4.0 * spb
    prop_sec = start_sec
    if silent_ms > 150.0:
        full_end = min(info.frames, f0 + round(16.0 * sr))
        full_pcm, _ = sf.read(audio_path, start=f0, stop=full_end, always_2d=True, dtype="float64")
        t_cand = start_sec + bar_s
        while (t_cand - start_sec) < 12.0:
            cf0 = round((t_cand - start_sec) * sr)
            cf1 = min(len(full_pcm), cf0 + round(0.5 * sr))
            if cf1 > cf0:
                rms_c = float(np.sqrt(np.mean(full_pcm[cf0:cf1] ** 2)))
                if rms_c >= thresh_lin:
                    prop_sec = t_cand
                    break
            t_cand += bar_s
    return round(silent_ms, 2), round(prop_sec, 4)


def _check_seam_energy_floors(
    placed_slots: list[dict],
    dest: Path,
    strict_energy_floor: bool,
) -> list[dict]:
    """IMP-17 & IMP-22: Pre-build entry/exit & mid-seam energy floor diagnostics."""
    diags: list[dict] = []
    for idx, sl in enumerate(placed_slots):
        audio_p = str(dest / sl["collected_file"])
        src_bpm = float(sl["native_bpm"])
        mode = sl["transition_mode"]
        c_start = float(sl["arr_start_beat"])
        c_end = float(sl["arr_end_beat"])
        s0_sec, s1_sec = _arr_span_to_source_sec(sl, c_start, c_end)

        # Estimate slot active body RMS (median of 1s slices)
        body_samples = []
        t_cur = s0_sec
        while t_cur + 1.0 <= s1_sec and len(body_samples) < 16:
            body_samples.append(_span_rms_db(audio_p, t_cur, t_cur + 1.0))
            t_cur += max(1.0, (s1_sec - s0_sec) / 10.0)
        body_rms_db = float(np.median(body_samples)) if body_samples else _span_rms_db(audio_p, s0_sec, s1_sec)

        in_05s_db = _span_rms_db(audio_p, s0_sec, s0_sec + 0.5)
        in_2s_db = _span_rms_db(audio_p, s0_sec, min(s1_sec, s0_sec + 2.0))
        out_2s_db = _span_rms_db(audio_p, max(s0_sec, s1_sec - 2.0), s1_sec)
        sil_ms, prop_cue_s = _leading_silence_ms_and_cue(audio_p, s0_sec, src_bpm)

        # Check incoming entry (IMP-17: > 150ms < -55 dBFS on stark/drop entries or any incoming seam)
        if idx > 0 or mode in ("stark", "hardcut", "chapter_breath"):
            if sil_ms > 150.0 or in_05s_db < -55.0:
                msg = (
                    f"IMP-17 silent entry detected on slot {idx + 1} ({sl['label']!r}, mode={mode}): "
                    f"leading silence {sil_ms:.1f} ms (< -55 dBFS), in.5s={in_05s_db:.1f} dBFS; "
                    f"proposed next bar-aligned active Beat-1 cue at source_start_sec={prop_cue_s:.3f}s"
                )
                if strict_energy_floor:
                    raise PocketError(msg)
            if idx > 0 and mode not in ("hardcut", "stark"):
                # IMP-22 incoming floor: in.5s > -24 dBFS, in2s > -22 dBFS when dropping below active body
                in_min = min(in_05s_db, in_2s_db)
                in_drop = (body_rms_db - in_min) >= 4.0
                in_hard = in_min < -55.0 or (body_rms_db >= -20.0 and in_min < -26.0)
                if (in_05s_db < -24.0 or in_2s_db < -22.0) and (in_drop or in_hard):
                    msg = (
                        f"IMP-22 quiet/silent incoming seam on slot {idx + 1} ({sl['label']!r}): "
                        f"in.5s={in_05s_db:.1f} dBFS (floor -24), in2s={in_2s_db:.1f} dBFS (floor -22); "
                        f"proposed bar-aligned active cue at {prop_cue_s:.3f}s"
                    )
                    if strict_energy_floor:
                        raise PocketError(msg)

        # Check outgoing seam continuity against next slot (IMP-22: out2s > -24 dBFS & mid-seam > -26 dBFS)
        mid_seam_min_db = out_2s_db
        if idx + 1 < len(placed_slots):
            nxt = placed_slots[idx + 1]
            ov_start = float(nxt["arr_start_beat"])
            seam_lo, seam_hi = _arr_span_to_source_sec(sl, max(c_start, ov_start), max(c_start + 0.5, c_end))
            # Measure 1s sliding slices across outgoing overlap seam
            seam_mins = []
            st_w = seam_lo
            while st_w + 0.5 <= seam_hi:
                seam_mins.append(_span_rms_db(audio_p, st_w, min(seam_hi, st_w + 1.0)))
                st_w += 0.5
            mid_seam_min_db = min(seam_mins) if seam_mins else out_2s_db

            out_min = min(out_2s_db, mid_seam_min_db)
            out_drop = (body_rms_db - out_min) >= 4.0
            out_hard = out_min < -55.0 or (body_rms_db >= -20.0 and out_min < -26.0)
            if (out_2s_db < -24.0 or mid_seam_min_db < -26.0) and (out_drop or out_hard):
                msg = (
                    f"IMP-22 outgoing seam energy drop on slot {idx + 1} ({sl['label']!r}): "
                    f"out2s={out_2s_db:.1f} dBFS (floor -24), mid_seam_min={mid_seam_min_db:.1f} dBFS (floor -26)"
                )
                if strict_energy_floor:
                    raise PocketError(msg)

        diags.append(
            {
                "slot_index": idx + 1,
                "label": sl["label"],
                "body_rms_dbfs": round(body_rms_db, 3),
                "in_05s_dbfs": round(in_05s_db, 3),
                "in_2s_dbfs": round(in_2s_db, 3),
                "out_2s_dbfs": round(out_2s_db, 3),
                "mid_seam_min_dbfs": round(mid_seam_min_db, 3),
                "leading_silence_ms": sil_ms,
                "proposed_active_cue_sec": prop_cue_s,
            }
        )
    return diags


def apply_slot_phase_trim(
    slot: dict,
    *,
    phase_trim_ms: float = 0.0,
    beat_shift: int = 0,
) -> dict:
    """Return a copy of a slot with explicit millisecond phase trim and integer beat shift applied.

    Recomputes ``source_start_sec``, ``loop_start_beat``, and 2-endpoint linear
    ``warp_markers`` without mutating the source audio file.
    """
    if not isinstance(slot, dict):
        raise PocketError("slot must be a dict", code="invalid_arguments")
    if isinstance(phase_trim_ms, bool) or not isinstance(phase_trim_ms, (int, float)) or not math.isfinite(float(phase_trim_ms)):
        raise PocketError("phase_trim_ms must be a finite number", code="invalid_arguments")
    if isinstance(beat_shift, bool) or not isinstance(beat_shift, int):
        raise PocketError("beat_shift must be an integer", code="invalid_arguments")

    tsl = copy.deepcopy(slot)
    tsl.pop("phase_trim_ms", None)
    tsl.pop("beat_shift", None)
    nbpm = float(tsl["native_bpm"])
    if not math.isfinite(nbpm) or nbpm <= 0.0:
        raise PocketError("slot native_bpm must be > 0", code="invalid_arguments")
    spb = 60.0 / nbpm
    delta_s = (float(phase_trim_ms) / 1000.0) + (int(beat_shift) * spb)
    if abs(delta_s) < 1e-9:
        return tsl

    src_dur = float(sf.info(str(tsl["source_path"])).duration)
    new_st = max(0.0, float(tsl.get("source_start_sec", 0.0)) + delta_s)
    phi = new_st % spb
    t_zero = phi if phi >= 0.002 else 0.0
    sb_idx = max(0, round((new_st - t_zero) / spb))
    new_st = t_zero + sb_idx * spb
    if new_st >= src_dur:
        raise PocketError(
            f"Trimmed source_start_sec ({new_st:.3f}s) reaches or exceeds source duration ({src_dur:.3f}s)",
            code="invalid_arguments",
        )
    end_sec = round(max(t_zero + spb, src_dur - 0.005), 8)
    end_beat = round((end_sec - t_zero) / spb, 6)

    tsl["source_start_sec"] = round(new_st, 6)
    tsl["loop_start_beat"] = float(sb_idx)
    tsl["warp_markers"] = [[round(t_zero, 8), 0.0], [end_sec, end_beat]]
    tsl["skip_aural_resnap"] = True
    tsl["bar_align_beats"] = 1
    return tsl


PORTAL_WARP_SCHEMA = "pocket.portal-speed-invariant-warps/v1"


def build_portal_speed_invariant_warps(
    *,
    source_start_sec: float,
    source_duration_sec: float,
    native_bpm: float,
    pivot_rel_beat: float,
    bpm_pre: float,
    bpm_post: float,
) -> dict:
    """Build 3-endpoint piecewise WarpMarkers keeping physical deck speed constant across a tempo portal.

    When global Arrangement tempo steps instantaneously from ``bpm_pre`` to ``bpm_post`` at
    ``pivot_rel_beat`` into an outgoing clip, rescaling post-pivot seconds-per-beat to
    ``spb_post = (60 / native_bpm) * (bpm_pre / bpm_post)`` keeps ``ds_source / dt_wall``
    invariant so the outgoing dub tail never lurches in speed or pitch.
    """
    for name, val in (
        ("source_start_sec", source_start_sec),
        ("source_duration_sec", source_duration_sec),
        ("native_bpm", native_bpm),
        ("pivot_rel_beat", pivot_rel_beat),
        ("bpm_pre", bpm_pre),
        ("bpm_post", bpm_post),
    ):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
            raise PocketError(f"{name} must be a finite number", code="invalid_arguments")
    if source_start_sec < 0.0:
        raise PocketError("source_start_sec must be >= 0", code="invalid_arguments")
    if source_duration_sec <= 0.0:
        raise PocketError("source_duration_sec must be > 0", code="invalid_arguments")
    if source_start_sec >= source_duration_sec:
        raise PocketError(
            "source_start_sec must be strictly less than source_duration_sec",
            code="invalid_arguments",
        )
    if native_bpm <= 0.0 or bpm_pre <= 0.0 or bpm_post <= 0.0:
        raise PocketError("native_bpm, bpm_pre, and bpm_post must be > 0", code="invalid_arguments")
    if pivot_rel_beat <= 0.0:
        raise PocketError("pivot_rel_beat must be > 0", code="invalid_arguments")

    spb = 60.0 / float(native_bpm)
    phi = float(source_start_sec) % spb
    t_zero = phi if phi >= 1e-6 else 0.0
    sb_idx = max(0, round((float(source_start_sec) - t_zero) / spb))
    exact_st = t_zero + sb_idx * spb
    t_piv = exact_st + float(pivot_rel_beat) * spb
    end_sec = round(max(t_piv + 0.05, float(source_duration_sec) - 0.005), 8)
    b_piv = float(sb_idx) + float(pivot_rel_beat)
    post_scale = float(bpm_pre) / float(bpm_post)
    spb_post = spb * post_scale
    end_beat = b_piv + (end_sec - t_piv) / spb_post
    wms = [
        [round(t_zero, 8), 0.0],
        [round(t_piv, 8), round(b_piv, 6)],
        [end_sec, round(end_beat, 6)],
    ]
    return {
        "schema": PORTAL_WARP_SCHEMA,
        "exact_source_start_sec": round(exact_st, 6),
        "loop_start_beat": float(sb_idx),
        "pivot_source_sec": round(t_piv, 6),
        "pivot_clip_beat": round(b_piv, 6),
        "post_pivot_spb_scale": round(post_scale, 6),
        "warp_markers": wms,
    }


def _find_portal_steps_inside_slot(
    start_b: float,
    end_b: float,
    tempo_curve: list[tuple[float, float]] | None,
) -> list[tuple[float, float, float]]:
    """Return all (pivot_arr_beat, bpm_pre, bpm_post) instant tempo steps strictly inside (start_b, end_b)."""
    if not tempo_curve or len(tempo_curve) < 2:
        return []
    steps: list[tuple[float, float, float]] = []
    for k in range(len(tempo_curve) - 1):
        b0, t0 = tempo_curve[k]
        b1, t1 = tempo_curve[k + 1]
        if (b1 - b0) <= 0.5 and abs(t1 - t0) >= 2.0:
            piv = 0.5 * (b0 + b1)
            if (start_b + 0.5) < piv < (end_b - 0.5):
                steps.append((b1, float(t0), float(t1)))
    return steps


def _find_portal_step_inside_slot(
    start_b: float,
    end_b: float,
    tempo_curve: list[tuple[float, float]] | None,
) -> tuple[float, float, float] | None:
    """Return first (pivot_arr_beat, bpm_pre, bpm_post) if tempo_curve has an instant step inside (start_b, end_b)."""
    steps = _find_portal_steps_inside_slot(start_b, end_b, tempo_curve)
    return steps[0] if steps else None


def _rescale_warps_past_portal(
    clip_warps: list[tuple[float, float]] | None,
    *,
    src_start_sec: float,
    max_sec: float,
    native_bpm: float,
    pivot_rel_beat: float,
    bpm_pre: float,
    bpm_post: float,
    check_caller_kink: bool = True,
) -> list[tuple[float, float]]:
    """Rescale clip beat coordinates after pivot_rel_beat by (bpm_post / bpm_pre) to preserve source speed."""
    spb = 60.0 / max(native_bpm, 1.0)
    if not clip_warps or len(clip_warps) < 2:
        res = build_portal_speed_invariant_warps(
            source_start_sec=src_start_sec,
            source_duration_sec=max_sec,
            native_bpm=native_bpm,
            pivot_rel_beat=pivot_rel_beat,
            bpm_pre=bpm_pre,
            bpm_post=bpm_post,
        )
        return [(float(s), float(b)) for s, b in res["warp_markers"]]

    # Check if caller already supplied piecewise markers whose slope changes by >3% across the pivot
    b_start = _sec_to_beat_on_markers(src_start_sec, clip_warps)
    b_piv = b_start + pivot_rel_beat
    secs = np.array([m[0] for m in clip_warps], dtype=np.float64)
    beats = np.array([m[1] for m in clip_warps], dtype=np.float64)
    if b_piv <= beats[0] + 1e-4 or b_piv >= beats[-1] - 1e-4:
        return clip_warps
    t_piv = float(np.interp(b_piv, beats, secs))
    if check_caller_kink:
        # Compare pre-pivot vs post-pivot d(beat)/d(sec)
        t_pre = max(float(secs[0]), t_piv - 2.0 * spb)
        t_post = min(float(secs[-1]), t_piv + 2.0 * spb)
        if (t_piv - t_pre) > 1e-3 and (t_post - t_piv) > 1e-3:
            sl_pre = (_sec_to_beat_on_markers(t_piv, clip_warps) - _sec_to_beat_on_markers(t_pre, clip_warps)) / (t_piv - t_pre)
            sl_post = (_sec_to_beat_on_markers(t_post, clip_warps) - _sec_to_beat_on_markers(t_piv, clip_warps)) / (t_post - t_piv)
            if sl_pre > 1e-6 and abs(sl_post / sl_pre - 1.0) > 0.03:
                return clip_warps

    beat_rate_scale = float(bpm_post) / float(bpm_pre)
    new_markers: list[tuple[float, float]] = []
    inserted_piv = False
    for s_val, b_val in clip_warps:
        if s_val < t_piv - 1e-6:
            new_markers.append((s_val, b_val))
        else:
            if not inserted_piv:
                new_markers.append((round(t_piv, 8), round(b_piv, 6)))
                inserted_piv = True
            if s_val > t_piv + 1e-6:
                b_scaled = b_piv + (b_val - b_piv) * beat_rate_scale
                new_markers.append((s_val, round(b_scaled, 6)))
    return new_markers if len(new_markers) >= 2 else clip_warps


def _validate_aux_lane_overlaps(aux_clips: list[dict]) -> None:
    """Reject overlapping aux_clips placed on the same logical lane."""
    by_lane: dict[str, list[tuple[float, float, str]]] = {}
    for ax in aux_clips:
        lane = str(ax.get("lane", "aux"))
        st = float(ax["arr_start_beat"])
        if "arr_end_beat" in ax and ax["arr_end_beat"] is not None:
            en = float(ax["arr_end_beat"])
        else:
            en = st + float(ax.get("duration_beats", 0.0))
        by_lane.setdefault(lane, []).append((st, en, str(ax.get("label", lane))))
    for lane, items in by_lane.items():
        items.sort(key=lambda x: x[0])
        for (s0, e0, l0), (s1, e1, l1) in itertools.pairwise(items):
            if s1 < e0 - 0.01:
                raise PocketError(
                    f"Overlapping aux_clips on lane {lane!r}: {l0!r} [{s0:.2f}..{e0:.2f}] overlaps {l1!r} [{s1:.2f}..{e1:.2f}]",
                    code="invalid_arguments",
                )


def set_build_als(
    *,
    template_als_path: str,
    output_dir: str,
    project_name: str,
    slots: list[dict],
    tempo_bpm: float = 124.0,
    branch_name: str = "main",
    parent_set_sha256: str | None = None,
    allow_breakdown_collision: bool = False,
    staging_audio_format: str = "preserve",
    staging_mode: str = "copy",
    multi_warp: bool = True,
    warp_step_beats: int | str = 16,
    snap_backbeat: bool = True,
    bar_align_beats: int = 4,
    zero_phase_lock: bool = True,
    aux_clips: list[dict] | None = None,
    tempo_curve: list[list[float]] | None = None,
    loudness_mode: str = "manual",
    target_lufs_curve: list[float] | float | None = None,
    metric_mod_indices: list[int] | set[int] | None = None,
    coupled_ramp_indices: list[int] | set[int] | None = None,
    bass_mono_hz: float | None = None,
    return_fx: dict | None = None,
    auto_subdivision_pivot: bool = True,
    auto_bar1_parity: bool = False,
    studio_grid_lock: bool = False,
    envelope_profile: str = "strict",
    opener_filter_bloom_beats: float = 0.0,
    strict_energy_floor: bool = True,
    strict_tempo_fold_check: bool = False,
    sparse_intro_hold: bool = True,
) -> dict:
    """Build a new collected Ableton Live (.als) set with sealed lineage and safety gates."""
    _text(template_als_path, "template_als_path")
    _text(output_dir, "output_dir")
    _text(project_name, "project_name")
    _text(branch_name, "branch_name")
    if type(sparse_intro_hold) is not bool:
        raise PocketError("sparse_intro_hold must be a boolean")
    if type(allow_breakdown_collision) is not bool:
        raise PocketError("allow_breakdown_collision must be a boolean")
    if type(multi_warp) is not bool:
        raise PocketError("multi_warp must be a boolean")
    if type(snap_backbeat) is not bool:
        raise PocketError("snap_backbeat must be a boolean")
    if type(auto_bar1_parity) is not bool:
        raise PocketError("auto_bar1_parity must be a boolean")
    if type(studio_grid_lock) is not bool:
        raise PocketError("studio_grid_lock must be a boolean")
    if envelope_profile not in _VALID_ENVELOPE_PROFILES:
        raise PocketError(
            f"Unsupported envelope_profile {envelope_profile!r}; expected one of {_VALID_ENVELOPE_PROFILES}"
        )
    if type(opener_filter_bloom_beats) not in (int, float) or float(opener_filter_bloom_beats) < 0.0:
        raise PocketError("opener_filter_bloom_beats must be a number >= 0.0")
    if warp_step_beats != "auto" and (type(warp_step_beats) is not int or warp_step_beats < 2):
        raise PocketError("warp_step_beats must be an integer >= 2 or 'auto'")
    if staging_audio_format not in ("preserve", "wav24"):
        raise PocketError("staging_audio_format must be 'preserve' or 'wav24'")
    if staging_mode not in _VALID_STAGING_MODES:
        raise PocketError(f"Unsupported staging_mode {staging_mode!r}; expected one of {_VALID_STAGING_MODES}")
    if loudness_mode not in _VALID_LOUDNESS_MODES:
        raise PocketError(f"Unsupported loudness_mode {loudness_mode!r}; expected one of {_VALID_LOUDNESS_MODES}")
    if not isinstance(slots, list) or not slots:
        raise PocketError("slots must be a nonempty list of clip descriptors")
    normalized_slots: list[dict] = []
    for s_idx, s in enumerate(slots):
        if not isinstance(s, dict):
            raise PocketError(f"slots[{s_idx}] must be a dict", code="invalid_arguments")
        has_trim = ("phase_trim_ms" in s and s["phase_trim_ms"] is not None) or (
            "beat_shift" in s and s["beat_shift"] is not None
        )
        if has_trim:
            normalized_slots.append(
                apply_slot_phase_trim(
                    s,
                    phase_trim_ms=0.0 if s.get("phase_trim_ms") is None else s["phase_trim_ms"],
                    beat_shift=0 if s.get("beat_shift") is None else s["beat_shift"],
                )
            )
        else:
            normalized_slots.append(s)
    slots = normalized_slots
    if type(tempo_bpm) not in (int, float) or not 20.0 <= tempo_bpm <= 400.0:
        raise PocketError("tempo_bpm must be a number in [20, 400]")

    validated_bass_mono_hz = _validate_bass_mono_hz(bass_mono_hz)
    mod_set: set[int] = set()
    if metric_mod_indices is not None:
        if not isinstance(metric_mod_indices, (list, tuple, set)):
            raise PocketError("metric_mod_indices must be a list or set of slot indices")
        for m_idx in metric_mod_indices:
            if type(m_idx) is not int or m_idx < 1 or m_idx >= len(slots):
                raise PocketError(f"metric_mod_indices entries must be slot indices in [1, {len(slots) - 1}]")
            mod_set.add(m_idx)

    coupled_set: set[int] = set()
    if coupled_ramp_indices is not None:
        if not isinstance(coupled_ramp_indices, (list, tuple, set)):
            raise PocketError("coupled_ramp_indices must be a list or set of slot indices")
        for c_idx in coupled_ramp_indices:
            if type(c_idx) is not int or c_idx < 1 or c_idx >= len(slots):
                raise PocketError(f"coupled_ramp_indices entries must be slot indices in [1, {len(slots) - 1}]")
            coupled_set.add(c_idx)

    # Pre-validate all slot and aux clip descriptors before creating output directory.
    pre_cur_end = 0.0
    pre_slot_starts: list[tuple[float, float]] = []
    for idx, slot in enumerate(slots):
        deck = slot.get("deck", "A" if idx % 2 == 0 else "B")
        if deck not in ("A", "B"):
            raise PocketError(f"Unsupported deck {deck!r}; expected 'A' or 'B'")
        mode = slot.get("transition_mode", "sculpt")
        if mode not in _VALID_TRANSITION_MODES:
            raise PocketError(f"Unsupported transition_mode {mode!r}; expected one of {_VALID_TRANSITION_MODES}")
        if mode == "chapter_breath" and idx > 0 and idx not in mod_set:
            raise PocketError(
                f"transition_mode='chapter_breath' on slot {idx + 1} requires slot index {idx} "
                f"to be declared in metric_mod_indices"
            )
        if slot.get("warp_mode") is not None and slot["warp_mode"] not in _WARP_MODE_MAP:
            raise PocketError(
                f"Unsupported warp_mode {slot['warp_mode']!r}; expected one of {tuple(_WARP_MODE_MAP)}"
            )
        _validate_freq_cuts(slot.get("hpf_cuts"), "hpf_cuts")
        _validate_freq_cuts(slot.get("lpf_cuts"), "lpf_cuts")
        _validate_mid_gain_spec(slot.get("mid_gain_db"), "mid_gain_db")
        _validate_send_throw_spec(slot.get("reverb_throw"), "reverb_throw")
        _validate_send_throw_spec(slot.get("delay_throw"), "delay_throw")
        dur_b = float(slot["duration_beats"])
        gap_b = float(slot.get("gap_before_beats", 0.0) or 0.0) if idx > 0 else 0.0
        if gap_b < 0.0 or not math.isfinite(gap_b):
            raise PocketError(f"gap_before_beats on slot {idx + 1} must be >= 0")
        ov_p = float(slot.get("overlap_from_prev", 0.0) or 0.0) if idx > 0 else 0.0
        if gap_b > 0.0 and ov_p > 0.0:
            raise PocketError(f"Slot {idx + 1} cannot set both gap_before_beats > 0 and overlap_from_prev > 0")
        st_b = 0.0 if idx == 0 else max(0.0, pre_cur_end + gap_b - ov_p)
        en_b = st_b + dur_b
        pre_slot_starts.append((st_b, en_b))
        pre_cur_end = en_b

    if aux_clips is not None:
        if not isinstance(aux_clips, list):
            raise PocketError("aux_clips must be a list of clip descriptors")
        for a_clip in aux_clips:
            if a_clip.get("warp_mode") is not None and a_clip["warp_mode"] not in _WARP_MODE_MAP:
                raise PocketError(
                    f"Unsupported warp_mode {a_clip['warp_mode']!r}; expected one of {tuple(_WARP_MODE_MAP)}"
                )
            _validate_freq_cuts(a_clip.get("hpf_cuts"), "aux_clips.hpf_cuts")
            _validate_freq_cuts(a_clip.get("lpf_cuts"), "aux_clips.lpf_cuts")
            _validate_mid_gain_spec(a_clip.get("mid_gain_db"), "aux_clips.mid_gain_db")
            _validate_send_throw_spec(a_clip.get("reverb_throw"), "aux_clips.reverb_throw")
            _validate_send_throw_spec(a_clip.get("delay_throw"), "aux_clips.delay_throw")
            _validate_duck_main_mids_db(a_clip.get("duck_main_mids_db"))
        _validate_aux_lane_overlaps(aux_clips)

    resolved_targets_db: list[float] | None = None
    if loudness_mode == "headroom_contour":
        if target_lufs_curve is None:
            resolved_targets_db = [_DEFAULT_HEADROOM_TARGET_DB] * len(slots)
        elif type(target_lufs_curve) in (int, float) and math.isfinite(target_lufs_curve):
            if not -36.0 <= float(target_lufs_curve) <= -6.0:
                raise PocketError("target_lufs_curve scalar must be in [-36.0, -6.0]")
            resolved_targets_db = [float(target_lufs_curve)] * len(slots)
        elif isinstance(target_lufs_curve, list) and len(target_lufs_curve) == len(slots):
            resolved_targets_db = []
            for v in target_lufs_curve:
                if type(v) not in (int, float) or not math.isfinite(v) or not -36.0 <= float(v) <= -6.0:
                    raise PocketError("target_lufs_curve entries must be finite numbers in [-36.0, -6.0]")
                resolved_targets_db.append(float(v))
        else:
            raise PocketError("target_lufs_curve must be None, a float, or a list matching len(slots)")

    validated_tempo_curve: list[tuple[float, float]] | None = None
    if tempo_curve is not None:
        if not isinstance(tempo_curve, list) or not tempo_curve:
            raise PocketError("tempo_curve must be a nonempty list of [arr_beat, bpm] pairs")
        validated_tempo_curve = []
        for pair in tempo_curve:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise PocketError("tempo_curve entries must be [arr_beat, bpm] pairs")
            t_b, t_bpm = float(pair[0]), float(pair[1])
            if not (math.isfinite(t_b) and t_b >= 0.0 and math.isfinite(t_bpm) and 20.0 <= t_bpm <= 400.0):
                raise PocketError("tempo_curve entries require beat >= 0 and bpm in [20, 400]")
            validated_tempo_curve.append((t_b, t_bpm))
        _validate_tempo_curve_rules(slots, pre_slot_starts, float(tempo_bpm), validated_tempo_curve, mod_set, coupled_set)

    template_path = Path(template_als_path).expanduser().resolve()
    if not template_path.is_file():
        raise PocketError("template_als_path does not exist")
    dest = Path(output_dir).expanduser().resolve()
    if dest.exists():
        raise PocketError("set_build_als output_dir already exists; choose a new directory")

    with gzip.open(template_path, "rb") as gz_in:
        raw_xml = gz_in.read()
    root = ET.fromstring(raw_xml)
    audio_tracks = root.findall(".//Tracks/AudioTrack")
    if len(audio_tracks) < 2:
        raise PocketError("Template ALS must contain at least two AudioTrack elements (Deck A and Deck B)")
    lane_map = {"A": audio_tracks[0], "B": audio_tracks[1]}
    if len(audio_tracks) >= 3:
        lane_map["aux"] = audio_tracks[2]
    if len(audio_tracks) >= 4:
        lane_map["vocals"] = audio_tracks[3]

    # Validate & configure BassMono and ReturnTrack FX before mutating filesystem.
    _configure_bass_mono_and_returns(root, lane_map, validated_bass_mono_hz, return_fx)

    template_clip = copy.deepcopy(
        lane_map["A"].find("./DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events/AudioClip")
    )
    if template_clip is None:
        raise PocketError("Template ALS Deck A must contain a template AudioClip")

    # Prepare new collected project directory structure.
    samples_dir = dest / "Samples" / "Imported"
    project_info = dest / "Ableton Project Info"
    samples_dir.mkdir(parents=True, exist_ok=False)
    project_info.mkdir(parents=True, exist_ok=False)
    (project_info / "Project8_1.cfg").write_text("", encoding="utf-8")

    sanitized_refs = _sanitize_template_filerefs(root, str(dest))
    for tr in lane_map.values():
        ev = tr.find("./DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events")
        if ev is not None:
            for c in list(ev):
                ev.remove(c)
        envs = tr.find("./AutomationEnvelopes/Envelopes")
        if envs is not None:
            for e in list(envs):
                envs.remove(e)

    targets = {key: _resolve_track_targets(tr) for key, tr in lane_map.items()}
    vol_pts = {key: [(0.0, 0.85 if key == "A" else 0.0)] for key in lane_map}
    hp_pts = {key: [(0.0, _DEFAULT_EQ8_HPF if key != "B" else _HANDOFF_HPF)] for key in lane_map}
    low_mid_pts = {key: [(0.0, 0.0)] for key in lane_map}
    mid_pts = {key: [(0.0, 0.0)] for key in lane_map}
    hi_pts = {key: [(0.0, 0.0 if key != "B" else -6.0)] for key in lane_map}
    lp_pts = {key: [(0.0, _DEFAULT_EQ8_LPF)] for key in lane_map}
    rev_pts = {key: [(0.0, 0.0)] for key in lane_map}
    del_pts = {key: [(0.0, 0.0)] for key in lane_map}
    mute_pulses: dict[str, list[tuple[float, float]]] = {key: [] for key in lane_map}

    cur_end = 0.0
    placed_slots = []
    collected_media = {}
    all_collisions = []
    loudness_staging = []
    tempo_fold_warnings = []
    sequencing_warnings = []
    subdivision_pivot_count = 0
    clip_id = 1000

    for idx, slot in enumerate(slots):
        deck = slot.get("deck", "A" if idx % 2 == 0 else "B")
        explicit_mode = slot.get("transition_mode")
        mode = explicit_mode if explicit_mode is not None else "sculpt"
        src_path = Path(_text(slot.get("source_path"), "source_path")).expanduser().resolve()
        asset = identify_audio(src_path)
        label = slot.get("label", src_path.stem)
        dur_beats = float(slot["duration_beats"])
        gap_before_beats = float(slot.get("gap_before_beats", 0.0) or 0.0) if idx > 0 else 0.0
        overlap_prev = float(slot.get("overlap_from_prev", 0.0) or 0.0) if idx > 0 else 0.0
        default_swap = (
            float(round((overlap_prev / 2.0) / 4.0) * 4.0) if overlap_prev >= 8.0 else overlap_prev / 2.0
        )
        swap_beats = float(slot.get("swap_beats", default_swap)) if overlap_prev > 0 else 0.0
        src_start_sec = float(slot.get("source_start_sec", 0.0))
        native_bpm = float(slot.get("native_bpm", tempo_bpm))
        allow_loop = bool(slot.get("allow_loop", False))
        warp_mode = slot.get("warp_mode")
        skip_aural_resnap = bool(slot.get("skip_aural_resnap", False))

        if slot.get("gain_linear") is not None:
            gain_linear = float(slot["gain_linear"])
        elif loudness_mode == "headroom_contour" and resolved_targets_db is not None:
            next_ov = (
                float(slots[idx + 1].get("overlap_from_prev", 0.0) or 0.0)
                if (idx + 1) < len(slots)
                else 0.0
            )
            gain_linear, stage_info = _compute_headroom_gain_linear(
                str(src_path),
                src_start_sec,
                dur_beats,
                native_bpm,
                resolved_targets_db[idx],
                overlap_in_beats=overlap_prev,
                overlap_out_beats=next_ov,
            )
            loudness_staging.append({"slot": idx + 1, "label": label, **stage_info})
        else:
            gain_linear = 0.85

        hpf_cuts = _validate_freq_cuts(slot.get("hpf_cuts"), "hpf_cuts")
        lpf_cuts = _validate_freq_cuts(slot.get("lpf_cuts"), "lpf_cuts")
        slot_mid_spec = copy.deepcopy(slot.get("mid_gain_db"))
        slot_rev_throw = copy.deepcopy(slot.get("reverb_throw"))
        slot_del_throw = copy.deepcopy(slot.get("delay_throw"))
        metric_mod_cue = copy.deepcopy(slot.get("metric_mod_cue"))

        # Check automated HPF cuts against detected low-end dropouts before writing clips.
        dropouts = _load_dropouts_sec(slot)
        collisions = _check_breakdown_collisions(
            label, src_start_sec, native_bpm, hpf_cuts, dropouts, allow_breakdown_collision
        )
        all_collisions.extend(collisions)

        # IMP-27: 4-bar percussive autocorrelation fold check & IMP-29 groove-feel diagnostics.
        scan_dur = min(36.0, max(2.0, dur_beats * (60.0 / max(native_bpm, 1.0))))
        fold_check = check_tempo_fold_sanity(str(src_path), native_bpm, start_sec=src_start_sec, duration_sec=scan_dur)
        if fold_check.get("fold_warning"):
            warn_entry = {"slot_index": idx + 1, "label": label, **fold_check}
            tempo_fold_warnings.append(warn_entry)
            if strict_tempo_fold_check:
                raise PocketError(
                    f"IMP-27 tempo fold mismatch on slot {idx + 1} ({label!r}): declared {native_bpm:.2f} BPM "
                    f"but 4-bar autocorrelation favors {fold_check['suggested_bpm']:.2f} BPM "
                    f"(ratio={fold_check['best_ratio']})"
                )

        # Resolve optional multi-point beat-locked WarpMarkers from explicit markers or aural_path.
        # IMP-35: When explicit warp_markers or skip_aural_resnap=True is set, NEVER re-snap to a fresh .aural grid.
        clip_warps: list[tuple[float, float]] | None = None
        warp_resid_ms: float | None = None
        grid_origin_s = 0.0
        if (
            studio_grid_lock
            and slot.get("warp_markers") is None
            and not slot.get("free_time_unwarped")
            and not slot.get("pre_locked_dubplate")
        ):
            locked_slot = lock_slot_studio_grid(
                {**slot, "source_path": str(src_path), "native_bpm": native_bpm, "source_start_sec": src_start_sec},
                true_bpm=native_bpm,
            )
            if locked_slot.get("warp_markers") is not None:
                clip_warps = _validate_warp_markers(locked_slot["warp_markers"])
                src_start_sec = float(locked_slot["source_start_sec"])
                grid_origin_s = clip_warps[0][0]
                skip_aural_resnap = True
        elif slot.get("warp_markers") is not None:
            clip_warps = _validate_warp_markers(slot["warp_markers"])
            grid_origin_s = clip_warps[0][0]
        elif not skip_aural_resnap and multi_warp and zero_phase_lock:
            slot_step = slot.get("step_beats", warp_step_beats)
            sb_int = 16 if slot_step == "auto" else int(slot_step)
            w_info = compute_zero_phase_grid_lock(
                str(src_path),
                nominal_bpm=native_bpm,
                step_beats=sb_int,
                snap_backbeat=snap_backbeat,
                quantize_step_beats=slot.get("quantize_step_beats"),
                quantize_spans_sec=slot.get("quantize_spans_sec"),
            )
            clip_warps = [(float(s), float(b)) for s, b in w_info["warp_markers"]]
            warp_resid_ms = w_info["median_locked_residual_ms"]
            native_bpm = float(w_info["bpm"])
            grid_origin_s = float(w_info.get("origin_seconds", 0.0))
        elif not skip_aural_resnap and multi_warp and slot.get("aural_path"):
            slot_step = slot.get("step_beats", warp_step_beats)
            w_info = compute_beat_locked_warps(
                str(Path(slot["aural_path"]).expanduser().resolve()),
                nominal_bpm=native_bpm,
                step_beats=slot_step,
                snap_backbeat=snap_backbeat,
            )
            clip_warps = [(float(s), float(b)) for s, b in w_info["warp_markers"]]
            warp_resid_ms = w_info["median_locked_residual_ms"]
            grid_origin_s = float(w_info.get("origin_seconds", 0.0))

        # Guard against auto-lock skipping valid leading beats [src_start_sec, first_s) when exact duration fits.
        if slot.get("warp_markers") is None and clip_warps and not allow_loop:
            sec_per_beat = 60.0 / max(native_bpm, 1.0)
            max_sec = asset["frames"] / max(float(asset["sample_rate"]), 1.0)
            first_s = clip_warps[0][0]
            if (
                first_s > src_start_sec + 1e-4
                and (src_start_sec + dur_beats * sec_per_beat) <= max_sec + 0.03
            ):
                max_b_cur = _sec_to_beat_on_markers(max_sec, clip_warps)
                raw_b_cur = max(0.0, _sec_to_beat_on_markers(src_start_sec, clip_warps))
                if (raw_b_cur + dur_beats) > max_b_cur + 0.05:
                    raw_lead = (first_s - src_start_sec) / sec_per_beat
                    k_int = max(1, round(raw_lead))
                    if abs(raw_lead - k_int) <= 0.12 and (max_b_cur + k_int) >= dur_beats - 0.04:
                        pre_s = max(float(src_start_sec), first_s - k_int * sec_per_beat)
                        shift_b = float(k_int)
                    else:
                        pre_s = float(src_start_sec)
                        shift_b = round(raw_lead, 6)
                    if shift_b > 1e-6 and first_s > pre_s + 1e-6:
                        clip_warps = [(pre_s, 0.0)] + [(s, round(b + shift_b, 6)) for s, b in clip_warps]
                        grid_origin_s = pre_s

        groove_profile = analyze_groove_feel(
            str(src_path),
            native_bpm,
            start_sec=src_start_sec,
            duration_sec=scan_dur,
            origin_sec=grid_origin_s,
        )
        parity_info = verify_bar1_beat1_parity(
            str(src_path),
            native_bpm,
            origin_sec=grid_origin_s,
            start_sec=src_start_sec,
            scan_sec=min(24.0, scan_dur),
        )

        # IMP-32: Two-sided subdivision_pivot auto-trigger ONLY when one side <= 0.36 and other >= 0.56.
        if idx > 0 and overlap_prev > 0:
            prev_tri = float((placed_slots[-1].get("groove_profile") or {}).get("triplet_ratio", 0.5))
            cur_tri = float(groove_profile["triplet_ratio"])
            two_sided_mismatch = (prev_tri <= 0.36 and cur_tri >= 0.56) or (
                cur_tri <= 0.36 and prev_tri >= 0.56
            )
            if mode == "auto" or (explicit_mode is None and auto_subdivision_pivot and two_sided_mismatch):
                mode = "subdivision_pivot" if two_sided_mismatch else "sculpt"
        elif mode == "auto":
            mode = "sculpt"

        if mode == "subdivision_pivot":
            subdivision_pivot_count += 1

        # Collect source audio into Samples/Imported (byte-for-byte preserve or opt-in wav24).
        slot_fmt = slot.get("staging_audio_format", staging_audio_format)
        dst_sample, media_entry = _stage_media_file(
            src_path, samples_dir, asset, slot_fmt, staging_mode=staging_mode
        )
        collected_name = dst_sample.name
        collected_media[collected_name] = media_entry

        start_b = 0.0 if idx == 0 else max(0.0, cur_end + gap_before_beats - overlap_prev)
        end_b = start_b + dur_beats
        if (
            validated_tempo_curve
            and not bool(slot.get("allow_portal_speed_ramp", False))
            and not bool(slot.get("free_time_unwarped", False))
        ):
            portal_steps = _find_portal_steps_inside_slot(start_b, end_b, validated_tempo_curve)
            if portal_steps:
                max_sec_portal = asset["frames"] / max(float(asset["sample_rate"]), 1.0)
                applied_portal_steps = 0
                for piv_arr_b, portal_bpm_pre, portal_bpm_post in portal_steps:
                    # Skip if this step is the incoming slot's own delayed swap-beat step matching its native BPM
                    if (
                        idx in mod_set
                        and applied_portal_steps == 0
                        and abs(native_bpm - portal_bpm_post) + 1.0 < abs(native_bpm - portal_bpm_pre)
                    ):
                        continue
                    clip_warps = _rescale_warps_past_portal(
                        clip_warps,
                        src_start_sec=src_start_sec,
                        max_sec=max_sec_portal,
                        native_bpm=native_bpm,
                        pivot_rel_beat=piv_arr_b - start_b,
                        bpm_pre=portal_bpm_pre,
                        bpm_post=portal_bpm_post,
                        check_caller_kink=(applied_portal_steps == 0),
                    )
                    applied_portal_steps += 1
        slot_bar_align = 1 if skip_aural_resnap else int(slot.get("bar_align_beats", bar_align_beats))
        raw_bar_off = slot.get("bar_offset_beats")
        auto_parity_requested = bool(
            raw_bar_off == "auto"
            or (
                auto_bar1_parity
                and raw_bar_off is None
                and slot.get("warp_markers") is None
                and src_start_sec > 0.0
                and slot_bar_align > 1
            )
        )
        if auto_parity_requested:
            locked_s = parity_info.get("locked_bar1_beat1_sec")
            if locked_s is not None and clip_warps and len(clip_warps) >= 2:
                locked_b = _sec_to_beat_on_markers(float(locked_s), clip_warps)
                slot_bar_off = round(locked_b) % slot_bar_align
            elif locked_s is not None:
                locked_b = float(locked_s) / (60.0 / native_bpm)
                slot_bar_off = round(locked_b) % slot_bar_align
            else:
                slot_bar_off = int(parity_info.get("recommended_bar_offset_beats", 0)) % max(1, slot_bar_align)
            parity_info["applied_bar_offset_beats"] = slot_bar_off
        else:
            slot_bar_off = int(raw_bar_off or 0)
            parity_info["applied_bar_offset_beats"] = slot_bar_off
        clip_el, slot_play_meta = _build_clip(
            template_clip,
            clip_id=clip_id,
            sample_path=dst_sample,
            name=label,
            arr_start=start_b,
            arr_end=end_b,
            src_start_sec=src_start_sec,
            native_bpm=native_bpm,
            sample_frames=asset["frames"],
            sample_rate=asset["sample_rate"],
            gain_linear=gain_linear,
            allow_loop=allow_loop,
            warp_markers=clip_warps,
            bar_align_beats=slot_bar_align,
            bar_offset_beats=slot_bar_off,
            warp_mode=warp_mode,
            snap_constant_tempo=auto_parity_requested or (raw_bar_off is not None),
        )
        lane_map[deck].find("./DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events").append(clip_el)
        clip_id += 1

        # Check harmonic compatibility immediately when stem_handoff needs automatic -9 dB mid carve.
        if idx > 0 and overlap_prev > 0 and mode == "stem_handoff":
            prev_slot_meta = placed_slots[-1]
            out_lo_s, out_hi_s = _arr_span_to_source_sec(prev_slot_meta, start_b, min(cur_end, end_b))
            cur_tmp_meta = {
                "arr_start_beat": start_b,
                "loop_start_beat": slot_play_meta["loop_start_beat"],
                "loop_end_beat": slot_play_meta["loop_end_beat"],
                "loop_on": slot_play_meta["loop_on"],
                "warp_markers": slot_play_meta["warp_markers"],
            }
            in_lo_s, in_hi_s = _arr_span_to_source_sec(cur_tmp_meta, start_b, min(cur_end, end_b))
            win_a = compute_audio_span_chroma(str(dest / prev_slot_meta["collected_file"]), out_lo_s, out_hi_s)
            win_b = compute_audio_span_chroma(str(dst_sample), in_lo_s, in_hi_s)
            key_a = win_a["top_key"] if win_a["tonal_salient"] else prev_slot_meta.get("top_key") or win_a["top_key"]
            slot_ch_pre = (
                read_chroma_profile(str(Path(slot["aural_path"]).expanduser().resolve()))
                if slot.get("aural_path")
                else None
            )
            pre_top_k = slot_ch_pre.get("top_key") if isinstance(slot_ch_pre, dict) else None
            key_b = win_b["top_key"] if win_b["tonal_salient"] else pre_top_k or win_b["top_key"]
            if key_a and key_b:
                rel_pre = classify_harmonic_relation(key_a, key_b)
                diss_pre = assess_chroma_dissonance(win_a["pitch_class_profile"], win_b["pitch_class_profile"])
                needs_carve = (
                    rel_pre.get("friction_level") != "consonant"
                    or rel_pre["relation"] in ("semitone_clash", "key_signature_clash")
                    or rel_pre.get("cof_distance", 0) >= 4
                    or diss_pre["acoustic_clash"]
                )
                if needs_carve and slot_mid_spec is None:
                    carve_end = round(swap_beats if swap_beats > 0 else 0.5 * overlap_prev, 3)
                    slot_mid_spec = [{"rel_start_beat": 0.0, "rel_end_beat": carve_end, "gain_db": -9.0}]
                    prev_dur = float(prev_slot_meta["arr_end_beat"]) - float(prev_slot_meta["arr_start_beat"])
                    prev_deck_id = prev_slot_meta["deck"]
                    prev_carve = {
                        "rel_start_beat": round(max(0.0, prev_dur - carve_end), 3),
                        "rel_end_beat": round(prev_dur, 3),
                        "gain_db": -9.0,
                    }
                    prev_mids = list(prev_slot_meta.get("mid_gain_db") or []) if isinstance(prev_slot_meta.get("mid_gain_db"), list) else []
                    prev_mids.append(prev_carve)
                    prev_slot_meta["mid_gain_db"] = prev_mids
                    _append_mid_carves(mid_pts[prev_deck_id], float(prev_slot_meta["arr_start_beat"]), float(prev_slot_meta["arr_end_beat"]), [prev_carve])

        # Parent-anchored volume & EQ8 handoff automation respecting transition_mode + DJ register ownership.
        fin_b = 0.0
        fout_b = float(slot.get("fade_out_beats", 0.0))
        swap_arr_beat = start_b
        # Sparse-intro detection for overlapped entries: hold outgoing deck fuller past swap
        # when incoming overlap opening is >= 4 dB quieter than incoming post-overlap body.
        sparse_intro_meta: dict | None = None
        slot_sparse_hold_enabled = (
            bool(slot["sparse_intro_hold"])
            if slot.get("sparse_intro_hold") is not None
            else sparse_intro_hold
        )
        if (
            idx > 0
            and overlap_prev > 0
            and slot_sparse_hold_enabled
            and mode in ("sculpt", "harmonic_weave", "stem_handoff", "rotary_groove_blend", "breakbeat_quick_blend", "tight_hat_breakbeat")
            and placed_slots[-1].get("fade_out_beats", 0.0) <= 0.0
        ):
            deficit_info = _measure_sparse_intro_deficit_db(
                str(src_path), src_start_sec, overlap_prev, dur_beats, native_bpm
            )
            if deficit_info is not None and deficit_info[2] >= _SPARSE_INTRO_DEFICIT_DB:
                sparse_intro_meta = {
                    "applied": True,
                    "intro_rms_dbfs": round(deficit_info[0], 2),
                    "body_rms_dbfs": round(deficit_info[1], 2),
                    "intro_deficit_db": round(deficit_info[2], 2),
                }
        if mode in ("hardcut", "stark", "chapter_breath"):
            fin_b = float(slot.get("fade_in_beats", 1.0 if mode == "chapter_breath" else 0.0))
            if fin_b > 0:
                vol_pts[deck].extend([(max(0.0, start_b - 0.0625), 0.0), (start_b, 0.0), (start_b + fin_b, 0.85)])
            else:
                vol_pts[deck].extend([(max(0.0, start_b - 0.0625), 0.0), (start_b, 0.85)])
            if fout_b > 0:
                vol_pts[deck].extend([(end_b - fout_b, 0.85), (end_b, 0.0)])
            else:
                vol_pts[deck].append((end_b, 0.85))
            hp_pts[deck].append((start_b, _DEFAULT_EQ8_HPF))
            hi_pts[deck].append((start_b, 0.0))
            if idx > 0:
                prev_deck = placed_slots[-1]["deck"]
                vol_pts[prev_deck] = [(t, v) for t, v in vol_pts[prev_deck] if t < start_b - 0.0625]
                vol_pts[prev_deck].extend([(max(0.0, start_b - 0.0625), 0.85), (start_b, 0.0), (cur_end, 0.0)])
        elif mode == "melodic_cadence_handoff":
            # Zero pitched harmonic clash for slow/melodic/vocal tracks in distant keys:
            # Track A finishes its phrase cleanly; Track B stays silent across Sub/Body/Mid/High
            # until the Beat-1 cadence swap, where Track A exits cleanly and Track B opens 100%.
            sw = start_b + (swap_beats if swap_beats > 0 else 0.5 * overlap_prev)
            swap_arr_beat = sw
            breath = min(2.0, max(0.5, 0.25 * max(overlap_prev, 4.0)))
            vol_pts[deck].extend(
                [(max(0.0, start_b - 0.0625), 0.0), (max(start_b, sw - 0.25), 0.0), (sw, 0.85)]
            )
            if fout_b > 0:
                vol_pts[deck].extend([(end_b - fout_b, 0.85), (end_b, 0.0)])
            else:
                vol_pts[deck].append((end_b, 0.85))
            hp_pts[deck].append((start_b, _DEFAULT_EQ8_HPF))
            hi_pts[deck].append((start_b, 0.0))
            if idx > 0 and overlap_prev > 0:
                prev_deck = placed_slots[-1]["deck"]
                vol_pts[prev_deck] = [(t, v) for t, v in vol_pts[prev_deck] if t < max(start_b, sw - breath)]
                vol_pts[prev_deck].extend(
                    [(max(start_b, sw - breath), 0.85), (sw, 0.0), (cur_end, 0.0)]
                )
        elif mode == "isolator_dub_wash":
            # Rotary-isolator dub-wash genre bridge: strip Track A's low-end while swelling its
            # isolated mids/highs into Return A Reverb + Return B Dotted-8th Delay, then cut dry
            # Track A to 0.0 on the phrase downbeat so Track B emerges smoothly beneath the wet cloud.
            sw = start_b + (swap_beats if swap_beats > 0 else 0.5 * overlap_prev)
            swap_arr_beat = sw
            breath = min(1.5, max(0.5, 0.20 * max(overlap_prev, 4.0)))
            bloom = min(1.5, max(0.5, 0.20 * max(overlap_prev, 4.0)))
            vol_pts[deck].extend(
                [(max(0.0, start_b - 0.0625), 0.0), (sw, 0.0), (min(end_b, sw + bloom), 0.85)]
            )
            if fout_b > 0:
                vol_pts[deck].extend([(end_b - fout_b, 0.85), (end_b, 0.0)])
            else:
                vol_pts[deck].append((end_b, 0.85))
            hp_pts[deck].append((start_b, _DEFAULT_EQ8_HPF))
            hi_pts[deck].append((start_b, 0.0))
            if idx > 0 and overlap_prev > 0:
                prev_deck = placed_slots[-1]["deck"]
                wash_start = max(float(placed_slots[-1]["arr_start_beat"]), min(start_b, sw - min(16.0, max(4.0, overlap_prev))))
                hp_pts[prev_deck].extend(
                    [(max(0.0, wash_start - 0.0625), _DEFAULT_EQ8_HPF), (wash_start, _DEFAULT_EQ8_HPF), (sw, 360.0), (sw + 0.125, _DEFAULT_EQ8_HPF)]
                )
                rev_pts[prev_deck].extend(
                    [(max(0.0, wash_start - 0.0625), 0.0), (wash_start, 0.0), (sw, 0.38), (sw + 0.125, 0.0)]
                )
                del_pts[prev_deck].extend(
                    [(max(0.0, wash_start - 0.0625), 0.0), (wash_start, 0.0), (sw, 0.34), (sw + 0.125, 0.0)]
                )
                vol_pts[prev_deck] = [(t, v) for t, v in vol_pts[prev_deck] if t < max(start_b, sw - breath)]
                vol_pts[prev_deck].extend(
                    [(max(start_b, sw - breath), 0.85), (sw, 0.0), (cur_end, 0.0)]
                )
        elif mode == "harmonic_echo_clear":
            # Early outgoing LPF sweep + low-mid pocket carve + dub throw before Bar-5 swap
            # to resolve semitone/chromatic harmonic clashes cleanly without cutting energy.
            sw = start_b + (swap_beats if swap_beats > 0 else 0.5 * overlap_prev)
            swap_arr_beat = sw
            fin_b = float(slot.get("fade_in_beats", min(4.0, max(1.0, 0.25 * overlap_prev))))
            vol_pts[deck].extend([(max(0.0, start_b - 0.0625), 0.0), (start_b, 0.0), (start_b + fin_b, 0.85)])
            if fout_b > 0:
                vol_pts[deck].extend([(end_b - fout_b, 0.85), (end_b, 0.0)])
            else:
                vol_pts[deck].append((end_b, 0.85))
            hp_pts[deck].extend([(max(0.0, start_b - 0.0625), _DEFAULT_EQ8_HPF), (start_b, _HANDOFF_HPF), (sw - 0.0625, _HANDOFF_HPF), (sw, _DEFAULT_EQ8_HPF)])
            hi_pts[deck].extend([(max(0.0, start_b - 0.0625), 0.0), (start_b, -3.0), (sw, 0.0)])
            if idx > 0 and overlap_prev > 0:
                prev_deck = placed_slots[-1]["deck"]
                lp_pts[prev_deck].extend([
                    (max(0.0, start_b - 0.0625), _DEFAULT_EQ8_LPF),
                    (start_b, _DEFAULT_EQ8_LPF),
                    (sw, 1400.0),
                    (cur_end, 750.0),
                    (cur_end + 0.125, _DEFAULT_EQ8_LPF),
                ])
                low_mid_pts[prev_deck].extend([
                    (max(0.0, start_b - 0.0625), 0.0),
                    (start_b + 1.0, -5.5),
                    (cur_end, -5.5),
                    (cur_end + 0.125, 0.0),
                ])
                rev_pts[prev_deck].extend([(max(0.0, start_b - 0.0625), 0.0), (sw, 0.32), (cur_end, 0.0)])
                del_pts[prev_deck].extend([(max(0.0, start_b - 0.0625), 0.0), (sw, 0.30), (cur_end, 0.0)])
                hp_pts[prev_deck].extend([(max(0.0, sw - 0.0625), _DEFAULT_EQ8_HPF), (sw, _HANDOFF_HPF), (cur_end + 0.125, _DEFAULT_EQ8_HPF)])
                vol_pts[prev_deck] = [(t, v) for t, v in vol_pts[prev_deck] if t < sw]
                vol_pts[prev_deck].extend([(sw, 0.85), (cur_end, 0.0)])
        elif mode == "leadin_mute_drop":
            # Outgoing stays present over incoming, cuts dry via Mute right before incoming drop,
            # then both slam back in on Beat 1 before outgoing fades out cleanly.
            sw = start_b + (swap_beats if swap_beats > 0 else 0.5 * overlap_prev)
            swap_arr_beat = sw
            mute_beats = float(slot.get("leadin_mute_beats", min(4.0, max(1.0, 0.25 * max(overlap_prev, 4.0)))))
            vol_pts[deck].extend([(max(0.0, start_b - 0.0625), 0.0), (start_b, 0.85)])
            if fout_b > 0:
                vol_pts[deck].extend([(end_b - fout_b, 0.85), (end_b, 0.0)])
            else:
                vol_pts[deck].append((end_b, 0.85))
            hp_pts[deck].extend([(max(0.0, start_b - 0.0625), _DEFAULT_EQ8_HPF), (start_b, _HANDOFF_HPF), (sw - 0.0625, _HANDOFF_HPF), (sw, _DEFAULT_EQ8_HPF)])
            hi_pts[deck].append((start_b, 0.0))
            if idx > 0 and overlap_prev > 0:
                prev_deck = placed_slots[-1]["deck"]
                m0 = max(start_b, sw - mute_beats)
                mute_pulses[prev_deck].append((m0, sw))
                hp_pts[prev_deck].extend([(max(0.0, sw - 0.0625), _DEFAULT_EQ8_HPF), (sw, _HANDOFF_HPF), (cur_end + 0.125, _DEFAULT_EQ8_HPF)])
                vol_pts[prev_deck] = [(t, v) for t, v in vol_pts[prev_deck] if t < sw]
                vol_pts[prev_deck].extend([(sw, 0.85), (cur_end, 0.0)])
        elif mode == "build_and_breath":
            # HPF + Reverb + Delay tension build on outgoing deck, then brief dry space before incoming Beat 1.
            build_b = float(slot.get("build_beats", 8.0))
            breath_b = float(slot.get("breath_beats", max(gap_before_beats, 1.0)))
            swap_arr_beat = start_b
            vol_pts[deck].extend([(max(0.0, start_b - 0.0625), 0.0), (start_b, 0.85)])
            if fout_b > 0:
                vol_pts[deck].extend([(end_b - fout_b, 0.85), (end_b, 0.0)])
            else:
                vol_pts[deck].append((end_b, 0.85))
            hp_pts[deck].append((start_b, _DEFAULT_EQ8_HPF))
            hi_pts[deck].append((start_b, 0.0))
            if idx > 0:
                prev_deck = placed_slots[-1]["deck"]
                prev_end = float(placed_slots[-1]["arr_end_beat"])
                dry_cut = max(float(placed_slots[-1]["arr_start_beat"]), start_b - breath_b)
                b0 = max(float(placed_slots[-1]["arr_start_beat"]), dry_cut - build_b)
                hp_pts[prev_deck].extend([(max(0.0, b0 - 0.0625), _DEFAULT_EQ8_HPF), (b0, _DEFAULT_EQ8_HPF), (dry_cut, 480.0), (start_b, _DEFAULT_EQ8_HPF)])
                rev_pts[prev_deck].extend([(max(0.0, b0 - 0.0625), 0.0), (b0, 0.0), (dry_cut, 0.42), (start_b, 0.0)])
                del_pts[prev_deck].extend([(max(0.0, b0 - 0.0625), 0.0), (b0, 0.0), (dry_cut, 0.36), (start_b, 0.0)])
                vol_pts[prev_deck] = [(t, v) for t, v in vol_pts[prev_deck] if t < dry_cut - 0.0625]
                vol_pts[prev_deck].extend([(max(0.0, dry_cut - 0.0625), 0.85), (dry_cut, 0.0), (max(prev_end, start_b), 0.0)])
        elif mode == "echo_tail_breath":
            # Throw final exposed outgoing beats into Ping-Pong Delay + Reverb across gap_before_beats.
            throw_b = float(slot.get("echo_throw_beats", 4.0))
            swap_arr_beat = start_b
            fin_b = float(slot.get("fade_in_beats", 0.5))
            vol_pts[deck].extend([(max(0.0, start_b - 0.0625), 0.0), (start_b, 0.0), (start_b + fin_b, 0.85)])
            if fout_b > 0:
                vol_pts[deck].extend([(end_b - fout_b, 0.85), (end_b, 0.0)])
            else:
                vol_pts[deck].append((end_b, 0.85))
            hp_pts[deck].append((start_b, _DEFAULT_EQ8_HPF))
            hi_pts[deck].append((start_b, 0.0))
            if idx > 0:
                prev_deck = placed_slots[-1]["deck"]
                prev_end = float(placed_slots[-1]["arr_end_beat"])
                t0 = max(float(placed_slots[-1]["arr_start_beat"]), prev_end - throw_b)
                rev_pts[prev_deck].extend([(max(0.0, t0 - 0.0625), 0.0), (t0, 0.0), (prev_end, 0.46), (start_b, 0.0)])
                del_pts[prev_deck].extend([(max(0.0, t0 - 0.0625), 0.0), (t0, 0.0), (prev_end, 0.48), (start_b, 0.0)])
                vol_pts[prev_deck] = [(t, v) for t, v in vol_pts[prev_deck] if t < prev_end - 0.0625]
                vol_pts[prev_deck].extend([(max(0.0, prev_end - 0.0625), 0.85), (prev_end, 0.0), (start_b, 0.0)])
        elif mode == "subdivision_pivot":
            b_mid = start_b + min(8.0, 0.5 * overlap_prev) if overlap_prev >= 8.0 else start_b + 0.5 * overlap_prev
            sw = start_b + (swap_beats if swap_beats > 0 else overlap_prev)
            swap_arr_beat = sw
            # Bars 1-2: incoming silent; Bars 3-4: incoming enters HPF>=240Hz; Bar 5 Beat 1: bass swap + Track A exit
            vol_pts[deck].extend([(max(0.0, start_b - 0.0625), 0.0), (max(start_b, b_mid - 0.125), 0.0), (b_mid, 0.85)])
            if fout_b > 0:
                vol_pts[deck].extend([(end_b - fout_b, 0.85), (end_b, 0.0)])
            else:
                vol_pts[deck].append((end_b, 0.85))
            hp_pts[deck].extend([(max(0.0, start_b - 0.0625), _DEFAULT_EQ8_HPF), (start_b, _HANDOFF_HPF), (sw - 0.0625, _HANDOFF_HPF), (sw, _DEFAULT_EQ8_HPF)])
            hi_pts[deck].extend([(max(0.0, start_b - 0.0625), 0.0), (start_b, -6.0), (b_mid, 0.0)])
            if idx > 0 and overlap_prev > 0:
                prev_deck = placed_slots[-1]["deck"]
                # Darken Track A highs immediately at start_b (> 2.8 kHz -> 0), full exit at sw
                lp_pts[prev_deck].extend([(max(0.0, start_b - 0.0625), _DEFAULT_EQ8_LPF), (start_b, 2000.0), (sw, 2000.0), (sw + 0.125, _DEFAULT_EQ8_LPF)])
                hi_pts[prev_deck].extend([(start_b, -24.0), (sw, -24.0), (sw + 0.125, 0.0)])
                vol_pts[prev_deck] = [(t, v) for t, v in vol_pts[prev_deck] if t < sw - 0.0625]
                vol_pts[prev_deck].extend([(max(0.0, sw - 0.0625), 0.85), (sw, 0.0), (cur_end, 0.0)])
        elif mode == "tight_hat_breakbeat":
            b_mid = start_b + min(8.0, 0.5 * overlap_prev) if overlap_prev >= 8.0 else start_b + 0.5 * overlap_prev
            sw = start_b + (swap_beats if swap_beats > 0 else 0.5 * overlap_prev)
            swap_arr_beat = sw
            fin_b = float(slot.get("fade_in_beats", min(overlap_prev, 8.0) if overlap_prev > 0 else 0.0))
            if fin_b > 0:
                vol_pts[deck].extend([(max(0.0, start_b - 0.125), 0.0), (start_b, 0.0), (start_b + fin_b, 0.85)])
            else:
                vol_pts[deck].append((start_b, 0.85))
            if fout_b > 0:
                vol_pts[deck].extend([(end_b - fout_b, 0.85), (end_b, 0.0)])
            else:
                vol_pts[deck].append((end_b, 0.85))
            hp_pts[deck].extend([(max(0.0, start_b - 0.0625), _DEFAULT_EQ8_HPF), (start_b, _HANDOFF_HPF), (sw - 0.0625, _HANDOFF_HPF), (sw, _DEFAULT_EQ8_HPF)])
            # Hold highs muffled Bars 1-2, gentle preview Bars 3-4, full open after swap Beat-1
            lp_pts[deck].extend([(max(0.0, start_b - 0.0625), _DEFAULT_EQ8_LPF), (start_b, 1800.0), (b_mid, 4200.0), (sw, _DEFAULT_EQ8_LPF)])
            hi_pts[deck].extend([(max(0.0, start_b - 0.0625), 0.0), (start_b, -18.0), (b_mid, -11.0), (sw, 0.0)])
            if slot_mid_spec is None and sw > start_b:
                mid_pts[deck].extend([(max(0.0, start_b - 0.125), 0.0), (start_b, -14.0), (sw - 0.0625, -14.0), (sw, 0.0)])
            if idx > 0 and overlap_prev > 0:
                prev_deck = placed_slots[-1]["deck"]
                if sparse_intro_meta is not None and cur_end > sw:
                    hold_b = sw + 0.5 * (cur_end - sw)
                    sparse_intro_meta["hold_until_beat"] = round(hold_b, 4)
                    hp_pts[prev_deck].extend([(sw - 0.0625, _DEFAULT_EQ8_HPF), (sw, _DEFAULT_EQ8_HPF), (hold_b, _HANDOFF_HPF), (cur_end, 380.0), (cur_end + 0.125, _DEFAULT_EQ8_HPF)])
                    hi_pts[prev_deck].extend([(max(start_b, sw - 4.0), 0.0), (hold_b, -4.5), (cur_end, -10.0), (cur_end + 0.125, 0.0)])
                    if slot_mid_spec is None:
                        mid_pts[prev_deck].extend([(max(0.0, hold_b - 0.0625), 0.0), (hold_b, -14.0), (cur_end, -14.0), (cur_end + 0.125, 0.0)])
                    vol_pts[prev_deck] = [(t, v) for t, v in vol_pts[prev_deck] if t < sw - 0.0625]
                    vol_pts[prev_deck].extend([(sw, 0.85), (hold_b, 0.85), (cur_end, 0.0)])
                else:
                    hp_pts[prev_deck].extend([(sw - 0.0625, _DEFAULT_EQ8_HPF), (sw, _HANDOFF_HPF), (cur_end, 520.0), (cur_end + 0.125, _DEFAULT_EQ8_HPF)])
                    hi_pts[prev_deck].extend([(max(start_b, sw - 4.0), 0.0), (min(cur_end, sw + 4.0), -6.0), (cur_end, -12.0), (cur_end + 0.125, 0.0)])
                    if cur_end > sw and slot_mid_spec is None:
                        mid_pts[prev_deck].extend([(max(0.0, sw - 0.0625), 0.0), (sw, -14.0), (cur_end, -14.0), (cur_end + 0.125, 0.0)])
                    if placed_slots[-1].get("fade_out_beats", 0.0) <= 0.0 and cur_end > sw:
                        vol_pts[prev_deck] = [(t, v) for t, v in vol_pts[prev_deck] if t < sw - 0.0625]
                        vol_pts[prev_deck].extend([(sw, 0.85), (cur_end, 0.0)])
        else:
            # sculpt, harmonic_weave, stem_handoff, rotary_groove_blend, breakbeat_quick_blend
            fin_b = float(
                slot.get(
                    "fade_in_beats",
                    min(overlap_prev, 8.0) if mode in ("harmonic_weave", "stem_handoff") else (swap_beats if swap_beats > 0 else (min(overlap_prev, 16.0) if overlap_prev > 0 else 0.0)),
                )
            )
            if fin_b > 0:
                vol_pts[deck].extend([(max(0.0, start_b - 0.125), 0.0), (start_b, 0.0), (start_b + fin_b, 0.85)])
            else:
                vol_pts[deck].append((start_b, 0.85))
            if fout_b > 0:
                vol_pts[deck].extend([(end_b - fout_b, 0.85), (end_b, 0.0)])
            else:
                vol_pts[deck].append((end_b, 0.85))

            if swap_beats > 0:
                sw = start_b + swap_beats
                swap_arr_beat = sw
                hp_pts[deck].extend([(max(0.0, start_b - 0.0625), _DEFAULT_EQ8_HPF), (start_b, _HANDOFF_HPF), (sw - 0.0625, _HANDOFF_HPF), (sw, _DEFAULT_EQ8_HPF)])
                hi_pts[deck].extend([(max(0.0, start_b - 0.0625), 0.0), (start_b, -4.5), (max(start_b, sw - 4.0), -4.5), (min(end_b, sw + 4.0), 0.0)])
                # DJ register ownership: tuck incoming Mid (-14 dB) until Bar-1 swap if explicit mid_gain_db not set
                if slot_mid_spec is None and mode in ("harmonic_weave", "stem_handoff", "rotary_groove_blend"):
                    mid_pts[deck].extend([(max(0.0, start_b - 0.125), 0.0), (start_b, -14.0), (sw - 0.0625, -14.0), (sw, 0.0)])
            else:
                hp_pts[deck].append((start_b, _DEFAULT_EQ8_HPF))
                hi_pts[deck].append((start_b, 0.0))

            if idx > 0 and overlap_prev > 0:
                prev_deck = placed_slots[-1]["deck"]
                sw = start_b + swap_beats
                if sparse_intro_meta is not None and cur_end > sw:
                    hold_b = sw + 0.5 * (cur_end - sw)
                    sparse_intro_meta["hold_until_beat"] = round(hold_b, 4)
                    hp_pts[prev_deck].extend([(sw - 0.0625, _DEFAULT_EQ8_HPF), (sw, _DEFAULT_EQ8_HPF), (hold_b, _HANDOFF_HPF), (cur_end, 380.0), (cur_end + 0.125, _DEFAULT_EQ8_HPF)])
                    hi_pts[prev_deck].extend([(max(start_b, sw - 4.0), 0.0), (hold_b, -3.5), (cur_end, -7.5), (cur_end + 0.125, 0.0)])
                    if slot_mid_spec is None and mode in ("harmonic_weave", "stem_handoff", "rotary_groove_blend"):
                        mid_pts[prev_deck].extend([(max(0.0, hold_b - 0.0625), 0.0), (hold_b, -14.0), (cur_end, -14.0), (cur_end + 0.125, 0.0)])
                    vol_pts[prev_deck] = [(t, v) for t, v in vol_pts[prev_deck] if t < sw - 0.0625]
                    vol_pts[prev_deck].extend([(sw, 0.85), (hold_b, 0.85), (cur_end, 0.0)])
                else:
                    hp_pts[prev_deck].extend([(sw - 0.0625, _DEFAULT_EQ8_HPF), (sw, _HANDOFF_HPF), (cur_end, 520.0), (cur_end + 0.125, _DEFAULT_EQ8_HPF)])
                    hi_pts[prev_deck].extend([(max(start_b, sw - 4.0), 0.0), (min(cur_end, sw + 4.0), -4.5), (cur_end, -7.5), (cur_end + 0.125, 0.0)])
                    if cur_end > sw and slot_mid_spec is None and mode in ("harmonic_weave", "stem_handoff", "rotary_groove_blend"):
                        mid_pts[prev_deck].extend([(max(0.0, sw - 0.0625), 0.0), (sw, -14.0), (cur_end, -14.0), (cur_end + 0.125, 0.0)])
                    if placed_slots[-1].get("fade_out_beats", 0.0) <= 0.0 and cur_end > sw:
                        vol_pts[prev_deck] = [(t, v) for t, v in vol_pts[prev_deck] if t < sw - 0.0625]
                        vol_pts[prev_deck].extend([(sw, 0.85), (cur_end, 0.0)])

        for cut in hpf_cuts:
            c0 = start_b + float(cut["rel_start_beat"])
            c1 = start_b + float(cut["rel_end_beat"])
            freq = float(cut["freq_hz"])
            hp_pts[deck].extend(
                [(c0 - 0.0625, _DEFAULT_EQ8_HPF), (c0, freq), (c1 - 0.0625, freq), (c1, _DEFAULT_EQ8_HPF)]
            )
        for cut in lpf_cuts:
            c0 = start_b + float(cut["rel_start_beat"])
            c1 = start_b + float(cut["rel_end_beat"])
            freq = float(cut["freq_hz"])
            lp_pts[deck].extend(
                [(max(0.0, c0 - 0.0625), _DEFAULT_EQ8_LPF), (c0, freq), (c1 - 0.0625, freq), (c1, _DEFAULT_EQ8_LPF)]
            )

        _append_mid_carves(mid_pts[deck], start_b, end_b, slot_mid_spec)
        _append_send_throws(rev_pts[deck], start_b, slot_rev_throw)
        _append_send_throws(del_pts[deck], start_b, slot_del_throw)

        low_mid_carve_db = slot.get("low_mid_carve_db")
        if low_mid_carve_db is not None and idx > 0 and overlap_prev > 0:
            lm_db = float(low_mid_carve_db)
            if not math.isfinite(lm_db) or not -15.0 <= lm_db <= 0.0:
                raise PocketError("low_mid_carve_db must be a finite number in [-15.0, 0.0]")
            prev_deck_lm = placed_slots[-1]["deck"]
            low_mid_pts[prev_deck_lm].extend([
                (max(0.0, start_b - 0.0625), 0.0),
                (start_b + min(2.0, 0.25 * overlap_prev), lm_db),
                (cur_end, lm_db),
                (cur_end + 0.125, 0.0),
            ])

        slot_chroma = (
            read_chroma_profile(str(Path(slot["aural_path"]).expanduser().resolve()))
            if slot.get("aural_path")
            else None
        )
        slot_top_key = slot_chroma.get("top_key") if isinstance(slot_chroma, dict) else None
        slot_tonal_conf = slot_chroma.get("tonal_confidence") if isinstance(slot_chroma, dict) else None

        placed_slots.append(
            {
                "index": idx + 1,
                "deck": deck,
                "label": label,
                "transition_mode": mode,
                "arr_start_beat": start_b,
                "arr_end_beat": end_b,
                "source_start_sec": src_start_sec,
                "native_bpm": native_bpm,
                "gain_linear": gain_linear,
                "overlap_from_prev": overlap_prev,
                **({"gap_before_beats": gap_before_beats} if gap_before_beats > 0.0 else {}),
                **({"low_mid_carve_db": float(low_mid_carve_db)} if low_mid_carve_db is not None else {}),
                "swap_beats": swap_beats,
                "swap_arr_beat": swap_arr_beat,
                "fade_in_beats": fin_b,
                "fade_out_beats": fout_b,
                "hpf_cuts": list(hpf_cuts) if hpf_cuts else [],
                "lpf_cuts": list(lpf_cuts) if lpf_cuts else [],
                "mid_gain_db": slot_mid_spec,
                "reverb_throw": slot_rev_throw,
                "delay_throw": slot_del_throw,
                "metric_mod_cue": metric_mod_cue,
                "groove_profile": groove_profile,
                "bar1_parity": parity_info,
                "tempo_fold_check": fold_check,
                "source_sha256": asset["sha256"],
                "collected_file": f"Samples/Imported/{collected_name}",
                "warp_marker_count": len(slot_play_meta["warp_markers"]),
                **slot_play_meta,
                **({"median_locked_residual_ms": warp_resid_ms} if warp_resid_ms is not None else {}),
                **({"top_key": slot_top_key, "tonal_confidence": slot_tonal_conf} if slot_top_key else {}),
                **(
                    {"dub_wash_cymbal_swell": float(slot["dub_wash_cymbal_swell"])}
                    if slot.get("dub_wash_cymbal_swell") is not None
                    else {}
                ),
                **({"free_time_unwarped": True} if slot.get("free_time_unwarped") else {}),
                **({"studio_grid_locked": True} if studio_grid_lock and skip_aural_resnap else {}),
                **({"sparse_intro_hold": sparse_intro_meta} if sparse_intro_meta is not None else {}),
            }
        )
        cur_end = end_b

    # IMP-17 & IMP-22: Pre-build entry/exit & mid-seam energy floor diagnostics.
    energy_diagnostics = _check_seam_energy_floors(placed_slots, dest, strict_energy_floor=strict_energy_floor)

    # IMP-29: Advisory warning when > 25% of transitions trigger subdivision_pivot.
    n_transitions = max(0, len(placed_slots) - 1)
    if n_transitions > 0 and (subdivision_pivot_count / float(n_transitions)) > 0.25:
        sequencing_warnings.append(
            {
                "code": "IMP-29_excessive_subdivision_pivot",
                "subdivision_pivot_count": subdivision_pivot_count,
                "total_transitions": n_transitions,
                "fraction": round(subdivision_pivot_count / float(n_transitions), 4),
                "message": (
                    f"{subdivision_pivot_count}/{n_transitions} transitions ({100.0 * subdivision_pivot_count / n_transitions:.1f}%) "
                    "triggered subdivision_pivot (> 25% threshold); consider clustering tracks into coherent "
                    "straight-4/4 vs broken/triplet groove chapters along a smooth brightness contour."
                ),
            }
        )

    # Place optional 3rd/4th-lane aux & vocals clips.
    placed_aux = []
    if aux_clips is not None:
        for a_idx, a_clip in enumerate(aux_clips):
            lane = a_clip.get("lane", "aux")
            if lane not in ("aux", "vocals"):
                raise PocketError(f"Unsupported aux_clips lane {lane!r}; expected 'aux' or 'vocals'")
            if lane not in lane_map:
                raise PocketError(f"Template ALS does not contain an AudioTrack for lane {lane!r}")
            src_path = Path(_text(a_clip.get("source_path"), "aux_clips.source_path")).expanduser().resolve()
            asset = identify_audio(src_path)
            label = a_clip.get("label", src_path.stem)
            a_start = float(a_clip["arr_start_beat"])
            a_dur = float(a_clip["duration_beats"])
            if a_start < 0.0 or a_dur <= 0.0:
                raise PocketError("aux_clips require arr_start_beat >= 0 and duration_beats > 0")
            a_end = a_start + a_dur
            src_start_sec = float(a_clip.get("source_start_sec", 0.0))
            native_bpm = float(a_clip.get("native_bpm", tempo_bpm))
            allow_loop = bool(a_clip.get("allow_loop", False))
            unwarped = bool(a_clip.get("unwarped", False))
            gain_linear = float(a_clip.get("gain_linear", 0.85))
            a_warp_mode = a_clip.get("warp_mode")
            a_lpf_cuts = _validate_freq_cuts(a_clip.get("lpf_cuts"), "aux_clips.lpf_cuts")
            a_hpf_cuts = _validate_freq_cuts(a_clip.get("hpf_cuts"), "aux_clips.hpf_cuts")
            duck_db = _validate_duck_main_mids_db(a_clip.get("duck_main_mids_db"))
            aux_mid_spec = copy.deepcopy(a_clip.get("mid_gain_db"))
            aux_rev_throw = copy.deepcopy(a_clip.get("reverb_throw"))
            aux_del_throw = copy.deepcopy(a_clip.get("delay_throw"))

            a_warps: list[tuple[float, float]] | None = None
            raw_warps = a_clip.get("relative_warp_markers") or a_clip.get("warp_markers")
            if not unwarped:
                if raw_warps is not None:
                    a_warps = _validate_warp_markers(raw_warps)
                elif multi_warp and a_clip.get("aural_path"):
                    w_info = compute_beat_locked_warps(
                        str(Path(a_clip["aural_path"]).expanduser().resolve()),
                        nominal_bpm=native_bpm,
                        snap_backbeat=snap_backbeat,
                    )
                    a_warps = [(float(s), float(b)) for s, b in w_info["warp_markers"]]

            real_dur_s: float | None = None
            if unwarped:
                real_dur_s = max(
                    0.0,
                    _beat_to_sec_local(a_end, float(tempo_bpm), validated_tempo_curve)
                    - _beat_to_sec_local(a_start, float(tempo_bpm), validated_tempo_curve),
                )

            slot_fmt = a_clip.get("staging_audio_format", staging_audio_format)
            dst_sample, media_entry = _stage_media_file(
                src_path, samples_dir, asset, slot_fmt, staging_mode=staging_mode
            )
            collected_media[dst_sample.name] = media_entry

            clip_el, aux_play_meta = _build_clip(
                template_clip,
                clip_id=clip_id,
                sample_path=dst_sample,
                name=label,
                arr_start=a_start,
                arr_end=a_end,
                src_start_sec=src_start_sec,
                native_bpm=native_bpm,
                sample_frames=asset["frames"],
                sample_rate=asset["sample_rate"],
                gain_linear=gain_linear,
                allow_loop=allow_loop,
                warp_markers=a_warps,
                warp_mode=a_warp_mode,
                is_aux=True,
                is_warped=not unwarped,
                real_duration_sec=real_dur_s,
            )
            lane_map[lane].find("./DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events").append(clip_el)
            clip_id += 1

            fin_b = float(a_clip.get("fade_in_beats", 0.0))
            fout_b = float(a_clip.get("fade_out_beats", 0.0))
            vol_level = float(a_clip.get("volume_linear", 0.85))
            if fin_b > 0:
                vol_pts[lane].extend([(max(0.0, a_start - 0.125), 0.0), (a_start, 0.0), (a_start + fin_b, vol_level)])
            else:
                vol_pts[lane].extend([(max(0.0, a_start - 0.0625), 0.0), (a_start, vol_level)])
            if fout_b > 0:
                vol_pts[lane].extend([(a_end - fout_b, vol_level), (a_end, 0.0)])
            else:
                vol_pts[lane].extend([(a_end, vol_level), (a_end + 0.0625, 0.0)])

            if a_clip.get("hpf_hz") is not None:
                f_hz = float(a_clip["hpf_hz"])
                hp_pts[lane].extend([(max(0.0, a_start - 0.0625), _DEFAULT_EQ8_HPF), (a_start, f_hz), (a_end, f_hz)])
            if a_clip.get("lpf_hz") is not None:
                f_hz = float(a_clip["lpf_hz"])
                lp_pts[lane].extend([(max(0.0, a_start - 0.0625), _DEFAULT_EQ8_LPF), (a_start, f_hz), (a_end, f_hz)])
            for cut in a_hpf_cuts:
                c0 = a_start + float(cut["rel_start_beat"])
                c1 = a_start + float(cut["rel_end_beat"])
                freq = float(cut["freq_hz"])
                hp_pts[lane].extend(
                    [(max(0.0, c0 - 0.0625), _DEFAULT_EQ8_HPF), (c0, freq), (c1 - 0.0625, freq), (c1, _DEFAULT_EQ8_HPF)]
                )
            for cut in a_lpf_cuts:
                c0 = a_start + float(cut["rel_start_beat"])
                c1 = a_start + float(cut["rel_end_beat"])
                freq = float(cut["freq_hz"])
                lp_pts[lane].extend(
                    [(max(0.0, c0 - 0.0625), _DEFAULT_EQ8_LPF), (c0, freq), (c1 - 0.0625, freq), (c1, _DEFAULT_EQ8_LPF)]
                )
            _append_mid_carves(mid_pts[lane], a_start, a_end, aux_mid_spec)
            _append_send_throws(rev_pts[lane], a_start, aux_rev_throw)
            _append_send_throws(del_pts[lane], a_start, aux_del_throw)

            # IMP-08: Auto-generate main-deck EQ8 mid-carve envelopes when duck_main_mids_db is specified.
            if duck_db is not None:
                for s_obj in placed_slots:
                    ov0 = max(a_start, float(s_obj["arr_start_beat"]))
                    ov1 = min(a_end, float(s_obj["arr_end_beat"]))
                    if ov1 > ov0:
                        _append_mid_carves(mid_pts[s_obj["deck"]], ov0, ov1, duck_db)

            aux_chroma = (
                read_chroma_profile(str(Path(a_clip["aural_path"]).expanduser().resolve()))
                if a_clip.get("aural_path")
                else None
            )
            aux_top_key = aux_chroma.get("top_key") if isinstance(aux_chroma, dict) else None
            aux_tonal_conf = aux_chroma.get("tonal_confidence") if isinstance(aux_chroma, dict) else None

            placed_aux.append(
                {
                    "index": a_idx + 1,
                    "lane": lane,
                    "label": label,
                    "arr_start_beat": a_start,
                    "arr_end_beat": a_end,
                    "source_start_sec": src_start_sec,
                    "native_bpm": native_bpm,
                    "unwarped": unwarped,
                    "allow_loop": allow_loop,
                    "gain_linear": gain_linear,
                    "volume_linear": vol_level,
                    "fade_in_beats": fin_b,
                    "fade_out_beats": fout_b,
                    "hpf_hz": float(a_clip["hpf_hz"]) if a_clip.get("hpf_hz") is not None else None,
                    "lpf_hz": float(a_clip["lpf_hz"]) if a_clip.get("lpf_hz") is not None else None,
                    "hpf_cuts": list(a_hpf_cuts) if a_hpf_cuts else [],
                    "lpf_cuts": list(a_lpf_cuts) if a_lpf_cuts else [],
                    "duck_main_mids_db": duck_db,
                    "mid_gain_db": aux_mid_spec,
                    "reverb_throw": aux_rev_throw,
                    "delay_throw": aux_del_throw,
                    "source_sha256": asset["sha256"],
                    "collected_file": f"Samples/Imported/{dst_sample.name}",
                    "warp_marker_count": len(aux_play_meta["warp_markers"]),
                    **aux_play_meta,
                    **({"top_key": aux_top_key, "tonal_confidence": aux_tonal_conf} if aux_top_key else {}),
                }
            )
            cur_end = max(cur_end, a_end)

    for key, tr in lane_map.items():
        if targets[key]["vol"] and len(vol_pts[key]) > 0:
            _set_envelope_points(tr, targets[key]["vol"], vol_pts[key])
        if targets[key]["hp_freq"] and len(hp_pts[key]) > 0:
            _set_envelope_points(tr, targets[key]["hp_freq"], hp_pts[key])
        if targets[key].get("low_mid_gain") and len(low_mid_pts[key]) > 1:
            _set_envelope_points(tr, targets[key]["low_mid_gain"], low_mid_pts[key])
        if targets[key]["mid_gain"] and len(mid_pts[key]) > 1:
            _set_envelope_points(tr, targets[key]["mid_gain"], mid_pts[key])
        if targets[key]["hi_gain"] and len(hi_pts[key]) > 0:
            _set_envelope_points(tr, targets[key]["hi_gain"], hi_pts[key])
        if targets[key].get("lp_freq") and len(lp_pts[key]) > 1:
            _set_envelope_points(tr, targets[key]["lp_freq"], lp_pts[key])
        if targets[key]["send_reverb"] and len(rev_pts[key]) > 1:
            _set_envelope_points(tr, targets[key]["send_reverb"], rev_pts[key])
        if targets[key]["send_delay"] and len(del_pts[key]) > 1:
            _set_envelope_points(tr, targets[key]["send_delay"], del_pts[key])
        if targets[key].get("mute") and mute_pulses[key]:
            merge_bool_pulses(tr, targets[key]["mute"], mute_pulses[key], end_beat=cur_end)

    mt = root.find(".//MainTrack")
    if mt is not None:
        if mt.find(".//Tempo/Manual") is not None:
            mt.find(".//Tempo/Manual").attrib["Value"] = f"{tempo_bpm:.6f}"
        if validated_tempo_curve is not None:
            tempo_target = mt.find(".//Tempo/AutomationTarget")
            if tempo_target is not None:
                _set_envelope_points(mt, tempo_target.attrib["Id"], validated_tempo_curve)

    # Ensure LiveSet/NextPointeeId has >= 10000 headroom over all XML IDs so Live 12 never flags ID collisions.
    max_any_id = 0
    for el in root.iter():
        raw_id = el.attrib.get("Id")
        if raw_id is not None:
            try:
                iv = int(raw_id)
                max_any_id = max(max_any_id, iv)
            except ValueError:
                pass
    live_set_el = root.find("LiveSet")
    if live_set_el is not None:
        np_el = live_set_el.find("NextPointeeId")
        target_next_pid = max_any_id + 10000
        if np_el is None:
            np_el = ET.Element("NextPointeeId", {"Value": str(target_next_pid)})
            live_set_el.insert(0, np_el)
        else:
            try:
                cur_np = int(np_el.attrib.get("Value", "0"))
            except ValueError:
                cur_np = 0
            np_el.attrib["Value"] = str(max(cur_np, target_next_pid))

    als_path = dest / f"{project_name}.als"
    xml_bytes = b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8")
    with gzip.open(als_path, "wb") as gz:
        gz.write(xml_bytes)

    als_sha = sha256_file(als_path)
    # Round-trip validation through Pocket's Thread inspector and Live 12 structural integrity gates.
    thread_map = inspect_set(str(als_path))
    has_coupled_ramp = any(bool(s.get("coupled_ramp")) for s in slots)
    als_integrity = validate_als_integrity(
        str(als_path),
        strict_devices=False,
        check_tempo_drift=not (bool(mod_set) or bool(coupled_set) or has_coupled_ramp),
    )
    if not als_integrity["passed"]:
        raise PocketError(
            f"Generated .als failed structural integrity validation: {als_integrity['errors'][:3]}"
        )

    def _instantaneous_bpm(b_q: float) -> float:
        if not validated_tempo_curve:
            return float(tempo_bpm)
        if b_q <= validated_tempo_curve[0][0]:
            return float(validated_tempo_curve[0][1])
        for (b0, t0), (b1, t1) in itertools.pairwise(validated_tempo_curve):
            if b_q <= b1:
                if b1 <= b0:
                    return float(t1)
                return float(t0 + (t1 - t0) * ((b_q - b0) / (b1 - b0)))
        return float(validated_tempo_curve[-1][1])

    harmonic_transitions: list[dict] = []
    vocal_cutoff_warnings: list[dict] = []
    for idx in range(len(placed_slots) - 1):
        s_out = placed_slots[idx]
        s_in = placed_slots[idx + 1]
        ov_start = float(s_in["arr_start_beat"])
        ov_end = float(s_out["arr_end_beat"])
        mode = s_in["transition_mode"]
        sw_beat = float(s_in.get("swap_arr_beat", 0.5 * (ov_start + max(ov_start, ov_end))))
        if mode in ("hardcut", "stark", "chapter_breath") or ov_end <= ov_start:
            out_lo, out_hi = _arr_span_to_source_sec(s_out, max(s_out["arr_start_beat"], ov_start - 8.0), ov_start)
            in_lo, in_hi = _arr_span_to_source_sec(s_in, ov_start, min(s_in["arr_end_beat"], ov_start + 8.0))
            bpm_ov = _instantaneous_bpm(ov_start)
            cut_beat_for_vox = ov_start
        else:
            out_lo, out_hi = _arr_span_to_source_sec(s_out, ov_start, ov_end)
            in_lo, in_hi = _arr_span_to_source_sec(s_in, ov_start, ov_end)
            bpm_ov = _instantaneous_bpm(0.5 * (ov_start + ov_end))
            cut_beat_for_vox = sw_beat

        src_out_path = str(dest / s_out["collected_file"])
        src_in_path = str(dest / s_in["collected_file"])
        win_a = compute_audio_span_chroma(src_out_path, out_lo, out_hi)
        win_b = compute_audio_span_chroma(src_in_path, in_lo, in_hi)
        hi_a = measure_upper_band_tonality(src_out_path, out_lo, out_hi)
        hi_b = measure_upper_band_tonality(src_in_path, in_lo, in_hi)

        # Varispeed pitch-shift exposure (cents) if decoded without time-varying pitch-lock.
        nbpm_a = max(float(s_out.get("native_bpm", tempo_bpm)), 1.0)
        nbpm_b = max(float(s_in.get("native_bpm", tempo_bpm)), 1.0)
        shift_cents_a = round(1200.0 * math.log2(max(bpm_ov, 1.0) / nbpm_a), 2)
        shift_cents_b = round(1200.0 * math.log2(max(bpm_ov, 1.0) / nbpm_b), 2)
        microtonal_detune_warning = bool(
            ov_end > ov_start
            and (win_a["tonal_salient"] or win_b["tonal_salient"])
            and (abs(shift_cents_a) >= 15.0 or abs(shift_cents_b) >= 15.0)
        )

        # Vocal cutoff check at outgoing swap/exit beat (mapped independently across loop boundaries)
        cut_src_sec = _arr_beat_to_source_sec(s_out, cut_beat_for_vox)
        body_lo_s, body_hi_s = _arr_span_to_source_sec(s_out, float(s_out["arr_start_beat"]), float(s_out["arr_end_beat"]))
        vox_chk = detect_vocal_cutoff_risk(
            src_out_path,
            cut_sec=cut_src_sec,
            body_start_sec=body_lo_s,
            body_end_sec=body_hi_s,
        )
        if vox_chk["vocal_cutoff_risk"]:
            vocal_cutoff_warnings.append(
                {
                    "transition_id": f"T{idx + 1:02d}",
                    "outgoing_slot_index": s_out["index"],
                    "outgoing_label": s_out["label"],
                    "cut_arr_beat": round(cut_beat_for_vox, 3),
                    **vox_chk,
                }
            )

        eff_key_a = win_a["top_key"] if win_a["tonal_salient"] else (s_out.get("top_key") or win_a["top_key"])
        eff_key_b = win_b["top_key"] if win_b["tonal_salient"] else (s_in.get("top_key") or win_b["top_key"])
        if eff_key_a and eff_key_b:
            rel = classify_harmonic_relation(eff_key_a, eff_key_b)
            diss = assess_chroma_dissonance(win_a["pitch_class_profile"], win_b["pitch_class_profile"])
            diss_varispeed = assess_chroma_dissonance(
                win_a["pitch_class_profile"],
                win_b["pitch_class_profile"],
                shift_cents_a=shift_cents_a,
                shift_cents_b=shift_cents_b,
            )
            has_harmonic_conflict = bool(
                rel["relation"] in ("semitone_clash", "key_signature_clash")
                or (rel.get("cof_distance", 0) >= 4 and rel.get("semitone_distance", 0) != 6)
                or diss["acoustic_clash"]
            )
            overlapping_pitched_mode = (
                ov_end > ov_start
                and mode not in ("hardcut", "stark", "chapter_breath", "melodic_cadence_handoff", "isolator_dub_wash")
            )
            audible_clash = bool(
                overlapping_pitched_mode
                and win_a["tonal_salient"]
                and win_b["tonal_salient"]
                and has_harmonic_conflict
            )
            melodic_high_band_clash_risk = bool(
                audible_clash and (hi_a["melodic_upper_band"] or hi_b["melodic_upper_band"])
            )
            recommended_mode = (
                "melodic_cadence_handoff"
                if melodic_high_band_clash_risk
                else ("stem_handoff" if audible_clash else mode)
            )
            harmonic_transitions.append(
                {
                    "transition_id": f"T{idx + 1:02d}",
                    "outgoing_label": s_out["label"],
                    "incoming_label": s_in["label"],
                    "transition_mode": mode,
                    "whole_key_a": s_out.get("top_key"),
                    "whole_key_b": s_in.get("top_key"),
                    "window_key_a": win_a["top_key"],
                    "window_confidence_a": win_a["tonal_confidence"],
                    "window_tonal_dbfs_a": win_a["tonal_rms_dbfs"],
                    "window_salient_a": win_a["tonal_salient"],
                    "window_key_b": win_b["top_key"],
                    "window_confidence_b": win_b["tonal_confidence"],
                    "window_tonal_dbfs_b": win_b["tonal_rms_dbfs"],
                    "window_salient_b": win_b["tonal_salient"],
                    "upper_band_tonality_a": hi_a["upper_band_tonality"],
                    "upper_band_tonality_b": hi_b["upper_band_tonality"],
                    "melodic_upper_band_a": hi_a["melodic_upper_band"],
                    "melodic_upper_band_b": hi_b["melodic_upper_band"],
                    "varispeed_pitch_shift_cents_a": shift_cents_a,
                    "varispeed_pitch_shift_cents_b": shift_cents_b,
                    "microtonal_detune_warning": microtonal_detune_warning,
                    "acoustic_dissonance": diss,
                    "varispeed_dissonance": diss_varispeed,
                    "audible_clash": audible_clash,
                    "melodic_high_band_clash_risk": melodic_high_band_clash_risk,
                    "recommended_transition_mode": recommended_mode,
                    "vocal_cutoff_risk": vox_chk["vocal_cutoff_risk"],
                    **rel,
                }
            )

    aux_harmonic_pairings: list[dict] = []
    for a_obj in placed_aux:
        if a_obj.get("unwarped"):
            a_lo_s = float(a_obj.get("source_start_sec", 0.0))
            real_span_s = max(
                0.5,
                _beat_to_sec_local(float(a_obj["arr_end_beat"]), float(tempo_bpm), validated_tempo_curve)
                - _beat_to_sec_local(float(a_obj["arr_start_beat"]), float(tempo_bpm), validated_tempo_curve),
            )
            a_hi_s = a_lo_s + real_span_s
        else:
            a_lo_s, a_hi_s = _arr_span_to_source_sec(a_obj, a_obj["arr_start_beat"], a_obj["arr_end_beat"])
        win_aux = compute_audio_span_chroma(str(dest / a_obj["collected_file"]), a_lo_s, a_hi_s)
        eff_aux_key = win_aux["top_key"] if win_aux["tonal_salient"] else (a_obj.get("top_key") or win_aux["top_key"])
        if not eff_aux_key:
            continue
        for s_obj in placed_slots:
            ov_lo = max(float(a_obj["arr_start_beat"]), float(s_obj["arr_start_beat"]))
            ov_hi = min(float(a_obj["arr_end_beat"]), float(s_obj["arr_end_beat"]))
            if ov_hi <= ov_lo:
                continue
            s_lo_s, s_hi_s = _arr_span_to_source_sec(s_obj, ov_lo, ov_hi)
            win_slot = compute_audio_span_chroma(str(dest / s_obj["collected_file"]), s_lo_s, s_hi_s)
            eff_slot_key = (
                win_slot["top_key"] if win_slot["tonal_salient"] else (s_obj.get("top_key") or win_slot["top_key"])
            )
            if not eff_slot_key:
                continue
            rel = classify_harmonic_relation(eff_slot_key, eff_aux_key)
            diss = assess_chroma_dissonance(win_slot["pitch_class_profile"], win_aux["pitch_class_profile"])
            audible_clash = bool(
                win_slot["tonal_salient"]
                and win_aux["tonal_salient"]
                and (
                    rel["relation"] in ("semitone_clash", "key_signature_clash")
                    or (rel.get("cof_distance", 0) >= 4 and rel.get("semitone_distance", 0) != 6)
                    or diss["acoustic_clash"]
                )
            )
            aux_harmonic_pairings.append(
                {
                    "aux_label": a_obj["label"],
                    "aux_lane": a_obj["lane"],
                    "slot_index": s_obj["index"],
                    "slot_label": s_obj["label"],
                    "overlap_beats": [ov_lo, ov_hi],
                    "window_slot_key": win_slot["top_key"],
                    "window_slot_confidence": win_slot["tonal_confidence"],
                    "window_slot_salient": win_slot["tonal_salient"],
                    "window_aux_key": win_aux["top_key"],
                    "window_aux_confidence": win_aux["tonal_confidence"],
                    "window_aux_salient": win_aux["tonal_salient"],
                    "acoustic_dissonance": diss,
                    "audible_clash": audible_clash,
                    **rel,
                }
            )

    manifest = {
        "schema": SCHEMA,
        "project_name": project_name,
        "branch_name": branch_name,
        "parent_set_sha256": parent_set_sha256,
        "template_als_sha256": sha256_file(template_path),
        "als_path": str(als_path),
        "als_sha256": als_sha,
        "tempo_bpm": tempo_bpm,
        "tempo_curve": [[b, bpm] for b, bpm in validated_tempo_curve] if validated_tempo_curve else None,
        "metric_mod_indices": sorted(mod_set),
        "bass_mono_hz": validated_bass_mono_hz,
        "return_fx": return_fx,
        "multi_warp": multi_warp,
        "warp_step_beats": warp_step_beats,
        "snap_backbeat": snap_backbeat,
        "studio_grid_lock": studio_grid_lock,
        "envelope_profile": envelope_profile,
        **({"opener_filter_bloom_beats": round(float(opener_filter_bloom_beats), 4)} if float(opener_filter_bloom_beats) > 0.0 else {}),
        "loudness_mode": loudness_mode,
        **({"loudness_staging": loudness_staging} if loudness_staging else {}),
        "total_beats": cur_end,
        "sanitized_template_filerefs": sanitized_refs,
        "staging_audio_format": staging_audio_format,
        "staging_mode": staging_mode,
        "allow_breakdown_collision": allow_breakdown_collision,
        "breakdown_collisions": all_collisions,
        "energy_diagnostics": energy_diagnostics,
        "tempo_fold_warnings": tempo_fold_warnings,
        "sequencing_warnings": sequencing_warnings,
        "collected_media": collected_media,
        "slots": placed_slots,
        "aux_clips": placed_aux,
        "harmonic_transitions": harmonic_transitions,
        "vocal_cutoff_warnings": vocal_cutoff_warnings,
        "aux_harmonic_pairings": aux_harmonic_pairings,
        "thread_validation": {
            "verified": True,
            "track_count": len(thread_map.get("tracks", [])),
            "als_integrity_passed": als_integrity["passed"],
            "als_integrity_warning_count": als_integrity["warning_count"],
        },
        "als_integrity": als_integrity,
    }
    manifest_bytes = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")
    manifest_path = dest / "build_manifest.json"
    manifest_path.write_bytes(manifest_bytes)
    (dest / "build_manifest.json.sha256").write_text(
        hashlib.sha256(manifest_bytes).hexdigest() + "\n", encoding="utf-8"
    )
    return manifest
