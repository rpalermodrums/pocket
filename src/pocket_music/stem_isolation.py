# SPDX-License-Identifier: AGPL-3.0-only
"""Deterministic EQ/M-S stem carving and formalized SAM Audio (plus custom-adapter) stem separation.

Pure EQ + Mid/Side carving (`stem_extract_eq`) is the zero-artifact default when a clean
spectral pocket or breakdown exists. When ML source separation is required on dense mixtures,
Meta SAM Audio (`adapter="sam_audio_v1"`) is the strongly recommended first-class backend;
a generic `adapter="custom_subprocess_v1"` hook is also supported for third-party local models.
Demucs is deprecated and not recommended due to tonal smear on exposed vocals.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import os
import re
import signal
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfilt, sosfiltfilt

from .assets import identify_audio, sha256_file
from .aural_drum_grid import DRUM_BANDS, _detect_band_attacks, compute_beat_locked_warps
from .aural_store import _reader
from .errors import PocketError

EXTRACT_SCHEMA = "pocket.stem-extract/v1"
INSPECT_SCHEMA = "pocket.stem-model-inspect/v1"
SEPARATION_SCHEMA = "pocket.stem-separation/v1"
FISSION_SCHEMA = "pocket.stem-fission/v1"

SUPPORTED_ADAPTERS = ("sam_audio_v1", "stem_fission_v1", "custom_subprocess_v1")
SUPPORTED_DEVICES = ("auto", "metal", "cpu")
SUPPORTED_FISSION_MODELS = ("v1-Small", "v1-Large", "dereverb-v1-Large")
SUPPORTED_FISSION_QUALITIES = ("medium", "high", "highest")
SUPPORTED_FISSION_DTYPES = ("auto", "bfloat16", "float32")
FISSION_MODEL_STEMS = {
    "v1-Small": ("vocals", "drums", "bass", "other"),
    "v1-Large": ("vocals", "drums", "bass", "other"),
    "dereverb-v1-Large": ("vocals", "reverb"),
}
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _check_text(value, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PocketError(f"{name} must be a nonempty string")
    return value


def _check_finite(value, name: str, lo: float | None = None, hi: float | None = None) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise PocketError(f"{name} must be a finite number")
    val = float(value)
    if lo is not None and val < lo:
        raise PocketError(f"{name} must be >= {lo}")
    if hi is not None and val > hi:
        raise PocketError(f"{name} must be <= {hi}")
    return val


def _check_device(device: str) -> str:
    if device not in SUPPORTED_DEVICES:
        raise PocketError(f"Unsupported device {device!r}; expected one of {SUPPORTED_DEVICES}")
    return device


def _stereo_correlation(pcm: np.ndarray) -> float:
    if pcm.shape[1] < 2 or len(pcm) == 0:
        return 1.0
    left = pcm[:, 0]
    right = pcm[:, 1]
    denom = float(np.sqrt(np.sum(left * left) * np.sum(right * right)))
    if denom <= 1e-18:
        return 0.0
    return round(float(np.sum(left * right) / denom), 6)


def _rms_and_peak_dbfs(pcm: np.ndarray) -> tuple[float, float]:
    if pcm.size == 0:
        return -120.0, -120.0
    rms = float(np.sqrt(np.mean(pcm * pcm)))
    peak = float(np.max(np.abs(pcm)))
    rms_db = round(20.0 * math.log10(max(rms, 1e-12)), 4)
    peak_db = round(20.0 * math.log10(max(peak, 1e-12)), 4)
    return rms_db, peak_db


def _peaking_biquad_sos(freq_hz: float, gain_db: float, q: float, sample_rate: int) -> np.ndarray:
    a_lin = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * freq_hz / float(sample_rate)
    alpha = math.sin(w0) / (2.0 * q)
    cos_w0 = math.cos(w0)
    b0 = 1.0 + alpha * a_lin
    b1 = -2.0 * cos_w0
    b2 = 1.0 - alpha * a_lin
    a0 = 1.0 + alpha / a_lin
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha / a_lin
    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]], dtype=np.float64)


def _checkpoint_manifest_sha256(ckpt_path: Path) -> tuple[str, int]:
    """Compute a deterministic SHA-256 over a checkpoint file or directory metadata+contents."""
    if ckpt_path.is_file():
        return sha256_file(ckpt_path), 1
    if not ckpt_path.is_dir():
        raise PocketError("checkpoint_path must be an existing file or directory")
    files = sorted(p for p in ckpt_path.rglob("*") if p.is_file())
    if not files:
        raise PocketError("checkpoint_path directory contains no files")
    h = hashlib.sha256()
    for f in files:
        rel = f.relative_to(ckpt_path).as_posix()
        st = f.stat()
        # Hash file names, sizes, and small config files (<16 MiB); for large weight shards
        # hash head+tail+size to keep preflight fast while remaining tamper-evident.
        h.update(f"{rel}:{st.st_size}\n".encode())
        if st.st_size <= 16 * 1024 * 1024:
            h.update(f.read_bytes())
        else:
            with f.open("rb") as stream:
                h.update(stream.read(1024 * 1024))
                stream.seek(max(0, st.st_size - 1024 * 1024))
                h.update(stream.read(1024 * 1024))
    return h.hexdigest(), len(files)


def _find_nearest_attack_frame(
    aural_path: str,
    target_frame: int,
    sample_rate: int,
    max_window_ms: float,
) -> tuple[int, str] | None:
    half_frames = max(1, round(sample_rate * max_window_ms / 1000.0))
    lo = max(0, target_frame - half_frames)
    hi = target_frame + half_frames
    kicks: list[int] = []
    others: list[tuple[int, str]] = []
    with _reader(aural_path) as (db, _meta):
        for row in db.execute(
            "SELECT start_frame,value FROM records "
            "WHERE layer='rhythm.attack' AND start_frame >= ? AND start_frame <= ? "
            "ORDER BY start_frame,id",
            (lo, hi),
        ):
            val = json.loads(row["value"])
            band = str(val.get("band", "unknown"))
            pos = int(row["start_frame"])
            if band == "kick_attack":
                kicks.append(pos)
            else:
                others.append((pos, band))
    if kicks:
        best = min(kicks, key=lambda p: abs(p - target_frame))
        return best, "kick_attack"
    if others:
        best_pos, best_band = min(others, key=lambda item: abs(item[0] - target_frame))
        return best_pos, best_band
    return None


def _find_nearest_attack_frame_pcm(
    source_path: Path,
    target_frame: int,
    stop_frame: int,
    total_frames: int,
    sample_rate: int,
    max_window_ms: float,
) -> tuple[int, str] | None:
    half_frames = max(1, round(sample_rate * max_window_ms / 1000.0))
    pad_frames = max(half_frames, round(sample_rate * 1.0))
    win_lo = max(0, target_frame - pad_frames)
    win_hi = min(total_frames, target_frame + pad_frames)
    if win_hi <= win_lo:
        return None
    win_pcm, read_sr = sf.read(str(source_path), start=win_lo, stop=win_hi, dtype="float64", always_2d=True)
    if read_sr != sample_rate or len(win_pcm) == 0 or not np.all(np.isfinite(win_pcm)):
        return None
    search_lo = max(0, target_frame - half_frames)
    search_hi = min(stop_frame - 1, target_frame + half_frames)
    kicks: list[int] = []
    others: list[tuple[int, str]] = []
    for band_name in ("kick_attack", "snare_clap"):
        limits = DRUM_BANDS.get(band_name)
        if limits is None:
            continue
        for ev in _detect_band_attacks(win_pcm, sample_rate, band_name, limits):
            abs_pos = win_lo + int(ev["frame"])
            if search_lo <= abs_pos <= search_hi:
                if band_name == "kick_attack":
                    kicks.append(abs_pos)
                else:
                    others.append((abs_pos, band_name))
    if kicks:
        best = min(kicks, key=lambda p: abs(p - target_frame))
        return best, "kick_attack"
    if others:
        best_pos, best_band = min(others, key=lambda item: abs(item[0] - target_frame))
        return best_pos, best_band
    return None


def stem_extract_eq(
    *,
    source_path: str,
    output_path: str,
    start_frame: int = 0,
    end_frame: int | None = None,
    hpf_hz: float | None = 220.0,
    hpf_order: int = 4,
    lpf_hz: float | None = 8500.0,
    lpf_order: int = 4,
    side_attenuation_db: float = 0.0,
    presence_hz: float | None = None,
    presence_gain_db: float = 0.0,
    presence_q: float = 1.2,
    zero_phase: bool = True,
    target_rms_dbfs: float | None = None,
    peak_ceiling_dbfs: float = -1.0,
    subtype: str = "PCM_24",
    aural_path: str | None = None,
    snap_to_attack: bool = False,
    nominal_bpm: float | None = None,
    snap_window_ms: float = 120.0,
) -> dict:
    """Carve a clean stem via deterministic Mid/Side focus + Butterworth EQ (D1 default)."""
    src = Path(_check_text(source_path, "source_path")).expanduser().resolve()
    dst = Path(_check_text(output_path, "output_path")).expanduser().resolve()
    if dst.exists():
        raise PocketError("stem_extract_eq output_path already exists; choose a fresh path")
    asset = identify_audio(src)
    rate = asset["sample_rate"]
    total_frames = asset["frames"]

    if type(start_frame) is not int or start_frame < 0 or start_frame >= total_frames:
        raise PocketError("start_frame must be an integer within source bounds")
    stop = total_frames if end_frame is None else end_frame
    if type(stop) is not int or stop <= start_frame or stop > total_frames:
        raise PocketError("end_frame must be an integer > start_frame and <= total_frames")
    if type(snap_to_attack) is not bool:
        raise PocketError("snap_to_attack must be a boolean")
    snap_window_ms = _check_finite(snap_window_ms, "snap_window_ms", 5.0, 1000.0)
    if nominal_bpm is not None:
        nominal_bpm = _check_finite(nominal_bpm, "nominal_bpm", 20.0, 400.0)

    resolved_aural: str | None = None
    effective_start_frame = start_frame
    snap_info: dict | None = None
    if aural_path is not None:
        resolved_aural = str(Path(_check_text(aural_path, "aural_path")).expanduser().resolve())
    if snap_to_attack:
        if resolved_aural is not None:
            found = _find_nearest_attack_frame(resolved_aural, start_frame, rate, snap_window_ms)
            snap_source = "aural_db"
        else:
            found = _find_nearest_attack_frame_pcm(src, start_frame, stop, total_frames, rate, snap_window_ms)
            snap_source = "direct_pcm_band_attacks"
        if found is not None:
            snapped_pos, snapped_band = found
            if 0 <= snapped_pos < stop:
                effective_start_frame = snapped_pos
                delta_frames = snapped_pos - start_frame
                snap_info = {
                    "requested_start_frame": start_frame,
                    "snapped_start_frame": snapped_pos,
                    "delta_frames": delta_frames,
                    "delta_ms": round(delta_frames * 1000.0 / float(rate), 3),
                    "band": snapped_band,
                    "source": snap_source,
                }

    if hpf_hz is not None:
        hpf_hz = _check_finite(hpf_hz, "hpf_hz", 10.0, rate * 0.45)
        if type(hpf_order) is not int or not 1 <= hpf_order <= 8:
            raise PocketError("hpf_order must be an integer in [1, 8]")
    if lpf_hz is not None:
        lpf_hz = _check_finite(lpf_hz, "lpf_hz", 20.0, rate * 0.48)
        if type(lpf_order) is not int or not 1 <= lpf_order <= 8:
            raise PocketError("lpf_order must be an integer in [1, 8]")
    if hpf_hz is not None and lpf_hz is not None and hpf_hz >= lpf_hz:
        raise PocketError("hpf_hz must be strictly less than lpf_hz")
    side_attenuation_db = _check_finite(side_attenuation_db, "side_attenuation_db", -60.0, 6.0)
    peak_ceiling_dbfs = _check_finite(peak_ceiling_dbfs, "peak_ceiling_dbfs", -24.0, -0.1)
    if target_rms_dbfs is not None:
        target_rms_dbfs = _check_finite(target_rms_dbfs, "target_rms_dbfs", -48.0, -3.0)
    if presence_hz is not None:
        presence_hz = _check_finite(presence_hz, "presence_hz", 40.0, rate * 0.45)
        presence_gain_db = _check_finite(presence_gain_db, "presence_gain_db", -18.0, 18.0)
        presence_q = _check_finite(presence_q, "presence_q", 0.2, 12.0)
    if type(zero_phase) is not bool:
        raise PocketError("zero_phase must be a boolean")

    pcm, read_sr = sf.read(str(src), start=effective_start_frame, stop=stop, dtype="float64", always_2d=True)
    if read_sr != rate or len(pcm) == 0:
        raise PocketError("Decoded audio frame window mismatch")
    if not np.all(np.isfinite(pcm)):
        raise PocketError("Source audio contains non-finite samples")

    out = pcm.copy()

    # Mid/Side focus on stereo signals.
    if out.shape[1] == 2 and side_attenuation_db != 0.0:
        side_gain = 10.0 ** (side_attenuation_db / 20.0)
        mid = 0.5 * (out[:, 0] + out[:, 1])
        side = 0.5 * (out[:, 0] - out[:, 1]) * side_gain
        out[:, 0] = mid + side
        out[:, 1] = mid - side

    filt_fn = sosfiltfilt if (zero_phase and len(out) >= 32) else sosfilt
    if hpf_hz is not None:
        sos_hp = butter(hpf_order, hpf_hz, btype="highpass", fs=rate, output="sos")
        out = filt_fn(sos_hp, out, axis=0)
    if lpf_hz is not None:
        sos_lp = butter(lpf_order, lpf_hz, btype="lowpass", fs=rate, output="sos")
        out = filt_fn(sos_lp, out, axis=0)
    if presence_hz is not None and abs(presence_gain_db) > 1e-6:
        sos_pk = _peaking_biquad_sos(presence_hz, presence_gain_db, presence_q, rate)
        out = sosfilt(sos_pk, out, axis=0)

    if not np.all(np.isfinite(out)):
        raise PocketError("Filtered stem contains non-finite samples")

    gain_applied_db = 0.0
    if target_rms_dbfs is not None:
        cur_rms = float(np.sqrt(np.mean(out * out)))
        if cur_rms > 1e-12:
            cur_rms_db = 20.0 * math.log10(cur_rms)
            gain_applied_db = target_rms_dbfs - cur_rms_db
            out = out * (10.0 ** (gain_applied_db / 20.0))

    ceiling_lin = 10.0 ** (peak_ceiling_dbfs / 20.0)
    cur_peak = float(np.max(np.abs(out)))
    peak_limited = False
    if cur_peak > ceiling_lin and cur_peak > 0.0:
        trim = ceiling_lin / cur_peak
        out = out * trim
        gain_applied_db += 20.0 * math.log10(trim)
        peak_limited = True

    dst.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(dst), out, rate, subtype=subtype)
    out_sha = sha256_file(dst)
    rms_db, peak_db = _rms_and_peak_dbfs(out)
    corr = _stereo_correlation(out)

    relative_warp_markers = None
    warp_meta = None
    if resolved_aural is not None:
        warp_info = compute_beat_locked_warps(
            resolved_aural,
            nominal_bpm=nominal_bpm,
            start_sec=effective_start_frame / float(rate),
            end_sec=stop / float(rate),
            relative_to_start=True,
        )
        relative_warp_markers = warp_info["warp_markers"]
        warp_meta = {
            "bpm": warp_info["bpm"],
            "backbeat_beat1_shift": warp_info["backbeat_beat1_shift"],
            "median_locked_residual_ms": warp_info["median_locked_residual_ms"],
        }

    return {
        "schema": EXTRACT_SCHEMA,
        "method": "deterministic_eq_ms/v1",
        "source": {
            "path": str(src),
            "sha256": asset["sha256"],
            "sample_rate": rate,
            "start_frame": effective_start_frame,
            "end_frame": stop,
            "frames": stop - effective_start_frame,
        },
        "output_path": str(dst),
        "output": {
            "path": str(dst),
            "sha256": out_sha,
            "sample_rate": rate,
            "frames": len(out),
            "channels": int(out.shape[1]),
            "subtype": subtype,
        },
        "parameters": {
            "hpf_hz": hpf_hz,
            "hpf_order": hpf_order if hpf_hz is not None else None,
            "lpf_hz": lpf_hz,
            "lpf_order": lpf_order if lpf_hz is not None else None,
            "side_attenuation_db": side_attenuation_db,
            "presence_hz": presence_hz,
            "presence_gain_db": presence_gain_db if presence_hz is not None else None,
            "presence_q": presence_q if presence_hz is not None else None,
            "zero_phase": zero_phase,
            "target_rms_dbfs": target_rms_dbfs,
            "peak_ceiling_dbfs": peak_ceiling_dbfs,
            "snap_to_attack": snap_to_attack,
            "nominal_bpm": nominal_bpm,
        },
        "measurements": {
            "gain_applied_db": round(float(gain_applied_db), 4),
            "peak_limited": peak_limited,
            "rms_dbfs": rms_db,
            "peak_dbfs": peak_db,
            "stereo_correlation": corr,
        },
        **({"transient_snap": snap_info} if snap_info is not None else {}),
        **({"relative_warp_markers": relative_warp_markers} if relative_warp_markers is not None else {}),
        **({"warp_metadata": warp_meta} if warp_meta is not None else {}),
    }


def _resolve_runner_and_exec(
    adapter: str,
    executable_path: str,
    checkpoint_path: str,
    custom_runner_path: str | None = None,
) -> tuple[Path, Path, Path]:
    if adapter not in SUPPORTED_ADAPTERS:
        raise PocketError(f"Unsupported stem separation adapter {adapter!r}; expected one of {SUPPORTED_ADAPTERS}")
    # Preserve virtualenv symlink path (do not .resolve()) so pyvenv.cfg site-packages remain active.
    exe = Path(os.path.abspath(os.path.expanduser(_check_text(executable_path, "executable_path"))))
    if not exe.is_file() or not os.access(str(exe), os.X_OK):
        raise PocketError("executable_path must point to an executable Python runtime")
    ckpt = Path(_check_text(checkpoint_path, "checkpoint_path")).expanduser().resolve()
    if not ckpt.exists():
        raise PocketError("checkpoint_path does not exist")
    if adapter == "sam_audio_v1":
        runner = Path(__file__).with_name("stem_sam_runner.py").resolve()
    elif adapter == "stem_fission_v1":
        runner = Path(__file__).with_name("stem_fission_runner.py").resolve()
    else:
        runner = Path(_check_text(custom_runner_path, "custom_runner_path")).expanduser().resolve()
        if not runner.is_file():
            raise PocketError("custom_runner_path does not exist")
    return exe, ckpt, runner


def _signal_info(returncode: int) -> dict | None:
    if returncode >= 0:
        return None
    sig_num = -returncode
    try:
        sig_name = signal.Signals(sig_num).name
    except ValueError:
        sig_name = f"SIG{sig_num}"
    return {"number": sig_num, "name": sig_name, "returncode": returncode}


def _classify_refusal_status(resp: dict) -> str:
    failure_kind = resp.get("failure_kind")
    if failure_kind == "missing_runtime_dependencies":
        return "requires_optional_setup"
    if failure_kind in (
        "metal_mlx_preflight_crash",
        "torch_preflight_crash",
        "runner_signal_crash",
        "preflight_timeout",
        "preflight_error",
        "missing_response",
        "malformed_response",
    ):
        return "unavailable"
    err_text = str(resp.get("error") or "")
    if "ModuleNotFoundError" in err_text or "PackageNotFoundError" in err_text:
        return "requires_optional_setup"
    return "unavailable"


def _run_isolated_subprocess(
    exe: Path,
    runner: Path,
    request_payload: dict,
    timeout_sec: int = 300,
    *,
    extra_env: dict[str, str] | None = None,
) -> dict:
    with tempfile.TemporaryDirectory(prefix="pocket-stem-runner-") as td:
        req_p = Path(td) / "request.json"
        resp_p = Path(td) / "response.json"
        req_p.write_text(json.dumps(request_payload, sort_keys=True), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP")}
        env.update(
            {
                "PYTHONDONTWRITEBYTECODE": "1",
                "HF_HUB_OFFLINE": "1",
                "TRANSFORMERS_OFFLINE": "1",
            }
        )
        # Apple Silicon: let unsupported Metal (MPS) ops fall back to CPU rather than abort.
        # A caller-provided value is respected.
        env.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
        ckpt_str = request_payload.get("checkpoint_path")
        if isinstance(ckpt_str, str) and ckpt_str:
            sibling_hf = Path(ckpt_str).parent / "hf-cache"
            if sibling_hf.is_dir():
                env["HF_HOME"] = str(sibling_hf)
                env["HF_HUB_CACHE"] = str(sibling_hf / "hub")
        if extra_env:
            env.update(extra_env)
        try:
            proc = subprocess.run(
                [str(exe), "-B", str(runner), str(req_p), str(resp_p)],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout_sec,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise PocketError(f"Stem separation runner exceeded {timeout_sec}s timeout") from exc
        if proc.returncode < 0:
            sig = _signal_info(proc.returncode)
            sig_name = sig["name"] if sig else f"SIG{-proc.returncode}"
            return {
                "status": "error",
                "failure_kind": "runner_signal_crash",
                "returncode": proc.returncode,
                "signal": sig,
                "error": (
                    f"Stem separation runner terminated by signal {sig_name} "
                    f"({proc.returncode}) without writing response"
                ),
            }
        if not resp_p.is_file():
            return {
                "status": "error",
                "failure_kind": "missing_response",
                "returncode": proc.returncode,
                "error": f"Stem separation runner exited {proc.returncode} without writing response",
            }
        try:
            resp = json.loads(resp_p.read_text(encoding="utf-8"))
        except ValueError as exc:
            return {
                "status": "error",
                "failure_kind": "malformed_response",
                "returncode": proc.returncode,
                "error": f"Stem separation runner wrote malformed JSON response: {exc}",
            }
        if not isinstance(resp, dict):
            return {
                "status": "error",
                "failure_kind": "malformed_response",
                "returncode": proc.returncode,
                "error": "Stem separation runner response must be a JSON object",
            }
        return resp


def _run_with_device_policy(
    exe: Path,
    runner: Path,
    request_payload: dict,
    device: str,
    timeout_sec: int,
) -> dict:
    payload = {**request_payload, "device": device}
    extra_env = {"MLX_DEFAULT_DEVICE": "cpu"} if device == "cpu" else None
    resp = _run_isolated_subprocess(exe, runner, payload, timeout_sec=timeout_sec, extra_env=extra_env)
    # In sandboxed/headless macOS sessions, MLX raises 'No Metal device available' or terminates
    # with SIGTRAP unless MLX_DEFAULT_DEVICE=cpu is set before process start. Retry cleanly on 'auto'.
    if (
        device == "auto"
        and resp.get("status") != "ok"
        and not resp.get("cpu_fallback_attempted")
        and (
            "No Metal device available" in str(resp.get("error", ""))
            or resp.get("failure_kind") == "runner_signal_crash"
        )
    ):
        retry_payload = {**request_payload, "device": "cpu"}
        retry_resp = _run_isolated_subprocess(
            exe,
            runner,
            retry_payload,
            timeout_sec=timeout_sec,
            extra_env={"MLX_DEFAULT_DEVICE": "cpu"},
        )
        fallback_reason = "Metal unavailable; fell back to CPU"
        if isinstance(retry_resp.get("profile"), dict):
            retry_resp["profile"]["device_requested"] = "auto"
            retry_resp["profile"]["device_fallback_reason"] = fallback_reason
        else:
            retry_resp["device_requested"] = "auto"
            retry_resp["device_fallback_reason"] = fallback_reason
        retry_resp["cpu_fallback_attempted"] = True
        if retry_resp.get("status") != "ok" and retry_resp.get("signal") is None and resp.get("signal") is not None:
            retry_resp["signal"] = resp["signal"]
            retry_resp["returncode"] = resp.get("returncode")
            retry_resp["failure_kind"] = resp.get("failure_kind", retry_resp.get("failure_kind"))
            retry_resp["error"] = resp.get("error") or retry_resp.get("error")
        return retry_resp
    return resp


def stem_model_inspect(
    *,
    executable_path: str,
    checkpoint_path: str,
    adapter: str = "sam_audio_v1",
    custom_runner_path: str | None = None,
    expected_checkpoint_sha256: str | None = None,
    device: str = "auto",
) -> dict:
    """Inspect a local SAM Audio (recommended) or custom stem-separation runtime offline."""
    device = _check_device(device)
    exe, ckpt, runner = _resolve_runner_and_exec(adapter, executable_path, checkpoint_path, custom_runner_path)
    ckpt_sha, file_count = _checkpoint_manifest_sha256(ckpt)
    if expected_checkpoint_sha256 is not None:
        if not isinstance(expected_checkpoint_sha256, str) or not _SHA256_RE.fullmatch(expected_checkpoint_sha256):
            raise PocketError("expected_checkpoint_sha256 must be a 64-char lowercase hex digest")
        if ckpt_sha != expected_checkpoint_sha256:
            raise PocketError("Checkpoint digest mismatch against expected_checkpoint_sha256")

    resp = _run_with_device_policy(
        exe,
        runner,
        {"mode": "inspect", "adapter": adapter, "checkpoint_path": str(ckpt)},
        device=device,
        timeout_sec=60,
    )
    available = resp.get("status") == "ok"
    status = "available" if available else _classify_refusal_status(resp)
    profile = resp.get("profile")
    device_used = profile.get("device_used") if isinstance(profile, dict) else resp.get("device_used")
    preflight = resp.get("preflight")
    if not isinstance(preflight, dict):
        preflight = {
            "ok": available,
            **({"failure_kind": resp["failure_kind"]} if resp.get("failure_kind") else {}),
            **({"returncode": resp["returncode"]} if resp.get("returncode") is not None else {}),
            **({"signal": resp["signal"]} if resp.get("signal") is not None else {}),
        }
    out = {
        "schema": INSPECT_SCHEMA,
        "status": status,
        "adapter": adapter,
        "recommended_adapter": "sam_audio_v1",
        "deprecated_backends": ["demucs"],
        "available": available,
        "device_requested": device,
        "device_used": device_used,
        "executable_path": str(exe),
        "runner_path": str(runner),
        "runner_sha256": sha256_file(runner),
        "checkpoint_path": str(ckpt),
        "checkpoint_manifest_sha256": ckpt_sha,
        "checkpoint_file_count": file_count,
        "profile": profile,
        "preflight": preflight,
    }
    if not available:
        out["error"] = resp.get("error") or "Stem separation runtime unavailable"
        if resp.get("failure_kind"):
            out["failure_kind"] = resp["failure_kind"]
        if resp.get("returncode") is not None:
            out["returncode"] = resp["returncode"]
        if resp.get("signal") is not None:
            out["signal"] = resp["signal"]
    return out


def _reconstruction_audit(orig: np.ndarray, target: np.ndarray, residual: np.ndarray) -> dict:
    n = min(len(orig), len(target), len(residual))
    if n == 0:
        return {"zero_lag_correlation": 0.0, "target_energy_share": 0.0, "residual_energy_share": 0.0}
    orig_m = np.mean(orig[:n], axis=1)
    targ_m = np.mean(target[:n], axis=1)
    res_m = np.mean(residual[:n], axis=1)
    recon = targ_m + res_m
    denom = float(np.sqrt(np.sum(orig_m * orig_m) * np.sum(recon * recon)))
    corr = float(np.sum(orig_m * recon) / denom) if denom > 1e-18 else 0.0
    orig_e = float(np.sum(orig_m * orig_m))
    targ_e = float(np.sum(targ_m * targ_m))
    res_e = float(np.sum(res_m * res_m))
    return {
        "zero_lag_correlation": round(corr, 6),
        "target_energy_share": round(targ_e / orig_e, 6) if orig_e > 1e-18 else 0.0,
        "residual_energy_share": round(res_e / orig_e, 6) if orig_e > 1e-18 else 0.0,
    }


def _build_separation_refusal(
    *,
    resp: dict,
    adapter: str,
    device: str,
    prompt: str,
    anchors: list[dict],
    src: Path,
    asset: dict,
    start_frame: int,
    stop: int,
    exe: Path,
    runner: Path,
    ckpt: Path,
    ckpt_sha: str,
) -> dict:
    refusal_status = _classify_refusal_status(resp)
    preflight = resp.get("preflight")
    if not isinstance(preflight, dict):
        preflight = {
            "ok": False,
            **({"failure_kind": resp["failure_kind"]} if resp.get("failure_kind") else {}),
            **({"returncode": resp["returncode"]} if resp.get("returncode") is not None else {}),
            **({"signal": resp["signal"]} if resp.get("signal") is not None else {}),
        }
    out = {
        "schema": SEPARATION_SCHEMA,
        "kind": "capability_refusal",
        "available": False,
        "status": refusal_status,
        "adapter": adapter,
        "recommended_adapter": "sam_audio_v1",
        "backend": resp.get("backend"),
        "device_requested": device,
        "device_used": None,
        "prompt": prompt,
        "anchors": anchors,
        "error": resp.get("error") or "Stem separation capability unavailable",
        "preflight": preflight,
        "source": {
            "path": str(src),
            "sha256": asset["sha256"],
            "sample_rate": asset["sample_rate"],
            "start_frame": start_frame,
            "end_frame": stop,
            "frames": stop - start_frame,
        },
        "model": {
            "executable_path": str(exe),
            "runner_path": str(runner),
            "runner_sha256": sha256_file(runner),
            "checkpoint_path": str(ckpt),
            "checkpoint_manifest_sha256": ckpt_sha,
        },
        "outputs": None,
        "fallback_applied": False,
        "interpretation_note": (
            "ML stem separation capability unavailable; no EQ/Mid-Side fallback was implicitly applied."
        ),
    }
    if resp.get("failure_kind"):
        out["failure_kind"] = resp["failure_kind"]
    if resp.get("returncode") is not None:
        out["returncode"] = resp["returncode"]
    if resp.get("signal") is not None:
        out["signal"] = resp["signal"]
    return out


def _polish_stem_pcm(
    target_pcm: np.ndarray,
    sample_rate: int,
    *,
    out_dir: Path,
    raw_target_sha256: str,
    threshold_dbfs: float,
    hpf_hz: float | None,
    hpf_order: int,
    target_rms_dbfs: float | None,
    peak_ceiling_dbfs: float,
    subtype: str,
) -> tuple[Path, dict, int, int]:
    if hpf_hz is not None and hpf_hz > sample_rate * 0.45:
        raise PocketError(f"polish_hpf_hz must be <= {sample_rate * 0.45}")

    pol = target_pcm.copy()
    n_frames = len(pol)
    if n_frames == 0:
        trim_start = 0
        trim_end = 0
        active_signal_detected = False
    else:
        win = min(n_frames, max(1, round(0.100 * sample_rate)))
        hop = max(1, round(0.010 * sample_rate))
        thresh_lin = 10.0 ** (threshold_dbfs / 20.0)
        starts = list(range(0, max(1, n_frames - win + 1), hop))
        if starts and starts[-1] + win < n_frames:
            starts.append(n_frames - win)
        active_starts = []
        for s0 in starts:
            seg = pol[s0 : s0 + win]
            if float(np.sqrt(np.mean(seg * seg))) >= thresh_lin:
                active_starts.append(s0)
        if active_starts:
            trim_start = active_starts[0]
            trim_end = min(n_frames, active_starts[-1] + win)
            refine_limit = min(trim_end, trim_start + win)
            while trim_start + hop <= refine_limit:
                block = pol[trim_start : trim_start + hop]
                if float(np.sqrt(np.mean(block * block))) >= thresh_lin:
                    break
                trim_start += hop
            tail_limit = max(trim_start, trim_end - win)
            while trim_end - hop >= tail_limit and trim_end - hop > trim_start:
                block = pol[trim_end - hop : trim_end]
                if float(np.sqrt(np.mean(block * block))) >= thresh_lin:
                    break
                trim_end -= hop
            pol = pol[trim_start:trim_end]
            active_signal_detected = True
        else:
            trim_start = 0
            trim_end = n_frames
            active_signal_detected = False

    gain_applied_db = 0.0
    if target_rms_dbfs is not None and len(pol) > 0:
        cur_rms = float(np.sqrt(np.mean(pol * pol)))
        if cur_rms > 1e-12:
            cur_rms_db = 20.0 * math.log10(cur_rms)
            gain_applied_db = target_rms_dbfs - cur_rms_db
            pol = pol * (10.0 ** (gain_applied_db / 20.0))

    if hpf_hz is not None and len(pol) > 0:
        sos_hp = butter(hpf_order, hpf_hz, btype="highpass", fs=sample_rate, output="sos")
        filt_fn = sosfiltfilt if len(pol) >= 32 else sosfilt
        pol = filt_fn(sos_hp, pol, axis=0)

    if len(pol) > 0 and not np.all(np.isfinite(pol)):
        raise PocketError("Polished stem contains non-finite samples")

    ceiling_lin = 10.0 ** (peak_ceiling_dbfs / 20.0)
    cur_peak = float(np.max(np.abs(pol))) if len(pol) > 0 else 0.0
    peak_limited = False
    if cur_peak > ceiling_lin and cur_peak > 0.0:
        trim = ceiling_lin / cur_peak
        pol = pol * trim
        gain_applied_db += 20.0 * math.log10(trim)
        peak_limited = True

    polished_path = out_dir / "target_polished.wav"
    sf.write(str(polished_path), pol, sample_rate, subtype=subtype)
    pol_rms, pol_peak = _rms_and_peak_dbfs(pol)
    meta = {
        "path": str(polished_path),
        "sha256": sha256_file(polished_path),
        "sample_rate": sample_rate,
        "frames": len(pol),
        "subtype": subtype,
        "trim_start_frame": trim_start,
        "trim_end_frame": trim_end,
        "trim_start_sec": round(trim_start / float(sample_rate), 6),
        "trim_end_sec": round(trim_end / float(sample_rate), 6),
        "active_signal_detected": active_signal_detected,
        "threshold_dbfs": threshold_dbfs,
        "hpf_hz": hpf_hz,
        "hpf_order": hpf_order if hpf_hz is not None else None,
        "zero_phase": (len(pol) >= 32) if hpf_hz is not None else None,
        "target_rms_dbfs": target_rms_dbfs,
        "peak_ceiling_dbfs": peak_ceiling_dbfs,
        "gain_applied_db": round(float(gain_applied_db), 4),
        "peak_limited": peak_limited,
        "rms_dbfs": pol_rms,
        "peak_dbfs": pol_peak,
        "stereo_correlation": _stereo_correlation(pol),
        "raw_target_preserved": True,
        "raw_target_sha256": raw_target_sha256,
    }
    return polished_path, meta, trim_start, trim_end


def _cleanup_sep_out_dir(out_dir: Path) -> None:
    for name in (
        "input_passage.wav",
        "target.wav",
        "residual.wav",
        "target_polished.wav",
        "separation_manifest.json",
    ):
        (out_dir / name).unlink(missing_ok=True)
    if out_dir.is_dir() and not any(out_dir.iterdir()):
        out_dir.rmdir()


def stem_separate_sam(
    *,
    source_path: str,
    output_dir: str,
    prompt: str,
    executable_path: str,
    checkpoint_path: str,
    start_frame: int = 0,
    end_frame: int | None = None,
    anchors: list[dict] | None = None,
    adapter: str = "sam_audio_v1",
    custom_runner_path: str | None = None,
    expected_checkpoint_sha256: str | None = None,
    device: str = "auto",
    timeout_sec: int = 300,
    trim_and_polish: bool = False,
    polish_threshold_dbfs: float = -42.0,
    polish_hpf_hz: float | None = 280.0,
    polish_hpf_order: int = 4,
    polish_target_rms_dbfs: float | None = None,
    polish_peak_ceiling_dbfs: float = -1.0,
    polish_subtype: str = "PCM_24",
    aural_path: str | None = None,
    nominal_bpm: float | None = None,
) -> dict:
    """Separate target + residual stems via SAM Audio (recommended) or a custom local adapter."""
    device = _check_device(device)
    if type(timeout_sec) is not int or timeout_sec < 1:
        raise PocketError("timeout_sec must be an integer >= 1")
    if type(trim_and_polish) is not bool:
        raise PocketError("trim_and_polish must be a boolean")
    polish_threshold_dbfs = _check_finite(polish_threshold_dbfs, "polish_threshold_dbfs", -90.0, -6.0)
    if type(polish_hpf_order) is not int or not 1 <= polish_hpf_order <= 8:
        raise PocketError("polish_hpf_order must be an integer in [1, 8]")
    if polish_hpf_hz is not None:
        polish_hpf_hz = _check_finite(polish_hpf_hz, "polish_hpf_hz", 10.0)
    if polish_target_rms_dbfs is not None:
        polish_target_rms_dbfs = _check_finite(polish_target_rms_dbfs, "polish_target_rms_dbfs", -48.0, -3.0)
    polish_peak_ceiling_dbfs = _check_finite(polish_peak_ceiling_dbfs, "polish_peak_ceiling_dbfs", -24.0, -0.1)
    polish_subtype = _check_text(polish_subtype, "polish_subtype")
    if not sf.check_format("WAV", polish_subtype):
        raise PocketError(f"Unsupported WAV polish_subtype {polish_subtype!r}")
    resolved_aural: str | None = None
    if aural_path is not None:
        resolved_aural = str(Path(_check_text(aural_path, "aural_path")).expanduser().resolve())
        if not Path(resolved_aural).is_file():
            raise PocketError("aural_path does not exist")
    if nominal_bpm is not None:
        nominal_bpm = _check_finite(nominal_bpm, "nominal_bpm", 20.0, 400.0)

    src = Path(_check_text(source_path, "source_path")).expanduser().resolve()
    out_dir = Path(_check_text(output_dir, "output_dir")).expanduser().resolve()
    if out_dir.exists():
        raise PocketError("stem_separate_sam output_dir already exists; choose a fresh directory")
    prompt = _check_text(prompt, "prompt")
    exe, ckpt, runner = _resolve_runner_and_exec(adapter, executable_path, checkpoint_path, custom_runner_path)
    ckpt_sha, _ = _checkpoint_manifest_sha256(ckpt)
    if expected_checkpoint_sha256 is not None:
        if not isinstance(expected_checkpoint_sha256, str) or not _SHA256_RE.fullmatch(expected_checkpoint_sha256):
            raise PocketError("expected_checkpoint_sha256 must be a 64-char lowercase hex digest")
        if ckpt_sha != expected_checkpoint_sha256:
            raise PocketError("Checkpoint digest mismatch against expected_checkpoint_sha256")

    asset = identify_audio(src)
    rate = asset["sample_rate"]
    total_frames = asset["frames"]
    if type(start_frame) is not int or start_frame < 0 or start_frame >= total_frames:
        raise PocketError("start_frame must be an integer within source bounds")
    stop = total_frames if end_frame is None else end_frame
    if type(stop) is not int or stop <= start_frame or stop > total_frames:
        raise PocketError("end_frame must be an integer > start_frame and <= total_frames")
    if trim_and_polish and polish_hpf_hz is not None and polish_hpf_hz > rate * 0.45:
        raise PocketError(f"polish_hpf_hz must be <= {rate * 0.45}")
    if trim_and_polish and resolved_aural is not None:
        compute_beat_locked_warps(
            resolved_aural,
            nominal_bpm=nominal_bpm,
            start_sec=start_frame / float(rate),
            end_sec=stop / float(rate),
            relative_to_start=True,
        )

    validated_anchors = []
    if anchors is not None:
        if not isinstance(anchors, list):
            raise PocketError("anchors must be a list of {polarity, start_sec, end_sec} dicts")
        dur_sec = (stop - start_frame) / float(rate)
        for item in anchors:
            if not isinstance(item, dict) or item.get("polarity") not in ("+", "-"):
                raise PocketError("Each anchor requires polarity '+' or '-'")
            a0 = _check_finite(item.get("start_sec"), "anchor.start_sec", 0.0, dur_sec)
            a1 = _check_finite(item.get("end_sec"), "anchor.end_sec", a0 + 1e-3, dur_sec + 1e-6)
            validated_anchors.append({"polarity": item["polarity"], "start_sec": a0, "end_sec": a1})

    pcm, read_sr = sf.read(str(src), start=start_frame, stop=stop, dtype="float64", always_2d=True)
    if read_sr != rate or len(pcm) == 0:
        raise PocketError("Decoded audio frame window mismatch")
    if not np.all(np.isfinite(pcm)):
        raise PocketError("Source audio contains non-finite samples")

    # Run isolated preflight probe ONLY for built-in ML adapters (custom_subprocess_v1 runners only know inspect/separate).
    if adapter in ("sam_audio_v1", "stem_fission_v1"):
        preflight_resp = _run_with_device_policy(
            exe,
            runner,
            {"mode": "preflight", "adapter": adapter, "checkpoint_path": str(ckpt)},
            device=device,
            timeout_sec=min(60, timeout_sec),
        )
        if preflight_resp.get("status") != "ok":
            return _build_separation_refusal(
                resp=preflight_resp,
                adapter=adapter,
                device=device,
                prompt=prompt,
                anchors=validated_anchors,
                src=src,
                asset=asset,
                start_frame=start_frame,
                stop=stop,
                exe=exe,
                runner=runner,
                ckpt=ckpt,
                ckpt_sha=ckpt_sha,
            )

    out_dir.mkdir(parents=True, exist_ok=False)
    completed = False
    try:
        target_path = out_dir / "target.wav"
        residual_path = out_dir / "residual.wav"

        with tempfile.TemporaryDirectory(prefix="pocket-stem-in-") as td:
            in_wav = Path(td) / "input_passage.wav"
            sf.write(str(in_wav), pcm, rate, subtype="PCM_24")
            resp = _run_with_device_policy(
                exe,
                runner,
                {
                    "mode": "separate",
                    "adapter": adapter,
                    "checkpoint_path": str(ckpt),
                    "input_wav_path": str(in_wav),
                    "target_wav_path": str(target_path),
                    "residual_wav_path": str(residual_path),
                    "prompt": prompt,
                    "anchors": validated_anchors,
                },
                device=device,
                timeout_sec=timeout_sec,
            )

        if resp.get("status") != "ok":
            _cleanup_sep_out_dir(out_dir)
            completed = True
            return _build_separation_refusal(
                resp=resp,
                adapter=adapter,
                device=device,
                prompt=prompt,
                anchors=validated_anchors,
                src=src,
                asset=asset,
                start_frame=start_frame,
                stop=stop,
                exe=exe,
                runner=runner,
                ckpt=ckpt,
                ckpt_sha=ckpt_sha,
            )
        if not target_path.is_file() or not residual_path.is_file():
            raise PocketError("Stem separation runner must emit both target.wav and residual.wav")

        target_pcm, t_sr = sf.read(str(target_path), dtype="float64", always_2d=True)
        resid_pcm, r_sr = sf.read(str(residual_path), dtype="float64", always_2d=True)
        if t_sr != r_sr:
            raise PocketError("target.wav and residual.wav sample rates disagree")

        t_rms, t_peak = _rms_and_peak_dbfs(target_pcm)
        r_rms, r_peak = _rms_and_peak_dbfs(resid_pcm)
        raw_target_sha = sha256_file(target_path)
        audit = _reconstruction_audit(pcm, target_pcm, resid_pcm) if t_sr == rate else {
            "zero_lag_correlation": None,
            "target_energy_share": None,
            "residual_energy_share": None,
            "note": f"Model output sample rate ({t_sr} Hz) differs from source ({rate} Hz)",
        }

        polished_path: Path | None = None
        polished_meta: dict | None = None
        relative_warp_markers = None
        warp_meta = None
        if trim_and_polish:
            polished_path, polished_meta, trim_start, trim_end = _polish_stem_pcm(
                target_pcm,
                t_sr,
                out_dir=out_dir,
                raw_target_sha256=raw_target_sha,
                threshold_dbfs=polish_threshold_dbfs,
                hpf_hz=polish_hpf_hz,
                hpf_order=polish_hpf_order,
                target_rms_dbfs=polish_target_rms_dbfs,
                peak_ceiling_dbfs=polish_peak_ceiling_dbfs,
                subtype=polish_subtype,
            )
            if resolved_aural is not None and trim_end > trim_start:
                src_dur_sec = total_frames / float(rate)
                eff_start_sec = min(src_dur_sec - 1e-3, (start_frame / float(rate)) + (trim_start / float(t_sr)))
                eff_end_sec = min(
                    src_dur_sec,
                    max(eff_start_sec + 1e-3, (start_frame / float(rate)) + (trim_end / float(t_sr))),
                )
                if eff_end_sec > eff_start_sec:
                    warp_info = compute_beat_locked_warps(
                        resolved_aural,
                        nominal_bpm=nominal_bpm,
                        start_sec=eff_start_sec,
                        end_sec=eff_end_sec,
                        relative_to_start=True,
                    )
                    relative_warp_markers = warp_info["warp_markers"]
                    warp_meta = {
                        "bpm": warp_info["bpm"],
                        "backbeat_beat1_shift": warp_info["backbeat_beat1_shift"],
                        "median_locked_residual_ms": warp_info["median_locked_residual_ms"],
                    }

        receipt_data = {
            "schema": SEPARATION_SCHEMA,
            "kind": "separation_estimate",
            "available": True,
            "status": "ok",
            "adapter": adapter,
            "backend": resp.get("backend", adapter),
            "device_requested": device,
            "device_used": resp.get("device_used"),
            **(
                {"device_fallback_reason": resp["device_fallback_reason"]}
                if resp.get("device_fallback_reason")
                else {}
            ),
            "separation_method": f"{adapter}/{resp.get('backend', 'local')}",
            "prompt": prompt,
            "anchors": validated_anchors,
            "source": {
                "path": str(src),
                "sha256": asset["sha256"],
                "sample_rate": rate,
                "start_frame": start_frame,
                "end_frame": stop,
                "frames": stop - start_frame,
            },
            "model": {
                "executable_path": str(exe),
                "runner_path": str(runner),
                "runner_sha256": sha256_file(runner),
                "checkpoint_path": str(ckpt),
                "checkpoint_manifest_sha256": ckpt_sha,
            },
            "outputs": {
                "target": {
                    "path": str(target_path),
                    "sha256": raw_target_sha,
                    "sample_rate": t_sr,
                    "frames": len(target_pcm),
                    "rms_dbfs": t_rms,
                    "peak_dbfs": t_peak,
                    "stereo_correlation": _stereo_correlation(target_pcm),
                },
                "residual": {
                    "path": str(residual_path),
                    "sha256": sha256_file(residual_path),
                    "sample_rate": r_sr,
                    "frames": len(resid_pcm),
                    "rms_dbfs": r_rms,
                    "peak_dbfs": r_peak,
                    "stereo_correlation": _stereo_correlation(resid_pcm),
                },
            },
            **({"polished_path": str(polished_path)} if polished_path is not None else {}),
            **({"polished": polished_meta} if polished_meta is not None else {}),
            **({"relative_warp_markers": relative_warp_markers} if relative_warp_markers is not None else {}),
            **({"warp_metadata": warp_meta} if warp_meta is not None else {}),
            "leakage_audit": audit,
            "interpretation_note": (
                "ML separation outputs are generative estimates, not phase-identical source stems; "
                "always retain residual and audition before promoting."
            ),
        }
        (out_dir / "separation_manifest.json").write_text(
            json.dumps(receipt_data, indent=2, sort_keys=True), encoding="utf-8"
        )
        completed = True
        return receipt_data
    finally:
        if not completed:
            _cleanup_sep_out_dir(out_dir)


def _multistem_reconstruction_audit(orig: np.ndarray, stem_arrays: dict[str, np.ndarray]) -> dict:
    if not stem_arrays:
        return {"zero_lag_correlation": 0.0, "reconstruction_rms_error": None, "energy_shares": {}}
    n = min([len(orig)] + [len(a) for a in stem_arrays.values()])
    if n == 0:
        return {"zero_lag_correlation": 0.0, "reconstruction_rms_error": None, "energy_shares": {}}
    orig_c = orig[:n]
    recon = np.zeros_like(orig_c)
    for arr in stem_arrays.values():
        recon += arr[:n]
    orig_m = np.mean(orig_c, axis=1)
    recon_m = np.mean(recon, axis=1)
    denom = float(np.sqrt(np.sum(orig_m * orig_m) * np.sum(recon_m * recon_m)))
    corr = float(np.sum(orig_m * recon_m) / denom) if denom > 1e-18 else 0.0
    rms_err = float(np.sqrt(np.mean((orig_c - recon) ** 2)))
    orig_e = float(np.sum(orig_m * orig_m))
    shares = {}
    for k, arr in stem_arrays.items():
        sm = np.mean(arr[:n], axis=1)
        shares[k] = round(float(np.sum(sm * sm)) / orig_e, 6) if orig_e > 1e-18 else 0.0
    return {
        "zero_lag_correlation": round(corr, 6),
        "reconstruction_rms_error": round(rms_err, 8),
        "energy_shares": shares,
    }


def _cleanup_fission_out_dir(out_dir: Path) -> None:
    if not out_dir.is_dir():
        return
    for p in list(out_dir.iterdir()):
        if p.is_file() and (p.suffix == ".wav" or p.name == "separation_manifest.json"):
            p.unlink(missing_ok=True)
    if out_dir.is_dir() and not any(out_dir.iterdir()):
        out_dir.rmdir()


def stem_separate_fission(
    *,
    source_path: str,
    output_dir: str,
    executable_path: str,
    checkpoint_path: str,
    model_name: str = "v1-Small",
    stems: list[str] | None = None,
    quality: str | None = None,
    dtype: str = "auto",
    start_frame: int = 0,
    end_frame: int | None = None,
    expected_checkpoint_sha256: str | None = None,
    device: str = "auto",
    timeout_sec: int = 1200,
    custom_runner_path: str | None = None,
    chunk_seconds: float | None = 30.0,
    overlap_seconds: float = 1.5,
) -> dict:
    """Separate multi-stem audio (vocals/drums/bass/other or dereverb) via Meta Stem Fission offline.

    Clips longer than ``chunk_seconds`` are separated in bounded chunks that share
    ``overlap_seconds`` and are stitched with raised-cosine crossfades, so large models never
    need one oversized MPS/CPU tensor. Output length equals input length exactly. Pass
    ``chunk_seconds=None`` to force a single pass.
    """
    device = _check_device(device)
    if chunk_seconds is not None:
        chunk_seconds = _check_finite(chunk_seconds, "chunk_seconds", 4.0, 3600.0)
        overlap_seconds = _check_finite(overlap_seconds, "overlap_seconds", 0.05, chunk_seconds / 4.0)
    if model_name not in SUPPORTED_FISSION_MODELS:
        raise PocketError(
            f"Unsupported model_name {model_name!r}; expected one of {SUPPORTED_FISSION_MODELS}"
        )
    if quality is not None and quality not in SUPPORTED_FISSION_QUALITIES:
        raise PocketError(
            f"Unsupported quality {quality!r}; expected one of {SUPPORTED_FISSION_QUALITIES}"
        )
    if dtype not in SUPPORTED_FISSION_DTYPES:
        raise PocketError(
            f"Unsupported dtype {dtype!r}; expected one of {SUPPORTED_FISSION_DTYPES}"
        )
    if type(timeout_sec) is not int or timeout_sec < 1:
        raise PocketError("timeout_sec must be an integer >= 1")

    allowed_stems = FISSION_MODEL_STEMS[model_name]
    validated_stems: list[str] | None = None
    if stems is not None:
        if not isinstance(stems, list) or not stems or not all(isinstance(s, str) for s in stems):
            raise PocketError(f"stems must be a nonempty list chosen from {allowed_stems}")
        unknown = [s for s in stems if s not in allowed_stems]
        if unknown:
            raise PocketError(
                f"Unsupported stem(s) {unknown!r} for {model_name}; expected subset of {allowed_stems}"
            )
        validated_stems = list(dict.fromkeys(stems))

    src = Path(_check_text(source_path, "source_path")).expanduser().resolve()
    out_dir = Path(_check_text(output_dir, "output_dir")).expanduser().resolve()
    if out_dir.exists():
        raise PocketError("stem_separate_fission output_dir already exists; choose a fresh directory")

    adapter = "custom_subprocess_v1" if custom_runner_path is not None else "stem_fission_v1"
    exe, ckpt, runner = _resolve_runner_and_exec(adapter, executable_path, checkpoint_path, custom_runner_path)
    ckpt_sha, _ = _checkpoint_manifest_sha256(ckpt)
    if expected_checkpoint_sha256 is not None:
        if not isinstance(expected_checkpoint_sha256, str) or not _SHA256_RE.fullmatch(expected_checkpoint_sha256):
            raise PocketError("expected_checkpoint_sha256 must be a 64-char lowercase hex digest")
        if ckpt_sha != expected_checkpoint_sha256:
            raise PocketError("Checkpoint digest mismatch against expected_checkpoint_sha256")

    asset = identify_audio(src)
    rate = asset["sample_rate"]
    total_frames = asset["frames"]
    if type(start_frame) is not int or start_frame < 0 or start_frame >= total_frames:
        raise PocketError("start_frame must be an integer within source bounds")
    stop = total_frames if end_frame is None else end_frame
    if type(stop) is not int or stop <= start_frame or stop > total_frames:
        raise PocketError("end_frame must be an integer > start_frame and <= total_frames")

    pcm, read_sr = sf.read(str(src), start=start_frame, stop=stop, dtype="float64", always_2d=True)
    if read_sr != rate or len(pcm) == 0:
        raise PocketError("Decoded audio frame window mismatch")
    if not np.all(np.isfinite(pcm)):
        raise PocketError("Source audio contains non-finite samples")

    def _fission_refusal(resp: dict) -> dict:
        ref = _build_separation_refusal(
            resp=resp,
            adapter=adapter,
            device=device,
            prompt=",".join(validated_stems or list(allowed_stems)),
            anchors=[],
            src=src,
            asset=asset,
            start_frame=start_frame,
            stop=stop,
            exe=exe,
            runner=runner,
            ckpt=ckpt,
            ckpt_sha=ckpt_sha,
        )
        ref["schema"] = FISSION_SCHEMA
        ref["model_name"] = model_name
        ref["quality"] = quality
        ref["dtype_requested"] = dtype
        return ref

    if adapter == "stem_fission_v1":
        preflight_resp = _run_with_device_policy(
            exe,
            runner,
            {
                "mode": "preflight",
                "adapter": adapter,
                "checkpoint_path": str(ckpt),
                "model_name": model_name,
            },
            device=device,
            timeout_sec=min(60, timeout_sec),
        )
        if preflight_resp.get("status") != "ok":
            return _fission_refusal(preflight_resp)

    out_dir.mkdir(parents=True, exist_ok=False)
    completed = False
    try:
        with tempfile.TemporaryDirectory(prefix="pocket-fission-in-") as td:
            in_wav = Path(td) / "input_passage.wav"
            sf.write(str(in_wav), pcm, rate, subtype="PCM_24")
            resp = _run_with_device_policy(
                exe,
                runner,
                {
                    "mode": "separate_multistem",
                    "adapter": adapter,
                    "checkpoint_path": str(ckpt),
                    "input_wav_path": str(in_wav),
                    "output_stems_dir": str(out_dir),
                    "model_name": model_name,
                    "stems": validated_stems,
                    "quality": quality,
                    "dtype": dtype,
                    "chunk_seconds": chunk_seconds,
                    "overlap_seconds": overlap_seconds,
                },
                device=device,
                timeout_sec=timeout_sec,
            )

        if resp.get("status") != "ok":
            _cleanup_fission_out_dir(out_dir)
            completed = True
            return _fission_refusal(resp)

        emitted_map = resp.get("stems")
        if not isinstance(emitted_map, dict) or not emitted_map:
            raise PocketError("Stem Fission runner must return a nonempty 'stems' path map")

        outputs: dict[str, dict] = {}
        stem_arrays: dict[str, np.ndarray] = {}
        out_sr: int | None = None
        for sname, spath_str in sorted(emitted_map.items()):
            sp = Path(spath_str)
            if not sp.is_file():
                raise PocketError(f"Stem Fission runner omitted emitted stem file {sname!r}: {sp}")
            arr, s_sr = sf.read(str(sp), dtype="float64", always_2d=True)
            if out_sr is None:
                out_sr = s_sr
            elif s_sr != out_sr:
                raise PocketError("Emitted Stem Fission stem sample rates disagree")
            s_rms, s_peak = _rms_and_peak_dbfs(arr)
            stem_arrays[sname] = arr
            outputs[sname] = {
                "path": str(sp),
                "sha256": sha256_file(sp),
                "sample_rate": s_sr,
                "frames": len(arr),
                "rms_dbfs": s_rms,
                "peak_dbfs": s_peak,
                "stereo_correlation": _stereo_correlation(arr),
            }

        audit = (
            _multistem_reconstruction_audit(pcm, stem_arrays)
            if out_sr == rate
            else {
                "zero_lag_correlation": None,
                "reconstruction_rms_error": None,
                "energy_shares": {},
                "note": f"Model output sample rate ({out_sr} Hz) differs from source ({rate} Hz)",
            }
        )

        receipt_data = {
            "schema": FISSION_SCHEMA,
            "kind": "separation_estimate",
            "available": True,
            "status": "ok",
            "adapter": adapter,
            "backend": resp.get("backend", "stem_fission_torch"),
            "model_name": resp.get("model_name", model_name),
            "quality": resp.get("quality", quality),
            "dtype_requested": dtype,
            "dtype_used": resp.get("dtype_used"),
            "device_requested": device,
            "device_used": resp.get("device_used"),
            **(
                {"device_fallback_reason": resp["device_fallback_reason"]}
                if resp.get("device_fallback_reason")
                else {}
            ),
            "chunking": resp.get("chunking")
            or {"enabled": False, "chunk_seconds": chunk_seconds, "overlap_seconds": overlap_seconds},
            "separation_method": f"{adapter}/{resp.get('model_name', model_name)}",
            "requested_stems": validated_stems or list(allowed_stems),
            "source": {
                "path": str(src),
                "sha256": asset["sha256"],
                "sample_rate": rate,
                "start_frame": start_frame,
                "end_frame": stop,
                "frames": stop - start_frame,
            },
            "model": {
                "executable_path": str(exe),
                "runner_path": str(runner),
                "runner_sha256": sha256_file(runner),
                "checkpoint_path": str(ckpt),
                "checkpoint_manifest_sha256": ckpt_sha,
            },
            "outputs": outputs,
            "leakage_audit": audit,
            "interpretation_note": (
                "ML stem-fission outputs are learned separation estimates; "
                "retain reconstruction audit receipts and audition before promoting."
            ),
        }
        (out_dir / "separation_manifest.json").write_text(
            json.dumps(receipt_data, indent=2, sort_keys=True), encoding="utf-8"
        )
        completed = True
        return receipt_data
    finally:
        if not completed:
            _cleanup_fission_out_dir(out_dir)


SCULPT_SCHEMA = "pocket.stem-sculpt/v1"
_SCULPT_MAX_WINDOWS = 256
_SCULPT_MAX_THROWS = 8
_SCULPT_MAX_REPEATS = 32
_PCM_SUBTYPES = ("PCM_16", "PCM_24", "PCM_32", "PCM_U8", "PCM_S8")


def _db(value: float) -> float:
    return round(20.0 * math.log10(max(float(value), 1e-12)), 4)


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(x * x))) if x.size else 0.0


def _raised_cosine_plateau(n: int, fade: int) -> np.ndarray:
    """Length-``n`` envelope: 0 -> 1 raised-cosine over ``fade`` frames, flat 1, then 1 -> 0.

    The first and last sample are exactly 0.0 when ``fade > 0`` so the effect starts and ends
    continuously inside the window and nothing outside it is touched.
    """
    env = np.ones(n, dtype=np.float64)
    if fade > 0:
        ramp = 0.5 - 0.5 * np.cos(np.pi * np.arange(fade + 1) / float(fade))  # 0 .. 1
        env[: fade + 1] = ramp
        env[n - fade - 1:] = ramp[::-1]
    return env


def _band_sos(band_hz, rate: int) -> tuple[np.ndarray, tuple[float, float]]:
    if not isinstance(band_hz, (list, tuple)) or len(band_hz) != 2:
        raise PocketError("band_hz must be a [low_hz, high_hz] pair")
    nyq = rate / 2.0
    lo = _check_finite(band_hz[0], "band_hz[0]", 0.0, nyq)
    hi = _check_finite(band_hz[1], "band_hz[1]", 0.0, nyq)
    if hi <= lo:
        raise PocketError("band_hz high edge must be greater than the low edge")
    low_open = lo < 10.0
    high_open = hi >= nyq * 0.98
    if low_open and high_open:
        raise PocketError("band_hz must restrict the stem to a sub-band")
    if low_open:
        return butter(4, hi, btype="lowpass", fs=rate, output="sos"), (0.0, hi)
    if high_open:
        return butter(4, lo, btype="highpass", fs=rate, output="sos"), (lo, nyq)
    return butter(4, [lo, hi], btype="bandpass", fs=rate, output="sos"), (lo, hi)


def _zero_phase(sos: np.ndarray, x: np.ndarray) -> np.ndarray:
    if len(x) < 128:
        raise PocketError("Stem is too short for zero-phase sub-band filtering (need >= 128 frames)")
    return sosfiltfilt(sos, x, axis=0)


def _resolve_sculpt_windows(windows, bpm, source_start_sec: float, rate: int, total: int) -> list[dict]:
    if not isinstance(windows, list) or not windows:
        raise PocketError("windows must be a nonempty list of window objects")
    if len(windows) > _SCULPT_MAX_WINDOWS:
        raise PocketError(f"windows is limited to {_SCULPT_MAX_WINDOWS} entries")
    resolved: list[dict] = []
    for index, win in enumerate(windows):
        if not isinstance(win, dict):
            raise PocketError(f"windows[{index}] must be an object")
        unknown = set(win) - {"start_sec", "end_sec", "start_beat", "end_beat", "attenuation", "fade_sec"}
        if unknown:
            raise PocketError(f"windows[{index}] has unsupported keys {sorted(unknown)}")
        timed = "start_sec" in win or "end_sec" in win
        beated = "start_beat" in win or "end_beat" in win
        if timed == beated:
            raise PocketError(f"windows[{index}] needs exactly one of start_sec/end_sec or start_beat/end_beat")
        if timed:
            if "start_sec" not in win or "end_sec" not in win:
                raise PocketError(f"windows[{index}] needs both start_sec and end_sec")
            start_s = _check_finite(win["start_sec"], f"windows[{index}].start_sec", 0.0)
            end_s = _check_finite(win["end_sec"], f"windows[{index}].end_sec", 0.0)
            mapping = "seconds"
        else:
            if bpm is None:
                raise PocketError("Beat-mapped windows require bpm")
            if "start_beat" not in win or "end_beat" not in win:
                raise PocketError(f"windows[{index}] needs both start_beat and end_beat")
            sec_per_beat = 60.0 / bpm
            start_s = source_start_sec + _check_finite(win["start_beat"], f"windows[{index}].start_beat", 0.0) * sec_per_beat
            end_s = source_start_sec + _check_finite(win["end_beat"], f"windows[{index}].end_beat", 0.0) * sec_per_beat
            mapping = "beats"
        attenuation = _check_finite(win.get("attenuation", 1.0), f"windows[{index}].attenuation", 0.0, 1.0)
        fade_s = _check_finite(win.get("fade_sec", 0.01), f"windows[{index}].fade_sec", 0.0, 10.0)
        start_f = round(start_s * rate)
        end_f = round(end_s * rate)
        if start_f < 0 or end_f > total or end_f - start_f < 2:
            raise PocketError(f"windows[{index}] must lie within the stem and span at least 2 frames")
        fade_f = round(fade_s * rate)
        if 2 * fade_f + 2 > end_f - start_f:
            raise PocketError(f"windows[{index}] fade_sec must be at most half the window length")
        resolved.append({
            "index": index, "mapping": mapping, "start_frame": start_f, "end_frame": end_f,
            "start_sec": round(start_f / rate, 6), "end_sec": round(end_f / rate, 6),
            "attenuation": attenuation, "fade_sec": round(fade_f / rate, 6), "fade_frames": fade_f,
        })
    ordered = sorted(resolved, key=lambda w: w["start_frame"])
    for prev, cur in itertools.pairwise(ordered):
        if cur["start_frame"] < prev["end_frame"]:
            raise PocketError(f"windows[{prev['index']}] and windows[{cur['index']}] overlap")
    return ordered


def _render_dub_throws(throws, band_signal: np.ndarray, rate: int, total: int) -> tuple[np.ndarray, list[dict]]:
    if not isinstance(throws, list) or not throws:
        raise PocketError("dub_throws must be a nonempty list when supplied")
    if len(throws) > _SCULPT_MAX_THROWS:
        raise PocketError(f"dub_throws is limited to {_SCULPT_MAX_THROWS} entries")
    wet = np.zeros_like(band_signal)
    records: list[dict] = []
    for index, throw in enumerate(throws):
        if not isinstance(throw, dict):
            raise PocketError(f"dub_throws[{index}] must be an object")
        unknown = set(throw) - {"capture_start_sec", "capture_end_sec", "delay_sec", "feedback", "wet_gain", "bandpass_hz"}
        if unknown:
            raise PocketError(f"dub_throws[{index}] has unsupported keys {sorted(unknown)}")
        for key in ("capture_start_sec", "capture_end_sec", "delay_sec"):
            if key not in throw:
                raise PocketError(f"dub_throws[{index}] requires {key}")
        cap_s = round(_check_finite(throw["capture_start_sec"], "capture_start_sec", 0.0) * rate)
        cap_e = round(_check_finite(throw["capture_end_sec"], "capture_end_sec", 0.0) * rate)
        delay = round(_check_finite(throw["delay_sec"], "delay_sec", 0.001, 30.0) * rate)
        feedback = _check_finite(throw.get("feedback", 0.4), "feedback", 0.0, 0.95)
        wet_gain = _check_finite(throw.get("wet_gain", 0.5), "wet_gain", 0.0, 4.0)
        if cap_e - cap_s < 16 or cap_e > total:
            raise PocketError(f"dub_throws[{index}] capture must lie within the stem and span >= 16 frames")
        segment = band_signal[cap_s:cap_e].copy()
        bandpass = throw.get("bandpass_hz")
        if bandpass is not None:
            sos, _ = _band_sos(bandpass, rate)
            segment = _zero_phase(sos, segment)
        segment *= _raised_cosine_plateau(len(segment), min(int(0.01 * rate), (len(segment) - 2) // 2))[:, None]
        spans: list[dict] = []
        repeats = 0
        for k in range(1, _SCULPT_MAX_REPEATS + 1):
            gain = wet_gain * feedback ** (k - 1)
            at = cap_s + k * delay
            if gain < 1e-3 or at >= total:
                break
            n = min(len(segment), total - at)
            wet[at:at + n] += segment[:n] * gain
            spans.append({"start_frame": at, "end_frame": at + n})
            repeats += 1
        if repeats == 0:
            raise PocketError(f"dub_throws[{index}] produces no audible repeats inside the stem")
        records.append({
            "index": index, "capture_start_frame": cap_s, "capture_end_frame": cap_e,
            "delay_frames": delay, "feedback": feedback, "wet_gain": wet_gain,
            "bandpass_hz": list(bandpass) if bandpass is not None else None,
            "repeats": repeats, "landing_spans": spans,
        })
    return wet, records


def stem_sculpt_windows(
    *,
    source_path: str,
    stem_path: str,
    output_path: str,
    windows: list[dict],
    bpm: float | None = None,
    source_start_sec: float = 0.0,
    band_hz: tuple[float, float] | None = None,
    compensatory_gain_db: float = 0.0,
    dub_throws: list[dict] | None = None,
    subtype: str | None = None,
) -> dict:
    """Phase-exact, window-bounded sculpting of one stem against its source mix.

    Inside each window the stem is replaced by ``stem - band(stem) * attenuation * envelope``:
    ``band`` is a zero-phase (forward/backward Butterworth) extraction of ``band_hz`` (or the
    whole stem when ``band_hz`` is None), so content outside the band, such as hats above a
    vocal chop's range, keeps its exact samples and phase. ``envelope`` is a raised cosine that is
    exactly 0 at both window edges, so samples outside every window are byte-identical to the
    input stem. ``attenuation`` is the fraction of the band removed (1.0 removes it fully).
    Optional ``compensatory_gain_db`` applies a flat gain to what remains inside windows and
    optional ``dub_throws`` add delayed, band-limited repeats of captured material (their landing
    spans count as declared modified regions). Windows are seconds (``start_sec``/``end_sec``) or
    beats (``start_beat``/``end_beat`` mapped through ``bpm`` and ``source_start_sec``). The source mix
    must share the stem's sample rate and frame count; nothing is resampled. This is DSP on measured
    samples, not a listening verdict.
    """
    src = Path(_check_text(source_path, "source_path")).expanduser().resolve()
    stem = Path(_check_text(stem_path, "stem_path")).expanduser().resolve()
    dst = Path(_check_text(output_path, "output_path")).expanduser().resolve()
    if dst.exists():
        raise PocketError("stem_sculpt_windows output_path already exists; choose a fresh path")
    if dst in (src, stem):
        raise PocketError("output_path must not be the source or stem path")
    if bpm is not None:
        bpm = _check_finite(bpm, "bpm", 20.0, 400.0)
    source_start_sec = _check_finite(source_start_sec, "source_start_sec", 0.0)
    gain_db = _check_finite(compensatory_gain_db, "compensatory_gain_db", -24.0, 24.0)

    src_asset = identify_audio(src)
    stem_asset = identify_audio(stem)
    rate = stem_asset["sample_rate"]
    total = stem_asset["frames"]
    if src_asset["sample_rate"] != rate or src_asset["frames"] != total:
        raise PocketError(
            "source_path and stem_path must share sample rate and frame count "
            f"(source {src_asset['sample_rate']} Hz/{src_asset['frames']} frames, stem {rate} Hz/{total} frames)"
        )
    resolved = _resolve_sculpt_windows(windows, bpm, source_start_sec, rate, total)

    pcm, read_sr = sf.read(str(stem), dtype="float64", always_2d=True)
    mix, mix_sr = sf.read(str(src), dtype="float64", always_2d=True)
    if read_sr != rate or mix_sr != rate or len(pcm) != total or len(mix) != total:
        raise PocketError("Decoded audio frame window mismatch")
    if not (np.all(np.isfinite(pcm)) and np.all(np.isfinite(mix))):
        raise PocketError("Audio contains non-finite samples")

    out_subtype = subtype or sf.info(str(stem)).subtype
    sos_band = None
    band_edges = None
    if band_hz is not None:
        sos_band, band_edges = _band_sos(band_hz, rate)
    band_signal = _zero_phase(sos_band, pcm) if sos_band is not None else pcm

    removal = np.zeros(total, dtype=np.float64)
    gain_env = np.zeros(total, dtype=np.float64)
    for w in resolved:
        s, e = w["start_frame"], w["end_frame"]
        plateau = _raised_cosine_plateau(e - s, w["fade_frames"])
        removal[s:e] = np.maximum(removal[s:e], w["attenuation"] * plateau)
        gain_env[s:e] = np.maximum(gain_env[s:e], plateau)

    out = pcm - band_signal * removal[:, None]
    if gain_db != 0.0:
        out = out * (1.0 + (10.0 ** (gain_db / 20.0) - 1.0) * gain_env)[:, None]

    throw_records: list[dict] = []
    if dub_throws is not None:
        wet, throw_records = _render_dub_throws(dub_throws, band_signal, rate, total)
        out = out + wet

    if not np.all(np.isfinite(out)):
        raise PocketError("Sculpted stem contains non-finite samples")
    if out_subtype in _PCM_SUBTYPES and float(np.max(np.abs(out))) > 1.0:
        raise PocketError("Sculpted stem would clip the integer output format; lower gain/wet_gain or use a float subtype")

    dst.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(dst), out, rate, subtype=out_subtype)
    written, wsr = sf.read(str(dst), dtype="float64", always_2d=True)
    if wsr != rate or written.shape != pcm.shape:
        raise PocketError("Written sculpt output does not match the stem layout")

    diff = np.abs(written - pcm).max(axis=1)
    declared = np.zeros(total, dtype=bool)
    for w in resolved:
        declared[w["start_frame"]:w["end_frame"]] = True
    window_mask = declared.copy()
    for t in throw_records:
        for span in t["landing_spans"]:
            declared[span["start_frame"]:span["end_frame"]] = True
    outside_max = float(diff[~declared].max()) if (~declared).any() else 0.0
    changed = np.flatnonzero(diff > 0.0)

    ctx = int(0.25 * rate)
    per_window: list[dict] = []
    for w in resolved:
        s, e = w["start_frame"], w["end_frame"]
        before, after = pcm[s:e], written[s:e]
        band_before = band_signal[s:e]
        band_after = _zero_phase(sos_band, after) if sos_band is not None and len(after) >= 128 else after
        win_changed = np.flatnonzero(diff[s:e] > 0.0)
        pre = pcm[max(0, s - ctx):s]
        post = pcm[e:min(total, e + ctx)]
        per_window.append({
            **{k: w[k] for k in ("index", "mapping", "start_frame", "end_frame", "start_sec", "end_sec", "attenuation", "fade_sec")},
            "modified_start_frame": int(s + win_changed[0]) if len(win_changed) else None,
            "modified_end_frame": int(s + win_changed[-1] + 1) if len(win_changed) else None,
            "edge_residual_abs": {"start": float(diff[s]), "end": float(diff[e - 1])},
            "stem_rms_before_db": _db(_rms(before)),
            "stem_rms_after_db": _db(_rms(after)),
            "window_rms_delta_db": round(_db(_rms(after)) - _db(_rms(before)), 4),
            "band_rms_before_db": _db(_rms(band_before)),
            "band_rms_after_db": _db(_rms(band_after)),
            "mix_rms_db": _db(_rms(mix[s:e])),
            "energy_continuity": {
                "context_seconds": round(ctx / rate, 3),
                "pre_context_rms_db": _db(_rms(pre)) if len(pre) else None,
                "post_context_rms_db": _db(_rms(post)) if len(post) else None,
                "window_after_vs_pre_delta_db": round(_db(_rms(after)) - _db(_rms(pre)), 4) if len(pre) else None,
                "window_after_vs_post_delta_db": round(_db(_rms(after)) - _db(_rms(post)), 4) if len(post) else None,
            },
        })

    stem_win = pcm[window_mask]
    out_win = written[window_mask]
    receipt = {
        "schema": SCULPT_SCHEMA,
        "kind": "phase_exact_window_sculpt",
        "method": "zero_phase_band_subtract_raised_cosine/v1",
        "source": {"path": str(src), "sha256": src_asset["sha256"], "sample_rate": rate, "frames": total},
        "stem": {"path": str(stem), "sha256": stem_asset["sha256"], "sample_rate": rate, "frames": total,
                 "channels": int(pcm.shape[1])},
        "output_path": str(dst),
        "output": {"path": str(dst), "sha256": sha256_file(dst), "sample_rate": rate, "frames": len(written),
                   "channels": int(written.shape[1]), "subtype": out_subtype},
        "parameters": {
            "band_hz": list(band_edges) if band_edges is not None else None,
            "compensatory_gain_db": gain_db,
            "bpm": bpm,
            "source_start_sec": source_start_sec,
            "attenuation_semantics": "fraction of the extracted band removed inside the window (1.0 = fully)",
            "windows": [{k: w[k] for k in ("index", "mapping", "start_frame", "end_frame", "attenuation", "fade_frames")}
                        for w in resolved],
            "dub_throws": throw_records,
        },
        "outside_window_max_abs_diff": outside_max,
        "outside_window_definition": "frames outside every sculpt window and every dub-throw landing span",
        "window_rms_delta_db": round(_db(_rms(out_win)) - _db(_rms(stem_win)), 4),
        "modified_frame_span": (
            {"start_frame": int(changed[0]), "end_frame": int(changed[-1] + 1)} if len(changed) else None
        ),
        "continuity": {
            "windows": per_window,
            "note": "Per-window stem/band energy and adjacent-context levels; measured on the written file, not a listening verdict.",
        },
    }
    receipt["receipt_sha256"] = hashlib.sha256(
        json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return receipt
