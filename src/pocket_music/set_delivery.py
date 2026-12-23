# SPDX-License-Identifier: AGPL-3.0-only
"""Pre-flight seam energy checks and post-render DJ set deliverable packaging."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from .errors import PocketError

SEAM_ENERGY_SCHEMA = "pocket.seam-energy-check/v1"
DELIVERABLES_SCHEMA = "pocket.set-deliverables/v1"


def _span_rms_db(path: str, start_sec: float, end_sec: float) -> float:
    inf = sf.info(path)
    sr = int(inf.samplerate)
    f0 = max(0, round(start_sec * sr))
    f1 = min(inf.frames, round(end_sec * sr))
    if f1 <= f0:
        return -120.0
    pcm, _ = sf.read(path, start=f0, stop=f1, dtype="float64", always_2d=True)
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
        raise PocketError("slots must be a nonempty list", code="invalid_slots")

    slot_reports: list[dict[str, Any]] = []
    warnings: list[str] = []
    cur_end = 0.0
    arr_spans: list[tuple[float, float]] = []

    for idx, s in enumerate(slots):
        src = str(s["source_path"])
        nbpm = float(s["native_bpm"])
        spb = 60.0 / nbpm
        st_s = float(s.get("source_start_sec", 0.0))
        dur_b = float(s["duration_beats"])
        ov_prev = float(s.get("overlap_from_prev", s.get("overlap_from_prev_beats", 0.0))) if idx > 0 else 0.0
        ov_next = (
            float(slots[idx + 1].get("overlap_from_prev", slots[idx + 1].get("overlap_from_prev_beats", 0.0)))
            if idx + 1 < len(slots)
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
        if ov_prev > 0.0 and (in_rms < low_rms_threshold_db or (body_rms - in_rms) >= dip_below_body_db):
            msg = f"QUIET_INCOMING_SEAM(in={in_rms:.1f}dBFS,body={body_rms:.1f}dBFS)"
            flags.append(msg)
            warnings.append(f"S{idx + 1:02d} {s.get('label', src)}: {msg}")
        if ov_next > 0.0 and (out_rms < low_rms_threshold_db or (body_rms - out_rms) >= dip_below_body_db):
            msg = f"QUIET_OUTGOING_SEAM(out={out_rms:.1f}dBFS,body={body_rms:.1f}dBFS)"
            flags.append(msg)
            warnings.append(f"S{idx + 1:02d} {s.get('label', src)}: {msg}")

        slot_reports.append(
            {
                "slot_index": idx + 1,
                "label": str(s.get("label", Path(src).name)),
                "body_rms_dbfs": body_rms,
                "incoming_seam_rms_dbfs": in_rms,
                "outgoing_seam_rms_dbfs": out_rms,
                "flags": flags,
            }
        )

    aux_reports: list[dict[str, Any]] = []
    for a_idx, ax in enumerate(aux_clips or [], start=1):
        arr_s = float(ax["arr_start_beat"])
        dur_b = float(ax.get("duration_beats", float(ax.get("arr_end_beat", arr_s)) - arr_s))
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
        host_win_rms = _span_rms_db(str(host["source_path"]), h_s0, h_s1)
        host_body_rms = slot_reports[host_i]["body_rms_dbfs"]
        flags = []
        if host_win_rms < low_rms_threshold_db or (host_body_rms - host_win_rms) >= dip_below_body_db:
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
    bm_p = Path(build_manifest_path).expanduser().resolve()
    ap_p = Path(audition_plan_path).expanduser().resolve()
    out_dir = Path(output_dir).expanduser().resolve()
    if not bm_p.is_file():
        raise PocketError(f"build_manifest.json not found: {bm_p}", code="missing_manifest")
    if not ap_p.is_file():
        raise PocketError(f"audition_plan.json not found: {ap_p}", code="missing_audition_plan")

    bm = json.loads(bm_p.read_text(encoding="utf-8"))
    ap = json.loads(ap_p.read_text(encoding="utf-8"))
    wav_p = Path(ap.get("full_set_render_path", ""))
    if not wav_p.is_file():
        wav_p = ap_p.parent / "full_set_render.wav"
    if not wav_p.is_file():
        raise PocketError(f"Rendered WAV not found: {wav_p}", code="missing_render")

    out_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = "".join(c if c.isalnum() or c in ("_", "-") else "_" for c in f"{title}_{tag}").strip("_")
    mp3_p = out_dir / f"{safe_stem}_320k.mp3"
    flac_p = out_dir / f"{safe_stem}.flac"
    cue_p = out_dir / f"{safe_stem}.cue"
    md_p = out_dir / f"{safe_stem}_TRACKLIST.md"

    if encode_flac or encode_mp3:
        ff = shutil.which(ffmpeg_executable) or ffmpeg_executable
        if encode_flac:
            subprocess.run([ff, "-y", "-i", str(wav_p), "-c:a", "flac", "-compression_level", "8", str(flac_p), "-loglevel", "error"], check=True)
        if encode_mp3:
            subprocess.run([ff, "-y", "-i", str(wav_p), "-c:a", "libmp3lame", "-b:a", "320k", str(mp3_p), "-loglevel", "error"], check=True)

    slots = bm.get("slots") or []
    transitions = ap.get("transitions") or []
    aux_clips = bm.get("aux_clips") or []

    with sf.SoundFile(str(wav_p)) as af:
        sr = int(af.samplerate)
        dur_s = af.frames / float(sr)
        boundaries = [0.0] + [float(tr.get("swap_sec", 0.0)) for tr in transitions] + [dur_s]
        slot_rms: list[float] = []
        for i in range(len(slots)):
            f0 = round((boundaries[i] + 4.0) * sr)
            f1 = round((boundaries[i + 1] - 4.0) * sr)
            if f1 > f0:
                af.seek(f0)
                seg = af.read(f1 - f0, dtype="float64", always_2d=True)
                slot_rms.append(round(20.0 * math.log10(max(float(np.sqrt(np.mean(seg * seg) + 1e-24)), 1e-12)), 2))

    hh_t, rem_t = divmod(round(dur_s), 3600)
    mm_t, ss_t = divmod(rem_t, 60)
    runtime_hms = f"{hh_t}:{mm_t:02d}:{ss_t:02d}"

    audio_ref = mp3_p.name if encode_mp3 else wav_p.name
    audio_fmt = "MP3" if encode_mp3 else "WAVE"
    cue_lines = [
        f'PERFORMER "{performer}"',
        f'TITLE "{title} ({tag})"',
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
    for i, (s, ts) in enumerate(zip(slots, times), start=1):
        cue_lines.append(f"  TRACK {i:02d} AUDIO")
        cue_lines.append(f'    TITLE "{s["label"]}"')
        cue_lines.append(f"    INDEX 01 {int(ts // 60):02d}:{int(ts % 60):02d}:00")
        mm_tot, ss = divmod(round(ts), 60)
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
