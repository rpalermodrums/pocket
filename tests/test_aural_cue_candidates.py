# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic runtime-media unit tests for IMP-04 aural_cue_candidates."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from scipy.signal import butter, sosfiltfilt

from pocket_music import aural_build
from pocket_music.aural_drum_grid import CUE_CANDIDATES_SCHEMA, aural_cue_candidates
from pocket_music.errors import PocketError

SR = 16000


def _synth_kick(rate: int, amp: float = 0.65) -> np.ndarray:
    n = max(1, round(rate * 0.08))
    t = np.arange(n, dtype=np.float64) / rate
    freq = 55.0 + 55.0 * np.exp(-t / 0.016)
    phase = 2.0 * math.pi * np.cumsum(freq) / rate
    env = np.exp(-t / 0.028) * np.minimum(1.0, t / 0.0015)
    return amp * env * np.sin(phase)


def _synth_snare(rate: int, amp: float = 0.40, seed: int = 19) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = max(1, round(rate * 0.055))
    t = np.arange(n, dtype=np.float64) / rate
    noise = 0.7 + 0.3 * rng.uniform(-1.0, 1.0, size=n)
    return amp * np.sin(2.0 * math.pi * 1850.0 * t) * np.exp(-t / 0.016) * noise


def _place(buf: np.ndarray, hit: np.ndarray, frame: int, gain: float = 1.0) -> None:
    if frame < 0 or frame >= len(buf):
        return
    end = min(len(buf), frame + len(hit))
    buf[frame:end] += gain * hit[: end - frame]


def _write_groove(
    path: Path,
    *,
    bpm: float = 160.0,
    dur_s: float = 120.0,
    sr: int = SR,
    leading_silence_sec: float = 0.0,
    quiet_intro_sec: float = 0.0,
    outro_fade_sec: float = 0.0,
    bass_dropout_span: tuple[float, float] | None = None,
    sub_bass_hz: float | None = None,
    chord_freqs: tuple[float, float, float] | None = None,
    evolving: bool = False,
) -> Path:
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    sig = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr)
    period = 60.0 / bpm
    beat = 0
    while beat * period + 0.08 < dur_s:
        p = round(beat * period * sr)
        _place(sig, kick, p)
        if beat % 2 == 1:
            _place(sig, snare, p)
        beat += 1

    if sub_bass_hz is not None:
        sig += 0.20 * np.sin(2.0 * math.pi * sub_bass_hz * t)

    if chord_freqs is not None:
        pad = sum((0.36 / len(chord_freqs)) * np.sin(2.0 * math.pi * f * t) for f in chord_freqs)
        if evolving:
            pad = pad * (0.35 + 0.65 * np.square(np.sin(0.11 * t)))
        sig += pad

    if bass_dropout_span is not None:
        s0 = max(0, round(bass_dropout_span[0] * sr))
        s1 = min(n, round(bass_dropout_span[1] * sr))
        if s1 > s0:
            sos_hp = butter(4, 240.0, btype="highpass", fs=sr, output="sos")
            sig[s0:s1] = sosfiltfilt(sos_hp, sig[s0:s1])

    if quiet_intro_sec > 0.0:
        q_cut = min(n, round(quiet_intro_sec * sr))
        sig[:q_cut] = 0.03 * np.sin(2.0 * math.pi * 220.0 * t[:q_cut])

    if leading_silence_sec > 0.0:
        l_cut = min(n, round(leading_silence_sec * sr))
        sig[:l_cut] = 0.0

    if outro_fade_sec > 0.0:
        f_cut = max(0, round((dur_s - outro_fade_sec) * sr))
        sig[f_cut:] *= 0.015

    sf.write(str(path), np.column_stack([sig, sig]), sr, subtype="PCM_16")
    return path


def test_evolving_story_window_preferred_over_static_intro(tmp_path):
    """240s 160 BPM track prefers evolving [75..215s] body over static [0..75s] intro and trims fade."""
    dur_s = 240.0
    n = round(dur_s * SR)
    t = np.arange(n, dtype=np.float64) / SR
    sig = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(SR)
    snare = _synth_snare(SR)
    period = 60.0 / 160.0
    beat = 0
    while beat * period + 0.08 < dur_s:
        p = round(beat * period * SR)
        _place(sig, kick, p)
        if beat % 2 == 1:
            _place(sig, snare, p)
        beat += 1
    s0, s1 = int(75.0 * SR), int(215.0 * SR)
    sig[:s0] += 0.08 * np.sin(2.0 * math.pi * 220.0 * t[:s0])
    tm = t[s0:s1] - 75.0
    sig[s0:s1] += (
        0.25
        * np.sin(2.0 * math.pi * (440.0 + 320.0 * np.sin(0.09 * tm)) * tm)
        * (0.3 + 0.7 * np.square(np.sin(0.06 * tm)))
    )
    sig[s1:] *= 0.015

    wav = tmp_path / "story_240.wav"
    aural = tmp_path / "story_240.aural"
    sf.write(str(wav), np.column_stack([sig, sig]), SR, subtype="PCM_16")
    aural_build(path=str(wav), output_path=str(aural), profile="dj_prep")

    for target in (str(aural), str(wav)):
        res = aural_cue_candidates(path=target, duration_beats=384)
        assert res["schema"] == CUE_CANDIDATES_SCHEMA
        assert res["automatic_edit_authorized"] is False
        top = res["candidates"][0]
        assert 352 <= top["duration_beats"] <= 672
        assert top["duration_beats"] % 16 == 0
        assert top["start_sec"] >= 50.0
        assert top["end_sec"] <= 216.0
        assert top["spectral_mid_std_db"] > 1.0


