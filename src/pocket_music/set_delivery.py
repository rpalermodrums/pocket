# SPDX-License-Identifier: AGPL-3.0-only
"""Pre-flight seam energy checks and post-render DJ set deliverable packaging."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from .clasp import enforce_clasp_read_path
from .errors import PocketError

SEAM_ENERGY_SCHEMA = "pocket.seam-energy-check/v1"
DELIVERABLES_SCHEMA = "pocket.set-deliverables/v1"


def _nonempty_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise PocketError(f"{name} must be a non-empty string", code="invalid_arguments")
    return value


def _finite_float(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise PocketError(f"{name} must be a finite number", code="invalid_arguments")
    return float(value)


def _span_rms_db(path: str, start_sec: float, end_sec: float) -> float:
    try:
        inf = sf.info(path)
        sr = int(inf.samplerate)
        f0 = max(0, round(start_sec * sr))
        f1 = min(inf.frames, round(end_sec * sr))
        if f1 <= f0:
            return -120.0
        pcm, _ = sf.read(path, start=f0, stop=f1, dtype="float64", always_2d=True)
    except (OSError, sf.LibsndfileError) as exc:
        raise PocketError(f"Cannot read audio span from {Path(path).name}: {exc}", code="io_error") from exc
    mono = np.mean(pcm, axis=1)
    return round(20.0 * math.log10(max(float(np.sqrt(np.mean(mono * mono) + 1e-24)), 1e-12)), 2)


def check_seam_energy(
    slots: list[dict[str, Any]],
    aux_clips: list[dict[str, Any]] | None = None,
    low_rms_threshold_db: float = -16.0,
    dip_below_body_db: float = 5.5,
) -> dict[str, Any]:
    """Preflight source RMS energy on planned transition seams and aux weave host windows.

    Catches quiet intros and mid-track breakdowns before committing to a full render.
    Read-only: never mutates source audio or slot specs.
    """
    if not isinstance(slots, list) or not slots:
        raise PocketError("slots must be a nonempty list", code="invalid_arguments")
    if aux_clips is not None and not isinstance(aux_clips, list):
        raise PocketError("aux_clips must be a list when supplied", code="invalid_arguments")
    low_thresh = _finite_float(low_rms_threshold_db, "low_rms_threshold_db")
    dip_thresh = _finite_float(dip_below_body_db, "dip_below_body_db")
    if dip_thresh <= 0.0:
        raise PocketError("dip_below_body_db must be > 0", code="invalid_arguments")

    slot_reports: list[dict[str, Any]] = []
    warnings: list[str] = []
    cur_end = 0.0
    arr_spans: list[tuple[float, float]] = []
    resolved_slot_paths: list[str] = []

    for idx, s in enumerate(slots):
        if not isinstance(s, dict):
            raise PocketError(f"slots[{idx}] must be a dict", code="invalid_arguments")
        if "source_path" not in s or "native_bpm" not in s or "duration_beats" not in s:
            raise PocketError(
                f"slots[{idx}] requires 'source_path', 'native_bpm', and 'duration_beats'",
                code="invalid_arguments",
            )
        raw_src = _nonempty_text(s["source_path"], f"slots[{idx}].source_path")
        src_p = enforce_clasp_read_path(Path(raw_src).expanduser(), field_name=f"slots[{idx}].source_path")
        if not src_p.is_file():
            raise PocketError(f"slots[{idx}].source_path not found: {src_p}", code="io_error")
        src = str(src_p)
        resolved_slot_paths.append(src)

        try:
            src_info = sf.info(src)
        except (OSError, sf.LibsndfileError) as exc:
            raise PocketError(f"Cannot inspect audio header for {src_p.name}: {exc}", code="io_error") from exc
        src_dur_s = float(src_info.duration)

        nbpm = _finite_float(s["native_bpm"], f"slots[{idx}].native_bpm")
        if nbpm <= 0.0:
            raise PocketError(f"slots[{idx}].native_bpm must be > 0", code="invalid_arguments")
        spb = 60.0 / nbpm
        st_s = _finite_float(s.get("source_start_sec", 0.0), f"slots[{idx}].source_start_sec")
        if st_s < 0.0 or st_s >= src_dur_s:
            raise PocketError(
                f"slots[{idx}].source_start_sec ({st_s:.3f}s) must lie within [0, {src_dur_s:.3f}s)",
                code="invalid_arguments",
            )
        dur_b = _finite_float(s["duration_beats"], f"slots[{idx}].duration_beats")
        if dur_b <= 0.0:
            raise PocketError(f"slots[{idx}].duration_beats must be > 0", code="invalid_arguments")
        ov_prev = (
            _finite_float(
                s.get("overlap_from_prev", s.get("overlap_from_prev_beats", 0.0)),
                f"slots[{idx}].overlap_from_prev",
            )
            if idx > 0
            else 0.0
        )
        if ov_prev < 0.0:
            raise PocketError(f"slots[{idx}].overlap_from_prev must be >= 0", code="invalid_arguments")
        next_slot = slots[idx + 1] if (idx + 1 < len(slots) and isinstance(slots[idx + 1], dict)) else None
        ov_next = (
            _finite_float(
                next_slot.get("overlap_from_prev", next_slot.get("overlap_from_prev_beats", 0.0)),
                f"slots[{idx + 1}].overlap_from_prev",
            )
            if next_slot is not None
            else 0.0
        )
        arr_s = 0.0 if idx == 0 else max(0.0, cur_end - ov_prev)
        arr_e = arr_s + dur_b
        arr_spans.append((arr_s, arr_e))
        cur_end = arr_e

        body_s0 = st_s + ov_prev * spb
        body_s1 = st_s + max(ov_prev + 8.0, dur_b - ov_next) * spb
        body_rms = _span_rms_db(src, body_s0, body_s1)

        in_rms = _span_rms_db(src, st_s, st_s + max(16.0, ov_prev) * spb) if ov_prev > 0.0 else body_rms
        out_rms = _span_rms_db(src, st_s + max(0.0, dur_b - max(16.0, ov_next)) * spb, st_s + dur_b * spb) if ov_next > 0.0 else body_rms

        flags: list[str] = []
        if ov_prev > 0.0 and (in_rms < low_thresh or (body_rms - in_rms) >= dip_thresh):
            msg = f"QUIET_INCOMING_SEAM(in={in_rms:.1f}dBFS,body={body_rms:.1f}dBFS)"
            flags.append(msg)
            warnings.append(f"S{idx + 1:02d} {s.get('label', src_p.name)}: {msg}")
        if ov_next > 0.0 and (out_rms < low_thresh or (body_rms - out_rms) >= dip_thresh):
            msg = f"QUIET_OUTGOING_SEAM(out={out_rms:.1f}dBFS,body={body_rms:.1f}dBFS)"
            flags.append(msg)
            warnings.append(f"S{idx + 1:02d} {s.get('label', src_p.name)}: {msg}")

        slot_reports.append(
            {
                "slot_index": idx + 1,
                "label": str(s.get("label", src_p.name)),
                "body_rms_dbfs": body_rms,
                "incoming_seam_rms_dbfs": in_rms,
                "outgoing_seam_rms_dbfs": out_rms,
                "flags": flags,
            }
        )

    aux_reports: list[dict[str, Any]] = []
    for a_idx, ax in enumerate(aux_clips or [], start=1):
        if not isinstance(ax, dict):
            raise PocketError(f"aux_clips[{a_idx - 1}] must be a dict", code="invalid_arguments")
        if "arr_start_beat" not in ax:
            raise PocketError(f"aux_clips[{a_idx - 1}] requires 'arr_start_beat'", code="invalid_arguments")
        if ax.get("source_path") is not None:
            raw_ax_src = _nonempty_text(ax["source_path"], f"aux_clips[{a_idx - 1}].source_path")
            ax_p = enforce_clasp_read_path(
                Path(raw_ax_src).expanduser(),
                field_name=f"aux_clips[{a_idx - 1}].source_path",
            )
            if not ax_p.is_file():
                raise PocketError(f"aux_clips[{a_idx - 1}].source_path not found: {ax_p}", code="io_error")
            try:
                ax_dur_s = float(sf.info(str(ax_p)).duration)
            except (OSError, sf.LibsndfileError) as exc:
                raise PocketError(f"Cannot inspect audio header for {ax_p.name}: {exc}", code="io_error") from exc
            ax_st_s = _finite_float(ax.get("source_start_sec", 0.0), f"aux_clips[{a_idx - 1}].source_start_sec")
            if ax_st_s < 0.0 or ax_st_s >= ax_dur_s:
                raise PocketError(
                    f"aux_clips[{a_idx - 1}].source_start_sec ({ax_st_s:.3f}s) must lie within [0, {ax_dur_s:.3f}s)",
                    code="invalid_arguments",
                )
        arr_s = _finite_float(ax["arr_start_beat"], f"aux_clips[{a_idx - 1}].arr_start_beat")
        raw_dur = ax.get("duration_beats")
        if raw_dur is not None:
            dur_b = _finite_float(raw_dur, f"aux_clips[{a_idx - 1}].duration_beats")
        elif ax.get("arr_end_beat") is not None:
            dur_b = _finite_float(ax["arr_end_beat"], f"aux_clips[{a_idx - 1}].arr_end_beat") - arr_s
        else:
            raise PocketError(
                f"aux_clips[{a_idx - 1}] requires 'duration_beats' or 'arr_end_beat'",
                code="invalid_arguments",
            )
        if dur_b <= 0.0:
            raise PocketError(f"aux_clips[{a_idx - 1}] duration_beats must be > 0", code="invalid_arguments")
        mid_b = arr_s + 0.5 * dur_b
        host_i = 0
        for i, (hs, he) in enumerate(arr_spans):
            if hs <= mid_b <= he:
                host_i = i
                break
        host = slots[host_i]
        h_spb = 60.0 / float(host["native_bpm"])
        h_s0 = float(host.get("source_start_sec", 0.0)) + max(0.0, arr_s - arr_spans[host_i][0]) * h_spb
        h_s1 = h_s0 + dur_b * h_spb
        host_win_rms = _span_rms_db(resolved_slot_paths[host_i], h_s0, h_s1)
        host_body_rms = slot_reports[host_i]["body_rms_dbfs"]
        flags = []
        if host_win_rms < low_thresh or (host_body_rms - host_win_rms) >= dip_thresh:
            msg = f"WEAVE_OVER_BREAKDOWN(host_win={host_win_rms:.1f}dBFS,host_body={host_body_rms:.1f}dBFS)"
            flags.append(msg)
            warnings.append(f"W{a_idx:02d} {ax.get('label', 'aux')}: {msg}")
        aux_reports.append(
            {
                "aux_index": a_idx,
                "label": str(ax.get("label", f"aux_{a_idx}")),
                "host_slot_index": host_i + 1,
                "host_window_rms_dbfs": host_win_rms,
                "host_body_rms_dbfs": host_body_rms,
                "flags": flags,
            }
        )

    return {
        "schema": SEAM_ENERGY_SCHEMA,
        "ok": len(warnings) == 0,
        "warning_count": len(warnings),
        "warnings": warnings,
        "slots": slot_reports,
        "aux": aux_reports,
    }


def set_export_deliverables(
    build_manifest_path: str,
    audition_plan_path: str,
    output_dir: str,
    title: str,
    performer: str = "PLRMO",
    tag: str = "v1",
    encode_flac: bool = False,
    encode_mp3: bool = False,
    ffmpeg_executable: str = "ffmpeg",
) -> dict[str, Any]:
    """Package post-render DJ set deliverables (.cue, _TRACKLIST.md, RMS summary, optional FLAC/MP3)."""
    _nonempty_text(build_manifest_path, "build_manifest_path")
    _nonempty_text(audition_plan_path, "audition_plan_path")
    _nonempty_text(output_dir, "output_dir")
    _nonempty_text(title, "title")
    _nonempty_text(performer, "performer")
    _nonempty_text(tag, "tag")
    _nonempty_text(ffmpeg_executable, "ffmpeg_executable")
    if not isinstance(encode_flac, bool) or not isinstance(encode_mp3, bool):
        raise PocketError("encode_flac and encode_mp3 must be booleans", code="invalid_arguments")

    bm_p = enforce_clasp_read_path(Path(build_manifest_path).expanduser(), field_name="build_manifest_path")
    ap_p = enforce_clasp_read_path(Path(audition_plan_path).expanduser(), field_name="audition_plan_path")
    out_raw = Path(output_dir).expanduser()
    if out_raw.is_symlink():
        raise PocketError("output_dir must not be a symlink", code="invalid_arguments")
    out_dir = out_raw.resolve()
    if out_dir.exists() and not out_dir.is_dir():
        raise PocketError(f"output_dir must be a directory path: {out_dir}", code="invalid_arguments")
    if not bm_p.is_file():
        raise PocketError(f"build_manifest.json not found: {bm_p}", code="io_error")
    if not ap_p.is_file():
        raise PocketError(f"audition_plan.json not found: {ap_p}", code="io_error")

    bm = json.loads(bm_p.read_text(encoding="utf-8"))
    ap = json.loads(ap_p.read_text(encoding="utf-8"))
    if not isinstance(bm, dict) or not isinstance(ap, dict):
        raise PocketError("build_manifest_path and audition_plan_path must contain JSON objects", code="invalid_arguments")

    raw_render = ap.get("full_set_render_path")
    if isinstance(raw_render, str) and raw_render.strip():
        cand_raw = Path(raw_render).expanduser()
        cand_p = cand_raw if cand_raw.is_absolute() else (ap_p.parent / cand_raw)
        wav_p = enforce_clasp_read_path(cand_p, field_name="full_set_render_path")
    else:
        wav_p = enforce_clasp_read_path(ap_p.parent / "full_set_render.wav", field_name="full_set_render_path")
    if not wav_p.is_file():
        raise PocketError(f"Rendered WAV not found: {wav_p}", code="io_error")

    safe_stem = "".join(c if c.isalnum() or c in ("_", "-") else "_" for c in f"{title}_{tag}").strip("_")
    if not safe_stem:
        raise PocketError("title and tag must contain at least one alphanumeric character", code="invalid_arguments")
    mp3_p = out_dir / f"{safe_stem}_320k.mp3"
    flac_p = out_dir / f"{safe_stem}.flac"
    cue_p = out_dir / f"{safe_stem}.cue"
    md_p = out_dir / f"{safe_stem}_TRACKLIST.md"

    planned_outputs = [cue_p, md_p]
    if encode_flac:
        planned_outputs.append(flac_p)
    if encode_mp3:
        planned_outputs.append(mp3_p)
    for target_p in planned_outputs:
        if os.path.lexists(target_p):
            raise PocketError(
                f"Deliverable output already exists and will not be overwritten: {target_p.name}; choose a fresh output_dir or tag",
                code="io_error",
            )

    out_dir.mkdir(parents=True, exist_ok=True)

    if encode_flac or encode_mp3:
        ff = shutil.which(ffmpeg_executable) or ffmpeg_executable
        if encode_flac:
            try:
                proc = subprocess.run(
                    [ff, "-n", "-i", str(wav_p), "-c:a", "flac", "-compression_level", "8", str(flac_p), "-loglevel", "error"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            except OSError as exc:
                raise PocketError(f"ffmpeg unavailable for FLAC encoding: {exc}", code="io_error") from exc
            if proc.returncode != 0:
                raise PocketError(f"ffmpeg FLAC encoding failed: {proc.stderr.strip()[:200]}", code="io_error")
        if encode_mp3:
            try:
                proc = subprocess.run(
                    [ff, "-n", "-i", str(wav_p), "-c:a", "libmp3lame", "-b:a", "320k", str(mp3_p), "-loglevel", "error"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            except OSError as exc:
                raise PocketError(f"ffmpeg unavailable for MP3 encoding: {exc}", code="io_error") from exc
            if proc.returncode != 0:
                raise PocketError(f"ffmpeg MP3 encoding failed: {proc.stderr.strip()[:200]}", code="io_error")

    slots = bm.get("slots") or []
    transitions = ap.get("transitions") or []
    aux_clips = bm.get("aux_clips") or []

    try:
        with sf.SoundFile(str(wav_p)) as af:
            sr = int(af.samplerate)
            dur_s = af.frames / float(sr)
            boundaries = [0.0] + [float(tr.get("swap_sec", 0.0)) for tr in transitions] + [dur_s]
            slot_rms: list[float] = []
            for i in range(min(len(slots), len(boundaries) - 1)):
                f0 = max(0, min(af.frames, round((boundaries[i] + 4.0) * sr)))
                f1 = max(0, min(af.frames, round((boundaries[i + 1] - 4.0) * sr)))
                if f1 > f0:
                    af.seek(f0)
                    seg = af.read(f1 - f0, dtype="float64", always_2d=True)
                    slot_rms.append(round(20.0 * math.log10(max(float(np.sqrt(np.mean(seg * seg) + 1e-24)), 1e-12)), 2))
    except (OSError, sf.LibsndfileError) as exc:
        raise PocketError(f"Cannot read rendered audio {wav_p.name}: {exc}", code="io_error") from exc

    hh_t, rem_t = divmod(round(dur_s), 3600)
    mm_t, ss_t = divmod(rem_t, 60)
    runtime_hms = f"{hh_t}:{mm_t:02d}:{ss_t:02d}"

    audio_ref = mp3_p.name if encode_mp3 else (flac_p.name if encode_flac else wav_p.name)
    audio_fmt = "MP3" if encode_mp3 else "WAVE"
    safe_perf = performer.replace('"', "'")
    safe_title = title.replace('"', "'")
    safe_tag = tag.replace('"', "'")
    cue_lines = [
        f'PERFORMER "{safe_perf}"',
        f'TITLE "{safe_title} ({safe_tag})"',
        f'FILE "{audio_ref}" {audio_fmt}',
    ]
    md_lines = [
        f"# {performer} — {title} (`{tag}`)",
        f"**Runtime:** `{runtime_hms}` · **Primary Spine:** `{len(slots)}` · **Aux Layers:** `{len(aux_clips)}`",
        "",
        "| # | Timestamp | Track | Native BPM | Bars | Mode |",
        "|---:|---|---|---:|---:|---|",
    ]
    times = [0.0] + [float(tr.get("swap_sec", 0.0)) for tr in transitions]
    while len(times) < len(slots):
        times.append(times[-1] if times else 0.0)
    for i, (s, ts) in enumerate(zip(slots, times), start=1):
        safe_label = str(s["label"]).replace('"', "'")
        tot_frames_75 = max(0, round(float(ts) * 75.0))
        mm_cue, rem_f = divmod(tot_frames_75, 75 * 60)
        ss_cue, ff_cue = divmod(rem_f, 75)
        cue_lines.append(f"  TRACK {i:02d} AUDIO")
        cue_lines.append(f'    TITLE "{safe_label}"')
        cue_lines.append(f"    INDEX 01 {mm_cue:02d}:{ss_cue:02d}:{ff_cue:02d}")
        mm_tot, ss = divmod(round(float(ts)), 60)
        hh, mm = divmod(mm_tot, 60)
        ts_str = f"{hh}:{mm:02d}:{ss:02d}" if hh else f"{mm:02d}:{ss:02d}"
        dur_b = float(s.get("duration_beats") or (float(s["arr_end_beat"]) - float(s["arr_start_beat"])))
        bars = round(dur_b / 4.0)
        md_lines.append(
            f"| `{i:02d}` | `{ts_str}` | {s['label']} | `{float(s['native_bpm']):.2f}` | `{bars}` | `{s.get('transition_mode', '')}` |"
        )

    cue_p.write_text("\n".join(cue_lines) + "\n", encoding="utf-8")
    md_p.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    return {
        "schema": DELIVERABLES_SCHEMA,
        "tag": tag,
        "runtime_sec": round(dur_s, 3),
        "runtime_hms": runtime_hms,
        "slot_rms_dbfs": slot_rms,
        "slot_rms_spread_db": round(max(slot_rms) - min(slot_rms), 2) if slot_rms else 0.0,
        "cue_path": str(cue_p),
        "tracklist_path": str(md_p),
        "flac_path": str(flac_p) if encode_flac else None,
        "mp3_path": str(mp3_p) if encode_mp3 else None,
    }
