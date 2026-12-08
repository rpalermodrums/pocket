# SPDX-License-Identifier: AGPL-3.0-only
"""Acceptance tests for IMP-03: Whole-Track Beat-Synchronous Harmonic Timeline,
Direct Cross-Track Acoustic Dissonance, and Multi-Scale Self-Similarity Beat-1 / Phrase Solver.
"""
from __future__ import annotations

import math
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

from pocket_music.aural_build import aural_build
from pocket_music.aural_drum_grid import compute_zero_phase_grid_lock
from pocket_music.aural_harmony import (
    assess_chroma_dissonance,
    compute_audio_span_chroma,
    compute_harmonic_timeline,
    read_chroma_profile,
)


def test_imp03_harmonic_timeline_pedal_bass_and_modulation() -> None:
    """Verify whole-track HPSS harmonic timeline handles a non-tonic V pedal bass and detects modulation."""
    sr = 24000
    dur = 32.0
    n = int(round(dur * sr))
    t = np.arange(n, dtype=np.float64) / sr

    # 16s in F minor (F, Ab, C + Bb, Db, F) riding a sustained C2 (65.41 Hz) dominant pedal bass,
    # followed by 16s modulating to A minor (A, C, E + D, F, A) — 4 steps away on Circle of Fifths!
    sig = np.zeros(n, dtype=np.float64)
    half = n // 2
    t1 = t[:half]
    # Sustained C2 pedal bass + F minor triad & Bb minor iv chord alternating every 2s
    sig[:half] += 0.28 * np.sin(2.0 * math.pi * 65.41 * t1)
    for b in range(8):
        i0, i1 = int(b * 2.0 * sr), int((b + 1) * 2.0 * sr)
        notes = (174.61, 207.65, 261.63, 349.23) if b % 2 == 0 else (233.08, 277.18, 349.23, 415.30)
        seg_t = t[i0:i1]
        sig[i0:i1] += sum(0.14 * np.sin(2.0 * math.pi * f * seg_t) for f in notes)

    # Second half modulates to A minor / D minor (0 flats, 4 CoF steps from F min)
    for b in range(8, 16):
        i0, i1 = int(b * 2.0 * sr), int((b + 1) * 2.0 * sr)
        notes = (220.00, 261.63, 329.63, 440.00) if b % 2 == 0 else (146.83, 220.00, 293.66, 349.23)
        seg_t = t[i0:i1]
        sig[i0:i1] += sum(0.16 * np.sin(2.0 * math.pi * f * seg_t) for f in notes)

    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "pedal_mod.wav"
        aural_p = Path(td) / "pedal_mod.aural"
        sf.write(str(wav), np.column_stack([sig, sig]), sr, subtype="PCM_24")

        # First half alone: must identify F min / Ab maj (4-flat collection), NOT C maj from the C pedal!
        ch1 = compute_audio_span_chroma(str(wav), 0.0, 15.8)
        assert ch1["top_key"] in ("F min", "Ab maj", "Bb min"), f"Pedal bass hijacked key: {ch1['top_key']}"

        # Full track timeline must detect the modulation across sections.
        tl = compute_harmonic_timeline(np.column_stack([sig, sig]), sr, bpm=120.0)
        assert tl["modulation_detected"] is True, f"Expected modulation_detected=True, got {tl['section_keys']}"

        # Verify dj_prep writes the v2 HPSS chroma profile cleanly.
        aural_build(path=str(wav), output_path=str(aural_p), profile="dj_prep")
        prof = read_chroma_profile(str(aural_p))
        assert prof is not None
        assert prof.get("chroma_method") == "hpss_log_mean/v2"
        assert prof.get("modulation_detected") is True


def test_imp03_direct_acoustic_dissonance_catches_distant_collections() -> None:
    """Verify assess_chroma_dissonance catches Bb min (5 flats) vs D min / F maj (1 flat) clash."""
    # Active pitch-class distributions:
    # Bb minor (Bb=10, C=0, Db=1, Eb=3, F=5, Gb=6, Ab=8)
    p_bbmin = np.zeros(12)
    for pc, w in ((10, 0.28), (5, 0.22), (3, 0.20), (8, 0.16), (1, 0.14)):
        p_bbmin[pc] = w
    # G Dorian / F major (G=7, A=9, F=5, C=0, D=2, B=11)
    p_gdor = np.zeros(12)
    for pc, w in ((7, 0.28), (9, 0.24), (5, 0.20), (0, 0.16), (2, 0.12)):
        p_gdor[pc] = w
    # Eb minor (compatible 4th from Bb min: Eb=3, F=5, Gb=6, Ab=8, Bb=10, Db=1)
    p_ebmin = np.zeros(12)
    for pc, w in ((3, 0.30), (10, 0.24), (8, 0.20), (1, 0.14), (5, 0.12)):
        p_ebmin[pc] = w

    bad = assess_chroma_dissonance(p_bbmin, p_gdor)
    assert bad["acoustic_clash"] is True, f"Expected acoustic_clash=True on Bb min vs G Dorian, got {bad}"
    assert bad["excess_roughness"] > 0.12
    assert bad["shared_diatonic_fit"] < 0.90

    good = assess_chroma_dissonance(p_bbmin, p_ebmin)
    assert good["acoustic_clash"] is False, f"Expected acoustic_clash=False on Bb min vs Eb min, got {good}"
    assert good["shared_diatonic_fit"] >= 0.90