def test_long_dancefloor_sustaining_window_trims_edges_on_5_5_min_groove(tmp_path):
    """5.5+ min evolving groove yields >= 4 min window via duration_beats=None and large explicit beats."""
    dur_s = 340.0
    n = round(dur_s * SR)
    t = np.arange(n, dtype=np.float64) / SR
    sig = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(SR)
    snare = _synth_snare(SR)
    bpm = 128.0
    period = 60.0 / bpm
    beat = 0
    while beat * period + 0.08 < dur_s:
        p = round(beat * period * SR)
        _place(sig, kick, p)
        if beat % 2 == 1:
            _place(sig, snare, p)
        beat += 1

    # Quiet dead intro [0..26s], rich evolving dancefloor body [26..312s], quiet fade outro [312..340s].
    s_in = int(26.0 * SR)
    s_out = int(312.0 * SR)
    tb = t[s_in:s_out] - 26.0
    sig[s_in:s_out] += (
        0.24
        * np.sin(2.0 * math.pi * (420.0 + 280.0 * np.sin(0.07 * tb)) * tb)
        * (0.35 + 0.65 * np.square(np.sin(0.05 * tb)))
    )
    sig[:s_in] = 0.015 * np.sin(2.0 * math.pi * 220.0 * t[:s_in])
    sig[s_out:] *= 0.015

    wav = tmp_path / "long_dancefloor_340.wav"
    aural = tmp_path / "long_dancefloor_340.aural"
    sf.write(str(wav), np.column_stack([sig, sig]), SR, subtype="PCM_16")
    aural_build(path=str(wav), output_path=str(aural), profile="dj_prep")

    # Auto dancefloor-sustaining mode (duration_beats=None)
    auto_res = aural_cue_candidates(path=str(aural), duration_beats=None)
    top_auto = auto_res["candidates"][0]
    assert auto_res["requested_duration_beats"] is None
    assert top_auto["duration_sec"] >= 240.0
    assert top_auto["duration_beats"] % 16 == 0
    assert top_auto["start_sec"] >= 24.0
    assert top_auto["end_sec"] <= 314.0
    assert auto_res["trimmed_outro_sec"] >= 20.0

    # Explicit large duration_beats (640 beats at 128 BPM = 300s) is never artificially capped at 672 or 110s.
    explicit_res = aural_cue_candidates(path=str(wav), duration_beats=608)
    top_exp = explicit_res["candidates"][0]
    assert top_exp["duration_beats"] == 608
    assert top_exp["duration_sec"] >= 240.0
    assert top_exp["start_sec"] >= 24.0
    assert top_exp["end_sec"] <= 314.0


def test_outro_fade_trimmed_below_minus26_dbfs(tmp_path):
    """25s quiet outro tail (< -26 dBFS) is trimmed cleanly before candidate placement."""
    wav = _write_groove(tmp_path / "fade_tail.wav", bpm=160.0, dur_s=165.0, outro_fade_sec=25.0)
    res = aural_cue_candidates(path=str(wav), duration_beats=352)
    assert res["trimmed_outro_sec"] >= 15.0
    assert res["candidates"][0]["end_sec"] <= res["valid_end_sec"] + 1e-4


def test_beat1_energy_gates_skip_silent_and_quiet_intros(tmp_path):
    """Beat-1 gates (-25.0 / -23.5 dBFS) skip 12s silent and -30 dBFS quiet intros."""
    w_sil = _write_groove(tmp_path / "sil_intro.wav", bpm=160.0, dur_s=155.0, leading_silence_sec=12.0)
    r_sil = aural_cue_candidates(path=str(w_sil), duration_beats=352)
    top_sil = r_sil["candidates"][0]
    assert top_sil["start_sec"] >= 12.0
    assert top_sil["entry_rms_05s_dbfs"] >= -25.0
    assert top_sil["entry_rms_20s_dbfs"] >= -23.5

    w_quiet = _write_groove(tmp_path / "quiet_intro.wav", bpm=160.0, dur_s=155.0, quiet_intro_sec=12.0)
    r_quiet = aural_cue_candidates(path=str(w_quiet), duration_beats=352)
    top_quiet = r_quiet["candidates"][0]
    assert top_quiet["start_sec"] >= 12.0
    assert top_quiet["entry_rms_05s_dbfs"] >= -25.0
    assert top_quiet["entry_rms_20s_dbfs"] >= -23.5


def test_low_end_dropout_avoided_aural_and_audio(tmp_path):
    """Tracks with [8.0, 26.0] HPF bass dropout detect >= 1 dropout and avoid it on .aural, .wav, and paired musical .aural."""
    wav = _write_groove(
        tmp_path / "dropout.wav",
        bpm=160.0,
        dur_s=175.0,
        bass_dropout_span=(8.0, 26.0),
        sub_bass_hz=65.41,
        chord_freqs=(261.63, 329.63, 392.00),
        evolving=True,
    )
    aural = tmp_path / "dropout.aural"
    aural_build(path=str(wav), output_path=str(aural), profile="dj_prep")

    for target in (str(aural), str(wav)):
        res = aural_cue_candidates(path=target, duration_beats=352)
        assert len(res["low_end_dropouts"]) >= 1
        top = res["candidates"][0]
        assert top["start_sec"] >= 24.0
        assert top["dropout_free"] is True

    # Paired aural_and_audio with profile="musical" (no x.pocket.low_end_dropouts coverage) falls back to PCM.
    aural_mus = tmp_path / "dropout_musical.aural"
    aural_build(path=str(wav), output_path=str(aural_mus), profile="musical")
    paired = aural_cue_candidates(
        aural_path=str(aural_mus), audio_path=str(wav), duration_beats=352
    )
    assert paired["input_mode"] == "aural_and_audio"
    assert len(paired["low_end_dropouts"]) >= 1
    assert paired["candidates"][0]["start_sec"] >= 24.0
    assert paired["candidates"][0]["dropout_free"] is True


