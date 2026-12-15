# SPDX-License-Identifier: AGPL-3.0-only
"""AURAL-first cross-referenced transcription reconciliation for Chalk.

Implements the multi-stage AURAL cross-referencing workflow:
1. Build or reuse a master ``.aural`` store (``profile="dj_prep"``) as the
   primary source of truth for tempo, beat grid, and origin phase.
2. Build per-stem ``.aural`` (and optional sibling ``residual.aural``) stores
   for each separated stem to extract sample-accurate ``signal.window``,
   ``rhythm.attack``, and ``harmony.chroma`` measurements.
3. Gate SAM silence floors and coherent stem-to-residual fade/bleed tails
   using ``stem.aural`` vs ``residual.aural`` measurements and STFT coherence.
4. Reconcile stem MIDI notes across Basic Pitch ONNX, 48 kHz YIN-Viterbi,
   48 kHz VQT-Viterbi, and ``stem.aural`` physical attacks/chroma:
   - Solo monophonic horns use 48 kHz pitch tracking cross-referenced against
     Basic Pitch fundamental consensus and ``stem.aural`` attacks (eliminating
     22 kHz onset blur, ``+12`` harmonic doubling, and vibrato over-splitting).
   - Multi-horn polyphonic sections use Basic Pitch ONNX verified by 48 kHz VQT
     fundamental energy and snapped to ``stem.aural`` physical attacks before
     voice-leading separation.
"""

from __future__ import annotations

import math
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from scipy.signal import stft

from .assets import identify_audio
from .aural_build import aural_build
from .aural_drum_grid import aural_tempo_summary
from .aural_store import aural_inspect, aural_query
from .chalk_analysis import estimate_tempo_and_feel
from .chalk_dsp import (
    _HORN_FAMILY_BOUNDS,
    VQT_BINS_PER_SEMI,
    VQT_MIDI_MIN,
    NoteCandidate,
    _to_mono,
    _transcribe_mono_vqt_viterbi,
    _transcribe_mono_yin_viterbi,
    compute_vqt,
    split_horn_section_voices,
    transcribe_audio_notes,
    unwrap_monophonic_octaves_viterbi,
)
from .errors import PocketError

__all__ = [
    "compute_stem_activity_mask",
    "ensure_aural_store",
    "query_aural_layer",
    "reconcile_master_clock_with_aural",
    "reconcile_stem_notes_with_aural",
]


def _verify_aural_source(aural_path: str, asset: dict[str, Any]) -> bool:
    """Return True iff ``aural_path`` is a valid AURAL store matching ``asset`` identity and geometry."""
    try:
        info = aural_inspect(path=aural_path)
    except Exception:
        return False
    src = info.get("source")
    if not isinstance(src, dict):
        return False
    return (
        src.get("sha256") == asset["sha256"]
        and int(src.get("sample_rate", -1)) == int(asset["sample_rate"])
        and int(src.get("channels", -1)) == int(asset["channels"])
        and int(src.get("frames", -1)) == int(asset["frames"])
    )


def ensure_aural_store(
    audio_path: str,
    *,
    aural_path: str | None = None,
    work_dir: str | None = None,
    label: str = "master",
    profile: str = "dj_prep",
) -> tuple[str, bool]:
    """Ensure a ``.aural`` store exists for ``audio_path`` and return ``(path, created)``.

    Verifies recording identity (SHA-256) and geometry (sample_rate, channels, frames)
    before reusing any existing store. Explicit ``aural_path`` mismatches raise
    ``PocketError``; ``work_dir`` caches are keyed by recording identity so different
    recordings sharing a label never collide or overwrite prior stores.
    """
    resolved_audio = str(Path(audio_path).expanduser().resolve())
    asset = identify_audio(resolved_audio)
    short_hash = str(asset["sha256"])[:16]

    if aural_path is not None:
        ap = Path(aural_path).expanduser().resolve()
        if ap.exists():
            if not _verify_aural_source(str(ap), asset):
                raise PocketError(
                    f"AURAL store {ap} does not match recording identity or geometry of {resolved_audio}"
                )
            return str(ap), False
        ap.parent.mkdir(parents=True, exist_ok=True)
        aural_build(path=resolved_audio, output_path=str(ap), profile=profile)
        return str(ap), True

    if work_dir is not None:
        wd = Path(work_dir).expanduser().resolve()
        wd.mkdir(parents=True, exist_ok=True)
        keyed = wd / f"{label}_{short_hash}.aural"
        if keyed.exists():
            if _verify_aural_source(str(keyed), asset):
                return str(keyed), False
            raise PocketError(
                f"Cached AURAL store {keyed} does not match recording identity or geometry of {resolved_audio}"
            )
        legacy = wd / f"{label}.aural"
        if legacy.exists() and _verify_aural_source(str(legacy), asset):
            return str(legacy), False
        aural_build(path=resolved_audio, output_path=str(keyed), profile=profile)
        return str(keyed), True

    td = tempfile.mkdtemp(prefix=f"pocket-chalk-aural-{label}-")
    target = Path(td) / f"{label}_{short_hash}.aural"
    aural_build(path=resolved_audio, output_path=str(target), profile=profile)
    return str(target), True


def query_aural_layer(aural_path: str, layer: str) -> tuple[list[dict[str, Any]], int, int]:
    """Read all records for a single layer from an ``.aural`` store."""
    info = aural_inspect(path=aural_path)
    frames = int(info["source"]["frames"])
    sr = int(info["source"]["sample_rate"])
    if frames <= 0:
        return [], sr, 0
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        res = aural_query(
            path=aural_path,
            layer=layer,
            start_frame=0,
            end_frame=frames,
            limit=128,
            cursor=cursor,
        )
        batch = res.get("rows")
        if not isinstance(batch, list):
            batch = res.get("items")
        if not isinstance(batch, list):
            batch = res.get("records")
        if not isinstance(batch, list) or not batch:
            break
        rows.extend(batch)
        cursor = res.get("next_cursor")
        if not cursor:
            break
    return rows, sr, frames


