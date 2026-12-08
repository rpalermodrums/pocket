# SPDX-License-Identifier: AGPL-3.0-only
"""Unit tests for aural_layer_audit (IMP-18, IMP-21, IMP-25)."""

from __future__ import annotations

import hashlib
import json
import math

import numpy as np
import pytest
import soundfile as sf
from scipy.signal import butter, sawtooth, sosfiltfilt

from pocket_music.aural_handoff import _smooth_attack_envelope_ok, aural_layer_audit
from pocket_music.errors import PocketError

CHORD_FREQS = {
    "C maj": (261.63, 329.63, 392.00),
    "B maj": (246.94, 311.13, 369.99),
}


def _synth_kick(sr: int, dur_s: float = 0.08, amp: float = 0.7) -> np.ndarray:
    n = max(1, round(sr * dur_s))
    t = np.arange(n, dtype=np.float64) / sr
    freq = 55.0 + 55.0 * np.exp(-t / 0.016)
    phase = 2.0 * math.pi * np.cumsum(freq) / sr
    env = np.exp(-t / 0.028) * np.minimum(1.0, t / 0.0015)
    return amp * env * np.sin(phase)


def _synth_snare(sr: int, dur_s: float = 0.055, amp: float = 0.42, seed: int = 11) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = max(1, round(sr * dur_s))
    t = np.arange(n, dtype=np.float64) / sr
    noise = 0.7 + 0.3 * rng.uniform(-1.0, 1.0, size=n)
    return amp * np.sin(2.0 * math.pi * 1850.0 * t) * np.exp(-t / 0.016) * noise


def _synth_hat(sr: int, dur_s: float = 0.035, amp: float = 0.20, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = max(1, round(sr * dur_s))
    t = np.arange(n, dtype=np.float64) / sr
    noise = rng.standard_normal(n)
    hi = min(0.45 * sr, 10500.0)
    lo = min(hi * 0.6, 5200.0)
    sos = butter(2, [lo, hi], btype="bandpass", fs=sr, output="sos")
    band = sosfiltfilt(sos, noise)
    band /= max(float(np.sqrt(np.mean(band**2))), 1e-6)
    return amp * np.exp(-t / 0.010) * np.minimum(1.0, t / 0.001) * band


def _place(buf: np.ndarray, hit: np.ndarray, start_frame: int, gain: float = 1.0) -> None:
    if start_frame < 0 or start_frame >= len(buf):
        return
    end = min(len(buf), start_frame + len(hit))
    buf[start_frame:end] += gain * hit[: end - start_frame]


def _write_groove(
    path,
    *,
    bpm: float = 124.0,
    dur_s: float = 12.0,
    sr: int = 24000,
    amp_kick: float = 0.68,
    amp_snare: float = 0.40,
    amp_hat: float = 0.14,
    amp_pad: float = 0.08,
    chord_key: str = "C maj",
    origin_offset_sec: float = 0.0,
    bass_dropout_span: tuple[float, float] | None = None,
    mono: bool = False,
):
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    sig = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(sr, amp=amp_kick)
    snare = _synth_snare(sr, amp=amp_snare)
    hat = _synth_hat(sr, amp=amp_hat)

    period = 60.0 / bpm
    cur = origin_offset_sec
    beat = 0
    while cur + 0.05 < dur_s:
        pos = round(cur * sr)
        if amp_kick > 0.0:
            _place(sig, kick, pos)
        if amp_snare > 0.0 and (beat % 2 == 1):
            _place(sig, snare, pos)
        if amp_hat > 0.0:
            _place(sig, hat, round((cur + 0.5 * period) * sr))
        cur += period
        beat += 1

    if amp_pad > 0.0:
        freqs = CHORD_FREQS[chord_key]
        sig += sum((amp_pad / len(freqs)) * np.sin(2.0 * math.pi * f * t) for f in freqs)

    if bass_dropout_span is not None:
        s0 = max(0, round(bass_dropout_span[0] * sr))
        s1 = min(n, round(bass_dropout_span[1] * sr))
        if s1 > s0:
            sos_hp = butter(4, 240.0, btype="highpass", fs=sr, output="sos")
            sig[s0:s1] = sosfiltfilt(sos_hp, sig[s0:s1])

    audio = sig if mono else np.column_stack([sig, sig])
    sf.write(str(path), np.clip(audio, -0.99, 0.99), sr, subtype="PCM_24")
    return path


def test_locked_vs_lagged_layers_and_byte_identity(tmp_path):
    """Locked 124 BPM layers pass; +25 ms and +45 ms drifted layers fail phase_locked with SHA-256 identity."""
    host = _write_groove(tmp_path / "host.wav", bpm=124.0, dur_s=14.0, sr=24000, chord_key="C maj")
    locked = _write_groove(tmp_path / "locked.wav", bpm=124.0, dur_s=14.0, sr=24000, amp_pad=0.05, mono=True)
    lag25 = _write_groove(tmp_path / "lag25.wav", bpm=124.0, dur_s=14.0, sr=24000, origin_offset_sec=0.025)
    lag45 = _write_groove(tmp_path / "lag45.wav", bpm=124.0, dur_s=14.0, sr=24000, origin_offset_sec=0.045)

    res_ok = aural_layer_audit(host_path=str(host), layer_path=str(locked), bpm=124.0)
    assert res_ok["schema"] == "pocket.aural-layer-audit/v1"
    assert res_ok["host_sha256"] == hashlib.sha256(host.read_bytes()).hexdigest()
    assert res_ok["layer_sha256"] == hashlib.sha256(locked.read_bytes()).hexdigest()
    assert res_ok["phase_locked"] is True
    assert abs(res_ok["lag_ms"]) <= 15.0
    assert abs(res_ok["delta_bpm"]) <= 1.0
    assert res_ok["automatic_edit_authorized"] is False
    assert res_ok["human_verdicts_recorded"] == 0
    assert res_ok["remix_guard_passed"] is True
    assert res_ok["register_clash_detected"] is False
    assert res_ok["remix_guards"]["register_clashes"]["mid_register_clash"] is False
    json.dumps(res_ok, allow_nan=False)

    res_25 = aural_layer_audit(host_path=str(host), layer_path=str(lag25), bpm=124.0)
    assert res_25["phase_locked"] is False
    assert 20.0 <= res_25["lag_ms"] <= 30.0
    assert res_25["correlation_gain"] >= 0.065

    res_45 = aural_layer_audit(host_path=str(host), layer_path=str(lag45), bpm=124.0)
    assert res_45["phase_locked"] is False
    assert 40.0 <= res_45["lag_ms"] <= 50.0


def test_170bpm_16th_hat_syncopation_not_misread_as_flam(tmp_path):
    """Sub-sixteenth (< 0.19 beat) cap prevents 170 BPM 16th-hat syncopations (0.25/0.75b) from false-flamming."""
    sr = 24000
    bpm = 170.0
    period = 60.0 / bpm
    host = _write_groove(tmp_path / "h170.wav", bpm=bpm, dur_s=16.0, sr=sr)

    n = round(16.0 * sr)
    sig = np.zeros(n, dtype=np.float64)
    hat = _synth_hat(sr, amp=1.0)
    t = 0.0
    while t + period < 16.0:
        _place(sig, hat, round(t * sr), gain=0.15)
        _place(sig, hat, round((t + 0.25 * period) * sr), gain=0.35)
        _place(sig, hat, round((t + 0.75 * period) * sr), gain=0.35)
        t += period
    layer = tmp_path / "l170_16th.wav"
    sf.write(str(layer), np.column_stack([sig, sig]), sr, subtype="PCM_24")

    res = aural_layer_audit(host_path=str(host), layer_path=str(layer), bpm=bpm)
    assert res["search_max_ms"] < 80.0
    assert res["phase_locked"] is True
    assert abs(res["lag_ms"]) <= 15.0
    assert res["tempo_matched"] is True
    assert res["chroma_clash"] is False  # atonal hat-only layer is non-salient
    assert res["remix_guard_passed"] is True


def test_tempo_mismatch_124_vs_131_bpm(tmp_path):
    """Detects 124 vs 131 BPM mismatch and fails phase_locked."""
    h124 = _write_groove(tmp_path / "h124.wav", bpm=124.0, dur_s=16.0, sr=24000)
    l131 = _write_groove(tmp_path / "l131.wav", bpm=131.0, dur_s=16.0, sr=24000)

    res = aural_layer_audit(host_path=str(h124), layer_path=str(l131))
    assert res["delta_bpm"] is not None and res["delta_bpm"] > 5.0
    assert res["tempo_matched"] is False
    assert res["phase_locked"] is False


def test_chroma_clash_c_maj_vs_b_maj_and_atonal_non_clash(tmp_path):
    """C maj vs B maj triggers chroma_clash=True; atonal percussion layer triggers chroma_clash=False."""
    host_c = _write_groove(
        tmp_path / "host_c.wav", bpm=124.0, dur_s=12.0, sr=24000, chord_key="C maj", amp_pad=0.30, amp_kick=0.20
    )
    layer_b = _write_groove(
        tmp_path / "layer_b.wav", bpm=124.0, dur_s=12.0, sr=24000, chord_key="B maj", amp_pad=0.30, amp_kick=0.20
    )
    layer_drums = _write_groove(
        tmp_path / "layer_drums.wav", bpm=124.0, dur_s=12.0, sr=24000, amp_pad=0.0, amp_kick=0.65
    )

    clash_res = aural_layer_audit(host_path=str(host_c), layer_path=str(layer_b), bpm=124.0)
    assert clash_res["chroma_clash"] is True
    assert clash_res["automatic_edit_authorized"] is False

    atonal_res = aural_layer_audit(host_path=str(host_c), layer_path=str(layer_drums), bpm=124.0)
    assert atonal_res["layer_tonal_salient"] is False
    assert atonal_res["chroma_clash"] is False


def test_mid_crowding_and_sub_floor_dropout(tmp_path):
    """Measures 300-3500 Hz crowding delta and < 125 Hz sub floor dropout windows."""
    sr = 24000
    dur_s = 12.0
    host = _write_groove(tmp_path / "host.wav", bpm=124.0, dur_s=dur_s, sr=sr, amp_pad=0.04, amp_kick=0.68)

    t = np.arange(round(sr * dur_s), dtype=np.float64) / sr
    mid = 0.35 * np.sin(2.0 * math.pi * 1200.0 * t)
    mid_path = tmp_path / "mid_crowd.wav"
    sf.write(str(mid_path), np.column_stack([mid, mid]), sr, subtype="PCM_24")

    res_crowd = aural_layer_audit(host_path=str(host), layer_path=str(mid_path), bpm=124.0)
    assert res_crowd["mid_crowding_db"] > 3.0
    assert res_crowd["mid_crowded"] is True
    assert res_crowd["sub_floor_ok"] is True

    # Localized 3.5-second < 125 Hz bass dropout on both host and layer triggers sub_floor_ok=False.
    host_drop = _write_groove(
        tmp_path / "host_drop.wav",
        bpm=124.0,
        dur_s=dur_s,
        sr=sr,
        amp_kick=0.65,
        bass_dropout_span=(4.0, 7.5),
    )
    layer_drop = _write_groove(
        tmp_path / "layer_drop.wav",
        bpm=124.0,
        dur_s=dur_s,
        sr=sr,
        amp_kick=0.45,
        bass_dropout_span=(4.0, 7.5),
    )
    res_drop = aural_layer_audit(host_path=str(host_drop), layer_path=str(layer_drop), bpm=124.0)
    assert res_drop["sub_floor_dbfs"] < -40.0
    assert res_drop["sub_hollow_windows"] >= 1
    assert res_drop["sub_floor_ok"] is False


def test_silence_short_clip_and_error_validation(tmp_path):
    """Handles silent/short audio with finite JSON and raises PocketError on invalid inputs or mismatched SR."""
    w24 = _write_groove(tmp_path / "w24.wav", bpm=124.0, dur_s=4.0, sr=24000)
    w48 = _write_groove(tmp_path / "w48.wav", bpm=124.0, dur_s=4.0, sr=48000)

    silent = tmp_path / "silent.wav"
    sf.write(str(silent), np.zeros((24000, 2), dtype=np.float64), 24000, subtype="PCM_24")

    # 1.0 s silent clip (24000 samples at 24 kHz) vs 4.0 s host -> common span = 1.0 s, finite JSON.
    res_silent = aural_layer_audit(host_path=str(w24), layer_path=str(silent), bpm=124.0)
    assert res_silent["phase_locked"] is False
    assert res_silent["chroma_clash"] is False
    assert res_silent["sub_window_count"] == 1
    json.dumps(res_silent, allow_nan=False)

    with pytest.raises(PocketError, match=r"(?i)(sample_rate|mismatch)"):
        aural_layer_audit(host_path=str(w24), layer_path=str(w48), bpm=124.0)

    with pytest.raises(PocketError, match=r"(?i)(exist|path)"):
        aural_layer_audit(host_path=str(w24), layer_path=str(tmp_path / "missing.wav"), bpm=124.0)

    with pytest.raises(PocketError, match=r"bpm"):
        aural_layer_audit(host_path=str(w24), layer_path=str(w24), bpm=True)

    with pytest.raises(PocketError, match=r"sub_sixteenth_beat_cap"):
        aural_layer_audit(host_path=str(w24), layer_path=str(w24), sub_sixteenth_beat_cap=0.25)

    with pytest.raises(PocketError, match=r"end_sec"):
        aural_layer_audit(host_path=str(w24), layer_path=str(w24), start_sec=2.0, end_sec=1.0)

    too_short = tmp_path / "tiny.wav"
    sf.write(str(too_short), np.zeros((2400, 2), dtype=np.float64), 24000, subtype="PCM_24")
    with pytest.raises(PocketError, match=r"(?i)(overlapping|0\.5)"):
        aural_layer_audit(host_path=str(w24), layer_path=str(too_short))

    for bad_source_bpm in (True, float("nan"), float("inf"), 15.0, 450.0):
        with pytest.raises(PocketError, match=r"source_bpm"):
            aural_layer_audit(host_path=str(w24), layer_path=str(w24), source_bpm=bad_source_bpm)

    # 0.8 s (< 1.0 s / < 4 beats) degrades safely to False sequence flags with finite JSON.
    short_08 = tmp_path / "short_08.wav"
    _write_groove(short_08, bpm=124.0, dur_s=0.8, sr=24000)
    res_08 = aural_layer_audit(host_path=str(w24), layer_path=str(short_08), bpm=124.0)
    assert res_08["groove_disruption_detected"] is False
    assert res_08["remix_guards"]["splice_discontinuity_count"] == 0
    json.dumps(res_08, allow_nan=False)


def _write_stereo_wav(path, sig: np.ndarray, sr: int = 24000):
    sf.write(str(path), np.clip(np.column_stack([sig, sig]), -0.99, 0.99), sr, subtype="PCM_24")
    return path


def _xfade_concat(chunks: list[np.ndarray], xf: int = 96) -> np.ndarray:
    """Seam-smoothed slice concatenation preserving exact per-chunk sample offsets."""
    if not chunks:
        return np.zeros(0, dtype=np.float64)
    out = np.concatenate([c.copy() for c in chunks])
    pos = 0
    for ch in chunks[:-1]:
        pos += len(ch)
        h = min(xf, len(ch) // 4, len(out) - pos)
        if h > 4:
            w = 0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, 2 * h)))
            jump = out[pos] - out[pos - 1]
            out[pos - h : pos] += jump * (0.5 * w[:h])
            out[pos : pos + h] -= jump * (0.5 * (1.0 - w[h:]))
    return out


