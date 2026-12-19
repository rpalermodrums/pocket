# SPDX-License-Identifier: AGPL-3.0-only
"""Export the performed and written readings embedded in a complete AURAL score."""
from __future__ import annotations

import io
import json
import math
import xml.etree.ElementTree as ET
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from decimal import Decimal, localcontext
from fractions import Fraction
from itertools import groupby
from pathlib import Path

from .aural_score import GM_DRUM_STAFF_MAP, read_score
from .aural_store import _reader
from .errors import PocketError
from .harmony_model import (
    format_chord_symbol,
    transpose_pitch_class_spelling,
    validate_structured_chord,
)
from .midi_io import _mido

# Explicit circle-of-fifths transposition lookup: (chromatic % 12, diatonic % 7) -> delta fifths
_COF_TRANSPOSITION: dict[tuple[int, int], int] = {
    (0, 0): 0,
    (7, 4): 1,
    (2, 1): 2,
    (9, 5): 3,
    (4, 2): 4,
    (11, 6): 5,
    (6, 3): 6,
    (1, 0): 7,
    (5, 3): -1,
    (10, 6): -2,
    (3, 2): -3,
    (8, 5): -4,
    (1, 1): -5,
    (6, 4): -6,
    (11, 0): -7,
}

_FIFTHS_MAJOR = {
    -7: "Cb", -6: "Gb", -5: "Db", -4: "Ab", -3: "Eb", -2: "Bb", -1: "F",
    0: "C", 1: "G", 2: "D", 3: "A", 4: "E", 5: "B", 6: "F#", 7: "C#",
}
_FIFTHS_MINOR = {
    -7: "Abm", -6: "Ebm", -5: "Bbm", -4: "Fm", -3: "Cm", -2: "Gm", -1: "Dm",
    0: "Am", 1: "Em", 2: "Bm", 3: "F#m", 4: "C#m", 5: "G#m", 6: "D#m", 7: "A#m",
}
_SHARP_ORDER = ("F", "C", "G", "D", "A", "E", "B")
_FLAT_ORDER = ("B", "E", "A", "D", "G", "C", "F")

# MusicXML 4.0 <kind> values + extra <degree> tuples (value, alter, type) for all 20 canonical qualities
_XML_QUALITY_MAP: dict[str, tuple[str, tuple[tuple[int, int, str], ...]]] = {
    "maj": ("major", ()),
    "min": ("minor", ()),
    "dim": ("diminished", ()),
    "aug": ("augmented", ()),
    "sus2": ("suspended-second", ()),
    "sus4": ("suspended-fourth", ()),
    "5": ("power", ()),
    "6": ("major-sixth", ()),
    "m6": ("minor-sixth", ()),
    "maj7": ("major-seventh", ()),
    "m7": ("minor-seventh", ()),
    "7": ("dominant", ()),
    "m7b5": ("half-diminished", ()),
    "dim7": ("diminished-seventh", ()),
    "m_maj7": ("major-minor", ()),
    "aug7": ("augmented-seventh", ()),
    "aug_maj7": ("major-seventh", ((5, 1, "alter"),)),
    "7sus4": ("dominant", ((4, 0, "add"), (3, 0, "subtract"))),
    "7sus2": ("dominant", ((2, 0, "add"), (3, 0, "subtract"))),
    "7alt": ("dominant", ((5, -1, "alter"),)),
}

_DEGREE_MAP: dict[str, tuple[int, int, str]] = {
    "9": (9, 0, "add"),
    "11": (11, 0, "add"),
    "13": (13, 0, "add"),
    "b5": (5, -1, "alter"),
    "#5": (5, 1, "alter"),
    "b9": (9, -1, "add"),
    "#9": (9, 1, "add"),
    "#11": (11, 1, "add"),
    "b13": (13, -1, "add"),
}

_OMISSION_DEGREE_MAP: dict[str, tuple[int, int, str]] = {
    "root": (1, 0, "subtract"),
    "3": (3, 0, "subtract"),
    "5": (5, 0, "subtract"),
    "7": (7, 0, "subtract"),
}


def _q(pair):
    return Fraction(*pair)


def _pair(value):
    return [value.numerator, value.denominator]


def _transpose_fifths(part: dict) -> int:
    tc = part["transpose_chromatic"]
    td = part["transpose_diatonic"]
    if tc == 0 and td == 0:
        return 0
    key = (tc % 12, td % 7)
    if key not in _COF_TRANSPOSITION:
        raise PocketError(
            f"Unsupported part transposition pair (chromatic={tc}, diatonic={td}) for key signature transposition",
            code="unsupported_profile",
        )
    return _COF_TRANSPOSITION[key]


def _transpose_chord_for_part(chord: dict, part: dict) -> dict:
    """Transpose concert StructuredChord into written pitch for a transposing part."""
    tc = part["transpose_chromatic"]
    td = part["transpose_diatonic"]
    if chord["kind"] == "no_chord" or (tc == 0 and td == 0):
        return validate_structured_chord(chord)
    # Written pitch = concert pitch - transpose (e.g. Bb tenor has transpose=-2, -1 -> written is +2, +1)
    out = dict(chord)
    out.pop("symbol", None)
    out["root"] = transpose_pitch_class_spelling(chord["root"], -td, -tc)
    if chord.get("bass") is not None:
        out["bass"] = transpose_pitch_class_spelling(chord["bass"], -td, -tc)
    if chord.get("upper_structure") is not None:
        out["upper_structure"] = {
            "root": transpose_pitch_class_spelling(chord["upper_structure"]["root"], -td, -tc),
            "quality": chord["upper_structure"]["quality"],
        }
    return validate_structured_chord(out)


