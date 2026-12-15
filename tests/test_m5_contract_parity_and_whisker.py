# SPDX-License-Identifier: AGPL-3.0-only
"""M5 unit tests: Python/CLI/MCP contract parity, aural_harmony re-export, IMP-29 whisker clustering, and contract export."""

from __future__ import annotations

import asyncio
import copy
import importlib
import importlib.util
import json
import math
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from pocket_music.capabilities import PUBLIC_CAPABILITIES, capabilities_list
from pocket_music.errors import PocketError
from pocket_music.whisker import cluster_groove_chapters, rank_next_tracks

REPO_ROOT = Path(__file__).resolve().parents[1]

M2_TO_M5_NEW_PROVIDERS = {
    "create_aural_record_bag",
    "cluster_groove_chapters",
    "discover_external_tools",
    "aural_cue_candidates",
    "compute_beat_locked_warps",
    "compute_zero_phase_grid_lock",
    "aural_groove_feel",
    "analyze_groove_feel_and_brightness",
    "check_tempo_fold_sanity",
    "detect_tempo_fold_autocorr",
    "score_bar1_beat1_parity",
    "verify_kick_step0_lock",
    "aural_layer_audit",
    "inspect_dsp_capabilities",
    "discover_dsp_adapters",
    "list_dsp_profiles",
    "resample_audio",
    "warp_audio",
    "quantized_pre_roll_beats",
    "build_preroll_warp_markers",
    "warp_slice_with_quantized_preroll",
    "build_continuous_tempo_curve",
    "solve_all_overlap_phases",
    "verify_bar1_beat1_parity",
    "prepare_pitch_locked_slot_media",
}


def _synth_groove_wav(
    path: Path,
    *,
    bpm: float = 124.0,
    duration_sec: float = 12.0,
    sr: int = 24000,
    triplet_hats: bool = False,
) -> Path:
    n = round(duration_sec * sr)
    sig = np.zeros(n, dtype=np.float64)

    k_len = round(0.08 * sr)
    kt = np.arange(k_len, dtype=np.float64) / sr
    kick = 0.72 * np.sin(2.0 * math.pi * 62.0 * kt) * np.exp(-kt / 0.025)

    s_len = round(0.05 * sr)
    st = np.arange(s_len, dtype=np.float64) / sr
    snare = 0.40 * np.sin(2.0 * math.pi * 1900.0 * st) * np.exp(-st / 0.014)

    h_len = round(0.025 * sr)
    ht = np.arange(h_len, dtype=np.float64) / sr
    hat = 0.28 * np.sin(2.0 * math.pi * 5200.0 * ht) * np.exp(-ht / 0.006)

    period = 60.0 / bpm
    beat = 0
    while beat * period + 0.1 < duration_sec:
        pos = round(beat * period * sr)
        if pos + k_len < n:
            sig[pos : pos + k_len] += kick
        if beat % 4 in (1, 3) and pos + s_len < n:
            sig[pos : pos + s_len] += snare
        sub_fracs = (1.0 / 3.0, 2.0 / 3.0) if triplet_hats else (0.25, 0.50, 0.75)
        for frac in sub_fracs:
            hp = round((beat + frac) * period * sr)
            if 0 <= hp and hp + h_len < n:
                sig[hp : hp + h_len] += hat
        beat += 1

    stereo = np.column_stack([sig, sig])
    sf.write(str(path), np.clip(stereo, -0.95, 0.95), sr, subtype="PCM_24")
    return path


def _run_cli(tmp_path: Path, command: str, spec: dict, *, tag: str = "cli") -> subprocess.CompletedProcess:
    spec_path = tmp_path / f"{tag}_spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-m", "pocket_music.cli", command, "--spec", str(spec_path)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )


def _all_capability_rows() -> dict[str, dict]:
    found: dict[str, dict] = {}
    cursor = None
    while True:
        page = capabilities_list(limit=50, cursor=cursor)
        for row in page["capabilities"]:
            key = row.get("public_tool") or row["proposed_tool"]
            found[key] = row
        cursor = page["next_cursor"]
        if cursor is None:
            return found


