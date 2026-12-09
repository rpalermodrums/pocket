# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for unbiased, anti-aliased, overtone-resistant chroma & key estimation."""

from __future__ import annotations

import math
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfiltfilt

from pocket_music.aural_harmony import (
    _compute_chroma_vector,
    _compute_hpss_frame_chromas,
    compute_audio_span_chroma,
    compute_harmonic_timeline,
    estimate_tonal_hypotheses,
)


def _midi_to_hz(midi: int) -> float:
    return 440.0 * (2.0 ** ((midi - 69) / 12.0))


def _make_pink_noise(n: int, sr: int, seed: int = 42) -> np.ndarray:
    rng = np.random.default_rng(seed)
    white = rng.standard_normal(n)
    spec = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(n, 1.0 / sr)
    spec[1:] /= np.sqrt(freqs[1:])
    pink = np.fft.irfft(spec, n)
    pink /= max(float(np.max(np.abs(pink))), 1e-12)
    return 0.5 * pink


def test_pink_and_white_noise_produce_no_hallucinated_key_or_pc_bias() -> None:
    """1/f pink noise and white noise at 48 kHz must not hallucinate Eb/E/F or any key."""
    sr = 48000
    dur = 20.0
    n = round(dur * sr)
    pink = _make_pink_noise(n, sr, seed=101)
    rng = np.random.default_rng(202)
    white = 0.5 * rng.standard_normal(n)
    white /= max(float(np.max(np.abs(white))), 1e-12)

    with tempfile.TemporaryDirectory() as td:
        for label, mono in (("pink", pink), ("white", white)):
            wav = Path(td) / f"{label}.wav"
            stereo = np.column_stack([mono, mono])
            sf.write(str(wav), stereo, sr, subtype="PCM_24")

            span = compute_audio_span_chroma(str(wav))
            assert span["tonal_salient"] is False, f"{label} noise flagged tonal_salient: {span}"
            assert span["top_key"] is None, f"{label} noise hallucinated key: {span['top_key']}"
            assert span["tonal_confidence"] == 0.0
            assert sum(span["pitch_class_profile"]) == 0.0

            tl = compute_harmonic_timeline(stereo, sr, bpm=120.0)
            assert tl["consensus_hypotheses"] == [], f"{label} noise timeline hallucinated: {tl['consensus_hypotheses']}"
            assert sum(tl["consensus_chroma"]) == 0.0


def test_equal_octave_pooling_has_no_c_cs_d_blind_spot_under_pink_noise() -> None:
    """Chords rooted on C, C#, D, Eb, F#, and A must detect symmetrically even under pink noise."""
    sr = 48000
    dur = 10.0
    n = round(dur * sr)
    t = np.arange(n, dtype=np.float64) / sr
    bed = 0.08 * _make_pink_noise(n, sr, seed=7)

    # Test pitch classes that previously suffered from non-integer octave truncation (C, C#, D)
    # alongside pitch classes that previously received inflated weight (Eb, F#, A).
    cases = [
        (48, "C min"),   # C3
        (49, "C# min"),  # C#3
        (50, "D min"),   # D3
        (51, "Eb min"),  # Eb3
        (54, "F# min"),  # F#3
        (57, "A min"),   # A3
    ]
    for root_midi, expected_key in cases:
        sig = bed.copy()
        for interval, amp in ((0, 0.24), (3, 0.16), (7, 0.20), (12, 0.14)):
            f0 = _midi_to_hz(root_midi + interval)
            for h in range(1, 5):
                sig += (amp / h) * np.sin(2.0 * math.pi * f0 * h * t)
        stereo = np.column_stack([sig, sig])
        chroma = _compute_chroma_vector(stereo, sr)
        hyps = estimate_tonal_hypotheses(chroma, top_k=1)
        assert hyps and hyps[0]["key"] == expected_key, f"Expected {expected_key}, got {hyps}"
        assert hyps[0]["correlation"] >= 0.65, f"Low correlation for {expected_key}: {hyps[0]}"


