# SPDX-License-Identifier: AGPL-3.0-only
"""Tests for span-level replace_voicing in midi_transform (Phase P2)."""
from __future__ import annotations

import pytest

from pocket_music.errors import PocketError
from pocket_music.harmony_progression import harmony_progression_create
from pocket_music.material import make_note, material_import, material_query, new_material
from pocket_music.midi_edit import midi_transform


def _baseline_material(store: str):
    melody = make_note(
        "note:mel1",
        0,
        4,
        67,
        90,
        role="melody",
        voice="melody",
        written_pitch={"step": "G", "alter": 0, "octave": 4},
    )
    c1 = make_note("note:c1", 0, 4, 53, 72, role="comp", voice="v1")
    c2 = make_note("note:c2", 0, 4, 56, 72, role="comp", voice="v2")
    c3 = make_note("note:c3", 0, 4, 59, 72, role="comp", voice="v3")
    clip = {
        "id": "clip:1",
        "track_id": "track:1",
        "origin": {"space": "arrangement_qn", "n": 0, "d": 1},
        "length_qn": {"n": 8, "d": 1},
        "loop": False,
        "note_ids": ["note:mel1", "note:c1", "note:c2", "note:c3"],
        "event_ids": [],
        "curve_ids": [],
    }
    mat = new_material("seed-rv", tracks=[{"id": "track:1", "name": "Piano"}], clips=[clip], notes=[melody, c1, c2, c3])
    return material_import({"kind": "material", "material": mat}, store, "req-rv-imp")["artifacts"]["material"]


def _lit(onset: int, dur: int, midi: int, role: str, voice: str, wp: dict | None = None) -> dict:
    note = {
        "onset_qn": {"n": onset, "d": 1},
        "duration_qn": {"n": dur, "d": 1},
        "pitch": {"midi_note": midi, "cents_offset": 0, "tuning_ref": "tuning:12tet-a440"},
        "velocity": {"domain": "midi1_7bit", "value": 74},
        "release_velocity": {"domain": "midi1_7bit", "value": 0},
        "channel": 1,
        "mute": False,
        "voice_id": voice,
        "role_ref": role,
    }
    if wp is not None:
        note["written_pitch"] = wp
    return note


