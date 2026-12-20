# SPDX-License-Identifier: AGPL-3.0-only
"""Weight-free deterministic polyphonic note hypotheses on the master frame clock.

Producer: pocket.aural.cqt-polyphonic-notes/v1
Uses sparse Brown-Puckette B=36 VQT + Klapuri-style iterative harmonic comb subtraction
(pure NumPy/SciPy, zero external ONNX weights or subprocesses). Every record is emitted
strictly with basis='hypothesis' and automatic_edit_authorized=False.
"""
from __future__ import annotations

import numpy as np
import soundfile as sf

from .chalk_dsp import transcribe_polyphonic
from .errors import PocketError

PRODUCER_BASE = "pocket.aural.cqt-polyphonic-notes/v1"
LIMITATIONS = (
    "Deterministic VQT harmonic-subtraction hypotheses; no human listening, voice-leading, or MIDI qualification.",
    "Dense percussive transients or reverberant tails can mask quiet inner voices or extend release frames.",
)


def analyze_polyphonic_notes(
    audio_path: str,
    rate: int,
    start: int,
    end: int,
    writer,
    *,
    scope: str = "master",
    origin: int = 0,
    min_midi: int = 28,
    max_midi: int = 96,
    max_polyphony: int = 6,
    preloaded_pcm: tuple[np.ndarray, int] | None = None,
    evidence_ref: dict | None = None,
) -> dict:
    """Extract deterministic polyphonic pitch.note hypotheses over [start, end) and write into an AURAL writer."""
    if not (0 <= min_midi <= max_midi <= 127):
        raise PocketError("min_midi and max_midi must satisfy 0 <= min_midi <= max_midi <= 127", code="invalid_arguments")
    if isinstance(max_polyphony, bool) or not isinstance(max_polyphony, int) or not (1 <= max_polyphony <= 12):
        raise PocketError("max_polyphony must be an integer in [1, 12]", code="invalid_arguments")

    if preloaded_pcm is not None:
        full_pcm, pcm_rate = preloaded_pcm
        if pcm_rate != rate or not (0 <= start < end <= len(full_pcm)):
            raise PocketError("Preloaded PCM does not match requested polyphonic analysis interval", code="invalid_arguments")
        pcm = full_pcm[start:end]
    else:
        with sf.SoundFile(audio_path) as src:
            if src.samplerate != rate or not (0 <= start < end <= len(src)):
                raise PocketError("Polyphonic note analysis requires matching sample rate and valid interval", code="invalid_arguments")
            src.seek(start)
            pcm = src.read(end - start, dtype="float64", always_2d=True)
    if len(pcm) != end - start or not np.isfinite(pcm).all():
        raise PocketError("Polyphonic note analysis requires complete finite audio samples", code="invalid_arguments")

    producer = PRODUCER_BASE if scope == "master" else f"{PRODUCER_BASE}/{scope}"
    candidates, diag = transcribe_polyphonic(
        pcm,
        rate,
        min_midi=min_midi,
        max_midi=max_midi,
        max_polyphony=max_polyphony,
        stem_id=scope,
        frame_offset=start,
    )

    m_cov_lo = origin + start
    m_cov_hi = origin + end
    writer._layer("pitch.note")
    writer.cover("pitch.note", producer, m_cov_lo, m_cov_hi)

    emitted = 0
    for cand in candidates:
        lo = max(m_cov_lo, origin + int(cand.start_frame))
        hi = min(m_cov_hi, origin + int(cand.end_frame))
        if lo >= hi:
            continue
        hz = round(440.0 * (2.0 ** ((cand.midi_note - 69.0 + cand.cents / 100.0) / 12.0)), 3)
        payload = {
            "midi_note": int(cand.midi_note),
            "hz": hz,
            "cents": round(float(cand.cents), 2),
            "velocity_estimate": int(cand.velocity),
            "confidence": round(float(cand.confidence), 4),
            "detector": cand.detector,
            "scope": scope,
            "automatic_edit_authorized": False,
            **(evidence_ref or {}),
        }
        writer.record("pitch.note", producer, "hypothesis", lo, hi, payload)
        emitted += 1

    return {
        "method": PRODUCER_BASE,
        "producer": producer,
        "scope": scope,
        "tuning_offset_cents": round(float(diag.get("tuning_cents", 0.0)), 2),
        "counts": {"pitch.note": emitted},
        "parameters": {
            "min_midi": min_midi,
            "max_midi": max_midi,
            "max_polyphony": max_polyphony,
        },
        "limitations": list(LIMITATIONS),
    }
