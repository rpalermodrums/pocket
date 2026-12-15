# SPDX-License-Identifier: AGPL-3.0-only
"""Bounded, local F0, triad and texture-change hypotheses on the master frame clock."""

from collections import deque

import numpy as np
import soundfile as sf
from scipy import fft, signal

from .aural_signal import validate_preloaded_pcm
from .errors import PocketError
from .peek import _PITCH_NAMES

_LAYERS = ("pitch.f0", "harmony.chord", "structure.boundary")
_TRIADS = [
    (root, quality, [root, (root + third) % 12, (root + 7) % 12])
    for root in range(12)
    for quality, third in (("maj", 4), ("min", 3))
]
_TRIAD_CLASSES = np.array([pcs for _, _, pcs in _TRIADS])
_RMS_FLOOR = 10 ** (-55 / 20)
_F0_LOW_HZ = 30
_F0_HIGH_HZ = 1000


def _fundamental(samples, rate):
    """Use the first strong normalized periodicity peak supported by a component at F0."""
    n = len(samples)
    values = samples - samples.mean(axis=0)
    energy = np.square(values).sum(axis=1)
    total = float(energy.sum())
    if total / values.size < _RMS_FLOOR**2:
        return None
    fft_size = fft.next_fast_len(2 * n - 1, real=True)
    power = np.square(np.abs(fft.rfft(values, fft_size, axis=0))).sum(axis=1)
    corr = fft.irfft(power, fft_size)
    # Evaluate one lag outside each bound so a peak at a bound is eligible.
    lo = max(1, int(rate / _F0_HIGH_HZ) - 1)
    hi = min(int(np.ceil(n / 3)) + 1, int(np.ceil(rate / _F0_LOW_HZ)) + 1)
    if hi - lo < 2:
        return None
    lags = np.arange(lo, hi + 1)
    cum = np.concatenate(([0.0], np.cumsum(energy)))
    denom = np.sqrt(np.maximum(cum[n - lags] * (total - cum[lags]), 1e-30))
    score = np.clip(corr[lags] / denom, -1, 1)
    peaks = signal.find_peaks(score)[0]
    if not len(peaks):
        return None
    # Preserve periodic estimates in the main register. Extra low-frequency lag peaks
    # can represent multiples of a perfectly audible high note's period.
    for low, high in ((50, _F0_HIGH_HZ), (_F0_LOW_HZ, 50)):
        within = peaks[(lags[peaks] >= int(rate / high)) & (lags[peaks] <= int(np.ceil(rate / low)))]
        if len(within):
            eligible = within[score[within] >= max(0.8, 0.95 * float(score[within].max()))]
            if len(eligible):
                result = _refine_period(values, total, rate, lags, score, eligible[0], low, high)
                if result:
                    return result
    return None


def _refine_period(values, total, rate, lags, score, index, low, high):
    n = len(values)
    left, center, right = score[index - 1 : index + 2]
    offset = 0.5 * (left - right) / (left - 2 * center + right) if left - 2 * center + right else 0.0
    hz = float(rate / (lags[index] + np.clip(offset, -0.5, 0.5)))
    # Interpolation near a search endpoint can drift by a fraction of a cent.
    # Constrain near-ties to the searched interval, including its three-cycle floor.
    low = max(low, 3 * rate / n)
    tolerance = 2 ** (0.5 / 1200)
    if low > high or hz < low / tolerance or hz > high * tolerance:
        return None
    hz = min(high, max(low, hz))
    phase = 2 * np.pi * hz / rate * np.arange(n)
    projected = np.sum(values * np.cos(phase)[:, None], axis=0) ** 2
    projected += np.sum(values * np.sin(phase)[:, None], axis=0) ** 2
    fraction = min(1.0, 2 * float(projected.sum()) / (n * total))
    if fraction < 0.18:
        return None
    midi = float(69 + 12 * np.log2(hz / 440))
    nearest = round(midi)
    return {
        "hz": hz,
        "periodicity": float(center),
        "fundamental_power_fraction": fraction,
        "midi_estimate": midi,
        "nearest_midi_note": nearest,
        "cents": 100 * (midi - nearest),
    }


