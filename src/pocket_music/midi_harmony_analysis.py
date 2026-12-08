# SPDX-License-Identifier: AGPL-3.0-only
"""Read-only symbolic vertical voicing, melody-harmony, and polyphonic voice-leading measurements."""
from __future__ import annotations

from collections import Counter
from fractions import Fraction
from itertools import pairwise

import numpy as np
from scipy.optimize import linear_sum_assignment

from .errors import PocketError
from .harmony_model import chord_pitch_classes, format_chord_symbol, interval_label
from .harmony_progression import load_harmony_progression
from .material import qn, rational

JAZZ_PIANO_LIL_PROFILE = "jazz-piano-lil-reference/v1"
JAZZ_PIANO_LIL_LIMITS: dict[str, int] = {
    "1": 52,
    "2": 50,
    "3": 48,
    "4": 46,
    "5": 46,
    "6": 45,
    "7": 36,
    "8": 40,
    "9": 38,
    "10": 38,
    "11": 36,
}
_LIL_CAVEAT = "Threshold table reflects jazz piano reference register; strings, brass, and bass+cello duets differ."


def _span(note: dict) -> tuple[Fraction, Fraction]:
    start = rational(note["onset"])
    return start, start + rational(note["duration_qn"])


def _validate_options(options: dict | None, requested: set[str], store_root: str) -> dict:
    if options is None:
        options = {}
    if not isinstance(options, dict):
        raise PocketError("options must be an object", code="invalid_arguments")
    allowed = {
        "melody_role",
        "harmony_roles",
        "include_muted",
        "low_interval_profile",
        "low_interval_limits",
        "progression",
        "origin_arrangement_qn",
        "max_slices",
    }
    unknown = set(options.keys()) - allowed
    if unknown:
        raise PocketError(f"Unsupported midi_analyze options: {sorted(unknown)}", code="invalid_arguments")

    melody_role = options.get("melody_role")
    if melody_role is not None and (not isinstance(melody_role, str) or not melody_role.strip()):
        raise PocketError("options.melody_role must be nonempty text or null", code="invalid_arguments")
    if "melody_harmony_relation" in requested and melody_role is None:
        raise PocketError(
            "melody_harmony_relation requires options.melody_role",
            code="invalid_arguments",
            hint="Supply options.melody_role when requesting melody_harmony_relation.",
        )

    harmony_roles = options.get("harmony_roles")
    if harmony_roles is not None:
        if not isinstance(harmony_roles, list) or not harmony_roles or any(not isinstance(r, str) or not r for r in harmony_roles):
            raise PocketError("options.harmony_roles must be a nonempty list of role names or null", code="invalid_arguments")

    include_muted = options.get("include_muted", False)
    if not isinstance(include_muted, bool):
        raise PocketError("options.include_muted must be boolean", code="invalid_arguments")

    lil_profile = options.get("low_interval_profile", JAZZ_PIANO_LIL_PROFILE)
    if lil_profile not in (JAZZ_PIANO_LIL_PROFILE, "custom", "none"):
        raise PocketError("options.low_interval_profile must be jazz-piano-lil-reference/v1, custom, or none", code="invalid_arguments")
    raw_limits = options.get("low_interval_limits")
    if lil_profile == JAZZ_PIANO_LIL_PROFILE:
        if raw_limits is not None:
            raise PocketError("Set low_interval_profile='custom' to supply custom low_interval_limits", code="invalid_arguments")
        limits = dict(JAZZ_PIANO_LIL_LIMITS)
    elif lil_profile == "custom":
        if not isinstance(raw_limits, dict) or not raw_limits:
            raise PocketError("low_interval_profile='custom' requires low_interval_limits dict", code="invalid_arguments")
        limits = {}
        for k, v in raw_limits.items():
            if not isinstance(k, str) or k not in JAZZ_PIANO_LIL_LIMITS:
                raise PocketError("low_interval_limits keys must be interval strings '1'..'11'", code="invalid_arguments")
            if isinstance(v, bool) or not isinstance(v, int) or not (0 <= v <= 127):
                raise PocketError("low_interval_limits values must be MIDI integers 0..127", code="invalid_arguments")
            limits[k] = v
    else:
        limits = {}

    prog_record = None
    if options.get("progression") is not None:
        prog_record = load_harmony_progression(options["progression"], store_root)

    origin_arr = None
    if options.get("origin_arrangement_qn") is not None:
        origin_arr = rational(options["origin_arrangement_qn"], "options.origin_arrangement_qn")

    max_slices = options.get("max_slices", 64)
    if isinstance(max_slices, bool) or not isinstance(max_slices, int) or not (1 <= max_slices <= 256):
        raise PocketError("options.max_slices must be an integer in [1, 256]", code="invalid_arguments")

    return {
        "melody_role": melody_role,
        "harmony_roles": set(harmony_roles) if harmony_roles is not None else None,
        "include_muted": include_muted,
        "low_interval_profile": lil_profile,
        "low_interval_limits": limits,
        "progression": prog_record,
        "origin_arrangement_qn": origin_arr,
        "max_slices": max_slices,
    }


