# SPDX-License-Identifier: AGPL-3.0-only
"""Comparisons used at set handoffs, strict render audits, and offline AURAL conformance checks."""

from __future__ import annotations

import json
import math
from itertools import groupby

from .aural_store import BASES, _annotation_value, _at_pointer, _bounds, _integer, _reader, _text
from .errors import PocketError


def _window_powers(db, start, end, source, producer, observed_runs=None):
    from .aural_signal import validate_window

    # Require whole analysis windows. A window straddling the split has no
    # information on which side of the split its energy occurred.
    fields = ("mean_square", "low_power", "mid_power", "high_power")
    sums = dict.fromkeys(fields, 0.0)
    counts = dict.fromkeys(fields, 0)
    frames = 0
    ranges = []
    runs = iter(observed_runs if observed_runs is not None else [(0, source["frames"])])
    run = next(runs, None)
    local_source = dict(source, frames=run[1] - run[0]) if run else source
    rows = db.execute(
        "SELECT start_frame,end_frame,basis,value FROM records WHERE layer='signal.window' "
        "AND producer=? AND start_frame>=? "
        "AND start_frame<? AND end_frame<=? ORDER BY start_frame,id",
        (producer, start, end, end),
    )
    for lo, hi, basis, raw in rows:
        while run and run[1] <= lo:
            run = next(runs, None)
            if run:
                local_source = dict(source, frames=run[1] - run[0])
        if not run or not run[0] <= lo < hi <= run[1] or basis != "measurement":
            raise PocketError("Contrast requires a measured signal window inside an observed run")
        value = json.loads(raw)
        validate_window(value, lo - run[0], hi - run[0], local_source)
        if ranges and ranges[-1][1] > lo:
            raise PocketError("Overlapping signal estimates from this producer make the contrast ambiguous")
        if ranges and ranges[-1][1] == lo:
            ranges[-1][1] = hi
        else:
            ranges.append([lo, hi])
        width = hi - lo
        frames += width
        for key in fields:
            if value[key] is not None:
                sums[key] += width * value[key]
                counts[key] += width
    means = {key: sums[key] / counts[key] if counts[key] else None for key in fields}
    return {
        "requested": [start, end],
        "measured_bounds": ranges[0] if len(ranges) == 1 else None,
        **({"measured_ranges": ranges} if observed_runs is not None else {}),
        "measured_frames": frames,
        "valid_frames": counts,
        "power": means,
    }


def aural_contrast(*, path: str, split_frame: int, window_frames: int) -> dict:
    """Compare time-weighted power in whole 100 ms analysis windows on each side of a cue."""
    from .aural_live import _PARTIAL
    from .aural_signal import LAYER, PRODUCER, PRODUCER_V2

    with _reader(path) as (db, meta):
        frames = meta["source"]["frames"]
        _integer(split_frame, 1, frames - 1, "split_frame")
        _integer(window_frames, 1, min(split_frame, frames - split_frame), "window_frames")
        producer = None
        for name in (PRODUCER_V2, PRODUCER, _PARTIAL):
            if db.execute("SELECT 1 FROM coverage WHERE layer=? AND producer=? LIMIT 1", (LAYER, name)).fetchone():
                producer = name
                break
        first, last = split_frame - window_frames, split_frame + window_frames
        observed = None
        if producer == _PARTIAL:
            observed = list(db.execute(
                "SELECT start_frame,end_frame FROM coverage WHERE layer=? AND producer=? "
                "AND start_frame<? AND end_frame>? ORDER BY start_frame", (LAYER, producer, last, first)
            ))
            for index, (lo, hi) in enumerate(observed):
                _bounds(lo, hi, frames)
                if index and lo <= observed[index - 1][1]:
                    raise PocketError("Distinct live signal runs must be separated by missing frames")
            index = 0
            gaps = db.execute(
                "SELECT start_frame,end_frame FROM records WHERE layer='x.pocket.live_gap' "
                "AND producer='pocket.live/v1' AND start_frame<? AND end_frame>? ORDER BY start_frame",
                (last, first),
            )
            for gap_lo, gap_hi in gaps:
                while index < len(observed) and observed[index][1] <= gap_lo:
                    index += 1
                if index < len(observed) and observed[index][0] < gap_hi:
                    raise PocketError("Live signal coverage overlaps a declared gap")
        before = _window_powers(db, first, split_frame, meta["source"], producer, observed)
        after = _window_powers(db, split_frame, last, meta["source"], producer, observed)
        changes = {}
        for key, first in before["power"].items():
            second = after["power"][key]
            changes[key] = (
                10 * (math.log10(second) - math.log10(first))
                if first and second and first > 0 and second > 0
                else None
            )
        return {
            "schema": "pocket.aural-contrast/v1",
            "source": meta["source"],
            "producer": producer,
            "split_frame": split_frame,
            "before": before,
            "after": after,
            "change_db": changes,
        }