def test_aural_harmony_reexports_aural_layer_audit_without_circular_import():
    from pocket_music.aural_handoff import aural_layer_audit as canonical
    from pocket_music.aural_harmony import aural_layer_audit as reexported

    assert reexported is canonical
    # Verify reverse import order in a fresh Python process does not trigger circular ImportError.
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import pocket_music.aural_handoff as h; "
                "from pocket_music.aural_harmony import aural_layer_audit; "
                "assert aural_layer_audit is h.aural_layer_audit"
            ),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_m2_to_m5_providers_registered_in_capabilities_and_package_exports():
    import pocket_music

    reg_names = {row[0] for row in PUBLIC_CAPABILITIES}
    assert M2_TO_M5_NEW_PROVIDERS <= reg_names

    rows = _all_capability_rows()
    for name in M2_TO_M5_NEW_PROVIDERS:
        row = rows[name]
        assert row["status"] == "available", f"{name} unexpected status: {row['status']}"
        assert row["required_profile"], f"{name} missing required_profile"
        assert row["prerequisites"], f"{name} missing prerequisites"
        assert row["output_schema"], f"{name} missing output_schema"
        exported = getattr(pocket_music, name, None)
        assert callable(exported), f"{name} missing from pocket_music.__init__"

    # M3.1 stem capabilities preserve status == "available" and document preflight/polish.
    assert rows["stem_model_inspect"]["status"] == "available"
    assert "preflight" in " ".join(rows["stem_model_inspect"]["prerequisites"]).lower()
    assert rows["stem_separate_sam"]["status"] == "available"
    assert "trim_and_polish" in " ".join(rows["stem_separate_sam"]["prerequisites"])

    # Mutating vs read-only side_effects check.
    for mutating in (
        "create_aural_record_bag",
        "resample_audio",
        "warp_audio",
        "warp_slice_with_quantized_preroll",
        "prepare_pitch_locked_slot_media",
    ):
        assert "new_local_artifacts" in rows[mutating]["side_effects"]
    for ro in (
        "cluster_groove_chapters",
        "discover_external_tools",
        "aural_groove_feel",
        "check_tempo_fold_sanity",
        "score_bar1_beat1_parity",
        "inspect_dsp_capabilities",
    ):
        assert rows[ro]["side_effects"] == []


def test_cli_and_python_parity_for_new_m2_to_m5_providers(tmp_path):
    from pocket_music.acquisition import discover_external_tools
    from pocket_music.aural_drum_grid import (
        aural_groove_feel,
        check_tempo_fold_sanity,
        score_bar1_beat1_parity,
    )
    from pocket_music.dsp_adapters import inspect_dsp_capabilities, list_dsp_profiles
    from pocket_music.set_build_als import build_continuous_tempo_curve

    wav = _synth_groove_wav(tmp_path / "g124.wav", bpm=124.0, duration_sec=10.0)

    cases = [
        ("discover-external-tools", {}, discover_external_tools(), "tools"),
        ("inspect-dsp-capabilities", {}, inspect_dsp_capabilities(), "dsp_caps"),
        ("list-dsp-profiles", {}, list_dsp_profiles(), "dsp_prof"),
        (
            "aural-groove-feel",
            {"audio_path": str(wav), "native_bpm": 124.0},
            aural_groove_feel(audio_path=str(wav), native_bpm=124.0),
            "feel",
        ),
        (
            "check-tempo-fold-sanity",
            {"audio_path": str(wav), "candidate_bpm": 124.0},
            check_tempo_fold_sanity(audio_path=str(wav), candidate_bpm=124.0),
            "fold",
        ),
        (
            "score-bar1-beat1-parity",
            {"source": str(wav), "native_bpm": 124.0},
            score_bar1_beat1_parity(str(wav), native_bpm=124.0),
            "bar1",
        ),
        (
            "build-continuous-tempo-curve",
            {
                "slots": [
                    {"duration_beats": 32.0, "overlap_in": 0.0, "play_bpm": 122.0},
                    {"duration_beats": 32.0, "overlap_in": 8.0, "play_bpm": 126.0},
                ]
            },
            build_continuous_tempo_curve(
                [
                    {"duration_beats": 32.0, "overlap_in": 0.0, "play_bpm": 122.0},
                    {"duration_beats": 32.0, "overlap_in": 8.0, "play_bpm": 126.0},
                ]
            ),
            "curve",
        ),
    ]
    for cmd, spec, expected, tag in cases:
        proc = _run_cli(tmp_path, cmd, spec, tag=tag)
        assert proc.returncode == 0, f"{cmd} failed: {proc.stderr}"
        assert json.loads(proc.stdout) == expected

    tracks = [
        {
            "track_id": "t1",
            "title": "Straight",
            "profile": {"provenance": "measured", "triplet_ratio": 0.15, "four_on_floor_score": 0.72, "brightness_db": -3.0},
        },
        {
            "track_id": "t2",
            "title": "Triplet",
            "profile": {"provenance": "measured", "triplet_ratio": 0.80, "four_on_floor_score": 0.10, "brightness_db": 2.0},
        },
        {
            "track_id": "t3",
            "title": "Straight 2",
            "profile": {"provenance": "measured", "triplet_ratio": 0.20, "four_on_floor_score": 0.65, "brightness_db": -1.0},
        },
    ]
    proc_ch = _run_cli(tmp_path, "cluster-groove-chapters", {"tracks": tracks}, tag="chapters")
    assert proc_ch.returncode == 0, proc_ch.stderr
    assert json.loads(proc_ch.stdout) == cluster_groove_chapters(tracks)