def _clip_arrangement_offset(clip: dict, origin_arrangement_qn: Fraction | None) -> Fraction:
    origin = clip["origin"]
    if origin.get("space") == "arrangement_qn":
        return rational(origin, "clip origin")
    if origin_arrangement_qn is None:
        raise PocketError(
            f"Clip {clip['id']} uses phrase_qn; supply options.origin_arrangement_qn to align with progression",
            code="invalid_arguments",
            hint="Supply options.origin_arrangement_qn for phrase_qn clips when cross-referencing progression.",
        )
    return origin_arrangement_qn


def _sweep_slices(notes: list[dict]) -> list[tuple[Fraction, Fraction, list[dict]]]:
    """Partition notes into exact half-open [t0, t1) sounding slices where active notes are constant."""
    if not notes:
        return []
    spans = [(note, *_span(note)) for note in notes]
    points = sorted({t for _, s, e in spans for t in (s, e)})
    slices: list[tuple[Fraction, Fraction, list[dict]]] = []
    for t0, t1 in pairwise(points):
        active = [note for note, s, e in spans if s <= t0 and t1 <= e]
        if active:
            active.sort(key=lambda n: (n["pitch"]["midi_note"], n["id"]))
            slices.append((t0, t1, active))
    return slices


def _chord_for_interval(prog_record: dict, a0: Fraction, a1: Fraction) -> dict | None:
    for sp in prog_record["spans"]:
        s0, s1 = rational(sp["start_qn"]), rational(sp["end_qn"])
        if s0 <= a0 and a1 <= s1:
            return sp
    # If slice straddles a chord boundary, return the chord active at a0 if any.
    for sp in prog_record["spans"]:
        s0, s1 = rational(sp["start_qn"]), rational(sp["end_qn"])
        if s0 <= a0 < s1:
            return sp
    return None


def _is_standard_12tet(notes: list[dict]) -> bool:
    return all(
        n["pitch"].get("tuning_ref") == "tuning:12tet-a440" and n["pitch"].get("cents_offset", 0) == 0
        for n in notes
    )


