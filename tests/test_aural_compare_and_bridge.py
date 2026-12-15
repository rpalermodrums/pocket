# SPDX-License-Identifier: AGPL-3.0-only
"""End-to-end tests for aural_compare_editions, Core <-> AURAL bridge, and capabilities parity (Phases A4 & A5)."""
from __future__ import annotations

from pathlib import Path

import pytest

from pocket_music.artifact_store import read_bytes
from pocket_music.aural_bridge import aural_to_material, material_to_aural_score
from pocket_music.aural_build import aural_build
from pocket_music.aural_compare import aural_compare_editions
from pocket_music.aural_enrich import aural_enrich
from pocket_music.capabilities import capabilities_list
from pocket_music.errors import PocketError
from pocket_music.harmony_progression import harmony_progression_create, harmony_progression_edit, harmony_progression_query
from pocket_music.harmony_voicing import harmony_voicing_propose
from pocket_music.material import make_note, material_import, material_query, new_material
from pocket_music.midi_reference_render import midi_reference_render
from pocket_music.time_maps import musical_time


def _attr(s: str = "Test") -> dict:
    return {"actor": "ryan", "actor_kind": "human", "statement": s, "uncertainty": []}


def test_full_reharm_roundtrip_core_to_aural_compare_and_back(tmp_path):
    store = str(tmp_path / "store")
    # 1. Time map: 2 bars of 4/4 at 120 BPM (8 QN = 4.0 seconds)
    tm = musical_time(
        "create",
        store,
        request_id="rt-tm",
        definition={
            "source_context": {
                "schema": "pocket.time-context/v1",
                "context_id": "rt-clock",
                "attribution": "Synthetic roundtrip clock",
            },
            "domain_qn": {"start": {"n": 0, "d": 1}, "end": {"n": 8, "d": 1}},
            "tempo": [{"at_qn": {"n": 0, "d": 1}, "bpm": {"n": 120, "d": 1}, "interpolation": "step"}],
            "meter": [{"at_qn": {"n": 0, "d": 1}, "numerator": 4, "denominator": 4, "bar_number": 1, "partial_previous_bar": False}],
            "bar_one_qn": {"n": 0, "d": 1},
            "host_origin": {"arrangement_qn": {"n": 0, "d": 1}, "host_seconds": {"n": 0, "d": 1}},
        },
    )["artifacts"]["time_map"]

    # 2. Locked melody with a barline-crossing note (onset 2, dur 4 -> crosses bar 2 at QN 4!)
    mel_notes = [
        make_note("mel1", 0, 2, 70, 88, role="melody", voice="melody", written_pitch={"step": "B", "alter": -1, "octave": 4}),
        make_note("mel2", 2, 4, 67, 88, role="melody", voice="melody", written_pitch={"step": "G", "alter": 0, "octave": 4}),
    ]
    clip = {
        "id": "clip:mel",
        "track_id": "track:mel",
        "origin": {"space": "arrangement_qn", "n": 0, "d": 1},
        "length_qn": {"n": 8, "d": 1},
        "loop": False,
        "note_ids": ["mel1", "mel2"],
        "event_ids": [],
        "curve_ids": [],
    }
    mel_h = material_import(
        {"kind": "material", "material": new_material("rt-mel", tracks=[{"id": "track:mel", "name": "Lead"}], clips=[clip], notes=mel_notes)},
        store,
        "rt-mel-imp",
    )["artifacts"]["material"]

    # 3. Baseline progression (Fm7b5 -> Ebmaj7) & Reharm (Abm(maj7)/Eb -> Ebmaj7)
    prog_base = harmony_progression_create(
        store,
        "rt-prog-base",
        {
            "label": "Baseline",
            "clock": {"space": "arrangement_qn", "length_qn": {"n": 8, "d": 1}, "time_map_ref": tm},
            "key_regions": [
                {
                    "id": "kr1",
                    "span_qn": [{"n": 0, "d": 1}, {"n": 8, "d": 1}],
                    "key": {"tonic": {"step": "E", "alter": -1}, "mode": "major"},
                    "basis": "authored",
                    "attribution": _attr("Eb major"),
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
                    "chord": {"kind": "chord", "root": {"step": "E", "alter": -1}, "quality": "maj7"},
                    "basis": "authored",
                    "attribution": _attr(),
                },
            ],
        },
    )["artifacts"]["progression"]

    prog_reharm = harmony_progression_edit(
        store,
        "rt-prog-reharm",
        prog_base,
        [
            {
                "op": "replace_span",
                "span_qn": [{"n": 0, "d": 1}, {"n": 4, "d": 1}],
                "spans": [
                    {
                        "span_id": "s1-reharm",
                        "start_qn": {"n": 0, "d": 1},
                        "end_qn": {"n": 4, "d": 1},
                        "chord": {
                            "kind": "chord",
                            "root": {"step": "A", "alter": -1},
                            "quality": "m_maj7",
                            "bass": {"step": "E", "alter": -1},
                        },
                        "technique_tags": ["pedal_point", "modal_interchange"],
                        "basis": "authored",
                        "attribution": _attr("Eb pedal"),
                    }
                ],
            }
        ],
        _attr("Pedal reharm"),
    )["artifacts"]["progression"]

    # 4. Generate voicings & render both to WAV
    mat_base = harmony_voicing_propose(
        store,
        "rt-vp-base",
        {
            "label": "Base voicings",
            "progression": prog_base,
            "melody_material": mel_h,
            "melody_clip_id": "clip:mel",
            "melody_role": "melody",
            "voicing_profiles": ["shell_3_7_plus_bass/v1"],
            "register_bounds": {"bass_midi": [36, 55], "comp_midi": [48, 65]},
        },
    )["candidates"][0]["material"]

    mat_reharm = harmony_voicing_propose(
        store,
        "rt-vp-reharm",
        {
            "label": "Reharm voicings",
            "progression": prog_reharm,
            "melody_material": mel_h,
            "melody_clip_id": "clip:mel",
            "melody_role": "melody",
            "voicing_profiles": ["shell_3_7_plus_bass/v1"],
            "register_bounds": {"bass_midi": [36, 55], "comp_midi": [48, 65]},
        },
    )["candidates"][0]["material"]

    ren_base = midi_reference_render(store, "rt-ren-base", mat_base, tm, sample_rate=48000, channels=2)
    ren_reharm = midi_reference_render(store, "rt-ren-reharm", mat_reharm, tm, sample_rate=48000, channels=2)

    wav_base = tmp_path / "base.wav"
    wav_reharm = tmp_path / "reharm.wav"
    wav_base.write_bytes(read_bytes(ren_base["artifacts"]["audio"], store))
    wav_reharm.write_bytes(read_bytes(ren_reharm["artifacts"]["audio"], store))

    # 5. Build AURAL editions, enrich with jazz_v1, attach polyphonic scores via material_to_aural_score
    aural_base_raw = str(tmp_path / "base_raw.aural")
    aural_reharm_raw = str(tmp_path / "reharm_raw.aural")
    aural_build(path=str(wav_base), output_path=aural_base_raw, profile="signal")
    aural_build(path=str(wav_reharm), output_path=aural_reharm_raw, profile="signal")

    aural_base_jazz = str(tmp_path / "base_jazz.aural")
    aural_reharm_jazz = str(tmp_path / "reharm_jazz.aural")
    aural_enrich(path=aural_base_raw, audio_path=str(wav_base), output_path=aural_base_jazz, harmony_profile="jazz_v1")
    aural_enrich(path=aural_reharm_raw, audio_path=str(wav_reharm), output_path=aural_reharm_jazz, harmony_profile="jazz_v1")

    part_map = [
        {"id": "lead", "name": "Lead", "roles": ["melody"], "midi_program": 73, "clef": "treble"},
        {"id": "piano", "name": "Piano", "roles": ["comp"], "midi_program": 0, "clef": "treble"},
        {"id": "bass", "name": "Bass", "roles": ["bass"], "midi_program": 32, "clef": "bass"},
    ]
    aural_base_scored = str(tmp_path / "base_scored.aural")
    aural_reharm_scored = str(tmp_path / "reharm_scored.aural")
    m2a_base = material_to_aural_score(
        parent_aural_path=aural_base_jazz,
        output_path=aural_base_scored,
        store_root=store,
        material=mat_base,
        time_map=tm,
        part_mapping=part_map,
        title="All of You Baseline",
        producer="ryan",
        options={
            "harmony_progression": prog_base,
            "key_signatures": [{"at_qn": [0, 1], "fifths": -3, "mode": "major"}],
            "rehearsals": [{"measure_number": 1, "label": "A", "form_role": "A1"}],
        },
    )
    assert m2a_base["valid"] is True
    assert m2a_base["harmony_indexed"] == 2
    assert m2a_base["rehearsals_indexed"] == 1

    m2a_reharm = material_to_aural_score(
        parent_aural_path=aural_reharm_jazz,
        output_path=aural_reharm_scored,
        store_root=store,
        material=mat_reharm,
        time_map=tm,
        part_mapping=part_map,
        title="All of You Reharm",
        producer="ryan",
        options={
            "harmony_progression": prog_reharm,
            "key_signatures": [{"at_qn": [0, 1], "fifths": -3, "mode": "major"}],
            "rehearsals": [{"measure_number": 1, "label": "A", "form_role": "A1"}],
        },
    )
    assert m2a_reharm["valid"] is True

    # 6. Compare sibling editions bar-by-bar!
    comp = aural_compare_editions(
        baseline_path=aural_base_scored,
        candidate_path=aural_reharm_scored,
        slice_source="score_measures",
        chord_producer_baseline="pocket.aural-score/v1",
        chord_producer_candidate="pocket.aural-score/v1",
    )
    assert comp["total_slices"] == 2
    # Bar 1 changed (Fm7b5 -> Abm(maj7)/Eb); Bar 2 identical (Ebmaj7)
    assert comp["items"][0]["harmony_diff"]["changed"] is True
    assert comp["items"][0]["harmony_diff"]["baseline_chords"] == ["Fm7b5"]
    assert comp["items"][0]["harmony_diff"]["candidate_chords"] == ["Abm(maj7)/Eb"]
    assert comp["items"][1]["harmony_diff"]["changed"] is False
    assert comp["items"][0]["chroma_divergence"]["bass_pc_shifted"] is True

    # Bare unhashed melody_audio_path refuses
    with pytest.raises(PocketError) as exc:
        aural_compare_editions(
            baseline_path=aural_base_scored,
            candidate_path=aural_reharm_scored,
            melody_audio_path=str(wav_base),
        )
    assert exc.value.code == "invalid_arguments"

    # 7. Round-trip scored AURAL -> Pocket Core via aural_to_material
    rt = aural_to_material(aural_reharm_scored, store, "rt-back-1", options={"source_mode": "score"})
    assert "material" in rt["artifacts"]
    assert "harmony_progression" in rt["artifacts"]
    assert "structure" in rt["artifacts"]
    rt_prog = harmony_progression_query(store, rt["artifacts"]["harmony_progression"], section="spans")
    assert [sp["chord"]["symbol"] for sp in rt_prog["items"]] == ["Abm(maj7)/Eb", "Ebmaj7"]
    # Verify barline-crossing melody note (onset 2, dur 4) collapsed cleanly back to dur=4 with written_pitch G4!
    rt_events = material_query(rt["artifacts"]["material"], store, query="events")["records"]
    mel_back = [n for n in rt_events if n["role_ref"] == "lead"]
    assert [(n["onset"]["n"], n["duration_qn"]["n"], n["pitch"]["midi_note"], n["written_pitch"]) for n in mel_back] == [
        (0, 2, 70, {"step": "B", "alter": -1, "octave": 4}),
        (2, 4, 67, {"step": "G", "alter": 0, "octave": 4}),
    ]


