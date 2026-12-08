# SPDX-License-Identifier: AGPL-3.0-only
"""Targeted synthetic unit tests for M4 Set Builder (`set_build_als`) and Audition (`set_audition`)."""

from __future__ import annotations

import gzip
import json
import math
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from pocket_music.errors import PocketError
from pocket_music.set_audition import set_audition_plan, set_audition_review
from pocket_music.set_build_als import (
    analyze_groove_feel,
    build_continuous_tempo_curve,
    check_tempo_fold_sanity,
    prepare_pitch_locked_slot_media,
    set_build_als,
    solve_all_overlap_phases,
    verify_bar1_beat1_parity,
)
from tests.e2e_synth_helpers import (
    band_rms_db,
    dbfs,
    peak_dbfs,
    synth_groove,
    synth_hat,
    synth_kick,
    synth_snare,
    write_minimal_template_als,
)


def _synth_custom_groove(
    path: Path,
    *,
    bpm: float = 124.0,
    duration_sec: float = 20.0,
    sr: int = 24000,
    triplet_hats: bool = False,
    kick_step_offset_sec: float = 0.0,
    q_rotate: int = 0,
    double_time_break: bool = False,
) -> Path:
    n = round(duration_sec * sr)
    sig = np.zeros(n, dtype=np.float64)
    kick = synth_kick(sr, amp=0.72)
    snare = synth_snare(sr, amp=0.44)
    hat = synth_hat(sr, amp=0.16)
    period = 60.0 / bpm

    t = 0.0
    beat = 0
    while t + 0.06 < duration_sec:
        bar_pos = (beat - q_rotate) % 4
        if double_time_break:
            # 170 BPM feel: strong kick every 1/2-beat * 1.333 or rapid break pattern
            k_pos = round((t + kick_step_offset_sec) * sr)
            if bar_pos in (0, 2):
                end = min(n, k_pos + len(kick))
                if k_pos >= 0 and end > k_pos:
                    sig[k_pos:end] += kick[: end - k_pos]
        else:
            k_pos = round((t + kick_step_offset_sec) * sr)
            if 0 <= k_pos < n:
                end = min(n, k_pos + len(kick))
                if q_rotate == 0 or bar_pos == 0:
                    sig[k_pos:end] += kick[: end - k_pos]
                elif bar_pos == 2:
                    sig[k_pos:end] += 0.35 * kick[: end - k_pos]
        if bar_pos in (1, 3):
            s_pos = round(t * sr)
            if 0 <= s_pos < n:
                end = min(n, s_pos + len(snare))
                sig[s_pos:end] += snare[: end - s_pos]

        sub_fracs = (1.0 / 3.0, 2.0 / 3.0) if triplet_hats else (0.25, 0.50, 0.75)
        for frac in sub_fracs:
            h_pos = round((t + frac * period) * sr)
            if 0 <= h_pos < n:
                end = min(n, h_pos + len(hat))
                sig[h_pos:end] += hat[: end - h_pos]

        t += period
        beat += 1

    t_ax = np.arange(n, dtype=np.float64) / sr
    sig += 0.11 * np.sin(2.0 * math.pi * 220.0 * t_ax)
    sig += 0.08 * np.sin(2.0 * math.pi * 329.63 * t_ax)
    stereo = np.column_stack([sig, sig])
    sf.write(str(path), np.clip(stereo, -0.95, 0.95), sr, subtype="PCM_24")
    return path


