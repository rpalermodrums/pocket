# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic runtime-media unit tests for M4 DSP adapters & drum/feel/parity (IMP-16, 19, 27, 28, 29, 31, 35)."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from pocket_music import aural_build, aural_tempo_summary
from pocket_music.aural_drum_grid import (
    BAR1_PARITY_SCHEMA,
    GROOVE_FEEL_SCHEMA,
    KICK_STEP0_LOCK_SCHEMA,
    TEMPO_FOLD_CHECK_SCHEMA,
    analyze_groove_feel_and_brightness,
    aural_groove_feel,
    check_tempo_fold_sanity,
    compute_triplet_ratio,
    detect_tempo_fold_autocorr,
    reconcile_grid_hypotheses,
    score_bar1_beat1_parity,
    verify_kick_step0_lock,
)
from pocket_music.dsp_adapters import (
    PROFILE_CATMULL_ROM_CUBIC,
    PROFILE_LIBRUBBERBAND_MIXED_FORMANT,
    PROFILE_LIBSOXR_28BIT,
    PROFILE_PEDALBOARD_DSP,
    apply_effect_profile,
    build_preroll_warp_markers,
    discover_dsp_adapters,
    discover_external_tools,
    inspect_dsp_capabilities,
    list_dsp_profiles,
    quantized_pre_roll_beats,
    resample_audio,
    resample_pcm_profile,
    time_stretch_pcm_profile,
    warp_audio,
    warp_slice_with_quantized_preroll,
)
from pocket_music.errors import PocketError


def _synth_kick(sr: int, dur_s: float = 0.09, amp: float = 0.80) -> np.ndarray:
    n = max(1, round(sr * dur_s))
    t = np.arange(n, dtype=np.float64) / sr
    freq = 52.0 + 68.0 * np.exp(-t / 0.016)
    phase = 2.0 * math.pi * np.cumsum(freq) / sr
    env = np.exp(-t / 0.032) * np.minimum(1.0, t / 0.0015)
    return amp * env * np.sin(phase)


def _synth_snare(sr: int, dur_s: float = 0.06, amp: float = 0.55, seed: int = 17) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = max(1, round(sr * dur_s))
    t = np.arange(n, dtype=np.float64) / sr
    tone = np.sin(2.0 * math.pi * 1900.0 * t) + 0.55 * np.sin(2.0 * math.pi * 3200.0 * t)
    noise = rng.standard_normal(n) * 0.35
    env = np.exp(-t / 0.015) * np.minimum(1.0, t / 0.001)
    return amp * env * (0.65 * tone + noise)


def _synth_hat(sr: int, dur_s: float = 0.025, amp: float = 0.40, seed: int = 31) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = max(1, round(sr * dur_s))
    t = np.arange(n, dtype=np.float64) / sr
    carrier = (
        0.5 * np.sin(2.0 * math.pi * 3600.0 * t)
        + 0.4 * np.sin(2.0 * math.pi * 5400.0 * t)
        + 0.3 * np.sin(2.0 * math.pi * 7200.0 * t)
        + 0.3 * rng.standard_normal(n)
    )
    env = np.exp(-t / 0.006) * np.minimum(1.0, t / 0.0005)
    return amp * env * carrier


def _place(buf: np.ndarray, hit: np.ndarray, frame: int, gain: float = 1.0) -> None:
    if frame < 0 or frame >= len(buf):
        return
    end = min(len(buf), frame + len(hit))
    buf[frame:end] += gain * hit[: end - frame]


def _write_stereo_wav(path: Path, mono: np.ndarray, sr: int) -> Path:
    stereo = np.column_stack([mono, mono])
    sf.write(str(path), np.clip(stereo, -0.98, 0.98), sr, subtype="PCM_16")
    return path


# ---------------------------------------------------------------------------
# IMP-16 & IMP-19: dsp_adapters
# ---------------------------------------------------------------------------


def test_dsp_discovery_and_profile_catalog():
    caps = inspect_dsp_capabilities()
    adapters = discover_dsp_adapters()
    profiles = list_dsp_profiles()
    tools = discover_external_tools()

    assert caps["schema"] == "pocket.dsp-capabilities/v1"
    assert caps == adapters
    assert set(profiles.keys()) == {
        PROFILE_LIBSOXR_28BIT,
        PROFILE_LIBRUBBERBAND_MIXED_FORMANT,
        PROFILE_CATMULL_ROM_CUBIC,
        PROFILE_PEDALBOARD_DSP,
    }
    assert profiles[PROFILE_CATMULL_ROM_CUBIC]["available"] is True
    assert set(tools.keys()) == {"ffmpeg", "ffprobe", "rubberband"}


