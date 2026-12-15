# SPDX-License-Identifier: AGPL-3.0-only
"""Bidirectional bridge between Pocket Core artifacts and AURAL SQLite editions."""
from __future__ import annotations

import copy
import json
from collections import defaultdict
from fractions import Fraction
from pathlib import Path

from .artifact_store import (
    ArtifactHandle,
    digest,
    per_call_verification,
    put_record,
    read_record,
    receipt,
    run_request,
)
from .aural_score import SCHEMA as SCORE_SCHEMA, _qn, _score_frame, attach_score_dict, read_score
from .aural_store import _reader
from .aural_tools import aural_validate
from .errors import PocketError
from .harmony_model import (
    midi_to_written_pitch,
    transpose_written_pitch,
    validate_key_context,
    validate_structured_chord,
    validate_written_pitch,
)
from .harmony_progression import harmony_progression_create, load_harmony_progression
from .material import identifier, load_material, make_note, new_material, qn, rational
from .material_structure import material_structure
from .time_maps import musical_time


def _pair(val: Fraction) -> list[int]:
    f = Fraction(val)
    return [f.numerator, f.denominator]


def _qn_from_pair(pair: list[int]) -> Fraction:
    if not isinstance(pair, list) or len(pair) != 2 or pair[1] <= 0:
        raise PocketError("Expected [numerator, denominator] rational with positive denominator", code="invalid_arguments")
    return Fraction(int(pair[0]), int(pair[1]))


def _time_map_tempo_steps(time_map: ArtifactHandle, store_root: str) -> list[tuple[Fraction, Fraction]]:
    rows = []
    offset = 0
    while True:
        page = musical_time("query", store_root, time_map=time_map, section="tempo", offset=offset, limit=256)
        rows.extend(page["rows"])
        if page["next_offset"] is None:
            break
        offset = page["next_offset"]
    return [(rational(r["at_qn"]), rational(r["bpm"])) for r in rows]


def _time_map_meter_steps(time_map: ArtifactHandle, store_root: str) -> list[dict]:
    rows = []
    offset = 0
    while True:
        page = musical_time("query", store_root, time_map=time_map, section="meter", offset=offset, limit=256)
        rows.extend(page["rows"])
        if page["next_offset"] is None:
            break
        offset = page["next_offset"]
    return rows


def _qn_to_frame(target_qn: Fraction, steps: list[tuple[Fraction, Fraction]], rate: int, origin_frame: int) -> int:
    sec = Fraction(0)
    for idx, (s_qn, bpm) in enumerate(steps):
        if target_qn <= s_qn:
            break
        nxt = steps[idx + 1][0] if idx + 1 < len(steps) else target_qn
        seg_end = min(target_qn, nxt)
        if seg_end > s_qn:
            sec += (seg_end - s_qn) * Fraction(60) / bpm
    # Nearest half away from zero
    exact = Fraction(origin_frame) + sec * rate
    fl = exact.numerator // exact.denominator
    rem = exact - fl
    if rem > Fraction(1, 2) or (rem == Fraction(1, 2) and exact >= 0):
        return fl + 1
    return fl


def _frame_to_qn(frame: int, steps: list[tuple[Fraction, Fraction]], rate: int, origin_frame: int) -> Fraction:
    target_sec = Fraction(frame - origin_frame, rate)
    if target_sec < 0:
        raise PocketError("Frame precedes declared origin_frame", code="invalid_arguments")
    sec_acc = Fraction(0)
    for idx, (s_qn, bpm) in enumerate(steps):
        if idx + 1 < len(steps):
            nxt_qn = steps[idx + 1][0]
            seg_sec = (nxt_qn - s_qn) * Fraction(60) / bpm
            if target_sec <= sec_acc + seg_sec:
                return s_qn + (target_sec - sec_acc) * bpm / Fraction(60)
            sec_acc += seg_sec
        else:
            return s_qn + (target_sec - sec_acc) * bpm / Fraction(60)
    return Fraction(0)


