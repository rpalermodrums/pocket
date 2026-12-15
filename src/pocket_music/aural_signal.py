# SPDX-License-Identifier: AGPL-3.0-only
"""AURAL signal profiles (v1 and v2). The same source frames give the same evidence across input blocks."""

from __future__ import annotations

import math
import numbers
from functools import lru_cache

import numpy as np
import soundfile as sf
from scipy.fft import rfft
from scipy.signal import bilinear, resample_poly, sosfilt, tf2sos

from .errors import PocketError

PRODUCER = 'pocket.signal.rectangular/v1'
PRODUCER_V2 = 'pocket.signal.rectangular/v2'
SIGNAL_PRODUCERS = (PRODUCER, PRODUCER_V2)
DROPOUT_PRODUCER = 'pocket.signal.low-end-dropouts/v1'
DROPOUT_LAYER = 'x.pocket.low_end_dropouts'
LOUDNESS_PRODUCER = 'pocket.signal.loudness/v1'
LOUDNESS_LAYER = 'signal.loudness'
LAYER = 'signal.window'
_BANDS = ((35, 180), (180, 2000), (2000, 6000))
# Universal, non-genre-specific extended spectral bands for pocket.signal.rectangular/v2.
_EXTENDED_BANDS = (
    ('sub_power', 35, 180),
    ('low_mid_power', 180, 500),
    ('presence_power', 1000, 4000),
    ('brilliance_power', 4800, 10000),
    ('air_power', 10000, 18000),
)
# Bound temporary FFT arrays even when given an entire set as a single input block.
_BATCH_SAMPLES = 262_144


def _band_slices(frames, rate, band_specs=_BANDS):
    bands = []
    for item in band_specs:
        low, high = (item[1], item[2]) if len(item) == 3 else item
        first = (low * frames + rate - 1) // rate
        end = (high * frames + rate - 1) // rate
        bands.append(slice(first, end) if 2 * high <= rate and first < end else None)
    return bands


@lru_cache(maxsize=8)
def _frequency_layout(frames, rate):
    return (
        np.fft.rfftfreq(frames, 1.0 / rate),
        _band_slices(frames, rate, _BANDS),
        _band_slices(frames, rate, _EXTENDED_BANDS),
    )


def _measure(windows, rate, *, extended=False):
    """Measure a bounded batch of equal-length (frames, channels) windows."""
    samples = np.ascontiguousarray(windows, dtype=np.float64)
    if not np.isfinite(samples).all():
        raise PocketError('AURAL signal samples must be finite')
    count, frames, channels = samples.shape
    with np.errstate(over='raise', invalid='raise', divide='raise', under='ignore'):
        channel_energy = np.mean(np.square(samples), axis=1)
        rms = np.sqrt(channel_energy)
        mean_square = channel_energy.mean(axis=1)
        peak = np.abs(samples).max(axis=(1, 2))
        correlation = np.full(count, np.nan)
        if channels == 2 and frames >= 2:
            centered = samples - samples.mean(axis=1, keepdims=True)
            norm = np.sqrt(np.sum(np.square(centered), axis=1))
            variable = ((np.ptp(samples, axis=1) > 0).all(axis=1) & (norm > 0).all(axis=1)
                        & (rms > 0).all(axis=1))
            # Normalize before the dot product so a quiet partner cannot underflow its denominator.
            unit = centered[variable] / norm[variable, None, :]
            correlation[variable] = np.clip(np.sum(unit[:, :, 0] * unit[:, :, 1], axis=1), -1, 1)

        # A short EOF tail still has valid levels. Require at least 20 ms and two
        # frames for spectral summaries. No padding, implicit extra context or taper.
        band_powers = [None] * len(_BANDS)
        ext_powers = [None] * len(_EXTENDED_BANDS)
        centroid = np.full(count, np.nan)
        flatness = np.full(count, np.nan)
        if frames >= 2 and frames * 50 >= rate:
            frequencies, bands, ext_bands = _frequency_layout(frames, rate)
            spectrum = rfft(samples, axis=1) / frames
            power = (spectrum.real ** 2 + spectrum.imag ** 2).mean(axis=2)
            power[:, 1:(None if frames % 2 else -1)] *= 2
            band_powers = [power[:, band].sum(axis=1) if band is not None else None for band in bands]
            if extended:
                ext_powers = [power[:, band].sum(axis=1) if band is not None else None for band in ext_bands]
            total = power.sum(axis=1)
            active = total > 0
            normalized = power[active] / total[active, None]
            centroid[active] = np.sum(normalized * frequencies, axis=1)
            # Geometric/arithmetic mean of the folded DC-through-Nyquist bin powers.
            # Any exact zero bin makes the geometric mean zero; silence has no shape.
            positive = (normalized > 0).all(axis=1)
            shapes = np.zeros(active.sum())
            shapes[positive] = np.exp(np.log(normalized[positive]).mean(axis=1)) * power.shape[1]
            flatness[active] = np.clip(shapes, 0.0, 1.0)

    for index in range(count):
        row = {
            'mean_square': float(mean_square[index]),
            'peak_abs': float(peak[index]),
            'channel_rms': rms[index].tolist(),
            'low_power': None if band_powers[0] is None else float(band_powers[0][index]),
            'mid_power': None if band_powers[1] is None else float(band_powers[1][index]),
            'high_power': None if band_powers[2] is None else float(band_powers[2][index]),
            'centroid_hz': None if np.isnan(centroid[index]) else float(centroid[index]),
            'flatness': None if np.isnan(flatness[index]) else float(flatness[index]),
            'stereo_correlation': None if np.isnan(correlation[index]) else float(correlation[index]),
        }
        if extended:
            for (key, _, _), arr in zip(_EXTENDED_BANDS, ext_powers):
                row[key] = None if arr is None else float(arr[index])
        yield row