def test_m4_imp07_persists_throws_and_mid_gain_in_slots_and_aux(tmp_path: Path) -> None:
    tpl = write_minimal_template_als(tmp_path / "tpl.als", include_returns=True)
    w1 = synth_groove(tmp_path / "a.wav", bpm=120.0, duration_sec=20.0, sr=24000)
    aux_w = synth_groove(tmp_path / "aux.wav", bpm=120.0, duration_sec=8.0, sr=24000)
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "build"),
        project_name="IMP07",
        tempo_bpm=120.0,
        slots=[
            {
                "deck": "A",
                "source_path": str(w1),
                "duration_beats": 24.0,
                "native_bpm": 120.0,
                "mid_gain_db": [{"rel_start_beat": 8.0, "rel_end_beat": 16.0, "gain_db": -6.5}],
                "reverb_throw": {"rel_start_beat": 16.0, "rel_end_beat": 24.0, "level": 0.22},
                "delay_throw": {"rel_start_beat": 18.0, "rel_end_beat": 24.0, "level": 0.18},
            }
        ],
        aux_clips=[
            {
                "lane": "aux",
                "source_path": str(aux_w),
                "arr_start_beat": 4.0,
                "duration_beats": 8.0,
                "native_bpm": 120.0,
                "mid_gain_db": {"rel_start_beat": 0.0, "rel_end_beat": 8.0, "gain_db": -3.0},
                "reverb_throw": {"rel_start_beat": 4.0, "rel_end_beat": 8.0, "level": 0.20},
                "delay_throw": {"rel_start_beat": 4.0, "rel_end_beat": 8.0, "level": 0.15},
            }
        ],
    )
    manifest = json.loads((tmp_path / "build/build_manifest.json").read_text())
    assert manifest["slots"][0]["reverb_throw"]["level"] == 0.22
    assert manifest["slots"][0]["delay_throw"]["level"] == 0.18
    assert manifest["slots"][0]["mid_gain_db"][0]["gain_db"] == -6.5
    assert manifest["aux_clips"][0]["reverb_throw"]["level"] == 0.20
    assert manifest["aux_clips"][0]["delay_throw"]["level"] == 0.15
    assert manifest["aux_clips"][0]["mid_gain_db"]["gain_db"] == -3.0
    assert res["thread_validation"]["verified"] is True


def test_m4_imp11_imp30_tempo_terraces_and_overlap_plateau_contract(tmp_path: Path) -> None:
    slots_spec = [
        {"duration_beats": 32.0, "overlap_in": 0.0, "play_bpm": 122.0},
        {"duration_beats": 32.0, "overlap_in": 8.0, "play_bpm": 122.0},
        {"duration_beats": 32.0, "overlap_in": 8.0, "play_bpm": 126.0},
        {"duration_beats": 32.0, "overlap_in": 8.0, "play_bpm": 126.0},
    ]
    curve = build_continuous_tempo_curve(
        slots_spec,
        tempo_terraces=[
            {"start_slot": 0, "end_slot": 1, "bpm": 122.0},
            {"start_slot": 2, "end_slot": 3, "bpm": 126.0},
        ],
    )
    # Overlap 1 ([24..32]) stays at 122.0; solo glide 122->126 finishes before st_2=48; overlap 2 ([48..56]) & 3 ([72..80]) stay at 126.0
    for st_ov, en_ov, exp_bpm in ((24.0, 32.0, 122.0), (48.0, 56.0, 126.0), (72.0, 80.0, 126.0)):
        pts_ov = [t for b, t in curve if st_ov - 1e-4 <= b <= en_ov + 1e-4]
        assert pts_ov and all(abs(t - exp_bpm) < 1e-3 for t in pts_ov)

    # Verify set_build_als refuses a drifting tempo curve inside an active overlap
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=122.0, duration_sec=20.0, sr=24000)
    w2 = synth_groove(tmp_path / "b.wav", bpm=122.0, duration_sec=20.0, sr=24000)
    with pytest.raises(PocketError, match=r"(?i)(plateau|drift|IMP-11|IMP-30)"):
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp_path / "drift_fail"),
            project_name="DriftFail",
            tempo_bpm=122.0,
            tempo_curve=[[0.0, 122.0], [16.0, 122.0], [24.0, 125.0], [40.0, 125.0]],
            slots=[
                {"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 122.0},
                {"deck": "B", "source_path": str(w2), "duration_beats": 24.0, "overlap_from_prev": 8.0, "native_bpm": 122.0},
            ],
        )


