# SPDX-License-Identifier: AGPL-3.0-only
"""Multi-part SAM Audio separation orchestration, hallucination gating, and cross-stem bleed arbitration for Chalk.

Builds directly on pocket_music.stem_isolation (stem_model_inspect / stem_separate_sam) so every
SAM Audio invocation retains crash-safe isolated preflight, offline environment isolation,
reconstruction auditing, and untouched raw stems. Never silently falls back to EQ/HPSS.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from scipy.ndimage import median_filter
from scipy.signal import butter, istft, sosfiltfilt, stft

from .assets import identify_audio, sha256_file
from .chalk_dsp import NoteCandidate
from .errors import PocketError
from .stem_isolation import stem_model_inspect, stem_separate_fission, stem_separate_sam

MULTIPART_SCHEMA = "pocket.chalk-separation/v1"
SUPPORTED_MODES = ("sam", "fission", "deterministic_hpss_register", "deterministic_hpss_stereo_register")
SUPPORTED_SAM_STRATEGIES = ("peel", "hybrid", "parallel")
_PART_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")

ENSEMBLE_PRESETS: dict[str, list[dict[str, Any]]] = {
    "jazz_quartet": [
        {"id": "drums", "name": "Drum Kit", "prompt": "drums", "role": "drums", "clef": "percussion"},
        {"id": "bass", "name": "Acoustic Bass", "prompt": "bass", "role": "bass", "clef": "bass", "midi_program": 32},
        {"id": "piano", "name": "Piano", "prompt": "piano", "role": "keys", "clef": "grand", "midi_program": 0},
        {"id": "lead", "name": "Lead Horn", "prompt": "saxophone", "role": "melody", "clef": "treble", "midi_program": 66},
    ],
    "rock_band": [
        {"id": "drums", "name": "Drum Kit", "prompt": "drums", "role": "drums", "clef": "percussion"},
        {"id": "bass", "name": "Electric Bass", "prompt": "bass", "role": "bass", "clef": "bass", "midi_program": 33},
        {"id": "guitar", "name": "Guitar", "prompt": "guitar", "role": "harmony", "clef": "treble", "midi_program": 27},
        {"id": "vocals", "name": "Vocals", "prompt": "vocals", "role": "melody", "clef": "treble", "midi_program": 52},
    ],
    "piano_vocal": [
        {"id": "vocals", "name": "Vocals", "prompt": "vocals", "role": "melody", "clef": "treble", "midi_program": 52},
        {"id": "piano", "name": "Piano", "prompt": "piano", "role": "keys", "clef": "grand", "midi_program": 0},
    ],
    "drums_bass_lead": [
        {"id": "drums", "name": "Drum Kit", "prompt": "drums", "role": "drums", "clef": "percussion"},
        {"id": "bass", "name": "Bass", "prompt": "bass", "role": "bass", "clef": "bass", "midi_program": 32},
        {"id": "lead", "name": "Lead", "prompt": "melody", "role": "melody", "clef": "treble", "midi_program": 73},
    ],
    "electronic_stems": [
        {"id": "drums", "name": "Drums", "prompt": "drums", "role": "drums", "clef": "percussion"},
        {"id": "bass", "name": "Synth Bass", "prompt": "bass", "role": "bass", "clef": "bass", "midi_program": 38},
        {"id": "synths", "name": "Synths", "prompt": "synthesizer", "role": "harmony", "clef": "treble", "midi_program": 81},
        {"id": "vocals", "name": "Vocals", "prompt": "vocals", "role": "melody", "clef": "treble", "midi_program": 52},
    ],
}


def _separate_stereo_azimuth(audio: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """Complementary T-F stereo pan separation into (center, left, right, wide_share).

    Masks sum identically to 1 at every T-F bin so center + left + right reconstructs input.
    """
    if audio.ndim != 2 or audio.shape[1] < 2:
        zeros = np.zeros_like(audio, dtype=np.float64)
        return audio.astype(np.float64, copy=True), zeros, zeros, 0.0
    nperseg = min(2048, max(256, len(audio) // 4))
    noverlap = (nperseg * 3) // 4
    freqs, _, zl = stft(audio[:, 0], fs=sr, nperseg=nperseg, noverlap=noverlap)
    _, _, zr = stft(audio[:, 1], fs=sr, nperseg=nperseg, noverlap=noverlap)
    pl = np.abs(zl) ** 2
    pr = np.abs(zr) ** 2
    tot = pl + pr + 1e-18
    pan = (pr - pl) / tot  # -1 = hard L, 0 = center, +1 = hard R

    # Measure wide energy share in 170..6000 Hz
    u_mask = (freqs >= 170.0) & (freqs <= min(6000.0, 0.45 * sr))
    wide_share = 0.0
    if np.any(u_mask):
        w_u = tot[u_mask]
        p_u = pan[u_mask]
        thr = float(np.percentile(w_u, 85))
        sel = w_u >= thr
        if np.any(sel):
            wide_share = float(np.sum(w_u[sel][np.abs(p_u[sel]) > 0.22]) / (float(np.sum(w_u[sel])) + 1e-18))

    # Smooth complementary pan masks (sum = 1.0 everywhere)
    w_c = np.exp(-((pan / 0.22) ** 2))
    w_l = np.clip((-pan - 0.08) / 0.30, 0.0, 1.0) ** 2
    w_r = np.clip((pan - 0.08) / 0.30, 0.0, 1.0) ** 2
    w_sum = w_c + w_l + w_r + 1e-12
    mc = w_c / w_sum
    ml = w_l / w_sum
    mr = w_r / w_sum

    out_c = np.zeros_like(audio, dtype=np.float64)
    out_l = np.zeros_like(audio, dtype=np.float64)
    out_r = np.zeros_like(audio, dtype=np.float64)
    for ch, z_ch in ((0, zl), (1, zr)):
        _, yc = istft(z_ch * mc, fs=sr, nperseg=nperseg, noverlap=noverlap)
        _, yl = istft(z_ch * ml, fs=sr, nperseg=nperseg, noverlap=noverlap)
        _, yr = istft(z_ch * mr, fs=sr, nperseg=nperseg, noverlap=noverlap)
        out_c[:, ch] = yc[: len(audio)]
        out_l[:, ch] = yl[: len(audio)]
        out_r[:, ch] = yr[: len(audio)]
    return out_c, out_l, out_r, wide_share


def deterministic_hpss(audio: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray]:
    """Median-filtering Harmonic-Percussive Source Separation (stereo-preserving)."""
    nperseg = min(2048, max(256, len(audio) // 4))
    noverlap = (nperseg * 3) // 4
    harm = np.zeros_like(audio, dtype=np.float64)
    perc = np.zeros_like(audio, dtype=np.float64)
    for ch in range(audio.shape[1]):
        _, _, z_mat = stft(audio[:, ch], fs=sr, nperseg=nperseg, noverlap=noverlap)
        mag = np.abs(z_mat)
        h_filt = median_filter(mag, size=(1, min(17, mag.shape[1])))
        p_filt = median_filter(mag, size=(min(17, mag.shape[0]), 1))
        eps = 1e-12
        m_h = (h_filt**2) / (h_filt**2 + p_filt**2 + eps)
        m_p = (p_filt**2) / (h_filt**2 + p_filt**2 + eps)
        _, yh = istft(z_mat * m_h, fs=sr, nperseg=nperseg, noverlap=noverlap)
        _, yp = istft(z_mat * m_p, fs=sr, nperseg=nperseg, noverlap=noverlap)
        harm[:, ch] = yh[: len(audio)]
        perc[:, ch] = yp[: len(audio)]
    return harm, perc


def gate_silent_hallucinations(
    stem_audio: np.ndarray,
    mix_audio: np.ndarray,
    sr: int,
    *,
    win_sec: float = 0.25,
    mix_silence_dbfs: float = -50.0,
    excess_db: float = 3.5,
) -> tuple[np.ndarray, list[dict[str, Any]]]:
    """Suppress generative artifacts during mix silence or windows exceeding mix energy."""
    out = stem_audio.copy()
    win = max(1, round(win_sec * sr))
    mix_floor_lin = 10.0 ** (mix_silence_dbfs / 20.0)
    excess_lin = 10.0 ** (excess_db / 20.0)
    flags: list[dict[str, Any]] = []
    n = min(len(stem_audio), len(mix_audio))
    for lo in range(0, n, win):
        hi = min(n, lo + win)
        s_rms = float(np.sqrt(np.mean(stem_audio[lo:hi] ** 2)))
        m_rms = float(np.sqrt(np.mean(mix_audio[lo:hi] ** 2)))
        if m_rms < mix_floor_lin and s_rms > mix_floor_lin * 2.0:
            out[lo:hi] = 0.0
            flags.append({"start_frame": lo, "end_frame": hi, "reason": "hallucination_in_mix_silence"})
        elif s_rms > m_rms * excess_lin and s_rms > 0.01:
            scale = (m_rms * 1.1) / (s_rms + 1e-12)
            out[lo:hi] *= scale
            flags.append({"start_frame": lo, "end_frame": hi, "reason": "stem_exceeds_mix_energy"})
    return out, flags


def _tone_energy_at_midi(audio: np.ndarray, sr: int, start_f: int, end_f: int, midi_note: int) -> float:
    lo = max(0, start_f)
    hi = min(len(audio), max(lo + 256, end_f))
    seg = np.mean(audio[lo:hi], axis=1) if audio.ndim == 2 else audio[lo:hi]
    if len(seg) < 64:
        return 0.0
    n = len(seg)
    t = np.arange(n, dtype=np.float64) / sr
    f0 = 440.0 * (2.0 ** ((midi_note - 69.0) / 12.0))
    x = seg * np.hanning(n)
    total = 0.0
    for h, w in ((1, 1.0), (2, 0.5)):
        fh = f0 * h
        if fh < 0.45 * sr:
            c = float(np.sum(x * np.cos(2.0 * np.pi * fh * t)))
            s = float(np.sum(x * np.sin(2.0 * np.pi * fh * t)))
            total += w * (c * c + s * s) / (n * n)
    return total


def arbitrate_cross_stem_bleed(
    notes_by_stem: dict[str, list[NoteCandidate]],
    audio_by_stem: dict[str, np.ndarray],
    sr: int,
    *,
    frame_offset: int = 0,
    onset_tol_ms: float = 45.0,
    dominance_db: float = 6.0,
    sr_by_stem: dict[str, int] | None = None,
) -> tuple[dict[str, list[NoteCandidate]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Suppress clear cross-stem bleed (>= dominance_db) into an audit ledger; keep close ties as conflicts."""
    tol_frames = round(onset_tol_ms * sr / 1000.0)
    pitched_stems = [sid for sid, nlist in notes_by_stem.items() if not any(n.is_drum for n in nlist)]

    suppressed: set[tuple[str, int]] = set()
    bleed_ledger: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []

    for i_idx in range(len(pitched_stems)):
        for j_idx in range(i_idx + 1, len(pitched_stems)):
            s_a, s_b = pitched_stems[i_idx], pitched_stems[j_idx]
            if s_a not in audio_by_stem or s_b not in audio_by_stem:
                continue
            sr_a = int((sr_by_stem or {}).get(s_a, sr))
            sr_b = int((sr_by_stem or {}).get(s_b, sr))
            for idx_a, na in enumerate(notes_by_stem[s_a]):
                if (s_a, idx_a) in suppressed:
                    continue
                for idx_b, nb in enumerate(notes_by_stem[s_b]):
                    if (s_b, idx_b) in suppressed:
                        continue
                    if na.midi_note != nb.midi_note or abs(na.start_frame - nb.start_frame) > tol_frames:
                        continue
                    lo_m = max(0, min(na.start_frame, nb.start_frame) - frame_offset)
                    hi_m = max(lo_m + 64, max(na.end_frame, nb.end_frame) - frame_offset)
                    lo_a, hi_a = round(lo_m * sr_a / sr), max(round(lo_m * sr_a / sr) + 64, round(hi_m * sr_a / sr))
                    lo_b, hi_b = round(lo_m * sr_b / sr), max(round(lo_m * sr_b / sr) + 64, round(hi_m * sr_b / sr))
                    e_a = _tone_energy_at_midi(audio_by_stem[s_a], sr_a, lo_a, hi_a, na.midi_note)
                    e_b = _tone_energy_at_midi(audio_by_stem[s_b], sr_b, lo_b, hi_b, nb.midi_note)
                    ratio_db = 10.0 * math.log10((e_a + 1e-18) / (e_b + 1e-18))
                    if ratio_db >= dominance_db:
                        suppressed.add((s_b, idx_b))
                        bleed_ledger.append({
                            "winner_stem": s_a,
                            "suppressed_stem": s_b,
                            "midi_note": na.midi_note,
                            "start_frame": nb.start_frame,
                            "end_frame": nb.end_frame,
                            "energy_margin_db": round(ratio_db, 2),
                        })
                    elif ratio_db <= -dominance_db:
                        suppressed.add((s_a, idx_a))
                        bleed_ledger.append({
                            "winner_stem": s_b,
                            "suppressed_stem": s_a,
                            "midi_note": na.midi_note,
                            "start_frame": na.start_frame,
                            "end_frame": na.end_frame,
                            "energy_margin_db": round(-ratio_db, 2),
                        })
                    else:
                        conflicts.append({
                            "stems": [s_a, s_b],
                            "midi_note": na.midi_note,
                            "start_frame": min(na.start_frame, nb.start_frame),
                            "end_frame": max(na.end_frame, nb.end_frame),
                            "energy_margin_db": round(ratio_db, 2),
                            "kind": "ambiguous_unison_or_bleed",
                        })

    cleaned = {
        sid: [n for idx, n in enumerate(nlist) if (sid, idx) not in suppressed]
        for sid, nlist in notes_by_stem.items()
    }
    return cleaned, bleed_ledger, conflicts