def _window_frames(sample_rate):
    return max(1, (sample_rate + 5) // 10)


def _quantity(value, name, minimum=0.0, maximum=math.inf):
    try:
        valid = type(value) in (int, float) and math.isfinite(value) and minimum <= value <= maximum
    except OverflowError:
        valid = False
    if not valid:
        raise PocketError(f'Invalid AURAL signal quantity {name}')


def validate_window(value, start, end, source):
    """Check the native signal profile on input from an independent producer. Allow additive v2 keys."""
    rate, channels, total = source['sample_rate'], source['channels'], source['frames']
    width = _window_frames(rate)
    if (type(start) is not int or type(end) is not int or start < 0 or start >= total
            or start % width != 0 or end != min(start + width, total)):
        raise PocketError('Invalid AURAL signal window boundaries')
    if not isinstance(value, dict):
        raise PocketError('An AURAL signal window must be a JSON object')
    required = ('mean_square', 'peak_abs', 'channel_rms', 'low_power', 'mid_power', 'high_power',
                'centroid_hz', 'flatness', 'stereo_correlation')
    if any(key not in value for key in required):
        raise PocketError('AURAL signal window is missing a required measurement field')
    rms = value['channel_rms']
    if not isinstance(rms, list) or len(rms) != channels:
        raise PocketError('AURAL signal channel_rms must contain one amplitude per channel')
    for number in rms:
        _quantity(number, 'channel_rms')
    for key in ('mean_square', 'peak_abs'):
        _quantity(value[key], key)
    silent = value['peak_abs'] == 0
    if silent and (value['mean_square'] != 0 or any(rms)):
        raise PocketError('A silent AURAL window must have zero level')
    frames = end - start
    spectral = frames >= 2 and frames * 50 >= rate
    for key, band in zip(('low_power', 'mid_power', 'high_power'), _band_slices(frames, rate)):
        if spectral and band is not None:
            _quantity(value[key], key)
            if silent and value[key] != 0:
                raise PocketError(f'A silent AURAL window must have zero {key}')
        elif value[key] is not None:
            raise PocketError(f'AURAL {key} must be null for this window length or sample rate')
    for (key, _, _), band in zip(_EXTENDED_BANDS, _band_slices(frames, rate, _EXTENDED_BANDS)):
        if key not in value:
            continue
        if spectral and band is not None:
            _quantity(value[key], key)
            if silent and value[key] != 0:
                raise PocketError(f'A silent AURAL window must have zero {key}')
        elif value[key] is not None:
            raise PocketError(f'AURAL {key} must be null for this window length or sample rate')
    centroid, flat = value['centroid_hz'], value['flatness']
    if not spectral or silent:
        if centroid is not None or flat is not None:
            raise PocketError('AURAL spectral shape is undefined for this window')
    elif centroid is None and flat is None:
        # Very small nonzero float audio can have a spectral power sum that rounds to zero.
        if value['mean_square'] >= np.finfo(np.float64).tiny:
            raise PocketError('AURAL spectral shape is missing in a nonsilent window')
    else:
        _quantity(centroid, 'centroid_hz', maximum=rate / 2)
        _quantity(flat, 'flatness', maximum=1.0)
    correlation = value['stereo_correlation']
    if correlation is not None:
        if channels != 2 or frames < 2 or not all(rms):
            raise PocketError('AURAL correlation requires two varying channels')
        _quantity(correlation, 'stereo_correlation', -1.0, 1.0)


def iter_signal_windows(blocks, sample_rate: int, channels: int, *, extended: bool = False):
    """Yield (start_frame, exclusive_end_frame, measurement) from normalized floating-point PCM.

    Blocks have shape (frames, channels), or (frames,) for mono. Each complete window
    can be consumed before the next block arrives. End of iteration finalizes the last partial window.
    """
    if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0
           for value in (sample_rate, channels)):
        raise PocketError('AURAL signal sample rate and channel count must be positive integers')
    width = _window_frames(sample_rate)
    batch_windows = max(1, _BATCH_SAMPLES // (width * channels))
    carry = np.empty((width, channels), np.float64)
    filled = 0
    start = 0
    try:
        for block in blocks:
            data = np.asarray(block)
            if data.ndim == 1 and channels == 1:
                data = data[:, None]
            if data.ndim != 2 or data.shape[1] != channels or data.dtype.kind != 'f':
                raise PocketError('AURAL signal blocks must be floating-point frames with the declared channels')
            if filled:
                take = min(width - filled, len(data))
                carry[filled:filled + take] = data[:take]
                filled += take
                data = data[take:]
                if filled < width:
                    continue
                yield start, start + width, next(_measure(carry[None, :, :], sample_rate, extended=extended))
                start += width
                filled = 0
            while len(data) >= width:
                batch_size = min(batch_windows, len(data) // width) * width
                windows = data[:batch_size].reshape(-1, width, channels)
                for value in _measure(windows, sample_rate, extended=extended):
                    yield start, start + width, value
                    start += width
                data = data[batch_size:]
            filled = len(data)
            carry[:filled] = data
        if filled:
            yield start, start + filled, next(_measure(carry[None, :filled, :], sample_rate, extended=extended))
    except FloatingPointError as exc:
        raise PocketError('AURAL signal sample magnitude exceeds the supported measurement range') from exc


def write_low_end_dropouts(
    writer,
    source: dict,
    low_windows: list[tuple[int, int, float | None]],
    *,
    drop_db: float = 12.0,
    min_duration_sec: float = 4.0,
    active_floor_dbfs: float = -55.0,
) -> dict:
    """Emit contiguous spans >= min_duration_sec where [35, 180) Hz drops >= drop_db below active median."""
    rate = source['sample_rate']
    frames = source['frames']
    writer.cover(DROPOUT_LAYER, DROPOUT_PRODUCER, 0, frames)
    valid_dbs = [
        10.0 * math.log10(p)
        for _, _, p in low_windows
        if p is not None and p > 0.0 and 10.0 * math.log10(p) >= active_floor_dbfs
    ]
    if not valid_dbs:
        return {
            'layer': DROPOUT_LAYER,
            'active_bass_median_dbfs': None,
            'threshold_dbfs': None,
            'dropouts': 0,
        }
    active_median_db = float(np.median(valid_dbs))
    threshold_db = active_median_db - drop_db
    min_frames = round(min_duration_sec * rate)

    spans = []
    cur_start = None
    cur_end = None
    cur_vals: list[float] = []

    def _flush():
        nonlocal cur_start, cur_end, cur_vals
        if cur_start is not None and cur_end is not None and (cur_end - cur_start) >= min_frames:
            mean_db = float(np.mean(cur_vals)) if cur_vals else -120.0
            spans.append((cur_start, cur_end, mean_db))
        cur_start = None
        cur_end = None
        cur_vals = []

    for lo, hi, power in low_windows:
        db = 10.0 * math.log10(power) if (power is not None and power > 0.0) else -120.0
        if db <= threshold_db:
            if cur_start is None:
                cur_start = lo
            cur_end = hi
            cur_vals.append(db)
        else:
            _flush()
    _flush()

    for lo, hi, mean_db in spans:
        writer.record(
            DROPOUT_LAYER,
            DROPOUT_PRODUCER,
            'hypothesis',
            lo,
            hi,
            {
                'label': 'low_end_dropout',
                'band_hz': [35, 180],
                'duration_sec': round((hi - lo) / rate, 4),
                'mean_low_dbfs': round(mean_db, 3),
                'active_bass_median_dbfs': round(active_median_db, 3),
                'drop_below_median_db': round(active_median_db - mean_db, 3),
                'threshold_drop_db': drop_db,
                'min_duration_sec': min_duration_sec,
            },
        )
    return {
        'layer': DROPOUT_LAYER,
        'active_bass_median_dbfs': round(active_median_db, 3),
        'threshold_dbfs': round(threshold_db, 3),
        'dropouts': len(spans),
    }


def validate_preloaded_pcm(
    preloaded_pcm: tuple[np.ndarray, int],
    *,
    sample_rate: int,
    channels: int | None = None,
    frames: int | None = None,
    check_finite: bool = True,
    context: str = 'AURAL analysis',
) -> tuple[np.ndarray, int]:
    """Validate and normalize a (pcm, sample_rate) pair to 2D float64 (frames, channels)."""
    if not isinstance(preloaded_pcm, (tuple, list)) or len(preloaded_pcm) != 2:
        raise PocketError('preloaded_pcm must be a (pcm, sample_rate) pair')
    raw_pcm, read_rate = preloaded_pcm
    if isinstance(read_rate, bool) or not isinstance(read_rate, numbers.Integral):
        raise PocketError(f'Decoded audio geometry does not match identified source for {context}')
    rate = int(read_rate)
    if rate != int(sample_rate):
        raise PocketError(f'Decoded audio geometry does not match identified source for {context}')
    arr = np.asarray(raw_pcm)
    if arr.dtype.kind != 'f':
        raise PocketError(f'Preloaded PCM must be floating-point audio for {context}')
    if arr.ndim == 1 and (channels is None or channels == 1):
        arr = arr[:, None]
    if arr.ndim != 2 or arr.shape[1] < 1:
        raise PocketError(f'Decoded audio geometry does not match identified source for {context}')
    if channels is not None and arr.shape[1] != int(channels):
        raise PocketError(f'Decoded audio geometry does not match identified source for {context}')
    if frames is not None and len(arr) != int(frames):
        raise PocketError(f'Decoded audio geometry does not match identified source for {context}')
    pcm = np.asarray(arr, dtype=np.float64)
    if check_finite and not np.isfinite(pcm).all():
        raise PocketError(f'{context} requires finite audio samples')
    return pcm, rate


def write_signal(
    path,
    source,
    writer,
    *,
    producer=PRODUCER,
    collect_low_windows: bool = False,
    preloaded_pcm: tuple[np.ndarray, int] | None = None,
):
    """Emit measurements and full coverage for an identified, complete audio file."""
    if producer not in SIGNAL_PRODUCERS:
        raise PocketError(f'Unsupported AURAL signal producer: {producer}')
    extended = producer == PRODUCER_V2
    end = 0
    rate, channels = source['sample_rate'], source['channels']
    low_windows: list[tuple[int, int, float | None]] = []
    width = _window_frames(rate)
    read_frames = width * max(1, _BATCH_SAMPLES // (width * channels))
    if preloaded_pcm is not None:
        pcm, _ = validate_preloaded_pcm(
            preloaded_pcm,
            sample_rate=rate,
            channels=channels,
            frames=source['frames'],
            check_finite=True,
            context='AURAL signal extraction',
        )
        blocks = (pcm[i : i + read_frames] for i in range(0, len(pcm), read_frames))
        for start, end, value in iter_signal_windows(blocks, rate, channels, extended=extended):
            writer.record(LAYER, producer, 'measurement', start, end, value)
            if collect_low_windows:
                low_windows.append((start, end, value['low_power']))
    else:
        try:
            with sf.SoundFile(path) as audio:
                if (audio.samplerate, audio.channels, len(audio)) != (rate, channels, source['frames']):
                    raise PocketError('Audio geometry changed before AURAL signal extraction')
                blocks = audio.blocks(blocksize=read_frames, dtype='float64', always_2d=True)
                for start, end, value in iter_signal_windows(blocks, rate, channels, extended=extended):
                    writer.record(LAYER, producer, 'measurement', start, end, value)
                    if collect_low_windows:
                        low_windows.append((start, end, value['low_power']))
        except (OSError, sf.LibsndfileError) as exc:
            raise PocketError(f'Cannot decode audio for AURAL signal extraction: {exc}') from exc
    if end != source['frames']:
        raise PocketError('Audio ended before the identified AURAL signal boundary')
    if end:
        writer.cover(LAYER, producer, 0, end)
    return low_windows if collect_low_windows else None


@lru_cache(maxsize=8)
def _k_weight_sos(sample_rate: int) -> np.ndarray:
    """ITU-R BS.1770-4 two-stage K-weighting filter (high-shelf + RLB high-pass) via bilinear transform."""
    f0 = 1681.974450955533
    g_db = 3.999843853973347
    q = 0.7071752369554196
    vh = 10.0 ** (g_db / 20.0)
    vb = vh ** 0.4996667741545416
    w0 = 2.0 * math.pi * f0
    b1_s = np.array([vh, vb * w0 / q, w0 * w0], dtype=np.float64)
    a1_s = np.array([1.0, w0 / q, w0 * w0], dtype=np.float64)
    b1_z, a1_z = bilinear(b1_s, a1_s, fs=float(sample_rate))

    f_hp = 38.13547087602444
    q_hp = 0.5003270373238773
    w_hp = 2.0 * math.pi * f_hp
    b2_s = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    a2_s = np.array([1.0, w_hp / q_hp, w_hp * w_hp], dtype=np.float64)
    b2_z, a2_z = bilinear(b2_s, a2_s, fs=float(sample_rate))

    sos1 = tf2sos(b1_z, a1_z)
    sos2 = tf2sos(b2_z, a2_z)
    return np.vstack([sos1, sos2])


def _true_peak_dbtp(pcm: np.ndarray) -> float:
    """Estimate 4x oversampled true peak in dBTP over bounded chunks."""
    if len(pcm) == 0:
        return -120.0
    peak = float(np.max(np.abs(pcm)))
    chunk = 65536
    for start in range(0, len(pcm), chunk):
        seg = pcm[start : start + chunk]
        if len(seg) >= 8:
            up = resample_poly(seg, 4, 1, axis=0)
            p_chunk = float(np.max(np.abs(up)))
            if p_chunk > peak:
                peak = p_chunk
    return 20.0 * math.log10(max(peak, 1e-12))


def measure_loudness_pcm(
    pcm: np.ndarray,
    sample_rate: int,
    *,
    compute_true_peak: bool = True,
) -> dict:
    """Measure BS.1770-4 K-weighted LUFS, gated active-body RMS, p9995/true peak, and crest factor."""
    data = np.asarray(pcm, dtype=np.float64)
    if data.ndim == 1:
        data = data[:, None]
    if data.ndim != 2 or len(data) == 0:
        raise PocketError('Loudness measurement requires non-empty 2D floating-point PCM')
    if not np.isfinite(data).all():
        raise PocketError('Loudness measurement requires finite PCM samples')

    abs_pcm = np.abs(data)
    sample_peak = float(np.max(abs_pcm))
    sample_peak_dbfs = 20.0 * math.log10(max(sample_peak, 1e-12))
    stride = 4 if len(data) >= 16384 else 1
    p9995_lin = float(np.percentile(abs_pcm[::stride], 99.95))
    p9995_dbfs = 20.0 * math.log10(max(p9995_lin, 1e-12))
    true_peak_dbtp = _true_peak_dbtp(data) if compute_true_peak else sample_peak_dbfs

    block_500 = max(1, int(round(0.5 * sample_rate)))
    n_blocks = len(data) // block_500
    if n_blocks >= 1:
        trimmed = data[: n_blocks * block_500].reshape(n_blocks, block_500, data.shape[1])
        ms_blocks = np.mean(trimmed * trimmed, axis=(1, 2))
        active = ms_blocks[ms_blocks >= 10.0 ** (-45.0 / 10.0)]
        body_ms = float(np.median(active)) if len(active) else float(np.mean(ms_blocks))
        if len(active) >= 2:
            active_db = 10.0 * np.log10(np.maximum(active, 1e-12))
            p90_db = float(np.percentile(active_db, 90.0))
            club_blocks = active[active_db >= max(-45.0, p90_db - 10.0)]
            club_body_ms = float(np.median(club_blocks)) if len(club_blocks) else body_ms
        else:
            club_body_ms = body_ms
    else:
        body_ms = float(np.mean(data * data))
        club_body_ms = body_ms
    active_rms_dbfs = 10.0 * math.log10(max(body_ms, 1e-12))
    body_rms_dbfs = 10.0 * math.log10(max(club_body_ms, 1e-12))

    if sample_rate >= 8000 and len(data) >= max(32, int(round(0.1 * sample_rate))):
        sos_k = _k_weight_sos(sample_rate)
        kw = sosfilt(sos_k, data, axis=0)
        ch_sq = kw * kw
        win_400 = max(1, int(round(0.4 * sample_rate)))
        hop_100 = max(1, int(round(0.1 * sample_rate)))
        if len(kw) >= win_400:
            cs = np.empty((len(kw) + 1, data.shape[1]), dtype=np.float64)
            cs[0] = 0.0
            np.cumsum(ch_sq, axis=0, out=cs[1:])
            starts = np.arange(0, len(kw) - win_400 + 1, hop_100)
            block_ms_ch = (cs[starts + win_400] - cs[starts]) / float(win_400)
            z_blocks = np.sum(block_ms_ch, axis=1)
        else:
            z_blocks = np.array([float(np.sum(np.mean(ch_sq, axis=0)))], dtype=np.float64)

        l_blocks = -0.691 + 10.0 * np.log10(np.maximum(z_blocks, 1e-18))
        abs_mask = l_blocks > -70.0
        if np.any(abs_mask):
            z_abs = z_blocks[abs_mask]
            gamma_r = -0.691 + 10.0 * math.log10(max(float(np.mean(z_abs)), 1e-18)) - 10.0
            rel_mask = abs_mask & (l_blocks > gamma_r)
            z_rel = z_blocks[rel_mask] if np.any(rel_mask) else z_abs
            integrated_lufs = -0.691 + 10.0 * math.log10(max(float(np.mean(z_rel)), 1e-18))
        else:
            integrated_lufs = -70.0
    else:
        integrated_lufs = active_rms_dbfs

    crest_factor_db = p9995_dbfs - active_rms_dbfs
    peak_crest_factor_db = sample_peak_dbfs - active_rms_dbfs
    return {
        'integrated_lufs': round(float(integrated_lufs), 3),
        'active_rms_dbfs': round(float(active_rms_dbfs), 3),
        'body_rms_dbfs': round(float(body_rms_dbfs), 3),
        'sample_peak_dbfs': round(float(sample_peak_dbfs), 3),
        'p9995_dbfs': round(float(p9995_dbfs), 3),
        'p9995_linear': round(float(p9995_lin), 6),
        'true_peak_dbtp': round(float(true_peak_dbtp), 3),
        'crest_factor_db': round(float(crest_factor_db), 3),
        'peak_crest_factor_db': round(float(peak_crest_factor_db), 3),
        'k_weighted_method': 'bs1770_4_gated/v1',
    }


def measure_span_loudness(
    audio_path: str,
    start_sec: float = 0.0,
    end_sec: float | None = None,
    *,
    compute_true_peak: bool = False,
) -> dict:
    """Measure loudness and peak headroom over a bounded source-audio span [start_sec, end_sec)."""
    try:
        with sf.SoundFile(audio_path) as af:
            sr = int(af.samplerate)
            total = int(af.frames)
            f0 = max(0, min(total - 1, int(round(max(0.0, float(start_sec)) * sr))))
            f1 = total if end_sec is None else max(f0 + 1, min(total, int(round(float(end_sec) * sr))))
            af.seek(f0)
            pcm = af.read(f1 - f0, dtype='float64', always_2d=True)
    except (OSError, sf.LibsndfileError) as exc:
        raise PocketError(f'Cannot decode audio for span loudness measurement: {exc}') from exc
    return measure_loudness_pcm(pcm, sr, compute_true_peak=compute_true_peak)


def write_loudness_profile(
    audio_path: str,
    source: dict,
    writer,
    *,
    window_sec: float = 16.0,
    preloaded_pcm: tuple[np.ndarray, int] | None = None,
) -> dict:
    """Emit whole-recording and windowed signal.loudness records to an AURAL writer."""
    rate = int(source['sample_rate'])
    frames = int(source['frames'])
    channels = source.get('channels')
    if preloaded_pcm is None:
        pcm, read_rate = sf.read(audio_path, dtype='float64', always_2d=True)
        if read_rate != rate or len(pcm) != frames or (channels is not None and pcm.shape[1] != channels):
            raise PocketError('Decoded audio geometry does not match identified source for loudness profile')
        if not np.isfinite(pcm).all():
            raise PocketError('Loudness profile requires finite audio samples')
    else:
        pcm, _ = validate_preloaded_pcm(
            preloaded_pcm,
            sample_rate=rate,
            channels=channels,
            frames=frames,
            check_finite=True,
            context='loudness profile',
        )

    whole = measure_loudness_pcm(pcm, rate, compute_true_peak=True)
    writer.cover(LOUDNESS_LAYER, LOUDNESS_PRODUCER, 0, frames)
    writer.record(
        LOUDNESS_LAYER,
        LOUDNESS_PRODUCER,
        'measurement',
        0,
        frames,
        {'scope': 'whole_recording', **whole},
    )

    win_frames = max(1, int(round(window_sec * rate)))
    window_count = 0
    if frames > win_frames:
        for lo in range(0, frames, win_frames):
            hi = min(frames, lo + win_frames)
            if hi - lo < max(32, int(round(0.5 * rate))):
                continue
            w_val = measure_loudness_pcm(pcm[lo:hi], rate, compute_true_peak=False)
            writer.record(
                LOUDNESS_LAYER,
                LOUDNESS_PRODUCER,
                'measurement',
                lo,
                hi,
                {
                    'scope': 'window',
                    'integrated_lufs': w_val['integrated_lufs'],
                    'active_rms_dbfs': w_val['active_rms_dbfs'],
                    'p9995_dbfs': w_val['p9995_dbfs'],
                    'crest_factor_db': w_val['crest_factor_db'],
                },
            )
            window_count += 1

    return {
        'layer': LOUDNESS_LAYER,
        'producer': LOUDNESS_PRODUCER,
        'window_count': window_count,
        **whole,
    }


def read_loudness_profile(aural_path: str) -> dict | None:
    """Read the whole-recording signal.loudness record from an AURAL edition if present."""
    import json as _json
    from .aural_store import _reader

    with _reader(aural_path) as (db, _meta):
        for row in db.execute(
            "SELECT value FROM records WHERE layer=? ORDER BY id",
            (LOUDNESS_LAYER,),
        ):
            val = _json.loads(row['value'])
            if val.get('scope') == 'whole_recording':
                return val
    return None
