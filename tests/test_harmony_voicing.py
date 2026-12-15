# SPDX-License-Identifier: AGPL-3.0-only
"""Tests for deterministic voicing candidate generator (Phase P4)."""
from __future__ import annotations

import pytest

from pocket_music.errors import PocketError
from pocket_music.harmony_progression import harmony_progression_create
from pocket_music.harmony_voicing import VOICING_PROFILES, harmony_voicing_propose
from pocket_music.material import make_note, material_import, material_query, new_material


def _attr():
    return {"actor": "ryan", "actor_kind": "human", "statement": "Test", "uncertainty": []}


def test_harmony_voicing_all_profiles_and_7alt_guard(tmp_path):
    store = str(tmp_path / "store")
    mel_notes = [
        make_note("m1", 0, 4, 70, 90, role="melody", voice="melody"),  # Bb4 over Fm7b5
        make_note("m2", 4, 4, 68, 90, role="melody", voice="melody"),  # Ab4 over Bb7alt
        make_note("m3", 8, 4, 67, 90, role="melody", voice="melody"),  # G4 over Ebmaj7
    ]
    clip = {
        "id": "clip:mel",
        "track_id": "track:mel",
        "origin": {"space": "arrangement_qn", "n": 0, "d": 1},
        "length_qn": {"n": 12, "d": 1},
        "loop": False,
        "note_ids": ["m1", "m2", "m3"],
        "event_ids": [],
        "curve_ids": [],
    }
    mel_h = material_import(
        {"kind": "material", "material": new_material("seed-vp", tracks=[{"id": "track:mel", "name": "Lead"}], clips=[clip], notes=mel_notes)},
        store,
        "req-vp-mel",
    )["artifacts"]["material"]

    prog_h = harmony_progression_create(
        store,
        "req-vp-prog",
        {
            "label": "iiø7 - V7alt - Imaj7",
            "clock": {"space": "arrangement_qn", "length_qn": {"n": 12, "d": 1}},
            "key_regions": [
                {
                    "id": "kr1",
                    "span_qn": [{"n": 0, "d": 1}, {"n": 12, "d": 1}],
                    "key": {"tonic": {"step": "E", "alter": -1}, "mode": "major"},
                    "basis": "authored",
                    "attribution": _attr(),
                }
            ],
            "spans": [
                {
                    "span_id": "s1",
                    "start_qn": {"n": 0, "d": 1},
                    "end_qn": {"n": 4, "d": 1},
                    "chord": {"kind": "chord", "root": {"step": "F", "alter": 0}, "quality": "m7b5"},
                    "basis": "authored",
                    "attribution": _attr(),
                },
                {
                    "span_id": "s2",
                    "start_qn": {"n": 4, "d": 1},
                    "end_qn": {"n": 8, "d": 1},
                    "chord": {"kind": "chord", "root": {"step": "B", "alter": -1}, "quality": "7alt"},
                    "basis": "authored",
                    "attribution": _attr(),
                },
                {
                    "span_id": "s3",
                    "start_qn": {"n": 8, "d": 1},
                    "end_qn": {"n": 12, "d": 1},
                    "chord": {"kind": "chord", "root": {"step": "E", "alter": -1}, "quality": "maj7"},
                    "basis": "authored",
                    "attribution": _attr(),
                },
            ],
        },
    )["artifacts"]["progression"]

    # Bare 7alt without alt_voicing_rule refuses rather than silently guessing
    with pytest.raises(PocketError) as exc:
        harmony_voicing_propose(
            store,
            "req-vp-bare7alt",
            {
                "label": "Bare 7alt fail",
                "progression": prog_h,
                "melody_material": mel_h,
                "melody_clip_id": "clip:mel",
                "melody_role": "melody",
                "voicing_profiles": ["shell_3_7_plus_bass/v1"],
            },
        )
    assert exc.value.code == "invalid_arguments"

    # With alt_voicing_rule="b9_b13", all 4 profiles generate valid, spelled candidates preserving melody bit-exact
    res = harmony_voicing_propose(
        store,
        "req-vp-all4",
        {
            "label": "All 4 profiles",
            "progression": prog_h,
            "melody_material": mel_h,
            "melody_clip_id": "clip:mel",
            "melody_role": "melody",
            "voicing_profiles": list(VOICING_PROFILES),
            "alt_voicing_rule": "b9_b13",
            "register_bounds": {"bass_midi": [36, 55], "comp_midi": [48, 70]},
        },
    )
    assert res["candidate_count"] == 4
    assert res["no_addition"] == mel_h
    assert res["coverage"]["winner_selected"] is False
    for cand in res["candidates"]:
        assert cand["generated_note_count"] > 0
        events = material_query(cand["material"], store, query="events")["records"]
        mel_after = [n for n in events if n["role_ref"] == "melody"]
        assert [n["pitch"]["midi_note"] for n in mel_after] == [70, 68, 67]
        generated = [n for n in events if n["role_ref"] != "melody"]
        assert all("written_pitch" in n for n in generated)
        assert cand["measurements"]["melody_harmony_summary"]["register_crossing_slices"] == 0
        assert cand["measurements"]["melody_harmony_summary"]["minor_ninth_rub_slices"] == 0


