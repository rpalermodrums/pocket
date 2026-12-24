# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for acquisition inter-sample overshoot vs sustained clipping and tonal-confidence gating."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf

from pocket_music.acquisition import _scan
from pocket_music.aural_harmony import assess_chroma_dissonance


def test_scan_distinguishes_inter_sample_overshoot_from_sustained_clipping(tmp_path: Path) -> None:
    sr = 48000
    base = 0.25 * np.sin(2.0 * np.pi * 440.0 * np.arange(sr) / sr)

    # Case 1: isolated single-sample float32 inter-sample peak (e.g. Opus decode)
    isp = base.copy()
    isp[1000] = 1.08
    isp[5000] = -1.04
    p_isp = tmp_path / "isp.wav"
    sf.write(str(p_isp), np.stack([isp, isp], axis=1).astype(np.float32), sr, subtype="FLOAT")
    r_isp = _scan(p_isp)
    assert r_isp["full_scale_samples"] == 4
    assert r_isp["sustained_clip_runs"] == 0
    assert r_isp["inter_sample_overshoot_only"] is True
    assert "sustained_hard_clipping" not in r_isp["reasons"]

    # Case 2: sustained hard digital clipping (>= 3 consecutive full-scale samples, including across 65536 block boundary)
    n_long = 70000
    hard = 0.25 * np.sin(2.0 * np.pi * 440.0 * np.arange(n_long) / sr)
    hard[2000:2008] = 1.0
    hard[65535:65538] = 1.0  # straddles 65536-frame chunk boundary (1 + 2 = 3 consecutive samples)
    p_hard = tmp_path / "hard_clip.wav"
    sf.write(str(p_hard), np.stack([hard, hard], axis=1).astype(np.float32), sr, subtype="FLOAT")
    r_hard = _scan(p_hard)
    assert r_hard["sustained_clip_runs"] == 4  # 2 runs x 2 stereo channels
    assert r_hard["inter_sample_overshoot_only"] is False
    assert "sustained_hard_clipping" in r_hard["reasons"]


def test_chroma_dissonance_gates_atonal_percussion_but_catches_tonal_clash() -> None:
    # C major triad vs C# major triad -> genuine tonal semitone clash
    c_maj = [1.0, 0.0, 0.0, 0.0, 0.8, 0.0, 0.0, 0.9, 0.0, 0.0, 0.0, 0.0]
    cs_maj = [0.0, 1.0, 0.0, 0.0, 0.0, 0.8, 0.0, 0.0, 0.9, 0.0, 0.0, 0.0]
    tonal_res = assess_chroma_dissonance(c_maj, cs_maj)
    assert tonal_res["gated_by_low_tonality"] is False
    assert tonal_res["acoustic_clash"] is True
    assert tonal_res["tonal_confidence_a"] > 0.4

    # Flat broadband percussion chroma over C major -> gated by low tonality
    flat_perc = [1.02, 0.98, 1.01, 0.99, 1.00, 1.01, 0.98, 1.00, 1.02, 0.99, 1.00, 1.00]
    perc_res = assess_chroma_dissonance(c_maj, flat_perc)
    assert perc_res["gated_by_low_tonality"] is True
    assert perc_res["acoustic_clash"] is False
    assert perc_res["tonal_confidence_b"] < 0.06
