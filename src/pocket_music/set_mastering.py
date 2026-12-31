# SPDX-License-Identifier: AGPL-3.0-only
"""3D Mid/Side club mastering for a rendered DJ set (``pocket.set-master/v1``).

Reads one stereo master render and writes a *new* file through this chain:

1. 28 Hz 4th-order Butterworth subsonic high-pass.
2. Mid/Side soundstage EQ (Mid low-punch peak, low-mid mud/box cuts, vocal and
   snare presence lift; Side mono-sub high-pass, Side mud cut, Side air shelf,
   subtle width trim) guarded by a mono-PA phase-correlation check.
3. Program-glue VCA whose detector is high-passed (default 135 Hz) so sub-bass
   kicks do not pump or duck vocals.
4. K-weighted (ITU-R BS.1770) integrated-loudness targeting, a soft-knee shaver
   and a 4x-oversampled lookahead true-peak limiter.

The result is a measured receipt. It is physical evidence about the output
file, never a listening verdict (``musical_verdict`` is always ``None``).
The source file is never modified and an existing output is never replaced.
"""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from scipy.ndimage import maximum_filter1d, uniform_filter1d
from scipy.signal import butter, resample_poly, sosfilt

from .errors import PocketError

SCHEMA = "pocket.set-master/v1"
PUMPING_WARNING_GR_DB = 4.0
_VALID_SUBTYPES = ("PCM_24", "FLOAT")

#: Default soundstage EQ. Every key can be overridden through ``eq``.
DEFAULT_EQ: dict[str, float] = {
    "hpf_hz": 28.0,
    "mid_punch_hz": 54.0, "mid_punch_db": 1.5, "mid_punch_q": 1.1,
    "mid_mud_hz": 255.0, "mid_mud_db": -1.8, "mid_mud_q": 1.0,
    "mid_box_hz": 430.0, "mid_box_db": -1.2, "mid_box_q": 1.2,
    "mid_presence_hz": 2750.0, "mid_presence_db": 1.4, "mid_presence_q": 0.9,
    "side_hpf_hz": 125.0,
    "side_mud_hz": 310.0, "side_mud_db": -2.5, "side_mud_q": 0.9,
    "side_air_hz": 7500.0, "side_air_db": 2.0,
    "width_trim_db": -0.5,
}

_MAX_NARROWING_DB = 6.0


# ----------------------------------------------------------------- filters --
def _peaking_sos(fs: float, f0: float, gain_db: float, q: float) -> np.ndarray:
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * f0 / fs
    alpha = math.sin(w0) / (2.0 * q)
    cw = math.cos(w0)
    b0, b1, b2 = 1.0 + alpha * a, -2.0 * cw, 1.0 - alpha * a
    a0, a1, a2 = 1.0 + alpha / a, -2.0 * cw, 1.0 - alpha / a
    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]])


def _high_shelf_sos(fs: float, f0: float, gain_db: float, q: float = 0.7071) -> np.ndarray:
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * f0 / fs
    alpha = math.sin(w0) / (2.0 * q)
    cw = math.cos(w0)
    sa = 2.0 * math.sqrt(a) * alpha
    b0 = a * ((a + 1) + (a - 1) * cw + sa)
    b1 = -2.0 * a * ((a - 1) + (a + 1) * cw)
    b2 = a * ((a + 1) + (a - 1) * cw - sa)
    a0 = (a + 1) - (a - 1) * cw + sa
    a1 = 2.0 * ((a - 1) - (a + 1) * cw)
    a2 = (a + 1) - (a - 1) * cw - sa
    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]])


def _eq_sos(fs: float, cfg: dict[str, float]) -> tuple[np.ndarray | None, np.ndarray | None]:
    nyq = 0.45 * fs
    mid = [_peaking_sos(fs, cfg[f"{k}_hz"], cfg[f"{k}_db"], cfg[f"{k}_q"])
           for k in ("mid_punch", "mid_mud", "mid_box", "mid_presence")
           if abs(cfg[f"{k}_db"]) > 1e-9 and cfg[f"{k}_hz"] < nyq]
    side = []
    if cfg["side_hpf_hz"] > 0.0:
        side.append(butter(2, cfg["side_hpf_hz"], btype="highpass", fs=fs, output="sos"))
    if abs(cfg["side_mud_db"]) > 1e-9 and cfg["side_mud_hz"] < nyq:
        side.append(_peaking_sos(fs, cfg["side_mud_hz"], cfg["side_mud_db"], cfg["side_mud_q"]))
    if abs(cfg["side_air_db"]) > 1e-9 and cfg["side_air_hz"] < nyq:
        side.append(_high_shelf_sos(fs, cfg["side_air_hz"], cfg["side_air_db"]))
    return (np.vstack(mid) if mid else None), (np.vstack(side) if side else None)