def test_catmull_rom_cubic_resample_1d_and_2d_without_binaries(monkeypatch):
    from pocket_music import dsp_adapters

    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(dsp_adapters, "discover_external_tools", lambda: {"ffmpeg": None, "ffprobe": None, "rubberband": None})

    sr_in = 44100
    t = np.arange(sr_in, dtype=np.float64) / sr_in
    mono = 0.4 * np.sin(2.0 * math.pi * 1000.0 * t)
    out_1d, sr_out_1d = resample_pcm_profile(mono, sr_in, 48000, profile=PROFILE_CATMULL_ROM_CUBIC)
    assert out_1d.ndim == 1
    assert sr_out_1d == 48000
    assert len(out_1d) == 48000

    stereo = np.column_stack([mono, -mono])
    out_2d, sr_out_2d = resample_pcm_profile(stereo, sr_in, 48000, profile=PROFILE_CATMULL_ROM_CUBIC)
    assert out_2d.shape == (48000, 2)
    assert sr_out_2d == 48000
    freqs = np.fft.rfftfreq(len(out_2d), 1.0 / 48000)
    peak_hz = float(freqs[int(np.argmax(np.abs(np.fft.rfft(out_2d[:, 0]))))])
    assert abs(peak_hz - 1000.0) <= 2.0


def test_resample_audio_and_warp_audio_file_roundtrip_and_no_overwrite(tmp_path):
    profiles = discover_dsp_adapters()["profiles"]
    if not (
        profiles[PROFILE_LIBSOXR_28BIT]["available"]
        and profiles[PROFILE_LIBRUBBERBAND_MIXED_FORMANT]["available"]
    ):
        pytest.skip("Optional ffmpeg (libsoxr/librubberband) binary unavailable in this environment")
    sr = 44100
    t = np.arange(sr * 3, dtype=np.float64) / sr
    tone = 0.35 * np.sin(2.0 * math.pi * 440.0 * t)
    src_wav = _write_stereo_wav(tmp_path / "src.wav", tone, sr)
    res_wav = tmp_path / "resampled_48k.wav"

    r_rec = resample_audio(str(src_wav), str(res_wav), target_sr=48000, profile=PROFILE_LIBSOXR_28BIT)
    assert r_rec["sample_rate_in"] == 44100
    assert r_rec["sample_rate_out"] == 48000
    assert abs(r_rec["frames_out"] - 48000 * 3) <= 256
    assert res_wav.is_file()

    # Never overwrite existing file or source file
    with pytest.raises(PocketError, match=r"(?i)(exist|fresh|overwrite)"):
        resample_audio(str(src_wav), str(res_wav), target_sr=48000)
    with pytest.raises(PocketError, match=r"(?i)(overwrite|input_path)"):
        resample_audio(str(src_wav), str(src_wav), target_sr=48000)

    warped_wav = tmp_path / "warped_132.wav"
    w_rec = warp_audio(
        str(src_wav),
        str(warped_wav),
        src_bpm=120.0,
        target_bpm=132.0,
        target_sr=48000,
        profile=PROFILE_LIBRUBBERBAND_MIXED_FORMANT,
    )
    assert w_rec["sample_rate"] == 48000
    assert abs(w_rec["tempo_ratio"] - 1.1) < 1e-6
    y_w, sr_w = sf.read(str(warped_wav), dtype="float64", always_2d=True)
    assert sr_w == 48000
    assert abs(len(y_w) - round(48000 * 3 / 1.1)) <= int(0.05 * 48000)
    # Verify 440 Hz pitch preserved despite 1.1x tempo stretch
    mono_w = np.mean(y_w, axis=1)
    freqs = np.fft.rfftfreq(len(mono_w), 1.0 / 48000)
    peak_hz = float(freqs[int(np.argmax(np.abs(np.fft.rfft(mono_w))))])
    assert abs(peak_hz - 440.0) <= 6.0


