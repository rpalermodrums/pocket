# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for melodic harmonic dissonance, varispeed pitch-lock, upper-band tonality & vocal-cutoff guards."""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from pocket_music.aural_harmony import (
    assess_chroma_dissonance,
    detect_vocal_cutoff_risk,
    measure_upper_band_tonality,
)
from pocket_music.dsp_adapters import discover_dsp_adapters
from pocket_music.set_audition import (
    _apply_4band_slot_envelopes,
    _decode_pitch_locked_slot_span,
    _window_beat_vector,
    set_audition_plan,
)
from pocket_music.set_build_als import set_build_als


def _has_rubberband() -> bool:
    caps = discover_dsp_adapters()
    return bool(caps.get("profiles", {}).get("librubberband_mixed_formant/v1", {}).get("available"))


def _minimal_template_als(path: Path) -> Path:
    """Create a minimal valid gzipped Ableton Live .als template matching set_build_als expectations."""
    import gzip

    from e2e_synth_helpers import write_minimal_template_als

    write_minimal_template_als(path)
    assert path.is_file()
    with gzip.open(path, "rb") as gz:
        assert b"<Ableton" in gz.read(256)
    return path


def _synth_chord_wav(
    path: Path,
    *,
    freqs_hz: list[float],
    dur_sec: float = 16.0,
    sr: int = 48000,
    bpm: float = 100.0,
    center_vocal_end_sec: float | None = None,
    upper_tonal_hz: list[float] | None = None,
    noisy_hats: bool = False,
    seed: int = 1,
) -> Path:
    """Synthesize a clean rhythmic + harmonic stereo WAV at runtime (zero committed media)."""
    n = round(dur_sec * sr)
    t = np.arange(n, dtype=np.float64) / float(sr)
    rng = np.random.default_rng(seed)

    # Steady quarter-note kick pulse
    spb = 60.0 / bpm
    beat_phase = np.mod(t, spb)
    kick = 0.28 * np.sin(2.0 * math.pi * (55.0 + 75.0 * np.exp(-beat_phase / 0.025)) * beat_phase) * np.exp(
        -beat_phase / 0.09
    )

    # Wide harmonic pad/chords
    pad_l = np.zeros(n, dtype=np.float64)
    pad_r = np.zeros(n, dtype=np.float64)
    for k, f in enumerate(freqs_hz):
        s = 0.10 * np.sin(2.0 * math.pi * f * t + 0.3 * k)
        if k % 2 == 0:
            pad_l += s
            pad_r += 0.65 * s
        else:
            pad_l += 0.65 * s
            pad_r += s

    # Optional bright pitched upper-band harmonics (>2800 Hz, e.g. funk guitar / synth chime)
    if upper_tonal_hz:
        for f in upper_tonal_hz:
            sig = 0.06 * np.sin(2.0 * math.pi * f * t)
            pad_l += sig
            pad_r += sig

    # Optional unpitched hi-hat noise bursts (>3000 Hz)
    if noisy_hats:
        from scipy.signal import butter, sosfiltfilt

        noise = rng.standard_normal(n)
        hi_noise = sosfiltfilt(butter(4, 3400.0, btype="highpass", fs=sr, output="sos"), noise)
        hat_env = np.exp(-np.mod(t + 0.5 * spb, 0.5 * spb) / 0.03)
        hats = 0.09 * hi_noise * hat_env
        pad_l += hats
        pad_r += hats

    # Optional center-panned lead vocal formant simulation (320-3000 Hz, identical L/R)
    vox = np.zeros(n, dtype=np.float64)
    if center_vocal_end_sec is not None:
        m = t < center_vocal_end_sec
        tm = t[m]
        vox[m] = (
            0.16 * np.sin(2.0 * math.pi * 520.0 * tm)
            + 0.12 * np.sin(2.0 * math.pi * 1180.0 * tm)
            + 0.08 * np.sin(2.0 * math.pi * 2350.0 * tm)
        )

    stereo = np.column_stack([kick + pad_l + vox, kick + pad_r + vox])
    peak = float(np.max(np.abs(stereo)))
    if peak > 0.85:
        stereo *= 0.85 / peak
    sf.write(str(path), stereo, sr, subtype="PCM_24")
    return path


