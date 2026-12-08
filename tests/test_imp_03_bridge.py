# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic unit tests for IMP-03: AURAL -> RecordBag -> Whisker -> Weave bridge."""

from __future__ import annotations

import math
from copy import deepcopy
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from pydantic import TypeAdapter, ValidationError

from pocket_music.aural_build import aural_build
from pocket_music.errors import PocketError
from pocket_music.record_bag import create_aural_record_bag, create_record_bag, load_record_bag
from pocket_music.selection_types import AuralBagTrackInput, MusicalProfile, SetBrief
from pocket_music.weave import load_set_plan, plan_set_routes
from pocket_music.whisker import rank_next_tracks


def _synth_track(
    path: Path,
    *,
    bpm: float,
    chord_freqs: tuple[float, ...],
    duration_sec: float = 18.0,
    sr: int = 24000,
    sub_amp: float = 0.45,
    air_amp: float = 0.03,
    syncopated: bool = False,
) -> Path:
    n = round(duration_sec * sr)
    t = np.arange(n, dtype=np.float64) / sr
    sig = np.zeros(n, dtype=np.float64)
    period = 60.0 / bpm

    # Kick + snare grid
    k_len = int(0.08 * sr)
    kt = np.arange(k_len, dtype=np.float64) / sr
    kick = sub_amp * np.sin(2.0 * math.pi * 62.0 * kt) * np.exp(-kt / 0.025)
    s_len = int(0.04 * sr)
    st = np.arange(s_len, dtype=np.float64) / sr
    snare = 0.25 * np.sin(2.0 * math.pi * 2200.0 * st) * np.exp(-st / 0.012)

    beat = 0
    while beat * period + 0.1 < duration_sec:
        p = round(beat * period * sr)
        if p + k_len < n:
            sig[p : p + k_len] += kick
        if syncopated:
            off_p = round((beat + 0.5) * period * sr)
            if off_p + k_len < n:
                sig[off_p : off_p + k_len] += 0.85 * kick
        if beat % 2 == 1 and p + s_len < n:
            sig[p : p + s_len] += snare
        beat += 1

    # Harmonic pad + optional air harmonic
    for f in chord_freqs:
        sig += 0.11 * np.sin(2.0 * math.pi * f * t)
    if air_amp > 0:
        sig += air_amp * np.sin(2.0 * math.pi * 4200.0 * t)

    sig = np.clip(sig, -0.95, 0.95)
    sf.write(str(path), np.column_stack([sig, sig]), sr, subtype="PCM_24")
    return path


