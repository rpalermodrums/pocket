# SPDX-License-Identifier: AGPL-3.0-only
"""Embed an authored performance and its selected notation in an AURAL edition."""

from __future__ import annotations

import json
import re
from bisect import bisect_right
from collections import defaultdict
from fractions import Fraction
from itertools import groupby
from pathlib import Path

from .aural_store import _bounds, _integer, _reader, _text, extend_record
from .errors import PocketError

SCHEMA = "pocket.aural-score/v1"
_STEPS = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
SUPPORTED_CLEFS = ("treble", "bass", "alto", "tenor", "percussion")

# Standard 5-line drum staff display positions for GM Percussion MIDI notes:
# midi_note -> (display_step, display_octave, notehead, label)
GM_DRUM_STAFF_MAP: dict[int, tuple[str, int, str, str]] = {
    35: ("F", 4, "normal", "Acoustic Bass Drum"),
    36: ("F", 4, "normal", "Bass Drum"),
    37: ("C", 5, "x", "Side Stick"),
    38: ("C", 5, "normal", "Acoustic Snare"),
    39: ("C", 5, "x", "Hand Clap"),
    40: ("C", 5, "normal", "Electric Snare"),
    41: ("A", 4, "normal", "Low Floor Tom"),
    42: ("G", 5, "x", "Closed Hi-Hat"),
    43: ("A", 4, "normal", "High Floor Tom"),
    44: ("D", 4, "x", "Pedal Hi-Hat"),
    45: ("B", 4, "normal", "Low Tom"),
    46: ("G", 5, "circle-x", "Open Hi-Hat"),
    47: ("D", 5, "normal", "Low-Mid Tom"),
    48: ("E", 5, "normal", "Hi-Mid Tom"),
    49: ("A", 5, "x", "Crash Cymbal 1"),
    50: ("E", 5, "normal", "High Tom"),
    51: ("F", 5, "x", "Ride Cymbal 1"),
    52: ("A", 5, "x", "Chinese Cymbal"),
    53: ("F", 5, "diamond", "Ride Bell"),
    54: ("E", 5, "x", "Tambourine"),
    55: ("A", 5, "x", "Splash Cymbal"),
    56: ("E", 5, "triangle", "Cowbell"),
    57: ("A", 5, "x", "Crash Cymbal 2"),
    59: ("F", 5, "x", "Ride Cymbal 2"),
}


def drum_display_pitch(midi_note: int) -> dict:
    """Return canonical 5-line percussion staff written_pitch for a GM drum MIDI note."""
    step, octave, _, _ = GM_DRUM_STAFF_MAP.get(midi_note, ("B", 4, "normal", "Percussion"))
    return {"step": step, "alter": 0, "octave": octave}


def _fields(obj, required, label, optional=()):
    if not isinstance(obj, dict):
        raise PocketError(f"{label} must be an object")
    missing = set(required.split()) - obj.keys()
    unknown = obj.keys() - set(required.split()) - set(optional)
    if missing or unknown:
        raise PocketError(f"{label} fields: missing {sorted(missing)}, unsupported {sorted(unknown)}")


def _array(value, label, *, empty=False):
    if not isinstance(value, list) or (not value and not empty):
        raise PocketError(f"{label} requires {'an' if empty else 'a nonempty'} array")
    return value


