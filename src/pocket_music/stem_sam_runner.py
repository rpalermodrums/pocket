# SPDX-License-Identifier: AGPL-3.0-only
"""Isolated offline subprocess runner for SAM Audio (MLX on Apple Silicon or PyTorch).

Invoked by pocket_music.stem_isolation with HF_HUB_OFFLINE=1 and TRANSFORMERS_OFFLINE=1.
Reads a JSON request file and writes a bounded JSON response file.
"""

from __future__ import annotations

import importlib.metadata as md
import importlib.util
import json
import os
import platform
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

_MLX_PROBE_SCRIPT = """
import json, sys
pref = sys.argv[1] if len(sys.argv) > 1 else "auto"
import mlx.core as mx
fallback_reason = None
if pref == "cpu":
    mx.set_default_device(mx.cpu)
    _ = float(mx.array([1.0]).sum().item())
    device_used = "cpu"
elif pref == "metal":
    mx.set_default_device(mx.gpu)
    _ = float(mx.array([1.0]).sum().item())
    device_used = "metal"
else:
    try:
        _ = float(mx.array([1.0]).sum().item())
        cur_dev = str(mx.default_device()).lower()
        device_used = "cpu" if "cpu" in cur_dev else "metal"
    except (RuntimeError, ValueError, OSError) as exc:
        mx.set_default_device(mx.cpu)
        _ = float(mx.array([1.0]).sum().item())
        device_used = "cpu"
        fallback_reason = f"Metal unavailable ({type(exc).__name__}: {exc}); fell back to CPU"
from mlx_audio.sts import SAMAudio, SAMAudioProcessor
assert SAMAudio is not None and SAMAudioProcessor is not None
print(json.dumps({"ok": True, "device_used": device_used, "fallback_reason": fallback_reason}))
""".strip()

_TORCH_PROBE_SCRIPT = """
import json, sys
pref = sys.argv[1] if len(sys.argv) > 1 else "auto"
import torch
from sam_audio import SAMAudio, SAMAudioProcessor
assert SAMAudio is not None and SAMAudioProcessor is not None
has_mps = hasattr(torch.backends, "mps") and torch.backends.mps.is_available()
if pref == "cpu":
    device_used = "cpu"
elif pref == "metal":
    if not has_mps:
        raise RuntimeError("PyTorch MPS (Metal) device requested but unavailable")
    device_used = "mps"
else:
    if has_mps:
        device_used = "mps"
    elif torch.cuda.is_available():
        device_used = "cuda"
    else:
        device_used = "cpu"
print(json.dumps({"ok": True, "device_used": device_used, "fallback_reason": None}))
""".strip()


def _signal_info(returncode: int) -> dict[str, Any] | None:
    if returncode >= 0:
        return None
    sig_num = -returncode
    try:
        sig_name = signal.Signals(sig_num).name
    except ValueError:
        sig_name = f"SIG{sig_num}"
    return {"number": sig_num, "name": sig_name, "returncode": returncode}


def _parse_probe_json(stdout: str) -> dict[str, Any] | None:
    for line in reversed(stdout.splitlines()):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            parsed = json.loads(stripped)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _probe_mlx_backend(device_pref: str, *, force_cpu: bool = False) -> dict[str, Any]:
    mlx_spec = importlib.util.find_spec("mlx")
    mlx_audio_spec = importlib.util.find_spec("mlx_audio")
    if mlx_spec is None or mlx_audio_spec is None:
        missing = "mlx" if mlx_spec is None else "mlx_audio"
        return {
            "ok": False,
            "backend": "mlx_audio",
            "failure_kind": "missing_runtime_dependencies",
            "error": f"mlx_audio: ModuleNotFoundError: No module named '{missing}'",
        }

    effective_pref = "cpu" if force_cpu else device_pref
    probe_env = dict(os.environ)
    probe_env["PYTHONDONTWRITEBYTECODE"] = "1"
    if effective_pref == "cpu":
        probe_env["MLX_DEFAULT_DEVICE"] = "cpu"

    try:
        proc = subprocess.run(
            [sys.executable, "-B", "-c", _MLX_PROBE_SCRIPT, effective_pref],
            env=probe_env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "backend": "mlx_audio",
            "failure_kind": "preflight_timeout",
            "error": "mlx_audio: preflight probe timed out",
        }

    if proc.returncode < 0:
        sig = _signal_info(proc.returncode)
        sig_name = sig["name"] if sig else f"SIG{-proc.returncode}"
        return {
            "ok": False,
            "backend": "mlx_audio",
            "failure_kind": "metal_mlx_preflight_crash",
            "returncode": proc.returncode,
            "signal": sig,
            "error": f"mlx_audio: Metal/MLX preflight crashed with {sig_name} ({proc.returncode})",
        }

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-512:]
        if not detail:
            detail = f"exited with status {proc.returncode}"
        return {
            "ok": False,
            "backend": "mlx_audio",
            "failure_kind": "preflight_error",
            "returncode": proc.returncode,
            "error": f"mlx_audio: {detail}",
        }

    data = _parse_probe_json(proc.stdout or "")
    if not data or not data.get("ok"):
        return {
            "ok": False,
            "backend": "mlx_audio",
            "failure_kind": "preflight_error",
            "returncode": proc.returncode,
            "error": "mlx_audio: preflight probe returned invalid output",
        }
    return {
        "ok": True,
        "backend": "mlx_audio",
        "device_used": data.get("device_used"),
        "fallback_reason": data.get("fallback_reason"),
    }


