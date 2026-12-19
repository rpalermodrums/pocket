# SPDX-License-Identifier: AGPL-3.0-only
"""Deterministic, constraint-driven jazz voicing candidate generator (pocket.harmony-voicing-proposals/v1).

Always retains competing alternatives alongside the unchanged baseline (no_addition).
Never infers taste or picks a musical winner; reports only transparent geometric measurements.
"""
from __future__ import annotations

import copy
from fractions import Fraction

from .artifact_store import (
    ArtifactHandle,
    digest,
    per_call_verification,
    put_record,
    receipt,
    run_request,
)
from .errors import PocketError
from .harmony_model import (
    chord_pitch_classes,
    format_chord_symbol,
    midi_to_written_pitch,
    pitch_class,
)
from .harmony_progression import load_harmony_progression
from .material import finalize_material, identifier, load_material, make_note, new_material, qn, rational, resolve_selection
from .midi_harmony_analysis import (
    _validate_options,
    analyze_melody_harmony_relation,
    analyze_polyphonic_voice_leading,
    analyze_vertical_voicing,
)

SCHEMA = "pocket.harmony-voicing-proposals/v1"
VOICING_PROFILES: tuple[str, ...] = (
    "shell_3_7_plus_bass/v1",
    "rootless_type_a_b/v1",
    "drop2_closed/v1",
    "quartal_modal/v1",
)
EXTENDED_VOICING_PROFILES: tuple[str, ...] = (
    "close_ear_reference/v1",
    "sixth_dim_drop2/v1",
    "upper_structure_triad/v1",
    "quartal_functional/v1",
)
ALL_VOICING_PROFILES: tuple[str, ...] = VOICING_PROFILES + EXTENDED_VOICING_PROFILES
_PROFILE_SET = frozenset(ALL_VOICING_PROFILES)


def _nearest_midi_for_pc(pc: int, lo: int, hi: int, target: int) -> int | None:
    candidates = [m for m in range(lo, hi + 1) if m % 12 == pc % 12]
    if not candidates:
        return None
    return min(candidates, key=lambda m: (abs(m - target), m))


def _place_pitch_classes(
    pcs: list[int],
    lo: int,
    hi: int,
    prev_pitches: list[int] | None,
    melody_pitches: list[int],
    avoid_m9: bool,
) -> list[int] | None:
    """Deterministically realize a pitch-class stack within [lo, hi], minimizing L1 motion from prev_pitches."""
    if not pcs:
        return []
    # Sort pitch classes ascending before cyclic rotation so every rotation is a compact closed-position inversion (< 12 semitones).
    unique_pcs = sorted({pc % 12 for pc in pcs})
    # Build candidate closed/spread voicings starting from each possible lowest note in [lo, hi]
    best_voicing: list[int] | None = None
    best_score: tuple[int, int, int] | None = None
    center = (lo + hi) // 2 if not prev_pitches else round(sum(prev_pitches) / len(prev_pitches))

    for start_idx, bottom_pc in enumerate(unique_pcs):
        ordered_pcs = unique_pcs[start_idx:] + unique_pcs[:start_idx]
        for base_oct_midi in range(lo, hi + 1):
            if base_oct_midi % 12 != bottom_pc:
                continue
            voicing = [base_oct_midi]
            ok = True
            for pc in ordered_pcs[1:]:
                nxt = voicing[-1] + 1
                while nxt <= hi and nxt % 12 != pc:
                    nxt += 1
                if nxt > hi:
                    ok = False
                    break
                voicing.append(nxt)
            if not ok:
                continue
            # Check minor-9th avoidance against active melody notes
            m9_hits = sum(1 for mp in melody_pitches for vp in voicing if mp - vp == 13)
            if avoid_m9 and m9_hits > 0:
                continue
            if prev_pitches:
                # L1 distance to nearest note in previous voicing
                l1 = sum(min(abs(v - p) for p in prev_pitches) for v in voicing)
            else:
                l1 = abs(round(sum(voicing) / len(voicing)) - center)
            spread = voicing[-1] - voicing[0]
            score = (m9_hits, l1, spread)
            if best_score is None or score < best_score:
                best_score = score
                best_voicing = voicing
    return best_voicing


