# SPDX-License-Identifier: AGPL-3.0-only
"""Time-aligned cross-edition harmonic, chroma, spectral, and melody-masking comparison."""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Literal

import numpy as np
import soundfile as sf

from .assets import sha256_file
from .aural_score import _score_frame, _qn
from .aural_store import _encode, _integer, _reader
from .errors import PocketError
from .harmony_model import chord_pitch_classes, pitch_class

SCHEMA = "pocket.aural-compare/v1"


def _db(power: float | None) -> float | None:
    if power is None or power <= 0.0:
        return None
    return 10.0 * math.log10(power)


def _cosine_and_l1(va: list[float] | None, vb: list[float] | None) -> tuple[float | None, float | None]:
    if va is None or vb is None:
        return None, None
    a = np.asarray(va, dtype=np.float64)
    b = np.asarray(vb, dtype=np.float64)
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    if na <= 1e-12 or nb <= 1e-12:
        return None, None
    cos = float(np.dot(a, b) / (na * nb))
    # L1 distance on L1-normalized distributions in [0, 1]
    pa = a / max(float(np.sum(a)), 1e-12)
    pb = b / max(float(np.sum(b)), 1e-12)
    l1 = 0.5 * float(np.sum(np.abs(pa - pb)))
    return round(cos, 4), round(l1, 4)


def _mean_chroma(db, lo: int, hi: int) -> tuple[list[float] | None, list[float] | None]:
    rows = db.execute(
        "SELECT value FROM records WHERE layer='harmony.chroma' AND start_frame<? AND end_frame>? ORDER BY start_frame",
        (hi, lo),
    ).fetchall()
    uppers = []
    basses = []
    for (raw,) in rows:
        val = json.loads(raw)
        if "upper_chroma" in val and "bass_chroma" in val:
            uppers.append(np.asarray(val["upper_chroma"], dtype=np.float64))
            basses.append(np.asarray(val["bass_chroma"], dtype=np.float64))
        elif "pitch_class_profile" in val:
            uppers.append(np.asarray(val["pitch_class_profile"], dtype=np.float64))
    u_mean = np.mean(uppers, axis=0).tolist() if uppers else None
    b_mean = np.mean(basses, axis=0).tolist() if basses else None
    return u_mean, b_mean


def _chords_in(db, lo: int, hi: int, producer: str | None) -> list[dict]:
    if producer is not None:
        rows = db.execute(
            "SELECT value FROM records WHERE layer='harmony.chord' AND producer=? AND start_frame<? AND end_frame>? ORDER BY start_frame",
            (producer, hi, lo),
        ).fetchall()
    else:
        rows = db.execute(
            "SELECT value FROM records WHERE layer='harmony.chord' AND start_frame<? AND end_frame>? ORDER BY start_frame",
            (hi, lo),
        ).fetchall()
    return [json.loads(raw) for (raw,) in rows]


def _band_powers(db, lo: int, hi: int) -> dict[str, float | None]:
    rows = db.execute(
        "SELECT start_frame, end_frame, value FROM records WHERE layer='signal.window' "
        "AND producer='pocket.signal.rectangular/v2' AND start_frame<? AND end_frame>? ORDER BY start_frame",
        (hi, lo),
    ).fetchall()
    if not rows:
        return {"sub": None, "low_mid": None, "presence": None}
    sums = {"sub_power": 0.0, "low_mid_power": 0.0, "presence_power": 0.0}
    weights = {"sub_power": 0, "low_mid_power": 0, "presence_power": 0}
    for r_lo, r_hi, raw in rows:
        ov = min(hi, int(r_hi)) - max(lo, int(r_lo))
        if ov <= 0:
            continue
        val = json.loads(raw)
        for key in sums:
            if val.get(key) is not None:
                sums[key] += ov * float(val[key])
                weights[key] += ov
    return {
        "sub": sums["sub_power"] / weights["sub_power"] if weights["sub_power"] else None,
        "low_mid": sums["low_mid_power"] / weights["low_mid_power"] if weights["low_mid_power"] else None,
        "presence": sums["presence_power"] / weights["presence_power"] if weights["presence_power"] else None,
    }


