# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for phase-histogram BPM, kick/clap grid lock, and drift-tracked warp markers."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf

from pocket_music import (
    capabilities_list,
    compute_drift_tracked_warps,
    estimate_phase_histogram_bpm,
    lock_kick_and_clap_grid,
)


def _synth_perc_track(
    path: Path,
    bpm: float,
    n_beats: int = 160,
    sr: int = 48000,
    drift_bpm_end: float | None = None,
    lead_silence_s: float = 0.0,
) -> None:
    rng = np.random.default_rng(7)
    k_len = int(0.07 * sr)
    kt = np.arange(k_len) / float(sr)
    kick = 0.5 * np.sin(2.0 * np.pi * (55.0 + 140.0 * np.exp(-kt * 45.0)) * kt) * np.exp(-kt * 30.0)

    c_len = int(0.04 * sr)
    ct = np.arange(c_len) / float(sr)
    clap = 0.22 * rng.standard_normal(c_len) * np.exp(-ct * 60.0) * np.sin(2.0 * np.pi * 1900.0 * ct)

    beat_times = [lead_silence_s]
    for b in range(n_beats):
        frac = b / max(1, n_beats - 1)
        cur_bpm = bpm if drift_bpm_end is None else (bpm + (drift_bpm_end - bpm) * frac)
        beat_times.append(beat_times[-1] + 60.0 / cur_bpm)

    total_s = beat_times[-1] + 1.0
    y = np.zeros(round(total_s * sr), dtype=np.float64)
    for b, bt in enumerate(beat_times[:-1]):
        idx = round(bt * sr)
        if idx + k_len < len(y):
            y[idx : idx + k_len] += kick
        if b % 2 == 1 and idx + c_len < len(y):
            y[idx : idx + c_len] += clap

    sf.write(str(path), np.stack([y, y], axis=1).astype(np.float32), sr, subtype="FLOAT")


def test_phase_histogram_bpm_locks_174_dnb_without_halftime_fold(tmp_path: Path) -> None:
    wav = tmp_path / "dnb_174.wav"
    _synth_perc_track(wav, bpm=174.0, n_beats=180)
    res = estimate_phase_histogram_bpm(str(wav), bpm_min=160.0, bpm_max=185.0)
    assert res["schema"] == "pocket.phase-hist-bpm/v1"
    assert abs(res["bpm"] - 174.0) <= 0.015
    assert res["sharpness"] > 5.0


def test_lock_kick_and_clap_grid_aligns_beat1(tmp_path: Path) -> None:
    wav = tmp_path / "techno_138.wav"
    _synth_perc_track(wav, bpm=138.0, n_beats=144, lead_silence_s=0.12)
    res = lock_kick_and_clap_grid(str(wav), native_bpm=138.0, start_sec=8.0, duration_beats=96.0)
    assert res["schema"] == "pocket.kick-clap-grid-lock/v1"
    assert len(res["warp_markers"]) == 2
    assert res["automatic_edit_authorized"] is False
    # Check snapped start is aligned to an even beat (kick + beat-1, not beat-2 clap)
    spb = 60.0 / 138.0
    rel_beats = (res["source_start_sec"] - 0.12) / spb
    assert abs(rel_beats - round(rel_beats)) < 0.08
    assert round(rel_beats) % 2 == 0


def test_compute_drift_tracked_warps_tracks_analog_tempo_drift(tmp_path: Path) -> None:
    wav = tmp_path / "vinyl_drift.wav"
    _synth_perc_track(wav, bpm=132.0, n_beats=256, drift_bpm_end=132.6)
    res = compute_drift_tracked_warps(str(wav), nominal_bpm=132.0, start_sec=0.0, duration_beats=224.0, segment_bars=8)
    assert res["schema"] == "pocket.drift-tracked-warps/v1"
    assert len(res["warp_markers"]) >= 6
    # Since tempo accelerates (132.0 -> 132.6), beats arrive earlier -> negative cumulative drift
    assert res["total_cumulative_drift_ms"] < -15.0


