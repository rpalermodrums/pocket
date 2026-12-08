# SPDX-License-Identifier: AGPL-3.0-only
"""Tests for vertical_voicing, melody_harmony_relation, and polyphonic_voice_leading (Phase P3)."""
from __future__ import annotations

import pytest

from pocket_music.errors import PocketError
from pocket_music.harmony_progression import harmony_progression_create
from pocket_music.material import make_note, material_import, new_material
from pocket_music.midi_analysis import midi_analyze
from pocket_music.midi_harmony_analysis import JAZZ_PIANO_LIL_LIMITS, JAZZ_PIANO_LIL_PROFILE


def _make_jazz_clip(store: str):
    # Bar 1 (0..4): Fm7b5 with a low minor 3rd (F2=41, Ab2=44 -> triggers LIL m3 < 48),
    # plus inner voice F#3=54 creating a minor-9th rub against melody G4=67!
    # Bar 2 (4..8): Ebmaj7 clean voicing (Eb3=51, G3=55, Bb3=58, D4=62) under melody F4=65.
    notes = [
        make_note("m1", 0, 4, 67, 88, role="melody", voice="melody"),
        make_note("b1", 0, 4, 41, 76, role="bass", voice="bass"),
        make_note("c1", 0, 4, 44, 70, role="comp", voice="v1"),
        make_note("c2", 0, 4, 54, 70, role="comp", voice="v2"),  # 67 - 54 = 13 (minor 9th rub!)
        make_note("m2", 4, 4, 65, 88, role="melody", voice="melody"),
        make_note("b2", 4, 4, 51, 76, role="bass", voice="bass"),
        make_note("c3", 4, 4, 55, 70, role="comp", voice="v1"),
        make_note("c4", 4, 4, 58, 70, role="comp", voice="v2"),
        make_note("c5", 4, 4, 62, 70, role="comp", voice="v3"),
    ]
    clip = {
        "id": "clip:1",
        "track_id": "track:1",
        "origin": {"space": "arrangement_qn", "n": 0, "d": 1},
        "length_qn": {"n": 8, "d": 1},
        "loop": False,
        "note_ids": [n["id"] for n in notes],
        "event_ids": [],
        "curve_ids": [],
    }
    mat = new_material("seed-ha", tracks=[{"id": "track:1", "name": "Piano"}], clips=[clip], notes=notes)
    return material_import({"kind": "material", "material": mat}, store, "req-ha-imp")["artifacts"]["material"]


def test_vertical_voicing_melody_harmony_and_polyphonic_vl(tmp_path):
    store = str(tmp_path / "store")
    mat_h = _make_jazz_clip(store)
    prog_h = harmony_progression_create(
        store,
        "req-ha-prog",
        {
            "label": "Two bars",
            "clock": {"space": "arrangement_qn", "length_qn": {"n": 8, "d": 1}},
            "spans": [
                {
                    "span_id": "s1",
                    "start_qn": {"n": 0, "d": 1},
                    "end_qn": {"n": 4, "d": 1},
                    "chord": {"kind": "chord", "root": {"step": "F", "alter": 0}, "quality": "m7b5"},
                    "basis": "authored",
                    "attribution": {"actor": "ryan", "actor_kind": "human", "statement": "Bar 1", "uncertainty": []},
                },
                {
                    "span_id": "s2",
                    "start_qn": {"n": 4, "d": 1},
                    "end_qn": {"n": 8, "d": 1},
                    "chord": {"kind": "chord", "root": {"step": "E", "alter": -1}, "quality": "maj7"},
                    "basis": "authored",
                    "attribution": {"actor": "ryan", "actor_kind": "human", "statement": "Bar 2", "uncertainty": []},
                },
            ],
        },
    )["artifacts"]["progression"]

    # Refuses melody_harmony_relation without melody_role
    with pytest.raises(PocketError) as exc:
        midi_analyze(mat_h, store, analyses=["melody_harmony_relation"])
    assert exc.value.code == "invalid_arguments"

    res = midi_analyze(
        mat_h,
        store,
        analyses=["vertical_voicing", "melody_harmony_relation", "polyphonic_voice_leading"],
        options={"melody_role": "melody", "progression": prog_h},
    )
    vv = res["measurements"]["vertical_voicing"]
    assert vv["low_interval_profile"] == JAZZ_PIANO_LIL_PROFILE
    assert vv["low_interval_limits"] == JAZZ_PIANO_LIL_LIMITS
    s1 = vv["clips"][0]["slices"][0]
    assert s1["declared_chord_symbol"] == "Fm7b5"
    # F2 (41) to Ab2 (44) is m3 (3 semitones) below threshold 48
    assert any(obs["lower_midi"] == 41 and obs["interval_semitones"] == 3 for obs in s1["low_interval_observations"])

    mhr = res["measurements"]["melody_harmony_relation"]["clips"][0]
    assert mhr["summary"]["minor_ninth_rub_slices"] == 1
    assert mhr["summary"]["register_crossing_slices"] == 0
    assert mhr["slices"][0]["minor_ninth_rubs"][0]["interval_semitones"] == 13

    pvl = res["measurements"]["polyphonic_voice_leading"]["clips"][0]
    assert pvl["transition_count"] == 1
    assert pvl["transitions"][0]["bass_delta_semitones"] == 10  # F2(41) -> Eb3(51)
    assert pvl["transitions"][0]["outer_motion_kind"] == "contrary"  # bass up, melody G4->F4 down
    assert pvl["transitions"][0]["min_l1_semitones"] is not None