def _spectrum(samples, rate):
    n = len(samples)
    rms = float(np.sqrt(np.mean(samples**2)))
    chroma, bands = np.zeros(12), np.zeros(6)
    if rms < _RMS_FLOOR:
        return chroma, bands, rms
    power = np.square(abs(fft.rfft(samples * np.hanning(n)[:, None], axis=0))).mean(axis=1)
    freq = fft.rfftfreq(n, 1 / rate)
    edges = np.array([40, 120, 300, 800, 2000, 5000], dtype=float)
    indices = np.searchsorted(freq, edges)
    upper = np.append(indices[1:], len(freq))
    bands = np.array([power[start:end].sum() for start, end in zip(indices, upper)])
    if bands.sum() > 0:
        bands = np.sqrt(bands / bands.sum())
    peaks = signal.find_peaks(power, height=power.max() * 0.008)[0]
    peaks = peaks[(freq[peaks] >= 50) & (freq[peaks] <= 4000)]
    if len(peaks):
        log_power = np.log(np.maximum(power, 1e-30))
        left, center, right = log_power[peaks - 1], log_power[peaks], log_power[peaks + 1]
        offset = (left - right) / np.minimum(2 * (left - 2 * center + right), -1e-15)
        hz = (peaks + np.clip(offset, -0.5, 0.5)) * rate / n
        midi = 69 + 12 * np.log2(hz / 440)
        nearest = np.rint(midi)
        tuned = np.abs(midi - nearest) <= 0.35
        # Include the peak's two adjacent bins to reduce pitch-dependent FFT scalloping.
        energy = power[peaks - 1] + power[peaks] + power[peaks + 1]
        chroma = np.bincount(nearest[tuned].astype(int) % 12, weights=energy[tuned], minlength=12)
        if chroma.sum() > 0:
            chroma /= chroma.sum()
    return chroma, bands, rms


def _chord(chroma):
    chord_tones = chroma[_TRIAD_CLASSES]
    scores = chord_tones.sum(axis=1)
    ranks = np.argsort(-scores, kind="stable")[:2]
    if scores[ranks[0]] < 0.72 or chord_tones[ranks[0]].min() < 0.09:
        return None
    candidates = []
    for index in ranks:
        root, quality, _ = _TRIADS[index]
        candidates.append(
            {
                "root": _PITCH_NAMES[root],
                "quality": quality,
                "label": _PITCH_NAMES[root] + ":" + quality,
                "template_score": float(scores[index]),
            }
        )
    margin = float(scores[ranks[0]] - scores[ranks[1]])
    return {**candidates[0], "candidates": candidates, "margin": margin, "ambiguous": margin < 0.10}


def _novelty(features):
    """Compare centroids of adjacent one-second contexts in a four-cell window."""
    left, right = np.mean(features[:2], axis=0), np.mean(features[2:], axis=0)
    # Spectral bands use square roots of power fractions. Chroma and bands each have
    # a finite distance from an all-zero vector in a silent context.
    chroma = min(1.0, 0.5 * float(np.sum(np.abs(left[:12] - right[:12]))))
    bands = min(1.0, float(np.linalg.norm(left[12:18] - right[12:18])) / np.sqrt(2))
    level = min(1.0, abs(float(left[18] - right[18])) / 24)
    novelty = 0.45 * chroma + 0.35 * bands + 0.2 * level
    return {
        "label": "texture_change",
        "novelty": novelty,
        "chroma_distance": chroma,
        "band_distance": bands,
        "level_distance": level,
    }