def test_remix_guards_clean_baselines_zero_false_positives(tmp_path):
    """Clean locked grooves, quiet/sidechain pads, evolving grooves, dense breaks, vocals, and aligned 0.5x/2x pass."""
    sr = 24000
    dur_s = 16.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    bpm = 124.0
    period = 60.0 / bpm

    host = _write_groove(tmp_path / "host.wav", bpm=bpm, dur_s=dur_s, sr=sr, chord_key="C maj")

    # 1. Clean locked kick+pad only.
    kick_pad = _write_groove(
        tmp_path / "kick_pad.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_snare=0.0, amp_hat=0.0, amp_pad=0.06
    )
    res_kp = aural_layer_audit(host_path=str(host), layer_path=str(kick_pad), bpm=bpm)
    assert res_kp["remix_guard_passed"] is True

    # 2. Quiet harmonic pad (-32 dBFS).
    amp_32 = (10.0 ** (-32.0 / 20.0)) * math.sqrt(2.0 / 3.0)
    quiet_pad = sum(amp_32 * np.sin(2.0 * math.pi * f * t) for f in CHORD_FREQS["C maj"])
    quiet_p = _write_stereo_wav(tmp_path / "quiet_pad.wav", quiet_pad, sr=sr)
    res_qp = aural_layer_audit(host_path=str(host), layer_path=str(quiet_p), bpm=bpm)
    assert res_qp["remix_guard_passed"] is True

    # 3. Quarter-note (1.0 cycle/beat) sidechain-pumped C maj pad.
    pump = 0.25 + 0.75 * (0.5 * (1.0 - np.cos(2.0 * math.pi * (bpm / 60.0) * t)))
    sc_pad = 0.09 * pump * sum(np.sin(2.0 * math.pi * f * t) for f in CHORD_FREQS["C maj"]) / 3.0
    sc_p = _write_stereo_wav(tmp_path / "sc_pad.wav", sc_pad, sr=sr)
    res_sc = aural_layer_audit(host_path=str(host), layer_path=str(sc_p), bpm=bpm)
    assert res_sc["tremolo_gating_detected"] is False
    assert res_sc["remix_guard_passed"] is True

    # 4. Evolving tonal groove (C maj -> G maj -> A min -> F maj smoothly across 4-bar blocks).
    chords = [
        (261.63, 329.63, 392.00),
        (196.00, 246.94, 293.66),
        (220.00, 261.63, 329.63),
        (174.61, 220.00, 261.63),
    ]
    evol = np.zeros(n, dtype=np.float64)
    block = n // 4
    for idx, freqs in enumerate(chords):
        i0, i1 = idx * block, (idx + 1) * block if idx < 3 else n
        evol[i0:i1] = 0.06 * sum(np.sin(2.0 * math.pi * f * t[i0:i1]) for f in freqs) / 3.0
    evol_p = _write_stereo_wav(tmp_path / "evol.wav", evol, sr=sr)
    res_ev = aural_layer_audit(host_path=str(host), layer_path=str(evol_p), bpm=bpm)
    assert res_ev["remix_guards"]["cross_section_splice_detected"] is False
    assert res_ev["remix_guard_passed"] is True

    # 5. Dense percussion break (no pad, 16th-note kick/snare/hat).
    dense = np.zeros(n, dtype=np.float64)
    k_hit = _synth_kick(sr, amp=0.55)
    s_hit = _synth_snare(sr, amp=0.35)
    h_hit = _synth_hat(sr, amp=0.14)
    cur = 0.0
    b_i = 0
    while cur + 0.05 < dur_s:
        _place(dense, k_hit, round(cur * sr))
        if b_i % 2 == 1:
            _place(dense, s_hit, round(cur * sr))
        _place(dense, h_hit, round((cur + 0.25 * period) * sr))
        _place(dense, h_hit, round((cur + 0.50 * period) * sr))
        _place(dense, h_hit, round((cur + 0.75 * period) * sr))
        cur += period
        b_i += 1
    dense_p = _write_stereo_wav(tmp_path / "dense_break.wav", dense, sr=sr)
    res_db = aural_layer_audit(host_path=str(host), layer_path=str(dense_p), bpm=bpm)
    assert res_db["tremolo_gating_detected"] is False
    assert res_db["remix_guard_passed"] is True

    # 6. Highpassed 380 Hz clean in-key vocal stem (leveled cleanly without mid crowding).
    vox = 0.04 * (0.6 * np.sin(2.0 * math.pi * 523.25 * t) + 0.4 * np.sin(2.0 * math.pi * 659.25 * t))
    vox_p = _write_stereo_wav(tmp_path / "vox_stem.wav", vox, sr=sr)
    res_vx = aural_layer_audit(host_path=str(host), layer_path=str(vox_p), bpm=bpm)
    assert res_vx["remix_guard_passed"] is True

    # 7. Intentional grid-aligned 0.5x half-time (62 on 124 BPM) and 2x double-time (170 on 85 BPM).
    half_p = _write_groove(tmp_path / "half62.wav", bpm=62.0, dur_s=dur_s, sr=sr, amp_pad=0.0)
    res_half = aural_layer_audit(host_path=str(host), layer_path=str(half_p), bpm=124.0)
    assert res_half["remix_guards"]["bpm_fold"]["aligned_octave_meter"] is True
    assert res_half["unaligned_bpm_fold"] is False
    assert res_half["remix_guard_passed"] is True

    host_85 = _write_groove(tmp_path / "h85.wav", bpm=85.0, dur_s=dur_s, sr=sr, amp_pad=0.0)
    dbl_170 = _write_groove(tmp_path / "d170.wav", bpm=170.0, dur_s=dur_s, sr=sr, amp_pad=0.0)
    res_dbl = aural_layer_audit(host_path=str(host_85), layer_path=str(dbl_170), bpm=85.0)
    assert res_dbl["remix_guards"]["bpm_fold"]["aligned_octave_meter"] is True
    assert res_dbl["unaligned_bpm_fold"] is False
    assert res_dbl["remix_guard_passed"] is True


def test_remix_guards_detect_splices_stutters_and_332_retriggers(tmp_path):
    """Guard A detects 2b+2b cross-section splices, 1b stutters (burst & loop), and 3+3+2 re-triggers."""
    sr = 24000
    bpm = 124.0
    dur_s = 16.0
    spb_f = round((60.0 / bpm) * sr)
    host = _write_groove(tmp_path / "host.wav", bpm=bpm, dur_s=dur_s, sr=sr)

    # 1. 2b+2b cross-section splice: alternating 2-beat chunks from distinct spectral sections.
    t2 = np.arange(2 * spb_f, dtype=np.float64) / sr
    sec_a = 0.25 * (np.sin(2.0 * math.pi * 130.81 * t2) + np.sin(2.0 * math.pi * 261.63 * t2))
    sec_b = 0.25 * (np.sin(2.0 * math.pi * 1174.66 * t2) + np.sin(2.0 * math.pi * 2349.32 * t2))
    splice_sig = _xfade_concat([sec_a if i % 2 == 0 else sec_b for i in range(16)], xf=96)
    splice_p = _write_stereo_wav(tmp_path / "splice_2b.wav", splice_sig, sr=sr)
    res_sp = aural_layer_audit(host_path=str(host), layer_path=str(splice_p), bpm=bpm)
    assert res_sp["remix_guards"]["cross_section_splice_detected"] is True
    assert res_sp["remix_guards"]["splice_discontinuity_count"] >= 3
    assert res_sp["groove_disruption_detected"] is True
    assert res_sp["remix_guard_passed"] is False

    # 2. 1-beat stutter (4-beat stutter burst inside groove AND full-span 4 ms-xfaded stutter loop).
    t1 = np.arange(spb_f, dtype=np.float64) / sr
    stut_cell = 0.22 * (0.6 + 0.4 * np.exp(-t1 / 0.14)) * (
        np.sin(2.0 * math.pi * 329.63 * t1) + 0.7 * np.sin(2.0 * math.pi * 523.25 * t1)
    )
    burst_chunks = []
    for i in range(16):
        if 4 <= i < 8:
            burst_chunks.append(stut_cell)
        else:
            ti = np.arange(spb_f, dtype=np.float64) / sr
            f_var = 220.0 + 40.0 * (i % 4)
            burst_chunks.append(0.18 * np.sin(2.0 * math.pi * f_var * ti + 0.7 * (i % 3)))
    stut_burst_p = _write_stereo_wav(tmp_path / "stut_burst.wav", _xfade_concat(burst_chunks, xf=96), sr=sr)
    res_sb = aural_layer_audit(host_path=str(host), layer_path=str(stut_burst_p), bpm=bpm)
    assert res_sb["remix_guards"]["stutter_repetition_detected"] is True
    assert res_sb["groove_disruption_detected"] is True
    assert res_sb["remix_guard_passed"] is False

    stut_full_p = _write_stereo_wav(tmp_path / "stut_full.wav", _xfade_concat([stut_cell] * 32, xf=96), sr=sr)
    res_sf = aural_layer_audit(host_path=str(host), layer_path=str(stut_full_p), bpm=bpm)
    assert res_sf["remix_guards"]["seam_accel_spikes"] >= 2
    assert res_sf["remix_guards"]["stutter_repetition_detected"] is True
    assert res_sf["remix_guard_passed"] is False

    # 3. Forced 3+3+2 re-triggering ([1.5b, 1.5b, 1.0b] per bar).
    f15 = round(1.5 * spb_f)
    f10 = spb_f
    t15 = np.arange(f15, dtype=np.float64) / sr
    t10 = np.arange(f10, dtype=np.float64) / sr
    c15 = 0.28 * np.exp(-t15 / 0.12) * (np.sin(2.0 * math.pi * 440.0 * t15) + 0.5 * np.sin(2.0 * math.pi * 880.0 * t15))
    c10 = 0.28 * np.exp(-t10 / 0.12) * (np.sin(2.0 * math.pi * 440.0 * t10) + 0.5 * np.sin(2.0 * math.pi * 880.0 * t10))
    bar_332 = _xfade_concat([c15, c15, c10], xf=64)
    sig_332 = np.tile(bar_332, 8)
    p_332 = _write_stereo_wav(tmp_path / "retrig_332.wav", sig_332, sr=sr)
    res_332 = aural_layer_audit(host_path=str(host), layer_path=str(p_332), bpm=bpm)
    assert res_332["remix_guards"]["retrigger_332_detected"] is True
    assert res_332["remix_guards"]["max_bar_15b_corr"] >= 0.70
    assert res_332["groove_disruption_detected"] is True
    assert res_332["remix_guard_passed"] is False