def _id(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", value):
        raise PocketError(f"{label} requires an ID of 1–64 letters, digits, dots, hyphens or underscores")
    return value


def _label(value, field):
    _text(value, field)
    if not value.isprintable():
        raise PocketError(f"{field} must be printable text on one line")


def _index(rows, field):
    result = {}
    for row in _array(rows, field, empty=True):
        if not isinstance(row, dict):
            raise PocketError(f"Invalid {field} entry")
        key = _id(row.get("id"), field)
        if key in result:
            raise PocketError(f"Duplicate {field} ID {key}")
        result[key] = row
    return result


def _qn(value, label):
    if not isinstance(value, list) or len(value) != 2:
        raise PocketError(f"{label} requires [numerator, denominator] in quarter notes")
    n, d = value
    _integer(n, 0, 2**31 - 1, label)
    _integer(d, 1, 2**31 - 1, label)
    return Fraction(n, d)


def _clock(score):
    ends = []
    previous_number = None
    for i, measure in enumerate(_array(score["measures"], "measures")):
        _fields(measure, "number start_qn duration_qn beats beat_type pickup", "measure")
        number, beats, beat_type = (measure[key] for key in ("number", "beats", "beat_type"))
        _integer(number, 0, 2**31 - 1, "measure number")
        _integer(beats, 1, 255, "beats")
        _integer(beat_type, 1, 128, "beat_type")
        if beat_type & (beat_type - 1):
            raise PocketError("beat_type must be a power of two")
        if previous_number is not None and previous_number + 1 != number:
            raise PocketError("Measure numbers must be consecutive")
        previous_number = number
        start = _qn(measure["start_qn"], "measure start_qn")
        duration = _qn(measure["duration_qn"], "measure duration_qn")
        full_bar = Fraction(4 * beats, beat_type)
        if start != (ends[-1] if ends else 0) or duration <= 0:
            raise PocketError("Measures must be contiguous from QN zero with positive duration")
        pickup = measure["pickup"]
        if type(pickup) is not bool or (pickup and (i != 0 or duration >= full_bar)):
            raise PocketError("Only the first, shorter measure can be a pickup")
        if not pickup and duration != full_bar:
            raise PocketError("A full measure must match its declared meter")
        ends.append(start + duration)
    previous = None
    for point in _array(score["tempo"], "tempo"):
        _fields(point, "at_qn us_per_quarter", "tempo point")
        position = _qn(point["at_qn"], "tempo at_qn")
        _integer(point["us_per_quarter"], 1, 0xFFFFFF, "us_per_quarter")
        if (previous is None and position != 0) or (previous is not None and position <= previous):
            raise PocketError("Tempo points must increase strictly from QN zero")
        if position >= ends[-1]:
            raise PocketError("Tempo point falls outside the score")
        previous = position
    return ends


def _check_voice(voice_id, voices):
    if _id(voice_id, "voice") not in voices:
        raise PocketError(f"Unknown voice {voice_id}")


def _pitch(element, event, transpose, *, percussion=False):
    pitch = element["written_pitch"]
    _fields(pitch, "step alter octave", "written_pitch")
    if not isinstance(pitch["step"], str) or pitch["step"] not in _STEPS:
        raise PocketError("Written pitch requires step A through G")
    _integer(pitch["alter"], -2, 2, "written_pitch alter")
    _integer(pitch["octave"], 0, 9, "written_pitch octave")
    if element["voice"] != event["voice"]:
        raise PocketError(f"Written pitch or voice disagrees with sounding event {event['id']}")
    if not percussion:
        sounding = 12 * (1 + pitch["octave"]) + _STEPS[pitch["step"]] + pitch["alter"] + transpose
        if sounding != event["midi_note"]:
            raise PocketError(f"Written pitch or voice disagrees with sounding event {event['id']}")


def _ties(event_id, segments):
    segments.sort(key=lambda item: item[0])
    first_pitch = segments[0][2]["written_pitch"]
    for i, (start, _, item) in enumerate(segments):
        expected = None
        if len(segments) > 1:
            expected = "start" if i == 0 else "stop" if i == len(segments) - 1 else "continue"
        if (item.get("tie") != expected or item["written_pitch"] != first_pitch
                or (i and segments[i - 1][1] != start)):
            raise PocketError(f"Invalid or discontinuous tie chain for event {event_id}")


def _tuplets(groups):
    """Validate tuplets at onset-group granularity (supports equal-slot and unequal swing/rhythm tuplets)."""
    seen = set()
    for key, grp in groupby(groups, key=lambda entry: entry[2][0].get("tuplet", {}).get("id")):
        if key is None:
            continue
        entries = list(grp)
        start0, _stop0, items0, bar = entries[0]
        signature = items0[0]["tuplet"]
        actual = signature["actual"]
        if key in seen or len(entries) < 2 or len(entries) > actual:
            raise PocketError(f"Incomplete or reused tuplet group {key}")
        seen.add(key)
        for i, (st, en, items, current_bar) in enumerate(entries):
            if items[0].get("tuplet") != signature or current_bar != bar or (i and entries[i - 1][1] != st):
                raise PocketError(f"Tuplet {key} must be contiguous inside one measure")
        durations = [en - st for st, en, _, _ in entries]
        if len(entries) == actual and all(d == durations[0] for d in durations):
            continue
        # Unequal-duration tuplet (e.g. quarter + eighth inside a 3:2 triplet):
        # Every member must be a positive integer multiple of unit = total_span / actual,
        # summing to exactly actual units!
        total_span = entries[-1][1] - start0
        unit = total_span / actual
        if unit <= 0 or any((d / unit).denominator != 1 for d in durations):
            raise PocketError(f"Tuplet {key} members must divide its span cleanly into {actual} subdivisions")
        if sum(int(d / unit) for d in durations) != actual:
            raise PocketError(f"Incomplete or reused tuplet group {key}")


def _part(part, measure_ends, frames, selected_complete):
    _fields(
        part,
        "id name midi_program transpose_chromatic transpose_diatonic voices events notation",
        "part",
        ("percussion",),
    )
    _label(part["name"], "part name")
    _integer(part["midi_program"], 0, 127, "midi_program")
    _integer(part["transpose_chromatic"], -127, 127, "transpose_chromatic")
    _integer(part["transpose_diatonic"], -70, 70, "transpose_diatonic")
    if "percussion" in part and type(part["percussion"]) is not bool:
        raise PocketError("part percussion flag must be a boolean")
    voices = _index(_array(part["voices"], "voices"), "voice")
    staves = {}
    for voice in voices.values():
        _fields(voice, "id staff clef", "voice")
        staff, clef = voice["staff"], voice["clef"]
        _integer(staff, 1, len(voices), "staff")
        if clef not in SUPPORTED_CLEFS or staves.setdefault(staff, clef) != clef:
            raise PocketError(f"Declare one supported clef ({', '.join(SUPPORTED_CLEFS)}) per staff")
    if set(staves) != set(range(1, len(staves) + 1)):
        raise PocketError("Staff numbers must be consecutive from one")
    is_percussion = bool(part.get("percussion", False)) or any(c == "percussion" for c in staves.values())
    if is_percussion:
        if any(c != "percussion" for c in staves.values()):
            raise PocketError("Percussion parts require clef='percussion' on every staff")
        if part["transpose_chromatic"] != 0 or part["transpose_diatonic"] != 0:
            raise PocketError("Percussion parts cannot declare pitch transposition")
    events = _index(part["events"], "event")
    for event in events.values():
        _fields(event, "id voice midi_note velocity start_frame end_frame", "event")
        _check_voice(event["voice"], voices)
        _integer(event["midi_note"], 0, 127, "midi_note")
        _integer(event["velocity"], 1, 127, "velocity")
        _bounds(event["start_frame"], event["end_frame"], frames)

    by_voice = defaultdict(list)
    by_event = defaultdict(list)
    for item in _index(part["notation"], "notation").values():
        _fields(item, "id voice start_qn duration_qn event_id written_pitch", "notation", ("tuplet", "tie"))
        _check_voice(item["voice"], voices)
        start = _qn(item["start_qn"], "notation start_qn")
        end = start + _qn(item["duration_qn"], "notation duration_qn")
        bar = bisect_right(measure_ends, start)
        if end <= start or bar >= len(measure_ends) or end > measure_ends[bar]:
            raise PocketError(f"Notation {item['id']} must fit inside one measure")
        if "tuplet" in item:
            tuplet = item["tuplet"]
            _fields(tuplet, "id actual normal", "tuplet")
            _id(tuplet["id"], "tuplet")
            _integer(tuplet["actual"], 2, 9, "tuplet actual")
            _integer(tuplet["normal"], 1, 9, "tuplet normal")
        if "tie" in item and item["tie"] not in ("start", "continue", "stop"):
            raise PocketError(f"Invalid tie on {item['id']}")
        event_id = item["event_id"]
        if event_id is None:
            if item["written_pitch"] is not None or "tie" in item:
                raise PocketError("A rest has neither pitch nor tie")
        else:
            if _id(event_id, "event_id") not in events:
                raise PocketError(f"Notation refers to unknown event {event_id}")
            _pitch(item, events[event_id], part["transpose_chromatic"], percussion=is_percussion)
            by_event[event_id].append((start, end, item))
        by_voice[item["voice"]].append((start, end, item, bar))
    for voice_id in voices:
        cursor = Fraction(0)
        timeline = sorted(by_voice[voice_id], key=lambda entry: (entry[0], entry[2]["id"]))
        # Group simultaneous items by onset_qn (polyphonic chord stacks; monophonic lines have size 1).
        onset_groups = []
        for start_qn, grp_iter in groupby(timeline, key=lambda entry: entry[0]):
            entries = list(grp_iter)
            items = [e[2] for e in entries]
            bar = entries[0][3]
            end_qn = entries[0][1]
            if len(entries) > 1:
                if any(it["event_id"] is None for it in items):
                    raise PocketError(f"Voice {voice_id} cannot combine a rest with simultaneous notes")
                first_dur = end_qn - start_qn
                first_tup = items[0].get("tuplet")
                seen_keys = set()
                for st, en, it, _ in entries:
                    if en - st != first_dur or it.get("tuplet") != first_tup:
                        raise PocketError(
                            f"Simultaneous notes in voice {voice_id} at {it['id']} must share duration and tuplet"
                        )
                    wp = it["written_pitch"]
                    # For percussion, distinct drum MIDI notes (e.g. Snare 38 + Clap 39) may share a display line
                    pkey = (events[it["event_id"]]["midi_note"],) if is_percussion else (wp["step"], wp["alter"], wp["octave"])
                    if pkey in seen_keys:
                        raise PocketError(f"Duplicate written pitch in chord stack in voice {voice_id} at {it['id']}")
                    seen_keys.add(pkey)
            if start_qn < cursor or (selected_complete and start_qn != cursor):
                raise PocketError(f"Voice {voice_id} has a gap or overlap at {items[0]['id']}")
            cursor = end_qn
            onset_groups.append((start_qn, end_qn, items, bar))
        if selected_complete and cursor != measure_ends[-1]:
            raise PocketError(f"Voice {voice_id} has incomplete notation coverage")
        _tuplets(onset_groups)
    if selected_complete and set(events) != set(by_event):
        raise PocketError("Complete selected score requires notation for every performed event")
    for event_id, segments in by_event.items():
        _ties(event_id, segments)


def _validate_optional_score_tracks(score, measure_starts, measure_ends, parts):
    from .harmony_model import validate_structured_chord, validate_technique_tags

    total_qn = measure_ends[-1]
    measure_start_set = set(measure_starts)
    measure_numbers = {m["number"] for m in score["measures"]}

    if "key_signatures" in score:
        ks_list = _array(score["key_signatures"], "key_signatures", empty=True)
        prev_qn = None
        for idx, ks in enumerate(ks_list):
            _fields(ks, "at_qn fifths mode", "key_signature")
            pos = _qn(ks["at_qn"], "key_signature at_qn")
            if pos not in measure_start_set:
                raise PocketError("key_signature at_qn must align to a measure start")
            if idx == 0 and pos != 0:
                raise PocketError("First key_signature must start at QN zero")
            if prev_qn is not None and pos <= prev_qn:
                raise PocketError("key_signatures must increase strictly")
            _integer(ks["fifths"], -7, 7, "key_signature fifths")
            if ks["mode"] not in ("major", "minor", "none"):
                raise PocketError("key_signature mode must be major, minor, or none")
            prev_qn = pos

    if "harmony" in score:
        h_list = _array(score["harmony"], "harmony", empty=True)
        seen_ids = set()
        prev_by_part: dict[str | None, Fraction] = {}
        for row in h_list:
            _fields(
                row,
                "id start_qn duration_qn chord part_id",
                "harmony",
                ("display_label", "function_label", "technique_tags"),
            )
            hid = _id(row["id"], "harmony")
            if hid in seen_ids:
                raise PocketError(f"Duplicate harmony ID {hid}")
            seen_ids.add(hid)
            start = _qn(row["start_qn"], "harmony start_qn")
            dur = _qn(row["duration_qn"], "harmony duration_qn")
            if dur <= 0 or start + dur > total_qn:
                raise PocketError(f"Harmony {hid} must have positive duration inside the score")
            pid = row["part_id"]
            if pid is not None and _id(pid, "harmony part_id") not in parts:
                raise PocketError(f"Harmony {hid} refers to unknown part {pid}")
            prev_end = prev_by_part.get(pid, Fraction(0))
            if start < prev_end:
                raise PocketError(f"Harmony {hid} overlaps an earlier chord span on part {pid}")
            prev_by_part[pid] = start + dur
            validate_structured_chord(row["chord"], label=f"harmony[{hid}].chord")
            if row.get("display_label") is not None:
                _label(row["display_label"], "harmony display_label")
            if row.get("function_label") is not None:
                _label(row["function_label"], "harmony function_label")
            if "technique_tags" in row:
                validate_technique_tags(row["technique_tags"], label=f"harmony[{hid}].technique_tags")

    if "rehearsals" in score:
        r_list = _array(score["rehearsals"], "rehearsals", empty=True)
        seen_bars = set()
        for row in r_list:
            _fields(row, "measure_number label", "rehearsal", ("form_role",))
            mnum = row["measure_number"]
            _integer(mnum, 0, 2**31 - 1, "rehearsal measure_number")
            if mnum not in measure_numbers or mnum in seen_bars:
                raise PocketError(f"Rehearsal measure_number {mnum} must uniquely match a declared measure")
            seen_bars.add(mnum)
            _label(row["label"], "rehearsal label")
            if row.get("form_role") is not None:
                _label(row["form_role"], "rehearsal form_role")

    if "provenance" in score and not isinstance(score["provenance"], dict):
        raise PocketError("score.provenance must be an object")


def validate_score_document(score, source):
    """Check an embedded authoring document against the edition's source and musical coordinates."""
    _fields(
        score,
        "schema title producer source coverage selection tempo measures parts",
        "score",
        ("conflicts", "key_signatures", "harmony", "rehearsals", "provenance"),
    )
    if score["schema"] != SCHEMA:
        raise PocketError(f"Expected score schema {SCHEMA}")
    for field in ("title", "producer"):
        _label(score[field], field)
    declared = score["source"]
    _fields(declared, "sha256 sample_rate frames", "score source")
    if any(type(declared[key]) is not type(source[key]) or declared[key] != source[key] for key in declared):
        raise PocketError("Score belongs to a different source hash or frame clock", code="source_mismatch")
    if score["coverage"] not in ("complete", "partial") or score["selection"] not in ("selected", "unresolved"):
        raise PocketError("Declare score coverage and selection")
    bars = _clock(score)
    measure_starts = [_qn(m["start_qn"], "measure start_qn") for m in score["measures"]]
    complete = score["coverage"] == "complete" and score["selection"] == "selected"
    parts = _index(_array(score["parts"], "parts"), "part")
    for part in parts.values():
        _part(part, bars, source["frames"], complete)
    _validate_optional_score_tracks(score, measure_starts, bars, parts)
    if "conflicts" in score:
        if score["selection"] != "unresolved":
            raise PocketError("A score with competing event choices must declare an unresolved selection")
        part_events = {key: {event["id"] for event in p["events"]} for key, p in parts.items()}
        for choice in _array(score["conflicts"], "conflicts"):
            _fields(choice, "part_id event_ids", "conflict")
            part_id = _id(choice["part_id"], "conflict part_id")
            choices = [_id(v, "conflict event ID") for v in _array(choice["event_ids"], "event_ids")]
            if (part_id not in parts or len(choices) < 2 or len(set(choices)) != len(choices)
                    or not part_events[part_id].issuperset(choices)):
                raise PocketError("A conflict must identify two or more distinct candidate events in its part")


def read_score(db, meta):
    """Read one complete, selected interpretation using only the open edition."""
    rows = db.execute("SELECT value FROM documents WHERE kind=? LIMIT 2", (SCHEMA,)).fetchall()
    if not rows:
        raise PocketError("Edition has no embedded score")
    if len(rows) > 1:
        raise PocketError("Multiple score interpretations need an explicit selection")
    score = json.loads(rows[0][0])
    validate_score_document(score, meta["source"])
    if score["selection"] == "unresolved":
        detail = "choose the intended performance and notation"
        if "conflicts" in score:
            choice = score["conflicts"][0]
            detail = f"choose among {', '.join(choice['event_ids'])} in part {choice['part_id']}"
        raise PocketError(f"Score selection is unresolved; {detail}")
    if score["coverage"] == "partial":
        raise PocketError("Score coverage is partial; a full export requires complete coverage")
    return score


def _score_notes(score, document_id):
    for i, part in enumerate(score["parts"]):
        for j, event in enumerate(part["events"]):
            yield event["start_frame"], event["end_frame"], {
                "midi_note": event["midi_note"], "velocity": event["velocity"],
                "part_id": part["id"], "voice_id": event["voice"], "event_id": event["id"],
                "attribution": score["producer"], "selection": score["selection"],
                "document_id": document_id, "pointer": f"/parts/{i}/events/{j}",
            }


def _merged_ranges(ranges):
    merged = []
    for lo, hi in sorted((int(r[0]), int(r[1])) for r in ranges):
        if merged and merged[-1][1] >= lo:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    return merged


def _score_frame(qn_val: Fraction, score: dict) -> int:
    """Convert exact score QN to clamped integer source frame using piecewise-constant score tempo."""
    rate = score["source"]["sample_rate"]
    max_frames = score["source"]["frames"]
    pts = [(_qn(p["at_qn"], "tempo"), p["us_per_quarter"]) for p in score["tempo"]]
    frame_f = Fraction(0)
    for idx, (pt_qn, us_per_q) in enumerate(pts):
        if qn_val <= pt_qn:
            break
        nxt = pts[idx + 1][0] if idx + 1 < len(pts) else qn_val
        seg_end = min(qn_val, nxt)
        if seg_end > pt_qn:
            frame_f += (seg_end - pt_qn) * us_per_q * rate / 1_000_000
    return max(0, min(max_frames, round(frame_f)))


def _score_harmony_rows(score, document_id):
    from .harmony_model import validate_structured_chord

    max_frames = score["source"]["frames"]
    for idx, row in enumerate(score.get("harmony", [])):
        s_qn = _qn(row["start_qn"], "harmony start_qn")
        e_qn = s_qn + _qn(row["duration_qn"], "harmony duration_qn")
        lo = _score_frame(s_qn, score)
        hi = max(lo + 1, min(max_frames, _score_frame(e_qn, score)))
        if lo >= max_frames:
            continue
        chord = validate_structured_chord(row["chord"])
        val = {
            "label": chord["symbol"],
            "chord": chord,
            "harmony_id": row["id"],
            "part_id": row["part_id"],
            "attribution": score["producer"],
            "document_id": document_id,
            "pointer": f"/harmony/{idx}",
        }
        if row.get("display_label") is not None:
            val["display_label"] = row["display_label"]
        if row.get("function_label") is not None:
            val["function_label"] = row["function_label"]
        if "technique_tags" in row:
            val["technique_tags"] = list(row["technique_tags"])
        yield lo, hi, val


def _score_rehearsal_rows(score, document_id):
    rehearsals = sorted(score.get("rehearsals", []), key=lambda r: r["measure_number"])
    if not rehearsals:
        return
    max_frames = score["source"]["frames"]
    measure_by_num = {m["number"]: m for m in score["measures"]}
    for idx, row in enumerate(rehearsals):
        m_start = _qn(measure_by_num[row["measure_number"]]["start_qn"], "measure start_qn")
        if idx + 1 < len(rehearsals):
            m_end = _qn(measure_by_num[rehearsals[idx + 1]["measure_number"]]["start_qn"], "measure start_qn")
        else:
            last_m = score["measures"][-1]
            m_end = _qn(last_m["start_qn"], "measure start_qn") + _qn(last_m["duration_qn"], "measure duration_qn")
        lo = _score_frame(m_start, score)
        hi = max(lo + 1, min(max_frames, _score_frame(m_end, score)))
        if lo >= max_frames:
            continue
        orig_idx = score["rehearsals"].index(row)
        val = {
            "label": row["label"],
            "measure_number": row["measure_number"],
            "attribution": score["producer"],
            "document_id": document_id,
            "pointer": f"/rehearsals/{orig_idx}",
        }
        if row.get("form_role") is not None:
            val["form_role"] = row["form_role"]
        yield lo, hi, val


def _validate_indexed_layer(db, layer: str, expected_rows):
    expected = {val["pointer"]: (lo, hi, val) for lo, hi, val in expected_rows}
    spans = _merged_ranges((lo, hi) for lo, hi, _ in expected.values())
    actual_spans = list(
        db.execute("SELECT start_frame,end_frame FROM coverage WHERE layer=? AND producer=?", (layer, SCHEMA))
    )
    if spans != _merged_ranges(actual_spans):
        raise PocketError(f"Score {layer} coverage differs from the embedded reading")
    for lo, hi, basis, raw in db.execute(
        "SELECT start_frame,end_frame,basis,value FROM records WHERE layer=? AND producer=?", (layer, SCHEMA)
    ):
        value = json.loads(raw)
        ptr = value.get("pointer") if isinstance(value, dict) else None
        row = expected.pop(ptr, None) if isinstance(ptr, str) else None
        if row is None or row != (lo, hi, value) or basis != "authored":
            raise PocketError(f"Score {layer} index differs from the embedded score")
    if expected:
        raise PocketError(f"Score {layer} index is missing embedded entries")


def validate_score_index(db, score, document_id):
    """Reconcile the queryable note, harmony, and rehearsal rows with the embedded score."""
    expected = {value["pointer"]: (lo, hi, value) for lo, hi, value in _score_notes(score, document_id)}
    if score["coverage"] == "complete" and score["selection"] == "selected":
        spans = [(0, score["source"]["frames"])]
    else:
        spans = _merged_ranges((lo, hi) for lo, hi, _ in expected.values())
    actual_spans = db.execute(
        "SELECT start_frame,end_frame FROM coverage WHERE layer='pitch.note' AND producer=?", (SCHEMA,)
    )
    if spans != _merged_ranges(actual_spans):
        raise PocketError("Score pitch.note coverage differs from the embedded reading")
    for lo, hi, basis, raw in db.execute(
        "SELECT start_frame,end_frame,basis,value FROM records WHERE layer='pitch.note' AND producer=?", (SCHEMA,)
    ):
        value = json.loads(raw)
        ptr = value.get("pointer") if isinstance(value, dict) else None
        row = expected.pop(ptr, None) if isinstance(ptr, str) else None
        if row is None or row != (lo, hi, value) or basis != "authored":
            raise PocketError("Score pitch.note index differs from the embedded event")
        if any(type(value[key]) is not type(v) for key, v in row[2].items()):
            raise PocketError("Score pitch.note index field type differs from the embedded event")
    if expected:
        raise PocketError("Score pitch.note index is missing embedded events")
    _validate_indexed_layer(db, "harmony.chord", _score_harmony_rows(score, document_id))
    _validate_indexed_layer(db, "structure.phrase", _score_rehearsal_rows(score, document_id))


def attach_score_dict(*, path: str, score: dict, output_path: str) -> dict:
    """Attach an in-memory validated score dict to a new immutable edition."""
    with _reader(path) as (db, meta):
        validate_score_document(score, meta["source"])
        if db.execute("SELECT 1 FROM documents WHERE kind=? LIMIT 1", (SCHEMA,)).fetchone():
            raise PocketError("Edition already has a score; attach a revised reading to its unscored parent")
        with extend_record(db, meta, output_path) as (writer, edition):
            document_id = writer.document(SCHEMA, score)
            count = 0
            complete = score["coverage"] == "complete" and score["selection"] == "selected"
            if complete:
                writer.cover("pitch.note", SCHEMA, 0, meta["source"]["frames"])
            for start, end, value in _score_notes(score, document_id):
                if not complete:
                    writer.cover("pitch.note", SCHEMA, start, end)
                writer.record("pitch.note", SCHEMA, "authored", start, end, value)
                count += 1
            harmony_count = 0
            for start, end, value in _score_harmony_rows(score, document_id):
                writer.cover("harmony.chord", SCHEMA, start, end)
                writer.record("harmony.chord", SCHEMA, "authored", start, end, value)
                harmony_count += 1
            rehearsal_count = 0
            for start, end, value in _score_rehearsal_rows(score, document_id):
                writer.cover("structure.phrase", SCHEMA, start, end)
                writer.record("structure.phrase", SCHEMA, "authored", start, end, value)
                rehearsal_count += 1
    return {
        "schema": "pocket.aural-score-attach/v1", "path": str(Path(output_path).expanduser().resolve()),
        "recording_id": edition, "parent_recording_id": meta["recording_id"], "source": meta["source"],
        "document_id": document_id, "parts": [part["id"] for part in score["parts"]], "events": count,
        "harmony_indexed": harmony_count, "rehearsals_indexed": rehearsal_count,
        "coverage": score["coverage"], "selection": score["selection"],
    }


def aural_score_attach(*, path: str, score_path: str, output_path: str) -> dict:
    """Attach an authored score manifest to a new immutable edition. Input audio is unnecessary."""
    try:
        score = json.loads(Path(score_path).expanduser().read_bytes())
    except (OSError, ValueError, UnicodeError) as exc:
        raise PocketError(f"Cannot read score manifest: {exc}") from exc
    return attach_score_dict(path=path, score=score, output_path=output_path)
