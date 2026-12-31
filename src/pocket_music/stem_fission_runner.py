# SPDX-License-Identifier: AGPL-3.0-only
"""Isolated offline subprocess runner for Meta Stem Fission (facebook/stem-fission).

Invoked by pocket_music.stem_isolation with HF_HUB_OFFLINE=1, TRANSFORMERS_OFFLINE=1,
and PYTORCH_ENABLE_MPS_FALLBACK=1. Reads a JSON request file and writes a bounded JSON
response file.
"""

from __future__ import annotations

import importlib.metadata as md
import importlib.util
import json
import math
import os
import platform
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

# Must be set before torch is imported anywhere in this process so unsupported MPS ops
# fall back to CPU instead of aborting. A caller-provided value is respected.
os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")

DEFAULT_CHUNK_SECONDS = 30.0
DEFAULT_OVERLAP_SECONDS = 1.5

SUPPORTED_MODELS = ("v1-Small", "v1-Large", "dereverb-v1-Large")
DEFAULT_QUALITY = {
    "v1-Small": "medium",
    "v1-Large": "high",
    "dereverb-v1-Large": "highest",
}
MODEL_STEMS = {
    "v1-Small": ("vocals", "drums", "bass", "other"),
    "v1-Large": ("vocals", "drums", "bass", "other"),
    "dereverb-v1-Large": ("vocals", "reverb"),
}