def test_harmony_voicing_propose_32_bar_standard_does_not_trip_wire_cap(tmp_path):
    """Full 32-bar tune (32 chord spans + melody) must not trip midi_analyze's 16 KiB wire cap."""
    store = str(tmp_path / "store")
    spans = []
    notes = []
    for bar in range(32):
        s0, s1 = bar * 4, (bar + 1) * 4
        if bar % 2 == 0:
            chord = {"kind": "chord", "root": {"step": "F", "alter": 0}, "quality": "m7b5", "extensions": [], "alterations": [], "omissions": []}
        else:
            chord = {"kind": "chord", "root": {"step": "E", "alter": -1}, "quality": "maj7", "extensions": [], "alterations": [], "omissions": []}
        spans.append(
            {
                "span_id": f"sp-{bar}",
                "start_qn": {"n": s0, "d": 1},
                "end_qn": {"n": s1, "d": 1},
                "chord": chord,
                "basis": "authored",
                "attribution": _attr(),
            }
        )
        notes.append(make_note(f"m:{bar}", s0, 2, 70, 90, role="melody", voice="melody"))
        notes.append(make_note(f"m:{bar}b", s0 + 2, 2, 68, 90, role="melody", voice="melody"))

    prog_h = harmony_progression_create(
        store,
        "req-32bar-prog",
        {
            "label": "32-bar stress test",
            "clock": {"space": "arrangement_qn", "length_qn": {"n": 128, "d": 1}},
            "key_regions": [
                {
                    "id": "kr-1",
                    "span_qn": [{"n": 0, "d": 1}, {"n": 128, "d": 1}],
                    "key": {"tonic": {"step": "E", "alter": -1}, "mode": "major"},
                    "basis": "authored",
                    "attribution": _attr(),
                }
            ],
            "spans": spans,
        },
    )["artifacts"]["progression"]

    clip = {
        "id": "clip:mel32",
        "track_id": "track:mel32",
        "origin": {"space": "arrangement_qn", "n": 0, "d": 1},
        "length_qn": {"n": 128, "d": 1},
        "loop": False,
        "note_ids": [n["id"] for n in notes],
        "event_ids": [],
        "curve_ids": [],
    }
    mel_mat = new_material("mel32", tracks=[{"id": "track:mel32", "name": "Melody"}], clips=[clip], notes=notes)
    mel_h = material_import({"kind": "material", "material": mel_mat}, store, "req-mel32")["artifacts"]["material"]

    res = harmony_voicing_propose(
        store,
        "req-vp-32bar",
        {
            "label": "32-bar shell",
            "progression": prog_h,
            "melody_material": mel_h,
            "melody_clip_id": "clip:mel32",
            "melody_role": "melody",
            "voicing_profiles": ["shell_3_7_plus_bass/v1"],
            "register_bounds": {"bass_midi": [34, 53], "comp_midi": [44, 63]},
            "avoid_minor_ninth_against_melody": False,
        },
    )
    cand = res["candidates"][0]
    assert cand["abstained_spans"] == []
    assert cand["generated_note_count"] == 128
    assert cand["measurements"]["transition_count"] > 0