def _power_db(power: float | None) -> float | None:
    if power is None or power <= 0.0:
        return None
    return round(10.0 * math.log10(power), 3)


def aural_render_audit(
    *,
    path: str,
    slots: list[dict] | None = None,
    silence_threshold_db: float = -60.0,
    min_silence_sec: float = 1.2,
) -> dict:
    """Strictly audit signal.window levels, silence spans, and optional slot transitions."""
    from .aural_signal import LAYER, PRODUCER, PRODUCER_V2, validate_window

    if type(silence_threshold_db) not in (int, float) or not math.isfinite(silence_threshold_db):
        raise PocketError("silence_threshold_db must be a finite number")
    if type(min_silence_sec) not in (int, float) or not math.isfinite(min_silence_sec) or min_silence_sec <= 0:
        raise PocketError("min_silence_sec must be a positive finite number")
    if slots is not None and not isinstance(slots, list):
        raise PocketError("slots must be a list of slot dicts with start_s and end_s")

    with _reader(path) as (db, meta):
        source = meta["source"]
        rate = source["sample_rate"]
        frames = source["frames"]
        producer = None
        for name in (PRODUCER_V2, PRODUCER):
            if db.execute("SELECT 1 FROM coverage WHERE layer=? AND producer=? LIMIT 1", (LAYER, name)).fetchone():
                producer = name
                break
        if producer is None:
            raise PocketError("Render audit requires complete signal.window coverage (v1 or v2)")

        rows = list(
            db.execute(
                "SELECT start_frame,end_frame,basis,value FROM records "
                "WHERE layer=? AND producer=? ORDER BY start_frame,id",
                (LAYER, producer),
            )
        )
        if not rows:
            raise PocketError("Render audit found zero signal.window rows")

        is_v2 = producer == PRODUCER_V2
        band_keys = ["mean_square", "low_power", "mid_power", "high_power"]
        if is_v2:
            band_keys.extend(["sub_power", "low_mid_power", "presence_power", "brilliance_power", "air_power"])

        windows = []
        silence_thresh_power = 10.0 ** (silence_threshold_db / 10.0)
        silences = []
        sil_start = None
        sil_end = None
        min_sil_frames = round(min_silence_sec * rate)

        for lo, hi, basis, raw in rows:
            if basis != "measurement":
                raise PocketError("Render audit requires measurement signal.window records")
            val = json.loads(raw)
            validate_window(val, lo, hi, source)
            windows.append((lo, hi, val))
            if val["mean_square"] <= silence_thresh_power:
                if sil_start is None:
                    sil_start = lo
                sil_end = hi
            else:
                if sil_start is not None and sil_end is not None and (sil_end - sil_start) >= min_sil_frames:
                    silences.append([round(sil_start / rate, 3), round(sil_end / rate, 3), round((sil_end - sil_start) / rate, 3)])
                sil_start = None
                sil_end = None
        if sil_start is not None and sil_end is not None and (sil_end - sil_start) >= min_sil_frames:
            silences.append([round(sil_start / rate, 3), round(sil_end / rate, 3), round((sil_end - sil_start) / rate, 3)])

        def _summarize_interval(req_lo: int, req_hi: int) -> dict:
            sums = dict.fromkeys(band_keys, 0.0)
            counts = dict.fromkeys(band_keys, 0)
            peak_abs = 0.0
            for lo, hi, val in windows:
                if hi <= req_lo:
                    continue
                if lo >= req_hi:
                    break
                w = min(hi, req_hi) - max(lo, req_lo)
                if w <= 0:
                    continue
                peak_abs = max(peak_abs, val["peak_abs"])
                for key in band_keys:
                    v = val.get(key)
                    if v is not None:
                        sums[key] += w * v
                        counts[key] += w
            out = {
                "rms_dbfs": _power_db(sums["mean_square"] / counts["mean_square"]) if counts["mean_square"] else None,
                "peak_dbfs": round(20.0 * math.log10(peak_abs), 3) if peak_abs > 0.0 else None,
                "low_dbfs": _power_db(sums["low_power"] / counts["low_power"]) if counts["low_power"] else None,
                "mid_dbfs": _power_db(sums["mid_power"] / counts["mid_power"]) if counts["mid_power"] else None,
                "high_dbfs": _power_db(sums["high_power"] / counts["high_power"]) if counts["high_power"] else None,
            }
            if is_v2:
                for pkey, dkey in (
                    ("sub_power", "sub_dbfs"),
                    ("low_mid_power", "low_mid_dbfs"),
                    ("presence_power", "presence_dbfs"),
                    ("brilliance_power", "brilliance_dbfs"),
                    ("air_power", "air_dbfs"),
                ):
                    out[dkey] = _power_db(sums[pkey] / counts[pkey]) if counts[pkey] else None
            return out

        overall = _summarize_interval(0, frames)
        slot_stats = []
        transitions = []
        if slots is not None:
            for idx, slot in enumerate(slots):
                if not isinstance(slot, dict) or "start_s" not in slot or "end_s" not in slot:
                    raise PocketError("Each slot must be a dict with start_s and end_s")
                lo = max(0, min(frames, round(float(slot["start_s"]) * rate)))
                hi = max(0, min(frames, round(float(slot["end_s"]) * rate)))
                if hi <= lo:
                    raise PocketError("Slot end_s must be greater than start_s within source duration")
                stats = _summarize_interval(lo, hi)
                entry = {
                    "index": slot.get("index", idx + 1),
                    **({"label": slot["label"]} if "label" in slot else {}),
                    "start_s": round(lo / rate, 3),
                    "end_s": round(hi / rate, 3),
                    **stats,
                }
                slot_stats.append(entry)
                if idx > 0:
                    prev = slot_stats[idx - 1]
                    rms_diff = (
                        round(entry["rms_dbfs"] - prev["rms_dbfs"], 3)
                        if entry["rms_dbfs"] is not None and prev["rms_dbfs"] is not None
                        else None
                    )
                    low_diff = (
                        round(entry["low_dbfs"] - prev["low_dbfs"], 3)
                        if entry["low_dbfs"] is not None and prev["low_dbfs"] is not None
                        else None
                    )
                    transitions.append(
                        {
                            "from_index": prev["index"],
                            "to_index": entry["index"],
                            "at_s": entry["start_s"],
                            "rms_change_db": rms_diff,
                            "low_change_db": low_diff,
                        }
                    )

        return {
            "schema": "pocket.aural-render-audit/v1",
            "source": source,
            "signal_producer": producer,
            "duration_s": round(frames / rate, 3),
            "silence_threshold_db": silence_threshold_db,
            "min_silence_sec": min_silence_sec,
            "silences": silences,
            "overall": overall,
            **({"slot_stats": slot_stats, "transitions": transitions} if slots is not None else {}),
        }


