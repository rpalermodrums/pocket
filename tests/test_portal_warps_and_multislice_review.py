# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for speed-invariant portal WarpMarkers and multi-slice overlap/aux execution auditing."""

from __future__ import annotations

import gzip
import json
import math
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pocket_music as pm
from pocket_music.cli import main as cli_main
from pocket_music.mcp_server import build_server
from pocket_music.set_audition import audit_complex_set_execution
from pocket_music.set_build_als import (
    build_continuous_tempo_curve,
    build_portal_speed_invariant_warps,
    set_build_als,
)


def _write_triad_groove_wav(
    path: Path,
    freqs_hz: tuple[float, float, float],
    *,
    bpm: float = 160.0,
    dur_s: float = 36.0,
    sr: int = 22050,
) -> Path:
    t = np.arange(round(dur_s * sr), dtype=np.float64) / float(sr)
    sig = np.zeros_like(t)
    for hz in freqs_hz:
        sig += 0.16 * np.sin(2.0 * math.pi * hz * t)
    spb = 60.0 / bpm
    n_beats = int(dur_s // spb)
    for b in range(n_beats):
        i0 = round(b * spb * sr)
        kl = min(round(0.06 * sr), len(sig) - i0)
        if kl > 0:
            tk = np.arange(kl, dtype=np.float64) / float(sr)
            sig[i0 : i0 + kl] += 0.45 * np.sin(2.0 * math.pi * 60.0 * tk) * np.exp(-tk * 40.0)
    sf.write(str(path), np.clip(np.column_stack([sig, sig]), -0.95, 0.95), sr)
    return path


def _write_minimal_4deck_template_als(path: Path) -> Path:
    from tests.e2e_synth_helpers import write_minimal_template_als

    return write_minimal_template_als(path)


def test_build_portal_speed_invariant_warps_preserves_constant_physical_deck_velocity() -> None:
    """Across a 160 -> 120 BPM (4:3) tempo portal at beat 64, source seconds per wall-clock second stays 1.000x."""
    res = build_portal_speed_invariant_warps(
        source_start_sec=8.0,
        source_duration_sec=60.0,
        native_bpm=160.0,
        pivot_rel_beat=64.0,
        bpm_pre=160.0,
        bpm_post=120.0,
    )
    assert res["schema"] == "pocket.portal-speed-invariant-warps/v1"
    assert res["post_pivot_spb_scale"] == pytest.approx(160.0 / 120.0, rel=1e-5)
    wms = res["warp_markers"]
    assert len(wms) == 3

    # Pre-pivot slope (beats/sec in clip) * wall-clock sec/beat at 160 BPM
    slope_pre = (wms[1][1] - wms[0][1]) / (wms[1][0] - wms[0][0])  # d(clip_beat) / d(src_sec)
    slope_post = (wms[2][1] - wms[1][1]) / (wms[2][0] - wms[1][0])
    speed_pre = (160.0 / 60.0) / slope_pre
    speed_post = (120.0 / 60.0) / slope_post
    assert speed_pre == pytest.approx(1.0, abs=1e-5)
    assert speed_post == pytest.approx(1.0, abs=1e-5)


def test_set_build_als_auto_portal_speed_invariance_and_complex_execution_audit(
    tmp_path: Path, capsys
) -> None:
    """set_build_als prevents outgoing platter lurches across metric_mod_indices and audits 3rd-deck bridges."""
    tpl = _write_minimal_4deck_template_als(tmp_path / "tpl4.als")
    # Consonant C-major / A-minor recordings at 160 BPM and 120 BPM (4:3 metric modulation portal)
    w160 = _write_triad_groove_wav(tmp_path / "track160.wav", (261.63, 329.63, 392.00), bpm=160.0, dur_s=45.0)
    w120 = _write_triad_groove_wav(tmp_path / "track120.wav", (220.00, 261.63, 329.63), bpm=120.0, dur_s=45.0)
    bridge = _write_triad_groove_wav(tmp_path / "cello_bridge.wav", (261.63, 392.00, 523.25), bpm=120.0, dur_s=30.0)

    slots = [
        {
            "label": "DeckA 160",
            "source_path": str(w160),
            "native_bpm": 160.0,
            "source_start_sec": 0.0,
            "duration_beats": 80.0,
            "skip_aural_resnap": True,
        },
        {
            "label": "DeckB 120 Portal",
            "source_path": str(w120),
            "native_bpm": 120.0,
            "source_start_sec": 0.0,
            "duration_beats": 64.0,
            "overlap_from_prev": 32.0,
            "swap_beats": 16.0,
            "transition_mode": "subdivision_pivot",
            "skip_aural_resnap": True,
        },
    ]
    tc = build_continuous_tempo_curve(slots, metric_mod_indices=[1])

    aux_clips = [
        {
            "label": "Cello Portal Bridge",
            "lane": "aux",
            "source_path": str(bridge),
            "native_bpm": 120.0,
            "source_start_sec": 0.0,
            "arr_start_beat": 32.0,
            "duration_beats": 32.0,
            "unwarped": True,
            "gain_db": -6.0,
        }
    ]

    # 1. Default portal build: outgoing Deck A gets 3-endpoint speed-invariant WarpMarkers -> 0 speed lurches!
    out_safe = tmp_path / "build_safe"
    res_safe = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(out_safe),
        project_name="PortalSafe",
        slots=slots,
        aux_clips=aux_clips,
        tempo_bpm=160.0,
        tempo_curve=tc,
        metric_mod_indices=[1],
        multi_warp=False,
    )
    audit_safe = audit_complex_set_execution(build_manifest_path=str(out_safe / "build_manifest.json"))
    assert audit_safe["schema"] == "pocket.complex-set-execution-audit/v1"
    assert audit_safe["speed_lurch_count"] == 0
    assert audit_safe["slot_speeds"][0]["max_4b_step_pct"] < 1.0
    assert audit_safe["cross_transition_bridge_count"] == 1
    assert audit_safe["aux_clash_count"] == 0
    assert audit_safe["transition_clash_count"] == 0
    assert audit_safe["automatic_edit_authorized"] is False

    # Verify XML clip actually contains monotonic WarpMarkers
    als_file = Path(res_safe.get("als_path") or next(out_safe.glob("*.als")))
    with gzip.open(als_file, "rb") as gz:
        root = ET.fromstring(gz.read())
    clip0_wms = root.findall(".//Tracks/AudioTrack[1]//AudioClip/WarpMarkers/WarpMarker")
    assert len(clip0_wms) >= 3

    # 2. Opting out via allow_portal_speed_ramp=True produces an audible 25% speed lurch caught by Axis D!
    slots_lurch = [dict(slots[0], allow_portal_speed_ramp=True), dict(slots[1])]
    out_lurch = tmp_path / "build_lurch"
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(out_lurch),
        project_name="PortalLurch",
        slots=slots_lurch,
        tempo_bpm=160.0,
        tempo_curve=tc,
        metric_mod_indices=[1],
        multi_warp=False,
    )
    audit_lurch = audit_complex_set_execution(build_manifest_path=str(out_lurch / "build_manifest.json"))
    assert audit_lurch["speed_lurch_count"] == 1
    assert audit_lurch["slot_speeds"][0]["speed_lurch_flag"] is True
    assert audit_lurch["slot_speeds"][0]["max_4b_step_pct"] > 20.0

    # 3. CLI and MCP parity check
    spec_p = tmp_path / "complex_audit_spec.json"
    spec_p.write_text(json.dumps({"build_manifest_path": str(out_safe / "build_manifest.json")}), encoding="utf-8")
    assert cli_main(["audit-complex-set-execution", "--spec", str(spec_p)]) == 0
    assert json.loads(capsys.readouterr().out) == audit_safe

    server = build_server()
    mcp_names = {t.name for t in server._tool_manager.list_tools()}
    assert {"build_portal_speed_invariant_warps", "audit_complex_set_execution"}.issubset(mcp_names)
    assert hasattr(pm, "build_portal_speed_invariant_warps")
    assert hasattr(pm, "audit_complex_set_execution")


