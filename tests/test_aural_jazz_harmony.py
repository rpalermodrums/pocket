# SPDX-License-Identifier: AGPL-3.0-only
"""Tests for split-register CQT/VQT jazz harmony DSP & structured AURAL validation (Phases A1 & A2)."""
from __future__ import annotations

import numpy as np
import soundfile as sf

from pocket_music.aural_build import aural_build
from pocket_music.aural_enrich import aural_enrich
from pocket_music.aural_store import aural_query
from pocket_music.aural_tools import aural_validate


def _synth_chord_segment(midis: list[int], dur_sec: float, sr: int = 48000, bass_midi: int | None = None) -> np.ndarray:
    t = np.arange(int(round(dur_sec * sr)), dtype=np.float64) / float(sr)
    sig = np.zeros_like(t)
    if bass_midi is not None:
        f0 = 440.0 * (2.0 ** ((bass_midi - 69.0) / 12.0))
        # Realistic upright bass harmonic profile: fundamental + 2nd + 3rd harmonic
        sig += 0.35 * np.sin(2 * np.pi * f0 * t)
        sig += 0.22 * np.sin(2 * np.pi * 2 * f0 * t)
        sig += 0.14 * np.sin(2 * np.pi * 3 * f0 * t)
    for m in midis:
        f = 440.0 * (2.0 ** ((m - 69.0) / 12.0))
        sig += 0.16 * np.sin(2 * np.pi * f * t) + 0.04 * np.sin(2 * np.pi * 2 * f * t)
    # Soft fade edges
    fade = min(400, len(sig) // 10)
    if fade > 0:
        sig[:fade] *= np.linspace(0, 1, fade)
        sig[-fade:] *= np.linspace(1, 0, fade)
    return sig


def test_split_register_disambiguation_fm7b5_abm6_and_eb_pedal(tmp_path):
    sr = 48000
    # Segment 1 (0..1.5s): F2 (41) + [Ab3(56), Cb4(59), Eb4(63)] -> Fm7b5
    s1 = _synth_chord_segment([56, 59, 63], 1.5, sr=sr, bass_midi=41)
    # Segment 2 (1.5..3.0s): Ab2 (44) + [Cb4(59), Eb4(63), F4(65)] -> Abm6
    s2 = _synth_chord_segment([59, 63, 65], 1.5, sr=sr, bass_midi=44)
    # Segment 3 (3.0..4.5s): Eb1 (27, 38.89 Hz!) + [Ab3(56), Cb4(59), Eb4(63), F4(65)] -> Abm6/Eb or Fm7b5/Eb with Eb slash bass!
    s3 = _synth_chord_segment([56, 59, 63, 65], 1.5, sr=sr, bass_midi=27)
    # Segment 4 (4.5..6.0s): silence -> abstains!
    s4 = np.zeros(int(round(1.5 * sr)), dtype=np.float64)

    audio = np.concatenate([s1, s2, s3, s4])
    wav_path = tmp_path / "jazz_disambig.wav"
    sf.write(wav_path, audio, sr, subtype="DOUBLE")

    base_aural = str(tmp_path / "base.aural")
    aural_build(path=str(wav_path), output_path=base_aural, profile="signal")

    enriched = str(tmp_path / "jazz.aural")
    eb_key = {"tonic": {"step": "E", "alter": -1}, "mode": "major"}
    res = aural_enrich(
        path=base_aural,
        audio_path=str(wav_path),
        output_path=enriched,
        harmony_profile="jazz_v1",
        beat_grid={"mode": "beat_grid_frames", "frames": [0, int(1.5 * sr), int(3.0 * sr), int(4.5 * sr), int(6.0 * sr)]},
        key_context=eb_key,
    )
    assert res["passes"][0]["analysis"]["counts"]["harmony.chord"] == 3
    assert res["passes"][0]["analysis"]["counts"]["abstained_slices"] == 1

    # Must pass strict aural_validate!
    val = aural_validate(path=enriched)
    assert val["valid"] is True

    chords = aural_query(path=enriched, start_frame=0, end_frame=len(audio), layer="harmony.chord")["rows"]
    assert len(chords) == 3

    # Segment 1: Fm7b5 (not Ab min!)
    assert chords[0]["value"]["chord"]["quality"] == "m7b5"
    assert chords[0]["value"]["label"] == "Fm7b5"

    # Segment 2: Abm6
    assert chords[1]["value"]["label"] == "Abm6"

    # Segment 3: Eb1 pedal detected as Eb slash bass (NOT Bb from 3rd harmonic!)
    c3 = chords[2]["value"]
    assert c3["candidates"][0]["slash_bass_detected"] is True
    assert c3["chord"]["bass"] == {"step": "E", "alter": -1}
