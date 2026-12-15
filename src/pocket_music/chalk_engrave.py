# SPDX-License-Identifier: AGPL-3.0-only
"""Beat-adaptive MDL rhythmic quantization, grand-staff DP splitting, harmonic spelling,
and publication-grade engraving into pocket.aural-score/v1 for Chalk.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from .aural_score import drum_display_pitch
from .chalk_dsp import NoteCandidate
from .errors import PocketError
from .harmony_model import (
    chord_pitch_classes,
    midi_to_written_pitch,
    pitch_class,
    transpose_pitch_class_spelling,
    transpose_written_pitch,
    validate_key_context,
    validate_structured_chord,
)

# Readable single-notehead / single-rest durations in quarter notes (zero triple-dots)
READABLE_DURS: tuple[Fraction, ...] = (
    Fraction(4, 1),  # whole
    Fraction(3, 1),  # dotted half
    Fraction(2, 1),  # half
    Fraction(3, 2),  # dotted quarter
    Fraction(1, 1),  # quarter
    Fraction(3, 4),  # dotted eighth
    Fraction(1, 2),  # eighth
    Fraction(3, 8),  # dotted 16th
    Fraction(1, 4),  # 16th
    Fraction(1, 8),  # 32nd
)
READABLE_SET = frozenset(READABLE_DURS)

_MAJ_FIFTHS_TONIC = {
    -7: ("C", -1), -6: ("G", -1), -5: ("D", -1), -4: ("A", -1), -3: ("E", -1), -2: ("B", -1), -1: ("F", 0),
    0: ("C", 0), 1: ("G", 0), 2: ("D", 0), 3: ("A", 0), 4: ("E", 0), 5: ("B", 0), 6: ("F", 1), 7: ("C", 1),
}
_MIN_FIFTHS_TONIC = {
    -7: ("A", -1), -6: ("E", -1), -5: ("B", -1), -4: ("F", 0), -3: ("C", 0), -2: ("G", 0), -1: ("D", 0),
    0: ("A", 0), 1: ("E", 0), 2: ("B", 0), 3: ("F", 1), 4: ("C", 1), 5: ("G", 1), 6: ("D", 1), 7: ("A", 1),
}


@dataclass
class QuantizedNote:
    onset_qn: Fraction
    duration_qn: Fraction
    midi_note: int
    velocity: int
    start_frame: int
    end_frame: int
    confidence: float
    stem_id: str
    is_drum: bool = False
    tuplet: tuple[int, int] | None = None
    staff: int = 1


def frame_to_qn(frame: int, tempo_map: list[tuple[Fraction, Fraction]], sr: int, origin_frame: int = 0) -> Fraction:
    """Convert integer source frame to exact rational quarter notes along piecewise-constant tempo_map."""
    target_sec = Fraction(frame - origin_frame, sr)
    if target_sec <= 0:
        return Fraction(0)
    acc = Fraction(0)
    for idx, (s_qn, bpm) in enumerate(tempo_map):
        if idx + 1 < len(tempo_map):
            nxt = tempo_map[idx + 1][0]
            seg_sec = (nxt - s_qn) * Fraction(60) / bpm
            if target_sec <= acc + seg_sec:
                return s_qn + (target_sec - acc) * bpm / Fraction(60)
            acc += seg_sec
        else:
            return s_qn + (target_sec - acc) * bpm / Fraction(60)
    return Fraction(0)


def qn_to_sec(target_qn: Fraction, tempo_map: list[tuple[Fraction, Fraction]]) -> float:
    sec = Fraction(0)
    for idx, (s_qn, bpm) in enumerate(tempo_map):
        if target_qn <= s_qn:
            break
        nxt = tempo_map[idx + 1][0] if idx + 1 < len(tempo_map) else target_qn
        seg_end = min(target_qn, nxt)
        if seg_end > s_qn:
            sec += (seg_end - s_qn) * Fraction(60) / bpm
    return float(sec)


def _cluster_chord_onsets(
    raw_notes: list[tuple[NoteCandidate, float, float]], cluster_qn: float = 0.075
) -> list[tuple[NoteCandidate, float, float]]:
    if len(raw_notes) <= 1:
        return raw_notes
    ordered = sorted(raw_notes, key=lambda x: x[1])
    out = []
    i = 0
    while i < len(ordered):
        j = i + 1
        while j < len(ordered) and (ordered[j][1] - ordered[i][1]) <= cluster_qn:
            j += 1
        grp = ordered[i:j]
        if len(grp) > 1 and len({g[0].midi_note for g in grp}) == len(grp):
            med_on = sorted(g[1] for g in grp)[len(grp) // 2]
            for n, _, off in grp:
                out.append((n, med_on, max(off, med_on + 0.1)))
        else:
            out.extend(grp)
        i = j
    return out


def _dedup_same_pitch_overlaps(qnotes: list[QuantizedNote]) -> list[QuantizedNote]:
    by_pitch: dict[int, list[QuantizedNote]] = defaultdict(list)
    for q in qnotes:
        by_pitch[q.midi_note].append(q)
    cleaned: list[QuantizedNote] = []
    for items in by_pitch.values():
        items.sort(key=lambda x: (x.onset_qn, -x.confidence))
        kept: list[QuantizedNote] = []
        for it in items:
            if kept and kept[-1].onset_qn == it.onset_qn:
                if it.confidence > kept[-1].confidence:
                    kept[-1] = it
                continue
            if kept and kept[-1].onset_qn + kept[-1].duration_qn > it.onset_qn:
                new_dur = it.onset_qn - kept[-1].onset_qn
                if new_dur > 0:
                    kept[-1].duration_qn = new_dur
                else:
                    continue
            kept.append(it)
        cleaned.extend(kept)
    # Also ensure performed raw frame spans for identical MIDI notes never overlap (required by SMF export)
    by_pitch_frames: dict[int, list[QuantizedNote]] = defaultdict(list)
    for q in cleaned:
        by_pitch_frames[q.midi_note].append(q)
    for items in by_pitch_frames.values():
        items.sort(key=lambda x: (x.start_frame, x.onset_qn))
        for idx_f in range(len(items) - 1):
            cur_n, nxt_n = items[idx_f], items[idx_f + 1]
            if cur_n.start_frame >= nxt_n.start_frame:
                nxt_n.start_frame = cur_n.start_frame + 16
                if nxt_n.end_frame <= nxt_n.start_frame:
                    nxt_n.end_frame = nxt_n.start_frame + 64
            if cur_n.end_frame > nxt_n.start_frame:
                cur_n.end_frame = max(cur_n.start_frame + 1, nxt_n.start_frame)
    cleaned.sort(key=lambda x: (x.onset_qn, x.midi_note))
    return cleaned


def _snap_realbook_swing(beat_f: float) -> tuple[Fraction, float]:
    """Snap a beat position onto Real-Book written 8ths: beat -> 0, swung offbeat (0.34..0.82) -> 1/2.

    Returns (written_qn, performed_target_beat_for_residual).
    """
    bf = math.floor(beat_f + 0.18)
    frac = beat_f - bf
    if frac < 0.34:
        return Fraction(bf, 1), float(bf)
    if frac < 0.82:
        return Fraction(bf, 1) + Fraction(1, 2), float(bf) + (2.0 / 3.0)
    return Fraction(bf + 1, 1), float(bf + 1)


def quantize_notes_mdl(
    notes: list[NoteCandidate],
    tempo_map: list[tuple[Fraction, Fraction]],
    sr: int,
    total_qn: Fraction,
    *,
    origin_frame: int = 0,
    onset_shift_qn: Fraction = Fraction(0),
    allow_triplets: bool = True,
    legato_snap_qn: float = 0.24,
    is_monophonic: bool = False,
    is_drums: bool = False,
    single_voice_chords: bool = False,
    grid_feel: str = "auto",  # "auto" | "straight_8th" | "straight_16th" | "swing" | "compound_triplet"
    swing_notation: str = "unequal_tuplet",  # "unequal_tuplet" | "tied_triplet" | "realbook_eighth"
) -> tuple[list[QuantizedNote], dict[str, Any]]:
    """Per-beat MDL grid quantizer with feel-aware restraint between binary {1, 2, 4} and ternary {3} subdivisions."""
    if not notes:
        return [], {"beat_grids": {}, "rms_onset_residual_ms": 0.0, "triplet_beats": 0, "grid_feel": grid_feel}

    use_realbook_swing = (grid_feel in ("swing", "compound_triplet")) and (swing_notation == "realbook_eighth")
    # Convert exact frame times relative to origin_frame (preserving negative pickup times before Bar 1!)
    primary_bpm = float(tempo_map[0][1])
    raw = []
    for n in notes:
        if n.start_frame < origin_frame:
            on_f = ((n.start_frame - origin_frame) / float(sr)) * primary_bpm / 60.0
        else:
            on_f = float(frame_to_qn(n.start_frame, tempo_map, sr, origin_frame))
        if n.end_frame < origin_frame:
            off_f = ((n.end_frame - origin_frame) / float(sr)) * primary_bpm / 60.0
        else:
            off_f = float(frame_to_qn(n.end_frame, tempo_map, sr, origin_frame))
        raw.append((n, on_f, max(on_f + 0.05, off_f)))
    # Drop sub-grid micro-blips on pitched parts (likely transient/bleed artifacts) when real notes exist
    if not is_drums and len(raw) > 4:
        filtered = [row for row in raw if (row[2] - row[1]) >= 0.12 or row[0].confidence >= 0.85]
        if filtered:
            raw = filtered
    if not is_monophonic:
        raw = _cluster_chord_onsets(raw, cluster_qn=0.075)

    n_beats = max(1, math.ceil(float(total_qn)))
    beat_onsets: dict[int, list[float]] = defaultdict(list)
    for _, on_f, _ in raw:
        if on_f + float(onset_shift_qn) < -0.18:
            continue
        b = math.floor(on_f + 0.08)
        beat_onsets[b].append(on_f)

    # Feel-aware subdivision candidates & complexity penalties (in squared-quarter-note units).
    # For pitched parts with >= 10 notes, verify that real 16th-note onsets exist before unlocking sub=4
    # so slow-attack or slightly jittery quarter/8th melodies never degenerate into 16th-rest syncopation!
    all_ons = [x for ons in beat_onsets.values() for x in ons]
    allow_16th = True
    if not is_drums and len(all_ons) >= 10 and grid_feel in ("straight_8th", "straight_16th"):
        n_16 = sum(1 for x in all_ons if (0.17 <= (x % 1.0) <= 0.33) or (0.67 <= (x % 1.0) <= 0.83))
        min_ratio = 0.24 if grid_feel == "straight_8th" else 0.18
        allow_16th = (n_16 >= 4) and ((n_16 / len(all_ons)) >= min_ratio)

    if use_realbook_swing:
        candidates = [(1, 0.0), (2, 0.0020)]
    elif grid_feel == "straight_8th":
        candidates = [(1, 0.0), (2, 0.0030), (4, 0.0180)] if allow_16th else [(1, 0.0), (2, 0.0030)]
    elif grid_feel == "straight_16th":
        candidates = [(1, 0.0), (2, 0.0030), (4, 0.0100)] if allow_16th else [(1, 0.0), (2, 0.0030)]
    elif grid_feel in ("swing", "compound_triplet"):
        candidates = [(1, 0.0), (3, 0.0025)] if allow_triplets else [(1, 0.0), (2, 0.0020)]
    else:
        candidates = [(1, 0.0), (2, 0.0006), (4, 0.0024)]
        if allow_triplets and not is_drums:
            candidates.append((3, 0.0016))

    beat_grid: dict[int, int] = {}
    for b in sorted(set(range(n_beats)) | set(beat_onsets.keys())):
        ons = beat_onsets.get(b, [])
        if not ons:
            beat_grid[b] = 1
            continue
        if use_realbook_swing:
            # Real-Book swing writes normal 1- or 2-note swung beats as straight 8ths (sub=2),
            # while PRESERVING genuine 3-note eighth-note triplets (sub=3) when a beat has 3 distinct
            # onsets or a clear middle-triplet onset (~1/3 beat) alongside triplet neighbors!
            is_true_triplet = False
            if allow_triplets and not is_drums and b >= 0:
                s_ons = sorted(ons)
                distinct: list[float] = []
                for x in s_ons:
                    if not distinct or (x - distinct[-1]) >= 0.14:
                        distinct.append(x)
                in_beat = [x - b for x in distinct if -0.10 <= (x - b) < 0.92]
                has_mid_trip = any(0.24 <= f <= 0.44 for f in in_beat)
                if len(in_beat) >= 3 and has_mid_trip:
                    err_trip = sum(min(abs(f - 0.0), abs(f - 1.0 / 3.0), abs(f - 2.0 / 3.0)) ** 2 for f in in_beat)
                    err_swg = sum(min(abs(f - 0.0), abs(f - 2.0 / 3.0)) ** 2 for f in in_beat)
                    if err_trip < err_swg * 0.65:
                        is_true_triplet = True
            beat_grid[b] = 3 if is_true_triplet else 2
            continue
        best_sub = 3 if grid_feel in ("swing", "compound_triplet") and allow_triplets else 2
        best_cost = float("inf")
        for sub, pen in candidates:
            if sub == 3 and not any(round(x * 3) % 3 != 0 for x in ons):
                continue
            err_sq = sum((x - round(x * sub) / sub) ** 2 for x in ons)
            cost = err_sq + pen
            if cost < best_cost:
                best_cost = cost
                best_sub = sub
        beat_grid[b] = best_sub

    snapped: list[tuple[NoteCandidate, Fraction, float, int]] = []
    onset_errs_ms: list[float] = []
    for n, on_f, off_f in raw:
        if use_realbook_swing:
            b_chk = math.floor(on_f + 0.10)
            if beat_grid.get(b_chk, 2) == 3:
                on_rel_q = Fraction(round(on_f * 3), 3)
                on_q = on_rel_q + onset_shift_qn
                if on_q < 0 or on_q >= total_qn:
                    continue
                err_sec = abs((float(on_rel_q) - on_f) * 60.0 / primary_bpm)
                onset_errs_ms.append(err_sec * 1000.0)
                if math.floor(off_f - 0.02) == b_chk:
                    off_rel_f = float(Fraction(round(off_f * 3), 3))
                else:
                    off_rel_q, _ = _snap_realbook_swing(off_f)
                    off_rel_f = float(off_rel_q)
                snapped.append((n, on_q, off_rel_f, 3))
            else:
                on_rel_q, perf_target_b = _snap_realbook_swing(on_f)
                on_q = on_rel_q + onset_shift_qn
                if on_q < 0 or on_q >= total_qn:
                    continue
                err_sec = abs((perf_target_b - on_f) * 60.0 / primary_bpm)
                onset_errs_ms.append(err_sec * 1000.0)
                # Map off_f into Real-Book written beats cleanly too (Bar-1 relative)
                off_rel_q, _ = _snap_realbook_swing(off_f)
                snapped.append((n, on_q, float(off_rel_q), 2))
        else:
            if on_f + float(onset_shift_qn) < -0.15:
                continue
            b = math.floor(on_f + 0.08)
            sub = beat_grid.get(b, 2)
            on_rel_q = Fraction(round(on_f * sub), sub)
            on_q = on_rel_q + onset_shift_qn
            if on_q < 0:
                on_q = Fraction(0)
            if on_q >= total_qn:
                continue
            err_sec = abs((float(on_q - onset_shift_qn) - on_f) * 60.0 / primary_bpm)
            onset_errs_ms.append(err_sec * 1000.0)
            snapped.append((n, on_q, off_f, sub))

    rms_err_ms = round(math.sqrt(sum(e * e for e in onset_errs_ms) / max(1, len(onset_errs_ms))), 2)
    diag = {
        "beat_grids": {str(k): v for k, v in beat_grid.items() if k in beat_onsets},
        "rms_onset_residual_ms": rms_err_ms,
        "triplet_beats": sum(1 for v in beat_grid.values() if v == 3),
        "grid_feel": grid_feel,
    }

    if is_drums:
        # Quantize drum hits into clean readable durations (to next hit in the same limb group,
        # capped at 1 beat / quarter note) so percussion staves avoid 16th+dotted-8th rest clutter.
        foot_notes = {35, 36, 44}
        limb_onsets: dict[str, list[Fraction]] = {"feet": [], "hands": []}
        for n, on_q, _, _ in snapped:
            limb = "feet" if n.midi_note in foot_notes else "hands"
            limb_onsets[limb].append(on_q)
        next_limb_onset: dict[str, dict[Fraction, Fraction]] = {}
        for limb, ons in limb_onsets.items():
            uniq = sorted(set(ons))
            next_limb_onset[limb] = {
                uo: (uniq[idx + 1] if idx + 1 < len(uniq) else total_qn)
                for idx, uo in enumerate(uniq)
            }
        q_drums: list[QuantizedNote] = []
        for n, on_q, _, on_sub in snapped:
            limb = "feet" if n.midi_note in foot_notes else "hands"
            nxt = next_limb_onset[limb].get(on_q, total_qn)
            # Keep drum hit durations within one beat and snapped to clean readable values
            beat_end = Fraction(math.floor(float(on_q)) + 1, 1)
            gap = min(nxt, beat_end, total_qn) - on_q
            if gap <= 0:
                gap = min(total_qn - on_q, Fraction(1, max(2, on_sub)))
            # Choose largest readable duration <= gap (preferring quarter/eighth/16th/triplet-8th)
            if on_q.denominator == 3 or on_sub == 3:
                dur = Fraction(2, 3) if gap >= Fraction(2, 3) else Fraction(1, 3)
                tup_d: tuple[int, int] | None = (3, 2)
            else:
                dur = Fraction(1, 4)
                for cand_d in (Fraction(1, 1), Fraction(1, 2), Fraction(1, 4)):
                    if cand_d <= gap:
                        dur = cand_d
                        break
                tup_d = None
            if on_q + dur > total_qn:
                dur = total_qn - on_q
            if dur > 0:
                q_drums.append(
                    QuantizedNote(
                        on_q,
                        dur,
                        n.midi_note,
                        n.velocity,
                        n.start_frame,
                        n.end_frame,
                        n.confidence,
                        n.stem_id,
                        is_drum=True,
                        tuplet=tup_d,
                    )
                )
        return _dedup_same_pitch_overlaps(q_drums), diag

    snapped.sort(key=lambda x: (x[1], x[0].midi_note))
    unique_onsets = sorted({x[1] for x in snapped})
    next_onset_map: dict[Fraction, Fraction | None] = {
        uo: (unique_onsets[idx + 1] if idx + 1 < len(unique_onsets) else total_qn)
        for idx, uo in enumerate(unique_onsets)
    }

    q_out: list[QuantizedNote] = []
    for n, on_q, off_rel, on_sub in snapped:
        b_end = math.floor(off_rel - 0.02)
        end_sub = beat_grid.get(b_end, 2)
        if on_sub == 3 and math.floor(float(on_q - onset_shift_qn)) == b_end:
            end_sub = 3
        nxt = next_onset_map.get(on_q)
        # Never let an acoustic note release carve a 16th-note rest when neither this note nor the next is a 16th!
        if end_sub == 4 and on_sub <= 2 and (nxt is None or nxt.denominator <= 2):
            end_sub = 2
        cand_end = Fraction(round(off_rel * end_sub), end_sub) + onset_shift_qn
        if nxt is not None and nxt > on_q:
            raw_end_score = off_rel + float(onset_shift_qn)
            gap = float(nxt) - raw_end_score
            span = float(nxt - on_q)
            fill_ratio = (raw_end_score - float(on_q)) / max(span, 1e-6)
            # Close small acoustic decay gaps (either within legato_snap_qn OR filling >=62% of a <=1-beat span)
            # while preserving genuinely staccato notes (<55% fill) with crisp rests!
            if -0.10 <= gap <= legato_snap_qn or (span <= 1.05 and fill_ratio >= 0.62 and gap >= -0.10):
                cand_end = nxt
        cand_end = min(total_qn, cand_end)
        if cand_end <= on_q:
            cand_end = min(total_qn, on_q + Fraction(1, on_sub))
        if cand_end <= on_q:
            continue
        tup = (3, 2) if (on_sub == 3 or on_q.denominator == 3 or (cand_end - on_q).denominator == 3) else None
        q_out.append(
            QuantizedNote(
                onset_qn=on_q,
                duration_qn=cand_end - on_q,
                midi_note=n.midi_note,
                velocity=n.velocity,
                start_frame=n.start_frame,
                end_frame=n.end_frame,
                confidence=n.confidence,
                stem_id=n.stem_id,
                tuplet=tup,
            )
        )

    if not is_monophonic:
        by_on: dict[Fraction, list[QuantizedNote]] = defaultdict(list)
        for q in q_out:
            by_on[q.onset_qn].append(q)
        for on_q, grp in by_on.items():
            if len(grp) > 1:
                durs = [g.duration_qn for g in grp]
                if max(durs) - min(durs) <= Fraction(1, 3):
                    med_dur = sorted(durs)[len(durs) // 2]
                    for g in grp:
                        g.duration_qn = med_dur
                elif on_q == unique_onsets[-1] and max(durs) - min(durs) <= max(durs) * Fraction(1, 3):
                    # Unify natural decay spread on a final sustained chord
                    max_dur = max(durs)
                    for g in grp:
                        g.duration_qn = max_dur

    # Enforce per-beat binary-vs-ternary purity: no beat may mix denominator-3 and binary-subdivision cuts.
    for q in q_out:
        end_q = min(total_qn, q.onset_qn + q.duration_qn)
        rel_end = end_q - onset_shift_qn
        b_end = math.floor(float(rel_end))
        if rel_end > Fraction(b_end) and b_end in beat_grid:
            sub_e = beat_grid[b_end]
            is_trip_beat = sub_e == 3
            end_is_trip = rel_end.denominator % 3 == 0
            if is_trip_beat != end_is_trip:
                snapped_end = min(total_qn, Fraction(round(float(rel_end) * sub_e), sub_e) + onset_shift_qn)
                if snapped_end <= q.onset_qn:
                    snapped_end = min(total_qn, Fraction(b_end + 1) + onset_shift_qn)
                if snapped_end > q.onset_qn:
                    q.duration_qn = snapped_end - q.onset_qn
        q.tuplet = (
            (3, 2)
            if (q.onset_qn.denominator % 3 == 0 or (q.onset_qn + q.duration_qn).denominator % 3 == 0)
            else None
        )

    if is_monophonic and q_out:
        # Enforce strict single-voice monophony after quantization so monophonic staves never spawn
        # a second voice filled with floating whole-bar rests.
        by_on_m: dict[Fraction, list[QuantizedNote]] = defaultdict(list)
        for q in q_out:
            by_on_m[q.onset_qn].append(q)
        mono_list: list[QuantizedNote] = []
        for on_q in sorted(by_on_m):
            best = max(by_on_m[on_q], key=lambda x: (x.confidence, x.duration_qn, x.midi_note))
            mono_list.append(best)
        for idx_m in range(len(mono_list) - 1):
            cur_m, nxt_m = mono_list[idx_m], mono_list[idx_m + 1]
            max_dur = nxt_m.onset_qn - cur_m.onset_qn
            if cur_m.duration_qn > max_dur:
                cur_m.duration_qn = max_dur
                cur_m.tuplet = (
                    (3, 2)
                    if (cur_m.onset_qn.denominator % 3 == 0 or (cur_m.onset_qn + cur_m.duration_qn).denominator % 3 == 0)
                    else None
                )
        q_out = [m for m in mono_list if m.duration_qn > 0]
    elif single_voice_chords and q_out:
        # Keep chordal comping parts on one clean staff voice (unified chord durations, non-overlapping blocks).
        by_on_c: dict[Fraction, list[QuantizedNote]] = defaultdict(list)
        for q in q_out:
            by_on_c[q.onset_qn].append(q)
        ordered_ons = sorted(by_on_c)
        chord_list: list[QuantizedNote] = []
        for idx_c, on_q in enumerate(ordered_ons):
            grp = by_on_c[on_q]
            durs = sorted(g.duration_qn for g in grp)
            unified = durs[len(durs) // 2]
            if idx_c + 1 < len(ordered_ons):
                unified = min(unified, ordered_ons[idx_c + 1] - on_q)
            if unified <= 0:
                continue
            seen_p: set[int] = set()
            for g in sorted(grp, key=lambda x: (-x.confidence, x.midi_note)):
                if g.midi_note in seen_p:
                    continue
                seen_p.add(g.midi_note)
                g.duration_qn = unified
                g.tuplet = (
                    (3, 2)
                    if (g.onset_qn.denominator % 3 == 0 or (g.onset_qn + g.duration_qn).denominator % 3 == 0)
                    else None
                )
                chord_list.append(g)
        q_out = chord_list

    return _dedup_same_pitch_overlaps(q_out), diag


def assign_grand_staff_dp(qnotes: list[QuantizedNote], split_midi: int = 60) -> list[QuantizedNote]:
    """Assign piano notes to staff=1 (treble) or staff=2 (bass) using hand-span, register & continuity costs."""
    if not qnotes:
        return qnotes
    by_on: dict[Fraction, list[QuantizedNote]] = defaultdict(list)
    for q in qnotes:
        by_on[q.onset_qn].append(q)
    prev_rh, prev_lh = 67.0, 48.0
    for on_q in sorted(by_on):
        grp = sorted(by_on[on_q], key=lambda x: x.midi_note)
        best_k = 0
        best_cost = float("inf")
        for k in range(len(grp) + 1):
            lh, rh = grp[:k], grp[k:]
            cost = 0.0
            if len(lh) > 1 and (lh[-1].midi_note - lh[0].midi_note) > 12:
                cost += (lh[-1].midi_note - lh[0].midi_note - 12) * 8.0
            if len(rh) > 1 and (rh[-1].midi_note - rh[0].midi_note) > 12:
                cost += (rh[-1].midi_note - rh[0].midi_note - 12) * 8.0
            for n in lh:
                if n.midi_note >= split_midi:
                    cost += (n.midi_note - split_midi + 1) * 2.5
                cost += abs(n.midi_note - prev_lh) * 0.18
            for n in rh:
                if n.midi_note < split_midi:
                    cost += (split_midi - n.midi_note) * 2.5
                cost += abs(n.midi_note - prev_rh) * 0.18
            if lh and rh and {n.duration_qn for n in lh}.isdisjoint({n.duration_qn for n in rh}):
                cost -= 2.0
            if cost < best_cost:
                best_cost, best_k = cost, k
        lh, rh = grp[:best_k], grp[best_k:]
        for n in lh:
            n.staff = 2
        for n in rh:
            n.staff = 1
        if lh:
            prev_lh = sum(n.midi_note for n in lh) / len(lh)
        if rh:
            prev_rh = sum(n.midi_note for n in rh) / len(rh)
    return qnotes


def _decompose_binary_span(
    lo: Fraction, hi: Fraction, bar_start: Fraction, bar_dur: Fraction, beats: int, beat_type: int
) -> list[tuple[Fraction, Fraction]]:
    dur = hi - lo
    if dur <= 0:
        return []
    if beats == 4 and beat_type == 4 and bar_dur == Fraction(4):
        mid = bar_start + Fraction(2)
        if lo < mid < hi and not (lo == bar_start and dur in (Fraction(3), Fraction(4))):
            return _decompose_binary_span(lo, mid, bar_start, bar_dur, beats, beat_type) + _decompose_binary_span(
                mid, hi, bar_start, bar_dur, beats, beat_type
            )
    if dur in READABLE_SET:
        rel_lo = lo - bar_start
        if dur >= Fraction(1) and rel_lo.denominator > 2:
            next_beat = bar_start + Fraction(math.floor(float(rel_lo)) + 1)
            if lo < next_beat < hi:
                return _decompose_binary_span(lo, next_beat, bar_start, bar_dur, beats, beat_type) + _decompose_binary_span(
                    next_beat, hi, bar_start, bar_dur, beats, beat_type
                )
        return [(lo, hi)]
    rel_lo = lo - bar_start
    next_beat = bar_start + Fraction(math.floor(float(rel_lo)) + 1)
    if lo < next_beat < hi and (next_beat - lo) in READABLE_SET:
        return [(lo, next_beat)] + _decompose_binary_span(next_beat, hi, bar_start, bar_dur, beats, beat_type)
    for atom in READABLE_DURS:
        if atom < dur:
            return [(lo, lo + atom)] + _decompose_binary_span(lo + atom, hi, bar_start, bar_dur, beats, beat_type)
    return [(lo, hi)]


def _split_non_triplet_atoms(lo: Fraction, hi: Fraction, measures: list[dict]) -> list[tuple[Fraction, Fraction]]:
    out: list[tuple[Fraction, Fraction]] = []
    for m in measures:
        m0 = m["start_qn"]
        m1 = m0 + m["duration_qn"]
        a, b = max(lo, m0), min(hi, m1)
        if a < b:
            out.extend(_decompose_binary_span(a, b, m0, m["duration_qn"], m["beats"], m["beat_type"]))
    return out


def _fifths_to_key_context(ks: dict) -> dict:
    mode = ks.get("mode", "major")
    fifths = int(ks.get("fifths", 0))
    if mode == "none":
        return validate_key_context({"tonic": {"step": "C", "alter": 0}, "mode": "atonal_none"})
    step, alter = (_MIN_FIFTHS_TONIC if mode == "minor" else _MAJ_FIFTHS_TONIC)[fifths]
    return validate_key_context({"tonic": {"step": step, "alter": alter}, "mode": mode})


_STEP_BASE = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
# Standard diatonic (diatonic_step_delta, chromatic_semitone_delta) intervals per chord quality
_CHORD_QUALITY_INTERVALS: dict[str, tuple[tuple[int, int], ...]] = {
    "maj": ((0, 0), (2, 4), (4, 7)),
    "min": ((0, 0), (2, 3), (4, 7)),
    "dim": ((0, 0), (2, 3), (4, 6)),
    "aug": ((0, 0), (2, 4), (4, 8)),
    "sus2": ((0, 0), (1, 2), (4, 7)),
    "sus4": ((0, 0), (3, 5), (4, 7)),
    "5": ((0, 0), (4, 7)),
    "6": ((0, 0), (2, 4), (4, 7), (5, 9)),
    "m6": ((0, 0), (2, 3), (4, 7), (5, 9)),
    "maj7": ((0, 0), (2, 4), (4, 7), (6, 11)),
    "m7": ((0, 0), (2, 3), (4, 7), (6, 10)),
    "7": ((0, 0), (2, 4), (4, 7), (6, 10)),
    "m7b5": ((0, 0), (2, 3), (4, 6), (6, 10)),
    "dim7": ((0, 0), (2, 3), (4, 6), (6, 9)),
    "m_maj7": ((0, 0), (2, 3), (4, 7), (6, 11)),
    "aug7": ((0, 0), (2, 4), (4, 8), (6, 10)),
    "aug_maj7": ((0, 0), (2, 4), (4, 8), (6, 11)),
    "7sus4": ((0, 0), (3, 5), (4, 7), (6, 10)),
    "7sus2": ((0, 0), (1, 2), (4, 7), (6, 10)),
    "7alt": ((0, 0), (2, 4), (6, 10)),
}
_WHITE_KEY_NORMALIZE: dict[tuple[str, int], tuple[str, int]] = {
    ("C", -1): ("B", 0),
    ("F", -1): ("E", 0),
    ("E", 1): ("F", 0),
    ("B", 1): ("C", 0),
}


def _spelling_to_written_pitch(step: str, alter: int, midi_note: int) -> dict | None:
    if alter < -2 or alter > 2:
        return None
    octave = (midi_note - _STEP_BASE[step] - alter) // 12 - 1
    if 0 <= octave <= 9:
        return {"step": step, "alter": alter, "octave": octave}
    return None


def spell_note_in_context(
    midi_note: int,
    *,
    key_context: dict,
    chord: dict | None = None,
    prefer_sharp: bool | None = None,
    key_fifths: int = 0,
) -> dict:
    """Spell a concert MIDI note using active chord tones, key signature, and melodic direction."""
    pc = midi_note % 12
    # 1. If an active structured chord contains this pitch class, spell via exact diatonic interval from root!
    if chord is not None and chord.get("kind") == "chord":
        try:
            validated = validate_structured_chord(chord)
            pcs = chord_pitch_classes(validated)
            if pc in pcs:
                root_sp = validated["root"]
                if pitch_class(root_sp) == pc:
                    wp = _spelling_to_written_pitch(root_sp["step"], root_sp["alter"], midi_note)
                    if wp is not None:
                        return wp
                if validated.get("bass") is not None and pitch_class(validated["bass"]) == pc:
                    bass_sp = validated["bass"]
                    wp = _spelling_to_written_pitch(bass_sp["step"], bass_sp["alter"], midi_note)
                    if wp is not None:
                        return wp
                root_pc = pitch_class(root_sp)
                iv = (pc - root_pc) % 12
                for d_step, d_semi in _CHORD_QUALITY_INTERVALS.get(validated["quality"], ()):
                    if d_semi % 12 == iv:
                        try:
                            tone_sp = transpose_pitch_class_spelling(root_sp, d_step, d_semi)
                            # Avoid awkward white-key enharmonic unless key itself is extreme
                            st, al = tone_sp["step"], tone_sp["alter"]
                            if abs(key_fifths) < 6 and (st, al) in _WHITE_KEY_NORMALIZE:
                                st, al = _WHITE_KEY_NORMALIZE[(st, al)]
                            wp = _spelling_to_written_pitch(st, al, midi_note)
                            if wp is not None:
                                return wp
                        except PocketError:
                            pass
        except PocketError:
            pass

    # 2. Key-context canonical diatonic spelling
    base_wp = midi_to_written_pitch(midi_note, key_context)
    # 3. Avoid white-key enharmonics (Cb/Fb/E#/B#) in normal keys (|fifths| < 6)
    if abs(key_fifths) < 6 and (base_wp["step"], base_wp["alter"]) in _WHITE_KEY_NORMALIZE:
        st, al = _WHITE_KEY_NORMALIZE[(base_wp["step"], base_wp["alter"])]
        wp = _spelling_to_written_pitch(st, al, midi_note)
        if wp is not None:
            return wp
    # 4. For chromatic accidentals in neutral/atonal context, optionally break ties by melodic direction
    if prefer_sharp and base_wp["alter"] < 0 and key_context["mode"] == "atonal_none":
        alt_map = {1: ("C", 1), 3: ("D", 1), 6: ("F", 1), 8: ("G", 1), 10: ("A", 1)}
        if pc in alt_map:
            wp = _spelling_to_written_pitch(alt_map[pc][0], alt_map[pc][1], midi_note)
            if wp is not None:
                return wp
    return base_wp


def _pair(f: Fraction) -> list[int]:
    return [f.numerator, f.denominator]


def build_score_from_parts(
    *,
    title: str,
    producer: str,
    source_meta: dict,
    tempo_map: list[tuple[Fraction, Fraction]],
    measures: list[dict],
    key_signature: dict,
    parts_spec: list[dict],
    harmony: list[dict] | None = None,
    rehearsals: list[dict] | None = None,
    selection: str = "selected",
    coverage: str = "complete",
    swing_notation: str = "unequal_tuplet",  # "unequal_tuplet" | "tied_triplet" | "realbook_eighth"
    provenance: dict | None = None,
) -> dict:
    """Engrave multi-part quantized notes into a schema-valid pocket.aural-score/v1 document."""
    if swing_notation not in ("unequal_tuplet", "tied_triplet", "realbook_eighth"):
        raise PocketError("swing_notation must be 'unequal_tuplet', 'tied_triplet', or 'realbook_eighth'")
    key_ctx = _fifths_to_key_context(key_signature)
    total_qn = measures[-1]["start_qn"] + measures[-1]["duration_qn"]
    max_frames = source_meta["frames"]

    score_tempo = [{"at_qn": _pair(at_qn), "us_per_quarter": round(Fraction(60_000_000) / bpm)} for at_qn, bpm in tempo_map]
    score_measures = [
        {
            "number": m["number"],
            "start_qn": _pair(m["start_qn"]),
            "duration_qn": _pair(m["duration_qn"]),
            "beats": m["beats"],
            "beat_type": m["beat_type"],
            "pickup": bool(m["pickup"]),
        }
        for m in measures
    ]

    # Lookup active harmony chord at any onset_qn for context-aware spelling
    harm_spans: list[tuple[Fraction, Fraction, dict]] = []
    for h in harmony or []:
        s0 = Fraction(*h["start_qn"]) if isinstance(h["start_qn"], list) else Fraction(h["start_qn"])
        d0 = Fraction(*h["duration_qn"]) if isinstance(h["duration_qn"], list) else Fraction(h["duration_qn"])
        harm_spans.append((s0, s0 + d0, h["chord"]))

    def _chord_at(pos: Fraction) -> dict | None:
        for s0, s1, ch in harm_spans:
            if s0 <= pos < s1:
                return ch
        return None

    score_parts = []
    for ps in parts_spec:
        pid = ps["id"]
        tc = int(ps.get("transpose_chromatic", 0))
        td = int(ps.get("transpose_diatonic", 0))
        clef_mode = ps.get("clef", "treble")
        qnotes: list[QuantizedNote] = list(ps["qnotes"])
        is_perc = bool(ps.get("percussion", False)) or clef_mode == "percussion"

        if is_perc:
            for q in qnotes:
                q.staff = 1
            staff_clefs = {1: "percussion"}
            tc, td = 0, 0
        elif clef_mode == "grand":
            qnotes = assign_grand_staff_dp(qnotes)
            if ps.get("single_voice_per_staff") and qnotes:
                cleaned_grand: list[QuantizedNote] = []
                for s_idx in (1, 2):
                    st_list = [q for q in qnotes if q.staff == s_idx]
                    by_on_s: dict[Fraction, list[QuantizedNote]] = defaultdict(list)
                    for q in st_list:
                        by_on_s[q.onset_qn].append(q)
                    ord_ons = sorted(by_on_s)
                    for idx_s, on_q in enumerate(ord_ons):
                        grp = by_on_s[on_q]
                        durs = sorted(g.duration_qn for g in grp)
                        uni = durs[len(durs) // 2]
                        if idx_s + 1 < len(ord_ons):
                            uni = min(uni, ord_ons[idx_s + 1] - on_q)
                        if uni <= 0:
                            continue
                        seen_p: set[int] = set()
                        for g in sorted(grp, key=lambda x: (-x.confidence, x.midi_note)):
                            if g.midi_note in seen_p:
                                continue
                            seen_p.add(g.midi_note)
                            g.duration_qn = uni
                            g.tuplet = (
                                (3, 2)
                                if (g.onset_qn.denominator % 3 == 0 or (g.onset_qn + g.duration_qn).denominator % 3 == 0)
                                else None
                            )
                            cleaned_grand.append(g)
                qnotes = _dedup_same_pitch_overlaps(cleaned_grand)
            staff_clefs = {1: "treble", 2: "bass"}
        elif clef_mode in ("bass", "alto", "tenor", "treble"):
            for q in qnotes:
                q.staff = 1
            staff_clefs = {1: clef_mode}
        else:
            for q in qnotes:
                q.staff = 1
            staff_clefs = {1: "treble"}

        voice_defs = []
        part_events = []
        part_notation = []
        ev_id_n = 0
        not_id_n = 0
        tup_id_n = 0

        for staff_num, clef_name in sorted(staff_clefs.items()):
            s_notes = [q for q in qnotes if q.staff == staff_num]
            if is_perc:
                # Standard published drum-set engraving: Voice 1 = Hands (cymbals/snare/toms),
                # Voice 2 = Feet (kick 35/36, pedal hi-hat 44). Fall back to 1 voice if only one group exists.
                foot_notes = {35, 36, 44}
                hand_notes = [q for q in s_notes if q.midi_note not in foot_notes]
                feet_notes = [q for q in s_notes if q.midi_note in foot_notes]
                limb_buckets = [b for b in (hand_notes, feet_notes) if b] or [[]]
                lanes = []
                for bucket in limb_buckets:
                    by_on_dur_b: dict[tuple[Fraction, Fraction], list[QuantizedNote]] = defaultdict(list)
                    for q in bucket:
                        by_on_dur_b[(q.onset_qn, q.duration_qn)].append(q)
                    grp_b = sorted(by_on_dur_b.items(), key=lambda x: (x[0][0], -x[0][1]))
                    sub_lanes: list[tuple[Fraction, list[tuple[Fraction, Fraction, list[QuantizedNote]]]]] = []
                    for (on_q, dur_q), grp in grp_b:
                        placed = False
                        for l_idx, (l_end, l_items) in enumerate(sub_lanes):
                            if on_q >= l_end:
                                l_items.append((on_q, dur_q, grp))
                                sub_lanes[l_idx] = (on_q + dur_q, l_items)
                                placed = True
                                break
                        if not placed:
                            sub_lanes.append((on_q + dur_q, [(on_q, dur_q, grp)]))
                    if not sub_lanes:
                        sub_lanes = [(Fraction(0), [])]
                    lanes.extend(sub_lanes)
            else:
                by_on_dur: dict[tuple[Fraction, Fraction], list[QuantizedNote]] = defaultdict(list)
                for q in s_notes:
                    by_on_dur[(q.onset_qn, q.duration_qn)].append(q)
                groups = sorted(by_on_dur.items(), key=lambda x: (x[0][0], -x[0][1]))

                lanes = []
                for (on_q, dur_q), grp in groups:
                    placed = False
                    for l_idx, (l_end, l_items) in enumerate(lanes):
                        if on_q >= l_end:
                            l_items.append((on_q, dur_q, grp))
                            lanes[l_idx] = (on_q + dur_q, l_items)
                            placed = True
                            break
                    if not placed:
                        lanes.append((on_q + dur_q, [(on_q, dur_q, grp)]))
                if not lanes:
                    lanes = [(Fraction(0), [])]

                # Order lanes top-to-bottom by average MIDI pitch so voice 1 is the upper voice
                lanes.sort(
                    key=lambda ln: -(
                        sum(q.midi_note for _, _, g in ln[1] for q in g) / max(1, sum(len(g) for _, _, g in ln[1]))
                    )
                )

            # Align triplet beat boundaries to Measure 1's beat phase (handles half-beat pickup measures cleanly!)
            first_full = next((m for m in measures if not m.get("pickup")), measures[0])
            m1_start = first_full["start_qn"]
            beat_phase = m1_start - Fraction(math.floor(float(m1_start)))

            for l_idx, (_, l_items) in enumerate(lanes, 1):
                vid = f"s{staff_num}_v{l_idx}"
                voice_defs.append({"id": vid, "staff": staff_num, "clef": clef_name})

                triplet_beats: set[int] = set()
                for on_q, dur_q, _ in l_items:
                    end_q = on_q + dur_q
                    if on_q.denominator % 3 == 0:
                        triplet_beats.add(math.floor(float(on_q - beat_phase)))
                    if end_q.denominator % 3 == 0:
                        triplet_beats.add(math.floor(float(end_q - beat_phase - Fraction(1, 1000))))

                beat_tup_id: dict[int, str] = {}
                for b in sorted(triplet_beats):
                    tup_id_n += 1
                    beat_tup_id[b] = f"tp{tup_id_n}"

                def _split_voice_span(
                    s0: Fraction,
                    s1: Fraction,
                    *,
                    _tbeats: set[int] = triplet_beats,
                    _btids: dict[int, str] = beat_tup_id,
                    _bphase: Fraction = beat_phase,
                ) -> list[tuple[Fraction, Fraction, dict | None]]:
                    out_atoms: list[tuple[Fraction, Fraction, dict | None]] = []
                    cur = s0
                    while cur < s1:
                        bf = math.floor(float(cur - _bphase))
                        if bf in _tbeats:
                            nxt_b = min(s1, _bphase + Fraction(bf + 1))
                            span = nxt_b - cur
                            # Clean unequal 3:2 swing tuplet (e.g., 2/3 QN quarter-triplet!) when enabled
                            if swing_notation == "unequal_tuplet" and span in (Fraction(1, 3), Fraction(2, 3)):
                                out_atoms.append((cur, nxt_b, {"id": _btids[bf], "actual": 3, "normal": 2}))
                            else:
                                t_cur = cur
                                while t_cur < nxt_b:
                                    t_nxt = min(nxt_b, t_cur + Fraction(1, 3))
                                    out_atoms.append((t_cur, t_nxt, {"id": _btids[bf], "actual": 3, "normal": 2}))
                                    t_cur = t_nxt
                            cur = nxt_b
                        else:
                            run_end = cur
                            while run_end < s1:
                                b_chk = math.floor(float(run_end - _bphase))
                                if b_chk in _tbeats:
                                    break
                                run_end = min(s1, _bphase + Fraction(b_chk + 1))
                            for seg_lo, seg_hi in _split_non_triplet_atoms(cur, run_end, measures):
                                out_atoms.append((seg_lo, seg_hi, None))
                            cur = run_end
                    return out_atoms

                def _emit_rest(
                    r0: Fraction,
                    r1: Fraction,
                    *,
                    _vid: str = vid,
                    _pnot: list[dict[str, Any]] = part_notation,
                    _splitter=_split_voice_span,
                ) -> None:
                    nonlocal not_id_n
                    for seg_lo, seg_hi, tup_obj in _splitter(r0, r1):
                        not_id_n += 1
                        row: dict[str, Any] = {
                            "id": f"n{not_id_n}",
                            "voice": _vid,
                            "start_qn": _pair(seg_lo),
                            "duration_qn": _pair(seg_hi - seg_lo),
                            "event_id": None,
                            "written_pitch": None,
                        }
                        if tup_obj is not None:
                            row["tuplet"] = dict(tup_obj)
                        _pnot.append(row)

                ordered_items = sorted(l_items, key=lambda x: x[0])
                cursor = Fraction(0)
                for idx_it, (on_q, dur_q, grp) in enumerate(ordered_items):
                    if on_q > cursor:
                        _emit_rest(cursor, on_q)
                    end_q = on_q + dur_q
                    active_chord = _chord_at(on_q)
                    next_midi = ordered_items[idx_it + 1][2][0].midi_note if idx_it + 1 < len(ordered_items) else None

                    ev_entries = []
                    for q in sorted(grp, key=lambda x: x.midi_note):
                        ev_id_n += 1
                        eid = f"e{ev_id_n}"
                        sf_i = max(0, min(max_frames - 2, q.start_frame))
                        ef_i = max(sf_i + 1, min(max_frames, q.end_frame))
                        part_events.append({
                            "id": eid,
                            "voice": vid,
                            "midi_note": q.midi_note,
                            "velocity": max(1, min(127, q.velocity)),
                            "start_frame": sf_i,
                            "end_frame": ef_i,
                        })
                        if is_perc:
                            written_wp = drum_display_pitch(q.midi_note)
                        else:
                            pref_sharp = (next_midi > q.midi_note) if next_midi is not None else None
                            concert_wp = spell_note_in_context(
                                q.midi_note,
                                key_context=key_ctx,
                                chord=active_chord,
                                prefer_sharp=pref_sharp,
                                key_fifths=int(key_signature.get("fifths", 0)),
                            )
                            written_wp = transpose_written_pitch(concert_wp, -td, -tc) if (tc or td) else concert_wp
                        ev_entries.append((eid, written_wp))

                    atoms = _split_voice_span(on_q, end_q)
                    for a_idx, (seg_lo, seg_hi, tup_obj) in enumerate(atoms):
                        tie = None
                        if len(atoms) > 1:
                            tie = "start" if a_idx == 0 else "stop" if a_idx == len(atoms) - 1 else "continue"
                        for eid, wp in ev_entries:
                            not_id_n += 1
                            row = {
                                "id": f"n{not_id_n}",
                                "voice": vid,
                                "start_qn": _pair(seg_lo),
                                "duration_qn": _pair(seg_hi - seg_lo),
                                "event_id": eid,
                                "written_pitch": wp,
                            }
                            if tie is not None:
                                row["tie"] = tie
                            if tup_obj is not None:
                                row["tuplet"] = dict(tup_obj)
                            part_notation.append(row)
                    cursor = end_q

                if cursor < total_qn:
                    _emit_rest(cursor, total_qn)

        part_obj: dict[str, Any] = {
            "id": pid,
            "name": ps.get("name", pid),
            "midi_program": int(ps.get("midi_program", 0)),
            "transpose_chromatic": tc,
            "transpose_diatonic": td,
            "voices": voice_defs,
            "events": part_events,
            "notation": part_notation,
        }
        if is_perc:
            part_obj["percussion"] = True
        score_parts.append(part_obj)

    doc: dict[str, Any] = {
        "schema": "pocket.aural-score/v1",
        "title": title,
        "producer": producer,
        "source": {
            "sha256": source_meta["sha256"],
            "sample_rate": source_meta["sample_rate"],
            "frames": source_meta["frames"],
        },
        "coverage": coverage,
        "selection": selection,
        "tempo": score_tempo,
        "measures": score_measures,
        "key_signatures": [{"at_qn": [0, 1], "fifths": key_signature["fifths"], "mode": key_signature["mode"]}],
        "parts": score_parts,
    }
    if harmony:
        doc["harmony"] = harmony
    if rehearsals:
        doc["rehearsals"] = rehearsals
    if provenance:
        doc["provenance"] = provenance
    return doc