def _select_target_pcs(chord: dict, profile: str, alt_rule: str | None) -> tuple[int | None, list[int]]:
    """Return (bass_pc_or_none, comp_pcs) for a StructuredChord under a voicing profile."""
    if chord["kind"] == "no_chord":
        return None, []
    info = chord_pitch_classes(chord)
    root_pc = info["root_pc"]
    bass_pc = info["bass_pc"]
    core = list(info["core_pcs"])
    guide = list(info["guide_tone_pcs"])
    tensions = list(info["tension_pcs"])

    if chord["quality"] == "7alt" and not chord["alterations"]:
        if alt_rule == "b9_b13":
            tensions = [(root_pc + 1) % 12, (root_pc + 8) % 12]
        elif alt_rule == "#9_b13":
            tensions = [(root_pc + 3) % 12, (root_pc + 8) % 12]
        else:
            raise PocketError(
                f"Chord {format_chord_symbol(chord)} has bare '7alt' without explicit alterations",
                code="invalid_arguments",
                hint="Specify chord.alterations or alt_voicing_rule ('b9_b13', '#9_b13', or 'competing_candidates').",
            )

    if profile == "shell_3_7_plus_bass/v1":
        # Bass plays root/slash; comp plays guide tones + 1 color tone (tension or 5th)
        comp = list(guide)
        extras = [pc for pc in tensions + core if pc not in comp and pc != root_pc]
        if extras:
            comp.append(extras[0])
        if not comp:
            comp = core[:3]
        return bass_pc, comp

    if profile == "rootless_type_a_b/v1":
        # Bill Evans 4-note rootless: omit root unless m7b5/dim7 needs root for clarity
        ninth_pc = (root_pc + 2) % 12
        comp = list(guide)
        if chord["quality"] in ("m7b5", "dim7"):
            for pc in core:
                if pc not in comp:
                    comp.append(pc)
        else:
            for pc in tensions:
                if pc not in comp and pc != root_pc:
                    comp.append(pc)
            for pc in core:
                if pc not in comp and pc != root_pc and len(comp) < 4:
                    comp.append(pc)
            if len(comp) < 4 and ninth_pc not in comp:
                comp.append(ninth_pc)
        return (bass_pc if chord.get("bass") is not None else None), comp[:4]

    if profile == "drop2_closed/v1":
        comp = list(dict.fromkeys(core + tensions))[:4]
        return bass_pc, comp

    if profile == "close_ear_reference/v1":
        # Preserve every declared core tone + extension/alteration in ordered stack without 4-note truncation
        comp = list(dict.fromkeys(core + tensions))
        return bass_pc, comp

    if profile in ("sixth_dim_drop2/v1", "upper_structure_triad/v1", "quartal_functional/v1"):
        comp = list(dict.fromkeys(core + tensions))
        return bass_pc, comp

    # quartal_modal/v1: prefer 3rd, 7th, 9th/11th/13th/5th stacked in 4ths
    pool = list(dict.fromkeys(guide + tensions + [pc for pc in core if pc not in guide]))
    if len(pool) < 3:
        pool.append((root_pc + 5) % 12)
    return bass_pc, pool[:4]


def _place_quartal(
    pcs: list[int],
    lo: int,
    hi: int,
    prev_pitches: list[int] | None,
    melody_pitches: list[int],
    avoid_m9: bool,
) -> list[int] | None:
    """Realize pcs favoring stacked 4th intervals (5 or 6 semitones) inside [lo, hi]."""
    pc_set = {pc % 12 for pc in pcs}
    if not pc_set:
        return []
    target_n = min(4, len(pc_set))
    best: list[int] | None = None
    best_score: tuple[int, int, int] | None = None
    center = (lo + hi) // 2 if not prev_pitches else round(sum(prev_pitches) / len(prev_pitches))

    for bottom in range(lo, hi + 1):
        if bottom % 12 not in pc_set:
            continue
        voicing = [bottom]
        used = {bottom % 12}
        while len(voicing) < target_n:
            # Prefer +5 (P4), +6 (A4), +4 (M3), +3 (m3), +7 (P5)
            found = None
            for step in (5, 6, 4, 3, 7, 2):
                cand = voicing[-1] + step
                if cand <= hi and cand % 12 in pc_set and cand % 12 not in used:
                    found = cand
                    break
            if found is None:
                break
            voicing.append(found)
            used.add(found % 12)
        if len(voicing) < target_n:
            continue
        m9_hits = sum(1 for mp in melody_pitches for vp in voicing if mp - vp == 13)
        if avoid_m9 and m9_hits > 0:
            continue
        l1 = sum(min(abs(v - p) for p in prev_pitches) for v in voicing) if prev_pitches else abs(round(sum(voicing) / len(voicing)) - center)
        non_fourth = sum(1 for a, b in zip(voicing, voicing[1:]) if (b - a) not in (5, 6))
        score = (non_fourth, l1, voicing[-1] - voicing[0])
        if best_score is None or score < best_score:
            best_score = score
            best = voicing
    return best or _place_pitch_classes(pcs, lo, hi, prev_pitches, melody_pitches, avoid_m9)


def _apply_drop2(voicing: list[int], lo: int) -> list[int]:
    if len(voicing) == 4 and voicing[-2] - 12 >= lo:
        dropped = sorted([voicing[-2] - 12, voicing[0], voicing[1], voicing[3]])
        return dropped
    return voicing