def _pcm_band_powers(pcm: np.ndarray, rate: int) -> dict[str, float | None]:
    if len(pcm) < 64:
        return {"low_mid": None, "presence": None}
    mono = np.mean(pcm, axis=1) if pcm.ndim == 2 else pcm
    spec = np.abs(np.fft.rfft(mono * np.hanning(len(mono)))) ** 2
    freqs = np.fft.rfftfreq(len(mono), 1.0 / float(rate))
    norm = max(1.0, len(mono) ** 2 * 0.375)
    lm = float(2.0 * np.sum(spec[(freqs >= 180.0) & (freqs < 500.0)]) / norm)
    pr = float(2.0 * np.sum(spec[(freqs >= 1000.0) & (freqs < 4000.0)]) / norm)
    return {"low_mid": lm, "presence": pr}


def _build_slices(db_a, meta_a, db_b, meta_b, slice_source: str, slices: list[dict] | None, fixed_window_sec: float) -> list[dict]:
    frames_a, rate_a = meta_a["source"]["frames"], meta_a["source"]["sample_rate"]
    frames_b, rate_b = meta_b["source"]["frames"], meta_b["source"]["sample_rate"]

    if slice_source == "explicit":
        if not isinstance(slices, list) or not slices:
            raise PocketError("slice_source='explicit' requires a nonempty slices list", code="invalid_arguments")
        out = []
        for idx, sl in enumerate(slices):
            if not isinstance(sl, dict):
                raise PocketError(f"slices[{idx}] must be an object", code="invalid_arguments")
            sid = str(sl.get("id", f"s-{idx + 1}"))
            if "baseline_frames" in sl and "candidate_frames" in sl:
                a0, a1 = sl["baseline_frames"]
                b0, b1 = sl["candidate_frames"]
            elif "start_frame" in sl and "end_frame" in sl:
                if rate_a != rate_b:
                    raise PocketError(
                        "Editions have different sample rates; supply explicit baseline_frames and candidate_frames pairs",
                        code="source_mismatch",
                    )
                a0 = b0 = sl["start_frame"]
                a1 = b1 = sl["end_frame"]
            else:
                raise PocketError("Each slice requires start_frame/end_frame or baseline_frames/candidate_frames", code="invalid_arguments")
            if not (0 <= a0 < a1 <= frames_a and 0 <= b0 < b1 <= frames_b):
                raise PocketError(f"Slice {sid} frame bounds exceed edition duration", code="invalid_arguments")
            out.append({"id": sid, "baseline_frames": [int(a0), int(a1)], "candidate_frames": [int(b0), int(b1)]})
        return out

    if rate_a != rate_b:
        raise PocketError(
            "Editions have different sample rates; use slice_source='explicit' with aligned baseline_frames/candidate_frames pairs",
            code="source_mismatch",
        )
    common_frames = min(frames_a, frames_b)

    if slice_source == "score_measures":
        row = db_a.execute("SELECT value FROM documents WHERE kind='pocket.aural-score/v1' LIMIT 1").fetchone()
        if row is not None:
            score = json.loads(row[0])
            out = []
            for m in score["measures"]:
                s_qn = _qn(m["start_qn"], "measure start_qn")
                e_qn = s_qn + _qn(m["duration_qn"], "measure duration_qn")
                lo = _score_frame(s_qn, score)
                hi = min(common_frames, _score_frame(e_qn, score))
                if 0 <= lo < hi <= common_frames:
                    out.append({"id": f"m-{m['number']}", "baseline_frames": [lo, hi], "candidate_frames": [lo, hi]})
            if out:
                return out

    if slice_source == "harmony_spans":
        rows = db_a.execute(
            "SELECT DISTINCT start_frame, end_frame FROM records WHERE layer='harmony.chord' ORDER BY start_frame, end_frame"
        ).fetchall()
        out = []
        for idx, (lo, hi) in enumerate(rows):
            c_lo, c_hi = max(0, int(lo)), min(common_frames, int(hi))
            if c_lo < c_hi:
                out.append({"id": f"h-{idx + 1}", "baseline_frames": [c_lo, c_hi], "candidate_frames": [c_lo, c_hi]})
        if out:
            return out

    # Fallback / fixed_seconds
    if isinstance(fixed_window_sec, bool) or not isinstance(fixed_window_sec, (int, float)) or not (0.25 <= float(fixed_window_sec) <= 30.0):
        raise PocketError("fixed_window_sec must lie in [0.25, 30.0]", code="invalid_arguments")
    win = max(1, int(round(float(fixed_window_sec) * rate_a)))
    return [
        {"id": f"w-{idx + 1}", "baseline_frames": [lo, min(common_frames, lo + win)], "candidate_frames": [lo, min(common_frames, lo + win)]}
        for idx, lo in enumerate(range(0, common_frames, win))
    ]