def test_loud_static_drone_intro_not_straddled_across_modes_and_durations(tmp_path):
    """Loud static [0..60s] drone (~-12 dBFS) before evolving [60..220s] body (~-19 dBFS) is not straddled."""
    dur_s = 230.0
    n = round(dur_s * SR)
    t = np.arange(n, dtype=np.float64) / SR
    sig = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(SR)
    snare = _synth_snare(SR)
    period = 60.0 / 160.0
    beat = 0
    while beat * period + 0.08 < dur_s:
        p = round(beat * period * SR)
        _place(sig, kick, p)
        if beat % 2 == 1:
            _place(sig, snare, p)
        beat += 1

    s0, s1 = int(60.0 * SR), int(220.0 * SR)
    sig[:s0] += 0.30 * np.sin(2.0 * math.pi * 330.0 * t[:s0]) + 0.12 * np.sin(2.0 * math.pi * 660.0 * t[:s0])
    tb = t[s0:s1] - 60.0
    sig[s0:s1] += (
        0.18
        * np.sin(2.0 * math.pi * (440.0 + 300.0 * np.sin(0.08 * tb)) * tb)
        * (0.30 + 0.70 * np.square(np.sin(0.06 * tb)))
    )
    sig[s1:] *= 0.015

    wav = tmp_path / "loud_drone_230.wav"
    aural = tmp_path / "loud_drone_230.aural"
    sf.write(str(wav), np.column_stack([sig, sig]), SR, subtype="PCM_16")
    aural_build(path=str(wav), output_path=str(aural), profile="dj_prep")

    for target in (str(aural), str(wav)):
        for dur_beats in (256, 352, None):
            res = aural_cue_candidates(path=target, duration_beats=dur_beats)
            top = res["candidates"][0]
            assert top["start_sec"] >= 58.0, f"{target} dur_beats={dur_beats}: {top}"
            assert top["end_sec"] <= 221.0, f"{target} dur_beats={dur_beats}: {top}"


def test_harmonic_context_prev_out_and_next_in_key(tmp_path):
    """Consonant prev_out_key / next_in_key outscores semitone clashes and populates relation metadata."""
    wav = _write_groove(
        tmp_path / "emin_triad.wav",
        bpm=160.0,
        dur_s=160.0,
        chord_freqs=(329.63, 392.00, 493.88),
    )
    aural = tmp_path / "emin_triad.aural"
    aural_build(path=str(wav), output_path=str(aural), profile="dj_prep")

    consonant = aural_cue_candidates(
        path=str(aural), duration_beats=352, prev_out_key="B min", next_in_key="G maj"
    )
    clashing = aural_cue_candidates(
        path=str(aural), duration_beats=352, prev_out_key="F min", next_in_key="Eb min"
    )
    top_cons = consonant["candidates"][0]
    top_clash = clashing["candidates"][0]
    assert top_cons["window_in_key"] == "E min"
    assert top_cons["score"] > top_clash["score"]
    assert top_cons["prev_harmonic_relation"]["relation"] == "dominant_subdominant"
    assert top_cons["next_harmonic_relation"]["relation"] == "lock"
    assert top_clash["prev_harmonic_relation"]["relation"] == "semitone_clash"
    assert top_clash["next_harmonic_relation"]["relation"] == "semitone_clash"


def test_input_modes_read_only_and_json_serializable(tmp_path):
    """path, aural_path, audio_path, and paired modes stay read-only and strictly JSON-serializable."""
    wav = _write_groove(tmp_path / "ro.wav", bpm=124.0, dur_s=90.0)
    aural = tmp_path / "ro.aural"
    aural_build(path=str(wav), output_path=str(aural), profile="dj_prep")

    wav_sha = hashlib.sha256(wav.read_bytes()).hexdigest()
    aural_sha = hashlib.sha256(aural.read_bytes()).hexdigest()
    wav_mtime = wav.stat().st_mtime_ns
    aural_mtime = aural.stat().st_mtime_ns

    modes = [
        ("aural", {"path": str(aural)}),
        ("aural", {"aural_path": str(aural)}),
        ("audio", {"audio_path": str(wav)}),
        ("aural_and_audio", {"aural_path": str(aural), "audio_path": str(wav)}),
    ]
    for expected_mode, kwargs in modes:
        res = aural_cue_candidates(duration_beats=128, **kwargs)
        assert res["input_mode"] == expected_mode
        assert res["automatic_edit_authorized"] is False
        assert res["evidence_status"] == "hypothesis"
        assert len(res["candidates"]) >= 1
        dumped = json.dumps(res, allow_nan=False)
        assert len(dumped) > 0

    assert hashlib.sha256(wav.read_bytes()).hexdigest() == wav_sha
    assert hashlib.sha256(aural.read_bytes()).hexdigest() == aural_sha
    assert wav.stat().st_mtime_ns == wav_mtime
    assert aural.stat().st_mtime_ns == aural_mtime


def test_error_conditions_and_short_tracks(tmp_path):
    """Missing files, identity mismatches, invalid scalars, ultra-short/silent tracks raise PocketError."""
    with pytest.raises(PocketError, match=r"(?i)(exist|missing|not found|path|no such|file)"):
        aural_cue_candidates(path=str(tmp_path / "nope.wav"))

    w1 = _write_groove(tmp_path / "w1.wav", bpm=124.0, dur_s=40.0)
    w2 = _write_groove(tmp_path / "w2.wav", bpm=128.0, dur_s=40.0)
    a1 = tmp_path / "a1.aural"
    aural_build(path=str(w1), output_path=str(a1), profile="dj_prep")

    with pytest.raises(PocketError, match="bytes do not match"):
        aural_cue_candidates(aural_path=str(a1), audio_path=str(w2))

    with pytest.raises(PocketError):
        aural_cue_candidates(path=str(w1), duration_beats=8)
    with pytest.raises(PocketError):
        aural_cue_candidates(path=str(w1), native_bpm=500.0)
    with pytest.raises(PocketError):
        aural_cue_candidates(path=str(w1), prev_out_key="H maj")

    # 40s track at 124 BPM requesting 352 beats bounds gracefully to <= dur_s.
    short_ok = aural_cue_candidates(path=str(w1), duration_beats=352)
    assert short_ok["candidates"][0]["end_sec"] <= 40.0
    assert short_ok["aligned_duration_beats"] % 16 == 0

    # Ultra-short (< 16 beats) raises PocketError.
    tiny = _write_groove(tmp_path / "tiny.wav", bpm=120.0, dur_s=6.0)
    with pytest.raises(PocketError, match="too short"):
        aural_cue_candidates(path=str(tiny), native_bpm=120.0)

    # Silent track raises PocketError.
    silent = tmp_path / "silent.wav"
    sf.write(str(silent), np.zeros((SR * 40, 2), dtype=np.float64), SR, subtype="PCM_16")
    with pytest.raises(PocketError):
        aural_cue_candidates(path=str(silent), native_bpm=120.0)

    # profile="signal" .aural without native_bpm raises PocketError.
    a_sig = tmp_path / "sig.aural"
    aural_build(path=str(w1), output_path=str(a_sig), profile="signal")
    with pytest.raises(PocketError, match="rhythm.grid or rhythm.tempo"):
        aural_cue_candidates(path=str(a_sig))

    # Corrupt/non-audio file raises PocketError cleanly (never raw LibsndfileError).
    corrupt = tmp_path / "corrupt.wav"
    corrupt.write_bytes(b"not a valid audio file payload")
    with pytest.raises(PocketError, match="Cannot decode audio"):
        aural_cue_candidates(path=str(corrupt))