_PROBE_SCRIPT = """
import json, sys
pref = sys.argv[1] if len(sys.argv) > 1 else "auto"
import torch
from stem_fission import StemSeparator, load_audio, save_wav
assert StemSeparator is not None and load_audio is not None and save_wav is not None
has_mps = hasattr(torch.backends, "mps") and torch.backends.mps.is_available()
has_cuda = torch.cuda.is_available()
fallback_reason = None
if pref == "cpu":
    device_used = "cpu"
elif pref == "metal":
    if not has_mps:
        raise RuntimeError("PyTorch MPS (Metal) device requested but unavailable")
    device_used = "mps"
else:
    if has_mps:
        device_used = "mps"
    elif has_cuda:
        device_used = "cuda"
    else:
        device_used = "cpu"
        fallback_reason = "No MPS/CUDA accelerator available; using CPU"
print(json.dumps({
    "ok": True,
    "device_used": device_used,
    "fallback_reason": fallback_reason,
    "mps_available": bool(has_mps),
    "cuda_available": bool(has_cuda),
}))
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


def _pkg_version(name: str) -> str | None:
    try:
        return md.version(name)
    except md.PackageNotFoundError:
        return None


def _probe_fission_backend(device_pref: str) -> dict[str, Any]:
    torch_spec = importlib.util.find_spec("torch")
    fission_spec = importlib.util.find_spec("stem_fission")
    if torch_spec is None or fission_spec is None:
        missing = "torch" if torch_spec is None else "stem_fission"
        return {
            "ok": False,
            "backend": "stem_fission_torch",
            "failure_kind": "missing_runtime_dependencies",
            "error": f"stem_fission: ModuleNotFoundError: No module named '{missing}'",
        }

    probe_env = dict(os.environ)
    probe_env["PYTHONDONTWRITEBYTECODE"] = "1"
    probe_env.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
    try:
        proc = subprocess.run(
            [sys.executable, "-B", "-c", _PROBE_SCRIPT, device_pref],
            env=probe_env,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "backend": "stem_fission_torch",
            "failure_kind": "preflight_timeout",
            "error": "stem_fission: preflight probe timed out",
        }

    if proc.returncode < 0:
        sig = _signal_info(proc.returncode)
        sig_name = sig["name"] if sig else f"SIG{-proc.returncode}"
        return {
            "ok": False,
            "backend": "stem_fission_torch",
            "failure_kind": "torch_preflight_crash",
            "returncode": proc.returncode,
            "signal": sig,
            "error": f"stem_fission: PyTorch preflight crashed with {sig_name} ({proc.returncode})",
        }

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-512:]
        if not detail:
            detail = f"exited with status {proc.returncode}"
        return {
            "ok": False,
            "backend": "stem_fission_torch",
            "failure_kind": "preflight_error",
            "returncode": proc.returncode,
            "error": f"stem_fission: {detail}",
        }

    data = _parse_probe_json(proc.stdout or "")
    if not data or not data.get("ok"):
        return {
            "ok": False,
            "backend": "stem_fission_torch",
            "failure_kind": "preflight_error",
            "returncode": proc.returncode,
            "error": "stem_fission: preflight probe returned invalid output",
        }
    return {
        "ok": True,
        "backend": "stem_fission_torch",
        "device_used": data.get("device_used"),
        "fallback_reason": data.get("fallback_reason"),
        "mps_available": data.get("mps_available"),
        "cuda_available": data.get("cuda_available"),
    }


def _resolve_prompt_stems(prompt: str, model_name: str) -> list[str]:
    """Map a text prompt (or stem list like 'vocals+other') onto canonical Stem Fission stems."""
    allowed = MODEL_STEMS[model_name]
    raw = prompt.strip().lower()
    if model_name == "dereverb-v1-Large":
        if "reverb" in raw or "tail" in raw or "room" in raw:
            return ["reverb"]
        return ["vocals"]

    tokens = [t.strip() for t in raw.replace(",", "+").replace("/", "+").split("+") if t.strip()]
    direct = [t for t in tokens if t in allowed]
    if direct and len(direct) == len(tokens):
        return list(dict.fromkeys(direct))

    picked: list[str] = []
    if any(k in raw for k in ("vocal", "voice", "sing", "lyric", "speech", "choir", "acapella")):
        picked.append("vocals")
    if any(k in raw for k in ("drum", "perc", "kick", "snare", "hat", "clap", "bongo", "conga", "beat", "kit")):
        picked.append("drums")
    if any(k in raw for k in ("bass", "sub", "808", "low-end", "low end")):
        picked.append("bass")
    if any(k in raw for k in ("other", "synth", "guitar", "piano", "string", "pad", "chord", "key", "horn", "accomp", "melod", "arp", "lead")):
        picked.append("other")
    if not picked:
        picked = ["vocals"]
    return list(dict.fromkeys(picked))


def _resolve_torch_dtype(torch_mod: Any, device_used: str, dtype_pref: str) -> tuple[Any, str]:
    pref = (dtype_pref or "auto").strip().lower()
    if pref == "float32":
        return torch_mod.float32, "float32"
    if pref == "bfloat16":
        return torch_mod.bfloat16, "bfloat16"
    # Auto: bfloat16 on MPS (Apple Silicon 2x speedup verified) and CUDA; float32 on CPU.
    if device_used in ("mps", "cuda"):
        return torch_mod.bfloat16, "bfloat16"
    return torch_mod.float32, "float32"


def _weights_summary(ckpt_dir: Path) -> list[str]:
    if not ckpt_dir.is_dir():
        return [ckpt_dir.name] if ckpt_dir.is_file() else []
    return sorted(
        p.name for p in ckpt_dir.iterdir()
        if p.is_file() and not p.name.startswith("._") and p.suffix in (".pt", ".pth", ".safetensors", ".bin")
    )


def _sync_device(torch_mod: Any, device_used: str) -> None:
    if device_used == "mps" and hasattr(torch_mod, "mps"):
        torch_mod.mps.synchronize()
    elif device_used == "cuda":
        torch_mod.cuda.synchronize()


def _validate_chunking(chunk_seconds: Any, overlap_seconds: Any) -> tuple[float | None, float]:
    """Return (chunk_seconds or None when disabled, overlap_seconds) or raise ValueError."""
    if chunk_seconds is None:
        return None, float(overlap_seconds if overlap_seconds is not None else DEFAULT_OVERLAP_SECONDS)
    for name, val in (("chunk_seconds", chunk_seconds), ("overlap_seconds", overlap_seconds)):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
            raise ValueError(f"{name} must be a finite number")
    chunk = float(chunk_seconds)
    overlap = float(overlap_seconds)
    if chunk < 4.0:
        raise ValueError("chunk_seconds must be >= 4.0")
    if overlap < 0.05:
        raise ValueError("overlap_seconds must be >= 0.05")
    if overlap > chunk / 4.0:
        raise ValueError("overlap_seconds must be <= chunk_seconds / 4")
    return chunk, overlap


def overlap_add_separate(
    audio: Any,
    sample_rate: int,
    separate_fn: Any,
    *,
    chunk_seconds: float | None = DEFAULT_CHUNK_SECONDS,
    overlap_seconds: float = DEFAULT_OVERLAP_SECONDS,
    on_chunk_done: Any = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run ``separate_fn`` over bounded chunks and stitch with raised-cosine overlap-add.

    ``audio`` is a float array shaped ``(channels, frames)``. ``separate_fn(chunk)`` takes a
    ``(channels, n)`` float32 array and returns ``{stem: (channels, n) array}``. Adjacent chunks
    share ``overlap_seconds`` of audio; inside the overlap the previous chunk fades out with
    ``cos^2`` while the next fades in with ``sin^2`` (complementary, summing to exactly 1), so
    boundaries are seamless for any separation that is locally consistent. Output length equals
    input length exactly. Clips no longer than ``chunk_seconds`` take a single unchunked pass.
    """
    import numpy as np

    chunk_s, overlap_s = _validate_chunking(chunk_seconds, overlap_seconds)
    x = np.asarray(audio)
    if x.ndim != 2:
        raise ValueError("audio must be shaped (channels, frames)")
    channels, total = x.shape
    rate = int(sample_rate)
    chunk_n = round(chunk_s * rate) if chunk_s is not None else 0
    overlap_n = round(overlap_s * rate)

    def _call(piece: Any) -> dict[str, Any]:
        out = separate_fn(np.ascontiguousarray(piece, dtype=np.float32))
        if on_chunk_done is not None:
            on_chunk_done()
        return out

    def _fit(arr: Any, n: int) -> Any:
        a = np.asarray(arr, dtype=np.float64)
        if a.ndim != 2 or a.shape[0] != channels:
            raise ValueError("separation output channel layout does not match input")
        if a.shape[1] > n:
            return a[:, :n]
        if a.shape[1] < n:
            return np.pad(a, ((0, 0), (0, n - a.shape[1])))
        return a

    if chunk_s is None or total <= chunk_n:
        stems = {k: _fit(v, total) for k, v in _call(x).items()}
        return stems, {
            "enabled": False,
            "chunks": 1,
            "chunk_seconds": chunk_s,
            "overlap_seconds": overlap_s,
            "frames": int(total),
        }

    hop = chunk_n - overlap_n
    spans: list[tuple[int, int]] = []
    start = 0
    while True:
        end = min(start + chunk_n, total)
        spans.append((start, end))
        if end >= total:
            break
        start += hop

    theta = (np.pi / 2.0) * (np.arange(overlap_n) + 0.5) / overlap_n
    fade_in = np.sin(theta) ** 2
    fade_out = np.cos(theta) ** 2

    acc: dict[str, Any] = {}
    wsum = np.zeros(total, dtype=np.float64)
    for index, (s, e) in enumerate(spans):
        n = e - s
        stems = _call(x[:, s:e])
        weight = np.ones(n, dtype=np.float64)
        if index > 0:
            weight[:overlap_n] *= fade_in
        if index < len(spans) - 1:
            weight[n - overlap_n:] *= fade_out
        for name, arr in stems.items():
            fitted = _fit(arr, n)
            if name not in acc:
                acc[name] = np.zeros((channels, total), dtype=np.float64)
            acc[name][:, s:e] += fitted * weight
        wsum[s:e] += weight
    safe = np.where(wsum > 0.0, wsum, 1.0)
    for name in acc:
        acc[name] /= safe
    return acc, {
        "enabled": True,
        "chunks": len(spans),
        "chunk_seconds": chunk_s,
        "overlap_seconds": overlap_s,
        "chunk_frames": chunk_n,
        "overlap_frames": overlap_n,
        "frames": int(total),
        "crossfade": "raised_cosine_sin2_cos2",
    }


