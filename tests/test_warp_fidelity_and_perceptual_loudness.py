# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for single-pass pitch-locked warp fidelity, DSP options, and perceptual loudness."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pocket_music as pm
from pocket_music.cli import main as cli_main
from pocket_music.dsp_adapters import time_stretch_pcm_profile
from pocket_music.errors import PocketError
from pocket_music.mcp_server import build_server
from pocket_music.set_audition import (
    _decode_pitch_locked_slot_span,
    measure_perceptual_slot_loudness,
    render_aux_clip_span,
)


def test_time_stretch_pcm_profile_validates_window_detector_and_pitchq() -> None:
    sr = 22050
    t = np.arange(sr, dtype=np.float64) / float(sr)
    pcm = np.column_stack([0.3 * np.sin(2.0 * math.pi * 220.0 * t)] * 2)
    with pytest.raises(PocketError, match="window"):
        time_stretch_pcm_profile(pcm, sr, tempo_ratio=1.02, window="invalid")
    with pytest.raises(PocketError, match="detector"):
        time_stretch_pcm_profile(pcm, sr, tempo_ratio=1.02, detector="invalid")
    with pytest.raises(PocketError, match="pitchq"):
        time_stretch_pcm_profile(pcm, sr, tempo_ratio=1.02, pitchq="invalid")