def test_capabilities_registered() -> None:
    caps = {c["public_tool"]: c for c in capabilities_list(domain="audio", limit=50)["capabilities"]}
    for name in ("estimate_phase_histogram_bpm", "lock_kick_and_clap_grid", "compute_drift_tracked_warps"):
        assert name in caps
        assert caps[name]["required_profile"] == "portable-aural-sqlite/v1"
        assert caps[name]["prerequisites"]


def test_input_validation_and_transport_parity(tmp_path: Path) -> None:
    import asyncio
    import json
    import subprocess
    import sys

    import pytest

    from pocket_music.error_contracts import CODES, error_envelope
    from pocket_music.errors import PocketError
    from pocket_music.mcp_server import build_server

    wav = tmp_path / "valid.wav"
    _synth_perc_track(wav, bpm=132.0, n_beats=64)

    bad_calls = [
        (lambda: estimate_phase_histogram_bpm(str(wav), bpm_min=150.0, bpm_max=140.0), "invalid_arguments"),
        (lambda: estimate_phase_histogram_bpm(str(wav), bpm_min=True, bpm_max=140.0), "invalid_arguments"),  # type: ignore[arg-type]
        (lambda: estimate_phase_histogram_bpm(str(wav), start_sec=999.0), "invalid_arguments"),
        (lambda: estimate_phase_histogram_bpm(str(tmp_path / "missing.wav")), "io_error"),
        (lambda: lock_kick_and_clap_grid(str(wav), native_bpm=0.0), "invalid_arguments"),
        (lambda: lock_kick_and_clap_grid(str(wav), native_bpm=True), "invalid_arguments"),  # type: ignore[arg-type]
        (lambda: lock_kick_and_clap_grid(str(wav), native_bpm=132.0, start_sec=999.0), "invalid_arguments"),
        (lambda: compute_drift_tracked_warps(str(wav), nominal_bpm=-10.0), "invalid_arguments"),
        (lambda: compute_drift_tracked_warps(str(wav), nominal_bpm=132.0, segment_bars=2), "invalid_arguments"),
        (lambda: compute_drift_tracked_warps(str(wav), nominal_bpm=132.0, segment_bars=True), "invalid_arguments"),  # type: ignore[arg-type]
        (lambda: compute_drift_tracked_warps(str(wav), nominal_bpm=132.0, start_sec=999.0), "invalid_arguments"),
    ]
    for fn, expected_code in bad_calls:
        with pytest.raises(PocketError) as exc_info:
            fn()
        assert exc_info.value.code == expected_code
        assert exc_info.value.code in CODES
        env = error_envelope(exc_info.value, version="v3")
        assert env["schema"] == "pocket.error/v3"

    # Verify CLI and MCP parity on estimate_phase_histogram_bpm
    import os

    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps({"audio_path": str(wav), "bpm_min": 120.0, "bpm_max": 145.0}), encoding="utf-8")
    cli_env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    cli_proc = subprocess.run(
        [sys.executable, "-m", "pocket_music.cli", "estimate-phase-histogram-bpm", "--spec", str(spec_path)],
        capture_output=True,
        text=True,
        env=cli_env,
        timeout=30,
        check=False,
    )
    assert cli_proc.returncode == 0, cli_proc.stderr
    py_res = estimate_phase_histogram_bpm(str(wav), bpm_min=120.0, bpm_max=145.0)
    assert json.loads(cli_proc.stdout) == py_res

    srv = build_server(error_format="v3")

    async def _call_mcp():
        out = await srv.call_tool(
            "estimate_phase_histogram_bpm",
            {"audio_path": str(wav), "bpm_min": 120.0, "bpm_max": 145.0},
        )
        return json.loads(out[0].text)

    assert asyncio.run(_call_mcp()) == py_res