def _run_fission(
    *,
    checkpoint_path: Path,
    input_wav_path: Path,
    model_name: str,
    quality: str | None,
    requested_stems: list[str] | None,
    device_used: str,
    dtype_pref: str,
    chunk_seconds: float | None = DEFAULT_CHUNK_SECONDS,
    overlap_seconds: float = DEFAULT_OVERLAP_SECONDS,
) -> tuple[dict[str, Any], Any, int, str, str, dict[str, Any]]:
    os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
    _validate_chunking(chunk_seconds, overlap_seconds)
    import torch
    from stem_fission import StemSeparator, load_audio

    torch_dtype, dtype_label = _resolve_torch_dtype(torch, device_used, dtype_pref)
    eff_quality = quality or DEFAULT_QUALITY[model_name]

    kwargs: dict[str, Any] = {
        "quality": eff_quality,
        "device": device_used,
        "dtype": torch_dtype,
        "weights_dir": checkpoint_path,
    }
    # v1-Large supports single/subset stem loading only for explicit trained heads;
    # requesting 'other' requires all 3 heads so 'other' is computed as exact residual.
    if model_name == "v1-Large" and requested_stems and "other" not in requested_stems:
        kwargs["stems"] = [s for s in requested_stems if s in ("vocals", "drums", "bass")]

    wav_t, sr = load_audio(input_wav_path)
    sep = StemSeparator.from_pretrained(model_name, **kwargs)
    _sync_device(torch, device_used)

    def _separate_piece(piece: Any) -> dict[str, Any]:
        tensor = torch.from_numpy(piece).to(dtype=wav_t.dtype)
        result = sep.separate(tensor, sr)
        _sync_device(torch, device_used)
        return {k: v.detach().cpu().float().numpy() for k, v in result.items()}

    def _release_device_memory() -> None:
        if device_used == "mps" and hasattr(torch, "mps") and hasattr(torch.mps, "empty_cache"):
            torch.mps.empty_cache()
        elif device_used == "cuda":
            torch.cuda.empty_cache()

    stem_arrays, chunking = overlap_add_separate(
        wav_t.detach().cpu().float().numpy(),
        int(sr),
        _separate_piece,
        chunk_seconds=chunk_seconds,
        overlap_seconds=overlap_seconds,
        on_chunk_done=_release_device_memory,
    )
    stems = {k: torch.from_numpy(v.astype("float32")) for k, v in stem_arrays.items()}
    return stems, wav_t, int(sr), eff_quality, dtype_label, chunking