def _write_drone_vs_evolving(
    tmp_path: Path,
    stem: str,
    *,
    bpm: float,
    dur_s: float,
    intro_end_s: float,
    outro_s: float = 10.0,
    drone_freqs: tuple[float, float] = (330.0, 880.0),
    equal_rms: bool = False,
) -> tuple[Path, Path]:
    n = round(dur_s * SR)
    t = np.arange(n, dtype=np.float64) / SR
    sig = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(SR)
    snare = _synth_snare(SR)
    period = 60.0 / bpm
    beat = 0
    while beat * period + 0.08 < dur_s:
        p = round(beat * period * SR)
        _place(sig, kick, p)
        if beat % 2 == 1:
            _place(sig, snare, p)
        beat += 1

    s0 = int(intro_end_s * SR)
    s1 = int((dur_s - outro_s) * SR)
    tb = t[s0:s1] - intro_end_s
    sig[s0:s1] += (
        0.18
        * np.sin(2.0 * math.pi * (440.0 + 300.0 * np.sin(0.08 * tb)) * tb)
        * (0.30 + 0.70 * np.square(np.sin(0.06 * tb)))
    )

    raw_drone = (
        0.30 * np.sin(2.0 * math.pi * drone_freqs[0] * t[:s0])
        + 0.14 * np.sin(2.0 * math.pi * drone_freqs[1] * t[:s0])
    )
    if equal_rms:
        body_rms = float(np.sqrt(np.mean(sig[s0:s1] ** 2)))
        scale = 1.0
        for _ in range(16):
            cur = float(np.sqrt(np.mean((sig[:s0] + scale * raw_drone) ** 2)))
            if cur > 0.0:
                scale *= body_rms / cur
        sig[:s0] += scale * raw_drone
    else:
        sig[:s0] += raw_drone

    sig[s1:] *= 0.015
    wav = tmp_path / f"{stem}.wav"
    aural = tmp_path / f"{stem}.aural"
    sf.write(str(wav), np.column_stack([sig, sig]), SR, subtype="PCM_16")
    aural_build(path=str(wav), output_path=str(aural), profile="dj_prep")
    return wav, aural


def test_loud_and_equal_rms_static_drone_intros_not_straddled_128_and_142_bpm(tmp_path):
    """128 BPM (230s & 250s loud/equal-RMS) and 142 BPM (250s) static drones are never straddled."""
    wav_128_230, aural_128_230 = _write_drone_vs_evolving(
        tmp_path, "d128_230", bpm=128.0, dur_s=230.0, intro_end_s=60.0
    )
    for target in (str(aural_128_230), str(wav_128_230)):
        for dur_beats in (256, None):
            top = aural_cue_candidates(path=target, duration_beats=dur_beats)["candidates"][0]
            assert top["start_sec"] >= 58.0, f"{target} db={dur_beats}: {top}"
            assert top["end_sec"] <= 221.0, f"{target} db={dur_beats}: {top}"

    for stem, equal_rms in (("d128_250_loud", False), ("d128_250_eq", True)):
        wav_128_250, aural_128_250 = _write_drone_vs_evolving(
            tmp_path, stem, bpm=128.0, dur_s=250.0, intro_end_s=60.0, equal_rms=equal_rms
        )
        for target in (str(aural_128_250), str(wav_128_250)):
            for dur_beats in (256, 352, None):
                top = aural_cue_candidates(path=target, duration_beats=dur_beats)["candidates"][0]
                assert top["start_sec"] >= 58.0, f"{target} db={dur_beats}: {top}"

    wav_142, aural_142 = _write_drone_vs_evolving(
        tmp_path,
        "d142_250",
        bpm=142.0,
        dur_s=250.0,
        intro_end_s=50.0,
        drone_freqs=(310.0, 620.0),
    )
    for target in (str(aural_142), str(wav_142)):
        for dur_beats in (256, 352, None):
            top = aural_cue_candidates(path=target, duration_beats=dur_beats)["candidates"][0]
            assert top["start_sec"] >= 49.0, f"{target} db={dur_beats}: {top}"


def test_gentle_rise_then_phrase_breath_opening_preserved(tmp_path):
    """240s @ 128 BPM body whose opening rises +2.5 dB then breathes -2.5 dB is not over-trimmed."""
    dur_s = 240.0
    n = round(dur_s * SR)
    t = np.arange(n, dtype=np.float64) / SR
    sig = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(SR)
    snare = _synth_snare(SR)
    period = 60.0 / 128.0
    beat = 0
    while beat * period + 0.08 < dur_s:
        p = round(beat * period * SR)
        _place(sig, kick, p)
        if beat % 2 == 1:
            _place(sig, snare, p)
        beat += 1

    s0, s1 = int(12.0 * SR), int(225.0 * SR)
    tb = t[s0:s1] - 12.0
    env_b = np.ones_like(tb)
    m_rise = tb < 4.0
    m_breath = (tb >= 4.0) & (tb < 8.0)
    env_b[m_rise] = 10.0 ** ((2.5 * (tb[m_rise] / 4.0)) / 20.0)
    env_b[m_breath] = 10.0 ** ((2.5 - 2.5 * ((tb[m_breath] - 4.0) / 4.0)) / 20.0)
    sig[:s0] = 0.02 * np.sin(2.0 * math.pi * 220.0 * t[:s0])
    sig[s0:s1] += (
        0.18
        * np.sin(2.0 * math.pi * (440.0 + 280.0 * np.sin(0.08 * tb)) * tb)
        * (0.45 + 0.55 * np.square(np.sin(0.05 * tb)))
        * env_b
    )
    sig[s1:] *= 0.015

    wav = tmp_path / "breath_240.wav"
    aural = tmp_path / "breath_240.aural"
    sf.write(str(wav), np.column_stack([sig, sig]), SR, subtype="PCM_16")
    aural_build(path=str(wav), output_path=str(aural), profile="dj_prep")

    for target in (str(aural), str(wav)):
        res_auto = aural_cue_candidates(path=target, duration_beats=None)
        top_auto = res_auto["candidates"][0]
        assert top_auto["start_sec"] >= 12.0
        assert top_auto["start_sec"] <= 36.0
        assert top_auto["duration_sec"] >= 180.0

        res_exp = aural_cue_candidates(path=target, duration_beats=352)
        top_exp = res_exp["candidates"][0]
        assert top_exp["start_sec"] >= 12.0
        assert top_exp["duration_beats"] == 352


