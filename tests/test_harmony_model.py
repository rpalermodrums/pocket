# SPDX-License-Identifier: AGPL-3.0-only
"""Unit and contract tests for Pocket's shared harmonic model (Phase P0)."""
from __future__ import annotations

import pytest

from pocket_music.errors import PocketError
from pocket_music.harmony_model import (
    QUALITIES,
    chord_pitch_classes,
    format_chord_symbol,
    interval_label,
    midi_to_written_pitch,
    pitch_class,
    pitch_class_to_spelling,
    transpose_pitch_class_spelling,
    transpose_written_pitch,
    validate_attribution,
    validate_key_context,
    validate_pitch_class_spelling,
    validate_structured_chord,
    validate_technique_tags,
    validate_written_pitch,
    written_pitch_midi,
)


def test_pitch_class_spelling_and_written_pitch_reconciliation():
    eb = validate_pitch_class_spelling({"step": "E", "alter": -1})
    assert pitch_class(eb) == 3

    cb4 = validate_written_pitch({"step": "C", "alter": -1, "octave": 4}, expected_midi=59)
    assert written_pitch_midi(cb4) == 59

    # Transposing instrument (Bb tenor sax written D4 sounds C4 = MIDI 60 under transpose=-2)
    d4 = validate_written_pitch({"step": "D", "alter": 0, "octave": 4}, expected_midi=60, transpose_chromatic=-2)
    assert written_pitch_midi(d4, transpose_chromatic=-2) == 60

    with pytest.raises(PocketError) as exc:
        validate_written_pitch({"step": "C", "alter": 0, "octave": 4}, expected_midi=61)
    assert exc.value.code == "invalid_arguments"


def test_diatonic_transposition_and_triple_accidental_refusal():
    # Eb -> C is down a minor 3rd: diatonic_steps=-2, chromatic_semitones=-3
    assert transpose_pitch_class_spelling({"step": "E", "alter": -1}, -2, -3) == {"step": "C", "alter": 0}
    assert transpose_pitch_class_spelling({"step": "F", "alter": 0}, -2, -3) == {"step": "D", "alter": 0}

    # Written pitch transposition preserves exact MIDI
    wp = transpose_written_pitch({"step": "E", "alter": -1, "octave": 4}, -2, -3)
    assert wp == {"step": "C", "alter": 4 - 0 - 0 if False else 0, "octave": 4}
    assert written_pitch_midi(wp) == 60

    # Refuses triple flat (|alter| > 2)
    with pytest.raises(PocketError) as exc:
        transpose_pitch_class_spelling({"step": "C", "alter": -2}, 0, -1)
    assert exc.value.code == "invalid_arguments"


def test_structured_chord_canonical_symbols_and_all_qualities():
    assert validate_structured_chord({"kind": "no_chord"}) == {"kind": "no_chord", "symbol": "N.C."}

    # All of You iconic chords
    fm7b5 = validate_structured_chord({"kind": "chord", "root": {"step": "F", "alter": 0}, "quality": "m7b5"})
    assert fm7b5["symbol"] == "Fm7b5"

    abm_maj7_eb = validate_structured_chord(
        {
            "kind": "chord",
            "root": {"step": "A", "alter": -1},
            "quality": "m_maj7",
            "bass": {"step": "E", "alter": -1},
        }
    )
    assert abm_maj7_eb["symbol"] == "Abm(maj7)/Eb"

    ebmaj9_sharp11 = validate_structured_chord(
        {
            "kind": "chord",
            "root": {"step": "E", "alter": -1},
            "quality": "maj7",
            "extensions": ["9"],
            "alterations": ["#11"],
        }
    )
    assert ebmaj9_sharp11["symbol"] == "Ebmaj9(#11)"

    e7_sharp9_b13 = validate_structured_chord(
        {
            "kind": "chord",
            "root": {"step": "E", "alter": 0},
            "quality": "7",
            "alterations": ["#9", "b13"],
        }
    )
    assert e7_sharp9_b13["symbol"] == "E7(#9,b13)"

    # Every quality validates cleanly
    for q in QUALITIES:
        c = validate_structured_chord({"kind": "chord", "root": {"step": "C", "alter": 0}, "quality": q})
        assert c["symbol"] == format_chord_symbol(c)