def test_remix_guards_detect_tremolo_gating_and_shimmer(tmp_path):
    """Guard B detects 8th/16th tremolo gating; Guard C detects +12st shimmer (full & 2nd-half onset)."""
    sr = 24000
    bpm = 124.0
    dur_s = 16.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    host = _write_groove(tmp_path / "host.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_pad=0.08)

    motif = 0.25 * (
        0.5 * np.sin(2.0 * math.pi * 329.63 * t)
        + 0.3 * np.sin(2.0 * math.pi * 523.25 * t)
        + 0.2 * np.sin(2.0 * math.pi * 783.99 * t)
    )
    beat_hz = bpm / 60.0
    for cyc_per_beat, floor_val, tag in ((2.0, 0.35, "8th_035"), (2.0, 0.05, "8th_005"), (4.0, 0.20, "16th")):
        gate = floor_val + (1.0 - floor_val) * (0.5 * (1.0 - np.cos(2.0 * math.pi * cyc_per_beat * beat_hz * t))) ** 1.6
        p_tr = _write_stereo_wav(tmp_path / f"trem_{tag}.wav", motif * gate, sr=sr)
        res_tr = aural_layer_audit(host_path=str(host), layer_path=str(p_tr), bpm=bpm)
        assert res_tr["tremolo_gating_detected"] is True
        assert res_tr["remix_guards"]["dominant_mod_cycles_per_beat"] >= 1.4
        assert res_tr["remix_guard_passed"] is False

    # +12st > 1300 Hz shimmer (full span and second-half-only onset).
    shimmer_full = 0.06 * (
        np.sin(2.0 * math.pi * 1567.98 * t)
        + np.sin(2.0 * math.pi * 2093.00 * t)
        + np.sin(2.0 * math.pi * 2637.02 * t)
        + np.sin(2.0 * math.pi * 3135.96 * t)
    )
    shimmer_half = shimmer_full.copy()
    shimmer_half[: n // 2] = 0.0
    for sig_sh, name in ((shimmer_full, "shim_full"), (shimmer_half, "shim_half")):
        p_sh = _write_stereo_wav(tmp_path / f"{name}.wav", sig_sh, sr=sr)
        res_sh = aural_layer_audit(host_path=str(host), layer_path=str(p_sh), bpm=bpm)
        assert res_sh["harmonic_shift_detected"] is True
        assert res_sh["remix_guards"]["register_clashes"]["high_register_clash"] is True
        assert res_sh["register_clash_detected"] is True
        assert res_sh["remix_guard_passed"] is False


def test_remix_guards_detect_multiband_register_clashes(tmp_path):
    """Guard C detects sub, mid (chroma clash & unaligned loud lead), and high/air register clashes."""
    sr = 24000
    bpm = 124.0
    dur_s = 12.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr

    # 1. Sub register clash: drifted (+45 ms) loud kick against host kick.
    host_sub = _write_groove(tmp_path / "h_sub.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_kick=0.72, amp_pad=0.04)
    lag_sub = _write_groove(
        tmp_path / "l_sub_lag.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_kick=0.68, amp_pad=0.0, origin_offset_sec=0.045
    )
    res_sub = aural_layer_audit(host_path=str(host_sub), layer_path=str(lag_sub), bpm=bpm)
    assert res_sub["remix_guards"]["register_clashes"]["sub_register_clash"] is True
    assert res_sub["register_clash_detected"] is True
    assert res_sub["remix_guard_passed"] is False

    # 2a. Mid register clash via chroma clash + mid crowding (hot B maj pad over C maj host).
    host_c = _write_groove(tmp_path / "hc.wav", bpm=bpm, dur_s=dur_s, sr=sr, chord_key="C maj", amp_pad=0.25, amp_kick=0.20)
    hot_b = _write_groove(tmp_path / "lb_hot.wav", bpm=bpm, dur_s=dur_s, sr=sr, chord_key="B maj", amp_pad=0.45, amp_kick=0.20)
    res_mid_c = aural_layer_audit(host_path=str(host_c), layer_path=str(hot_b), bpm=bpm)
    assert res_mid_c["chroma_clash"] is True
    assert res_mid_c["mid_crowded"] is True
    assert res_mid_c["remix_guards"]["register_clashes"]["mid_register_clash"] is True
    assert res_mid_c["remix_guard_passed"] is False

    # 2b. Mid register clash via competing unaligned loud lead (> -26 dBFS).
    loud_lead = _write_stereo_wav(tmp_path / "loud_lead.wav", 0.35 * np.sin(2.0 * math.pi * 1200.0 * t), sr=sr)
    res_mid_l = aural_layer_audit(host_path=str(host_c), layer_path=str(loud_lead), bpm=bpm)
    assert res_mid_l["mid_crowded"] is True
    assert res_mid_l["remix_guards"]["register_clashes"]["mid_register_clash"] is True
    assert res_mid_l["remix_guard_passed"] is False

    # 3. High/air (> 3500 Hz) sustained tonal clash.
    air_host_sig = 0.08 * (np.sin(2.0 * math.pi * 4186.0 * t) + np.sin(2.0 * math.pi * 5274.0 * t))
    air_layer_sig = 0.14 * (np.sin(2.0 * math.pi * 4435.0 * t) + np.sin(2.0 * math.pi * 5588.0 * t))
    h_air = _write_stereo_wav(tmp_path / "h_air.wav", air_host_sig, sr=sr)
    l_air = _write_stereo_wav(tmp_path / "l_air.wav", air_layer_sig, sr=sr)
    res_air = aural_layer_audit(host_path=str(h_air), layer_path=str(l_air), bpm=bpm)
    assert res_air["high_crowding_db"] is not None and res_air["high_crowding_db"] > 3.0
    assert res_air["remix_guards"]["register_clashes"]["high_register_clash"] is True
    assert res_air["register_clash_detected"] is True
    assert res_air["remix_guard_passed"] is False


@pytest.mark.parametrize(
    ("host_bpm", "layer_bpm", "offset_sec", "expected_fold"),
    [
        (120.0, 160.0, 0.0, "4:3"),
        (124.0, 93.0, 0.0, "3:4"),
        (124.0, 186.0, 0.0, "3:2"),
        (124.0, 82.67, 0.0, "2:3"),
        (124.0, 248.0, 0.030, "2x"),
        (124.0, 62.0, 0.040, "0.5x"),
    ],
)
def test_remix_guards_detect_unaligned_bpm_folds(tmp_path, host_bpm, layer_bpm, offset_sec, expected_fold):
    """Guard D detects unaligned 4:3, 3:4, 3:2, 2:3, drifted 2x (>210 BPM probe), and drifted 0.5x folds."""
    host = _write_groove(tmp_path / "host.wav", bpm=host_bpm, dur_s=16.0, sr=24000, amp_pad=0.0)
    layer = _write_groove(
        tmp_path / "layer.wav", bpm=layer_bpm, dur_s=16.0, sr=24000, amp_pad=0.0, origin_offset_sec=offset_sec
    )
    res = aural_layer_audit(host_path=str(host), layer_path=str(layer), bpm=host_bpm)
    assert res["unaligned_bpm_fold"] is True
    assert res["remix_guards"]["bpm_fold"]["fold_relation"] == expected_fold
    assert res["remix_guards"]["bpm_fold"]["aligned_octave_meter"] is False
    assert res["remix_guard_passed"] is False
    json.dumps(res, allow_nan=False)


def test_remix_guards_source_bpm_mismatch_detected(tmp_path):
    """Explicit source_bpm=248.0 against bpm=124.0 flags unaligned_bpm_fold even on aligned audio."""
    host = _write_groove(tmp_path / "host.wav", bpm=124.0, dur_s=14.0, sr=24000, amp_pad=0.0)
    layer = _write_groove(tmp_path / "layer.wav", bpm=124.0, dur_s=14.0, sr=24000, amp_pad=0.0)
    res = aural_layer_audit(host_path=str(host), layer_path=str(layer), bpm=124.0, source_bpm=248.0)
    assert res["unaligned_bpm_fold"] is True
    assert res["remix_guards"]["bpm_fold"]["source_bpm_arg"] == 248.0
    assert res["remix_guards"]["bpm_fold"]["fold_relation"] == "2x"
    assert res["remix_guards"]["bpm_fold"]["aligned_octave_meter"] is False
    assert res["remix_guard_passed"] is False


def test_bright_tonal_self_audit_and_phase_locked_high_stem_do_not_clash(tmp_path):
    """Bright (>3500 Hz >= -36 dBFS) host audited against itself or phase-locked stem passes high_register_clash."""
    sr = 24000
    bpm = 124.0
    dur_s = 12.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    period = 60.0 / bpm

    air_sig = 0.08 * (np.sin(2.0 * math.pi * 4186.0 * t) + np.sin(2.0 * math.pi * 5274.0 * t))
    kick_sig = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(sr, amp=0.65)
    for b in range(int(dur_s / period)):
        _place(kick_sig, kick, round(b * period * sr))

    bright_host = _write_stereo_wav(tmp_path / "bright_host.wav", kick_sig + air_sig, sr=sr)
    locked_high_stem = _write_stereo_wav(tmp_path / "bright_stem.wav", air_sig, sr=sr)
    clash_high = _write_stereo_wav(
        tmp_path / "clash_high.wav",
        0.12 * (np.sin(2.0 * math.pi * 4435.0 * t) + np.sin(2.0 * math.pi * 5588.0 * t)),
        sr=sr,
    )

    res_self = aural_layer_audit(host_path=str(bright_host), layer_path=str(bright_host), bpm=bpm)
    assert res_self["host_high_dbfs"] is not None and res_self["host_high_dbfs"] >= -36.0
    assert res_self["remix_guards"]["register_clashes"]["high_register_clash"] is False
    assert res_self["register_clash_detected"] is False
    assert res_self["remix_guard_passed"] is True

    res_stem = aural_layer_audit(host_path=str(bright_host), layer_path=str(locked_high_stem), bpm=bpm)
    assert res_stem["remix_guards"]["register_clashes"]["high_register_clash"] is False
    assert res_stem["register_clash_detected"] is False
    assert res_stem["remix_guard_passed"] is True

    res_clash = aural_layer_audit(host_path=str(bright_host), layer_path=str(clash_high), bpm=bpm)
    assert res_clash["remix_guards"]["register_clashes"]["high_register_clash"] is True
    assert res_clash["register_clash_detected"] is True
    assert res_clash["remix_guard_passed"] is False


def test_second_half_b_maj_over_c_maj_triggers_chroma_clash(tmp_path):
    """Second-half-only B maj pad entering over C maj host still updates high_friction and sets chroma_clash=True."""
    sr = 24000
    bpm = 124.0
    dur_s = 16.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    host_c = _write_groove(
        tmp_path / "host_c.wav", bpm=bpm, dur_s=dur_s, sr=sr, chord_key="C maj", amp_pad=0.25, amp_kick=0.25
    )
    b_pad = sum((0.30 / 3.0) * np.sin(2.0 * math.pi * f * t) for f in CHORD_FREQS["B maj"])
    b_pad[: n // 2] = 0.0
    layer_b2 = _write_stereo_wav(tmp_path / "layer_b2.wav", b_pad, sr=sr)

    res = aural_layer_audit(host_path=str(host_c), layer_path=str(layer_b2), bpm=bpm)
    assert res["chroma_clash"] is True
    assert res["harmonic_relation"] is not None
    assert res["harmonic_relation"]["friction_level"] == "high_friction"


def test_source_bpm_does_not_mask_rhythmic_layer_bpm_fold(tmp_path):
    """Passing source_bpm=124.0, bpm=124.0 on 186.0 BPM (3:2) audio still flags unaligned_bpm_fold=True."""
    sr = 24000
    dur_s = 16.0
    host = _write_groove(tmp_path / "host_124.wav", bpm=124.0, dur_s=dur_s, sr=sr, amp_pad=0.0)
    layer_186 = _write_groove(tmp_path / "layer_186.wav", bpm=186.0, dur_s=dur_s, sr=sr, amp_pad=0.0)
    layer_62 = _write_groove(tmp_path / "layer_62.wav", bpm=62.0, dur_s=dur_s, sr=sr, amp_pad=0.0)
    silent = _write_stereo_wav(tmp_path / "silent_host.wav", np.zeros(round(dur_s * sr), dtype=np.float64), sr=sr)

    res_masked = aural_layer_audit(host_path=str(host), layer_path=str(layer_186), bpm=124.0, source_bpm=124.0)
    assert res_masked["unaligned_bpm_fold"] is True
    assert res_masked["remix_guards"]["bpm_fold"]["fold_relation"] == "3:2"
    assert res_masked["remix_guards"]["bpm_fold"]["aligned_octave_meter"] is False
    assert res_masked["remix_guard_passed"] is False

    res_notarget = aural_layer_audit(host_path=str(silent), layer_path=str(layer_186), source_bpm=124.0)
    assert res_notarget["unaligned_bpm_fold"] is True
    assert res_notarget["remix_guards"]["bpm_fold"]["fold_relation"] == "3:2"

    res_half_ok = aural_layer_audit(host_path=str(host), layer_path=str(layer_62), bpm=124.0, source_bpm=62.0)
    assert res_half_ok["remix_guards"]["bpm_fold"]["aligned_octave_meter"] is True
    assert res_half_ok["unaligned_bpm_fold"] is False

    res_half_conflict = aural_layer_audit(host_path=str(host), layer_path=str(layer_62), bpm=124.0, source_bpm=124.0)
    assert res_half_conflict["remix_guards"]["bpm_fold"]["aligned_octave_meter"] is False
    assert res_half_conflict["unaligned_bpm_fold"] is True


def test_sub_max_lag_offset_and_jitter_stay_phase_locked_without_sub_clash(tmp_path):
    """10 ms constant offset and +-10 ms beat jitter within max_lag_ms=15.0 stay phase_locked with no sub clash."""
    sr = 24000
    bpm = 124.0
    dur_s = 14.0
    n = round(dur_s * sr)
    period = 60.0 / bpm

    host = _write_groove(tmp_path / "host.wav", bpm=bpm, dur_s=dur_s, sr=sr)
    off10 = _write_groove(tmp_path / "off10.wav", bpm=bpm, dur_s=dur_s, sr=sr, origin_offset_sec=0.010)
    res_10 = aural_layer_audit(host_path=str(host), layer_path=str(off10), bpm=bpm)
    assert res_10["phase_locked"] is True
    assert abs(res_10["lag_ms"] - 10.0) <= 1e-3
    assert res_10["remix_guards"]["register_clashes"]["sub_register_clash"] is False
    assert res_10["remix_guard_passed"] is True

    rng = np.random.default_rng(7)
    jit_sig = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(sr, amp=0.68)
    snare = _synth_snare(sr, amp=0.40)
    hat = _synth_hat(sr, amp=0.14)
    cur = 0.0
    beat = 0
    while cur + 0.05 < dur_s:
        jit = float(rng.uniform(-0.010, 0.010))
        _place(jit_sig, kick, round((cur + jit) * sr))
        if beat % 2 == 1:
            _place(jit_sig, snare, round((cur + jit) * sr))
        _place(jit_sig, hat, round((cur + 0.5 * period + jit) * sr))
        cur += period
        beat += 1
    jit_p = _write_stereo_wav(tmp_path / "jit10.wav", jit_sig, sr=sr)
    res_jit = aural_layer_audit(host_path=str(host), layer_path=str(jit_p), bpm=bpm)
    assert res_jit["phase_locked"] is True
    assert res_jit["remix_guards"]["register_clashes"]["sub_register_clash"] is False
    assert res_jit["remix_guard_passed"] is True

    noise_p = _write_stereo_wav(tmp_path / "noise.wav", 0.1 * rng.standard_normal(n), sr=sr)
    res_noise = aural_layer_audit(host_path=str(host), layer_path=str(noise_p), bpm=bpm)
    assert res_noise["phase_locked"] is False


def test_stutter_bpm_none_and_drift_detected_while_clean_intro_passes(tmp_path):
    """1b stutter burst is detected with bpm=None and 0.4% tempo drift; clean beat-synced intro passes."""
    sr = 44100
    bpm = 124.0
    dur_s = 16.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    spb_f = round((60.0 / bpm) * sr)
    period = 60.0 / bpm

    host = _write_groove(tmp_path / "host44.wav", bpm=bpm, dur_s=dur_s, sr=sr)
    t1 = np.arange(spb_f, dtype=np.float64) / sr
    stut_cell = 0.22 * (0.6 + 0.4 * np.exp(-t1 / 0.14)) * (
        np.sin(2.0 * math.pi * 329.63 * t1) + 0.7 * np.sin(2.0 * math.pi * 523.25 * t1)
    )
    burst_chunks = []
    for i in range(16):
        if 4 <= i < 8:
            burst_chunks.append(stut_cell)
        else:
            ti = np.arange(spb_f, dtype=np.float64) / sr
            f_var = 220.0 + 40.0 * (i % 4)
            burst_chunks.append(0.18 * np.sin(2.0 * math.pi * f_var * ti + 0.7 * (i % 3)))
    stut_p = _write_stereo_wav(tmp_path / "stut44.wav", _xfade_concat(burst_chunks, xf=round(0.004 * sr)), sr=sr)

    res_none = aural_layer_audit(host_path=str(host), layer_path=str(stut_p))
    assert res_none["remix_guards"]["stutter_repetition_detected"] is True
    assert res_none["groove_disruption_detected"] is True
    assert res_none["remix_guard_passed"] is False

    res_drift = aural_layer_audit(host_path=str(host), layer_path=str(stut_p), bpm=124.5)
    assert res_drift["remix_guards"]["stutter_repetition_detected"] is True
    assert res_drift["remix_guard_passed"] is False

    # Clean 12-beat beat-synced offbeat bass/synth intro + continuous pad with kick.
    d7 = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(sr, amp=0.68)
    for b in range(32):
        _place(d7, kick, round(b * period * sr))
        if b < 12:
            off0 = round((b + 0.5) * period * sr)
            ln = min(round(0.35 * period * sr), n - off0)
            if ln > 0:
                tt = np.arange(ln, dtype=np.float64) / sr
                d7[off0 : off0 + ln] += (
                    0.22
                    * np.exp(-tt / 0.12)
                    * np.minimum(1.0, tt / 0.005)
                    * (np.sin(2.0 * math.pi * 196.0 * tt) + 0.5 * np.sin(2.0 * math.pi * 392.0 * tt))
                )
    d7 += sum((0.06 / 3.0) * np.sin(2.0 * math.pi * f * t) for f in CHORD_FREQS["C maj"])
    d7_p = _write_stereo_wav(tmp_path / "clean_intro.wav", d7, sr=sr)
    res_d7 = aural_layer_audit(host_path=str(host), layer_path=str(d7_p), bpm=bpm)
    assert res_d7["remix_guards"]["stutter_repetition_detected"] is False
    assert res_d7["groove_disruption_detected"] is False
    assert res_d7["remix_guard_passed"] is True


def test_shifted_332_call_response_28pct_chop_arp_and_warm_flute_guards(tmp_path):
    """Covers beat-2 shifted 3+3+2, 2b call-and-response, 28% duty chop vs 8th arp, and warm host + flute."""
    sr = 24000
    bpm = 124.0
    dur_s = 16.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    spb_f = round((60.0 / bpm) * sr)
    host = _write_groove(tmp_path / "host.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_pad=0.08)

    # 1. Beat-2 shifted 3+3+2 ([1.0b, 1.5b, 1.5b]).
    f15 = round(1.5 * spb_f)
    f10 = spb_f
    t15 = np.arange(f15, dtype=np.float64) / sr
    t10 = np.arange(f10, dtype=np.float64) / sr
    c15 = 0.28 * np.exp(-t15 / 0.12) * (np.sin(2.0 * math.pi * 440.0 * t15) + 0.5 * np.sin(2.0 * math.pi * 880.0 * t15))
    c10 = 0.28 * np.exp(-t10 / 0.12) * (np.sin(2.0 * math.pi * 440.0 * t10) + 0.5 * np.sin(2.0 * math.pi * 880.0 * t10))
    p_3o = _write_stereo_wav(tmp_path / "shifted_332.wav", np.tile(_xfade_concat([c10, c15, c15], xf=64), 8), sr=sr)
    res_3o = aural_layer_audit(host_path=str(host), layer_path=str(p_3o), bpm=bpm)
    assert res_3o["remix_guards"]["retrigger_332_detected"] is True
    assert res_3o["groove_disruption_detected"] is True

    # 2. Clean 2-beat bass / chord call-and-response does not trigger cross_section_splice_detected.
    cr = np.zeros(n, dtype=np.float64)
    b2 = 2 * spb_f
    for i in range(n // b2):
        i0, i1 = i * b2, min(n, (i + 1) * b2)
        tt = np.arange(i1 - i0, dtype=np.float64) / sr
        env = np.sin(math.pi * np.arange(i1 - i0, dtype=np.float64) / max(1, i1 - i0)) ** 0.5
        if i % 2 == 0:
            cr[i0:i1] = 0.20 * env * (np.sin(2.0 * math.pi * 130.81 * tt) + 0.5 * np.sin(2.0 * math.pi * 261.63 * tt))
        else:
            cr[i0:i1] = 0.16 * env * (
                np.sin(2.0 * math.pi * 329.63 * tt) + np.sin(2.0 * math.pi * 392.0 * tt) + np.sin(2.0 * math.pi * 523.25 * tt)
            ) / 3.0
    p_cr = _write_stereo_wav(tmp_path / "call_resp.wav", cr, sr=sr)
    res_cr = aural_layer_audit(host_path=str(host), layer_path=str(p_cr), bpm=bpm)
    assert res_cr["remix_guards"]["cross_section_splice_detected"] is False

    # 3. Hard 28% duty chop gate is detected, while clean 8th-note melodic arp is not.
    motif = 0.25 * (
        0.5 * np.sin(2.0 * math.pi * 329.63 * t)
        + 0.3 * np.sin(2.0 * math.pi * 523.25 * t)
        + 0.2 * np.sin(2.0 * math.pi * 783.99 * t)
    )
    gate28 = np.where(((t * (bpm / 60.0) * 2.0) % 1.0) < 0.28, 1.0, 0.01)
    p_28 = _write_stereo_wav(tmp_path / "chop_28.wav", motif * gate28, sr=sr)
    res_28 = aural_layer_audit(host_path=str(host), layer_path=str(p_28), bpm=bpm)
    assert res_28["tremolo_gating_detected"] is True
    assert res_28["remix_guard_passed"] is False

    arp = np.zeros(n, dtype=np.float64)
    notes = [261.63, 329.63, 392.0, 523.25, 392.0, 329.63, 261.63, 392.0]
    step = spb_f // 2
    for idx in range(n // step):
        i0, i1 = idx * step, min(n, (idx + 1) * step)
        tt = np.arange(i1 - i0, dtype=np.float64) / sr
        f_note = notes[idx % len(notes)]
        arp[i0:i1] = (
            0.20
            * np.minimum(1.0, tt / 0.008)
            * np.exp(-tt / 0.18)
            * (np.sin(2.0 * math.pi * f_note * tt) + 0.3 * np.sin(2.0 * math.pi * 2.0 * f_note * tt))
        )
    p_arp = _write_stereo_wav(tmp_path / "arp_8th.wav", arp, sr=sr)
    res_arp = aural_layer_audit(host_path=str(host), layer_path=str(p_arp), bpm=bpm)
    assert res_arp["tremolo_gating_detected"] is False
    assert res_arp["remix_guards"]["cross_section_splice_detected"] is False

    # 4. Warm kick+bass host + clean high flute does not false-trigger harmonic_shift_detected.
    warm_host = _write_groove(
        tmp_path / "warm_host.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_snare=0.0, amp_hat=0.0, amp_pad=0.0
    )
    flute = _write_stereo_wav(
        tmp_path / "flute.wav",
        0.04 * (np.sin(2.0 * math.pi * 2093.0 * t) + 0.5 * np.sin(2.0 * math.pi * 4186.0 * t)),
        sr=sr,
    )
    res_flute = aural_layer_audit(host_path=str(warm_host), layer_path=str(flute), bpm=bpm)
    assert res_flute["harmonic_shift_detected"] is False
    assert res_flute["remix_guards"]["register_clashes"]["high_register_clash"] is False
    assert res_flute["remix_guard_passed"] is True


def test_register_dilution_bypass_and_10ms_quadrature_stem(tmp_path):
    """Residual/excess-crowding guards catch mid/high dilution bypasses while 10 ms quadrature stem passes."""
    sr = 24000
    bpm = 124.0
    dur_s = 12.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    period = 60.0 / bpm

    kick_sig = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(sr, amp=0.65)
    for b in range(int(dur_s / period)):
        _place(kick_sig, kick, round(b * period * sr))

    # 1. High-band dilution bypass: host air + clashing 4435/5588 Hz layer.
    air_sig = 0.08 * (np.sin(2.0 * math.pi * 4186.0 * t) + np.sin(2.0 * math.pi * 5274.0 * t))
    air_clash = 0.08 * (np.sin(2.0 * math.pi * 4435.0 * t) + np.sin(2.0 * math.pi * 5588.0 * t))
    p_air_host = _write_stereo_wav(tmp_path / "air_host.wav", kick_sig + air_sig, sr=sr)
    p_air_dilute = _write_stereo_wav(tmp_path / "air_dilute.wav", air_sig + air_clash, sr=sr)
    res_high_dil = aural_layer_audit(host_path=str(p_air_host), layer_path=str(p_air_dilute), bpm=bpm)
    assert res_high_dil["high_crowding_db"] is not None and res_high_dil["high_crowding_db"] > 6.05
    assert res_high_dil["remix_guards"]["register_clashes"]["high_register_clash"] is True
    assert res_high_dil["register_clash_detected"] is True
    assert res_high_dil["remix_guard_passed"] is False

    # 2. Mid-band dilution bypass: host pad+kick + clashing 1200 Hz tone.
    pad_sig = sum((0.30 / 3.0) * np.sin(2.0 * math.pi * f * t) for f in CHORD_FREQS["C maj"])
    mid_host_sig = 0.3 * kick_sig + pad_sig
    p_mid_host = _write_stereo_wav(tmp_path / "mid_host.wav", mid_host_sig, sr=sr)
    p_mid_dilute = _write_stereo_wav(
        tmp_path / "mid_dilute.wav", mid_host_sig + 0.13 * np.sin(2.0 * math.pi * 1200.0 * t), sr=sr
    )
    res_mid_dil = aural_layer_audit(host_path=str(p_mid_host), layer_path=str(p_mid_dilute), bpm=bpm)
    assert res_mid_dil["mid_crowding_db"] > 6.05
    assert res_mid_dil["remix_guards"]["register_clashes"]["mid_register_clash"] is True
    assert res_mid_dil["register_clash_detected"] is True
    assert res_mid_dil["remix_guard_passed"] is False

    # 3. 10 ms shifted identical bright stem (90-deg quadrature at 4125 Hz) remains aligned and passes.
    quad_sig = kick_sig + 0.08 * (np.sin(2.0 * math.pi * 4125.0 * t) + np.sin(2.0 * math.pi * 5225.0 * t))
    sh10 = round(0.010 * sr)
    quad_lag = np.concatenate([np.zeros(sh10, dtype=np.float64), quad_sig[:-sh10]])
    p_qh = _write_stereo_wav(tmp_path / "quad_host.wav", quad_sig, sr=sr)
    p_ql = _write_stereo_wav(tmp_path / "quad_10ms.wav", quad_lag, sr=sr)
    res_quad = aural_layer_audit(host_path=str(p_qh), layer_path=str(p_ql), bpm=bpm)
    assert res_quad["phase_locked"] is True
    assert res_quad["remix_guards"]["register_clashes"]["high_register_clash"] is False
    assert res_quad["register_clash_detected"] is False
    assert res_quad["remix_guard_passed"] is True


def test_kick_stutter_full_burst_and_warm_mid_host_clean_flute(tmp_path):
    """Kick-containing 1b stutters are caught and warm midrange host + clean in-key flute passes."""
    sr = 24000
    bpm = 124.0
    dur_s = 16.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    spb_f = round((60.0 / bpm) * sr)

    warm_host = _write_groove(
        tmp_path / "warm_mid_host.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_snare=0.0, amp_hat=0.0, amp_pad=0.18
    )

    # 1. Kick + 440 Hz 1-beat stutter (full loop and 4-beat burst).
    kick = _synth_kick(sr, amp=0.65)
    t1 = np.arange(spb_f, dtype=np.float64) / sr
    k_stut_cell = 0.22 * (0.6 + 0.4 * np.exp(-t1 / 0.14)) * np.sin(2.0 * math.pi * 440.0 * t1)
    k_stut_cell[: len(kick)] += kick
    p_ks_full = _write_stereo_wav(tmp_path / "k_stut_full.wav", _xfade_concat([k_stut_cell] * 32, xf=96), sr=sr)
    res_ks_full = aural_layer_audit(host_path=str(warm_host), layer_path=str(p_ks_full), bpm=bpm)
    assert res_ks_full["remix_guards"]["stutter_repetition_detected"] is True
    assert res_ks_full["groove_disruption_detected"] is True
    assert res_ks_full["remix_guard_passed"] is False

    burst_chunks = []
    for i in range(32):
        if 8 <= i < 12:
            burst_chunks.append(k_stut_cell)
        else:
            ti = np.arange(spb_f, dtype=np.float64) / sr
            ch = 0.18 * np.sin(2.0 * math.pi * (220.0 + 40.0 * (i % 4)) * ti + 0.7 * (i % 3))
            ch[: len(kick)] += kick
            burst_chunks.append(ch)
    p_ks_burst = _write_stereo_wav(tmp_path / "k_stut_burst.wav", _xfade_concat(burst_chunks, xf=96), sr=sr)
    res_ks_burst = aural_layer_audit(host_path=str(warm_host), layer_path=str(p_ks_burst), bpm=bpm)
    assert res_ks_burst["remix_guards"]["stutter_repetition_detected"] is True
    assert res_ks_burst["groove_disruption_detected"] is True
    assert res_ks_burst["remix_guard_passed"] is False

    # 2. Warm midrange host (amp_pad=0.18) + clean in-key C7+C8 flute does not trigger Guard C.
    flute = _write_stereo_wav(
        tmp_path / "clean_flute.wav",
        0.05 * (np.sin(2.0 * math.pi * 2093.0 * t) + 0.5 * np.sin(2.0 * math.pi * 4186.0 * t)),
        sr=sr,
    )
    res_flute = aural_layer_audit(host_path=str(warm_host), layer_path=str(flute), bpm=bpm)
    assert res_flute["harmonic_shift_detected"] is False
    assert res_flute["remix_guards"]["register_clashes"]["high_register_clash"] is False
    assert res_flute["remix_guard_passed"] is True


def test_09_oct_splice_caught_and_clean_8th_pluck_vs_saw_chop(tmp_path):
    """0.9-octave 2b+2b cross-section splice is caught; clean 8th pluck passes while 28% saw chop fails."""
    sr = 24000
    bpm = 124.0
    dur_s = 16.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    spb_f = round((60.0 / bpm) * sr)
    host = _write_groove(tmp_path / "host.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_pad=0.08)

    # 1. Alternating 2b+2b C4+G4 vs B4+F#5 (~0.92 octaves).
    t2 = np.arange(2 * spb_f, dtype=np.float64) / sr
    sec_a = 0.25 * (np.sin(2.0 * math.pi * 261.63 * t2) + np.sin(2.0 * math.pi * 392.00 * t2))
    sec_b = 0.25 * (np.sin(2.0 * math.pi * 493.88 * t2) + np.sin(2.0 * math.pi * 739.99 * t2))
    p_09 = _write_stereo_wav(
        tmp_path / "splice_09oct.wav", _xfade_concat([sec_a if i % 2 == 0 else sec_b for i in range(16)], xf=96), sr=sr
    )
    res_09 = aural_layer_audit(host_path=str(host), layer_path=str(p_09), bpm=bpm)
    assert res_09["remix_guards"]["cross_section_splice_detected"] is True
    assert res_09["groove_disruption_detected"] is True
    assert res_09["remix_guard_passed"] is False

    # 2. Clean 8th-note single-note synth pluck (8 ms attack, 140 ms decay) passes Guard A & Guard B.
    pluck8 = np.zeros(n, dtype=np.float64)
    step = spb_f // 2
    for idx in range(n // step):
        i0, i1 = idx * step, min(n, (idx + 1) * step)
        tt = np.arange(i1 - i0, dtype=np.float64) / sr
        pluck8[i0:i1] = (
            0.10 * np.minimum(1.0, tt / 0.008) * np.exp(-tt / 0.14) * np.sin(2.0 * math.pi * 329.63 * tt)
        )
    p_pluck8 = _write_stereo_wav(tmp_path / "pluck_8th.wav", pluck8, sr=sr)
    res_pluck8 = aural_layer_audit(host_path=str(host), layer_path=str(p_pluck8), bpm=bpm)
    assert res_pluck8["remix_guards"]["stutter_repetition_detected"] is False
    assert res_pluck8["tremolo_gating_detected"] is False
    assert res_pluck8["remix_guard_passed"] is True

    # 3. 28% duty chop on sawtooth still fails Guard B.
    saw = 0.18 * sum((1.0 / k) * np.sin(2.0 * math.pi * k * 220.0 * t) for k in range(1, 7))
    gate28 = np.where(((t * (bpm / 60.0) * 2.0) % 1.0) < 0.28, 1.0, 0.01)
    p_saw28 = _write_stereo_wav(tmp_path / "saw_chop28.wav", saw * gate28, sr=sr)
    res_saw28 = aural_layer_audit(host_path=str(host), layer_path=str(p_saw28), bpm=bpm)
    assert res_saw28["tremolo_gating_detected"] is True
    assert res_saw28["remix_guard_passed"] is False


def _synth_kick_sweep(sr: int, f_hi: float, f_lo: float = 55.0, amp: float = 0.68) -> np.ndarray:
    n = max(1, round(sr * 0.08))
    t = np.arange(n, dtype=np.float64) / sr
    freq = f_lo + (f_hi - f_lo) * np.exp(-t / 0.016)
    phase = 2.0 * math.pi * np.cumsum(freq) / sr
    env = np.exp(-t / 0.030) * np.minimum(1.0, t / 0.0015)
    return amp * env * np.sin(phase)


def test_punchy_180_260_520hz_kicks_self_audit_and_5ms_16th_pluck_pass(tmp_path):
    """Clean 180/260/520 Hz punchy kicks (including self-audit) and 5 ms 16th-note plucks pass Guard A.2 & B."""
    sr = 24000
    bpm = 124.0
    dur_s = 16.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    spb_f = round((60.0 / bpm) * sr)
    period = 60.0 / bpm
    host = _write_groove(tmp_path / "host.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_pad=0.08)

    pad = sum((0.03 / 3.0) * np.sin(2.0 * math.pi * f * t) for f in CHORD_FREQS["C maj"])
    for f_hi in (180.0, 260.0, 520.0):
        sig = pad.copy()
        kh = _synth_kick_sweep(sr, f_hi=f_hi)
        for b in range(int(dur_s / period)):
            _place(sig, kh, round(b * period * sr))
        p_k = _write_stereo_wav(tmp_path / f"clean_k_{int(f_hi)}.wav", sig, sr=sr)
        for hp in (host, p_k):
            res = aural_layer_audit(host_path=str(hp), layer_path=str(p_k), bpm=bpm)
            assert res["remix_guards"]["stutter_repetition_detected"] is False
            assert res["remix_guards"]["seam_accel_spikes"] == 0
            assert res["remix_guard_passed"] is True

    step = spb_f // 4
    pluck16 = np.zeros(n, dtype=np.float64)
    for idx in range(n // step):
        i0, i1 = idx * step, min(n, (idx + 1) * step)
        tt = np.arange(i1 - i0, dtype=np.float64) / sr
        pluck16[i0:i1] = (
            0.12 * np.minimum(1.0, tt / 0.005) * np.exp(-tt / 0.055) * np.sin(2.0 * math.pi * 329.63 * tt)
        )
    p_pl16 = _write_stereo_wav(tmp_path / "pluck_16th_5ms.wav", pluck16, sr=sr)
    res_pl16 = aural_layer_audit(host_path=str(host), layer_path=str(p_pl16), bpm=bpm)
    assert res_pl16["remix_guards"]["stutter_repetition_detected"] is False
    assert res_pl16["tremolo_gating_detected"] is False
    assert res_pl16["remix_guard_passed"] is True


def test_steady_rms_085_kick_stutters_and_fade_seam_stutters_caught(tmp_path):
    """Steady-RMS/0.85 kick stutters and 2-8 ms DAW de-click fade-seam stutters (kick & non-kick) are caught."""
    sr = 24000
    bpm = 124.0
    dur_s = 16.0
    spb_f = round((60.0 / bpm) * sr)
    host = _write_groove(tmp_path / "host.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_pad=0.08)

    t1 = np.arange(spb_f, dtype=np.float64) / sr
    kick = _synth_kick(sr, amp=0.68)

    st_raw = 0.20 * np.sin(2.0 * math.pi * 440.0 * t1)
    st_raw[: len(kick)] += kick
    mild_085 = 0.20 * np.exp(-t1 / ((len(t1) / sr) * 6.1)) * np.sin(2.0 * math.pi * 440.0 * t1)
    mild_085[: len(kick)] += kick

    def _apply_fade(cell: np.ndarray, ms: float) -> np.ndarray:
        out = cell.copy()
        fn = max(2, round(ms * 0.001 * sr))
        w = np.linspace(0.0, 1.0, fn)
        out[:fn] *= w
        out[-fn:] *= w[::-1]
        return out

    stut_nk = 0.22 * (0.6 + 0.4 * np.exp(-t1 / 0.14)) * (
        np.sin(2.0 * math.pi * 329.63 * t1) + 0.7 * np.sin(2.0 * math.pi * 523.25 * t1)
    )
    stut_k = stut_nk.copy()
    stut_k[: len(kick)] += kick

    cases = [
        ("st_raw", np.tile(st_raw, 32), bpm),
        ("mild_085", np.tile(mild_085, 32), bpm),
        ("fade_nk_2ms", np.tile(_apply_fade(stut_nk, 2.0), 32), bpm),
        ("fade_nk_8ms", np.tile(_apply_fade(stut_nk, 8.0), 32), bpm),
        ("fade_k_2ms", np.tile(_apply_fade(stut_k, 2.0), 32), bpm),
        ("fade_k_8ms_drift", np.tile(_apply_fade(stut_k, 8.0), 32), 124.5),
    ]
    for tag, sig, bpm_arg in cases:
        p_c = _write_stereo_wav(tmp_path / f"{tag}.wav", sig, sr=sr)
        res = aural_layer_audit(host_path=str(host), layer_path=str(p_c), bpm=bpm_arg)
        assert res["remix_guards"]["stutter_repetition_detected"] is True, tag
        assert res["groove_disruption_detected"] is True, tag
        assert res["remix_guard_passed"] is False, tag


def test_sync_minimal_sidechain_passes_and_f4_sawtooth_tremolo_caught(tmp_path):
    """520 Hz kick + quarter-note sidechain pad passes Guard B while downward-sawtooth tremolo gate is caught."""
    sr = 24000
    bpm = 124.0
    dur_s = 16.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    period = 60.0 / bpm
    host = _write_groove(tmp_path / "host.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_pad=0.08)

    k520 = np.zeros(n, dtype=np.float64)
    kh520 = _synth_kick_sweep(sr, f_hi=520.0)
    for b in range(int(dur_s / period)):
        _place(k520, kh520, round(b * period * sr))
    pump = 0.10 + 0.90 * (0.5 * (1.0 - np.cos(2.0 * math.pi * (bpm / 60.0) * t)))
    cmaj_unit = sum(np.sin(2.0 * math.pi * f * t) for f in CHORD_FREQS["C maj"]) / 3.0
    for amp_p in (0.03, 0.12):
        p_sm = _write_stereo_wav(tmp_path / f"sync_min_{amp_p}.wav", k520 + amp_p * pump * cmaj_unit, sr=sr)
        res_sm = aural_layer_audit(host_path=str(host), layer_path=str(p_sm), bpm=bpm)
        assert res_sm["tremolo_gating_detected"] is False
        assert res_sm["remix_guard_passed"] is True

    motif = 0.25 * (
        0.5 * np.sin(2.0 * math.pi * 329.63 * t)
        + 0.3 * np.sin(2.0 * math.pi * 523.25 * t)
        + 0.2 * np.sin(2.0 * math.pi * 783.99 * t)
    )
    phase8 = (t * (bpm / 60.0) * 2.0) % 1.0
    exp_trem = 0.25 + 0.75 * np.exp(-phase8 / 0.18)  # 12 dB downward-sawtooth LFO gate
    p_f4 = _write_stereo_wav(tmp_path / "f4_saw_exp_trem.wav", motif * exp_trem, sr=sr)
    res_f4 = aural_layer_audit(host_path=str(host), layer_path=str(p_f4), bpm=bpm)
    assert res_f4["tremolo_gating_detected"] is True
    assert res_f4["remix_guard_passed"] is False


def test_scale_invariant_resid_frac_quiet_dilution_vs_loud_tiny_bleed(tmp_path):
    """Scale-invariant resid_frac <= 0.12 catches -35 dBFS high dilution while passing -14 dBFS 1.3% bleed."""
    sr = 24000
    bpm = 124.0
    dur_s = 12.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    period = 60.0 / bpm

    kick_sig = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(sr, amp=0.65)
    for b in range(int(dur_s / period)):
        _place(kick_sig, kick, round(b * period * sr))

    # Quiet -35 dBFS high-band dilution (~57-60% orthogonal clash).
    qh_sig = 0.02 * (np.sin(2.0 * math.pi * 4186.0 * t) + np.sin(2.0 * math.pi * 5274.0 * t))
    qh_clash = 0.02 * (np.sin(2.0 * math.pi * 4435.0 * t) + np.sin(2.0 * math.pi * 5588.0 * t))
    p_qh_h = _write_stereo_wav(tmp_path / "qh_host.wav", kick_sig + qh_sig, sr=sr)
    p_qh_l = _write_stereo_wav(tmp_path / "qh_dilute.wav", qh_sig + qh_clash, sr=sr)
    res_qh = aural_layer_audit(host_path=str(p_qh_h), layer_path=str(p_qh_l), bpm=bpm)
    assert res_qh["host_high_dbfs"] is not None and res_qh["host_high_dbfs"] < -34.0
    assert res_qh["remix_guards"]["register_clashes"]["high_register_clash"] is True
    assert res_qh["register_clash_detected"] is True
    assert res_qh["remix_guard_passed"] is False

    # Loud -14 dBFS mid stem with ~1.3% bleed energy passes mid_register_clash.
    loud_mid = sum(0.26 * np.sin(2.0 * math.pi * f * t) for f in CHORD_FREQS["C maj"])
    p_lm_h = _write_stereo_wav(tmp_path / "lm_host.wav", loud_mid, sr=sr)
    p_lm_l = _write_stereo_wav(tmp_path / "lm_bleed.wav", loud_mid + 0.028 * np.sin(2.0 * math.pi * 1200.0 * t), sr=sr)
    res_lm = aural_layer_audit(host_path=str(p_lm_h), layer_path=str(p_lm_l), bpm=bpm)
    assert res_lm["host_mid_dbfs"] >= -16.0
    assert res_lm["remix_guards"]["register_clashes"]["mid_register_clash"] is False
    assert res_lm["register_clash_detected"] is False
    assert res_lm["remix_guard_passed"] is True


def test_guard_c_clean_flutes_and_3note_triads_vs_octave_mirror_and_dense_shimmer(tmp_path):
    """Clean high flutes and 3-note triads pass Guard C while +12st octave mirrors and dense shimmer fail."""
    sr = 24000
    bpm = 124.0
    dur_s = 16.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr

    warm_host = _write_groove(
        tmp_path / "warm_host.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_snare=0.0, amp_hat=0.0, amp_pad=0.18
    )
    hot_host = _write_groove(
        tmp_path / "hot_host.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_snare=0.0, amp_hat=0.0, amp_pad=0.40
    )

    clean_layers = [
        ("flute_c7", 0.10 * (np.sin(2.0 * math.pi * 2093.0 * t) + 0.5 * np.sin(2.0 * math.pi * 4186.0 * t))),
        ("flute_e7", 0.055 * (np.sin(2.0 * math.pi * 2637.02 * t) + 0.5 * np.sin(2.0 * math.pi * 5274.04 * t))),
        (
            "glock_triad",
            0.025
            * (
                np.sin(2.0 * math.pi * 2093.0 * t)
                + np.sin(2.0 * math.pi * 2637.02 * t)
                + np.sin(2.0 * math.pi * 3135.96 * t)
            ),
        ),
    ]
    for tag, sig in clean_layers:
        p_cl = _write_stereo_wav(tmp_path / f"{tag}.wav", sig, sr=sr)
        res = aural_layer_audit(host_path=str(warm_host), layer_path=str(p_cl), bpm=bpm)
        assert res["harmonic_shift_detected"] is False, tag
        assert res["remix_guards"]["register_clashes"]["high_register_clash"] is False, tag
        assert res["remix_guard_passed"] is True, tag

    # +12st octave mirror of midrange C4-E4-G4 over warm host.
    shim_12 = 0.06 * sum(np.sin(2.0 * math.pi * (2.0 * f) * t) for f in CHORD_FREQS["C maj"])
    p_s12 = _write_stereo_wav(tmp_path / "shim_real12.wav", shim_12, sr=sr)
    res_s12 = aural_layer_audit(host_path=str(warm_host), layer_path=str(p_s12), bpm=bpm)
    assert res_s12["harmonic_shift_detected"] is True
    assert res_s12["remix_guards"]["register_clashes"]["high_register_clash"] is True
    assert res_s12["register_clash_detected"] is True
    assert res_s12["remix_guard_passed"] is False

    # Dense 4-peak upper shimmer over hot host.
    shim_dense = 0.06 * (
        np.sin(2.0 * math.pi * 1567.98 * t)
        + np.sin(2.0 * math.pi * 2093.00 * t)
        + np.sin(2.0 * math.pi * 2637.02 * t)
        + np.sin(2.0 * math.pi * 3135.96 * t)
    )
    p_sd = _write_stereo_wav(tmp_path / "shim_dense_hot.wav", shim_dense, sr=sr)
    res_sd = aural_layer_audit(host_path=str(hot_host), layer_path=str(p_sd), bpm=bpm)
    assert res_sd["harmonic_shift_detected"] is True
    assert res_sd["remix_guards"]["register_clashes"]["high_register_clash"] is True
    assert res_sd["register_clash_detected"] is True
    assert res_sd["remix_guard_passed"] is False


def test_guard_c_sr_invariance_and_octave_mirror_with_host_bassline(tmp_path):
    """Guard C catches 4-peak upper shimmer identically at 24/44.1/48 kHz and catches +12st shimmer over a 130.81 Hz host bassline."""
    bpm = 124.0
    for sr_c in (24000, 44100, 48000):
        dur_c = 12.0
        tc = np.arange(round(dur_c * sr_c), dtype=np.float64) / sr_c
        host_c = _write_groove(
            tmp_path / f"host_{sr_c}.wav", bpm=bpm, dur_s=dur_c, sr=sr_c, amp_snare=0.0, amp_hat=0.0, amp_pad=0.18
        )
        shimmer = 0.04 * sum(np.sin(2.0 * math.pi * f * tc) for f in (2700.0, 2850.0, 3000.0, 3150.0))
        layer_c = _write_stereo_wav(tmp_path / f"shim_{sr_c}.wav", shimmer, sr=sr_c)
        res = aural_layer_audit(host_path=str(host_c), layer_path=str(layer_c), bpm=bpm)
        assert res["harmonic_shift_detected"] is True, sr_c
        assert res["remix_guards"]["register_clashes"]["high_register_clash"] is True, sr_c
        assert res["remix_guard_passed"] is False, sr_c

    sr24 = 24000
    dur12 = 12.0
    n12 = round(dur12 * sr24)
    t12 = np.arange(n12, dtype=np.float64) / sr24
    bass_sig = 0.30 * np.sin(2.0 * math.pi * 130.81 * t12)
    pad_sig = sum((0.18 / 3.0) * np.sin(2.0 * math.pi * f * t12) for f in CHORD_FREQS["C maj"])
    kick_sig = np.zeros(n12, dtype=np.float64)
    kick = _synth_kick(sr24, amp=0.68)
    cur = 0.0
    while cur + 0.05 < dur12:
        _place(kick_sig, kick, round(cur * sr24))
        cur += 60.0 / bpm
    host_bass = _write_stereo_wav(tmp_path / "host_bass.wav", kick_sig + pad_sig + bass_sig, sr=sr24)
    shim_c5 = _write_stereo_wav(
        tmp_path / "shim_c5_bass.wav",
        0.06 * sum(np.sin(2.0 * math.pi * (2.0 * f) * t12) for f in CHORD_FREQS["C maj"]),
        sr=sr24,
    )
    res_bass = aural_layer_audit(host_path=str(host_bass), layer_path=str(shim_c5), bpm=bpm)
    assert res_bass["harmonic_shift_detected"] is True
    assert res_bass["register_clash_detected"] is True
    assert res_bass["remix_guard_passed"] is False


def test_guard_b_120bpm_tremolo_caught_while_clean_plucks_pass(tmp_path):
    """Guard B catches 12 dB downward-sawtooth LFO tremolo at 120 BPM (440/660/880 Hz) while clean plucks still pass."""
    sr = 24000
    bpm = 120.0
    dur_s = 16.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    host = _write_groove(tmp_path / "h120.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_pad=0.18)

    phase8 = (t * (bpm / 60.0) * 2.0) % 1.0
    carrier = 0.08 * (np.sin(2.0 * math.pi * 440.0 * t) + np.sin(2.0 * math.pi * 660.0 * t) + np.sin(2.0 * math.pi * 880.0 * t)) / 3.0
    for tau in (0.18, 0.25):
        gate = 0.25 + 0.75 * np.exp(-phase8 / tau)
        p_tr = _write_stereo_wav(tmp_path / f"trem120_{tau}.wav", carrier * gate, sr=sr)
        res = aural_layer_audit(host_path=str(host), layer_path=str(p_tr), bpm=bpm)
        assert res["tremolo_gating_detected"] is True, tau
        assert res["remix_guard_passed"] is False, tau

    spb = round((60.0 / bpm) * sr)
    step = spb // 2
    pluck_120 = np.zeros(n, dtype=np.float64)
    for idx in range(n // step):
        i0, i1 = idx * step, min(n, (idx + 1) * step)
        tt = np.arange(i1 - i0, dtype=np.float64) / sr
        pluck_120[i0:i1] = 0.12 * np.minimum(1.0, tt / 0.008) * np.exp(-tt / 0.060) * np.sin(2.0 * math.pi * 329.63 * tt)
    p_ok = _write_stereo_wav(tmp_path / "pluck120_60ms.wav", pluck_120, sr=sr)
    res_ok = aural_layer_audit(host_path=str(host), layer_path=str(p_ok), bpm=bpm)
    assert res_ok["tremolo_gating_detected"] is False
    assert res_ok["remix_guard_passed"] is True


def test_guard_a2_stationary_tone_legato_call_resp_and_guard_d_polyrhythm(tmp_path):
    """Continuous harmonic leads, legato 15 ms-xfaded call-and-response, and 120 BPM dotted-8th polyrhythms pass."""
    sr = 24000
    dur_s = 16.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr

    host124 = _write_groove(tmp_path / "h124.wav", bpm=124.0, dur_s=dur_s, sr=sr, amp_pad=0.18)

    # 1. Continuous unedited 880 Hz (k=2..6) harmonic lead yields 0 seam_accel_spikes.
    saw_a5 = _write_stereo_wav(
        tmp_path / "saw_a5.wav",
        0.08 * sum((1.0 / k) * np.sin(2.0 * math.pi * k * 880.0 * t) for k in range(2, 7)),
        sr=sr,
    )
    res_saw = aural_layer_audit(host_path=str(host124), layer_path=str(saw_a5), bpm=124.0)
    assert res_saw["remix_guards"]["seam_accel_spikes"] == 0
    assert res_saw["groove_disruption_detected"] is False
    assert res_saw["remix_guard_passed"] is True

    # 2. Clean 15 ms-crossfaded 2-beat legato call-and-response passes Stage 1 while 25 ms fade-dip splices still fail.
    spb24 = round((60.0 / 124.0) * sr)
    b2 = 2 * spb24
    sig_a = 0.20 * (np.sin(2.0 * math.pi * 164.81 * t) + np.sin(2.0 * math.pi * 261.63 * t))
    sig_b = 0.20 * (np.sin(2.0 * math.pi * 523.25 * t) + np.sin(2.0 * math.pi * 659.25 * t))
    xf15 = round(0.015 * sr)
    cr15 = np.zeros_like(t)
    for i in range(n // b2):
        i0, i1 = i * b2, min(n, (i + 1) * b2)
        h = xf15 // 2
        s0, s1 = max(0, i0 - h), min(n, i1 + h)
        w = np.ones(s1 - s0, dtype=np.float64)
        if i > 0 and len(w) >= xf15:
            w[:xf15] = np.sin(0.5 * math.pi * np.linspace(0.0, 1.0, xf15))
        if i < (n // b2 - 1) and len(w) >= xf15:
            w[-xf15:] = np.cos(0.5 * math.pi * np.linspace(0.0, 1.0, xf15))
        cr15[s0:s1] += (sig_a if i % 2 == 0 else sig_b)[s0:s1] * w
    res_cr = aural_layer_audit(
        host_path=str(host124), layer_path=str(_write_stereo_wav(tmp_path / "cr15.wav", cr15, sr=sr)), bpm=124.0
    )
    assert res_cr["remix_guards"]["cross_section_splice_detected"] is False
    assert res_cr["remix_guard_passed"] is True

    t2 = np.arange(b2, dtype=np.float64) / sr
    sp_a = 0.25 * (np.sin(2.0 * math.pi * 130.81 * t2) + np.sin(2.0 * math.pi * 261.63 * t2))
    sp_b = 0.25 * (np.sin(2.0 * math.pi * 1174.66 * t2) + np.sin(2.0 * math.pi * 2349.32 * t2))
    fn = round(0.0125 * sr)
    w_dip = np.ones(b2, dtype=np.float64)
    w_dip[:fn] = np.linspace(0.0, 1.0, fn)
    w_dip[-fn:] = np.linspace(1.0, 0.0, fn)
    res_dip = aural_layer_audit(
        host_path=str(host124),
        layer_path=str(_write_stereo_wav(tmp_path / "dip25.wav", np.concatenate([(sp_a if i % 2 == 0 else sp_b) * w_dip for i in range(16)]), sr=sr)),
        bpm=124.0,
    )
    assert res_dip["remix_guards"]["cross_section_splice_detected"] is True
    assert res_dip["remix_guard_passed"] is False

    # 3. 120 BPM kick + dotted-8th (0.375 s) hat polyrhythm passes Guard D while 132 vs 176 BPM fold still fails.
    host120 = _write_groove(tmp_path / "h120.wav", bpm=120.0, dur_s=dur_s, sr=sr, amp_pad=0.18)
    poly = np.zeros(n, dtype=np.float64)
    kick_poly = _synth_kick(sr, amp=0.30)
    hat_poly = _synth_hat(sr, amp=0.50)
    cur = 0.0
    while cur + 0.05 < dur_s:
        _place(poly, kick_poly, round(cur * sr))
        cur += 0.5
    cur = 0.0
    while cur + 0.05 < dur_s:
        _place(poly, hat_poly, round(cur * sr))
        cur += 0.375
    res_poly = aural_layer_audit(
        host_path=str(host120), layer_path=str(_write_stereo_wav(tmp_path / "poly120.wav", poly, sr=sr)), bpm=120.0
    )
    assert res_poly["unaligned_bpm_fold"] is False
    assert res_poly["remix_guard_passed"] is True

    host132 = _write_groove(tmp_path / "h132.wav", bpm=132.0, dur_s=dur_s, sr=sr, amp_pad=0.0)
    layer176 = _write_groove(tmp_path / "l176.wav", bpm=176.0, dur_s=dur_s, sr=sr, amp_pad=0.0)
    res_132 = aural_layer_audit(host_path=str(host132), layer_path=str(layer176), bpm=132.0)
    assert res_132["unaligned_bpm_fold"] is True
    assert res_132["remix_guards"]["bpm_fold"]["fold_relation"] == "4:3"
    assert res_132["remix_guard_passed"] is False


def test_guard_b_deep_fast_tremolo_vs_clean_40ms_60ms_plucks_and_guard_d_3_4_hats(tmp_path):
    """Guard B catches >=15 dB and tau=0.08 sawtooth tremolos while clean tau=40/60 ms plucks pass; Guard D catches 124 vs 93 BPM 16th-hat 3:4 fold."""
    sr = 24000
    bpm = 120.0
    dur_s = 16.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    host120 = _write_groove(tmp_path / "h120.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_pad=0.18)

    phase8 = (t * (bpm / 60.0) * 2.0) % 1.0
    carrier = 0.08 * (
        np.sin(2.0 * math.pi * 440.0 * t)
        + np.sin(2.0 * math.pi * 660.0 * t)
        + np.sin(2.0 * math.pi * 880.0 * t)
    ) / 3.0
    for fl, tau in ((0.15, 0.18), (0.05, 0.18), (0.15, 0.08), (0.05, 0.08)):
        gate = fl + (1.0 - fl) * np.exp(-phase8 / tau)
        p_tr = _write_stereo_wav(tmp_path / f"trem120_fl{fl}_tau{tau}.wav", carrier * gate, sr=sr)
        res_tr = aural_layer_audit(host_path=str(host120), layer_path=str(p_tr), bpm=bpm)
        assert res_tr["tremolo_gating_detected"] is True, (fl, tau)
        assert res_tr["remix_guard_passed"] is False, (fl, tau)

    spb = round((60.0 / bpm) * sr)
    step = spb // 2
    for tau_p in (0.040, 0.060):
        pluck = np.zeros(n, dtype=np.float64)
        for idx in range(n // step):
            i0, i1 = idx * step, min(n, (idx + 1) * step)
            tt = np.arange(i1 - i0, dtype=np.float64) / sr
            pluck[i0:i1] = 0.12 * np.minimum(1.0, tt / 0.008) * np.exp(-tt / tau_p) * np.sin(2.0 * math.pi * 329.63 * tt)
        p_ok = _write_stereo_wav(tmp_path / f"pluck120_{int(tau_p * 1000)}ms.wav", pluck, sr=sr)
        res_ok = aural_layer_audit(host_path=str(host120), layer_path=str(p_ok), bpm=bpm)
        assert res_ok["tremolo_gating_detected"] is False, tau_p
        assert res_ok["remix_guard_passed"] is True, tau_p

    # Guard D: 124 vs 93 BPM 3:4 groove with 16th-note hats (372 hits/min = 3*124).
    host124 = _write_groove(tmp_path / "h124.wav", bpm=124.0, dur_s=dur_s, sr=sr, amp_pad=0.0)
    layer93 = np.zeros(n, dtype=np.float64)
    kick93 = _synth_kick(sr, amp=0.68)
    snare93 = _synth_snare(sr, amp=0.40)
    hat93 = _synth_hat(sr, amp=0.20)
    p93 = 60.0 / 93.0
    cur = 0.0
    b93 = 0
    while cur + 0.05 < dur_s:
        _place(layer93, kick93, round(cur * sr))
        if b93 % 2 == 1:
            _place(layer93, snare93, round(cur * sr))
        for sub in (0.25, 0.50, 0.75):
            _place(layer93, hat93, round((cur + sub * p93) * sr))
        cur += p93
        b93 += 1
    p_l93 = _write_stereo_wav(tmp_path / "l93_16th.wav", layer93, sr=sr)
    res_93 = aural_layer_audit(host_path=str(host124), layer_path=str(p_l93), bpm=124.0)
    assert res_93["unaligned_bpm_fold"] is True
    assert res_93["remix_guards"]["bpm_fold"]["fold_relation"] == "3:4"
    assert res_93["remix_guard_passed"] is False


def test_guard_a2_3oct_splice_vs_call_resp_and_partial_window_stutters(tmp_path):
    """Guard A.2 catches +3 oct 2b+2b 15 ms-xfaded splice and off-beat/burst stutters while passing smooth call-and-response and clean off-beat kicks."""
    sr = 24000
    bpm = 124.0
    dur_s = 18.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    spb24 = round((60.0 / bpm) * sr)
    b2 = 2 * spb24
    host = _write_groove(tmp_path / "h124.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_pad=0.08)

    def _legato_2b2b(f_a: tuple[float, float], f_b: tuple[float, float], amp: float = 0.20) -> np.ndarray:
        sig_a = amp * (np.sin(2.0 * math.pi * f_a[0] * t) + np.sin(2.0 * math.pi * f_a[1] * t))
        sig_b = amp * (np.sin(2.0 * math.pi * f_b[0] * t) + np.sin(2.0 * math.pi * f_b[1] * t))
        xf15 = round(0.015 * sr)
        out = np.zeros_like(t)
        for i in range(n // b2):
            i0, i1 = i * b2, min(n, (i + 1) * b2)
            h = xf15 // 2
            s0, s1 = max(0, i0 - h), min(n, i1 + h)
            w = np.ones(s1 - s0, dtype=np.float64)
            if i > 0 and len(w) >= xf15:
                w[:xf15] = np.sin(0.5 * math.pi * np.linspace(0.0, 1.0, xf15))
            if i < (n // b2 - 1) and len(w) >= xf15:
                w[-xf15:] = np.cos(0.5 * math.pi * np.linspace(0.0, 1.0, xf15))
            out[s0:s1] += (sig_a if i % 2 == 0 else sig_b)[s0:s1] * w
        return out

    # +3 oct (C3+G3 <-> C6+G6) 15 ms-xfaded 2b+2b splice caught; E3+C4 <-> C5+E5 passes.
    p_3oct = _write_stereo_wav(
        tmp_path / "splice_3oct.wav", _legato_2b2b((130.81, 196.00), (1046.50, 1567.98)), sr=sr
    )
    res_3oct = aural_layer_audit(host_path=str(host), layer_path=str(p_3oct), bpm=bpm)
    assert res_3oct["remix_guards"]["cross_section_splice_detected"] is True
    assert res_3oct["groove_disruption_detected"] is True
    assert res_3oct["remix_guard_passed"] is False

    p_cr = _write_stereo_wav(
        tmp_path / "cr_smooth.wav", _legato_2b2b((164.81, 261.63), (523.25, 659.25)), sr=sr
    )
    res_cr = aural_layer_audit(host_path=str(host), layer_path=str(p_cr), bpm=bpm)
    assert res_cr["remix_guards"]["cross_section_splice_detected"] is False
    assert res_cr["remix_guard_passed"] is True

    # Stage 2 off-beat partial-window stutters (start_sec=0.24 and [5.0, 11.0] burst) vs clean 260 Hz kick at start_sec=0.24.
    t1 = np.arange(spb24, dtype=np.float64) / sr
    stut_cell = 0.22 * (0.6 + 0.4 * np.exp(-t1 / 0.14)) * (
        np.sin(2.0 * math.pi * 329.63 * t1) + 0.7 * np.sin(2.0 * math.pi * 523.25 * t1)
    )
    stut_full_p = _write_stereo_wav(tmp_path / "stut_offbeat.wav", _xfade_concat([stut_cell] * 38, xf=96), sr=sr)
    res_off = aural_layer_audit(host_path=str(host), layer_path=str(stut_full_p), bpm=bpm, start_sec=0.24, end_sec=16.24)
    assert res_off["remix_guards"]["stutter_repetition_detected"] is True
    assert res_off["groove_disruption_detected"] is True
    assert res_off["remix_guard_passed"] is False

    # 4-beat stutter burst surrounded by offbeat hats inside [5.0, 11.0].
    hat = _synth_hat(sr, amp=0.28)
    burst_chunks = []
    for i in range(38):
        if 12 <= i < 16:
            burst_chunks.append(stut_cell)
        else:
            ti = np.arange(spb24, dtype=np.float64) / sr
            ch = 0.16 * np.sin(2.0 * math.pi * (220.0 + 40.0 * (i % 4)) * ti + 0.7 * (i % 3))
            _place(ch, hat, round(0.5 * spb24))
            burst_chunks.append(ch)
    burst_p = _write_stereo_wav(tmp_path / "stut_burst_win.wav", _xfade_concat(burst_chunks, xf=96), sr=sr)
    res_win = aural_layer_audit(host_path=str(host), layer_path=str(burst_p), bpm=bpm, start_sec=5.0, end_sec=11.0)
    assert res_win["remix_guards"]["stutter_repetition_detected"] is True
    assert res_win["remix_guard_passed"] is False

    # Clean 260 Hz kick groove audited at start_sec=0.24 passes cleanly.
    pad = sum((0.03 / 3.0) * np.sin(2.0 * math.pi * f * t) for f in CHORD_FREQS["C maj"])
    k260 = pad.copy()
    kh260 = _synth_kick_sweep(sr, f_hi=260.0)
    period = 60.0 / bpm
    for b in range(int(dur_s / period)):
        _place(k260, kh260, round(b * period * sr))
    p_k260 = _write_stereo_wav(tmp_path / "clean_k260_off.wav", k260, sr=sr)
    res_k260 = aural_layer_audit(host_path=str(host), layer_path=str(p_k260), bpm=bpm, start_sec=0.24, end_sec=15.24)
    assert res_k260["remix_guards"]["stutter_repetition_detected"] is False
    assert res_k260["remix_guards"]["seam_accel_spikes"] == 0
    assert res_k260["remix_guard_passed"] is True


def test_guard_b_kick_tremolo_shallow_harm_and_clean_plucks_regression(tmp_path):
    """Guard B catches kick+tremolo and shallow fl=0.25/tau=0.08 while passing realistic clean plucks and gentle swells."""
    # 1. kick_plus_trem8 at 124 and 128 BPM (fl=0.05/tau=0.18 and fl=0.25/tau=0.08).
    sr = 24000
    dur_s = 12.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    kick = _synth_kick(sr, amp=0.7)
    carrier_440 = (
        0.08
        * (
            np.sin(2.0 * math.pi * 440.0 * t)
            + np.sin(2.0 * math.pi * 660.0 * t)
            + np.sin(2.0 * math.pi * 880.0 * t)
        )
        / 3.0
    )
    carrier_cmaj = (
        0.08
        * (
            np.sin(2.0 * math.pi * 261.63 * t)
            + np.sin(2.0 * math.pi * 329.63 * t)
            + np.sin(2.0 * math.pi * 392.00 * t)
        )
        / 3.0
    )

    for bpm in (124.0, 128.0):
        host = _write_groove(tmp_path / f"host_{int(bpm)}.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_pad=0.0)
        phase8 = (t * (bpm / 60.0) * 2.0) % 1.0
        period = 60.0 / bpm
        for fl, tau in ((0.05, 0.18), (0.25, 0.08)):
            gate = fl + (1.0 - fl) * np.exp(-phase8 / tau)
            sig = carrier_440 * gate
            cur = 0.0
            while cur + 0.05 < dur_s:
                _place(sig, kick, round(cur * sr))
                cur += period
            p_kt = _write_stereo_wav(tmp_path / f"kick_trem8_{int(bpm)}_{fl}_{tau}.wav", sig, sr=sr)
            res_kt = aural_layer_audit(host_path=str(host), layer_path=str(p_kt), bpm=bpm)
            assert res_kt["tremolo_gating_detected"] is True, (bpm, fl, tau)
            assert res_kt["remix_guard_passed"] is False, (bpm, fl, tau)

    # 2. Non-kick shallow fl=0.25, tau=0.08 on 440/660/880 Hz and C-maj mid carriers.
    host124 = _write_groove(tmp_path / "host124.wav", bpm=124.0, dur_s=dur_s, sr=sr, amp_pad=0.0)
    phase8_124 = (t * (124.0 / 60.0) * 2.0) % 1.0
    gate_shallow = 0.25 + 0.75 * np.exp(-phase8_124 / 0.08)
    for cname, base in (("440_660_880", carrier_440), ("c_maj_mid", carrier_cmaj)):
        p_sh = _write_stereo_wav(tmp_path / f"nonkick_{cname}_0.25_0.08.wav", base * gate_shallow, sr=sr)
        res_sh = aural_layer_audit(host_path=str(host124), layer_path=str(p_sh), bpm=124.0)
        assert res_sh["tremolo_gating_detected"] is True, cname
        assert res_sh["remix_guard_passed"] is False, cname

    # 3. Clean plucks: saw_16th_atk4_tau60 at 128 BPM across 24k/44.1k/48k Hz.
    for sr_s in (24000, 44100, 48000):
        n_s = round(dur_s * sr_s)
        step_s = round((60.0 / 128.0 / 4.0) * sr_s)
        saw_sig = np.zeros(n_s, dtype=np.float64)
        for idx in range(n_s // step_s):
            i0, i1 = idx * step_s, min(n_s, (idx + 1) * step_s)
            tt = np.arange(i1 - i0, dtype=np.float64) / sr_s
            env = np.minimum(1.0, tt / 0.004) * np.exp(-tt / 0.060)
            wave = sum(((-1) ** (k + 1)) / k * np.sin(2.0 * math.pi * k * 329.63 * tt) for k in range(1, 7)) * 0.6
            saw_sig[i0:i1] = 0.12 * env * wave
        h_s = _write_groove(tmp_path / f"host128_{sr_s}.wav", bpm=128.0, dur_s=dur_s, sr=sr_s, amp_pad=0.0)
        p_s = _write_stereo_wav(tmp_path / f"saw_16th_{sr_s}.wav", saw_sig, sr=sr_s)
        res_s = aural_layer_audit(host_path=str(h_s), layer_path=str(p_s), bpm=128.0)
        assert res_s["tremolo_gating_detected"] is False, sr_s
        assert res_s["remix_guard_passed"] is True, sr_s

    # 4. Realistic clean 8th plucks (free-running phase, 0.4% BPM drift, triad chord, 2-3 ms atk, 20 ms staccato) + gentle 5.5 dB swell.
    def _build_8th_pluck(
        *,
        bpm_p: float = 124.0,
        atk_s: float = 0.008,
        tau_s: float = 0.060,
        free_run: bool = False,
        chord: bool = False,
    ) -> np.ndarray:
        sig = np.zeros(n, dtype=np.float64)
        step = round((60.0 / bpm_p / 2.0) * sr)
        for idx in range(n // step):
            i0, i1 = idx * step, min(n, (idx + 1) * step)
            tt = np.arange(i1 - i0, dtype=np.float64) / sr
            t_use = t[i0:i1] if free_run else tt
            env = np.minimum(1.0, tt / atk_s) * np.exp(-tt / tau_s)
            if chord:
                wave = (
                    np.sin(2.0 * math.pi * 261.63 * t_use)
                    + np.sin(2.0 * math.pi * 329.63 * t_use)
                    + np.sin(2.0 * math.pi * 392.00 * t_use)
                ) / 3.0
            else:
                wave = np.sin(2.0 * math.pi * 329.63 * t_use)
            sig[i0:i1] = 0.12 * env * wave
        return sig

    clean_cases = {
        "freerun_8ms": _build_8th_pluck(atk_s=0.008, tau_s=0.060, free_run=True),
        "triad_chord": _build_8th_pluck(atk_s=0.008, tau_s=0.080, chord=True),
        "atk_3ms": _build_8th_pluck(atk_s=0.003, tau_s=0.080),
        "atk_2ms": _build_8th_pluck(atk_s=0.002, tau_s=0.080),
        "staccato_20ms": _build_8th_pluck(atk_s=0.008, tau_s=0.020),
        "gentle_swell_5_5db": carrier_cmaj
        * (
            10.0 ** (-5.5 / 20.0)
            + (1.0 - 10.0 ** (-5.5 / 20.0)) * 0.5 * (1.0 + np.cos(2.0 * math.pi * 1.0 * (t * 124.0 / 60.0)))
        ),
    }
    for name, sig in clean_cases.items():
        p_c = _write_stereo_wav(tmp_path / f"clean_{name}.wav", sig, sr=sr)
        res_c = aural_layer_audit(host_path=str(host124), layer_path=str(p_c), bpm=124.0)
        assert res_c["tremolo_gating_detected"] is False, name
        assert res_c["remix_guard_passed"] is True, name

    p_swell_2 = _write_stereo_wav(
        tmp_path / "clean_swell_2cyc.wav",
        carrier_440
        * (
            10.0 ** (-5.5 / 20.0)
            + (1.0 - 10.0 ** (-5.5 / 20.0)) * 0.5 * (1.0 + np.cos(2.0 * math.pi * 2.0 * (t * 124.0 / 60.0)))
        ),
        sr=sr,
    )
    assert aural_layer_audit(host_path=str(host124), layer_path=str(p_swell_2), bpm=124.0)["tremolo_gating_detected"] is False

    # 0.4% BPM-drifted pluck (124.5 BPM): Guard B returns False even against bpm=124.0; passes end-to-end when host matches.
    p_drift = _write_stereo_wav(tmp_path / "clean_drift_124_5.wav", _build_8th_pluck(bpm_p=124.5, atk_s=0.008, tau_s=0.060), sr=sr)
    res_drift_vs_124 = aural_layer_audit(host_path=str(host124), layer_path=str(p_drift), bpm=124.0)
    assert res_drift_vs_124["tremolo_gating_detected"] is False
    host1245 = _write_groove(tmp_path / "host1245.wav", bpm=124.5, dur_s=dur_s, sr=sr, amp_pad=0.0)
    res_drift_matched = aural_layer_audit(host_path=str(host1245), layer_path=str(p_drift))
    assert res_drift_matched["tremolo_gating_detected"] is False
    assert res_drift_matched["remix_guard_passed"] is True


def test_smooth_attack_envelope_ok_44100_masked_peak_boundary():
    """Exact idx10 mask mapping rejects masked peaks at t ~ 30 s (k_i=3000) under 44.1 kHz."""
    sr = 44100
    hop10 = round(0.010 * sr)
    nb = 3500
    t = np.arange(nb * hop10, dtype=np.float64) / sr
    sig = 0.2 * np.sin(2.0 * math.pi * 440.0 * t)
    use_mask = np.ones(nb, dtype=bool)
    use_mask[2998:3003] = False
    assert _smooth_attack_envelope_ok(sig, np.zeros_like(sig), -20.0, use_mask, [3000], hop10, sr) is False


def test_guard_b_ramped_case_g_16th_cmaj_and_supersaw_caught(tmp_path):
    """Guard B catches Case G 1/2/5 ms ramps across 24/44.1/48 kHz (10 ms passes), 16th C maj shallow trem, and detuned supersaw."""
    # 1. Case G (120 BPM, 440/660/880 Hz, fl=0.15, tau=0.18) across 24k/44.1k/48k Hz.
    for sr_g in (24000, 44100, 48000):
        dur_g = 10.0
        n_g = round(dur_g * sr_g)
        t_g = np.arange(n_g, dtype=np.float64) / sr_g
        host_g = _write_groove(tmp_path / f"h120_{sr_g}.wav", bpm=120.0, dur_s=dur_g, sr=sr_g, amp_pad=0.0)
        c440 = (
            0.08
            * (
                np.sin(2.0 * math.pi * 440.0 * t_g)
                + np.sin(2.0 * math.pi * 660.0 * t_g)
                + np.sin(2.0 * math.pi * 880.0 * t_g)
            )
            / 3.0
        )
        ph_s = ((t_g * 4.0) % 1.0) * 0.25
        for r_ms, expected in ((1.0, True), (2.0, True), (5.0, True), (10.0, False)):
            r_s = r_ms * 0.001
            ramp = np.minimum(1.0, ph_s / r_s)
            gate = 0.15 + 0.85 * ramp * np.exp(-np.maximum(0.0, ph_s - r_s) / (0.18 * 0.25))
            p_cg = _write_stereo_wav(tmp_path / f"cg_{sr_g}_{r_ms}.wav", c440 * gate, sr=sr_g)
            res_cg = aural_layer_audit(host_path=str(host_g), layer_path=str(p_cg), bpm=120.0)
            assert res_cg["tremolo_gating_detected"] is expected, (sr_g, r_ms)
            assert res_cg["remix_guard_passed"] is (not expected), (sr_g, r_ms)

    # 2. Extended cyc=4.0 (16th-note) shallow fl=0.25, tau=0.08 on C maj across 120/124/128 BPM.
    sr = 24000
    dur_s = 12.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    cmaj = 0.08 * sum(np.sin(2.0 * math.pi * f * t) for f in CHORD_FREQS["C maj"]) / 3.0
    for bpm in (120.0, 124.0, 128.0):
        host_b = _write_groove(tmp_path / f"h_{int(bpm)}.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_pad=0.0)
        ph16 = (t * (bpm / 60.0) * 4.0) % 1.0
        p_cm16 = _write_stereo_wav(
            tmp_path / f"cmaj16_{int(bpm)}.wav", cmaj * (0.25 + 0.75 * np.exp(-ph16 / 0.08)), sr=sr
        )
        res_cm = aural_layer_audit(host_path=str(host_b), layer_path=str(p_cm16), bpm=bpm)
        assert res_cm["tremolo_gating_detected"] is True, bpm
        assert res_cm["remix_guard_passed"] is False, bpm

    # 3. Detuned 5-voice supersaw pad (C4 +-3.2 Hz) tremolo caught while clean 8th/16th plucks pass.
    host124 = _write_groove(tmp_path / "h124.wav", bpm=124.0, dur_s=dur_s, sr=sr, amp_pad=0.0)
    ss = sum(
        sawtooth(2.0 * math.pi * (261.63 + df) * t + 1.1 * (idx**2))
        for idx, df in enumerate((-3.2, -1.6, 0.0, 1.6, 3.2))
    ) * 0.04
    ph8 = (t * (124.0 / 60.0) * 2.0) % 1.0
    p_ss = _write_stereo_wav(tmp_path / "supersaw_trem.wav", ss * (0.15 + 0.85 * np.exp(-ph8 / 0.15)), sr=sr)
    res_ss = aural_layer_audit(host_path=str(host124), layer_path=str(p_ss), bpm=124.0)
    assert res_ss["tremolo_gating_detected"] is True
    assert res_ss["remix_guard_passed"] is False


def test_guard_b_kick_plus_clean_8th_pluck_and_scipy_saw_220_pass(tmp_path):
    """4/4 kick (110/260 Hz) + clean 8th pluck passes at 120/124/128 BPM; 220 Hz scipy saw 16th atk=4 ms passes at 24/44.1/48 kHz."""
    sr = 24000
    dur_s = 12.0
    n = round(dur_s * sr)
    for bpm in (120.0, 124.0, 128.0):
        host = _write_groove(tmp_path / f"host_{int(bpm)}.wav", bpm=bpm, dur_s=dur_s, sr=sr, amp_pad=0.0)
        period = 60.0 / bpm
        step8 = round(0.5 * period * sr)
        for f_hi in (110.0, 260.0):
            kh = _synth_kick_sweep(sr, f_hi=f_hi)
            sig = np.zeros(n, dtype=np.float64)
            for b in range(int(dur_s / period)):
                _place(sig, kh, round(b * period * sr))
            for idx in range(n // step8):
                i0, i1 = idx * step8, min(n, (idx + 1) * step8)
                tt = np.arange(i1 - i0, dtype=np.float64) / sr
                sig[i0:i1] += 0.12 * np.minimum(1.0, tt / 0.005) * np.exp(-tt / 0.060) * np.sin(2.0 * math.pi * 329.63 * tt)
            p_kp = _write_stereo_wav(tmp_path / f"kick_{int(f_hi)}_pluck_{int(bpm)}.wav", sig, sr=sr)
            res = aural_layer_audit(host_path=str(host), layer_path=str(p_kp), bpm=bpm)
            assert res["tremolo_gating_detected"] is False, (bpm, f_hi)
            assert res["remix_guard_passed"] is True, (bpm, f_hi)

    for sr_s in (24000, 44100, 48000):
        n_s = round(dur_s * sr_s)
        step16 = round((60.0 / 128.0 / 4.0) * sr_s)
        saw220 = np.zeros(n_s, dtype=np.float64)
        for idx in range(n_s // step16):
            i0, i1 = idx * step16, min(n_s, (idx + 1) * step16)
            tt = np.arange(i1 - i0, dtype=np.float64) / sr_s
            saw220[i0:i1] = (
                0.12 * np.minimum(1.0, tt / 0.004) * np.exp(-tt / 0.060) * sawtooth(2.0 * math.pi * 220.0 * tt) * 0.4
            )
        h_s = _write_groove(tmp_path / f"h128_{sr_s}.wav", bpm=128.0, dur_s=dur_s, sr=sr_s, amp_pad=0.0)
        p_s = _write_stereo_wav(tmp_path / f"saw220_{sr_s}.wav", saw220, sr=sr_s)
        res_s = aural_layer_audit(host_path=str(h_s), layer_path=str(p_s), bpm=128.0)
        assert res_s["tremolo_gating_detected"] is False, sr_s
        assert res_s["remix_guard_passed"] is True, sr_s