def _place_close_ear_reference(
    chord: dict,
    ordered_pcs: list[int],
    lo: int,
    hi: int,
    prev_pitches: list[int] | None,
    melody_pitches: list[int],
    avoid_m9: bool,
) -> list[int] | None:
    """Realize all declared core + extension/alteration pitch classes in root-anchored ascending close order."""
    if not ordered_pcs:
        return []
    dedup = list(dict.fromkeys(pc % 12 for pc in ordered_pcs))
    center = (lo + hi) // 2 if not prev_pitches else round(sum(prev_pitches) / len(prev_pitches))
    best: list[int] | None = None
    best_score: tuple[int, int, int] | None = None
    for base in range(lo, hi + 1):
        if base % 12 != dedup[0]:
            continue
        voicing = [base]
        ok = True
        for pc in dedup[1:]:
            nxt = voicing[-1] + 1
            while nxt <= hi and nxt % 12 != pc:
                nxt += 1
            if nxt > hi:
                ok = False
                break
            voicing.append(nxt)
        if not ok:
            continue
        m9_hits = sum(1 for mp in melody_pitches for vp in voicing if mp - vp == 13)
        if avoid_m9 and m9_hits > 0:
            continue
        l1 = sum(min(abs(v - p) for p in prev_pitches) for v in voicing) if prev_pitches else abs(round(sum(voicing) / len(voicing)) - center)
        score = (m9_hits, l1, voicing[-1] - voicing[0])
        if best_score is None or score < best_score:
            best_score = score
            best = voicing
    if best is not None:
        return best
    return _place_pitch_classes(dedup, lo, hi, prev_pitches, melody_pitches, avoid_m9)


def _sixth_dim_scale_pcs(chord: dict) -> tuple[int, ...]:
    """Map a StructuredChord onto its 8-note Barry Harris 6th-Diminished scale pitch classes."""
    r = pitch_class(chord["root"])
    q = chord["quality"]
    alts = set(chord.get("alterations", []))
    if q == "m7b5":
        # Dm7b5 = Fm6 (Minor 6th-Diminished a minor 3rd above)
        r3 = (r + 3) % 12
        return tuple((r3 + iv) % 12 for iv in (0, 2, 3, 5, 7, 8, 9, 11))
    if q in ("min", "m6", "m_maj7"):
        return tuple((r + iv) % 12 for iv in (0, 2, 3, 5, 7, 8, 9, 11))
    if q == "m7":
        return tuple((r + iv) % 12 for iv in (0, 2, 3, 5, 7, 8, 10, 11))
    if q in ("7", "7alt", "7sus4", "aug7"):
        if "b5" in alts or "#11" in alts:
            return tuple((r + iv) % 12 for iv in (0, 2, 4, 5, 6, 8, 10, 11))
        return tuple((r + iv) % 12 for iv in (0, 2, 4, 5, 7, 8, 10, 11))
    # Default: Major 6th-Diminished (1-2-3-4-5-b6-6-7)
    return tuple((r + iv) % 12 for iv in (0, 2, 4, 5, 7, 8, 9, 11))


def _place_sixth_dim_drop2(
    chord: dict,
    lo: int,
    hi: int,
    prev_pitches: list[int] | None,
    melody_pitches: list[int],
    avoid_m9: bool,
) -> list[int] | None:
    """Realize 4-voice 6th-Diminished Drop-2 block voicings across the 8-note chord-scale."""
    if chord["quality"] in ("dim", "dim7"):
        r = pitch_class(chord["root"])
        dim_pcs = [(r + iv) % 12 for iv in (0, 3, 6, 9)]
        closed = _place_pitch_classes(dim_pcs, lo, hi, prev_pitches, melody_pitches, avoid_m9)
        return _apply_drop2(closed, lo) if closed is not None else None

    scale8 = _sixth_dim_scale_pcs(chord)
    # Use all 8 steps if harmonizing an active melody tone on the scale; otherwise the 4 tonic steps (0, 2, 4, 6)
    mel_top_pc = (max(melody_pitches) % 12) if melody_pitches else None
    steps = range(8) if (mel_top_pc is not None and mel_top_pc in scale8) else (0, 2, 4, 6)
    center = (lo + hi) // 2 if not prev_pitches else round(sum(prev_pitches) / len(prev_pitches))
    best: list[int] | None = None
    best_score: tuple[int, int, int, int] | None = None

    for step in steps:
        closed_pcs = [scale8[(step + k) % 8] for k in (0, 2, 4, 6)]
        # closed_pcs[-1] is soprano in closed position AND remains soprano after dropping 2nd-from-top!
        soprano_match = 0 if (mel_top_pc is not None and closed_pcs[-1] == mel_top_pc) else 1
        for base in range(lo, hi + 1):
            if base % 12 != closed_pcs[0]:
                continue
            closed_v = [base]
            ok = True
            for pc in closed_pcs[1:]:
                nxt = closed_v[-1] + 1
                while nxt <= hi and nxt % 12 != pc:
                    nxt += 1
                if nxt > hi:
                    ok = False
                    break
                closed_v.append(nxt)
            if not ok or len(closed_v) != 4:
                continue
            dropped_2 = closed_v[2] - 12
            if dropped_2 < lo:
                continue
            voicing = sorted([dropped_2, closed_v[0], closed_v[1], closed_v[3]])
            m9_hits = sum(1 for mp in melody_pitches for vp in voicing if mp - vp == 13)
            if avoid_m9 and m9_hits > 0:
                continue
            l1 = sum(min(abs(v - p) for p in prev_pitches) for v in voicing) if prev_pitches else abs(round(sum(voicing) / len(voicing)) - center)
            score = (soprano_match, m9_hits, l1, voicing[-1] - voicing[0])
            if best_score is None or score < best_score:
                best_score = score
                best = voicing
    return best