def test_replace_voicing_cardinality_change_and_melody_protection(tmp_path):
    store = str(tmp_path / "store")
    h0 = _baseline_material(store)
    prog = harmony_progression_create(
        store,
        "req-rv-prog",
        {
            "label": "Reharm",
            "clock": {"space": "arrangement_qn", "length_qn": {"n": 8, "d": 1}},
            "spans": [
                {
                    "span_id": "s1",
                    "start_qn": {"n": 0, "d": 1},
                    "end_qn": {"n": 8, "d": 1},
                    "chord": {
                        "kind": "chord",
                        "root": {"step": "A", "alter": -1},
                        "quality": "m_maj7",
                        "bass": {"step": "E", "alter": -1},
                    },
                    "basis": "authored",
                    "attribution": {"actor": "ryan", "actor_kind": "human", "statement": "Pedal", "uncertainty": []},
                }
            ],
        },
    )["artifacts"]["progression"]

    # Select only the 3 comping notes
    sel = material_query(h0, store, selection={"note_ids": ["note:c1", "note:c2", "note:c3"]}, query="events")["selection"]

    # Replace 3 comp notes with 5 notes (Eb pedal + 4-note Abm(maj7) voicing split across 2 beats)
    res = midi_transform(
        h0,
        sel,
        [
            {
                "op": "replace_voicing",
                "clip_id": "clip:1",
                "time_space": "clip_qn",
                "origin_arrangement_qn": None,
                "span_qn": [{"n": 0, "d": 1}, {"n": 4, "d": 1}],
                "target_roles": ["comp", "bass"],
                "protected_roles": ["melody"],
                "notes": [
                    _lit(0, 4, 51, "bass", "bass", {"step": "E", "alter": -1, "octave": 3}),
                    _lit(0, 2, 56, "comp", "v1", {"step": "A", "alter": -1, "octave": 3}),
                    _lit(0, 2, 59, "comp", "v2", {"step": "C", "alter": -1, "octave": 4}),
                    _lit(2, 2, 60, "comp", "v1", {"step": "C", "alter": 0, "octave": 4}),
                    _lit(2, 2, 63, "comp", "v2", {"step": "E", "alter": -1, "octave": 4}),
                ],
                "allow_empty_tacet": False,
                "gate_boundary_policy": "within_span",
                "controller_timeline": "preserve_existing",
                "hypothesis": {
                    "label": "Eb pedal + Abm(maj7) movement",
                    "actor": "ryan",
                    "actor_kind": "human",
                    "statement": "Replace 3-note Fm7b5 with 5-note pedal voicing",
                    "uncertainty": ["Audition low-mid clarity"],
                    "baseline_chord": {"kind": "chord", "root": {"step": "F", "alter": 0}, "quality": "m7b5"},
                    "proposed_chords": [
                        {
                            "span_qn": [{"n": 0, "d": 1}, {"n": 4, "d": 1}],
                            "chord": {
                                "kind": "chord",
                                "root": {"step": "A", "alter": -1},
                                "quality": "m_maj7",
                                "bass": {"step": "E", "alter": -1},
                            },
                        }
                    ],
                    "technique_tags": ["pedal_point", "modal_interchange"],
                    "progression_ref": prog,
                },
            }
        ],
        store,
        "req-rv-1",
    )
    child_h = res["artifacts"]["material"]
    events = material_query(child_h, store, query="events")["records"]
    assert len(events) == 6  # 1 untouched melody + 5 new notes
    mel_after = [n for n in events if n["id"] == "note:mel1"][0]
    assert mel_after["pitch"]["midi_note"] == 67
    assert mel_after["written_pitch"] == {"step": "G", "alter": 0, "octave": 4}
    inserted = [n for n in events if n["id"] != "note:mel1"]
    assert all(n["derived_from"] == ["note:c1", "note:c2", "note:c3"] for n in inserted)


def test_replace_voicing_refuses_protected_melody_and_supports_tacet(tmp_path):
    store = str(tmp_path / "store")
    h0 = _baseline_material(store)
    bad_sel = material_query(h0, store, selection={"note_ids": ["note:mel1", "note:c1"]}, query="events")["selection"]

    base_op = {
        "op": "replace_voicing",
        "clip_id": "clip:1",
        "time_space": "clip_qn",
        "origin_arrangement_qn": None,
        "span_qn": [{"n": 0, "d": 1}, {"n": 4, "d": 1}],
        "target_roles": ["comp"],
        "protected_roles": ["melody"],
        "notes": [],
        "allow_empty_tacet": True,
        "gate_boundary_policy": "within_span",
        "controller_timeline": "preserve_existing",
        "hypothesis": {
            "label": "Stop-time tacet",
            "actor": "ryan",
            "actor_kind": "human",
            "statement": "Drop comping for solo melody break",
            "uncertainty": [],
            "baseline_chord": None,
            "proposed_chords": [],
            "technique_tags": ["tacet_break"],
            "progression_ref": None,
        },
    }
    with pytest.raises(PocketError) as exc:
        midi_transform(h0, bad_sel, [base_op], store, "req-rv-prot")
    assert exc.value.code == "locked_field"

    # Explicit tacet works when only comp notes are selected
    good_sel = material_query(h0, store, selection={"note_ids": ["note:c1", "note:c2", "note:c3"]}, query="events")["selection"]
    res = midi_transform(h0, good_sel, [base_op], store, "req-rv-tacet")
    events = material_query(res["artifacts"]["material"], store, query="events")["records"]
    assert [n["id"] for n in events] == ["note:mel1"]