def test_multi_dropout_and_quiet_track_fallback(tmp_path):
    """Multi-dropout track detects both holes and avoids them; -25.2/-27.5 dBFS tracks fall back gracefully."""
    dur_s = 200.0
    n = round(dur_s * SR)
    t = np.arange(n, dtype=np.float64) / SR
    sig = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(SR)
    snare = _synth_snare(SR)
    period = 60.0 / 140.0
    beat = 0
    while beat * period + 0.08 < dur_s:
        p = round(beat * period * SR)
        _place(sig, kick, p)
        if beat % 2 == 1:
            _place(sig, snare, p)
        beat += 1
    sig += 0.20 * np.sin(2.0 * math.pi * 65.41 * t)
    sig += 0.12 * np.sin(2.0 * math.pi * (392.0 + 180.0 * np.sin(0.07 * t)) * t)
    sos_hp = butter(4, 240.0, btype="highpass", fs=SR, output="sos")
    for d0, d1 in ((8.0, 26.0), (120.0, 138.0)):
        a0, a1 = round(d0 * SR), round(d1 * SR)
        sig[a0:a1] = sosfiltfilt(sos_hp, sig[a0:a1])

    wav_md = tmp_path / "multi_drop.wav"
    aural_md = tmp_path / "multi_drop.aural"
    sf.write(str(wav_md), np.column_stack([sig, sig]), SR, subtype="PCM_16")
    aural_build(path=str(wav_md), output_path=str(aural_md), profile="dj_prep")

    for target in (str(aural_md), str(wav_md)):
        res_192 = aural_cue_candidates(path=target, duration_beats=192)
        assert len(res_192["low_end_dropouts"]) >= 2
        top_192 = res_192["candidates"][0]
        assert top_192["start_sec"] >= 26.0
        assert top_192["dropout_free"] is True

        res_auto = aural_cue_candidates(path=target, duration_beats=None)
        assert res_auto["candidates"][0]["start_sec"] >= 26.0

    # Quiet track fallback (-25.2 dBFS and -27.5 dBFS uniform active tracks)
    q_base = _write_groove(tmp_path / "q_base.wav", bpm=128.0, dur_s=160.0, evolving=False, chord_freqs=(261.63, 329.63, 392.0))
    pcm_q, sr_q = sf.read(str(q_base), dtype="float64", always_2d=True)
    rms_q = float(np.sqrt(np.mean(pcm_q**2)))
    for tag, target_db in (("252", -25.2), ("275", -27.5)):
        scaled = pcm_q * ((10.0 ** (target_db / 20.0)) / max(rms_q, 1e-12))
        q_wav = tmp_path / f"quiet_{tag}.wav"
        sf.write(str(q_wav), scaled, sr_q, subtype="PCM_16")
        for dur_beats in (256, None):
            q_res = aural_cue_candidates(path=str(q_wav), duration_beats=dur_beats)
            assert q_res["candidates"][0]["entry_gate_passed"] is False


def test_periodic_half_bar_stabs_and_4bar_chord_grooves_not_over_trimmed(tmp_path):
    """Beat 1-2 periodic chord stabs (Probe B) and 4-bar chord progressions (step_chords_uniform) stay intact in auto mode."""
    kick = _synth_kick(SR)
    snare = _synth_snare(SR)
    bpm = 128.0
    period = 60.0 / bpm

    # Probe B: 200s uniform groove with Beat 1-2 440 Hz chord stab every bar, Beats 3-4 sparse.
    dur_b = 200.0
    n_b = round(dur_b * SR)
    t_b = np.arange(n_b, dtype=np.float64) / SR
    sig_b = np.zeros(n_b, dtype=np.float64)
    beat = 0
    while beat * period + 0.08 < dur_b:
        p = round(beat * period * SR)
        _place(sig_b, kick, p)
        if beat % 2 == 1:
            _place(sig_b, snare, p)
        beat += 1
    bar_pos = (t_b % (4.0 * period)) / period
    stab_mask = bar_pos < 1.8
    sig_b[stab_mask] += 0.24 * np.sin(2.0 * math.pi * 440.0 * t_b[stab_mask])

    wav_b = tmp_path / "probe_b_stabs.wav"
    aural_b = tmp_path / "probe_b_stabs.aural"
    sf.write(str(wav_b), np.column_stack([sig_b, sig_b]), SR, subtype="PCM_16")
    aural_build(path=str(wav_b), output_path=str(aural_b), profile="dj_prep")
    for target in (str(wav_b), str(aural_b)):
        top_b = aural_cue_candidates(path=target, duration_beats=None)["candidates"][0]
        assert top_b["start_sec"] <= 24.0, f"{target}: {top_b}"
        assert top_b["duration_sec"] >= 150.0, f"{target}: {top_b}"

    # step_chords_uniform: 220s uniform 4-bar chord progression (Bar 3 louder than Bar 4) + 10s quiet outro.
    dur_s = 220.0
    n_s = round(dur_s * SR)
    t_s = np.arange(n_s, dtype=np.float64) / SR
    sig_s = np.zeros(n_s, dtype=np.float64)
    beat = 0
    while beat * period + 0.08 < dur_s - 10.0:
        p = round(beat * period * SR)
        _place(sig_s, kick, p)
        if beat % 2 == 1:
            _place(sig_s, snare, p)
        beat += 1
    bar_idx = np.floor(t_s / (4.0 * period)).astype(int) % 4
    amps = np.choose(bar_idx, [0.16, 0.20, 0.30, 0.11])
    sig_s[: round((dur_s - 10.0) * SR)] += (
        amps[: round((dur_s - 10.0) * SR)]
        * np.sin(2.0 * math.pi * 440.0 * t_s[: round((dur_s - 10.0) * SR)])
    )
    sig_s[round((dur_s - 10.0) * SR) :] *= 0.015

    wav_s = tmp_path / "step_chords_uniform.wav"
    aural_s = tmp_path / "step_chords_uniform.aural"
    sf.write(str(wav_s), np.column_stack([sig_s, sig_s]), SR, subtype="PCM_16")
    aural_build(path=str(wav_s), output_path=str(aural_s), profile="dj_prep")
    for target in (str(wav_s), str(aural_s)):
        top_s = aural_cue_candidates(path=target, duration_beats=None)["candidates"][0]
        assert top_s["start_sec"] <= 24.0, f"{target}: {top_s}"
        assert top_s["duration_sec"] >= 170.0, f"{target}: {top_s}"