def _infer_upper_structure_triad(chord: dict, alt_rule: str | None) -> tuple[int, str]:
    """Return (triad_root_pc, 'maj' | 'min') for explicit or tension-inferred Upper-Structure Triad."""
    explicit = chord.get("upper_structure")
    if isinstance(explicit, dict):
        return pitch_class(explicit["root"]), explicit["quality"]
    r = pitch_class(chord["root"])
    q = chord["quality"]
    alts = set(chord.get("alterations", []))
    exts = set(chord.get("extensions", []))
    if q == "7alt" and not alts:
        alts = {"#9", "b13"} if alt_rule == "#9_b13" else {"b9", "b13"}

    if q in ("7", "7alt", "aug7"):
        if "b9" in alts and ("#11" in alts or "b5" in alts):
            return (r + 6) % 12, "maj"  # UST bV
        if "#9" in alts and ("b13" in alts or "#5" in alts):
            return (r + 8) % 12, "maj"  # UST bVI
        if "b9" in alts and ("b13" in alts or "#5" in alts):
            return (r + 1) % 12, "min"  # UST bII min
        if "b9" in alts:
            return (r + 9) % 12, "maj"  # UST VI (13b9)
        if "#11" in alts:
            return (r + 2) % 12, "maj"  # UST II (Lydian dominant)
        if "#9" in alts:
            return (r + 3) % 12, "maj"  # UST bIII
        if "b13" in alts:
            return (r + 8) % 12, "maj"  # UST bVI
        if "13" in exts:
            return (r + 2) % 12, "min"  # Dm over G7 -> 5, b7, 9 / Em -> 13
        return (r + 7) % 12, "min"      # Vm over V7 -> 5, b7, 9
    if q in ("maj7", "6", "maj", "aug_maj7"):
        if "#11" in alts:
            return (r + 2) % 12, "maj"  # Lydian II/I
        return (r + 7) % 12, "maj"      # V/I -> maj9
    if q in ("m7", "m6", "min", "m_maj7"):
        return (r + 3) % 12, "maj"      # bIII/i -> m7/m9
    if q == "m7b5":
        return (r + 3) % 12, "min"      # bIII min over iø7 -> Fm over D
    return (r + 5) % 12, "maj"          # IV/V on 7sus4 -> F/G7sus4


def _place_upper_structure_triad(
    chord: dict,
    alt_rule: str | None,
    lo: int,
    hi: int,
    prev_pitches: list[int] | None,
    melody_pitches: list[int],
    avoid_m9: bool,
) -> list[int] | None:
    """Voice a lower guide-tone dyad (3 & 7) under a close-position upper major/minor triad."""
    info = chord_pitch_classes(chord)
    guide = list(info["guide_tone_pcs"])
    if not guide:
        guide = list(info["core_pcs"])[:2]
    tri_root, tri_q = _infer_upper_structure_triad(chord, alt_rule)
    tri_third = (tri_root + (4 if tri_q == "maj" else 3)) % 12
    tri_fifth = (tri_root + 7) % 12
    tri_rotations = (
        (tri_root, tri_third, tri_fifth),      # root position preferred
        (tri_third, tri_fifth, tri_root),      # 1st inversion fallback
        (tri_fifth, tri_root, tri_third),      # 2nd inversion fallback
    )
    center = (lo + hi) // 2 if not prev_pitches else round(sum(prev_pitches) / len(prev_pitches))
    best: list[int] | None = None
    best_score: tuple[int, int, int, int] | None = None

    guide_orders = [guide] if len(guide) < 2 else [guide[:2], [guide[1], guide[0]]]
    for g_ord in guide_orders:
        for g0 in range(lo, hi + 1):
            if g0 % 12 != g_ord[0]:
                continue
            shell = [g0]
            if len(g_ord) >= 2:
                g1 = g0 + 1
                while g1 <= hi and g1 % 12 != g_ord[1]:
                    g1 += 1
                if g1 > hi:
                    continue
                shell.append(g1)
            for rot_idx, tri_pcs in enumerate(tri_rotations):
                t0 = shell[-1] + 1
                while t0 <= hi and t0 % 12 != tri_pcs[0]:
                    t0 += 1
                if t0 > hi:
                    continue
                t1 = t0 + 1
                while t1 <= hi and t1 % 12 != tri_pcs[1]:
                    t1 += 1
                t2 = t1 + 1
                while t2 <= hi and t2 % 12 != tri_pcs[2]:
                    t2 += 1
                if t1 > hi or t2 > hi:
                    continue
                voicing = [*shell, t0, t1, t2]
                m9_hits = sum(1 for mp in melody_pitches for vp in voicing if mp - vp == 13)
                if avoid_m9 and m9_hits > 0:
                    continue
                l1 = sum(min(abs(v - p) for p in prev_pitches) for v in voicing) if prev_pitches else abs(round(sum(voicing) / len(voicing)) - center)
                score = (rot_idx, m9_hits, l1, voicing[-1] - voicing[0])
                if best_score is None or score < best_score:
                    best_score = score
                    best = voicing
    return best