def test_create_aural_record_bag_end_to_end_and_separation(tmp_path):
    # C maj, G maj, D maj, F# maj
    specs = [
        ("t0", 120.0, (261.63, 329.63, 392.00)),
        ("t1", 122.0, (196.00, 246.94, 293.66)),
        ("t2", 124.0, (293.66, 369.99, 440.00)),
        ("t3", 126.0, (185.00, 233.08, 277.18)),
    ]
    entries: list[AuralBagTrackInput] = []
    wav_bytes_before: dict[str, bytes] = {}
    for tid, bpm, freqs in specs:
        w = _synth_track(tmp_path / f"{tid}.wav", bpm=bpm, chord_freqs=freqs)
        a = tmp_path / f"{tid}.aural"
        aural_build(path=str(w), output_path=str(a), profile="dj_prep")
        wav_bytes_before[tid] = w.read_bytes()
        entry: AuralBagTrackInput = {
            "track_id": tid,
            "title": f"Synth {tid}",
            "artists": ["Bridge Test"],
            "local_path": str(w),
            "aural_path": str(a),
            "duration_seconds": 18.0,
        }
        if tid == "t0":
            entry["profile"] = {"provenance": "user", "notes": "Warm opener", "tags": ["deep"]}
        elif tid == "t1":
            entry["profile"] = {"provenance": "user", "bpm": 121.5, "notes": "Manual BPM override"}
        entries.append(entry)

    # Normal create_record_bag still rejects aural_path.
    with pytest.raises(PocketError):
        create_record_bag(entries, str(tmp_path / "plain_rejected"), "Plain")  # type: ignore[arg-type]

    bag_res = create_aural_record_bag(entries, str(tmp_path / "aural_bag"), "AURAL Bridge Bag")
    assert bag_res["summary"]["measured_musical_properties_added"] > 0
    bag = load_record_bag(bag_res["handle"])

    by_id = {t["track_id"]: t for t in bag["tracks"]}
    # WAV bytes untouched
    for tid, w_bytes in wav_bytes_before.items():
        assert Path(by_id[tid]["local_path"]).read_bytes() == w_bytes
        assert "aural" in by_id[tid]
        assert "measured" in by_id[tid]["aural"]

    # t0: user notes/tags preserved, acoustic fields filled with provenance='measured'
    assert by_id["t0"]["profile"]["notes"] == "Warm opener"
    assert by_id["t0"]["profile"]["tags"] == ["deep"]
    assert by_id["t0"]["profile"]["provenance"] == "measured"
    for key in (
        "bpm",
        "key",
        "sub_bass_weight",
        "spectral_centroid",
        "syncopation",
        "intro_chroma",
        "outro_chroma",
        "integrated_lufs",
        "crest_factor_db",
    ):
        assert key in by_id["t0"]["profile"]

    # t1: explicit user acoustic BPM preserved & provenance stays 'user', while separate aural record keeps measured BPM
    assert by_id["t1"]["profile"]["bpm"] == 121.5
    assert by_id["t1"]["profile"]["provenance"] == "user"
    assert abs(by_id["t1"]["aural"]["measured"]["bpm"] - 122.0) <= 1.0

    # Whisker ranks G maj (t1) ahead of F# maj (t3) from C maj (t0)
    ranked = rank_next_tracks(bag["tracks"], current_track_id="t0", limit=3)
    assert ranked[0]["track_id"] == "t1"
    assert "harmonic_relation" in ranked[0]["evidence"]

    # Weave plans route honoring opener, closer, and climb arc
    plan = plan_set_routes(
        bag_res["handle"],
        {
            "track_count": 4,
            "opener_track_id": "t0",
            "closer_track_id": "t3",
            "tempo_arc": "climb",
        },
        str(tmp_path / "plan"),
        seed=5,
        route_count=1,
    )
    route = plan["routes"][0]
    assert route["track_ids"][0] == "t0" and route["track_ids"][-1] == "t3"


def test_create_aural_record_bag_refuses_sha_mismatch(tmp_path):
    w1 = _synth_track(tmp_path / "w1.wav", bpm=120.0, chord_freqs=(261.63, 329.63, 392.00))
    w2 = _synth_track(tmp_path / "w2.wav", bpm=124.0, chord_freqs=(196.00, 246.94, 293.66))
    a1 = tmp_path / "w1.aural"
    aural_build(path=str(w1), output_path=str(a1), profile="dj_prep")

    out_dir = tmp_path / "mismatch_bag"
    with pytest.raises(PocketError, match=r"(?i)(sha256|match|aural|source)"):
        create_aural_record_bag(
            [
                {
                    "track_id": "bad",
                    "title": "Mismatch",
                    "artists": ["X"],
                    "local_path": str(w2),
                    "aural_path": str(a1),
                }
            ],
            str(out_dir),
            "Bad Bag",
        )
    assert not out_dir.exists()


def test_whisker_harmonic_character_modes():
    def _tr(tid: str, key: str) -> dict:
        return {
            "track_id": tid,
            "title": tid,
            "artists": ["X"],
            "profile": {"provenance": "measured", "bpm": 124.0, "key": key, "energy": 0.6},
        }

    cur = _tr("cur", "C maj")
    cands = [
        _tr("lock", "C maj"),
        _tr("modal", "D maj"),       # whole_step_modal
        _tr("tritone", "F# maj"),    # tritone_monk_tension
        _tr("semi", "C# maj"),       # semitone_clash
    ]
    cons = rank_next_tracks([cur, *cands], current_track_id="cur", intent={"harmonic_character": "consonant"}, limit=4)
    assert [o["track_id"] for o in cons] == ["lock", "modal", "tritone", "semi"]
    assert "carve mids" in cons[-1]["proposed_transition"]["treatment"]

    modal = rank_next_tracks([cur, *cands], current_track_id="cur", intent={"harmonic_character": "modal_jazz"}, limit=4)
    assert modal[0]["track_id"] == "modal"
    assert modal[-1]["track_id"] == "semi"

    monk = rank_next_tracks([cur, *cands], current_track_id="cur", intent={"harmonic_character": "monk_tension"}, limit=4)
    assert monk[0]["track_id"] == "tritone"
    assert monk[-1]["track_id"] == "semi"


