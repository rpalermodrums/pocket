# SPDX-License-Identifier: AGPL-3.0-only
"""Generated-fixture tests for segmented phase continuity and zoom-out cue downbeat resolution."""

from __future__ import annotations

import math

import numpy as np
import pytest

from pocket_music.aural_drum_grid import (
    resolve_cue_downbeat_zoom_out,
    scan_grid_phase_continuity,
    score_bar1_beat1_parity,
)
from pocket_music.errors import PocketError

SR = 22050
BPM = 128.0
PERIOD = 60.0 / BPM
BAR = 4 * PERIOD


def _kick(dur_s: float = 0.12, amp: float = 0.8) -> np.ndarray:
    n = round(SR * dur_s)
    t = np.arange(n) / SR
    freq = 52.0 + 70.0 * np.exp(-t / 0.018)
    phase = 2.0 * math.pi * np.cumsum(freq) / SR
    return amp * np.exp(-t / 0.05) * np.minimum(1.0, t / 0.0015) * np.sin(phase)


def _hat(dur_s: float = 0.03, amp: float = 0.3) -> np.ndarray:
    n = round(SR * dur_s)
    rng = np.random.default_rng(7)
    return amp * rng.standard_normal(n) * np.exp(-np.arange(n) / (SR * 0.008))


def _place(buf: np.ndarray, sig: np.ndarray, t: float) -> None:
    i = round(t * SR)
    if 0 <= i < len(buf):
        j = min(len(buf), i + len(sig))
        buf[i:j] += sig[: j - i]


