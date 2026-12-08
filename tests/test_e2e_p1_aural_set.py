# SPDX-License-Identifier: AGPL-3.0-only
"""Tier 1 & Tier 2 E2E tests for P1.1-P1.3 & IMP-03 (AURAL, Selection bridge, Set & Audition)."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from e2e_synth_helpers import (
    band_rms_db,
    dbfs,
    make_handoff_manifest,
    peak_dbfs,
    place_hit,
    synth_groove,
    synth_hat,
    synth_kick,
    synth_snare,
    synth_vocal_stem,
    write_fake_sam_runner,
    write_minimal_template_als,
)
from scipy.signal import butter, sosfiltfilt

from pocket_music.errors import PocketError

# ---------------------------------------------------------------------------
# F7: IMP-03 RecordBag / Whisker / Weave AURAL Bridge (5 Tier 1 + 5 Tier 2)
# ---------------------------------------------------------------------------


def _build_measured_track(
    tmp_path: Path, name: str, bpm: float, key: str, amp_kick: float = 0.65
) -> tuple[Path, Path]:
    from pocket_music.aural_build import aural_build

    wav = synth_groove(
        tmp_path / f"{name}.wav",
        bpm=bpm,
        duration_sec=20.0,
        sr=24000,
        amp_kick=amp_kick,
        chord_key=key,
    )
    aural_p = tmp_path / f"{name}.aural"
    aural_build(path=str(wav), output_path=str(aural_p), profile="dj_prep")
    return wav, aural_p


def test_t1_f7_create_aural_record_bag_ingests_measured_properties(tmp_path):
    from pocket_music.record_bag import create_aural_record_bag, load_record_bag

    w1, a1 = _build_measured_track(tmp_path, "tr1", 124.0, "C maj")
    w2, a2 = _build_measured_track(tmp_path, "tr2", 126.0, "G maj")
    res = create_aural_record_bag(
        [
            {
                "track_id": "t1",
                "title": "Track 1",
                "artists": ["Synth"],
                "local_path": str(w1),
                "aural_path": str(a1),
            },
            {
                "track_id": "t2",
                "title": "Track 2",
                "artists": ["Synth"],
                "local_path": str(w2),
                "aural_path": str(a2),
            },
        ],
        output_dir=str(tmp_path / "aural_bag"),
        title="Measured Bag",
    )
    bag = load_record_bag(res["handle"])
    assert bag["summary"]["measured_musical_properties_added"] > 0
    for tr in bag["tracks"]:
        assert tr["profile"]["provenance"] == "measured"
        assert "bpm" in tr["profile"] and "key" in tr["profile"]


def test_t1_f7_selection_types_accept_imp03_acoustic_fields(tmp_path):
    from pocket_music.record_bag import create_record_bag, load_record_bag

    res = create_record_bag(
        [
            {
                "track_id": "ac1",
                "title": "Acoustic Profiled",
                "artists": ["Synth"],
                "profile": {
                    "provenance": "measured",
                    "bpm": 124.0,
                    "key": "C maj",
                    "energy": 0.65,
                    "sub_bass_weight": 0.72,
                    "spectral_centroid": 1450.0,
                    "syncopation": 0.28,
                    "intro_chroma": [1.0] + [0.0] * 11,
                    "outro_chroma": [0.0, 0.0, 0.0, 0.0, 1.0] + [0.0] * 7,
                },
            }
        ],
        output_dir=str(tmp_path / "typed_bag"),
        title="Typed",
    )
    loaded = load_record_bag(res["handle"])
    assert loaded["tracks"][0]["profile"]["sub_bass_weight"] == 0.72


def test_t1_f7_whisker_scores_harmony_sub_centroid_and_syncopation():
    from pocket_music.whisker import rank_next_tracks

    cur = {
        "track_id": "cur",
        "title": "Current",
        "artists": ["Synth"],
        "profile": {
            "provenance": "measured",
            "bpm": 124.0,
            "key": "C maj",
            "energy": 0.6,
            "sub_bass_weight": 0.75,
            "spectral_centroid": 1200.0,
            "syncopation": 0.25,
        },
    }
    consonant = {
        "track_id": "cons",
        "title": "Consonant",
        "artists": ["Synth"],
        "profile": {
            "provenance": "measured",
            "bpm": 124.0,
            "key": "G maj",
            "energy": 0.62,
            "sub_bass_weight": 0.72,
            "spectral_centroid": 1250.0,
            "syncopation": 0.25,
        },
    }
    clashing = {
        "track_id": "clash",
        "title": "Clashing",
        "artists": ["Synth"],
        "profile": {
            "provenance": "measured",
            "bpm": 124.0,
            "key": "F# maj",
            "energy": 0.62,
            "sub_bass_weight": 0.10,
            "spectral_centroid": 4200.0,
            "syncopation": 0.85,
        },
    }
    ranked = rank_next_tracks([cur, clashing, consonant], current_track_id="cur", limit=2)
    assert ranked[0]["track_id"] == "cons"


def test_t1_f7_weave_honors_opener_closer_and_chapter_waypoints(tmp_path):
    from pocket_music.record_bag import create_record_bag
    from pocket_music.weave import plan_set_routes

    tracks = [
        {
            "track_id": f"t{i}",
            "title": f"Track {i}",
            "artists": ["Synth"],
            "duration_seconds": 300,
            "profile": {
                "provenance": "measured",
                "bpm": 120.0 + i * 2.0,
                "energy": 0.3 + 0.08 * i,
                "key": "C maj",
            },
        }
        for i in range(6)
    ]
    bag = create_record_bag(tracks, str(tmp_path / "bag"), "Weave Pins")["handle"]
    plan = plan_set_routes(
        bag,
        {
            "track_count": 4,
            "opener_track_id": "t0",
            "closer_track_id": "t5",
            "anchor_track_ids": ["t2"],
        },
        str(tmp_path / "plan"),
        seed=7,
    )
    for route in plan["routes"]:
        assert route["track_ids"][0] == "t0"
        assert route["track_ids"][-1] == "t5"
        assert "t2" in route["track_ids"]


def test_t1_f7_weave_honors_tempo_arc_climb(tmp_path):
    from pocket_music.record_bag import create_record_bag
    from pocket_music.weave import plan_set_routes

    tracks = [
        {
            "track_id": f"t{i}",
            "title": f"Track {i}",
            "artists": ["Synth"],
            "duration_seconds": 280,
            "profile": {
                "provenance": "measured",
                "bpm": 116.0 + i * 4.0,
                "energy": 0.55,
                "key": "A min",
            },
        }
        for i in range(6)
    ]
    bag = create_record_bag(tracks, str(tmp_path / "bag_arc"), "Tempo Arc")["handle"]
    plan = plan_set_routes(
        bag,
        {"track_count": 4, "tempo_arc": "climb"},
        str(tmp_path / "plan_arc"),
        seed=11,
        route_count=1,
    )
    bpms = [
        next(t["profile"]["bpm"] for t in tracks if t["track_id"] == tid)
        for tid in plan["routes"][0]["track_ids"]
    ]
    assert all(bpms[i] <= bpms[i + 1] + 1e-6 for i in range(len(bpms) - 1))
    assert bpms[-1] > bpms[0]


def test_t2_f7_whisker_ignores_unattributed_profile():
    from pocket_music.whisker import rank_next_tracks

    cur = {
        "track_id": "a",
        "title": "A",
        "artists": ["X"],
        "profile": {"provenance": "measured", "bpm": 124.0, "energy": 0.5},
    }
    unattr = {"track_id": "b", "title": "B", "artists": ["X"], "profile": {"bpm": 124.0, "energy": 0.5}}
    out = rank_next_tracks([cur, unattr], current_track_id="a")
    assert out[0]["evidence"]["feature_count"] == 0
    assert out[0]["evidence"]["profile_provenance"] is None


def test_t2_f7_whisker_penalizes_semitone_clash_vs_consonant():
    from pocket_music.whisker import rank_next_tracks

    cur = {
        "track_id": "a",
        "title": "A",
        "artists": ["X"],
        "profile": {"provenance": "measured", "bpm": 124.0, "key": "C maj", "energy": 0.5},
    }
    semi = {
        "track_id": "semi",
        "title": "Semi",
        "artists": ["X"],
        "profile": {"provenance": "measured", "bpm": 124.0, "key": "C# maj", "energy": 0.5},
    }
    lock = {
        "track_id": "lock",
        "title": "Lock",
        "artists": ["X"],
        "profile": {"provenance": "measured", "bpm": 124.0, "key": "C maj", "energy": 0.5},
    }
    ranked = rank_next_tracks([cur, semi, lock], current_track_id="a", limit=2)
    assert ranked[0]["track_id"] == "lock"
    assert ranked[0]["score"] > ranked[1]["score"]


def test_t2_f7_weave_rejects_unknown_or_duplicate_opener_closer(tmp_path):
    from pocket_music.record_bag import create_record_bag
    from pocket_music.weave import plan_set_routes

    tracks = [
        {
            "track_id": f"t{i}",
            "title": f"T{i}",
            "artists": ["X"],
            "profile": {"provenance": "user", "energy": 0.5},
        }
        for i in range(4)
    ]
    bag = create_record_bag(tracks, str(tmp_path / "bag"), "DupPins")["handle"]
    with pytest.raises(PocketError, match=r"(?i)(opener|closer|unknown|missing|not found)"):
        plan_set_routes(bag, {"track_count": 3, "opener_track_id": "missing"}, str(tmp_path / "bad_unk"))
    with pytest.raises(PocketError, match=r"(?i)(opener|closer|duplicate|distinct|same)"):
        plan_set_routes(
            bag,
            {"track_count": 3, "opener_track_id": "t0", "closer_track_id": "t0"},
            str(tmp_path / "bad_dup"),
        )


def test_t2_f7_weave_rejects_conflicting_tempo_arc(tmp_path):
    from pocket_music.record_bag import create_record_bag
    from pocket_music.weave import plan_set_routes

    tracks = [
        {
            "track_id": "t0",
            "title": "Fast",
            "artists": ["X"],
            "profile": {"provenance": "measured", "bpm": 145.0, "energy": 0.5},
        },
        {
            "track_id": "t1",
            "title": "Mid",
            "artists": ["X"],
            "profile": {"provenance": "measured", "bpm": 130.0, "energy": 0.5},
        },
        {
            "track_id": "t2",
            "title": "Slow",
            "artists": ["X"],
            "profile": {"provenance": "measured", "bpm": 110.0, "energy": 0.5},
        },
    ]
    bag = create_record_bag(tracks, str(tmp_path / "bag_conflict"), "Conflict")["handle"]
    with pytest.raises(PocketError, match=r"(?i)(tempo_arc|climb|conflict|opener|closer|bpm)"):
        plan_set_routes(
            bag,
            {"track_count": 3, "opener_track_id": "t0", "closer_track_id": "t2", "tempo_arc": "climb"},
            str(tmp_path / "bad_arc"),
        )


def test_t2_f7_selection_types_still_forbid_undeclared_extra_fields(tmp_path):
    from pocket_music.record_bag import create_record_bag

    with pytest.raises(PocketError):
        create_record_bag(
            [
                {
                    "track_id": "x",
                    "title": "X",
                    "artists": ["Y"],
                    "profile": {"provenance": "user", "made_up_score": 0.9},
                }
            ],
            str(tmp_path / "extra_field"),
            "Bad",
        )


# ---------------------------------------------------------------------------
# F10: IMP-04 aural_cue_candidates & stem_separate_sam trim_and_polish (5 + 5)
# ---------------------------------------------------------------------------


def _synth_story_track(
    path: Path,
    *,
    bpm: float = 160.0,
    sr: int = 16000,
    duration_sec: float = 245.0,
    outro_start_sec: float = 225.0,
) -> Path:
    # Static intro drone [0..75s], evolving mid harmonics [75..outro_start_sec],
    # quiet fade [outro_start_sec..duration_sec].
    # At 160 BPM, 384 beats = 144s, so 75s + 144s = 219s <= 225s fits cleanly with start_sec >= 50.0.
    dur_s = float(duration_sec)
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    sig = np.zeros(n, dtype=np.float64)
    kick = synth_kick(sr, amp=0.65)
    snare = synth_snare(sr, amp=0.40)
    period = 60.0 / bpm
    beat = 0
    while beat * period + 0.08 < dur_s:
        p = round(beat * period * sr)
        place_hit(sig, kick, p)
        if beat % 2 == 1:
            place_hit(sig, snare, p)
        beat += 1
    s_mid0 = round(75.0 * sr)
    s_out = round(float(outro_start_sec) * sr)
    sig[:s_mid0] += 0.08 * np.sin(2.0 * math.pi * 220.0 * t[:s_mid0])
    tm = t[s_mid0:s_out] - 75.0
    sig[s_mid0:s_out] += (
        0.25
        * np.sin(2.0 * math.pi * (440.0 + 320.0 * np.sin(0.09 * tm)) * tm)
        * (0.3 + 0.7 * np.square(np.sin(0.06 * tm)))
    )
    sig[s_out:] *= 0.015
    sf.write(str(path), np.column_stack([sig, sig]), sr, subtype="PCM_16")
    return path


def test_t1_f10_aural_cue_candidates_prefers_evolving_story_window(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_drum_grid import aural_cue_candidates

    wav = _synth_story_track(tmp_path / "story.wav")
    aural_p = tmp_path / "story.aural"
    aural_build(path=str(wav), output_path=str(aural_p), profile="dj_prep")
    res = aural_cue_candidates(path=str(aural_p), duration_beats=384)
    top = res["candidates"][0]
    assert 352 <= top["duration_beats"] <= 672
    assert top["start_sec"] >= 50.0
    assert top["end_sec"] <= 226.0


def test_t1_f10_aural_cue_candidates_trims_minus26dbfs_outro_fade(tmp_path):
    from pocket_music.aural_drum_grid import aural_cue_candidates

    wav = _synth_story_track(tmp_path / "fade.wav", duration_sec=195.0, outro_start_sec=175.0)
    res = aural_cue_candidates(path=str(wav), duration_beats=384)
    top = res["candidates"][0]
    assert top["end_sec"] <= 176.0


def test_t1_f10_aural_cue_candidates_enforces_beat1_energy_gates(tmp_path):
    from pocket_music.aural_drum_grid import aural_cue_candidates

    wav = synth_groove(
        tmp_path / "silent_lead.wav", bpm=160.0, duration_sec=160.0, sr=16000, leading_silence_sec=10.0
    )
    res = aural_cue_candidates(path=str(wav), duration_beats=352)
    assert res["candidates"][0]["start_sec"] >= 9.0


def test_t1_f10_aural_cue_candidates_never_authorizes_automatic_edits(tmp_path):
    from pocket_music.aural_drum_grid import aural_cue_candidates

    wav = synth_groove(tmp_path / "auth.wav", bpm=160.0, duration_sec=150.0, sr=16000)
    res = aural_cue_candidates(path=str(wav), duration_beats=352)
    assert res["automatic_edit_authorized"] is False


def test_t1_f10_stem_separate_sam_trim_and_polish_preserves_raw_stems(tmp_path):
    from pocket_music.stem_isolation import stem_separate_sam

    wav = synth_groove(
        tmp_path / "raw_in.wav",
        bpm=124.0,
        duration_sec=6.0,
        sr=24000,
        leading_silence_sec=1.0,
        subtype="PCM_16",
    )
    ckpt = tmp_path / "ckpt"
    ckpt.mkdir()
    (ckpt / "config.json").write_text("{}", encoding="utf-8")
    runner = write_fake_sam_runner(tmp_path / "runner.py", mode="mid_side")
    res = stem_separate_sam(
        source_path=str(wav),
        output_dir=str(tmp_path / "sep_polish"),
        prompt="vocals",
        executable_path=sys.executable,
        checkpoint_path=str(ckpt),
        adapter="custom_subprocess_v1",
        custom_runner_path=str(runner),
        trim_and_polish=True,
    )
    raw_target = Path(res["outputs"]["target"]["path"])
    raw_res = Path(res["outputs"]["residual"]["path"])
    assert raw_target.is_file() and raw_res.is_file()
    raw_pcm, _ = sf.read(str(raw_target), dtype="float64")
    # Raw target retains initial silence; polished derivative is cropped/HPF'd separately.
    assert dbfs(raw_pcm[:12000]) < -50.0
    pol_path = res.get("polished_path") or (res.get("polished") or {}).get("path")
    assert pol_path and Path(pol_path).is_file()
    pol_pcm, pol_sr = sf.read(str(pol_path), dtype="float64")
    assert len(pol_pcm) < len(raw_pcm)
    assert dbfs(pol_pcm[: int(0.25 * pol_sr)]) >= -42.0
    assert (
        band_rms_db(pol_pcm, pol_sr, 30.0, 200.0)
        < band_rms_db(pol_pcm, pol_sr, 300.0, 4000.0) - 12.0
    )


def test_t2_f10_aural_cue_candidates_avoids_low_end_dropout_hole(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_drum_grid import aural_cue_candidates

    wav = synth_groove(
        tmp_path / "hole.wav",
        bpm=160.0,
        duration_sec=170.0,
        sr=16000,
        bass_dropout_span=(8.0, 26.0),
        evolving_pad=True,
    )
    aural_p = tmp_path / "hole.aural"
    aural_build(path=str(wav), output_path=str(aural_p), profile="dj_prep")
    res = aural_cue_candidates(path=str(aural_p), duration_beats=352)
    assert res["candidates"][0]["start_sec"] >= 20.0


def test_t2_f10_aural_cue_candidates_penalizes_semitone_clash_when_context_given(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_drum_grid import aural_cue_candidates

    wav = synth_groove(tmp_path / "key.wav", bpm=160.0, duration_sec=160.0, sr=16000, chord_key="C maj")
    aural_p = tmp_path / "key.aural"
    aural_build(path=str(wav), output_path=str(aural_p), profile="dj_prep")
    consonant = aural_cue_candidates(path=str(aural_p), duration_beats=352, prev_out_key="G maj")
    clashing = aural_cue_candidates(path=str(aural_p), duration_beats=352, prev_out_key="C# maj")
    assert consonant["candidates"][0]["score"] >= clashing["candidates"][0]["score"]


def test_t2_f10_aural_cue_candidates_handles_short_track_gracefully(tmp_path):
    from pocket_music.aural_drum_grid import aural_cue_candidates

    wav = synth_groove(tmp_path / "short.wav", bpm=124.0, duration_sec=40.0, sr=16000)
    try:
        res = aural_cue_candidates(path=str(wav), duration_beats=352)
        assert len(res["candidates"]) >= 1
    except PocketError as exc:
        msg = str(exc).lower()
        assert any(tok in msg for tok in ("short", "duration", "beat", "window", "length")), (
            f"Unexpected PocketError for short track: {exc}"
        )


def test_t2_f10_stem_separate_sam_default_false_leaves_zero_polished_outputs(tmp_path):
    from pocket_music.stem_isolation import stem_separate_sam

    wav = synth_groove(tmp_path / "raw_def.wav", duration_sec=2.0, sr=24000, subtype="PCM_16")
    ckpt = tmp_path / "ckpt"
    ckpt.mkdir()
    (ckpt / "config.json").write_text("{}", encoding="utf-8")
    runner = write_fake_sam_runner(tmp_path / "runner.py", mode="mid_side")
    res = stem_separate_sam(
        source_path=str(wav),
        output_dir=str(tmp_path / "sep_def"),
        prompt="drums",
        executable_path=sys.executable,
        checkpoint_path=str(ckpt),
        adapter="custom_subprocess_v1",
        custom_runner_path=str(runner),
    )
    assert res.get("polished_path") is None


def test_t2_f10_aural_cue_candidates_missing_file_raises_pocket_error(tmp_path):
    from pocket_music.aural_drum_grid import aural_cue_candidates

    with pytest.raises(PocketError, match=r"(?i)(exist|missing|not found|path|no such|file)"):
        aural_cue_candidates(path=str(tmp_path / "nope.wav"))


# ---------------------------------------------------------------------------
# F11: IMP-10 & IMP-12 recommended_bpm, 160-190 Prior, Full-Set Print (5 + 5)
# ---------------------------------------------------------------------------


def test_t1_f11_aural_tempo_summary_exposes_top_level_recommended_bpm(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_drum_grid import aural_tempo_summary

    wav = synth_groove(tmp_path / "t124.wav", bpm=124.0, duration_sec=24.0, sr=24000)
    aural_p = tmp_path / "t124.aural"
    aural_build(path=str(wav), output_path=str(aural_p), profile="dj_prep")
    summary = aural_tempo_summary(path=str(aural_p))
    assert "recommended_bpm" in summary
    assert abs(summary["recommended_bpm"] - 124.0) <= 0.25


def test_t1_f11_jungle_172bpm_dense_break_ranks_172_not_folded(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_drum_grid import aural_tempo_summary

    wav = synth_groove(tmp_path / "j172.wav", bpm=172.0, duration_sec=28.0, sr=24000, dense_break=True)
    aural_p = tmp_path / "j172.aural"
    aural_build(path=str(wav), output_path=str(aural_p), profile="dj_prep")
    summary = aural_tempo_summary(path=str(aural_p))
    assert abs(summary["recommended_bpm"] - 172.0) <= 1.5


def test_t1_f11_footwork_184bpm_dense_break_ranks_184_not_folded(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_drum_grid import aural_tempo_summary

    wav = synth_groove(tmp_path / "f184.wav", bpm=184.0, duration_sec=28.0, sr=24000, dense_break=True)
    aural_p = tmp_path / "f184.aural"
    aural_build(path=str(wav), output_path=str(aural_p), profile="dj_prep")
    summary = aural_tempo_summary(path=str(aural_p))
    assert abs(summary["recommended_bpm"] - 184.0) <= 1.5


def test_t1_f11_standard_124bpm_4onfloor_stays_at_124_not_doubled(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_drum_grid import aural_tempo_summary

    wav = synth_groove(tmp_path / "h124.wav", bpm=124.0, duration_sec=28.0, sr=24000)
    aural_p = tmp_path / "h124.aural"
    aural_build(path=str(wav), output_path=str(aural_p), profile="dj_prep")
    summary = aural_tempo_summary(path=str(aural_p))
    assert abs(summary["recommended_bpm"] - 124.0) <= 0.5


def test_t1_f11_set_audition_plan_opt_in_full_set_print_with_returns(tmp_path):
    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=24.0, sr=24000)
    w2 = synth_groove(tmp_path / "b.wav", bpm=124.0, duration_sec=24.0, sr=24000)
    build = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "build"),
        project_name="FullPrint",
        tempo_bpm=124.0,
        slots=[
            {
                "deck": "A",
                "source_path": str(w1),
                "duration_beats": 32,
                "native_bpm": 124.0,
                "reverb_throw": {"rel_start_beat": 20.0, "rel_end_beat": 32.0, "level": 0.18},
            },
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 32,
                "overlap_from_prev": 8,
                "native_bpm": 124.0,
            },
        ],
    )
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "build/build_manifest.json"),
        output_dir=str(tmp_path / "aud"),
        render_rough_preview=True,
        render_full_set=True,
    )
    full_wav = Path(plan["full_set_render_path"])
    assert full_wav.is_file()
    info = sf.info(str(full_wav))
    expected_sec = build["total_beats"] * (60.0 / 124.0)
    assert abs(info.duration - expected_sec) <= 1.0


def test_t2_f11_aural_tempo_summary_recommended_bpm_none_when_empty(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_drum_grid import aural_tempo_summary

    silent = tmp_path / "silent.wav"
    sf.write(str(silent), np.zeros((24000 * 6, 2)), 24000, subtype="PCM_16")
    aural_p = tmp_path / "silent.aural"
    aural_build(path=str(silent), output_path=str(aural_p), profile="signal")
    summary = aural_tempo_summary(path=str(aural_p))
    assert summary["recommended_bpm"] is None


def test_t2_f11_164bpm_edge_of_high_bpm_prior_beats_folded_3_4(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_drum_grid import aural_tempo_summary

    wav = synth_groove(tmp_path / "edge164.wav", bpm=164.0, duration_sec=28.0, sr=24000, dense_break=True)
    aural_p = tmp_path / "edge164.aural"
    aural_build(path=str(wav), output_path=str(aural_p), profile="dj_prep")
    summary = aural_tempo_summary(path=str(aural_p))
    assert abs(summary["recommended_bpm"] - 164.0) <= 1.5


def test_t2_f11_128bpm_with_16th_hats_does_not_jump_to_4_3_prior(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_drum_grid import aural_tempo_summary

    wav = synth_groove(tmp_path / "h128.wav", bpm=128.0, duration_sec=28.0, sr=24000, amp_hat=0.20)
    aural_p = tmp_path / "h128.aural"
    aural_build(path=str(wav), output_path=str(aural_p), profile="dj_prep")
    summary = aural_tempo_summary(path=str(aural_p))
    assert abs(summary["recommended_bpm"] - 128.0) <= 0.5


def test_t2_f11_imp10b_stem_extract_eq_snap_to_attack_without_aural_path_contract(tmp_path):
    from pocket_music.stem_isolation import stem_extract_eq

    wav = synth_groove(tmp_path / "stem.wav", bpm=124.0, duration_sec=6.0, sr=24000, subtype="PCM_16")
    out = tmp_path / "carved.wav"
    # Either explicit refusal (PocketError) or inline attack snap — never silent corruption.
    try:
        rec = stem_extract_eq(source_path=str(wav), output_path=str(out), snap_to_attack=True)
        assert Path(rec["output_path"]).is_file()
    except PocketError as exc:
        assert "aural_path" in str(exc)


def test_t2_f11_default_set_audition_plan_remains_transition_windowed(tmp_path):
    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=24.0, sr=24000)
    w2 = synth_groove(tmp_path / "b.wav", bpm=124.0, duration_sec=24.0, sr=24000)
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "build"),
        project_name="Windowed",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 32, "native_bpm": 124.0},
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 32,
                "overlap_from_prev": 8,
                "native_bpm": 124.0,
            },
        ],
    )
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "build/build_manifest.json"),
        output_dir=str(tmp_path / "aud_win"),
        render_rough_preview=True,
    )
    assert plan.get("full_set_render_path") is None


# ---------------------------------------------------------------------------
# F12: IMP-05 Steep Kick Pre-LPF (<=150 Hz) & >=-38 dBFS Vocal Masking (5+5)
# ---------------------------------------------------------------------------


def test_t1_f12_highpassed_380hz_vocal_yields_zero_false_kick_flams(tmp_path):
    from pocket_music.aural_handoff import aural_handoff

    sr = 48000
    dur = 10.0
    n = round(sr * dur)
    deck_a = np.zeros(n)
    kick = synth_kick(sr, amp=0.75)
    t = 0.25
    while t < dur - 0.2:
        place_hit(deck_a, kick, round(t * sr))
        t += 0.5
    voc_path = synth_vocal_stem(tmp_path / "voc380.wav", duration_sec=dur, sr=sr, amp=0.30, hpf_hz=380.0)
    deck_b, _ = sf.read(str(voc_path), dtype="float64")
    deck_b_mono = np.mean(deck_b, axis=1)
    manifest = make_handoff_manifest(
        tmp_path,
        "voc_clean",
        {"A": deck_a, "B": deck_b_mono},
        [{"id": "c1", "frame": 5 * sr, "producer": "synthetic-e2e/1", "overlap_bounds": [sr, 9 * sr]}],
        sr=sr,
    )
    res = aural_handoff(manifest_path=str(manifest), cue_id="c1", bands_profile="four_band")
    so = res["sustained_overlap"]
    assert sum(p["flam_kicks"] for p in so["kick_flam_pairs"]) == 0 and so["flam_detected"] is False


def test_t1_f12_real_lowend_70ms_kick_flam_detected(tmp_path):
    from pocket_music.aural_handoff import aural_handoff

    sr = 48000
    dur = 10.0
    n = round(sr * dur)
    deck_a = np.zeros(n)
    deck_b = np.zeros(n)
    kick = synth_kick(sr, amp=0.75)
    t = 0.25
    while t < dur - 0.25:
        place_hit(deck_a, kick, round(t * sr))
        place_hit(deck_b, kick, round((t + 0.070) * sr))
        t += 0.5
    manifest = make_handoff_manifest(
        tmp_path,
        "real_flam",
        {"A": deck_a, "B": deck_b},
        [{"id": "c1", "frame": 5 * sr, "producer": "synthetic-e2e/1", "overlap_bounds": [sr, 9 * sr]}],
        sr=sr,
    )
    res = aural_handoff(manifest_path=str(manifest), cue_id="c1", bands_profile="four_band")
    so = res["sustained_overlap"]
    assert so["flam_detected"] is True and sum(p["flam_kicks"] for p in so["kick_flam_pairs"]) >= 1


def test_t1_f12_low_over_mid_dominance_filters_mid_only_percussion(tmp_path):
    from pocket_music.aural_handoff import aural_handoff

    sr = 48000
    dur = 10.0
    n = round(sr * dur)
    deck_a = np.zeros(n)
    deck_b = np.zeros(n)
    kick = synth_kick(sr, amp=0.75)
    hat = synth_hat(sr, amp=0.45)
    t = 0.25
    while t < dur - 0.25:
        place_hit(deck_a, kick, round(t * sr))
        place_hit(deck_b, hat, round((t + 0.045) * sr))
        t += 0.5
    manifest = make_handoff_manifest(
        tmp_path,
        "mid_only",
        {"A": deck_a, "B": deck_b},
        [{"id": "c1", "frame": 5 * sr, "producer": "synthetic-e2e/1", "overlap_bounds": [sr, 9 * sr]}],
        sr=sr,
    )
    res = aural_handoff(manifest_path=str(manifest), cue_id="c1", bands_profile="four_band")
    assert sum(p["flam_kicks"] for p in res["sustained_overlap"]["kick_flam_pairs"]) == 0


def test_t1_f12_energy_weighted_vocal_lead_masking_measured_on_active_cells(tmp_path):
    from pocket_music.aural_handoff import aural_handoff

    sr = 48000
    dur = 10.0
    n = round(sr * dur)
    voc_p = synth_vocal_stem(tmp_path / "voc.wav", duration_sec=dur, sr=sr, amp=0.35, hpf_hz=380.0)
    voc_arr, _ = sf.read(str(voc_p), dtype="float64")
    deck_a = np.mean(voc_arr, axis=1)
    # Competing vocal-band tone on deck B masks lead deck A.
    t = np.arange(n, dtype=np.float64) / sr
    deck_b = 0.55 * np.sin(2.0 * math.pi * 1800.0 * t)
    manifest = make_handoff_manifest(
        tmp_path,
        "voc_mask",
        {"A": deck_a, "B": deck_b},
        [{"id": "c1", "frame": 5 * sr, "producer": "synthetic-e2e/1", "overlap_bounds": [sr, 9 * sr]}],
        sr=sr,
    )
    res = aural_handoff(manifest_path=str(manifest), cue_id="c1", bands_profile="four_band", lead_deck_id="A")
    assert res["sustained_overlap"]["vocal_lead_masking"]["masking_fraction"] > 0.5


def test_t1_f12_aural_handoff_batch_summarizes_cues_with_single_hash(tmp_path):
    from pocket_music.aural_handoff import aural_handoff_batch

    sr = 48000
    dur = 12.0
    n = round(sr * dur)
    deck_a = np.zeros(n)
    deck_b = np.zeros(n)
    kick = synth_kick(sr, amp=0.75)
    t = 0.25
    while t < dur - 0.25:
        place_hit(deck_a, kick, round(t * sr))
        if t >= 6.0:
            place_hit(deck_b, kick, round((t + 0.065) * sr))
        t += 0.5
    manifest = make_handoff_manifest(
        tmp_path,
        "batch",
        {"A": deck_a, "B": deck_b},
        [
            {
                "id": "clean",
                "frame": int(2.75 * sr),
                "producer": "synthetic-e2e/1",
                "overlap_bounds": [int(0.5 * sr), int(5.0 * sr)],
            },
            {
                "id": "flam",
                "frame": int(8.75 * sr),
                "producer": "synthetic-e2e/1",
                "overlap_bounds": [int(6.5 * sr), int(11.0 * sr)],
            },
        ],
        sr=sr,
    )
    batch = aural_handoff_batch(manifest_path=str(manifest), bands_profile="four_band")
    assert batch["summary"]["total_cues"] == 2
    assert batch["summary"]["flam_cues"] == ["flam"] and batch["hashed_files_count"] == 3


def test_t2_f12_quiet_breath_cells_below_minus38_do_not_inflate_vocal_masking(tmp_path):
    from pocket_music.aural_handoff import aural_handoff

    sr = 48000
    dur = 10.0
    n = round(sr * dur)
    # Lead vocal is active only [1.0..2.0s]; [2.0..9.0s] is ultra-quiet breath (< -38 dBFS).
    voc_p = synth_vocal_stem(
        tmp_path / "breath.wav",
        duration_sec=dur,
        sr=sr,
        amp=0.35,
        active_spans=[(1.0, 2.0)],
        breath_spans=[(2.0, 9.0)],
    )
    voc_arr, _ = sf.read(str(voc_p), dtype="float64")
    deck_a = np.mean(voc_arr, axis=1)
    t = np.arange(n, dtype=np.float64) / sr
    # Deck B plays moderate vocal-band pad only during breath [2.5..9.0s], NOT during active [1.0..2.0s].
    deck_b = np.zeros(n)
    deck_b[int(2.5 * sr) :] = 0.15 * np.sin(2.0 * math.pi * 1700.0 * t[int(2.5 * sr) :])
    manifest = make_handoff_manifest(
        tmp_path,
        "breath_mask",
        {"A": deck_a, "B": deck_b},
        [{"id": "c1", "frame": 5 * sr, "producer": "synthetic-e2e/1", "overlap_bounds": [sr, 9 * sr]}],
        sr=sr,
    )
    res = aural_handoff(manifest_path=str(manifest), cue_id="c1", bands_profile="four_band", lead_deck_id="A")
    assert res["sustained_overlap"]["vocal_lead_masking"]["masking_fraction"] < 0.25


def test_t2_f12_loud_600hz_vocal_with_zero_sub_triggers_zero_flams(tmp_path):
    from pocket_music.aural_handoff import aural_handoff

    sr = 48000
    dur = 8.0
    n = round(sr * dur)
    deck_a = np.zeros(n)
    kick = synth_kick(sr, amp=0.72)
    t = 0.25
    while t < dur - 0.2:
        place_hit(deck_a, kick, round(t * sr))
        t += 0.5
    tt = np.arange(n, dtype=np.float64) / sr
    deck_b = 0.45 * np.sin(2.0 * math.pi * 600.0 * tt) * (np.sin(2.0 * math.pi * 2.0 * tt) > 0)
    manifest = make_handoff_manifest(
        tmp_path,
        "v600",
        {"A": deck_a, "B": deck_b},
        [
            {
                "id": "c1",
                "frame": 4 * sr,
                "producer": "synthetic-e2e/1",
                "overlap_bounds": [int(0.5 * sr), int(7.5 * sr)],
            }
        ],
        sr=sr,
    )
    res = aural_handoff(manifest_path=str(manifest), cue_id="c1", bands_profile="four_band")
    assert sum(p["flam_kicks"] for p in res["sustained_overlap"]["kick_flam_pairs"]) == 0


def test_t2_f12_40ms_kick_overlap_triggers_flam_above_12ms_threshold(tmp_path):
    from pocket_music.aural_handoff import aural_handoff

    sr = 48000
    dur = 8.0
    n = round(sr * dur)
    deck_a = np.zeros(n)
    deck_b = np.zeros(n)
    kick = synth_kick(sr, amp=0.72)
    t = 0.25
    while t < dur - 0.2:
        place_hit(deck_a, kick, round(t * sr))
        place_hit(deck_b, kick, round((t + 0.040) * sr))
        t += 0.5
    manifest = make_handoff_manifest(
        tmp_path,
        "f40",
        {"A": deck_a, "B": deck_b},
        [
            {
                "id": "c1",
                "frame": 4 * sr,
                "producer": "synthetic-e2e/1",
                "overlap_bounds": [int(0.5 * sr), int(7.5 * sr)],
            }
        ],
        sr=sr,
    )
    res = aural_handoff(manifest_path=str(manifest), cue_id="c1", flam_threshold_ms=12.0)
    assert res["sustained_overlap"]["flam_detected"] is True


def test_t2_f12_invalid_flam_threshold_raises_pocket_error(tmp_path):
    from pocket_music.aural_handoff import aural_handoff

    sr = 48000
    arr = np.zeros(sr * 2)
    manifest = make_handoff_manifest(
        tmp_path,
        "bad_thr",
        {"A": arr, "B": arr},
        [
            {
                "id": "c1",
                "frame": sr,
                "producer": "synthetic-e2e/1",
                "overlap_bounds": [sr // 2, (3 * sr) // 2],
            }
        ],
        sr=sr,
    )
    with pytest.raises(PocketError, match=r"(?i)(flam|threshold)"):
        aural_handoff(manifest_path=str(manifest), cue_id="c1", flam_threshold_ms=0.0)


def test_t2_f12_compare_manifest_reports_resolved_flams(tmp_path):
    from pocket_music.aural_handoff import aural_handoff

    sr = 48000
    dur = 8.0
    n = round(sr * dur)
    deck_a = np.zeros(n)
    deck_b_flam = np.zeros(n)
    deck_b_clean = np.zeros(n)
    kick = synth_kick(sr, amp=0.72)
    t = 0.25
    while t < dur - 0.2:
        place_hit(deck_a, kick, round(t * sr))
        place_hit(deck_b_flam, kick, round((t + 0.060) * sr))
        place_hit(deck_b_clean, kick, round((t + 0.002) * sr))
        t += 0.5
    sos = butter(4, 240.0, btype="highpass", fs=sr, output="sos")
    deck_b_clean = sosfiltfilt(sos, deck_b_clean)
    cues = [{"id": "c1", "frame": 4 * sr, "producer": "synthetic-e2e/1", "overlap_bounds": [sr, 7 * sr]}]
    m_base = make_handoff_manifest(
        tmp_path,
        "base",
        {"A": deck_a, "B": deck_b_flam},
        cues,
        clock_id="clk-cmp",
        rendition="base",
    )
    m_fix = make_handoff_manifest(
        tmp_path,
        "fix",
        {"A": deck_a, "B": deck_b_clean},
        cues,
        clock_id="clk-cmp",
        rendition="fix",
    )
    cmp_res = aural_handoff(
        manifest_path=str(m_fix),
        compare_manifest_path=str(m_base),
        cue_id="c1",
        bands_profile="four_band",
    )
    assert cmp_res["schema"] == "pocket.aural-handoff-comparison/v1"
    assert cmp_res["reference"]["sustained_overlap"]["flam_detected"] is False
    assert cmp_res["candidate"]["sustained_overlap"]["flam_detected"] is True


# ---------------------------------------------------------------------------
# F13: IMP-18, IMP-21, IMP-25 aural_layer_audit (5 Tier 1 + 5 Tier 2)
# ---------------------------------------------------------------------------


def test_t1_f13_layer_audit_passes_sub_sixteenth_locked_perc_layer(tmp_path):
    from pocket_music.aural_harmony import aural_layer_audit

    host = synth_groove(tmp_path / "host.wav", bpm=124.0, duration_sec=16.0, sr=24000, chord_key="C maj")
    layer = synth_groove(
        tmp_path / "layer.wav", bpm=124.0, duration_sec=16.0, sr=24000, chord_key="C maj", amp_pad=0.05
    )
    res = aural_layer_audit(host_path=str(host), layer_path=str(layer), bpm=124.0)
    assert res["phase_locked"] is True
    assert abs(res["lag_ms"]) <= 15.0
    assert abs(res["delta_bpm"]) <= 1.0


def test_t1_f13_layer_audit_does_not_false_flam_170bpm_16th_syncopation(tmp_path):
    from pocket_music.aural_harmony import aural_layer_audit

    sr = 24000
    bpm = 170.0
    period = 60.0 / bpm
    host = synth_groove(tmp_path / "h170.wav", bpm=bpm, duration_sec=16.0, sr=sr)
    # Layer carries an on-grid 0.15 quarter-note anchor plus loud 16th syncopations (0.25/0.75b = 88.2 ms).
    # Cap < 0.19b (67.1 ms) locks cleanly to 0 ms instead of false-locking onto the +88.2 ms syncopation.
    n = round(16.0 * sr)
    sig = np.zeros(n)
    hat = synth_hat(sr, amp=1.0)
    t = 0.0
    while t + period < 16.0:
        place_hit(sig, hat, round(t * sr), gain=0.15)
        place_hit(sig, hat, round((t + 0.25 * period) * sr), gain=0.35)
        place_hit(sig, hat, round((t + 0.75 * period) * sr), gain=0.35)
        t += period
    layer = tmp_path / "l170_16th.wav"
    sf.write(str(layer), np.column_stack([sig, sig]), sr, subtype="PCM_24")
    res = aural_layer_audit(host_path=str(host), layer_path=str(layer), bpm=bpm)
    assert res["phase_locked"] is True and abs(res["lag_ms"]) <= 15.0


def test_t1_f13_layer_audit_reports_300_3500hz_crowding_delta(tmp_path):
    from pocket_music.aural_harmony import aural_layer_audit

    host = synth_groove(tmp_path / "h.wav", bpm=124.0, duration_sec=12.0, sr=24000, amp_pad=0.04)
    # Layer adds loud 1200 Hz mid energy inside 300-3500 Hz.
    t = np.arange(24000 * 12) / 24000
    mid = 0.35 * np.sin(2.0 * math.pi * 1200.0 * t)
    layer = tmp_path / "mid_crowd.wav"
    sf.write(str(layer), np.column_stack([mid, mid]), 24000, subtype="PCM_24")
    res = aural_layer_audit(host_path=str(host), layer_path=str(layer), bpm=124.0)
    assert res["mid_crowding_db"] > 3.0


def test_t1_f13_layer_audit_measures_sub125hz_floor_continuity(tmp_path):
    from pocket_music.aural_harmony import aural_layer_audit

    host = synth_groove(tmp_path / "h.wav", bpm=124.0, duration_sec=12.0, sr=24000, amp_kick=0.70)
    layer = synth_groove(tmp_path / "l.wav", bpm=124.0, duration_sec=12.0, sr=24000, amp_kick=0.45)
    res = aural_layer_audit(host_path=str(host), layer_path=str(layer), bpm=124.0)
    assert "sub_floor_dbfs" in res and res["sub_floor_dbfs"] > -36.0


def test_t1_f13_layer_audit_assesses_chroma_clash_with_no_auto_edit(tmp_path):
    from pocket_music.aural_harmony import aural_layer_audit

    host = synth_groove(
        tmp_path / "hc.wav", bpm=124.0, duration_sec=12.0, sr=24000, chord_key="C maj", amp_pad=0.25
    )
    layer = synth_groove(
        tmp_path / "lc.wav", bpm=124.0, duration_sec=12.0, sr=24000, chord_key="C maj", amp_pad=0.25
    )
    res = aural_layer_audit(host_path=str(host), layer_path=str(layer), bpm=124.0)
    assert res["automatic_edit_authorized"] is False
    assert res["chroma_clash"] is False


def test_t2_f13_layer_audit_flags_drifted_layer_over_15ms(tmp_path):
    from pocket_music.aural_harmony import aural_layer_audit

    host = synth_groove(tmp_path / "h.wav", bpm=124.0, duration_sec=16.0, sr=24000)
    layer = synth_groove(
        tmp_path / "l_lag.wav", bpm=124.0, duration_sec=16.0, sr=24000, origin_offset_sec=0.045
    )
    res = aural_layer_audit(host_path=str(host), layer_path=str(layer), bpm=124.0)
    assert res["phase_locked"] is False or abs(res["lag_ms"]) > 15.0


def test_t2_f13_layer_audit_flags_tempo_mismatch_over_1bpm(tmp_path):
    from pocket_music.aural_harmony import aural_layer_audit

    host = synth_groove(tmp_path / "h124.wav", bpm=124.0, duration_sec=16.0, sr=24000)
    layer = synth_groove(tmp_path / "l131.wav", bpm=131.0, duration_sec=16.0, sr=24000)
    res = aural_layer_audit(host_path=str(host), layer_path=str(layer), bpm=124.0)
    assert res["phase_locked"] is False or abs(res["delta_bpm"]) > 1.0


def test_t2_f13_layer_audit_flags_semitone_clashing_tonal_layer(tmp_path):
    from pocket_music.aural_harmony import aural_layer_audit

    host = synth_groove(
        tmp_path / "hc.wav",
        bpm=124.0,
        duration_sec=14.0,
        sr=24000,
        chord_key="C maj",
        amp_pad=0.30,
        amp_kick=0.2,
    )
    layer = synth_groove(
        tmp_path / "lcs.wav",
        bpm=124.0,
        duration_sec=14.0,
        sr=24000,
        chord_key="B maj",
        amp_pad=0.30,
        amp_kick=0.2,
    )
    res = aural_layer_audit(host_path=str(host), layer_path=str(layer), bpm=124.0)
    assert res["chroma_clash"] is True


def test_t2_f13_layer_audit_flags_hollow_380hz_hpf_sub_floor(tmp_path):
    from pocket_music.aural_harmony import aural_layer_audit

    host = synth_vocal_stem(tmp_path / "h_hollow.wav", duration_sec=12.0, sr=24000, hpf_hz=380.0)
    layer = synth_vocal_stem(tmp_path / "l_hollow.wav", duration_sec=12.0, sr=24000, hpf_hz=380.0)
    res = aural_layer_audit(host_path=str(host), layer_path=str(layer), bpm=124.0)
    assert res["sub_floor_ok"] is False or res["sub_floor_dbfs"] < -40.0


def test_t2_f13_layer_audit_refuses_missing_or_mismatched_sample_rate(tmp_path):
    from pocket_music.aural_harmony import aural_layer_audit

    w24 = synth_groove(tmp_path / "w24.wav", bpm=124.0, duration_sec=6.0, sr=24000)
    w48 = synth_groove(tmp_path / "w48.wav", bpm=124.0, duration_sec=6.0, sr=48000)
    with pytest.raises(PocketError, match=r"(?i)(sample_rate|sample rate|rate|mismatch|clock)"):
        aural_layer_audit(host_path=str(w24), layer_path=str(w48), bpm=124.0)
    with pytest.raises(PocketError, match=r"(?i)(exist|missing|not found|no such|file|path)"):
        aural_layer_audit(host_path=str(w24), layer_path=str(tmp_path / "missing.wav"), bpm=124.0)


# ---------------------------------------------------------------------------
# F18: IMP-11 & IMP-13 Continuous Tempo Curve & Overlap Phase Solver (5 + 5)
# ---------------------------------------------------------------------------


def test_t1_f18_build_continuous_tempo_curve_zero_drift_overlap_plateaus():
    from pocket_music.set_build_als import build_continuous_tempo_curve

    slots = [
        {"arr_start": 0.0, "arr_end": 96.0, "overlap_in": 0.0, "overlap_out": 32.0, "play_bpm": 122.0},
        {"arr_start": 64.0, "arr_end": 160.0, "overlap_in": 32.0, "overlap_out": 32.0, "play_bpm": 126.0},
        {"arr_start": 128.0, "arr_end": 224.0, "overlap_in": 32.0, "overlap_out": 0.0, "play_bpm": 130.0},
    ]
    curve = build_continuous_tempo_curve(slots)
    # Check overlap [64, 96] and [128, 160] have 0.00 BPM drift.
    ov1 = [bpm for beat, bpm in curve if 64.0 <= beat <= 96.0]
    ov2 = [bpm for beat, bpm in curve if 128.0 <= beat <= 160.0]
    assert max(ov1) - min(ov1) < 1e-6
    assert max(ov2) - min(ov2) < 1e-6


def test_t1_f18_build_continuous_tempo_curve_smooth_linear_solo_glides():
    from pocket_music.set_build_als import build_continuous_tempo_curve

    slots = [
        {"arr_start": 0.0, "arr_end": 96.0, "overlap_in": 0.0, "overlap_out": 16.0, "play_bpm": 120.0},
        {"arr_start": 80.0, "arr_end": 240.0, "overlap_in": 16.0, "overlap_out": 16.0, "play_bpm": 128.0},
        {"arr_start": 224.0, "arr_end": 320.0, "overlap_in": 16.0, "overlap_out": 0.0, "play_bpm": 132.0},
    ]
    curve = build_continuous_tempo_curve(slots)
    # Solo body of slot 1 [96, 224] moves monotonically from seam1 (~124) toward seam2 (~130).
    solo_pts = [(b, v) for b, v in curve if 96.0 <= b <= 224.0]
    assert len(solo_pts) >= 2
    assert solo_pts[-1][1] > solo_pts[0][1]


def test_t1_f18_build_continuous_tempo_curve_steps_only_at_metric_mod_indices():
    from pocket_music.set_build_als import build_continuous_tempo_curve

    slots = [
        {"arr_start": 0.0, "arr_end": 96.0, "overlap_in": 0.0, "overlap_out": 16.0, "play_bpm": 124.0},
        {"arr_start": 80.0, "arr_end": 192.0, "overlap_in": 16.0, "overlap_out": 4.0, "play_bpm": 124.0},
        {"arr_start": 188.0, "arr_end": 288.0, "overlap_in": 4.0, "overlap_out": 0.0, "play_bpm": 168.0},
    ]
    curve = build_continuous_tempo_curve(slots, metric_mod_indices=[2])
    # Step jump happens at slot 2 start (188.0), not slot 1.
    pre_step = [v for b, v in curve if b < 188.0]
    post_step = [v for b, v in curve if b >= 188.0]
    assert max(pre_step) <= 125.0 and min(post_step) >= 167.0


def test_t1_f18_solve_all_overlap_phases_anchors_at_loop_start_beat(tmp_path):
    from pocket_music.set_build_als import solve_all_overlap_phases

    w_a = synth_groove(tmp_path / "pa.wav", bpm=120.0, duration_sec=32.0, sr=24000)
    # Incoming clip enters at loop_start_beat=16.0 (8.0s) with 45 ms phase shift.
    w_b = synth_groove(tmp_path / "pb.wav", bpm=120.0, duration_sec=32.0, sr=24000, origin_offset_sec=0.045)
    slots = [
        {
            "source_path": str(w_a),
            "arr_start_beat": 0.0,
            "duration_beats": 48.0,
            "loop_start_beat": 0.0,
            "warp_markers": [(0.0, 0.0), (24.0, 48.0)],
        },
        {
            "source_path": str(w_b),
            "arr_start_beat": 32.0,
            "duration_beats": 48.0,
            "overlap_from_prev": 16.0,
            "loop_start_beat": 16.0,
            "warp_markers": [(0.045, 0.0), (24.045, 48.0)],
        },
    ]
    solved = solve_all_overlap_phases(slots)
    assert len(solved) == 2
    assert solved[1]["overlap_phase_verified"] is True


def test_t1_f18_solve_all_overlap_phases_eliminates_phase_flags_post_shift(tmp_path):
    from pocket_music.set_build_als import solve_all_overlap_phases

    w_a = synth_groove(tmp_path / "qa.wav", bpm=120.0, duration_sec=32.0, sr=24000)
    w_b = synth_groove(tmp_path / "qb.wav", bpm=120.0, duration_sec=32.0, sr=24000, origin_offset_sec=0.060)
    slots = [
        {
            "source_path": str(w_a),
            "arr_start_beat": 0.0,
            "duration_beats": 48.0,
            "loop_start_beat": 0.0,
            "warp_markers": [(0.0, 0.0), (24.0, 48.0)],
        },
        {
            "source_path": str(w_b),
            "arr_start_beat": 32.0,
            "duration_beats": 48.0,
            "overlap_from_prev": 16.0,
            "loop_start_beat": 0.0,
            "warp_markers": [(0.0, 0.0), (24.0, 48.0)],
        },
    ]
    solved = solve_all_overlap_phases(slots)
    assert abs(solved[1]["post_shift_lag_ms"]) <= 15.0


def test_t2_f18_step_tempo_outside_metric_mod_indices_refused(tmp_path):
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=120.0, duration_sec=24.0, sr=24000)
    w2 = synth_groove(tmp_path / "b.wav", bpm=168.0, duration_sec=24.0, sr=24000, dense_break=True)
    with pytest.raises(PocketError, match=r"(?i)(tempo|metric_mod|step|jump|plateau|chapter_breath)"):
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp_path / "bad_step"),
            project_name="BadStep",
            tempo_bpm=120.0,
            tempo_curve=[[0.0, 120.0], [27.98, 120.0], [28.0, 168.0], [60.0, 168.0]],
            slots=[
                {"deck": "A", "source_path": str(w1), "duration_beats": 32.0, "native_bpm": 120.0},
                {
                    "deck": "B",
                    "source_path": str(w2),
                    "duration_beats": 32.0,
                    "overlap_from_prev": 4.0,
                    "native_bpm": 168.0,
                },
            ],
        )


def test_t2_f18_mid_overlap_ramp_fails_imp11_beat_lock_gate(tmp_path):
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=120.0, duration_sec=24.0, sr=24000)
    w2 = synth_groove(tmp_path / "b.wav", bpm=120.0, duration_sec=24.0, sr=24000)
    with pytest.raises(PocketError, match=r"(?i)(overlap|plateau|ramp|drift|tempo|beat.?lock)"):
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp_path / "ramp_ov"),
            project_name="RampOv",
            tempo_bpm=120.0,
            tempo_curve=[[0.0, 120.0], [24.0, 120.0], [32.0, 126.0], [56.0, 126.0]],
            slots=[
                {"deck": "A", "source_path": str(w1), "duration_beats": 32, "native_bpm": 120.0},
                {
                    "deck": "B",
                    "source_path": str(w2),
                    "duration_beats": 32,
                    "overlap_from_prev": 8,
                    "native_bpm": 120.0,
                },
            ],
        )


def test_t2_f18_solve_overlap_phases_fixes_45ms_offset_at_loop_start_32(tmp_path):
    from pocket_music.set_build_als import solve_all_overlap_phases

    w_a = synth_groove(tmp_path / "sa.wav", bpm=120.0, duration_sec=32.0, sr=24000)
    w_b = synth_groove(tmp_path / "sb.wav", bpm=120.0, duration_sec=32.0, sr=24000, origin_offset_sec=0.045)
    slots = [
        {
            "source_path": str(w_a),
            "arr_start_beat": 0.0,
            "duration_beats": 48.0,
            "loop_start_beat": 0.0,
            "warp_markers": [(0.0, 0.0), (24.0, 48.0)],
        },
        {
            "source_path": str(w_b),
            "arr_start_beat": 32.0,
            "duration_beats": 48.0,
            "overlap_from_prev": 16.0,
            "loop_start_beat": 32.0,
            "warp_markers": [(0.0, 0.0), (24.0, 48.0)],
        },
    ]
    solved = solve_all_overlap_phases(slots)
    assert abs(solved[1]["post_shift_lag_ms"]) <= 15.0


def test_t2_f18_solve_overlap_phases_flags_unaligned_rubato_intro(tmp_path):
    from pocket_music.set_build_als import solve_all_overlap_phases

    w_a = synth_groove(tmp_path / "ra.wav", bpm=120.0, duration_sec=32.0, sr=24000)
    w_b = synth_groove(tmp_path / "rb_rubato.wav", bpm=115.0, ramp_bpm_end=132.0, duration_sec=32.0, sr=24000)
    slots = [
        {
            "source_path": str(w_a),
            "arr_start_beat": 0.0,
            "duration_beats": 48.0,
            "loop_start_beat": 0.0,
            "warp_markers": [(0.0, 0.0), (24.0, 48.0)],
        },
        {
            "source_path": str(w_b),
            "arr_start_beat": 32.0,
            "duration_beats": 48.0,
            "overlap_from_prev": 16.0,
            "loop_start_beat": 0.0,
            "warp_markers": [(0.0, 0.0), (24.0, 48.0)],
        },
    ]
    solved = solve_all_overlap_phases(slots)
    assert solved[1]["overlap_phase_verified"] is False or abs(solved[1]["post_shift_lag_ms"]) > 10.0


def test_t2_f18_solve_overlap_phases_preserves_monotonic_markers_and_loop_start(tmp_path):
    from pocket_music.set_build_als import solve_all_overlap_phases

    w_a = synth_groove(tmp_path / "ma.wav", bpm=120.0, duration_sec=32.0, sr=24000)
    w_b = synth_groove(tmp_path / "mb.wav", bpm=120.0, duration_sec=32.0, sr=24000, origin_offset_sec=0.040)
    slots = [
        {
            "source_path": str(w_a),
            "arr_start_beat": 0.0,
            "duration_beats": 48.0,
            "loop_start_beat": 0.0,
            "warp_markers": [(0.0, 0.0), (24.0, 48.0)],
        },
        {
            "source_path": str(w_b),
            "arr_start_beat": 32.0,
            "duration_beats": 48.0,
            "overlap_from_prev": 16.0,
            "loop_start_beat": 4.0,
            "warp_markers": [(0.0, 0.0), (24.0, 48.0)],
        },
    ]
    solved = solve_all_overlap_phases(slots)
    wm = solved[1]["warp_markers"]
    assert all(wm[i][0] < wm[i + 1][0] and wm[i][1] < wm[i + 1][1] for i in range(len(wm) - 1))
    assert math.ceil(wm[0][1] - 1e-6) <= solved[1]["loop_start_beat"]


# ---------------------------------------------------------------------------
# F19: IMP-23, IMP-24, IMP-26 4-Band Choreography, Dub FX & -18 dBFS Staging
# ---------------------------------------------------------------------------


def test_t1_f19_harmonic_weave_applies_4band_duet_and_bass_swap(tmp_path):
    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(
        tmp_path / "a.wav", bpm=124.0, duration_sec=36.0, sr=24000, chord_key="C maj", amp_pad=0.22
    )
    w2 = synth_groove(
        tmp_path / "b.wav", bpm=124.0, duration_sec=36.0, sr=24000, chord_key="G maj", amp_pad=0.22
    )
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "hw"),
        project_name="HarmonicWeave",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 64.0, "native_bpm": 124.0},
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 64.0,
                "overlap_from_prev": 48.0,
                "transition_mode": "harmonic_weave",
                "native_bpm": 124.0,
            },
        ],
    )
    assert res["slots"][1]["transition_mode"] == "harmonic_weave"
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "hw/build_manifest.json"),
        output_dir=str(tmp_path / "hw_aud"),
        render_rough_preview=True,
        render_full_set=True,
    )
    hm_path = Path(plan["handoff_batch_manifest_path"])
    hm = json.loads(hm_path.read_text(encoding="utf-8"))
    by_deck = {d["id"]: (hm_path.parent / d["path"]) for d in hm["decks"]}
    pcm_a, sr_a = sf.read(str(by_deck["A"]), dtype="float64")
    pcm_b, sr_b = sf.read(str(by_deck["B"]), dtype="float64")
    tr = plan["transitions"][0]
    beat_sec = 60.0 / 124.0
    ov0_s = max(0.0, 16.0 * beat_sec - float(tr["window_start_sec"]))
    ov1_s = min(len(pcm_a) / sr_a, 64.0 * beat_sec - float(tr["window_start_sec"]))
    q_len = int(round(12.0 * beat_sec * sr_a))
    i0, i1 = int(round(ov0_s * sr_a)), int(round(ov1_s * sr_a))
    mid = (i0 + i1) // 2
    half_mid = int(round(4.0 * beat_sec * sr_a))
    assert (
        band_rms_db(pcm_a[i0 : i0 + q_len], sr_a, 20.0, 135.0)
        - band_rms_db(pcm_a[i1 - q_len : i1], sr_a, 20.0, 135.0)
        >= 6.0
    )
    assert (
        band_rms_db(pcm_b[i1 - q_len : i1], sr_b, 20.0, 135.0)
        - band_rms_db(pcm_b[i0 : i0 + q_len], sr_b, 20.0, 135.0)
        >= 6.0
    )
    assert band_rms_db(pcm_a[mid - half_mid : mid + half_mid], sr_a, 360.0, 2600.0) > -35.0
    assert band_rms_db(pcm_b[mid - half_mid : mid + half_mid], sr_b, 360.0, 2600.0) > -35.0


def test_t1_f19_stem_handoff_injects_minus9db_mid_carve_on_distant_pair(tmp_path):
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=36.0, sr=24000, chord_key="C maj")
    w2 = synth_groove(tmp_path / "b.wav", bpm=124.0, duration_sec=36.0, sr=24000, chord_key="F# maj")
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "sh"),
        project_name="StemHandoff",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 64.0, "native_bpm": 124.0},
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 64.0,
                "overlap_from_prev": 48.0,
                "transition_mode": "stem_handoff",
                "native_bpm": 124.0,
            },
        ],
    )
    assert res["slots"][1]["transition_mode"] == "stem_handoff"
    mids = res["slots"][1].get("mid_gain_db") or []
    assert any(abs(m["gain_db"] - (-9.0)) < 1e-3 for m in mids)


def test_t1_f19_chapter_breath_allowed_on_declared_metric_modulation(tmp_path):
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=24.0, sr=24000)
    w2 = synth_groove(tmp_path / "b.wav", bpm=168.0, duration_sec=24.0, sr=24000, dense_break=True)
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "cb"),
        project_name="ChapterBreath",
        tempo_bpm=124.0,
        metric_mod_indices=[1],
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 32.0, "native_bpm": 124.0},
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 32.0,
                "overlap_from_prev": 4.0,
                "transition_mode": "chapter_breath",
                "native_bpm": 168.0,
            },
        ],
    )
    assert res["slots"][1]["transition_mode"] == "chapter_breath"


def test_t1_f19_local_bpm_synced_dub_fx_recorded_in_audition_plan(tmp_path):
    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=120.0, duration_sec=20.0, sr=24000)
    w2 = synth_groove(tmp_path / "b.wav", bpm=140.0, duration_sec=20.0, sr=24000)
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "dub_build"),
        project_name="DubFX",
        tempo_bpm=120.0,
        metric_mod_indices=[1],
        tempo_curve=[[0.0, 120.0], [31.98, 120.0], [32.0, 140.0], [64.0, 140.0]],
        slots=[
            {
                "deck": "A",
                "source_path": str(w1),
                "duration_beats": 32.0,
                "native_bpm": 120.0,
                "delay_throw": {"rel_start_beat": 20.0, "rel_end_beat": 32.0, "level": 0.18},
            },
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 32.0,
                "overlap_from_prev": 4.0,
                "transition_mode": "chapter_breath",
                "native_bpm": 140.0,
                "delay_throw": {"rel_start_beat": 20.0, "rel_end_beat": 32.0, "level": 0.18},
            },
        ],
    )
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "dub_build/build_manifest.json"),
        output_dir=str(tmp_path / "dub_aud"),
        render_rough_preview=True,
        render_full_set=True,
    )
    full_path = Path(plan["full_set_render_path"])
    assert full_path.is_file()
    pcm, _ = sf.read(str(full_path), dtype="float64")
    assert dbfs(pcm) > -35.0
    dub_events = plan.get("dub_fx_events") or plan.get("send_fx_events") or []
    assert len(dub_events) >= 2
    bpms = [round(float(e["local_bpm"]), 1) for e in dub_events]
    assert any(abs(b - 120.0) <= 1.0 for b in bpms) and any(abs(b - 140.0) <= 1.0 for b in bpms)
    delays = [float(e["delay_ms"]) for e in dub_events if "delay_ms" in e]
    if delays:
        assert abs(delays[0] - 375.0) <= 5.0 and abs(delays[-1] - 321.4) <= 5.0


def test_t1_f19_open_staging_holds_minus18_rms_minus1_50_peak_and_gain_cap(tmp_path):
    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    # Very quiet groove to exercise gain_linear <= 1.28 cap and open -18 dBFS / -1.50 dBFS master.
    w1 = synth_groove(
        tmp_path / "q1.wav", bpm=124.0, duration_sec=20.0, sr=24000, amp_kick=0.25, amp_pad=0.04
    )
    w2 = synth_groove(
        tmp_path / "q2.wav", bpm=124.0, duration_sec=20.0, sr=24000, amp_kick=0.65, amp_pad=0.18
    )
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "open_build"),
        project_name="OpenStage",
        tempo_bpm=124.0,
        loudness_mode="headroom_contour",
        target_lufs_curve=[-18.0, -18.0],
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
        build_manifest_path=str(tmp_path / "open_build/build_manifest.json"),
        output_dir=str(tmp_path / "open_aud"),
        render_rough_preview=True,
        render_full_set=True,
        staging_mode="open_master",
    )
    pcm, _ = sf.read(plan["full_set_render_path"], dtype="float64")
    assert peak_dbfs(pcm) <= -1.45
    assert -22.0 <= dbfs(pcm) <= -14.0
    gains = plan.get("slot_gains") or [s["gain_linear"] for s in plan.get("slots", []) if "gain_linear" in s]
    assert len(gains) == 2 and max(gains) <= 1.28 + 1e-6


def test_t2_f19_chapter_breath_without_metric_mod_or_stark_refused(tmp_path):
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    w2 = synth_groove(tmp_path / "b.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    with pytest.raises(
        PocketError, match=r"(?i)(metric_mod|modulation|chapter_breath.*only|chapter_breath.*require)"
    ):
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp_path / "bad_cb"),
            project_name="BadCB",
            tempo_bpm=124.0,
            slots=[
                {"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 124.0},
                {
                    "deck": "B",
                    "source_path": str(w2),
                    "duration_beats": 24.0,
                    "overlap_from_prev": 16.0,
                    "transition_mode": "chapter_breath",
                    "native_bpm": 124.0,
                },
            ],
        )


@pytest.mark.parametrize("legacy_mode", ["sculpt", "hardcut", "stark"])
def test_t2_f19_legacy_transition_modes_remain_supported(tmp_path, legacy_mode):
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    w2 = synth_groove(tmp_path / "b.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / f"leg_{legacy_mode}"),
        project_name=f"Leg_{legacy_mode}",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 124.0},
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 24.0,
                "overlap_from_prev": 4.0,
                "transition_mode": legacy_mode,
                "native_bpm": 124.0,
            },
        ],
    )
    assert res["slots"][1]["transition_mode"] == legacy_mode


def test_t2_f19_single_sample_spike_clamped_at_minus3_without_attenuating_body(tmp_path):
    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w_spiky = synth_groove(
        tmp_path / "spiky.wav",
        bpm=124.0,
        duration_sec=18.0,
        sr=24000,
        amp_kick=0.38,
        amp_snare=0.22,
        amp_hat=0.07,
        amp_pad=0.14,
        spike_at_sec=6.0,
    )
    w_clean = synth_groove(
        tmp_path / "clean.wav",
        bpm=124.0,
        duration_sec=18.0,
        sr=24000,
        amp_kick=0.38,
        amp_snare=0.22,
        amp_hat=0.07,
        amp_pad=0.14,
    )
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "spk_build"),
        project_name="Spk",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w_spiky), "duration_beats": 24.0, "native_bpm": 124.0},
            {
                "deck": "B",
                "source_path": str(w_clean),
                "duration_beats": 24.0,
                "overlap_from_prev": 8.0,
                "native_bpm": 124.0,
            },
        ],
    )
    plan_spk = set_audition_plan(
        build_manifest_path=str(tmp_path / "spk_build/build_manifest.json"),
        output_dir=str(tmp_path / "spk_aud"),
        render_rough_preview=True,
        render_full_set=True,
        staging_mode="open_master",
    )
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "ref_build"),
        project_name="RefClean",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w_clean), "duration_beats": 24.0, "native_bpm": 124.0},
            {
                "deck": "B",
                "source_path": str(w_clean),
                "duration_beats": 24.0,
                "overlap_from_prev": 8.0,
                "native_bpm": 124.0,
            },
        ],
    )
    plan_ref = set_audition_plan(
        build_manifest_path=str(tmp_path / "ref_build/build_manifest.json"),
        output_dir=str(tmp_path / "ref_aud"),
        render_rough_preview=True,
        render_full_set=True,
        staging_mode="open_master",
    )
    pcm_spiky, _ = sf.read(plan_spk["full_set_render_path"], dtype="float64")
    pcm_ref, _ = sf.read(plan_ref["full_set_render_path"], dtype="float64")
    assert peak_dbfs(pcm_spiky) <= -1.45
    assert dbfs(pcm_spiky) > -24.0
    assert abs(dbfs(pcm_spiky) - dbfs(pcm_ref)) <= 1.0


def test_t2_f19_open_staging_clamps_gain_linear_to_1_28(tmp_path):
    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w_very_quiet = synth_groove(
        tmp_path / "vq.wav",
        bpm=124.0,
        duration_sec=16.0,
        sr=24000,
        amp_kick=0.05,
        amp_snare=0.04,
        amp_pad=0.01,
    )
    w_ref = synth_groove(tmp_path / "ref.wav", bpm=124.0, duration_sec=16.0, sr=24000)
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "cap_build"),
        project_name="Cap",
        tempo_bpm=124.0,
        loudness_mode="headroom_contour",
        target_lufs_curve=[-18.0, -18.0],
        slots=[
            {"deck": "A", "source_path": str(w_very_quiet), "duration_beats": 24.0, "native_bpm": 124.0},
            {
                "deck": "B",
                "source_path": str(w_ref),
                "duration_beats": 24.0,
                "overlap_from_prev": 8.0,
                "native_bpm": 124.0,
            },
        ],
    )
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "cap_build/build_manifest.json"),
        output_dir=str(tmp_path / "cap_aud"),
        render_rough_preview=True,
        render_full_set=True,
        staging_mode="open_master",
    )
    assert Path(plan["full_set_render_path"]).is_file()
    pcm, _ = sf.read(plan["full_set_render_path"], dtype="float64")
    assert peak_dbfs(pcm) <= -1.45
    assert -24.0 <= dbfs(pcm) <= -14.0
    gains = plan.get("slot_gains") or [s["gain_linear"] for s in plan.get("slots", []) if "gain_linear" in s]
    assert len(gains) == 2 and max(gains) <= 1.28 + 1e-6


def test_t2_f19_pitch_preserving_warp_engages_when_delta_bpm_exceeds_0_65(tmp_path):
    from pocket_music.dsp_adapters import discover_dsp_adapters
    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import set_build_als

    if not discover_dsp_adapters()["profiles"]["librubberband_mixed_formant/v1"]["available"]:
        pytest.skip("Optional ffmpeg (librubberband) binary unavailable in this environment")

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(
        tmp_path / "n120.wav",
        bpm=120.0,
        duration_sec=20.0,
        sr=24000,
        chord_key="C maj",
        amp_pad=0.35,
        amp_kick=0.25,
    )
    w2 = synth_groove(tmp_path / "n124.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "pw_build"),
        project_name="PitchWarp",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 120.0},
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
        build_manifest_path=str(tmp_path / "pw_build/build_manifest.json"),
        output_dir=str(tmp_path / "pw_aud"),
        render_rough_preview=True,
        render_full_set=True,
        staging_mode="open_master",
    )
    assert plan["dsp_fidelity"] != "preview_only_not_live_dsp"
    assert "librubberband" in json.dumps(plan).lower() or plan.get("pitch_preserved") is True
    pcm, sr_out = sf.read(plan["full_set_render_path"], dtype="float64")
    # Inspect solo body of slot 0 (seconds 1.0..7.0) around C4 (261.63 Hz); varispeed shifts to ~270.35 Hz.
    seg = np.mean(pcm[sr_out : 7 * sr_out], axis=1)
    freqs = np.fft.rfftfreq(len(seg), 1.0 / sr_out)
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
    band = (freqs >= 245.0) & (freqs <= 285.0)
    peak_hz = float(freqs[band][int(np.argmax(spec[band]))])
    assert abs(peak_hz - 261.63) <= 3.0, f"Pitch drifted to {peak_hz:.2f} Hz"