def _probe_torch_backend(device_pref: str) -> dict[str, Any]:
    torch_spec = importlib.util.find_spec("torch")
    sam_spec = importlib.util.find_spec("sam_audio")
    if torch_spec is None or sam_spec is None:
        missing = "torch" if torch_spec is None else "sam_audio"
        return {
            "ok": False,
            "backend": "sam_audio_torch",
            "failure_kind": "missing_runtime_dependencies",
            "error": f"sam_audio: ModuleNotFoundError: No module named '{missing}'",
        }

    probe_env = dict(os.environ)
    probe_env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        proc = subprocess.run(
            [sys.executable, "-B", "-c", _TORCH_PROBE_SCRIPT, device_pref],
            env=probe_env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "backend": "sam_audio_torch",
            "failure_kind": "preflight_timeout",
            "error": "sam_audio: preflight probe timed out",
        }

    if proc.returncode < 0:
        sig = _signal_info(proc.returncode)
        sig_name = sig["name"] if sig else f"SIG{-proc.returncode}"
        return {
            "ok": False,
            "backend": "sam_audio_torch",
            "failure_kind": "torch_preflight_crash",
            "returncode": proc.returncode,
            "signal": sig,
            "error": f"sam_audio: PyTorch preflight crashed with {sig_name} ({proc.returncode})",
        }

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-512:]
        if not detail:
            detail = f"exited with status {proc.returncode}"
        return {
            "ok": False,
            "backend": "sam_audio_torch",
            "failure_kind": "preflight_error",
            "returncode": proc.returncode,
            "error": f"sam_audio: {detail}",
        }

    data = _parse_probe_json(proc.stdout or "")
    if not data or not data.get("ok"):
        return {
            "ok": False,
            "backend": "sam_audio_torch",
            "failure_kind": "preflight_error",
            "returncode": proc.returncode,
            "error": "sam_audio: preflight probe returned invalid output",
        }
    return {
        "ok": True,
        "backend": "sam_audio_torch",
        "device_used": data.get("device_used"),
        "fallback_reason": data.get("fallback_reason"),
    }