def test_aural_v1_v2_and_wav_parity_on_8s_lfo_body(tmp_path):
    """CASE_B: 180s @ 130 BPM @ 44.1 kHz with 8s-LFO body maintains parity across .wav, .aural v1, and .aural v2."""
    sr = 44100
    dur_s = 180.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    sig = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr)
    period = 60.0 / 130.0
    beat = 0
    while beat * period + 0.08 < dur_s:
        p = round(beat * period * sr)
        _place(sig, kick, p)
        if beat % 2 == 1:
            _place(sig, snare, p)
        beat += 1

    s0, s1 = round(30.0 * sr), round(170.0 * sr)
    sig[:s0] += 0.28 * np.sin(2.0 * math.pi * 440.0 * t[:s0])
    tb = t[s0:s1] - 30.0
    sig[s0:s1] += (
        0.22
        * np.sin(2.0 * math.pi * (440.0 + 240.0 * np.sin(0.11 * tb)) * tb)
        * (0.20 + 0.80 * np.square(np.sin(math.pi * tb / 8.0)))
    )
    sig[s1:] *= 0.015

    wav = tmp_path / "case_b_44k.wav"
    aural_v1 = tmp_path / "case_b_v1.aural"
    aural_v2 = tmp_path / "case_b_v2.aural"
    sf.write(str(wav), np.column_stack([sig, sig]), sr, subtype="PCM_16")
    aural_build(path=str(wav), output_path=str(aural_v1), profile="musical")
    aural_build(path=str(wav), output_path=str(aural_v2), profile="dj_prep")

    for target in (str(wav), str(aural_v1), str(aural_v2)):
        top_256 = aural_cue_candidates(path=target, duration_beats=256)["candidates"][0]
        assert top_256["start_sec"] >= 29.0, f"{target} db=256: {top_256}"

        top_auto = aural_cue_candidates(path=target, duration_beats=None)["candidates"][0]
        assert 29.0 <= top_auto["start_sec"] <= 48.0, f"{target} db=None: {top_auto}"
        assert top_auto["duration_sec"] >= 115.0, f"{target} db=None: {top_auto}"


def test_sub_180hz_static_intro_loud_and_equal_rms(tmp_path):
    """c128_sub110_loud & c128_sub110_eq: < 180 Hz 110 Hz static intro [0..60s] is never straddled."""
    dur_s = 250.0
    n = round(dur_s * SR)
    t = np.arange(n, dtype=np.float64) / SR
    kick = _synth_kick(SR)
    snare = _synth_snare(SR)
    period = 60.0 / 128.0
    s0, s1 = round(60.0 * SR), round(240.0 * SR)

    for tag, equal_rms in (("loud", False), ("eq", True)):
        sig = np.zeros(n, dtype=np.float64)
        beat = 0
        while beat * period + 0.08 < dur_s:
            p = round(beat * period * SR)
            _place(sig, kick, p)
            if beat % 2 == 1:
                _place(sig, snare, p)
            beat += 1

        tb = t[s0:s1] - 60.0
        sig[s0:s1] += (
            0.18
            * np.sin(2.0 * math.pi * (440.0 + 300.0 * np.sin(0.08 * tb)) * tb)
            * (0.30 + 0.70 * np.square(np.sin(0.06 * tb)))
        )
        raw_sub = 0.44 * np.sin(2.0 * math.pi * 110.0 * t[:s0])
        if equal_rms:
            body_rms = float(np.sqrt(np.mean(sig[s0:s1] ** 2)))
            scale = 1.0
            for _ in range(16):
                cur = float(np.sqrt(np.mean((sig[:s0] + scale * raw_sub) ** 2)))
                if cur > 0.0:
                    scale *= body_rms / cur
            sig[:s0] += scale * raw_sub
        else:
            sig[:s0] += raw_sub
        sig[s1:] *= 0.015

        wav = tmp_path / f"sub110_{tag}.wav"
        aural = tmp_path / f"sub110_{tag}.aural"
        sf.write(str(wav), np.column_stack([sig, sig]), SR, subtype="PCM_16")
        aural_build(path=str(wav), output_path=str(aural), profile="dj_prep")
        for target in (str(aural), str(wav)):
            for db in (256, 352, None):
                top = aural_cue_candidates(path=target, duration_beats=db)["candidates"][0]
                assert top["start_sec"] >= 58.0, f"{tag} {target} db={db}: {top}"