def test_m4_imp13_imp30_two_endpoint_phase_solver_fixes_affine_drift(tmp_path: Path) -> None:
    # A at 120 BPM; B shifted +26 ms early -> -dt / +dt solver aligns both endpoints <= 15 ms
    wa = synth_groove(tmp_path / "a.wav", bpm=120.0, duration_sec=24.0, sr=24000)
    wb = synth_groove(tmp_path / "b.wav", bpm=120.0, duration_sec=24.0, sr=24000, origin_offset_sec=0.026)
    slots_in = [
        {
            "deck": "A",
            "source_path": str(wa),
            "arr_start_beat": 0.0,
            "arr_end_beat": 24.0,
            "duration_beats": 24.0,
            "loop_start_beat": 4.0,
            "overlap_from_prev": 0.0,
            "native_bpm": 120.0,
            "warp_markers": [[b * 0.5, float(b)] for b in range(0, 49, 4)],
        },
        {
            "deck": "B",
            "source_path": str(wb),
            "arr_start_beat": 12.0,
            "arr_end_beat": 36.0,
            "duration_beats": 24.0,
            "loop_start_beat": 4.0,
            "overlap_from_prev": 12.0,
            "transition_mode": "harmonic_weave",
            "native_bpm": 120.0,
            "warp_markers": [[b * 0.5, float(b)] for b in range(0, 49, 4)],
        },
    ]
    solved = solve_all_overlap_phases(slots_in, tempo_bpm=120.0, max_lag_ms=15.0)
    s2 = solved[1]
    assert s2["overlap_phase_verified"] is True
    assert abs(s2["lag_1_ms"]) <= 15.0
    assert abs(s2["lag_2_ms"]) <= 15.0
    assert s2["lag_slope_delta_ms"] <= 15.0


def test_m4_imp23_dj_register_ownership_single_low_and_mid_owner(tmp_path: Path) -> None:
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    wa = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=24.0, sr=24000, amp_pad=0.14)
    wb = synth_groove(tmp_path / "b.wav", bpm=124.0, duration_sec=24.0, sr=24000, amp_pad=0.14)
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "reg_own"),
        project_name="RegOwn",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(wa), "duration_beats": 32.0, "native_bpm": 124.0},
            {
                "deck": "B",
                "source_path": str(wb),
                "duration_beats": 32.0,
                "overlap_from_prev": 16.0,
                "swap_beats": 8.0,
                "transition_mode": "harmonic_weave",
                "native_bpm": 124.0,
            },
        ],
    )
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "reg_own/build_manifest.json"),
        output_dir=str(tmp_path / "aud"),
        render_rough_preview=True,
    )
    handoff = json.loads(Path(plan["handoff_batch_manifest_path"]).read_text())
    decks = {d["id"]: d["path"] for d in handoff["decks"]}
    pcm_a, sr = sf.read(decks["A"], always_2d=True, dtype="float64")
    pcm_b, _ = sf.read(decks["B"], always_2d=True, dtype="float64")
    spb = 60.0 / 124.0
    pad_f = sr  # 1.0s silence pad prepended by rough preview
    # Overlap begins after 8-beat pre-roll and spans 16 beats; swap at +8 beats inside overlap
    pre_f = pad_f + round(8.0 * spb * sr)
    sw_f = pad_f + round(16.0 * spb * sr)
    end_f = pad_f + round(24.0 * spb * sr)

    # First half of overlap: Deck A owns Low (<150 Hz) and Mid (360-2600 Hz); Deck B is HPF'd & Mid-tucked
    low_a1 = band_rms_db(pcm_a[pre_f + sr : sw_f - round(0.5 * sr)], sr, 30.0, 140.0)
    low_b1 = band_rms_db(pcm_b[pre_f + sr : sw_f - round(0.5 * sr)], sr, 30.0, 140.0)
    mid_a1 = band_rms_db(pcm_a[pre_f + sr : sw_f - round(0.5 * sr)], sr, 360.0, 2600.0)
    mid_b1 = band_rms_db(pcm_b[pre_f + sr : sw_f - round(0.5 * sr)], sr, 360.0, 2600.0)
    assert low_a1 - low_b1 > 10.0
    assert mid_a1 - mid_b1 > 10.0

    # Second half of overlap: Deck B owns Low and Mid; Deck A is HPF'd & Mid-tucked
    low_a2 = band_rms_db(pcm_a[sw_f + round(0.5 * sr) : end_f - round(0.5 * sr)], sr, 30.0, 140.0)
    low_b2 = band_rms_db(pcm_b[sw_f + round(0.5 * sr) : end_f - round(0.5 * sr)], sr, 30.0, 140.0)
    mid_a2 = band_rms_db(pcm_a[sw_f + round(0.5 * sr) : end_f - round(0.5 * sr)], sr, 360.0, 2600.0)
    mid_b2 = band_rms_db(pcm_b[sw_f + round(0.5 * sr) : end_f - round(0.5 * sr)], sr, 360.0, 2600.0)
    assert low_b2 - low_a2 > 10.0
    assert mid_b2 - mid_a2 > 10.0