def _resolve_parts_plan(preset: str | None, parts: list[dict] | None) -> list[dict[str, Any]]:
    if parts is not None:
        if not isinstance(parts, list) or not 1 <= len(parts) <= 16:
            raise PocketError("parts must be a list of 1 to 16 part descriptors")
        seen = set()
        resolved = []
        for idx, p in enumerate(parts):
            if not isinstance(p, dict):
                raise PocketError(f"parts[{idx}] must be an object")
            pid = p.get("id")
            if not isinstance(pid, str) or not _PART_ID_RE.fullmatch(pid) or pid in seen:
                raise PocketError(f"Invalid or duplicate part id {pid!r}")
            seen.add(pid)
            prompt = p.get("prompt")
            if not isinstance(prompt, str) or not prompt.strip():
                raise PocketError(f"parts[{idx}] ({pid}) requires a nonempty SAM text prompt")
            resolved.append({**p, "id": pid, "name": p.get("name") or pid, "prompt": prompt.strip()})
        return resolved
    key = preset or "jazz_quartet"
    if key not in ENSEMBLE_PRESETS:
        raise PocketError(f"Unknown preset {key!r}; expected one of {sorted(ENSEMBLE_PRESETS)}")
    return [dict(row) for row in ENSEMBLE_PRESETS[key]]