def _write_tensor_wav(path: Path, tensor: Any, sr: int) -> None:
    import soundfile as sf
    arr = tensor.detach().cpu().float().numpy().T
    sf.write(str(path), arr, sr, subtype="PCM_24")


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        return 2
    req_path = Path(argv[1])
    resp_path = Path(argv[2])
    req = json.loads(req_path.read_text(encoding="utf-8"))
    mode = req.get("mode")
    device_pref = str(req.get("device") or "auto")
    model_name = str(req.get("model_name") or "v1-Small")
    quality = req.get("quality")
    dtype_pref = str(req.get("dtype") or "auto")
    ckpt_path = Path(req["checkpoint_path"])
    chunk_seconds = req.get("chunk_seconds", DEFAULT_CHUNK_SECONDS)
    overlap_seconds = req.get("overlap_seconds", DEFAULT_OVERLAP_SECONDS)

    if model_name not in SUPPORTED_MODELS:
        resp_path.write_text(
            json.dumps(
                {
                    "status": "error",
                    "backend": "stem_fission_torch",
                    "failure_kind": "invalid_request",
                    "error": f"Unsupported Stem Fission model_name {model_name!r}; expected one of {SUPPORTED_MODELS}",
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return 1

    probe = _probe_fission_backend(device_pref)
    if not probe.get("ok"):
        resp_path.write_text(
            json.dumps(
                {
                    "status": "error",
                    "backend": "stem_fission_torch",
                    "failure_kind": probe.get("failure_kind", "preflight_error"),
                    "returncode": probe.get("returncode"),
                    "signal": probe.get("signal"),
                    "error": probe.get("error") or "stem_fission runtime unavailable",
                    "preflight": {"ok": False, "probes": {"stem_fission_torch": probe}},
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return 1

    device_used = str(probe.get("device_used") or "cpu")
    fallback_reason = probe.get("fallback_reason")
    weights = _weights_summary(ckpt_path)

    if mode in ("inspect", "preflight"):
        profile = {
            "backend": "stem_fission_torch",
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "machine": platform.machine(),
            "device_requested": device_pref,
            "device_used": device_used,
            "dtype_default": "bfloat16" if device_used in ("mps", "cuda") else "float32",
            "mps_available": probe.get("mps_available"),
            "cuda_available": probe.get("cuda_available"),
            "supported_models": list(SUPPORTED_MODELS),
            "chunking_defaults": {
                "chunk_seconds": DEFAULT_CHUNK_SECONDS,
                "overlap_seconds": DEFAULT_OVERLAP_SECONDS,
            },
            "mps_fallback_enabled": os.environ.get("PYTORCH_ENABLE_MPS_FALLBACK") == "1",
            "checkpoint_weights": weights,
            "packages": {
                "stem_fission": _pkg_version("stem-fission"),
                "torch": _pkg_version("torch"),
                "torchaudio": _pkg_version("torchaudio"),
                "soundfile": _pkg_version("soundfile"),
            },
            **({"device_fallback_reason": fallback_reason} if fallback_reason else {}),
        }
        resp_path.write_text(
            json.dumps(
                {
                    "status": "ok",
                    "backend": "stem_fission_torch",
                    "device_used": device_used,
                    "profile": profile,
                    "preflight": {"ok": True, "probes": {"stem_fission_torch": probe}},
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return 0

    if mode == "separate":
        try:
            prompt = str(req.get("prompt") or "vocals")
            target_stems = _resolve_prompt_stems(prompt, model_name)
            stems, wav_t, sr, eff_quality, dtype_label, chunking = _run_fission(
                checkpoint_path=ckpt_path,
                input_wav_path=Path(req["input_wav_path"]),
                model_name=model_name,
                quality=quality,
                requested_stems=target_stems,
                device_used=device_used,
                dtype_pref=dtype_pref,
                chunk_seconds=chunk_seconds,
                overlap_seconds=overlap_seconds,
            )
            missing = [s for s in target_stems if s not in stems]
            if missing:
                raise RuntimeError(f"Stem Fission did not return requested stem(s): {missing}")
            target_t = sum(stems[s] for s in target_stems)
            residual_t = wav_t - target_t
            _write_tensor_wav(Path(req["target_wav_path"]), target_t, sr)
            _write_tensor_wav(Path(req["residual_wav_path"]), residual_t, sr)
            resp_path.write_text(
                json.dumps(
                    {
                        "status": "ok",
                        "backend": "stem_fission_torch",
                        "device_used": device_used,
                        "dtype_used": dtype_label,
                        "model_name": model_name,
                        "quality": eff_quality,
                        "resolved_stems": target_stems,
                        "output_sample_rate": sr,
                        "chunking": chunking,
                        **({"device_fallback_reason": fallback_reason} if fallback_reason else {}),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            return 0
        except Exception as exc:  # noqa: BLE001 - runner must always write a bounded error response
            resp_path.write_text(
                json.dumps(
                    {
                        "status": "error",
                        "backend": "stem_fission_torch",
                        "failure_kind": "separation_error",
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            return 1

    if mode == "separate_multistem":
        try:
            req_stems = req.get("stems")
            out_dir = Path(req["output_stems_dir"])
            out_dir.mkdir(parents=True, exist_ok=True)
            stems, wav_t, sr, eff_quality, dtype_label, chunking = _run_fission(
                checkpoint_path=ckpt_path,
                input_wav_path=Path(req["input_wav_path"]),
                model_name=model_name,
                quality=quality,
                requested_stems=req_stems,
                device_used=device_used,
                dtype_pref=dtype_pref,
                chunk_seconds=chunk_seconds,
                overlap_seconds=overlap_seconds,
            )
            selected = list(req_stems) if req_stems else list(stems.keys())
            emitted: dict[str, str] = {}
            for sname in selected:
                if sname not in stems:
                    raise RuntimeError(f"Stem Fission did not produce stem {sname!r}")
                out_p = out_dir / f"{sname}.wav"
                _write_tensor_wav(out_p, stems[sname], sr)
                emitted[sname] = str(out_p)
            # If a strict subset of stems was requested, also emit exact complement residual.wav!
            if req_stems and set(selected) < set(MODEL_STEMS[model_name]):
                residual_t = wav_t - sum(stems[s] for s in selected)
                res_p = out_dir / "residual.wav"
                _write_tensor_wav(res_p, residual_t, sr)
                emitted["residual"] = str(res_p)

            resp_path.write_text(
                json.dumps(
                    {
                        "status": "ok",
                        "backend": "stem_fission_torch",
                        "device_used": device_used,
                        "dtype_used": dtype_label,
                        "model_name": model_name,
                        "quality": eff_quality,
                        "stems": emitted,
                        "output_sample_rate": sr,
                        "chunking": chunking,
                        **({"device_fallback_reason": fallback_reason} if fallback_reason else {}),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            return 0
        except Exception as exc:  # noqa: BLE001 - runner must always write a bounded error response
            resp_path.write_text(
                json.dumps(
                    {
                        "status": "error",
                        "backend": "stem_fission_torch",
                        "failure_kind": "separation_error",
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            return 1

    resp_path.write_text(
        json.dumps({"status": "error", "error": f"Unknown mode {mode!r}"}, indent=2),
        encoding="utf-8",
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