def _detect_backend(device_pref: str = "auto", *, probe_only: bool = False):
    """Detect SAM Audio backend via isolated child probes before in-process ML imports."""
    if device_pref == "cpu":
        os.environ["MLX_DEFAULT_DEVICE"] = "cpu"

    cpu_fallback_attempted = device_pref == "cpu"
    mlx_probe = _probe_mlx_backend(device_pref)
    probes: dict[str, Any] = {"mlx_audio": mlx_probe}

    if (
        not mlx_probe.get("ok")
        and device_pref == "auto"
        and (
            "No Metal device available" in str(mlx_probe.get("error", ""))
            or mlx_probe.get("failure_kind") == "metal_mlx_preflight_crash"
        )
    ):
        cpu_fallback_attempted = True
        mlx_cpu_probe = _probe_mlx_backend("cpu", force_cpu=True)
        probes["mlx_audio_cpu_fallback"] = mlx_cpu_probe
        if mlx_cpu_probe.get("ok"):
            mlx_probe = {
                **mlx_cpu_probe,
                "fallback_reason": mlx_probe.get("error") or "Metal unavailable; fell back to CPU",
            }
            os.environ["MLX_DEFAULT_DEVICE"] = "cpu"
        else:
            primary_rc = mlx_probe.get("returncode")
            cpu_rc = mlx_cpu_probe.get("returncode")
            if (primary_rc is not None and primary_rc < 0) and (cpu_rc is None or cpu_rc >= 0):
                mlx_probe = {
                    **mlx_cpu_probe,
                    "signal": mlx_probe.get("signal"),
                    "returncode": primary_rc,
                    "failure_kind": mlx_probe.get("failure_kind", mlx_cpu_probe.get("failure_kind")),
                    "error": mlx_probe.get("error") or mlx_cpu_probe.get("error"),
                }
            else:
                mlx_probe = mlx_cpu_probe

    if mlx_probe.get("ok"):
        device_used = mlx_probe.get("device_used") or ("cpu" if cpu_fallback_attempted else "metal")
        fallback_reason = mlx_probe.get("fallback_reason")
        preflight_meta = {
            "ok": True,
            "backend": "mlx_audio",
            "device_used": device_used,
            "cpu_fallback_attempted": cpu_fallback_attempted,
            "probes": probes,
        }
        if probe_only:
            return "mlx_audio", None, None, device_used, fallback_reason, preflight_meta
        try:
            import mlx.core as mx  # type: ignore

            if device_used == "cpu":
                os.environ["MLX_DEFAULT_DEVICE"] = "cpu"
                mx.set_default_device(mx.cpu)
            elif device_used == "metal":
                mx.set_default_device(mx.gpu)
            from mlx_audio.sts import SAMAudio, SAMAudioProcessor  # type: ignore

            return "mlx_audio", SAMAudio, SAMAudioProcessor, device_used, fallback_reason, preflight_meta
        except (ImportError, RuntimeError, ValueError, OSError) as exc:
            mlx_probe = {
                "ok": False,
                "backend": "mlx_audio",
                "failure_kind": "preflight_error",
                "error": f"mlx_audio: {type(exc).__name__}: {exc}",
            }
            probes["mlx_audio_in_process"] = mlx_probe

    torch_probe = _probe_torch_backend(device_pref)
    probes["sam_audio_torch"] = torch_probe
    if torch_probe.get("ok"):
        device_used = torch_probe.get("device_used") or "cpu"
        fallback_reason = mlx_probe.get("error")
        preflight_meta = {
            "ok": True,
            "backend": "sam_audio_torch",
            "device_used": device_used,
            "cpu_fallback_attempted": cpu_fallback_attempted,
            "probes": probes,
        }
        if probe_only:
            return "sam_audio_torch", None, None, device_used, fallback_reason, preflight_meta
        try:
            from sam_audio import SAMAudio, SAMAudioProcessor  # type: ignore

            return "sam_audio_torch", SAMAudio, SAMAudioProcessor, device_used, fallback_reason, preflight_meta
        except (ImportError, RuntimeError, ValueError, OSError) as exc:
            torch_probe = {
                "ok": False,
                "backend": "sam_audio_torch",
                "failure_kind": "preflight_error",
                "error": f"sam_audio: {type(exc).__name__}: {exc}",
            }
            probes["sam_audio_torch_in_process"] = torch_probe

    errors = [str(e) for e in (mlx_probe.get("error"), torch_probe.get("error")) if e]
    primary_failure = mlx_probe
    if (
        mlx_probe.get("failure_kind") == "missing_runtime_dependencies"
        and torch_probe.get("failure_kind") != "missing_runtime_dependencies"
    ):
        primary_failure = torch_probe

    failure_meta: dict[str, Any] = {
        "ok": False,
        "error": "; ".join(errors) if errors else "ModuleNotFoundError: neither mlx_audio nor sam_audio is available",
        "failure_kind": primary_failure.get("failure_kind", "missing_runtime_dependencies"),
        "cpu_fallback_attempted": cpu_fallback_attempted,
        "probes": probes,
    }
    if primary_failure.get("returncode") is not None:
        failure_meta["returncode"] = primary_failure["returncode"]
    if primary_failure.get("signal") is not None:
        failure_meta["signal"] = primary_failure["signal"]
    return None, None, None, None, None, failure_meta


def _pkg_version(name: str) -> str | None:
    try:
        return md.version(name)
    except md.PackageNotFoundError:
        return None