def test_four_bar_phrase_stepped_body_beats_static_intro(tmp_path):
    """REAL_300s & REAL_300_Bfirst: 4-bar alternating phrases [30..290s] beat static [0..30s] intro."""
    dur_s = 300.0
    n = round(dur_s * SR)
    t = np.arange(n, dtype=np.float64) / SR
    kick = _synth_kick(SR)
    snare = _synth_snare(SR)
    period = 60.0 / 128.0
    bar_sec = 4.0 * period
    s0, s1 = round(30.0 * SR), round(290.0 * SR)

    for tag, amps in (("loud_first", (0.20, 0.08)), ("quiet_first", (0.08, 0.20))):
        sig = np.zeros(n, dtype=np.float64)
        beat = 0
        while beat * period + 0.08 < dur_s:
            p = round(beat * period * SR)
            _place(sig, kick, p)
            if beat % 2 == 1:
                _place(sig, snare, p)
            beat += 1

        sig[:s0] += 0.28 * np.sin(2.0 * math.pi * 440.0 * t[:s0])
        phrase_idx = (np.floor((t[s0:s1] - 30.0) / (4.0 * bar_sec)).astype(int)) % 2
        env_p = np.where(phrase_idx == 0, amps[0], amps[1])
        sig[s0:s1] += env_p * np.sin(2.0 * math.pi * 440.0 * t[s0:s1])
        sig[s1:] *= 0.015

        wav = tmp_path / f"real300_{tag}.wav"
        aural = tmp_path / f"real300_{tag}.aural"
        sf.write(str(wav), np.column_stack([sig, sig]), SR, subtype="PCM_16")
        aural_build(path=str(wav), output_path=str(aural), profile="dj_prep")
        for target in (str(aural), str(wav)):
            for db in (256, 352, None):
                top = aural_cue_candidates(path=target, duration_beats=db)["candidates"][0]
                assert top["start_sec"] >= 30.0, f"{tag} {target} db={db}: {top}"


def test_active_quiet_outro_fallback_and_negative_control(tmp_path):
    """Probe D & quiet_275_hit15s trim only true outro via p65 fallback; -22 dBFS body + -27.5 dBFS outro still trims."""
    # Probe D: 5s -19 dBFS intro + 130s -28.5 dBFS body + 25s -67.5 dBFS outro.
    base_d = _write_groove(
        tmp_path / "base_d.wav",
        bpm=128.0,
        dur_s=160.0,
        evolving=True,
        chord_freqs=(261.63, 329.63, 392.0),
    )
    pcm_d, sr_d = sf.read(str(base_d), dtype="float64", always_2d=True)
    rms_d = float(np.sqrt(np.mean(pcm_d**2)))
    scaled_d = pcm_d * ((10.0 ** (-28.5 / 20.0)) / max(rms_d, 1e-12))
    s5 = round(5.0 * sr_d)
    s135 = round(135.0 * sr_d)
    scaled_d[:s5] = pcm_d[:s5] * ((10.0 ** (-19.0 / 20.0)) / max(rms_d, 1e-12))
    scaled_d[s135:] = pcm_d[s135:] * ((10.0 ** (-67.5 / 20.0)) / max(rms_d, 1e-12))
    wav_d = tmp_path / "probe_d.wav"
    sf.write(str(wav_d), scaled_d, sr_d, subtype="PCM_16")
    res_d = aural_cue_candidates(path=str(wav_d), duration_beats=None)
    assert 132.0 <= res_d["valid_end_sec"] <= 137.0
    assert res_d["trimmed_outro_sec"] >= 20.0
    assert len(res_d["candidates"]) >= 1

    # quiet_275_hit15s: -27.5 dBFS 160s + single -24.0 dBFS 2s hit at [14..16s].
    scaled_hit = pcm_d * ((10.0 ** (-27.5 / 20.0)) / max(rms_d, 1e-12))
    h0, h1 = round(14.0 * sr_d), round(16.0 * sr_d)
    scaled_hit[h0:h1] = pcm_d[h0:h1] * ((10.0 ** (-24.0 / 20.0)) / max(rms_d, 1e-12))
    wav_hit = tmp_path / "quiet_275_hit15s.wav"
    sf.write(str(wav_hit), scaled_hit, sr_d, subtype="PCM_16")
    res_hit = aural_cue_candidates(path=str(wav_hit), duration_beats=None)
    assert res_hit["valid_end_sec"] >= 150.0
    assert res_hit["candidates"][0]["duration_sec"] >= 120.0

    # Negative control: -22.0 dBFS [0..135s] body + -27.5 dBFS [135..160s] outro trims at <= 137.0s.
    scaled_neg = pcm_d * ((10.0 ** (-22.0 / 20.0)) / max(rms_d, 1e-12))
    scaled_neg[s135:] = pcm_d[s135:] * ((10.0 ** (-27.5 / 20.0)) / max(rms_d, 1e-12))
    wav_neg = tmp_path / "normal_22_outro_275.wav"
    sf.write(str(wav_neg), scaled_neg, sr_d, subtype="PCM_16")
    res_neg = aural_cue_candidates(path=str(wav_neg), duration_beats=None)
    assert res_neg["valid_end_sec"] <= 137.0


def test_odd_beats_per_bar_and_48khz_bar1_alignment(tmp_path):
    """48 kHz and odd beats_per_bar=5 keep all candidate starts Beat-1 bar-aligned without IndexError."""
    sr = 48000
    dur_s = 160.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    sig = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr)
    bpm = 125.0
    period = 60.0 / bpm
    bpb = 5
    bar_sec = bpb * period
    beat = 0
    while beat * period + 0.08 < dur_s - 5.0:
        p = round(beat * period * sr)
        if beat % bpb in (0, 2, 3):
            _place(sig, kick, p)
        if beat % bpb in (1, 4):
            _place(sig, snare, p)
        beat += 1
    sig += 0.14 * np.sin(2.0 * math.pi * (330.0 + 180.0 * np.sin(0.08 * t)) * t) * (
        0.35 + 0.65 * np.square(np.sin(0.05 * t))
    )
    sig[round((dur_s - 5.0) * sr) :] *= 0.015

    wav = tmp_path / "odd_5_4_48k.wav"
    aural = tmp_path / "odd_5_4_48k.aural"
    sf.write(str(wav), np.column_stack([sig, sig]), sr, subtype="PCM_16")
    aural_build(path=str(wav), output_path=str(aural), profile="dj_prep", beats_per_bar=bpb, bpm_hint=bpm)

    for db in (200, None):
        res = aural_cue_candidates(path=str(aural), duration_beats=db, max_candidates=5)
        bar_origin = float(res["bar_origin_sec"])
        for cand in res["candidates"]:
            rem = (cand["start_sec"] - bar_origin) % bar_sec
            dist = min(rem, bar_sec - rem)
            assert dist <= 0.03, f"db={db} cand={cand} rem={rem} bar_sec={bar_sec}"