def _missing_layers(db) -> list[str]:
    missing = []
    for layer in ("harmony.chord", "harmony.chroma"):
        if db.execute("SELECT 1 FROM records WHERE layer=? LIMIT 1", (layer,)).fetchone() is None:
            missing.append(layer)
    if (
        db.execute(
            "SELECT 1 FROM records WHERE layer='signal.window' AND producer='pocket.signal.rectangular/v2' LIMIT 1"
        ).fetchone()
        is None
    ):
        missing.append("signal.window:v2")
    return missing


def aural_compare_editions(
    *,
    baseline_path: str,
    candidate_path: str,
    slices: list[dict] | None = None,
    slice_source: Literal["explicit", "score_measures", "harmony_spans", "fixed_seconds"] = "score_measures",
    fixed_window_sec: float = 2.0,
    chord_producer_baseline: str | None = None,
    chord_producer_candidate: str | None = None,
    melody_audio_path: str | None = None,
    melody_expected_sha256: str | None = None,
    melody_aural_path: str | None = None,
    limit: int = 64,
    cursor: str | None = None,
) -> dict:
    """Compare two sibling AURAL editions bar-by-bar / slice-by-slice across harmony, chroma, spectral bands, and optional melody masking."""
    if slice_source not in ("explicit", "score_measures", "harmony_spans", "fixed_seconds"):
        raise PocketError("slice_source must be explicit, score_measures, harmony_spans, or fixed_seconds", code="invalid_arguments")
    _integer(limit, 1, 128, "limit")

    melody_sf = None
    melody_sha = None
    melody_db_ctx = None
    try:
        if melody_audio_path is not None:
            if not isinstance(melody_expected_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", melody_expected_sha256):
                raise PocketError(
                    "melody_audio_path requires melody_expected_sha256 (64-char SHA-256) per byte-identity rules",
                    code="invalid_arguments",
                    hint="Provide melody_expected_sha256 or pass a verified melody_aural_path instead.",
                )
            mp = Path(melody_audio_path).expanduser().resolve()
            actual_sha = sha256_file(str(mp))
            if actual_sha != melody_expected_sha256:
                raise PocketError("melody_audio_path bytes do not match melody_expected_sha256", code="source_mismatch")
            melody_sha = actual_sha
            melody_sf = sf.SoundFile(str(mp))
        elif melody_aural_path is not None:
            melody_db_ctx = _reader(melody_aural_path)
            mel_db, mel_meta = melody_db_ctx.__enter__()
            melody_sha = mel_meta["source"]["sha256"]

        with _reader(baseline_path) as (db_a, meta_a), _reader(candidate_path) as (db_b, meta_b):
            slice_list = _build_slices(db_a, meta_a, db_b, meta_b, slice_source, slices, fixed_window_sec)
            scope = hashlib.sha256(
                _encode([meta_a["recording_id"], meta_b["recording_id"], slice_source, len(slice_list),
                         chord_producer_baseline, chord_producer_candidate, melody_sha]).encode()
            ).hexdigest()[:24]

            offset = 0
            if cursor is not None:
                if not isinstance(cursor, str) or not re.fullmatch(r"[a-f0-9]{24}:[0-9]+", cursor):
                    raise PocketError("Invalid comparison pagination cursor", code="invalid_arguments")
                c_scope, c_off = cursor.split(":")
                if c_scope != scope:
                    raise PocketError("Cursor does not match these editions or comparison parameters", code="stale_revision")
                offset = int(c_off)

            page_slices = slice_list[offset : offset + limit]
            next_cursor = f"{scope}:{offset + len(page_slices)}" if offset + len(page_slices) < len(slice_list) else None

            items = []
            for sl in page_slices:
                a0, a1 = sl["baseline_frames"]
                b0, b1 = sl["candidate_frames"]

                # 1. Symbolic chord diff
                c_a = _chords_in(db_a, a0, a1, chord_producer_baseline)
                c_b = _chords_in(db_b, b0, b1, chord_producer_candidate)
                labels_a = [r.get("label") for r in c_a]
                labels_b = [r.get("label") for r in c_b]
                changed = labels_a != labels_b
                root_delta = None
                shared_pcs = added_pcs = removed_pcs = None
                if c_a and c_b and "chord" in c_a[0] and "chord" in c_b[0]:
                    pa = chord_pitch_classes(c_a[0]["chord"])
                    pb = chord_pitch_classes(c_b[0]["chord"])
                    if pa["root_pc"] is not None and pb["root_pc"] is not None:
                        root_delta = (pb["root_pc"] - pa["root_pc"]) % 12
                    sa_pcs, sb_pcs = set(pa["all_pcs"]), set(pb["all_pcs"])
                    shared_pcs = sorted(sa_pcs & sb_pcs)
                    added_pcs = sorted(sb_pcs - sa_pcs)
                    removed_pcs = sorted(sa_pcs - sb_pcs)

                # 2. Acoustic chroma divergence
                u_a, bass_a = _mean_chroma(db_a, a0, a1)
                u_b, bass_b = _mean_chroma(db_b, b0, b1)
                u_cos, u_l1 = _cosine_and_l1(u_a, u_b)
                b_cos, _ = _cosine_and_l1(bass_a, bass_b)
                dom_a = int(np.argmax(bass_a)) if bass_a is not None and max(bass_a) > 0 else None
                dom_b = int(np.argmax(bass_b)) if bass_b is not None and max(bass_b) > 0 else None

                # 3. Spectral band energy delta (signal.window v2)
                pow_a = _band_powers(db_a, a0, a1)
                pow_b = _band_powers(db_b, b0, b1)
                band_deltas = {}
                for band in ("sub", "low_mid", "presence"):
                    da, db_val = _db(pow_a[band]), _db(pow_b[band])
                    band_deltas[f"{band}_db_delta"] = round(db_val - da, 3) if (da is not None and db_val is not None) else None

                # 4. Optional melody masking ratio
                melody_masking = None
                if melody_sf is not None:
                    if melody_sf.samplerate != meta_b["source"]["sample_rate"]:
                        raise PocketError("Melody stem sample rate disagrees with candidate edition", code="source_mismatch")
                    if b1 <= len(melody_sf):
                        melody_sf.seek(b0)
                        m_pcm = melody_sf.read(b1 - b0, dtype="float64", always_2d=True)
                        m_pow = _pcm_band_powers(m_pcm, melody_sf.samplerate)
                        melody_masking = {}
                        for band in ("low_mid", "presence"):
                            dm, dc = _db(m_pow[band]), _db(pow_b[band])
                            melody_masking[f"melody_to_candidate_{band}_db"] = (
                                round(dm - dc, 3) if (dm is not None and dc is not None) else None
                            )
                elif melody_db_ctx is not None:
                    m_pow = _band_powers(mel_db, b0, b1)
                    melody_masking = {}
                    for band in ("low_mid", "presence"):
                        dm, dc = _db(m_pow[band]), _db(pow_b[band])
                        melody_masking[f"melody_to_candidate_{band}_db"] = (
                            round(dm - dc, 3) if (dm is not None and dc is not None) else None
                        )

                items.append(
                    {
                        "slice_id": sl["id"],
                        "baseline_frames": [a0, a1],
                        "candidate_frames": [b0, b1],
                        "harmony_diff": {
                            "baseline_chords": labels_a,
                            "candidate_chords": labels_b,
                            "changed": changed,
                            "root_motion_semitones": root_delta,
                            "shared_pitch_classes": shared_pcs,
                            "added_pitch_classes": added_pcs,
                            "removed_pitch_classes": removed_pcs,
                        },
                        "chroma_divergence": {
                            "upper_cosine_similarity": u_cos,
                            "upper_l1_distance": u_l1,
                            "bass_cosine_similarity": b_cos,
                            "baseline_dominant_bass_pc": dom_a,
                            "candidate_dominant_bass_pc": dom_b,
                            "bass_pc_shifted": bool(dom_a is not None and dom_b is not None and dom_a != dom_b),
                        },
                        "spectral_deltas": band_deltas,
                        **({"melody_masking": melody_masking} if melody_masking is not None else {}),
                    }
                )

            return {
                "schema": SCHEMA,
                "baseline_recording_id": meta_a["recording_id"],
                "candidate_recording_id": meta_b["recording_id"],
                "baseline_source_sha256": meta_a["source"]["sha256"],
                "candidate_source_sha256": meta_b["source"]["sha256"],
                "melody_source_sha256": melody_sha,
                "slice_source": slice_source,
                "total_slices": len(slice_list),
                "items": items,
                "next_cursor": next_cursor,
                "coverage": {
                    "missing_layers_baseline": _missing_layers(db_a),
                    "missing_layers_candidate": _missing_layers(db_b),
                    "human_listening": "not_performed",
                },
            }
    finally:
        if melody_sf is not None:
            melody_sf.close()
        if melody_db_ctx is not None:
            melody_db_ctx.__exit__(None, None, None)