def _run_preflight(req: dict) -> dict:
    device_pref = req.get("device", "auto")
    backend, _, _, device_used, fallback_reason, preflight_meta = _detect_backend(device_pref, probe_only=True)
    if backend is None:
        out: dict[str, Any] = {
            "status": "error",
            "backend": None,
            "device_requested": device_pref,
            "device_used": None,
            "error": preflight_meta.get("error"),
            "failure_kind": preflight_meta.get("failure_kind"),
            "cpu_fallback_attempted": preflight_meta.get("cpu_fallback_attempted", False),
            "preflight": preflight_meta,
        }
        if preflight_meta.get("returncode") is not None:
            out["returncode"] = preflight_meta["returncode"]
        if preflight_meta.get("signal") is not None:
            out["signal"] = preflight_meta["signal"]
        return out
    return {
        "status": "ok",
        "backend": backend,
        "device_requested": device_pref,
        "device_used": device_used,
        **({"device_fallback_reason": fallback_reason} if fallback_reason else {}),
        "cpu_fallback_attempted": preflight_meta.get("cpu_fallback_attempted", False),
        "preflight": preflight_meta,
    }


def _run_inspect(req: dict) -> dict:
    device_pref = req.get("device", "auto")
    backend, _, _, device_used, fallback_reason, preflight_meta = _detect_backend(device_pref, probe_only=True)
    ckpt = Path(req["checkpoint_path"])
    files = []
    if ckpt.is_dir():
        files = sorted(p.name for p in ckpt.iterdir() if p.is_file())
    elif ckpt.is_file():
        files = [ckpt.name]
    profile = {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "machine": platform.machine(),
        "backend": backend,
        "device_requested": device_pref,
        "device_used": device_used,
        **({"device_fallback_reason": fallback_reason} if fallback_reason else {}),
        "installed_specs": {
            "mlx_audio": importlib.util.find_spec("mlx_audio") is not None,
            "sam_audio": importlib.util.find_spec("sam_audio") is not None,
        },
        "packages": {
            "mlx": _pkg_version("mlx"),
            "mlx-audio": _pkg_version("mlx-audio"),
            "torch": _pkg_version("torch"),
            "sam-audio": _pkg_version("sam-audio"),
            "soundfile": _pkg_version("soundfile"),
        },
        "checkpoint_exists": ckpt.exists(),
        "checkpoint_files_count": len(files),
        "checkpoint_sample_files": files[:12],
    }
    if backend is None:
        out: dict[str, Any] = {
            "status": "error",
            "error": preflight_meta.get("error") or "ModuleNotFoundError: neither mlx_audio nor sam_audio is available",
            "failure_kind": preflight_meta.get("failure_kind"),
            "cpu_fallback_attempted": preflight_meta.get("cpu_fallback_attempted", False),
            "preflight": preflight_meta,
            "profile": profile,
        }
        if preflight_meta.get("returncode") is not None:
            out["returncode"] = preflight_meta["returncode"]
        if preflight_meta.get("signal") is not None:
            out["signal"] = preflight_meta["signal"]
        return out
    return {
        "status": "ok",
        "cpu_fallback_attempted": preflight_meta.get("cpu_fallback_attempted", False),
        "preflight": preflight_meta,
        "profile": profile,
    }


def _to_numpy(arr):
    import numpy as np

    if hasattr(arr, "detach"):
        arr = arr.detach().cpu().numpy()
    else:
        arr = np.asarray(arr)
    arr = np.asarray(arr, dtype=np.float32)
    if arr.ndim == 3:
        arr = arr[0]
    if arr.ndim == 2 and arr.shape[0] <= 2 and arr.shape[1] > arr.shape[0]:
        arr = arr.T
    if arr.ndim == 1:
        arr = arr[:, None]
    return arr