def test_whisker_sub_bass_centroid_syncopation_and_outro_intro_chroma():
    p_bbmin = [0.0] * 12
    for pc, w in ((10, 0.28), (5, 0.22), (3, 0.20), (8, 0.16), (1, 0.14)):
        p_bbmin[pc] = w
    p_ebmin = [0.0] * 12
    for pc, w in ((3, 0.30), (10, 0.24), (8, 0.20), (1, 0.14), (5, 0.12)):
        p_ebmin[pc] = w
    p_gdor = [0.0] * 12
    for pc, w in ((7, 0.28), (9, 0.24), (5, 0.20), (0, 0.16), (2, 0.12)):
        p_gdor[pc] = w

    cur = {
        "track_id": "cur",
        "title": "Cur",
        "artists": ["X"],
        "profile": {
            "provenance": "measured",
            "bpm": 124.0,
            "energy": 0.6,
            "sub_bass_weight": 0.75,
            "spectral_centroid": 950.0,
            "syncopation": 0.20,
            "outro_chroma": p_bbmin,
        },
    }
    smooth = {
        "track_id": "smooth",
        "title": "Smooth",
        "artists": ["X"],
        "profile": {
            "provenance": "measured",
            "bpm": 124.0,
            "energy": 0.6,
            "sub_bass_weight": 0.70,
            "spectral_centroid": 1020.0,
            "syncopation": 0.22,
            "intro_chroma": p_ebmin,
        },
    }
    desert_clash = {
        "track_id": "desert_clash",
        "title": "Desert Clash",
        "artists": ["X"],
        "profile": {
            "provenance": "measured",
            "bpm": 124.0,
            "energy": 0.6,
            "sub_bass_weight": 0.05,
            "spectral_centroid": 5500.0,
            "syncopation": 0.90,
            "intro_chroma": p_gdor,
        },
    }
    ranked = rank_next_tracks([cur, desert_clash, smooth], current_track_id="cur", limit=2)
    assert ranked[0]["track_id"] == "smooth"
    assert ranked[0]["score"] > ranked[1]["score"]
    assert any("sub-desert risk" in u for u in ranked[1]["unknowns"])
    assert any("acoustic clash" in u for u in ranked[1]["unknowns"])
    assert "carve mids" in ranked[1]["proposed_transition"]["treatment"]


def test_whisker_backward_compat_and_unparseable_key():
    cur = {
        "track_id": "a",
        "title": "A",
        "artists": ["X"],
        "profile": {"provenance": "user", "bpm": 120.0, "energy": 0.5, "key": "6A"},
    }
    cand = {
        "track_id": "b",
        "title": "B",
        "artists": ["X"],
        "profile": {"provenance": "user", "bpm": 120.0, "energy": 0.5, "key": "7A"},
    }
    out = rank_next_tracks([cur, cand], current_track_id="a", limit=1)[0]
    assert "harmony" not in out["evidence"]["components"]
    assert any("beat-one alignment" in u for u in out["unknowns"])