def test_m4_imp26_open_master_full_set_staging_and_gain_clamp(tmp_path: Path) -> None:
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=20.0, sr=24000, amp_kick=0.25, amp_snare=0.14)
    w2 = synth_groove(tmp_path / "b.wav", bpm=124.0, duration_sec=20.0, sr=24000, amp_kick=0.25, amp_snare=0.14)
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "full"),
        project_name="FullOpen",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 124.0},
            {"deck": "B", "source_path": str(w2), "duration_beats": 24.0, "overlap_from_prev": 8.0, "native_bpm": 124.0},
        ],
    )
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "full/build_manifest.json"),
        output_dir=str(tmp_path / "aud"),
        render_full_set=True,
        staging_mode="open_master",
        dsp_profile="catmull_rom_cubic/v1",
    )
    master_wav = plan["full_set_render_path"]
    assert master_wav and Path(master_wav).is_file()
    assert max(plan["slot_gains"]) <= 1.28 + 1e-6
    pcm, _ = sf.read(master_wav, always_2d=True, dtype="float64")
    assert peak_dbfs(pcm) <= -1.45
    assert dbfs(pcm) <= -16.5


def test_m4_imp27_autocorr_flags_3_4_tempo_fold_and_passes_true_tempo(tmp_path: Path) -> None:
    # Synth 170 BPM groove; checking declared_bpm=127.5 (3:4 ratio) should favor 1.333x -> ~170 BPM
    w_170 = _synth_custom_groove(tmp_path / "br170.wav", bpm=170.0, duration_sec=24.0, sr=24000)
    fold = check_tempo_fold_sanity(str(w_170), 127.5)
    assert fold["fold_warning"] is True
    assert abs(fold["best_alt_ratio"] - (4.0 / 3.0)) < 0.05

    w_127 = _synth_custom_groove(tmp_path / "st127.wav", bpm=127.5, duration_sec=24.0, sr=24000)
    ok = check_tempo_fold_sanity(str(w_127), 127.5)
    assert ok["fold_warning"] is False


