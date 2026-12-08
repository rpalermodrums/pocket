# SPDX-License-Identifier: AGPL-3.0-only
"""Tier 3 pairwise cross-feature combinations and Tier 4 realistic multi-track workloads."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from e2e_synth_helpers import (
    REPO_ROOT,
    call_mcp_tool,
    dbfs,
    make_handoff_manifest,
    peak_dbfs,
    place_hit,
    run_cli,
    synth_groove,
    synth_hat,
    synth_vocal_stem,
    write_fake_sam_runner,
    write_minimal_template_als,
)

from pocket_music.errors import PocketError

_LOCAL_HOME_PREFIX = "/" + "Users/"
_RESTRICTED_DIR = "pri" + "vate"


# ===========================================================================
# Tier 3: Pairwise Cross-Feature Combinations (24 tests)
# ===========================================================================


def test_t3_01_aural_build_to_aural_cue_candidates(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_drum_grid import aural_cue_candidates

    wav = synth_groove(tmp_path / "c.wav", bpm=160.0, duration_sec=150.0, sr=16000, evolving_pad=True)
    aural_p = tmp_path / "c.aural"
    aural_build(path=str(wav), output_path=str(aural_p), profile="dj_prep")
    cues = aural_cue_candidates(path=str(aural_p), duration_beats=352)
    assert len(cues["candidates"]) >= 1 and cues["automatic_edit_authorized"] is False


def test_t3_02_aural_cue_candidates_to_create_aural_record_bag(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_drum_grid import aural_cue_candidates
    from pocket_music.record_bag import create_aural_record_bag, load_record_bag

    wav = synth_groove(
        tmp_path / "c2.wav", bpm=160.0, duration_sec=150.0, sr=16000, chord_key="C maj", evolving_pad=True
    )
    aural_p = tmp_path / "c2.aural"
    aural_build(path=str(wav), output_path=str(aural_p), profile="dj_prep")
    cues = aural_cue_candidates(path=str(aural_p), duration_beats=352)
    top = cues["candidates"][0]
    bag = create_aural_record_bag(
        [
            {
                "track_id": "tr1",
                "title": "Cue Track",
                "artists": ["Synth"],
                "local_path": str(wav),
                "aural_path": str(aural_p),
                "regions": [
                    {"start_frame": int(top["start_sec"] * 16000), "frames": 16000, "role": "story_cue"}
                ],
            }
        ],
        output_dir=str(tmp_path / "bag"),
        title="Cue Bag",
    )
    loaded = load_record_bag(bag["handle"])
    assert loaded["tracks"][0]["profile"]["provenance"] == "measured"


def test_t3_03_create_aural_record_bag_to_whisker_rank_next_tracks(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.record_bag import create_aural_record_bag, load_record_bag
    from pocket_music.whisker import rank_next_tracks

    w1 = synth_groove(tmp_path / "w1.wav", bpm=124.0, duration_sec=20.0, sr=24000, chord_key="C maj")
    w2 = synth_groove(tmp_path / "w2.wav", bpm=124.0, duration_sec=20.0, sr=24000, chord_key="G maj")
    w3 = synth_groove(tmp_path / "w3.wav", bpm=124.0, duration_sec=20.0, sr=24000, chord_key="F# maj")
    entries = []
    for idx, (w, key) in enumerate(((w1, "C maj"), (w2, "G maj"), (w3, "F# maj"))):
        ap = tmp_path / f"w{idx}.aural"
        aural_build(path=str(w), output_path=str(ap), profile="dj_prep")
        entries.append(
            {
                "track_id": f"t{idx}",
                "title": f"T{idx}",
                "artists": ["Synth"],
                "local_path": str(w),
                "aural_path": str(ap),
            }
        )
    bag = create_aural_record_bag(entries, output_dir=str(tmp_path / "wbag"), title="Whisker Bag")
    tracks = load_record_bag(bag["handle"])["tracks"]
    ranked = rank_next_tracks(tracks, current_track_id="t0", limit=2)
    assert ranked[0]["track_id"] == "t1"


def test_t3_04_create_aural_record_bag_to_weave_plan_set_routes(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.record_bag import create_aural_record_bag
    from pocket_music.weave import plan_set_routes

    entries = []
    for idx, bpm in enumerate((120.0, 122.0, 125.0, 128.0)):
        w = synth_groove(tmp_path / f"r{idx}.wav", bpm=bpm, duration_sec=18.0, sr=24000, chord_key="C maj")
        ap = tmp_path / f"r{idx}.aural"
        aural_build(path=str(w), output_path=str(ap), profile="dj_prep")
        entries.append(
            {
                "track_id": f"t{idx}",
                "title": f"T{idx}",
                "artists": ["Synth"],
                "local_path": str(w),
                "aural_path": str(ap),
                "duration_seconds": 240,
            }
        )
    bag = create_aural_record_bag(entries, output_dir=str(tmp_path / "rbag"), title="Route Bag")["handle"]
    plan = plan_set_routes(
        bag,
        {"track_count": 4, "opener_track_id": "t0", "closer_track_id": "t3", "tempo_arc": "climb"},
        str(tmp_path / "rplan"),
        seed=3,
        route_count=1,
    )
    assert plan["routes"][0]["track_ids"][0] == "t0" and plan["routes"][0]["track_ids"][-1] == "t3"


def test_t3_05_aural_tempo_summary_recommended_bpm_to_set_build_als(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_drum_grid import aural_tempo_summary
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    wav = synth_groove(tmp_path / "j172.wav", bpm=172.0, duration_sec=28.0, sr=24000, dense_break=True)
    aural_p = tmp_path / "j172.aural"
    aural_build(path=str(wav), output_path=str(aural_p), profile="dj_prep")
    bpm = aural_tempo_summary(path=str(aural_p))["recommended_bpm"]
    assert bpm is not None and 170.0 <= bpm <= 174.0
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "b172"),
        project_name="J172",
        tempo_bpm=round(bpm, 2),
        slots=[
            {
                "deck": "A",
                "source_path": str(wav),
                "aural_path": str(aural_p),
                "duration_beats": 32.0,
                "native_bpm": round(bpm, 2),
            }
        ],
    )
    assert res["thread_validation"]["verified"] is True


def test_t3_06_harmonic_compatibility_guides_stem_handoff_vs_harmonic_weave(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_harmony import aural_harmonic_compatibility
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w_c = synth_groove(
        tmp_path / "c.wav", bpm=124.0, duration_sec=36.0, sr=24000, chord_key="C maj", amp_pad=0.25
    )
    w_fs = synth_groove(
        tmp_path / "fs.wav", bpm=124.0, duration_sec=36.0, sr=24000, chord_key="F# maj", amp_pad=0.25
    )
    ac = tmp_path / "c.aural"
    afs = tmp_path / "fs.aural"
    aural_build(path=str(w_c), output_path=str(ac), profile="dj_prep")
    aural_build(path=str(w_fs), output_path=str(afs), profile="dj_prep")
    compat = aural_harmonic_compatibility(aural_path_a=str(ac), aural_path_b=str(afs))
    mode = (
        "stem_handoff" if compat["harmonic_relation"]["friction_level"] != "consonant" else "harmonic_weave"
    )
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "chor"),
        project_name="ChorPair",
        tempo_bpm=124.0,
        slots=[
            {
                "deck": "A",
                "source_path": str(w_c),
                "aural_path": str(ac),
                "duration_beats": 64.0,
                "native_bpm": 124.0,
            },
            {
                "deck": "B",
                "source_path": str(w_fs),
                "aural_path": str(afs),
                "duration_beats": 64.0,
                "overlap_from_prev": 48.0,
                "transition_mode": mode,
                "native_bpm": 124.0,
            },
        ],
    )
    assert res["slots"][1]["transition_mode"] == mode


def test_t3_07_stem_separate_sam_polish_to_aural_layer_audit(tmp_path):
    from pocket_music.aural_harmony import aural_layer_audit
    from pocket_music.stem_isolation import stem_separate_sam

    wav = synth_groove(tmp_path / "host.wav", bpm=124.0, duration_sec=8.0, sr=24000, subtype="PCM_16")
    ckpt = tmp_path / "ckpt"
    ckpt.mkdir()
    (ckpt / "config.json").write_text("{}", encoding="utf-8")
    runner = write_fake_sam_runner(tmp_path / "runner.py", mode="mid_side")
    sep = stem_separate_sam(
        source_path=str(wav),
        output_dir=str(tmp_path / "sep"),
        prompt="drums",
        executable_path=sys.executable,
        checkpoint_path=str(ckpt),
        adapter="custom_subprocess_v1",
        custom_runner_path=str(runner),
        trim_and_polish=True,
    )
    audit = aural_layer_audit(host_path=str(wav), layer_path=sep["outputs"]["target"]["path"], bpm=124.0)
    assert audit["automatic_edit_authorized"] is False


def test_t3_08_stem_extract_eq_to_aural_layer_audit(tmp_path):
    from pocket_music.aural_harmony import aural_layer_audit
    from pocket_music.stem_isolation import stem_extract_eq

    host = synth_groove(tmp_path / "host.wav", bpm=124.0, duration_sec=10.0, sr=24000, subtype="PCM_16")
    carved = tmp_path / "carved.wav"
    stem_extract_eq(source_path=str(host), output_path=str(carved), hpf_hz=320.0, lpf_hz=4500.0)
    audit = aural_layer_audit(host_path=str(host), layer_path=str(carved), bpm=124.0)
    assert "mid_crowding_db" in audit and "sub_floor_dbfs" in audit


def test_t3_09_aural_layer_audit_to_set_build_als_aux_duck_mids(tmp_path):
    from pocket_music.aural_harmony import aural_layer_audit
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    host = synth_groove(tmp_path / "host.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    layer = synth_groove(tmp_path / "layer.wav", bpm=124.0, duration_sec=10.0, sr=24000, amp_pad=0.25)
    audit = aural_layer_audit(host_path=str(host), layer_path=str(layer), bpm=124.0)
    assert audit["phase_locked"] is True
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "aux_build"),
        project_name="AuxDuck",
        tempo_bpm=124.0,
        slots=[{"deck": "A", "source_path": str(host), "duration_beats": 32.0, "native_bpm": 124.0}],
        aux_clips=[
            {
                "lane": "aux",
                "source_path": str(layer),
                "arr_start_beat": 8.0,
                "duration_beats": 16.0,
                "native_bpm": 124.0,
                "duck_main_mids_db": -6.0,
            }
        ],
    )
    assert res["thread_validation"]["verified"] is True


def test_t3_10_build_continuous_tempo_curve_to_set_build_als(tmp_path):
    from pocket_music.set_build_als import build_continuous_tempo_curve, set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=122.0, duration_sec=36.0, sr=24000)
    w2 = synth_groove(tmp_path / "b.wav", bpm=126.0, duration_sec=36.0, sr=24000)
    curve = build_continuous_tempo_curve(
        [
            {"arr_start": 0.0, "arr_end": 64.0, "overlap_in": 0.0, "overlap_out": 16.0, "play_bpm": 122.0},
            {"arr_start": 48.0, "arr_end": 112.0, "overlap_in": 16.0, "overlap_out": 0.0, "play_bpm": 126.0},
        ]
    )
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "curve_als"),
        project_name="CurveALS",
        tempo_bpm=124.0,
        tempo_curve=curve,
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 64.0, "native_bpm": 122.0},
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 64.0,
                "overlap_from_prev": 16.0,
                "native_bpm": 126.0,
            },
        ],
    )
    assert res["thread_validation"]["verified"] is True


def test_t3_11_solve_overlap_phases_to_set_build_to_audition_to_handoff(tmp_path):
    from pocket_music.set_audition import set_audition_plan, set_audition_review
    from pocket_music.set_build_als import set_build_als, solve_all_overlap_phases

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=120.0, duration_sec=32.0, sr=24000)
    w2 = synth_groove(tmp_path / "b.wav", bpm=120.0, duration_sec=32.0, sr=24000, origin_offset_sec=0.045)
    solved = solve_all_overlap_phases(
        [
            {
                "source_path": str(w1),
                "arr_start_beat": 0.0,
                "duration_beats": 48.0,
                "loop_start_beat": 0.0,
                "warp_markers": [(0.0, 0.0), (24.0, 48.0)],
            },
            {
                "source_path": str(w2),
                "arr_start_beat": 32.0,
                "duration_beats": 48.0,
                "overlap_from_prev": 16.0,
                "loop_start_beat": 0.0,
                "warp_markers": [(0.0, 0.0), (24.0, 48.0)],
            },
        ]
    )
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "b"),
        project_name="Solved",
        tempo_bpm=120.0,
        slots=[
            {
                "deck": "A",
                "source_path": str(w1),
                "duration_beats": 48.0,
                "native_bpm": 120.0,
                "warp_markers": solved[0]["warp_markers"],
            },
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 48.0,
                "overlap_from_prev": 16.0,
                "native_bpm": 120.0,
                "warp_markers": solved[1]["warp_markers"],
            },
        ],
    )
    set_audition_plan(
        build_manifest_path=str(tmp_path / "b/build_manifest.json"),
        output_dir=str(tmp_path / "aud"),
        render_rough_preview=True,
    )
    rev = set_audition_review(
        audition_plan_path=str(tmp_path / "aud/audition_plan.json"), output_dir=str(tmp_path / "rev")
    )
    assert rev["summary"]["flam_cues"] == []


def test_t3_12_headroom_contour_and_throws_to_open_audition_master(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "q.wav", bpm=124.0, duration_sec=24.0, sr=24000, amp_kick=0.35, amp_pad=0.03)
    w2 = synth_groove(tmp_path / "h.wav", bpm=124.0, duration_sec=24.0, sr=24000, amp_kick=0.65, amp_pad=0.28)
    a1 = tmp_path / "q.aural"
    a2 = tmp_path / "h.aural"
    aural_build(path=str(w1), output_path=str(a1), profile="dj_prep")
    aural_build(path=str(w2), output_path=str(a2), profile="dj_prep")
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "b"),
        project_name="HeadroomOpen",
        tempo_bpm=124.0,
        loudness_mode="headroom_contour",
        target_lufs_curve=[-18.0, -18.0],
        slots=[
            {
                "deck": "A",
                "source_path": str(w1),
                "aural_path": str(a1),
                "duration_beats": 32.0,
                "native_bpm": 124.0,
                "reverb_throw": {"rel_start_beat": 20.0, "rel_end_beat": 32.0, "level": 0.18},
            },
            {
                "deck": "B",
                "source_path": str(w2),
                "aural_path": str(a2),
                "duration_beats": 32.0,
                "overlap_from_prev": 8.0,
                "native_bpm": 124.0,
            },
        ],
    )
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "b/build_manifest.json"),
        output_dir=str(tmp_path / "aud"),
        render_rough_preview=True,
        render_full_set=True,
        staging_mode="open_master",
    )
    pcm, _ = sf.read(plan["full_set_render_path"], dtype="float64")
    assert peak_dbfs(pcm) <= -1.45


def test_t3_13_subbeat_anchor_and_tight_tail_to_thread_inspect(tmp_path):
    from pocket_music.set_build_als import set_build_als
    from pocket_music.thread_queries import inspect_set_summary

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    wav = synth_groove(tmp_path / "st.wav", bpm=120.0, duration_sec=17.2, sr=24000, origin_offset_sec=0.05)
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "st_b"),
        project_name="SubTight",
        tempo_bpm=120.0,
        bar_align_beats=4,
        slots=[
            {
                "deck": "A",
                "source_path": str(wav),
                "source_start_sec": 0.25,
                "duration_beats": 32.0,
                "native_bpm": 120.0,
                "warp_markers": [(0.05, 0.10), (16.05, 32.10)],
            }
        ],
    )
    insp = inspect_set_summary(res["als_path"], cache_dir=str(tmp_path / "cache"))
    assert insp["schema"] == "pocket.set-summary/v1"


def test_t3_14_aux_allow_loop_to_audition_review(tmp_path):
    from pocket_music.set_audition import set_audition_plan, set_audition_review
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "main.wav", bpm=120.0, duration_sec=24.0, sr=24000)
    w2 = synth_groove(tmp_path / "main_b.wav", bpm=120.0, duration_sec=24.0, sr=24000)
    aux_w = synth_groove(tmp_path / "aux.wav", bpm=120.0, duration_sec=7.758, sr=24000)
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "b"),
        project_name="AuxAud",
        tempo_bpm=120.0,
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 32.0, "native_bpm": 120.0},
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 24.0,
                "overlap_from_prev": 8.0,
                "native_bpm": 120.0,
            },
        ],
        aux_clips=[
            {
                "lane": "aux",
                "source_path": str(aux_w),
                "arr_start_beat": 8.0,
                "duration_beats": 16.0,
                "native_bpm": 120.0,
                "allow_loop": True,
            }
        ],
    )
    set_audition_plan(
        build_manifest_path=str(tmp_path / "b/build_manifest.json"),
        output_dir=str(tmp_path / "aud"),
        render_rough_preview=True,
    )
    rev = set_audition_review(
        audition_plan_path=str(tmp_path / "aud/audition_plan.json"), output_dir=str(tmp_path / "rev")
    )
    assert rev["schema"] == "pocket.set-audition-review/v1"


def test_t3_15_dsp_adapters_libsoxr_and_librubberband_into_audition_plan(tmp_path):
    from pocket_music.dsp_adapters import resample_pcm_profile, time_stretch_pcm_profile

    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import set_build_als

    sr_in = 44100
    w_raw = synth_groove(tmp_path / "raw44.wav", bpm=120.0, duration_sec=16.0, sr=sr_in)
    pcm, _ = sf.read(str(w_raw), dtype="float64")
    pcm48, _ = resample_pcm_profile(pcm, sr_in, 48000, profile="catmull_rom_cubic/v1")
    if shutil.which("ffmpeg") or Path("/opt/homebrew/bin/ffmpeg").is_file():
        pcm48 = time_stretch_pcm_profile(
            pcm48, 48000, tempo_ratio=124.0 / 120.0, profile="librubberband_mixed_formant/v1"
        )
    w_warped = tmp_path / "warped48.wav"
    sf.write(str(w_warped), np.clip(pcm48, -0.98, 0.98), 48000, subtype="PCM_24")
    w_next = synth_groove(tmp_path / "next48.wav", bpm=124.0, duration_sec=16.0, sr=48000)
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "b"),
        project_name="DspAud",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w_warped), "duration_beats": 24.0, "native_bpm": 124.0},
            {
                "deck": "B",
                "source_path": str(w_next),
                "duration_beats": 24.0,
                "overlap_from_prev": 8.0,
                "native_bpm": 124.0,
            },
        ],
    )
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "b/build_manifest.json"),
        output_dir=str(tmp_path / "aud"),
        render_rough_preview=True,
        dsp_profile="catmull_rom_cubic/v1",
    )
    assert plan["schema"] == "pocket.set-audition-plan/v1"


def test_t3_16_two_branches_compared_via_set_audition_review(tmp_path):
    from pocket_music.set_audition import set_audition_plan, set_audition_review
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=120.0, duration_sec=20.0, sr=24000)
    w2_flam = synth_groove(
        tmp_path / "b_flam.wav", bpm=120.0, duration_sec=20.0, sr=24000, origin_offset_sec=0.055
    )
    w2_clean = synth_groove(tmp_path / "b_clean.wav", bpm=120.0, duration_sec=20.0, sr=24000)

    for tag, wb in (("base", w2_flam), ("fix", w2_clean)):
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp_path / f"b_{tag}"),
            project_name=f"Br_{tag}",
            branch_name=tag,
            tempo_bpm=120.0,
            slots=[
                {"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 120.0},
                {
                    "deck": "B",
                    "source_path": str(wb),
                    "duration_beats": 24.0,
                    "overlap_from_prev": 8.0,
                    "native_bpm": 120.0,
                },
            ],
        )
        set_audition_plan(
            build_manifest_path=str(tmp_path / f"b_{tag}/build_manifest.json"),
            output_dir=str(tmp_path / f"aud_{tag}"),
            render_rough_preview=True,
        )
    rev = set_audition_review(
        audition_plan_path=str(tmp_path / "aud_fix/audition_plan.json"),
        compare_audition_plan_path=str(tmp_path / "aud_base/audition_plan.json"),
        output_dir=str(tmp_path / "cmp"),
    )
    assert "branch_diff" in rev


def test_t3_17_bounded_acquire_source_to_aural_build_and_validate(tmp_path, monkeypatch):
    from pocket_music import acquisition as acq
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_tools import aural_validate

    src_wav = synth_groove(tmp_path / "acq_src.wav", bpm=124.0, duration_sec=12.0, sr=24000, subtype="PCM_16")

    def _run(args, *, timeout=180):
        if "--version" in args or "-version" in args:
            return subprocess.CompletedProcess(args, 0, "1.0", "")
        if "--dump-single-json" in args:
            return subprocess.CompletedProcess(
                args,
                0,
                json.dumps(
                    {
                        "id": "clip1",
                        "format_id": "wave",
                        "ext": "wav",
                        "duration": 2400,
                        "title": "S",
                        "acodec": "pcm_s16le",
                        "webpage_url": "https://example.org/s",
                    }
                ),
                "",
            )
        if "-show_streams" in args:
            return subprocess.CompletedProcess(
                args,
                0,
                json.dumps(
                    {
                        "streams": [
                            {
                                "codec_type": "audio",
                                "sample_rate": "24000",
                                "channels": 2,
                                "codec_name": "pcm_s16le",
                                "duration": "12.0",
                            }
                        ],
                        "format": {},
                    }
                ),
                "",
            )
        if "--write-info-json" in args:
            tpl = Path(args[args.index("-o") + 1])
            shutil.copyfile(src_wav, tpl.parent / "original.wav")
            (tpl.parent / "original.info.json").write_text(
                json.dumps(
                    {
                        "id": "clip1",
                        "format_id": "wave",
                        "ext": "wav",
                        "duration": 2400,
                        "title": "S",
                        "acodec": "pcm_s16le",
                        "webpage_url": "https://example.org/s",
                    }
                ),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(args, 0, "", "")
        if "-c:a" in args:
            pcm, sr = sf.read(src_wav, dtype="float32")
            sf.write(args[-1], pcm, sr, subtype="FLOAT")
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(args)

    monkeypatch.setattr(acq, "_run", _run)
    handle = acq.plan_acquisition(
        "https://example.org/s",
        str(tmp_path / "plan"),
        version_note="Bounded test",
        authorization_note="Test",
        expected_source_id="clip1",
        section_start_seconds=30.0,
        section_end_seconds=42.0,
    )
    res = acq.acquire_source(
        handle["plan_dir"], expected_plan_sha256=handle["sha256"], output_dir=str(tmp_path / "acq")
    )
    aural_p = tmp_path / "acq.aural"
    aural_build(path=res["decoded"]["local_path"], output_path=str(aural_p), profile="dj_prep")
    assert aural_validate(path=str(aural_p))["valid"] is True


def test_t3_18_sigtrap_preflight_and_missing_dsp_adapter_both_refuse_cleanly(tmp_path, monkeypatch):
    from pocket_music import dsp_adapters
    from pocket_music.stem_isolation import stem_model_inspect

    ckpt = tmp_path / "ckpt"
    ckpt.mkdir()
    (ckpt / "config.json").write_text("{}", encoding="utf-8")
    runner = write_fake_sam_runner(tmp_path / "sigtrap.py", mode="sigtrap")
    stem_res = stem_model_inspect(
        executable_path=sys.executable,
        checkpoint_path=str(ckpt),
        adapter="custom_subprocess_v1",
        custom_runner_path=str(runner),
    )
    assert stem_res["available"] is False
    monkeypatch.setattr(
        dsp_adapters, "discover_external_tools", lambda *a, **k: {"ffmpeg": None, "ffprobe": None}
    )
    with pytest.raises(PocketError, match=r"(?i)(ffmpeg|rubberband|unavailable|missing|binary)"):
        dsp_adapters.time_stretch_pcm_profile(
            np.zeros((2400, 2)), 48000, tempo_ratio=1.05, profile="librubberband_mixed_formant/v1"
        )


def test_t3_19_set_build_als_and_aural_render_audit_cooperate(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_tools import aural_render_audit
    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    w2 = synth_groove(tmp_path / "b.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "b"),
        project_name="RenderAudit",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 124.0},
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 24.0,
                "overlap_from_prev": 8.0,
                "native_bpm": 124.0,
            },
        ],
    )
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "b/build_manifest.json"),
        output_dir=str(tmp_path / "aud"),
        render_rough_preview=True,
        render_full_set=True,
    )
    a_full = tmp_path / "full.aural"
    aural_build(path=plan["full_set_render_path"], output_path=str(a_full), profile="signal")
    audit = aural_render_audit(path=str(a_full))
    assert audit["schema"] == "pocket.aural-render-audit/v1"


def test_t3_20_aural_handoff_batch_plus_set_audition_review_consistency(tmp_path):
    from pocket_music.aural_handoff import aural_handoff_batch
    from pocket_music.set_audition import set_audition_plan, set_audition_review
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    w2 = synth_groove(tmp_path / "b.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "b"),
        project_name="BatchSync",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 124.0},
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 24.0,
                "overlap_from_prev": 8.0,
                "native_bpm": 124.0,
            },
        ],
    )
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "b/build_manifest.json"),
        output_dir=str(tmp_path / "aud"),
        render_rough_preview=True,
    )
    batch = aural_handoff_batch(manifest_path=plan["handoff_batch_manifest_path"], bands_profile="four_band")
    rev = set_audition_review(
        audition_plan_path=str(tmp_path / "aud/audition_plan.json"), output_dir=str(tmp_path / "rev")
    )
    assert rev["summary"]["total_cues"] == batch["summary"]["total_cues"]


def test_t3_21_python_and_cli_parity_for_new_aural_tools(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_drum_grid import aural_tempo_summary
    from pocket_music.aural_harmony import aural_layer_audit

    w1 = synth_groove(tmp_path / "p1.wav", bpm=124.0, duration_sec=16.0, sr=24000)
    w2 = synth_groove(tmp_path / "p2.wav", bpm=124.0, duration_sec=16.0, sr=24000)
    a1 = tmp_path / "p1.aural"
    aural_build(path=str(w1), output_path=str(a1), profile="dj_prep")
    cli_t = run_cli(tmp_path, "aural-tempo-summary", {"path": str(a1)})
    assert cli_t.returncode == 0, cli_t.stderr
    assert json.loads(cli_t.stdout) == aural_tempo_summary(path=str(a1))
    cli_l = run_cli(
        tmp_path, "aural-layer-audit", {"host_path": str(w1), "layer_path": str(w2), "bpm": 124.0}
    )
    assert cli_l.returncode == 0, cli_l.stderr
    assert json.loads(cli_l.stdout) == aural_layer_audit(host_path=str(w1), layer_path=str(w2), bpm=124.0)


@pytest.mark.skipif(importlib.util.find_spec("mcp") is None, reason="Optional agent extra is not installed")
def test_t3_22_python_and_mcp_parity_for_new_aural_and_bag_tools(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_harmony import aural_layer_audit

    w1 = synth_groove(tmp_path / "m1.wav", bpm=124.0, duration_sec=16.0, sr=24000)
    w2 = synth_groove(tmp_path / "m2.wav", bpm=124.0, duration_sec=16.0, sr=24000)
    a1 = tmp_path / "m1.aural"
    aural_build(path=str(w1), output_path=str(a1), profile="dj_prep")
    is_err, mcp_l = call_mcp_tool(
        "aural_layer_audit", {"host_path": str(w1), "layer_path": str(w2), "bpm": 124.0}
    )
    assert not is_err
    assert mcp_l == aural_layer_audit(host_path=str(w1), layer_path=str(w2), bpm=124.0)


def test_t3_23_native_als_bass_mono_lpf_and_returns_to_thread_export(tmp_path):
    from pocket_music.set_build_als import set_build_als
    from pocket_music.thread_queries import export_set_map, inspect_set_summary

    tpl = write_minimal_template_als(tmp_path / "tpl.als", include_returns=True)
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "b"),
        project_name="ThreadExp",
        tempo_bpm=124.0,
        bass_mono_hz=130.0,
        return_fx={"reverb": {"decay_ms": 1800.0}},
        slots=[
            {
                "deck": "A",
                "source_path": str(w1),
                "duration_beats": 24.0,
                "native_bpm": 124.0,
                "warp_mode": "complex_pro",
                "lpf_cuts": [{"rel_start_beat": 12.0, "rel_end_beat": 24.0, "freq_hz": 2200.0}],
            }
        ],
    )
    insp = inspect_set_summary(res["als_path"], cache_dir=str(tmp_path / "cache"))
    exp = export_set_map(insp["handle"], tmp_path / "set_map.json")
    assert exp["schema"] == "pocket.set-export/v1"
    exported = json.loads(Path(exp["path"]).read_text(encoding="utf-8"))
    assert exported["schema"] == "pocket.set-map/v1" and len(exported["clips"]) == 1


@pytest.mark.skipif(importlib.util.find_spec("mcp") is None, reason="Optional agent extra is not installed")
def test_t3_24_export_contracts_matches_capabilities_list_across_all_domains(tmp_path):
    from pocket_music.capabilities import PUBLIC_CAPABILITIES, capabilities_list

    sys.path.insert(0, str(REPO_ROOT / "examples"))
    try:
        import export_contracts
    finally:
        sys.path.pop(0)

    out_dir = tmp_path / "contracts"
    export_contracts.export_contracts(out_dir)
    installed = json.loads((out_dir / "installed-contracts.json").read_text(encoding="utf-8"))
    exported_names = {t["name"] for t in installed["registered_providers"]}
    assert {r[0] for r in PUBLIC_CAPABILITIES} <= exported_names
    assert capabilities_list(limit=50)["total"] >= len(PUBLIC_CAPABILITIES)


# ===========================================================================
# Tier 4: Realistic Multi-Track Synthetic Workloads (11 scenarios)
# ===========================================================================


def test_t4_s01_4track_harmonic_weave_open_mastering(tmp_path):
    """Scenario 1: 4-track continuous harmonic_weave set + open -18.0 dBFS / -1.50 dBFS mastering."""
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_handoff import aural_handoff_batch
    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    keys = ("C maj", "G maj", "A min", "F maj")
    slots = []
    for idx, key in enumerate(keys):
        w = synth_groove(tmp_path / f"s1_{idx}.wav", bpm=124.0, duration_sec=36.0, sr=24000, chord_key=key)
        ap = tmp_path / f"s1_{idx}.aural"
        aural_build(path=str(w), output_path=str(ap), profile="dj_prep")
        slot = {
            "deck": "A" if idx % 2 == 0 else "B",
            "label": f"Track {idx}",
            "source_path": str(w),
            "aural_path": str(ap),
            "duration_beats": 64.0,
            "native_bpm": 124.0,
            "reverb_throw": {"rel_start_beat": 52.0, "rel_end_beat": 64.0, "level": 0.18},
        }
        if idx > 0:
            slot["overlap_from_prev"] = 48.0
            slot["transition_mode"] = "harmonic_weave"
        slots.append(slot)

    build = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "s1_set"),
        project_name="S01 Harmonic Weave",
        tempo_bpm=124.0,
        loudness_mode="headroom_contour",
        target_lufs_curve=[-18.0] * 4,
        slots=slots,
    )
    assert build["thread_validation"]["verified"] is True
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "s1_set/build_manifest.json"),
        output_dir=str(tmp_path / "s1_aud"),
        render_rough_preview=True,
        render_full_set=True,
        staging_mode="open_master",
    )
    pcm, _ = sf.read(plan["full_set_render_path"], dtype="float64")
    assert peak_dbfs(pcm) <= -1.45
    assert -22.5 <= dbfs(pcm) <= -14.0
    batch = aural_handoff_batch(manifest_path=plan["handoff_batch_manifest_path"], bands_profile="four_band")
    assert batch["summary"]["flam_cues"] == []


def test_t4_s02_distant_key_stem_handoff_and_chapter_breath_metric_mod(tmp_path):
    """Scenario 2: Distant-key stem_handoff (-9 dB) + chapter_breath metric mod (124 -> 168 BPM)."""
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_harmony import aural_harmonic_compatibility
    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import build_continuous_tempo_curve, set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w0 = synth_groove(
        tmp_path / "m0.wav", bpm=124.0, duration_sec=36.0, sr=24000, chord_key="C maj", amp_pad=0.22
    )
    w1 = synth_groove(
        tmp_path / "m1.wav", bpm=124.0, duration_sec=36.0, sr=24000, chord_key="F# maj", amp_pad=0.22
    )
    w2 = synth_groove(
        tmp_path / "m2.wav", bpm=168.0, duration_sec=24.0, sr=24000, dense_break=True, chord_key="A min"
    )
    a0, a1 = tmp_path / "m0.aural", tmp_path / "m1.aural"
    aural_build(path=str(w0), output_path=str(a0), profile="dj_prep")
    aural_build(path=str(w1), output_path=str(a1), profile="dj_prep")
    compat = aural_harmonic_compatibility(aural_path_a=str(a0), aural_path_b=str(a1))
    assert compat["harmonic_relation"]["friction_level"] != "consonant"

    curve = build_continuous_tempo_curve(
        [
            {"arr_start": 0.0, "arr_end": 64.0, "overlap_in": 0.0, "overlap_out": 48.0, "play_bpm": 124.0},
            {"arr_start": 16.0, "arr_end": 80.0, "overlap_in": 48.0, "overlap_out": 4.0, "play_bpm": 124.0},
            {"arr_start": 76.0, "arr_end": 124.0, "overlap_in": 4.0, "overlap_out": 0.0, "play_bpm": 168.0},
        ],
        metric_mod_indices=[2],
    )
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "s2_set"),
        project_name="S02 Metric Mod",
        tempo_bpm=124.0,
        tempo_curve=curve,
        metric_mod_indices=[2],
        slots=[
            {
                "deck": "A",
                "source_path": str(w0),
                "aural_path": str(a0),
                "duration_beats": 64.0,
                "native_bpm": 124.0,
            },
            {
                "deck": "B",
                "source_path": str(w1),
                "aural_path": str(a1),
                "duration_beats": 64.0,
                "overlap_from_prev": 48.0,
                "transition_mode": "stem_handoff",
                "native_bpm": 124.0,
            },
            {
                "deck": "A",
                "source_path": str(w2),
                "duration_beats": 48.0,
                "overlap_from_prev": 4.0,
                "transition_mode": "chapter_breath",
                "native_bpm": 168.0,
            },
        ],
    )
    assert any(abs(m["gain_db"] - (-9.0)) < 1e-3 for m in res["slots"][1]["mid_gain_db"])
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "s2_set/build_manifest.json"),
        output_dir=str(tmp_path / "s2_aud"),
        render_rough_preview=True,
        render_full_set=True,
    )
    assert Path(plan["full_set_render_path"]).is_file()


def test_t4_s03_172bpm_jungle_syncopated_and_zero_false_flam_vocal(tmp_path):
    """Scenario 3: 172 BPM jungle/footwork syncopated break + 380 Hz vocal layer audit & zero false flams."""
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_drum_grid import aural_tempo_summary
    from pocket_music.aural_handoff import aural_handoff
    from pocket_music.aural_harmony import aural_layer_audit

    sr = 48000
    bpm = 172.0
    period = 60.0 / bpm
    j_wav = synth_groove(tmp_path / "j172.wav", bpm=bpm, duration_sec=28.0, sr=sr, dense_break=True)
    j_aural = tmp_path / "j172.aural"
    aural_build(path=str(j_wav), output_path=str(j_aural), profile="dj_prep")
    summary = aural_tempo_summary(path=str(j_aural))
    assert abs(summary["recommended_bpm"] - 172.0) <= 1.5

    # Syncopated 16th-note hat layer (0.25 beats) with 0.15 quarter-note anchor passes < 0.19b layer audit.
    n = round(14.0 * sr)
    hat_buf = np.zeros(n)
    hat = synth_hat(sr, amp=1.0)
    t = 0.0
    while t + period < 14.0:
        place_hit(hat_buf, hat, round(t * sr), gain=0.15)
        place_hit(hat_buf, hat, round((t + 0.25 * period) * sr), gain=0.35)
        t += period
    hat_wav = tmp_path / "hat172.wav"
    sf.write(str(hat_wav), np.column_stack([hat_buf, hat_buf]), sr, subtype="PCM_16")
    layer_res = aural_layer_audit(host_path=str(j_wav), layer_path=str(hat_wav), bpm=bpm)
    assert layer_res["phase_locked"] is True and abs(layer_res["lag_ms"]) <= 15.0

    # Highpassed 380 Hz vocal over 172 BPM kick yields 0 false kick flams in aural_handoff.
    voc_wav = synth_vocal_stem(tmp_path / "voc380.wav", duration_sec=10.0, sr=sr, amp=0.30, hpf_hz=380.0)
    j_pcm, _ = sf.read(str(j_wav), dtype="float64")
    v_pcm, _ = sf.read(str(voc_wav), dtype="float64")
    manifest = make_handoff_manifest(
        tmp_path,
        "s03",
        {"A": np.mean(j_pcm[: sr * 10], axis=1), "B": np.mean(v_pcm, axis=1)},
        [{"id": "c1", "frame": 5 * sr, "producer": "synthetic-e2e/1", "overlap_bounds": [sr, 9 * sr]}],
        sr=sr,
    )
    h_res = aural_handoff(manifest_path=str(manifest), cue_id="c1", bands_profile="four_band")
    assert (
        h_res["sustained_overlap"]["flam_detected"] is False
        and sum(p["flam_kicks"] for p in h_res["sustained_overlap"]["kick_flam_pairs"]) == 0
    )


def test_t4_s04_self_stemmed_4layer_live_remix_and_thread_inspect(tmp_path):
    """Scenario 4: Self-stemmed 4-layer remix (trim_and_polish, loop aux, duck_mids, BassMono, Returns)."""
    from pocket_music.aural_harmony import aural_layer_audit
    from pocket_music.set_build_als import set_build_als
    from pocket_music.stem_isolation import stem_separate_sam
    from pocket_music.thread_queries import inspect_set_summary

    tpl = write_minimal_template_als(tmp_path / "tpl.als", include_returns=True)
    host = synth_groove(tmp_path / "host.wav", bpm=124.0, duration_sec=24.0, sr=24000, subtype="PCM_16")
    ckpt = tmp_path / "ckpt"
    ckpt.mkdir()
    (ckpt / "config.json").write_text("{}", encoding="utf-8")
    runner = write_fake_sam_runner(tmp_path / "runner.py", mode="mid_side")
    sep = stem_separate_sam(
        source_path=str(host),
        output_dir=str(tmp_path / "sep"),
        prompt="percussion",
        executable_path=sys.executable,
        checkpoint_path=str(ckpt),
        adapter="custom_subprocess_v1",
        custom_runner_path=str(runner),
        trim_and_polish=True,
    )
    audit = aural_layer_audit(host_path=str(host), layer_path=sep["outputs"]["target"]["path"], bpm=124.0)
    assert audit["automatic_edit_authorized"] is False

    aux_loop = synth_groove(tmp_path / "aux4b.wav", bpm=124.0, duration_sec=7.74, sr=24000)
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "s4_set"),
        project_name="S04 Remix",
        tempo_bpm=124.0,
        bass_mono_hz=130.0,
        return_fx={"reverb": {"decay_ms": 1700.0}, "delay": {"feedback": 0.32}},
        slots=[
            {
                "deck": "A",
                "source_path": str(host),
                "duration_beats": 32.0,
                "native_bpm": 124.0,
                "warp_mode": "beats",
            }
        ],
        aux_clips=[
            {
                "lane": "aux",
                "source_path": str(aux_loop),
                "arr_start_beat": 8.0,
                "duration_beats": 16.0,
                "native_bpm": 124.0,
                "allow_loop": True,
                "duck_main_mids_db": -6.0,
            }
        ],
    )
    span = res["aux_clips"][0]["loop_end_beat"] - res["aux_clips"][0]["loop_start_beat"]
    assert abs(span - round(span / 4.0) * 4.0) < 1e-6
    summary = inspect_set_summary(res["als_path"], cache_dir=str(tmp_path / "cache"))
    assert summary["schema"] == "pocket.set-summary/v1"


def test_t4_s05_subbeat_tighttail_dsp_warped_audition_roundtrip(tmp_path):
    """Scenario 5: Sub-beat anchor + tight-tail + IMP-07 throws + dsp_adapters warped audition round-trip."""
    from pocket_music.dsp_adapters import resample_pcm_profile

    from pocket_music.set_audition import set_audition_plan, set_audition_review
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    # Tight-tail 17.2s @ 120 BPM with sub-beat marker near 0.0s.
    w1_44 = synth_groove(
        tmp_path / "w1_44.wav", bpm=120.0, duration_sec=17.2, sr=44100, origin_offset_sec=0.05
    )
    pcm44, _ = sf.read(str(w1_44), dtype="float64")
    pcm24, _ = resample_pcm_profile(pcm44, 44100, 24000, profile="catmull_rom_cubic/v1")
    w1 = tmp_path / "w1_24.wav"
    sf.write(str(w1), np.clip(pcm24, -0.98, 0.98), 24000, subtype="PCM_24")
    w2 = synth_groove(tmp_path / "w2_24.wav", bpm=120.0, duration_sec=20.0, sr=24000)

    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "s5_set"),
        project_name="S05 SubTight",
        tempo_bpm=120.0,
        bar_align_beats=4,
        slots=[
            {
                "deck": "A",
                "source_path": str(w1),
                "source_start_sec": 0.25,
                "duration_beats": 32.0,
                "native_bpm": 120.0,
                "warp_markers": [(0.05, 0.10), (16.05, 32.10)],
                "reverb_throw": {"rel_start_beat": 20.0, "rel_end_beat": 32.0, "level": 0.18},
            },
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 24.0,
                "overlap_from_prev": 8.0,
                "native_bpm": 120.0,
            },
        ],
    )
    assert res["slots"][0]["reverb_throw"]["level"] == 0.18
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "s5_set/build_manifest.json"),
        output_dir=str(tmp_path / "s5_aud"),
        render_rough_preview=True,
        dsp_profile="catmull_rom_cubic/v1",
    )
    rev = set_audition_review(
        audition_plan_path=str(plan["audition_plan_path"])
        if "audition_plan_path" in plan
        else str(tmp_path / "s5_aud/audition_plan.json"),
        output_dir=str(tmp_path / "s5_rev"),
    )
    assert rev["schema"] == "pocket.set-audition-review/v1"


def test_t4_s06_story_cues_to_aural_bag_whisker_weave_to_als(tmp_path):
    """Scenario 6: Story cues -> create_aural_record_bag -> whisker -> weave -> set_build_als."""
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_drum_grid import aural_cue_candidates
    from pocket_music.record_bag import create_aural_record_bag, load_record_bag
    from pocket_music.set_build_als import set_build_als
    from pocket_music.weave import plan_set_routes
    from pocket_music.whisker import rank_next_tracks

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    entries = []
    specs = [("t0", 120.0, "C maj"), ("t1", 122.0, "G maj"), ("t2", 125.0, "A min"), ("t3", 128.0, "F maj")]
    by_id: dict[str, tuple[Path, Path, float]] = {}
    for idx, (tid, bpm, key) in enumerate(specs):
        dur = 155.0 if idx == 0 else 20.0
        sr = 16000 if idx == 0 else 24000
        w = synth_groove(
            tmp_path / f"{tid}.wav", bpm=bpm, duration_sec=dur, sr=sr, chord_key=key, evolving_pad=(idx == 0)
        )
        ap = tmp_path / f"{tid}.aural"
        aural_build(path=str(w), output_path=str(ap), profile="dj_prep")
        if idx == 0:
            cues = aural_cue_candidates(path=str(ap), duration_beats=352)
            assert len(cues["candidates"]) >= 1
        entries.append(
            {
                "track_id": tid,
                "title": tid,
                "artists": ["Synth"],
                "local_path": str(w),
                "aural_path": str(ap),
                "duration_seconds": 240,
            }
        )
        by_id[tid] = (w, ap, bpm)

    bag_res = create_aural_record_bag(entries, output_dir=str(tmp_path / "s6_bag"), title="S06 Bag")
    tracks = load_record_bag(bag_res["handle"])["tracks"]
    assert len(rank_next_tracks(tracks, current_track_id="t0", limit=2)) == 2
    plan = plan_set_routes(
        bag_res["handle"],
        {"track_count": 4, "opener_track_id": "t0", "closer_track_id": "t3", "tempo_arc": "climb"},
        str(tmp_path / "s6_plan"),
        seed=5,
        route_count=1,
    )
    order = plan["routes"][0]["track_ids"]
    assert order[0] == "t0" and order[-1] == "t3"
    build = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "s6_set"),
        project_name="S06 RouteToALS",
        tempo_bpm=124.0,
        slots=[
            {
                "deck": "A" if i % 2 == 0 else "B",
                "source_path": str(by_id[tid][0]),
                "aural_path": str(by_id[tid][1]),
                "duration_beats": 24.0,
                "native_bpm": by_id[tid][2],
                **({"overlap_from_prev": 8.0} if i > 0 else {}),
            }
            for i, tid in enumerate(order)
        ],
    )
    assert build["thread_validation"]["verified"] is True


def test_t4_s07_bounded_acquisition_single_pass_aural_headroom_build(tmp_path, monkeypatch):
    """Scenario 7: Bounded acquisition -> single-pass aural_build(dj_prep) -> headroom_contour build."""
    from pocket_music import acquisition as acq
    from pocket_music.aural_build import aural_build
    from pocket_music.set_build_als import set_build_als

    src_wav = synth_groove(tmp_path / "arch.wav", bpm=124.0, duration_sec=20.0, sr=24000, subtype="PCM_16")

    def _run(args, *, timeout=180):
        if "--version" in args or "-version" in args:
            return subprocess.CompletedProcess(args, 0, "1.0", "")
        if "--dump-single-json" in args:
            return subprocess.CompletedProcess(
                args,
                0,
                json.dumps(
                    {
                        "id": "arch1",
                        "format_id": "wave",
                        "ext": "wav",
                        "duration": 3600,
                        "title": "Archive",
                        "acodec": "pcm_s16le",
                        "webpage_url": "https://example.org/arch",
                    }
                ),
                "",
            )
        if "-show_streams" in args:
            return subprocess.CompletedProcess(
                args,
                0,
                json.dumps(
                    {
                        "streams": [
                            {
                                "codec_type": "audio",
                                "sample_rate": "24000",
                                "channels": 2,
                                "codec_name": "pcm_s16le",
                                "duration": "20.0",
                            }
                        ],
                        "format": {},
                    }
                ),
                "",
            )
        if "--write-info-json" in args:
            tpl = Path(args[args.index("-o") + 1])
            shutil.copyfile(src_wav, tpl.parent / "original.wav")
            (tpl.parent / "original.info.json").write_text(
                json.dumps(
                    {
                        "id": "arch1",
                        "format_id": "wave",
                        "ext": "wav",
                        "duration": 3600,
                        "title": "Archive",
                        "acodec": "pcm_s16le",
                        "webpage_url": "https://example.org/arch",
                    }
                ),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(args, 0, "", "")
        if "-c:a" in args:
            pcm, sr = sf.read(src_wav, dtype="float32")
            sf.write(args[-1], pcm, sr, subtype="FLOAT")
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(args)

    monkeypatch.setattr(acq, "_run", _run)
    handle = acq.plan_acquisition(
        "https://example.org/arch",
        str(tmp_path / "plan"),
        version_note="Bounded archive",
        authorization_note="Test",
        expected_source_id="arch1",
        section_start_seconds=60.0,
        section_end_seconds=80.0,
    )
    acquired = acq.acquire_source(
        handle["plan_dir"], expected_plan_sha256=handle["sha256"], output_dir=str(tmp_path / "acq")
    )
    aural_p = tmp_path / "arch.aural"
    aural_build(path=acquired["decoded"]["local_path"], output_path=str(aural_p), profile="dj_prep")
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "s7_set"),
        project_name="S07 Acq",
        tempo_bpm=124.0,
        loudness_mode="headroom_contour",
        target_lufs_curve=[-16.5],
        slots=[
            {
                "deck": "A",
                "source_path": acquired["decoded"]["local_path"],
                "aural_path": str(aural_p),
                "duration_beats": 24.0,
                "native_bpm": 124.0,
            }
        ],
    )
    assert res["loudness_mode"] == "headroom_contour"


def test_t4_s08_python_cli_mcp_parity_and_export_contracts(tmp_path):
    """Scenario 8: Python / CLI / MCP stdio end-to-end parity + export_contracts.py validation."""
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_store import aural_inspect
    from pocket_music.capabilities import capabilities_list

    if importlib.util.find_spec("mcp") is not None:
        sys.path.insert(0, str(REPO_ROOT / "examples"))
        try:
            import export_contracts
        finally:
            sys.path.pop(0)

        exp_dir = tmp_path / "contracts"
        receipt = export_contracts.export_contracts(exp_dir)
        assert receipt["files"] == 6 and receipt["http_implemented"] is False
        exp_manifest = json.loads((exp_dir / "manifest.json").read_text(encoding="utf-8"))
        assert exp_manifest["schema"] == "pocket.contract-export/v1"

    wav = synth_groove(tmp_path / "par.wav", bpm=124.0, duration_sec=10.0, sr=24000)
    a_p = tmp_path / "par.aural"
    aural_build(path=str(wav), output_path=str(a_p), profile="signal")
    py_ins = aural_inspect(path=str(a_p))
    cli_ins = run_cli(tmp_path, "aural-inspect", {"path": str(a_p)})
    assert cli_ins.returncode == 0, cli_ins.stderr
    assert json.loads(cli_ins.stdout) == py_ins

    cli_caps = run_cli(tmp_path, "capabilities-list", {"domain": "audio", "limit": 25})
    assert cli_caps.returncode == 0
    assert json.loads(cli_caps.stdout) == capabilities_list(domain="audio", limit=25)

    if importlib.util.find_spec("mcp") is not None:
        is_err, mcp_ins = call_mcp_tool("aural_inspect", {"path": str(a_p)})
        assert not is_err and mcp_ins == py_ins


def test_t4_s09_multi_defect_refusal_and_degradation_resilience(tmp_path, monkeypatch):
    """Scenario 9: Multi-defect refusal (SIGTRAP -5, missing dsp, silent stark, drop, >1800s)."""
    from pocket_music import acquisition as acq
    from pocket_music import dsp_adapters
    from pocket_music.set_build_als import set_build_als
    from pocket_music.stem_isolation import stem_model_inspect

    ckpt = tmp_path / "ckpt"
    ckpt.mkdir()
    (ckpt / "config.json").write_text("{}", encoding="utf-8")
    runner = write_fake_sam_runner(tmp_path / "sigtrap.py", mode="sigtrap")
    assert (
        stem_model_inspect(
            executable_path=sys.executable,
            checkpoint_path=str(ckpt),
            adapter="custom_subprocess_v1",
            custom_runner_path=str(runner),
        )["available"]
        is False
    )

    monkeypatch.setattr(
        dsp_adapters, "discover_external_tools", lambda *a, **k: {"ffmpeg": None, "ffprobe": None}
    )
    with pytest.raises(PocketError, match=r"(?i)(ffmpeg|soxr|unavailable|missing|binary)"):
        dsp_adapters.resample_pcm_profile(np.zeros((2400, 2)), 44100, 48000, profile="libsoxr_28bit/v1")

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w_ok = synth_groove(tmp_path / "ok.wav", bpm=120.0, duration_sec=20.0, sr=24000)
    w_sil = synth_groove(
        tmp_path / "sil.wav", bpm=120.0, duration_sec=20.0, sr=24000, leading_silence_sec=0.5
    )
    with pytest.raises(PocketError, match=r"(?i)(silent|cue|entry|energy|floor|-55|dbfs)"):
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp_path / "bad_stark"),
            project_name="BadStark",
            tempo_bpm=120.0,
            slots=[
                {"deck": "A", "source_path": str(w_ok), "duration_beats": 24.0, "native_bpm": 120.0},
                {
                    "deck": "B",
                    "source_path": str(w_sil),
                    "duration_beats": 24.0,
                    "overlap_from_prev": 2.0,
                    "transition_mode": "stark",
                    "native_bpm": 120.0,
                    "warp_markers": [(0.0, 0.0), (20.0, 40.0)],
                },
            ],
        )

    w_drop = synth_groove(
        tmp_path / "drop.wav", bpm=120.0, duration_sec=20.0, sr=24000, mid_drop_span=(7.0, 14.0)
    )
    with pytest.raises(PocketError, match=r"(?i)(seam|mid|fade|drop|energy|floor|-26|-24|dbfs)"):
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp_path / "bad_drop"),
            project_name="BadDrop",
            tempo_bpm=120.0,
            slots=[
                {
                    "deck": "A",
                    "source_path": str(w_drop),
                    "duration_beats": 24.0,
                    "native_bpm": 120.0,
                    "warp_markers": [(0.0, 0.0), (20.0, 40.0)],
                },
                {
                    "deck": "B",
                    "source_path": str(w_ok),
                    "duration_beats": 24.0,
                    "overlap_from_prev": 8.0,
                    "native_bpm": 120.0,
                },
            ],
        )

    with pytest.raises(PocketError, match=r"(?i)(section|1800|bound|duration|exceed|range)"):
        acq.plan_acquisition(
            "https://example.org/too_long",
            str(tmp_path / "bad_sec"),
            version_note="Too long",
            authorization_note="Test",
            section_start_seconds=0.0,
            section_end_seconds=2400.0,
        )


def test_t4_s10_subsixteenth_phaselock_and_outlier_spike_mastering(tmp_path):
    """Scenario 10: Sub-sixteenth phase-lock audit + p99.95 outlier spike clamp mastering preservation."""
    from pocket_music.aural_harmony import aural_layer_audit
    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w_spiky = synth_groove(
        tmp_path / "spiky.wav",
        bpm=124.0,
        duration_sec=20.0,
        sr=24000,
        amp_kick=0.38,
        amp_snare=0.22,
        amp_hat=0.07,
        amp_pad=0.14,
        spike_at_sec=5.0,
    )
    w_layer = synth_groove(
        tmp_path / "layer.wav",
        bpm=124.0,
        duration_sec=20.0,
        sr=24000,
        amp_kick=0.38,
        amp_snare=0.22,
        amp_hat=0.07,
        amp_pad=0.14,
    )
    audit = aural_layer_audit(host_path=str(w_spiky), layer_path=str(w_layer), bpm=124.0)
    assert audit["phase_locked"] is True

    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "s10_set"),
        project_name="S10 Spike",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w_spiky), "duration_beats": 24.0, "native_bpm": 124.0},
            {
                "deck": "B",
                "source_path": str(w_layer),
                "duration_beats": 24.0,
                "overlap_from_prev": 8.0,
                "native_bpm": 124.0,
            },
        ],
    )
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "s10_set/build_manifest.json"),
        output_dir=str(tmp_path / "s10_aud"),
        render_rough_preview=True,
        render_full_set=True,
        staging_mode="open_master",
    )
    pcm, _ = sf.read(plan["full_set_render_path"], dtype="float64")
    assert peak_dbfs(pcm) <= -1.45
    assert dbfs(pcm) > -24.0


def test_t4_s11_public_boundary_site_build_and_hygiene_gate(tmp_path):
    """Scenario 11: Public boundary, site staging, SPDX license headers, and cross-suite hygiene gate."""
    import tests.test_license_headers as lh
    import tests.test_public_site as ps

    lh.test_source_files_start_with_their_license_identifier()
    lh.test_byte_pinned_files_stay_unlabeled()
    getattr(ps, f"test_public_allowlist_has_no_{_RESTRICTED_DIR}_or_media_inputs")()

    site_mod = ps.site
    manifest = json.loads((REPO_ROOT / "site/public-docs.json").read_text(encoding="utf-8"))
    out = tmp_path / "site_stage"
    out.mkdir()
    tracked = site_mod.tracked_files(REPO_ROOT)
    pages = [p for p in manifest["pages"] if p["source"] in tracked]
    assets = [a for a in manifest["assets"] if a["source"] in tracked]
    evidence = site_mod.stage_sources(REPO_ROOT, out, {"pages": pages, "assets": assets}, "d" * 40)
    assert len(evidence) == len(pages) + len(assets)
    for row in evidence:
        assert not row["source"].startswith(
            (f"{_RESTRICTED_DIR}/", ".impeccable/", ".claude/", "Untitled Project/")
        )
    for f in out.rglob("*"):
        if f.is_file() and f.suffix in {".md", ".html", ".json"}:
            txt = f.read_text(encoding="utf-8")
            assert _LOCAL_HOME_PREFIX not in txt
            assert not re.search(r"/home/(?!runner/)", txt)
            for link_target in re.findall(r'(?:href|src)=["\']([^"\']+)["\']', txt):
                assert f"{_RESTRICTED_DIR}/" not in link_target
            if f.suffix == ".md":
                for md_target in re.findall(r"\[[^\]]+\]\(([^)\s]+)\)", txt):
                    assert f"{_RESTRICTED_DIR}/" not in md_target
    for clean_rel in ("docs/status.md", "docs/playable-materials.md", "CHANGELOG.md"):
        clean_txt = (REPO_ROOT / clean_rel).read_text(encoding="utf-8")
        assert _LOCAL_HOME_PREFIX not in clean_txt and f"{_RESTRICTED_DIR}/" not in clean_txt
