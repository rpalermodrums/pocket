# SPDX-License-Identifier: AGPL-3.0-only
"""Tests for pocket.harmony-progression/v1 and inline written_pitch (Phase P1)."""
from __future__ import annotations

import pytest

from pocket_music.errors import PocketError
from pocket_music.harmony_progression import (
    harmony_progression_create,
    harmony_progression_diff,
    harmony_progression_edit,
    harmony_progression_query,
)
from pocket_music.material import make_note, material_import, material_query, material_spell, new_material
from pocket_music.midi_edit import midi_transform


def _attr(statement: str = "Baseline") -> dict:
    return {"actor": "ryan", "actor_kind": "human", "statement": statement, "uncertainty": []}


def _span(span_id: str, start: int, end: int, root_step: str, root_alter: int, quality: str, **extra) -> dict:
    chord = {"kind": "chord", "root": {"step": root_step, "alter": root_alter}, "quality": quality}
    if "bass" in extra:
        chord["bass"] = extra.pop("bass")
    if "extensions" in extra:
        chord["extensions"] = extra.pop("extensions")
    if "alterations" in extra:
        chord["alterations"] = extra.pop("alterations")
    return {
        "span_id": span_id,
        "start_qn": {"n": start, "d": 1},
        "end_qn": {"n": end, "d": 1},
        "chord": chord,
        "basis": "authored",
        "attribution": _attr(),
        **extra,
    }


def test_harmony_progression_create_query_edit_and_diff(tmp_path):
    store = str(tmp_path / "store")
    created = harmony_progression_create(
        store,
        "req-prog-1",
        {
            "label": "All of You — A1 Baseline",
            "clock": {"space": "arrangement_qn", "length_qn": {"n": 16, "d": 1}, "pickup_qn": {"n": 0, "d": 1}},
            "key_regions": [
                {
                    "id": "kr-1",
                    "span_qn": [{"n": 0, "d": 1}, {"n": 16, "d": 1}],
                    "key": {"tonic": {"step": "E", "alter": -1}, "mode": "major"},
                    "basis": "authored",
                    "attribution": _attr("Eb major"),
                }
            ],
            "spans": [
                _span("ch-1", 0, 8, "F", 0, "m7b5", function_label="iiø7"),
                _span("ch-2", 8, 16, "E", -1, "maj7", function_label="Imaj7"),
            ],
        },
    )
    prog_h = created["artifacts"]["progression"]
    assert created["span_count"] == 2
    assert created["coverage"]["complete"] is True

    # Query summary & paginated spans
    summary = harmony_progression_query(store, prog_h, section="summary")
    assert summary["span_count"] == 2
    page1 = harmony_progression_query(store, prog_h, section="spans", limit=1)
    assert len(page1["items"]) == 1
    assert page1["items"][0]["chord"]["symbol"] == "Fm7b5"
    page2 = harmony_progression_query(store, prog_h, section="spans", limit=1, cursor=page1["next_cursor"])
    assert len(page2["items"]) == 1
    assert page2["items"][0]["chord"]["symbol"] == "Ebmaj7"
    assert page2["next_cursor"] is None

    # Lock guard refuses editing locked span
    with pytest.raises(PocketError) as exc_lock:
        harmony_progression_edit(
            store,
            "req-lock-fail",
            prog_h,
            [
                {
                    "op": "replace_span",
                    "span_qn": [{"n": 0, "d": 1}, {"n": 8, "d": 1}],
                    "spans": [_span("ch-new", 0, 8, "A", -1, "m_maj7", bass={"step": "E", "alter": -1})],
                }
            ],
            _attr("Should fail lock"),
            locks={"locked_span_ids": ["ch-1"]},
        )
    assert exc_lock.value.code == "locked_field"

    # Reharm branch: split bar 1-2 into Abm(maj7)/Eb + E7(#11) tritone sub, lock bar 3-4 Ebmaj7
    edited = harmony_progression_edit(
        store,
        "req-prog-edit-1",
        prog_h,
        [
            {
                "op": "replace_span",
                "span_qn": [{"n": 0, "d": 1}, {"n": 8, "d": 1}],
                "spans": [
                    _span(
                        "ch-1a",
                        0,
                        4,
                        "A",
                        -1,
                        "m_maj7",
                        bass={"step": "E", "alter": -1},
                        technique_tags=["pedal_point", "modal_interchange"],
                    ),
                    _span(
                        "ch-1b",
                        4,
                        8,
                        "E",
                        0,
                        "7",
                        alterations=["#11"],
                        technique_tags=["tritone_sub"],
                    ),
                ],
            }
        ],
        _attr("Pedal + tritone sub"),
        locks={"locked_span_ids": ["ch-2"]},
        label="All of You — A1 Reharm",
    )
    cand_h = edited["artifacts"]["progression"]

    diff = harmony_progression_diff(store, prog_h, cand_h)
    assert diff["total_intervals"] == 3
    assert diff["changed_intervals"] == 2
    assert diff["items"][0]["change_kind"] == "harmonic_rhythm_split"
    assert diff["items"][0]["candidate_symbol"] == "Abm(maj7)/Eb"
    assert diff["items"][1]["candidate_symbol"] == "E7(#11)"
    assert diff["items"][2]["change_kind"] == "identical"

    # Reverse diff (cand -> base) must classify harmonic_rhythm_merge cleanly
    rev_diff = harmony_progression_diff(store, cand_h, prog_h)
    assert rev_diff["changed_intervals"] == 2
    assert rev_diff["items"][0]["change_kind"] == "harmonic_rhythm_merge"

    # Transpose all down a minor 3rd (Eb -> C)
    transposed = harmony_progression_edit(
        store,
        "req-prog-tr",
        prog_h,
        [{"op": "transpose_all", "diatonic_steps": -2, "chromatic_semitones": -3}],
        _attr("Transpose Eb to C"),
    )
    tr_spans = harmony_progression_query(store, transposed["artifacts"]["progression"], section="spans")
    assert [sp["chord"]["symbol"] for sp in tr_spans["items"]] == ["Dm7b5", "Cmaj7"]