def analyze_music(audio_path, rate, start, end, writer, producer, scope, origin=0, *, evidence_ref=None):
    """Analyze local half-open source frames and translate each result into the master clock."""
    counts = dict.fromkeys(_LAYERS, 0)
    cell_frames = max(1, round(rate * 0.5))
    pitch_frames = max(1, round(rate * 0.1))
    pitch_min = max(16, round(0.075 * rate))
    # A chord needs sustained support across two independent spectra of at least 75 ms.
    chord_min = 2 * pitch_min
    subframes = [round(i * cell_frames / 5) for i in range(6)]
    coverage = {}
    recent = deque(maxlen=4)
    maxima = deque([None, None], maxlen=5)
    checked = dict.fromkeys(_LAYERS, 0)

    def emit(layer, lo, hi, data):
        value = {**data, "scope": scope, **(evidence_ref or {})}
        writer.record(layer, producer, "hypothesis", origin + lo, origin + hi, value)
        counts[layer] += 1

    def evaluated(layer, lo, hi):
        checked[layer] += 1
        coverage[layer] = (coverage.get(layer, (lo, hi))[0], hi)

    def consider(candidate):
        maxima.append(candidate)
        if len(maxima) != 5 or maxima[2] is None:
            return
        frame, data = maxima[2]
        score = data["novelty"]
        if score < 0.25:
            return
        neighbors = [item[1]["novelty"] if item else -1 for item in maxima]
        if score > max(neighbors[:2]) and score >= max(neighbors[3:]):
            emit("structure.boundary", frame, frame + 1, data)

    with sf.SoundFile(audio_path) as source:
        if source.samplerate != rate or not 0 <= start < end <= len(source):
            raise PocketError("Musical analysis requires a matching source rate and a valid local interval")
        source.seek(start)
        for lo in range(start, end, cell_frames):
            hi = min(end, lo + cell_frames)
            samples = source.read(hi - lo, dtype="float64", always_2d=True)
            if len(samples) != hi - lo or not np.isfinite(samples).all():
                raise PocketError("Could not read a complete finite musical analysis interval")
            for left, right in zip(subframes, subframes[1:]):
                part = samples[left:right]
                if len(part) >= pitch_min:
                    evaluated("pitch.f0", lo + left, lo + left + len(part))
                    pitch = _fundamental(part, rate)
                    if pitch:
                        emit("pitch.f0", lo + left, lo + left + len(part), pitch)
            if len(samples) < chord_min:
                continue
            chroma, bands, rms = _spectrum(samples, rate)
            evaluated("harmony.chord", lo, hi)
            chord = _chord(chroma)
            if chord:
                # A sequence of different drum resonances can spell a triad in a long FFT.
                # Require its three pitches to contribute inside both half windows as well.
                root = _PITCH_NAMES.index(chord["root"])
                pcs = [root, (root + (4 if chord["quality"] == "maj" else 3)) % 12, (root + 7) % 12]
                half_mass = [_spectrum(half, rate)[0][pcs] for half in np.array_split(samples, 2)]
                if all(inside.sum() >= 0.65 and inside.min() >= 0.06 for inside in half_mass):
                    chord["half_window_triad_mass"] = [float(inside.sum()) for inside in half_mass]
                    emit("harmony.chord", lo, hi, chord)
            if hi - lo == cell_frames:
                level = max(-65.0, 20 * np.log10(max(rms, 1e-12)))
                recent.append((lo, np.r_[chroma, bands, level]))
                if len(recent) == 4:
                    frame = recent[2][0]
                    evaluated("structure.boundary", frame, frame + 1)
                    consider((frame, _novelty([item[1] for item in recent])))
    consider(None)
    consider(None)
    for layer in _LAYERS:
        writer._layer(layer)
        if layer in coverage:
            lower, upper = coverage[layer]
            writer.cover(layer, producer, origin + lower, origin + upper)
    return {
        "method": "pocket.aural-music-dsp/v1",
        "scope": scope,
        "counts": counts,
        "resolution": {
            "sample_rate": rate,
            "f0_window_frames": pitch_frames,
            "chord_window_frames": cell_frames,
            "boundary_step_frames": cell_frames,
            "boundary_context_each_side_frames": 2 * cell_frames,
        },
        "abstention": {
            "evaluated": checked,
            "f0_range_hz": [_F0_LOW_HZ, _F0_HIGH_HZ],
            "f0_min_observed_cycles": 3,
            "f0_min_periodicity": 0.8,
            "f0_min_power_fraction": 0.18,
            "rms_floor_dbfs": -55,
            "min_chord_mass": 0.72,
            "min_chord_tone_mass": 0.09,
            "min_half_window_chord_mass": 0.65,
            "min_half_window_tone_mass": 0.06,
            "min_boundary_novelty": 0.25,
        },
    }


