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

SUPPORTED_ADAPTERS = ("sam_audio_v1", "custom_subprocess_v1")
SUPPORTED_DEVICES = ("auto", "metal", "cpu")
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

    # Run isolated preflight probe ONLY for sam_audio_v1 (custom_subprocess_v1 runners only know inspect/separate).
    if adapter == "sam_audio_v1":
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