@per_call_verification
def aural_to_material(
    aural_path: str,
    store_root: str,
    request_id: str,
    options: dict | None = None,
) -> dict:
    """Project verified score or layer evidence from an AURAL edition into Pocket Core artifacts."""
    opts = options or {}
    if not isinstance(opts, dict):
        raise PocketError("options must be an object", code="invalid_arguments")
    source_mode = opts.get("source_mode", "score")
    if source_mode not in ("score", "layers"):
        raise PocketError("options.source_mode must be 'score' or 'layers'", code="invalid_arguments")

    resolved_path = str(Path(aural_path).expanduser().resolve())
    inputs = {"aural_path": resolved_path, "options": opts}

    def work():
        with _reader(resolved_path) as (db, meta):
            source = meta["source"]
            edition_id = meta["recording_id"]
            source_aural_meta = {
                "recording_id": edition_id,
                "source_sha256": source["sha256"],
                "sample_rate": source["sample_rate"],
                "frames": source["frames"],
                "source_mode": source_mode,
            }

            if source_mode == "score":
                score = read_score(db, meta)
                timing_basis = opts.get("timing_basis", "notation_qn")
                if timing_basis not in ("notation_qn", "performed_frames"):
                    raise PocketError("options.timing_basis must be 'notation_qn' or 'performed_frames'", code="invalid_arguments")

                measures = score["measures"]
                total_qn = _qn_from_pair(measures[-1]["start_qn"]) + _qn_from_pair(measures[-1]["duration_qn"])

                # Build pocket.time-map/v1
                tempo_def = []
                for pt in score["tempo"]:
                    at = _qn_from_pair(pt["at_qn"])
                    bpm_f = Fraction(60_000_000, int(pt["us_per_quarter"]))
                    tempo_def.append({"at_qn": qn(at), "bpm": qn(bpm_f), "interpolation": "step"})

                meter_def = []
                last_m = None
                bar_one_qn = Fraction(0)
                for m in measures:
                    m_start = _qn_from_pair(m["start_qn"])
                    if m["pickup"]:
                        bar_one_qn = _qn_from_pair(m["duration_qn"])
                    pair_m = (m["beats"], m["beat_type"])
                    is_bar_one_after_pickup = bool(m_start > 0 and m_start == bar_one_qn)
                    if pair_m != last_m or is_bar_one_after_pickup:
                        entry = {
                            "at_qn": qn(m_start),
                            "numerator": m["beats"],
                            "denominator": m["beat_type"],
                            "bar_number": m["number"],
                            "partial_previous_bar": is_bar_one_after_pickup,
                        }
                        meter_def.append(entry)
                        last_m = pair_m

                tm_def: dict = {
                    "source_context": {
                        "schema": "pocket.time-context/v1",
                        "context_id": f"aural:{edition_id}",
                        "attribution": f"Projected from AURAL edition {edition_id} ({score['producer']})",
                    },
                    "domain_qn": {"start": qn(0), "end": qn(total_qn)},
                    "tempo": tempo_def,
                    "meter": meter_def,
                    "bar_one_qn": qn(bar_one_qn),
                    "host_origin": {"arrangement_qn": qn(0), "host_seconds": qn(0)},
                }
                tm_res = musical_time("create", store_root, request_id=f"{request_id[:76]}.time_map", definition=tm_def)
                tm_handle = tm_res["artifacts"]["time_map"]
                tm_steps = [(rational(t["at_qn"]), rational(t["bpm"])) for t in tempo_def]

                # Project notes per part (collapsing tied notation segments losslessly under notation_qn)
                tracks = []
                clips = []
                all_notes = []
                rounding_errors = []
                max_denom = int(opts.get("max_qn_denominator", 960))
                max_err_frames = float(opts.get("max_error_frames", 0.5))

                for p_idx, part in enumerate(score["parts"]):
                    tid = f"track:{part['id']}"
                    cid = f"clip:{part['id']}"
                    tracks.append({"id": tid, "name": part["name"]})
                    events_by_id = {e["id"]: e for e in part["events"]}
                    # Group notation segments by event_id to collapse ties
                    segs_by_event: dict[str, list[dict]] = defaultdict(list)
                    for item in part["notation"]:
                        if item["event_id"] is not None:
                            segs_by_event[item["event_id"]].append(item)

                    is_perc = bool(part.get("percussion", False)) or any(v["clef"] == "percussion" for v in part["voices"])
                    clip_note_ids = []
                    for ev in part["events"]:
                        segs = sorted(segs_by_event.get(ev["id"], []), key=lambda it: _qn_from_pair(it["start_qn"]))
                        if timing_basis == "notation_qn" and segs:
                            onset_qn = _qn_from_pair(segs[0]["start_qn"])
                            last_end = _qn_from_pair(segs[-1]["start_qn"]) + _qn_from_pair(segs[-1]["duration_qn"])
                            dur_qn = last_end - onset_qn
                        else:
                            raw_s = _frame_to_qn(ev["start_frame"], tm_steps, source["sample_rate"], 0)
                            raw_e = _frame_to_qn(ev["end_frame"], tm_steps, source["sample_rate"], 0)
                            onset_qn = raw_s.limit_denominator(max_denom)
                            end_qn = raw_e.limit_denominator(max_denom)
                            dur_qn = end_qn - onset_qn
                            if dur_qn <= 0:
                                raise PocketError(f"Event {ev['id']} quantized to non-positive duration", code="invalid_arguments")
                            err_s = abs(_qn_to_frame(onset_qn, tm_steps, source["sample_rate"], 0) - ev["start_frame"])
                            err_e = abs(_qn_to_frame(end_qn, tm_steps, source["sample_rate"], 0) - ev["end_frame"])
                            if max(err_s, err_e) > max_err_frames:
                                raise PocketError(
                                    f"Event {ev['id']} frame quantization error ({max(err_s, err_e)}) exceeds max_error_frames={max_err_frames}",
                                    code="invalid_arguments",
                                )
                            if err_s or err_e:
                                rounding_errors.append({"event_id": ev["id"], "error_frames": [err_s, err_e]})

                        concert_wp = None
                        if not is_perc and segs and segs[0]["written_pitch"] is not None:
                            wp_raw = segs[0]["written_pitch"]
                            if part["transpose_chromatic"] or part["transpose_diatonic"]:
                                concert_wp = transpose_written_pitch(
                                    wp_raw, part["transpose_diatonic"], part["transpose_chromatic"]
                                )
                            else:
                                concert_wp = validate_written_pitch(wp_raw, expected_midi=ev["midi_note"])

                        nid = f"note:{part['id']}:{ev['id']}"
                        note = make_note(
                            nid,
                            onset_qn,
                            dur_qn,
                            ev["midi_note"],
                            ev["velocity"],
                            channel=10 if is_perc else ((p_idx % 15) + 1 if (p_idx % 15) + 1 != 10 else 11),
                            role=part["id"],
                            voice=f"{part['id']}:{ev['voice']}",
                            written_pitch=concert_wp,
                        )
                        all_notes.append(note)
                        clip_note_ids.append(nid)

                    clips.append(
                        {
                            "id": cid,
                            "track_id": tid,
                            "origin": {"space": "arrangement_qn", **qn(0)},
                            "length_qn": qn(total_qn),
                            "loop": False,
                            "note_ids": clip_note_ids,
                            "event_ids": [],
                            "curve_ids": [],
                        }
                    )

                mat = new_material(
                    digest({"request_id": request_id, "recording_id": edition_id}),
                    tracks=tracks,
                    clips=clips,
                    notes=all_notes,
                    provenance={"provider": "aural-bridge-v1", "source_aural": source_aural_meta},
                )
                mat_handle = put_record(mat, store_root)
                artifacts: dict = {"material": mat_handle, "time_map": tm_handle}

                # Project score.harmony -> pocket.harmony-progression/v1
                if score.get("harmony"):
                    spans = []
                    for row in score["harmony"]:
                        if row["part_id"] is not None:
                            continue
                        s0 = _qn_from_pair(row["start_qn"])
                        s1 = s0 + _qn_from_pair(row["duration_qn"])
                        sp_obj = {
                            "span_id": row["id"],
                            "start_qn": qn(s0),
                            "end_qn": qn(s1),
                            "chord": validate_structured_chord(row["chord"]),
                            "basis": "authored",
                            "attribution": {
                                "actor": score["producer"],
                                "actor_kind": "human",
                                "statement": f"Projected from AURAL score {score['title']}",
                                "uncertainty": [],
                            },
                        }
                        if row.get("display_label") is not None:
                            sp_obj["display_label"] = row["display_label"]
                        if row.get("function_label") is not None:
                            sp_obj["function_label"] = row["function_label"]
                        if "technique_tags" in row:
                            sp_obj["technique_tags"] = list(row["technique_tags"])
                        spans.append(sp_obj)
                    if spans:
                        prog_res = harmony_progression_create(
                            store_root,
                            f"{request_id[:72]}.progression",
                            {
                                "label": f"{score['title']} (from AURAL)",
                                "clock": {
                                    "space": "arrangement_qn",
                                    "length_qn": qn(total_qn),
                                    "time_map_ref": tm_handle,
                                    "pickup_qn": qn(bar_one_qn),
                                },
                                "spans": spans,
                                "gaps_allowed": True,
                                "bindings": {"material_ref": mat_handle, "source_aural": source_aural_meta},
                            },
                        )
                        artifacts["harmony_progression"] = prog_res["artifacts"]["progression"]

                # Project score.rehearsals -> pocket.material-structure/v1
                if score.get("rehearsals") and clips:
                    rehs = sorted(score["rehearsals"], key=lambda r: r["measure_number"])
                    m_by_num = {m["number"]: m for m in measures}
                    primary_clip = clips[0]
                    primary_notes = [n for n in all_notes if n["id"] in set(primary_clip["note_ids"])]
                    nodes = []
                    for r_idx, reh in enumerate(rehs):
                        r0 = _qn_from_pair(m_by_num[reh["measure_number"]]["start_qn"])
                        r1 = _qn_from_pair(m_by_num[rehs[r_idx + 1]["measure_number"]]["start_qn"]) if r_idx + 1 < len(rehs) else total_qn
                        member_ids = [n["id"] for n in primary_notes if r0 <= rational(n["onset"]) < r1]
                        nodes.append(
                            {
                                "node_id": f"sec:{reh['label']}:{reh['measure_number']}",
                                "kind": "phrase",
                                "label": reh["label"],
                                "material_key": "primary",
                                "material_revision": mat["revision_sha256"],
                                "clip_id": primary_clip["id"],
                                "space": "clip_qn",
                                "span_qn": {"start": qn(r0), "end": qn(r1)},
                                "note_ids": member_ids,
                                "attribution": {
                                    "actor": score["producer"],
                                    "actor_kind": "human",
                                    "statement": f"Rehearsal {reh['label']} at bar {reh['measure_number']}",
                                    "uncertainty": [],
                                    "evidence": [],
                                },
                            }
                        )
                    struct_res = material_structure(
                        "create",
                        store_root,
                        request_id=f"{request_id[:74]}.structure",
                        definition={
                            "label": f"{score['title']} form",
                            "materials": [{"key": "primary", "material": mat_handle}],
                            "nodes": nodes,
                            "relations": [],
                            "cycle_policy": "reject",
                            "attribution": {
                                "actor": score["producer"],
                                "actor_kind": "human",
                                "statement": f"Projected rehearsals from AURAL edition {edition_id}",
                                "uncertainty": [],
                                "evidence": [],
                            },
                        },
                    )
                    artifacts["structure"] = struct_res["artifacts"]["structure"]

                return receipt(
                    artifacts=artifacts,
                    coverage={
                        "source_mode": "score",
                        "timing_basis": timing_basis,
                        "rounding_error_count": len(rounding_errors),
                        "human_listening": "not_performed",
                    },
                    source_aural=source_aural_meta,
                    note_count=len(all_notes),
                )

            # source_mode == "layers"
            tm_handle = opts.get("time_map")
            if tm_handle is None:
                raise PocketError("source_mode='layers' requires an explicit options.time_map handle", code="invalid_arguments")
            tm_record = read_record(tm_handle, store_root, "pocket.time-map/v1")
            tm_steps = _time_map_tempo_steps(tm_handle, store_root)
            origin_frame = int(opts.get("origin_frame", 0))
            quant = opts.get("quantization") or {"grid_qn": {"n": 1, "d": 4}, "max_error_frames": 2400}
            grid_qn = rational(quant["grid_qn"], "quantization.grid_qn")
            max_err_frames = float(quant["max_error_frames"])
            allowed_bases = set(opts.get("bases", ["authored"]))

            rows = db.execute(
                "SELECT start_frame, end_frame, basis, producer, value FROM records WHERE layer='pitch.note' ORDER BY start_frame, id"
            ).fetchall()
            notes_out = []
            max_end_qn = Fraction(1)
            for idx, (lo, hi, basis, prod, raw) in enumerate(rows):
                if basis not in allowed_bases:
                    continue
                val = json.loads(raw)
                raw_s = _frame_to_qn(int(lo), tm_steps, source["sample_rate"], origin_frame)
                raw_e = _frame_to_qn(int(hi), tm_steps, source["sample_rate"], origin_frame)
                s_q = round(raw_s / grid_qn) * grid_qn
                e_q = max(s_q + grid_qn, round(raw_e / grid_qn) * grid_qn)
                err_s = abs(_qn_to_frame(s_q, tm_steps, source["sample_rate"], origin_frame) - int(lo))
                if err_s > max_err_frames:
                    raise PocketError(
                        f"pitch.note row {idx} onset quantization error ({err_s} frames) exceeds max_error_frames={max_err_frames}",
                        code="invalid_arguments",
                    )
                nid = f"note:layer:{idx}"
                notes_out.append(
                    make_note(
                        nid,
                        s_q,
                        e_q - s_q,
                        int(val["midi_note"]),
                        int(val.get("velocity", 80)),
                        role=val.get("part_id") or "layer",
                        voice=val.get("voice_id") or "v1",
                    )
                )
                max_end_qn = max(max_end_qn, e_q)

            clip = {
                "id": "clip:layers",
                "track_id": "track:layers",
                "origin": {"space": "arrangement_qn", **qn(0)},
                "length_qn": qn(max_end_qn),
                "loop": False,
                "note_ids": [n["id"] for n in notes_out],
                "event_ids": [],
                "curve_ids": [],
            }
            mat = new_material(
                digest({"request_id": request_id, "recording_id": edition_id, "mode": "layers"}),
                tracks=[{"id": "track:layers", "name": "Projected Notes"}],
                clips=[clip],
                notes=notes_out,
                provenance={"provider": "aural-bridge-v1", "source_aural": source_aural_meta, "bases": sorted(allowed_bases)},
            )
            mat_handle = put_record(mat, store_root)
            return receipt(
                artifacts={"material": mat_handle, "time_map": tm_handle},
                coverage={"source_mode": "layers", "bases": sorted(allowed_bases), "human_listening": "not_performed"},
                source_aural=source_aural_meta,
                note_count=len(notes_out),
            )

    return run_request(store_root, request_id, "aural_to_material", inputs, work)