def _render(
    dur: float,
    *,
    resets: tuple[tuple[float, float], ...] = (),
    accent: bool = False,
    sub_sections: bool = False,
    clap: bool = False,
    origin: float = 0.0,
) -> np.ndarray:
    """4-on-the-floor kick grid at BPM; `resets` = (time, beat_shift) cumulative phase jumps."""
    buf = np.zeros(round(dur * SR) + SR, dtype=np.float64)
    kick, hat = _kick(), _hat()
    clap_sig = _hat(0.06, 0.5)
    beat = 0
    t = origin
    shift = 0.0
    pending = sorted(resets)
    while t < dur - 0.2:
        while pending and t >= pending[0][0]:
            shift += pending[0][1] * PERIOD
            pending.pop(0)
        tb = t + shift
        slot = beat % 4
        if not (accent and slot == 2):  # accent = no kick on Beat 3, so Beat 1 is unambiguous
            _place(buf, kick, tb)
        _place(buf, hat, tb + 0.5 * PERIOD)
        if clap and slot in (1, 3):
            _place(buf, clap_sig, tb)
        beat += 1
        t = origin + beat * PERIOD
    if sub_sections:
        # 55 Hz sub pad switches on at every 8-bar boundary and off 8 bars later, starting on Beat 1.
        tt = np.arange(len(buf)) / SR
        gate = ((tt // (8 * BAR)) % 2 == 0).astype(np.float64)
        buf += 0.25 * gate * np.sin(2.0 * math.pi * 55.0 * tt)
    return np.clip(buf[: round(dur * SR)], -1.0, 1.0)


def test_parity_reports_q_margin_and_low_confidence_flag():
    pcm = _render(40.0, accent=True, clap=True)
    res = score_bar1_beat1_parity(pcm, native_bpm=BPM, origin_seconds=0.0, sample_rate=SR)
    assert res["q_margin"] == round(res["rotations"][0]["score"] - res["rotations"][1]["score"], 4)
    assert res["q_margin"] >= 0.04
    assert res["winning_q"] == 0
    assert res["low_parity_confidence"] is False
    assert res["automatic_edit_authorized"] is False

    flat = _render(40.0)  # plain four-on-the-floor: every rotation ties
    flat_res = score_bar1_beat1_parity(flat, native_bpm=BPM, origin_seconds=0.0, sample_rate=SR)
    assert flat_res["q_margin"] < 0.04
    assert flat_res["low_parity_confidence"] is True


def test_scan_steady_grid_has_one_segment_and_no_turnaround():
    pcm = _render(100.0, accent=True, origin=0.1)
    scan = scan_grid_phase_continuity(pcm, native_bpm=BPM, sample_rate=SR)
    assert len(scan["phase_segments"]) == 1
    assert scan["turnaround_events"] == []
    assert scan["has_internal_meter_reset"] is False
    seg = scan["phase_segments"][0]
    assert seg["stable"] is True
    assert seg["phase_std_beats"] <= 0.06
    assert abs(seg["beat_phase_sec"] - 0.1) < 0.012
    assert scan["evidence_status"] == "hypothesis"
    assert scan["automatic_edit_authorized"] is False


def test_scan_detects_half_beat_turnaround_and_phase_jump():
    reset_t = 50.0
    pcm = _render(120.0, accent=True, resets=((reset_t, -0.5),))
    scan = scan_grid_phase_continuity(pcm, native_bpm=BPM, sample_rate=SR)
    assert len(scan["phase_segments"]) == 2
    ev = scan["turnaround_events"]
    assert len(ev) == 1
    assert ev[0]["delta_beats"] == 0.5
    assert ev[0]["kind"] == "bar_pattern_shift"
    assert ev[0]["instantaneous_bpm_constant"] is True
    assert abs(ev[0]["time_sec"] - reset_t) <= 2 * BAR
    first, second = scan["phase_segments"]
    delta = (second["beat_phase_sec"] - first["beat_phase_sec"]) % PERIOD
    assert abs(delta - 0.5 * PERIOD) < 0.012
    assert first["end_sec"] <= second["start_sec"] + 1e-6


def test_scan_quantizes_quarter_beat_reset():
    pcm = _render(120.0, accent=True, resets=((50.0, 0.25),))
    scan = scan_grid_phase_continuity(pcm, native_bpm=BPM, sample_rate=SR)
    assert [e["delta_beats"] for e in scan["turnaround_events"]] == [0.25]


def test_resolver_locks_to_post_reset_segment_not_intro_phase():
    pcm = _render(150.0, accent=True, clap=True, resets=((50.0, -0.5),))
    # Requested cue is extrapolated from the intro grid and lands half a beat off the real kick.
    cue = 100.0
    res = resolve_cue_downbeat_zoom_out(
        pcm, native_bpm=BPM, cue_start_sec=cue, cue_duration_beats=64.0, sample_rate=SR
    )
    assert res["crosses_internal_meter_reset"] is False
    assert res["phase_segment"]["start_sec"] >= 45.0
    ph = res["local_beat_phase_sec"]
    true_phase = (-0.5 * PERIOD) % PERIOD
    assert min(abs(ph - true_phase), PERIOD - abs(ph - true_phase)) < 0.012
    assert res["entry_step0_lock"]["step0_locked"] is True
    assert abs(res["entry_step0_lock"]["kick_offset_ms"]) <= 15.0
    assert res["exit_step0_lock"]["step0_locked"] is True
    assert res["evidence_status"] == "hypothesis"
    assert res["automatic_edit_authorized"] is False
    # cue snapped onto the real grid: recommended start sits on the shifted kick lattice
    frac = ((res["recommended_cue_start_sec"] - true_phase) / PERIOD) % 1.0
    assert min(frac, 1.0 - frac) < 0.03


def test_resolver_flags_cue_crossing_internal_reset():
    pcm = _render(150.0, accent=True, clap=True, resets=((80.0, 0.5),))
    res = resolve_cue_downbeat_zoom_out(
        pcm, native_bpm=BPM, cue_start_sec=60.0, cue_duration_beats=64.0, sample_rate=SR
    )
    assert res["crosses_internal_meter_reset"] is True
    assert len(res["reset_times_sec"]) == 1
    assert abs(res["reset_times_sec"][0] - 80.0) <= 2 * BAR
    assert res["first_clean_sec_after_reset"] is not None
    # reset sits ~20 s into a ~30 s cue: well after the first 32 beats, inside the final 32 beats
    assert res["reset_in_first_32_beats"] is False
    assert res["reset_in_final_32_beats"] is True
    assert res["step0_ok"] is False  # the extrapolated exit grid no longer sits on the kick


def test_resolver_local_confident_cue_does_not_zoom():
    pcm = _render(120.0, accent=True, clap=True)
    res = resolve_cue_downbeat_zoom_out(pcm, native_bpm=BPM, cue_start_sec=PERIOD * 8, sample_rate=SR)
    assert res["zoom_level_used"] == "local"
    assert res["q_margin_zoomed"] is None
    assert res["winning_q"] == 0
    assert abs(res["beat_shift_from_requested"]) < 0.05


def test_resolver_zoom_out_fixes_downbeat_when_local_window_is_featureless():
    # Four-on-the-floor with no backbeat and no accents: the local cue span carries no Beat-1 evidence.
    # Only the 8-bar sub-pad boundaries over the full segment identify true Beat 1.
    pcm = _render(130.0, sub_sections=True)
    cue = 17 * BAR + PERIOD  # beat 2 of bar 18; the 4-bar cue span stays inside one 8-bar pad block
    res = resolve_cue_downbeat_zoom_out(
        pcm, native_bpm=BPM, cue_start_sec=cue, cue_duration_beats=16.0, sample_rate=SR
    )
    assert res["low_parity_confidence_local"] is True
    assert res["zoom_level_used"] == "segment"
    assert res["q_margin_zoomed"] is not None and res["q_margin_zoomed"] > res["q_margin_local"]
    assert res["zoom_components"]["structural_boundary_shares"][res["winning_q"]] == max(
        res["zoom_components"]["structural_boundary_shares"]
    )
    # true Beat 1 is one beat before the requested cue (cue sits on beat 2 of a bar)
    assert res["recommended_cue_start_sec"] == pytest.approx(cue - PERIOD, abs=0.02)
    assert res["beat_shift_from_requested"] == pytest.approx(-1.0, abs=0.06)


def test_resolver_reuses_precomputed_scan():
    pcm = _render(120.0, accent=True, clap=True, resets=((50.0, -0.5),))
    scan = scan_grid_phase_continuity(pcm, native_bpm=BPM, sample_rate=SR)
    a = resolve_cue_downbeat_zoom_out(
        pcm, native_bpm=BPM, cue_start_sec=90.0, sample_rate=SR, phase_scan=scan
    )
    b = resolve_cue_downbeat_zoom_out(pcm, native_bpm=BPM, cue_start_sec=90.0, sample_rate=SR)
    assert a["recommended_cue_start_sec"] == pytest.approx(b["recommended_cue_start_sec"], abs=0.003)
    assert a["winning_q"] == b["winning_q"]


def test_inputs_are_validated():
    pcm = _render(30.0, accent=True)
    with pytest.raises(PocketError):
        scan_grid_phase_continuity(pcm, native_bpm=BPM, sample_rate=SR, window_bars=4, hop_bars=8)
    with pytest.raises(PocketError):
        scan_grid_phase_continuity(pcm, native_bpm=BPM)  # array needs sample_rate
    with pytest.raises(PocketError):
        resolve_cue_downbeat_zoom_out(pcm, native_bpm=BPM, cue_start_sec=-1.0, sample_rate=SR)
    with pytest.raises(PocketError):
        resolve_cue_downbeat_zoom_out(pcm, native_bpm=BPM, cue_start_sec=999.0, sample_rate=SR)
    with pytest.raises(PocketError):
        resolve_cue_downbeat_zoom_out(
            pcm, native_bpm=BPM, cue_start_sec=1.0, cue_duration_beats=4.0, sample_rate=SR
        )


def _snare_burst(dur_s: float = 0.09, amp: float = 0.65) -> np.ndarray:
    n = round(SR * dur_s)
    t = np.arange(n) / SR
    rng = np.random.default_rng(19)
    tone = 0.35 * np.sin(2.0 * math.pi * 210.0 * t) * np.exp(-t / 0.025)
    snap = 0.65 * rng.standard_normal(n) * np.exp(-t / 0.022)
    return amp * (tone + snap)


def test_halftime_beat3_snare_does_not_flip_parity_to_q1_or_q3():
    """Half-time UK bass/dubstep (kick on Beat 1, lone snare on Beat 3) must win q=0, never q=1 or q=3."""
    dur = 48.0
    buf = np.zeros(round(dur * SR) + SR, dtype=np.float64)
    kick, snare, hat = _kick(), _snare_burst(), _hat(0.025, 0.14)
    n_bars = int(dur // BAR)
    for bar in range(n_bars):
        t0 = bar * BAR
        _place(buf, kick, t0)  # Beat 1.0
        _place(buf, kick, t0 + 2.5 * PERIOD)  # syncopated 2-step kick on 3.5 ("and" of 3)
        _place(buf, snare, t0 + 2.0 * PERIOD)  # Half-time snare on Beat 3.0!
        for sub8 in range(8):
            _place(buf, hat, t0 + sub8 * 0.5 * PERIOD)
    pcm = np.clip(buf[: round(dur * SR)], -1.0, 1.0)

    par = score_bar1_beat1_parity(pcm, native_bpm=BPM, origin_seconds=0.0, sample_rate=SR)
    assert par["winning_q"] == 0
    assert par["rotations"][0]["halftime_detected"] is True
    assert par["q_margin"] >= 0.05


def test_broken_2step_upbeat_kicks_resolve_to_true_downbeat_not_eighth_upbeat():
    """2-step pattern with MORE kicks on .5 upbeats (2.5 & 3.5) than .0 (1.0) + 2&4 snares must lock to .0!"""
    dur = 90.0
    buf = np.zeros(round(dur * SR) + SR, dtype=np.float64)
    kick, snare, hat = _kick(0.11, 0.78), _snare_burst(0.08, 0.62), _hat(0.03, 0.22)
    n_bars = int(dur // BAR)
    for bar in range(n_bars):
        t0 = bar * BAR
        _place(buf, kick, t0)  # 1 kick on .0 (Beat 1.0)
        _place(buf, kick, t0 + 1.5 * PERIOD)  # upbeat kick #1 ("and" of 2)
        _place(buf, kick, t0 + 2.5 * PERIOD)  # upbeat kick #2 ("and" of 3) -> 2:1 upbeat kick dominance!
        _place(buf, snare, t0 + 1.0 * PERIOD)  # Beat 2.0 snare
        _place(buf, snare, t0 + 3.0 * PERIOD)  # Beat 4.0 snare
        for q in range(4):
            _place(buf, hat, t0 + (q + 0.5) * PERIOD)  # offbeat open hats on .5 too!
    # Add 8-bar sub-bass drop entrances at bars 8 and 24
    tt = np.arange(len(buf)) / SR
    gate = (((tt >= 8 * BAR) & (tt < 16 * BAR)) | (tt >= 24 * BAR)).astype(np.float64)
    buf += 0.24 * gate * np.sin(2.0 * math.pi * 55.0 * tt)
    pcm = np.clip(buf[: round(dur * SR)], -1.0, 1.0)

    # Request a cue wrongly placed on an 8th-note upbeat (+2.50 beats into bar 10, like Lanark Artefax!)
    true_bar1 = 10 * BAR
    wrong_upbeat_cue = true_bar1 + 2.5 * PERIOD
    res = resolve_cue_downbeat_zoom_out(
        pcm, native_bpm=BPM, cue_start_sec=wrong_upbeat_cue, cue_duration_beats=32.0, sample_rate=SR
    )
    # Recommended Bar-1 Beat-1 must land on an integer multiple of BAR (0.00 mod BAR), NOT a .5 upbeat!
    mod_bar_beats = ((res["recommended_cue_start_sec"] / PERIOD) + 0.5) % 4.0 - 0.5
    assert abs(mod_bar_beats) < 0.08


def test_phrase_hypermeter_identifies_bar1_of_4bar_phrase():
    """4-bar phrase entrances resolve Bar 1 of 4 even when requested cue lands on Bar 2 (+4 beats)."""
    pcm = _render(130.0, accent=True, clap=True, sub_sections=True)
    # Request cue on Bar 9 (4 beats = 1 bar after the 8-bar sub-section drop at 8 * BAR!)
    cue_bar2 = 8 * BAR + 1 * BAR
    res = resolve_cue_downbeat_zoom_out(
        pcm, native_bpm=BPM, cue_start_sec=cue_bar2, cue_duration_beats=32.0, sample_rate=SR
    )
    assert res["winning_q"] == 0
    assert res["phrase_bars"] == 4
    assert res["winning_phrase_bar"] == 3  # +3 bars forward (or -1 bar back) reaches 8*BAR / 12*BAR!
    assert res["phrase_margin"] >= 0.04
    assert res["recommended_phrase_bar1_sec"] == pytest.approx(8 * BAR, abs=0.04)



def test_certify_recording_phrase_grid_detects_14step_7_8_odd_meter_and_111_origin():
    """A 14-sixteenth (7/8) groove repeats every 14 sixteenths and wins bar_steps=14 with accurate 1.1.1 origin."""
    from pocket_music.aural_drum_grid import certify_recording_phrase_grid

    bpm = 130.0
    p16 = (60.0 / bpm) / 4.0
    bar14 = 14.0 * p16
    origin = 3.0 * p16  # shifted by 3 sixteenths
    n_bars = 28
    dur = origin + n_bars * bar14 + 0.5
    buf = np.zeros(round(dur * SR) + SR, dtype=np.float64)
    kick, snare, hat = _kick(0.09, 0.80), _snare_burst(0.07, 0.65), _hat(0.02, 0.16)
    for bar in range(n_bars):
        t0 = origin + bar * bar14
        # 4 + 3 + 3 + 4 = 14-step pattern (like Minor Science — Volumes)
        _place(buf, kick, t0 + 0.0 * p16)
        _place(buf, snare, t0 + 4.0 * p16)
        _place(buf, kick, t0 + 7.0 * p16)
        _place(buf, snare, t0 + 10.0 * p16)
        for s in range(0, 14, 2):
            _place(buf, hat, t0 + s * p16)
    pcm = np.clip(buf[: round(dur * SR)], -1.0, 1.0)

    cert = certify_recording_phrase_grid(pcm, nominal_bpm=bpm, sample_rate=SR, fine_bpm_radius=0.0)
    assert cert["schema"] == "pocket.phrase-grid-certification/v1"
    assert cert["automatic_edit_authorized"] is False
    assert cert["recommended_bar_steps"] == 14
    assert cert["recommended_meter_hint"] == "7/8"
    err_s = ((cert["bar_111_origin_sec"] - origin + 0.5 * bar14) % bar14) - 0.5 * bar14
    assert abs(err_s) < 0.035
    assert {h["bar_steps"] for h in cert["cycle_hypotheses"]} == {12, 14, 16}

    # Fine BPM sweep recovers true BPM when nominal_bpm is slightly off
    cert_swept = certify_recording_phrase_grid(
        pcm, nominal_bpm=bpm - 0.06, sample_rate=SR, fine_bpm_radius=0.10, fine_bpm_step=0.02
    )
    assert abs(cert_swept["recommended_sixteenth_bpm"] - bpm) <= 0.021
    assert cert_swept["recommended_bar_steps"] == 14


def test_certify_and_zoom_edge_cases_and_strict_validation():
    from pocket_music.aural_drum_grid import certify_recording_phrase_grid

    pcm = _render(12.0, accent=True, clap=True)
    # Reject booleans, floats, strings, and empty sequences in candidate_bar_steps
    for bad_steps in ([True], [False, 16], [16.0], "16", (), [15]):
        with pytest.raises(PocketError):
            certify_recording_phrase_grid(pcm, nominal_bpm=BPM, sample_rate=SR, candidate_bar_steps=bad_steps)  # type: ignore[arg-type]

    # Reject active_start_sec >= dur instead of silently falling back to 0.0
    with pytest.raises(PocketError, match="active_start_sec"):
        certify_recording_phrase_grid(pcm, nominal_bpm=BPM, sample_rate=SR, active_start_sec=12.0)
    with pytest.raises(PocketError, match="active_start_sec"):
        certify_recording_phrase_grid(pcm, nominal_bpm=BPM, sample_rate=SR, active_start_sec=50.0)

    # Reject out-of-range/bool nominal_bpm, sample_rate=True, and unbounded fine BPM sweep step counts
    for bad_bpm in (True, 10.0, 450.0, float("nan")):
        with pytest.raises(PocketError):
            certify_recording_phrase_grid(pcm, nominal_bpm=bad_bpm, sample_rate=SR)  # type: ignore[arg-type]
    with pytest.raises(PocketError, match="sample_rate"):
        scan_grid_phase_continuity(pcm, native_bpm=BPM, sample_rate=True)  # type: ignore[arg-type]
    with pytest.raises(PocketError):
        certify_recording_phrase_grid(
            pcm, nominal_bpm=BPM, sample_rate=SR, fine_bpm_radius=5.0, fine_bpm_step=0.0001
        )

    # Short recording (< 1 full bar: n_tot_sub < n_sub) returns valid hypothesis and flags meter_ambiguous
    short_pcm = _render(1.4, accent=True)
    short_cert = certify_recording_phrase_grid(short_pcm, nominal_bpm=60.0, sample_rate=SR, fine_bpm_radius=0.0)
    assert short_cert["schema"] == "pocket.phrase-grid-certification/v1"
    assert short_cert["meter_ambiguous"] is True
    assert short_cert["automatic_edit_authorized"] is False

    # Malformed phase_scan raises PocketError (never KeyError) and end-of-file cues stay < dur
    for bad_scan in (
        {"native_bpm": BPM},
        {"schema": "wrong/v1", "phase_segments": [], "turnaround_events": []},
        {"native_bpm": BPM, "beats_per_bar": 3, "phase_segments": [], "turnaround_events": []},
        {"native_bpm": BPM, "phase_segments": [{"start_sec": 0.0}], "turnaround_events": []},
    ):
        with pytest.raises(PocketError):
            resolve_cue_downbeat_zoom_out(
                pcm, native_bpm=BPM, cue_start_sec=1.0, cue_duration_beats=8.0, sample_rate=SR, phase_scan=bad_scan
            )

    near_end = resolve_cue_downbeat_zoom_out(
        pcm, native_bpm=BPM, cue_start_sec=11.9, cue_duration_beats=8.0, sample_rate=SR
    )
    assert 0.0 <= near_end["recommended_cue_start_sec"] < 12.0
    assert 0.0 <= near_end["recommended_phrase_bar1_sec"] < 12.0