def _key_signature_alters(fifths: int, mode: str) -> dict[str, int]:
    alters = {step: 0 for step in "ABCDEFG"}
    if mode == "none" or fifths == 0:
        return alters
    if fifths > 0:
        for step in _SHARP_ORDER[:fifths]:
            alters[step] = 1
    else:
        for step in _FLAT_ORDER[: -fifths]:
            alters[step] = -1
    return alters


def _abc_key_name(fifths: int, mode: str) -> str:
    if mode == "none":
        return "none"
    if mode == "minor":
        return _FIFTHS_MINOR[fifths]
    return _FIFTHS_MAJOR[fifths]


class _Clock:
    """Piecewise-constant score tempo, with exact QN and source-frame positions."""

    def __init__(self, score):
        self.rate = score["source"]["sample_rate"]
        self.qns = [_q(point["at_qn"]) for point in score["tempo"]]
        self.tempos = [point["us_per_quarter"] for point in score["tempo"]]
        self.frames = [Fraction(0)]
        for i in range(1, len(self.qns)):
            self.frames.append(self.frame_at(self.qns[i], i - 1))

    def frame_at(self, qn, i=None):
        i = bisect_right(self.qns, qn) - 1 if i is None else i
        return self.frames[i] + (qn - self.qns[i]) * self.tempos[i] * self.rate / 1_000_000

    def qn_at(self, frame):
        i = bisect_right(self.frames, frame) - 1
        return self.qns[i] + (frame - self.frames[i]) * 1_000_000 / (self.rate * self.tempos[i])


def _grid(denominators, limit, format_name):
    grid = 1
    for denominator in denominators:
        grid = math.lcm(grid, denominator)
        if grid > limit:
            raise PocketError(f"The score exceeds the exact timing resolution supported by {format_name}")
    return grid


def _is_percussion_part(part: dict) -> bool:
    return bool(part.get("percussion", False)) or any(v["clef"] == "percussion" for v in part["voices"])