def test_174bpm_equal_rms_static_intro_off_grid_wav_and_aural_parity(tmp_path):
    """174 BPM equal-RMS pure_sine and beat_sin2 static intros ending at 55.0s are never straddled in .aural or .wav."""
    dur_s = 240.0
    n = round(dur_s * SR)
    t = np.arange(n, dtype=np.float64) / SR
    kick = _synth_kick(SR)
    snare = _synth_snare(SR)
    period = 60.0 / 174.0
    intro_end = 55.0
    s0, s1 = round(intro_end * SR), round(230.0 * SR)

    for kind in ("pure_sine", "beat_sin2"):
        sig = np.zeros(n, dtype=np.float64)
        beat = 0
        while beat * period + 0.08 < dur_s:
            p = round(beat * period * SR)
            _place(sig, kick, p)
            if beat % 2 == 1:
                _place(sig, snare, p)
            beat += 1

        tb = t[s0:s1] - intro_end
        sig[s0:s1] += (
            0.20
            * np.sin(2.0 * math.pi * (440.0 + 300.0 * np.sin(0.08 * tb)) * tb)
            * (0.30 + 0.70 * np.square(np.sin(0.06 * tb)))
        )
        if kind == "pure_sine":
            raw_intro = np.sin(2.0 * math.pi * 330.0 * t[:s0]) + 0.5 * np.sin(2.0 * math.pi * 660.0 * t[:s0])
        else:
            raw_intro = np.sin(2.0 * math.pi * 440.0 * t[:s0]) * (
                0.30 + 0.70 * np.square(np.sin(math.pi * t[:s0] / period))
            )
        body_rms = float(np.sqrt(np.mean(sig[s0:s1] ** 2)))
        scale = 1.0
        for _ in range(16):
            cur = float(np.sqrt(np.mean((sig[:s0] + scale * raw_intro) ** 2)))
            if cur > 0.0:
                scale *= body_rms / cur
        sig[:s0] += scale * raw_intro
        sig[s1:] *= 0.015

        wav = tmp_path / f"d174_{kind}.wav"
        aural = tmp_path / f"d174_{kind}.aural"
        sf.write(str(wav), np.column_stack([sig, sig]), SR, subtype="PCM_16")
        aural_build(path=str(wav), output_path=str(aural), profile="dj_prep")
        for target in (str(aural), str(wav)):
            for db in (256, None):
                top = aural_cue_candidates(path=target, duration_beats=db)["candidates"][0]
                assert top["start_sec"] >= 53.0, f"{kind} {target} db={db}: {top}"


def test_sub_one_bar_equal_rms_static_intro_not_straddled(tmp_path):
    """Sub-1-bar (0.20-0.90 bar) equal-RMS static-intro straddles are rejected across 128/150/160 BPM in .wav and .aural."""
    dur_s = 240.0
    n = round(dur_s * SR)
    t = np.arange(n, dtype=np.float64) / SR
    kick = _synth_kick(SR)
    snare = _synth_snare(SR)

    cases = [
        # (tag, bpm, intro_end, kind, dbs)
        ("150_off15_sine", 150.0, 47.2, "pure_sine", (256, None)),
        ("150_off188_sin2", 150.0, 47.808, "beat_sin2", (256, 352, None)),
        ("128_gap090_sine", 128.0, 48.5625, "pure_sine", (256, None)),
        ("160_gap020_sine", 160.0, 45.3, "pure_sine", (352, None)),
    ]

    for tag, bpm, intro_end, kind, dbs in cases:
        period = 60.0 / bpm
        s0, s1 = round(intro_end * SR), round(230.0 * SR)
        sig = np.zeros(n, dtype=np.float64)
        beat = 0
        while beat * period + 0.08 < dur_s:
            p = round(beat * period * SR)
            _place(sig, kick, p)
            if beat % 2 == 1:
                _place(sig, snare, p)
            beat += 1

        tb = t[s0:s1] - intro_end
        sig[s0:s1] += (
            0.20
            * np.sin(2.0 * math.pi * (440.0 + 300.0 * np.sin(0.08 * tb)) * tb)
            * (0.30 + 0.70 * np.square(np.sin(0.06 * tb)))
        )
        if kind == "pure_sine":
            raw_intro = np.sin(2.0 * math.pi * 330.0 * t[:s0]) + 0.5 * np.sin(2.0 * math.pi * 660.0 * t[:s0])
        else:
            raw_intro = np.sin(2.0 * math.pi * 440.0 * t[:s0]) * (
                0.30 + 0.70 * np.square(np.sin(math.pi * t[:s0] / period))
            )
        body_rms = float(np.sqrt(np.mean(sig[s0:s1] ** 2)))
        scale = 1.0
        for _ in range(16):
            cur = float(np.sqrt(np.mean((sig[:s0] + scale * raw_intro) ** 2)))
            if cur > 0.0:
                scale *= body_rms / cur
        sig[:s0] += scale * raw_intro
        sig[s1:] *= 0.015

        wav = tmp_path / f"sub1_{tag}.wav"
        aural = tmp_path / f"sub1_{tag}.aural"
        sf.write(str(wav), np.column_stack([sig, sig]), SR, subtype="PCM_16")
        aural_build(path=str(wav), output_path=str(aural), profile="dj_prep")
        for target in (str(wav), str(aural)):
            for db in dbs:
                res = aural_cue_candidates(path=target, duration_beats=db)
                assert res["automatic_edit_authorized"] is False
                top = res["candidates"][0]
                assert top["start_sec"] >= intro_end - 0.15, f"{tag} {target} db={db}: {top}"