def _is_drum_part_spec(part: dict[str, Any]) -> bool:
    role = str(part.get("role") or "").lower()
    prompt = str(part.get("prompt") or "").lower()
    return role == "drums" or part.get("clef") == "percussion" or any(k in prompt for k in ("drum", "perc", "kit"))


def chalk_separate(
    *,
    source_path: str,
    output_dir: str,
    mode: str = "sam",  # "sam" | "deterministic_hpss_register"
    strategy: str = "peel",  # "peel" | "hybrid" | "parallel" (for mode="sam")
    preset: str | None = None,
    parts: list[dict] | None = None,
    start_frame: int = 0,
    end_frame: int | None = None,
    executable_path: str | None = None,
    checkpoint_path: str | None = None,
    adapter: str = "sam_audio_v1",
    custom_runner_path: str | None = None,
    expected_checkpoint_sha256: str | None = None,
    device: str = "auto",
    gate_hallucinations: bool = True,
    bass_crossover_hz: float = 170.0,
    timeout_sec: int = 300,
    model_name: str = "v1-Small",
    quality: str | None = None,
    dtype: str = "auto",
) -> dict[str, Any]:
    """Separate a multi-part recording into labeled stems using SAM Audio (peel/hybrid/parallel) or opt-in HPSS."""
    if mode not in SUPPORTED_MODES:
        raise PocketError(f"Unsupported separation mode {mode!r}; expected one of {SUPPORTED_MODES}")
    if strategy not in SUPPORTED_SAM_STRATEGIES:
        raise PocketError(f"Unsupported SAM strategy {strategy!r}; expected one of {SUPPORTED_SAM_STRATEGIES}")
    if type(gate_hallucinations) is not bool:
        raise PocketError("gate_hallucinations must be a boolean")

    src = Path(source_path).expanduser().resolve()
    dst = Path(output_dir).expanduser().resolve()
    if dst.exists() or dst.is_symlink():
        raise PocketError("chalk_separate output_dir already exists; choose a fresh directory")

    asset = identify_audio(src)
    sr = asset["sample_rate"]
    total = asset["frames"]
    stop = total if end_frame is None else end_frame
    if type(start_frame) is not int or not (0 <= start_frame < stop <= total):
        raise PocketError("Invalid [start_frame, end_frame) bounds for chalk_separate")

    mix_pcm, read_sr = sf.read(str(src), start=start_frame, stop=stop, dtype="float64", always_2d=True)
    if read_sr != sr or len(mix_pcm) == 0:
        raise PocketError("Decoded source passage mismatch")

    if mode == "deterministic_hpss_register":
        if not (60.0 <= bass_crossover_hz <= 400.0):
            raise PocketError("bass_crossover_hz must be in [60, 400] Hz")
        harm, perc = deterministic_hpss(mix_pcm, sr)
        sos_lo = butter(4, bass_crossover_hz, btype="lowpass", fs=sr, output="sos")
        sos_hi = butter(4, bass_crossover_hz, btype="highpass", fs=sr, output="sos")
        bass = sosfiltfilt(sos_lo, harm, axis=0)
        upper = sosfiltfilt(sos_hi, harm, axis=0)

        dst.mkdir(parents=True, exist_ok=False)
        stems_dir = dst / "stems"
        stems_dir.mkdir()
        stem_entries = []
        manifest_stems = []
        for sid, name, role, clef, prog, arr in (
            ("drums", "Drums (HPSS)", "drums", "percussion", 0, perc),
            ("bass", "Bass (<crossover)", "bass", "bass", 32, bass),
            ("upper", "Upper Harmony/Lead", "harmony", "treble", 0, upper),
        ):
            wav_p = stems_dir / f"{sid}.wav"
            sf.write(str(wav_p), arr.astype(np.float32), sr, subtype="PCM_24")
            sha = sha256_file(wav_p)
            rms = float(np.sqrt(np.mean(arr * arr)))
            stem_entries.append({
                "id": sid,
                "name": name,
                "role": role,
                "clef": clef,
                "midi_program": prog,
                "raw_path": str(wav_p),
                "path": str(wav_p),
                "sha256": sha,
                "frames": len(arr),
                "sample_rate": sr,
                "origin_frame": start_frame,
                "rms_dbfs": round(20.0 * math.log10(max(rms, 1e-12)), 3),
                "hallucination_flags": [],
            })
            manifest_stems.append({
                "id": sid,
                "label": name,
                "role": role,
                "kind": "separation_estimate",
                "separation_method": "pocket.chalk.hpss_register/v1",
                "origin": f"Deterministic HPSS + {bass_crossover_hz}Hz crossover separation",
                "instrument": name,
                "origin_frame": start_frame,
                "path": f"stems/{sid}.wav",
                "sha256": sha,
            })

        manifest = {
            "schema": "pocket.aural-stems/v1",
            "source_sha256": asset["sha256"],
            "sample_rate": sr,
            "alignment_producer": "pocket.chalk.separate/v1",
            "stems": manifest_stems,
        }
        manifest_p = dst / "stems_manifest.json"
        manifest_p.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        out = {
            "schema": MULTIPART_SCHEMA,
            "available": True,
            "status": "ok",
            "mode": mode,
            "strategy": "deterministic_hpss_register",
            "source": {
                "path": str(src),
                "sha256": asset["sha256"],
                "sample_rate": sr,
                "start_frame": start_frame,
                "end_frame": stop,
                "frames": stop - start_frame,
            },
            "output_dir": str(dst),
            "stems_manifest_path": str(manifest_p),
            "stems": stem_entries,
            "unassigned_residual": None,
            "fallback_applied": False,
        }
        (dst / "receipt.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
        return out

    if mode == "deterministic_hpss_stereo_register":
        if not (60.0 <= bass_crossover_hz <= 400.0):
            raise PocketError("bass_crossover_hz must be in [60, 400] Hz")
        harm, perc = deterministic_hpss(mix_pcm, sr)
        sos_lo = butter(4, bass_crossover_hz, btype="lowpass", fs=sr, output="sos")
        sos_hi = butter(4, bass_crossover_hz, btype="highpass", fs=sr, output="sos")
        bass = sosfiltfilt(sos_lo, harm, axis=0)
        upper = sosfiltfilt(sos_hi, harm, axis=0)

        mix_rms = float(np.sqrt(np.mean(mix_pcm * mix_pcm))) + 1e-12
        mix_db = 20.0 * math.log10(mix_rms)
        perc_rms = float(np.sqrt(np.mean(perc * perc))) + 1e-12
        bass_rms = float(np.sqrt(np.mean(bass * bass))) + 1e-12
        perc_energy_ratio = float(np.sum(perc * perc)) / max(float(np.sum(harm * harm + perc * perc)), 1e-18)

        center, left, right, wide_share = _separate_stereo_azimuth(upper, sr)

        # Build stems in canonical musical score order: Lead/Upper -> Left/Right or Mid -> Bass -> Drums
        raw_parts: list[tuple[str, str, str, str, int, np.ndarray]] = []
        if wide_share >= 0.18:
            raw_parts.append(("lead_center", "Lead / Center", "melody", "treble", 66, center))
            if 20.0 * math.log10(float(np.sqrt(np.mean(left * left))) + 1e-12) >= mix_db - 24.0:
                raw_parts.append(("harmony_left", "Harmony (Left)", "harmony", "treble", 0, left))
            if 20.0 * math.log10(float(np.sqrt(np.mean(right * right))) + 1e-12) >= mix_db - 24.0:
                raw_parts.append(("harmony_right", "Harmony (Right)", "harmony", "treble", 27, right))
        else:
            lead_xover = min(0.42 * sr, 520.0)
            sos_mid = butter(4, lead_xover, btype="lowpass", fs=sr, output="sos")
            sos_lead = butter(4, lead_xover, btype="highpass", fs=sr, output="sos")
            mid_harm = sosfiltfilt(sos_mid, upper, axis=0)
            hi_lead = sosfiltfilt(sos_lead, upper, axis=0)
            if 20.0 * math.log10(float(np.sqrt(np.mean(hi_lead * hi_lead))) + 1e-12) >= mix_db - 24.0:
                raw_parts.append(("lead_high", "Lead (Upper Register)", "melody", "treble", 66, hi_lead))
            raw_parts.append(("harmony_mid", "Harmony (Mid Register)", "harmony", "treble", 0, mid_harm))

        if 20.0 * math.log10(bass_rms) >= mix_db - 22.0 and 20.0 * math.log10(bass_rms) >= -46.0:
            raw_parts.append(("bass", "Bass", "bass", "bass", 32, bass))
        if perc_energy_ratio >= 0.11 and 20.0 * math.log10(perc_rms) >= mix_db - 20.0:
            raw_parts.append(("drums", "Percussion / Drums", "drums", "percussion", 0, perc))

        dst.mkdir(parents=True, exist_ok=False)
        stems_dir = dst / "stems"
        stems_dir.mkdir()
        stem_entries = []
        manifest_stems = []
        for sid, name, role, clef, prog, arr in raw_parts:
            wav_p = stems_dir / f"{sid}.wav"
            sf.write(str(wav_p), arr.astype(np.float32), sr, subtype="PCM_24")
            sha = sha256_file(wav_p)
            rms = float(np.sqrt(np.mean(arr * arr)))
            stem_entries.append({
                "id": sid,
                "name": name,
                "role": role,
                "clef": clef,
                "midi_program": prog,
                "raw_path": str(wav_p),
                "path": str(wav_p),
                "sha256": sha,
                "frames": len(arr),
                "sample_rate": sr,
                "origin_frame": start_frame,
                "rms_dbfs": round(20.0 * math.log10(max(rms, 1e-12)), 3),
                "hallucination_flags": [],
            })
            manifest_stems.append({
                "id": sid,
                "label": name,
                "role": role,
                "kind": "separation_estimate",
                "separation_method": "pocket.chalk.hpss_stereo_register/v1",
                "origin": f"Deterministic HPSS + stereo azimuth (wide={wide_share:.0%}) + {bass_crossover_hz}Hz bass split",
                "instrument": name,
                "origin_frame": start_frame,
                "path": f"stems/{sid}.wav",
                "sha256": sha,
            })

        manifest = {
            "schema": "pocket.aural-stems/v1",
            "source_sha256": asset["sha256"],
            "sample_rate": sr,
            "alignment_producer": "pocket.chalk.separate/v1",
            "stems": manifest_stems,
        }
        manifest_p = dst / "stems_manifest.json"
        manifest_p.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        out = {
            "schema": MULTIPART_SCHEMA,
            "available": True,
            "status": "ok",
            "mode": mode,
            "strategy": "deterministic_hpss_stereo_register",
            "wide_stereo_share": round(wide_share, 4),
            "source": {
                "path": str(src),
                "sha256": asset["sha256"],
                "sample_rate": sr,
                "start_frame": start_frame,
                "end_frame": stop,
                "frames": stop - start_frame,
            },
            "output_dir": str(dst),
            "stems_manifest_path": str(manifest_p),
            "stems": stem_entries,
            "unassigned_residual": None,
            "fallback_applied": False,
        }
        (dst / "receipt.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
        return out

    if mode == "fission":
        if not executable_path or not checkpoint_path:
            raise PocketError("mode='fission' requires explicit executable_path and checkpoint_path")
        fission_adapter = "custom_subprocess_v1" if custom_runner_path is not None else "stem_fission_v1"
        inspect = stem_model_inspect(
            executable_path=executable_path,
            checkpoint_path=checkpoint_path,
            adapter=fission_adapter,
            custom_runner_path=custom_runner_path,
            expected_checkpoint_sha256=expected_checkpoint_sha256,
            device=device,
        )
        if not inspect.get("available"):
            return {
                "schema": MULTIPART_SCHEMA,
                "kind": "capability_refusal",
                "available": False,
                "status": inspect.get("status", "unavailable"),
                "mode": "fission",
                "strategy": "single_pass",
                "adapter": fission_adapter,
                "error": inspect.get("error") or "Stem Fission runtime unavailable",
                "preflight": inspect.get("preflight"),
                "source": {
                    "path": str(src),
                    "sha256": asset["sha256"],
                    "sample_rate": sr,
                    "start_frame": start_frame,
                    "end_frame": stop,
                    "frames": stop - start_frame,
                },
                "stems": [],
                "fallback_applied": False,
                "interpretation_note": (
                    "Stem Fission multi-part separation unavailable; no deterministic HPSS/EQ fallback was implicitly applied."
                ),
            }
        dst.mkdir(parents=True, exist_ok=False)
        raw_dir = dst / "fission_stems"
        gated_dir = dst / "gated_stems"
        gated_dir.mkdir()
        frec = stem_separate_fission(
            source_path=str(src),
            output_dir=str(raw_dir),
            executable_path=executable_path,
            checkpoint_path=checkpoint_path,
            model_name=model_name,
            quality=quality,
            dtype=dtype,
            start_frame=start_frame,
            end_frame=stop,
            expected_checkpoint_sha256=expected_checkpoint_sha256,
            device=device,
            timeout_sec=timeout_sec,
            custom_runner_path=custom_runner_path,
        )
        if not frec.get("available"):
            raise PocketError(f"Stem Fission separation failed: {frec.get('error', 'unavailable')}")

        role_meta = {
            "drums": ("Drum Kit", "drums", "percussion", 0),
            "bass": ("Bass", "bass", "bass", 32),
            "other": ("Harmony / Other", "harmony", "treble", 0),
            "vocals": ("Vocals", "melody", "treble", 52),
            "reverb": ("Reverb", "harmony", "treble", 89),
        }
        stem_entries = []
        manifest_stems = []
        for sid, sinfo in frec["outputs"].items():
            label_s, role_s, clef_s, prog_s = role_meta.get(sid, (sid.title(), "pitched", "treble", 0))
            raw_path = Path(sinfo["path"])
            t_pcm, t_sr = sf.read(str(raw_path), dtype="float64", always_2d=True)
            h_flags: list[dict[str, Any]] = []
            active_path = raw_path
            active_sha = sinfo["sha256"]
            if gate_hallucinations and t_sr == sr:
                gated_pcm, h_flags = gate_silent_hallucinations(t_pcm, mix_pcm, sr)
                if h_flags:
                    g_path = gated_dir / f"{sid}.wav"
                    sf.write(str(g_path), gated_pcm.astype(np.float32), t_sr, subtype="PCM_24")
                    active_path = g_path
                    active_sha = sha256_file(g_path)
                    t_pcm = gated_pcm
            rms = float(np.sqrt(np.mean(t_pcm * t_pcm))) if t_pcm.size else 0.0
            stem_entries.append({
                "id": sid,
                "name": label_s,
                "role": role_s,
                "clef": clef_s,
                "midi_program": prog_s,
                "raw_path": str(raw_path),
                "raw_sha256": sinfo["sha256"],
                "path": str(active_path),
                "sha256": active_sha,
                "frames": len(t_pcm),
                "sample_rate": t_sr,
                "origin_frame": start_frame,
                "rms_dbfs": round(20.0 * math.log10(max(rms, 1e-12)), 3),
                "hallucination_flags": h_flags,
            })
            manifest_stems.append({
                "id": sid,
                "label": label_s,
                "role": role_s,
                "kind": "separation_estimate",
                "separation_method": f"stem_fission/{frec.get('model_name', model_name)}",
                "origin": f"Stem Fission model={frec.get('model_name', model_name)} stem={sid}",
                "instrument": label_s,
                "origin_frame": start_frame,
                "path": str(active_path.relative_to(dst).as_posix()),
                "sha256": active_sha,
            })

        manifest = {
            "schema": "pocket.aural-stems/v1",
            "source_sha256": asset["sha256"],
            "sample_rate": sr,
            "alignment_producer": f"pocket.chalk.separate/fission:{frec.get('model_name', model_name)}",
            "stems": manifest_stems,
        }
        manifest_p = dst / "stems_manifest.json"
        manifest_p.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        out = {
            "schema": MULTIPART_SCHEMA,
            "available": True,
            "status": "ok",
            "mode": "fission",
            "strategy": "single_pass",
            "adapter": fission_adapter,
            "model_name": frec.get("model_name", model_name),
            "device_used": frec.get("device_used"),
            "source": {
                "path": str(src),
                "sha256": asset["sha256"],
                "sample_rate": sr,
                "start_frame": start_frame,
                "end_frame": stop,
                "frames": stop - start_frame,
            },
            "output_dir": str(dst),
            "stems_manifest_path": str(manifest_p),
            "stems": stem_entries,
            "leakage_audit": frec.get("leakage_audit"),
            "unassigned_residual": None,
            "fallback_applied": False,
        }
        (dst / "receipt.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
        return out

    # mode == "sam": preflight FIRST before creating output_dir so refusals leave zero stale directories!
    if not executable_path or not checkpoint_path:
        raise PocketError("mode='sam' requires explicit executable_path and checkpoint_path")
    part_plan = _resolve_parts_plan(preset, parts)
    inspect = stem_model_inspect(
        executable_path=executable_path,
        checkpoint_path=checkpoint_path,
        adapter=adapter,
        custom_runner_path=custom_runner_path,
        expected_checkpoint_sha256=expected_checkpoint_sha256,
        device=device,
    )
    if not inspect.get("available"):
        return {
            "schema": MULTIPART_SCHEMA,
            "kind": "capability_refusal",
            "available": False,
            "status": inspect.get("status", "unavailable"),
            "mode": "sam",
            "strategy": strategy,
            "adapter": adapter,
            "error": inspect.get("error") or "SAM Audio runtime unavailable",
            "preflight": inspect.get("preflight"),
            "source": {
                "path": str(src),
                "sha256": asset["sha256"],
                "sample_rate": sr,
                "start_frame": start_frame,
                "end_frame": stop,
                "frames": stop - start_frame,
            },
            "stems": [],
            "fallback_applied": False,
            "interpretation_note": (
                "SAM Audio multi-part separation unavailable; no deterministic HPSS/EQ fallback was implicitly applied."
            ),
        }

    dst.mkdir(parents=True, exist_ok=False)
    # Write bounded passage input WAV so sequential peeling / hybrid steps share exact bounds
    passage_wav = dst / "source_passage.wav"
    sf.write(str(passage_wav), mix_pcm.astype(np.float32), sr, subtype="PCM_24")

    raw_steps_dir = dst / "raw_steps"
    raw_steps_dir.mkdir()
    gated_dir = dst / "gated_stems"
    gated_dir.mkdir()

    def _run_one_step(step_tag: str, input_wav: Path, part: dict[str, Any]) -> dict[str, Any]:
        step_out = raw_steps_dir / step_tag
        rec = stem_separate_sam(
            source_path=str(input_wav),
            output_dir=str(step_out),
            prompt=part["prompt"],
            executable_path=executable_path,
            checkpoint_path=checkpoint_path,
            adapter=adapter,
            custom_runner_path=custom_runner_path,
            expected_checkpoint_sha256=expected_checkpoint_sha256,
            device=device,
            anchors=part.get("anchors"),
            timeout_sec=timeout_sec,
        )
        if not rec.get("available"):
            raise PocketError(f"SAM Audio step {step_tag} failed: {rec.get('error', 'unavailable')}")
        return rec

    ordered_results: list[tuple[dict[str, Any], dict[str, Any]]] = []
    final_residual_path: str | None = None

    if strategy == "parallel":
        for idx, part in enumerate(part_plan):
            rec = _run_one_step(f"{idx:02d}_{part['id']}", passage_wav, part)
            ordered_results.append((part, rec))
    elif strategy == "peel":
        cur_input = passage_wav
        for idx, part in enumerate(part_plan):
            rec = _run_one_step(f"{idx:02d}_{part['id']}", cur_input, part)
            ordered_results.append((part, rec))
            cur_input = Path(rec["outputs"]["residual"]["path"])
            final_residual_path = str(cur_input)
    elif strategy == "hybrid":
        drum_parts = [p for p in part_plan if _is_drum_part_spec(p)]
        pitched_parts = [p for p in part_plan if not _is_drum_part_spec(p)]
        tonal_input = passage_wav
        step_i = 0
        for part in drum_parts:
            rec = _run_one_step(f"{step_i:02d}_{part['id']}", tonal_input, part)
            ordered_results.append((part, rec))
            tonal_input = Path(rec["outputs"]["residual"]["path"])
            final_residual_path = str(tonal_input)
            step_i += 1
        for part in pitched_parts:
            rec = _run_one_step(f"{step_i:02d}_{part['id']}", tonal_input, part)
            ordered_results.append((part, rec))
            step_i += 1

    # Preserve original caller part order in outputs & manifest
    rec_by_id = {part["id"]: (part, rec) for part, rec in ordered_results}
    stem_entries = []
    manifest_stems = []
    for part in part_plan:
        pid = part["id"]
        _, rec = rec_by_id[pid]
        raw_path = Path(rec["outputs"]["target"]["path"])
        t_pcm, t_sr = sf.read(str(raw_path), dtype="float64", always_2d=True)
        h_flags: list[dict[str, Any]] = []
        active_path = raw_path
        active_sha = rec["outputs"]["target"]["sha256"]
        if gate_hallucinations and t_sr == sr:
            gated_pcm, h_flags = gate_silent_hallucinations(t_pcm, mix_pcm, sr)
            if h_flags:
                g_path = gated_dir / f"{pid}.wav"
                sf.write(str(g_path), gated_pcm.astype(np.float32), t_sr, subtype="PCM_24")
                active_path = g_path
                active_sha = sha256_file(g_path)
                t_pcm = gated_pcm
        rms = float(np.sqrt(np.mean(t_pcm * t_pcm))) if t_pcm.size else 0.0
        stem_entries.append({
            "id": pid,
            "name": part["name"],
            "prompt": part["prompt"],
            **({k: part[k] for k in ("role", "clef", "midi_program", "transpose_chromatic", "transpose_diatonic") if k in part}),
            "raw_path": str(raw_path),
            "raw_sha256": rec["outputs"]["target"]["sha256"],
            "path": str(active_path),
            "sha256": active_sha,
            "frames": len(t_pcm),
            "sample_rate": t_sr,
            "origin_frame": start_frame,
            "rms_dbfs": round(20.0 * math.log10(max(rms, 1e-12)), 3),
            "reconstruction_audit": rec.get("reconstruction_audit"),
            "hallucination_flags": h_flags,
        })
        rel_p = str(active_path.relative_to(dst).as_posix())
        manifest_stems.append({
            "id": pid,
            "label": part["name"],
            "role": str(part.get("role") or "pitched"),
            "kind": "separation_estimate",
            "separation_method": f"sam_audio/{strategy}",
            "origin": f"SAM Audio prompt={part['prompt']!r} strategy={strategy}",
            "instrument": part["name"],
            "origin_frame": start_frame,
            "path": rel_p,
            "sha256": active_sha,
        })

    unassigned_info = None
    if final_residual_path is not None and Path(final_residual_path).is_file():
        res_pcm, _ = sf.read(final_residual_path, dtype="float64", always_2d=True)
        mix_e = float(np.sum(mix_pcm * mix_pcm)) + 1e-18
        res_e = float(np.sum(res_pcm[: len(mix_pcm)] ** 2))
        unassigned_info = {
            "path": final_residual_path,
            "sha256": sha256_file(final_residual_path),
            "energy_share_of_mix": round(res_e / mix_e, 6),
        }

    manifest = {
        "schema": "pocket.aural-stems/v1",
        "source_sha256": asset["sha256"],
        "sample_rate": sr,
        "alignment_producer": f"pocket.chalk.separate/{strategy}",
        "stems": manifest_stems,
    }
    manifest_p = dst / "stems_manifest.json"
    manifest_p.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    out = {
        "schema": MULTIPART_SCHEMA,
        "available": True,
        "status": "ok",
        "mode": "sam",
        "strategy": strategy,
        "adapter": adapter,
        "device_used": inspect.get("device_used"),
        "source": {
            "path": str(src),
            "sha256": asset["sha256"],
            "sample_rate": sr,
            "start_frame": start_frame,
            "end_frame": stop,
            "frames": stop - start_frame,
        },
        "output_dir": str(dst),
        "stems_manifest_path": str(manifest_p),
        "stems": stem_entries,
        "unassigned_residual": unassigned_info,
        "fallback_applied": False,
    }
    (dst / "receipt.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    return out