def analyze_boundaries_only(
    audio_path,
    rate,
    start,
    end,
    writer,
    producer,
    scope="master",
    origin=0,
    *,
    preloaded_pcm: tuple[np.ndarray, int] | None = None,
):
    """Run only structure.boundary (texture_change) detection without pitch.f0 or harmony.chord."""
    cell_frames = max(1, round(rate * 0.5))
    pitch_min = max(16, round(0.075 * rate))
    chord_min = 2 * pitch_min
    recent = deque(maxlen=4)
    maxima = deque([None, None], maxlen=5)
    count = 0
    evaluated_bounds = None

    def consider(candidate):
        nonlocal count
        maxima.append(candidate)
        if len(maxima) != 5 or maxima[2] is None:
            return
        frame, data = maxima[2]
        score = data["novelty"]
        if score < 0.25:
            return
        neighbors = [item[1]["novelty"] if item else -1 for item in maxima]
        if score > max(neighbors[:2]) and score >= max(neighbors[3:]):
            writer.record("structure.boundary", producer, "hypothesis", origin + frame, origin + frame + 1, {**data, "scope": scope})
            count += 1

    def process_cell(lo: int, hi: int, samples: np.ndarray) -> None:
        nonlocal evaluated_bounds
        if len(samples) != hi - lo or not np.isfinite(samples).all():
            raise PocketError("Could not read a complete finite boundary analysis interval")
        if len(samples) < chord_min or hi - lo != cell_frames:
            return
        chroma, bands, rms = _spectrum(samples, rate)
        level = max(-65.0, 20 * np.log10(max(rms, 1e-12)))
        recent.append((lo, np.r_[chroma, bands, level]))
        if len(recent) == 4:
            frame = recent[2][0]
            evaluated_bounds = (frame if evaluated_bounds is None else evaluated_bounds[0], frame + 1)
            consider((frame, _novelty([item[1] for item in recent])))

    err_msg = "Boundary analysis requires a matching source rate and a valid local interval"
    if preloaded_pcm is not None:
        pcm, _ = validate_preloaded_pcm(
            preloaded_pcm,
            sample_rate=rate,
            check_finite=False,
            context="boundary analysis",
        )
        if not 0 <= start < end <= len(pcm):
            raise PocketError(err_msg)
        for lo in range(start, end, cell_frames):
            hi = min(end, lo + cell_frames)
            process_cell(lo, hi, pcm[lo:hi])
    else:
        with sf.SoundFile(audio_path) as source:
            if source.samplerate != rate or not 0 <= start < end <= len(source):
                raise PocketError(err_msg)
            source.seek(start)
            for lo in range(start, end, cell_frames):
                hi = min(end, lo + cell_frames)
                process_cell(lo, hi, source.read(hi - lo, dtype="float64", always_2d=True))
    consider(None)
    consider(None)
    writer._layer("structure.boundary")
    if evaluated_bounds is not None:
        writer.cover("structure.boundary", producer, origin + evaluated_bounds[0], origin + evaluated_bounds[1])
    return {"boundaries": count, "producer": producer}