def test_assess_chroma_dissonance_catches_melodic_semitone_and_microtonal_detune():
    # Rich melodic diatonic distributions (high self-roughness): E major vs Eb minor (semitone clash!)
    # Pitch classes: C=0, C#=1, D=2, Eb=3, E=4, F=5, F#=6, G=7, Ab=8, A=9, Bb=10, B=11
    e_maj = np.array([0.02, 0.08, 0.02, 0.09, 0.24, 0.02, 0.10, 0.02, 0.16, 0.08, 0.02, 0.15])
    eb_min = np.array([0.02, 0.08, 0.02, 0.25, 0.02, 0.10, 0.17, 0.02, 0.09, 0.02, 0.16, 0.05])
    clash = assess_chroma_dissonance(e_maj, eb_min)
    assert clash["acoustic_clash"] is True
    assert clash["peak_semitone_clash"] >= 0.085

    # Consonant relative lock (C maj vs A min) stays clean
    c_maj = np.array([0.25, 0.01, 0.09, 0.01, 0.18, 0.09, 0.01, 0.20, 0.01, 0.08, 0.01, 0.06])
    a_min = np.array([0.18, 0.01, 0.09, 0.01, 0.19, 0.07, 0.01, 0.12, 0.01, 0.24, 0.01, 0.06])
    lock = assess_chroma_dissonance(c_maj, a_min)
    assert lock["acoustic_clash"] is False
    assert lock["microtonal_detune_clash"] is False

    # Identical key varispeed-bent by +48 cents (exact quarter-tone detune!) MUST flag microtonal clash
    detuned = assess_chroma_dissonance(c_maj, c_maj, shift_cents_a=48.0, shift_cents_b=0.0)
    assert detuned["microtonal_detune_clash"] is True
    assert detuned["acoustic_clash"] is True
    assert abs(detuned["relative_detune_cents"] - 48.0) < 0.5

    # Tiny +5 cent drift stays non-clashing
    tight = assess_chroma_dissonance(c_maj, c_maj, shift_cents_a=5.0, shift_cents_b=0.0)
    assert tight["microtonal_detune_clash"] is False
    assert tight["acoustic_clash"] is False


def test_measure_upper_band_tonality_distinguishes_melodic_highs_from_hats(tmp_path: Path):
    melodic_wav = _synth_chord_wav(
        tmp_path / "melodic.wav",
        freqs_hz=[220.0, 330.0, 440.0],
        upper_tonal_hz=[3136.0, 4435.0, 5274.0],
        dur_sec=6.0,
    )
    hat_wav = _synth_chord_wav(
        tmp_path / "hats.wav",
        freqs_hz=[110.0],
        noisy_hats=True,
        dur_sec=6.0,
    )

    m_res = measure_upper_band_tonality(str(melodic_wav), start_sec=0.5, end_sec=5.5)
    h_res = measure_upper_band_tonality(str(hat_wav), start_sec=0.5, end_sec=5.5)

    assert m_res["melodic_upper_band"] is True
    assert m_res["upper_band_tonality"] >= 0.65
    assert h_res["melodic_upper_band"] is False
    assert h_res["upper_band_tonality"] < 0.45


def test_detect_vocal_cutoff_risk_flags_active_vocal_and_clears_post_cadence(tmp_path: Path):
    # Track where center lead vocal sings through t=12.0s (cut at 10.0s chops vocal mid-phrase!)
    active_wav = _synth_chord_wav(
        tmp_path / "active_vox.wav",
        freqs_hz=[164.81, 207.65, 246.94],
        center_vocal_end_sec=13.0,
        dur_sec=14.0,
    )
    risk = detect_vocal_cutoff_risk(str(active_wav), cut_sec=10.0, body_start_sec=0.0, body_end_sec=14.0)
    assert risk["vocal_cutoff_risk"] is True
    assert risk["reason"] == "active_center_vocal_across_cut"
    assert risk["center_dominance_db"] >= 5.5

    # Track where vocal ends cleanly at t=8.0s, leaving instrumental groove across cut_sec=10.5s
    clean_wav = _synth_chord_wav(
        tmp_path / "clean_exit.wav",
        freqs_hz=[164.81, 207.65, 246.94],
        center_vocal_end_sec=8.0,
        dur_sec=14.0,
    )
    safe = detect_vocal_cutoff_risk(str(clean_wav), cut_sec=10.5, body_start_sec=0.0, body_end_sec=14.0)
    assert safe["vocal_cutoff_risk"] is False
    assert safe["reason"] == "clear_or_post_cadence"