def test_pedalboard_effect_chain_and_validation(monkeypatch):
    sr = 48000
    t = np.arange(sr, dtype=np.float64) / sr
    pcm = np.column_stack([0.4 * np.sin(2.0 * math.pi * 60.0 * t) + 0.4 * np.sin(2.0 * math.pi * 1000.0 * t)] * 2)

    if discover_dsp_adapters()["profiles"][PROFILE_PEDALBOARD_DSP]["available"]:
        out = apply_effect_profile(
            pcm,
            sr,
            profile=PROFILE_PEDALBOARD_DSP,
            chain=[{"type": "highpass", "cutoff_hz": 250.0}, {"type": "gain", "gain_db": 0.0}],
        )
        assert out.shape == pcm.shape
        # 60 Hz should be heavily attenuated relative to 1000 Hz (1st-order 6 dB/oct HPF at 250 Hz -> ~12 dB down)
        spec_in = np.abs(np.fft.rfft(pcm[:, 0]))
        spec = np.abs(np.fft.rfft(out[:, 0]))
        freqs = np.fft.rfftfreq(len(out), 1.0 / sr)
        i60 = int(np.argmin(np.abs(freqs - 60.0)))
        i1000 = int(np.argmin(np.abs(freqs - 1000.0)))
        assert float(spec[i60]) < 0.35 * float(spec_in[i60])
        assert float(spec[i60]) < 0.35 * float(spec[i1000])

        with pytest.raises(PocketError, match=r"(?i)(unsupported|effect)"):
            apply_effect_profile(pcm, sr, chain=[{"type": "alien_reverb"}])

    monkeypatch.setitem(__import__("sys").modules, "pedalboard", None)
    with pytest.raises(PocketError, match=r"(?i)(pedalboard|unavailable|missing)"):
        apply_effect_profile(pcm, sr, profile=PROFILE_PEDALBOARD_DSP)


def test_dsp_validation_errors():
    pcm = np.zeros((2400, 2), dtype=np.float64)
    with pytest.raises(PocketError, match=r"(?i)(finite|nan)"):
        resample_pcm_profile(np.full((100, 2), np.inf), 44100, 48000, profile=PROFILE_CATMULL_ROM_CUBIC)
    with pytest.raises(PocketError, match=r"(?i)(sample rate|rate)"):
        resample_pcm_profile(pcm, 0, 48000, profile=PROFILE_CATMULL_ROM_CUBIC)
    with pytest.raises(PocketError, match=r"(?i)(ratio|range)"):
        time_stretch_pcm_profile(pcm, 48000, tempo_ratio=0.05)
    with pytest.raises(PocketError, match=r"(?i)(transients)"):
        time_stretch_pcm_profile(pcm, 48000, tempo_ratio=1.0, transients="invalid")
    with pytest.raises(PocketError, match=r"(?i)(profile|unsupported)"):
        time_stretch_pcm_profile(pcm, 48000, tempo_ratio=1.0, profile="bad_warp/v0")


# ---------------------------------------------------------------------------
# IMP-35: Beat-quantized pre-roll & explicit warp_markers preservation
# ---------------------------------------------------------------------------


def test_quantized_pre_roll_beats_exact_integer_bars():
    # At 127.5 BPM, 8 beats = 8 * 60 / 127.5 = 3.76470588s (NOT 4.0s!)
    p8 = quantized_pre_roll_beats(10.0, 127.5, preferred_pre_beats=8, beats_per_bar=4)
    assert p8["pre_beats"] == 8
    assert abs(p8["pre_roll_sec"] - (8.0 * 60.0 / 127.5)) < 1e-7
    assert abs(p8["read_start_sec"] - (10.0 - 8.0 * 60.0 / 127.5)) < 1e-7

    # Only enough room for 4 beats (1 bar), not 8 beats
    p4 = quantized_pre_roll_beats(2.5, 127.5, preferred_pre_beats=8, beats_per_bar=4)
    assert p4["pre_beats"] == 4
    assert abs(p4["pre_roll_sec"] - (4.0 * 60.0 / 127.5)) < 1e-7

    # Too close to 0.0 -> 0 pre_beats
    p0 = quantized_pre_roll_beats(0.5, 127.5, preferred_pre_beats=8, beats_per_bar=4)
    assert p0["pre_beats"] == 0
    assert p0["pre_roll_sec"] == 0.0

    wms = build_preroll_warp_markers(8, 132.0, 20.0, step_beats=4.0)
    assert wms[0] == [0.0, 0.0]
    assert [round(8.0 * 60.0 / 132.0, 8), 8.0] in wms
    assert all(wms[i][0] > wms[i - 1][0] and wms[i][1] > wms[i - 1][1] for i in range(1, len(wms)))