def test_weave_opener_closer_chapter_waypoints_and_baseline(tmp_path):
    tracks = [
        {
            "track_id": f"t{i}",
            "title": f"Track {i}",
            "artists": ["X"],
            "duration_seconds": 240,
            "profile": {"provenance": "measured", "bpm": 120.0 + i, "energy": 0.35 + 0.05 * i},
        }
        for i in range(6)
    ]
    bag = create_record_bag(tracks, str(tmp_path / "bag"), "Waypoints")["handle"]
    brief: SetBrief = {
        "track_count": 5,
        "opener_track_id": "t0",
        "closer_track_id": "t5",
        "chapter_waypoints": [
            {"track_id": "t3", "position": 3, "label": "Midpoint Peak"},
            {"track_id": "t1", "route_progress": 0.25, "label": "Warm Rise"},
        ],
        "anchor_track_ids": ["t1", "t3"],
        "intent": {"creativity": 0.6},
    }
    p1 = plan_set_routes(bag, brief, str(tmp_path / "p1"), seed=1, route_count=3)
    p2 = plan_set_routes(bag, brief, str(tmp_path / "p2"), seed=99, route_count=3)
    assert p1["routes"][0]["origin"] == "annotation_baseline"
    assert p1["routes"][0]["track_ids"] == p2["routes"][0]["track_ids"]
    for route in p1["routes"]:
        ids = route["track_ids"]
        assert ids[0] == "t0"
        assert ids[1] == "t1"
        assert ids[2] == "t3"
        assert ids[-1] == "t5"
    pts = {pt["track_id"]: pt for pt in p1["routes"][0]["position_targets"]}
    assert pts["t3"]["chapter_label"] == "Midpoint Peak"
    assert pts["t1"]["chapter_label"] == "Warm Rise"

    # Reject colliding pins or anchor order violation without publishing output
    for idx, bad_brief in enumerate(
        [
            {"track_count": 4, "opener_track_id": "t0", "chapter_waypoints": [{"track_id": "t1", "position": 1}]},
            {"track_count": 4, "chapter_waypoints": [{"track_id": "t1", "position": 5}]},
            {
                "track_count": 4,
                "opener_track_id": "t3",
                "closer_track_id": "t1",
                "anchor_track_ids": ["t1", "t3"],
            },
        ]
    ):
        bad_dir = tmp_path / f"bad_pin_{idx}"
        with pytest.raises(PocketError):
            plan_set_routes(bag, bad_brief, str(bad_dir))
        assert not bad_dir.exists()


def test_weave_tempo_arc_climb_descent_arch_and_conflicts(tmp_path):
    tracks = [
        {
            "track_id": f"t{i}",
            "title": f"T{i}",
            "artists": ["X"],
            "duration_seconds": 240,
            "profile": {"provenance": "measured", "bpm": 115.0 + i * 5.0, "energy": 0.5},
        }
        for i in range(6)
    ]
    bpm_by_id = {t["track_id"]: t["profile"]["bpm"] for t in tracks}
    bag = create_record_bag(tracks, str(tmp_path / "bag"), "Arcs")["handle"]

    climb = plan_set_routes(
        bag,
        {"track_count": 4, "tempo_arc": "climb"},
        str(tmp_path / "climb"),
        seed=4,
        route_count=1,
    )
    c_bpms = [bpm_by_id[k] for k in climb["routes"][0]["track_ids"]]
    assert all(c_bpms[i] <= c_bpms[i + 1] + 1e-6 for i in range(len(c_bpms) - 1))
    assert c_bpms[-1] > c_bpms[0]

    descent = plan_set_routes(
        bag,
        {"track_count": 4, "tempo_arc": "monotonic_descent"},
        str(tmp_path / "descent"),
        seed=4,
        route_count=1,
    )
    d_bpms = [bpm_by_id[k] for k in descent["routes"][0]["track_ids"]]
    assert all(d_bpms[i] >= d_bpms[i + 1] - 1e-6 for i in range(len(d_bpms) - 1))
    assert d_bpms[-1] < d_bpms[0]

    arch = plan_set_routes(
        bag,
        {"track_count": 5, "opener_track_id": "t0", "closer_track_id": "t1", "tempo_arc": "arch"},
        str(tmp_path / "arch"),
        seed=4,
        route_count=1,
    )
    a_bpms = [bpm_by_id[k] for k in arch["routes"][0]["track_ids"]]
    peak_idx = max(range(len(a_bpms)), key=a_bpms.__getitem__)
    assert all(a_bpms[i] <= a_bpms[i + 1] + 1e-6 for i in range(peak_idx))
    assert all(a_bpms[i] >= a_bpms[i + 1] - 1e-6 for i in range(peak_idx, len(a_bpms) - 1))

    # Conflicts fail before publishing
    with pytest.raises(PocketError):
        plan_set_routes(
            bag,
            {"track_count": 4, "opener_track_id": "t5", "closer_track_id": "t0", "tempo_arc": "climb"},
            str(tmp_path / "bad_climb"),
        )
    assert not (tmp_path / "bad_climb").exists()

    with pytest.raises(PocketError):
        plan_set_routes(
            bag,
            {"track_count": 4, "opener_track_id": "t0", "closer_track_id": "t5", "tempo_arc": "monotonic_descent"},
            str(tmp_path / "bad_desc"),
        )
    assert not (tmp_path / "bad_desc").exists()

    with pytest.raises(PocketError):
        plan_set_routes(
            bag,
            {
                "track_count": 4,
                "opener_track_id": "t5",
                "chapter_waypoints": [{"track_id": "t0", "position": 2}],
                "closer_track_id": "t4",
                "tempo_arc": "arch",
            },
            str(tmp_path / "bad_arch"),
        )
    assert not (tmp_path / "bad_arch").exists()


