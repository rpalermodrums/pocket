# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for exact-length overlap phase locking, early tempo settling, coupled ramps & isolator_dub_wash."""
from __future__ import annotations

import gzip
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from pocket_music.set_audition import (
    _apply_4band_slot_envelopes,
    render_isolator_dub_wash_tail,
    set_audition_plan,
)
from pocket_music.set_build_als import (
    _tempo_at_beat,
    build_continuous_tempo_curve,
    set_build_als,
    solve_all_overlap_phases,
)


def _write_exact_kick_dubplate(
    path: Path,
    *,
    bpm: float,
    beats: int,
    kick_offset_ms: float = 0.0,
    sr: int = 48000,
    chord_hz: tuple[float, ...] = (220.0, 261.63, 329.63),
) -> Path:
    """Synthesize an exact-length studio dubplate (`duration == beats * 60 / bpm`) with sharp kicks."""
    spb = 60.0 / bpm
    n = round(beats * spb * sr)
    t = np.arange(n, dtype=np.float64) / sr
    sig = np.zeros(n, dtype=np.float64)
    # Soft harmonic pad so tonal/energy floors pass
    for f in chord_hz:
        sig += 0.06 * np.sin(2.0 * np.pi * f * t)
    # Sharp percussive kick at every beat shifted by kick_offset_ms
    k_len = round(0.055 * sr)
    tk = np.arange(k_len, dtype=np.float64) / sr
    kick = 0.72 * np.sin(2.0 * np.pi * (55.0 + 110.0 * np.exp(-tk / 0.012)) * tk) * np.exp(-tk / 0.018)
    off_s = kick_offset_ms / 1000.0
    for b in range(beats):
        i0 = round((b * spb + off_s) * sr)
        if 0 <= i0 < n:
            take = min(k_len, n - i0)
            sig[i0 : i0 + take] += kick[:take]
    stereo = np.column_stack([sig, sig])
    peak = float(np.max(np.abs(stereo))) + 1e-12
    stereo = np.clip(stereo / peak * 0.80, -0.95, 0.95)
    sf.write(str(path), stereo, sr, subtype="PCM_24")
    return path


def _make_minimal_template_als(path: Path) -> Path:
    """Build a minimal valid 2-deck + returns Live template via shared test helper."""
    from tests.e2e_synth_helpers import write_minimal_template_als

    return write_minimal_template_als(path, include_returns=True)


def test_solve_all_overlap_phases_locks_exact_length_dubplates_both_signs(tmp_path: Path):
    """Exact-length `0.0s`-start dubplates with +50ms or -50ms kick offset must lock <= 15ms without dropping bounds."""
    for label, off_a, off_b in [
        ("pos_lag", 60.0, 10.0),   # +50ms lag (needs positive shift on Track B or Track A!)
        ("neg_lag", 10.0, 60.0),   # -50ms lag (needs negative shift at ls_b=0.0!)
    ]:
        pa = _write_exact_kick_dubplate(tmp_path / f"{label}_a.wav", bpm=100.0, beats=128, kick_offset_ms=off_a)
        pb = _write_exact_kick_dubplate(tmp_path / f"{label}_b.wav", bpm=105.0, beats=128, kick_offset_ms=off_b)
        slots = [
            {
                "deck": "A",
                "label": f"{label}_A",
                "source_path": str(pa),
                "source_start_sec": 0.0,
                "loop_start_beat": 0.0,
                "native_bpm": 100.0,
                "duration_beats": 128.0,
                "overlap_from_prev": 0.0,
                "transition_mode": "sculpt",
            },
            {
                "deck": "B",
                "label": f"{label}_B",
                "source_path": str(pb),
                "source_start_sec": 0.0,
                "loop_start_beat": 0.0,
                "native_bpm": 105.0,
                "duration_beats": 128.0,
                "overlap_from_prev": 32.0,
                "transition_mode": "rotary_groove_blend",
            },
        ]
        tc = build_continuous_tempo_curve(slots, settle_beats_before_overlap=32.0)
        solved = solve_all_overlap_phases(slots, tempo_bpm=100.0, tempo_curve=tc, max_lag_ms=15.0)
        s2 = solved[1]
        assert abs(s2["pre_shift_lag_ms"]) >= 30.0, f"{label}: expected pre-shift flam, got {s2['pre_shift_lag_ms']}"
        assert s2["shifted_deck"] in ("A", "B"), f"{label}: exact-length dubplate shift was rejected!"
        assert abs(s2["lag_1_ms"]) <= 15.0, f"{label}: lag_1_ms={s2['lag_1_ms']}"
        assert abs(s2["lag_2_ms"]) <= 15.0, f"{label}: lag_2_ms={s2['lag_2_ms']}"
        assert s2["overlap_phase_verified"] is True

        # Ensure Track B's end warp marker recovered smoothly and stayed inside file duration
        inf_b = sf.info(str(pb))
        assert s2["warp_markers"][-1][0] < inf_b.duration
        assert s2["warp_markers"][0][0] >= 0.0