@pytest.mark.skipif(not _has_rubberband(), reason="ffmpeg librubberband unavailable")
def test_piecewise_pitch_locked_slot_span_holds_pitch_across_tempo_glide(tmp_path: Path):
    """A 440 Hz tone at 100 BPM gliding up to 108 BPM (+133c if varispeeded!) must stay locked at ~440 Hz."""
    sr = 48000
    dur_s = 14.0
    t = np.arange(int(dur_s * sr), dtype=np.float64) / float(sr)
    tone = 0.35 * np.sin(2.0 * math.pi * 440.0 * t)
    wav = tmp_path / "a440_100bpm.wav"
    sf.write(str(wav), np.column_stack([tone, tone]), sr, subtype="PCM_24")

    # Tempo curve: 0..8b @ 100 BPM -> glide 8..12b -> 12..16b plateau @ 108 BPM!
    tempo_curve = [[0.0, 100.0], [8.0, 100.0], [12.0, 108.0], [16.0, 108.0]]
    total_sec = 8.0 * 0.6 + 4.0 * (60.0 / 104.0) + 4.0 * (60.0 / 108.0)
    b_sub = _window_beat_vector(0.0, 16.0, round(total_sec * sr), 100.0, tempo_curve)
    clip_obj = {
        "collected_file": wav.name,
        "arr_start_beat": 0.0,
        "arr_end_beat": 16.0,
        "native_bpm": 100.0,
        "source_start_sec": 0.0,
        "loop_start_beat": 0.0,
        "loop_end_beat": 16.0,
        "loop_on": False,
        "gain_linear": 1.0,
        "warp_markers": [[0.0, 0.0], [dur_s, dur_s * (100.0 / 60.0)]],
    }

    pcm, stretched, backend, n_segs = _decode_pitch_locked_slot_span(
        tmp_path, clip_obj, b_sub, 100.0, sr
    )
    assert stretched is True
    assert backend == "librubberband_mixed_formant/v1"
    assert n_segs >= 1

    # Measure dominant frequency inside the 108 BPM overlap plateau (beats 12.5..15.5)
    m_ov = (b_sub >= 12.5) & (b_sub <= 15.5)
    seg = pcm[m_ov, 0]
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
    freqs = np.fft.rfftfreq(len(seg), 1.0 / sr)
    peak_hz = float(freqs[int(np.argmax(spec))])
    cents_err = abs(1200.0 * math.log2(peak_hz / 440.0))
    # Without piecewise pitch-lock, varispeed gives 475.2 Hz (+133 cents!). With pitch-lock, < 15 cents!
    assert cents_err < 15.0, f"Expected pitch-locked ~440 Hz in 108 BPM overlap, got {peak_hz:.2f} Hz ({cents_err:.1f}c)"


def test_melodic_cadence_handoff_and_subdivision_pivot_zero_harmonic_bleed():
    sr = 48000
    n = 48000  # 1s representing 16 beats
    b_sub = np.linspace(0.0, 16.0, n, dtype=np.float64)
    t = np.arange(n, dtype=np.float64) / float(sr)
    sig = np.column_stack([0.4 * np.sin(2.0 * math.pi * 1000.0 * t), 0.4 * np.sin(2.0 * math.pi * 1000.0 * t)])

    # Incoming melodic_cadence_handoff stays silent before swap beat (beat 8.0) across all bands
    in_shaped = _apply_4band_slot_envelopes(
        sig, b_sub, 0.0, 16.0, "melodic_cadence_handoff", 16.0, 8.0, None, 0.0, 0.0, 0.0, sr
    )
    pre_swap = in_shaped[b_sub < 7.0]
    post_swap = in_shaped[b_sub > 9.0]
    assert float(np.max(np.abs(pre_swap))) < 1e-4
    assert float(np.sqrt(np.mean(post_swap ** 2))) > 0.15

    # Outgoing subdivision_pivot with explicit mid carve clears harmonics before Track B enters Bars 3-4
    out_shaped = _apply_4band_slot_envelopes(
        sig,
        b_sub,
        0.0,
        16.0,
        None,
        0.0,
        0.0,
        "subdivision_pivot",
        16.0,
        8.0,
        0.0,
        sr,
        out_has_explicit_mid=True,
    )
    mid_bars = out_shaped[(b_sub >= 7.5) & (b_sub <= 9.5)]
    assert float(np.sqrt(np.mean(mid_bars ** 2))) < 0.02