def _best_subdiv_rms_ms(
    onsets_sec: np.ndarray,
    bpm: float,
    *,
    origin_sec: float | None = None,
    subdivs: tuple[int, ...] = (2, 3, 4),
) -> tuple[float, int]:
    """Compute minimum RMS residual (ms) of onsets against candidate beat subdivisions."""
    if len(onsets_sec) == 0 or bpm <= 0.0:
        return 999.0, 2
    beat_sec = 60.0 / bpm
    best_rms = 999.0
    best_sub = 2
    for sub in subdivs:
        step = beat_sec / float(sub)
        if origin_sec is not None:
            beats = (onsets_sec - origin_sec) / beat_sec
            nearest = np.round(beats * sub) / float(sub)
            err_ms = (beats - nearest) * beat_sec * 1000.0
            rms = float(np.sqrt(np.mean(err_ms**2)))
        else:
            rms = 999.0
            for ph in np.linspace(0.0, step, 32, endpoint=False):
                rem = np.mod(onsets_sec - ph + step / 2.0, step) - step / 2.0
                cand = float(np.sqrt(np.mean(rem**2)) * 1000.0)
                rms = min(rms, cand)
        # Prefer simpler subdivisions when accuracy is nearly tied
        weighted = rms + (sub - 2) * 2.5
        if weighted < best_rms + (best_sub - 2) * 2.5:
            best_rms = rms
            best_sub = sub
    return best_rms, best_sub


def _snap_studio_bpm(bpm: float, median_residual_ms: float | None) -> float:
    """Snap a tight studio-quantized BPM within 0.12 BPM of an integer to its clean integer."""
    nearest = float(round(bpm))
    if abs(bpm - nearest) <= 0.12 and (median_residual_ms is None or median_residual_ms <= 14.0):
        return nearest
    return round(float(bpm), 3)


def _select_grid_for_bpm(grid_hyps: list[dict[str, Any]], target_bpm: float) -> dict[str, Any] | None:
    best: dict[str, Any] | None = None
    best_rel = 1.0
    for gh in grid_hyps:
        gb = float(gh.get("bpm") or 0.0)
        if gb <= 0.0:
            continue
        rel = abs(gb - target_bpm) / max(target_bpm, 1.0)
        if rel < best_rel:
            best_rel = rel
            best = gh
    return best if best_rel <= 0.035 else None


