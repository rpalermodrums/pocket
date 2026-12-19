# SPDX-License-Identifier: AGPL-3.0-only
"""Chalk: dedicated multi-track/multi-part audio transcription and notation for AURAL and Pocket.

Mark out the parts, notes and notation of a recording without cutting the cloth:
- `chalk_separate`: Multi-part SAM Audio separation (peel / hybrid / parallel) or opt-in HPSS+register
- `chalk_transcribe`: Multi-part transcription into an immutable AURAL edition (hypothesis ledger + draft score)
- `chalk_inspect`: Read-only summary of parts, roles, tuning, bleed ledger, conflicts and quantization residuals
- `chalk_export`: Export ensemble and individual parts to SMF (incl. GM Ch.10 drums), ABC and MusicXML 4.0
- `chalk_promote`: Explicitly promote a reviewed Chalk draft into an authored `pocket.aural-score/v1` edition
"""
from __future__ import annotations

import copy
import json
import math
import re
import shutil
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from .assets import identify_audio
from .aural_bridge import aural_to_material
from .aural_build import aural_build
from .aural_drum_grid import aural_tempo_summary
from .aural_harmony import _compute_chroma_vector, estimate_tonal_hypotheses
from .aural_score import attach_score_dict, validate_score_document
from .aural_score_export import export_quantized_midi_bytes, export_score_document
from .aural_store import _reader, extend_record
from .aural_tools import aural_validate
from .chalk_analysis import (
    detect_onset_origin_frame,
    detect_tonal_bar1_frame,
    estimate_instrumentation_and_style,
    estimate_key_hypotheses,
    estimate_meter_hypotheses,
    estimate_tempo_and_feel,
    extract_chord_changes,
)
from .chalk_dsp import (
    NoteCandidate,
    classify_stem_role,
    split_horn_section_voices,
    split_tonal_notes_to_parts,
    transcribe_audio_notes,
)
from .chalk_engrave import build_score_from_parts, quantize_notes_mdl
from .chalk_reconcile import (
    ensure_aural_store,
    query_aural_layer,
    reconcile_master_clock_with_aural,
    reconcile_stem_notes_with_aural,
)
from .chalk_separation import arbitrate_cross_stem_bleed, chalk_separate
from .errors import PocketError

TRANSCRIPTION_DOC_SCHEMA = "pocket.chalk-transcription/v1"
TRANSCRIPTION_RECEIPT_SCHEMA = "pocket.chalk-transcribe/v1"
INSPECT_SCHEMA = "pocket.chalk-inspect/v1"
EXPORT_SCHEMA = "pocket.chalk-export/v1"
PROMOTE_SCHEMA = "pocket.chalk-promote/v1"
PRODUCER = "pocket.chalk/v1"
STATUS_LAYER = "x.pocket.chalk_transcription"
_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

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


def _parse_qn(val: Any, label: str) -> Fraction:
    if isinstance(val, Fraction):
        return val
    if isinstance(val, int) and not isinstance(val, bool):
        return Fraction(val, 1)
    if isinstance(val, list) and len(val) == 2 and all(type(x) is int for x in val) and val[1] > 0:
        return Fraction(val[0], val[1])
    if isinstance(val, dict) and set(val.keys()) == {"n", "d"} and type(val["n"]) is int and type(val["d"]) is int and val["d"] > 0:
        return Fraction(val["n"], val["d"])
    raise PocketError(f"{label} must be an integer, [n, d], or {{'n': n, 'd': d}} rational")


def _parse_tempo_map(tempo_bpm: float | None, tempo_map: list[dict] | None) -> list[tuple[Fraction, Fraction]] | None:
    if tempo_map is not None:
        if not isinstance(tempo_map, list) or not tempo_map:
            raise PocketError("tempo_map must be a nonempty list of {at_qn, bpm} entries")
        pts = []
        for idx, row in enumerate(tempo_map):
            if not isinstance(row, dict) or "at_qn" not in row or "bpm" not in row:
                raise PocketError(f"tempo_map[{idx}] requires at_qn and bpm")
            at = _parse_qn(row["at_qn"], f"tempo_map[{idx}].at_qn")
            bpm_raw = row["bpm"]
            bpm = Fraction(str(bpm_raw)) if isinstance(bpm_raw, (int, float)) else _parse_qn(bpm_raw, f"tempo_map[{idx}].bpm")
            if bpm <= 0 or bpm > 600:
                raise PocketError(f"tempo_map[{idx}].bpm must be in (0, 600]")
            pts.append((at, bpm))
        if pts[0][0] != 0 or any(pts[i][0] >= pts[i + 1][0] for i in range(len(pts) - 1)):
            raise PocketError("tempo_map points must strictly increase from at_qn=0")
        return pts
    if tempo_bpm is not None:
        if type(tempo_bpm) not in (int, float) or not math.isfinite(tempo_bpm) or not (20.0 <= float(tempo_bpm) <= 400.0):
            raise PocketError("tempo_bpm must be a finite number in [20, 400]")
        return [(Fraction(0), Fraction(str(round(float(tempo_bpm), 4))))]
    return None


def _build_measures(
    *,
    measures: list[dict] | None,
    meter: list[int] | None,
    duration_sec: float,
    tempo_map: list[tuple[Fraction, Fraction]],
) -> list[dict]:
    if measures is not None:
        if not isinstance(measures, list) or not measures:
            raise PocketError("measures must be a nonempty list")
        parsed = []
        for idx, m in enumerate(measures):
            parsed.append({
                "number": int(m["number"]),
                "start_qn": _parse_qn(m["start_qn"], f"measures[{idx}].start_qn"),
                "duration_qn": _parse_qn(m["duration_qn"], f"measures[{idx}].duration_qn"),
                "beats": int(m["beats"]),
                "beat_type": int(m["beat_type"]),
                "pickup": bool(m.get("pickup", False)),
            })
        return parsed

    beats, beat_type = (4, 4) if meter is None else (int(meter[0]), int(meter[1]))
    if not (1 <= beats <= 32) or beat_type <= 0 or (beat_type & (beat_type - 1)):
        raise PocketError("meter must be [beats, beat_type] with power-of-two beat_type")
    bar_qn = Fraction(4 * beats, beat_type)
    # Estimate total QN spanned by duration_sec along tempo_map
    rem_sec = Fraction.from_float(max(0.1, duration_sec)).limit_denominator(10000)
    total_qn = Fraction(0)
    for idx, (s_qn, bpm) in enumerate(tempo_map):
        if idx + 1 < len(tempo_map):
            seg_qn = tempo_map[idx + 1][0] - s_qn
            seg_sec = seg_qn * Fraction(60) / bpm
            if rem_sec <= seg_sec:
                total_qn = s_qn + rem_sec * bpm / Fraction(60)
                rem_sec = Fraction(0)
                break
            rem_sec -= seg_sec
            total_qn = tempo_map[idx + 1][0]
        else:
            total_qn = s_qn + rem_sec * bpm / Fraction(60)
    n_bars = max(1, math.ceil(float(total_qn / bar_qn)))
    out = []
    cur = Fraction(0)
    for b_idx in range(n_bars):
        out.append({
            "number": b_idx + 1,
            "start_qn": cur,
            "duration_qn": bar_qn,
            "beats": beats,
            "beat_type": beat_type,
            "pickup": False,
        })
        cur += bar_qn
    return out


def _infer_key_signature(audio_pcm: np.ndarray, sr: int) -> tuple[dict, str]:
    mono = np.mean(audio_pcm, axis=1) if audio_pcm.ndim == 2 else audio_pcm
    chroma = _compute_chroma_vector(mono, sr)
    hyps = estimate_tonal_hypotheses(chroma)
    if not hyps:
        return {"fifths": 0, "mode": "major"}, "default_fallback"
    top = hyps[0]
    key_str = str(top.get("key") or "C major")
    parts = key_str.split()
    tonic = parts[0] if parts else "C"
    mode = "minor" if (len(parts) > 1 and parts[1].lower().startswith("min")) else "major"
    fifths = (_TONIC_TO_FIFTHS_MIN if mode == "minor" else _TONIC_TO_FIFTHS_MAJ).get(tonic, 0)
    return {"fifths": fifths, "mode": mode}, "hypothesis"


def _infer_tempo_bpm(parent_aural_path: str | None, audio_path: str) -> tuple[float, str]:
    if parent_aural_path is not None:
        try:
            ts = aural_tempo_summary(path=parent_aural_path)
            rec = ts.get("recommended_bpm")
            if rec is not None and 20.0 <= float(rec) <= 400.0:
                return round(float(rec), 3), "hypothesis"
        except PocketError:
            pass
    # Quick temporary dj_prep tempo probe if no tempo was declared
    try:
        with tempfile.TemporaryDirectory(prefix="pocket-chalk-tempo-") as td:
            tmp_a = str(Path(td) / "probe.aural")
            aural_build(path=audio_path, output_path=tmp_a, profile="dj_prep")
            ts = aural_tempo_summary(path=tmp_a)
            rec = ts.get("recommended_bpm")
            if rec is not None and 20.0 <= float(rec) <= 400.0:
                return round(float(rec), 3), "hypothesis"
    except PocketError:
        pass
    return 120.0, "default_fallback"