@pytest.mark.skipif(importlib.util.find_spec("mcp") is None, reason="Optional agent extra is not installed")
def test_mcp_parity_strict_schemas_and_annotations_for_new_providers(tmp_path):
    from pocket_music.aural_drum_grid import (
        aural_groove_feel,
        check_tempo_fold_sanity,
        score_bar1_beat1_parity,
    )
    from pocket_music.dsp_adapters import inspect_dsp_capabilities
    from pocket_music.mcp_server import build_server
    from pocket_music.record_bag import create_aural_record_bag

    wav = _synth_groove_wav(tmp_path / "mcp124.wav", bpm=124.0, duration_sec=8.0)

    async def verify():
        server = build_server(error_format="v3")
        listed = await server.list_tools()
        tools = {t.name: t for t in listed}
        assert len(tools) == 59 + len(PUBLIC_CAPABILITIES) + 1
        assert M2_TO_M5_NEW_PROVIDERS <= set(tools)

        for name in M2_TO_M5_NEW_PROVIDERS:
            assert tools[name].inputSchema.get("additionalProperties") is False, f"{name} not strict"

        for mutating in (
            "create_aural_record_bag",
            "resample_audio",
            "warp_audio",
            "warp_slice_with_quantized_preroll",
            "prepare_pitch_locked_slot_media",
        ):
            assert tools[mutating].annotations.readOnlyHint is False
            assert tools[mutating].annotations.idempotentHint is False

        for ro in ("aural_groove_feel", "check_tempo_fold_sanity", "score_bar1_beat1_parity", "cluster_groove_chapters"):
            assert tools[ro].annotations.readOnlyHint is True
            assert tools[ro].annotations.idempotentHint is True

        async def call_json(name: str, args: dict):
            res = await server.call_tool(name, args)
            return json.loads(res[0].text)

        assert await call_json("aural_groove_feel", {"audio_path": str(wav), "native_bpm": 124.0}) == aural_groove_feel(
            audio_path=str(wav), native_bpm=124.0
        )
        assert await call_json(
            "check_tempo_fold_sanity", {"audio_path": str(wav), "candidate_bpm": 124.0}
        ) == check_tempo_fold_sanity(audio_path=str(wav), candidate_bpm=124.0)
        assert await call_json(
            "score_bar1_beat1_parity", {"source": str(wav), "native_bpm": 124.0}
        ) == score_bar1_beat1_parity(str(wav), native_bpm=124.0)
        assert await call_json("inspect_dsp_capabilities", {}) == inspect_dsp_capabilities()

        bag_mcp = await call_json(
            "create_aural_record_bag",
            {
                "tracks": [{"track_id": "t1", "title": "T1", "artists": ["Synth"], "local_path": str(wav)}],
                "output_dir": str(tmp_path / "bag_mcp"),
                "title": "MCP Bag",
            },
        )
        bag_py = create_aural_record_bag(
            [{"track_id": "t1", "title": "T1", "artists": ["Synth"], "local_path": str(wav)}],
            str(tmp_path / "bag_py"),
            "MCP Bag",
        )
        assert bag_mcp["summary"] == bag_py["summary"]
        assert bag_mcp["handle"]["schema"] == "pocket.record-bag-handle/v1"

    asyncio.run(verify())


@pytest.mark.skipif(importlib.util.find_spec("mcp") is None, reason="Optional agent extra is not installed")
def test_export_contracts_runs_cleanly_with_all_m5_registrations(tmp_path):
    sys.path.insert(0, str(REPO_ROOT / "examples"))
    try:
        import export_contracts
    finally:
        sys.path.pop(0)

    out_dir = tmp_path / "contracts"
    receipt = export_contracts.export_contracts(out_dir)
    assert receipt["registered_providers"] == len(PUBLIC_CAPABILITIES)
    assert receipt["mcp_tools"] == 59 + len(PUBLIC_CAPABILITIES) + 1
    installed = json.loads((out_dir / "installed-contracts.json").read_text(encoding="utf-8"))
    exported_names = {entry["name"] for entry in installed["registered_providers"]}
    assert M2_TO_M5_NEW_PROVIDERS <= exported_names