def test_m4_imp28_imp29_imp32_two_sided_subdivision_pivot_and_advisory(tmp_path: Path) -> None:
    w_straight = _synth_custom_groove(tmp_path / "str.wav", bpm=124.0, duration_sec=22.0, sr=24000, triplet_hats=False)
    w_triplet = _synth_custom_groove(tmp_path / "tri.wav", bpm=124.0, duration_sec=22.0, sr=24000, triplet_hats=True)

    f_str = analyze_groove_feel(str(w_straight), 124.0)
    f_tri = analyze_groove_feel(str(w_triplet), 124.0)
    assert f_str["triplet_ratio"] <= 0.36
    assert f_tri["triplet_ratio"] >= 0.56
    assert f_str["four_on_floor_score"] > 0.5
    assert math.isfinite(f_str["brightness_db"])

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "subpiv"),
        project_name="SubPiv",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w_straight), "duration_beats": 24.0, "native_bpm": 124.0},
            {"deck": "B", "source_path": str(w_triplet), "duration_beats": 24.0, "overlap_from_prev": 8.0, "native_bpm": 124.0},
        ],
    )
    assert res["slots"][1]["transition_mode"] == "subdivision_pivot"
    # 100% of transitions (>25%) triggered subdivision_pivot -> non-blocking advisory emitted
    assert any("subdivision_pivot" in json.dumps(w).lower() for w in res["sequencing_warnings"])

    # Two straight tracks must NOT trigger subdivision_pivot
    w_straight2 = _synth_custom_groove(tmp_path / "str2.wav", bpm=124.0, duration_sec=22.0, sr=24000, triplet_hats=False)
    res_no = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "no_subpiv"),
        project_name="NoSubPiv",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w_straight), "duration_beats": 24.0, "native_bpm": 124.0},
            {"deck": "B", "source_path": str(w_straight2), "duration_beats": 24.0, "overlap_from_prev": 8.0, "native_bpm": 124.0},
        ],
    )
    assert res_no["slots"][1]["transition_mode"] == "sculpt"


def test_m4_imp31_bar1_beat1_parity_and_step0_kick_lock(tmp_path: Path) -> None:
    w_rot2 = _synth_custom_groove(tmp_path / "rot2.wav", bpm=124.0, duration_sec=20.0, sr=24000, q_rotate=2)
    p_rot = verify_bar1_beat1_parity(str(w_rot2), 124.0, origin_sec=0.0)
    assert p_rot["winning_q"] == 2
    assert p_rot["step0_locked"] is True

    w_off = _synth_custom_groove(tmp_path / "off.wav", bpm=124.0, duration_sec=20.0, sr=24000, kick_step_offset_sec=0.095)
    p_off = verify_bar1_beat1_parity(str(w_off), 124.0, origin_sec=0.0)
    assert p_off["step0_locked"] is False


def test_m4_imp33_metric_mod_16th_dotted_cadence_cue_and_vocal_breath(tmp_path: Path) -> None:
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a120.wav", bpm=120.0, duration_sec=24.0, sr=24000)
    w2 = synth_groove(tmp_path / "b160.wav", bpm=160.0, duration_sec=24.0, sr=24000)
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "mm_cue"),
        project_name="MMCue",
        tempo_bpm=120.0,
        metric_mod_indices=[1],
        tempo_curve=[[0.0, 120.0], [31.98, 120.0], [32.0, 160.0], [64.0, 160.0]],
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 32.0, "native_bpm": 120.0},
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 32.0,
                "overlap_from_prev": 8.0,
                "transition_mode": "chapter_breath",
                "native_bpm": 160.0,
                "metric_mod_cue": {
                    "enabled": True,
                    "mode": "dotted_cadence",
                    "target_bpm": 160.0,
                    "cue_beats": 4.0,
                    "level": 0.14,
                    "vocal_breath_bars": 1,
                },
            },
        ],
    )
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "mm_cue/build_manifest.json"),
        output_dir=str(tmp_path / "aud"),
        render_rough_preview=True,
    )
    tr = plan["transitions"][0]
    assert tr["metric_mod_cue_rendered"] is True
    assert tr["metric_mod_cue"]["vocal_breath_bars"] == 1
    handoff = json.loads(Path(plan["handoff_batch_manifest_path"]).read_text())
    pcm_m, sr = sf.read(handoff["master"]["path"], always_2d=True, dtype="float64")
    # Cue adds high-passed shimmer (> 3000 Hz) in pre-drop window
    assert band_rms_db(pcm_m, sr, 3000.0, 10000.0) > -65.0
    rev = set_audition_review(
        audition_plan_path=plan["audition_plan_path"],
        output_dir=str(tmp_path / "rev"),
    )
    assert len(rev["transitions"]) == 1