def test_pitch_locked_tempo_glide_stretches_in_single_pass_without_comb_notch(tmp_path: Path) -> None:
    """A solo tempo glide (e.g. 133.5 -> 138.0 BPM) must stretch in 1 unbroken pass with zero boundary notch."""
    sr = 24000
    dur_s = 12.0
    t = np.arange(round(dur_s * sr), dtype=np.float64) / float(sr)
    # Rich harmonic signal sensitive to phase-cancellation comb notches (fundamental + upper harmonics)
    sig = (
        0.25 * np.sin(2.0 * math.pi * 220.0 * t)
        + 0.18 * np.sin(2.0 * math.pi * 1320.0 * t)
        + 0.14 * np.sin(2.0 * math.pi * 2640.0 * t)
    )
    wav = tmp_path / "glide_vocal.wav"
    sf.write(str(wav), np.column_stack([sig, sig]), sr)

    # Simulate an 8-second render window where beat velocity glides smoothly from 133.5 to 138.0 BPM
    n_out = round(8.0 * sr)
    bpm_t = np.linspace(133.5, 138.0, n_out)
    b_sub = np.cumsum(bpm_t / 60.0) / float(sr)
    clip_obj = {
        "collected_file": "glide_vocal.wav",
        "source_path": str(wav),
        "native_bpm": 130.0,
        "source_start_sec": 0.5,
        "arr_start_beat": 0.0,
        "arr_end_beat": float(b_sub[-1]),
        "loop_start_beat": 0.5 * (130.0 / 60.0),
        "warp_markers": [[0.0, 0.0], [dur_s, dur_s * (130.0 / 60.0)]],
    }
    pcm_out, used_rb, _, seg_count = _decode_pitch_locked_slot_span(
        tmp_path, clip_obj, b_sub, 130.0, sr
    )
    assert len(pcm_out) == n_out
    assert seg_count == 1
    assert used_rb is True
    # Verify envelope continuity across the entire glide (no >= 3 dB comb dropout anywhere)
    mono = 0.5 * (pcm_out[:, 0] + pcm_out[:, 1])
    win = round(0.025 * sr)
    rms_db = [
        20.0 * math.log10(math.sqrt(float(np.mean(mono[k : k + win] ** 2)) + 1e-12))
        for k in range(win, len(mono) - 2 * win, win // 2)
    ]
    med_db = float(np.median(rms_db))
    assert min(rms_db) >= med_db - 2.0


def test_render_aux_clip_span_respects_explicit_cubic_varispeed_profile(tmp_path: Path) -> None:
    """Explicit catmull_rom_cubic/v1 vinyl varispeed must shift pitch proportionally rather than pitch-locking."""
    sr = 24000
    dur_s = 4.0
    t = np.arange(round(dur_s * sr), dtype=np.float64) / float(sr)
    f0 = 440.0
    wav = tmp_path / "cello.wav"
    sf.write(str(wav), np.column_stack([0.4 * np.sin(2.0 * math.pi * f0 * t)] * 2), sr)

    # Play a 120 BPM clip at 132 BPM (+10% speed -> ~484 Hz under true turntable varispeed)
    n_sub = round(2.0 * sr)
    b_sub = np.linspace(0.0, 2.0 * (132.0 / 60.0), n_sub, dtype=np.float64)
    a_obj = {
        "collected_file": "cello.wav",
        "source_path": str(wav),
        "native_bpm": 120.0,
        "source_start_sec": 0.0,
        "arr_start_beat": 0.0,
        "arr_end_beat": float(b_sub[-1]),
        "duration_beats": float(b_sub[-1]),
        "unwarped": False,
        "gain_db": 0.0,
    }
    dry_pcm, _, _ = render_aux_clip_span(
        tmp_path, a_obj, b_sub, 132.0, [[0.0, 132.0], [10.0, 132.0]], sr, dsp_profile="catmull_rom_cubic/v1"
    )
    freqs = np.fft.rfftfreq(len(dry_pcm), d=1.0 / sr)
    mag = np.abs(np.fft.rfft(dry_pcm[:, 0]))
    peak_hz = float(freqs[int(np.argmax(mag))])
    assert peak_hz == pytest.approx(484.0, abs=4.0)


def test_measure_perceptual_slot_loudness_distinguishes_sub_vs_midrange_and_cli_mcp_parity(
    tmp_path: Path, capsys
) -> None:
    """Equal broadband RMS sub-sine vs 1 kHz midrange tone must rank midrange higher in K-weighted loudness."""
    sr = 24000
    t = np.arange(round(12.0 * sr), dtype=np.float64) / float(sr)
    sub_wav = tmp_path / "sub_heavy.wav"
    mid_wav = tmp_path / "mid_vocal.wav"
    # Identical broadband amplitude (0.35), one at 50 Hz sub, one at 1200 Hz midrange
    sf.write(str(sub_wav), np.column_stack([0.35 * np.sin(2.0 * math.pi * 50.0 * t)] * 2), sr)
    sf.write(str(mid_wav), np.column_stack([0.35 * np.sin(2.0 * math.pi * 1200.0 * t)] * 2), sr)

    slots = [
        {"label": "Sub Heavy", "source_path": str(sub_wav), "native_bpm": 128.0, "duration_beats": 24.0},
        {"label": "Mid Vocal", "source_path": str(mid_wav), "native_bpm": 128.0, "duration_beats": 24.0},
    ]
    res = measure_perceptual_slot_loudness(slots=slots, target_k_loudness_db=-23.5)
    assert res["schema"] == "pocket.perceptual-slot-loudness/v1"
    assert res["automatic_edit_authorized"] is False
    assert res["read_only"] is True
    s_sub, s_mid = res["slots"]
    # Equal broadband RMS within 0.05 dB, but K-perceptual loudness of 1200 Hz is >5 dB louder than 50 Hz!
    assert abs(s_sub["broadband_rms_dbfs"] - s_mid["broadband_rms_dbfs"]) < 0.05
    assert s_mid["k_perceptual_dbfs"] - s_sub["k_perceptual_dbfs"] > 5.0
    assert s_sub["excess_sub_flag"] is True
    assert s_sub["suggested_sub_shelf_db"] < 0.0
    assert s_mid["excess_sub_flag"] is False

    # CLI parity
    spec_p = tmp_path / "loud_spec.json"
    spec_p.write_text(json.dumps({"slots": slots, "target_k_loudness_db": -23.5}), encoding="utf-8")
    assert cli_main(["measure-perceptual-slot-loudness", "--spec", str(spec_p)]) == 0
    assert json.loads(capsys.readouterr().out) == res

    # MCP registration parity
    server = build_server()
    mcp_names = {tool.name for tool in server._tool_manager.list_tools()}
    assert "measure_perceptual_slot_loudness" in mcp_names
    assert hasattr(pm, "measure_perceptual_slot_loudness")