def test_imp29_whisker_rank_next_tracks_scores_feel_and_brightness():
    cur = {
        "track_id": "cur",
        "title": "Current Straight Dark",
        "artists": ["Synth"],
        "profile": {
            "provenance": "measured",
            "bpm": 124.0,
            "energy": 0.60,
            "four_on_floor_score": 0.78,
            "triplet_ratio": 0.14,
            "brightness_db": -4.0,
        },
    }
    coherent = {
        "track_id": "coherent",
        "title": "Coherent Straight",
        "artists": ["Synth"],
        "profile": {
            "provenance": "measured",
            "bpm": 124.0,
            "energy": 0.60,
            "four_on_floor_score": 0.75,
            "triplet_ratio": 0.18,
            "brightness_db": -3.2,
        },
    }
    pingpong = {
        "track_id": "pingpong",
        "title": "Bright Triplet Clash",
        "artists": ["Synth"],
        "profile": {
            "provenance": "measured",
            "bpm": 124.0,
            "energy": 0.60,
            "four_on_floor_score": 0.04,
            "triplet_ratio": 0.82,
            "brightness_db": 11.5,
        },
    }
    ranked = rank_next_tracks([cur, pingpong, coherent], current_track_id="cur", limit=2)
    assert ranked[0]["track_id"] == "coherent"
    assert "subdivision_feel" in ranked[0]["evidence"]["components"]
    assert "four_on_floor" in ranked[0]["evidence"]["components"]
    assert "brightness" in ranked[0]["evidence"]["components"]
    pp = next(r for r in ranked if r["track_id"] == "pingpong")
    assert "subdivision_pivot" in pp["proposed_transition"]["treatment"]
    assert any("subdivision_pivot" in u for u in pp["unknowns"])


def test_imp29_cluster_groove_chapters_flags_excessive_pingpong_and_preserves_baseline():
    ping_pong_tracks = [
        {
            "track_id": "s1",
            "title": "Straight 1",
            "profile": {"provenance": "measured", "bpm": 126.0, "four_on_floor_score": 0.80, "triplet_ratio": 0.12, "brightness_db": 2.0},
        },
        {
            "track_id": "t1",
            "title": "Triplet 1",
            "profile": {"provenance": "measured", "bpm": 126.0, "four_on_floor_score": 0.08, "triplet_ratio": 0.78, "brightness_db": 4.0},
        },
        {
            "track_id": "s2",
            "title": "Straight 2",
            "profile": {"provenance": "measured", "bpm": 126.0, "four_on_floor_score": 0.74, "triplet_ratio": 0.18, "brightness_db": -5.0},
        },
        {
            "track_id": "t2",
            "title": "Triplet 2",
            "profile": {"provenance": "measured", "bpm": 126.0, "four_on_floor_score": 0.10, "triplet_ratio": 0.84, "brightness_db": -2.0},
        },
    ]
    before = copy.deepcopy(ping_pong_tracks)
    res = cluster_groove_chapters(ping_pong_tracks)
    assert ping_pong_tracks == before
    assert res["schema"] == "pocket.whisker-groove-chapters/v1"
    assert res["status"] == "proposal_only_not_auditioned"
    assert res["automatic_edit_authorized"] is False

    # Baseline had 3/3 (100%) subdivision_pivot switches -> advisory triggered.
    assert res["baseline"]["track_ids"] == ["s1", "t1", "s2", "t2"]
    assert res["baseline"]["subdivision_pivot_count"] == 3
    assert res["baseline"]["subdivision_pivot_fraction"] == 1.0
    assert len(res["baseline"]["advisory_warnings"]) == 1
    warn = res["baseline"]["advisory_warnings"][0]
    assert warn["code"] == "IMP-29_excessive_subdivision_pivot"
    assert warn["blocking"] is False

    # Clustered order groups straight four_on_floor before triplet_shuffle, each sorted by brightness_db.
    assert res["clustered"]["track_ids"] == ["s2", "s1", "t2", "t1"]
    assert res["clustered"]["subdivision_pivot_count"] == 1
    assert len(res["clustered"]["chapters"]) == 2
    assert res["clustered"]["chapters"][0]["feel_class"] == "four_on_floor"
    assert res["clustered"]["chapters"][1]["feel_class"] == "triplet_shuffle"

    # Coherent sequence (<= 25% pivots) emits zero advisory warnings.
    coherent = [
        {"track_id": "a", "profile": {"provenance": "measured", "triplet_ratio": 0.15}},
        {"track_id": "b", "profile": {"provenance": "measured", "triplet_ratio": 0.20}},
        {"track_id": "c", "profile": {"provenance": "measured", "triplet_ratio": 0.22}},
        {"track_id": "d", "profile": {"provenance": "measured", "triplet_ratio": 0.25}},
        {"track_id": "e", "profile": {"provenance": "measured", "triplet_ratio": 0.72}},
    ]
    clean = cluster_groove_chapters(coherent)
    assert clean["baseline"]["subdivision_pivot_fraction"] == 0.25
    assert clean["baseline"]["advisory_warnings"] == []

    # Invalid inputs fail cleanly with PocketError.
    with pytest.raises(PocketError):
        cluster_groove_chapters([])
    with pytest.raises(PocketError):
        cluster_groove_chapters(coherent, max_pivot_fraction=0.0)