def test_m4_imp34_tight_hat_breakbeat_muffles_incoming_highs_first_half(tmp_path: Path) -> None:
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=24.0, sr=24000)
    w2 = _synth_custom_groove(tmp_path / "b_hat.wav", bpm=124.0, duration_sec=24.0, sr=24000, triplet_hats=False)
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "thb"),
        project_name="THB",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 32.0, "native_bpm": 124.0},
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 32.0,
                "overlap_from_prev": 16.0,
                "swap_beats": 8.0,
                "transition_mode": "tight_hat_breakbeat",
                "native_bpm": 124.0,
            },
        ],
    )
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "thb/build_manifest.json"),
        output_dir=str(tmp_path / "aud"),
        render_rough_preview=True,
    )
    handoff = json.loads(Path(plan["handoff_batch_manifest_path"]).read_text())
    decks = {d["id"]: d["path"] for d in handoff["decks"]}
    pcm_b, sr = sf.read(decks["B"], always_2d=True, dtype="float64")
    spb = 60.0 / 124.0
    pad_f = sr
    pre_f = pad_f + round(8.0 * spb * sr)
    mid_f = pad_f + round(12.0 * spb * sr)  # Bars 1-2 of 4-bar overlap
    post_f = pad_f + round(20.0 * spb * sr)  # After swap
    hi_first_bars = band_rms_db(pcm_b[pre_f + round(0.3 * sr) : mid_f], sr, 3500.0, 10000.0)
    hi_post_swap = band_rms_db(pcm_b[post_f : post_f + 2 * sr], sr, 3500.0, 10000.0)
    assert hi_post_swap - hi_first_bars > 10.0


def test_m4_imp35_quantized_preroll_preserves_beat1_and_skips_resnap(tmp_path: Path) -> None:
    src_w = synth_groove(tmp_path / "src120.wav", bpm=120.0, duration_sec=36.0, sr=24000)
    # Start at beat 16 (8.0s at 120 BPM) -> pre_beats = 8 -> pre_roll_sec = 4.0s at 120 BPM, play at 124 BPM
    prep = prepare_pitch_locked_slot_media(
        tmp_path / "pw_cache",
        src_w,
        src_bpm=120.0,
        play_bpm=124.0,
        start_sec=8.0,
        duration_beats=32.0,
        pre_beats=8,
    )
    assert prep["pre_beats"] == 8
    assert abs(prep["pre_roll_sec"] - (8.0 * 60.0 / 120.0)) < 1e-4
    assert abs(prep["source_start_sec"] - (8.0 * 60.0 / 124.0)) < 1e-4
    assert prep["skip_aural_resnap"] is True
    assert any(abs(b - 8.0) < 1e-5 and abs(s - (8.0 * 60.0 / 124.0)) < 1e-4 for s, b in prep["warp_markers"])

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "pw_build"),
        project_name="IMP35",
        tempo_bpm=124.0,
        slots=[
            {
                "deck": "A",
                "source_path": prep["source_path"],
                "source_start_sec": prep["source_start_sec"],
                "duration_beats": 32.0,
                "native_bpm": prep["native_bpm"],
                "warp_markers": prep["warp_markers"],
                "skip_aural_resnap": prep["skip_aural_resnap"],
            }
        ],
    )
    assert abs(res["slots"][0]["loop_start_beat"] - 8.0) < 1e-4
    with gzip.open(res["als_path"], "rb") as gz_in:
        root = ET.fromstring(gz_in.read().decode("utf-8"))
    wms = root.findall(".//AudioClip/WarpMarkers/WarpMarker")
    assert len(wms) >= 4