def test_set_build_als_reports_varispeed_detune_upper_tonality_and_vocal_cutoff(tmp_path: Path):
    tpl = _minimal_template_als(tmp_path / "template.als")
    # Track A: E major @ 100 BPM with active center vocal + bright pitched highs
    wav_a = _synth_chord_wav(
        tmp_path / "track_a_emaj.wav",
        freqs_hz=[164.81, 207.65, 246.94, 329.63],
        upper_tonal_hz=[3296.3, 4153.0],
        center_vocal_end_sec=28.0,
        dur_sec=30.0,
        bpm=100.0,
    )
    # Track B: Eb minor @ 106 BPM (semitone clash + +100c tempo glide from 100 -> 106!)
    wav_b = _synth_chord_wav(
        tmp_path / "track_b_ebmin.wav",
        freqs_hz=[155.56, 185.00, 233.08, 311.13],
        upper_tonal_hz=[3111.3, 3700.0],
        dur_sec=30.0,
        bpm=106.0,
    )

    tempo_curve = [[0.0, 100.0], [16.0, 100.0], [24.0, 106.0], [48.0, 106.0]]
    slots_clash = [
        {
            "deck": "A",
            "label": "Melodic Opener",
            "source_path": str(wav_a),
            "native_bpm": 100.0,
            "source_start_sec": 0.0,
            "duration_beats": 32.0,
            "overlap_from_prev": 0.0,
            "transition_mode": "stark",
            "warp_markers": [[0.0, 0.0], [30.0, 50.0]],
        },
        {
            "deck": "B",
            "label": "Clashing Melodic Follow",
            "source_path": str(wav_b),
            "native_bpm": 106.0,
            "source_start_sec": 0.0,
            "duration_beats": 32.0,
            "overlap_from_prev": 8.0,
            "swap_beats": 4.0,
            "transition_mode": "subdivision_pivot",
            "warp_markers": [[0.0, 0.0], [30.0, 53.0]],
        },
    ]

    m1 = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "build_clash"),
        project_name="ClashCheck",
        slots=slots_clash,
        tempo_bpm=100.0,
        tempo_curve=tempo_curve,
        multi_warp=False,
        zero_phase_lock=False,
        allow_breakdown_collision=True,
        strict_energy_floor=False,
    )
    assert len(m1["harmonic_transitions"]) == 1
    ht = m1["harmonic_transitions"][0]
    assert ht["audible_clash"] is True
    assert ht["melodic_upper_band_a"] is True
    assert ht["melodic_high_band_clash_risk"] is True
    assert ht["recommended_transition_mode"] == "melodic_cadence_handoff"
    assert ht["microtonal_detune_warning"] is True
    assert ht["varispeed_pitch_shift_cents_a"] > 90.0
    assert len(m1["vocal_cutoff_warnings"]) == 1
    assert m1["vocal_cutoff_warnings"][0]["transition_id"] == "T01"

    # Now switch to melodic_cadence_handoff -> audible_clash resolves to False and audition plan runs cleanly
    slots_clean = [dict(slots_clash[0]), {**slots_clash[1], "transition_mode": "melodic_cadence_handoff"}]
    m2 = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "build_clean"),
        project_name="CleanCadence",
        slots=slots_clean,
        tempo_bpm=100.0,
        tempo_curve=tempo_curve,
        multi_warp=False,
        zero_phase_lock=False,
        allow_breakdown_collision=True,
        strict_energy_floor=False,
    )
    assert m2["harmonic_transitions"][0]["audible_clash"] is False
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "build_clean" / "build_manifest.json"),
        output_dir=str(tmp_path / "audition_clean"),
        render_full_set=True,
    )
    assert Path(plan["full_set_render_path"]).is_file()