def _split_subvoices(notes: list[dict], base_voice: str, policy: str) -> dict[str, list[dict]]:
    """Partition notes sharing one voice_id into polyphonic-valid sub-voices.

    Simultaneous notes with identical (onset, duration) stay grouped in the same voice;
    staggered/overlapping notes either split into deterministic sub-voices or refuse.
    """
    by_onset_dur: dict[tuple[Fraction, Fraction], list[dict]] = defaultdict(list)
    for n in notes:
        by_onset_dur[(rational(n["onset"]), rational(n["duration_qn"]))].append(n)
    groups = sorted(by_onset_dur.items(), key=lambda item: (item[0][0], item[0][1]))

    lanes: list[tuple[Fraction, list[dict]]] = []
    for (onset, dur), grp in groups:
        placed = False
        for idx, (lane_end, lane_notes) in enumerate(lanes):
            if onset >= lane_end:
                lane_notes.extend(grp)
                lanes[idx] = (onset + dur, lane_notes)
                placed = True
                break
        if not placed:
            if lanes and policy == "refuse":
                raise PocketError(
                    f"Voice {base_voice!r} has overlapping/staggered notes; set multi_duration_voice_policy='split_subvoices'",
                    code="invalid_arguments",
                )
            lanes.append((onset + dur, list(grp)))
    if len(lanes) <= 1:
        return {base_voice: lanes[0][1] if lanes else []}
    return {f"{base_voice}.{idx + 1}": lane_notes for idx, (_, lane_notes) in enumerate(lanes)}