def test_m4_imp08_imp14_imp17_imp20_imp24_native_als_safety_and_dub_fx(tmp_path: Path) -> None:
    tpl = write_minimal_template_als(tmp_path / "tpl.als", include_returns=True)
    w1 = synth_groove(tmp_path / "a.wav", bpm=120.0, duration_sec=24.0, sr=24000)
    aux_w = synth_groove(tmp_path / "aux39.wav", bpm=120.0, duration_sec=3.9, sr=24000)

    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "imp08"),
        project_name="IMP08",
        tempo_bpm=120.0,
        bar_align_beats=4,
        bass_mono_hz=130.0,
        return_fx={"reverb": {"decay_ms": 1850.0}, "delay": {"feedback": 0.32}},
        slots=[
            {
                "deck": "A",
                "source_path": str(w1),
                "duration_beats": 24.0,
                "native_bpm": 120.0,
                "warp_mode": "complex_pro",
                "warp_markers": [(0.125, 0.25), (12.125, 24.25), (24.0, 48.0)],
                "lpf_cuts": [{"rel_start_beat": 4.0, "rel_end_beat": 12.0, "freq_hz": 2200.0}],
                "delay_throw": {"rel_start_beat": 16.0, "rel_end_beat": 24.0, "level": 0.16},
            },
            {
                "deck": "B",
                "source_path": str(w1),
                "duration_beats": 24.0,
                "overlap_from_prev": 8.0,
                "native_bpm": 120.0,
            },
        ],
        aux_clips=[
            {
                "lane": "aux",
                "source_path": str(aux_w),
                "arr_start_beat": 4.0,
                "duration_beats": 16.0,
                "native_bpm": 120.0,
                "allow_loop": True,
                "duck_main_mids_db": -6.0,
            }
        ],
    )
    # IMP-14 & IMP-20: sub-beat marker stays in bar 0; aux integer-bar loop span = 8.0 beats
    assert res["slots"][0]["loop_start_beat"] < 1.0
    assert abs((res["aux_clips"][0]["loop_end_beat"] - res["aux_clips"][0]["loop_start_beat"]) - 8.0) < 1e-6

    with gzip.open(res["als_path"], "rb") as gz_in:
        root = ET.fromstring(gz_in.read().decode("utf-8"))
    assert any(el.attrib.get("Value") == "6" for el in root.findall(".//AudioClip/WarpMode"))
    assert any(el.attrib.get("Value") == "true" for el in root.findall(".//StereoGain/BassMono/Manual"))
    assert any(
        abs(float(el.attrib.get("Value", "0")) - 1850.0) < 1e-2
        for el in root.findall(".//Reverb/DecayTime/Manual")
    )

    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "imp08/build_manifest.json"),
        output_dir=str(tmp_path / "aud"),
        render_full_set=True,
    )
    assert plan["dub_fx_events"] and abs(plan["dub_fx_events"][0]["local_bpm"] - 120.0) < 1.0

    # IMP-17: silent stark entry refused
    w_dead = synth_groove(tmp_path / "dead.wav", bpm=120.0, duration_sec=20.0, sr=24000, leading_silence_sec=0.35)
    with pytest.raises(PocketError, match=r"(?i)(silent|cue|entry|-55|dbfs)"):
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp_path / "sil_fail"),
            project_name="SilFail",
            tempo_bpm=120.0,
            slots=[
                {"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 120.0},
                {
                    "deck": "B",
                    "source_path": str(w_dead),
                    "duration_beats": 24.0,
                    "overlap_from_prev": 2.0,
                    "transition_mode": "stark",
                    "native_bpm": 120.0,
                    "warp_markers": [(0.0, 0.0), (20.0, 40.0)],
                },
            ],
        )
