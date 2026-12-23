# SPDX-License-Identifier: AGPL-3.0-only
"""CLI and MCP parity tests for multi-scale tonal and rhythmic zoom-out capabilities."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pocket_music as pm
from pocket_music.capabilities import capabilities_list
from pocket_music.cli import main as cli_main
from pocket_music.mcp_server import build_server


def _write_synth_groove_wav(path: Path, sr: int = 22050, bpm: float = 128.0, n_bars: int = 12) -> Path:
    spb = 60.0 / bpm
    dur_s = n_bars * 4.0 * spb
    t = np.arange(round(dur_s * sr), dtype=np.float64) / float(sr)
    sig = np.zeros_like(t)
    # Clear F-major triad pad (F3, A3, C4) + Beat-1 low kick & Beat-2/4 snare burst
    for hz, amp in ((174.61, 0.14), (220.00, 0.11), (261.63, 0.12)):
        sig += amp * np.sin(2.0 * math.pi * hz * t)
    rng = np.random.default_rng(7)
    for b in range(n_bars * 4):
        i0 = round(b * spb * sr)
        k_len = min(round(0.08 * sr), len(sig) - i0)
        if k_len <= 0:
            continue
        tk = np.arange(k_len, dtype=np.float64) / float(sr)
        if b % 4 == 0:
            sig[i0 : i0 + k_len] += 0.55 * np.sin(2.0 * math.pi * 62.0 * tk) * np.exp(-tk * 38.0)
        elif b % 2 == 1:
            sig[i0 : i0 + k_len] += 0.22 * rng.standard_normal(k_len) * np.exp(-tk * 55.0)
    stereo = np.column_stack([sig, sig])
    sf.write(str(path), np.clip(stereo, -0.95, 0.95), sr)
    return path


def test_zoom_capabilities_registered_in_catalog_cli_and_mcp(tmp_path: Path, capsys) -> None:
    wav = _write_synth_groove_wav(tmp_path / "groove.wav")
    caps: dict[str, dict] = {}
    cursor = None
    while True:
        page = capabilities_list(limit=50, cursor=cursor)
        for row in page["capabilities"]:
            if row["public_tool"]:
                caps[row["public_tool"]] = row
        cursor = page["next_cursor"]
        if cursor is None:
            break
    for tool_name, expected_schema in (
        ("resolve_tonal_context_zoom_out", "pocket.tonal-context-zoom/v1"),
        ("scan_grid_phase_continuity", "pocket.grid-phase-continuity/v1"),
        ("resolve_cue_downbeat_zoom_out", "pocket.cue-downbeat-zoom/v1"),
        ("certify_recording_phrase_grid", "pocket.phrase-grid-certification/v1"),
    ):
        assert tool_name in caps
        assert caps[tool_name]["output_schema"] == expected_schema
        assert hasattr(pm, tool_name)

    # 1. Direct library calls
    lib_tonal = pm.resolve_tonal_context_zoom_out(str(wav), start_sec=0.0, end_sec=4.0, bpm=128.0)
    lib_phase = pm.scan_grid_phase_continuity(str(wav), native_bpm=128.0, window_bars=4, hop_bars=2)
    lib_cue = pm.resolve_cue_downbeat_zoom_out(
        str(wav), native_bpm=128.0, cue_start_sec=0.0, cue_duration_beats=16.0, window_bars=4, hop_bars=2
    )
    lib_cert = pm.certify_recording_phrase_grid(str(wav), nominal_bpm=128.0, fine_bpm_radius=0.0)
    assert lib_tonal["schema"] == "pocket.tonal-context-zoom/v1"
    assert lib_phase["schema"] == "pocket.grid-phase-continuity/v1"
    assert lib_cue["schema"] == "pocket.cue-downbeat-zoom/v1"
    assert lib_cert["schema"] == "pocket.phrase-grid-certification/v1"

    # 2. CLI parity via `pocket <kebab-tool> --spec <spec.json>`
    for cli_cmd, payload, lib_res in (
        (
            "resolve-tonal-context-zoom-out",
            {"audio_path": str(wav), "start_sec": 0.0, "end_sec": 4.0, "bpm": 128.0},
            lib_tonal,
        ),
        (
            "scan-grid-phase-continuity",
            {"source": str(wav), "native_bpm": 128.0, "window_bars": 4, "hop_bars": 2},
            lib_phase,
        ),
        (
            "resolve-cue-downbeat-zoom-out",
            {
                "source": str(wav),
                "native_bpm": 128.0,
                "cue_start_sec": 0.0,
                "cue_duration_beats": 16.0,
                "window_bars": 4,
                "hop_bars": 2,
            },
            lib_cue,
        ),
        (
            "certify-recording-phrase-grid",
            {"source": str(wav), "nominal_bpm": 128.0, "fine_bpm_radius": 0.0},
            lib_cert,
        ),
    ):
        spec_path = tmp_path / f"{cli_cmd}_spec.json"
        spec_path.write_text(json.dumps(payload), encoding="utf-8")
        rc = cli_main([cli_cmd, "--spec", str(spec_path)])
        assert rc == 0
        cli_out = json.loads(capsys.readouterr().out)
        assert cli_out == lib_res

    # 3. MCP server tool registration check
    server = build_server()
    mcp_tool_names = {t.name for t in server._tool_manager.list_tools()}
    assert {
        "resolve_tonal_context_zoom_out",
        "scan_grid_phase_continuity",
        "resolve_cue_downbeat_zoom_out",
        "certify_recording_phrase_grid",
    }.issubset(mcp_tool_names)

    # 4. Clasp schema parity and workspace confinement across all four PR #44 tools
    import pytest

    from pocket_music.clasp import ClaspConfig, ClaspGateway, ClaspRefusal, ClaspWorkspace
    from pocket_music.clasp_schemas import (
        SchemaValidationError,
        build_provider_registry,
        validate_provider_arguments,
    )

    reg = build_provider_registry()
    for tool_name in ("scan_grid_phase_continuity", "resolve_cue_downbeat_zoom_out", "certify_recording_phrase_grid"):
        assert reg[tool_name].input_schema["properties"]["source"] == {"type": "string"}
        with pytest.raises(SchemaValidationError):
            validate_provider_arguments(reg[tool_name], {"source": [0.1, 0.2], "native_bpm": 128.0})
    with pytest.raises(SchemaValidationError):
        validate_provider_arguments(
            reg["certify_recording_phrase_grid"],
            {"source": str(wav), "nominal_bpm": 128.0, "candidate_bar_steps": [True]},
        )

    ws_dir = tmp_path / "clasp_ws"
    outside_dir = tmp_path / "clasp_outside"
    ws_dir.mkdir()
    outside_dir.mkdir()
    outside_wav = _write_synth_groove_wav(outside_dir / "escape.wav", n_bars=4)
    gw = ClaspGateway(
        ClaspConfig(workspaces=(ClaspWorkspace("default", ws_dir.resolve()),), include_builtin_apps=False)
    )
    for tool_name, escape_args in (
        ("resolve_tonal_context_zoom_out", {"audio_path": str(outside_wav)}),
        ("scan_grid_phase_continuity", {"source": "../clasp_outside/escape.wav", "native_bpm": 128.0}),
        (
            "resolve_cue_downbeat_zoom_out",
            {"source": str(outside_wav), "native_bpm": 128.0, "cue_start_sec": 0.0},
        ),
        ("certify_recording_phrase_grid", {"source": "../clasp_outside/escape.wav", "nominal_bpm": 128.0}),
    ):
        with pytest.raises(ClaspRefusal) as exc_info:
            gw.invoke(tool_name, {"arguments": escape_args})
        assert exc_info.value.status == 403