def test_imp03_multiscale_self_similarity_beat1_on_pure_arrangement_drop() -> None:
    """Verify multi-scale self-similarity solves Beat 1 vs Beat 3 from 4-bar/8-bar arrangement drops even with NO chord changes."""
    sr = 48000
    bpm = 124.0
    period = 60.0 / bpm
    duration_sec = 48.0
    n = int(round(duration_sec * sr))
    sig = np.zeros(n, dtype=np.float64)
    t = np.arange(n, dtype=np.float64) / sr
    rng = np.random.default_rng(19)

    k_len = int(0.065 * sr)
    k_t = np.arange(k_len) / sr
    kick = 0.55 * np.sin(2.0 * math.pi * 68.0 * k_t) * np.exp(-k_t / 0.020)
    s_len = int(0.040 * sr)
    s_t = np.arange(s_len) / sr
    snare = 0.38 * np.sin(2.0 * math.pi * 2100.0 * s_t) * np.exp(-s_t / 0.012)
    hat_len = int(0.025 * sr)
    hat = 0.22 * rng.uniform(-1.0, 1.0, size=hat_len) * np.exp(-np.arange(hat_len) / (0.008 * sr))

    origin = 0.04
    # Uniform 4-on-the-floor kick + 2/4 snare from beat 0, BUT the 4-bar / 8-bar arrangement
    # layers (pad + hi-hat section drop-ins/drop-outs) toggle strictly on Beat 3 (beat 2, 18, 34, 50, 66...)!
    beat = 0
    while origin + beat * period + 0.1 < duration_sec:
        p0 = int(round((origin + beat * period) * sr))
        sig[p0 : p0 + k_len] += kick
        if beat % 2 == 1:
            sig[p0 : p0 + s_len] += snare
        # Arrangement switches every 16 beats (4 bars) starting at beat 2 (naive Beat 3 = TRUE Beat 1!)
        sec_idx = (beat - 2) // 16 if beat >= 2 else -1
        if sec_idx >= 0 and sec_idx % 2 == 0:
            sig[p0 : p0 + hat_len] += hat
        beat += 1

    # Add steady single-note texture layer (NO chord change!) that enters/exits every 16 beats at beat 2, 18, 34, 50...
    for sec_i in range(0, 6, 2):
        i0 = int(round((origin + (2 + sec_i * 16) * period) * sr))
        i1 = min(n, int(round((origin + (2 + (sec_i + 1) * 16) * period) * sr)))
        if i0 < n:
            seg_t = t[i0:i1]
            sig[i0:i1] += 0.20 * (np.sin(2.0 * math.pi * 330.0 * seg_t) + 0.6 * np.sin(2.0 * math.pi * 990.0 * seg_t))

    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "arrangement_beat3.wav"
        sf.write(str(wav), np.column_stack([sig, sig]), sr, subtype="PCM_24")
        res = compute_zero_phase_grid_lock(str(wav), nominal_bpm=bpm, snap_backbeat=True)
        assert res["beat1_vs_beat3_shift"] == 2, f"Expected +2 beat shift from arrangement drops, got {res}"
        expected_o = origin + 2.0 * period
        assert abs(res["origin_seconds"] - expected_o) <= 0.025, f"Expected origin ~{expected_o}s, got {res}"


if __name__ == "__main__":
    test_imp03_harmonic_timeline_pedal_bass_and_modulation()
    print("PASS: test_imp03_harmonic_timeline_pedal_bass_and_modulation")
    test_imp03_direct_acoustic_dissonance_catches_distant_collections()
    print("PASS: test_imp03_direct_acoustic_dissonance_catches_distant_collections")
    test_imp03_multiscale_self_similarity_beat1_on_pure_arrangement_drop()
    print("PASS: test_imp03_multiscale_self_similarity_beat1_on_pure_arrangement_drop")