def analyze_vertical_voicing(local_clips: list[tuple[dict, list[dict]]], resolved: dict, opts: dict, bounded_fn) -> dict:
    prog = opts["progression"]
    limits = opts["low_interval_limits"]
    max_slices = opts["max_slices"]
    include_muted = opts["include_muted"]

    result = {
        "schema": "pocket.vertical-voicing-analysis/v1",
        "basis": "symbolic",
        "selection_sha256": resolved["selection_sha256"],
        "selected_note_count": len(resolved["note_ids"]),
        "time_space": "clip_qn",
        "mute_policy": "included_as_symbolic_records" if include_muted else "exclude_muted_by_default",
        "low_interval_profile": opts["low_interval_profile"],
        "low_interval_limits": limits,
        "low_interval_caveat": _LIL_CAVEAT,
        "clips": [],
    }

    for clip, local in local_clips:
        excluded_muted = sum(1 for n in local if n["mute"]) if not include_muted else 0
        active_pool = local if include_muted else [n for n in local if not n["mute"]]
        arr_offset = _clip_arrangement_offset(clip, opts["origin_arrangement_qn"]) if prog is not None else None
        raw_slices = _sweep_slices(active_pool)
        out_slices = []
        for t0, t1, active in raw_slices[:max_slices]:
            std_tuning = _is_standard_12tet(active)
            pitches = [n["pitch"]["midi_note"] for n in active]
            unique_pitches = sorted(set(pitches))
            entry: dict = {
                "span_qn": [qn(t0), qn(t1)],
                "active_note_count": len(active),
                "lowest_midi": unique_pitches[0],
                "highest_midi": unique_pitches[-1],
                "spread_semitones": unique_pitches[-1] - unique_pitches[0],
                "abstentions": [] if std_tuning else ["non_12tet_or_detuned_pitch"],
            }
            if arr_offset is not None:
                a0, a1 = t0 + arr_offset, t1 + arr_offset
                entry["arrangement_span_qn"] = [qn(a0), qn(a1)]
            if std_tuning:
                entry["bass_pitch_class"] = unique_pitches[0] % 12
                entry["pitch_classes"] = sorted({p % 12 for p in unique_pitches})
                entry["adjacent_intervals_semitones"] = [b - a for a, b in pairwise(unique_pitches)]
                # Evaluate all ordered pitch pairs (p[i], p[j]) with 1 <= p[j] - p[i] <= 11
                lil_obs = []
                if limits:
                    for i, lo_note in enumerate(active):
                        lo_p = lo_note["pitch"]["midi_note"]
                        for j in range(i + 1, len(active)):
                            hi_note = active[j]
                            hi_p = hi_note["pitch"]["midi_note"]
                            iv = hi_p - lo_p
                            if iv < 1:
                                continue
                            if iv > 11:
                                break
                            thresh = limits.get(str(iv))
                            if thresh is not None and lo_p < thresh:
                                # Adjacent if no distinct pitch strictly between lo_p and hi_p
                                is_adj = not any(lo_p < p < hi_p for p in unique_pitches)
                                lil_obs.append(
                                    {
                                        "lower_note_id": lo_note["id"],
                                        "upper_note_id": hi_note["id"],
                                        "lower_midi": lo_p,
                                        "interval_semitones": iv,
                                        "interval_name": interval_label(iv),
                                        "pair_kind": "adjacent" if is_adj else "non_adjacent_within_octave",
                                        "threshold_midi": thresh,
                                    }
                                )
                entry["low_interval_observations"] = lil_obs
                if prog is not None and arr_offset is not None:
                    chord_sp = _chord_for_interval(prog, t0 + arr_offset, t1 + arr_offset)
                    if chord_sp is not None:
                        pcs_info = chord_pitch_classes(chord_sp["chord"])
                        core_set = set(pcs_info["core_pcs"]) | ({pcs_info["bass_pc"]} if pcs_info["bass_pc"] is not None else set())
                        tens_set = set(pcs_info["tension_pcs"])
                        entry["declared_chord_symbol"] = format_chord_symbol(chord_sp["chord"])
                        entry["chord_tone_note_ids"] = [n["id"] for n in active if (n["pitch"]["midi_note"] % 12) in core_set]
                        entry["extension_note_ids"] = [
                            n["id"]
                            for n in active
                            if (n["pitch"]["midi_note"] % 12) in tens_set and (n["pitch"]["midi_note"] % 12) not in core_set
                        ]
                        entry["non_chord_tone_note_ids"] = [
                            n["id"]
                            for n in active
                            if (n["pitch"]["midi_note"] % 12) not in core_set and (n["pitch"]["midi_note"] % 12) not in tens_set
                        ]
            out_slices.append(entry)
        result["clips"].append(
            {
                "clip_id": clip["id"],
                "excluded_muted_note_count": excluded_muted,
                "slice_count": len(raw_slices),
                "omitted_slices": max(0, len(raw_slices) - len(out_slices)),
                "slices": out_slices,
            }
        )
        bounded_fn(result)
    return result


