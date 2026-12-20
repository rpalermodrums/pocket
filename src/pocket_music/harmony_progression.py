# SPDX-License-Identifier: AGPL-3.0-only
"""Immutable, rational-time harmonic progression artifacts (pocket.harmony-progression/v1).

Keeps harmonic intent separate from realized MIDI notes and acoustic renders,
with explicit attribution, locks, lineage, and piecewise-constant diffing.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from fractions import Fraction
from typing import Literal

from .artifact_store import (
    ArtifactHandle,
    _verify_handles,
    call_memo,
    canonical_bytes,
    digest,
    per_call_verification,
    put_record,
    read_record,
    receipt,
    run_request,
)
from .errors import PocketError
from .harmony_model import (
    chord_pitch_classes,
    format_chord_symbol,
    pitch_class,
    transpose_pitch_class_spelling,
    validate_attribution,
    validate_key_context,
    validate_structured_chord,
    validate_technique_tags,
)
from .material import identifier, qn, rational

SCHEMA = "pocket.harmony-progression/v1"
MAX_SPANS = 4096
MAX_KEY_REGIONS = 256
_ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,120}")


def _check_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise PocketError(f"{label} must be 1..120 identifier characters", code="invalid_arguments")
    return value


def _check_opt_text(value: object, label: str, maximum: int = 120) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise PocketError(f"{label} must be null or nonempty text within {maximum} characters", code="invalid_arguments")
    return value


def _check_handle(value: object, expected_schema: str, label: str) -> dict | None:
    if value is None:
        return None
    if (
        not isinstance(value, dict)
        or set(value.keys()) != {"schema", "artifact_uri", "sha256", "artifact_schema"}
        or value.get("schema") != "pocket.artifact-handle/v1"
        or value.get("artifact_schema") != expected_schema
        or not isinstance(value.get("sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", value["sha256"])
    ):
        raise PocketError(f"{label} requires a versioned {expected_schema} artifact handle or null", code="invalid_arguments")
    return copy.deepcopy(value)


def _validate_span_pair(pair: object, label: str, length: Fraction) -> tuple[Fraction, Fraction]:
    if not isinstance(pair, list) or len(pair) != 2:
        raise PocketError(f"{label} requires [start_qn, end_qn]", code="invalid_arguments")
    start = rational(pair[0], f"{label}[0]")
    end = rational(pair[1], f"{label}[1]")
    if not (0 <= start < end <= length):
        raise PocketError(f"{label} must satisfy 0 <= start_qn < end_qn <= length_qn", code="invalid_arguments")
    return start, end


def _normalize_key_region(row: object, length: Fraction) -> dict:
    if not isinstance(row, dict):
        raise PocketError("Key region must be an object", code="invalid_arguments")
    allowed = {"id", "span_qn", "key", "basis", "attribution"}
    if set(row.keys()) != allowed:
        raise PocketError(f"Key region requires exact fields {sorted(allowed)}", code="invalid_arguments")
    rid = _check_id(row["id"], "key_region.id")
    start, end = _validate_span_pair(row["span_qn"], f"key_region[{rid}].span_qn", length)
    key = validate_key_context(row["key"], label=f"key_region[{rid}].key")
    basis = row["basis"]
    if basis not in ("authored", "hypothesis"):
        raise PocketError("Key region basis must be 'authored' or 'hypothesis'", code="invalid_arguments")
    attribution = validate_attribution(row["attribution"], label=f"key_region[{rid}].attribution")
    return {
        "id": rid,
        "span_qn": [qn(start), qn(end)],
        "key": key,
        "basis": basis,
        "attribution": attribution,
    }


def _normalize_span(row: object, length: Fraction) -> dict:
    if not isinstance(row, dict):
        raise PocketError("Chord span must be an object", code="invalid_arguments")
    required = {"span_id", "start_qn", "end_qn", "chord", "basis", "attribution"}
    optional = {"display_label", "function_label", "technique_tags", "derived_from"}
    unknown = set(row.keys()) - required - optional
    missing = required - set(row.keys())
    if unknown or missing:
        raise PocketError(
            f"Chord span fields mismatch: missing {sorted(missing)}, unsupported {sorted(unknown)}",
            code="invalid_arguments",
        )
    span_id = _check_id(row["span_id"], "span_id")
    start = rational(row["start_qn"], f"span[{span_id}].start_qn")
    end = rational(row["end_qn"], f"span[{span_id}].end_qn")
    if not (0 <= start < end <= length):
        raise PocketError(f"span[{span_id}] must satisfy 0 <= start_qn < end_qn <= length_qn", code="invalid_arguments")
    chord = validate_structured_chord(row["chord"], label=f"span[{span_id}].chord")
    basis = row["basis"]
    if basis not in ("authored", "hypothesis"):
        raise PocketError("Chord span basis must be 'authored' or 'hypothesis'", code="invalid_arguments")
    attribution = validate_attribution(row["attribution"], label=f"span[{span_id}].attribution")
    display_label = _check_opt_text(row.get("display_label"), f"span[{span_id}].display_label", 64)
    function_label = _check_opt_text(row.get("function_label"), f"span[{span_id}].function_label", 64)
    technique_tags = validate_technique_tags(row.get("technique_tags", []), label=f"span[{span_id}].technique_tags")
    derived_from = row.get("derived_from", [])
    if not isinstance(derived_from, list) or len(derived_from) > 64 or any(not isinstance(x, str) or not x for x in derived_from):
        raise PocketError(f"span[{span_id}].derived_from must be a list of up to 64 span IDs", code="invalid_arguments")
    return {
        "span_id": span_id,
        "start_qn": qn(start),
        "end_qn": qn(end),
        "chord": chord,
        "display_label": display_label,
        "function_label": function_label,
        "technique_tags": technique_tags,
        "basis": basis,
        "derived_from": list(derived_from),
        "attribution": attribution,
    }


def progression_digest(record: dict) -> str:
    return digest({k: v for k, v in record.items() if k != "revision_sha256"})


def validate_harmony_progression(record: dict) -> dict:
    required = {
        "schema",
        "progression_id",
        "revision_sha256",
        "parent_progression",
        "label",
        "clock",
        "key_regions",
        "spans",
        "bindings",
        "coverage",
        "provenance",
    }
    if not isinstance(record, dict) or record.get("schema") != SCHEMA or set(record.keys()) != required:
        raise PocketError("Expected a complete pocket.harmony-progression/v1 record", code="evidence_mismatch")
    canonical_bytes(record)
    if record["revision_sha256"] != progression_digest(record):
        raise PocketError("Harmony progression revision_sha256 does not match its content", code="evidence_mismatch")
    _check_id(record["progression_id"], "progression_id")
    if record["parent_progression"] is not None:
        _check_handle(record["parent_progression"], SCHEMA, "parent_progression")
    if not isinstance(record["label"], str) or not record["label"].strip() or len(record["label"]) > 256:
        raise PocketError("Harmony progression label must be nonempty text within 256 chars", code="evidence_mismatch")

    clock = record["clock"]
    if not isinstance(clock, dict) or set(clock.keys()) != {"space", "length_qn", "time_map_ref", "pickup_qn"}:
        raise PocketError("Invalid harmony progression clock fields", code="evidence_mismatch")
    if clock["space"] != "arrangement_qn":
        raise PocketError("Harmony progression clock.space must be 'arrangement_qn'", code="evidence_mismatch")
    length = rational(clock["length_qn"], "clock.length_qn")
    if length <= 0:
        raise PocketError("clock.length_qn must be positive", code="evidence_mismatch")
    pickup = rational(clock["pickup_qn"], "clock.pickup_qn")
    if not (0 <= pickup < length):
        raise PocketError("clock.pickup_qn must satisfy 0 <= pickup_qn < length_qn", code="evidence_mismatch")
    _check_handle(clock["time_map_ref"], "pocket.time-map/v1", "clock.time_map_ref")

    key_regions = record["key_regions"]
    if not isinstance(key_regions, list) or len(key_regions) > MAX_KEY_REGIONS:
        raise PocketError(f"key_regions must contain 0..{MAX_KEY_REGIONS} entries", code="evidence_mismatch")
    seen_kr: set[str] = set()
    prev_kr_end = Fraction(0)
    for kr in key_regions:
        norm_kr = _normalize_key_region(kr, length)
        if norm_kr["id"] in seen_kr:
            raise PocketError(f"Duplicate key_region id {norm_kr['id']}", code="evidence_mismatch")
        seen_kr.add(norm_kr["id"])
        kr_start, kr_end = rational(norm_kr["span_qn"][0]), rational(norm_kr["span_qn"][1])
        if kr_start < prev_kr_end:
            raise PocketError("key_regions must be ordered and non-overlapping", code="evidence_mismatch")
        prev_kr_end = kr_end

    spans = record["spans"]
    if not isinstance(spans, list) or not (1 <= len(spans) <= MAX_SPANS):
        raise PocketError(f"spans must contain 1..{MAX_SPANS} entries", code="evidence_mismatch")
    seen_spans: set[str] = set()
    prev_end = Fraction(0)
    total_covered = Fraction(0)
    bases: set[str] = set()
    for sp in spans:
        norm_sp = _normalize_span(sp, length)
        if norm_sp["span_id"] in seen_spans:
            raise PocketError(f"Duplicate span_id {norm_sp['span_id']}", code="evidence_mismatch")
        seen_spans.add(norm_sp["span_id"])
        s0, s1 = rational(norm_sp["start_qn"]), rational(norm_sp["end_qn"])
        if s0 < prev_end:
            raise PocketError("Chord spans must be strictly ordered and non-overlapping", code="evidence_mismatch")
        prev_end = s1
        total_covered += s1 - s0
        bases.add(norm_sp["basis"])

    bindings = record["bindings"]
    if not isinstance(bindings, dict) or set(bindings.keys()) != {"material_ref", "structure_ref", "source_aural"}:
        raise PocketError("Invalid harmony progression bindings", code="evidence_mismatch")
    _check_handle(bindings["material_ref"], "pocket.material/v1", "bindings.material_ref")
    _check_handle(bindings["structure_ref"], "pocket.material-structure/v1", "bindings.structure_ref")
    if bindings["source_aural"] is not None and not isinstance(bindings["source_aural"], dict):
        raise PocketError("bindings.source_aural must be an object or null", code="evidence_mismatch")

    cov = record["coverage"]
    if not isinstance(cov, dict):
        raise PocketError("coverage must be an object", code="evidence_mismatch")
    gaps_allowed = cov.get("gaps_allowed")
    if not isinstance(gaps_allowed, bool):
        raise PocketError("coverage.gaps_allowed must be boolean", code="evidence_mismatch")
    if not gaps_allowed and total_covered != length:
        raise PocketError(
            "Chord spans must tile [0, length_qn) completely when gaps_allowed is false",
            code="invalid_arguments",
            hint="Cover the full [0, length_qn) range with chords or explicit no_chord spans, or set gaps_allowed=true.",
        )
    if sorted(bases) != cov.get("basis_set") or qn(total_covered) != cov.get("span_coverage_qn"):
        raise PocketError("Harmony progression coverage does not match spans", code="evidence_mismatch")
    return copy.deepcopy(record)


@call_memo("harmony_progression")
def load_harmony_progression(progression: ArtifactHandle | dict, store_root: str) -> dict:
    if not isinstance(progression, dict):
        raise PocketError("Progression must be an artifact handle or complete record", code="invalid_arguments")
    record = (
        read_record(progression, store_root, SCHEMA)
        if progression.get("schema") == "pocket.artifact-handle/v1"
        else progression
    )
    _verify_handles(record, store_root)
    return validate_harmony_progression(record)


def _finalize_progression(record: dict) -> dict:
    result = copy.deepcopy(record)
    result["revision_sha256"] = progression_digest(result)
    return validate_harmony_progression(result)


@per_call_verification
def harmony_progression_create(store_root: str, request_id: str, definition: dict) -> dict:
    """Create an immutable pocket.harmony-progression/v1 artifact on an arrangement_qn clock."""
    if not isinstance(definition, dict):
        raise PocketError("definition must be an object", code="invalid_arguments")

    def work():
        allowed = {"label", "clock", "key_regions", "spans", "gaps_allowed", "bindings"}
        unknown = set(definition.keys()) - allowed
        if unknown or "label" not in definition or "clock" not in definition or "spans" not in definition:
            raise PocketError(
                f"definition requires label, clock, spans (unsupported: {sorted(unknown)})",
                code="invalid_arguments",
            )
        label = definition["label"]
        if not isinstance(label, str) or not label.strip() or len(label) > 256:
            raise PocketError("definition.label must be nonempty text within 256 chars", code="invalid_arguments")

        raw_clock = definition["clock"]
        if not isinstance(raw_clock, dict):
            raise PocketError("definition.clock must be an object", code="invalid_arguments")
        clock_unknown = set(raw_clock.keys()) - {"space", "length_qn", "time_map_ref", "pickup_qn"}
        if clock_unknown or "length_qn" not in raw_clock:
            raise PocketError("definition.clock requires length_qn", code="invalid_arguments")
        space = raw_clock.get("space", "arrangement_qn")
        if space != "arrangement_qn":
            raise PocketError("Harmony progression clock.space must be 'arrangement_qn'", code="invalid_arguments")
        length = rational(raw_clock["length_qn"], "clock.length_qn")
        if length <= 0:
            raise PocketError("clock.length_qn must be positive", code="invalid_arguments")
        pickup = rational(raw_clock.get("pickup_qn", 0), "clock.pickup_qn")
        if not (0 <= pickup < length):
            raise PocketError("clock.pickup_qn must satisfy 0 <= pickup_qn < length_qn", code="invalid_arguments")
        time_map_ref = _check_handle(raw_clock.get("time_map_ref"), "pocket.time-map/v1", "clock.time_map_ref")
        if time_map_ref is not None:
            read_record(time_map_ref, store_root, "pocket.time-map/v1")

        gaps_allowed = definition.get("gaps_allowed", False)
        if not isinstance(gaps_allowed, bool):
            raise PocketError("gaps_allowed must be boolean", code="invalid_arguments")

        raw_kr = definition.get("key_regions", [])
        if not isinstance(raw_kr, list) or len(raw_kr) > MAX_KEY_REGIONS:
            raise PocketError(f"key_regions must contain 0..{MAX_KEY_REGIONS} entries", code="invalid_arguments")
        key_regions = [_normalize_key_region(kr, length) for kr in raw_kr]

        raw_spans = definition["spans"]
        if not isinstance(raw_spans, list) or not (1 <= len(raw_spans) <= MAX_SPANS):
            raise PocketError(f"spans must contain 1..{MAX_SPANS} entries", code="invalid_arguments")
        spans = [_normalize_span(sp, length) for sp in raw_spans]
        total_covered = sum((rational(sp["end_qn"]) - rational(sp["start_qn"]) for sp in spans), Fraction(0))
        bases = sorted({sp["basis"] for sp in spans})

        raw_bindings = definition.get("bindings", {})
        if not isinstance(raw_bindings, dict) or set(raw_bindings.keys()) - {"material_ref", "structure_ref", "source_aural"}:
            raise PocketError("Invalid bindings fields", code="invalid_arguments")
        mat_ref = _check_handle(raw_bindings.get("material_ref"), "pocket.material/v1", "bindings.material_ref")
        if mat_ref is not None:
            read_record(mat_ref, store_root, "pocket.material/v1")
        struct_ref = _check_handle(raw_bindings.get("structure_ref"), "pocket.material-structure/v1", "bindings.structure_ref")
        if struct_ref is not None:
            read_record(struct_ref, store_root, "pocket.material-structure/v1")
        source_aural = raw_bindings.get("source_aural")
        if source_aural is not None and not isinstance(source_aural, dict):
            raise PocketError("bindings.source_aural must be an object or null", code="invalid_arguments")

        record = _finalize_progression(
            {
                "schema": SCHEMA,
                "progression_id": identifier("harm", {"request_id": request_id, "label": label}),
                "revision_sha256": "",
                "parent_progression": None,
                "label": label,
                "clock": {
                    "space": "arrangement_qn",
                    "length_qn": qn(length),
                    "time_map_ref": time_map_ref,
                    "pickup_qn": qn(pickup),
                },
                "key_regions": key_regions,
                "spans": spans,
                "bindings": {
                    "material_ref": mat_ref,
                    "structure_ref": struct_ref,
                    "source_aural": copy.deepcopy(source_aural),
                },
                "coverage": {
                    "basis_set": bases,
                    "span_coverage_qn": qn(total_covered),
                    "gaps_allowed": gaps_allowed,
                    "complete": total_covered == length,
                    "listening": "not_performed",
                },
                "provenance": {
                    "provider": "harmony-progression-v1",
                    "request_id": request_id,
                },
            }
        )
        handle = put_record(record, store_root)
        return receipt(
            artifacts={"progression": handle},
            coverage=record["coverage"],
            progression_id=record["progression_id"],
            revision_sha256=record["revision_sha256"],
            span_count=len(record["spans"]),
            key_region_count=len(record["key_regions"]),
        )

    return run_request(store_root, request_id, "harmony_progression_create", {"definition": definition}, work)


def _check_locks(locks: dict | None, span_start: Fraction, span_end: Fraction, overlapped_ids: set[str], length: Fraction):
    if not locks:
        return
    if not isinstance(locks, dict) or set(locks.keys()) - {"locked_span_ids", "locked_ranges_qn"}:
        raise PocketError("locks supports only locked_span_ids and locked_ranges_qn", code="invalid_arguments")
    locked_ids = locks.get("locked_span_ids", [])
    if not isinstance(locked_ids, list) or any(not isinstance(x, str) for x in locked_ids):
        raise PocketError("locked_span_ids must be a list of strings", code="invalid_arguments")
    hit_ids = sorted(overlapped_ids & set(locked_ids))
    if hit_ids:
        raise PocketError(
            f"Operation overlaps locked span IDs: {hit_ids}",
            code="locked_field",
            hint="Adjust the edit range or unlock the protected span IDs explicitly.",
        )
    locked_ranges = locks.get("locked_ranges_qn", [])
    if not isinstance(locked_ranges, list):
        raise PocketError("locked_ranges_qn must be a list of [start_qn, end_qn] ranges", code="invalid_arguments")
    for idx, pair in enumerate(locked_ranges):
        r0, r1 = _validate_span_pair(pair, f"locks.locked_ranges_qn[{idx}]", length)
        if max(span_start, r0) < min(span_end, r1):
            raise PocketError(
                f"Operation [{span_start}, {span_end}) overlaps locked range [{r0}, {r1})",
                code="locked_field",
                hint="Keep edits outside declared locked_ranges_qn.",
            )


def _transpose_chord(chord: dict, diatonic_steps: int, chromatic_semitones: int) -> dict:
    if chord["kind"] == "no_chord":
        return {"kind": "no_chord", "symbol": "N.C."}
    out = copy.deepcopy(chord)
    out.pop("symbol", None)
    out["root"] = transpose_pitch_class_spelling(chord["root"], diatonic_steps, chromatic_semitones)
    if chord.get("bass") is not None:
        out["bass"] = transpose_pitch_class_spelling(chord["bass"], diatonic_steps, chromatic_semitones)
    if chord.get("upper_structure") is not None:
        out["upper_structure"] = {
            "root": transpose_pitch_class_spelling(
                chord["upper_structure"]["root"], diatonic_steps, chromatic_semitones
            ),
            "quality": chord["upper_structure"]["quality"],
        }
    return validate_structured_chord(out)


@per_call_verification
def harmony_progression_edit(
    store_root: str,
    request_id: str,
    progression: ArtifactHandle,
    operations: list[dict],
    attribution: dict,
    locks: dict | None = None,
    label: str | None = None,
) -> dict:
    """Publish a child pocket.harmony-progression/v1 with explicit operations, locks, and parent lineage."""
    parent_handle = _check_handle(progression, SCHEMA, "progression")
    if parent_handle is None:
        raise PocketError("progression handle is required", code="invalid_arguments")
    if not isinstance(operations, list) or not (1 <= len(operations) <= 64):
        raise PocketError("operations must contain 1..64 edit operations", code="invalid_arguments")
    attr = validate_attribution(attribution)

    def work():
        parent = load_harmony_progression(parent_handle, store_root)
        child = copy.deepcopy(parent)
        length = rational(child["clock"]["length_qn"])
        reports: list[dict] = []

        for op_idx, op in enumerate(operations):
            if not isinstance(op, dict) or "op" not in op:
                raise PocketError(f"operations[{op_idx}] must be an object with 'op'", code="invalid_arguments")
            kind = op["op"]
            if kind == "replace_span":
                unknown = set(op.keys()) - {"op", "span_qn", "spans", "split_boundary_spans"}
                if unknown or "span_qn" not in op or "spans" not in op:
                    raise PocketError("replace_span requires span_qn and spans", code="invalid_arguments")
                s0, s1 = _validate_span_pair(op["span_qn"], "replace_span.span_qn", length)
                split_boundaries = op.get("split_boundary_spans", False)
                if not isinstance(split_boundaries, bool):
                    raise PocketError("split_boundary_spans must be boolean", code="invalid_arguments")
                new_raw = op["spans"]
                if not isinstance(new_raw, list) or not (1 <= len(new_raw) <= 64):
                    raise PocketError("replace_span.spans must contain 1..64 spans", code="invalid_arguments")

                overlapped = []
                kept = []
                for existing in child["spans"]:
                    e0, e1 = rational(existing["start_qn"]), rational(existing["end_qn"])
                    if max(e0, s0) < min(e1, s1):
                        overlapped.append(existing)
                        if e0 < s0:
                            if not split_boundaries:
                                raise PocketError(
                                    f"replace_span cuts across existing span {existing['span_id']}; set split_boundary_spans=true",
                                    code="invalid_arguments",
                                    hint="Align span_qn to existing span boundaries or set split_boundary_spans=true.",
                                )
                            left = copy.deepcopy(existing)
                            left["span_id"] = f"{existing['span_id']}.L"
                            left["end_qn"] = qn(s0)
                            left["derived_from"] = [existing["span_id"]]
                            kept.append(left)
                        if e1 > s1:
                            if not split_boundaries:
                                raise PocketError(
                                    f"replace_span cuts across existing span {existing['span_id']}; set split_boundary_spans=true",
                                    code="invalid_arguments",
                                    hint="Align span_qn to existing span boundaries or set split_boundary_spans=true.",
                                )
                            right = copy.deepcopy(existing)
                            right["span_id"] = f"{existing['span_id']}.R"
                            right["start_qn"] = qn(s1)
                            right["derived_from"] = [existing["span_id"]]
                            kept.append(right)
                    else:
                        kept.append(existing)

                overlapped_ids = [sp["span_id"] for sp in overlapped]
                _check_locks(locks, s0, s1, set(overlapped_ids), length)

                inserted = []
                prev_new_end = s0
                for raw_sp in new_raw:
                    norm = _normalize_span(raw_sp, length)
                    n0, n1 = rational(norm["start_qn"]), rational(norm["end_qn"])
                    if not (s0 <= n0 < n1 <= s1) or n0 < prev_new_end:
                        raise PocketError(
                            "Replacement spans must be ordered, non-overlapping, and inside replace_span.span_qn",
                            code="invalid_arguments",
                        )
                    if not norm["derived_from"] and overlapped_ids:
                        norm["derived_from"] = list(overlapped_ids)
                    prev_new_end = n1
                    inserted.append(norm)

                combined = sorted(kept + inserted, key=lambda sp: (rational(sp["start_qn"]), rational(sp["end_qn"])))
                child["spans"] = combined
                reports.append(
                    {
                        "op": "replace_span",
                        "span_qn": [qn(s0), qn(s1)],
                        "replaced_span_ids": overlapped_ids,
                        "inserted_span_ids": [sp["span_id"] for sp in inserted],
                    }
                )
            elif kind == "transpose_all":
                unknown = set(op.keys()) - {"op", "diatonic_steps", "chromatic_semitones"}
                if unknown or "diatonic_steps" not in op or "chromatic_semitones" not in op:
                    raise PocketError("transpose_all requires diatonic_steps and chromatic_semitones", code="invalid_arguments")
                d_steps = op["diatonic_steps"]
                c_semi = op["chromatic_semitones"]
                if isinstance(d_steps, bool) or not isinstance(d_steps, int) or isinstance(c_semi, bool) or not isinstance(c_semi, int):
                    raise PocketError("diatonic_steps and chromatic_semitones must be integers", code="invalid_arguments")
                _check_locks(locks, Fraction(0), length, {sp["span_id"] for sp in child["spans"]}, length)
                for sp in child["spans"]:
                    sp["chord"] = _transpose_chord(sp["chord"], d_steps, c_semi)
                    sp["display_label"] = None
                for kr in child["key_regions"]:
                    kr["key"] = {
                        "tonic": transpose_pitch_class_spelling(kr["key"]["tonic"], d_steps, c_semi),
                        "mode": kr["key"]["mode"],
                    }
                reports.append({"op": "transpose_all", "diatonic_steps": d_steps, "chromatic_semitones": c_semi})
            elif kind == "set_key_region":
                unknown = set(op.keys()) - {"op", "key_region"}
                if unknown or "key_region" not in op:
                    raise PocketError("set_key_region requires key_region", code="invalid_arguments")
                new_kr = _normalize_key_region(op["key_region"], length)
                n0, n1 = rational(new_kr["span_qn"][0]), rational(new_kr["span_qn"][1])
                kept_kr = [
                    kr
                    for kr in child["key_regions"]
                    if not (max(rational(kr["span_qn"][0]), n0) < min(rational(kr["span_qn"][1]), n1))
                ]
                kept_kr.append(new_kr)
                child["key_regions"] = sorted(kept_kr, key=lambda kr: rational(kr["span_qn"][0]))
                reports.append({"op": "set_key_region", "key_region_id": new_kr["id"]})
            else:
                raise PocketError(f"Unsupported harmony progression edit op {kind!r}", code="invalid_arguments")

        total_covered = sum((rational(sp["end_qn"]) - rational(sp["start_qn"]) for sp in child["spans"]), Fraction(0))
        child["parent_progression"] = parent_handle
        if label is not None:
            if not isinstance(label, str) or not label.strip() or len(label) > 256:
                raise PocketError("label must be nonempty text within 256 chars", code="invalid_arguments")
            child["label"] = label
        child["coverage"] = {
            "basis_set": sorted({sp["basis"] for sp in child["spans"]}),
            "span_coverage_qn": qn(total_covered),
            "gaps_allowed": child["coverage"]["gaps_allowed"],
            "complete": total_covered == length,
            "listening": "not_performed",
        }
        child["provenance"] = {
            "provider": "harmony-progression-v1",
            "request_id": request_id,
            "edit_attribution": attr,
            "operation_reports": reports,
        }
        finalized = _finalize_progression(child)
        handle = put_record(finalized, store_root)
        return receipt(
            artifacts={"progression": handle},
            coverage=finalized["coverage"],
            progression_id=finalized["progression_id"],
            parent_revision_sha256=parent["revision_sha256"],
            revision_sha256=finalized["revision_sha256"],
            operation_reports=reports,
        )

    return run_request(
        store_root,
        request_id,
        "harmony_progression_edit",
        {"progression": parent_handle, "operations": operations, "attribution": attr, "locks": locks, "label": label},
        work,
    )


def _page_items(items: list[dict], scope_seed: object, limit: int, cursor: str | None, max_bytes: int) -> tuple[list[dict], str | None]:
    if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= 256):
        raise PocketError("limit must be an integer in [1, 256]", code="invalid_arguments")
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not (4096 <= max_bytes <= 65536):
        raise PocketError("max_bytes must be an integer in [4096, 65536]", code="invalid_arguments")
    scope = hashlib.sha256(canonical_bytes(scope_seed)).hexdigest()[:24]
    offset = 0
    if cursor is not None:
        if not isinstance(cursor, str) or not re.fullmatch(r"[a-f0-9]{24}:[0-9]+", cursor):
            raise PocketError("Invalid pagination cursor", code="invalid_arguments")
        c_scope, c_off = cursor.split(":")
        if c_scope != scope:
            raise PocketError("Cursor does not match this revision or query parameters", code="stale_revision")
        offset = int(c_off)
        if offset > len(items):
            raise PocketError("Cursor offset out of range", code="invalid_arguments")
    page: list[dict] = []
    size = 0
    idx = offset
    while idx < len(items) and len(page) < limit:
        item_size = len(canonical_bytes(items[idx]))
        if page and size + item_size > max_bytes - 1024:
            break
        page.append(items[idx])
        size += item_size
        idx += 1
    next_cursor = f"{scope}:{idx}" if idx < len(items) else None
    return page, next_cursor


@per_call_verification
def harmony_progression_query(
    store_root: str,
    progression: ArtifactHandle | dict,
    section: Literal["summary", "spans", "key_regions"] = "summary",
    span_qn: list | None = None,
    limit: int = 64,
    cursor: str | None = None,
    max_bytes: int = 16384,
) -> dict:
    """Query bounded summary, chord spans, or key regions of a pocket.harmony-progression/v1 revision."""
    if section not in ("summary", "spans", "key_regions"):
        raise PocketError("section must be 'summary', 'spans', or 'key_regions'", code="invalid_arguments")
    record = load_harmony_progression(progression, store_root)
    length = rational(record["clock"]["length_qn"])
    filt = _validate_span_pair(span_qn, "span_qn", length) if span_qn is not None else None

    if section == "summary":
        return receipt(
            coverage=record["coverage"],
            progression_id=record["progression_id"],
            revision_sha256=record["revision_sha256"],
            parent_progression=record["parent_progression"],
            label=record["label"],
            clock=record["clock"],
            bindings=record["bindings"],
            span_count=len(record["spans"]),
            key_region_count=len(record["key_regions"]),
        )

    if section == "spans":
        rows = record["spans"]
        if filt is not None:
            f0, f1 = filt
            rows = [sp for sp in rows if max(rational(sp["start_qn"]), f0) < min(rational(sp["end_qn"]), f1)]
    else:
        rows = record["key_regions"]
        if filt is not None:
            f0, f1 = filt
            rows = [kr for kr in rows if max(rational(kr["span_qn"][0]), f0) < min(rational(kr["span_qn"][1]), f1)]

    page, next_cursor = _page_items(rows, [record["revision_sha256"], section, span_qn], limit, cursor, max_bytes)
    return receipt(
        coverage=record["coverage"],
        progression_id=record["progression_id"],
        revision_sha256=record["revision_sha256"],
        section=section,
        total_items=len(rows),
        items=page,
        next_cursor=next_cursor,
    )


def _chord_at(spans: list[dict], t0: Fraction, t1: Fraction) -> dict | None:
    for sp in spans:
        if rational(sp["start_qn"]) <= t0 and t1 <= rational(sp["end_qn"]):
            return sp
    return None


def _classify_change(
    base_sp: dict | None,
    cand_sp: dict | None,
    base_spans: list[dict],
    cand_spans: list[dict],
    t0: Fraction,
    t1: Fraction,
) -> tuple[str, int | None]:
    if base_sp is None and cand_sp is None:
        return "identical", None
    if base_sp is None or base_sp["chord"]["kind"] == "no_chord":
        if cand_sp is None or cand_sp["chord"]["kind"] == "no_chord":
            return "identical", None
        return "nc_to_chord", None
    if cand_sp is None or cand_sp["chord"]["kind"] == "no_chord":
        return "chord_to_nc", None
    bc, cc = base_sp["chord"], cand_sp["chord"]
    b_root = pitch_class(bc["root"])
    c_root = pitch_class(cc["root"])
    root_delta = (c_root - b_root) % 12
    if bc == cc:
        # Check harmonic rhythm split/merge if chord symbol matches but span boundaries changed
        b0, b1 = rational(base_sp["start_qn"]), rational(base_sp["end_qn"])
        c0, c1 = rational(cand_sp["start_qn"]), rational(cand_sp["end_qn"])
        if (b0, b1) == (c0, c1):
            return "identical", 0
        if (c1 - c0) < (b1 - b0):
            return "harmonic_rhythm_split", 0
        return "harmonic_rhythm_merge", 0
    # Check if this interval is part of a split (multiple candidate chords inside one baseline span)
    b0, b1 = rational(base_sp["start_qn"]), rational(base_sp["end_qn"])
    c0, c1 = rational(cand_sp["start_qn"]), rational(cand_sp["end_qn"])
    cand_inside_base = [
        sp for sp in cand_spans if max(rational(sp["start_qn"]), b0) < min(rational(sp["end_qn"]), b1)
    ]
    base_inside_cand = [
        sp for sp in base_spans if max(rational(sp["start_qn"]), c0) < min(rational(sp["end_qn"]), c1)
    ]
    if b_root == c_root and bc["quality"] == cc["quality"] and bc["extensions"] == cc["extensions"] and bc["alterations"] == cc["alterations"] and bc["omissions"] == cc["omissions"]:
        return "bass_only_change", 0
    if len(cand_inside_base) > 1 and len(base_inside_cand) == 1:
        return "harmonic_rhythm_split", root_delta
    if len(base_inside_cand) > 1 and len(cand_inside_base) == 1:
        return "harmonic_rhythm_merge", root_delta
    if b_root == c_root:
        return "quality_or_extension_change", 0
    return "root_change", root_delta


@per_call_verification
def harmony_progression_diff(
    store_root: str,
    baseline: ArtifactHandle | dict,
    candidate: ArtifactHandle | dict,
    span_qn: list | None = None,
    limit: int = 64,
    cursor: str | None = None,
    max_bytes: int = 16384,
) -> dict:
    """Compare two pocket.harmony-progression/v1 revisions on matching clocks, returning piecewise-constant diffs."""
    base = load_harmony_progression(baseline, store_root)
    cand = load_harmony_progression(candidate, store_root)
    b_len = rational(base["clock"]["length_qn"])
    c_len = rational(cand["clock"]["length_qn"])
    if span_qn is not None:
        s0, s1 = _validate_span_pair(span_qn, "span_qn", min(b_len, c_len))
    else:
        if b_len != c_len:
            raise PocketError(
                "Progressions have different clock lengths; supply explicit span_qn intersection",
                code="invalid_arguments",
                hint="Pass span_qn=[start_qn, end_qn] within the common length of both progressions.",
            )
        s0, s1 = Fraction(0), b_len

    points = {s0, s1}
    for sp in base["spans"] + cand["spans"]:
        p0, p1 = rational(sp["start_qn"]), rational(sp["end_qn"])
        if s0 < p0 < s1:
            points.add(p0)
        if s0 < p1 < s1:
            points.add(p1)
    ordered = sorted(points)

    intervals: list[dict] = []
    changed_count = 0
    for t0, t1 in zip(ordered, ordered[1:]):
        b_sp = _chord_at(base["spans"], t0, t1)
        c_sp = _chord_at(cand["spans"], t0, t1)
        change_kind, root_delta = _classify_change(b_sp, c_sp, base["spans"], cand["spans"], t0, t1)
        b_pcs = set(chord_pitch_classes(b_sp["chord"])["all_pcs"]) if b_sp is not None else set()
        c_pcs = set(chord_pitch_classes(c_sp["chord"])["all_pcs"]) if c_sp is not None else set()
        if change_kind != "identical":
            changed_count += 1
        intervals.append(
            {
                "span_qn": [qn(t0), qn(t1)],
                "change_kind": change_kind,
                "baseline_span_id": b_sp["span_id"] if b_sp else None,
                "candidate_span_id": c_sp["span_id"] if c_sp else None,
                "baseline_symbol": format_chord_symbol(b_sp["chord"]) if b_sp else None,
                "candidate_symbol": format_chord_symbol(c_sp["chord"]) if c_sp else None,
                "root_motion_semitones": root_delta,
                "shared_pitch_classes": sorted(b_pcs & c_pcs),
                "added_pitch_classes": sorted(c_pcs - b_pcs),
                "removed_pitch_classes": sorted(b_pcs - c_pcs),
                "candidate_technique_tags": c_sp["technique_tags"] if c_sp else [],
            }
        )

    page, next_cursor = _page_items(
        intervals,
        [base["revision_sha256"], cand["revision_sha256"], span_qn],
        limit,
        cursor,
        max_bytes,
    )
    return receipt(
        coverage={"basis": "symbolic", "listening": "not_performed"},
        baseline_revision_sha256=base["revision_sha256"],
        candidate_revision_sha256=cand["revision_sha256"],
        compared_span_qn=[qn(s0), qn(s1)],
        total_intervals=len(intervals),
        changed_intervals=changed_count,
        items=page,
        next_cursor=next_cursor,
    )
