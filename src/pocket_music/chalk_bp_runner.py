# SPDX-License-Identifier: AGPL-3.0-only
"""Isolated offline Basic Pitch ONNX runner for Chalk (full Spotify decoder: peak normalization,
infer_onsets=True, melodia_trick=True, arbitrary-length continuous windowing).

Invoked by pocket_music.chalk_dsp via an isolated Python environment with onnxruntime + soxr + soundfile.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
from pathlib import Path

import numpy as np
import onnxruntime as ort
import soundfile as sf
import soxr
from scipy.signal import argrelmax


def _denied(*_args, **_kwargs):
    raise RuntimeError("Network prohibited in local Chalk Basic Pitch runner")


def _infer_onsets(onsets: np.ndarray, frames: np.ndarray, n_diff: int = 2) -> np.ndarray:
    diffs = []
    for n in range(1, n_diff + 1):
        padded = np.concatenate([np.zeros((n, frames.shape[1]), dtype=np.float32), frames], axis=0)
        diffs.append(padded[n:, :] - padded[:-n, :])
    frame_diff = np.min(diffs, axis=0)
    frame_diff[frame_diff < 0] = 0.0
    frame_diff[:n_diff, :] = 0.0
    peak_diff = float(np.max(frame_diff))
    if peak_diff > 1e-9:
        frame_diff = float(np.max(onsets)) * frame_diff / peak_diff
    return np.maximum(onsets, frame_diff)


def _decode_notes(
    frames: np.ndarray,
    onsets: np.ndarray,
    *,
    onset_thresh: float = 0.40,
    frame_thresh: float = 0.28,
    min_note_frames: int = 5,
    energy_tol: int = 11,
    infer_onsets: bool = False,
    melodia_trick: bool = False,
) -> list[tuple[int, int, int, float]]:
    onsets_eff = _infer_onsets(onsets, frames) if infer_onsets else onsets.copy()
    n_f, n_p = frames.shape
    peak_mat = np.zeros_like(onsets_eff)
    # Use order=3 (~35ms radius) so sustain ripples on held piano/bass notes don't trigger micro-retriggers.
    peaks = argrelmax(onsets_eff, axis=0, order=3)
    peak_mat[peaks] = onsets_eff[peaks]
    peak_mat[peak_mat < onset_thresh] = 0.0
    # Suppress weak mid-sustain ripple peaks when the same pitch is already continuously active.
    retrigger_thresh = max(0.46, onset_thresh + 0.08)
    onset_idx = np.where(peak_mat > 0.0)
    valid_onsets: list[tuple[int, int]] = []
    for ns, freq in zip(onset_idx[0], onset_idx[1]):
        ns_i, fr_i = int(ns), int(freq)
        if ns_i >= 3 and peak_mat[ns_i, fr_i] < retrigger_thresh:
            prev_min = float(np.min(frames[ns_i - 3 : ns_i, fr_i]))
            if prev_min >= frame_thresh * 1.15:
                continue
        valid_onsets.append((ns_i, fr_i))

    remaining = frames.copy()
    events: list[tuple[int, int, int, float]] = []
    for ns, freq in reversed(valid_onsets):
        if ns >= n_f - 1:
            continue
        i = ns + 1
        k = 0
        while i < n_f - 1 and k < energy_tol:
            if remaining[i, freq] < frame_thresh:
                k += 1
            else:
                k = 0
            i += 1
        i -= k
        if i - ns <= min_note_frames:
            continue
        remaining[ns:i, freq] = 0.0
        if freq < n_p - 1:
            remaining[ns:i, freq + 1] = 0.0
        if freq > 0:
            remaining[ns:i, freq - 1] = 0.0
        amp = float(np.mean(frames[ns:i, freq]))
        events.append((ns, int(i), int(freq + 21), amp))

    if melodia_trick:
        while float(np.max(remaining)) > frame_thresh:
            idx_max = np.unravel_index(int(np.argmax(remaining)), remaining.shape)
            i_mid, freq = int(idx_max[0]), int(idx_max[1])
            remaining[i_mid, freq] = 0.0
            i = i_mid + 1
            k = 0
            while i < n_f - 1 and k < energy_tol:
                if remaining[i, freq] < frame_thresh:
                    k += 1
                else:
                    k = 0
                remaining[i, freq] = 0.0
                if freq < n_p - 1:
                    remaining[i, freq + 1] = 0.0
                if freq > 0:
                    remaining[i, freq - 1] = 0.0
                i += 1
            i_end = i - 1 - k
            i = i_mid - 1
            k = 0
            while i > 0 and k < energy_tol:
                if remaining[i, freq] < frame_thresh:
                    k += 1
                else:
                    k = 0
                remaining[i, freq] = 0.0
                if freq < n_p - 1:
                    remaining[i, freq + 1] = 0.0
                if freq > 0:
                    remaining[i, freq - 1] = 0.0
                i -= 1
            i_start = i + 1 + k
            if i_end - i_start <= min_note_frames:
                continue
            amp = float(np.mean(frames[i_start:i_end, freq]))
            events.append((int(i_start), int(i_end), int(freq + 21), amp))

    events.sort(key=lambda r: (r[0], r[2]))
    return events


def _safe_temp_path(raw: str) -> str:
    tmp_root = os.path.realpath(tempfile.gettempdir())
    mac_var = os.path.realpath("/var/folders")
    full = os.path.realpath(os.path.normpath(raw))
    if not full.startswith((tmp_root + os.sep, mac_var + os.sep)):
        raise ValueError("Runner IPC path must reside inside system temp directory")
    return full


def _run(req: dict) -> dict:
    audio_path = req["audio_path"]
    weights_path = req["checkpoint_path"]
    start_frame = int(req.get("start_frame", 0))
    end_frame = int(req["end_frame"])
    opts = req.get("options") or {}
    onset_thresh = float(opts.get("onset_threshold", 0.40))
    frame_thresh = float(opts.get("frame_threshold", 0.28))
    min_note_frames = int(opts.get("min_note_frames", 5))
    min_amp = float(opts.get("min_amplitude", 0.28))
    infer_onsets = bool(opts.get("infer_onsets", False))
    melodia_trick = bool(opts.get("melodia_trick", False))
    normalize_peak = bool(opts.get("normalize_peak", True))

    with sf.SoundFile(audio_path) as f:
        sr = f.samplerate
        f.seek(start_frame)
        pcm = f.read(end_frame - start_frame, dtype="float32", always_2d=True)

    mono = np.mean(pcm, axis=1, dtype=np.float32)
    if len(mono) < 256 or not np.isfinite(mono).all():
        return {"status": "ok", "detector": "basic_pitch_onnx_full_v1", "notes": []}

    peak = float(np.max(np.abs(mono)))
    if peak <= 1e-7:
        return {"status": "ok", "detector": "basic_pitch_onnx_full_v1", "notes": []}

    mono_in = (mono / peak * np.float32(0.90)) if normalize_peak else mono
    audio_22k = (
        mono_in.astype(np.float32, copy=False)
        if sr == 22050
        else soxr.resample(mono_in, sr, 22050, quality="HQ").astype(np.float32)
    )

    sess_opts = ort.SessionOptions()
    sess_opts.intra_op_num_threads = 2
    sess_opts.inter_op_num_threads = 1
    sess = ort.InferenceSession(weights_path, sess_options=sess_opts, providers=["CPUExecutionProvider"])

    padded = np.concatenate([np.zeros(3840, dtype=np.float32), audio_22k])
    starts = list(range(0, len(padded), 36164))
    outputs = ["StatefulPartitionedCall:1", "StatefulPartitionedCall:2", "StatefulPartitionedCall:0"]
    acc_note = []
    acc_onset = []
    for s0 in starts:
        w = np.zeros(43844, dtype=np.float32)
        seg = padded[s0 : s0 + 43844]
        w[: len(seg)] = seg
        vals = sess.run(outputs, {"serving_default_input_2:0": w.reshape(1, 43844, 1)})
        acc_note.append(vals[0][0, 15:-15, :])
        acc_onset.append(vals[1][0, 15:-15, :])

    w_last, rem_samp = divmod(len(audio_22k), 36164)
    n_frames = max(1, w_last * 142 + min(142, round(rem_samp / 256.0)))
    frames_mat = np.concatenate(acc_note, axis=0)[:n_frames]
    onsets_mat = np.concatenate(acc_onset, axis=0)[:n_frames]

    decoded = _decode_notes(
        frames_mat,
        onsets_mat,
        onset_thresh=onset_thresh,
        frame_thresh=frame_thresh,
        min_note_frames=min_note_frames,
        infer_onsets=infer_onsets,
        melodia_trick=melodia_trick,
    )

    def _frame_idx_to_sec(idx: int) -> float:
        # Window w starts at w * 36164 in padded (prefix 3840 = 15 * 256), and retained frame k
        # is local frame 15 + k, so exact audio_22k sample = w * 36164 + k * 256 (zero drift!).
        w_i, k_i = divmod(idx, 142)
        return (w_i * 36164 + k_i * 256) / 22050.0

    notes = []
    for s_idx, e_idx, midi_note, amp in decoded:
        if amp < min_amp:
            continue
        t0 = max(0.0, _frame_idx_to_sec(s_idx))
        t1 = max(t0 + 0.03, _frame_idx_to_sec(e_idx))
        sf_i = start_frame + round(t0 * sr)
        ef_i = min(end_frame, max(sf_i + 1, start_frame + round(t1 * sr)))
        if not (start_frame <= sf_i < ef_i <= end_frame):
            continue
        vel = max(35, min(122, round(45 + 80 * min(1.0, amp))))
        notes.append({
            "start_frame": sf_i,
            "end_frame": ef_i,
            "midi_note": midi_note,
            "velocity": vel,
            "confidence": round(min(0.99, amp), 3),
            "cents": 0.0,
            "is_drum": False,
        })
    return {
        "status": "ok",
        "detector": "basic_pitch_onnx_full_v1",
        "tuning_cents": 0.0,
        "notes": notes,
        "meta": {"normalized_peak": normalize_peak, "raw_peak": round(peak, 5), "note_count": len(notes)},
    }


def main() -> int:
    socket.socket.connect = _denied
    socket.create_connection = _denied
    if len(sys.argv) != 3:
        return 2
    try:
        req_p = _safe_temp_path(sys.argv[1])
        resp_p = _safe_temp_path(sys.argv[2])
        req = json.loads(Path(req_p).read_text(encoding="utf-8"))
        out = _run(req)
    except Exception as exc:  # noqa: BLE001
        out = {"status": "error", "error": f"{type(exc).__name__}: {exc}"[:1024]}
    Path(resp_p).write_text(json.dumps(out), encoding="utf-8")
    return 0 if out.get("status") == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