# ---------------------------------------------------------------- measures --
def _k_weight(x: np.ndarray, fs: float) -> np.ndarray:
    """ITU-R BS.1770 K-weighting (high shelf + RLB high-pass) for any sample rate."""
    g, q, fc = 3.999843853973347, 0.7071752369554196, 1681.9744509555319
    k = math.tan(math.pi * fc / fs)
    vh = 10.0 ** (g / 20.0)
    vb = vh ** 0.4996667741545416
    a0 = 1.0 + k / q + k * k
    shelf = np.array([[(vh + vb * k / q + k * k) / a0, 2.0 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0,
                       1.0, 2.0 * (k * k - 1.0) / a0, (1.0 - k / q + k * k) / a0]])
    q2, fc2 = 0.5003270373253953, 38.13547087613982
    k2 = math.tan(math.pi * fc2 / fs)
    a02 = 1.0 + k2 / q2 + k2 * k2
    rlb = np.array([[1.0, -2.0, 1.0, 1.0, 2.0 * (k2 * k2 - 1.0) / a02, (1.0 - k2 / q2 + k2 * k2) / a02]])
    return sosfilt(np.vstack([shelf, rlb]), x, axis=0)


def _lufs(x: np.ndarray, fs: int) -> float:
    """Gated integrated loudness (BS.1770-4); ``-inf`` when nothing passes the gate."""
    blk, hop = round(0.4 * fs), round(0.1 * fs)
    if x.shape[0] < blk:
        pad = np.zeros((blk - x.shape[0], x.shape[1]))
        x = np.vstack([x, pad])
    z = _k_weight(x, fs) ** 2
    cs = np.vstack([np.zeros((1, z.shape[1])), np.cumsum(z, axis=0)])
    starts = np.arange(0, z.shape[0] - blk + 1, hop)
    ms = (cs[starts + blk] - cs[starts]).sum(axis=1) / blk
    with np.errstate(divide="ignore"):
        loud = -0.691 + 10.0 * np.log10(ms)
    gated = ms[loud > -70.0]
    if gated.size == 0:
        return float("-inf")
    rel = -0.691 + 10.0 * math.log10(float(np.mean(gated))) - 10.0
    keep = ms[loud > max(-70.0, rel)]
    if keep.size == 0:
        return float("-inf")
    return -0.691 + 10.0 * math.log10(float(np.mean(keep)))


def _true_peak_env(x: np.ndarray, chunk_frames: int = 2_160_000, pad: int = 512) -> np.ndarray:
    """Per-sample 4x-oversampled peak magnitude over [n, n+1), max across channels (chunked for low RAM on full sets)."""
    n = x.shape[0]
    if n <= chunk_frames:
        up = resample_poly(x, 4, 1, axis=0)
        mag = np.max(np.abs(up), axis=1)[: 4 * n]
        return np.max(mag.reshape(n, 4), axis=1)
    env = np.empty(n, dtype=np.float64)
    for i0 in range(0, n, chunk_frames):
        i1 = min(n, i0 + chunk_frames)
        p0 = max(0, i0 - pad)
        p1 = min(n, i1 + pad)
        seg = x[p0:p1]
        up = resample_poly(seg, 4, 1, axis=0)
        mag = np.max(np.abs(up), axis=1)[: 4 * len(seg)]
        pk = np.max(mag.reshape(len(seg), 4), axis=1)
        s0 = i0 - p0
        env[i0:i1] = pk[s0 : s0 + (i1 - i0)]
    return env


def _db(v: float) -> float:
    return 20.0 * math.log10(max(float(v), 1e-12))


def _mono_correlation_min(x: np.ndarray, fs: int) -> float:
    """Minimum per-second L/R correlation across non-silent windows (1.0 when none)."""
    win = fs
    worst = 1.0
    for start in range(0, x.shape[0] - win + 1, win):
        seg = x[start:start + win]
        el, er = float(np.dot(seg[:, 0], seg[:, 0])), float(np.dot(seg[:, 1], seg[:, 1]))
        if _db(math.sqrt((el + er) / (2.0 * win))) < -60.0 or el <= 0.0 or er <= 0.0:
            continue
        worst = min(worst, float(np.dot(seg[:, 0], seg[:, 1])) / math.sqrt(el * er))
    return worst


