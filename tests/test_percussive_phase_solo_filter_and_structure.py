# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for solo-body EQ8 filter-drift prevention/gating, sub-sine-immune
percussive phase/drift audits, upper-register hat clash detection, and structural
transition preflight."""

from __future__ import annotations

import gzip
import math
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import soundfile as sf

from pocket_music.aural_handoff import analyze_grid_stability, measure_overlap_flams
from pocket_music.capabilities import capabilities_list
from pocket_music.set_audition import audit_transition_structure
from pocket_music.set_build_als import set_build_als
from pocket_music.thread import validate_als_integrity
from tests.e2e_synth_helpers import write_minimal_template_als


def _synth_perc_track(
    path: Path,
    *,
    bpm: float = 168.0,
    n_beats: int = 128,
    sr: int = 24000,
    sub_offset_ms: float = 0.0,
    perc_offset_ms: float = 0.0,
    hi_amp: float = 0.0,
    sub_amp: float = 0.35,
    perc_amp: float = 0.35,
) -> Path:
    """Generate a deterministic stereo click/sub/hat track with controlled per-band offsets."""
    spb = 60.0 / bpm
    total_n = int(round((n_beats + 4) * spb * sr))
    t = np.arange(total_n, dtype=np.float64) / sr
    y = np.zeros(total_n, dtype=np.float64)
    rng = np.random.default_rng(49101)

    sub_len = int(round(0.16 * sr))
    ts = np.arange(sub_len, dtype=np.float64) / sr
    sub_hit = np.sin(2.0 * np.pi * 50.0 * ts) * np.exp(-ts / 0.055) * sub_amp

    p_len = int(round(0.025 * sr))
    tp = np.arange(p_len, dtype=np.float64) / sr
    perc_hit = (
        0.6 * np.sin(2.0 * np.pi * 1600.0 * tp) + 0.4 * np.sin(2.0 * np.pi * 3100.0 * tp)
    ) * np.exp(-tp / 0.005) * perc_amp

    h_len = int(round(0.030 * sr))
    th = np.arange(h_len, dtype=np.float64) / sr
    # High-frequency (>5 kHz) hat shimmer via modulated 7.5 kHz / 9.2 kHz partials
    hat_hit = (
        0.55 * np.sin(2.0 * np.pi * 7500.0 * th) + 0.45 * np.sin(2.0 * np.pi * 9200.0 * th)
    ) * np.exp(-th / 0.010) * hi_amp

    for b in range(n_beats):
        i_sub = int(round((b * spb + sub_offset_ms / 1000.0) * sr))
        if 0 <= i_sub and i_sub + sub_len <= total_n and sub_amp > 0:
            y[i_sub : i_sub + sub_len] += sub_hit
        i_p = int(round((b * spb + perc_offset_ms / 1000.0) * sr))
        if 0 <= i_p and i_p + p_len <= total_n and perc_amp > 0:
            y[i_p : i_p + p_len] += perc_hit
        if hi_amp > 0:
            for sub_div in (0.0, 0.5):
                i_h = int(round(((b + sub_div) * spb + perc_offset_ms / 1000.0) * sr))
                if 0 <= i_h and i_h + h_len <= total_n:
                    y[i_h : i_h + h_len] += hat_hit * (1.0 + 0.05 * rng.standard_normal())

    stereo = np.column_stack([y, y]).astype(np.float32)
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), stereo, sr, subtype="PCM_16")
    return path


def _write_minimal_eq8_als(
    path: Path,
    *,
    hp_a_pts: list[tuple[float, float]],
    lp_b_pts: list[tuple[float, float]],
    hp_aux_pts: list[tuple[float, float]],
) -> Path:
    """Create a valid minimal Live 12 .als with 2 full-range decks and 1 static-HPF aux track."""
    def _env_xml(env_id: int, target_id: int, pts: list[tuple[float, float]]) -> str:
        evs = "".join(
            f'<FloatEvent Id="{i}" Time="{t}" Value="{v}"/>'
            for i, (t, v) in enumerate(pts)
        )
        return (
            f'<AutomationEnvelope Id="{env_id}">'
            f'<EnvelopeTarget><PointeeId Value="{target_id}"/></EnvelopeTarget>'
            f'<Automation><Events>{evs}</Events></Automation>'
            f'</AutomationEnvelope>'
        )

    def _track_xml(
        tid: int,
        name: str,
        clips: list[tuple[int, str, float, float]],
        hp_pid: int,
        hp_manual: float,
        hp_pts: list[tuple[float, float]],
        lp_pid: int,
        lp_manual: float,
        lp_pts: list[tuple[float, float]],
    ) -> str:
        clips_xml = "".join(
            f'<AudioClip Id="{cid}" Time="{cs}">'
            f'<Name Value="{cname}"/>'
            f'<CurrentStart Value="{cs}"/>'
            f'<CurrentEnd Value="{ce}"/>'
            f'<SampleVolume Value="1"/>'
            f'</AudioClip>'
            for cid, cname, cs, ce in clips
        )
        envs_xml = _env_xml(0, hp_pid, hp_pts) + _env_xml(1, lp_pid, lp_pts)
        return (
            f'<AudioTrack Id="{tid}">'
            f'<Name><EffectiveName Value="{name}"/></Name>'
            f'<AutomationEnvelopes><Envelopes>{envs_xml}</Envelopes></AutomationEnvelopes>'
            f'<DeviceChain>'
            f'<MainSequencer><Sample><ArrangerAutomation><Events>{clips_xml}</Events></ArrangerAutomation></Sample></MainSequencer>'
            f'<DeviceChain><Devices>'
            f'<Eq8 Id="0">'
            f'<Bands.0><ParameterA><Freq><Manual Value="{hp_manual}"/><AutomationTarget Id="{hp_pid}"/></Freq></ParameterA></Bands.0>'
            f'<Bands.7><ParameterA><Freq><Manual Value="{lp_manual}"/><AutomationTarget Id="{lp_pid}"/></Freq></ParameterA></Bands.7>'
            f'</Eq8>'
            f'</Devices></DeviceChain>'
            f'</DeviceChain>'
            f'</AudioTrack>'
        )

    tr_a = _track_xml(
        0, "Deck A", [(0, "Clip A1", 0.0, 256.0)],
        hp_pid=101, hp_manual=32.0, hp_pts=hp_a_pts,
        lp_pid=102, lp_manual=19000.0, lp_pts=[(0.0, 19000.0), (512.0, 19000.0)],
    )
    tr_b = _track_xml(
        1, "Deck B", [(0, "Clip B1", 224.0, 480.0)],
        hp_pid=201, hp_manual=32.0, hp_pts=[(0.0, 32.0), (512.0, 32.0)],
        lp_pid=202, lp_manual=19000.0, lp_pts=lp_b_pts,
    )
    tr_aux = _track_xml(
        2, "Aux Horns", [(0, "Horn Weave", 64.0, 192.0)],
        hp_pid=301, hp_manual=280.0, hp_pts=hp_aux_pts,
        lp_pid=302, lp_manual=19000.0, lp_pts=[(0.0, 19000.0), (512.0, 19000.0)],
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Ableton MajorVersion="5" MinorVersion="12.0_12049">'
        '<LiveSet>'
        '<NextPointeeId Value="10000"/>'
        f'<Tracks>{tr_a}{tr_b}{tr_aux}</Tracks>'
        '<MainTrack>'
        '<AutomationEnvelopes><Envelopes>'
        '<AutomationEnvelope Id="0">'
        '<EnvelopeTarget><PointeeId Value="500"/></EnvelopeTarget>'
        '<Automation><Events><FloatEvent Id="0" Time="0" Value="135"/><FloatEvent Id="1" Time="512" Value="135"/></Events></Automation>'
        '</AutomationEnvelope>'
        '</Envelopes></AutomationEnvelopes>'
        '<DeviceChain><Mixer><Tempo><Manual Value="135"/><AutomationTarget Id="500"/></Tempo></Mixer></DeviceChain>'
        '</MainTrack>'
        '</LiveSet></Ableton>'
    ).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wb") as gz:
        gz.write(xml)
    return path


def test_gate4g_catches_leaked_solo_hpf_and_lpf_ramps_and_ignores_static_aux(tmp_path: Path) -> None:
    # 1. Clean set (with static 280 Hz HPF on Aux Track 3) must pass Gate 4g with zero warnings.
    clean_als = _write_minimal_eq8_als(
        tmp_path / "clean.als",
        hp_a_pts=[(0.0, 32.0), (224.0, 32.0), (240.0, 220.0), (256.25, 32.0), (512.0, 32.0)],
        lp_b_pts=[(0.0, 19000.0), (512.0, 19000.0)],
        hp_aux_pts=[(0.0, 280.0), (512.0, 280.0)],
    )
    rep_clean = validate_als_integrity(
        clean_als, check_project_cfg=False, check_media=False, strict_solo_filters=True
    )
    assert rep_clean["passed"] is True
    assert rep_clean["gates"]["gate4_solo_filter_drift"] is True
    assert rep_clean["metrics"]["solo_filter_drifts"] == 0
    assert rep_clean["warning_count"] == 0

    # 2. Unanchored HPF linear ramp (32 -> 200 Hz across Deck A solo body) & leaked LPF on Deck B.
    leaked_als = _write_minimal_eq8_als(
        tmp_path / "leaked.als",
        hp_a_pts=[(0.0, 32.0), (240.0, 200.0), (256.0, 32.0), (512.0, 32.0)],
        lp_b_pts=[(0.0, 19000.0), (256.0, 4500.0), (480.0, 4500.0), (512.0, 19000.0)],
        hp_aux_pts=[(0.0, 280.0), (512.0, 280.0)],
    )
    rep_warn = validate_als_integrity(
        leaked_als, check_project_cfg=False, check_media=False, strict_solo_filters=False
    )
    assert rep_warn["passed"] is True  # Warning by default
    assert rep_warn["gates"]["gate4_solo_filter_drift"] is False
    assert rep_warn["metrics"]["solo_filter_drifts"] >= 2
    filters_flagged = {
        ex["filter"] for w in rep_warn["warnings"] if w["gate"] == "gate4_solo_filter_drift" for ex in w["examples"]
    }
    assert filters_flagged == {"eq8_hpf", "eq8_lpf"}
    tracks_flagged = {
        ex["track"] for w in rep_warn["warnings"] if w["gate"] == "gate4_solo_filter_drift" for ex in w["examples"]
    }
    assert "Aux Horns" not in tracks_flagged

    # Strict mode promotes Gate 4g to a failing error.
    rep_strict = validate_als_integrity(
        leaked_als, check_project_cfg=False, check_media=False, strict_solo_filters=True
    )
    assert rep_strict["passed"] is False
    assert any(e["gate"] == "gate4_solo_filter_drift" for e in rep_strict["errors"])


def test_set_build_als_anchors_eq8_envelopes_preventing_solo_filter_leaks(tmp_path: Path) -> None:
    # Regression test: 3 alternating slots ending with tight_hat_breakbeat on Deck A previously
    # caused Deck A's HPF (32 -> 200 Hz) and LPF (19000 -> 1800 Hz) to ramp linearly across Slot 1!
    tmpl = write_minimal_template_als(tmp_path / "tmpl_2decks.als")
    wav1 = _synth_perc_track(tmp_path / "s1.wav", bpm=136.0, n_beats=224, hi_amp=0.05)
    wav2 = _synth_perc_track(tmp_path / "s2.wav", bpm=136.0, n_beats=224, hi_amp=0.05)
    wav3 = _synth_perc_track(tmp_path / "s3.wav", bpm=136.0, n_beats=224, hi_amp=0.05)

    res = set_build_als(
        template_als_path=str(tmpl),
        output_dir=str(tmp_path / "out_proj"),
        project_name="SoloFilterAnchorTest",
        tempo_bpm=136.0,
        slots=[
            {"source_path": str(wav1), "label": "S1", "deck": "A", "native_bpm": 136.0, "source_start_sec": 0.0, "duration_beats": 192.0, "overlap_from_prev": 0.0, "transition_mode": "hardcut", "skip_aural_resnap": True},
            {"source_path": str(wav2), "label": "S2", "deck": "B", "native_bpm": 136.0, "source_start_sec": 0.0, "duration_beats": 192.0, "overlap_from_prev": 32.0, "transition_mode": "sculpt", "skip_aural_resnap": True},
            {"source_path": str(wav3), "label": "S3", "deck": "A", "native_bpm": 136.0, "source_start_sec": 0.0, "duration_beats": 192.0, "overlap_from_prev": 32.0, "transition_mode": "tight_hat_breakbeat", "skip_aural_resnap": True},
        ],
    )
    als_p = Path(res["als_path"])
    integrity = validate_als_integrity(als_p, strict_devices=False, strict_solo_filters=True)
    assert integrity["gates"]["gate4_solo_filter_drift"] is True
    assert integrity["metrics"]["solo_filter_drifts"] == 0


def test_analyze_grid_stability_detects_sub_sine_masking_and_perc_drift(tmp_path: Path) -> None:
    # Rolling 50 Hz sub at 0 ms while crisp 1600-3100 Hz drum attacks land +48 ms later at 168.0 BPM,
    # declared at slightly slow 167.85 BPM so percussive linear drift is also detected cleanly!
    wav = _synth_perc_track(
        tmp_path / "soundboy_trap.wav",
        bpm=168.0,
        n_beats=224,
        sub_offset_ms=0.0,
        perc_offset_ms=48.0,
        sub_amp=0.45,
        perc_amp=0.35,
    )
    rep = analyze_grid_stability(
        str(wav),
        bpm=167.85,
        origin_sec=0.0,
        duration_beats=192.0,
        step_beats=32.0,
        window_beats=16.0,
    )
    assert rep["sub_sine_masking"]["flag"] is True
    assert abs(rep["sub_sine_masking"]["divergence_ms"]) >= 35.0
    # True percussive tempo should be recovered near 168.0 BPM (within 0.10 BPM)
    assert abs(rep["perc_implied_bpm"] - 168.0) <= 0.10
    assert rep["perc_drift_warning"] is True
    assert rep["automatic_edit_authorized"] is False


def test_measure_overlap_flams_perc_lag_and_upper_register_clash(tmp_path: Path) -> None:
    wav_a = _synth_perc_track(
        tmp_path / "track_a.wav", bpm=168.0, n_beats=96, sub_offset_ms=0.0, perc_offset_ms=0.0, hi_amp=0.32
    )
    # Track B percussive hits lag +32 ms behind Track A AND also carries loud >5 kHz hats!
    wav_b = _synth_perc_track(
        tmp_path / "track_b.wav", bpm=168.0, n_beats=96, sub_offset_ms=0.0, perc_offset_ms=32.0, hi_amp=0.32
    )
    rep = measure_overlap_flams([
        {"source_path": str(wav_a), "label": "Track A", "native_bpm": 168.0, "source_start_sec": 0.0, "duration_beats": 64.0},
        {"source_path": str(wav_b), "label": "Track B", "native_bpm": 168.0, "source_start_sec": 0.0, "duration_beats": 64.0, "overlap_from_prev": 32.0},
    ])
    ov = rep["overlaps"][0]
    assert 24.0 <= ov["perc_lag_ms"] <= 40.0
    assert ov["perc_flam_flag"] is True
    assert ov["upper_register_clash_flag"] is True
    assert rep["upper_register_clash_count"] == 1
    assert rep["perc_flam_count"] == 1

    # Align Track B (+0.032 s) and remove its >5 kHz hats -> both flags clear!
    wav_b_clean = _synth_perc_track(
        tmp_path / "track_b_clean.wav", bpm=168.0, n_beats=96, sub_offset_ms=0.0, perc_offset_ms=0.0, hi_amp=0.0
    )
    rep_ok = measure_overlap_flams([
        {"source_path": str(wav_a), "label": "Track A", "native_bpm": 168.0, "source_start_sec": 0.0, "duration_beats": 64.0},
        {"source_path": str(wav_b_clean), "label": "Track B Clean", "native_bpm": 168.0, "source_start_sec": 0.0, "duration_beats": 64.0, "overlap_from_prev": 32.0},
    ])
    ov_ok = rep_ok["overlaps"][0]
    assert abs(ov_ok["perc_lag_ms"]) <= 6.0
    assert ov_ok["perc_flam_flag"] is False
    assert ov_ok["upper_register_clash_flag"] is False


def test_audit_transition_structure_detects_delayed_drop_outgoing_surge_and_hi_clash(tmp_path: Path) -> None:
    sr = 24000
    bpm = 168.0
    spb = 60.0 / bpm
    bar_n = int(round(4.0 * spb * sr))

    # Outgoing Track A (16 bars): Bars 0-11 quiet breakdown (-19 dB) + hats, Bars 12-15 loud surge (-9 dB) + hats!
    n_a = 16 * bar_n
    t_a = np.arange(n_a, dtype=np.float64) / sr
    y_a = np.zeros(n_a, dtype=np.float64)
    for bar in range(16):
        s0, s1 = bar * bar_n, (bar + 1) * bar_n
        amp = 0.08 if bar < 12 else 0.36
        y_a[s0:s1] = amp * np.sin(2.0 * np.pi * 180.0 * t_a[s0:s1]) + 0.09 * np.sin(2.0 * np.pi * 8000.0 * t_a[s0:s1])
    pa = tmp_path / "out_surge.wav"
    sf.write(str(pa), np.column_stack([y_a, y_a]).astype(np.float32), sr, subtype="PCM_16")

    # Incoming Track B (12 bars): Bars 0-4 quiet intro (-21 dB) + hats; Bar 5 dramatic drop (-9 dB + heavy 55 Hz sub)!
    n_b = 12 * bar_n
    t_b = np.arange(n_b, dtype=np.float64) / sr
    y_b = np.zeros(n_b, dtype=np.float64)
    for bar in range(12):
        s0, s1 = bar * bar_n, (bar + 1) * bar_n
        if bar < 5:
            y_b[s0:s1] = 0.06 * np.sin(2.0 * np.pi * 420.0 * t_b[s0:s1]) + 0.08 * np.sin(2.0 * np.pi * 8200.0 * t_b[s0:s1])
        else:
            y_b[s0:s1] = 0.42 * np.sin(2.0 * np.pi * 55.0 * t_b[s0:s1]) + 0.25 * np.sin(2.0 * np.pi * 320.0 * t_b[s0:s1]) + 0.08 * np.sin(2.0 * np.pi * 8200.0 * t_b[s0:s1])
    pb = tmp_path / "in_delayed_drop.wav"
    sf.write(str(pb), np.column_stack([y_b, y_b]).astype(np.float32), sr, subtype="PCM_16")

    rep = audit_transition_structure([
        {"source_path": str(pa), "label": "Out Surge", "native_bpm": bpm, "source_start_sec": 0.0, "duration_beats": 64.0},
        {"source_path": str(pb), "label": "In Delayed Drop", "native_bpm": bpm, "source_start_sec": 0.0, "duration_beats": 48.0, "overlap_from_prev": 32.0},
    ])
    assert rep["schema"] == "pocket.transition-structure/v1"
    assert rep["automatic_edit_authorized"] is False
    assert rep["read_only"] is True
    assert rep["delayed_incoming_drop_count"] == 1
    assert rep["outgoing_late_surge_count"] == 1
    assert rep["upper_register_competition_count"] == 1

    tr = rep["transitions"][0]
    assert tr["delayed_incoming_drop"]["drop_bar_offset"] == 5
    assert tr["delayed_incoming_drop"]["drop_beats_offset"] == 20.0
    assert tr["outgoing_late_surge_flag"] is True
    assert tr["upper_register_competition_flag"] is True

    # Codex P2 regression 1: an 8-beat (2-bar) incoming slot must NOT report an unplayed drop at bar 5!
    rep_short = audit_transition_structure([
        {"source_path": str(pa), "label": "Out Surge", "native_bpm": bpm, "source_start_sec": 0.0, "duration_beats": 64.0},
        {"source_path": str(pb), "label": "Short 8b Slot", "native_bpm": bpm, "source_start_sec": 0.0, "duration_beats": 8.0, "overlap_from_prev": 8.0},
    ])
    tr_short = rep_short["transitions"][0]
    assert tr_short["delayed_incoming_drop_flag"] is False
    assert len(tr_short["incoming_intro_bars"]) == 2


def test_audit_transition_structure_decouples_long_overlap_from_scan_intro_bars(tmp_path: Path) -> None:
    # Codex P2 regression 2: on a 64-beat (16-bar) overlap where upper-register hats enter on
    # bars 5..15 of the incoming track, overlap diagnostics must cover all 16 overlap bars
    # regardless of scan_intro_bars (e.g. scan_intro_bars=4 vs scan_intro_bars=12).
    sr = 24000
    bpm = 168.0
    spb = 60.0 / bpm
    bar_n = int(round(4.0 * spb * sr))

    # Outgoing (16 bars): steady hats across entire 16-bar overlap.
    n_tot = 16 * bar_n
    t = np.arange(n_tot, dtype=np.float64) / sr
    y_a = 0.22 * np.sin(2.0 * np.pi * 160.0 * t) + 0.12 * np.sin(2.0 * np.pi * 8000.0 * t)
    pa = tmp_path / "long_out.wav"
    sf.write(str(pa), np.column_stack([y_a, y_a]).astype(np.float32), sr, subtype="PCM_16")

    # Incoming (16 bars): bars 0..3 silent hats (pads only), bars 4..15 loud hats!
    y_b = 0.22 * np.sin(2.0 * np.pi * 160.0 * t)
    y_b[4 * bar_n :] += 0.12 * np.sin(2.0 * np.pi * 8200.0 * t[4 * bar_n :])
    pb = tmp_path / "long_in.wav"
    sf.write(str(pb), np.column_stack([y_b, y_b]).astype(np.float32), sr, subtype="PCM_16")

    slots = [
        {"source_path": str(pa), "label": "Long Out", "native_bpm": bpm, "source_start_sec": 0.0, "duration_beats": 64.0},
        {"source_path": str(pb), "label": "Long In", "native_bpm": bpm, "source_start_sec": 0.0, "duration_beats": 64.0, "overlap_from_prev": 64.0},
    ]
    rep_4 = audit_transition_structure(slots, scan_intro_bars=4)
    rep_12 = audit_transition_structure(slots, scan_intro_bars=12)
    t4 = rep_4["transitions"][0]
    t12 = rep_12["transitions"][0]
    assert t4["upper_register_competition_flag"] is True
    assert t12["upper_register_competition_flag"] is True
    assert t4["incoming_overlap_hi_dbfs"] == t12["incoming_overlap_hi_dbfs"]
    assert t4["outgoing_overlap_hi_dbfs"] == t12["outgoing_overlap_hi_dbfs"]
    assert len(t4["incoming_intro_bars"]) == 4
    assert len(t12["incoming_intro_bars"]) == 12


def test_capabilities_lists_audit_transition_structure() -> None:
    caps = capabilities_list(domain="set", limit=50)["capabilities"]
    by_tool = {c["public_tool"]: c for c in caps}
    assert "audit_transition_structure" in by_tool
    entry = by_tool["audit_transition_structure"]
    assert entry["output_schema"] == "pocket.transition-structure/v1"
    assert entry["provider"] == "pocket_music.set_audition.audit_transition_structure"