def reconcile_master_clock_with_aural(
    master_aural_path: str,
    *,
    mix_audio: np.ndarray,
    mix_sr: int,
    origin_frame: int = 0,
    stem_onsets_sec: list[float] | None = None,
    declared_bpm: float | None = None,
) -> dict[str, Any]:
    """Resolve the master tempo, beat origin, and feel using ``master.aural`` as source of truth.

    Cross-references ``aural_tempo_summary`` (``rhythm.grid`` + ``tempo_fold_check``) with
    ``estimate_tempo_and_feel`` and optional stem onset timestamps to prevent ``2x`` double-time
    and ``3:2``/``4:3`` metric folds, and to detect offbeat-skank ``+0.5`` beat phase inversions.
    """
    mono = _to_mono(mix_audio)
    tsum: dict[str, Any] = {}
    try:
        tsum = aural_tempo_summary(path=master_aural_path)
    except PocketError:
        tsum = {}

    grid_hyps = list(tsum.get("grid_hypotheses") or [])
    top_grid = grid_hyps[0] if grid_hyps else {}
    fold_check = dict(tsum.get("tempo_fold_check") or {})

    aural_rec_bpm = float(tsum.get("recommended_bpm") or top_grid.get("bpm") or 0.0)
    if fold_check.get("fold_flagged") and fold_check.get("suggested_bpm"):
        aural_rec_bpm = float(fold_check["suggested_bpm"])
    aural_med_res = float(top_grid["median_residual_ms"]) if top_grid.get("median_residual_ms") is not None else None

    chalk_tf = estimate_tempo_and_feel(
        mono,
        mix_sr,
        origin_frame=origin_frame,
        declared_bpm=declared_bpm,
    )
    chalk_bpm = float(chalk_tf.get("tempo_bpm") or 0.0)

    onsets_arr = np.asarray(stem_onsets_sec or [], dtype=np.float64)

    if declared_bpm is not None and declared_bpm > 0.0:
        chosen_bpm = float(declared_bpm)
        clock_source = "authored"
    elif aural_rec_bpm > 0.0:
        ratio = (aural_rec_bpm / chalk_bpm) if chalk_bpm > 0.0 else 1.0
        # Case 1: Master AURAL & Chalk agree within 2.5% -> lock to Master AURAL (integer-snapped if quantized)
        if chalk_bpm > 0.0 and abs(ratio - 1.0) <= 0.025:
            chosen_bpm = _snap_studio_bpm(aural_rec_bpm, aural_med_res)
            clock_source = "master_aural_consensus"
        # Case 2: Master AURAL is double-time (>160 BPM) of Chalk's normal groove (70..135 BPM)
        elif chalk_bpm > 0.0 and 1.94 <= ratio <= 2.06 and aural_rec_bpm >= 160.0 and 68.0 <= chalk_bpm <= 136.0:
            half_grid = _select_grid_for_bpm(grid_hyps, aural_rec_bpm * 0.5)
            half_bpm = float(half_grid["bpm"]) if half_grid and half_grid.get("bpm") else aural_rec_bpm * 0.5
            half_res = float(half_grid["median_residual_ms"]) if half_grid and half_grid.get("median_residual_ms") is not None else aural_med_res
            chosen_bpm = _snap_studio_bpm(half_bpm, half_res)
            clock_source = "master_aural_half_octave"
        # Case 3: Master AURAL is half-time (<68 BPM) of Chalk's normal tempo
        elif chalk_bpm > 0.0 and 0.48 <= ratio <= 0.52 and aural_rec_bpm <= 68.0 and 80.0 <= chalk_bpm <= 160.0:
            dbl_grid = _select_grid_for_bpm(grid_hyps, aural_rec_bpm * 2.0)
            dbl_bpm = float(dbl_grid["bpm"]) if dbl_grid and dbl_grid.get("bpm") else aural_rec_bpm * 2.0
            dbl_res = float(dbl_grid["median_residual_ms"]) if dbl_grid and dbl_grid.get("median_residual_ms") is not None else aural_med_res
            chosen_bpm = _snap_studio_bpm(dbl_bpm, dbl_res)
            clock_source = "master_aural_double_octave"
        else:
            # Case 4: Non-octave disagreement (e.g., 3:2 fold like 144 vs 96 BPM).
            # Trust master.aural when its grid residual is crisp or stem onsets confirm it.
            aural_cand = _snap_studio_bpm(aural_rec_bpm, aural_med_res)
            if len(onsets_arr) >= 6 and chalk_bpm > 0.0:
                rms_a, _ = _best_subdiv_rms_ms(onsets_arr, aural_cand)
                rms_c, _ = _best_subdiv_rms_ms(onsets_arr, chalk_bpm)
                if rms_c + 8.0 < rms_a and (aural_med_res is None or aural_med_res > 12.0):
                    chosen_bpm = round(chalk_bpm, 3)
                    clock_source = "chalk_stem_ioi_override"
                else:
                    chosen_bpm = aural_cand
                    clock_source = "master_aural_primary"
            else:
                chosen_bpm = aural_cand
                clock_source = "master_aural_primary"
    elif chalk_bpm > 0.0:
        chosen_bpm = round(chalk_bpm, 3)
        clock_source = "chalk_fallback"
    else:
        chosen_bpm = 120.0
        clock_source = "default_fallback"

    # Re-evaluate feel & swing ratio at the resolved master BPM so feel matches the locked clock.
    resolved_tf = estimate_tempo_and_feel(
        mono,
        mix_sr,
        origin_frame=origin_frame,
        declared_bpm=chosen_bpm,
    )

    beat_sec = 60.0 / chosen_bpm
    matched_grid = _select_grid_for_bpm(grid_hyps, chosen_bpm) or top_grid
    raw_origin = float(matched_grid["origin_seconds"]) if matched_grid.get("origin_seconds") is not None else (origin_frame / float(mix_sr))
    origin_sec = raw_origin % beat_sec
    if origin_sec > 0.85 * beat_sec:
        origin_sec = max(0.0, origin_sec - beat_sec)

    # Half-beat phase inversion check:
    # 1. On offbeat-skank grooves (reggae/ska guitar/ukulele on '&' of every beat), rhythm.grid can
    #    lock onto the '&' (origin ~ 0.5 * beat_sec).
    # 2. On half-octave reconciliations (e.g. master 186 BPM -> 93 BPM), the 2x grid has two equally
    #    valid 1x beat phases separated by 0.5 * beat_sec.
    # Cross-reference with stem phrase-start onsets (and resolved_tf beat_phase_sec) to lock the true beat 1!
    phase_flipped = False
    is_skank_zone = 0.35 * beat_sec <= origin_sec <= 0.65 * beat_sec
    is_half_octave = clock_source == "master_aural_half_octave"
    if is_skank_zone and len(onsets_arr) >= 4:
        sorted_on = np.sort(onsets_arr)
        phrase_starts = [float(sorted_on[0])]
        for idx in range(1, len(sorted_on)):
            if sorted_on[idx] - sorted_on[idx - 1] >= max(0.45, beat_sec * 1.1):
                phrase_starts.append(float(sorted_on[idx]))
        probe = np.asarray(phrase_starts if len(phrase_starts) >= 2 else sorted_on, dtype=np.float64)
        alt_origin = (origin_sec - 0.5 * beat_sec) % beat_sec
        err_orig = float(np.median(np.abs(((probe - origin_sec) / beat_sec) - np.round((probe - origin_sec) / beat_sec))))
        err_alt = float(np.median(np.abs(((probe - alt_origin) / beat_sec) - np.round((probe - alt_origin) / beat_sec))))
        if err_alt + 0.08 < err_orig and err_alt <= 0.14:
            origin_sec = alt_origin
            phase_flipped = True
    elif is_half_octave:
        tf_phase = (float(resolved_tf.get("beat_phase_sec", 0.0)) + origin_frame / float(mix_sr)) % beat_sec
        alt_origin = (origin_sec + 0.5 * beat_sec) % beat_sec
        d_orig = min(abs(tf_phase - origin_sec), beat_sec - abs(tf_phase - origin_sec))
        d_alt = min(abs(tf_phase - alt_origin), beat_sec - abs(tf_phase - alt_origin))
        if d_alt + 0.05 * beat_sec < d_orig:
            origin_sec = alt_origin
            phase_flipped = True

    return {
        "tempo_bpm": chosen_bpm,
        "beat_seconds": round(beat_sec, 6),
        "origin_seconds": round(origin_sec, 6),
        "raw_aural_origin_seconds": round(raw_origin, 6),
        "phase_flipped": phase_flipped,
        "clock_source": clock_source,
        "master_aural_path": master_aural_path,
        "master_aural_bpm": round(aural_rec_bpm, 4) if aural_rec_bpm > 0.0 else None,
        "master_median_residual_ms": round(aural_med_res, 3) if aural_med_res is not None else None,
        "feel": str(resolved_tf.get("feel", "straight_8th")),
        "is_swing": bool(resolved_tf.get("is_swing", False)),
        "swing_ratio": float(resolved_tf.get("swing_ratio", 0.5)),
        "tempo_info": {
            **resolved_tf,
            "tempo_bpm": chosen_bpm,
            "beat_phase_sec": round(origin_sec, 6),
        },
        "grid_hypotheses_count": len(grid_hyps),
    }


