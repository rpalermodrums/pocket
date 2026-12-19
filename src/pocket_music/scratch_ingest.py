# SPDX-License-Identifier: AGPL-3.0-only
"""Bounded scratch WAV ingest for browser Web Audio renders and live practice takes.

Persists validated PCM16/PCM24/FLOAT/DOUBLE WAV bytes append-only into a content-addressed
Pocket artifact store (`artifacts/<sha256>/capture.wav`), returning an immutable
`pocket.scratch-audio-ingest/v1` receipt and `identify_audio` metadata without ever
overwriting existing files or applying implicit fades, resampling, or normalization.
"""
from __future__ import annotations

import base64
import binascii
import io
from pathlib import Path
from typing import Literal

import numpy as np
import soundfile as sf
from typing_extensions import TypedDict

from .artifact_store import per_call_verification, put_bytes, put_record, receipt, run_request
from .assets import identify_audio
from .errors import PocketError
from .harmony_model import validate_attribution

SCHEMA = "pocket.scratch-audio-ingest/v1"
AUDIO_BYTES_SCHEMA = "pocket.audio-source-bytes/v1"
MAX_WAV_BYTES = 15 * 1024 * 1024
MAX_BASE64_CHARS = ((MAX_WAV_BYTES + 2) // 3) * 4 + 4096
ALLOWED_SUBTYPES = frozenset({"PCM_16", "PCM_24", "PCM_32", "FLOAT", "DOUBLE"})
ALLOWED_ORIGINS = frozenset({"user_recording", "synthesized_reference"})


class ScratchIngestAttribution(TypedDict):
    __pydantic_config__ = {"extra": "forbid", "strict": True}  # noqa: RUF012
    actor: str
    actor_kind: Literal["human", "agent"]
    statement: str
    uncertainty: list[str]


def _decode_and_validate_wav_bytes(wav_base64: str) -> tuple[bytes, dict]:
    if not isinstance(wav_base64, str) or not wav_base64.strip():
        raise PocketError("wav_base64 must be a non-empty base64-encoded WAV string", code="invalid_arguments")
    raw_b64 = wav_base64.strip()
    if raw_b64.startswith("data:"):
        comma = raw_b64.find(",")
        if comma < 0 or ";base64" not in raw_b64[:comma].lower():
            raise PocketError("data: URI must carry ';base64,' WAV payload", code="invalid_arguments")
        raw_b64 = raw_b64[comma + 1 :].strip()
    if len(raw_b64) > MAX_BASE64_CHARS:
        raise PocketError(
            f"Encoded WAV exceeds maximum scratch ingest size ({MAX_WAV_BYTES} bytes)",
            code="invalid_arguments",
        )
    try:
        payload = base64.b64decode(raw_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise PocketError(f"Invalid base64 WAV payload: {exc}", code="invalid_arguments") from exc
    if not (44 <= len(payload) <= MAX_WAV_BYTES):
        raise PocketError(
            f"Decoded WAV payload must be between 44 and {MAX_WAV_BYTES} bytes",
            code="invalid_arguments",
        )
    if payload[:4] not in (b"RIFF", b"RF64") or payload[8:12] != b"WAVE":
        raise PocketError("Scratch audio ingest requires RIFF/WAVE bytes", code="unsupported_profile")

    try:
        with sf.SoundFile(io.BytesIO(payload)) as stream:
            fmt = stream.format
            sub = stream.subtype
            sr = int(stream.samplerate)
            ch = int(stream.channels)
            frames = int(len(stream))
            if fmt not in ("WAV", "WAVEX") or sub not in ALLOWED_SUBTYPES:
                raise PocketError(
                    f"Unsupported WAV format/subtype {fmt}/{sub}; expected WAV in {sorted(ALLOWED_SUBTYPES)}",
                    code="unsupported_profile",
                )
            if ch not in (1, 2) or not (8000 <= sr <= 96000) or frames <= 0:
                raise PocketError(
                    "Scratch WAV requires 1 or 2 channels, sample_rate in 8000..96000 Hz, and positive frame count",
                    code="invalid_arguments",
                )
            samples = stream.read(dtype="float64", always_2d=True)
    except PocketError:
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        raise PocketError(f"Cannot decode WAV payload: {exc}", code="invalid_arguments") from exc

    if samples.shape != (frames, ch) or not np.isfinite(samples).all():
        raise PocketError("WAV payload contains incomplete or nonfinite (NaN/Inf) samples", code="invalid_arguments")
    peak_abs = float(np.max(np.abs(samples))) if frames > 0 else 0.0
    rms = float(np.sqrt(np.mean(samples * samples))) if frames > 0 else 0.0
    return payload, {
        "format": "WAV",
        "subtype": sub,
        "sample_rate": sr,
        "channels": ch,
        "frames": frames,
        "duration_seconds": frames / float(sr),
        "peak_abs": round(peak_abs, 6),
        "rms": round(rms, 6),
    }


@per_call_verification
def workspace_ingest_scratch_wav(
    *,
    store_root: str,
    request_id: str,
    wav_base64: str,
    source_origin: Literal["user_recording", "synthesized_reference"],
    attribution: ScratchIngestAttribution,
    label: str | None = None,
) -> dict:
    """Validate and persist an in-memory WAV clip append-only into a workspace store, returning an identify_audio receipt."""
    if not isinstance(store_root, str) or not store_root.strip():
        raise PocketError("store_root must be a non-empty directory path", code="invalid_arguments")
    if source_origin not in ALLOWED_ORIGINS:
        raise PocketError(
            f"source_origin must be one of {sorted(ALLOWED_ORIGINS)}",
            code="invalid_arguments",
        )
    cleaned_attr = validate_attribution(attribution, label="attribution")
    cleaned_label: str | None = None
    if label is not None:
        if not isinstance(label, str) or not label.strip() or len(label) > 200:
            raise PocketError("label must be non-empty text within 200 characters when supplied", code="invalid_arguments")
        cleaned_label = label.strip()

    payload, signal_summary = _decode_and_validate_wav_bytes(wav_base64)

    def work():
        audio_handle = put_bytes(payload, store_root, "capture.wav", AUDIO_BYTES_SCHEMA)
        root_resolved = Path(store_root).expanduser().resolve()
        capture_file = root_resolved / audio_handle["artifact_uri"]
        asset = identify_audio(capture_file)
        if asset["sha256"] != audio_handle["sha256"]:
            raise PocketError("Captured WAV byte identity mismatch after store write")

        record = {
            "schema": SCHEMA,
            "source_origin": source_origin,
            "label": cleaned_label,
            "attribution": cleaned_attr,
            "audio": audio_handle,
            "asset": {k: v for k, v in asset.items() if k != "local_path"},
            "signal_summary": signal_summary,
            "processing": {
                "fades": False,
                "normalization": False,
                "resampling": False,
                "channel_conversion": False,
            },
            "coverage": {
                "basis": "authored" if source_origin == "synthesized_reference" else "captured_source",
                "human_listening": "not_performed",
            },
        }
        ingest_handle = put_record(record, store_root)
        return receipt(
            artifacts={"ingest": ingest_handle, "audio": audio_handle},
            coverage=record["coverage"],
            source_origin=source_origin,
            label=cleaned_label,
            capture_path=str(capture_file),
            store_relative_path=audio_handle["artifact_uri"],
            asset=asset,
            signal_summary=signal_summary,
        )

    # Bind request idempotency to the decoded audio SHA-256 rather than duplicating megabytes of base64 in the request journal.
    import hashlib

    wav_sha = hashlib.sha256(payload).hexdigest()
    return run_request(
        store_root,
        request_id,
        "workspace_ingest_scratch_wav",
        {
            "wav_sha256": wav_sha,
            "wav_bytes": len(payload),
            "source_origin": source_origin,
            "attribution": cleaned_attr,
            "label": cleaned_label,
        },
        work,
    )
