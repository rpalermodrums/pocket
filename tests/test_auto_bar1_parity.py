# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for auto_bar1_parity / bar_offset_beats='auto' Beat-1 downbeat locking in set_build_als."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf

from pocket_music.set_build_als import _beat_to_sec_on_markers, set_build_als
from tests.e2e_synth_helpers import write_minimal_template_als


def _physical_start_step_mod4(slot_meta: dict, bpm: float) -> int:
    """Return the physical audio quarter-note index (t / spb mod 4) where the clip's Beat 1 actually lands."""
    wms = [(float(w[0]), float(w[1])) for w in slot_meta["warp_markers"]]
    t_start = _beat_to_sec_on_markers(float(slot_meta["loop_start_beat"]), wms)
    return round(t_start / (60.0 / bpm)) % 4


def _write_bar_shifted_groove(
    path: Path,
    *,
    bpm: float = 116.0,
    bars: int = 32,
    beat1_phase_offset_beats: int = 1,
    sr: int = 24000,
) -> Path:
    """Synthesize a 4/4 groove whose Beat-1 kick + Beat-2/4 snare pattern starts at `beat1_phase_offset_beats`."""
    spb = 60.0 / bpm
    total_beats = bars * 4
    n = round((total_beats + 4) * spb * sr)
    sig = np.zeros(n, dtype=np.float64)
    rng = np.random.default_rng(1160 + beat1_phase_offset_beats)

    # Soft harmonic bed so energy floors pass
    t_all = np.arange(n, dtype=np.float64) / sr
    sig += 0.08 * np.sin(2.0 * np.pi * 220.0 * t_all)

    k_len = round(0.055 * sr)
    tk = np.arange(k_len, dtype=np.float64) / sr
    kick = 0.85 * np.sin(2.0 * np.pi * (55.0 + 115.0 * np.exp(-tk / 0.010)) * tk) * np.exp(-tk / 0.018)

    s_len = round(0.045 * sr)
    ts = np.arange(s_len, dtype=np.float64) / sr
    snare = 0.72 * rng.standard_normal(s_len) * np.exp(-ts / 0.014)

    for b in range(total_beats):
        step = (b - beat1_phase_offset_beats) % 4
        i0 = round(b * spb * sr)
        if i0 >= n:
            break
        if step == 0:
            # Strong Beat-1 downbeat kick
            take = min(k_len, n - i0)
            sig[i0 : i0 + take] += kick[:take]
        elif step in (1, 3):
            # Crisp backbeat snare on Beats 2 and 4
            take = min(s_len, n - i0)
            sig[i0 : i0 + take] += snare[:take]
        else:
            # Lighter Beat-3 kick so Beat-1 unambiguously owns bar downbeat
            take = min(k_len, n - i0)
            sig[i0 : i0 + take] += 0.45 * kick[:take]

    stereo = np.column_stack([sig, sig])
    peak = float(np.max(np.abs(stereo))) + 1e-12
    sf.write(str(path), np.clip(stereo / peak * 0.82, -0.95, 0.95), sr, subtype="PCM_24")
    return path


def test_auto_bar1_parity_locks_one_beat_displaced_track_onto_true_beat1(tmp_path: Path):
    """When a track's true Beat-1 downbeat sits on beat mod 4 == 1 (or 3), auto_bar1_parity locks loop_start_beat to it."""
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    pa = _write_bar_shifted_groove(tmp_path / "a_q0.wav", bpm=116.0, bars=24, beat1_phase_offset_beats=0)
    pb = _write_bar_shifted_groove(tmp_path / "b_q1.wav", bpm=116.0, bars=24, beat1_phase_offset_beats=1)
    pc = _write_bar_shifted_groove(tmp_path / "c_q3.wav", bpm=116.0, bars=24, beat1_phase_offset_beats=3)

    spb = 60.0 / 116.0
    slots = [
        {
            "deck": "A",
            "label": "Track A (q=0)",
            "source_path": str(pa),
            "source_start_sec": 8.0 * spb,
            "native_bpm": 116.0,
            "duration_beats": 48.0,
            "overlap_from_prev": 0.0,
        },
        {
            "deck": "B",
            "label": "Track B (q=1)",
            "source_path": str(pb),
            "source_start_sec": 8.0 * spb,
            "native_bpm": 116.0,
            "duration_beats": 48.0,
            "overlap_from_prev": 16.0,
        },
        {
            "deck": "A",
            "label": "Track C (q=3)",
            "source_path": str(pc),
            "source_start_sec": 8.0 * spb,
            "native_bpm": 116.0,
            "duration_beats": 48.0,
            "overlap_from_prev": 16.0,
        },
    ]

    # Without auto_bar1_parity: bar_align_beats=4 forces all loop_start_beat to mod 4 == 0
    res_off = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "build_off"),
        project_name="NoAutoBar1",
        slots=slots,
        tempo_bpm=116.0,
        auto_bar1_parity=False,
        strict_energy_floor=False,
    )
    assert round(res_off["slots"][1]["loop_start_beat"]) % 4 == 0

    # With auto_bar1_parity=True: every track lands its physical clip Beat-1 dead-on its true Bar-1 Beat-1 kick!
    res_on = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "build_on"),
        project_name="AutoBar1",
        slots=slots,
        tempo_bpm=116.0,
        auto_bar1_parity=True,
        strict_energy_floor=False,
    )
    assert _physical_start_step_mod4(res_on["slots"][0], 116.0) == 0
    assert _physical_start_step_mod4(res_on["slots"][1], 116.0) == 1
    assert _physical_start_step_mod4(res_on["slots"][2], 116.0) == 3
    assert "applied_bar_offset_beats" in res_on["slots"][1]["bar1_parity"]
    assert "applied_bar_offset_beats" in res_on["slots"][2]["bar1_parity"]


def test_per_slot_bar_offset_beats_auto_works_independently(tmp_path: Path):
    """Per-slot bar_offset_beats='auto' aligns a single slot onto its physical Beat-1 even when auto_bar1_parity=False."""
    tpl = write_minimal_template_als(tmp_path / "tpl2.als")
    pb = _write_bar_shifted_groove(tmp_path / "b_auto.wav", bpm=120.0, bars=24, beat1_phase_offset_beats=3)
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "build_slot_auto"),
        project_name="SlotAutoBar1",
        slots=[
            {
                "deck": "A",
                "label": "Single Auto Slot",
                "source_path": str(pb),
                "source_start_sec": 4.0,
                "native_bpm": 120.0,
                "duration_beats": 48.0,
                "overlap_from_prev": 0.0,
                "bar_offset_beats": "auto",
            }
        ],
        tempo_bpm=120.0,
        auto_bar1_parity=False,
        strict_energy_floor=False,
    )
    assert _physical_start_step_mod4(res["slots"][0], 120.0) == 3
    assert "applied_bar_offset_beats" in res["slots"][0]["bar1_parity"]