def test_warp_slice_with_quantized_preroll_preserves_beat1_parity(tmp_path):
    if not discover_dsp_adapters()["profiles"][PROFILE_LIBRUBBERBAND_MIXED_FORMANT]["available"]:
        pytest.skip("Optional ffmpeg (librubberband) binary unavailable in this environment")
    sr = 48000
    src_bpm = 127.5
    play_bpm = 132.0
    src_spb = 60.0 / src_bpm
    dur_s = 32.0
    n = round(sr * dur_s)
    buf = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(sr)
    # Place kicks on every beat from beat 0 onward
    b = 0
    while b * src_spb + 0.1 < dur_s:
        _place(buf, kick, round(b * src_spb * sr))
        b += 1

    src_wav = _write_stereo_wav(tmp_path / "src_127_5.wav", buf, sr)
    start_sec = 16.0 * src_spb  # Exact beat 16 (bar 5 beat 1)
    out_wav = tmp_path / "warped_slice.wav"

    res = warp_slice_with_quantized_preroll(
        str(src_wav),
        str(out_wav),
        start_sec=start_sec,
        duration_beats=16.0,
        src_bpm=src_bpm,
        play_bpm=play_bpm,
        preferred_pre_beats=8,
        tail_pad_beats=8.0,
    )
    assert res["schema"] == "pocket.dsp-preroll-warp/v1"
    assert res["pre_beats"] == 8
    assert res["loop_start_beat"] == 8.0
    assert res["resnap_allowed"] is False
    expected_new_start = 8.0 * 60.0 / play_bpm
    assert abs(res["new_start_sec"] - expected_new_start) < 1e-6

    # Warp markers contain exact [new_start_sec, 8.0] anchor
    wms = res["warp_markers"]
    at_8 = [m for m in wms if abs(m[1] - 8.0) < 1e-6]
    assert len(at_8) == 1
    assert abs(at_8[0][0] - expected_new_start) < 1e-6

    # Physical kick in warped output at new_start_sec lands within <= 8 ms!
    lock = verify_kick_step0_lock(str(out_wav), native_bpm=play_bpm, beat1_sec=res["new_start_sec"], window_sec=6.0)
    assert lock["step0_locked"] is True
    assert abs(lock["kick_offset_ms"]) <= 8.0


# ---------------------------------------------------------------------------
# IMP-27: 4-bar percussive autocorrelation tempo-fold check
# ---------------------------------------------------------------------------


def _synth_syncopated_breakbeat(sr: int, bpm: float, dur_s: float = 20.0) -> np.ndarray:
    """Syncopated 2-step/breakbeat: kick on beat 1 & 3.5, snare on beats 2 & 4."""
    n = round(sr * dur_s)
    buf = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr)
    hat = _synth_hat(sr, amp=0.25)
    spb = 60.0 / bpm
    bar = 0
    while (bar * 4 + 3.5) * spb + 0.1 < dur_s:
        b0 = bar * 4 * spb
        _place(buf, kick, round(b0 * sr))
        _place(buf, snare, round((b0 + 1.0 * spb) * sr))
        _place(buf, kick, round((b0 + 2.5 * spb) * sr))
        _place(buf, snare, round((b0 + 3.0 * spb) * sr))
        for s16 in range(16):
            if s16 % 4 != 0:
                _place(buf, hat, round((b0 + s16 * 0.25 * spb) * sr), gain=0.6)
        bar += 1
    return buf


def test_imp27_flags_3_4_and_5_8_folded_170bpm_breakbeat(tmp_path):
    sr = 24000
    mono_170 = _synth_syncopated_breakbeat(sr, bpm=170.0, dur_s=24.0)
    wav_170 = _write_stereo_wav(tmp_path / "brk_170.wav", mono_170, sr)

    # Falsely folded to 3/4 (127.5 BPM): 1.333x should decisively beat 1.00x
    fold_34 = detect_tempo_fold_autocorr(str(wav_170), candidate_bpm=127.5)
    assert fold_34["schema"] == TEMPO_FOLD_CHECK_SCHEMA
    assert fold_34["fold_flagged"] is True
    assert fold_34["fold_type"] == "3:4"
    assert abs(fold_34["recommended_ratio"] - (4.0 / 3.0)) < 1e-3
    assert abs(fold_34["suggested_bpm"] - 170.0) <= 0.5
    assert fold_34["delta"] > 0.12
    assert set(fold_34["ratio_scores"].keys()) == {"0.75x", "1.00x", "1.333x", "1.50x"}

    # Falsely folded to 5/8 (106.25 BPM): 1.60x should recover 170.0 BPM
    fold_58 = detect_tempo_fold_autocorr(str(wav_170), candidate_bpm=106.25)
    assert fold_58["fold_flagged"] is True
    assert fold_58["fold_type"] == "5:8"
    assert abs(fold_58["suggested_bpm"] - 170.0) <= 0.5

    # True 170.0 BPM must NOT be flagged
    ok_170 = detect_tempo_fold_autocorr(str(wav_170), candidate_bpm=170.0)
    assert ok_170["fold_flagged"] is False
    assert ok_170["recommended_ratio"] == 1.0