def _finite_object(raw):
    if not isinstance(raw, str):
        raise PocketError("An AURAL payload must be stored as JSON text")
    def finite(text):
        value = float(text)
        if not math.isfinite(value):
            raise PocketError("AURAL JSON numbers must be finite")
        return value

    value = json.loads(raw, parse_float=finite, parse_constant=finite)
    if not isinstance(value, dict):
        raise PocketError("An AURAL payload must be a JSON object")
    return value


def _merged(ranges):
    merged = []
    for lo, hi in ranges:
        if merged and lo <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    return merged


def aural_validate(*, path: str) -> dict:
    """Check a closed v1 file including coverage, interval index bounds and retained evidence pointers."""
    with _reader(path) as (db, meta):
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise PocketError("AURAL SQLite integrity check failed")
        frames = meta["source"]["frames"]
        spans = dict(db.execute("SELECT name,max_span FROM layers"))
        for name, span in spans.items():
            _text(name, "layer", 96)
            _integer(span, 0, frames, "max_span")
        actual = dict.fromkeys(spans, 0)
        coverage = {}
        for (layer, producer), entries in groupby(
            db.execute(
                "SELECT layer,producer,start_frame,end_frame FROM coverage "
                "ORDER BY layer,producer,start_frame"
            ),
            key=lambda r: (r[0], r[1]),
        ):
            _text(producer, "producer")
            if layer not in spans:
                raise PocketError("Invalid AURAL coverage layer or producer")
            intervals = []
            for _, _, lo, hi in entries:
                _bounds(lo, hi, frames)
                intervals.append((lo, hi))
            coverage[layer, producer] = iter(_merged(intervals))
        documents = 0
        score_document_id = None
        for doc in db.execute("SELECT id,kind,value FROM documents"):
            _integer(doc["id"], 1, 2**63 - 1, "document id")
            if not isinstance(doc["kind"], str) or not doc["kind"].strip():
                raise PocketError("Missing AURAL document kind")
            payload = _finite_object(doc["value"])
            if doc["kind"] == "pocket.aural-score/v1":
                from .aural_score import validate_score_document, validate_score_index

                if score_document_id is not None:
                    raise PocketError("Multiple score interpretations need an explicit selection")
                score_document_id = doc["id"]
                validate_score_document(payload, meta["source"])
                validate_score_index(db, payload, score_document_id)
            documents += 1
        if score_document_id is None and ("pitch.note", "pocket.aural-score/v1") in coverage:
            raise PocketError("Score pitch.note index requires an embedded score")
        count = 0
        last_doc_id, last_doc = None, None
        signal_stops = {
            ("signal.window", "pocket.signal.rectangular/v1"): 0,
            ("signal.window", "pocket.signal.rectangular/v2"): 0,
        }
        for pair, entries in groupby(
            db.execute(
                "SELECT id,layer,producer,basis,start_frame,end_frame,value FROM records "
                "ORDER BY layer,producer,start_frame,id"
            ),
            key=lambda r: (r["layer"], r["producer"]),
        ):
            ranges = coverage.get(pair, iter(()))
            cover = next(ranges, None)
            for row in entries:
                _integer(row["id"], 1, 2**63 - 1, "record id")
                layer, producer = pair
                lo, hi = row["start_frame"], row["end_frame"]
                _bounds(lo, hi, frames)
                if layer == "rhythm.attack" and hi != lo + 1:
                    raise PocketError("An attack must occupy one source frame")
                if layer not in spans or not producer or row["basis"] not in BASES:
                    raise PocketError("Invalid layer, basis or producer")
                while cover and cover[1] <= lo:
                    cover = next(ranges, None)
                if not cover or cover[0] > lo or cover[1] < hi:
                    raise PocketError("AURAL record falls outside declared producer coverage")
                actual[layer] = max(actual[layer], hi - lo)
                value = _finite_object(row["value"])
                _annotation_value(layer, row["basis"], value)
                if pair in signal_stops:
                    if lo != signal_stops[pair] or row["basis"] != "measurement":
                        raise PocketError("Signal profile windows must tile the recording from frame zero")
                    signal_stops[pair] = hi
                    from .aural_signal import validate_window

                    validate_window(value, lo, hi, meta["source"])
                if "pointer" in value and "document_id" not in value:
                    raise PocketError("An evidence pointer requires its document_id")
                if "document_id" in value:
                    doc_id = value["document_id"]
                    _integer(doc_id, 1, 2**63 - 1, "document_id")
                    if doc_id != last_doc_id:
                        doc = db.execute("SELECT value FROM documents WHERE id=?", (doc_id,)).fetchone()
                        if doc is None:
                            raise PocketError("Unknown AURAL evidence document")
                        last_doc_id, last_doc = doc_id, _finite_object(doc[0])
                    if "pointer" in value:
                        _at_pointer(last_doc, value["pointer"])
                count += 1
        for signal_pair, signal_stop in signal_stops.items():
            if signal_pair in coverage:
                declared = db.execute(
                    "SELECT min(start_frame),max(end_frame) FROM coverage WHERE layer=? AND producer=?",
                    signal_pair,
                ).fetchone()
                if tuple(declared) != (0, frames) or signal_stop != frames:
                    raise PocketError("Signal profile requires complete coverage and contiguous windows")
        from .aural_passages import validate_passage_index

        validate_passage_index(db, frames)
        if actual != spans:
            raise PocketError("Incorrect max_span can hide overlapping records")
        if ("x.pocket.live_capture" in spans or "x.pocket.live_gap" in spans
                or ("signal.window", "pocket.signal.live-runs/v1") in coverage):
            from .aural_live import validate_live_edition

            validate_live_edition(db, meta["source"])
        return {
            "schema": "pocket.aural-validate/v1",
            "format": meta["format"],
            "source_sha256": meta["source"]["sha256"],
            "records": count,
            "documents": documents,
            "layers": len(spans),
            "valid": True,
        }