def compute_stem_activity_mask(
    stem_audio: np.ndarray,
    stem_sr: int,
    *,
    stem_aural_path: str,
    residual_audio: np.ndarray | None = None,
    residual_aural_path: str | None = None,
    start_frame: int = 0,
    end_frame: int | None = None,
    silence_floor_db: float = -54.0,
    relative_floor_db: float = 28.0,
    bleed_diff_db: float = -10.0,
    bleed_coherence_thresh: float = 0.45,
) -> dict[str, Any]:
    """Build a 100 ms window activity & bleed mask by cross-referencing ``stem.aural`` and ``residual.aural``.

    When ``start_frame`` or ``end_frame`` specifies a cropped passage, AURAL windows
    are restricted to ``[start_frame, end_frame)`` and rebased onto the passage-local
    timeline (starting at ``0.0`` s) so coherence and note filtering share one clock.
    """
    h_mono = _to_mono(stem_audio)
    r_mono = _to_mono(residual_audio) if residual_audio is not None else None

    h_wins, h_sr, h_total_frames = query_aural_layer(stem_aural_path, "signal.window")
    r_wins: list[dict[str, Any]] = []
    if residual_aural_path is not None:
        r_wins, _, _ = query_aural_layer(residual_aural_path, "signal.window")

    r_by_idx = {int(w["start_frame"]): w["value"] for w in r_wins}

    crop_start_h = max(0, int(round(float(start_frame) * float(h_sr) / float(stem_sr))))
    if end_frame is not None:
        crop_end_h = min(h_total_frames, max(crop_start_h, int(round(float(end_frame) * float(h_sr) / float(stem_sr)))))
    else:
        crop_end_h = h_total_frames
    offset_sec = float(start_frame) / float(stem_sr)

    # Precompute STFT complex coherence between stem and residual across 150..4000 Hz
    coh_times = np.array([], dtype=np.float64)
    coh_vals = np.array([], dtype=np.float64)
    if r_mono is not None and len(h_mono) >= 2048 and len(r_mono) >= 2048:
        n_c = min(len(h_mono), len(r_mono))
        freqs, t_stft, zh = stft(h_mono[:n_c], fs=stem_sr, nperseg=2048, noverlap=1536)
        _, _, zr = stft(r_mono[:n_c], fs=stem_sr, nperseg=2048, noverlap=1536)
        band = (freqs >= 150.0) & (freqs <= 4000.0)
        mh = np.abs(zh[band, :])
        mr = np.abs(zr[band, :])
        num = np.abs(np.sum(zh[band, :] * np.conj(zr[band, :]), axis=0))
        den = np.sqrt(np.sum(mh**2, axis=0) * np.sum(mr**2, axis=0)) + 1e-12
        coh_times = t_stft
        coh_vals = num / den

    windows: list[dict[str, Any]] = []
    stem_dbs: list[float] = []
    for w in h_wins:
        s0 = int(w["start_frame"])
        s1 = int(w["end_frame"])
        if s1 <= crop_start_h or s0 >= crop_end_h:
            continue
        val = w["value"]
        ms = float(val.get("mean_square", 0.0))
        h_db = 10.0 * math.log10(max(ms, 1e-12))
        stem_dbs.append(h_db)

        r_val = r_by_idx.get(s0)
        r_db = 10.0 * math.log10(max(float(r_val.get("mean_square", 0.0)), 1e-12)) if r_val is not None else None

        clamped_s0 = max(s0, crop_start_h)
        clamped_s1 = min(s1, crop_end_h)
        if clamped_s1 <= clamped_s0:
            continue
        t0 = max(0.0, (clamped_s0 / float(h_sr)) - offset_sec)
        t1 = max(t0, (clamped_s1 / float(h_sr)) - offset_sec)
        coh = 0.0
        if len(coh_times):
            mask_t = (coh_times >= t0) & (coh_times < t1)
            if np.any(mask_t):
                coh = float(np.median(coh_vals[mask_t]))

        windows.append(
            {
                "start_sec": t0,
                "end_sec": t1,
                "start_frame": clamped_s0 - crop_start_h,
                "end_frame": clamped_s1 - crop_start_h,
                "stem_db": round(h_db, 2),
                "res_db": round(r_db, 2) if r_db is not None else None,
                "flatness": float(val.get("flatness") or 0.0),
                "centroid_hz": float(val.get("centroid_hz") or 0.0),
                "coherence": round(coh, 3),
            }
        )

    if not windows:
        return {
            "windows": [],
            "peak_db": -120.0,
            "active_threshold_db": silence_floor_db,
            "active_count": 0,
            "bleed_suppressed_count": 0,
            "total_count": 0,
        }

    non_silent = [d for d in stem_dbs if d > -80.0]
    peak_db = float(np.percentile(non_silent, 95)) if non_silent else -120.0
    active_thresh = max(silence_floor_db, peak_db - relative_floor_db)

    raw_active: list[bool] = []
    bleed_count = 0
    for w in windows:
        if w["stem_db"] < active_thresh:
            raw_active.append(False)
            continue
        if (
            w["res_db"] is not None
            and (w["stem_db"] - w["res_db"]) < bleed_diff_db
            and w["coherence"] >= bleed_coherence_thresh
        ):
            raw_active.append(False)
            bleed_count += 1
            continue
        raw_active.append(True)

    # Gentle 1-window dilation around confirmed active windows (only if stem_db > silence_floor_db - 6 dB)
    # so crisp phrase attacks right at a 100 ms boundary are never clipped.
    dilated = list(raw_active)
    for i in range(len(raw_active)):
        if raw_active[i]:
            continue
        has_neighbor = (i > 0 and raw_active[i - 1]) or (i + 1 < len(raw_active) and raw_active[i + 1])
        is_coherent_bleed = (
            windows[i]["res_db"] is not None
            and (windows[i]["stem_db"] - windows[i]["res_db"]) < bleed_diff_db
            and windows[i]["coherence"] >= bleed_coherence_thresh
        )
        if (
            has_neighbor
            and windows[i]["stem_db"] >= max(silence_floor_db - 6.0, active_thresh - 8.0)
            and not is_coherent_bleed
        ):
            dilated[i] = True

    for w, is_act in zip(windows, dilated):
        w["active"] = is_act

    return {
        "windows": windows,
        "peak_db": round(peak_db, 2),
        "active_threshold_db": round(active_thresh, 2),
        "active_count": sum(1 for x in dilated if x),
        "bleed_suppressed_count": bleed_count,
        "total_count": len(windows),
    }