def test_capabilities_registry_advertises_all_new_providers():
    caps = []
    cur = None
    while True:
        page = capabilities_list(limit=50, cursor=cur)
        caps.extend(page["capabilities"])
        cur = page.get("next_cursor")
        if not cur:
            break
    by_name = {c["public_tool"]: c for c in caps if c["public_tool"]}
    expected = {
        "harmony_progression_create",
        "harmony_progression_edit",
        "harmony_progression_query",
        "harmony_progression_diff",
        "material_spell",
        "harmony_voicing_propose",
        "midi_reference_render",
        "midi_reference_compare",
        "aural_compare_editions",
        "aural_to_material",
        "material_to_aural_score",
    }
    assert expected <= set(by_name)
    assert by_name["aural_compare_editions"]["output_schema"] == "pocket.aural-compare/v1"
    assert by_name["aural_to_material"]["output_schema"] == "pocket.operation-receipt/v1"
    assert by_name["aural_to_material"]["accepted_handles"] == ["pocket.artifact-handle/v1"]
    assert by_name["material_to_aural_score"]["output_schema"] == "pocket.material-to-aural-score/v1"
    assert by_name["harmony_progression_create"]["required_profile"] == "rational-harmony-progression/v1"
    assert by_name["harmony_voicing_propose"]["required_profile"] == "constraint-driven-voicing-proposals/v1"
    assert by_name["material_spell"]["required_profile"] == "symbolic-enharmonic-spelling/v1"
    assert by_name["midi_reference_render"]["required_profile"] == "deterministic-reference-synth/v1"
    for tool_name in (
        "aural_compare_editions",
        "aural_to_material",
        "material_to_aural_score",
        "harmony_progression_create",
        "harmony_voicing_propose",
        "material_spell",
        "midi_reference_render",
        "midi_reference_compare",
    ):
        assert by_name[tool_name]["prerequisites"]