def _run_separate(req: dict) -> dict:
    ckpt = req["checkpoint_path"]
    # Point HF_HOME/HF_HUB_CACHE at sibling hf-cache BEFORE importing mlx_audio/transformers.
    sibling_hf = Path(ckpt).parent / "hf-cache"
    if sibling_hf.is_dir():
        os.environ["HF_HOME"] = str(sibling_hf)
        os.environ["HF_HUB_CACHE"] = str(sibling_hf / "hub")

    device_pref = req.get("device", "auto")
    backend, SAMAudio, SAMAudioProcessor, device_used, fallback_reason, preflight_meta = _detect_backend(
        device_pref, probe_only=False
    )
    if backend is None:
        out: dict[str, Any] = {
            "status": "error",
            "error": preflight_meta.get("error") or "ModuleNotFoundError: neither mlx_audio nor sam_audio is available",
            "failure_kind": preflight_meta.get("failure_kind"),
            "cpu_fallback_attempted": preflight_meta.get("cpu_fallback_attempted", False),
            "preflight": preflight_meta,
        }
        if preflight_meta.get("returncode") is not None:
            out["returncode"] = preflight_meta["returncode"]
        if preflight_meta.get("signal") is not None:
            out["signal"] = preflight_meta["signal"]
        return out
    import numpy as np
    import soundfile as sf

    inp_path = req["input_wav_path"]
    target_path = req["target_wav_path"]
    residual_path = req["residual_wav_path"]
    prompt = req["prompt"]
    anchors = req.get("anchors") or []

    pcm, src_sr = sf.read(inp_path, dtype="float32", always_2d=True)
    dur_sec = len(pcm) / float(src_sr)

    if backend == "mlx_audio":
        model = SAMAudio.from_pretrained(ckpt)
        if anchors:
            mlx_anchors = [[(a["polarity"], float(a["start_sec"]), float(a["end_sec"])) for a in anchors]]
            result = model.separate(audios=[inp_path], descriptions=[prompt], anchors=mlx_anchors)
        elif dur_sec > 15.0 and hasattr(model, "separate_long"):
            result = model.separate_long(
                audios=[inp_path],
                descriptions=[prompt],
                chunk_seconds=10.0,
                overlap_seconds=3.0,
            )
        else:
            result = model.separate(audios=[inp_path], descriptions=[prompt])
        out_sr = int(getattr(model, "sample_rate", src_sr))
        target_np = _to_numpy(result.target[0] if isinstance(result.target, (list, tuple)) else result.target)
        residual_np = _to_numpy(result.residual[0] if isinstance(result.residual, (list, tuple)) else result.residual)
    else:
        import torch

        device = torch.device(device_used or "cpu")
        model = SAMAudio.from_pretrained(ckpt).to(device).eval()
        processor = SAMAudioProcessor.from_pretrained(ckpt)
        kwargs = {"audios": [inp_path], "descriptions": [prompt]}
        if anchors:
            kwargs["anchors"] = [[[a["polarity"], float(a["start_sec"]), float(a["end_sec"])] for a in anchors]]
        inputs = processor(**kwargs).to(device)
        with torch.inference_mode():
            result = model.separate(inputs, predict_spans=not bool(anchors))
        out_sr = int(getattr(processor, "audio_sampling_rate", src_sr))
        target_np = _to_numpy(result.target)
        residual_np = _to_numpy(result.residual)

    if not (np.all(np.isfinite(target_np)) and np.all(np.isfinite(residual_np))):
        return {"status": "error", "error": "SAM Audio produced non-finite samples"}

    sf.write(target_path, target_np, out_sr, subtype="PCM_24")
    sf.write(residual_path, residual_np, out_sr, subtype="PCM_24")
    return {
        "status": "ok",
        "backend": backend,
        "device_requested": device_pref,
        "device_used": device_used,
        **({"device_fallback_reason": fallback_reason} if fallback_reason else {}),
        "preflight": preflight_meta,
        "output_sample_rate": out_sr,
        "target_frames": len(target_np),
        "residual_frames": len(residual_np),
    }


def _safe_runner_json_path(raw: str) -> str:
    """Resolve and validate that an IPC JSON path resides inside a system temp root."""
    tmp_root = os.path.realpath(tempfile.gettempdir())
    mac_var_root = os.path.realpath("/var/folders")
    full = os.path.realpath(os.path.normpath(raw))
    if not (full.startswith(tmp_root + os.sep) or full.startswith(mac_var_root + os.sep)):
        raise ValueError("Runner request/response path must reside inside a system temp directory")
    return full


def main() -> int:
    if len(sys.argv) != 3:
        return 2
    try:
        req_file = _safe_runner_json_path(sys.argv[1])
        resp_file = _safe_runner_json_path(sys.argv[2])
    except ValueError:
        return 2
    try:
        with open(req_file, encoding="utf-8") as fh:
            req = json.load(fh)
        mode = req.get("mode")
        if mode == "preflight":
            out = _run_preflight(req)
        elif mode == "inspect":
            out = _run_inspect(req)
        elif mode == "separate":
            out = _run_separate(req)
        else:
            out = {"status": "error", "error": f"Unknown mode: {mode!r}"}
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, ImportError) as exc:
        out = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
    with open(resp_file, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(out, sort_keys=True))
    return 0 if out.get("status") == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