def _note_active_fraction(note: NoteCandidate, sr: int, activity: dict[str, Any]) -> float:
    wins = activity.get("windows") or []
    if not wins:
        return 1.0
    t0 = note.start_frame / float(sr)
    t1 = max(t0 + 1e-4, note.end_frame / float(sr))
    dur = t1 - t0
    act_ov = 0.0
    for w in wins:
        if w["end_sec"] <= t0:
            continue
        if w["start_sec"] >= t1:
            break
        if w["active"]:
            act_ov += min(t1, w["end_sec"]) - max(t0, w["start_sec"])
    return act_ov / dur


def _filter_notes_by_activity(
    notes: list[NoteCandidate],
    sr: int,
    activity: dict[str, Any],
    *,
    min_active_frac: float = 0.35,
) -> tuple[list[NoteCandidate], int]:
    kept: list[NoteCandidate] = []
    dropped = 0
    for n in notes:
        if _note_active_fraction(n, sr, activity) >= min_active_frac:
            kept.append(n)
        else:
            dropped += 1
    return kept, dropped


def _count_overlaps(notes: list[NoteCandidate], sr: int, min_overlap_sec: float = 0.08) -> tuple[int, int]:
    ordered = sorted(notes, key=lambda n: (n.start_frame, n.midi_note))
    non_oct = 0
    oct_ov = 0
    min_ov_f = round(min_overlap_sec * sr)
    for i, a in enumerate(ordered):
        for b in ordered[i + 1 :]:
            if b.start_frame >= a.end_frame:
                break
            ov = min(a.end_frame, b.end_frame) - max(a.start_frame, b.start_frame)
            if ov >= min_ov_f:
                if abs(a.midi_note - b.midi_note) % 12 == 0:
                    oct_ov += 1
                else:
                    non_oct += 1
    return non_oct, oct_ov


def _merge_vibrato_same_pitch(
    notes: list[NoteCandidate],
    sr: int,
    *,
    attack_times_sec: np.ndarray,
    attack_strengths: np.ndarray,
    bp_onsets_by_pitch: dict[int, list[float]],
    max_gap_sec: float = 0.045,
) -> list[NoteCandidate]:
    """Merge consecutive same-pitch monophonic fragments caused by vibrato unless corroborated by a real attack."""
    if len(notes) < 2:
        return list(notes)
    ordered = sorted(notes, key=lambda n: n.start_frame)
    merged: list[NoteCandidate] = [ordered[0]]
    for cur in ordered[1:]:
        prev = merged[-1]
        gap = (cur.start_frame - prev.end_frame) / float(sr)
        if cur.midi_note == prev.midi_note and gap <= max_gap_sec:
            t_cur = cur.start_frame / float(sr)
            has_aural_att = False
            if len(attack_times_sec):
                dists = np.abs(attack_times_sec - t_cur)
                idx = int(np.argmin(dists))
                if dists[idx] <= 0.032 and float(attack_strengths[idx]) >= 0.16:
                    has_aural_att = True
            bp_ts = bp_onsets_by_pitch.get(cur.midi_note, [])
            has_bp_att = any(abs(bt - t_cur) <= 0.045 for bt in bp_ts)
            if not (has_aural_att or has_bp_att):
                merged[-1] = NoteCandidate(
                    start_frame=prev.start_frame,
                    end_frame=max(prev.end_frame, cur.end_frame),
                    midi_note=prev.midi_note,
                    velocity=max(prev.velocity, cur.velocity),
                    confidence=max(prev.confidence, cur.confidence),
                    cents=prev.cents,
                    stem_id=prev.stem_id,
                    detector=prev.detector,
                    is_drum=prev.is_drum,
                    uncertainty=list(prev.uncertainty),
                )
                continue
        merged.append(cur)
    return merged


def _snap_onsets_to_aural_attacks(
    notes: list[NoteCandidate],
    sr: int,
    *,
    attack_times_sec: np.ndarray,
    attack_strengths: np.ndarray,
    master_clock: dict[str, Any],
    max_snap_sec: float = 0.038,
    cluster_tol_sec: float = 0.030,
) -> tuple[list[NoteCandidate], int]:
    """Snap blurred note/chord onsets to crisp ``stem.aural`` physical ``rhythm.attack`` transients."""
    if not notes or len(attack_times_sec) == 0:
        return list(notes), 0

    bpm = float(master_clock.get("tempo_bpm") or 120.0)
    origin = float(master_clock.get("origin_seconds") or 0.0)
    beat_sec = 60.0 / bpm
    subdivs = (2, 3, 4)

    def _grid_err_sec(t_val: float) -> float:
        b = (t_val - origin) / beat_sec
        return min(abs(b - round(b * s) / float(s)) * beat_sec for s in subdivs)

    ordered = sorted(notes, key=lambda n: (n.start_frame, n.midi_note))
    out: list[NoteCandidate] = []
    snapped_count = 0
    i = 0
    while i < len(ordered):
        j = i + 1
        t0 = ordered[i].start_frame / float(sr)
        while j < len(ordered) and (ordered[j].start_frame / float(sr) - t0) <= cluster_tol_sec:
            j += 1
        cluster = ordered[i:j]
        med_t = float(np.median([n.start_frame / float(sr) for n in cluster]))

        cand_mask = np.abs(attack_times_sec - med_t) <= max_snap_sec
        chosen_t: float | None = None
        if np.any(cand_mask):
            idxs = np.where(cand_mask)[0]
            # Pick strongest/closest physical attack that does not worsen grid alignment by > 12 ms
            orig_err = _grid_err_sec(med_t)
            best_score = 1e9
            for idx in idxs:
                at = float(attack_times_sec[idx])
                st = float(attack_strengths[idx])
                if st < 0.05:
                    continue
                att_err = _grid_err_sec(at)
                if att_err <= orig_err + 0.012:
                    score = att_err + 0.35 * abs(at - med_t) - 0.01 * min(st, 1.0)
                    if score < best_score:
                        best_score = score
                        chosen_t = at

        if chosen_t is not None:
            new_sf = max(0, round(chosen_t * sr))
            for n in cluster:
                new_ef = max(new_sf + round(0.04 * sr), n.end_frame)
                out.append(
                    NoteCandidate(
                        start_frame=new_sf,
                        end_frame=new_ef,
                        midi_note=n.midi_note,
                        velocity=n.velocity,
                        confidence=n.confidence,
                        cents=n.cents,
                        stem_id=n.stem_id,
                        detector=f"{n.detector}+aural_attack",
                        is_drum=n.is_drum,
                        uncertainty=list(n.uncertainty),
                    )
                )
            snapped_count += len(cluster)
        else:
            out.extend(cluster)
        i = j

    return out, snapped_count