def _place_functional_quartal(
    chord: dict,
    lo: int,
    hi: int,
    prev_pitches: list[int] | None,
    melody_pitches: list[int],
    avoid_m9: bool,
) -> list[int] | None:
    """Realize quality-specific functional jazz quartal stacks:
    - Major (maj7/6/maj): 3-6-9-5 (three P4 steps above 3rd; or 7-3-#11-9 on #11)
    - Dominant (7/7alt/aug7): b7-3-13-9 (tritone + two P4s, avoiding b3 clash on V7)
    - Minor / sus (m7/m6/m7b5/7sus4): Bill Evans 'So What' 4-b7-b3-5 (two P4s + top M3).
    """
    r = pitch_class(chord["root"])
    q = chord["quality"]
    alts = set(chord.get("alterations", []))
    if q in ("maj", "maj7", "6", "aug_maj7"):
        start_pc = (r + 11) % 12 if "#11" in alts else (r + 4) % 12
        steps = (5, 6, 5) if "#11" in alts else (5, 5, 5)
    elif q in ("7", "7alt", "aug7"):
        start_pc = (r + 10) % 12
        steps = (6, 5, 5)  # b7 -> 3 -> 13 -> 9
    else:
        start_pc = (r + 5) % 12
        steps = (5, 5, 4)  # 4 -> b7 -> b3 -> 5 ("So What")

    center = (lo + hi) // 2 if not prev_pitches else round(sum(prev_pitches) / len(prev_pitches))
    best: list[int] | None = None
    best_score: tuple[int, int, int] | None = None
    for bottom in range(lo, hi + 1):
        if bottom % 12 != start_pc:
            continue
        voicing = [bottom]
        ok = True
        for st in steps:
            nxt = voicing[-1] + st
            if nxt > hi:
                ok = False
                break
            voicing.append(nxt)
        if not ok:
            continue
        m9_hits = sum(1 for mp in melody_pitches for vp in voicing if mp - vp == 13)
        if avoid_m9 and m9_hits > 0:
            continue
        l1 = sum(min(abs(v - p) for p in prev_pitches) for v in voicing) if prev_pitches else abs(round(sum(voicing) / len(voicing)) - center)
        score = (m9_hits, l1, voicing[-1] - voicing[0])
        if best_score is None or score < best_score:
            best_score = score
            best = voicing
    if best is not None:
        return best
    info = chord_pitch_classes(chord)
    pool = list(dict.fromkeys(info["guide_tone_pcs"] + info["tension_pcs"] + info["core_pcs"]))[:4]
    return _place_quartal(pool, lo, hi, prev_pitches, melody_pitches, avoid_m9)


def _active_melody_pitches(melody_notes: list[dict], arr_origin: Fraction, s0: Fraction, s1: Fraction) -> list[int]:
    pitches = []
    for n in melody_notes:
        n0 = rational(n["onset"]) + arr_origin
        n1 = n0 + rational(n["duration_qn"])
        if max(n0, s0) < min(n1, s1):
            pitches.append(n["pitch"]["midi_note"])
    return pitches


def _key_context_at(prog: dict, t0: Fraction) -> dict | None:
    for kr in prog["key_regions"]:
        k0, k1 = rational(kr["span_qn"][0]), rational(kr["span_qn"][1])
        if k0 <= t0 < k1:
            return kr["key"]
    return None