def test_inline_written_pitch_and_material_spell(tmp_path):
    store = str(tmp_path / "store")
    n1 = make_note("note:1", 0, 4, 63, 80, role="melody", voice="melody")
    assert "written_pitch" not in n1  # Omitted when unspelled!
    clip = {
        "id": "clip:1",
        "track_id": "track:1",
        "origin": {"space": "arrangement_qn", "n": 0, "d": 1},
        "length_qn": {"n": 8, "d": 1},
        "loop": False,
        "note_ids": ["note:1"],
        "event_ids": [],
        "curve_ids": [],
    }
    mat = new_material("seed-spell", tracks=[{"id": "track:1", "name": "Lead"}], clips=[clip], notes=[n1])
    imp = material_import({"kind": "material", "material": mat}, store, "req-imp-1")
    h0 = imp["artifacts"]["material"]

    # Attach written_pitch via material_spell
    spelled = material_spell(
        store,
        "req-spell-1",
        h0,
        [{"note_id": "note:1", "written_pitch": {"step": "E", "alter": -1, "octave": 4}}],
        _attr("Spell Eb4"),
    )
    assert spelled["complete"] is True
    assert spelled["updated_count"] == 1
    h1 = spelled["artifacts"]["material"]

    # Mismatched spelling refuses
    with pytest.raises(PocketError) as exc:
        material_spell(
            store,
            "req-spell-bad",
            h0,
            [{"note_id": "note:1", "written_pitch": {"step": "E", "alter": 0, "octave": 4}}],
            _attr("Bad spelling"),
        )
    assert exc.value.code == "invalid_arguments"

    # Shift preserves written_pitch; transpose clears written_pitch to prevent stale spelling
    sel = material_query(h1, store, query="events")["selection"]
    shifted = midi_transform(h1, sel, [{"op": "shift", "delta_qn": 1}], store, "req-shift")
    sh_events = material_query(shifted["artifacts"]["material"], store, query="events")
    assert sh_events["records"][0]["written_pitch"] == {"step": "E", "alter": -1, "octave": 4}

    transposed = midi_transform(h1, sel, [{"op": "transpose", "semitones": 2}], store, "req-tr")
    tr_events = material_query(transposed["artifacts"]["material"], store, query="events")
    assert "written_pitch" not in tr_events["records"][0]
