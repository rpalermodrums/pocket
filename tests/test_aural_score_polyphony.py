# SPDX-License-Identifier: AGPL-3.0-only
"""Tests for in-place evolved pocket.aural-score/v1 polyphony, chord symbols, keys, and rehearsals (Phase A3)."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET

import numpy as np
import pytest
import soundfile as sf

from pocket_music.aural_build import aural_build
from pocket_music.aural_score import aural_score_attach, validate_score_document
from pocket_music.aural_score_export import _abc, _musicxml
from pocket_music.aural_store import aural_query
from pocket_music.aural_tools import aural_validate
from pocket_music.errors import PocketError


def _make_base_aural(tmp_path):
    sr = 48000
    frames = 4 * sr  # 4 seconds = 8 QN at 120 BPM (2 bars of 4/4)
    wav = tmp_path / "score_audio.wav"
    sf.write(wav, np.zeros((frames, 1), dtype=np.float64), sr, subtype="DOUBLE")
    base = str(tmp_path / "base.aural")
    info = aural_build(path=str(wav), output_path=base, profile="signal")
    return base, info["source"]


def _polyphonic_score(source: dict) -> dict:
    # 2 bars of 4/4 at 120 BPM (500_000 us/qn): bar 1 = [0, 4), bar 2 = [4, 8)
    # Part 1: Bb Tenor Sax (transpose_chromatic=-2, transpose_diatonic=-1) playing concert G4 (written A4) & F4 (written G4)
    # Part 2: Piano playing 3-note polyphonic chord stack in ONE voice (Fm7b5 -> Ebmaj7)
    return {
        "schema": "pocket.aural-score/v1",
        "title": "All of You Polyphonic Test",
        "producer": "ryan",
        "source": {
            "sha256": source["sha256"],
            "sample_rate": source["sample_rate"],
            "frames": source["frames"],
        },
        "coverage": "complete",
        "selection": "selected",
        "tempo": [{"at_qn": [0, 1], "us_per_quarter": 500000}],
        "measures": [
            {"number": 1, "start_qn": [0, 1], "duration_qn": [4, 1], "beats": 4, "beat_type": 4, "pickup": False},
            {"number": 2, "start_qn": [4, 1], "duration_qn": [4, 1], "beats": 4, "beat_type": 4, "pickup": False},
        ],
        "key_signatures": [{"at_qn": [0, 1], "fifths": -3, "mode": "major"}],  # Eb major
        "harmony": [
            {
                "id": "h1",
                "start_qn": [0, 1],
                "duration_qn": [2, 1],
                "chord": {
                    "kind": "chord",
                    "root": {"step": "F", "alter": 0},
                    "quality": "m7b5",
                    "bass": {"step": "E", "alter": -1},
                },
                "function_label": "iiø7",
                "technique_tags": ["pedal_point"],
                "part_id": None,
            },
            {
                "id": "h2",
                "start_qn": [2, 1],
                "duration_qn": [2, 1],
                "chord": {"kind": "chord", "root": {"step": "B", "alter": -1}, "quality": "7"},
                "part_id": None,
            },
            {
                "id": "h3",
                "start_qn": [4, 1],
                "duration_qn": [4, 1],
                "chord": {"kind": "chord", "root": {"step": "E", "alter": -1}, "quality": "maj7"},
                "part_id": None,
            },
        ],
        "rehearsals": [{"measure_number": 1, "label": "A", "form_role": "A1"}],
        "parts": [
            {
                "id": "tenor",
                "name": "Tenor Sax",
                "midi_program": 66,
                "transpose_chromatic": -2,
                "transpose_diatonic": -1,
                "voices": [{"id": "v1", "staff": 1, "clef": "treble"}],
                "events": [
                    {"id": "t1", "voice": "v1", "midi_note": 67, "velocity": 90, "start_frame": 0, "end_frame": 96000},
                    {"id": "t2", "voice": "v1", "midi_note": 65, "velocity": 88, "start_frame": 96000, "end_frame": 192000},
                ],
                "notation": [
                    {
                        "id": "nt1",
                        "voice": "v1",
                        "start_qn": [0, 1],
                        "duration_qn": [4, 1],
                        "event_id": "t1",
                        "written_pitch": {"step": "A", "alter": 0, "octave": 4},
                    },
                    {
                        "id": "nt2",
                        "voice": "v1",
                        "start_qn": [4, 1],
                        "duration_qn": [4, 1],
                        "event_id": "t2",
                        "written_pitch": {"step": "G", "alter": 0, "octave": 4},
                    },
                ],
            },
            {
                "id": "piano",
                "name": "Piano",
                "midi_program": 0,
                "transpose_chromatic": 0,
                "transpose_diatonic": 0,
                "voices": [{"id": "rh", "staff": 1, "clef": "treble"}],
                "events": [
                    {"id": "p1", "voice": "rh", "midi_note": 56, "velocity": 72, "start_frame": 0, "end_frame": 96000},
                    {"id": "p2", "voice": "rh", "midi_note": 59, "velocity": 72, "start_frame": 0, "end_frame": 96000},
                    {"id": "p3", "voice": "rh", "midi_note": 63, "velocity": 72, "start_frame": 0, "end_frame": 96000},
                    {"id": "p4", "voice": "rh", "midi_note": 55, "velocity": 72, "start_frame": 96000, "end_frame": 192000},
                    {"id": "p5", "voice": "rh", "midi_note": 58, "velocity": 72, "start_frame": 96000, "end_frame": 192000},
                    {"id": "p6", "voice": "rh", "midi_note": 62, "velocity": 72, "start_frame": 96000, "end_frame": 192000},
                ],
                "notation": [
                    # Polyphonic 3-note chord stack in ONE voice!
                    {"id": "np1", "voice": "rh", "start_qn": [0, 1], "duration_qn": [4, 1], "event_id": "p1", "written_pitch": {"step": "A", "alter": -1, "octave": 3}},
                    {"id": "np2", "voice": "rh", "start_qn": [0, 1], "duration_qn": [4, 1], "event_id": "p2", "written_pitch": {"step": "C", "alter": -1, "octave": 4}},
                    {"id": "np3", "voice": "rh", "start_qn": [0, 1], "duration_qn": [4, 1], "event_id": "p3", "written_pitch": {"step": "E", "alter": -1, "octave": 4}},
                    {"id": "np4", "voice": "rh", "start_qn": [4, 1], "duration_qn": [4, 1], "event_id": "p4", "written_pitch": {"step": "G", "alter": 0, "octave": 3}},
                    {"id": "np5", "voice": "rh", "start_qn": [4, 1], "duration_qn": [4, 1], "event_id": "p5", "written_pitch": {"step": "B", "alter": -1, "octave": 3}},
                    {"id": "np6", "voice": "rh", "start_qn": [4, 1], "duration_qn": [4, 1], "event_id": "p6", "written_pitch": {"step": "D", "alter": 0, "octave": 4}},
                ],
            },
        ],
    }


def test_polyphonic_score_attach_indexing_validation_and_exports(tmp_path):
    base, source = _make_base_aural(tmp_path)
    score = _polyphonic_score(source)
    score_json = tmp_path / "score.json"
    score_json.write_text(json.dumps(score), encoding="utf-8")

    out_aural = str(tmp_path / "scored.aural")
    attached = aural_score_attach(path=base, score_path=str(score_json), output_path=out_aural)
    assert attached["events"] == 8
    assert attached["harmony_indexed"] == 3
    assert attached["rehearsals_indexed"] == 1

    # Strict aural_validate verifies pitch.note, harmony.chord, and structure.phrase indices!
    assert aural_validate(path=out_aural)["valid"] is True

    chords = aural_query(path=out_aural, start_frame=0, end_frame=source["frames"], layer="harmony.chord")["rows"]
    assert [r["value"]["label"] for r in chords] == ["Fm7b5/Eb", "Bb7", "Ebmaj7"]
    phrases = aural_query(path=out_aural, start_frame=0, end_frame=source["frames"], layer="structure.phrase")["rows"]
    assert phrases[0]["value"]["label"] == "A"
    assert phrases[0]["value"]["form_role"] == "A1"

    # MusicXML export: verify <chord/>, <harmony>, transposed Bb tenor sax (Gm7b5/F, F major = -1 fifth), <rehearsal>
    losses_xml = []
    xml_bytes = _musicxml(score, score["parts"], losses_xml)
    root = ET.fromstring(xml_bytes)
    p1 = root.find("./part[@id='P1']")
    p2 = root.find("./part[@id='P2']")
    assert p1.find(".//key/fifths").text == "-1"  # Eb (-3) transposed for Bb tenor (-2, -1 -> -2 fifths) => -1 (F major)
    assert p1.find(".//rehearsal").text == "A"
    harm_texts = [el.attrib["text"] for el in p1.findall(".//harmony/kind")]
    assert harm_texts == ["Gm7b5/F", "C7", "Fmaj7"]  # Concert Fm7b5/Eb -> Bb tenor Gm7b5/F!
    assert p2.find(".//harmony") is None  # Decision 5b: ensemble puts harmony on top/lead staff only
    assert len(p2.findall(".//note/chord")) == 4  # 2 chords * (3 - 1) <chord/> elements!

    # Individual concert piano part export gets concert harmony symbols
    xml_piano = ET.fromstring(_musicxml(score, [score["parts"][1]], []))
    assert [el.attrib["text"] for el in xml_piano.findall(".//harmony/kind")] == ["Fm7b5/Eb", "Bb7", "Ebmaj7"]

    # ABC export: verify chord brackets [...], split_for_harmony on bar 1, transposed Bb tenor symbols, measure-scoped accidentals
    losses_abc = []
    abc_text = _abc(score, score["parts"], losses_abc).decode("utf-8")
    assert '"Gm7b5/F"' in abc_text
    assert '"C7"' in abc_text
    assert "[P:A]" in abc_text
    assert any(l["kind"] == "split_for_harmony" for l in losses_abc)
    # Piano voice has polyphonic chord brackets in K:Eb (Ab and Eb omit redundant flats, Cb has _C)
    abc_piano = _abc(score, [score["parts"][1]], []).decode("utf-8")
    assert "K:Eb" in abc_piano
    assert "[A,-_C-E-]" in abc_piano or "[A,_CE]" in abc_piano


def test_polyphonic_validation_refuses_mixed_duration_and_unison(tmp_path):
    _, source = _make_base_aural(tmp_path)
    bad = _polyphonic_score(source)
    bad["parts"][1]["notation"][1]["duration_qn"] = [2, 1]  # Mixed duration in same onset group
    with pytest.raises(PocketError):
        validate_score_document(bad, source)
