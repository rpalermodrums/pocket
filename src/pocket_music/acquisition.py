# SPDX-License-Identifier: AGPL-3.0-only
"""Optional bounded yt-dlp acquisition, with immutable originals and explicit derivatives."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlparse

import numpy as np
import soundfile as sf

from .assets import identify_audio, sha256_file
from .errors import PocketError
from .spotify_bridge import _checked_plan, _new_dir
from .stitch import _integer, _now, _number, _seal, _text

_SCHEMA = "pocket.acquisition-plan/v1"
_COMMON = ["--ignore-config", "--no-plugin-dirs", "--no-cache-dir"]
_MAX_SOURCE_SECONDS_WITH_SECTION = 43200.0
_TOOL_NAMES = ("yt-dlp", "ffmpeg", "ffprobe", "deno")


def _tool_search_dirs() -> tuple[Path, ...]:
    return (
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        Path.home() / ".local" / "bin",
    )


def _find_executable(executable: str) -> str | None:
    if not isinstance(executable, str) or not executable.strip():
        return None
    if os.sep in executable or (os.altsep and os.altsep in executable):
        candidate = Path(executable).expanduser()
        return str(candidate) if candidate.is_file() and os.access(candidate, os.X_OK) else None
    found = shutil.which(executable)
    if found:
        return found
    for directory in _tool_search_dirs():
        candidate = directory / executable
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _resolve_executable(executable: str) -> str:
    return _find_executable(executable) or executable


def discover_external_tools() -> dict[str, str | None]:
    """Discover optional acquisition/media executables across PATH and standard user/system bin dirs."""
    return {name: _find_executable(name) for name in _TOOL_NAMES}


def _yt_dlp_base(executable: str, deno_executable: str | None) -> list[str]:
    resolved = _resolve_executable(executable)
    args = [resolved, *_COMMON]
    if deno_executable:
        args.extend(["--js-runtimes", f"deno:{deno_executable}"])
    return args


def _format_section_seconds(value: float) -> str:
    value = 0.0 if value == 0 else value
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return text or "0"


def _url(value: str) -> str:
    value = _text(value, "source_url", 4000)
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise PocketError("source_url must be an HTTP(S) URL without embedded credentials")
    if parsed.hostname.lower() in ("spotify.com", "open.spotify.com", "api.spotify.com"):
        raise PocketError("Spotify streaming URLs are not acquisition sources")
    return value


def _run(args: list[str], *, timeout: int = 180) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PocketError("Optional media executable unavailable or operation timed out") from exc


def _diagnostic(value: str) -> str:
    return re.sub(r"https?://\S+", "[URL omitted]", value[-8000:])


def _json_command(args: list[str], *, timeout: int = 180) -> dict:
    process = _run(args, timeout=timeout)
    if process.returncode:
        raise PocketError("Media metadata command failed; no recording was published")
    if len(process.stdout) > 8_000_000:
        raise PocketError("Metadata exceeds bounded response size")
    try:
        data = json.loads(process.stdout)
    except (ValueError, TypeError) as exc:
        raise PocketError("Media metadata is malformed") from exc
    if not isinstance(data, dict):
        raise PocketError("Media metadata must be an object")
    return data


def discover_sources(query: str, *, limit: int = 5, executable: str = "yt-dlp") -> dict:
    """Return bounded YouTube metadata candidates. Never download or choose an edition."""
    query = _text(query, "query", 300)
    _integer(limit, "limit", 1)
    if limit > 10:
        raise PocketError("Discovery limit must be at most 10")
    deno_bin = _find_executable("deno")
    info = _json_command([*_yt_dlp_base(executable, deno_bin), "--flat-playlist", "--skip-download",
                          "--dump-single-json", "--", f"ytsearch{limit}:{query}"])
    entries = info.get("entries")
    if not isinstance(entries, list):
        raise PocketError("Discovery returned malformed candidates")
    candidates = []
    for item in entries[:limit]:
        if not isinstance(item, dict):
            continue
        url = item.get("webpage_url") or item.get("url")
        try:
            url = _url(url)
        except PocketError:
            continue
        candidates.append({k: item.get(k) for k in ("id", "title", "channel", "uploader", "duration")}
                          | {"source_url": url, "version_identity": "unverified"})
    return {"schema": "pocket.source-discovery/v1", "query": query, "candidates": candidates,
            "downloaded": False, "automatic_selection": False}


def _format_id(value: str) -> str:
    if (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", value)
            or value in {"best", "worst", "bestaudio", "worstaudio", "bestvideo", "worstvideo", "all"}):
        raise PocketError("format_id must be one concrete format ID, not a selection expression")
    return value


def inspect_source_formats(source_url: str, *, executable: str = "yt-dlp", limit: int = 32) -> dict:
    """Inspect bounded audio formats for an explicit retry; expose no signed media URLs."""
    source_url = _url(source_url)
    _integer(limit, "limit", 1)
    if limit > 64:
        raise PocketError("Format inspection limit must be at most 64")
    deno_bin = _find_executable("deno")
    info = _json_command([*_yt_dlp_base(executable, deno_bin), "--no-playlist", "--skip-download",
                          "--dump-single-json", "--", source_url])
    if info.get("entries") is not None or info.get("is_live"):
        raise PocketError("Inspect one finite recording source")
    rows = info.get("formats")
    if not isinstance(rows, list):
        rows = [info]
    formats = []
    for row in rows:
        if not isinstance(row, dict) or row.get("acodec") in (None, "none"):
            continue
        try:
            ident = _format_id(row.get("format_id"))
        except PocketError:
            continue
        fields = {key: row.get(key) for key in
                  ("ext", "acodec", "vcodec", "abr", "asr", "audio_channels", "filesize", "filesize_approx")
                  if isinstance(row.get(key), (str, int, float, type(None)))}
        fields = {key: (None if isinstance(value, float) and not math.isfinite(value) else value)
                  for key, value in fields.items()}
        formats.append({"format_id": ident, **fields})
    return {"schema": "pocket.source-formats/v1", "source_url": source_url,
            "source": _metadata(info), "formats": formats[:limit],
            "total_audio_formats": len(formats), "truncated": len(formats) > limit,
            "downloaded": False, "quality": "Reported encoding metadata; not a fidelity ranking"}


def plan_acquisition(
    source_url: str, output_dir: str, *, version_note: str, authorization_note: str,
    expected_source_id: str | None = None, sample_rate: int | None = None,
    channels: int | None = None, format_id: str | None = None,
    section_start_seconds: float | None = None,
    section_end_seconds: float | None = None,
    maximum_source_seconds: float | None = None,
) -> dict:
    """Seal an explicitly selected URL. None rate/channels preserves decoded source format."""
    source_url = _url(source_url)
    if format_id is not None:
        _format_id(format_id)
    if sample_rate is not None:
        _integer(sample_rate, "sample_rate", 8000)
        if sample_rate > 192000:
            raise PocketError("sample_rate must be at most 192000")
    if channels is not None and (type(channels) is not int or channels not in (1, 2)):
        raise PocketError("Explicit channels must be 1 or 2")
    if (section_start_seconds is None) != (section_end_seconds is None):
        raise PocketError("Both section_start_seconds and section_end_seconds are required for bounded-section acquisition")
    bounded_section = section_start_seconds is not None
    section_start: float | None = None
    section_end: float | None = None
    if bounded_section:
        section_start = _number(section_start_seconds, "section_start_seconds")
        section_end = _number(section_end_seconds, "section_end_seconds")
        section_start = 0.0 if section_start == 0 else section_start
        section_end = 0.0 if section_end == 0 else section_end
        if section_start < 0:
            raise PocketError("section_start_seconds must be >= 0")
        if section_end <= section_start:
            raise PocketError("section_end_seconds must be greater than section_start_seconds")
        if (
            section_end - section_start < 1e-6
            or _format_section_seconds(section_start) == _format_section_seconds(section_end)
        ):
            raise PocketError(
                "Bounded section must span at least 1 microsecond with distinct formatted endpoints"
            )
        if section_end - section_start > 1800:
            raise PocketError("Bounded section exceeds 1800-second (30-minute) acquisition bound")
        if maximum_source_seconds is not None:
            max_source = _number(maximum_source_seconds, "maximum_source_seconds")
            if max_source <= 0 or max_source > _MAX_SOURCE_SECONDS_WITH_SECTION:
                raise PocketError(f"maximum_source_seconds must be > 0 and <= {_MAX_SOURCE_SECONDS_WITH_SECTION:g}")
            if section_end > max_source:
                raise PocketError("section_end_seconds exceeds maximum_source_seconds")
        else:
            max_source = _MAX_SOURCE_SECONDS_WITH_SECTION
    else:
        if maximum_source_seconds is not None:
            max_source = _number(maximum_source_seconds, "maximum_source_seconds")
            if max_source <= 0 or max_source > 1800:
                raise PocketError(
                    "Full-source acquisition cannot exceed 1800 seconds; specify section_start_seconds and section_end_seconds for bounded archival excerpts"
                )
        else:
            max_source = 1800.0
    plan = {"schema": _SCHEMA, "created_at": _now(), "source_url": source_url,
            "version_note": _text(version_note, "version_note", 2000),
            "authorization_note": _text(authorization_note, "authorization_note", 2000),
            "expected_source_id": None if expected_source_id is None else
            _text(expected_source_id, "expected_source_id", 200),
            "sample_rate": sample_rate, "channels": channels,
            "format_id": format_id,
            "format_policy": ("explicit inspected format; verify exact ID before download" if format_id else
                              "bestaudio/best; pin selected accessible format before download"),
            "acquisition_mode": "bounded_section" if bounded_section else "full_source",
            "section_start_seconds": section_start,
            "section_end_seconds": section_end,
            "maximum_source_seconds": max_source,
            "maximum_seconds": 1800, "maximum_original_bytes": 512 * 1024 * 1024,
            "gain_db": 0, "fades": False, "normalization": False,
            "version_identity": "unverified"}
    folder = _new_dir(output_dir)
    digest = _seal(folder, "plan.json", plan)
    return {"schema": "pocket.acquisition-plan-handle/v1", "plan_dir": str(folder),
            "path": str(folder / "plan.json"), "sha256": digest,
            "status": "planned", "version_identity": "unverified",
            "acquisition_mode": plan["acquisition_mode"],
            "section_start_seconds": section_start,
            "section_end_seconds": section_end,
            "maximum_source_seconds": max_source}


def _metadata(info: dict) -> dict:
    keys = ("id", "title", "channel", "channel_id", "uploader", "webpage_url", "duration",
            "upload_date", "format_id", "format", "acodec", "abr", "asr", "audio_channels", "ext")
    # Do not persist signed CDN URLs, request headers, cookies or the full extractor dump.
    return {k: info.get(k) for k in keys if isinstance(info.get(k), (str, int, float, bool, type(None)))}


def _probe(path: Path, executable: str) -> dict:
    info = _json_command([executable, "-v", "error", "-show_format", "-show_streams", "-of", "json",
                          str(path)])
    streams = [s for s in info.get("streams", []) if isinstance(s, dict) and s.get("codec_type") == "audio"]
    if len(streams) != 1:
        raise PocketError("Source must contain exactly one unambiguous audio stream")
    stream = streams[0]
    try:
        rate, channels = int(stream["sample_rate"]), int(stream["channels"])
        duration = float(stream.get("duration") or info.get("format", {}).get("duration"))
    except (KeyError, ValueError, TypeError) as exc:
        raise PocketError("Source audio clock/channel/duration metadata is incomplete") from exc
    if not 8000 <= rate <= 192000 or not 1 <= channels <= 8 or not 0 < duration <= 1800:
        raise PocketError("Source exceeds supported rate/channel/duration bounds")
    return {"sample_rate": rate, "channels": channels, "duration_seconds": duration,
            "codec": stream.get("codec_name"), "container": info.get("format", {}).get("format_name"),
            "bit_rate": stream.get("bit_rate") or info.get("format", {}).get("bit_rate")}


def _scan(path: Path) -> dict:
    frames = nonfinite = nonzero = overs = sustained_clip_runs = 0
    peak = squared = 0.0
    with sf.SoundFile(path) as source:
        channels, rate = source.channels, source.samplerate
        tail_clip_len = [0] * channels
        for block in source.blocks(blocksize=65536, dtype="float64", always_2d=True):
            frames += len(block)
            finite = np.isfinite(block)
            nonfinite += int((~finite).sum())
            values = block[finite]
            nonzero += int(np.count_nonzero(values))
            overs += int(np.count_nonzero(np.abs(values) >= 1))
            peak = max(peak, float(np.max(np.abs(values), initial=0)))
            squared += float(np.dot(values, values))
            with np.errstate(invalid="ignore"):
                clipped = finite & (np.abs(block) >= 1.0)
            for ch in range(channels):
                c = clipped[:, ch]
                prev_k = tail_clip_len[ch]
                if not np.any(c):
                    tail_clip_len[ch] = 0
                    continue
                if prev_k >= 3:
                    if np.all(c):
                        continue
                    c = c[int(np.argmin(c)) :]
                elif prev_k > 0:
                    c = np.concatenate((np.ones(prev_k, dtype=bool), c))
                # Count runs of >= 3 consecutive full-scale samples (sustained hard clipping)
                padded = np.concatenate(([False], c, [False]))
                diffs = np.diff(padded.astype(np.int8))
                starts = np.where(diffs == 1)[0]
                ends = np.where(diffs == -1)[0]
                sustained_clip_runs += int(np.sum((ends - starts) >= 3))
                tail_clip_len[ch] = int(ends[-1] - starts[-1]) if c[-1] else 0
    rms = math.sqrt(squared / max(1, frames * channels))
    inter_sample_only = bool(overs > 0 and sustained_clip_runs == 0)
    reasons = []
    if frames == 0 or nonfinite:
        reasons.append("empty_or_nonfinite")
    if not nonzero:
        reasons.append("digital_silence")
    elif rms <= 0.001:
        reasons.append("near_silence_rms_at_or_below_minus_60_dbfs")
    if overs:
        reasons.append("samples_at_or_above_full_scale")
    if sustained_clip_runs:
        reasons.append("sustained_hard_clipping")
    return {"frames": frames, "sample_rate": rate, "channels": channels,
            "nonfinite_samples": nonfinite, "nonzero_samples": nonzero, "full_scale_samples": overs,
            "sustained_clip_runs": sustained_clip_runs,
            "inter_sample_overshoot_only": inter_sample_only,
            "sample_peak_dbfs": 20 * math.log10(peak) if peak else None,
            "rms_dbfs": 20 * math.log10(rms) if rms else None,
            "status": "usable" if not reasons else "needs_review", "reasons": reasons,
            "true_peak_measured": False, "auditioned": False}


def acquire_source(
    plan_dir: str, *, expected_plan_sha256: str, output_dir: str,
    yt_dlp_executable: str = "yt-dlp", ffmpeg_executable: str = "ffmpeg",
    ffprobe_executable: str = "ffprobe",
) -> dict:
    """Download one approved URL, retain bytes, fully decode and publish an honest receipt."""
    plan_folder = Path(plan_dir).expanduser().resolve()
    plan = _checked_plan(plan_folder, expected_plan_sha256, _SCHEMA)
    _url(plan["source_url"])
    _text(plan.get("authorization_note"), "authorization_note", 2000)
    section_start_raw = plan.get("section_start_seconds")
    section_end_raw = plan.get("section_end_seconds")
    bounded_section = section_start_raw is not None or section_end_raw is not None
    section_start: float | None = None
    section_end: float | None = None
    if bounded_section:
        if section_start_raw is None or section_end_raw is None:
            raise PocketError("Bounded-section plan requires both section_start_seconds and section_end_seconds")
        section_start = _number(section_start_raw, "section_start_seconds")
        section_end = _number(section_end_raw, "section_end_seconds")
        section_start = 0.0 if section_start == 0 else section_start
        section_end = 0.0 if section_end == 0 else section_end
        if section_start < 0 or section_end <= section_start or section_end - section_start > 1800:
            raise PocketError("Bounded section in plan violates [0, 1800]s bounds")
        if (
            section_end - section_start < 1e-6
            or _format_section_seconds(section_start) == _format_section_seconds(section_end)
        ):
            raise PocketError(
                "Bounded section in plan must span at least 1 microsecond with distinct formatted endpoints"
            )
    raw_max = plan.get("maximum_source_seconds")
    if raw_max is not None:
        max_source = _number(raw_max, "maximum_source_seconds")
        cap = _MAX_SOURCE_SECONDS_WITH_SECTION if bounded_section else 1800.0
        if max_source <= 0 or max_source > cap:
            raise PocketError("maximum_source_seconds in plan exceeds supported bound")
        if bounded_section and section_end is not None and section_end > max_source:
            raise PocketError("section_end_seconds exceeds maximum_source_seconds in plan")
    else:
        max_source = _MAX_SOURCE_SECONDS_WITH_SECTION if bounded_section else 1800.0

    yt_dlp_bin = _resolve_executable(yt_dlp_executable)
    ffmpeg_bin = _resolve_executable(ffmpeg_executable)
    ffprobe_bin = _resolve_executable(ffprobe_executable)
    deno_bin = _find_executable("deno")
    ffmpeg_location = _find_executable(ffmpeg_executable)

    folder = _new_dir(output_dir)
    stage = folder / ".staging"
    stage.mkdir()
    result = {"schema": "pocket.acquisition-receipt/v1", "at": _now(),
              "plan_sha256": expected_plan_sha256, "source_url": plan["source_url"],
              "version_note": plan["version_note"], "version_identity": "unverified",
              "authorization_note": plan["authorization_note"],
              "acquisition_mode": "bounded_section" if bounded_section else "full_source",
              "section": {"start_seconds": section_start, "end_seconds": section_end} if bounded_section else None,
              "js_runtime": f"deno:{deno_bin}" if deno_bin else None,
              "ready_for_analysis": False,
              "ready_as_requested_recording": False, "auditioned": False}
    try:
        version = _run([yt_dlp_bin, "--ignore-config", "--version"])
        if version.returncode or not version.stdout.strip():
            raise PocketError("Cannot establish yt-dlp runtime version")
        result["yt_dlp_version"] = version.stdout.strip()[:200]
        for key, executable in (("ffmpeg_version", ffmpeg_bin), ("ffprobe_version", ffprobe_bin)):
            runtime = _run([executable, "-version"])
            if runtime.returncode or not runtime.stdout.strip():
                raise PocketError("Cannot establish decoder/probe runtime version")
            result[key] = runtime.stdout.splitlines()[0][:300]
        info = _json_command([*_yt_dlp_base(yt_dlp_executable, deno_bin), "--no-playlist", "--skip-download",
                              "--dump-single-json", "-f", plan.get("format_id") or "bestaudio/best",
                              "--", plan["source_url"]])
        if info.get("_type") in ("playlist", "multi_video") or info.get("entries") is not None:
            raise PocketError("Select one recording URL, not a playlist")
        if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
            raise PocketError("Live/unbounded sources are unsupported")
        if plan["expected_source_id"] and info.get("id") != plan["expected_source_id"]:
            raise PocketError("Source ID differs from the approved plan")
        if not isinstance(info.get("id"), str) or not info["id"]:
            raise PocketError("Extractor did not establish a stable source ID")
        duration = info.get("duration")
        if not isinstance(duration, bool) and isinstance(duration, (int, float)):
            if not math.isfinite(duration) or duration <= 0:
                raise PocketError("Source duration is invalid")
            if not bounded_section and duration > max_source:
                raise PocketError("Source exceeds 30-minute acquisition bound")
            if bounded_section and section_start is not None and section_end is not None:
                if duration > max_source:
                    raise PocketError("Source exceeds maximum_source_seconds acquisition bound")
                if section_start >= duration:
                    raise PocketError("section_start_seconds is at or beyond source duration")
                if section_end > duration:
                    raise PocketError("section_end_seconds exceeds source duration")
        format_id = info.get("format_id")
        if not isinstance(format_id, str) or not format_id or len(format_id) > 100:
            raise PocketError("Extractor did not establish a concrete format")
        if plan.get("format_id") is not None and format_id != plan["format_id"]:
            raise PocketError("Inspected format differs from the explicitly selected plan format")
        result["source_metadata"] = _metadata(info)
        args = [*_yt_dlp_base(yt_dlp_executable, deno_bin), "--no-playlist", "--no-overwrites",
                "--abort-on-unavailable-fragments", "--retries", "2", "--fragment-retries", "2",
                "--max-filesize", "512M", "--socket-timeout", "25", "--write-info-json",
                "--no-progress", "-f", format_id]
        if ffmpeg_location:
            args.extend(["--ffmpeg-location", ffmpeg_location])
        if bounded_section and section_start is not None and section_end is not None:
            args.extend(["--download-sections", f"*{_format_section_seconds(section_start)}-{_format_section_seconds(section_end)}"])
        args.extend(["-o", str(stage / "original.%(ext)s"), "--", plan["source_url"]])
        downloaded = _run(args, timeout=600)
        # Store only diagnostic status, never potentially signed URL/error text from subprocesses.
        result["download_exit_code"] = downloaded.returncode
        result["download_diagnostic"] = _diagnostic(downloaded.stderr)
        if downloaded.returncode:
            raise PocketError("Download failed; partial staging files are preserved")
        originals = [p for p in stage.iterdir() if p.is_file() and p.name.startswith("original.")
                     and not p.name.endswith((".json", ".part", ".ytdl"))]
        partial = [p for p in stage.iterdir() if p.name.endswith((".part", ".ytdl"))]
        if len(originals) != 1 or partial:
            raise PocketError("Download output is absent, ambiguous or partial")
        original = originals[0]
        if not 0 < original.stat().st_size <= plan["maximum_original_bytes"]:
            raise PocketError("Original byte size is outside plan bounds")
        downloaded_info_path = stage / "original.info.json"
        if not downloaded_info_path.is_file():
            raise PocketError("Completed download metadata is missing")
        downloaded_info = json.loads(downloaded_info_path.read_text())
        if (not isinstance(downloaded_info, dict) or downloaded_info.get("id") != info.get("id")
                or downloaded_info.get("format_id") != format_id):
            raise PocketError("Downloaded source/format differs from inspected candidate")
        probe = _probe(original, ffprobe_bin)
        original_hash = sha256_file(original)
        decoded = stage / "decoded.wav"
        conversion = ["-ar", str(plan["sample_rate"])] if plan["sample_rate"] is not None else []
        conversion += ["-ac", str(plan["channels"])] if plan["channels"] is not None else []
        # Matroska supplies complete Opus packets. FFmpeg 8.0.1's redundant
        # AVParser reports a packet error on its empty EOF flush. Keep the
        # actual decoder and every diagnostic gate strict; do not suppress logs.
        packet_framed_opus = (probe["codec"] == "opus"
                             and probe["container"] in ("matroska,webm", "matroska", "webm"))
        input_options = ["-fflags", "+noparse+nofillin"] if packet_framed_opus else []
        args = [ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror",
                "-err_detect", "explode", *input_options, "-n", "-i", str(original), "-map", "0:a:0", "-vn",
                *conversion, "-c:a", "pcm_f32le", str(decoded)]
        result["decode_configuration"] = ("packet_framed_matroska_opus_v1" if packet_framed_opus
                                          else "strict_default_v1")
        result["decode_command"] = args
        decode = _run(args, timeout=600)
        result["decode_exit_code"] = decode.returncode
        result["decode_diagnostic"] = _diagnostic(decode.stderr)
        if decode.returncode or decode.stderr.strip():
            raise PocketError("Strict full decode reported an error; staging is preserved")
        identity = identify_audio(decoded)
        signal = _scan(decoded)
        expected_rate = plan["sample_rate"] or probe["sample_rate"]
        expected_channels = plan["channels"] or probe["channels"]
        if identity["sample_rate"] != expected_rate or identity["channels"] != expected_channels:
            raise PocketError("Decoded channel/rate policy mismatch")
        if identity["frames"] != signal["frames"]:
            raise PocketError("Decoded read did not cover the complete header frame count")
        if sha256_file(decoded) != identity["sha256"]:
            raise PocketError("Decoded file changed during signal validation")
        difference = identity["duration_seconds"] - probe["duration_seconds"]
        # Container duration can include packet padding. Preserve the exact discrepancy, never trim it.
        if abs(difference) > 0.1:
            raise PocketError("Decoded duration differs from container by more than 100 ms")
        if sha256_file(original) != original_hash:
            raise PocketError("Original changed during validation")
        _checked_plan(plan_folder, expected_plan_sha256, _SCHEMA)
        original_name = original.name
        original.rename(folder / original_name)
        decoded.rename(folder / "decoded.wav")
        _seal(folder, "source-metadata.json", _metadata(downloaded_info))
        # Full extractor dumps can contain signed URLs; preserve only selected provenance metadata.
        downloaded_info_path.unlink()
        identity["local_path"] = str(folder / "decoded.wav")
        download_warnings = "WARNING" in downloaded.stderr.upper()
        result.update({"status": "completed", "original": {"path": str(folder / original_name),
                       "sha256": original_hash, "bytes": (folder / original_name).stat().st_size,
                       "probe": probe}, "decoded": identity, "signal": signal,
                       "duration_difference_seconds": difference,
                       "conversion": {"sample_rate": plan["sample_rate"], "channels": plan["channels"],
                                      "codec": "pcm_f32le", "gain_db": 0, "fades": False,
                                      "normalization": False},
                       "quality_claim": "Original accessible codec retained; float decode is not a quality upgrade",
                       "readiness_reasons": signal["reasons"] + (["download_warning_requires_review"]
                                                                   if download_warnings else []),
                       "ready_for_analysis": signal["status"] == "usable" and not download_warnings})
    except (PocketError, OSError, ValueError, RuntimeError) as exc:
        result.update({"status": "failed", "reason": str(exc), "partial_artifacts": ".staging",
                       "ready_for_analysis": False})
    digest = _seal(folder, "receipt.json", result)
    return {**result, "path": str(folder / "receipt.json"), "sha256": digest}


CRATE_AUDIT_SCHEMA = "pocket.crate-audit/v1"
_AUDIO_EXTS = frozenset({".wav", ".flac", ".mp3", ".m4a", ".aiff", ".aif", ".ogg", ".opus"})
_DEFAULT_JUNK_PATTERNS = (
    r"\bdj[\s_-]*mix\b",
    r"\bboiler[\s_-]*room\b",
    r"\bessential[\s_-]*mix\b",
    r"\bradio[\s_-]*show\b",
    r"\bpodcast\b",
    r"\bslowed[\s+_-]*(\+|and|&)?[\s_-]*reverb\b",
    r"\bnightcore\b",
    r"\b1[\s_-]*hour\b",
    r"\bteaser\b",
    r"\bsnippet\b",
    r"\binterview\b",
    r"\blive[\s_-]*set\b",
    r"\bfull[\s_-]*set\b",
)


def audit_crate_candidates(
    paths: list[str],
    *,
    min_duration_sec: float = 90.0,
    max_duration_sec: float = 1080.0,
    check_duplicates: bool = True,
    junk_patterns: list[str] | None = None,
) -> dict:
    """Audit local crate files/directories for junk titles, duration outliers, unreadable audio, and byte duplicates.

    Read-only hygiene gate. Never deletes, renames, or modifies any audio files.
    """
    if not isinstance(paths, list) or not paths:
        raise PocketError("paths must be a nonempty list of local file or directory paths")
    min_d = float(min_duration_sec)
    max_d = float(max_duration_sec)
    if not math.isfinite(min_d) or not math.isfinite(max_d) or min_d < 0.0 or max_d <= min_d:
        raise PocketError("min_duration_sec must be >= 0 and max_duration_sec must be > min_duration_sec")
    if type(check_duplicates) is not bool:
        raise PocketError("check_duplicates must be a boolean")

    patterns = [re.compile(p, re.IGNORECASE) for p in (junk_patterns if junk_patterns is not None else _DEFAULT_JUNK_PATTERNS)]

    files: list[Path] = []
    for raw in paths:
        p = Path(_text(raw, "paths[]")).expanduser().resolve()
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            for item in sorted(p.rglob("*")):
                if item.is_file() and item.suffix.lower() in _AUDIO_EXTS and not item.name.startswith("."):
                    files.append(item)
        else:
            raise PocketError(f"Crate path does not exist: {p}")

    # Sort non-junk, shorter canonical filenames first so clean originals own byte SHAs ahead of copies/junk.
    files.sort(key=lambda fp: (any(rx.search(fp.stem) for rx in patterns), len(fp.stem), str(fp)))

    seen_sha: dict[str, str] = {}
    clean: list[dict] = []
    flagged: list[dict] = []

    for fp in files:
        reasons: list[str] = []
        title = fp.stem
        for rx in patterns:
            if rx.search(title):
                reasons.append(f"junk_title_pattern:{rx.pattern}")
                break

        size_bytes = int(fp.stat().st_size)
        sha: str | None = None
        dur_s: float | None = None
        sr: int | None = None
        ch: int | None = None
        if size_bytes == 0:
            reasons.append("empty_file")
        else:
            try:
                info = sf.info(str(fp))
                sr = int(info.samplerate)
                ch = int(info.channels)
                dur_s = float(info.frames) / float(sr) if sr > 0 else None
            except (OSError, sf.SoundFileError, ValueError):
                ffprobe = discover_external_tools()["tools"]["ffprobe"]["path"]
                if ffprobe:
                    proc = subprocess.run(
                        [ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(fp)],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    if proc.returncode == 0 and proc.stdout.strip():
                        meta = json.loads(proc.stdout)
                        astreams = [s for s in (meta.get("streams") or []) if s.get("codec_type") == "audio"]
                        if astreams:
                            sr = int(astreams[0].get("sample_rate") or 0) or None
                            ch = int(astreams[0].get("channels") or 0) or None
                            raw_d = meta.get("format", {}).get("duration") or astreams[0].get("duration")
                            dur_s = float(raw_d) if raw_d is not None else None
                        else:
                            reasons.append("no_audio_stream")
                    else:
                        reasons.append("unreadable_audio")
                else:
                    reasons.append("unreadable_audio")

            if dur_s is not None:
                if dur_s < min_d:
                    reasons.append(f"too_short:{dur_s:.1f}s<{min_d:.1f}s")
                elif dur_s > max_d:
                    reasons.append(f"too_long:{dur_s:.1f}s>{max_d:.1f}s")

            if check_duplicates:
                sha = sha256_file(fp)
                if sha in seen_sha:
                    reasons.append(f"duplicate_bytes_of:{seen_sha[sha]}")
                else:
                    seen_sha[sha] = str(fp)

        row = {
            "path": str(fp),
            "filename": fp.name,
            "file_size_bytes": size_bytes,
            "sha256": sha,
            "sample_rate": sr,
            "channels": ch,
            "duration_sec": round(dur_s, 3) if dur_s is not None else None,
            "reasons": reasons,
        }
        if reasons:
            flagged.append(row)
        else:
            clean.append(row)

    return {
        "schema": CRATE_AUDIT_SCHEMA,
        "scanned_count": len(files),
        "clean_count": len(clean),
        "flagged_count": len(flagged),
        "clean": clean,
        "flagged": flagged,
        "read_only": True,
        "verdict_policy": "Crate hygiene flags technical/metadata anomalies only; never deletes files or judges musical taste.",
    }