def test_imp27_does_not_flag_true_127_5bpm_4on4_and_surfaces_in_summary(tmp_path):
    sr = 24000
    dur_s = 20.0
    n = round(sr * dur_s)
    buf = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr)
    spb = 60.0 / 127.5
    b = 0
    while b * spb + 0.1 < dur_s:
        _place(buf, kick, round(b * spb * sr))
        if b % 2 == 1:
            _place(buf, snare, round(b * spb * sr))
        b += 1
    wav = _write_stereo_wav(tmp_path / "true_127_5.wav", buf, sr)

    res = check_tempo_fold_sanity(candidate_bpm=127.5, audio_path=str(wav))
    assert res["fold_flagged"] is False
    assert res["recommended_ratio"] == 1.0

    # Surfaces cleanly in aural_build + aural_tempo_summary
    aur = tmp_path / "true_127_5.aural"
    aural_build(path=str(wav), output_path=str(aur), profile="dj_prep")
    summary = aural_tempo_summary(path=str(aur))
    assert summary["tempo_fold_check"] is not None
    assert summary["tempo_fold_check"]["fold_flagged"] is False
    assert "tempo_fold_check" in summary["grid_hypotheses"][0]

    # Also test reconcile_grid_hypotheses event-based check directly
    k_evs = [{"frame": round(k * spb * sr), "strength_relative": 1.0} for k in range(36)]
    s_evs = [{"frame": round((2 * k + 1) * spb * sr), "strength_relative": 0.8} for k in range(18)]
    hyps = reconcile_grid_hypotheses(k_evs, s_evs, sr, n)
    assert hyps and "tempo_fold_check" in hyps[0]
    assert hyps[0]["tempo_fold_check"]["fold_flagged"] is False


# ---------------------------------------------------------------------------
# IMP-28 & IMP-29: triplet_ratio, four_on_floor_score, brightness_db
# ---------------------------------------------------------------------------


def _synth_subdivision_groove(
    sr: int,
    bpm: float,
    *,
    triplet: bool,
    four_on_floor: bool = True,
    bright: bool = True,
    origin_sec: float = 0.137,
    dur_s: float = 20.0,
) -> np.ndarray:
    n = round(sr * dur_s)
    buf = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(sr, amp=0.65 if bright else 0.95)
    hat = _synth_hat(sr, amp=0.55 if bright else 0.08)
    spb = 60.0 / bpm
    sub_offsets = (1.0 / 3.0, 2.0 / 3.0) if triplet else (0.25, 0.50, 0.75)

    b = 0
    while origin_sec + b * spb + 0.1 < dur_s:
        t_b = origin_sec + b * spb
        if four_on_floor or (b % 4 == 0):
            _place(buf, kick, round(t_b * sr))
        elif b % 4 == 2:
            # Syncopated off-beat kick at +0.5 beat on broken beat
            _place(buf, kick, round((t_b + 0.5 * spb) * sr))
        for off in sub_offsets:
            t_h = t_b + off * spb
            if t_h + 0.03 < dur_s:
                _place(buf, hat, round(t_h * sr))
        b += 1
    return buf