# ------------------------------------------------------------- VCA program glue
def _vca_glue(x: np.ndarray, fs: int, *, hpf_hz: float, ratio: float, attack_ms: float,
              release_ms: float, threshold_db: float | None, knee_db: float = 4.0
              ) -> tuple[np.ndarray, dict[str, float]]:
    """Stereo-linked feed-forward glue compressor with an optionally high-passed detector."""
    det = x
    if hpf_hz > 0.0:
        det = sosfilt(butter(4, hpf_hz, btype="highpass", fs=fs, output="sos"), x, axis=0)
    hop = max(1, fs // 1000)
    nb = x.shape[0] // hop
    if nb < 2:
        return x, {"avg": 0.0, "max": 0.0, "threshold_db": float("nan")}
    p = (det[: nb * hop, 0] ** 2 + det[: nb * hop, 1] ** 2) / 2.0
    lvl = 10.0 * np.log10(np.maximum(p.reshape(nb, hop).mean(axis=1), 1e-12))
    full = 10.0 * np.log10(np.maximum(
        ((x[: nb * hop, 0] ** 2 + x[: nb * hop, 1] ** 2) / 2.0).reshape(nb, hop).mean(axis=1), 1e-12))
    active = full > -60.0
    if threshold_db is None:
        usable = lvl[lvl > -60.0]
        threshold_db = float(np.percentile(usable, 75.0)) if usable.size else 0.0

    over = lvl - threshold_db
    slope = 1.0 - 1.0 / ratio
    gr = np.where(over > knee_db / 2.0, slope * over, 0.0)
    knee = (over >= -knee_db / 2.0) & (over <= knee_db / 2.0)
    gr = np.where(knee, slope * (over + knee_db / 2.0) ** 2 / (2.0 * knee_db), gr)

    fc = fs / hop
    a_att = math.exp(-1.0 / (attack_ms / 1000.0 * fc))
    a_rel = math.exp(-1.0 / (release_ms / 1000.0 * fc))
    sm = np.empty(nb)
    y = 0.0
    for i, g in enumerate(gr.tolist()):
        c = a_att if g > y else a_rel
        y = c * y + (1.0 - c) * g
        sm[i] = y
    centers = (np.arange(nb) + 0.5) * hop
    gr_s = np.interp(np.arange(x.shape[0]), centers, sm)
    out = x * (10.0 ** (-gr_s / 20.0))[:, None]
    stats = {
        "avg": float(np.mean(sm[active])) if np.any(active) else 0.0,
        "max": float(np.max(sm)),
        "threshold_db": float(threshold_db),
    }
    return out, stats


# ---------------------------------------------------------- shaver + limiter --
def _soft_knee_shaver(x: np.ndarray, ceiling_lin: float, knee_db: float) -> np.ndarray:
    knee = ceiling_lin * 10.0 ** (-knee_db / 20.0)
    ax = np.abs(x)
    span = ceiling_lin - knee
    shaped = knee + span * np.tanh((ax - knee) / span)
    return np.where(ax > knee, np.sign(x) * shaped, x)


def _true_peak_limit(x: np.ndarray, fs: int, ceiling_lin: float, lookahead_ms: float,
                     release_ms: float) -> tuple[np.ndarray, float]:
    peak = _true_peak_env(x)
    need_db = np.maximum(0.0, 20.0 * np.log10(np.maximum(peak, 1e-12) / ceiling_lin))
    if not np.any(need_db > 0.0):
        return x, 0.0
    n_a = max(1, round(fs * lookahead_ms / 1000.0))
    hold = maximum_filter1d(need_db, size=2 * n_a + 1, mode="nearest")
    att = uniform_filter1d(hold, size=2 * n_a + 1, mode="nearest")
    block = max(1, fs // 1000)
    nbk = -(-att.size // block)
    padded = np.zeros(nbk * block)
    padded[: att.size] = att
    bmax = padded.reshape(nbk, block).max(axis=1)
    coef = math.exp(-block / (fs * release_ms / 1000.0))
    rel = np.empty(nbk)
    r = 0.0
    for i, v in enumerate(bmax.tolist()):
        r = v if v > r * coef else r * coef
        rel[i] = r
    stair = np.repeat(rel, block)[: att.size]
    size = 2 * block + 1
    smooth = uniform_filter1d(maximum_filter1d(stair, size=size, mode="nearest"), size=size, mode="nearest")
    smooth = np.maximum(smooth, att)
    return x * (10.0 ** (-smooth / 20.0))[:, None], float(np.max(smooth))


def _cos_tail_fade(x: np.ndarray, fs: int, seconds: float) -> np.ndarray:
    n = min(x.shape[0], round(seconds * fs))
    if n < 2:
        return x
    out = x.copy()
    out[-n:] *= (0.5 * (1.0 + np.cos(np.pi * np.arange(n) / (n - 1))))[:, None]
    return out


# ------------------------------------------------------------------- public --
def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def set_master_render(
    source_path: str,
    output_path: str,
    target_lufs: float = -8.75,
    ceiling_dbtp: float = -1.0,
    sidechain_hpf_hz: float = 135.0,
    vca_ratio: float = 1.65,
    attack_ms: float = 55.0,
    release_ms: float = 145.0,
    vca_threshold_db: float | None = None,
    min_mono_correlation: float = 0.35,
    tail_fade_sec: float | None = None,
    eq: dict[str, float] | None = None,
    shaver_knee_db: float = 3.0,
    limiter_lookahead_ms: float = 5.0,
    limiter_release_ms: float = 80.0,
    subtype: str = "PCM_24",
) -> dict[str, Any]:
    """Master a stereo set render for club playback into a new file and return a measured receipt.

    Chain: 28 Hz subsonic high-pass, Mid/Side soundstage EQ with a mono-PA
    correlation check, a glue VCA whose detector is high-passed at
    ``sidechain_hpf_hz`` (``0`` selects a wideband detector) so sub-bass kicks do
    not pump vocals, K-weighted loudness targeting, a soft-knee shaver and a
    4x-oversampled lookahead true-peak limiter. ``eq`` overrides any key of the
    documented default EQ table. ``source_path`` is never modified and
    ``output_path`` must not already exist. The receipt is measurement only and
    carries no musical verdict; ``pumping_warning`` is set when the glue VCA
    exceeds 4 dB of gain reduction.
    """
    for name, val in (("target_lufs", target_lufs), ("ceiling_dbtp", ceiling_dbtp),
                      ("sidechain_hpf_hz", sidechain_hpf_hz), ("vca_ratio", vca_ratio),
                      ("attack_ms", attack_ms), ("release_ms", release_ms),
                      ("min_mono_correlation", min_mono_correlation),
                      ("shaver_knee_db", shaver_knee_db), ("limiter_lookahead_ms", limiter_lookahead_ms),
                      ("limiter_release_ms", limiter_release_ms)):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
            raise PocketError(f"{name} must be a finite number", code="invalid_arguments")
    if not -30.0 <= target_lufs <= -5.0:
        raise PocketError("target_lufs must be within [-30.0, -5.0] LUFS", code="invalid_arguments")
    if not -12.0 <= ceiling_dbtp <= 0.0:
        raise PocketError("ceiling_dbtp must be within [-12.0, 0.0] dBTP", code="invalid_arguments")
    if sidechain_hpf_hz < 0.0 or vca_ratio < 1.0 or attack_ms <= 0.0 or release_ms <= 0.0:
        raise PocketError("sidechain_hpf_hz >= 0, vca_ratio >= 1, attack_ms > 0 and release_ms > 0 are required",
                          code="invalid_arguments")
    if not -1.0 <= min_mono_correlation <= 1.0:
        raise PocketError("min_mono_correlation must be within [-1.0, 1.0]", code="invalid_arguments")
    if shaver_knee_db <= 0.0 or limiter_lookahead_ms <= 0.0 or limiter_release_ms <= 0.0:
        raise PocketError("shaver_knee_db, limiter_lookahead_ms and limiter_release_ms must be positive",
                          code="invalid_arguments")
    if vca_threshold_db is not None and (isinstance(vca_threshold_db, bool)
                                         or not isinstance(vca_threshold_db, (int, float))
                                         or not math.isfinite(vca_threshold_db)):
        raise PocketError("vca_threshold_db must be a finite number or null", code="invalid_arguments")
    if tail_fade_sec is not None and (isinstance(tail_fade_sec, bool)
                                      or not isinstance(tail_fade_sec, (int, float))
                                      or not math.isfinite(tail_fade_sec) or tail_fade_sec <= 0.0):
        raise PocketError("tail_fade_sec must be a positive finite number of seconds or null",
                          code="invalid_arguments")
    if subtype not in _VALID_SUBTYPES:
        raise PocketError(f"subtype must be one of {_VALID_SUBTYPES}", code="invalid_arguments")
    cfg = dict(DEFAULT_EQ)
    if eq is not None:
        if not isinstance(eq, dict):
            raise PocketError("eq must be an object of numeric overrides", code="invalid_arguments")
        for key, val in eq.items():
            if key not in DEFAULT_EQ:
                raise PocketError(f"Unknown eq key {key!r}; valid keys: {sorted(DEFAULT_EQ)}",
                                  code="invalid_arguments")
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
                raise PocketError(f"eq[{key!r}] must be a finite number", code="invalid_arguments")
            cfg[key] = float(val)

    if not isinstance(source_path, str) or not source_path.strip():
        raise PocketError("source_path must be a non-empty path string", code="invalid_arguments")
    if not isinstance(output_path, str) or not output_path.strip():
        raise PocketError("output_path must be a non-empty path string", code="invalid_arguments")
    src = Path(source_path).expanduser().resolve()
    raw_out = Path(output_path).expanduser()
    out = raw_out.resolve()
    if raw_out.exists() or raw_out.is_symlink() or out.exists():
        raise PocketError(f"set_master_render output_path already exists; refusing to overwrite: {raw_out}",
                          code="invalid_request")
    if out == src:
        raise PocketError("output_path must differ from source_path", code="invalid_request")
    fmt = {".wav": "WAV", ".flac": "FLAC"}.get(out.suffix.lower())
    if fmt is None or (fmt == "FLAC" and subtype == "FLOAT"):
        raise PocketError("output_path must end in .wav (PCM_24 or FLOAT) or .flac (PCM_24)",
                          code="invalid_arguments")
    if not src.is_file():
        raise PocketError(f"Audio file not found: {src}", code="io_error")
    try:
        pcm, sr = sf.read(str(src), dtype="float64", always_2d=True)
    except (OSError, sf.SoundFileError) as exc:
        raise PocketError(f"Cannot decode audio file {src}: {exc}", code="io_error") from exc
    sr = int(sr)
    if pcm.shape[1] != 2:
        raise PocketError(f"set_master_render requires a stereo source; got {pcm.shape[1]} channel(s)",
                          code="invalid_arguments",
                          hint="Render the set to a stereo file; Pocket does not silently up/down-mix.")
    if not np.all(np.isfinite(pcm)):
        raise PocketError(f"Audio contains non-finite samples: {src}", code="evidence_mismatch")
    if sr < 32000:
        raise PocketError("sample rate must be at least 32 kHz for the club mastering chain", code="invalid_arguments")
    if sidechain_hpf_hz >= 0.4 * sr:
        raise PocketError("sidechain_hpf_hz must be below 0.4 x the sample rate", code="invalid_arguments")
    src_sha = _sha256(src)
    in_lufs = _lufs(pcm, sr)
    if not math.isfinite(in_lufs):
        raise PocketError("Source is silent or below the loudness gate; nothing to master",
                          code="evidence_mismatch")

    # 1. subsonic high-pass
    x = pcm
    if cfg["hpf_hz"] > 0.0:
        x = sosfilt(butter(4, cfg["hpf_hz"], btype="highpass", fs=sr, output="sos"), x, axis=0)

    # 2. Mid/Side soundstage EQ + mono-PA check
    mid = (x[:, 0] + x[:, 1]) / 2.0
    side = (x[:, 0] - x[:, 1]) / 2.0
    mid_sos, side_sos = _eq_sos(sr, cfg)
    if mid_sos is not None:
        mid = sosfilt(mid_sos, mid)
    if side_sos is not None:
        side = sosfilt(side_sos, side)
    side_scale = 10.0 ** (cfg["width_trim_db"] / 20.0)

    def _lr(scale: float) -> np.ndarray:
        return np.stack([mid + side * scale, mid - side * scale], axis=1)

    x = _lr(side_scale)
    corr_pre = _mono_correlation_min(x, sr)
    narrowed_db = 0.0
    warnings: list[str] = []
    while corr_pre < min_mono_correlation and narrowed_db < _MAX_NARROWING_DB - 1e-9:
        narrowed_db += 1.0
        x = _lr(side_scale * 10.0 ** (-narrowed_db / 20.0))
        corr_pre = _mono_correlation_min(x, sr)
    if corr_pre < min_mono_correlation:
        warnings.append(
            f"MONO_COLLAPSE_RISK(min_corr={corr_pre:.2f}<{min_mono_correlation:.2f}) after "
            f"{_MAX_NARROWING_DB:.0f} dB side narrowing; the source itself is out of phase")

    # 3. high-passed-sidechain VCA program glue
    x, vca = _vca_glue(x, sr, hpf_hz=sidechain_hpf_hz, ratio=vca_ratio, attack_ms=attack_ms,
                       release_ms=release_ms, threshold_db=vca_threshold_db)

    # 4. loudness targeting + shaver + true-peak limiter
    ceiling_lin = 10.0 ** (ceiling_dbtp / 20.0)
    inner_lin = ceiling_lin * 10.0 ** (-0.1 / 20.0)  # 0.1 dB guard for oversampling estimate error
    base_lufs = _lufs(x, sr)
    gain_db = target_lufs - base_lufs if math.isfinite(base_lufs) else 0.0
    best: tuple[float, np.ndarray, float, float] | None = None
    iterations = 0
    for iterations in range(1, 11):
        y = _soft_knee_shaver(x * 10.0 ** (gain_db / 20.0), inner_lin, shaver_knee_db)
        y, lim_gr = _true_peak_limit(y, sr, inner_lin, limiter_lookahead_ms, limiter_release_ms)
        if tail_fade_sec is not None:
            y = _cos_tail_fade(y, sr, float(tail_fade_sec))
        got = _lufs(y, sr)
        err = target_lufs - got if math.isfinite(got) else 0.0
        if best is None or abs(err) < abs(best[2]):
            best = (gain_db, y, err, lim_gr)
        if abs(err) <= 0.05:
            break
        gain_db += err
    assert best is not None
    gain_db, y, err, lim_gr = best

    out_lufs = _lufs(y, sr)
    tp = float(np.max(_true_peak_env(y)))
    sample_peak = float(np.max(np.abs(y)))
    rms = float(np.sqrt(np.mean(y * y)))
    corr_out = _mono_correlation_min(y, sr)
    if abs(err) > 0.1:
        warnings.append(f"TARGET_LUFS_NOT_MET(error={err:+.2f}LU)")
    if vca["max"] > PUMPING_WARNING_GR_DB:
        warnings.append(f"PUMPING_WARNING(max_vca_gr_db={vca['max']:.2f}>{PUMPING_WARNING_GR_DB:.1f})")

    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        with sf.SoundFile(str(out), mode="x", samplerate=sr, channels=2, format=fmt, subtype=subtype) as fh:
            fh.write(y)
    except FileExistsError as exc:
        raise PocketError(f"set_master_render output_path already exists; refusing to overwrite: {out}",
                          code="invalid_request") from exc
    except (OSError, sf.SoundFileError) as exc:
        raise PocketError(f"Cannot write {out}: {exc}", code="io_error") from exc

    return {
        "schema": SCHEMA,
        "source_path": str(src),
        "source_sha256": src_sha,
        "output_path": str(out),
        "output_sha256": _sha256(out),
        "sample_rate": sr,
        "subtype": subtype,
        "duration_sec": round(pcm.shape[0] / sr, 3),
        "target_lufs": float(target_lufs),
        "ceiling_dbtp": float(ceiling_dbtp),
        "sidechain_hpf_hz": float(sidechain_hpf_hz),
        "vca": {"ratio": float(vca_ratio), "attack_ms": float(attack_ms), "release_ms": float(release_ms),
                "threshold_db": round(vca["threshold_db"], 2)},
        "eq": cfg,
        "in_lufs": round(in_lufs, 2),
        "out_lufs": round(out_lufs, 2),
        "lufs_error_db": round(float(err), 3),
        "makeup_gain_db": round(float(gain_db), 2),
        "iterations": iterations,
        "avg_vca_gr_db": round(vca["avg"], 3),
        "max_vca_gr_db": round(vca["max"], 3),
        "max_tp_lim_gr_db": round(lim_gr, 3),
        "out_peak_dbtp": round(_db(tp), 2),
        "out_sample_peak_dbfs": round(_db(sample_peak), 2),
        "crest_db": round(_db(sample_peak) - _db(rms), 2),
        "mono_correlation_min": round(corr_out, 3),
        "min_mono_correlation": float(min_mono_correlation),
        "width_narrowed_db": narrowed_db,
        "pumping_warning": bool(vca["max"] > PUMPING_WARNING_GR_DB),
        "tail_fade_sec": None if tail_fade_sec is None else float(tail_fade_sec),
        "warnings": warnings,
        "musical_verdict": None,
    }