def test_portal_warp_bounds_double_portal_slot_and_dict_tempo_curve(tmp_path: Path) -> None:
    """Edge-case coverage: out-of-bounds source_start_sec, 2-portal outgoing slot, and dict tempo_curve."""
    from pocket_music.errors import PocketError

    with pytest.raises(PocketError, match="strictly less than source_duration_sec") as exc_bounds:
        build_portal_speed_invariant_warps(
            source_start_sec=30.0,
            source_duration_sec=30.0,
            native_bpm=128.0,
            pivot_rel_beat=16.0,
            bpm_pre=128.0,
            bpm_post=120.0,
        )
    assert exc_bounds.value.code == "invalid_arguments"

    with pytest.raises(PocketError, match="source_duration_sec must be > 0"):
        build_portal_speed_invariant_warps(
            source_start_sec=0.0,
            source_duration_sec=0.0,
            native_bpm=128.0,
            pivot_rel_beat=16.0,
            bpm_pre=128.0,
            bpm_post=120.0,
        )

    # Outgoing Slot 1 spans TWO consecutive metric-modulation portals (160 -> 120 at beat 48, 120 -> 140 at beat 64)
    tpl = _write_minimal_4deck_template_als(tmp_path / "tpl_double.als")
    w160 = _write_triad_groove_wav(tmp_path / "long160.wav", (261.63, 329.63, 392.00), bpm=160.0, dur_s=50.0)
    w120 = _write_triad_groove_wav(tmp_path / "mid120.wav", (220.00, 261.63, 329.63), bpm=120.0, dur_s=35.0)
    w140 = _write_triad_groove_wav(tmp_path / "end140.wav", (261.63, 329.63, 392.00), bpm=140.0, dur_s=35.0)

    slots_double = [
        {
            "deck": "A",
            "label": "LongSpan 160",
            "source_path": str(w160),
            "native_bpm": 160.0,
            "source_start_sec": 0.0,
            "duration_beats": 80.0,  # [0..80], spans beat 48 AND beat 64!
            "skip_aural_resnap": True,
        },
        {
            "deck": "B",
            "label": "Portal1 120",
            "source_path": str(w120),
            "native_bpm": 120.0,
            "source_start_sec": 0.0,
            "duration_beats": 32.0,  # [48..80]
            "overlap_from_prev": 32.0,
            "swap_beats": 16.0,
            "transition_mode": "subdivision_pivot",
            "skip_aural_resnap": True,
        },
        {
            "deck": "A",
            "label": "Portal2 140",
            "source_path": str(w140),
            "native_bpm": 140.0,
            "source_start_sec": 16.0 * (60.0 / 140.0),
            "duration_beats": 32.0,  # [80..112] after Deck A finishes, or gapless portal at 80
            "overlap_from_prev": 0.0,
            "transition_mode": "hardcut",
            "skip_aural_resnap": True,
        },
    ]
    # Custom curve with TWO instant portals inside Slot 1's [0..80] span (at 48.0 and 64.0)
    tc_two_steps = [
        [0.0, 160.0],
        [47.98, 160.0],
        [48.0, 120.0],
        [63.98, 120.0],
        [64.0, 140.0],
        [112.0, 140.0],
    ]
    out_dbl = tmp_path / "build_double_portal"
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(out_dbl),
        project_name="DoublePortal",
        slots=slots_double,
        tempo_bpm=160.0,
        tempo_curve=tc_two_steps,
        metric_mod_indices=[1, 2],
        multi_warp=False,
    )
    bm_path = out_dbl / "build_manifest.json"
    audit_pair = audit_complex_set_execution(build_manifest_path=str(bm_path))
    assert audit_pair["slot_speeds"][0]["speed_lurch_flag"] is False
    assert audit_pair["slot_speeds"][0]["max_4b_step_pct"] < 1.0

    # Rewrite manifest tempo_curve using {"beat": ..., "bpm": ...} dicts and verify identical audit result
    bm_dict_p = out_dbl / "build_manifest_dict_tc.json"
    bm_obj = json.loads(bm_path.read_text(encoding="utf-8"))
    bm_obj["tempo_curve"] = [{"beat": float(b), "bpm": float(bpm)} for b, bpm in bm_obj["tempo_curve"]]
    bm_dict_p.write_text(json.dumps(bm_obj), encoding="utf-8")
    audit_dict = audit_complex_set_execution(build_manifest_path=str(bm_dict_p))
    assert audit_dict["slot_speeds"] == audit_pair["slot_speeds"]
    assert audit_dict["transitions"] == audit_pair["transitions"]