def test_anti_aliased_decimation_rejects_out_of_band_high_frequency_energy() -> None:
    """Strong 11-18 kHz energy at 48 kHz must not alias into chroma or corrupt key detection."""
    sr = 48000
    dur = 10.0
    n = round(dur * sr)
    t = np.arange(n, dtype=np.float64) / sr
    rng = np.random.default_rng(303)

    # Clean A minor chord (A2, C3, E3, A3, C4)
    clean = np.zeros(n, dtype=np.float64)
    for m in (45, 48, 52, 57, 60):
        clean += 0.12 * np.sin(2.0 * math.pi * _midi_to_hz(m) * t)

    # High-amplitude 11-18 kHz energy well above the 6 kHz post-decimation Nyquist.
    sos_hi = butter(6, [11000.0, 18000.0], btype="bandpass", fs=sr, output="sos")
    hi_band = sosfiltfilt(sos_hi, rng.standard_normal(n))
    hi_band = 0.65 * hi_band / max(float(np.max(np.abs(hi_band))), 1e-12)

    noisy = clean + hi_band
    c_clean = _compute_chroma_vector(np.column_stack([clean, clean]), sr)
    c_noisy = _compute_chroma_vector(np.column_stack([noisy, noisy]), sr)

    cosine = float(np.dot(c_clean, c_noisy))
    assert cosine >= 0.98, f"Out-of-band energy aliased into chroma (cosine={cosine:.4f})"

    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "amin_with_hi.wav"
        sf.write(str(wav), np.column_stack([noisy, noisy]), sr, subtype="PCM_24")
        span = compute_audio_span_chroma(str(wav))
        assert span["top_key"] == "A min", f"Expected A min under 11-18 kHz energy, got {span}"
        assert span["tonal_salient"] is True
        assert span["tonal_confidence"] >= 0.70


def test_harmonic_rich_minor_chord_resists_fifth_harmonic_major_third_illusion() -> None:
    """Sawtooth-rich C minor bass + pad (with strong 5f=E overtone) must classify as C min, not C maj."""
    sr = 48000
    dur = 12.0
    n = round(dur * sr)
    t = np.arange(n, dtype=np.float64) / sr

    # Heavy C2/C3 sawtooth bass (whose 5th harmonic falls on E4/E5) + minor-key pad (G, Eb, Ab, F, D)
    sig = np.zeros(n, dtype=np.float64)
    voices = [
        (36, 0.50),  # C2 strong sub/bass fundamental
        (48, 0.30),  # C3
        (55, 0.24),  # G3
        (51, 0.18),  # Eb3 minor third
        (56, 0.16),  # Ab3 minor sixth
        (53, 0.14),  # F3 fourth
        (50, 0.10),  # D3 second
    ]
    for midi, amp in voices:
        f0 = _midi_to_hz(midi)
        for h in range(1, 9):
            sig += (amp / h) * np.sin(2.0 * math.pi * f0 * h * t)
    sig /= max(float(np.max(np.abs(sig))), 1e-12) * 1.15
    stereo = np.column_stack([sig, sig])

    tl = compute_harmonic_timeline(stereo, sr, bpm=125.0)
    hyps = tl["consensus_hypotheses"]
    assert hyps, "Expected tonal hypotheses for harmonic-rich C minor signal"
    assert hyps[0]["key"] == "C min", f"5th-harmonic overtone flipped C min to {hyps[0]['key']}: {hyps}"
    chroma = tl["consensus_chroma"]
    assert chroma[3] > chroma[4], f"Expected Eb ({chroma[3]:.4f}) > ghost E ({chroma[4]:.4f})"