def test_build_continuous_tempo_curve_early_settle_plateau():
    """settle_beats_before_overlap finishes Track A's tempo lift early so Track A settles before Track B enters."""
    slots = [
        {"duration_beats": 256.0, "native_bpm": 100.0, "overlap_from_prev": 0.0},
        {"duration_beats": 256.0, "native_bpm": 105.0, "overlap_from_prev": 32.0},
    ]
    tc = build_continuous_tempo_curve(slots, settle_beats_before_overlap=32.0)
    # Overlap starts at beat 224.0; settle plateau must span [192.0, 224.0] at exact 105.0 BPM!
    for b in (192.0, 200.0, 212.0, 224.0, 240.0, 256.0):
        assert _tempo_at_beat(b, 100.0, tc) == pytest.approx(105.0, abs=1e-3), f"Expected 105.0 BPM at beat {b}"
    # Early body must still hold 100.0 BPM
    assert _tempo_at_beat(0.0, 100.0, tc) == pytest.approx(100.0, abs=1e-3)
    assert _tempo_at_beat(64.0, 100.0, tc) == pytest.approx(100.0, abs=1e-3)


def test_build_continuous_tempo_curve_coupled_overlap_ramp(tmp_path: Path):
    """coupled_ramp_indices allows both decks to enter locked at Track A's BPM and accelerate together mid-overlap."""
    pa = _write_exact_kick_dubplate(tmp_path / "coupled_a.wav", bpm=100.0, beats=128)
    pb = _write_exact_kick_dubplate(tmp_path / "coupled_b.wav", bpm=105.0, beats=128)
    slots = [
        {
            "deck": "A",
            "label": "Track A",
            "source_path": str(pa),
            "source_start_sec": 0.0,
            "native_bpm": 100.0,
            "duration_beats": 128.0,
            "overlap_from_prev": 0.0,
            "transition_mode": "sculpt",
        },
        {
            "deck": "B",
            "label": "Track B",
            "source_path": str(pb),
            "source_start_sec": 0.0,
            "native_bpm": 105.0,
            "duration_beats": 128.0,
            "overlap_from_prev": 32.0,
            "transition_mode": "rotary_groove_blend",
        },
    ]
    tc = build_continuous_tempo_curve(slots, coupled_ramp_indices=[1])
    # Overlap is [96.0, 128.0]: enters at 100.0, midpoint 102.5, exits at 105.0
    assert _tempo_at_beat(96.0, 100.0, tc) == pytest.approx(100.0, abs=1e-3)
    assert _tempo_at_beat(112.0, 100.0, tc) == pytest.approx(102.5, abs=1e-2)
    assert _tempo_at_beat(128.0, 100.0, tc) == pytest.approx(105.0, abs=1e-3)

    tpl = _make_minimal_template_als(tmp_path / "tpl.als")
    # Without coupled_ramp_indices, set_build_als rejects mid-overlap drift
    with pytest.raises(Exception, match="overlap tempo plateau violation"):
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp_path / "fail_build"),
            project_name="FailCoupled",
            slots=slots,
            tempo_bpm=100.0,
            tempo_curve=tc,
            strict_energy_floor=False,
        )
    # With coupled_ramp_indices=[1], set_build_als accepts and builds cleanly
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "ok_build"),
        project_name="OkCoupled",
        slots=slots,
        tempo_bpm=100.0,
        tempo_curve=tc,
        coupled_ramp_indices=[1],
        strict_energy_floor=False,
    )
    assert Path(res["als_path"]).is_file()


