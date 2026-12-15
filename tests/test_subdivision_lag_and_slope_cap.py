# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for BPM-bounded subdivision-safe overlap lag search and physical affine warp-slope capping."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf

from pocket_music.set_build_als import _measure_overlap_lag, solve_all_overlap_phases


def _synth_syncopated_jungle(
    path: Path,
    *,
    bpm: float = 172.0,
    beats: int = 96,
    kick_offset_ms: float = 0.0,
    ghost_16th_amp: float = 0.0,
    ghost_dotted_16th_amp: float = 0.0,
    second_half_ghost_only: bool = False,
    sr: int = 24000,
) -> Path:
    """Synthesize a high-BPM breakbeat with beat kicks + optional strong 16th / dotted-16th syncopated snares."""
    spb = 60.0 / bpm
    n = round(beats * spb * sr)
    sig = np.zeros(n, dtype=np.float64)
    rng = np.random.default_rng(1720)

    k_len = round(0.032 * sr)
    tk = np.arange(k_len, dtype=np.float64) / sr
    kick = 0.55 * np.sin(2.0 * np.pi * (62.0 + 95.0 * np.exp(-tk / 0.008)) * tk) * np.exp(-tk / 0.012)

    s_len = round(0.028 * sr)
    ts = np.arange(s_len, dtype=np.float64) / sr
    snare = 0.70 * rng.standard_normal(s_len) * np.exp(-ts / 0.008)

    off_s = kick_offset_ms / 1000.0
    for b in range(beats):
        i0 = round((b * spb + off_s) * sr)
        if 0 <= i0 < n:
            take = min(k_len, n - i0)
            sig[i0 : i0 + take] += kick[:take]
        # Strong syncopated ghost snares at +1/4 beat (16th-note, ~87ms @ 172 BPM) or +3/8 beat (~131ms @ 172 BPM)
        if second_half_ghost_only and b < 16:
            continue
        if ghost_16th_amp > 0.0:
            g1 = round(((b + 0.25) * spb + off_s) * sr)
            if 0 <= g1 < n:
                take = min(s_len, n - g1)
                sig[g1 : g1 + take] += ghost_16th_amp * snare[:take]
        if ghost_dotted_16th_amp > 0.0:
            g2 = round(((b + 0.375) * spb + off_s) * sr)
            if 0 <= g2 < n:
                take = min(s_len, n - g2)
                sig[g2 : g2 + take] += ghost_dotted_16th_amp * snare[:take]

    stereo = np.column_stack([sig, sig])
    peak = float(np.max(np.abs(stereo))) + 1e-12
    sf.write(str(path), np.clip(stereo / peak * 0.80, -0.95, 0.95), sr, subtype="PCM_24")
    return path


def _local_wm_bpms(wms: list[list[float]]) -> np.ndarray:
    arr = np.asarray(wms, dtype=np.float64)
    dt = np.diff(arr[:, 0])
    db = np.diff(arr[:, 1])
    return 60.0 * db / np.maximum(dt, 1e-6)


def test_measure_overlap_lag_ignores_high_bpm_16th_and_dotted_16th_aliases(tmp_path: Path):
    """At 172 BPM (1/16th = 87 ms, 3/8 beat = 131 ms), lag search stays strictly below 1/16th so syncopation cannot alias."""
    pa = _synth_syncopated_jungle(tmp_path / "ja.wav", bpm=172.0, beats=96, ghost_dotted_16th_amp=0.95)
    pb = _synth_syncopated_jungle(tmp_path / "jb.wav", bpm=172.0, beats=96, ghost_16th_amp=0.95)
    sa = {
        "source_path": str(pa),
        "arr_start_beat": 0.0,
        "duration_beats": 96.0,
        "loop_start_beat": 0.0,
        "native_bpm": 172.0,
    }
    sb = {
        "source_path": str(pb),
        "arr_start_beat": 64.0,
        "duration_beats": 96.0,
        "overlap_from_prev": 32.0,
        "loop_start_beat": 0.0,
        "native_bpm": 172.0,
    }
    l1, _, _ = _measure_overlap_lag(str(pa), str(pb), sa, sb, 64.0, 0.0, 0.0, 16.0, 172.0, None)
    l2, _, _ = _measure_overlap_lag(str(pa), str(pb), sa, sb, 64.0, 0.0, 16.0, 16.0, 172.0, None)
    # Must never jump out to +/-87 ms (1/16th) or +/-131 ms (dotted 16th)
    assert abs(l1) <= 15.0, f"Unexpected syncopation alias on H1: {l1} ms"
    assert abs(l2) <= 15.0, f"Unexpected syncopation alias on H2: {l2} ms"