@per_call_verification
def harmony_voicing_propose(store_root: str, request_id: str, definition: dict) -> dict:
    """Deterministically generate bounded voicing candidate materials for a progression alongside no_addition."""
    if not isinstance(definition, dict):
        raise PocketError("definition must be an object", code="invalid_arguments")

    def work():
        label = definition.get("label")
        if not isinstance(label, str) or not label.strip() or len(label) > 256:
            raise PocketError("definition.label must be nonempty text within 256 chars", code="invalid_arguments")
        prog_handle = definition.get("progression")
        prog = load_harmony_progression(prog_handle, store_root)
        prog_len = rational(prog["clock"]["length_qn"])

        raw_span = definition.get("span_qn")
        if raw_span is not None:
            if not isinstance(raw_span, list) or len(raw_span) != 2:
                raise PocketError("span_qn requires [start_qn, end_qn]", code="invalid_arguments")
            s0, s1 = rational(raw_span[0], "span_qn[0]"), rational(raw_span[1], "span_qn[1]")
            if not (0 <= s0 < s1 <= prog_len):
                raise PocketError("span_qn must lie inside [0, progression.clock.length_qn]", code="invalid_arguments")
        else:
            s0, s1 = Fraction(0), prog_len

        profiles = definition.get("voicing_profiles")
        if (
            not isinstance(profiles, list)
            or not (1 <= len(profiles) <= 8)
            or len(set(profiles)) != len(profiles)
            or any(p not in _PROFILE_SET for p in profiles)
        ):
            raise PocketError(f"voicing_profiles requires 1..8 unique profiles from {ALL_VOICING_PROFILES}", code="invalid_arguments")

        alt_rule = definition.get("alt_voicing_rule")
        if alt_rule not in (None, "b9_b13", "#9_b13", "competing_candidates"):
            raise PocketError("alt_voicing_rule must be null, 'b9_b13', '#9_b13', or 'competing_candidates'", code="invalid_arguments")

        bounds = definition.get("register_bounds") or {"bass_midi": [36, 55], "comp_midi": [48, 76]}
        if not isinstance(bounds, dict) or set(bounds.keys()) != {"bass_midi", "comp_midi"}:
            raise PocketError("register_bounds requires bass_midi and comp_midi [lo, hi] pairs", code="invalid_arguments")
        bass_lo, bass_hi = bounds["bass_midi"]
        comp_lo, comp_hi = bounds["comp_midi"]
        if not (0 <= bass_lo <= bass_hi <= 127 and 0 <= comp_lo <= comp_hi <= 127):
            raise PocketError("register_bounds MIDI values must satisfy 0 <= lo <= hi <= 127", code="invalid_arguments")

        mel_handle = definition.get("melody_material")
        mel_clip_id = definition.get("melody_clip_id")
        mel_role = definition.get("melody_role")
        mel_record = None
        mel_clip = None
        mel_notes: list[dict] = []
        arr_origin = Fraction(0)
        if mel_handle is not None:
            mel_record = load_material(mel_handle, store_root)
            if not isinstance(mel_clip_id, str) or not mel_clip_id:
                raise PocketError("melody_clip_id is required when melody_material is supplied", code="invalid_arguments")
            if not isinstance(mel_role, str) or not mel_role:
                raise PocketError("melody_role is required when melody_material is supplied", code="invalid_arguments")
            clips_m = [c for c in mel_record["clips"] if c["id"] == mel_clip_id]
            if len(clips_m) != 1:
                raise PocketError(f"Unknown melody_clip_id {mel_clip_id!r}", code="invalid_arguments")
            mel_clip = clips_m[0]
            if mel_clip["origin"].get("space") == "arrangement_qn":
                arr_origin = rational(mel_clip["origin"])
            else:
                if definition.get("origin_arrangement_qn") is None:
                    raise PocketError(
                        "phrase_qn melody clip requires explicit origin_arrangement_qn",
                        code="invalid_arguments",
                        hint="Supply origin_arrangement_qn to align a phrase_qn melody clip with progression arrangement_qn.",
                    )
                arr_origin = rational(definition["origin_arrangement_qn"], "origin_arrangement_qn")
            clip_nids = set(mel_clip["note_ids"])
            mel_notes = [n for n in mel_record["notes"] if n["id"] in clip_nids and n["role_ref"] == mel_role]

        ceiling_policy = definition.get(
            "melody_ceiling_policy",
            "stay_below_melody_by_min_semitones" if mel_handle is not None else "none",
        )
        if ceiling_policy not in ("none", "stay_below_melody_by_min_semitones"):
            raise PocketError("Unsupported melody_ceiling_policy", code="invalid_arguments")
        min_clearance = definition.get("melody_min_clearance_semitones", 2)
        if isinstance(min_clearance, bool) or not isinstance(min_clearance, int) or not (0 <= min_clearance <= 24):
            raise PocketError("melody_min_clearance_semitones must be an integer in [0, 24]", code="invalid_arguments")
        avoid_m9 = definition.get("avoid_minor_ninth_against_melody", True)
        if not isinstance(avoid_m9, bool):
            raise PocketError("avoid_minor_ninth_against_melody must be boolean", code="invalid_arguments")
        infeasible_policy = definition.get("infeasible_policy", "refuse")
        if infeasible_policy not in ("refuse", "abstain_span"):
            raise PocketError("infeasible_policy must be 'refuse' or 'abstain_span'", code="invalid_arguments")

        rhythm_policy = definition.get("rhythm_policy") or {"kind": "follow_progression_spans", "gate_fraction": {"n": 1, "d": 1}}
        if rhythm_policy.get("kind") != "follow_progression_spans":
            raise PocketError("Only rhythm_policy.kind='follow_progression_spans' is supported", code="invalid_arguments")
        gate_frac = rational(rhythm_policy.get("gate_fraction", 1), "gate_fraction")
        if not (0 < gate_frac <= 1):
            raise PocketError("gate_fraction must lie in (0, 1]", code="invalid_arguments")

        channel = definition.get("channel", 1)
        velocity = definition.get("velocity", 72)
        if isinstance(channel, bool) or not isinstance(channel, int) or not (1 <= channel <= 16):
            raise PocketError("channel must be 1..16", code="invalid_arguments")
        if isinstance(velocity, bool) or not isinstance(velocity, int) or not (1 <= velocity <= 127):
            raise PocketError("velocity must be 1..127", code="invalid_arguments")

        # Select progression spans intersecting [s0, s1)
        target_spans = [
            sp
            for sp in prog["spans"]
            if max(rational(sp["start_qn"]), s0) < min(rational(sp["end_qn"]), s1)
        ]

        # Expand competing_candidates for 7alt into paired sub-variants if needed
        expanded_runs: list[tuple[str, str | None, str]] = []
        has_bare_7alt = any(
            sp["chord"]["kind"] == "chord" and sp["chord"]["quality"] == "7alt" and not sp["chord"]["alterations"]
            for sp in target_spans
        )
        for prof in profiles:
            if has_bare_7alt and alt_rule == "competing_candidates":
                expanded_runs.append((prof, "b9_b13", f"{prof}::b9_b13"))
                expanded_runs.append((prof, "#9_b13", f"{prof}::#9_b13"))
            else:
                expanded_runs.append((prof, alt_rule, prof))

        candidates_out = []
        for run_idx, (prof, eff_alt, variant_label) in enumerate(expanded_runs):
            generated_notes: list[dict] = []
            abstained_spans: list[dict] = []
            prev_comp: list[int] | None = None
            prev_bass: int | None = None
            note_counter = 0

            for sp in target_spans:
                sp0 = max(rational(sp["start_qn"]), s0)
                sp1 = min(rational(sp["end_qn"]), s1)
                dur = (sp1 - sp0) * gate_frac
                onset_clip = sp0 - arr_origin
                if onset_clip < 0:
                    raise PocketError("Progression span starts before melody clip origin", code="invalid_arguments")

                chord = sp["chord"]
                if chord["kind"] == "no_chord":
                    continue
                kc = _key_context_at(prog, sp0)
                mel_pitches = _active_melody_pitches(mel_notes, arr_origin, sp0, sp1) if mel_notes else []
                eff_comp_hi = comp_hi
                if ceiling_policy == "stay_below_melody_by_min_semitones" and mel_pitches:
                    eff_comp_hi = min(comp_hi, min(mel_pitches) - min_clearance)

                bass_pc, comp_pcs = _select_target_pcs(chord, prof, eff_alt)
                if eff_comp_hi < comp_lo:
                    if infeasible_policy == "refuse":
                        raise PocketError(
                            f"Infeasible comp ceiling {eff_comp_hi} < comp_midi[0]={comp_lo} on span {sp['span_id']}",
                            code="invalid_request",
                            hint="Lower register_bounds.comp_midi[0], reduce melody_min_clearance_semitones, or set infeasible_policy='abstain_span'.",
                        )
                    abstained_spans.append({"span_id": sp["span_id"], "reason": "melody_ceiling_below_comp_floor"})
                    continue

                if prof == "quartal_modal/v1":
                    comp_voicing = _place_quartal(comp_pcs, comp_lo, eff_comp_hi, prev_comp, mel_pitches, avoid_m9)
                elif prof == "quartal_functional/v1":
                    comp_voicing = _place_functional_quartal(chord, comp_lo, eff_comp_hi, prev_comp, mel_pitches, avoid_m9)
                elif prof == "close_ear_reference/v1":
                    comp_voicing = _place_close_ear_reference(chord, comp_pcs, comp_lo, eff_comp_hi, prev_comp, mel_pitches, avoid_m9)
                elif prof == "sixth_dim_drop2/v1":
                    comp_voicing = _place_sixth_dim_drop2(chord, comp_lo, eff_comp_hi, prev_comp, mel_pitches, avoid_m9)
                elif prof == "upper_structure_triad/v1":
                    comp_voicing = _place_upper_structure_triad(chord, eff_alt, comp_lo, eff_comp_hi, prev_comp, mel_pitches, avoid_m9)
                else:
                    comp_voicing = _place_pitch_classes(comp_pcs, comp_lo, eff_comp_hi, prev_comp, mel_pitches, avoid_m9)
                    if comp_voicing is not None and prof == "drop2_closed/v1":
                        comp_voicing = _apply_drop2(comp_voicing, comp_lo)

                if comp_voicing is None:
                    if infeasible_policy == "refuse":
                        raise PocketError(
                            f"No feasible voicing for span {sp['span_id']} ({format_chord_symbol(chord)}) under profile {prof}",
                            code="invalid_request",
                            hint="Relax register_bounds or avoid_minor_ninth_against_melody, or set infeasible_policy='abstain_span'.",
                        )
                    abstained_spans.append({"span_id": sp["span_id"], "reason": "no_feasible_voicing"})
                    continue

                prev_comp = list(comp_voicing)

                if bass_pc is not None:
                    bass_target = prev_bass if prev_bass is not None else (bass_lo + bass_hi) // 2
                    bass_midi = _nearest_midi_for_pc(bass_pc, bass_lo, bass_hi, bass_target)
                    if bass_midi is not None:
                        prev_bass = bass_midi
                        note_counter += 1
                        nid = identifier("note", digest({"req": request_id, "run": run_idx, "idx": note_counter, "role": "bass"}))
                        generated_notes.append(
                            make_note(
                                nid,
                                onset_clip,
                                dur,
                                bass_midi,
                                velocity,
                                channel=channel,
                                role="bass",
                                voice="bass",
                                written_pitch=midi_to_written_pitch(bass_midi, kc),
                            )
                        )

                # Avoid same-channel/same-pitch overlap with bass note at same onset
                bass_set = {prev_bass} if bass_pc is not None and prev_bass is not None else set()
                for v_idx, midi_p in enumerate(comp_voicing, start=1):
                    if midi_p in bass_set:
                        continue
                    note_counter += 1
                    nid = identifier("note", digest({"req": request_id, "run": run_idx, "idx": note_counter, "v": v_idx}))
                    generated_notes.append(
                        make_note(
                            nid,
                            onset_clip,
                            dur,
                            midi_p,
                            velocity,
                            channel=channel,
                            role="comp",
                            voice=f"comp:{v_idx}",
                            written_pitch=midi_to_written_pitch(midi_p, kc),
                        )
                    )

            # Assemble immutable pocket.material/v1 (preserving locked melody bit-exact when supplied)
            if mel_record is not None and mel_clip is not None:
                child = copy.deepcopy(mel_record)
                target_clip = next(c for c in child["clips"] if c["id"] == mel_clip["id"])
                max_end = max(
                    [rational(target_clip["length_qn"])]
                    + [rational(n["onset"]) + rational(n["duration_qn"]) for n in generated_notes]
                )
                target_clip["length_qn"] = qn(max_end)
                for gn in generated_notes:
                    child["notes"].append(gn)
                    target_clip["note_ids"].append(gn["id"])
                child["parent_revision"] = mel_record["revision_sha256"]
                child["provenance"] = {
                    **child["provenance"],
                    "voicing_proposal": {"provider": "harmony-voicing-v1", "profile": variant_label},
                }
                cand_mat = finalize_material(child)
            else:
                clip_len = s1 - s0
                clip = {
                    "id": "clip:voicing",
                    "track_id": "track:voicing",
                    "origin": {"space": "arrangement_qn", **qn(s0)},
                    "length_qn": qn(clip_len),
                    "loop": False,
                    "note_ids": [n["id"] for n in generated_notes],
                    "event_ids": [],
                    "curve_ids": [],
                }
                cand_mat = new_material(
                    digest({"req": request_id, "variant": variant_label}),
                    tracks=[{"id": "track:voicing", "name": f"Voicing ({variant_label})"}],
                    clips=[clip],
                    notes=generated_notes,
                    provenance={"provider": "harmony-voicing-v1", "profile": variant_label},
                )

            mat_handle = put_record(cand_mat, store_root)

            # Embed transparent geometric summary measurements directly (bypassing the 16 KiB wire cap
            # since only compact scalar summaries are persisted in the proposal receipt).
            analyses_req = {"vertical_voicing", "polyphonic_voice_leading"}
            opts: dict = {"progression": prog_handle, "max_slices": 256}
            if mel_role is not None:
                analyses_req.add("melody_harmony_relation")
                opts["melody_role"] = mel_role
                if definition.get("origin_arrangement_qn") is not None:
                    opts["origin_arrangement_qn"] = definition["origin_arrangement_qn"]
            summary_metrics = {}
            if len(cand_mat["notes"]) <= 512 and generated_notes:
                validated_opts = _validate_options(opts, analyses_req, store_root)
                resolved = resolve_selection(cand_mat, None)
                selected = set(resolved["note_ids"])
                note_by_id = {n["id"]: n for n in cand_mat["notes"] if n["id"] in selected}
                local_clips = [
                    (clip, [note_by_id[k] for k in clip["note_ids"] if k in note_by_id])
                    for clip in cand_mat["clips"]
                    if any(k in note_by_id for k in clip["note_ids"])
                ]
                noop_bound = lambda _payload: None
                pvl_res = analyze_polyphonic_voice_leading(local_clips, resolved, validated_opts, noop_bound)
                pvl_clip = pvl_res["clips"][0]
                summary_metrics["total_l1_semitones"] = pvl_clip["total_l1_semitones"]
                summary_metrics["transition_count"] = pvl_clip["transition_count"]
                vv_res = analyze_vertical_voicing(local_clips, resolved, validated_opts, noop_bound)
                vv_clip = vv_res["clips"][0]
                summary_metrics["low_interval_observation_count"] = sum(
                    len(sl.get("low_interval_observations", [])) for sl in vv_clip["slices"]
                )
                if "melody_harmony_relation" in analyses_req:
                    mhr_res = analyze_melody_harmony_relation(local_clips, resolved, validated_opts, noop_bound)
                    summary_metrics["melody_harmony_summary"] = mhr_res["clips"][0]["summary"]

            candidates_out.append(
                {
                    "variant_label": variant_label,
                    "voicing_profile": prof,
                    "alt_voicing_rule": eff_alt,
                    "material": mat_handle,
                    "generated_note_count": len(generated_notes),
                    "abstained_spans": abstained_spans,
                    "measurements": summary_metrics,
                }
            )

        proposal_record = {
            "schema": SCHEMA,
            "proposal_id": identifier("vprop", {"request_id": request_id, "label": label}),
            "label": label,
            "progression": prog_handle,
            "span_qn": [qn(s0), qn(s1)],
            "no_addition": mel_handle,
            "candidates": candidates_out,
            "coverage": {
                "basis": "symbolic_deterministic",
                "listening": "not_performed",
                "winner_selected": False,
            },
        }
        prop_handle = put_record(proposal_record, store_root)
        return receipt(
            artifacts={"proposal": prop_handle},
            coverage=proposal_record["coverage"],
            proposal_id=proposal_record["proposal_id"],
            candidate_count=len(candidates_out),
            no_addition=mel_handle,
            candidates=candidates_out,
        )

    return run_request(store_root, request_id, "harmony_voicing_propose", {"definition": definition}, work)