def material_to_aural_score(
    *,
    parent_aural_path: str,
    output_path: str,
    store_root: str,
    material: ArtifactHandle,
    time_map: ArtifactHandle,
    part_mapping: list[dict],
    title: str,
    producer: str,
    options: dict | None = None,
) -> dict:
    """Attach a Pocket Core material/progression/time-map arrangement to an unscored AURAL edition as pocket.aural-score/v1."""
    opts = options or {}
    if not isinstance(opts, dict):
        raise PocketError("options must be an object", code="invalid_arguments")
    mat = load_material(material, store_root)
    tm_record = read_record(time_map, store_root, "pocket.time-map/v1")

    domain_start = rational(tm_record["definition"]["domain_qn"]["start"])
    domain_end = rational(tm_record["definition"]["domain_qn"]["end"])
    if domain_start != 0:
        raise PocketError("material_to_aural_score requires time_map.domain_qn.start == 0", code="unsupported_profile")

    tm_steps = _time_map_tempo_steps(time_map, store_root)
    meter_steps = _time_map_meter_steps(time_map, store_root)
    if not meter_steps:
        raise PocketError("material_to_aural_score requires explicit meter entries in time_map", code="invalid_arguments")

    # Validate tempo -> integer us_per_quarter
    tempo_policy = opts.get("tempo_rounding_policy", "exact_integer_us")
    if tempo_policy not in ("exact_integer_us", "nearest_us"):
        raise PocketError("tempo_rounding_policy must be 'exact_integer_us' or 'nearest_us'", code="invalid_arguments")
    score_tempo = []
    for at_qn, bpm in tm_steps:
        exact_us = Fraction(60_000_000) / bpm
        if exact_us.denominator != 1 and tempo_policy == "exact_integer_us":
            raise PocketError(
                f"Tempo {bpm} BPM does not convert to an exact integer us_per_quarter; set tempo_rounding_policy='nearest_us'",
                code="unsupported_profile",
            )
        us_int = int(round(exact_us))
        if not (1 <= us_int <= 0xFFFFFF):
            raise PocketError(f"us_per_quarter {us_int} outside [1, 0xFFFFFF]", code="unsupported_profile")
        score_tempo.append({"at_qn": _pair(at_qn), "us_per_quarter": us_int})

    # Build contiguous score measures from meter_steps up to domain_end
    measures = []
    cur_qn = Fraction(0)
    bar_num = int(meter_steps[0]["bar_number"])
    m_idx = 0
    while cur_qn < domain_end:
        while m_idx + 1 < len(meter_steps) and rational(meter_steps[m_idx + 1]["at_qn"]) <= cur_qn:
            m_idx += 1
        cur_m = meter_steps[m_idx]
        if cur_m.get("partial_previous_bar") and int(cur_m["bar_number"]) > 1:
            raise PocketError("Interior partial_previous_bar meter changes (bar_number > 1) are unsupported in aural-score", code="unsupported_profile")
        beats, beat_type = int(cur_m["numerator"]), int(cur_m["denominator"])
        full_bar = Fraction(4 * beats, beat_type)
        next_change = rational(meter_steps[m_idx + 1]["at_qn"]) if m_idx + 1 < len(meter_steps) else domain_end
        dur = min(full_bar, next_change - cur_qn, domain_end - cur_qn)
        is_pickup = bool(len(measures) == 0 and dur < full_bar)
        measures.append(
            {
                "number": bar_num,
                "start_qn": _pair(cur_qn),
                "duration_qn": _pair(dur),
                "beats": beats,
                "beat_type": beat_type,
                "pickup": is_pickup,
            }
        )
        cur_qn += dur
        bar_num += 1

    fallback_key = opts.get("fallback_spelling_key")
    if fallback_key is not None:
        fallback_key = validate_key_context(fallback_key, label="options.fallback_spelling_key")
    origin_frame = int(opts.get("origin_frame", 0))
    origin_arr_override = opts.get("origin_arrangement_qn")
    subvoice_policy = opts.get("multi_duration_voice_policy", "split_subvoices")
    if subvoice_policy not in ("split_subvoices", "refuse"):
        raise PocketError("multi_duration_voice_policy must be 'split_subvoices' or 'refuse'", code="invalid_arguments")

    with _reader(parent_aural_path) as (_, meta):
        source = meta["source"]
        parent_rec_id = meta["recording_id"]

    # Translate all non-muted material notes into arrangement_qn
    note_by_id = {n["id"]: n for n in mat["notes"]}
    arr_notes = []
    for clip in mat["clips"]:
        if clip["origin"].get("space") == "arrangement_qn":
            c_orig = rational(clip["origin"])
        else:
            if origin_arr_override is None:
                raise PocketError(f"phrase_qn clip {clip['id']} requires options.origin_arrangement_qn", code="invalid_arguments")
            c_orig = rational(origin_arr_override, "origin_arrangement_qn")
        for nid in clip["note_ids"]:
            n = note_by_id[nid]
            if n["mute"]:
                continue
            n_copy = copy.deepcopy(n)
            n_copy["onset"] = {"space": "arrangement_qn", **qn(c_orig + rational(n["onset"]))}
            arr_notes.append(n_copy)

    if not isinstance(part_mapping, list) or not part_mapping:
        raise PocketError("part_mapping must be a nonempty list of part descriptors", code="invalid_arguments")

    spelling_source = "material_written_pitch"
    score_parts = []
    measure_bounds = [(_qn_from_pair(m["start_qn"]), _qn_from_pair(m["start_qn"]) + _qn_from_pair(m["duration_qn"])) for m in measures]

    for pm in part_mapping:
        pid = pm["id"]
        tc = int(pm.get("transpose_chromatic", 0))
        td = int(pm.get("transpose_diatonic", 0))
        match_roles = set(pm.get("roles", [pid]))
        part_notes = [n for n in arr_notes if n["role_ref"] in match_roles]

        # Group by voice_id -> normalize polyphonic sub-voices
        by_v: dict[str, list[dict]] = defaultdict(list)
        for n in part_notes:
            by_v[n["voice_id"]].append(n)
        if not by_v:
            by_v["v1"] = []

        voice_defs = []
        part_events = []
        part_notation = []
        ev_counter = 0
        not_counter = 0
        clef = pm.get("clef", "treble")

        for raw_vid, v_notes in sorted(by_v.items()):
            safe_base = "".join(c if c.isalnum() or c in "_.-" else "_" for c in raw_vid)[:48] or "v1"
            sub_lanes = _split_subvoices(v_notes, safe_base, subvoice_policy)
            for sv_id, lane_notes in sub_lanes.items():
                voice_defs.append({"id": sv_id, "staff": int(pm.get("staff", 1)), "clef": clef})
                # Group lane notes by onset
                lane_by_onset: dict[Fraction, list[dict]] = defaultdict(list)
                for n in lane_notes:
                    lane_by_onset[rational(n["onset"])].append(n)

                # Build measure-split segments and rests
                # Track event IDs & written pitches per note
                note_ev_map: dict[str, tuple[str, dict]] = {}
                for n in lane_notes:
                    ev_counter += 1
                    eid = f"e{ev_counter}"
                    n0 = rational(n["onset"])
                    n1 = n0 + rational(n["duration_qn"])
                    f0 = _qn_to_frame(n0, tm_steps, source["sample_rate"], origin_frame)
                    f1 = _qn_to_frame(n1, tm_steps, source["sample_rate"], origin_frame)
                    if not (0 <= f0 < f1 <= source["frames"]):
                        raise PocketError(
                            f"Note {n['id']} frame span [{f0}, {f1}) falls outside parent AURAL [0, {source['frames']})",
                            code="invalid_arguments",
                        )
                    part_events.append(
                        {
                            "id": eid,
                            "voice": sv_id,
                            "midi_note": n["pitch"]["midi_note"],
                            "velocity": n["velocity"]["value"],
                            "start_frame": f0,
                            "end_frame": f1,
                        }
                    )
                    if "written_pitch" in n:
                        concert_wp = n["written_pitch"]
                    elif fallback_key is not None:
                        spelling_source = "key_derived_fallback"
                        concert_wp = midi_to_written_pitch(n["pitch"]["midi_note"], fallback_key)
                    else:
                        raise PocketError(
                            f"Note {n['id']} has no written_pitch; spell notes or supply options.fallback_spelling_key",
                            code="invalid_arguments",
                            hint="Run material_spell on the material or pass options.fallback_spelling_key.",
                        )
                    written_wp = transpose_written_pitch(concert_wp, -td, -tc) if (tc or td) else concert_wp
                    note_ev_map[n["id"]] = (eid, written_wp)

                # Walk timeline from 0 to domain_end inserting rests in gaps and splitting ties at measure boundaries
                ordered_groups = sorted(lane_by_onset.items(), key=lambda x: x[0])
                cursor = Fraction(0)

                def _emit_rest(r0: Fraction, r1: Fraction):
                    nonlocal not_counter
                    for m0, m1 in measure_bounds:
                        lo, hi = max(r0, m0), min(r1, m1)
                        if lo < hi:
                            not_counter += 1
                            part_notation.append(
                                {
                                    "id": f"n{not_counter}",
                                    "voice": sv_id,
                                    "start_qn": _pair(lo),
                                    "duration_qn": _pair(hi - lo),
                                    "event_id": None,
                                    "written_pitch": None,
                                }
                            )

                for onset, grp in ordered_groups:
                    dur = rational(grp[0]["duration_qn"])
                    end_n = onset + dur
                    if onset > cursor:
                        _emit_rest(cursor, onset)
                    # Find all measure slices intersecting [onset, end_n)
                    slices = [(max(onset, m0), min(end_n, m1)) for m0, m1 in measure_bounds if max(onset, m0) < min(end_n, m1)]
                    for s_idx, (lo, hi) in enumerate(slices):
                        tie = None
                        if len(slices) > 1:
                            tie = "start" if s_idx == 0 else "stop" if s_idx == len(slices) - 1 else "continue"
                        for n in grp:
                            eid, wp = note_ev_map[n["id"]]
                            not_counter += 1
                            item = {
                                "id": f"n{not_counter}",
                                "voice": sv_id,
                                "start_qn": _pair(lo),
                                "duration_qn": _pair(hi - lo),
                                "event_id": eid,
                                "written_pitch": wp,
                            }
                            if tie is not None:
                                item["tie"] = tie
                            part_notation.append(item)
                    cursor = end_n
                if cursor < domain_end:
                    _emit_rest(cursor, domain_end)

        score_parts.append(
            {
                "id": pid,
                "name": pm.get("name", pid),
                "midi_program": int(pm.get("midi_program", 0)),
                "transpose_chromatic": tc,
                "transpose_diatonic": td,
                "voices": voice_defs,
                "events": part_events,
                "notation": part_notation,
            }
        )

    score: dict = {
        "schema": SCORE_SCHEMA,
        "title": title,
        "producer": producer,
        "source": {
            "sha256": source["sha256"],
            "sample_rate": source["sample_rate"],
            "frames": source["frames"],
        },
        "coverage": "complete",
        "selection": "selected",
        "tempo": score_tempo,
        "measures": measures,
        "parts": score_parts,
        "provenance": {
            "parent_recording_id": parent_rec_id,
            "material": material,
            "time_map": time_map,
            "spelling_source": spelling_source,
        },
    }

    if opts.get("key_signatures"):
        score["key_signatures"] = opts["key_signatures"]

    if opts.get("harmony_progression") is not None:
        prog = load_harmony_progression(opts["harmony_progression"], store_root)
        score["provenance"]["harmony_progression"] = opts["harmony_progression"]
        harm_rows = []
        for sp in prog["spans"]:
            s0, s1 = rational(sp["start_qn"]), rational(sp["end_qn"])
            if s1 > domain_end:
                continue
            row = {
                "id": sp["span_id"],
                "start_qn": _pair(s0),
                "duration_qn": _pair(s1 - s0),
                "chord": sp["chord"],
                "part_id": None,
            }
            if sp.get("display_label") is not None:
                row["display_label"] = sp["display_label"]
            if sp.get("function_label") is not None:
                row["function_label"] = sp["function_label"]
            if sp.get("technique_tags"):
                row["technique_tags"] = list(sp["technique_tags"])
            harm_rows.append(row)
        if harm_rows:
            score["harmony"] = harm_rows

    if opts.get("rehearsals"):
        score["rehearsals"] = opts["rehearsals"]

    attached = attach_score_dict(path=parent_aural_path, score=score, output_path=output_path)
    validated = aural_validate(path=output_path)
    return {
        "schema": "pocket.material-to-aural-score/v1",
        "path": attached["path"],
        "recording_id": attached["recording_id"],
        "parent_recording_id": attached["parent_recording_id"],
        "source": attached["source"],
        "events": attached["events"],
        "harmony_indexed": attached["harmony_indexed"],
        "rehearsals_indexed": attached["rehearsals_indexed"],
        "spelling_source": spelling_source,
        "valid": validated["valid"],
    }