def test_solve_all_overlap_phases_locks_true_50ms_offset_at_172_bpm_without_tempo_distortion(tmp_path: Path):
    """A genuine +50 ms phase offset at 172 BPM still locks <= 15 ms while keeping overlap BPM true to 172 BPM."""
    pa = _synth_syncopated_jungle(tmp_path / "ja_50.wav", bpm=172.0, beats=96, kick_offset_ms=55.0, ghost_16th_amp=0.5)
    pb = _synth_syncopated_jungle(tmp_path / "jb_50.wav", bpm=172.0, beats=96, kick_offset_ms=5.0, ghost_16th_amp=0.5)
    slots = [
        {
            "source_path": str(pa),
            "arr_start_beat": 0.0,
            "duration_beats": 96.0,
            "loop_start_beat": 0.0,
            "native_bpm": 172.0,
        },
        {
            "source_path": str(pb),
            "arr_start_beat": 64.0,
            "duration_beats": 96.0,
            "overlap_from_prev": 32.0,
            "loop_start_beat": 0.0,
            "native_bpm": 172.0,
        },
    ]
    solved = solve_all_overlap_phases(slots, tempo_bpm=172.0, max_lag_ms=15.0)
    s2 = solved[1]
    assert abs(s2["lag_1_ms"]) <= 15.0
    assert abs(s2["lag_2_ms"]) <= 15.0
    assert s2["overlap_phase_verified"] is True
    # Overlap interior segments (b >= 4) must not distort BPM beyond +/- 2% of 172 BPM
    wms = [w for w in s2["warp_markers"] if w[1] >= 4.0]
    bpms = _local_wm_bpms(wms)
    assert np.all(np.abs(bpms - 172.0) <= 3.0), f"Unphysical warp BPM distortion: min={bpms.min():.2f}, max={bpms.max():.2f}"


def test_solve_all_overlap_phases_caps_unphysical_affine_slope_on_asymmetric_breakbeat(tmp_path: Path):
    """Even when half-2 syncopation differs from half-1, max_slope_pct prevents +4-7 BPM overlap warp corruption."""
    pa = _synth_syncopated_jungle(tmp_path / "ja_asym.wav", bpm=172.0, beats=96, kick_offset_ms=10.0)
    pb = _synth_syncopated_jungle(
        tmp_path / "jb_asym.wav",
        bpm=172.0,
        beats=96,
        kick_offset_ms=10.0,
        ghost_dotted_16th_amp=1.2,
        second_half_ghost_only=True,
    )
    slots = [
        {
            "source_path": str(pa),
            "arr_start_beat": 0.0,
            "duration_beats": 96.0,
            "loop_start_beat": 0.0,
            "native_bpm": 172.0,
        },
        {
            "source_path": str(pb),
            "arr_start_beat": 64.0,
            "duration_beats": 96.0,
            "overlap_from_prev": 32.0,
            "loop_start_beat": 0.0,
            "native_bpm": 172.0,
        },
    ]
    solved = solve_all_overlap_phases(slots, tempo_bpm=172.0, max_lag_ms=15.0, max_slope_pct=0.015)
    for sl in solved:
        wms = [w for w in sl["warp_markers"] if 4.0 <= w[1] <= 92.0]
        bpms = _local_wm_bpms(wms)
        assert float(np.max(np.abs(bpms - 172.0))) <= 3.0, (
            f"Affine slope cap breached: BPM ranged [{bpms.min():.2f}, {bpms.max():.2f}] vs 172.00"
        )