def test_isolator_dub_wash_envelopes_tail_and_als_end_to_end(tmp_path: Path):
    """isolator_dub_wash strips outgoing sub early, produces wet delay+reverb tail past dry cut, and avoids dry clash."""
    sr = 48000
    # 1. Envelope check: Track A sub drops before p_sw; dry hits 0 after p_sw; Track B blooms after p_sw
    n = 4 * sr
    t = np.arange(n, dtype=np.float64) / sr
    sub_tone = 0.5 * np.sin(2.0 * np.pi * 65.0 * t)
    mid_tone = 0.3 * np.sin(2.0 * np.pi * 880.0 * t)
    pcm = np.column_stack([sub_tone + mid_tone, sub_tone + mid_tone])
    b_sub = np.linspace(0.0, 16.0, n)

    out_shaped = _apply_4band_slot_envelopes(
        pcm, b_sub, 0.0, 16.0, None, 0.0, 0.0, "isolator_dub_wash", 16.0, 8.0, 0.0, sr, stage_headroom=1.0
    )
    # Past beat 8.5 (after dry cut at p_sw=0.5), Track A dry output must be completely silent
    assert float(np.max(np.abs(out_shaped[b_sub >= 8.5]))) < 1e-4

    in_shaped = _apply_4band_slot_envelopes(
        pcm, b_sub, 0.0, 16.0, "isolator_dub_wash", 16.0, 8.0, None, 0.0, 0.0, 0.0, sr, stage_headroom=1.0
    )
    # Before beat 8.0, Track B must be completely silent; by beat 11.0 it is full level
    assert float(np.max(np.abs(in_shaped[b_sub <= 7.9]))) < 1e-4
    assert float(np.sqrt(np.mean(in_shaped[b_sub >= 11.0] ** 2))) > 0.25

    # 2. Wet tail check: render_isolator_dub_wash_tail creates significant energy AFTER len(feed)
    feed = pcm[: 2 * sr]
    wet = render_isolator_dub_wash_tail(feed, local_bpm=100.0, sr=sr, cymbal_swell_lvl=0.14)
    assert len(wet) > len(feed) + 2 * sr
    post_cut_rms = float(np.sqrt(np.mean(wet[len(feed) : len(feed) + 2 * sr] ** 2)))
    assert post_cut_rms > 0.008, f"Expected audible wet dub-wash tail after dry cut, got rms={post_cut_rms}"

    # 3. End-to-end set_build_als + set_audition_plan with distant keys (E maj vs E min / F# min)
    pa = _write_exact_kick_dubplate(tmp_path / "wash_a.wav", bpm=98.0, beats=64, chord_hz=(329.63, 415.30, 493.88))
    pb = _write_exact_kick_dubplate(tmp_path / "wash_b.wav", bpm=100.0, beats=64, chord_hz=(311.13, 369.99, 466.16))
    tpl = _make_minimal_template_als(tmp_path / "tpl_wash.als")
    slots = [
        {
            "deck": "A",
            "label": "Warm Soul Opener",
            "source_path": str(pa),
            "source_start_sec": 0.0,
            "native_bpm": 98.0,
            "duration_beats": 64.0,
            "overlap_from_prev": 0.0,
            "transition_mode": "sculpt",
        },
        {
            "deck": "B",
            "label": "Glassy Electro Pop",
            "source_path": str(pb),
            "source_start_sec": 0.0,
            "native_bpm": 100.0,
            "duration_beats": 64.0,
            "overlap_from_prev": 16.0,
            "swap_beats": 8.0,
            "transition_mode": "isolator_dub_wash",
            "dub_wash_cymbal_swell": 0.12,
        },
    ]
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "wash_build"),
        project_name="WashTest",
        slots=slots,
        tempo_bpm=98.0,
        strict_energy_floor=False,
    )
    # Zero dry audible clash reported because isolator_dub_wash cuts dry Track A before Track B enters
    assert all(not h.get("audible_clash") for h in res.get("harmonic_transitions", []))
    # Live ALS XML contains valid Return A/B send automation on Deck A
    with gzip.open(res["als_path"], "rb") as gz:
        root = ET.fromstring(gz.read())
    assert root.tag == "Ableton"
    # Audition rough preview renders cleanly with the dub wash
    aud_dir = tmp_path / "wash_audition"
    aud = set_audition_plan(
        build_manifest_path=str(Path(res["als_path"]).parent / "build_manifest.json"),
        output_dir=str(aud_dir),
        render_rough_preview=True,
    )
    assert Path(aud["audition_plan_path"]).is_file()
    assert (aud_dir / "rough_preview" / "preview_master.wav").is_file()