def _verify_poly_notes_with_vqt(
    notes: list[NoteCandidate],
    audio_mono: np.ndarray,
    sr: int,
) -> tuple[list[NoteCandidate], int, int]:
    """Verify polyphonic note candidates against 48 kHz VQT fundamental energy and prune +12 ghosts."""
    if not notes or len(audio_mono) < 2048:
        return list(notes), 0, 0

    spec, _freqs, ds_sr, hop = compute_vqt(audio_mono, sr)
    mag = spec.T  # shape: (n_bins, n_frames)
    hop_s = float(hop) / float(ds_sr)
    n_bins, n_frames = mag.shape
    if n_frames == 0:
        return list(notes), 0, 0

    def _note_vqt_energy_db(n: NoteCandidate) -> tuple[float, float]:
        f0 = max(0, min(n_frames - 1, round((n.start_frame / float(sr)) / hop_s)))
        f1 = max(f0 + 1, min(n_frames, round((n.end_frame / float(sr)) / hop_s)))
        b_center = (n.midi_note - VQT_MIDI_MIN) * VQT_BINS_PER_SEMI
        b_lo = max(0, b_center - 1)
        b_hi = min(n_bins, b_center + 2)
        if b_lo >= b_hi:
            return -120.0, -120.0
        patch = mag[b_lo:b_hi, f0:f1]
        note_e = float(np.percentile(np.max(patch, axis=0), 70)) if patch.size else 0.0
        local_peak = float(np.percentile(np.max(mag[:, f0:f1], axis=0), 75)) if f1 > f0 else 1e-9
        note_db = 20.0 * math.log10(max(note_e, 1e-9))
        peak_db = 20.0 * math.log10(max(local_peak, 1e-9))
        return note_db, note_db - peak_db

    scored: list[tuple[NoteCandidate, float, float]] = []
    weak_dropped = 0
    for n in notes:
        ndb, rel_db = _note_vqt_energy_db(n)
        if rel_db < -22.0 and n.confidence < 0.72:
            weak_dropped += 1
            continue
        scored.append((n, ndb, rel_db))

    # Prune simultaneous +12 octave ghosts when the upper note is purely a weaker harmonic of the lower note
    # (same onset within 35 ms, ends no later than lower + 40 ms, >= 9 dB weaker in VQT than the lower note).
    scored.sort(key=lambda item: (item[0].start_frame, item[0].midi_note))
    keep_flags = [True] * len(scored)
    oct_pruned = 0
    for idx_hi, (n_hi, db_hi, _) in enumerate(scored):
        for idx_lo, (n_lo, db_lo, _) in enumerate(scored):
            if idx_hi == idx_lo or not keep_flags[idx_lo]:
                continue
            if n_hi.midi_note != n_lo.midi_note + 12:
                continue
            onset_diff = abs(n_hi.start_frame - n_lo.start_frame) / float(sr)
            end_overhang = (n_hi.end_frame - n_lo.end_frame) / float(sr)
            if onset_diff <= 0.035 and end_overhang <= 0.045 and (db_hi <= db_lo - 9.0):
                keep_flags[idx_hi] = False
                oct_pruned += 1
                break

    kept = [item[0] for item, ok in zip(scored, keep_flags) if ok]
    return kept, weak_dropped, oct_pruned


def _active_coverage_ratio(notes: list[NoteCandidate], sr: int, activity: dict[str, Any]) -> float:
    wins = [w for w in (activity.get("windows") or []) if w.get("active")]
    if not wins:
        return 1.0
    covered = 0
    for w in wins:
        w0, w1 = w["start_sec"], w["end_sec"]
        if any((n.start_frame / float(sr)) < w1 and (n.end_frame / float(sr)) > w0 for n in notes):
            covered += 1
    return covered / float(len(wins))


def _octave_agreement_with_bp(mono_notes: list[NoteCandidate], bp_notes: list[NoteCandidate], sr: int) -> float:
    """Fraction of monophonic notes whose octave matches the lowest overlapping Basic Pitch fundamental."""
    if not mono_notes or not bp_notes:
        return 0.5
    matches = 0
    compared = 0
    for m in mono_notes:
        m0, m1 = m.start_frame, m.end_frame
        ovs = [b.midi_note for b in bp_notes if min(m1, b.end_frame) - max(m0, b.start_frame) >= int(0.04 * sr)]
        if not ovs:
            continue
        compared += 1
        low_bp = min(ovs)
        if abs(m.midi_note - low_bp) <= 2:
            matches += 1
    return (matches / float(compared)) if compared > 0 else 0.5