def analyze_melody_harmony_relation(local_clips: list[tuple[dict, list[dict]]], resolved: dict, opts: dict, bounded_fn) -> dict:
    melody_role = opts["melody_role"]
    harmony_roles = opts["harmony_roles"]
    include_muted = opts["include_muted"]
    prog = opts["progression"]
    max_slices = opts["max_slices"]

    result = {
        "schema": "pocket.melody-harmony-relation-analysis/v1",
        "basis": "symbolic",
        "selection_sha256": resolved["selection_sha256"],
        "selected_note_count": len(resolved["note_ids"]),
        "melody_role": melody_role,
        "harmony_roles": sorted(harmony_roles) if harmony_roles is not None else "all_other_declared_roles",
        "mute_policy": "included_as_symbolic_records" if include_muted else "exclude_muted_by_default",
        "clips": [],
    }

    for clip, local in local_clips:
        excluded_muted = sum(1 for n in local if n["mute"]) if not include_muted else 0
        active_pool = local if include_muted else [n for n in local if not n["mute"]]
        arr_offset = _clip_arrangement_offset(clip, opts["origin_arrangement_qn"]) if prog is not None else None
        raw_slices = _sweep_slices(active_pool)

        rel_slices = []
        crossing_slices = 0
        m9_slices = 0
        m2_slices = 0
        mel_func_counts: Counter[str] = Counter()

        for t0, t1, active in raw_slices:
            mel_notes = [n for n in active if n["role_ref"] == melody_role]
            if harmony_roles is not None:
                harm_notes = [n for n in active if n["role_ref"] in harmony_roles]
            else:
                harm_notes = [n for n in active if n["role_ref"] is not None and n["role_ref"] != melody_role]
            if not mel_notes or not harm_notes:
                continue

            mel_top = max(n["pitch"]["midi_note"] for n in mel_notes)
            harm_bass = min(n["pitch"]["midi_note"] for n in harm_notes)
            m2b = mel_top - harm_bass

            crossings = []
            rubs = []
            has_m9 = False
            has_m2 = False
            for mn in mel_notes:
                mp = mn["pitch"]["midi_note"]
                for hn in harm_notes:
                    hp = hn["pitch"]["midi_note"]
                    if hp > mp:
                        crossings.append(
                            {
                                "kind": "accompaniment_above_melody",
                                "melody_note_id": mn["id"],
                                "melody_midi": mp,
                                "harmony_note_id": hn["id"],
                                "harmony_midi": hp,
                                "harmony_role": hn["role_ref"],
                            }
                        )
                    elif hp == mp:
                        crossings.append(
                            {
                                "kind": "unison_doubling",
                                "melody_note_id": mn["id"],
                                "melody_midi": mp,
                                "harmony_note_id": hn["id"],
                                "harmony_midi": hp,
                                "harmony_role": hn["role_ref"],
                            }
                        )
                    diff = mp - hp
                    if diff == 13:
                        has_m9 = True
                        rubs.append(
                            {
                                "kind": "minor_ninth_rub",
                                "melody_note_id": mn["id"],
                                "melody_midi": mp,
                                "harmony_note_id": hn["id"],
                                "harmony_midi": hp,
                                "interval_semitones": diff,
                            }
                        )
                    elif abs(diff) == 1:
                        has_m2 = True
                        rubs.append(
                            {
                                "kind": "minor_second_cluster",
                                "melody_note_id": mn["id"],
                                "melody_midi": mp,
                                "harmony_note_id": hn["id"],
                                "harmony_midi": hp,
                                "interval_semitones": diff,
                            }
                        )

            if crossings:
                crossing_slices += 1
            if has_m9:
                m9_slices += 1
            if has_m2:
                m2_slices += 1

            chord_label = None
            if prog is not None and arr_offset is not None:
                chord_sp = _chord_for_interval(prog, t0 + arr_offset, t1 + arr_offset)
                if chord_sp is not None and chord_sp["chord"]["kind"] == "chord":
                    chord_label = format_chord_symbol(chord_sp["chord"])
                    pcs_info = chord_pitch_classes(chord_sp["chord"])
                    r_pc = pcs_info["root_pc"]
                    if r_pc is not None:
                        mel_func_counts[interval_label((mel_top % 12) - r_pc)] += 1

            if len(rel_slices) < max_slices:
                rel_slices.append(
                    {
                        "span_qn": [qn(t0), qn(t1)],
                        "melody_notes": [{"note_id": n["id"], "midi_note": n["pitch"]["midi_note"]} for n in mel_notes],
                        "melody_to_bass_semitones": m2b,
                        "melody_to_bass_interval_label": interval_label(m2b),
                        "register_crossings": crossings,
                        "minor_ninth_rubs": rubs,
                        **({"declared_chord_symbol": chord_label} if chord_label is not None else {}),
                    }
                )

        total_rel = sum(
            1
            for _, _, active in raw_slices
            if any(n["role_ref"] == melody_role for n in active)
            and any(
                (n["role_ref"] in harmony_roles if harmony_roles is not None else (n["role_ref"] is not None and n["role_ref"] != melody_role))
                for n in active
            )
        )
        result["clips"].append(
            {
                "clip_id": clip["id"],
                "excluded_muted_note_count": excluded_muted,
                "summary": {
                    "slice_count": total_rel,
                    "register_crossing_slices": crossing_slices,
                    "minor_ninth_rub_slices": m9_slices,
                    "minor_second_cluster_slices": m2_slices,
                    **({"melody_chord_function_counts": dict(sorted(mel_func_counts.items()))} if prog is not None else {}),
                },
                "omitted_slices": max(0, total_rel - len(rel_slices)),
                "slices": rel_slices,
            }
        )
        bounded_fn(result)
    return result