def test_imp28_straight_16th_vs_triplet_shuffle_separation(tmp_path):
    sr = 24000
    bpm = 126.0
    straight = _synth_subdivision_groove(sr, bpm, triplet=False, origin_sec=0.137)
    triplet = _synth_subdivision_groove(sr, bpm, triplet=True, origin_sec=0.219)

    w_str = _write_stereo_wav(tmp_path / "straight.wav", straight, sr)
    w_tri = _write_stereo_wav(tmp_path / "triplet.wav", triplet, sr)

    r_str = compute_triplet_ratio(str(w_str), native_bpm=bpm)
    r_tri = compute_triplet_ratio(str(w_tri), native_bpm=bpm)
    assert 0.0 <= r_str <= 0.36
    assert 0.56 <= r_tri <= 1.0

    # Also verify pure top-loop (zero < 160 Hz kick) separates straight vs triplet
    n = round(sr * 16.0)
    hat = _synth_hat(sr, amp=0.50)
    spb = 60.0 / bpm
    top_str = np.zeros(n, dtype=np.float64)
    top_tri = np.zeros(n, dtype=np.float64)
    b = 0
    while b * spb + 0.05 < 16.0:
        _place(top_str, hat, round((0.05 + b * spb) * sr), gain=1.0)
        for off in (0.25, 0.50, 0.75):
            _place(top_str, hat, round((0.05 + (b + off) * spb) * sr), gain=0.6)
        _place(top_tri, hat, round((0.05 + b * spb) * sr), gain=1.0)
        for off in (1.0 / 3.0, 2.0 / 3.0):
            _place(top_tri, hat, round((0.05 + (b + off) * spb) * sr), gain=0.6)
        b += 1
    assert compute_triplet_ratio(top_str, native_bpm=bpm, sample_rate=sr) <= 0.36
    assert compute_triplet_ratio(top_tri, native_bpm=bpm, sample_rate=sr) >= 0.56


def test_imp29_four_on_floor_brightness_and_feel_classification(tmp_path):
    sr = 24000
    bpm = 128.0
    bright_44 = _synth_subdivision_groove(sr, bpm, triplet=False, four_on_floor=True, bright=True)
    dark_broken = _synth_subdivision_groove(sr, bpm, triplet=False, four_on_floor=False, bright=False)
    tri_44 = _synth_subdivision_groove(sr, bpm, triplet=True, four_on_floor=True, bright=True)

    w_b44 = _write_stereo_wav(tmp_path / "bright44.wav", bright_44, sr)
    w_dbk = _write_stereo_wav(tmp_path / "darkbroken.wav", dark_broken, sr)

    res_b44 = analyze_groove_feel_and_brightness(str(w_b44), native_bpm=bpm)
    res_alias = aural_groove_feel(str(w_b44), native_bpm=bpm)
    assert res_b44 == res_alias
    assert res_b44["schema"] == GROOVE_FEEL_SCHEMA
    assert res_b44["evidence_status"] == "measurement"
    assert res_b44["automatic_edit_authorized"] is False
    assert res_b44["four_on_floor_score"] >= 0.50
    assert res_b44["triplet_ratio"] <= 0.36
    assert res_b44["subdivision_class"] == "straight_16th"
    assert res_b44["feel_class"] == "four_on_floor"

    res_dbk = analyze_groove_feel_and_brightness(str(w_dbk), native_bpm=bpm)
    assert res_dbk["four_on_floor_score"] <= 0.15
    assert res_dbk["brightness_db"] <= res_b44["brightness_db"] - 10.0
    assert res_dbk["feel_class"] == "broken_syncopated"

    res_tri = analyze_groove_feel_and_brightness(pcm=tri_44, sample_rate=sr, native_bpm=bpm)
    assert res_tri["triplet_ratio"] >= 0.56
    assert res_tri["subdivision_class"] == "triplet_shuffle"
    assert res_tri["feel_class"] == "triplet_shuffle"


# ---------------------------------------------------------------------------
# IMP-31: Bar-1 Beat-1 Quarter-Note Parity (mod 4) & Step-0 Kick Lock
# ---------------------------------------------------------------------------