def reconcile_stem_notes_with_aural(
    stem_path: str,
    *,
    stem_id: str,
    prompt: str,
    stem_aural_path: str,
    master_clock: dict[str, Any],
    residual_path: str | None = None,
    residual_aural_path: str | None = None,
    bp_declaration: dict[str, Any] | None = None,
    ml_config: dict[str, Any] | None = None,
    backend: str = "basic_pitch_onnx_full_v1",
    max_voices: int = 3,
    start_frame: int = 0,
    end_frame: int | None = None,
    min_midi: int | None = None,
    max_midi: int | None = None,
) -> dict[str, Any]:
    """Run full AURAL-cross-referenced transcription on an isolated stem.

    Returns ``{"parts": [...], "report": {...}, "activity": {...}}`` where each part matches
    ``split_horn_section_voices`` output (``id, name, role, clef, midi_program, transcriber_mode, notes``)
    in stem-local frame coordinates (``[start_frame, end_frame)`` relative to ``stem_path``).
    """
    st_info = sf.info(stem_path)
    sr = int(st_info.samplerate)
    stop = int(st_info.frames) if end_frame is None else min(int(st_info.frames), int(end_frame))
    st_pcm, _ = sf.read(stem_path, start=start_frame, stop=stop, dtype="float64", always_2d=True)
    h_mono = _to_mono(st_pcm)

    r_mono: np.ndarray | None = None
    if residual_path is not None and Path(residual_path).exists():
        r_info = sf.info(residual_path)
        if int(r_info.samplerate) == sr:
            r_stop = min(int(r_info.frames), stop)
            if r_stop > start_frame:
                r_pcm, _ = sf.read(residual_path, start=start_frame, stop=r_stop, dtype="float64", always_2d=True)
                r_mono = _to_mono(r_pcm)

    # Determine physical pitch range from horn/woodwind family bounds
    fam_key = prompt.lower().strip()
    lo_m, hi_m = 38, 96
    for k, bounds in _HORN_FAMILY_BOUNDS.items():
        if k in fam_key:
            lo_m, hi_m = bounds
            break
    if min_midi is not None:
        lo_m = int(min_midi)
    if max_midi is not None:
        hi_m = int(max_midi)

    # Stage A: Stem AURAL activity & bleed mask + physical rhythm.attack events (rebased to passage-local time)
    offset_sec = float(start_frame) / float(sr)
    stop_sec = float(stop) / float(sr)
    activity = compute_stem_activity_mask(
        h_mono,
        sr,
        stem_aural_path=stem_aural_path,
        residual_audio=r_mono,
        residual_aural_path=residual_aural_path,
        start_frame=start_frame,
        end_frame=stop,
    )
    att_rows, att_sr, _ = query_aural_layer(stem_aural_path, "rhythm.attack")
    att_pairs: list[tuple[float, float]] = []
    for a in att_rows:
        t_att = float(a["start_frame"]) / float(att_sr)
        if offset_sec <= t_att <= stop_sec:
            att_pairs.append((t_att - offset_sec, float((a.get("value") or {}).get("strength_relative", 0.0))))
    att_times_sec = np.asarray([p[0] for p in att_pairs], dtype=np.float64)
    att_strengths = np.asarray([p[1] for p in att_pairs], dtype=np.float64)

    # Stage B: Polyphonic Basic Pitch ONNX probe (full-file ONNX when available, else deterministic fallback)
    eff_ml_cfg = dict(ml_config) if isinstance(ml_config, dict) else ({} if bp_declaration is not None else None)
    if bp_declaration is not None and eff_ml_cfg is not None and "declaration" not in eff_ml_cfg:
        eff_ml_cfg["declaration"] = bp_declaration

    bp_raw: list[NoteCandidate] = []
    if eff_ml_cfg is not None and backend in ("basic_pitch_onnx_full_v1", "basic_pitch_onnx_cpu_v1"):
        try:
            tr_bp = transcribe_audio_notes(
                audio_path=stem_path,
                mode="polyphonic",
                backend=backend,
                start_frame=start_frame,
                end_frame=stop,
                prompt_hint=prompt,
                stem_id=stem_id,
                min_midi=lo_m,
                max_midi=hi_m,
                ml_config=eff_ml_cfg,
            )
            for n in tr_bp["notes"]:
                bp_raw.append(
                    NoteCandidate(
                        start_frame=max(0, int(n["start_frame"]) - start_frame),
                        end_frame=max(1, int(n["end_frame"]) - start_frame),
                        midi_note=int(n["midi_note"]),
                        velocity=int(n["velocity"]),
                        confidence=float(n["confidence"]),
                        cents=float(n["cents"]),
                        stem_id=stem_id,
                        detector=str(n["detector"]),
                        is_drum=bool(n["is_drum"]),
                        uncertainty=list(n.get("uncertainty", [])),
                    )
                )
        except PocketError:
            bp_raw = []

    bp_active, bp_bleed_dropped = _filter_notes_by_activity(bp_raw, sr, activity)
    non_oct_ov, oct_ov = _count_overlaps(bp_active, sr)
    non_oct_ratio = non_oct_ov / float(max(1, len(bp_active)))

    # Classify Solo Monophonic Horn vs. Multi-Horn Polyphonic Section
    is_solo_horn = (
        max_voices <= 1
        or len(bp_active) == 0
        or (non_oct_ratio < 0.22 and non_oct_ov < 12)
        or (oct_ov >= 2 * max(1, non_oct_ov) and non_oct_ratio < 0.25)
    )

    bpm = float(master_clock.get("tempo_bpm") or 120.0)
    beat_sec = 60.0 / max(bpm, 1e-6)
    origin_sec = float(master_clock.get("origin_seconds") or 0.0)
    local_origin_sec = (origin_sec - offset_sec) % beat_sec
    local_clock = {**master_clock, "origin_seconds": local_origin_sec}

    report: dict[str, Any] = {
        "stem_id": stem_id,
        "prompt": prompt,
        "stem_aural_path": stem_aural_path,
        "residual_aural_path": residual_aural_path,
        "pitch_bounds": [lo_m, hi_m],
        "activity_peak_db": activity["peak_db"],
        "activity_active_windows": activity["active_count"],
        "activity_bleed_suppressed_windows": activity["bleed_suppressed_count"],
        "aural_attack_count": len(att_pairs),
        "bp_raw_notes": len(bp_raw),
        "bp_active_notes": len(bp_active),
        "bp_bleed_dropped": bp_bleed_dropped,
        "non_octave_overlaps": non_oct_ov,
        "octave_overlaps": oct_ov,
        "classified_texture": "solo_monophonic_horn" if is_solo_horn else "multi_horn_section",
    }

    if is_solo_horn:
        # Path A: 48 kHz YIN-Viterbi vs VQT-Viterbi cross-referenced with Basic Pitch + stem.aural!
        yin_raw, _ = _transcribe_mono_yin_viterbi(
            h_mono, sr, min_midi=lo_m, max_midi=hi_m, stem_id=stem_id, frame_offset=0, tuning_cents=0.0
        )
        vqt_raw, _ = _transcribe_mono_vqt_viterbi(
            h_mono, sr, min_midi=lo_m, max_midi=hi_m, stem_id=stem_id, frame_offset=0, tuning_cents=0.0
        )
        yin_act, _ = _filter_notes_by_activity(yin_raw, sr, activity)
        vqt_act, _ = _filter_notes_by_activity(vqt_raw, sr, activity)

        yin_cov = _active_coverage_ratio(yin_act, sr, activity)
        vqt_cov = _active_coverage_ratio(vqt_act, sr, activity)
        yin_oct = _octave_agreement_with_bp(yin_act, bp_active, sr)
        vqt_oct = _octave_agreement_with_bp(vqt_act, bp_active, sr)
        yin_rms, _ = _best_subdiv_rms_ms(np.asarray([n.start_frame / float(sr) for n in yin_act]), bpm, origin_sec=local_origin_sec)
        vqt_rms, _ = _best_subdiv_rms_ms(np.asarray([n.start_frame / float(sr) for n in vqt_act]), bpm, origin_sec=local_origin_sec)

        # Higher score wins: reward active coverage, BP fundamental-octave agreement, and tight grid alignment
        yin_score = 2.0 * yin_cov + 1.5 * yin_oct - (yin_rms / 100.0)
        vqt_score = 2.0 * vqt_cov + 1.5 * vqt_oct - (vqt_rms / 100.0)
        if vqt_act and (not yin_act or vqt_score > yin_score + 0.10):
            chosen_mono = vqt_act
            chosen_engine = "vqt_viterbi_48k"
        else:
            chosen_mono = yin_act if yin_act else vqt_act
            chosen_engine = "yin_viterbi_48k"

        # Anti-vibrato same-pitch merge corroborated by stem.aural rhythm.attack & Basic Pitch
        bp_by_pitch: dict[int, list[float]] = {}
        for bn in bp_active:
            bp_by_pitch.setdefault(bn.midi_note, []).append(bn.start_frame / float(sr))
        merged_mono = _merge_vibrato_same_pitch(
            chosen_mono,
            sr,
            attack_times_sec=att_times_sec,
            attack_strengths=att_strengths,
            bp_onsets_by_pitch=bp_by_pitch,
        )

        # Viterbi octave unwrapping (fixes isolated +12/-12 blips cleanly)
        unwrap_role = "bass" if ("bass" in fam_key or "tuba" in fam_key) else "melody"
        unwrapped_mono = unwrap_monophonic_octaves_viterbi(merged_mono, sr, role=unwrap_role)

        # Snap to crisp stem.aural physical rhythm.attack events when grid-improving
        snapped_mono, snapped_n = _snap_onsets_to_aural_attacks(
            unwrapped_mono,
            sr,
            attack_times_sec=att_times_sec,
            attack_strengths=att_strengths,
            master_clock=local_clock,
            max_snap_sec=0.030,
        )

        # Wrap into canonical single-voice horn part via split_horn_section_voices(max_voices=1)
        parts = split_horn_section_voices(
            snapped_mono,
            sr,
            instrument_family=fam_key,
            stem_id_prefix=stem_id,
            max_voices=1,
        )
        report.update(
            {
                "selected_engine": chosen_engine,
                "yin_notes": len(yin_act),
                "vqt_notes": len(vqt_act),
                "yin_coverage": round(yin_cov, 3),
                "vqt_coverage": round(vqt_cov, 3),
                "yin_bp_octave_agreement": round(yin_oct, 3),
                "vqt_bp_octave_agreement": round(vqt_oct, 3),
                "yin_grid_rms_ms": round(yin_rms, 2),
                "vqt_grid_rms_ms": round(vqt_rms, 2),
                "vibrato_merged": len(chosen_mono) - len(merged_mono),
                "aural_attacks_snapped": snapped_n,
                "final_part_count": len(parts),
                "final_note_count": sum(len(p["notes"]) for p in parts),
            }
        )
    else:
        # Path B: Multi-Horn Polyphonic Section -> Basic Pitch + 48 kHz VQT verification + AURAL attack snapping!
        vqt_verified, weak_dropped, oct_pruned = _verify_poly_notes_with_vqt(bp_active, h_mono, sr)
        snapped_poly, snapped_n = _snap_onsets_to_aural_attacks(
            vqt_verified,
            sr,
            attack_times_sec=att_times_sec,
            attack_strengths=att_strengths,
            master_clock=local_clock,
            max_snap_sec=0.040,
        )
        parts = split_horn_section_voices(
            snapped_poly,
            sr,
            instrument_family=fam_key,
            stem_id_prefix=stem_id,
            max_voices=max_voices,
        )
        report.update(
            {
                "selected_engine": "basic_pitch_vqt_aural_reconciled",
                "vqt_weak_dropped": weak_dropped,
                "vqt_octave_ghosts_pruned": oct_pruned,
                "aural_attacks_snapped": snapped_n,
                "final_part_count": len(parts),
                "final_note_count": sum(len(p["notes"]) for p in parts),
            }
        )

    # Shift local frame offsets back by start_frame so callers map onto master clock cleanly
    if start_frame > 0:
        for p in parts:
            p["notes"] = [
                NoteCandidate(
                    start_frame=n.start_frame + start_frame,
                    end_frame=n.end_frame + start_frame,
                    midi_note=n.midi_note,
                    velocity=n.velocity,
                    confidence=n.confidence,
                    cents=n.cents,
                    stem_id=p["id"],
                    detector=n.detector,
                    is_drum=n.is_drum,
                    uncertainty=list(n.uncertainty),
                )
                for n in p["notes"]
            ]

    return {
        "parts": parts,
        "report": report,
        "activity": activity,
    }