def _outer_motion(bass_delta: int, sop_delta: int) -> str:
    if bass_delta == 0 and sop_delta == 0:
        return "static"
    if bass_delta == 0 or sop_delta == 0:
        return "oblique"
    if bass_delta == sop_delta:
        return "parallel"
    if (bass_delta > 0 and sop_delta > 0) or (bass_delta < 0 and sop_delta < 0):
        return "similar"
    return "contrary"


def _min_l1_displacement(pitches_a: list[int], pitches_b: list[int]) -> int | None:
    """Exact minimum-cost bipartite matching L1 semitone distance when both slices <= 8 notes."""
    if len(pitches_a) > 8 or len(pitches_b) > 8:
        return None
    n = max(len(pitches_a), len(pitches_b))
    # For unequal cardinalities, allow nearest-note matching for extra voices
    if len(pitches_a) == len(pitches_b):
        cost = np.abs(np.array(pitches_a)[:, None] - np.array(pitches_b)[None, :])
        r, c = linear_sum_assignment(cost)
        return int(cost[r, c].sum())
    # Match the smaller set optimally into the larger set, then add nearest distance for remaining notes
    if len(pitches_a) < len(pitches_b):
        small, large = pitches_a, pitches_b
    else:
        small, large = pitches_b, pitches_a
    cost = np.abs(np.array(small)[:, None] - np.array(large)[None, :])
    r, c = linear_sum_assignment(cost)
    matched_cost = int(cost[r, c].sum())
    matched_large = set(int(idx) for idx in c)
    extra_cost = sum(
        min(abs(large[idx] - sp) for sp in small)
        for idx in range(len(large))
        if idx not in matched_large
    )
    return matched_cost + int(extra_cost)