def test_weave_numeric_parity_and_extra_forbid(tmp_path):
    tracks = [
        {"track_id": f"t{i}", "title": f"T{i}", "artists": ["X"], "duration_seconds": 180}
        for i in range(3)
    ]
    bag = create_record_bag(tracks, str(tmp_path / "bag"), "Parity")["handle"]
    b_int: SetBrief = {
        "track_count": 3,
        "chapter_waypoints": [{"track_id": "t1", "route_progress": 0}],
        "intent": {"target_bpm": 120},
    }
    b_flt: SetBrief = {
        "track_count": 3,
        "chapter_waypoints": [{"track_id": "t1", "route_progress": 0.0}],
        "intent": {"target_bpm": 120.0},
    }
    TypeAdapter(SetBrief).validate_python(b_flt)
    TypeAdapter(MusicalProfile).validate_python({"provenance": "measured", "sub_bass_weight": 0.5})
    TypeAdapter(AuralBagTrackInput).validate_python(
        {"track_id": "x", "title": "X", "artists": ["Y"], "aural_path": "/tmp/x.aural"}
    )

    p1 = plan_set_routes(bag, deepcopy(b_int), str(tmp_path / "p_int"), seed=2, route_count=1)
    p2 = plan_set_routes(bag, deepcopy(b_flt), str(tmp_path / "p_flt"), seed=2, route_count=1)
    assert p1["routes"] == p2["routes"]
    loaded = load_set_plan(p1["handle"])
    assert type(loaded["brief"]["intent"]["target_bpm"]) is float
    assert type(loaded["brief"]["chapter_waypoints"][0]["route_progress"]) is float

    with pytest.raises(ValidationError):
        TypeAdapter(SetBrief).validate_python({"track_count": 3, "opner_track_id": "t0"})
    with pytest.raises(ValidationError):
        TypeAdapter(MusicalProfile).validate_python({"provenance": "user", "unknown_metric": 1.0})


def test_weave_closer_with_label_only_chapter_waypoint(tmp_path):
    tracks = [
        {
            "track_id": f"t{i}",
            "title": f"Track {i}",
            "artists": ["X"],
            "duration_seconds": 210,
            "profile": {"provenance": "measured", "bpm": 122.0 + i, "energy": 0.4 + 0.1 * i},
        }
        for i in range(4)
    ]
    bag = create_record_bag(tracks, str(tmp_path / "bag"), "Closer Waypoint")["handle"]
    plan = plan_set_routes(
        bag,
        {
            "track_count": 4,
            "opener_track_id": "t0",
            "closer_track_id": "t3",
            "chapter_waypoints": [
                {"track_id": "t0", "label": "Warm Open"},
                {"track_id": "t3", "label": "Finale"},
            ],
            "anchor_track_ids": ["t1"],
        },
        str(tmp_path / "plan"),
        seed=3,
        route_count=1,
    )
    route = plan["routes"][0]
    assert route["track_ids"][0] == "t0"
    assert route["track_ids"][-1] == "t3"
    assert route["position_targets"][0]["track_id"] == "t0"
    assert route["position_targets"][0]["chapter_label"] == "Warm Open"
    assert route["position_targets"][-1]["track_id"] == "t3"
    assert route["position_targets"][-1]["chapter_label"] == "Finale"