def _midi(score, parts, losses):
    mido = _mido()
    clock = _Clock(score)
    grid = _grid([*(pos.denominator for pos in clock.qns),
                  *(_q(m["start_qn"]).denominator for m in score["measures"])], 32767, "SMF")
    ppq = math.lcm(960, grid)
    if ppq > 32767:
        ppq = grid * (32767 // grid)
    pitched_channels = [channel for channel in range(16) if channel != 9]
    pitched_parts = [p for p in parts if not _is_percussion_part(p)]
    if len(pitched_parts) > len(pitched_channels):
        raise PocketError("SMF export supports up to 15 independent pitched parts")
    midi = mido.MidiFile(type=1, ticks_per_beat=ppq, charset="utf-8")

    def track(name, messages):
        result = midi.add_track(name)
        last = 0
        for tick, order, msg in sorted(messages, key=lambda row: row[:2]):
            if tick - last > 0x0FFFFFFF:
                raise PocketError("An SMF event gap exceeds the four-byte MIDI delta limit")
            result.append(msg.copy(time=tick - last))
            last = tick

    conductor = []
    for qn, tempo in zip(clock.qns, clock.tempos):
        if not 1 <= tempo <= 0xFFFFFF:
            raise PocketError("Tempo is outside the SMF microseconds-per-quarter range")
        conductor.append((int(qn * ppq), 0, mido.MetaMessage("set_tempo", tempo=tempo)))
    last_meter = None
    measure_starts = {}
    for m in score["measures"]:
        m_start = _q(m["start_qn"])
        measure_starts[m["number"]] = m_start
        meter = (m["beats"], m["beat_type"])
        if meter != last_meter:
            if not 1 <= meter[0] <= 255 or meter[1] & (meter[1] - 1):
                raise PocketError("Meter is outside the SMF time-signature range")
            conductor.append((int(m_start * ppq), 1, mido.MetaMessage(
                "time_signature", numerator=meter[0], denominator=meter[1])))
            last_meter = meter
    for ks in score.get("key_signatures", []):
        if ks["mode"] in ("major", "minor"):
            kname = _abc_key_name(ks["fifths"], ks["mode"])
            conductor.append((int(_q(ks["at_qn"]) * ppq), 1, mido.MetaMessage("key_signature", key=kname)))
    for reh in score.get("rehearsals", []):
        m_start = measure_starts[reh["measure_number"]]
        conductor.append((int(m_start * ppq), 1, mido.MetaMessage("marker", text=reh["label"])))
    end_qn = _q(score["measures"][-1]["start_qn"]) + _q(score["measures"][-1]["duration_qn"])
    conductor.append((round(end_qn * ppq), 2, mido.MetaMessage("end_of_track")))
    track("Conductor", conductor)
    pitched_iter = iter(pitched_channels)
    for part in parts:
        is_perc = _is_percussion_part(part)
        channel = 9 if is_perc else next(pitched_iter)
        messages = [(0, 0, mido.Message("program_change", channel=channel, program=part["midi_program"]))]
        previous = {}
        for event in sorted(part["events"], key=lambda e: e["start_frame"]):
            note = event["midi_note"]
            if previous.get(note, -1) > event["start_frame"]:
                raise PocketError(f"Overlapping MIDI note {note} in {part['id']} at event {event['id']}")
            previous[note] = event["end_frame"]
            ticks = []
            for edge in ("start_frame", "end_frame"):
                frame = event[edge]
                tick = round(clock.qn_at(frame) * ppq)
                ticks.append(tick)
                error = clock.frame_at(Fraction(tick, ppq)) - frame
                if error:
                    losses.append({"format": "midi", "kind": "tick_rounding", "part": part["id"],
                                   "event": event["id"], "edge": edge, "tick": tick,
                                   "error_frames": _pair(error)})
            if ticks[1] <= ticks[0]:
                raise PocketError(f"Event {event['id']} in {part['id']} is shorter than the SMF grid")
            for tick, kind, velocity, order in ((ticks[0], "note_on", event["velocity"], 2),
                                                 (ticks[1], "note_off", 0, 1)):
                messages.append((tick, order, mido.Message(kind, note=note, channel=channel, velocity=velocity)))
        track(part["name"], messages)
    data = io.BytesIO()
    midi.save(file=data)
    return data.getvalue(), ppq


def export_quantized_midi_bytes(score: dict, parts: list[dict] | None = None) -> tuple[bytes, int]:
    """Export Bar-1-Beat-1 grid-quantized SMF Type 1 directly from score notation (Ableton / DAW ready)."""
    mido = _mido()
    selected = score["parts"] if parts is None else parts
    clock = _Clock(score)
    denoms = [
        *(pos.denominator for pos in clock.qns),
        *(_q(m["start_qn"]).denominator for m in score["measures"]),
        *(_q(m["duration_qn"]).denominator for m in score["measures"]),
    ]
    for p in selected:
        for row in p["notation"]:
            denoms.append(_q(row["start_qn"]).denominator)
            denoms.append(_q(row["duration_qn"]).denominator)
    grid = _grid(denoms, 32767, "Quantized SMF")
    ppq = math.lcm(960, grid)
    if ppq > 32767:
        ppq = grid * (32767 // grid)

    pitched_channels = [ch for ch in range(16) if ch != 9]
    pitched_parts = [p for p in selected if not _is_percussion_part(p)]
    if len(pitched_parts) > len(pitched_channels):
        raise PocketError("Quantized SMF export supports up to 15 independent pitched parts")
    midi = mido.MidiFile(type=1, ticks_per_beat=ppq, charset="utf-8")

    def _add_track(name: str, messages: list[tuple[int, int, object]]) -> None:
        tr = midi.add_track(name)
        last = 0
        for tick, _, msg in sorted(messages, key=lambda row: row[:2]):
            tr.append(msg.copy(time=max(0, tick - last)))
            last = max(last, tick)

    conductor: list[tuple[int, int, object]] = []
    for qn, tempo in zip(clock.qns, clock.tempos):
        conductor.append((int(qn * ppq), 0, mido.MetaMessage("set_tempo", tempo=tempo)))
    last_meter = None
    measure_starts: dict[int, Fraction] = {}
    for m in score["measures"]:
        m_start = _q(m["start_qn"])
        measure_starts[m["number"]] = m_start
        meter = (m["beats"], m["beat_type"])
        if meter != last_meter:
            conductor.append((int(m_start * ppq), 1, mido.MetaMessage("time_signature", numerator=meter[0], denominator=meter[1])))
            last_meter = meter
    for ks in score.get("key_signatures", []):
        if ks["mode"] in ("major", "minor"):
            conductor.append((int(_q(ks["at_qn"]) * ppq), 1, mido.MetaMessage("key_signature", key=_abc_key_name(ks["fifths"], ks["mode"]))))
    for reh in score.get("rehearsals", []):
        conductor.append((int(measure_starts[reh["measure_number"]] * ppq), 1, mido.MetaMessage("marker", text=reh["label"])))
    end_qn = _q(score["measures"][-1]["start_qn"]) + _q(score["measures"][-1]["duration_qn"])
    conductor.append((round(end_qn * ppq), 2, mido.MetaMessage("end_of_track")))
    _add_track("Conductor", conductor)

    swing_eighths = (score.get("provenance") or {}).get("swing_feel") == "swing_eighths"
    pickup_shift = _q(score["measures"][0]["duration_qn"]) if score["measures"] and score["measures"][0].get("pickup") else Fraction(0)

    def _swing_qn(q: Fraction) -> Fraction:
        if not swing_eighths:
            return q
        rel = q - pickup_shift
        if rel - math.floor(float(rel)) == Fraction(1, 2):
            return q + Fraction(1, 6)
        return q

    pitched_iter = iter(pitched_channels)
    for part in selected:
        is_perc = _is_percussion_part(part)
        channel = 9 if is_perc else next(pitched_iter)
        ev_by_id = {e["id"]: e for e in part["events"]}
        # Merge tied notation atoms belonging to the same event_id into one continuous quantized note span
        spans: dict[str, list[Fraction]] = {}
        for row in part["notation"]:
            eid = row.get("event_id")
            if not eid or eid not in ev_by_id:
                continue
            s0 = _q(row["start_qn"])
            s1 = s0 + _q(row["duration_qn"])
            if eid not in spans:
                spans[eid] = [s0, s1]
            else:
                spans[eid][0] = min(spans[eid][0], s0)
                spans[eid][1] = max(spans[eid][1], s1)
        # De-overlap identical MIDI notes per part cleanly (applying 2:1 swing playback when declared)
        by_note: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
        for eid, (s0, s1) in spans.items():
            ev = ev_by_id[eid]
            t0 = round(_swing_qn(s0) * ppq)
            t1 = max(t0 + 1, round(_swing_qn(s1) * ppq))
            by_note[int(ev["midi_note"])].append((t0, t1, int(ev["velocity"])))
        messages: list[tuple[int, int, object]] = [
            (0, 0, mido.Message("program_change", channel=channel, program=part["midi_program"]))
        ]
        for note, items in by_note.items():
            items.sort(key=lambda x: (x[0], -x[2]))
            prev_end = -1
            for idx_n, (t0, t1, vel) in enumerate(items):
                if t0 < prev_end:
                    continue
                if idx_n + 1 < len(items) and t1 > items[idx_n + 1][0]:
                    t1 = max(t0 + 1, items[idx_n + 1][0])
                messages.append((t0, 2, mido.Message("note_on", note=note, channel=channel, velocity=max(1, min(127, vel)))))
                messages.append((t1, 1, mido.Message("note_off", note=note, channel=channel, velocity=0)))
                prev_end = t1
        _add_track(part["name"], messages)

    data = io.BytesIO()
    midi.save(file=data)
    return data.getvalue(), ppq


def _label(s):
    return "".join(f"\\u{ord(c):04x}" if c in '%"\\' or ord(c) < 32 else c for c in s)


def _abc_pitch(pitch, measure_state: dict[tuple[str, int], int] | None = None, key_alters: dict[str, int] | None = None):
    step, octave = pitch["step"], pitch["octave"]
    marks = {-2: "__", -1: "_", 0: "=", 1: "^", 2: "^^"}
    alter = pitch["alter"]
    if alter not in marks:
        raise PocketError("ABC export supports double-flat through double-sharp spellings")
    name = step + "," * (4 - octave) if octave <= 4 else step.lower() + "'" * (octave - 5)
    if measure_state is None or key_alters is None:
        return marks[alter] + name
    # Measure-scoped accidental tracking relative to active key signature (Decision 5a)
    current = measure_state.get((step, octave), key_alters[step])
    if alter == current:
        return name
    measure_state[(step, octave)] = alter
    return marks[alter] + name


def _abc_length(qn):
    if qn == 1:
        return ""
    if qn.denominator == 1:
        return str(qn.numerator)
    return (str(qn.numerator) if qn.numerator != 1 else "") + "/" + str(qn.denominator)


def _abc_bpm(point, losses):
    bpm = Fraction(60_000_000, point["us_per_quarter"])
    rounded = max(1, round(bpm))
    if bpm != rounded:
        losses.append({"format": "abc", "kind": "integer_bpm", "at_qn": point["at_qn"],
                       "us_per_quarter": point["us_per_quarter"], "written_bpm": rounded})
    return f"1/4={rounded}"


def _harmony_map_for_part(score: dict, part: dict) -> dict[Fraction, str]:
    """Return {start_qn: symbol} for chord changes applicable to part (auto-transposed)."""
    out: dict[Fraction, str] = {}
    for row in score.get("harmony", []):
        if row["part_id"] is not None and row["part_id"] != part["id"]:
            continue
        tr = _transpose_chord_for_part(row["chord"], part)
        out[_q(row["start_qn"])] = format_chord_symbol(tr)
    return out


def _group_voice_rows(rows: list[dict]) -> list[tuple[Fraction, Fraction, list[dict]]]:
    """Group notation rows in one measure/voice into sorted simultaneous onset groups."""
    ordered = sorted(rows, key=lambda r: (_q(r["start_qn"]), r["id"]))
    groups = []
    for start_qn, grp in groupby(ordered, key=lambda r: _q(r["start_qn"])):
        items = list(grp)
        items.sort(
            key=lambda it: (
                0 if it["written_pitch"] is None else (12 * (1 + it["written_pitch"]["octave"]) + {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}[it["written_pitch"]["step"]] + it["written_pitch"]["alter"]),
                it["id"],
            )
        )
        end_qn = start_qn + _q(items[0]["duration_qn"])
        groups.append((start_qn, end_qn, items))
    return groups


def _abc(score, parts, losses):
    measures, tempos = score["measures"], score["tempo"]
    meter = (measures[0]["beats"], measures[0]["beat_type"])
    lines = ["%abc-2.1", "X:1", "T:" + _label(score["title"]), "M:%d/%d" % meter,
             "L:1/4", "Q:" + _abc_bpm(tempos[0], losses)]
    tempo_at = {_q(p["at_qn"]): p for p in tempos[1:]}
    tempo_changes = sorted(tempo_at)
    bpm_at = {t: _abc_bpm(point, losses) for t, point in tempo_at.items()}

    ks_list = score.get("key_signatures", [])
    ks_at = {_q(ks["at_qn"]): ks for ks in ks_list}
    has_key_sigs = bool(ks_list)
    rehearsal_at = {r["measure_number"]: r["label"] for r in score.get("rehearsals", [])}

    definitions, groups, voices = [], [], []
    measures_by_part = {part["id"]: _measured(score, part) for part in parts}
    for part in parts:
        staves = defaultdict(list)
        for v in part["voices"]:
            label = f"v{len(voices) + 1}"
            voices.append((part, v, label))
            staves[v["staff"]].append(label)
            abc_clef = "perc" if v["clef"] == "percussion" else v["clef"]
            definitions.append(f'V:{label} clef={abc_clef} transpose={part["transpose_chromatic"]} '
                               f'name="{_label(part["name"])}"')
        staff_ids = [s[0] if len(s) == 1 else "(" + " ".join(s) + ")" for _, s in sorted(staves.items())]
        groups.append(staff_ids[0] if len(staff_ids) == 1 else "{" + " ".join(staff_ids) + "}")

    # Header key: use first key_signature if concert-only or single part, else K:none + per-voice K:
    if has_key_sigs and len(parts) == 1 and not _is_percussion_part(parts[0]):
        ks0 = ks_at.get(Fraction(0), {"fifths": 0, "mode": "none"})
        tf = _transpose_fifths(parts[0])
        written_fifths = ks0["fifths"] - tf if ks0["mode"] != "none" else 0
        if ks0["mode"] != "none" and not (-7 <= written_fifths <= 7):
            raise PocketError("Transposed key signature fifths outside [-7, 7]", code="unsupported_profile")
        header_key = _abc_key_name(written_fifths, ks0["mode"])
    elif (
        has_key_sigs
        and all(
            not _is_percussion_part(p) and p["transpose_chromatic"] == 0 and p["transpose_diatonic"] == 0
            for p in parts
        )
    ):
        ks0 = ks_at.get(Fraction(0), {"fifths": 0, "mode": "none"})
        header_key = _abc_key_name(ks0["fifths"], ks0["mode"])
    else:
        header_key = "none"

    lines.extend(["%%score " + " ".join(groups), *definitions, f"K:{header_key}"])
    first_pitched_v_idx = next((idx for idx, (pt, _, _) in enumerate(voices) if not _is_percussion_part(pt)), -1)
    for v_idx, (part, voice, label) in enumerate(voices):
        is_perc = _is_percussion_part(part)
        if is_perc:
            lines.extend([f"V:{label}", "%%MIDI channel 10", f"%%MIDI program {part['midi_program']}"])
        else:
            lines.extend([f"V:{label}", f"%%MIDI program {part['midi_program']}"])
        # Decision 5b: ensemble places chord symbols on the first non-percussion voice;
        # individual part exports (len(parts) == 1) place chord symbols on the part's first voice.
        show_harmony = (v_idx == first_pitched_v_idx) and not is_perc
        harm_at = _harmony_map_for_part(score, part) if show_harmony else {}
        harm_changes = sorted(harm_at)
        tf = _transpose_fifths(part) if (has_key_sigs and not is_perc) else 0
        active_ks = {"fifths": 0, "mode": "none"}
        if has_key_sigs and not is_perc and Fraction(0) in ks_at:
            ks0 = ks_at[Fraction(0)]
            wf = ks0["fifths"] - tf if ks0["mode"] != "none" else 0
            if ks0["mode"] != "none" and not (-7 <= wf <= 7):
                raise PocketError("Transposed key signature fifths outside [-7, 7]", code="unsupported_profile")
            active_ks = {"fifths": wf, "mode": ks0["mode"]}
            if header_key == "none" and ks0["mode"] != "none":
                lines.append(f"K:{_abc_key_name(wf, ks0['mode'])}")
        elif is_perc and header_key != "none":
            lines.append("K:none")

        by_measure = measures_by_part[part["id"]]
        last_meter = meter
        for m_idx, (m, by_voice) in enumerate(zip(measures, by_measure)):
            tokens = []
            m_start = _q(m["start_qn"])
            if v_idx == 0 and m["number"] in rehearsal_at:
                tokens.append(f'[P:{_label(rehearsal_at[m["number"]])}]')
            if m_idx > 0 and m_start in ks_at:
                ks_m = ks_at[m_start]
                wf = ks_m["fifths"] - tf if ks_m["mode"] != "none" else 0
                if ks_m["mode"] != "none" and not (-7 <= wf <= 7):
                    raise PocketError("Transposed key signature fifths outside [-7, 7]", code="unsupported_profile")
                active_ks = {"fifths": wf, "mode": ks_m["mode"]}
                tokens.append(f"[K:{_abc_key_name(wf, ks_m['mode'])}]")
            new_meter = m["beats"], m["beat_type"]
            if new_meter != last_meter:
                tokens.append("[M:%d/%d]" % new_meter)
            last_meter = new_meter

            key_alters = _key_signature_alters(active_ks["fifths"], active_ks["mode"]) if active_ks["mode"] != "none" else None
            measure_state: dict[tuple[str, int], int] | None = {} if key_alters is not None else None

            onset_groups = _group_voice_rows(by_voice[voice["id"]])
            segments = []
            for start, end, items in onset_groups:
                inside_t = tempo_changes[bisect_right(tempo_changes, start):bisect_left(tempo_changes, end)]
                inside_h = harm_changes[bisect_right(harm_changes, start):bisect_left(harm_changes, end)]
                if inside_t:
                    losses.append({"format": "abc", "kind": "split_for_tempo", "part": part["id"],
                                   "notation": items[0]["id"], "at_qn": [_pair(t) for t in inside_t]})
                if inside_h:
                    losses.append({"format": "abc", "kind": "split_for_harmony", "part": part["id"],
                                   "notation": items[0]["id"], "at_qn": [_pair(t) for t in inside_h]})
                cuts = sorted(set(inside_t) | set(inside_h))
                for a, b in zip([start, *cuts], [*cuts, end]):
                    segments.append((items, a, b - a, b < end))

            counts = Counter(items[0]["tuplet"]["id"] for items, *_ in segments if items[0].get("tuplet"))
            previous_tuplet = None
            for items, start, duration, split in segments:
                if start in bpm_at:
                    tokens.append("[Q:" + bpm_at[start] + "]")
                chord_prefix = f'"{_label(harm_at[start])}"' if start in harm_at else ""
                tuplet = items[0].get("tuplet")
                prefix = ""
                if tuplet:
                    actual, normal = tuplet["actual"], tuplet["normal"]
                    count = counts[tuplet["id"]]
                    if tuplet["id"] != previous_tuplet:
                        prefix = "(3" if (actual, normal, count) == (3, 2, 3) else f"({actual}:{normal}:{count}"
                    duration *= Fraction(actual, normal)
                previous_tuplet = tuplet["id"] if tuplet else None

                if len(items) == 1:
                    n = items[0]
                    note = _abc_pitch(n["written_pitch"], measure_state, key_alters) if n["written_pitch"] else "z"
                    tie = "-" if n["written_pitch"] and (split or n.get("tie") in ("start", "continue")) else ""
                    tokens.append(prefix + chord_prefix + note + _abc_length(duration) + tie)
                else:
                    parts_tok = []
                    for n in items:
                        pitch_s = _abc_pitch(n["written_pitch"], measure_state, key_alters)
                        tie = "-" if (split or n.get("tie") in ("start", "continue")) else ""
                        parts_tok.append(pitch_s + tie)
                    tokens.append(prefix + chord_prefix + "[" + "".join(parts_tok) + "]" + _abc_length(duration))
            lines.append(" ".join(tokens) + (" |]" if m is measures[-1] else " |"))
    return ("\n".join(lines) + "\n").encode()


def _measured(score, part):
    starts = [_q(m["start_qn"]) for m in score["measures"]]
    bars = [defaultdict(list) for m in starts]
    for row in sorted(part["notation"], key=lambda r: _q(r["start_qn"])):
        bars[bisect_right(starts, _q(row["start_qn"])) - 1][row["voice"]].append(row)
    return bars


def _element(parent, name, value=None, **attrs):
    node = ET.SubElement(parent, name, {k: str(v) for k, v in attrs.items()})
    if value is not None:
        node.text = str(value)
    return node


def _bpm_decimal(tempo):
    with localcontext() as ctx:
        ctx.prec = 24
        return format(Decimal(60_000_000) / tempo, "f")


_TYPES = {
    Fraction(4, 2**n) * (2 - Fraction(1, 2**dots)): (name, dots)
    for n, name in enumerate(("whole", "half", "quarter", "eighth", "16th", "32nd", "64th", "128th",
                              "256th", "512th", "1024th"))
    for dots in range(4)
}
_TYPES.update({Fraction(8): ("breve", 0), Fraction(16): ("long", 0)})


def _xml_direction(measure, point, divisions, cursor, losses):
    tempo = point["us_per_quarter"]
    target = Fraction(60_000_000, tempo)
    printed = max(1, round(target))
    bpm = _bpm_decimal(tempo)
    direction = _element(measure, "direction", placement="above")
    metro = _element(_element(direction, "direction-type"), "metronome")
    _element(metro, "beat-unit", "quarter")
    _element(metro, "per-minute", printed)
    if printed != target:
        losses.append({"format": "musicxml", "kind": "printed_integer_bpm", "at_qn": point["at_qn"],
                       "us_per_quarter": tempo, "printed_bpm": printed})
    if Fraction(bpm) != target:
        losses.append({"format": "musicxml", "kind": "decimal_bpm", "at_qn": point["at_qn"],
                       "us_per_quarter": tempo, "written_bpm": bpm})
    offset = (_q(point["at_qn"]) - cursor) * divisions
    if offset:
        _element(direction, "offset", int(offset), sound="yes")
    _element(direction, "sound", tempo=bpm)


def _xml_harmony(measure, chord: dict, offset_divs: int = 0):
    harm = _element(measure, "harmony")
    if chord["kind"] == "no_chord":
        root = _element(harm, "root")
        _element(root, "root-step", "C")
        _element(harm, "kind", "none", text="N.C.")
        if offset_divs:
            _element(harm, "offset", offset_divs)
        return
    root = _element(harm, "root")
    _element(root, "root-step", chord["root"]["step"])
    if chord["root"]["alter"]:
        _element(root, "root-alter", chord["root"]["alter"])
    xml_kind, extra_degrees = _XML_QUALITY_MAP[chord["quality"]]
    _element(harm, "kind", xml_kind, text=chord["symbol"])
    if chord.get("bass") is not None:
        bass = _element(harm, "bass")
        _element(bass, "bass-step", chord["bass"]["step"])
        if chord["bass"]["alter"]:
            _element(bass, "bass-alter", chord["bass"]["alter"])
    degrees = list(extra_degrees)
    for ext in chord.get("extensions", []):
        degrees.append(_DEGREE_MAP[ext])
    for alt in chord.get("alterations", []):
        degrees.append(_DEGREE_MAP[alt])
    for om in chord.get("omissions", []):
        degrees.append(_OMISSION_DEGREE_MAP[om])
    for val, alt, dtype in degrees:
        deg = _element(harm, "degree")
        _element(deg, "degree-value", val)
        _element(deg, "degree-alter", alt)
        _element(deg, "degree-type", dtype)
    if offset_divs:
        _element(harm, "offset", offset_divs)


def _xml_voice(
    measure,
    rows,
    voice_number,
    staff,
    divisions,
    part_id,
    directions,
    harmonies,
    losses,
    *,
    is_percussion: bool = False,
    events_by_id: dict[str, dict] | None = None,
    part_prefix: str = "P1",
):
    groups = _group_voice_rows(rows)
    next_tempo = 0
    next_harm = 0
    for g_idx, (cursor, end, items) in enumerate(groups):
        while next_tempo < len(directions) and _q(directions[next_tempo]["at_qn"]) < end:
            _xml_direction(measure, directions[next_tempo], divisions, cursor, losses)
            next_tempo += 1
        while next_harm < len(harmonies) and harmonies[next_harm][0] < end:
            h_qn, h_chord = harmonies[next_harm]
            off = int((h_qn - cursor) * divisions)
            _xml_harmony(measure, h_chord, offset_divs=off)
            next_harm += 1

        tp = items[0].get("tuplet")
        prev_tp = groups[g_idx - 1][2][0].get("tuplet") if g_idx > 0 else None
        next_tp = groups[g_idx + 1][2][0].get("tuplet") if g_idx + 1 < len(groups) else None
        tp_start = bool(tp and prev_tp != tp)
        tp_stop = bool(tp and next_tp != tp)

        for n_idx, n in enumerate(items):
            note = _element(measure, "note")
            if n_idx > 0:
                _element(note, "chord")
            written = n["written_pitch"]
            drum_notehead = None
            drum_inst_id = None
            if written:
                if is_percussion:
                    unp = _element(note, "unpitched")
                    _element(unp, "display-step", written["step"])
                    _element(unp, "display-octave", written["octave"])
                    if events_by_id and n["event_id"] in events_by_id:
                        gm = events_by_id[n["event_id"]]["midi_note"]
                        _, _, nh, _ = GM_DRUM_STAFF_MAP.get(gm, ("B", 4, "normal", "Percussion"))
                        if nh != "normal":
                            drum_notehead = nh
                        drum_inst_id = f"{part_prefix}-D{gm}"
                else:
                    pitch = _element(note, "pitch")
                    _element(pitch, "step", written["step"])
                    if written["alter"]:
                        _element(pitch, "alter", written["alter"])
                    _element(pitch, "octave", written["octave"])
            else:
                _element(note, "rest")
            duration = _q(n["duration_qn"])
            _element(note, "duration", int(duration * divisions))
            ties = {"start": ["start"], "continue": ["stop", "start"], "stop": ["stop"]}.get(n.get("tie"), [])
            for kind in ties:
                _element(note, "tie", type=kind)
            if drum_inst_id is not None:
                _element(note, "instrument", id=drum_inst_id)
            _element(note, "voice", voice_number)
            written_length = duration * Fraction(tp["actual"], tp["normal"]) if tp else duration
            note_type = _TYPES.get(written_length)
            if note_type:
                _element(note, "type", note_type[0])
                for _ in range(note_type[1]):
                    _element(note, "dot")
            else:
                losses.append({"format": "musicxml", "kind": "note_type_inferred_by_reader",
                               "part": part_id, "notation": n["id"], "written_duration_qn": _pair(written_length)})
            if tp:
                mod = _element(note, "time-modification")
                _element(mod, "actual-notes", tp["actual"])
                _element(mod, "normal-notes", tp["normal"])
            if drum_notehead is not None:
                _element(note, "notehead", drum_notehead)
            _element(note, "staff", staff)
            has_tp_mark = (n_idx == 0) and (tp_start or tp_stop)
            if ties or has_tp_mark:
                notations = _element(note, "notations")
                for kind in ties:
                    _element(notations, "tied", type=kind)
                if n_idx == 0 and tp_start:
                    _element(notations, "tuplet", type="start")
                if n_idx == 0 and tp_stop:
                    _element(notations, "tuplet", type="stop")


_XML_CLEF_SIGN_LINE = {
    "treble": ("G", 2),
    "bass": ("F", 4),
    "alto": ("C", 3),
    "tenor": ("C", 4),
    "percussion": ("percussion", 2),
}


def _musicxml(score, parts, losses):
    root = ET.Element("score-partwise", version="4.0")
    _element(_element(root, "work"), "work-title", score["title"])
    listing = _element(root, "part-list")
    for i, part in enumerate(parts, 1):
        item = _element(listing, "score-part", id=f"P{i}")
        _element(item, "part-name", part["name"])
        if _is_percussion_part(part):
            gm_notes = sorted({e["midi_note"] for e in part["events"]})
            if not gm_notes:
                gm_notes = [36]
            for gm in gm_notes:
                inst_id = f"P{i}-D{gm}"
                _, _, _, dlabel = GM_DRUM_STAFF_MAP.get(gm, ("B", 4, "normal", f"Percussion {gm}"))
                _element(_element(item, "score-instrument", id=inst_id), "instrument-name", dlabel)
            for gm in gm_notes:
                inst_id = f"P{i}-D{gm}"
                midi_el = _element(item, "midi-instrument", id=inst_id)
                _element(midi_el, "midi-channel", 10)
                _element(midi_el, "midi-program", part["midi_program"] + 1)
                _element(midi_el, "midi-unpitched", gm + 1)
        else:
            inst_id = f"P{i}-I1"
            _element(_element(item, "score-instrument", id=inst_id), "instrument-name", part["name"])
            midi = _element(item, "midi-instrument", id=inst_id)
            _element(midi, "midi-program", part["midi_program"] + 1)

    points = score["tempo"]
    ks_at = {_q(ks["at_qn"]): ks for ks in score.get("key_signatures", [])}
    rehearsal_at = {r["measure_number"]: r["label"] for r in score.get("rehearsals", [])}

    first_pitched_part_i = next((idx for idx, pt in enumerate(parts, 1) if not _is_percussion_part(pt)), -1)
    for i, part in enumerate(parts, 1):
        part_xml = _element(root, "part", id=f"P{i}")
        is_perc = _is_percussion_part(part)
        events_by_id = {e["id"]: e for e in part["events"]}
        bars = _measured(score, part)
        last_meter, next_tempo = None, 0
        staves = {v["staff"]: v["clef"] for v in part["voices"]}
        tf = _transpose_fifths(part) if (ks_at and not is_perc) else 0
        # Decision 5b: ensemble puts harmony on the first non-percussion part; individual part export has len(parts) == 1.
        part_harmonies = []
        if i == first_pitched_part_i and not is_perc:
            for row in score.get("harmony", []):
                if row["part_id"] is not None and row["part_id"] != part["id"]:
                    continue
                part_harmonies.append((_q(row["start_qn"]), _transpose_chord_for_part(row["chord"], part)))
            part_harmonies.sort(key=lambda item: item[0])

        for j, (m, rows) in enumerate(zip(score["measures"], bars)):
            measure = _element(part_xml, "measure", number=m["number"], **({"implicit": "yes"} if m["pickup"] else {}))
            start, length = _q(m["start_qn"]), _q(m["duration_qn"])
            directions = []
            while next_tempo < len(points) and _q(points[next_tempo]["at_qn"]) < start + length:
                directions.append(points[next_tempo])
                next_tempo += 1
            m_harmonies = [h for h in part_harmonies if start <= h[0] < start + length]
            divisions = _grid([length.denominator, *(_q(n["duration_qn"]).denominator
                              for voice in rows.values() for n in voice),
                              *((_q(t["at_qn"]) - start).denominator for t in directions),
                              *((h[0] - start).denominator for h in m_harmonies)],
                              2**31 - 1, "MusicXML")
            attrs = _element(measure, "attributes")
            _element(attrs, "divisions", divisions)
            if not is_perc and start in ks_at and ks_at[start]["mode"] != "none":
                ks_m = ks_at[start]
                wf = ks_m["fifths"] - tf
                if not (-7 <= wf <= 7):
                    raise PocketError("Transposed key signature fifths outside [-7, 7]", code="unsupported_profile")
                key_el = _element(attrs, "key")
                _element(key_el, "fifths", wf)
                _element(key_el, "mode", ks_m["mode"])
            meter = m["beats"], m["beat_type"]
            if meter != last_meter:
                time = _element(attrs, "time")
                _element(time, "beats", meter[0])
                _element(time, "beat-type", meter[1])
                last_meter = meter
            if j == 0:
                if len(staves) > 1:
                    _element(attrs, "staves", len(staves))
                for staff, clef in sorted(staves.items()):
                    sig = _element(attrs, "clef", number=staff)
                    sign_val, line_val = _XML_CLEF_SIGN_LINE[clef]
                    _element(sig, "sign", sign_val)
                    _element(sig, "line", line_val)
                if not is_perc and (part["transpose_chromatic"] or part["transpose_diatonic"]):
                    trans = _element(attrs, "transpose")
                    _element(trans, "diatonic", part["transpose_diatonic"])
                    _element(trans, "chromatic", part["transpose_chromatic"])
            if i == 1 and j == 0 and (score.get("provenance") or {}).get("swing_feel") == "swing_eighths":
                sw_dir = _element(measure, "direction", placement="above")
                _element(_element(sw_dir, "direction-type"), "words", "Swing", **{"font-style": "italic"})
                sw_el = _element(_element(sw_dir, "sound"), "swing")
                _element(sw_el, "first", 2)
                _element(sw_el, "second", 1)
                _element(sw_el, "swing-type", "eighth")
            if i == 1 and m["number"] in rehearsal_at:
                r_dir = _element(measure, "direction", placement="above")
                _element(_element(r_dir, "direction-type"), "rehearsal", rehearsal_at[m["number"]])
            for vi, voice in enumerate(part["voices"], 1):
                if vi > 1:
                    _element(_element(measure, "backup"), "duration", int(length * divisions))
                _xml_voice(
                    measure,
                    rows[voice["id"]],
                    vi,
                    voice["staff"],
                    divisions,
                    part["id"],
                    directions if i == vi == 1 else [],
                    m_harmonies if vi == 1 else [],
                    losses,
                    is_percussion=is_perc,
                    events_by_id=events_by_id,
                    part_prefix=f"P{i}",
                )
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def export_score_document(
    score: dict,
    *,
    recording_id: str,
    output_dir: str,
    receipt_schema: str = "pocket.aural-score-export/v1",
    extra_receipt_fields: dict | None = None,
) -> dict:
    """Write ensemble and per-part SMF, ABC, and MusicXML exports from a validated score dict."""
    destination = Path(output_dir).expanduser().absolute()
    if destination.exists() or destination.is_symlink():
        raise PocketError("Score output directory already exists")
    parts = score["parts"]
    receipt = {
        "schema": receipt_schema,
        "recording_id": recording_id,
        "source": score["source"],
        "title": score["title"],
        "output_dir": str(destination),
        "exports": [],
        "projection": {
            "midi": "Concert pitch (plus GM Channel 10 for percussion parts), performed frames, velocity, key signatures and rehearsal markers. "
            "Written voices, staves, chord symbols, spelling, tie segments and tuplet groups are omitted.",
            "abc": "Written pitch with playback transposition, key signatures, chord stacks, chord symbols, "
            "rehearsals and selected score durations. Exact performance frames and velocities are omitted.",
            "musicxml": "Written pitch, unpitched percussion noteheads, transposition, key signatures, polyphonic chord stacks, chord symbols, "
            "rehearsals, voices, staves and selected score durations. Exact performance frames and velocities are omitted.",
        },
        **(extra_receipt_fields or {}),
    }
    files = {}
    for stem, selected in [("score", parts), *((f"part-{i}", [p]) for i, p in enumerate(parts, 1))]:
        losses = []
        files[stem + ".mid"], ppq = _midi(score, selected, losses)
        files[stem + ".abc"] = _abc(score, selected, losses)
        files[stem + ".musicxml"] = _musicxml(score, selected, losses)
        voice_map = []
        for part_number, part in enumerate(selected, 1):
            for voice_number, voice in enumerate(part["voices"], 1):
                vm = {
                    "part_id": part["id"],
                    "voice_id": voice["id"],
                    "staff": voice["staff"],
                    "abc_voice": f"v{len(voice_map) + 1}",
                    "musicxml_part": f"P{part_number}",
                    "musicxml_voice": voice_number,
                    "midi_track": part_number,
                }
                if _is_percussion_part(part):
                    vm["midi_channel"] = 10
                voice_map.append(vm)
        receipt["exports"].append({
            "part_ids": [p["id"] for p in selected],
            "midi_ppq": ppq,
            "voices": voice_map,
            "files": {fmt: stem + ext for fmt, ext in (("midi", ".mid"), ("abc", ".abc"), ("musicxml", ".musicxml"))},
            "losses": losses,
        })
    files["receipt.json"] = (json.dumps(receipt, ensure_ascii=False, indent=2) + "\n").encode()
    try:
        destination.mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise PocketError("Score output directory already exists") from exc
    created = []
    try:
        for name, data in files.items():
            file = destination / name
            with file.open("xb") as out:
                created.append(file)
                out.write(data)
    except OSError:
        for file in created:
            file.unlink(missing_ok=True)
        if not any(destination.iterdir()):
            destination.rmdir()
        raise
    return receipt


def aural_score_export(*, path: str, output_dir: str) -> dict:
    """Write an ensemble score and individual parts in SMF, ABC and MusicXML in a fresh directory."""
    with _reader(path) as (db, meta):
        score = read_score(db, meta)
    return export_score_document(score, recording_id=meta["recording_id"], output_dir=output_dir)