def analyze_polyphonic_voice_leading(local_clips: list[tuple[dict, list[dict]]], resolved: dict, opts: dict, bounded_fn) -> dict:
    harmony_roles = opts["harmony_roles"]
    include_muted = opts["include_muted"]
    max_slices = opts["max_slices"]

    result = {
        "schema": "pocket.polyphonic-voice-leading-analysis/v1",
        "basis": "symbolic",
        "selection_sha256": resolved["selection_sha256"],
        "selected_note_count": len(resolved["note_ids"]),
        "harmony_roles": sorted(harmony_roles) if harmony_roles is not None else "all_selected_notes",
        "mute_policy": "included_as_symbolic_records" if include_muted else "exclude_muted_by_default",
        "abstentions": [
            "Symbolic voice-leading metrics measure pitch geometry only; they do not establish jazz idiomaticity, acoustic masking, or musical preference."
        ],
        "clips": [],
    }

    for clip, local in local_clips:
        excluded_muted = sum(1 for n in local if n["mute"]) if not include_muted else 0
        pool = local if include_muted else [n for n in local if not n["mute"]]
        if harmony_roles is not None:
            pool = [n for n in pool if n["role_ref"] in harmony_roles]
        raw_slices = _sweep_slices(pool)

        transitions = []
        total_l1 = 0
        measured_l1_count = 0
        for (a0, a1, left), (b0, b1, right) in pairwise(raw_slices):
            p_left = sorted({n["pitch"]["midi_note"] for n in left})
            p_right = sorted({n["pitch"]["midi_note"] for n in right})
            bass_delta = p_right[0] - p_left[0]
            sop_delta = p_right[-1] - p_left[-1]
            motion = _outer_motion(bass_delta, sop_delta)
            parallel_perfect = None
            if motion == "parallel" and bass_delta != 0:
                iv_after = (p_right[-1] - p_right[0]) % 12
                iv_before = (p_left[-1] - p_left[0]) % 12
                if iv_before == iv_after == 7:
                    parallel_perfect = "P5"
                elif iv_before == iv_after == 0 and p_right[-1] != p_right[0]:
                    parallel_perfect = "P8"
            common_midi = sorted(set(p_left) & set(p_right))
            common_pcs = sorted({p % 12 for p in p_left} & {p % 12 for p in p_right})
            l1 = _min_l1_displacement(p_left, p_right)
            abst = [] if l1 is not None else ["slice_exceeds_assignment_bound"]
            if l1 is not None:
                total_l1 += l1
                measured_l1_count += 1
            if len(transitions) < max_slices:
                transitions.append(
                    {
                        "from_span_qn": [qn(a0), qn(a1)],
                        "to_span_qn": [qn(b0), qn(b1)],
                        "bass_delta_semitones": bass_delta,
                        "soprano_delta_semitones": sop_delta,
                        "outer_motion_kind": motion,
                        "parallel_perfect_flag": parallel_perfect,
                        "common_tone_midi": common_midi,
                        "common_tone_pcs": common_pcs,
                        "min_l1_semitones": l1,
                        "abstentions": abst,
                    }
                )
        total_trans = max(0, len(raw_slices) - 1)
        result["clips"].append(
            {
                "clip_id": clip["id"],
                "excluded_muted_note_count": excluded_muted,
                "transition_count": total_trans,
                "measured_l1_transitions": measured_l1_count,
                "total_l1_semitones": total_l1,
                "omitted_transitions": max(0, total_trans - len(transitions)),
                "transitions": transitions,
            }
        )
        bounded_fn(result)
    return result