def test_tension_cooccurrence_and_canonicalization_guards():
    # Multi-altered same-degree tensions (b9, #9) allowed by default
    c = validate_structured_chord(
        {
            "kind": "chord",
            "root": {"step": "B", "alter": -1},
            "quality": "7",
            "alterations": ["b9", "#9"],
        }
    )
    assert c["symbol"] == "Bb7(b9,#9)"
    assert "allow_split_degrees" not in c

    # Mixed natural + altered same-degree guarded behind allow_split_degrees
    with pytest.raises(PocketError) as exc:
        validate_structured_chord(
            {
                "kind": "chord",
                "root": {"step": "G", "alter": 0},
                "quality": "7",
                "extensions": ["9"],
                "alterations": ["#9"],
            }
        )
    assert exc.value.code == "invalid_request"

    split_ok = validate_structured_chord(
        {
            "kind": "chord",
            "root": {"step": "G", "alter": 0},
            "quality": "7",
            "extensions": ["9"],
            "alterations": ["#9"],
            "allow_split_degrees": True,
        }
    )
    assert split_ok["allow_split_degrees"] is True
    assert split_ok["symbol"] == "G9(#9)"

    # 7alt forbids natural extensions unless allow_split_degrees=True
    with pytest.raises(PocketError) as exc_alt:
        validate_structured_chord(
            {
                "kind": "chord",
                "root": {"step": "B", "alter": -1},
                "quality": "7alt",
                "extensions": ["9"],
            }
        )
    assert exc_alt.value.code == "invalid_request"

    # b5 rejected on m7b5 / dim / dim7
    for q in ("m7b5", "dim", "dim7"):
        with pytest.raises(PocketError):
            validate_structured_chord(
                {"kind": "chord", "root": {"step": "F", "alter": 0}, "quality": q, "alterations": ["b5"]}
            )

    # #5 forbidden on maj/7/maj7/aug/aug7/aug_maj7
    for q in ("maj", "7", "maj7", "aug", "aug7", "aug_maj7"):
        with pytest.raises(PocketError):
            validate_structured_chord(
                {"kind": "chord", "root": {"step": "C", "alter": 0}, "quality": q, "alterations": ["#5"]}
            )

    # b5 + #5 together forbidden
    with pytest.raises(PocketError):
        validate_structured_chord(
            {"kind": "chord", "root": {"step": "C", "alter": 0}, "quality": "m7", "alterations": ["b5", "#5"]}
        )

    # bass == root refused
    with pytest.raises(PocketError):
        validate_structured_chord(
            {
                "kind": "chord",
                "root": {"step": "F", "alter": 0},
                "quality": "m7b5",
                "bass": {"step": "F", "alter": 0},
            }
        )

    # symbol mismatch refused
    with pytest.raises(PocketError):
        validate_structured_chord(
            {"kind": "chord", "root": {"step": "F", "alter": 0}, "quality": "m7b5", "symbol": "Fø7"}
        )


def test_chord_pitch_classes_and_b5_replaces_p5():
    # Fm7b5 = F(5), Ab(8), Cb(11), Eb(3)
    fm7b5_pcs = chord_pitch_classes({"kind": "chord", "root": {"step": "F", "alter": 0}, "quality": "m7b5"})
    assert fm7b5_pcs["root_pc"] == 5
    assert fm7b5_pcs["bass_pc"] == 5
    assert fm7b5_pcs["core_pcs"] == [5, 8, 11, 3]
    assert fm7b5_pcs["guide_tone_pcs"] == [8, 3]

    # C7(b5) replaces P5 (7) with b5 (6) in core_pcs
    c7b5 = chord_pitch_classes(
        {"kind": "chord", "root": {"step": "C", "alter": 0}, "quality": "7", "alterations": ["b5"]}
    )
    assert 7 not in c7b5["core_pcs"]
    assert c7b5["core_pcs"] == [0, 4, 6, 10]
    assert c7b5["tension_pcs"] == []

    # Bare 7alt exposes altered_halo_pcs without silently picking one alteration
    bb7alt = chord_pitch_classes({"kind": "chord", "root": {"step": "B", "alter": -1}, "quality": "7alt"})
    assert bb7alt["core_pcs"] == [10, 2, 8]
    assert bb7alt["altered_halo_pcs"] == [11, 1, 4, 6]


def test_key_context_spelling_and_helpers():
    eb_maj = validate_key_context({"tonic": {"step": "E", "alter": -1}, "mode": "major"})
    assert pitch_class_to_spelling(3, eb_maj) == {"step": "E", "alter": -1}
    assert pitch_class_to_spelling(8, eb_maj) == {"step": "A", "alter": -1}
    assert pitch_class_to_spelling(10, eb_maj) == {"step": "B", "alter": -1}

    wp = midi_to_written_pitch(63, eb_maj)
    assert wp == {"step": "E", "alter": -1, "octave": 4}
    assert interval_label(1) == "m2/b9"
    assert interval_label(6) == "TT/#11/b5"

    attr = validate_attribution(
        {"actor": "ryan", "actor_kind": "human", "statement": "Baseline", "uncertainty": []}
    )
    assert attr["actor"] == "ryan"
    assert validate_technique_tags(["pedal_point", "modal_interchange"]) == ["pedal_point", "modal_interchange"]