def chalk_transcribe(
    *,
    output_path: str,
    audio_path: str | None = None,
    parent_aural_path: str | None = None,
    stems: list[dict] | None = None,
    separation: dict | None = None,
    title: str = "Chalk Transcription",
    start_frame: int = 0,
    end_frame: int | None = None,
    tempo_bpm: float | None = None,
    tempo_map: list[dict] | None = None,
    meter: list[int] | None = None,
    measures: list[dict] | None = None,
    key_signature: dict | None = None,
    allow_triplets: bool = True,
    swing_notation: str = "unequal_tuplet",
    arbitrate_bleed: bool = True,
    bleed_dominance_db: float = 6.0,
    backend: str = "deterministic",
    ml_config: dict | None = None,
    extract_harmony: bool = True,
    auto_align_downbeat: bool = True,
    analyze_profile: bool = True,
    grid_feel: str = "auto",
    tonal_focus: bool = False,
    tonal_layout: str = "auto",  # "auto" | "trio" | "piano"
    include_drums: bool = False,
    horns_focus: bool = False,
    horn_prompts: list[str] | None = None,
    max_horn_voices: int = 3,
    aural_reconcile: bool | None = None,
    aural_work_dir: str | None = None,
) -> dict[str, Any]:
    """Transcribe single-mix or multi-track audio into an immutable AURAL edition with draft notation."""
    if audio_path is None and parent_aural_path is None:
        raise PocketError("Supply audio_path (and optionally parent_aural_path)")
    if audio_path is None:
        raise PocketError("audio_path is required to decode audio for transcription")

    use_aural_reconcile = bool(horns_focus) if aural_reconcile is None else bool(aural_reconcile)

    out_p = Path(output_path).expanduser().resolve()
    if out_p.exists() or out_p.is_symlink():
        raise PocketError("chalk_transcribe output_path already exists; choose a fresh .aural path")

    src_audio = Path(audio_path).expanduser().resolve()
    asset = identify_audio(src_audio)
    sr = asset["sample_rate"]
    total_frames = asset["frames"]
    stop = total_frames if end_frame is None else end_frame
    if type(start_frame) is not int or not (0 <= start_frame < stop <= total_frames):
        raise PocketError("Invalid [start_frame, end_frame) bounds for chalk_transcribe")

    # Stage 1: Resolve source stems (pre-separated, SAM/HPSS separation, or single unseparated track)
    separation_receipt: dict[str, Any] | None = None
    stem_specs: list[dict[str, Any]] = []
    from_separation = False

    if stems is not None:
        if not isinstance(stems, list) or not 1 <= len(stems) <= 16:
            raise PocketError("stems must be a list of 1 to 16 stem descriptors")
        seen_ids = set()
        for idx, st in enumerate(stems):
            if not isinstance(st, dict) or not st.get("path"):
                raise PocketError(f"stems[{idx}] requires a path")
            sid = str(st.get("id") or f"part_{idx + 1}")
            if not _ID_RE.fullmatch(sid) or sid in seen_ids:
                raise PocketError(f"Invalid or duplicate stem id {sid!r}")
            seen_ids.add(sid)
            stem_specs.append({**st, "id": sid, "kind": st.get("kind", "session_stem")})
    elif separation is not None:
        if not isinstance(separation, dict):
            raise PocketError("separation must be an object")
        sep_kwargs = dict(separation)
        sep_kwargs.setdefault("source_path", str(src_audio))
        sep_kwargs.setdefault("start_frame", start_frame)
        sep_kwargs.setdefault("end_frame", stop)
        if "output_dir" not in sep_kwargs:
            raise PocketError("separation requires an explicit fresh output_dir")
        # In horns_focus mode with SAM Audio, isolate only horn/woodwind prompts directly (zero bass/drums staves!).
        # In tonal_focus mode with SAM Audio, peel ONLY drums in one fast pass so 100% of bass, harmony,
        # and melody stay intact in the tonal residual (avoiding quiet-bass dropouts), optionally keeping
        # the isolated drums stem when include_drums=True!
        if horns_focus and sep_kwargs.get("mode", "sam") == "sam" and "parts" not in sep_kwargs and "preset" not in sep_kwargs:
            prompts_list = [str(p).strip() for p in (horn_prompts or ["horns"]) if str(p).strip()]
            sep_kwargs.setdefault("strategy", "parallel")
            sep_kwargs["parts"] = [
                {
                    "id": re.sub(r"[^A-Za-z0-9_]+", "_", pr.lower()).strip("_") or f"horn_{idx + 1}",
                    "name": pr.title(),
                    "prompt": pr,
                    "role": "melody" if idx == 0 else "harmony",
                    "clef": "bass" if "trombone" in pr.lower() or "bassoon" in pr.lower() else "treble",
                }
                for idx, pr in enumerate(prompts_list)
            ]
        elif tonal_focus and sep_kwargs.get("mode", "sam") == "sam" and "parts" not in sep_kwargs and "preset" not in sep_kwargs:
            sep_kwargs["strategy"] = "peel"
            sep_kwargs["parts"] = [
                {"id": "drums", "name": "Drums", "prompt": "drums", "role": "drums", "clef": "percussion"},
            ]
        separation_receipt = chalk_separate(**sep_kwargs)
        if not separation_receipt.get("available"):
            return {
                "schema": TRANSCRIPTION_RECEIPT_SCHEMA,
                "kind": "capability_refusal",
                "available": False,
                "status": separation_receipt.get("status", "unavailable"),
                "error": separation_receipt.get("error") or "Separation unavailable",
                "separation": separation_receipt,
                "fallback_applied": False,
            }
        from_separation = True
        if tonal_focus and separation_receipt.get("unassigned_residual") and separation_receipt["unassigned_residual"].get("path"):
            by_sep_id = {st["id"]: st for st in separation_receipt["stems"]}
            if "bass" in by_sep_id:
                stem_specs.append({
                    "id": "upper_tonal",
                    "name": "Upper Tonal (Drums & Bass Peeled)",
                    "path": separation_receipt["unassigned_residual"]["path"],
                    "role": "harmony",
                    "clef": "treble",
                    "origin_frame": start_frame,
                    "kind": "separation_estimate",
                    "hallucination_flags": [],
                })
                b_st = by_sep_id["bass"]
                stem_specs.append({
                    "id": "bass",
                    "name": b_st.get("name") or "Bass",
                    "path": b_st["path"],
                    "prompt": b_st.get("prompt"),
                    "role": "bass",
                    "clef": "bass",
                    "midi_program": 32,
                    "mode": "monophonic",
                    "min_midi": 28,
                    "max_midi": 55,
                    "origin_frame": b_st.get("origin_frame", start_frame),
                    "kind": "separation_estimate",
                    "hallucination_flags": b_st.get("hallucination_flags", []),
                })
            else:
                stem_specs.append({
                    "id": "tonal_mix",
                    "name": "Tonal Mix (Drums Peeled)",
                    "path": separation_receipt["unassigned_residual"]["path"],
                    "role": "harmony",
                    "clef": "treble",
                    "origin_frame": start_frame,
                    "kind": "separation_estimate",
                    "hallucination_flags": [],
                })
            if include_drums and "drums" in by_sep_id:
                d_st = by_sep_id["drums"]
                stem_specs.append({
                    "id": "drums",
                    "name": d_st.get("name") or "Drums",
                    "path": d_st["path"],
                    "prompt": d_st.get("prompt"),
                    "role": "drums",
                    "clef": "percussion",
                    "midi_program": 0,
                    "mode": "drums",
                    "origin_frame": d_st.get("origin_frame", start_frame),
                    "kind": "separation_estimate",
                    "hallucination_flags": d_st.get("hallucination_flags", []),
                })
        else:
            for st in separation_receipt["stems"]:
                stem_specs.append({
                    "id": st["id"],
                    "name": st["name"],
                    "path": st["path"],
                    "prompt": st.get("prompt"),
                    "role": st.get("role"),
                    "clef": st.get("clef"),
                    "midi_program": st.get("midi_program"),
                    "transpose_chromatic": st.get("transpose_chromatic", 0),
                    "transpose_diatonic": st.get("transpose_diatonic", 0),
                    "origin_frame": st.get("origin_frame", start_frame),
                    "kind": "separation_estimate",
                    "hallucination_flags": st.get("hallucination_flags", []),
                })
            _score_role_order = {"melody": 0, "keys": 1, "harmony": 2, "pitched": 3, "bass": 4, "drums": 5}
            stem_specs.sort(key=lambda s: _score_role_order.get(str(s.get("role") or "pitched"), 3))
    else:
        stem_specs.append({
            "id": "main",
            "name": "Main",
            "path": str(src_audio),
            "origin_frame": 0,
            "kind": "master_mix",
        })

    # Stage 2: Resolve origin alignment, tempo/feel, beat phase, meter/measures, key, harmony, and musical profile
    mix_pcm, _ = sf.read(str(src_audio), start=start_frame, stop=stop, dtype="float64", always_2d=True)

    # Trim leading silence for grid alignment when clock/measures weren't explicitly pinned from frame 0
    origin_info = {"origin_frame": 0, "leading_silence_sec": 0.0, "trimmed": False}
    if auto_align_downbeat and start_frame == 0 and tempo_map is None and measures is None:
        origin_info = detect_onset_origin_frame(mix_pcm, sr)
    local_origin = int(origin_info["origin_frame"])

    # Optional AURAL-first cross-referenced clock & per-stem AURAL store setup
    aural_tmp_ctx: tempfile.TemporaryDirectory | None = None
    reconcile_work_dir: str | None = None
    master_aural_path: str | None = None
    stem_aural_paths: dict[str, str] = {}
    residual_paths: dict[str, str | None] = {}
    residual_aural_paths: dict[str, str | None] = {}
    master_aural_clock: dict[str, Any] | None = None
    aural_stem_reports: list[dict[str, Any]] = []

    if use_aural_reconcile:
        if aural_work_dir is not None:
            reconcile_work_dir = str(Path(aural_work_dir).expanduser().resolve())
            Path(reconcile_work_dir).mkdir(parents=True, exist_ok=True)
        else:
            aural_tmp_ctx = tempfile.TemporaryDirectory(prefix="pocket-chalk-reconcile-")
            reconcile_work_dir = aural_tmp_ctx.name

        master_aural_path, _ = ensure_aural_store(
            str(src_audio),
            aural_path=parent_aural_path,
            work_dir=reconcile_work_dir,
            label="master",
            profile="dj_prep",
        )
        # Build/reuse per-stem .aural (and sibling residual.aural) stores and gather stem attack onsets
        probe_stem_onsets: list[float] = []
        for st in stem_specs:
            sid = st["id"]
            st_p = Path(st["path"]).expanduser().resolve()
            st_ap, _ = ensure_aural_store(
                str(st_p),
                aural_path=st.get("aural_path"),
                work_dir=reconcile_work_dir,
                label=f"stem_{sid}",
                profile="dj_prep",
            )
            stem_aural_paths[sid] = st_ap
            # Auto-discover sibling residual.wav when not explicitly provided
            res_p = st.get("residual_path")
            if res_p is None:
                sib = st_p.parent / "residual.wav"
                if sib.exists() and sib.resolve() != st_p:
                    res_p = str(sib.resolve())
                elif separation_receipt and (separation_receipt.get("unassigned_residual") or {}).get("path"):
                    cand_r = Path(separation_receipt["unassigned_residual"]["path"]).expanduser().resolve()
                    if cand_r.exists() and cand_r != st_p:
                        res_p = str(cand_r)
            residual_paths[sid] = str(Path(res_p).expanduser().resolve()) if res_p and Path(res_p).exists() else None
            if residual_paths[sid] is not None:
                res_ap, _ = ensure_aural_store(
                    str(residual_paths[sid]),
                    aural_path=st.get("residual_aural_path"),
                    work_dir=reconcile_work_dir,
                    label=f"residual_{sid}",
                    profile="dj_prep",
                )
                residual_aural_paths[sid] = res_ap
            else:
                residual_aural_paths[sid] = None
            att_rows, att_sr, _ = query_aural_layer(st_ap, "rhythm.attack")
            st_orig_sec = int(st.get("origin_frame", 0)) / float(sr)
            for ar in att_rows:
                t_master = st_orig_sec + (float(ar["start_frame"]) / float(att_sr))
                if (start_frame / float(sr)) <= t_master <= (stop / float(sr)):
                    probe_stem_onsets.append(t_master - (start_frame / float(sr)))

    parsed_tm = _parse_tempo_map(tempo_bpm, tempo_map)
    tempo_info: dict[str, Any] | None = None
    if use_aural_reconcile and master_aural_path is not None:
        decl_bpm_val = float(parsed_tm[0][1]) if parsed_tm is not None else None
        master_aural_clock = reconcile_master_clock_with_aural(
            master_aural_path,
            mix_audio=mix_pcm,
            mix_sr=sr,
            origin_frame=local_origin,
            stem_onsets_sec=probe_stem_onsets,
            declared_bpm=decl_bpm_val,
        )
        tempo_info = master_aural_clock["tempo_info"]
        if parsed_tm is None:
            clock_basis = "hypothesis"
            parsed_tm = [(Fraction(0), Fraction(str(round(float(master_aural_clock["tempo_bpm"]), 4))))]
        else:
            clock_basis = "authored"
    elif parsed_tm is not None:
        clock_basis = "authored"
        if analyze_profile:
            tempo_info = estimate_tempo_and_feel(
                mix_pcm, sr, origin_frame=local_origin, declared_bpm=float(parsed_tm[0][1])
            )
    else:
        # Use up to 90s of the full file for stable tempo/feel estimation so short intros don't fold to half-time,
        # then re-anchor beat_phase_sec on the exact passage mix_pcm at that resolved BPM!
        wide_stop = min(total_frames, start_frame + round(90.0 * sr))
        if wide_stop > stop + round(5.0 * sr):
            wide_pcm, _ = sf.read(str(src_audio), start=start_frame, stop=wide_stop, dtype="float64", always_2d=True)
            wide_info = estimate_tempo_and_feel(wide_pcm, sr, origin_frame=local_origin)
            raw_wide_bpm = wide_info.get("tempo_bpm")
            inferred_bpm = float(raw_wide_bpm) if raw_wide_bpm is not None else 0.0
            if inferred_bpm > 0.0:
                tempo_info = estimate_tempo_and_feel(
                    mix_pcm, sr, origin_frame=local_origin, declared_bpm=inferred_bpm
                )
                # Preserve wider-window feel & stability if passage is sparse
                if wide_info.get("confidence", 0.0) > tempo_info.get("confidence", 0.0):
                    tempo_info["feel"] = wide_info["feel"]
                    tempo_info["is_swing"] = wide_info["is_swing"]
                    tempo_info["swing_ratio"] = wide_info["swing_ratio"]
                    tempo_info["swing_to_straight_ratio"] = wide_info["swing_to_straight_ratio"]
                tempo_info["tempo_candidates"] = wide_info["tempo_candidates"]
                tempo_info["tempo_stability"] = wide_info["tempo_stability"]
            else:
                tempo_info = wide_info
        else:
            tempo_info = estimate_tempo_and_feel(mix_pcm, sr, origin_frame=local_origin)
            raw_inf_bpm = tempo_info.get("tempo_bpm")
            inferred_bpm = float(raw_inf_bpm) if raw_inf_bpm is not None else 0.0
        if tempo_info is not None and tempo_info.get("pulse_detected") is False:
            inferred_bpm = float(tempo_info.get("fallback_clock_bpm") or 120.0)
            clock_basis = "proportional_unpulsed_fallback"
        elif inferred_bpm <= 0.0:
            inferred_bpm, clock_basis = _infer_tempo_bpm(parent_aural_path, str(src_audio))
        else:
            clock_basis = "hypothesis"
        parsed_tm = [(Fraction(0), Fraction(str(round(inferred_bpm, 4))))]

    # Beat-phase clock alignment: lock grid_origin_frame onto the true beat-grid phase (not just first non-silent sample!)
    if use_aural_reconcile and master_aural_clock is not None and auto_align_downbeat and tempo_map is None and measures is None:
        # Lock directly to master.aural's reconciled origin_seconds (already half-beat skank verified!)
        local_grid_origin = max(0, round(float(master_aural_clock["origin_seconds"]) * sr))
        beat_phase_frames = local_grid_origin - local_origin
    else:
        beat_phase_frames = 0
        if (
            auto_align_downbeat
            and tempo_map is None
            and measures is None
            and tempo_info is not None
            and clock_basis != "proportional_unpulsed_fallback"
        ):
            beat_sec = 60.0 / float(parsed_tm[0][1])
            ph_sec = float(tempo_info.get("beat_phase_sec", 0.0)) % beat_sec
            # Align beat phase when tempo is inferred OR when leading silence was trimmed (so authored frame-0 fixtures stay exact)
            if clock_basis == "hypothesis" or local_origin > 0:
                # Wrap phase into [-0.25*beat, +0.75*beat) relative to local_origin so we never chop a Beat-1 attack
                if ph_sec > 0.75 * beat_sec and local_origin >= round((beat_sec - ph_sec) * sr):
                    ph_sec -= beat_sec
                beat_phase_frames = round(ph_sec * sr)
        local_grid_origin = max(0, local_origin + beat_phase_frames)
    grid_origin_frame = start_frame + local_grid_origin
    origin_info = {
        **origin_info,
        "beat_phase_shift_sec": round(beat_phase_frames / float(sr), 4),
        "local_grid_origin_frame": local_grid_origin,
    }

    # In tonal_focus mode, prefer drum-free tonal audio (sum of non-drum stems if bass+upper_tonal are separated,
    # or single tonal_mix stem) for tonal Bar-1 alignment, key estimation, and chord extraction.
    tonal_pcm = mix_pcm
    tonal_sr = sr
    tonal_win_start_master = start_frame
    pitched_stem_specs = [s for s in stem_specs if s.get("role") != "drums" and s.get("clef") != "percussion"]
    if tonal_focus and pitched_stem_specs:
        first_p = Path(pitched_stem_specs[0]["path"]).expanduser().resolve()
        if first_p != src_audio:
            acc_pcm: np.ndarray | None = None
            acc_sr: int | None = None
            acc_win_start: int | None = None
            for pst in pitched_stem_specs:
                pp = Path(pst["path"]).expanduser().resolve()
                pa = identify_audio(pp)
                p_sr = int(pa["sample_rate"])
                p_orig = int(pst.get("origin_frame", 0))
                p_lo = max(0, round((start_frame - p_orig) * p_sr / sr))
                p_hi = min(pa["frames"], round((stop - p_orig) * p_sr / sr))
                if p_lo < p_hi:
                    arr_p, _ = sf.read(str(pp), start=p_lo, stop=p_hi, dtype="float64", always_2d=True)
                    if acc_pcm is None:
                        acc_pcm = arr_p.copy()
                        acc_sr = p_sr
                        acc_win_start = p_orig + round(p_lo * sr / p_sr)
                    elif p_sr == acc_sr:
                        n_c = min(len(acc_pcm), len(arr_p))
                        ch_c = min(acc_pcm.shape[1], arr_p.shape[1])
                        acc_pcm[:n_c, :ch_c] += arr_p[:n_c, :ch_c]
            if acc_pcm is not None and acc_sr is not None and acc_win_start is not None:
                tonal_pcm = acc_pcm
                tonal_sr = acc_sr
                tonal_win_start_master = acc_win_start

    # Tonal Bar-1 & pickup detection: skip drum-only count-ins so Measure 1 starts on the true tonal entry
    onset_shift_qn = Fraction(0)
    tonal_bar1_info: dict[str, Any] | None = None
    if (
        (tonal_focus or horns_focus)
        and auto_align_downbeat
        and tempo_map is None
        and measures is None
        and clock_basis != "proportional_unpulsed_fallback"
    ):
        t_grid_idx = max(0, round((grid_origin_frame - tonal_win_start_master) * tonal_sr / sr))
        tonal_bar1_info = detect_tonal_bar1_frame(
            tonal_pcm,
            tonal_sr,
            tempo_bpm=float(parsed_tm[0][1]),
            beat_phase_sec=0.0,
            origin_frame=t_grid_idx,
        )
        if use_aural_reconcile:
            # Preserve master.aural's exact beat phase: only skip whole bars of leading drum/silence count-in,
            # never inserting a half-beat pickup that shifts beats off master.aural's rhythm.grid!
            skipped_bars = max(0, int(tonal_bar1_info.get("skipped_beats", 0)) // 4)
            if skipped_bars > 0:
                beat_frames_m = round((60.0 / float(parsed_tm[0][1])) * sr)
                grid_origin_frame = max(start_frame, grid_origin_frame + skipped_bars * 4 * beat_frames_m)
                local_grid_origin = max(0, grid_origin_frame - start_frame)
            origin_info = {
                **origin_info,
                "local_grid_origin_frame": local_grid_origin,
                "tonal_bar1_skipped_beats": skipped_bars * 4,
                "has_pickup": False,
                "pickup_qn": [0, 1],
            }
        else:
            grid_origin_frame = max(start_frame, tonal_win_start_master + round(tonal_bar1_info["bar1_frame"] * sr / tonal_sr))
            local_grid_origin = max(0, grid_origin_frame - start_frame)
            if tonal_bar1_info.get("has_pickup"):
                pk = tonal_bar1_info.get("pickup_qn", [1, 2])
                onset_shift_qn = Fraction(int(pk[0]), int(pk[1]))
            origin_info = {
                **origin_info,
                "local_grid_origin_frame": local_grid_origin,
                "tonal_bar1_skipped_beats": tonal_bar1_info["skipped_beats"],
                "has_pickup": bool(tonal_bar1_info["has_pickup"]),
                "pickup_qn": [onset_shift_qn.numerator, onset_shift_qn.denominator],
            }

    meter_info: dict[str, Any] | None = None
    resolved_meter = meter
    if measures is None and meter is None and analyze_profile:
        meter_info = estimate_meter_hypotheses(
            mix_pcm,
            sr,
            tempo_bpm=float(parsed_tm[0][1]),
            beat_phase_sec=0.0,
            origin_frame=local_grid_origin,
            feel=str((tempo_info or {}).get("feel", "straight_8th")),
        )
        resolved_meter = meter_info["recommended_meter"]
        meter_basis = "hypothesis"
    elif measures is not None or meter is not None:
        meter_basis = "authored"
    else:
        meter_basis = "default_fallback"

    passage_dur_sec = max(0.1, (stop - grid_origin_frame) / float(sr))
    resolved_measures = _build_measures(
        measures=measures, meter=resolved_meter, duration_sec=passage_dur_sec, tempo_map=parsed_tm
    )
    if onset_shift_qn > 0 and measures is None and resolved_measures:
        m0_beats = resolved_measures[0]["beats"]
        m0_bt = resolved_measures[0]["beat_type"]
        full_bar_qn = Fraction(4 * m0_beats, m0_bt)
        if onset_shift_qn < full_bar_qn:
            for rm in resolved_measures:
                rm["start_qn"] = rm["start_qn"] + onset_shift_qn
            resolved_measures.insert(
                0,
                {
                    "number": 0,
                    "start_qn": Fraction(0),
                    "duration_qn": onset_shift_qn,
                    "beats": m0_beats,
                    "beat_type": m0_bt,
                    "pickup": True,
                },
            )
        else:
            onset_shift_qn = Fraction(0)
    total_qn = resolved_measures[-1]["start_qn"] + resolved_measures[-1]["duration_qn"]

    tonal_bar1_idx = max(0, round((grid_origin_frame - tonal_win_start_master) * tonal_sr / sr))
    key_info: dict[str, Any] | None = None
    if key_signature is not None:
        if not isinstance(key_signature, dict) or "fifths" not in key_signature or "mode" not in key_signature:
            raise PocketError("key_signature requires fifths (-7..7) and mode ('major'|'minor'|'none')")
        resolved_ks = {"fifths": int(key_signature["fifths"]), "mode": str(key_signature["mode"])}
        key_basis = "authored"
    else:
        key_info = estimate_key_hypotheses(tonal_pcm, tonal_sr, origin_frame=tonal_bar1_idx)
        rk = key_info["recommended_key"]
        resolved_ks = {"fifths": int(rk["fifths"]), "mode": str(rk["mode"])}
        key_basis = "hypothesis" if key_info["hypotheses"] else "default_fallback"

    harmony_analysis: dict[str, Any] | None = None
    extracted_harmony: list[dict[str, Any]] | None = None
    if extract_harmony:
        pickup_frames_tonal = round(float(onset_shift_qn) * 60.0 / float(parsed_tm[0][1]) * tonal_sr)
        chord_origin_tonal = max(0, tonal_bar1_idx - pickup_frames_tonal)
        harmony_analysis = extract_chord_changes(
            tonal_pcm,
            tonal_sr,
            origin_frame=chord_origin_tonal,
            tempo_map=parsed_tm,
            measures=resolved_measures,
            key_signature=resolved_ks,
        )
        extracted_harmony = harmony_analysis["harmony"] or None

    musical_profile: dict[str, Any] | None = None
    if analyze_profile:
        inst_style = estimate_instrumentation_and_style(
            mix_pcm,
            sr,
            tempo_info=tempo_info or {"tempo_bpm": float(parsed_tm[0][1]), "feel": "straight_8th", "is_swing": False, "swing_ratio": 0.5},
            meter_info=meter_info or {
                "recommended_meter": [resolved_measures[0]["beats"], resolved_measures[0]["beat_type"]],
                "label": f"{resolved_measures[0]['beats']}/{resolved_measures[0]['beat_type']}",
                "downbeat_offset_beats": 0,
                "hypotheses": [],
            },
            key_info=key_info or {"recommended_key": {**resolved_ks, "label": f"fifths={resolved_ks['fifths']} {resolved_ks['mode']}"}, "hypotheses": []},
            harmony_summary=(harmony_analysis or {}).get("summary"),
            origin_frame=local_origin,
        )
        musical_profile = {
            "origin": {**origin_info, "master_origin_frame": grid_origin_frame},
            "tempo_and_feel": tempo_info,
            "meter": meter_info or {
                "recommended_meter": [resolved_measures[0]["beats"], resolved_measures[0]["beat_type"]],
                "label": f"{resolved_measures[0]['beats']}/{resolved_measures[0]['beat_type']}",
                "basis": meter_basis,
            },
            "key": key_info or {"recommended_key": resolved_ks, "basis": key_basis},
            "harmony_summary": (harmony_analysis or {}).get("summary"),
            **inst_style,
        }

    # Stage 3: Per-part note transcription + role classification
    notes_by_stem: dict[str, list[NoteCandidate]] = {}
    audio_by_stem: dict[str, np.ndarray] = {}
    sr_by_stem: dict[str, int] = {}
    part_meta_by_id: dict[str, dict[str, Any]] = {}
    tuning_samples: list[float] = []
    did_aural_reconcile_parts = False

    if use_aural_reconcile and master_aural_clock is not None:
        new_specs_r: list[dict[str, Any]] = []
        new_notes_r: dict[str, list[NoteCandidate]] = {}
        new_meta_r: dict[str, dict[str, Any]] = {}
        for st in stem_specs:
            sid = st["id"]
            st_path = Path(st["path"]).expanduser().resolve()
            st_asset = identify_audio(st_path)
            st_sr = int(st_asset["sample_rate"])
            st_origin = int(st.get("origin_frame", 0))
            local_lo = max(0, round((start_frame - st_origin) * st_sr / sr))
            local_hi = min(st_asset["frames"], round((stop - st_origin) * st_sr / sr))
            if local_lo >= local_hi:
                raise PocketError(f"Stem {sid} does not overlap master interval [{start_frame}, {stop})")
            st_pcm, _ = sf.read(str(st_path), start=local_lo, stop=local_hi, dtype="float64", always_2d=True)
            audio_by_stem[sid] = st_pcm
            sr_by_stem[sid] = st_sr

            fam_hint = str(st.get("instrument_family") or st.get("prompt") or st.get("name") or sid).lower()
            v_max = int(st.get("max_voices", max_horn_voices))
            part_ml_cfg = st.get("ml_config") or ml_config
            rec = reconcile_stem_notes_with_aural(
                str(st_path),
                stem_id=sid,
                prompt=fam_hint,
                stem_aural_path=stem_aural_paths[sid],
                master_clock=master_aural_clock,
                residual_path=residual_paths.get(sid),
                residual_aural_path=residual_aural_paths.get(sid),
                ml_config=part_ml_cfg,
                backend=str(st.get("backend") or backend),
                max_voices=v_max,
                start_frame=local_lo,
                end_frame=local_hi,
                min_midi=st.get("min_midi"),
                max_midi=st.get("max_midi"),
            )
            aural_stem_reports.append(rec["report"])
            r_parts = rec["parts"]
            if not r_parts:
                r_parts = [
                    {
                        "id": sid,
                        "name": str(st.get("name") or sid),
                        "role": str(st.get("role") or "melody"),
                        "clef": str(st.get("clef") or "treble"),
                        "midi_program": int(st.get("midi_program") or 65),
                        "transcriber_mode": "monophonic",
                        "notes": [],
                    }
                ]
            for hp in r_parts:
                pid = hp["id"]
                mapped_notes: list[NoteCandidate] = []
                for n in hp["notes"]:
                    sf_m = st_origin + round(n.start_frame * sr / st_sr)
                    ef_m = max(sf_m + 1, st_origin + round(n.end_frame * sr / st_sr))
                    mapped_notes.append(
                        NoteCandidate(
                            start_frame=sf_m,
                            end_frame=ef_m,
                            midi_note=n.midi_note,
                            velocity=n.velocity,
                            confidence=n.confidence,
                            cents=n.cents,
                            stem_id=pid,
                            detector=n.detector,
                            is_drum=n.is_drum,
                            uncertainty=list(n.uncertainty),
                        )
                    )
                new_specs_r.append(
                    {
                        "id": pid,
                        "name": hp["name"],
                        "path": st["path"],
                        "role": hp["role"],
                        "clef": hp["clef"],
                        "midi_program": hp["midi_program"],
                        "origin_frame": st_origin,
                        "kind": st.get("kind", "session_stem"),
                    }
                )
                new_notes_r[pid] = mapped_notes
                new_meta_r[pid] = {
                    "id": pid,
                    "name": hp["name"],
                    "kind": st.get("kind", "session_stem"),
                    "stem_sha256": st_asset["sha256"],
                    "stem_sample_rate": st_sr,
                    "origin_frame": st_origin,
                    "role": hp["role"],
                    "clef": hp["clef"],
                    "percussion": False,
                    "midi_program": int(hp["midi_program"]),
                    "transpose_chromatic": int(st.get("transpose_chromatic", 0)),
                    "transpose_diatonic": int(st.get("transpose_diatonic", 0)),
                    "transcriber_mode": "monophonic",
                    "backend": f"aural_reconciled:{rec['report'].get('selected_engine', 'hybrid')}",
                    "diagnostics": rec["report"],
                    "role_features": {},
                    "hallucination_flags": st.get("hallucination_flags", []),
                }
        stem_specs = new_specs_r
        notes_by_stem = new_notes_r
        part_meta_by_id = new_meta_r
        did_aural_reconcile_parts = True
    else:
        for st in stem_specs:
            sid = st["id"]
            st_path = Path(st["path"]).expanduser().resolve()
            st_asset = identify_audio(st_path)
            st_sr = int(st_asset["sample_rate"])
            sr_by_stem[sid] = st_sr
            st_origin = int(st.get("origin_frame", 0))  # master-clock origin frame
            # Map master interval [start_frame, stop) into stem-local frame coordinates at st_sr
            local_lo = max(0, round((start_frame - st_origin) * st_sr / sr))
            local_hi = min(st_asset["frames"], round((stop - st_origin) * st_sr / sr))
            if local_lo >= local_hi:
                raise PocketError(f"Stem {sid} does not overlap master interval [{start_frame}, {stop})")
            st_pcm, _ = sf.read(str(st_path), start=local_lo, stop=local_hi, dtype="float64", always_2d=True)
            audio_by_stem[sid] = st_pcm

            prompt_hint = st.get("prompt") or st.get("role") or st.get("name")
            role_guess = classify_stem_role(st_pcm, st_sr, prompt_hint=prompt_hint if st.get("kind") != "master_mix" else None)

            req_mode = st.get("mode")
            is_upper_tonal_stem = tonal_focus and sid == "upper_tonal"
            is_tonal_mix_stem = tonal_focus and sid == "tonal_mix"
            if (horns_focus or (tonal_focus and len(stem_specs) == 1) or is_upper_tonal_stem or is_tonal_mix_stem) and req_mode is None:
                t_mode = "polyphonic"
            elif req_mode is None:
                t_mode = role_guess["transcriber_mode"]
                # Use bleed-resilient VQT-Viterbi automatically for monophonic stems coming from ML separation!
                if from_separation and t_mode == "monophonic":
                    t_mode = "monophonic_bleed_resilient"
            else:
                t_mode = str(req_mode)

            is_stem_drums = (
                st.get("role") == "drums"
                or st.get("clef") == "percussion"
                or role_guess["role"] == "drums"
                or t_mode == "drums"
            )
            if horns_focus or (tonal_focus and len(stem_specs) == 1) or is_upper_tonal_stem or is_tonal_mix_stem:
                is_stem_drums = False
            part_backend = str(st.get("backend") or backend)
            # Basic Pitch ONNX is a pitched-instrument AMT model; route percussion stems to deterministic drum transcription
            # unless the caller explicitly overrode st["backend"].
            if part_backend in ("basic_pitch_onnx_cpu_v1", "basic_pitch_onnx_full_v1") and is_stem_drums and st.get("backend") is None:
                part_backend = "deterministic"
            part_ml_cfg = st.get("ml_config") or ml_config
            # For direct drum-free solo keyboard/ballad audio in tonal_focus, use a gentler onset threshold
            # so soft felt-piano chords are preserved (now safe thanks to order=3 peak & sustain-ripple guards).
            perc_kind_hint = ((musical_profile or {}).get("instrumentation") or {}).get("percussion_kind", "")
            is_soft_direct_mix = (
                tonal_focus
                and len(stem_specs) == 1
                and not from_separation
                and stems is None
                and perc_kind_hint != "drum_kit_or_full_percussion"
            )
            if part_backend == "basic_pitch_onnx_full_v1" and is_soft_direct_mix and isinstance(part_ml_cfg, dict):
                user_opts = dict(part_ml_cfg.get("options") or {})
                user_opts.setdefault("onset_threshold", 0.34)
                user_opts.setdefault("frame_threshold", 0.25)
                user_opts.setdefault("min_amplitude", 0.25)
                part_ml_cfg = {**part_ml_cfg, "options": user_opts}
            default_min_m = 38 if horns_focus else (48 if is_upper_tonal_stem else (28 if (is_tonal_mix_stem or (tonal_focus and len(stem_specs) == 1)) else None))
            default_max_m = 96 if horns_focus else (103 if (is_upper_tonal_stem or is_tonal_mix_stem or (tonal_focus and len(stem_specs) == 1)) else None)
            eff_min_midi = st.get("min_midi") if st.get("min_midi") is not None else default_min_m
            eff_max_midi = st.get("max_midi") if st.get("max_midi") is not None else default_max_m

            if part_backend == "deterministic":
                tr = transcribe_audio_notes(
                    pcm=st_pcm,
                    sample_rate=st_sr,
                    mode=t_mode,
                    backend="deterministic",
                    prompt_hint=prompt_hint if st.get("kind") != "master_mix" else None,
                    stem_id=sid,
                    min_midi=eff_min_midi,
                    max_midi=eff_max_midi,
                )
                # Map stem-local frames (at st_sr) cleanly onto the master clock (at sr)
                cand_notes = []
                for n in tr["notes"]:
                    sf_m = st_origin + round((n["start_frame"] + local_lo) * sr / st_sr)
                    ef_m = max(sf_m + 1, st_origin + round((n["end_frame"] + local_lo) * sr / st_sr))
                    cand_notes.append(
                        NoteCandidate(
                            start_frame=sf_m,
                            end_frame=ef_m,
                            midi_note=n["midi_note"],
                            velocity=n["velocity"],
                            confidence=n["confidence"],
                            cents=n["cents"],
                            stem_id=sid,
                            detector=n["detector"],
                            is_drum=n["is_drum"],
                            uncertainty=list(n.get("uncertainty", [])),
                        )
                    )
            else:
                tr = transcribe_audio_notes(
                    audio_path=str(st_path),
                    mode=t_mode,
                    backend=part_backend,
                    start_frame=local_lo,
                    end_frame=local_hi,
                    prompt_hint=prompt_hint if st.get("kind") != "master_mix" else None,
                    stem_id=sid,
                    min_midi=eff_min_midi,
                    max_midi=eff_max_midi,
                    ml_config=part_ml_cfg,
                )
                cand_notes = []
                for n in tr["notes"]:
                    sf_m = st_origin + round(n["start_frame"] * sr / st_sr)
                    ef_m = max(sf_m + 1, st_origin + round(n["end_frame"] * sr / st_sr))
                    cand_notes.append(
                        NoteCandidate(
                            start_frame=sf_m,
                            end_frame=ef_m,
                            midi_note=n["midi_note"],
                            velocity=n["velocity"],
                            confidence=n["confidence"],
                            cents=n["cents"],
                            stem_id=sid,
                            detector=n["detector"],
                            is_drum=n["is_drum"],
                            uncertainty=list(n.get("uncertainty", [])),
                        )
                    )

            final_role = tr["role"]
            if final_role.get("role") != "drums" and tr["diagnostics"].get("tuning_cents") is not None:
                tc_val = float(tr["diagnostics"]["tuning_cents"])
                if abs(tc_val) > 0.0:
                    tuning_samples.append(tc_val)

            resolved_clef = st.get("clef") or final_role["clef"]
            is_drum_part = (resolved_clef == "percussion") or (st.get("role") == "drums") or (final_role["role"] == "drums")
            if is_drum_part:
                resolved_clef = "percussion"
            part_meta_by_id[sid] = {
                "id": sid,
                "name": str(st.get("name") or sid),
                "kind": st.get("kind", "session_stem"),
                "stem_sha256": st_asset["sha256"],
                "stem_sample_rate": st_sr,
                "origin_frame": st_origin,
                "role": st.get("role") or final_role["role"],
                "clef": resolved_clef,
                "percussion": is_drum_part,
                "midi_program": int(st["midi_program"]) if st.get("midi_program") is not None else int(final_role["midi_program"]),
                "transpose_chromatic": int(st["transpose_chromatic"]) if st.get("transpose_chromatic") is not None else int(final_role.get("transpose_chromatic", 0)),
                "transpose_diatonic": int(st["transpose_diatonic"]) if st.get("transpose_diatonic") is not None else int(final_role.get("transpose_diatonic", 0)),
                "transcriber_mode": t_mode,
                "backend": part_backend,
                "diagnostics": tr["diagnostics"],
                "role_features": final_role.get("features", {}),
                "hallucination_flags": st.get("hallucination_flags", []),
            }
            notes_by_stem[sid] = cand_notes

    # Tonal-focus part layout:
    # - If 2-step peel produced a dedicated `upper_tonal` stem alongside `bass` (and optional `drums`),
    #   split `upper_tonal` into Lead Melody + Harmony/Comping while keeping isolated Bass (and Drums) intact!
    # - If a single tonal mix was provided, choose Grand Piano for solo chordal keyboard works or Lead/Harmony/Bass trio.
    did_tonal_split = did_aural_reconcile_parts
    is_solo_piano_layout = False
    has_split_target = tonal_focus and any(s["id"] in ("upper_tonal", "tonal_mix") for s in stem_specs) and len(stem_specs) > 1
    if horns_focus and not did_aural_reconcile_parts:
        new_specs_h: list[dict[str, Any]] = []
        new_notes_h: dict[str, list[NoteCandidate]] = {}
        new_meta_h: dict[str, dict[str, Any]] = {}
        for st in stem_specs:
            sid = st["id"]
            base_meta = part_meta_by_id[sid]
            fam_hint = str(st.get("instrument_family") or st.get("prompt") or st.get("name") or sid).lower()
            v_max = int(st.get("max_voices", max_horn_voices))
            h_parts = split_horn_section_voices(
                notes_by_stem[sid],
                sr,
                instrument_family=fam_hint,
                stem_id_prefix=sid,
                max_voices=v_max,
            )
            if not h_parts:
                h_parts = [{
                    "id": sid,
                    "name": str(st.get("name") or sid),
                    "role": "melody",
                    "clef": st.get("clef") or "treble",
                    "midi_program": int(st.get("midi_program") or 65),
                    "transcriber_mode": "monophonic",
                    "notes": [],
                }]
            for hp in h_parts:
                pid = hp["id"]
                new_specs_h.append({
                    "id": pid,
                    "name": hp["name"],
                    "path": st["path"],
                    "role": hp["role"],
                    "clef": hp["clef"],
                    "midi_program": hp["midi_program"],
                    "origin_frame": base_meta["origin_frame"],
                    "kind": base_meta["kind"],
                })
                new_notes_h[pid] = hp["notes"]
                new_meta_h[pid] = {
                    **base_meta,
                    "id": pid,
                    "name": hp["name"],
                    "role": hp["role"],
                    "clef": hp["clef"],
                    "percussion": False,
                    "midi_program": hp["midi_program"],
                    "transpose_chromatic": int(st.get("transpose_chromatic", 0)),
                    "transpose_diatonic": int(st.get("transpose_diatonic", 0)),
                    "transcriber_mode": "monophonic",
                }
        stem_specs = new_specs_h
        notes_by_stem = new_notes_h
        part_meta_by_id = new_meta_h
        did_tonal_split = True
    elif has_split_target:
        new_specs_u: list[dict[str, Any]] = []
        new_notes_u: dict[str, list[NoteCandidate]] = {}
        new_meta_u: dict[str, dict[str, Any]] = {}
        for st in stem_specs:
            sid = st["id"]
            if sid not in ("upper_tonal", "tonal_mix"):
                new_specs_u.append(st)
                new_notes_u[sid] = notes_by_stem[sid]
                new_meta_u[sid] = part_meta_by_id[sid]
                continue
            base_meta = part_meta_by_id[sid]
            is_upper_only = sid == "upper_tonal"
            split_u = split_tonal_notes_to_parts(
                notes_by_stem[sid], sr, bass_max_midi=(47 if is_upper_only else 51)
            )
            lead_list = split_u.get("lead", [])
            med_lead = float(np.median([n.midi_note for n in lead_list])) if lead_list else 70.0
            lead_prog = 73 if med_lead >= 76.0 else (65 if med_lead >= 66.0 else 0)
            u_defs = [
                ("lead", "Lead Melody", "melody", "treble", lead_prog, "monophonic"),
                ("harmony", "Harmony / Comping", "harmony", "treble", 4, "polyphonic"),
            ]
            if not is_upper_only:
                u_defs.append(("bass", "Bass", "bass", "bass", 32, "monophonic"))
            chosen_u = [d for d in u_defs if split_u.get(d[0])] or [u_defs[0]]
            for p_id, p_name, p_role, p_clef, p_prog, p_mode in chosen_u:
                new_specs_u.append({
                    "id": p_id,
                    "name": p_name,
                    "path": st["path"],
                    "role": p_role,
                    "clef": p_clef,
                    "midi_program": p_prog,
                    "origin_frame": base_meta["origin_frame"],
                    "kind": base_meta["kind"],
                })
                new_notes_u[p_id] = split_u.get(p_id, [])
                new_meta_u[p_id] = {
                    **base_meta,
                    "id": p_id,
                    "name": p_name,
                    "role": p_role,
                    "clef": p_clef,
                    "percussion": False,
                    "midi_program": p_prog,
                    "transpose_chromatic": 0,
                    "transpose_diatonic": 0,
                    "transcriber_mode": p_mode,
                }
        stem_specs = new_specs_u
        notes_by_stem = new_notes_u
        part_meta_by_id = new_meta_u
        did_tonal_split = True
    elif tonal_focus and len(stem_specs) == 1:
        base_st = stem_specs[0]
        base_sid = base_st["id"]
        base_meta = part_meta_by_id[base_sid]
        raw_tonal = notes_by_stem[base_sid]

        # Count vertical chord clusters (>= 3 simultaneous pitches within 80ms) to detect solo piano / chordal texture
        chord_clusters_3plus = 0
        total_clusters = 0
        if raw_tonal:
            ord_t = sorted(raw_tonal, key=lambda n: n.start_frame)
            tol_c = round(0.080 * sr)
            i_c = 0
            while i_c < len(ord_t):
                j_c = i_c + 1
                while j_c < len(ord_t) and (ord_t[j_c].start_frame - ord_t[i_c].start_frame) <= tol_c:
                    j_c += 1
                total_clusters += 1
                if len({n.midi_note for n in ord_t[i_c:j_c]}) >= 3:
                    chord_clusters_3plus += 1
                i_c = j_c

        perc_kind_chk = ((musical_profile or {}).get("instrumentation") or {}).get("percussion_kind", "")
        use_piano = (tonal_layout == "piano") or (
            tonal_layout == "auto"
            and not from_separation
            and stems is None
            and perc_kind_chk != "drum_kit_or_full_percussion"
            and (
                chord_clusters_3plus >= 3
                or (total_clusters >= 1 and chord_clusters_3plus >= max(1, math.ceil(0.6 * total_clusters)))
            )
        )

        if use_piano:
            is_solo_piano_layout = True
            piano_notes = [n for n in raw_tonal if not n.is_drum and n.confidence >= 0.25]
            stem_specs = [{
                "id": "piano",
                "name": "Grand Piano",
                "path": base_st["path"],
                "role": "keys",
                "clef": "grand",
                "midi_program": 0,
                "origin_frame": base_meta["origin_frame"],
                "kind": base_meta["kind"],
            }]
            notes_by_stem = {"piano": piano_notes}
            part_meta_by_id = {
                "piano": {
                    **base_meta,
                    "id": "piano",
                    "name": "Grand Piano",
                    "role": "keys",
                    "clef": "grand",
                    "percussion": False,
                    "midi_program": 0,
                    "transpose_chromatic": 0,
                    "transpose_diatonic": 0,
                    "transcriber_mode": "polyphonic",
                }
            }
            did_tonal_split = True
        else:
            split_map = split_tonal_notes_to_parts(raw_tonal, sr)
            lead_list = split_map.get("lead", [])
            med_lead = float(np.median([n.midi_note for n in lead_list])) if lead_list else 70.0
            lead_prog = 73 if med_lead >= 76.0 else (65 if med_lead >= 66.0 else 0)
            split_defs = [
                ("lead", "Lead Melody", "melody", "treble", lead_prog, "monophonic"),
                ("harmony", "Harmony / Comping", "harmony", "treble", 4, "polyphonic"),
                ("bass", "Bass", "bass", "bass", 32, "monophonic"),
            ]
            chosen_defs = [d for d in split_defs if split_map.get(d[0])]
            if not chosen_defs:
                chosen_defs = [split_defs[0]]
            new_specs: list[dict[str, Any]] = []
            new_notes: dict[str, list[NoteCandidate]] = {}
            new_meta: dict[str, dict[str, Any]] = {}
            for p_id, p_name, p_role, p_clef, p_prog, p_mode in chosen_defs:
                new_specs.append({
                    "id": p_id,
                    "name": p_name,
                    "path": base_st["path"],
                    "role": p_role,
                    "clef": p_clef,
                    "midi_program": p_prog,
                    "origin_frame": base_meta["origin_frame"],
                    "kind": base_meta["kind"],
                })
                new_notes[p_id] = split_map.get(p_id, [])
                new_meta[p_id] = {
                    **base_meta,
                    "id": p_id,
                    "name": p_name,
                    "role": p_role,
                    "clef": p_clef,
                    "percussion": False,
                    "midi_program": p_prog,
                    "transpose_chromatic": 0,
                    "transpose_diatonic": 0,
                    "transcriber_mode": p_mode,
                }
            stem_specs = new_specs
            notes_by_stem = new_notes
            part_meta_by_id = new_meta
            did_tonal_split = True

    # Stage 4: Cross-stem bleed arbitration across separated pitched stems
    suppressed_bleed: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    if arbitrate_bleed and len(stem_specs) > 1 and from_separation and not did_tonal_split:
        notes_by_stem, suppressed_bleed, conflicts = arbitrate_cross_stem_bleed(
            notes_by_stem,
            audio_by_stem,
            sr,
            frame_offset=start_frame,
            dominance_db=bleed_dominance_db,
            sr_by_stem=sr_by_stem,
        )

    # In horns_focus mode, if the isolated horn section's onsets are tightly locked to a beat phase
    # shifted from the raw-mix drum-count-in phase (e.g. off-beat hi-hat count-in), align grid_origin_frame
    # onto the horn section's true beat phase so quarter-note horn hits don't shift onto 16th-rest offbeats!
    if horns_focus and auto_align_downbeat and tempo_map is None and measures is None:
        all_h_frames = [n.start_frame for nlist in notes_by_stem.values() for n in nlist]
        if len(all_h_frames) >= 8:
            beat_sec_h = 60.0 / float(parsed_tm[0][1])
            rel_b = np.array([(f - grid_origin_frame) / (sr * beat_sec_h) for f in all_h_frames], dtype=np.float64)
            # Measure phase offset modulo 1/2 beat (8th-note grid) so beat + offbeat-8th horn hits reinforce!
            z_h = np.mean(np.exp(4j * np.pi * (rel_b % 0.5)))
            r_h = float(abs(z_h))
            ang_h = float(np.angle(z_h) / (4.0 * np.pi))  # in [-0.25, +0.25] beats
            if r_h >= 0.55 and abs(ang_h) >= 0.12:
                shift_f = round(ang_h * beat_sec_h * sr)
                grid_origin_frame = max(start_frame, grid_origin_frame + shift_f)
                local_grid_origin = max(0, grid_origin_frame - start_frame)
                origin_info = {
                    **origin_info,
                    "horn_phase_shift_beats": round(ang_h, 3),
                    "local_grid_origin_frame": local_grid_origin,
                }

    # Stage 5: Beat-adaptive feel-aware MDL quantization & engraving into draft pocket.aural-score/v1
    resolved_grid_feel = grid_feel
    if resolved_grid_feel == "auto" and tempo_info is not None:
        if tempo_info.get("pulse_detected") is False or tempo_info.get("feel") == "unpulsed":
            resolved_grid_feel = "straight_8th"
        elif passage_dur_sec >= 8.0 and (clock_basis == "hypothesis" or float(tempo_info.get("confidence", 0.0)) >= 0.25):
            resolved_grid_feel = str(tempo_info.get("feel", "auto"))

    eff_swing_notation = swing_notation
    if (tonal_focus or horns_focus) and eff_swing_notation == "unequal_tuplet" and resolved_grid_feel in ("swing", "compound_triplet"):
        eff_swing_notation = "realbook_eighth"

    parts_spec = []
    quant_diag_by_part: dict[str, dict[str, Any]] = {}
    for st in stem_specs:
        sid = st["id"]
        pm = part_meta_by_id[sid]
        is_drums = pm["percussion"]
        is_mono = pm["transcriber_mode"] in ("monophonic", "monophonic_bleed_resilient")
        qnotes, qdiag = quantize_notes_mdl(
            notes_by_stem[sid],
            parsed_tm,
            sr,
            total_qn,
            origin_frame=grid_origin_frame,
            onset_shift_qn=onset_shift_qn,
            allow_triplets=allow_triplets,
            legato_snap_qn=0.55 if pm["role"] == "bass" else (0.22 if horns_focus else (0.18 if (tonal_focus and is_mono) else 0.24)),
            is_monophonic=is_mono,
            is_drums=is_drums,
            single_voice_chords=(did_tonal_split and pm["role"] == "harmony"),
            grid_feel=resolved_grid_feel,
            swing_notation=eff_swing_notation,
        )
        quant_diag_by_part[sid] = qdiag
        parts_spec.append({
            "id": sid,
            "name": pm["name"],
            "clef": pm["clef"],
            "percussion": is_drums,
            "midi_program": pm["midi_program"],
            "transpose_chromatic": pm["transpose_chromatic"],
            "transpose_diatonic": pm["transpose_diatonic"],
            "single_voice_per_staff": is_solo_piano_layout and pm["clef"] == "grand",
            "qnotes": qnotes,
        })

    source_meta = {"sha256": asset["sha256"], "sample_rate": sr, "frames": total_frames}
    global_tuning_cents = round(float(np.median(tuning_samples)), 2) if tuning_samples else 0.0

    score_provenance: dict[str, Any] = {
        "chalk_schema": TRANSCRIPTION_DOC_SCHEMA,
        "basis": "hypothesis",
        "clock_basis": clock_basis,
        "meter_basis": meter_basis,
        "key_basis": key_basis,
        "grid_origin_frame": grid_origin_frame,
        "global_tuning_cents": global_tuning_cents,
        "tonal_focus": tonal_focus,
        "horns_focus": horns_focus,
        "swing_notation": eff_swing_notation,
        "pickup_qn": [onset_shift_qn.numerator, onset_shift_qn.denominator],
        "human_listening": "not_performed",
    }
    if eff_swing_notation == "realbook_eighth" and resolved_grid_feel in ("swing", "compound_triplet"):
        score_provenance["swing_feel"] = "swing_eighths"

    draft_score = build_score_from_parts(
        title=title,
        producer=PRODUCER,
        source_meta=source_meta,
        tempo_map=parsed_tm,
        measures=resolved_measures,
        key_signature=resolved_ks,
        parts_spec=parts_spec,
        harmony=extracted_harmony,
        selection="selected",
        coverage="complete",
        swing_notation=eff_swing_notation,
        provenance=score_provenance,
    )
    validate_score_document(draft_score, source_meta)

    # Stage 6: Persist immutable Chalk edition in AURAL SQLite
    aural_reconcile_summary = (
        {
            "master_clock": {
                k: v for k, v in master_aural_clock.items() if k != "tempo_info"
            },
            "stems": aural_stem_reports,
        }
        if use_aural_reconcile and master_aural_clock is not None
        else None
    )
    transcription_doc = {
        "schema": TRANSCRIPTION_DOC_SCHEMA,
        "title": title,
        "producer": PRODUCER,
        "basis": "hypothesis",
        "human_listening": "not_performed",
        "source": source_meta,
        "interval_frames": [start_frame, stop],
        "grid_origin_frame": grid_origin_frame,
        "clock_basis": clock_basis,
        "meter_basis": meter_basis,
        "key_basis": key_basis,
        "global_tuning_cents": global_tuning_cents,
        "musical_profile": musical_profile,
        "harmony_analysis": harmony_analysis["summary"] if harmony_analysis else None,
        "aural_reconciliation": aural_reconcile_summary,
        "separation_summary": (
            {
                "mode": separation_receipt["mode"],
                "strategy": separation_receipt["strategy"],
                "output_dir": separation_receipt["output_dir"],
                "stems_manifest_path": separation_receipt["stems_manifest_path"],
            }
            if separation_receipt
            else None
        ),
        "parts": [
            {
                **part_meta_by_id[st["id"]],
                "raw_note_count": len(notes_by_stem[st["id"]]),
                "quantized_note_count": len(parts_spec[idx]["qnotes"]),
                "quantization": quant_diag_by_part[st["id"]],
            }
            for idx, st in enumerate(stem_specs)
        ],
        "raw_notes": {sid: [n.to_dict() for n in nlist] for sid, nlist in notes_by_stem.items()},
        "suppressed_bleed": suppressed_bleed,
        "conflicts": conflicts,
        "draft_score": draft_score,
    }

    try:
        with tempfile.TemporaryDirectory(prefix="pocket-chalk-base-") as td:
            if parent_aural_path is not None:
                base_path = str(Path(parent_aural_path).expanduser().resolve())
            elif master_aural_path is not None and Path(master_aural_path).exists():
                base_path = master_aural_path
            else:
                base_path = str(Path(td) / "base.aural")
                aural_build(path=str(src_audio), output_path=base_path, profile="signal")

            with _reader(base_path) as (parent_db, parent_meta):
                if any(parent_meta["source"][k] != source_meta[k] for k in ("sha256", "sample_rate", "frames")):
                    raise PocketError("audio_path bytes or geometry differ from parent_aural_path", code="source_mismatch")
                with extend_record(parent_db, parent_meta, str(out_p)) as (writer, edition_id):
                    doc_id = writer.document(TRANSCRIPTION_DOC_SCHEMA, transcription_doc)
                    writer.cover("pitch.note", PRODUCER, start_frame, stop)
                    writer.cover(STATUS_LAYER, PRODUCER, start_frame, stop)
                    total_indexed = 0
                    for st in stem_specs:
                        sid = st["id"]
                        pm = part_meta_by_id[sid]
                        tr_basis = "hypothesis" if pm["kind"] == "separation_estimate" else "authored"
                        writer.cover("source.track", PRODUCER, start_frame, stop)
                        writer.record(
                            "source.track",
                            PRODUCER,
                            tr_basis,
                            start_frame,
                            stop,
                            {
                                "part_id": sid,
                                "label": pm["name"],
                                "role": pm["role"],
                                "origin": f"Chalk {pm['kind']} ({sid})",
                                "kind": pm["kind"],
                                "document_id": doc_id,
                            },
                        )
                        writer.cover("source.instrument", PRODUCER, start_frame, stop)
                        writer.record(
                            "source.instrument",
                            PRODUCER,
                            "hypothesis",
                            start_frame,
                            stop,
                            {"part_id": sid, "label": pm["name"], "role": pm["role"], "clef": pm["clef"], "document_id": doc_id},
                        )
                        for n_idx, note in enumerate(notes_by_stem[sid]):
                            lo_f = max(0, min(total_frames - 1, note.start_frame))
                            hi_f = max(lo_f + 1, min(total_frames, note.end_frame))
                            writer.record(
                                "pitch.note",
                                PRODUCER,
                                "hypothesis",
                                lo_f,
                                hi_f,
                                {
                                    "midi_note": note.midi_note,
                                    "velocity": note.velocity,
                                    "cents": note.cents,
                                    "confidence": note.confidence,
                                    "part_id": sid,
                                    "is_drum": note.is_drum,
                                    "detector": note.detector,
                                    "document_id": doc_id,
                                    "pointer": f"/raw_notes/{sid}/{n_idx}",
                                },
                            )
                            total_indexed += 1
                    writer.record(
                        STATUS_LAYER,
                        PRODUCER,
                        "hypothesis",
                        start_frame,
                        stop,
                        {
                            "document_id": doc_id,
                            "parts": [st["id"] for st in stem_specs],
                            "note_hypotheses": total_indexed,
                            "suppressed_bleed_count": len(suppressed_bleed),
                            "conflict_count": len(conflicts),
                            "global_tuning_cents": global_tuning_cents,
                            "clock_basis": clock_basis,
                            "key_basis": key_basis,
                        },
                    )
    finally:
        if aural_tmp_ctx is not None:
            aural_tmp_ctx.cleanup()

    validation = aural_validate(path=str(out_p))
    if not validation.get("valid"):
        raise PocketError("Chalk edition failed AURAL validation")

    return {
        "schema": TRANSCRIPTION_RECEIPT_SCHEMA,
        "available": True,
        "status": "ok",
        "path": str(out_p),
        "recording_id": edition_id,
        "source": source_meta,
        "document_id": doc_id,
        "basis": "hypothesis",
        "human_listening": "not_performed",
        "clock_basis": clock_basis,
        "meter_basis": meter_basis,
        "key_basis": key_basis,
        "grid_origin_frame": grid_origin_frame,
        "global_tuning_cents": global_tuning_cents,
        "musical_profile": musical_profile,
        "aural_reconciliation": aural_reconcile_summary,
        "chord_change_count": len(extracted_harmony or []),
        "parts": [
            {
                "id": p["id"],
                "name": p["name"],
                "role": p["role"],
                "clef": p["clef"],
                "percussion": p["percussion"],
                "raw_note_count": p["raw_note_count"],
                "quantized_note_count": p["quantized_note_count"],
                "rms_onset_residual_ms": p["quantization"]["rms_onset_residual_ms"],
            }
            for p in transcription_doc["parts"]
        ],
        "note_hypotheses": total_indexed,
        "suppressed_bleed_count": len(suppressed_bleed),
        "conflict_count": len(conflicts),
        "aural_valid": True,
    }


def _read_chalk_doc(db) -> tuple[int, dict[str, Any]]:
    rows = db.execute("SELECT id, value FROM documents WHERE kind=? ORDER BY id DESC LIMIT 2", (TRANSCRIPTION_DOC_SCHEMA,)).fetchall()
    if not rows:
        raise PocketError("AURAL edition does not contain a Chalk transcription document")
    return int(rows[0][0]), json.loads(rows[0][1])


def chalk_inspect(*, path: str) -> dict[str, Any]:
    """Read-only summary of a Chalk transcription edition (parts, tuning, profile, bleed ledger, conflicts, residuals)."""
    with _reader(path) as (db, meta):
        doc_id, doc = _read_chalk_doc(db)
        promoted = bool(db.execute("SELECT 1 FROM documents WHERE kind='pocket.aural-score/v1' LIMIT 1").fetchone())
    return {
        "schema": INSPECT_SCHEMA,
        "path": str(Path(path).expanduser().resolve()),
        "recording_id": meta["recording_id"],
        "source": meta["source"],
        "document_id": doc_id,
        "title": doc["title"],
        "basis": doc["basis"],
        "human_listening": doc["human_listening"],
        "promoted_to_score": promoted,
        "clock_basis": doc["clock_basis"],
        "meter_basis": doc.get("meter_basis"),
        "key_basis": doc["key_basis"],
        "grid_origin_frame": doc.get("grid_origin_frame", doc["interval_frames"][0]),
        "global_tuning_cents": doc["global_tuning_cents"],
        "interval_frames": doc["interval_frames"],
        "musical_profile": doc.get("musical_profile"),
        "harmony_analysis": doc.get("harmony_analysis"),
        "parts": doc["parts"],
        "suppressed_bleed_count": len(doc.get("suppressed_bleed", [])),
        "suppressed_bleed_sample": doc.get("suppressed_bleed", [])[:16],
        "conflict_count": len(doc.get("conflicts", [])),
        "conflicts": doc.get("conflicts", []),
        "separation_summary": doc.get("separation_summary"),
    }


def _resolve_musescore_bin(musescore_path: str | None) -> Path:
    if musescore_path is not None:
        ms_bin = Path(musescore_path).expanduser().resolve()
        if not ms_bin.is_file():
            raise PocketError(f"musescore_path does not exist: {ms_bin}")
        return ms_bin
    for cand in (
        "/Applications/MuseScore 4.app/Contents/MacOS/mscore",
        "/Applications/MuseScore 3.app/Contents/MacOS/mscore",
        shutil.which("mscore"),
        shutil.which("musescore4"),
        shutil.which("musescore"),
    ):
        if cand and Path(cand).is_file():
            return Path(cand).resolve()
    raise PocketError("MuseScore executable not found; install MuseScore 4 or pass musescore_path explicitly")


def chalk_export(
    *,
    path: str,
    output_dir: str,
    conflict_policy: str = "keep_primary",
    export_quantized_midi: bool = True,
    export_pdf: bool = False,
    export_mscz: bool = False,
    musescore_path: str | None = None,
) -> dict[str, Any]:
    """Export ensemble and per-part SMF (performed + quantized DAW-ready), ABC, MusicXML 4.0, and optional PDF/MSCZ."""
    if conflict_policy not in ("keep_primary", "refuse"):
        raise PocketError("conflict_policy must be 'keep_primary' or 'refuse'")
    with _reader(path) as (db, meta):
        _, doc = _read_chalk_doc(db)
    conflicts = doc.get("conflicts", [])
    if conflict_policy == "refuse" and conflicts:
        raise PocketError(
            f"Chalk draft has {len(conflicts)} unresolved cross-stem conflicts; resolve via chalk_promote or pass conflict_policy='keep_primary'"
        )
    draft_score = doc["draft_score"]
    validate_score_document(draft_score, meta["source"])
    receipt = export_score_document(
        draft_score,
        recording_id=meta["recording_id"],
        output_dir=output_dir,
        receipt_schema=EXPORT_SCHEMA,
        extra_receipt_fields={
            "basis": "hypothesis",
            "human_listening": "not_performed",
            "clock_basis": doc["clock_basis"],
            "meter_basis": doc.get("meter_basis"),
            "key_basis": doc["key_basis"],
            "global_tuning_cents": doc["global_tuning_cents"],
            "unresolved_conflict_count": len(conflicts),
            "suppressed_bleed_count": len(doc.get("suppressed_bleed", [])),
        },
    )
    out_dir = Path(receipt["output_dir"])
    if export_quantized_midi:
        q_bytes, q_ppq = export_quantized_midi_bytes(draft_score)
        q_path = out_dir / "score_quantized.mid"
        q_path.write_bytes(q_bytes)
        receipt["quantized_midi"] = {
            "file": "score_quantized.mid",
            "path": str(q_path),
            "ppq": q_ppq,
            "note": "Bar-1-Beat-1 grid-aligned multi-track SMF Type 1 (Ableton Live / DAW ready).",
        }
    need_mscz = export_mscz or (musescore_path is not None and not export_pdf) or (musescore_path is not None and export_mscz)
    need_pdf = export_pdf
    if need_mscz or need_pdf:
        ms_bin = _resolve_musescore_bin(musescore_path)
        xml_in = out_dir / "score.musicxml"
        if need_mscz:
            mscz_out = out_dir / "score.mscz"
            proc = subprocess.run(
                [str(ms_bin), str(xml_in), "-o", str(mscz_out)],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            if proc.returncode != 0 or not mscz_out.is_file():
                raise PocketError(f"MuseScore MSCZ export failed (rc={proc.returncode}): {proc.stderr.strip()[:400]}")
            receipt["musescore"] = {
                "file": "score.mscz",
                "path": str(mscz_out),
                "executable": str(ms_bin),
            }
        if need_pdf:
            pdf_out = out_dir / "score.pdf"
            proc = subprocess.run(
                [str(ms_bin), str(xml_in), "-o", str(pdf_out)],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            if proc.returncode != 0 or not pdf_out.is_file():
                raise PocketError(f"MuseScore PDF export failed (rc={proc.returncode}): {proc.stderr.strip()[:400]}")
            receipt["pdf"] = {
                "file": "score.pdf",
                "path": str(pdf_out),
                "executable": str(ms_bin),
            }
    # Update receipt.json if additional artifacts were added
    if export_quantized_midi or need_mscz or need_pdf:
        (out_dir / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return receipt


def chalk_promote(
    *,
    path: str,
    output_path: str,
    attribution: dict,
    title: str | None = None,
    part_overrides: dict[str, dict] | None = None,
    bridge_store_root: str | None = None,
    bridge_request_id: str | None = None,
) -> dict[str, Any]:
    """Promote an explicitly attributed Chalk draft into an authored pocket.aural-score/v1 child edition."""
    if not isinstance(attribution, dict):
        raise PocketError("attribution must be an object with actor, actor_kind, and statement")
    actor = attribution.get("actor")
    actor_kind = attribution.get("actor_kind")
    statement = attribution.get("statement")
    if not isinstance(actor, str) or not actor.strip():
        raise PocketError("attribution.actor must be nonempty text")
    if actor_kind not in ("human", "agent"):
        raise PocketError("attribution.actor_kind must be 'human' or 'agent'")
    if not isinstance(statement, str) or not statement.strip():
        raise PocketError("attribution.statement must be nonempty text")

    with _reader(path) as (db, meta):
        doc_id, doc = _read_chalk_doc(db)

    score = copy.deepcopy(doc["draft_score"])
    score["producer"] = actor.strip()
    if title is not None:
        score["title"] = str(title)
    score["provenance"] = {
        **(score.get("provenance") or {}),
        "promoted_from_recording_id": meta["recording_id"],
        "promoted_from_document_id": doc_id,
        "promotion_attribution": {
            "actor": actor.strip(),
            "actor_kind": actor_kind,
            "statement": statement.strip(),
            "uncertainty": list(attribution.get("uncertainty", [])),
        },
    }

    if part_overrides:
        if not isinstance(part_overrides, dict):
            raise PocketError("part_overrides must be a mapping of part_id -> override fields")
        by_pid = {p["id"]: p for p in score["parts"]}
        for pid, ov in part_overrides.items():
            if pid not in by_pid:
                raise PocketError(f"part_overrides refers to unknown part {pid!r}")
            part = by_pid[pid]
            if "name" in ov:
                part["name"] = str(ov["name"])
            if "midi_program" in ov:
                part["midi_program"] = int(ov["midi_program"])

    validate_score_document(score, meta["source"])
    attached = attach_score_dict(path=path, score=score, output_path=output_path)
    validated = aural_validate(path=output_path)
    if not validated.get("valid"):
        raise PocketError("Promoted Chalk score edition failed AURAL validation")

    out: dict[str, Any] = {
        "schema": PROMOTE_SCHEMA,
        "path": attached["path"],
        "recording_id": attached["recording_id"],
        "parent_recording_id": attached["parent_recording_id"],
        "source": attached["source"],
        "parts": attached["parts"],
        "events": attached["events"],
        "attribution": score["provenance"]["promotion_attribution"],
        "aural_valid": True,
    }

    if bridge_store_root is not None:
        req_id = bridge_request_id or f"chalk-promote-{attached['recording_id'][:16]}"
        bridge_res = aural_to_material(aural_path=attached["path"], store_root=bridge_store_root, request_id=req_id)
        out["bridge"] = {
            "material": bridge_res["artifacts"]["material"],
            "time_map": bridge_res["artifacts"]["time_map"],
            "note_count": bridge_res["note_count"],
        }
    return out


__all__ = [
    "chalk_export",
    "chalk_inspect",
    "chalk_promote",
    "chalk_separate",
    "chalk_transcribe",
]