def test_imp31_locks_q0_on_aligned_4on4_and_halftime():
    sr = 24000
    bpm = 128.0
    spb = 60.0 / bpm
    dur_s = 20.0
    n = round(sr * dur_s)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr)
    origin = 0.080

    # Standard 4/4: kick on beat 0 & 2 (heavier on 0), snare on 1 & 3
    buf_44 = np.zeros(n, dtype=np.float64)
    b = 0
    while origin + b * spb + 0.1 < dur_s:
        t_b = origin + b * spb
        if b % 4 == 0:
            _place(buf_44, kick, round(t_b * sr), gain=1.0)
        elif b % 4 == 2:
            _place(buf_44, kick, round(t_b * sr), gain=0.65)
        if b % 2 == 1:
            _place(buf_44, snare, round(t_b * sr), gain=0.9)
        b += 1

    p_44 = score_bar1_beat1_parity(buf_44, native_bpm=bpm, origin_seconds=origin, sample_rate=sr)
    assert p_44["schema"] == BAR1_PARITY_SCHEMA
    assert p_44["winning_q"] == 0
    assert p_44["aligned_to_q0"] is True
    assert p_44["step0_locked"] is True
    assert p_44["kick_step0_lock"]["schema"] == KICK_STEP0_LOCK_SCHEMA
    assert p_44["kick_step0_lock"]["locked_step"] == 0

    # Half-time groove: kick ONLY on beat 0, snare ONLY on beat 2
    buf_ht = np.zeros(n, dtype=np.float64)
    b = 0
    while origin + b * spb + 0.1 < dur_s:
        t_b = origin + b * spb
        if b % 4 == 0:
            _place(buf_ht, kick, round(t_b * sr), gain=1.0)
        elif b % 4 == 2:
            _place(buf_ht, snare, round(t_b * sr), gain=0.95)
        b += 1
    p_ht = score_bar1_beat1_parity(buf_ht, native_bpm=bpm, origin_seconds=origin, sample_rate=sr)
    assert p_ht["winning_q"] == 0
    assert p_ht["aligned_to_q0"] is True
    assert p_ht["step0_locked"] is True


def test_imp31_detects_q3_misaligned_rotation():
    sr = 24000
    bpm = 128.0
    spb = 60.0 / bpm
    dur_s = 20.0
    n = round(sr * dur_s)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr)
    origin = 0.100

    # True Bar-1 Beat-1 sits on q = 3 (beat 3 mod 4), with backbeat snares on beats 0 & 2!
    buf = np.zeros(n, dtype=np.float64)
    b = 0
    while origin + b * spb + 0.1 < dur_s:
        t_b = origin + b * spb
        slot = b % 4
        if slot == 3:
            _place(buf, kick, round(t_b * sr), gain=1.0)
        elif slot in (0, 2):
            _place(buf, snare, round(t_b * sr), gain=0.95)
        b += 1

    res = score_bar1_beat1_parity(buf, native_bpm=bpm, origin_seconds=origin, sample_rate=sr)
    assert res["winning_q"] == 3
    assert res["aligned_to_q0"] is False
    expected_locked = (origin + 3.0 * spb) % (4.0 * spb)
    assert abs(res["locked_bar1_beat1_sec"] - expected_locked) <= 0.005
    assert res["step0_locked"] is True


def test_imp31_detects_offbeat_16th_kick_step1_and_minus_110ms():
    sr = 24000
    bpm = 128.0
    spb = 60.0 / bpm  # 0.46875s -> 16th = 117.19 ms
    dur_s = 12.0
    n = round(sr * dur_s)
    kick = _synth_kick(sr)
    beat1 = 0.250

    # Case A: kick lands on step 1 (+1/16 = +117 ms after beat1)
    buf_s1 = np.zeros(n, dtype=np.float64)
    b = 0
    while beat1 + (b + 0.25) * spb + 0.1 < dur_s:
        _place(buf_s1, kick, round((beat1 + (b + 0.25) * spb) * sr))
        b += 1
    lock_s1 = verify_kick_step0_lock(buf_s1, native_bpm=bpm, beat1_sec=beat1, sample_rate=sr)
    assert lock_s1["step0_locked"] is False
    assert lock_s1["locked_step"] == 1
    assert lock_s1["diagnostic"] == "offbeat_16th_lock"
    assert 95.0 <= lock_s1["kick_offset_ms"] <= 135.0

    # Case B: kick lands -110 ms early before beat1 (offbeat 16th transient at step 3)
    buf_neg = np.zeros(n, dtype=np.float64)
    b = 0
    while beat1 + b * spb + 0.1 < dur_s:
        _place(buf_neg, kick, round((beat1 + b * spb - 0.110) * sr))
        b += 1
    lock_neg = verify_kick_step0_lock(buf_neg, native_bpm=bpm, beat1_sec=beat1, sample_rate=sr)
    assert lock_neg["step0_locked"] is False
    assert lock_neg["locked_step"] == 3
    assert lock_neg["diagnostic"] == "offbeat_16th_lock"
    assert -125.0 <= lock_neg["kick_offset_ms"] <= -95.0
