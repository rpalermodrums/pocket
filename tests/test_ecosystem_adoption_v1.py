# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for Pocket ecosystem adoptions: ALS integrity gates, render delivery verification,
master-only & reconciled audition plans, genre-agnostic grid stability / overlap flams / Beat-1 vs
Beat-3 swap / mid-snare collision diagnostics, independent layer offsets, null-safe harmonic
classification, expressive DJ builder primitives, hardlink staging, and crate hygiene.
"""

from __future__ import annotations

import gzip
import itertools
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

import pocket_music
from pocket_music.acquisition import audit_crate_candidates
from pocket_music.aural_handoff import (
    analyze_grid_stability,
    aural_layer_audit,
    measure_overlap_flams,
)
from pocket_music.aural_harmony import (
    classify_harmonic_relation,
    recommend_harmonic_pitch_shift,
)
from pocket_music.errors import PocketError
from pocket_music.set_audition import (
    set_audition_plan,
    set_audition_review,
    verify_render_delivery,
)
from pocket_music.set_build_als import (
    build_continuous_tempo_curve,
    inject_float_windows_preserve_edges,
    merge_bool_pulses,
    set_build_als,
)
from pocket_music.thread import validate_als_integrity
from tests.e2e_synth_helpers import write_minimal_template_als


def _write_click_groove(
    path: Path,
    *,
    bpm: float = 124.0,
    duration_sec: float = 24.0,
    sr: int = 24000,
    origin_sec: float = 0.0,
    kick_amp: float = 0.45,
    snare_beats: tuple[float, ...] = (1.0, 3.0),
    snare_amp: float = 0.25,
    outro_shift_after_beat: float | None = None,
    outro_shift_beats: float = 0.5,
    drift_bpm: float | None = None,
    accent_beat0: float = 1.6,
) -> Path:
    n = round(duration_sec * sr)
    t_all = np.arange(n, dtype=np.float64) / sr
    # Subtle continuous sub/pad bed (~-20 dBFS) matching realistic club-track energy floor
    bed = 0.11 * np.sin(2.0 * np.pi * 65.41 * t_all) + 0.04 * np.sin(2.0 * np.pi * 196.0 * t_all)
    pcm = np.column_stack([bed, bed])
    rng = np.random.default_rng(42)
    eff_bpm = drift_bpm if drift_bpm is not None else bpm
    spb = 60.0 / eff_bpm

    # Deterministic low kick burst + crisp 1.5 kHz snare burst
    kt = np.arange(round(0.08 * sr)) / sr
    kick = np.sin(2.0 * np.pi * (55.0 + 75.0 * np.exp(-kt / 0.015)) * kt) * np.exp(-kt / 0.028)
    st = np.arange(round(0.055 * sr)) / sr
    snare_noise = rng.standard_normal(len(st)) * np.exp(-st / 0.018)
    snare = (0.65 * np.sin(2.0 * np.pi * 1200.0 * st) * np.exp(-st / 0.015) + 0.35 * snare_noise)

    b = 0
    while True:
        beat_pos = float(b)
        if outro_shift_after_beat is not None and beat_pos >= outro_shift_after_beat:
            beat_pos += outro_shift_beats
        t_k = origin_sec + beat_pos * spb
        i_k = round(t_k * sr)
        if i_k >= n:
            break
        if i_k >= 0:
            end_k = min(n, i_k + len(kick))
            scale = accent_beat0 if (b % 4 == 0) else 1.0
            seg = kick[: end_k - i_k] * kick_amp * scale
            pcm[i_k:end_k, 0] += seg
            pcm[i_k:end_k, 1] += seg
        for sb in snare_beats:
            if (b % 4) == int(sb) or (abs((b % 4) - sb) < 1e-6):
                pass
        # Place explicit snares at snare_beats within each 4-beat bar
        if b % 4 == 0:
            for sb in snare_beats:
                t_s = origin_sec + (beat_pos + sb) * spb
                i_s = round(t_s * sr)
                if 0 <= i_s < n:
                    end_s = min(n, i_s + len(snare))
                    seg_s = snare[: end_s - i_s] * snare_amp
                    pcm[i_s:end_s, 0] += seg_s
                    pcm[i_s:end_s, 1] += seg_s
        b += 1

    pcm = np.clip(pcm, -0.85, 0.85)
    sf.write(str(path), pcm, sr, subtype="PCM_16")
    return path


def test_phase1_als_integrity_gates_detect_live12_corruptions(tmp_path: Path) -> None:
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = _write_click_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=20.0)
    w2 = _write_click_groove(tmp_path / "b.wav", bpm=124.0, duration_sec=20.0)
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "set_ok"),
        project_name="GatePass",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 124.0},
            {"deck": "B", "source_path": str(w2), "duration_beats": 24.0, "overlap_from_prev": 8.0, "native_bpm": 124.0},
        ],
    )
    assert res["als_integrity"]["passed"] is True
    assert res["als_integrity"]["metrics"]["pointee_headroom"] >= 5000

    # Corrupt a copy: non-leaf Value, duplicate sibling Id, duplicate PointeeId, low NextPointeeId
    bad_als = tmp_path / "set_ok" / "BadGate.als"
    root = ET.fromstring(gzip.decompress(Path(res["als_path"]).read_bytes()))
    ls = root.find("LiveSet")
    assert ls is not None
    ls.attrib["Value"] = "illegal"  # Gate 1
    np_el = ls.find("NextPointeeId")
    assert np_el is not None
    np_el.attrib["Value"] = "10"  # Gate 3 headroom fail
    tracks = ls.find("Tracks")
    assert tracks is not None
    t0 = tracks.findall("AudioTrack")[0]
    t1 = tracks.findall("AudioTrack")[1]
    t1.attrib["Id"] = t0.attrib["Id"]  # Gate 2 duplicate sibling ID
    with gzip.open(bad_als, "wb") as gz:
        gz.write(b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8"))

    rep = validate_als_integrity(str(bad_als), strict_devices=False)
    assert rep["passed"] is False
    gates_failed = {e["gate"] for e in rep["errors"]}
    assert "gate1_non_leaf_value" in gates_failed
    assert "gate2_duplicate_sibling_ids" in gates_failed
    assert "gate3_next_pointee_headroom" in gates_failed


def test_phase1_verify_render_delivery_catches_peak_and_silence(tmp_path: Path) -> None:
    sr = 24000
    t = np.arange(sr * 12) / sr
    clean = 0.25 * np.sin(2.0 * np.pi * 220.0 * t)
    p_clean = tmp_path / "clean.wav"
    sf.write(str(p_clean), np.column_stack([clean, clean]), sr, subtype="PCM_16")
    ok = verify_render_delivery(str(p_clean), max_peak_dbfs=-1.0, max_interior_silence_sec=2.0)
    assert ok["passed"] is True
    assert ok["nonfinite_samples"] == 0

    # Inject 4 seconds of dead interior silence + hot peak > -1.0 dBFS
    bad = clean.copy()
    bad[sr * 3 : sr * 7] = 0.0
    bad[sr * 8] = 0.99
    p_bad = tmp_path / "bad.wav"
    sf.write(str(p_bad), np.column_stack([bad, bad]), sr, subtype="PCM_16")
    fail = verify_render_delivery(str(p_bad), max_peak_dbfs=-1.0, max_interior_silence_sec=2.0)
    assert fail["passed"] is False
    checks = {e["check"] for e in fail["errors"]}
    assert "peak_ceiling" in checks
    assert "interior_silence" in checks


def test_phase1_master_only_and_reconcile_als_audition_flow(tmp_path: Path) -> None:
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = _write_click_groove(tmp_path / "a.wav", bpm=120.0, duration_sec=24.0)
    w2 = _write_click_groove(tmp_path / "b.wav", bpm=120.0, duration_sec=24.0)
    built = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "set_m"),
        project_name="MasterOnly",
        tempo_bpm=120.0,
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 32.0, "native_bpm": 120.0},
            {"deck": "B", "source_path": str(w2), "duration_beats": 32.0, "overlap_from_prev": 8.0, "native_bpm": 120.0},
        ],
    )
    # Simulate a post-build user edit to the .als (changes SHA-256)
    als_p = Path(built["als_path"])
    raw_xml = gzip.decompress(als_p.read_bytes()) + b"\n<!-- post-edit -->\n"
    with gzip.open(als_p, "wb") as gz:
        gz.write(raw_xml)

    # Default reconcile_als=False still refuses silently drifted .als
    with pytest.raises(PocketError, match="ALS file sha256 digest mismatch"):
        set_audition_plan(
            build_manifest_path=str(tmp_path / "set_m" / "build_manifest.json"),
            output_dir=str(tmp_path / "aud_fail"),
        )

    # Create a stereo master bounce with an intentional -18 dB energy hole during overlap [12s, 16s]
    sr = 24000
    t = np.arange(sr * 30) / sr
    sig = 0.25 * np.sin(2.0 * np.pi * 180.0 * t)
    sig[sr * 12 : sr * 16] *= 0.10  # -20 dB energy hole
    master_wav = tmp_path / "master.wav"
    sf.write(str(master_wav), np.column_stack([sig, sig]), sr, subtype="PCM_16")

    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "set_m" / "build_manifest.json"),
        output_dir=str(tmp_path / "aud_master"),
        master_render_path=str(master_wav),
        master_only=True,
        reconcile_als=True,
    )
    assert plan["master_only"] is True
    assert plan["als_reconciled"] is True
    assert plan["original_als_sha256"] == built["als_sha256"]
    assert plan["als_sha256"] != built["als_sha256"]

    rev = set_audition_review(
        audition_plan_path=plan["audition_plan_path"],
        output_dir=str(tmp_path / "rev_master"),
    )
    assert rev["master_only"] is True
    assert rev["summary"]["energy_hole_count"] == 1
    assert rev["transitions"][0]["energy_hole_flag"] is True
    assert rev["transitions"][0]["energy_dip_db"] < -10.0
    assert rev["transitions"][0]["human_verdict"] is None


def test_phase2_grid_stability_overlap_flams_layer_offsets_and_null_safe_harmony(tmp_path: Path) -> None:
    # 1. Outro offbeat breakdown shift
    w_outro = _write_click_groove(
        tmp_path / "outro_shift.wav",
        bpm=120.0,
        duration_sec=52.0,
        outro_shift_after_beat=64.0,
        outro_shift_beats=0.5,
    )
    stab_outro = analyze_grid_stability(str(w_outro), bpm=120.0, origin_sec=0.0, duration_beats=96.0, step_beats=16.0, window_beats=16.0)
    assert len(stab_outro["breakdown_shift_warnings"]) >= 1
    assert stab_outro["recommended_trim_beats"] is not None
    assert stab_outro["automatic_edit_authorized"] is False

    # 2. Linear BPM drift across a long passage
    w_drift = _write_click_groove(tmp_path / "drift.wav", bpm=120.0, drift_bpm=119.2, duration_sec=56.0)
    stab_drift = analyze_grid_stability(str(w_drift), bpm=120.0, origin_sec=0.0, duration_beats=96.0, step_beats=16.0, window_beats=16.0)
    assert stab_drift["drift_warning"] is True
    assert stab_drift["linear_drift_ms"] > 25.0
    assert abs(stab_drift["implied_bpm"] - 119.2) < 0.35

    # 3. Direct overlap flam + Beat-1/Beat-3 swap + mid-range snare collision detection
    w_a = _write_click_groove(tmp_path / "ov_a.wav", bpm=120.0, duration_sec=24.0, snare_beats=(1.0, 3.0), accent_beat0=2.2)
    w_b_flam = _write_click_groove(tmp_path / "ov_b_flam.wav", bpm=120.0, duration_sec=24.0, origin_sec=0.045, snare_beats=(1.5, 3.5), accent_beat0=2.2)
    w_b_swap = _write_click_groove(tmp_path / "ov_b_swap.wav", bpm=120.0, duration_sec=24.0, origin_sec=1.0, snare_beats=(1.0, 3.0), accent_beat0=2.2)

    flam_rep = measure_overlap_flams([
        {"source_path": str(w_a), "native_bpm": 120.0, "duration_beats": 32.0, "label": "TrackA"},
        {"source_path": str(w_b_flam), "native_bpm": 120.0, "duration_beats": 32.0, "overlap_from_prev": 16.0, "label": "TrackB_Flam"},
    ])
    assert flam_rep["flam_risk_count"] == 1
    assert abs(flam_rep["overlaps"][0]["flam_lag_ms"] - 45.0) < 12.0
    assert flam_rep["overlaps"][0]["mid_snare_collision_flag"] is True

    swap_rep = measure_overlap_flams([
        {"source_path": str(w_a), "native_bpm": 120.0, "duration_beats": 32.0, "label": "TrackA"},
        {"source_path": str(w_b_swap), "native_bpm": 120.0, "duration_beats": 32.0, "overlap_from_prev": 16.0, "label": "TrackB_Swap"},
    ])
    assert swap_rep["beat1_beat3_swap_risk_count"] == 1
    assert swap_rep["overlaps"][0]["beat1_beat3_swap_risk"] is True

    # 4. aural_layer_audit independent offsets (short 4s chop placed deep at 15s inside host)
    w_chop = _write_click_groove(tmp_path / "chop.wav", bpm=120.0, duration_sec=4.0)
    la = aural_layer_audit(
        host_path=str(w_a),
        layer_path=str(w_chop),
        bpm=120.0,
        host_start_sec=14.0,
        layer_start_sec=0.0,
        duration_sec=4.0,
    )
    assert la["host_span_sec"] == [14.0, 18.0]
    assert la["layer_span_sec"] == [0.0, 4.0]
    assert "recommended_host_mid_duck_db" in la

    # 5. Null-safe classify_harmonic_relation + natural-pitch-bias recommend_harmonic_pitch_shift
    atonal = classify_harmonic_relation(None, "A min")
    assert atonal["relation"] == "atonal"
    assert atonal["friction_level"] == "neutral"

    # C major triad host vs C major triad layer: naturalness penalty must pick 0 st over +/-5/+7 st
    c_maj = [0.4, 0.0, 0.0, 0.0, 0.3, 0.0, 0.0, 0.3, 0.0, 0.0, 0.0, 0.0]
    rec_same = recommend_harmonic_pitch_shift(c_maj, c_maj, max_shift_semitones=6)
    assert rec_same["recommended_shift_semitones"] == 0
    # C# major layer over C major host -> -1 st shift resolves semitone clash cleanly
    cs_maj = np.roll(c_maj, 1).tolist()
    rec_fix = recommend_harmonic_pitch_shift(c_maj, cs_maj, max_shift_semitones=2)
    assert rec_fix["recommended_shift_semitones"] == -1
    assert rec_fix["recommended_dissonance"]["acoustic_clash"] is False


def test_phase3_expressive_dj_primitives_hardlink_gap_and_splicers(tmp_path: Path) -> None:
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = _write_click_groove(tmp_path / "s1.wav", bpm=124.0, duration_sec=20.0)
    w2 = _write_click_groove(tmp_path / "s2.wav", bpm=124.0, duration_sec=20.0)
    w3 = _write_click_groove(tmp_path / "s3.wav", bpm=110.0, duration_sec=20.0)

    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "dj_set"),
        project_name="ExpressiveDJ",
        tempo_bpm=124.0,
        staging_mode="hardlink",
        tempo_curve=[[0.0, 124.0], [40.0, 124.0], [48.0, 124.0], [48.01, 110.0], [72.0, 110.0]],
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 124.0},
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 24.0,
                "overlap_from_prev": 8.0,
                "transition_mode": "harmonic_echo_clear",
                "low_mid_carve_db": -5.0,
                "native_bpm": 124.0,
            },
            {
                "deck": "A",
                "source_path": str(w3),
                "duration_beats": 24.0,
                "gap_before_beats": 8.0,
                "transition_mode": "echo_tail_breath",
                "native_bpm": 110.0,
            },
        ],
    )
    assert res["staging_mode"] == "hardlink"
    assert res["slots"][2]["arr_start_beat"] == pytest.approx(48.0)
    assert res["slots"][2]["gap_before_beats"] == 8.0
    assert res["als_integrity"]["passed"] is True

    # Verify hardlink inode match when on same filesystem
    staged_rel = res["slots"][0]["collected_file"]
    staged_p = tmp_path / "dj_set" / staged_rel
    assert staged_p.stat().st_ino == w1.stat().st_ino

    # Verify composable automation window splicers preserve surrounding edges cleanly
    root = ET.fromstring(gzip.decompress(Path(res["als_path"]).read_bytes()))
    tr0 = root.find(".//Tracks/AudioTrack")
    assert tr0 is not None
    vol_tid = tr0.find("./DeviceChain/Mixer/Volume/AutomationTarget").attrib["Id"]
    spliced = inject_float_windows_preserve_edges(
        tr0, vol_tid, [(8.0, 12.0, [(8.0, 0.25), (12.0, 0.25)])]
    )
    assert any(abs(t - 8.0) < 0.01 and abs(v - 0.25) < 0.01 for t, v in spliced)
    bool_evs = merge_bool_pulses(tr0, "999001", [(4.0, 6.0), (5.5, 8.0)], end_beat=24.0)
    # Overlapping pulses [4,6] and [5.5,8] merge cleanly to single [4,8]
    assert (4.0, True) in bool_evs and (8.0, False) in bool_evs


def test_phase4_crate_hygiene_and_cli_mcp_parity(tmp_path: Path) -> None:
    good = _write_click_groove(tmp_path / "Artist - Synthetic Cut.wav", bpm=130.0, duration_sec=6.0)
    dup = tmp_path / "Artist - Synthetic Cut Copy.wav"
    dup.write_bytes(good.read_bytes())
    junk = _write_click_groove(tmp_path / "Boiler Room DJ Mix 2025.wav", bpm=130.0, duration_sec=6.0)
    short = _write_click_groove(tmp_path / "Short Teaser.wav", bpm=130.0, duration_sec=1.0)

    audit = audit_crate_candidates([str(tmp_path)], min_duration_sec=3.0, max_duration_sec=60.0)
    assert audit["scanned_count"] == 4
    assert audit["clean_count"] == 1
    assert audit["flagged_count"] == 3
    by_name = {row["filename"]: row["reasons"] for row in audit["flagged"]}
    assert any("duplicate_bytes_of" in r for r in by_name[dup.name])
    assert any("junk_title_pattern" in r for r in by_name[junk.name])
    assert any("too_short" in r for r in by_name[short.name])

    # CLI parity for new public capabilities
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps({"path": str(good), "max_peak_dbfs": 0.0}), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "pocket_music.cli", "verify-render-delivery", "--spec", str(spec_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    cli_out = json.loads(proc.stdout)
    assert cli_out["schema"] == "pocket.render-delivery/v1"
    assert cli_out["sha256"] == pocket_music.verify_render_delivery(str(good), max_peak_dbfs=0.0)["sha256"]


def test_phase5_played_span_active_body_loudness_staging_and_live_ceiling(tmp_path: Path) -> None:
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    sr = 24000
    dur_s = 38.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr

    # Wide-dynamic track: 18s sparse ambient intro (~-29 dBFS) followed by 20s club body (~-14 dBFS)
    sig = np.zeros(n, dtype=np.float64)
    split = round(18.0 * sr)
    sig[:split] = 0.05 * np.sin(2.0 * np.pi * 110.0 * t[:split])
    sig[split:] = 0.28 * np.sin(2.0 * np.pi * 65.41 * t[split:]) + 0.08 * np.sin(2.0 * np.pi * 196.0 * t[split:])
    wide_wav = tmp_path / "wide_intro.wav"
    sf.write(str(wide_wav), np.column_stack([sig, sig]), sr, subtype="PCM_16")

    # Very quiet track that would previously exceed Live's 2.0 SampleVolume ceiling
    quiet_sig = 0.04 * np.sin(2.0 * np.pi * 110.0 * t[: round(18.0 * sr)])
    quiet_wav = tmp_path / "very_quiet.wav"
    sf.write(str(quiet_wav), np.column_stack([quiet_sig, quiet_sig]), sr, subtype="PCM_16")

    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "staged_body"),
        project_name="BodyStaging",
        tempo_bpm=120.0,
        loudness_mode="headroom_contour",
        target_lufs_curve=[-16.0, -12.0],
        slots=[
            {"deck": "A", "source_path": str(wide_wav), "duration_beats": 72.0, "native_bpm": 120.0, "skip_aural_resnap": True},
            {"deck": "B", "source_path": str(quiet_wav), "duration_beats": 32.0, "native_bpm": 120.0, "skip_aural_resnap": True},
        ],
    )
    assert res["als_integrity"]["passed"] is True
    assert res["als_integrity"]["gates"]["gate4_sample_volume_bounds"] is True

    st0 = res["loudness_staging"][0]
    # Club-body RMS (~ -13.9 dBFS) must not be dragged down by the 18s -29 dBFS intro
    assert st0["body_rms_dbfs"] > -16.0
    assert abs(st0["staged_rms_dbfs"] - (-16.0)) <= 1.0
    assert res["slots"][0]["gain_linear"] <= 2.0

    # Very quiet track must clamp cleanly at Ableton Live's 2.0 SampleVolume ceiling
    st1 = res["loudness_staging"][1]
    assert res["slots"][1]["gain_linear"] == pytest.approx(2.0, abs=1e-4)
    assert st1["sample_volume_clamped"] is True


def test_phase5_backbeat_vs_sub_bloom_divergence_diagnostic(tmp_path: Path) -> None:
    # 1. Aligned kick + Beat-2/4 snare: zero divergence
    aligned = _write_click_groove(tmp_path / "aligned.wav", bpm=128.0, duration_sec=24.0)
    rep_ok = analyze_grid_stability(str(aligned), bpm=128.0, origin_sec=0.0, duration_beats=48.0, step_beats=16.0, window_beats=16.0)
    assert rep_ok["backbeat_sub_divergence"]["flag"] is False
    assert rep_ok["backbeat_sub_divergence"]["divergence_ms"] is not None
    assert abs(rep_ok["backbeat_sub_divergence"]["divergence_ms"]) < 25.0

    # 2. Uniformly shifted track (+45 ms): NOT a sub-vs-backbeat divergence
    shifted = _write_click_groove(tmp_path / "shifted.wav", bpm=128.0, duration_sec=24.0, origin_sec=0.045)
    rep_shift = analyze_grid_stability(str(shifted), bpm=128.0, origin_sec=0.0, duration_beats=48.0, step_beats=16.0, window_beats=16.0)
    assert rep_shift["backbeat_sub_divergence"]["flag"] is False

    # 3. Sub-bloom-lagging track: sharp Beat-1/3 rim + Beat-2/4 snare on grid, 60 Hz sub bloom +110 ms late
    sr = 24000
    bpm = 128.0
    spb = 60.0 / bpm
    n = round(24.0 * sr)
    pcm = np.zeros((n, 2), dtype=np.float64)
    rng = np.random.default_rng(19)
    sub_t = np.arange(round(0.11 * sr)) / sr
    sub_bloom = np.sin(2.0 * np.pi * 60.0 * sub_t) * np.exp(-sub_t / 0.045) * 0.55
    sn_t = np.arange(round(0.045 * sr)) / sr
    snare = (0.7 * np.sin(2.0 * np.pi * 2200.0 * sn_t) + 0.3 * rng.standard_normal(len(sn_t))) * np.exp(-sn_t / 0.012) * 0.40
    for b in range(int(23.5 / spb)):
        t_b = b * spb
        if b % 2 == 0:
            # Beat 1 & 3: delayed +110 ms sub bloom
            i_sub = round((t_b + 0.110) * sr)
            if 0 <= i_sub < n:
                end_s = min(n, i_sub + len(sub_bloom))
                pcm[i_sub:end_s, 0] += sub_bloom[: end_s - i_sub]
                pcm[i_sub:end_s, 1] += sub_bloom[: end_s - i_sub]
        else:
            # Beat 2 & 4: crisp on-grid backbeat snare
            i_sn = round(t_b * sr)
            if 0 <= i_sn < n:
                end_sn = min(n, i_sn + len(snare))
                pcm[i_sn:end_sn, 0] += snare[: end_sn - i_sn]
                pcm[i_sn:end_sn, 1] += snare[: end_sn - i_sn]
    bloom_wav = tmp_path / "sub_bloom_lag.wav"
    sf.write(str(bloom_wav), np.clip(pcm, -0.85, 0.85), sr, subtype="PCM_16")

    rep_bloom = analyze_grid_stability(str(bloom_wav), bpm=128.0, origin_sec=0.0, duration_beats=48.0, step_beats=16.0, window_beats=16.0)
    div = rep_bloom["backbeat_sub_divergence"]
    assert div["flag"] is True
    assert div["divergence_ms"] is not None and div["divergence_ms"] > 75.0
    assert div["backbeat_phase_ms"] is not None and abs(div["backbeat_phase_ms"]) < 20.0
    assert rep_bloom["automatic_edit_authorized"] is False


def test_phase5_sparse_intro_aware_overlap_exit_curve(tmp_path: Path) -> None:
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    sr = 24000
    full_a = _write_click_groove(tmp_path / "full_a.wav", bpm=120.0, duration_sec=24.0)
    full_b = _write_click_groove(tmp_path / "full_b.wav", bpm=120.0, duration_sec=28.0)

    # Sparse-intro Track B: first 8s (16 beats) quiet -30 dBFS pad, next 20s full club groove
    pcm_b, _ = sf.read(str(full_b), dtype="float64", always_2d=True)
    split = round(8.0 * sr)
    t_intro = np.arange(split, dtype=np.float64) / sr
    quiet_pad = 0.04 * np.sin(2.0 * np.pi * 130.81 * t_intro)
    pcm_b[:split, 0] = quiet_pad
    pcm_b[:split, 1] = quiet_pad
    sparse_b = tmp_path / "sparse_b.wav"
    sf.write(str(sparse_b), pcm_b, sr, subtype="PCM_16")

    def _deck_a_vol_at(als_path: str, target_beat: float) -> float:
        root = ET.fromstring(gzip.decompress(Path(als_path).read_bytes()))
        tr_a = root.findall(".//Tracks/AudioTrack")[0]
        vol_tid = tr_a.find("./DeviceChain/Mixer/Volume/AutomationTarget").attrib["Id"]
        pts: list[tuple[float, float]] = []
        for env in tr_a.findall("./AutomationEnvelopes/Envelopes/AutomationEnvelope"):
            pid = env.find("./EnvelopeTarget/PointeeId")
            if pid is not None and pid.attrib.get("Value") == vol_tid:
                for fe in env.findall("./Automation/Events/FloatEvent"):
                    pts.append((float(fe.attrib["Time"]), float(fe.attrib["Value"])))
                break
        pts.sort(key=lambda x: x[0])
        for (t0, v0), (t1, v1) in itertools.pairwise(pts):
            if t0 <= target_beat <= t1:
                return v0 if t1 <= t0 else v0 + (v1 - v0) * ((target_beat - t0) / (t1 - t0))
        return pts[-1][1]

    # 1. Sparse intro triggers outgoing hold past swap (start_b=16, sw=24, cur_end=32 -> hold until 28)
    res_sparse = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "set_sparse"),
        project_name="SparseHold",
        tempo_bpm=120.0,
        strict_energy_floor=False,
        slots=[
            {"deck": "A", "source_path": str(full_a), "duration_beats": 32.0, "native_bpm": 120.0},
            {"deck": "B", "source_path": str(sparse_b), "duration_beats": 48.0, "overlap_from_prev": 16.0, "swap_beats": 8.0, "native_bpm": 120.0},
        ],
    )
    hold_info = res_sparse["slots"][1].get("sparse_intro_hold")
    assert hold_info is not None and hold_info["applied"] is True
    assert hold_info["intro_deficit_db"] >= 4.0
    assert hold_info["hold_until_beat"] == pytest.approx(28.0)
    assert _deck_a_vol_at(res_sparse["als_path"], 28.0) == pytest.approx(0.85, abs=0.01)
    assert _deck_a_vol_at(res_sparse["als_path"], 32.0) == pytest.approx(0.0, abs=0.01)

    # 2. Full-energy Track B keeps standard linear exit curve (no sparse hold)
    res_full = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "set_full"),
        project_name="FullStandard",
        tempo_bpm=120.0,
        slots=[
            {"deck": "A", "source_path": str(full_a), "duration_beats": 32.0, "native_bpm": 120.0},
            {"deck": "B", "source_path": str(full_b), "duration_beats": 48.0, "overlap_from_prev": 16.0, "swap_beats": 8.0, "native_bpm": 120.0},
        ],
    )
    assert "sparse_intro_hold" not in res_full["slots"][1]
    assert _deck_a_vol_at(res_full["als_path"], 28.0) == pytest.approx(0.425, abs=0.02)

    # 3. Explicit opt-out disables hold even for sparse intro
    res_optout = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "set_optout"),
        project_name="SparseOptOut",
        tempo_bpm=120.0,
        sparse_intro_hold=False,
        strict_energy_floor=False,
        slots=[
            {"deck": "A", "source_path": str(full_a), "duration_beats": 32.0, "native_bpm": 120.0},
            {"deck": "B", "source_path": str(sparse_b), "duration_beats": 48.0, "overlap_from_prev": 16.0, "swap_beats": 8.0, "native_bpm": 120.0},
        ],
    )
    assert "sparse_intro_hold" not in res_optout["slots"][1]


def test_phase5_als_integrity_envelope_monotonicity_and_sample_volume_bounds(tmp_path: Path) -> None:
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = _write_click_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=20.0)
    w2 = _write_click_groove(tmp_path / "b.wav", bpm=124.0, duration_sec=20.0)
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "set_env_ok"),
        project_name="EnvGateOK",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 124.0},
            {"deck": "B", "source_path": str(w2), "duration_beats": 24.0, "overlap_from_prev": 8.0, "native_bpm": 124.0},
        ],
    )
    assert res["als_integrity"]["gates"]["gate4_envelope_monotonicity"] is True
    assert res["als_integrity"]["gates"]["gate4_sample_volume_bounds"] is True
    assert res["als_integrity"]["metrics"]["envelopes_checked"] >= 1
    assert res["als_integrity"]["metrics"]["clips_volume_checked"] == 2

    # Corrupt copy: non-monotonic FloatEvent time, NaN FloatEvent value, and out-of-range SampleVolume > 2.0
    bad_als = tmp_path / "set_env_ok" / "BadEnvAndVol.als"
    root = ET.fromstring(gzip.decompress(Path(res["als_path"]).read_bytes()))
    tr0 = root.find(".//Tracks/AudioTrack")
    assert tr0 is not None
    ev_parent = tr0.find("./AutomationEnvelopes/Envelopes/AutomationEnvelope/Automation/Events")
    assert ev_parent is not None
    ET.SubElement(ev_parent, "FloatEvent", {"Id": "9901", "Time": "1.0000", "Value": "0.500000"})  # backward in time
    ET.SubElement(ev_parent, "FloatEvent", {"Id": "9902", "Time": "100.0000", "Value": "nan"})  # non-finite value
    sv_el = tr0.find("./DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events/AudioClip/SampleVolume")
    assert sv_el is not None
    sv_el.attrib["Value"] = "2.500000"  # exceeds Ableton Live [0.0, 2.0] bound

    with gzip.open(bad_als, "wb") as gz:
        gz.write(b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8"))

    rep = validate_als_integrity(str(bad_als), strict_devices=False)
    assert rep["passed"] is False
    assert rep["gates"]["gate4_envelope_monotonicity"] is False
    assert rep["gates"]["gate4_sample_volume_bounds"] is False
    failed_gates = {e["gate"] for e in rep["errors"]}
    assert "gate4_envelope_monotonicity" in failed_gates
    assert "gate4_sample_volume_bounds" in failed_gates
    env_err = next(e for e in rep["errors"] if e["gate"] == "gate4_envelope_monotonicity")
    reasons = {ex["reason"] for ex in env_err["examples"]}
    assert "non_monotonic_time" in reasons
    assert "non_finite_value" in reasons


def test_pr37_review_fixes_reconcile_timing_master_digest_metric_mod_and_ffmpeg_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = _write_click_groove(tmp_path / "m1.wav", bpm=120.0, duration_sec=24.0)
    w2 = _write_click_groove(tmp_path / "m2.wav", bpm=120.0, duration_sec=24.0)

    # 1. Declared metric_mod_indices with overlap > 0.5 must accept build_continuous_tempo_curve step at st_next
    mm_slots = [
        {"deck": "A", "source_path": str(w1), "duration_beats": 32.0, "native_bpm": 120.0},
        {
            "deck": "B",
            "source_path": str(w2),
            "duration_beats": 32.0,
            "overlap_from_prev": 8.0,
            "native_bpm": 160.0,
            "transition_mode": "sculpt",
        },
    ]
    mm_curve = build_continuous_tempo_curve(mm_slots, metric_mod_indices=[1])
    mm_res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "set_mm"),
        project_name="MetricModOverlap",
        tempo_bpm=120.0,
        tempo_curve=mm_curve,
        metric_mod_indices=[1],
        slots=mm_slots,
    )
    assert mm_res["als_integrity"]["passed"] is True

    # 2. reconcile_als=True must read edited ALS clip boundaries & tempo, and refuse unmappable clip edits
    built = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "set_rec"),
        project_name="ReconcileTiming",
        tempo_bpm=120.0,
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 32.0, "native_bpm": 120.0},
            {"deck": "B", "source_path": str(w2), "duration_beats": 32.0, "overlap_from_prev": 8.0, "native_bpm": 120.0},
        ],
    )
    als_p = Path(built["als_path"])
    root = ET.fromstring(gzip.decompress(als_p.read_bytes()))
    tr_b = root.findall(".//Tracks/AudioTrack")[1]
    clip_b = tr_b.find("./DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events/AudioClip")
    assert clip_b is not None
    # Shift Deck B clip from [24, 56] -> [28, 60] and change MainTrack Tempo/Manual from 120 -> 125
    clip_b.find("CurrentStart").attrib["Value"] = "28.000000"
    clip_b.find("CurrentEnd").attrib["Value"] = "60.000000"
    mt_manual = root.find(".//MainTrack/DeviceChain/Mixer/Tempo/Manual")
    assert mt_manual is not None
    mt_manual.attrib["Value"] = "125.000000"
    with gzip.open(als_p, "wb") as gz:
        gz.write(b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8"))

    sr = 24000
    t = np.arange(sr * 30) / sr
    sig = 0.25 * np.sin(2.0 * np.pi * 180.0 * t)
    master_wav = tmp_path / "master_rec.wav"
    sf.write(str(master_wav), np.column_stack([sig, sig]), sr, subtype="PCM_16")

    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "set_rec" / "build_manifest.json"),
        output_dir=str(tmp_path / "aud_rec"),
        master_render_path=str(master_wav),
        master_only=True,
        reconcile_als=True,
    )
    assert plan["als_reconciled"] is True
    assert plan["tempo_bpm"] == pytest.approx(125.0)
    assert plan["als_reconcile_summary"]["shifted_slot_count"] == 1
    assert plan["als_reconcile_summary"]["tempo_reconciled"] is True
    tr0 = plan["transitions"][0]
    assert tr0["overlap_beats"] == [pytest.approx(28.0), pytest.approx(32.0)]
    assert tr0["swap_sec"] == pytest.approx(30.0 * (60.0 / 125.0), abs=0.01)

    # 3. Replacing master_wav bytes after planning must be refused by set_audition_review(master_only=True)
    sig_alt = 0.22 * np.sin(2.0 * np.pi * 220.0 * t)
    sf.write(str(master_wav), np.column_stack([sig_alt, sig_alt]), sr, subtype="PCM_16")
    with pytest.raises(PocketError, match="Master render sha256 mismatch"):
        set_audition_review(
            audition_plan_path=plan["audition_plan_path"],
            output_dir=str(tmp_path / "rev_tampered"),
        )

    # Deleting Deck B clip makes edited ALS unmappable -> reconcile_als=True must refuse
    ev_b = tr_b.find("./DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events")
    assert ev_b is not None
    ev_b.remove(clip_b)
    with gzip.open(als_p, "wb") as gz:
        gz.write(b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8"))
    with pytest.raises(PocketError, match="Cannot reconcile edited ALS"):
        set_audition_plan(
            build_manifest_path=str(tmp_path / "set_rec" / "build_manifest.json"),
            output_dir=str(tmp_path / "aud_rec_bad"),
            master_render_path=str(master_wav),
            master_only=True,
            reconcile_als=True,
        )

    # 4. verify_render_delivery must reset stream accumulators before restarting decode via ffmpeg
    import shutil
    if shutil.which("ffmpeg"):
        wav_6s = tmp_path / "six_sec.wav"
        t6 = np.arange(sr * 6) / sr
        s6 = 0.25 * np.sin(2.0 * np.pi * 220.0 * t6)
        sf.write(str(wav_6s), np.column_stack([s6, s6]), sr, subtype="PCM_16")

        real_sf = sf.SoundFile

        class _PartialFailSoundFile:
            def __init__(self, path: str):
                self._inner = real_sf(path)
                self._calls = 0

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                self._inner.close()
                return False

            def read(self, frames: int, **kwargs):
                self._calls += 1
                if self._calls == 1:
                    # Return a real 1-second prefix before failing mid-stream
                    return self._inner.read(sr, **kwargs)
                raise RuntimeError("simulated mid-stream soundfile failure")

        # Keep header probe working, fail only on streaming SoundFile reads inside verify_render_delivery
        orig_info = sf.info
        monkeypatch.setattr(sf, "SoundFile", _PartialFailSoundFile)
        monkeypatch.setattr(sf, "info", orig_info)
        rep_fb = verify_render_delivery(str(wav_6s), max_peak_dbfs=-1.0, coreaudio_tail_seek=False)
        assert rep_fb["passed"] is True
        assert rep_fb["decoded_duration_sec"] == pytest.approx(6.0, abs=0.05)


def test_exact_duration_studio_grid_lock_does_not_overrun_source(tmp_path: Path) -> None:
    """Regression: exact-length clip (72 beats == 36.0s at 120 BPM) with shifted downbeat phase must not overrun."""
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    # Place Beat-1 kick accents starting at +0.75s (1.5 beats) inside an exact 36.0s file
    exact_wav = _write_click_groove(tmp_path / "exact_36s.wav", bpm=120.0, duration_sec=36.0, origin_sec=0.75)
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "exact_out"),
        project_name="ExactDuration",
        tempo_bpm=120.0,
        slots=[{"deck": "A", "source_path": str(exact_wav), "duration_beats": 72.0, "native_bpm": 120.0}],
    )
    assert res["als_integrity"]["passed"] is True
