# SPDX-License-Identifier: AGPL-3.0-only
"""Tests for deterministic offline reference-audition synthesis & review integration (Phase P5)."""
from __future__ import annotations

import pytest

from pocket_music.errors import PocketError
from pocket_music.material import make_note, material_import, new_material
from pocket_music.midi_reference_render import (
    load_midi_reference_render,
    midi_reference_compare,
    midi_reference_render,
)
from pocket_music.practice_previews import practice_preview
from pocket_music.practice_review import _processing
from pocket_music.time_maps import musical_time


def _make_time_map(store: str, req_id: str, length_qn: int = 8):
    return musical_time(
        "create",
        store,
        request_id=req_id,
        definition={
            "source_context": {
                "schema": "pocket.time-context/v1",
                "context_id": "ref-clock-120",
                "attribution": "Synthetic test clock",
            },
            "domain_qn": {"start": {"n": 0, "d": 1}, "end": {"n": length_qn, "d": 1}},
            "tempo": [{"at_qn": {"n": 0, "d": 1}, "bpm": {"n": 120, "d": 1}, "interpolation": "step"}],
            "host_origin": {"arrangement_qn": {"n": 0, "d": 1}, "host_seconds": {"n": 0, "d": 1}},
        },
    )["artifacts"]["time_map"]


def _make_mat(store: str, req_id: str, bass_midi: int):
    notes = [
        make_note("m1", 0, 4, 67, 88, role="melody", voice="melody"),
        make_note("b1", 0, 4, bass_midi, 80, role="bass", voice="bass"),
        make_note("c1", 0, 4, 56, 72, role="comp", voice="v1"),
        make_note("c2", 0, 4, 59, 72, role="comp", voice="v2"),
        make_note("c3", 0, 4, 63, 72, role="comp", voice="v3"),
    ]
    clip = {
        "id": "clip:1",
        "track_id": "track:1",
        "origin": {"space": "arrangement_qn", "n": 0, "d": 1},
        "length_qn": {"n": 4, "d": 1},
        "loop": False,
        "note_ids": [n["id"] for n in notes],
        "event_ids": [],
        "curve_ids": [],
    }
    return material_import(
        {"kind": "material", "material": new_material(req_id, tracks=[{"id": "track:1", "name": "Trio"}], clips=[clip], notes=notes)},
        store,
        req_id,
    )["artifacts"]["material"]


def test_reference_render_determinism_clipping_guard_preview_and_compare(tmp_path):
    store = str(tmp_path / "store")
    tm = _make_time_map(store, "req-tm-1", 8)
    mat_base = _make_mat(store, "req-m-base", 41)  # F2
    mat_reharm = _make_mat(store, "req-m-reharm", 39)  # Eb2 pedal

    r_base = midi_reference_render(store, "req-ren-base", mat_base, tm, sample_rate=48000, channels=2)
    r_base_2 = midi_reference_render(store, "req-ren-base-2", mat_base, tm, sample_rate=48000, channels=2)
    # Bit-for-bit identical audio hash across independent deterministic renders (no PEAK timestamp chunk)
    assert r_base["artifacts"]["audio"]["sha256"] == r_base_2["artifacts"]["audio"]["sha256"]
    from pocket_music.artifact_store import read_bytes

    assert b"PEAK" not in read_bytes(r_base["artifacts"]["audio"], store)[:128]
    assert r_base["artifacts"]["audio"]["artifact_schema"] == "pocket.render-audio/v1"
    assert r_base["coverage"]["production_audio"] is False
    assert r_base["coverage"]["exact_source_pcm"] is False

    # Revalidation passes and _processing flags source_exact=False
    loaded = load_midi_reference_render(r_base["artifacts"]["render"], store)
    proc = _processing(loaded)
    assert proc["source_exact"] is False

    # Clipping refuses rather than silently normalizing
    with pytest.raises(PocketError) as exc:
        midi_reference_render(store, "req-ren-clip", mat_base, tm, headroom_gain_db=24.0)
    assert exc.value.code == "invalid_arguments"

    # Works cleanly with practice_preview (PCM16 browser preview)
    prev = practice_preview(
        store_root=store,
        request_id="req-prev-1",
        render=r_base["artifacts"]["render"],
        profile="browser-pcm16-original-rate/v1",
    )
    assert prev["artifacts"]["preview"]["artifact_schema"] == "pocket.practice-preview/v1"

    # Works cleanly with midi_reference_compare
    r_reharm = midi_reference_render(store, "req-ren-reharm", mat_reharm, tm, sample_rate=48000, channels=2)
    comp = midi_reference_compare(
        store,
        "req-comp-1",
        "Does the Eb pedal open up bars 1-2?",
        r_base["artifacts"]["render"],
        [r_reharm["artifacts"]["render"]],
        {"actor": "ryan", "actor_kind": "human", "statement": "A/B reharm check", "uncertainty": []},
    )
    assert comp["artifacts"]["comparison"]["artifact_schema"] == "pocket.midi-reference-comparison/v1"
    assert comp["variant_count"] == 1
