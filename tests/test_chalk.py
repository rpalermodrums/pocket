# SPDX-License-Identifier: AGPL-3.0-only
"""Comprehensive runtime-synthesized verification suite for Chalk transcription, SAM separation,
beat-adaptive quantization, engraving, percussion/extended clefs, and AURAL/CLI/MCP parity.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import mido
import numpy as np
import soundfile as sf
from scipy.signal import butter, fftconvolve, sosfilt

import pocket_music
from pocket_music.aural_bridge import aural_to_material
from pocket_music.aural_build import aural_build
from pocket_music.aural_score import attach_score_dict, drum_display_pitch, validate_score_document
from pocket_music.aural_score_export import aural_score_export
from pocket_music.aural_tools import aural_validate
from pocket_music.capabilities import capabilities_list
from pocket_music.chalk import (
    chalk_export,
    chalk_inspect,
    chalk_promote,
    chalk_separate,
    chalk_transcribe,
)
from pocket_music.chalk_dsp import (
    classify_stem_role,
    compute_vqt,
    estimate_global_tuning_cents,
    transcribe_audio_notes,
)
from pocket_music.mcp_server import build_server

SR = 48000


# ---------------------------------------------------------------------------
# Runtime Synthesis Helpers (Zero External Fixtures)
# ---------------------------------------------------------------------------

def _midi_hz(midi: int, cents: float = 0.0) -> float:
    return 440.0 * (2.0 ** ((midi - 69.0 + cents / 100.0) / 12.0))


def _qn_sec(target_qn: Fraction, tempo_map: list[tuple[Fraction, Fraction]]) -> float:
    sec = Fraction(0)
    for idx, (s_qn, bpm) in enumerate(tempo_map):
        if target_qn <= s_qn:
            break
        nxt = tempo_map[idx + 1][0] if idx + 1 < len(tempo_map) else target_qn
        seg_end = min(target_qn, nxt)
        if seg_end > s_qn:
            sec += (seg_end - s_qn) * Fraction(60) / bpm
    return float(sec)


def _synth_horn(freq: float, dur_sec: float, sr: int, vel: int = 90) -> np.ndarray:
    n = max(1, round((dur_sec + 0.05) * sr))
    t = np.arange(n, dtype=np.float64) / sr
    vib = (2.0 ** (14.0 / 1200.0) - 1.0) * np.clip((t - 0.08) / 0.14, 0.0, 1.0)
    phase = 2.0 * np.pi * np.cumsum(freq * (1.0 + vib * np.sin(2.0 * np.pi * 5.2 * t))) / sr
    sig = np.zeros(n, dtype=np.float64)
    for h, a in enumerate((1.0, 0.70, 0.46, 0.28, 0.18, 0.10), 1):
        if freq * h < 0.45 * sr:
            sig += a * np.sin(h * phase)
    atk = max(1, int(0.010 * sr))
    env = np.ones(n, dtype=np.float64)
    env[:atk] = np.linspace(0.0, 1.0, atk)
    gn = min(n, max(1, round(dur_sec * sr)))
    if gn < n:
        env[gn:] = np.exp(-np.arange(n - gn) / (0.018 * sr))
    return sig * env * (vel / 127.0) * 0.24


def _synth_bass(freq: float, dur_sec: float, sr: int, vel: int = 94) -> np.ndarray:
    n = max(1, round((dur_sec + 0.06) * sr))
    t = np.arange(n, dtype=np.float64) / sr
    sig = np.zeros(n, dtype=np.float64)
    for h, a, tau in ((1, 1.0, 0.90), (2, 0.82, 0.45), (3, 0.46, 0.22), (4, 0.22, 0.12)):
        if freq * h < 0.45 * sr:
            sig += a * np.exp(-t / tau) * np.sin(2.0 * np.pi * freq * h * t)
    atk = max(1, int(0.006 * sr))
    env = np.ones(n, dtype=np.float64)
    env[:atk] = np.linspace(0.0, 1.0, atk)
    gn = min(n, max(1, round(dur_sec * sr)))
    if gn < n:
        env[gn:] = np.exp(-np.arange(n - gn) / (0.020 * sr))
    return sig * env * (vel / 127.0) * 0.30


def _synth_keys(freq: float, dur_sec: float, sr: int, vel: int = 82, *, rhodes: bool = True) -> np.ndarray:
    n = max(1, round((dur_sec + 0.08) * sr))
    t = np.arange(n, dtype=np.float64) / sr
    sig = np.zeros(n, dtype=np.float64)
    harms = (
        ((1, 1.0, 1.4), (2, 0.42, 0.65), (3, 0.24, 0.30), (4, 0.12, 0.14))
        if rhodes
        else ((1, 1.0, 1.1), (2, 0.68, 0.72), (3, 0.44, 0.48), (4, 0.28, 0.32), (5, 0.18, 0.22))
    )
    for h, a, tau in harms:
        fh = freq * h * (1.0 if rhodes else 1.0 + 0.00015 * h * h)
        if fh < 0.45 * sr:
            sig += a * np.exp(-t / tau) * np.sin(2.0 * np.pi * fh * t)
    atk = max(1, int(0.004 * sr))
    env = np.ones(n, dtype=np.float64)
    env[:atk] = np.linspace(0.0, 1.0, atk)
    gn = min(n, max(1, round(dur_sec * sr)))
    if gn < n:
        env[gn:] = np.exp(-np.arange(n - gn) / (0.024 * sr))
    return sig * env * (vel / 127.0) * 0.20


def _synth_drum(midi: int, sr: int, vel: int, rng: np.random.Generator) -> np.ndarray:
    gain = (vel / 127.0) * 0.45
    if midi == 36:
        n = int(0.26 * sr)
        t = np.arange(n, dtype=np.float64) / sr
        phase = 2.0 * np.pi * np.cumsum(48.0 + 115.0 * np.exp(-t / 0.024)) / sr
        return (np.sin(phase) * np.exp(-t / 0.095) + 0.18 * np.sin(2.0 * np.pi * 1200.0 * t) * np.exp(-t / 0.003)) * gain * 1.15
    if midi == 38:
        n = int(0.22 * sr)
        t = np.arange(n, dtype=np.float64) / sr
        shell = (0.7 * np.sin(2.0 * np.pi * 195.0 * t) + 0.3 * np.sin(2.0 * np.pi * 330.0 * t)) * np.exp(-t / 0.038)
        wires = sosfilt(butter(3, [1100.0, 6500.0], btype="bandpass", fs=sr, output="sos"), rng.standard_normal(n)) * np.exp(-t / 0.068) * 1.6
        return (shell + wires) * gain * 0.75
    if midi == 42:
        n = int(0.08 * sr)
        t = np.arange(n, dtype=np.float64) / sr
        return sosfilt(butter(4, 6500.0, btype="highpass", fs=sr, output="sos"), rng.standard_normal(n)) * np.exp(-t / 0.018) * gain * 0.55
    if midi == 46:
        n = int(0.42 * sr)
        t = np.arange(n, dtype=np.float64) / sr
        return sosfilt(butter(4, 5500.0, btype="highpass", fs=sr, output="sos"), rng.standard_normal(n)) * np.exp(-t / 0.16) * gain * 0.50
    n = int(1.0 * sr)
    t = np.arange(n, dtype=np.float64) / sr
    return sosfilt(butter(3, [3200.0, 14000.0], btype="bandpass", fs=sr, output="sos"), rng.standard_normal(n)) * np.exp(-t / 0.36) * gain * 0.60


def _render_part(
    notes: list[tuple[Fraction, Fraction, int, int, float]],
    tempo_map: list[tuple[Fraction, Fraction]],
    total_frames: int,
    timbre: str,
    *,
    cents: float = 0.0,
    seed: int = 1,
) -> tuple[np.ndarray, list[tuple[int, int, int]]]:
    rng = np.random.default_rng(seed)
    buf = np.zeros((total_frames, 2), dtype=np.float64)
    gt_frames: list[tuple[int, int, int]] = []
    for on_qn, dur_qn, midi, vel, jitter_ms in notes:
        sf_i = max(0, min(total_frames - 1, round((_qn_sec(on_qn, tempo_map) + jitter_ms / 1000.0) * SR)))
        ef_i = max(sf_i + 1, min(total_frames, round((_qn_sec(on_qn + dur_qn, tempo_map) + jitter_ms / 1000.0) * SR)))
        gt_frames.append((sf_i, ef_i, midi))
        dur_s = max(0.03, (ef_i - sf_i) / float(SR))
        if timbre == "drums":
            mono = _synth_drum(midi, SR, vel, rng)
        elif timbre == "horn":
            mono = _synth_horn(_midi_hz(midi, cents), dur_s, SR, vel)
        elif timbre == "bass":
            mono = _synth_bass(_midi_hz(midi, cents), dur_s, SR, vel)
        elif timbre == "rhodes":
            mono = _synth_keys(_midi_hz(midi, cents), dur_s, SR, vel, rhodes=True)
        else:
            mono = _synth_keys(_midi_hz(midi, cents), dur_s, SR, vel, rhodes=False)
        end_i = min(total_frames, sf_i + len(mono))
        buf[sf_i:end_i, 0] += mono[: end_i - sf_i]
        buf[sf_i:end_i, 1] += mono[: end_i - sf_i]
    return buf, gt_frames


def _note_f1(gt: list[tuple[int, int, int]], pred: list[dict], *, tol_ms: float = 55.0) -> float:
    tol = round(tol_ms * SR / 1000.0)
    used: set[int] = set()
    tp = 0
    for sf_g, _, midi_g in gt:
        best_j, best_err = None, tol + 1
        for j, p in enumerate(pred):
            if j not in used and p["midi_note"] == midi_g:
                err = abs(p["start_frame"] - sf_g)
                if err <= tol and err < best_err:
                    best_j, best_err = j, err
        if best_j is not None:
            used.add(best_j)
            tp += 1
    prec = tp / len(pred) if pred else (1.0 if not gt else 0.0)
    rec = tp / len(gt) if gt else 1.0
    return 2 * prec * rec / (prec + rec) if (prec + rec) > 0 else 0.0


# ---------------------------------------------------------------------------
# Phase 1 Tests: Percussion Staff, Extended Clefs, Unequal Swing Tuplets, Pickup+Meter Bridge
# ---------------------------------------------------------------------------

def test_score_percussion_extended_clefs_unequal_tuplets_and_pickup_bridge(tmp_path):
    frames = 4 * SR  # 8 QN at 120 BPM (pickup 1 QN + 4/4 bar 1 + 3/4 bar 2)
    wav = tmp_path / "base.wav"
    sf.write(wav, np.zeros((frames, 1), dtype=np.float64), SR, subtype="DOUBLE")
    base = str(tmp_path / "base.aural")
    built = aural_build(path=str(wav), output_path=base, profile="signal")

    score = {
        "schema": "pocket.aural-score/v1",
        "title": "Percussion, Alto Clef & Unequal Swing Test",
        "producer": "tester",
        "source": {k: built["source"][k] for k in ("sha256", "sample_rate", "frames")},
        "coverage": "complete",
        "selection": "selected",
        "tempo": [{"at_qn": [0, 1], "us_per_quarter": 500000}],
        "measures": [
            {"number": 0, "start_qn": [0, 1], "duration_qn": [1, 1], "beats": 4, "beat_type": 4, "pickup": True},
            {"number": 1, "start_qn": [1, 1], "duration_qn": [4, 1], "beats": 4, "beat_type": 4, "pickup": False},
            {"number": 2, "start_qn": [5, 1], "duration_qn": [3, 1], "beats": 3, "beat_type": 4, "pickup": False},
        ],
        "key_signatures": [{"at_qn": [0, 1], "fifths": 0, "mode": "major"}],
        "parts": [
            {
                "id": "viola",
                "name": "Viola",
                "midi_program": 41,
                "transpose_chromatic": 0,
                "transpose_diatonic": 0,
                "voices": [{"id": "v1", "staff": 1, "clef": "alto"}],
                "events": [
                    {"id": "e1", "voice": "v1", "midi_note": 60, "velocity": 90, "start_frame": 0, "end_frame": 24000},
                    {"id": "e2", "voice": "v1", "midi_note": 62, "velocity": 88, "start_frame": 24000, "end_frame": 40000},
                    {"id": "e3", "voice": "v1", "midi_note": 64, "velocity": 86, "start_frame": 40000, "end_frame": 48000},
                ],
                "notation": [
                    {"id": "n1", "voice": "v1", "start_qn": [0, 1], "duration_qn": [1, 1], "event_id": "e1", "written_pitch": {"step": "C", "alter": 0, "octave": 4}},
                    # Unequal 3:2 swing triplet (quarter 2/3 + eighth 1/3)!
                    {"id": "n2", "voice": "v1", "start_qn": [1, 1], "duration_qn": [2, 3], "event_id": "e2", "written_pitch": {"step": "D", "alter": 0, "octave": 4}, "tuplet": {"id": "tp1", "actual": 3, "normal": 2}},
                    {"id": "n3", "voice": "v1", "start_qn": [5, 3], "duration_qn": [1, 3], "event_id": "e3", "written_pitch": {"step": "E", "alter": 0, "octave": 4}, "tuplet": {"id": "tp1", "actual": 3, "normal": 2}},
                    {"id": "r1", "voice": "v1", "start_qn": [2, 1], "duration_qn": [3, 1], "event_id": None, "written_pitch": None},
                    {"id": "r2", "voice": "v1", "start_qn": [5, 1], "duration_qn": [3, 1], "event_id": None, "written_pitch": None},
                ],
            },
            {
                "id": "drums",
                "name": "Drum Kit",
                "midi_program": 0,
                "percussion": True,
                "transpose_chromatic": 0,
                "transpose_diatonic": 0,
                "voices": [{"id": "d1", "staff": 1, "clef": "percussion"}],
                "events": [
                    {"id": "dk1", "voice": "d1", "midi_note": 36, "velocity": 110, "start_frame": 24000, "end_frame": 30000},
                    {"id": "dh1", "voice": "d1", "midi_note": 42, "velocity": 85, "start_frame": 24000, "end_frame": 30000},
                    {"id": "ds1", "voice": "d1", "midi_note": 38, "velocity": 100, "start_frame": 48000, "end_frame": 54000},
                ],
                "notation": [
                    {"id": "dr0", "voice": "d1", "start_qn": [0, 1], "duration_qn": [1, 1], "event_id": None, "written_pitch": None},
                    {"id": "dn1", "voice": "d1", "start_qn": [1, 1], "duration_qn": [1, 1], "event_id": "dk1", "written_pitch": drum_display_pitch(36)},
                    {"id": "dn2", "voice": "d1", "start_qn": [1, 1], "duration_qn": [1, 1], "event_id": "dh1", "written_pitch": drum_display_pitch(42)},
                    {"id": "dn3", "voice": "d1", "start_qn": [2, 1], "duration_qn": [1, 1], "event_id": "ds1", "written_pitch": drum_display_pitch(38)},
                    {"id": "dr1", "voice": "d1", "start_qn": [3, 1], "duration_qn": [2, 1], "event_id": None, "written_pitch": None},
                    {"id": "dr2", "voice": "d1", "start_qn": [5, 1], "duration_qn": [3, 1], "event_id": None, "written_pitch": None},
                ],
            },
        ],
    }
    validate_score_document(score, built["source"])
    scored = str(tmp_path / "scored.aural")
    attach_score_dict(path=base, score=score, output_path=scored)
    assert aural_validate(path=scored)["valid"] is True

    exp_dir = tmp_path / "exp"
    exp = aural_score_export(path=scored, output_dir=str(exp_dir))
    assert not [l for ex in exp["exports"] for l in ex["losses"] if l.get("kind") == "note_type_inferred_by_reader"]

    # Verify MusicXML percussion clef, <unpitched>, <notehead>x</notehead>, alto clef, and unequal 3:2 tuplet
    root = ET.fromstring((exp_dir / "score.musicxml").read_bytes())
    p1 = root.find("./part[@id='P1']")
    p2 = root.find("./part[@id='P2']")
    assert p1.find(".//clef/sign").text == "C" and p1.find(".//clef/line").text == "3"
    assert p2.find(".//clef/sign").text == "percussion"
    assert len(p2.findall(".//note/unpitched")) == 3
    assert any(nh.text == "x" for nh in p2.findall(".//note/notehead"))

    # Verify MIDI Ch. 10 (index 9) for percussion track!
    mf = mido.MidiFile(str(exp_dir / "score.mid"))
    drum_msgs = [m for m in mf.tracks[-1] if m.type == "note_on" and m.velocity > 0]
    assert len(drum_msgs) == 3 and all(m.channel == 9 for m in drum_msgs)

    # Verify ABC clef=alto, clef=perc, and (3:2:2 swing tuplet!
    abc = (exp_dir / "score.abc").read_text(encoding="utf-8")
    assert "clef=alto" in abc and "clef=perc" in abc and "(3:2:2" in abc

    # Verify pickup + subsequent meter change round-trips cleanly through aural_to_material!
    br = aural_to_material(aural_path=scored, store_root=str(tmp_path / "store"), request_id="pickup-meter-rt")
    assert br["note_count"] == 6


# ---------------------------------------------------------------------------
# Phase 2 Tests: Deterministic DSP, Tuning Stress, Grand-Staff, Triplet Swing & Custom Subprocess
# ---------------------------------------------------------------------------

def test_deterministic_transcription_suite_and_tuning_stress(tmp_path):
    t120 = [(Fraction(0), Fraction(120))]
    frames = int(4.4 * SR)

    # 1. Monophonic melody with repeated G4 & rest
    mel_notes = [
        (Fraction(0), Fraction(3, 2), 67, 92, 0.0),
        (Fraction(3, 2), Fraction(1, 2), 67, 88, 0.0),
        (Fraction(2), Fraction(1), 70, 95, 0.0),
        (Fraction(3), Fraction(1), 68, 86, 0.0),
        (Fraction(4), Fraction(1), 63, 92, 0.0),
        (Fraction(6), Fraction(1), 62, 85, 0.0),
    ]
    mel_pcm, mel_gt = _render_part(mel_notes, t120, frames, "horn", seed=1)
    mel_res = transcribe_audio_notes(pcm=mel_pcm, sample_rate=SR, mode="monophonic", prompt_hint="horn")
    assert _note_f1(mel_gt, mel_res["notes"]) == 1.0

    # 2. Walking bass with strong 2nd/3rd harmonics
    bass_notes = [(Fraction(i), Fraction(1), p, 94, 0.0) for i, p in enumerate((41, 45, 48, 47, 46, 43, 41, 36))]
    bass_pcm, bass_gt = _render_part(bass_notes, t120, frames, "bass", seed=2)
    bass_res = transcribe_audio_notes(pcm=bass_pcm, sample_rate=SR, mode="auto")
    assert bass_res["role"]["role"] == "bass" and bass_res["role"]["clef"] == "bass"
    assert _note_f1(bass_gt, bass_res["notes"]) == 1.0

    # 3. Polyphonic Rhodes chords with repeated Fm7b5 re-articulation
    ch_notes = (
        [(Fraction(0), Fraction(2), p, 82, 0.0) for p in (53, 56, 59, 63)]
        + [(Fraction(2), Fraction(1), p, 82, 0.0) for p in (53, 56, 59, 63)]
        + [(Fraction(3), Fraction(1), p, 82, 0.0) for p in (50, 56, 60, 65)]
        + [(Fraction(4), Fraction(4), p, 82, 0.0) for p in (51, 55, 58, 62)]
    )
    ch_pcm, ch_gt = _render_part(ch_notes, t120, frames, "rhodes", seed=3)
    ch_res = transcribe_audio_notes(pcm=ch_pcm, sample_rate=SR, mode="polyphonic", prompt_hint="rhodes")
    assert _note_f1(ch_gt, ch_res["notes"]) == 1.0

    # 4. Stress test: +22 cents detuning + room reverb + broadband noise
    det_pcm, det_gt = _render_part(ch_notes[:8] + ch_notes[12:], t120, frames, "rhodes", cents=22.0, seed=4)
    rng = np.random.default_rng(9)
    ir = rng.standard_normal(int(0.45 * SR)) * np.exp(-np.arange(int(0.45 * SR)) / (0.13 * SR)) * 0.012
    ir[0] = 1.0
    wet = np.column_stack([fftconvolve(det_pcm[:, 0], ir)[:frames], fftconvolve(det_pcm[:, 1], ir)[:frames]])
    wet += rng.standard_normal(wet.shape) * (10.0 ** (-32.0 / 20.0))
    vqt_w, _, _, _ = compute_vqt(wet, SR)
    est_c = estimate_global_tuning_cents(vqt_w)
    assert abs(est_c - 22.0) <= 2.5
    wet_res = transcribe_audio_notes(pcm=wet, sample_rate=SR, mode="polyphonic", prompt_hint="rhodes")
    assert _note_f1(det_gt, wet_res["notes"], tol_ms=65.0) >= 0.90

    # 5. Multi-piece simultaneous drum kit (Kick, Snare, CHH, OHH, Crash)
    drum_notes = (
        [(Fraction(k), Fraction(1, 4), 36, 110, 0.0) for k in (0, 2, 4, 6)]
        + [(Fraction(s), Fraction(1, 4), 38, 102, 0.0) for s in (1, 3, 5, 7)]
        + [(Fraction(0), Fraction(1, 2), 49, 98, 0.0)]
        + [(Fraction(e, 2), Fraction(1, 4), 42, 84, 0.0) for e in range(1, 15) if e != 7]
        + [(Fraction(7, 2), Fraction(1, 2), 46, 92, 0.0), (Fraction(15, 2), Fraction(1, 2), 46, 92, 0.0)]
    )
    drum_pcm, drum_gt = _render_part(drum_notes, t120, frames + SR // 4, "drums", seed=5)
    assert classify_stem_role(drum_pcm, SR)["role"] == "drums"
    drum_res = transcribe_audio_notes(pcm=drum_pcm, sample_rate=SR, mode="drums")
    assert _note_f1(drum_gt, drum_res["notes"], tol_ms=35.0) >= 0.92


def test_custom_subprocess_transcriber_adapter(tmp_path):
    wav = tmp_path / "tone.wav"
    sf.write(wav, np.zeros((2 * SR, 1), dtype=np.float32), SR, subtype="PCM_16")
    runner = tmp_path / "mock_amt_runner.py"
    runner.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "req = json.loads(Path(sys.argv[1]).read_text())\n"
        "Path(sys.argv[2]).write_text(json.dumps({\n"
        "  'status': 'ok', 'detector': 'mock_yourmt3/v1', 'tuning_cents': -4.5,\n"
        "  'notes': [{'start_frame': 0, 'end_frame': 24000, 'midi_note': 64, 'velocity': 90, 'confidence': 0.95}]\n"
        "}))\n",
        encoding="utf-8",
    )
    res = transcribe_audio_notes(
        audio_path=str(wav),
        backend="custom_subprocess_v1",
        ml_config={"executable_path": sys.executable, "runner_path": str(runner)},
    )
    assert res["diagnostics"]["detector"] == "mock_yourmt3/v1"
    assert res["diagnostics"]["tuning_cents"] == -4.5
    assert len(res["notes"]) == 1 and res["notes"][0]["midi_note"] == 64


# ---------------------------------------------------------------------------
# Phase 3 & 4 Tests: Multi-Part SAM Orchestration, Bleed Arbitration, Chalk E2E, CLI & MCP
# ---------------------------------------------------------------------------

_SIM_SAM_RUNNER = r'''
import json, sys
from pathlib import Path
import numpy as np
import soundfile as sf

def main():
    req = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    resp = Path(sys.argv[2])
    mode = req.get("mode")
    ckpt = Path(req["checkpoint_path"])
    if mode in ("inspect", "preflight"):
        resp.write_text(json.dumps({"status": "ok", "backend": "sim_sam", "device_used": "cpu", "profile": {"sim": True}}))
        return 0
    if mode == "separate":
        cfg = json.loads((ckpt / "sim_config.json").read_text(encoding="utf-8"))
        inp, sr = sf.read(req["input_wav_path"], dtype="float64", always_2d=True)
        prompt = req["prompt"].lower()
        bleed = float(cfg.get("bleed_lin", 0.25))
        stems = {sid: sf.read(str(ckpt / rel), dtype="float64", always_2d=True)[0][:len(inp)] for sid, rel in cfg["stems"].items()}
        chosen = next((sid for sid in stems if sid in prompt or (sid == "drums" and "drum" in prompt) or (sid == "rhodes" and "piano" in prompt) or (sid == "tenor" and "sax" in prompt)), None)
        if chosen is None:
            target = np.zeros_like(inp)
        else:
            other = inp - stems[chosen]
            pres = float(np.clip(np.sum(inp * stems[chosen]) / (np.sum(stems[chosen] ** 2) + 1e-12), 0.0, 1.0))
            target = pres * stems[chosen] + bleed * other
            if chosen == "tenor" and len(target) > int(4.10 * sr):
                t0 = int(4.10 * sr)
                t = np.arange(len(target) - t0) / sr
                target[t0:] += 0.08 * np.sin(2.0 * np.pi * 440.0 * t)[:, None]
        residual = inp - target
        sf.write(req["target_wav_path"], target.astype(np.float32), sr, subtype="PCM_24")
        sf.write(req["residual_wav_path"], residual.astype(np.float32), sr, subtype="PCM_24")
        resp.write_text(json.dumps({"status": "ok", "backend": "sim_sam", "device_requested": "cpu", "device_used": "cpu",
                                    "output_sample_rate": sr, "target_frames": len(target), "residual_frames": len(residual)}))
        return 0
    return 1

if __name__ == "__main__":
    raise SystemExit(main())
'''


def _build_quartet_fixture(tmp_path: Path):
    t120 = [(Fraction(0), Fraction(120))]
    frames = int(4.4 * SR)
    drums_n = (
        [(Fraction(b * 4 + k), Fraction(1, 4), 36, 106, 0.0) for b in range(2) for k in (0, 2)]
        + [(Fraction(b * 4 + s), Fraction(1, 4), 38, 98, 0.0) for b in range(2) for s in (1, 3)]
        + [(Fraction(b * 4) + Fraction(e, 2), Fraction(1, 4), 42, 80, 0.0) for b in range(2) for e in range(8)]
    )
    bass_n = [(Fraction(i), Fraction(1), p, 95, 0.0) for i, p in enumerate((41, 44, 46, 43, 39, 43, 46, 41))]
    rhodes_n = (
        [(Fraction(0), Fraction(2), p, 78, 0.0) for p in (53, 56, 60, 63)]
        + [(Fraction(2), Fraction(2), p, 78, 0.0) for p in (50, 56, 58, 62)]
        + [(Fraction(4), Fraction(4), p, 80, 0.0) for p in (51, 55, 58, 62)]
    )
    tenor_n = [
        (Fraction(0), Fraction(1), 72, 92, 0.0),
        (Fraction(1), Fraction(1), 70, 88, 0.0),
        (Fraction(2), Fraction(3, 2), 68, 90, 0.0),
        (Fraction(7, 2), Fraction(1, 2), 67, 86, 0.0),
        (Fraction(4), Fraction(2), 67, 94, 0.0),
        (Fraction(6), Fraction(2), 63, 90, 0.0),
    ]
    d_pcm, d_gt = _render_part(drums_n, t120, frames, "drums", seed=201)
    b_pcm, b_gt = _render_part(bass_n, t120, frames, "bass", seed=202)
    r_pcm, r_gt = _render_part(rhodes_n, t120, frames, "rhodes", seed=203)
    s_pcm, s_gt = _render_part(tenor_n, t120, frames, "horn", seed=204)
    mix = d_pcm + b_pcm + r_pcm + s_pcm
    pk = float(np.max(np.abs(mix)))
    if pk > 0.9:
        sc = 0.9 / pk
        mix, d_pcm, b_pcm, r_pcm, s_pcm = mix * sc, d_pcm * sc, b_pcm * sc, r_pcm * sc, s_pcm * sc

    mix_wav = tmp_path / "quartet_mix.wav"
    sf.write(mix_wav, mix.astype(np.float32), SR, subtype="PCM_24")
    stems_audio = {"drums": d_pcm, "bass": b_pcm, "rhodes": r_pcm, "tenor": s_pcm}
    stem_paths = {}
    for sid, arr in stems_audio.items():
        p = tmp_path / f"stem_{sid}.wav"
        sf.write(p, arr.astype(np.float32), SR, subtype="PCM_24")
        stem_paths[sid] = p
    gt_map = {"drums": d_gt, "bass": b_gt, "rhodes": r_gt, "tenor": s_gt}
    return mix_wav, stem_paths, gt_map


def test_chalk_sam_multipart_strategies_hallucination_gate_and_refusal(tmp_path):
    mix_wav, stem_paths, _gt_map = _build_quartet_fixture(tmp_path)
    ckpt = tmp_path / "sim_ckpt"
    ckpt.mkdir()
    runner = tmp_path / "sim_sam.py"
    runner.write_text(_SIM_SAM_RUNNER, encoding="utf-8")
    for sid, p in stem_paths.items():
        (ckpt / f"{sid}.wav").write_bytes(p.read_bytes())
    (ckpt / "sim_config.json").write_text(
        json.dumps({"stems": {sid: f"{sid}.wav" for sid in stem_paths}, "bleed_lin": 10.0 ** (-12.0 / 20.0)}),
        encoding="utf-8",
    )

    parts_plan = [
        {"id": "drums", "name": "Drum Kit", "prompt": "drum kit percussion", "role": "drums", "clef": "percussion"},
        {"id": "bass", "name": "Acoustic Bass", "prompt": "acoustic upright bass", "role": "bass", "clef": "bass", "midi_program": 32},
        {"id": "rhodes", "name": "Electric Piano", "prompt": "electric piano chords", "role": "harmony", "clef": "treble", "midi_program": 4},
        {"id": "tenor", "name": "Tenor Sax (Bb)", "prompt": "tenor sax melody", "role": "melody", "clef": "treble", "midi_program": 66, "transpose_chromatic": -2, "transpose_diatonic": -1},
    ]

    # 1. End-to-end chalk_transcribe with SAM peel + hallucination gate + Eb major + export + promote!
    chalk_aural = str(tmp_path / "quartet_peel.aural")
    tr = chalk_transcribe(
        output_path=chalk_aural,
        audio_path=str(mix_wav),
        title="Quartet SAM Peel",
        tempo_bpm=120.0,
        meter=[4, 4],
        key_signature={"fifths": -3, "mode": "major"},
        separation={
            "mode": "sam",
            "strategy": "peel",
            "output_dir": str(tmp_path / "sep_peel"),
            "parts": parts_plan,
            "executable_path": sys.executable,
            "checkpoint_path": str(ckpt),
            "adapter": "custom_subprocess_v1",
            "custom_runner_path": str(runner),
            "device": "cpu",
        },
    )
    assert tr["available"] is True and tr["aural_valid"] is True and tr["basis"] == "hypothesis"
    assert len(tr["parts"]) == 4

    insp = chalk_inspect(path=chalk_aural)
    assert insp["promoted_to_score"] is False
    tenor_info = next(p for p in insp["parts"] if p["id"] == "tenor")
    assert len(tenor_info["hallucination_flags"]) >= 1  # Silent tail hallucination caught & gated!

    # Export draft SMF/ABC/MusicXML and verify GM Ch. 10 percussion + Bb tenor transposition + 0 duration losses!
    exp_dir = tmp_path / "quartet_draft_export"
    exp = chalk_export(path=chalk_aural, output_dir=str(exp_dir))
    assert exp["basis"] == "hypothesis" and exp["human_listening"] == "not_performed"
    assert not [l for ex in exp["exports"] for l in ex["losses"] if l.get("kind") == "note_type_inferred_by_reader"]
    mf = mido.MidiFile(str(exp_dir / "score.mid"))
    drum_track = [tr_m for tr_m in mf.tracks if any(getattr(m, "channel", None) == 9 and m.type == "note_on" for m in tr_m)]
    assert len(drum_track) == 1

    # Promote draft -> authored pocket.aural-score/v1 + bridge to Pocket Core material store!
    promoted_aural = str(tmp_path / "quartet_promoted.aural")
    prom = chalk_promote(
        path=chalk_aural,
        output_path=promoted_aural,
        title="Quartet Verified Chart",
        attribution={"actor": "arranger", "actor_kind": "human", "statement": "Reviewed Chalk draft and approved chart"},
        part_overrides={"rhodes": {"name": "Fender Rhodes"}},
        bridge_store_root=str(tmp_path / "bridge_store"),
        bridge_request_id="quartet-promote-1",
    )
    assert prom["aural_valid"] is True and prom["bridge"]["note_count"] >= 40
    assert chalk_inspect(path=promoted_aural)["promoted_to_score"] is True

    # 2. Verify SAM parallel triggers cross-stem bleed arbitration!
    par_aural = str(tmp_path / "quartet_parallel.aural")
    par_tr = chalk_transcribe(
        output_path=par_aural,
        audio_path=str(mix_wav),
        tempo_bpm=120.0,
        meter=[4, 4],
        key_signature={"fifths": -3, "mode": "major"},
        separation={
            "mode": "sam",
            "strategy": "parallel",
            "output_dir": str(tmp_path / "sep_parallel"),
            "parts": parts_plan,
            "executable_path": sys.executable,
            "checkpoint_path": str(ckpt),
            "adapter": "custom_subprocess_v1",
            "custom_runner_path": str(runner),
            "device": "cpu",
        },
    )
    assert par_tr["suppressed_bleed_count"] > 0

    # 3. Verify opt-in deterministic HPSS separation works with zero ML
    hpss_dir = tmp_path / "sep_hpss"
    hpss = chalk_separate(source_path=str(mix_wav), output_dir=str(hpss_dir), mode="deterministic_hpss_register")
    assert hpss["available"] is True and len(hpss["stems"]) == 3
    assert Path(hpss["stems_manifest_path"]).is_file()

    # 4. Verify SAM capability refusal never falls back silently and creates no stale output dir!
    bad_runner = tmp_path / "fail_sam.py"
    bad_runner.write_text("import json, sys; from pathlib import Path; Path(sys.argv[2]).write_text(json.dumps({'status':'error','failure_kind':'missing_runtime_dependencies','error':'no mlx'}))", encoding="utf-8")
    refusal_dir = tmp_path / "should_not_exist"
    ref = chalk_separate(
        source_path=str(mix_wav),
        output_dir=str(refusal_dir),
        mode="sam",
        executable_path=sys.executable,
        checkpoint_path=str(ckpt),
        adapter="custom_subprocess_v1",
        custom_runner_path=str(bad_runner),
        device="cpu",
    )
    assert ref["available"] is False and ref["fallback_applied"] is False and ref["kind"] == "capability_refusal"
    assert not refusal_dir.exists()


def test_chalk_grand_staff_swing_triplets_and_cli_mcp_parity(tmp_path):
    # Pre-separated 2-hand piano + swung triplet sax stem
    t108 = [(Fraction(0), Fraction(108))]
    frames = int(4.8 * SR)
    piano_notes = [
        (Fraction(0), Fraction(2), 48, 86, 0.0),
        (Fraction(2), Fraction(2), 45, 84, 0.0),
        (Fraction(4), Fraction(4), 43, 88, 0.0),
        (Fraction(0), Fraction(1), 64, 90, 0.0),
        (Fraction(1), Fraction(1), 67, 88, 0.0),
        (Fraction(2), Fraction(1), 64, 86, 0.0),
        (Fraction(2), Fraction(1), 69, 86, 0.0),
        (Fraction(3), Fraction(1), 67, 84, 0.0),
        (Fraction(4), Fraction(2), 62, 88, 0.0),
        (Fraction(4), Fraction(2), 67, 88, 0.0),
        (Fraction(6), Fraction(2), 60, 90, 0.0),
        (Fraction(6), Fraction(2), 64, 90, 0.0),
    ]
    swing_notes = [
        (Fraction(0), Fraction(1, 3), 62, 90, 7.0),
        (Fraction(1, 3), Fraction(1, 3), 65, 86, -6.0),
        (Fraction(2, 3), Fraction(1, 3), 69, 92, 5.0),
        (Fraction(1), Fraction(2, 3), 72, 94, -9.0),
        (Fraction(5, 3), Fraction(1, 3), 70, 84, 8.0),
        (Fraction(2), Fraction(2), 69, 90, 0.0),
        (Fraction(4), Fraction(4), 65, 88, 0.0),
    ]
    p_pcm, _ = _render_part(piano_notes, t108, frames, "piano", seed=301)
    s_pcm, _ = _render_part(swing_notes, t108, frames, "horn", seed=302)
    mix = 0.7 * (p_pcm + s_pcm)
    mix_p, p_p, s_p = tmp_path / "duo_mix.wav", tmp_path / "piano.wav", tmp_path / "sax.wav"
    sf.write(mix_p, mix.astype(np.float32), SR, subtype="PCM_24")
    sf.write(p_p, p_pcm.astype(np.float32), SR, subtype="PCM_24")
    sf.write(s_p, s_pcm.astype(np.float32), SR, subtype="PCM_24")

    aural_out = str(tmp_path / "duo_chalk.aural")
    res = chalk_transcribe(
        output_path=aural_out,
        audio_path=str(mix_p),
        tempo_bpm=108.0,
        meter=[4, 4],
        key_signature={"fifths": -1, "mode": "minor"},
        stems=[
            {"id": "sax", "name": "Alto Sax", "path": str(s_p), "role": "melody", "clef": "treble"},
            {"id": "piano", "name": "Grand Piano", "path": str(p_p), "role": "keys", "clef": "grand"},
        ],
    )
    assert res["aural_valid"] is True and len(res["parts"]) == 2
    exp_dir = tmp_path / "duo_export"
    exp = chalk_export(path=aural_out, output_dir=str(exp_dir))
    assert not [l for ex in exp["exports"] for l in ex["losses"] if l.get("kind") == "note_type_inferred_by_reader"]
    abc_text = (exp_dir / "score.abc").read_text(encoding="utf-8")
    assert "(3" in abc_text and "(3:2:2" in abc_text  # Equal triplet + clean unequal swing triplet!
    assert "{" in abc_text  # Grand staff brace {v2 v3} for piano!

    # Verify CLI parity (pocket chalk-inspect --spec ...)
    spec_file = tmp_path / "inspect_spec.json"
    spec_file.write_text(json.dumps({"path": aural_out}), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "pocket_music.cli", "chalk-inspect", "--spec", str(spec_file)],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == chalk_inspect(path=aural_out)

    # Verify package exports, capabilities_list, and MCP server registration
    for name in ("chalk_separate", "chalk_transcribe", "chalk_inspect", "chalk_export", "chalk_promote"):
        assert callable(getattr(pocket_music, name))
    cap_names = set()
    cursor = None
    while True:
        page = capabilities_list(limit=50, cursor=cursor)
        cap_names.update(r["public_tool"] for r in page["capabilities"] if "public_tool" in r)
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert {"chalk_separate", "chalk_transcribe", "chalk_inspect", "chalk_export", "chalk_promote"} <= cap_names

    mcp_tools = set(build_server()._tool_manager._tools.keys())
    assert {"chalk_separate", "chalk_transcribe", "chalk_inspect", "chalk_export", "chalk_promote"} <= mcp_tools


def test_chalk_analysis_meter_swing_leading_silence_and_harmony(tmp_path):
    """Verify broadband swing vs straight detection, 3/4 meter detection, leading silence trimming, and jazz chord extraction."""
    from pocket_music.chalk_analysis import (
        analyze_musical_profile,
        detect_onset_origin_frame,
        estimate_meter_hypotheses,
        estimate_tempo_and_feel,
    )

    # 1. Swung jazz passage at 120 BPM with 0.40s leading silence
    t120 = [(Fraction(0), Fraction(120))]
    swing_notes = []
    # 8 bars (32 beats) of swung 2:1 eighths + walking bass + jazz ii-V-I chords
    prog = [
        (0, (50, 53, 57, 60)),   # Dm7
        (4, (43, 53, 59, 62)),   # G7
        (8, (48, 52, 55, 59)),   # Cmaj7
        (12, (45, 52, 55, 60)),  # Am7
        (16, (50, 53, 57, 60)),  # Dm7
        (20, (43, 53, 59, 62)),  # G7
        (24, (48, 52, 55, 59)),  # Cmaj7
        (28, (48, 52, 55, 59)),  # Cmaj7
    ]
    for bar_q, chord_mids in prog:
        for m in chord_mids:
            swing_notes.append((Fraction(bar_q), Fraction(4), m, 82, 0.0))
        for b in range(4):
            q = Fraction(bar_q + b)
            swing_notes.append((q, Fraction(2, 3), 69 + (b % 3), 92, 0.0))
            swing_notes.append((q + Fraction(2, 3), Fraction(1, 3), 72, 86, 0.0))
    frames = int(17.0 * SR)
    pcm_active, _ = _render_part(swing_notes, t120, frames, "piano", seed=401)
    pad = np.zeros((int(0.40 * SR), 2), dtype=np.float64)
    pcm_padded = np.vstack([pad, pcm_active])
    sw_wav = tmp_path / "swing_jazz.wav"
    sf.write(sw_wav, pcm_padded.astype(np.float32), SR, subtype="PCM_24")

    orig = detect_onset_origin_frame(pcm_padded, SR)
    assert orig["trimmed"] is True
    assert 0.34 <= orig["leading_silence_sec"] <= 0.44

    tf = estimate_tempo_and_feel(pcm_padded, SR, origin_frame=orig["origin_frame"])
    assert abs(tf["tempo_bpm"] - 120.0) <= 1.0
    assert tf["is_swing"] is True
    assert 0.60 <= tf["swing_ratio"] <= 0.71

    prof = analyze_musical_profile(str(sw_wav))
    assert prof["schema"] == "pocket.chalk-profile/v1"
    assert prof["basis"] == "hypothesis"
    assert prof["human_listening"] == "not_performed"
    assert prof["harmony"]["chord_change_count"] >= 3
    assert prof["meter"]["label"] == "4/4"

    # 2. Straight 8th-note passage in 3/4 waltz at 110 BPM
    t110 = [(Fraction(0), Fraction(110))]
    waltz_notes = []
    waltz_chords = [(48, 55, 60, 64), (43, 50, 55, 59), (45, 52, 57, 60), (41, 48, 53, 57)]
    for bar_i in range(12):
        b0 = Fraction(bar_i * 3)
        bass_m, m1, m2, m3 = waltz_chords[bar_i % len(waltz_chords)]
        # Strong Beat 1 bass + softer Beat 2 & Beat 3 chord pulses (oom-pah-pah)
        waltz_notes.append((b0, Fraction(1), bass_m, 110, 0.0))
        waltz_notes.append((b0, Fraction(1, 2), m3, 98, 0.0))
        waltz_notes.append((b0 + Fraction(1, 2), Fraction(1, 2), m2, 84, 0.0))
        waltz_notes.append((b0 + Fraction(1), Fraction(1), m1, 72, 0.0))
        waltz_notes.append((b0 + Fraction(1), Fraction(1), m2, 72, 0.0))
        waltz_notes.append((b0 + Fraction(2), Fraction(1), m1, 68, 0.0))
        waltz_notes.append((b0 + Fraction(2), Fraction(1), m2, 68, 0.0))
    w_pcm, _ = _render_part(waltz_notes, t110, int(20.5 * SR), "piano", seed=402)
    tf_w = estimate_tempo_and_feel(w_pcm, SR, declared_bpm=110.0)
    assert tf_w["is_swing"] is False
    mt_w = estimate_meter_hypotheses(w_pcm, SR, tempo_bpm=110.0, beat_phase_sec=tf_w["beat_phase_sec"], feel=tf_w["feel"])
    assert mt_w["label"] == "3/4"


def test_chalk_chord_tone_spelling_stereo_separation_and_quantized_midi(tmp_path):
    """Verify chord-tone enharmonic spelling (B4 over G7 in F major, never Cb5), stereo-register separation,
    ensemble harmony placement when drums are first, and Bar-1-Beat-1 quantized SMF export."""
    import xml.etree.ElementTree as ET

    import mido

    from pocket_music.aural_score_export import export_score_document
    from pocket_music.chalk_engrave import QuantizedNote, build_score_from_parts, spell_note_in_context
    from pocket_music.harmony_model import validate_key_context, validate_structured_chord

    # 1. Chord-tone spelling: MIDI 71 (B4) over G7 in F major MUST spell as B natural, never Cb5!
    f_maj_ctx = validate_key_context({"tonic": {"step": "F", "alter": 0}, "mode": "major"})
    g7 = validate_structured_chord({"kind": "chord", "root": {"step": "G", "alter": 0}, "quality": "7"})
    sp = spell_note_in_context(71, key_context=f_maj_ctx, chord=g7, key_fifths=-1)
    assert (sp["step"], sp["alter"], sp["octave"]) == ("B", 0, 4)

    # 2. Ensemble MusicXML & ABC place harmony on first non-percussion part even if drums is part 1!
    source_meta = {"sha256": "0" * 64, "sample_rate": SR, "frames": SR * 4}
    tm = [(Fraction(0), Fraction(120))]
    measures = [{"number": 1, "start_qn": Fraction(0), "duration_qn": Fraction(4), "beats": 4, "beat_type": 4, "pickup": False}]
    score = build_score_from_parts(
        title="Perc First Harmony Check",
        producer="test",
        source_meta=source_meta,
        tempo_map=tm,
        measures=measures,
        key_signature={"fifths": -1, "mode": "major"},
        parts_spec=[
            {
                "id": "drums",
                "name": "Drums",
                "clef": "percussion",
                "percussion": True,
                "midi_program": 0,
                "qnotes": [
                    QuantizedNote(Fraction(0), Fraction(1), 36, 100, 0, SR // 2, 0.9, "drums", is_drum=True),
                    QuantizedNote(Fraction(0), Fraction(1), 51, 80, 0, SR // 2, 0.9, "drums", is_drum=True),
                ],
            },
            {
                "id": "lead",
                "name": "Lead",
                "clef": "treble",
                "midi_program": 66,
                "qnotes": [QuantizedNote(Fraction(0), Fraction(4), 71, 90, 0, SR * 2, 0.9, "lead")],
            },
        ],
        harmony=[{"id": "h1", "start_qn": [0, 1], "duration_qn": [4, 1], "part_id": None, "chord": g7}],
    )
    exp_dir = tmp_path / "perc_first_exp"
    export_score_document(score, recording_id="rec-perc-first", output_dir=str(exp_dir))
    root = ET.fromstring((exp_dir / "score.musicxml").read_text(encoding="utf-8"))
    parts_xml = root.findall("part")
    assert parts_xml[0].find(".//harmony") is None
    assert parts_xml[1].find(".//harmony") is not None
    lead_pitch = parts_xml[1].find(".//note/pitch")
    assert lead_pitch.findtext("step") == "B"
    assert lead_pitch.find("alter") is None

    # 3. Stereo-panned multi-track deterministic separation + Bar-1-Beat-1 quantized MIDI export
    t120 = [(Fraction(0), Fraction(120))]
    frames = int(4.5 * SR)
    bass_pcm, _ = _render_part([(Fraction(b), Fraction(1), 40 + (b % 4), 95, 0.0) for b in range(8)], t120, frames, "bass", seed=501)
    left_pcm, _ = _render_part([(Fraction(0), Fraction(4), 60, 88, 0.0), (Fraction(4), Fraction(4), 64, 88, 0.0)], t120, frames, "piano", seed=502)
    right_pcm, _ = _render_part([(Fraction(0), Fraction(4), 67, 88, 0.0), (Fraction(4), Fraction(4), 71, 88, 0.0)], t120, frames, "horn", seed=503)
    # Pan left_pcm hard left, right_pcm hard right, bass center
    mix = np.zeros((frames, 2), dtype=np.float64)
    mix += 0.5 * bass_pcm
    mix[:, 0] += 0.65 * left_pcm[:, 0]
    mix[:, 1] += 0.10 * left_pcm[:, 1]
    mix[:, 0] += 0.10 * right_pcm[:, 0]
    mix[:, 1] += 0.65 * right_pcm[:, 1]
    mix_p = tmp_path / "stereo_mix.wav"
    sf.write(mix_p, mix.astype(np.float32), SR, subtype="PCM_24")

    aural_out = str(tmp_path / "stereo_chalk.aural")
    tr = chalk_transcribe(
        output_path=aural_out,
        audio_path=str(mix_p),
        tempo_bpm=120.0,
        meter=[4, 4],
        separation={"mode": "deterministic_hpss_stereo_register", "output_dir": str(tmp_path / "stereo_stems")},
    )
    assert tr["available"] is True
    part_ids = {p["id"] for p in tr["parts"]}
    assert "harmony_left" in part_ids and "harmony_right" in part_ids and "bass" in part_ids

    c_exp = chalk_export(path=aural_out, output_dir=str(tmp_path / "stereo_export"), export_quantized_midi=True)
    q_mid_path = Path(c_exp["quantized_midi"]["path"])
    assert q_mid_path.is_file()
    mf = mido.MidiFile(str(q_mid_path))
    assert mf.type == 1 and mf.ticks_per_beat >= 960
    assert any(msg.type == "set_tempo" for msg in mf.tracks[0])
    assert any(msg.type == "time_signature" for msg in mf.tracks[0])
    assert sum(1 for trk in mf.tracks for msg in trk if msg.type == "note_on" and msg.velocity > 0) > 0


def test_chalk_feel_aware_quantization_restraint_and_beat_phase_lock(tmp_path):
    """Verify straight_8th suppresses spurious triplets, swing locks to 3:2 triplets, and beat-phase clock aligns cleanly."""
    from pocket_music.chalk_dsp import NoteCandidate
    from pocket_music.chalk_engrave import quantize_notes_mdl

    tm = [(Fraction(0), Fraction(120))]
    # Straight 8th-note line with +/-22ms human/detector jitter:
    # grid_feel="straight_8th" must keep 0 triplet beats and snap cleanly to quarters/eighths!
    jitter_ms = [0, 22, -18, 20, -21, 16, -19, 23]
    straight_cands = []
    for i, j_ms in enumerate(jitter_ms):
        t0_sec = i * 0.25 + j_ms / 1000.0
        t1_sec = (i + 1) * 0.25 - 0.02
        sf_i = max(0, round(t0_sec * SR))
        ef_i = max(sf_i + 100, round(t1_sec * SR))
        straight_cands.append(NoteCandidate(sf_i, ef_i, 60 + (i % 5), 90, 0.9, 0.0, "lead", "test"))

    q_str, d_str = quantize_notes_mdl(
        straight_cands, tm, SR, Fraction(4), is_monophonic=True, grid_feel="straight_8th"
    )
    assert d_str["triplet_beats"] == 0
    assert all(q.onset_qn.denominator in (1, 2) for q in q_str)

    # Swing 8th line (0, 2/3) with slight jitter:
    # grid_feel="swing" must lock to ternary {1, 3} with zero 16th-note subdivisions!
    swing_cands = []
    for b in range(4):
        for off_qn, j_ms in ((0.0, 4), (2.0 / 3.0, 15)):
            t0_sec = (b + off_qn) * 0.5 + j_ms / 1000.0
            t1_sec = (b + off_qn + (2.0 / 3.0 if off_qn == 0.0 else 1.0 / 3.0)) * 0.5 - 0.02
            sf_i = max(0, round(t0_sec * SR))
            ef_i = max(sf_i + 100, round(t1_sec * SR))
            swing_cands.append(NoteCandidate(sf_i, ef_i, 64 + b, 90, 0.9, 0.0, "lead", "test"))

    q_swg, d_swg = quantize_notes_mdl(
        swing_cands, tm, SR, Fraction(4), is_monophonic=True, grid_feel="swing"
    )
    assert d_swg["triplet_beats"] == 4
    assert all(q.onset_qn.denominator in (1, 3) for q in q_swg)


def test_chalk_tonal_focus_realbook_swing_and_bar1_pickup(tmp_path):
    """Verify tonal_focus: bass-entry Bar-1 + pickup detection, tonal part split, Real-Book swing 8ths, and single-voice engraving."""
    from pocket_music.aural_score_export import export_score_document
    from pocket_music.chalk_analysis import detect_tonal_bar1_frame
    from pocket_music.chalk_dsp import NoteCandidate, split_tonal_notes_to_parts
    from pocket_music.chalk_engrave import build_score_from_parts, quantize_notes_mdl

    t120 = [(Fraction(0), Fraction(120))]
    frames = int(6.5 * SR)

    # 1. detect_tonal_bar1_frame: 2-beat solo melody pickup (beats 0..2), bass+chords enter on Beat 2 (t = 1.0s)!
    mel_notes = [
        (Fraction(1, 2), Fraction(1, 2), 70, 92, 0.0),
        (Fraction(1), Fraction(1), 73, 94, 0.0),
        (Fraction(2), Fraction(1), 74, 95, 0.0),
        (Fraction(3), Fraction(1), 70, 90, 0.0),
        (Fraction(4), Fraction(2), 72, 92, 0.0),
        (Fraction(6), Fraction(2), 70, 92, 0.0),
    ]
    bass_notes = [(Fraction(2 + i), Fraction(1), p, 100, 0.0) for i, p in enumerate((46, 38, 41, 43, 46, 43, 41, 38))]
    mel_pcm, _ = _render_part(mel_notes, t120, frames, "horn", seed=601)
    bass_pcm, _ = _render_part(bass_notes, t120, frames, "bass", seed=602)
    trio_pcm = 0.55 * mel_pcm + 0.65 * bass_pcm

    bar1 = detect_tonal_bar1_frame(trio_pcm, SR, tempo_bpm=120.0, beat_phase_sec=0.0, origin_frame=0)
    assert bar1["skipped_beats"] == 2
    assert abs(bar1["bar1_frame"] / SR - 1.0) <= 0.03
    assert bar1["has_pickup"] is True
    assert Fraction(*bar1["pickup_qn"]) >= Fraction(3, 2)

    # 2. split_tonal_notes_to_parts: Lead skyline + Harmony (octave shadows suppressed) + Bass (+12 pre-attack merged!)
    raw_cands = [
        NoteCandidate(round(0.00 * SR), round(0.09 * SR), 50, 80, 0.50, 0.0, "mix", "test"),  # +12 pre-attack glitch
        NoteCandidate(round(0.09 * SR), round(0.45 * SR), 38, 95, 0.72, 0.0, "mix", "test"),  # true D2 bass
        NoteCandidate(round(0.00 * SR), round(0.45 * SR), 50, 75, 0.45, 0.0, "mix", "test"),  # +12 shadow of D2
        NoteCandidate(round(0.00 * SR), round(0.45 * SR), 62, 78, 0.65, 0.0, "mix", "test"),  # inner harmony D4
        NoteCandidate(round(0.00 * SR), round(0.45 * SR), 74, 92, 0.85, 0.0, "mix", "test"),  # lead melody D5
        NoteCandidate(round(0.00 * SR), round(0.45 * SR), 62, 70, 0.55, 0.0, "mix", "test"),  # -12 shadow of D5
        NoteCandidate(round(0.50 * SR), round(0.95 * SR), 41, 95, 0.75, 0.0, "mix", "test"),  # bass F2
        NoteCandidate(round(0.50 * SR), round(0.95 * SR), 60, 76, 0.68, 0.0, "mix", "test"),  # harmony C4 (non-shadow)
        NoteCandidate(round(0.50 * SR), round(0.95 * SR), 77, 94, 0.88, 0.0, "mix", "test"),  # lead F5
    ]
    split = split_tonal_notes_to_parts(raw_cands, SR)
    assert [n.midi_note for n in split["bass"]] == [38, 41]
    assert split["bass"][0].start_frame == 0  # merged pre-attack onset!
    assert [n.midi_note for n in split["lead"]] == [74, 77]
    assert [n.midi_note for n in split["harmony"]] == [60]  # both -12 lead & +12 bass shadows suppressed!

    # 3. Real-Book swing 8ths + pickup shift + strict single-voice monophony + MusicXML "Swing" direction
    sw_notes = [
        NoteCandidate(round(0.00 * SR), round(0.32 * SR), 70, 90, 0.85, 0.0, "lead", "test"),  # pickup (-0.33b before Bar 1)
        NoteCandidate(round(0.167 * SR), round(0.50 * SR), 73, 92, 0.90, 0.0, "lead", "test"),  # Bar 1 beat 1
        NoteCandidate(round(0.50 * SR), round(0.66 * SR), 70, 88, 0.84, 0.0, "lead", "test"),  # Bar 1 swung offbeat
        NoteCandidate(round(0.667 * SR), round(1.00 * SR), 74, 92, 0.91, 0.0, "lead", "test"),  # Bar 1 beat 2
    ]
    origin_f = round(0.167 * SR)
    q_rb, d_rb = quantize_notes_mdl(
        sw_notes,
        t120,
        SR,
        Fraction(9, 2),
        origin_frame=origin_f,
        onset_shift_qn=Fraction(1, 2),
        is_monophonic=True,
        grid_feel="swing",
        swing_notation="realbook_eighth",
    )
    assert d_rb["triplet_beats"] == 0
    assert [q.onset_qn for q in q_rb] == [Fraction(0), Fraction(1, 2), Fraction(1), Fraction(3, 2)]

    measures = [
        {"number": 0, "start_qn": Fraction(0), "duration_qn": Fraction(1, 2), "beats": 4, "beat_type": 4, "pickup": True},
        {"number": 1, "start_qn": Fraction(1, 2), "duration_qn": Fraction(4), "beats": 4, "beat_type": 4, "pickup": False},
    ]
    score = build_score_from_parts(
        title="Real Book Swing Test",
        producer="test",
        source_meta={"sha256": "0" * 64, "sample_rate": SR, "frames": frames},
        tempo_map=t120,
        measures=measures,
        key_signature={"fifths": -2, "mode": "major"},
        parts_spec=[{"id": "lead", "name": "Lead Melody", "clef": "treble", "midi_program": 66, "qnotes": q_rb}],
        swing_notation="realbook_eighth",
        provenance={"swing_feel": "swing_eighths"},
    )
    assert len(score["parts"][0]["voices"]) == 1  # strict single voice, zero floating rests!
    rb_dir = tmp_path / "rb_export"
    export_score_document(score, recording_id="rec-rb", output_dir=str(rb_dir))
    xml_txt = (rb_dir / "score.musicxml").read_text(encoding="utf-8")
    assert 'font-style="italic">Swing</words>' in xml_txt
    assert "<swing-type>eighth</swing-type>" in xml_txt
    assert "<time-modification>" not in xml_txt
    # Verify quantized MIDI swings offbeat 8th (rel 0.5 -> rel 2/3 = 1/2 + 1/6 = 2/3, plus pickup 1/2 = 7/6)!
    from pocket_music.aural_score_export import export_quantized_midi_bytes
    q_mid_bytes, q_ppq = export_quantized_midi_bytes(score)
    import io as _io
    q_mf = mido.MidiFile(file=_io.BytesIO(q_mid_bytes))
    on_ticks = []
    acc_t = 0
    for msg in q_mf.tracks[1]:
        acc_t += msg.time
        if msg.type == "note_on" and msg.velocity > 0:
            on_ticks.append(acc_t)
    # Note 0 at swung 8th pickup (1/6), Note 1 at Bar 1 beat 1 (1/2), Note 2 at swung offbeat (7/6), Note 3 at beat 2 (3/2)
    assert on_ticks == [round((1.0 / 6.0) * q_ppq), round(0.5 * q_ppq), round((7.0 / 6.0) * q_ppq), round(1.5 * q_ppq)]

    # 3b. Triplet-aware Real-Book swing: genuine 3-note triplet in Beat 2 after a half-beat pickup stays a 3:2 tuplet!
    sw_trip_notes = [
        NoteCandidate(round(0.00 * SR), round(0.16 * SR), 70, 90, 0.85, 0.0, "lead", "test"),  # pickup
        NoteCandidate(round(0.167 * SR), round(0.49 * SR), 73, 92, 0.90, 0.0, "lead", "test"),  # Beat 1 (swung 2-note)
        NoteCandidate(round(0.50 * SR), round(0.66 * SR), 70, 88, 0.84, 0.0, "lead", "test"),  # Beat 1 offbeat
        NoteCandidate(round(0.67 * SR), round(0.82 * SR), 73, 90, 0.88, 0.0, "lead", "test"),  # Beat 2 triplet 1 (0/3)
        NoteCandidate(round(0.835 * SR), round(0.99 * SR), 72, 86, 0.82, 0.0, "lead", "test"),  # Beat 2 triplet 2 (1/3)
        NoteCandidate(round(1.00 * SR), round(1.16 * SR), 73, 90, 0.88, 0.0, "lead", "test"),  # Beat 2 triplet 3 (2/3)
    ]
    q_rbt, d_rbt = quantize_notes_mdl(
        sw_trip_notes,
        t120,
        SR,
        Fraction(9, 2),
        origin_frame=origin_f,
        onset_shift_qn=Fraction(1, 2),
        is_monophonic=True,
        grid_feel="swing",
        swing_notation="realbook_eighth",
    )
    assert d_rbt["triplet_beats"] == 1
    assert any(q.tuplet == (3, 2) for q in q_rbt)
    score_rbt = build_score_from_parts(
        title="Real Book Swing Triplet Test",
        producer="test",
        source_meta={"sha256": "0" * 64, "sample_rate": SR, "frames": frames},
        tempo_map=t120,
        measures=measures,
        key_signature={"fifths": -2, "mode": "major"},
        parts_spec=[{"id": "lead", "name": "Lead Melody", "clef": "treble", "midi_program": 65, "qnotes": q_rbt}],
        swing_notation="realbook_eighth",
        provenance={"swing_feel": "swing_eighths"},
    )
    validate_score_document(score_rbt, {"sha256": "0" * 64, "sample_rate": SR, "frames": frames})

    # 3c. Viterbi octave unwrapping repairs isolated +/-12 octave jump on walking bass!
    from pocket_music.chalk_dsp import split_horn_section_voices, unwrap_monophonic_octaves_viterbi
    jumpy_bass = [
        NoteCandidate(round(0.0 * SR), round(0.45 * SR), 43, 90, 0.8, 0.0, "bass", "test"),  # G2
        NoteCandidate(round(0.5 * SR), round(0.95 * SR), 41, 90, 0.8, 0.0, "bass", "test"),  # F2
        NoteCandidate(round(1.0 * SR), round(1.45 * SR), 50, 90, 0.8, 0.0, "bass", "test"),  # D3 (+12 glitch!)
        NoteCandidate(round(1.5 * SR), round(1.95 * SR), 36, 90, 0.8, 0.0, "bass", "test"),  # C2
    ]
    unwrapped = unwrap_monophonic_octaves_viterbi(jumpy_bass, SR, role="bass")
    assert [n.midi_note for n in unwrapped] == [43, 41, 38, 36]

    # 3d. split_horn_section_voices: separates 2-horn trombone harmony cleanly & collapses solo sax +12 overtones!
    solo_sax_overtones = [
        NoteCandidate(round(i * 0.5 * SR), round((i * 0.5 + 0.4) * SR), p, 90, 0.72, 0.0, "sax", "test")
        for i, p in enumerate((61, 63, 64, 65, 66, 67))
    ] + [
        NoteCandidate(round(i * 0.5 * SR), round((i * 0.5 + 0.4) * SR), p + 12, 80, 0.45, 0.0, "sax", "test")
        for i, p in enumerate((61, 63, 64, 65, 66, 67))
    ]
    sax_parts = split_horn_section_voices(solo_sax_overtones, SR, instrument_family="saxophone", stem_id_prefix="sax")
    assert len(sax_parts) == 1
    assert [n.midi_note for n in sax_parts[0]["notes"]] == [61, 63, 64, 65, 66, 67]

    two_bones = []
    for i, (hi_p, lo_p) in enumerate(((60, 58), (63, 60), (65, 63), (62, 58), (63, 60))):
        two_bones.append(NoteCandidate(round(i * 0.5 * SR), round((i * 0.5 + 0.4) * SR), hi_p, 92, 0.65, 0.0, "tb", "test"))
        two_bones.append(NoteCandidate(round(i * 0.5 * SR), round((i * 0.5 + 0.4) * SR), lo_p, 88, 0.60, 0.0, "tb", "test"))
    bone_parts = split_horn_section_voices(two_bones, SR, instrument_family="trombone", stem_id_prefix="tb", max_voices=2)
    assert len(bone_parts) == 2
    assert bone_parts[0]["name"] == "Trombone 1" and bone_parts[0]["clef"] == "bass"
    assert bone_parts[1]["name"] == "Trombone 2" and bone_parts[1]["clef"] == "bass"
    assert [n.midi_note for n in bone_parts[0]["notes"]] == [60, 63, 65, 62, 63]
    assert [n.midi_note for n in bone_parts[1]["notes"]] == [58, 60, 63, 58, 60]

    # 4. End-to-end chalk_transcribe(..., tonal_focus=True) on synthesized trio WAV
    wav_p = tmp_path / "trio_tonal.wav"
    sf.write(wav_p, trio_pcm.astype(np.float32), SR, subtype="PCM_24")
    aural_p = str(tmp_path / "trio_tonal.aural")
    res = chalk_transcribe(
        output_path=aural_p,
        audio_path=str(wav_p),
        tempo_bpm=120.0,
        meter=[4, 4],
        tonal_focus=True,
    )
    assert res["available"] is True and res["aural_valid"] is True
    assert any(p["id"] == "bass" for p in res["parts"])
    assert any(p["id"] == "lead" for p in res["parts"])
    exp = chalk_export(path=aural_p, output_dir=str(tmp_path / "trio_exp"), export_quantized_midi=True)
    assert Path(exp["quantized_midi"]["path"]).is_file()


def test_chalk_aural_first_reconciliation_and_solo_horn_continuity(tmp_path):
    """Verify AURAL-first clock reconciliation, stem-vs-residual bleed gating, attack snapping,
    vibrato merging, solo-run Voice-1 continuity, and end-to-end aural_reconcile transcription."""
    from pocket_music.chalk_dsp import NoteCandidate, split_horn_section_voices
    from pocket_music.chalk_reconcile import (
        _merge_vibrato_same_pitch,
        _snap_onsets_to_aural_attacks,
        compute_stem_activity_mask,
        ensure_aural_store,
        reconcile_master_clock_with_aural,
    )

    # 1. Runtime-synthesized 120 BPM mix: bass+keys residual + solo horn entering at bar 2 (t = 2.0s),
    # plus a quiet coherent bleed copy of residual during bar 1 (t = 0.0..2.0s) in the horn stem.
    t120 = [(Fraction(0), Fraction(120))]
    frames = int(6.5 * SR)
    res_notes = [(Fraction(b), Fraction(1), 48 + (b % 4) * 2, 96, 0.0) for b in range(12)]
    horn_notes = [
        (Fraction(4), Fraction(1, 2), 62, 95, 0.0),
        (Fraction(9, 2), Fraction(1, 2), 64, 95, 0.0),
        (Fraction(5), Fraction(1, 2), 65, 95, 0.0),
        (Fraction(11, 2), Fraction(1, 2), 67, 95, 0.0),
        (Fraction(6), Fraction(1), 69, 98, 0.0),
        (Fraction(7), Fraction(1), 67, 95, 0.0),
        (Fraction(8), Fraction(1), 65, 95, 0.0),
        (Fraction(9), Fraction(1), 62, 95, 0.0),
    ]
    res_pcm, _ = _render_part(res_notes, t120, frames, "piano", seed=701)
    horn_pure, _ = _render_part(horn_notes, t120, frames, "horn", seed=702)
    mix_pcm = 0.55 * res_pcm + 0.65 * horn_pure
    # Inject -16 dB coherent bleed of residual during Bar 1 (0..2.0s) into the horn stem
    horn_bleed = horn_pure.copy()
    horn_bleed[: int(2.0 * SR)] += 0.14 * res_pcm[: int(2.0 * SR)]

    mix_wav = tmp_path / "mix.wav"
    horn_wav = tmp_path / "horn.wav"
    res_wav = tmp_path / "residual.wav"
    sf.write(mix_wav, mix_pcm.astype(np.float32), SR, subtype="PCM_24")
    sf.write(horn_wav, horn_bleed.astype(np.float32), SR, subtype="PCM_24")
    sf.write(res_wav, res_pcm.astype(np.float32), SR, subtype="PCM_24")

    work_dir = str(tmp_path / "aural_work")
    m_aural, created_m = ensure_aural_store(str(mix_wav), work_dir=work_dir, label="master", profile="dj_prep")
    h_aural, _ = ensure_aural_store(str(horn_wav), work_dir=work_dir, label="horn", profile="dj_prep")
    r_aural, _ = ensure_aural_store(str(res_wav), work_dir=work_dir, label="residual", profile="dj_prep")
    assert created_m is True

    # 2. Master AURAL clock locks cleanly to 120 BPM
    clock = reconcile_master_clock_with_aural(m_aural, mix_audio=mix_pcm, mix_sr=SR)
    assert abs(clock["tempo_bpm"] - 120.0) <= 1.0
    assert clock["master_aural_path"] == m_aural

    # 3. Stem vs residual activity mask suppresses coherent Bar-1 bleed while keeping Bar-2+ horn active
    act = compute_stem_activity_mask(
        horn_bleed, SR, stem_aural_path=h_aural, residual_audio=res_pcm, residual_aural_path=r_aural
    )
    assert act["bleed_suppressed_count"] >= 4
    bar1_active = sum(1 for w in act["windows"] if w["end_sec"] <= 1.8 and w["active"])
    bar2_active = sum(1 for w in act["windows"] if 2.1 <= w["start_sec"] <= 4.5 and w["active"])
    assert bar1_active == 0
    assert bar2_active >= 15

    # 4. Physical attack snapping pulls blurred onsets onto exact AURAL attack frames
    blurred = [
        NoteCandidate(round(0.528 * SR), round(0.95 * SR), 64, 90, 0.8, 0.0, "horn", "bp"),
        NoteCandidate(round(1.024 * SR), round(1.45 * SR), 67, 90, 0.8, 0.0, "horn", "bp"),
    ]
    snapped, n_snap = _snap_onsets_to_aural_attacks(
        blurred,
        SR,
        attack_times_sec=np.array([0.500, 1.000]),
        attack_strengths=np.array([0.45, 0.50]),
        master_clock={"tempo_bpm": 120.0, "origin_seconds": 0.0},
    )
    assert n_snap == 2
    assert abs(snapped[0].start_frame / SR - 0.500) <= 0.002
    assert abs(snapped[1].start_frame / SR - 1.000) <= 0.002

    # 5. Anti-vibrato merge collapses uncorroborated same-pitch splits but preserves real tongued attacks
    frag = [
        NoteCandidate(round(0.00 * SR), round(0.24 * SR), 65, 90, 0.8, 0.0, "horn", "yin"),
        NoteCandidate(round(0.25 * SR), round(0.48 * SR), 65, 88, 0.8, 0.0, "horn", "yin"),  # vibrato split (no attack)
        NoteCandidate(round(0.50 * SR), round(0.90 * SR), 65, 92, 0.8, 0.0, "horn", "yin"),  # real attack at 0.50s
    ]
    merged = _merge_vibrato_same_pitch(
        frag,
        SR,
        attack_times_sec=np.array([0.00, 0.50]),
        attack_strengths=np.array([0.50, 0.45]),
        bp_onsets_by_pitch={65: [0.00, 0.50]},
    )
    assert len(merged) == 2
    assert abs(merged[0].end_frame / SR - 0.48) <= 0.005
    assert abs(merged[1].start_frame / SR - 0.50) <= 0.005

    # 6. Solo-run Voice-1 continuity keeps a monophonic solo phrase on Trumpet 1 even after a 3-note chord section
    mixed_tpt = []
    # 6 bars of 3-note chords (E4+G4+B4) so n_voices=3
    for i in range(6):
        t0 = round(i * 0.5 * SR)
        t1 = round((i * 0.5 + 0.35) * SR)
        for p in (64, 67, 71):
            mixed_tpt.append(NoteCandidate(t0, t1, p, 85, 0.70, 0.0, "tpt", "bp"))
    # Followed by a solo rising melody (E4 -> F#4 -> A4 -> C#5 -> E5) after a clean rest!
    solo_pitches = [64, 66, 69, 73, 76]
    for k, p in enumerate(solo_pitches):
        t0 = round((4.0 + k * 0.25) * SR)
        t1 = round((4.0 + k * 0.25 + 0.22) * SR)
        mixed_tpt.append(NoteCandidate(t0, t1, p, 92, 0.85, 0.0, "tpt", "bp"))
    tpt_parts = split_horn_section_voices(mixed_tpt, SR, instrument_family="trumpet", stem_id_prefix="tpt", max_voices=3)
    assert len(tpt_parts) == 3
    v1_solo = [n.midi_note for n in tpt_parts[0]["notes"] if n.start_frame >= round(3.9 * SR)]
    v2_solo = [n.midi_note for n in tpt_parts[1]["notes"] if n.start_frame >= round(3.9 * SR)]
    v3_solo = [n.midi_note for n in tpt_parts[2]["notes"] if n.start_frame >= round(3.9 * SR)]
    assert v1_solo == solo_pitches
    assert v2_solo == [] and v3_solo == []

    # 7. End-to-end chalk_transcribe(..., horns_focus=True, aural_reconcile=True)
    out_aural = str(tmp_path / "horn_reconciled.aural")
    rec = chalk_transcribe(
        output_path=out_aural,
        audio_path=str(mix_wav),
        stems=[
            {
                "id": "tenor_sax",
                "name": "Tenor Sax",
                "path": str(horn_wav),
                "prompt": "tenor_sax",
                "instrument_family": "tenor_sax",
                "residual_path": str(res_wav),
                "origin_frame": 0,
                "kind": "separation_estimate",
            }
        ],
        horns_focus=True,
        aural_reconcile=True,
        aural_work_dir=work_dir,
        backend="deterministic",
    )
    assert rec["available"] is True and rec["aural_valid"] is True
    assert rec["aural_reconciliation"] is not None
    assert rec["aural_reconciliation"]["master_clock"]["tempo_bpm"] == 120.0
    assert rec["parts"][0]["name"] == "Tenor Sax"
    assert rec["parts"][0]["quantized_note_count"] >= 6


def test_chalk_reconcile_cache_identity_and_cropped_timeline(tmp_path):
    """Verify AURAL cache identity checks and cropped-passage timeline rebasing."""
    import pytest

    from pocket_music.chalk_reconcile import (
        ensure_aural_store,
        reconcile_stem_notes_with_aural,
    )
    from pocket_music.errors import PocketError

    # 1. Identity verification in ensure_aural_store (work_dir & explicit aural_path)
    t_short = np.arange(SR, dtype=np.float64) / SR
    wav_a = tmp_path / "stem_a.wav"
    wav_b = tmp_path / "stem_b.wav"
    sf.write(wav_a, (0.4 * np.sin(2.0 * np.pi * 440.0 * t_short)).astype(np.float32), SR, subtype="PCM_24")
    sf.write(wav_b, (0.4 * np.sin(2.0 * np.pi * 554.37 * t_short)).astype(np.float32), SR, subtype="PCM_24")

    cache_dir = str(tmp_path / "cache")
    a_store_1, created_1 = ensure_aural_store(str(wav_a), work_dir=cache_dir, label="horn", profile="dj_prep")
    assert created_1 is True
    a_store_2, created_2 = ensure_aural_store(str(wav_a), work_dir=cache_dir, label="horn", profile="dj_prep")
    assert created_2 is False
    assert a_store_2 == a_store_1

    # Different audio under the same label must not reuse wav_a's cached store
    b_store, created_b = ensure_aural_store(str(wav_b), work_dir=cache_dir, label="horn", profile="dj_prep")
    assert created_b is True
    assert b_store != a_store_1

    # Explicit aural_path pointing to a different recording must be refused
    with pytest.raises(PocketError):
        ensure_aural_store(str(wav_b), aural_path=a_store_1, profile="dj_prep")

    # 2. Cropped-passage timeline rebasing after a 2.0 s silent intro
    dur = 4.0
    n_samples = int(dur * SR)
    horn = np.zeros(n_samples, dtype=np.float64)
    pitches = [62, 64, 67, 69]  # D4, E4, G4, A4 at 120 BPM starting at t=2.0s
    for idx, midi_p in enumerate(pitches):
        t0 = 2.0 + idx * 0.5
        t1 = t0 + 0.42
        i0, i1 = round(t0 * SR), round(t1 * SR)
        tt = np.arange(i1 - i0, dtype=np.float64) / SR
        f0 = 440.0 * (2.0 ** ((midi_p - 69) / 12.0))
        env = np.minimum(1.0, tt / 0.015) * np.minimum(1.0, (tt[-1] - tt) / 0.02 + 1e-6)
        horn[i0:i1] += 0.42 * env * (
            np.sin(2.0 * np.pi * f0 * tt)
            + 0.45 * np.sin(2.0 * np.pi * 2.0 * f0 * tt)
            + 0.25 * np.sin(2.0 * np.pi * 3.0 * f0 * tt)
        )

    cropped_wav = tmp_path / "silent_intro_horn.wav"
    sf.write(cropped_wav, horn.astype(np.float32), SR, subtype="PCM_24")
    cropped_aural, _ = ensure_aural_store(str(cropped_wav), work_dir=cache_dir, label="cropped_horn", profile="dj_prep")

    crop_start = round(2.0 * SR)
    crop_end = round(4.0 * SR)
    rec = reconcile_stem_notes_with_aural(
        str(cropped_wav),
        stem_id="horn",
        prompt="tenor_sax",
        stem_aural_path=cropped_aural,
        master_clock={"tempo_bpm": 120.0, "origin_seconds": 0.0},
        backend="deterministic",
        max_voices=1,
        start_frame=crop_start,
        end_frame=crop_end,
    )
    act = rec["activity"]
    assert act["active_count"] >= 10
    assert all(0.0 <= w["start_sec"] <= w["end_sec"] <= 2.05 for w in act["windows"])
    all_notes = [n for p in rec["parts"] for n in p["notes"]]
    assert len(all_notes) >= 3
    assert all(n.start_frame >= round(1.9 * SR) and n.end_frame <= crop_end + round(0.1 * SR) for n in all_notes)