def test_pure_sine_chords_and_low_sample_rate_boundaries() -> None:
    """Pure-sine chords (zero harmonics) and low sample rates must remain accurate and safe."""
    sr = 24000
    dur = 8.0
    n = round(dur * sr)
    t = np.arange(n, dtype=np.float64) / sr

    for expected, midis in (
        ("C maj", (48, 52, 55, 60, 64)),
        ("A min", (45, 48, 52, 57, 60)),
        ("F min", (41, 44, 48, 53, 56)),
    ):
        sig = sum(0.14 * np.sin(2.0 * math.pi * _midi_to_hz(m) * t) for m in midis)
        chroma = _compute_chroma_vector(np.column_stack([sig, sig]), sr)
        hyps = estimate_tonal_hypotheses(chroma, top_k=1)
        assert hyps and hyps[0]["key"] == expected, f"Pure sine {expected} misclassified as {hyps}"
        assert hyps[0]["correlation"] >= 0.70

    # Low sample rate (8 kHz) and narrow f_lo/f_hi bounds should not raise.
    sr_low = 8000
    t_low = np.arange(sr_low * 4, dtype=np.float64) / sr_low
    sig_low = sum(0.2 * np.sin(2.0 * math.pi * _midi_to_hz(m) * t_low) for m in (48, 51, 55))
    times, frames = _compute_hpss_frame_chromas(sig_low, sr_low)
    assert len(times) == len(frames) and frames.shape[1] == 12
    # Degenerate sub-octave window returns empty gracefully.
    t_empty, f_empty = _compute_hpss_frame_chromas(sig_low, sr_low, f_lo=200.0, f_hi=250.0)
    assert len(t_empty) == 0 and f_empty.shape == (0, 12)


def test_sparse_minor_melody_over_power_chord_drone_preserves_minor_mode() -> None:
    """Melodic minor 3rd/6th appearing in 35% of bars must not be zeroed out into a major-mode tie."""
    sr = 24000
    dur = 24.0
    n = round(dur * sr)
    t = np.arange(n, dtype=np.float64) / sr

    # Continuous C + G fifth drone across all 12 bars, plus Eb + Ab minor melody in bars 4..7 (~33%).
    sig = np.zeros(n, dtype=np.float64)
    for m, amp in ((48, 0.25), (55, 0.20)):
        f0 = _midi_to_hz(m)
        for h in range(1, 5):
            sig += (amp / h) * np.sin(2.0 * math.pi * f0 * h * t)

    m0, m1 = round(8.0 * sr), round(16.0 * sr)
    tm = t[m0:m1]
    for m, amp in ((51, 0.22), (56, 0.18)):
        f0 = _midi_to_hz(m)
        for h in range(1, 5):
            sig[m0:m1] += (amp / h) * np.sin(2.0 * math.pi * f0 * h * tm)

    tl = compute_harmonic_timeline(np.column_stack([sig, sig]), sr, bpm=120.0)
    hyps = tl["consensus_hypotheses"]
    assert hyps and hyps[0]["key"] == "C min", f"Sparse minor melody lost to {hyps}"
    assert tl["consensus_chroma"][3] > 0.05


def test_upper_complete_octave_c6_to_b6_fundamentals_contribute_to_chroma() -> None:
    """High-register chords strictly in C6..B6 (~1047-1976 Hz) must be captured inside the 55-2400 Hz band."""
    sr = 48000
    dur = 8.0
    n = round(dur * sr)
    t = np.arange(n, dtype=np.float64) / sr

    # Pure high-register C minor triad strictly inside C6..B6: C6 (1046.5 Hz), Eb6 (1244.5 Hz), G6 (1568.0 Hz).
    midis = (84, 87, 91)
    sig = sum(0.16 * np.sin(2.0 * math.pi * _midi_to_hz(m) * t) for m in midis)
    stereo = np.column_stack([sig, sig])

    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "high_cmin_c6_b6.wav"
        sf.write(str(wav), stereo, sr, subtype="PCM_24")
        span = compute_audio_span_chroma(str(wav))
        assert span["tonal_salient"] is True, f"High-register C6..B6 triad missed: {span}"
        assert span["top_key"] == "C min", f"Expected C min in C6..B6, got {span}"
        assert span["tonal_confidence"] >= 0.70

    tl = compute_harmonic_timeline(stereo, sr, bpm=120.0)
    hyps = tl["consensus_hypotheses"]
    assert hyps and hyps[0]["key"] == "C min", f"Timeline missed C6..B6 C min: {hyps}"


