# SPDX-License-Identifier: AGPL-3.0-only
"""Deterministic offline reference-audition synthesis for MIDI material (pocket.midi-reference-render/v1).

Produces honestly labeled reference-timbre float64 WAV renders (pocket.render-audio/v1)
using pure NumPy/SciPy synthesis — zero external binaries or SoundFonts, never
confused with exact-source PCM (pocket.practice-render/v1) or production DAW renders.
"""
from __future__ import annotations

import io
import math
import struct
from fractions import Fraction

import numpy as np
import soundfile as sf

from .artifact_store import (
    ArtifactHandle,
    _verify_handles,
    call_memo,
    canonical_bytes,
    per_call_verification,
    put_bytes,
    put_record,
    read_bytes,
    read_record,
    receipt,
    run_request,
)
from .audio_evidence import measure_audio
from .errors import PocketError
from .harmony_model import validate_attribution
from .material import load_material, qn, rational
from .practice_audio import MAX_OUTPUT_BYTES
from .time_maps import musical_time

RENDER_SCHEMA = "pocket.midi-reference-render/v1"
COMPARISON_SCHEMA = "pocket.midi-reference-comparison/v1"
AUDIO_SCHEMA = "pocket.render-audio/v1"
PROFILE = "deterministic-reference-synth/v1"
TIMBRE_PRESET = "epiano_rhodes_trio_v1"
SUPPORTED_RATES = (22050, 44100, 48000)


def _encode_double_wav(buf: np.ndarray, sample_rate: int) -> bytes:
    """Encode float64 PCM as deterministic IEEE-754 WAV without a timestamped PEAK chunk."""
    arr = np.ascontiguousarray(buf, dtype="<f8")
    frames, channels = arr.shape
    pcm = arr.tobytes()
    block_align = channels * 8
    byte_rate = sample_rate * block_align
    fmt_chunk = struct.pack("<4sIHHIIHH", b"fmt ", 16, 3, channels, sample_rate, byte_rate, block_align, 64)
    fact_chunk = struct.pack("<4sII", b"fact", 4, frames)
    data_chunk = struct.pack("<4sI", b"data", len(pcm)) + pcm
    riff_size = 4 + len(fmt_chunk) + len(fact_chunk) + len(data_chunk)
    return struct.pack("<4sI4s", b"RIFF", riff_size, b"WAVE") + fmt_chunk + fact_chunk + data_chunk


def _midi_to_hz(midi_note: int, cents_offset: float = 0.0) -> float:
    return 440.0 * (2.0 ** ((midi_note - 69.0 + cents_offset / 100.0) / 12.0))


def _tempo_steps(time_map: ArtifactHandle, store_root: str) -> list[tuple[Fraction, Fraction]]:
    rows = []
    offset = 0
    while True:
        page = musical_time("query", store_root, time_map=time_map, section="tempo", offset=offset, limit=256)
        rows.extend(page["rows"])
        if page["next_offset"] is None:
            break
        offset = page["next_offset"]
    if not rows:
        raise PocketError("time_map has no tempo steps", code="invalid_arguments")
    return [(rational(r["at_qn"]), rational(r["bpm"])) for r in rows]


def _qn_to_seconds(target_qn: Fraction, steps: list[tuple[Fraction, Fraction]]) -> float:
    """Integrate piecewise-constant tempo map from QN 0 to target_qn."""
    if target_qn < 0:
        raise PocketError("Reference render requires nonnegative arrangement_qn note times", code="invalid_arguments")
    sec = Fraction(0)
    for idx, (step_qn, bpm) in enumerate(steps):
        if target_qn <= step_qn:
            break
        next_qn = steps[idx + 1][0] if idx + 1 < len(steps) else target_qn
        seg_end = min(target_qn, next_qn)
        if seg_end > step_qn:
            sec += (seg_end - step_qn) * Fraction(60) / bpm
    return float(sec)


def _apply_cc64_sustain(notes: list[tuple[dict, Fraction, Fraction]], clip_events: list[dict], arr_origin: Fraction, steps: list[tuple[Fraction, Fraction]]) -> list[tuple[dict, float, float]]:
    """Simulate binary CC64 sustain pedal (>= 64 down) on clip-local events to extend note release times."""
    cc64_points: list[tuple[int, Fraction, bool]] = []
    for ev in clip_events:
        if ev.get("message_type") == "control_change" and len(ev.get("bytes", [])) == 3 and ev["bytes"][1] == 64:
            ch = (ev["bytes"][0] & 0x0F) + 1
            val = ev["bytes"][2]
            cc64_points.append((ch, rational(ev["time"]) + arr_origin, val >= 64))
    cc64_points.sort(key=lambda row: row[1])

    out: list[tuple[dict, float, float]] = []
    for note, n0, n1 in notes:
        ch = note["channel"]
        # Check if pedal is down at n1; if so, extend to the next pedal-up event on that channel
        pedal_down = False
        release_qn = n1
        for ev_ch, ev_qn, is_down in cc64_points:
            if ev_ch != ch:
                continue
            if ev_qn <= n1:
                pedal_down = is_down
            elif pedal_down and not is_down:
                release_qn = ev_qn
                pedal_down = False
                break
        out.append((note, _qn_to_seconds(n0, steps), _qn_to_seconds(release_qn, steps)))
    return out


def _synth_note(
    role: str | None,
    freq_hz: float,
    velocity: int,
    gate_sec: float,
    release_sec: float,
    rate: int,
) -> tuple[np.ndarray, float]:
    """Synthesize one deterministic mono voice waveform and return (samples, stereo_pan in [-1, 1])."""
    nyquist = 0.48 * rate
    if freq_hz >= nyquist or freq_hz <= 10.0:
        return np.zeros(0, dtype=np.float64), 0.0
    total_sec = gate_sec + release_sec
    n_samples = max(1, int(round(total_sec * rate)))
    gate_samples = max(1, min(n_samples, int(round(gate_sec * rate))))
    t = np.arange(n_samples, dtype=np.float64) / float(rate)
    vel_amp = (velocity / 127.0) ** 1.25

    if role == "bass":
        # Plucked upright-bass reference: warm fundamental + decaying 2nd/3rd harmonics
        wave = np.sin(2.0 * np.pi * freq_hz * t)
        if 2.0 * freq_hz < nyquist:
            wave += 0.35 * np.exp(-t / 0.25) * np.sin(2.0 * np.pi * 2.0 * freq_hz * t)
        if 3.0 * freq_hz < nyquist:
            wave += 0.14 * np.exp(-t / 0.12) * np.sin(2.0 * np.pi * 3.0 * freq_hz * t)
        att = max(1, int(round(0.008 * rate)))
        env = np.exp(-t / 0.90)
        pan = 0.0
        gain = 0.42
    elif role == "melody":
        # Clear sustained horn/flute-like lead tone centered for unmistakable melody audibility
        wave = np.sin(2.0 * np.pi * freq_hz * t)
        if 2.0 * freq_hz < nyquist:
            wave += 0.28 * np.sin(2.0 * np.pi * 2.0 * freq_hz * t)
        if 3.0 * freq_hz < nyquist:
            wave += 0.12 * np.sin(2.0 * np.pi * 3.0 * freq_hz * t)
        att = max(1, int(round(0.012 * rate)))
        env = np.ones(n_samples, dtype=np.float64)
        pan = 0.0
        gain = 0.36
    else:
        # Rhodes-like FM/additive electric piano for comping/harmony
        tine_hz = 7.0 * freq_hz
        mod_index = 0.55 * np.exp(-t / 0.045) if tine_hz < nyquist else 0.0
        if isinstance(mod_index, np.ndarray):
            wave = np.sin(2.0 * np.pi * freq_hz * t + mod_index * np.sin(2.0 * np.pi * tine_hz * t))
        else:
            wave = np.sin(2.0 * np.pi * freq_hz * t)
        if 2.0 * freq_hz < nyquist:
            wave += 0.18 * np.exp(-t / 0.60) * np.sin(2.0 * np.pi * 2.0 * freq_hz * t)
        if 3.0 * freq_hz < nyquist:
            wave += 0.06 * np.exp(-t / 0.22) * np.sin(2.0 * np.pi * 3.0 * freq_hz * t)
        att = max(1, int(round(0.004 * rate)))
        env = np.exp(-t / 1.65)
        # Subtle deterministic stereo spread by pitch register
        pan = float(np.clip((freq_hz - 330.0) / 900.0, -0.35, 0.35))
        gain = 0.24

    # Attack ramp
    att_n = min(att, n_samples)
    env[:att_n] *= np.linspace(0.0, 1.0, att_n, endpoint=False)
    # Release ramp after gate_samples
    rel_n = n_samples - gate_samples
    if rel_n > 0:
        env[gate_samples:] *= np.linspace(1.0, 0.0, rel_n, endpoint=True) ** 1.5
    return wave * env * (vel_amp * gain), pan


def _load_mix_source(mix_spec: dict, store_root: str, rate: int, channels: int) -> tuple[np.ndarray, dict]:
    """Load verified backing audio from pocket.audio-region-capture/v1 (<=20s) or pocket.practice-render/v1 (<=120s)."""
    if not isinstance(mix_spec, dict):
        raise PocketError("mix_source_region must be an object", code="invalid_arguments")
    handle = mix_spec.get("handle")
    if not isinstance(handle, dict) or handle.get("schema") != "pocket.artifact-handle/v1":
        raise PocketError("mix_source_region.handle must be a valid artifact handle", code="invalid_arguments")
    schema = handle.get("artifact_schema")
    if schema == "pocket.audio-region-capture/v1":
        rec = read_record(handle, store_root, schema)
        wav_bytes = read_bytes(rec["crop"], store_root)
        src_rate = rec["original"]["sample_rate"]
    elif schema == "pocket.practice-render/v1":
        rec = read_record(handle, store_root, schema)
        wav_bytes = read_bytes(rec["audio"], store_root)
        src_rate = rec["signal"]["sample_rate"]
    else:
        raise PocketError(
            "mix_source_region.handle must be pocket.audio-region-capture/v1 or pocket.practice-render/v1",
            code="unsupported_profile",
        )
    if src_rate != rate:
        raise PocketError(
            f"mix_source_region sample rate {src_rate} Hz disagrees with render sample_rate {rate} Hz; no silent resampling",
            code="source_mismatch",
            hint="Match midi_reference_render sample_rate to the backing audio's exact sample_rate.",
        )
    samples, decoded_rate = sf.read(io.BytesIO(wav_bytes), dtype="float64", always_2d=True)
    if decoded_rate != rate or not np.isfinite(samples).all():
        raise PocketError("Backing audio is corrupt or nonfinite", code="evidence_mismatch")
    if samples.shape[1] == 1 and channels == 2:
        samples = np.repeat(samples, 2, axis=1)
    elif samples.shape[1] != channels:
        raise PocketError(
            f"Backing audio channels ({samples.shape[1]}) incompatible with render channels ({channels})",
            code="unsupported_profile",
        )
    gain_db = mix_spec.get("source_gain_db", 0.0)
    if isinstance(gain_db, bool) or not isinstance(gain_db, (int, float)) or not math.isfinite(gain_db):
        raise PocketError("mix_source_region.source_gain_db must be finite numeric", code="invalid_arguments")
    origin_frame = mix_spec.get("origin_frame", 0)
    if isinstance(origin_frame, bool) or not isinstance(origin_frame, int) or origin_frame < 0:
        raise PocketError("mix_source_region.origin_frame must be a nonnegative integer", code="invalid_arguments")
    scaled = samples * (10.0 ** (float(gain_db) / 20.0))
    return scaled, {"handle": handle, "schema": schema, "origin_frame": origin_frame, "source_gain_db": float(gain_db)}


@call_memo("midi_reference_render")
def load_midi_reference_render(handle: ArtifactHandle, store_root: str) -> dict:
    """Verify a pocket.midi-reference-render/v1 artifact, its handles, and its DOUBLE WAV bytes."""
    _verify_handles(handle, store_root)
    record = read_record(handle, store_root, RENDER_SCHEMA)
    if record.get("processing", {}).get("profile") != PROFILE:
        raise PocketError("Unsupported reference render profile", code="unsupported_profile")
    load_material(record["material"], store_root)
    read_record(record["time_map"], store_root, "pocket.time-map/v1")
    wav_bytes = read_bytes(record["audio"], store_root)
    sig = record["signal"]
    plan = {
        "settings": {"sample_rate": sig["sample_rate"], "channels": sig["channels"]},
        "expected_frames": sig["frames"],
        "frame_tolerance": 0,
        "signal_expectation": "intentional_silence" if record.get("note_count_rendered", 0) == 0 else "music",
    }
    measured = measure_audio(io.BytesIO(wav_bytes), plan)
    if (
        measured["frames"] != sig["frames"]
        or measured["sample_rate"] != sig["sample_rate"]
        or measured["channels"] != sig["channels"]
        or measured["sample_peak"] != sig["sample_peak"]
        or measured["rms"] != sig["rms"]
    ):
        raise PocketError("Reference render signal metrics disagree with WAV bytes", code="evidence_mismatch")
    return record


@per_call_verification
def midi_reference_render(
    store_root: str,
    request_id: str,
    material: ArtifactHandle,
    time_map: ArtifactHandle,
    sample_rate: int = 48000,
    channels: int = 2,
    headroom_gain_db: float = -12.0,
    sustain_policy: str = "ignore_cc64",
    release_tail_ms: float = 180.0,
    origin_arrangement_qn: dict | int | None = None,
    mix_source_region: dict | None = None,
    label: str | None = None,
) -> dict:
    """Render a pocket.material/v1 artifact to deterministic reference-timbre float64 WAV audio."""
    if sample_rate not in SUPPORTED_RATES:
        raise PocketError(f"sample_rate must be one of {SUPPORTED_RATES}", code="unsupported_profile")
    if channels not in (1, 2):
        raise PocketError("channels must be 1 (mono) or 2 (stereo)", code="unsupported_profile")
    if isinstance(headroom_gain_db, bool) or not isinstance(headroom_gain_db, (int, float)) or not math.isfinite(headroom_gain_db):
        raise PocketError("headroom_gain_db must be a finite number", code="invalid_arguments")
    if sustain_policy not in ("ignore_cc64", "interpret_cc64"):
        raise PocketError("sustain_policy must be 'ignore_cc64' or 'interpret_cc64'", code="invalid_arguments")
    if isinstance(release_tail_ms, bool) or not isinstance(release_tail_ms, (int, float)) or not (10.0 <= release_tail_ms <= 2000.0):
        raise PocketError("release_tail_ms must lie in [10.0, 2000.0]", code="invalid_arguments")

    inputs = {
        "material": material,
        "time_map": time_map,
        "sample_rate": sample_rate,
        "channels": channels,
        "headroom_gain_db": float(headroom_gain_db),
        "sustain_policy": sustain_policy,
        "release_tail_ms": float(release_tail_ms),
        "origin_arrangement_qn": origin_arrangement_qn,
        "mix_source_region": mix_source_region,
        "label": label,
    }

    def work():
        mat = load_material(material, store_root)
        read_record(time_map, store_root, "pocket.time-map/v1")
        steps = _tempo_steps(time_map, store_root)
        release_sec = float(release_tail_ms) / 1000.0

        note_by_id = {n["id"]: n for n in mat["notes"]}
        event_by_id = {e["id"]: e for e in mat["events"]}
        scheduled: list[tuple[dict, float, float]] = []
        max_sec = 0.0

        for clip in mat["clips"]:
            origin = clip["origin"]
            if origin.get("space") == "arrangement_qn":
                arr_origin = rational(origin)
            else:
                if origin_arrangement_qn is None:
                    raise PocketError(
                        f"Clip {clip['id']} uses phrase_qn; supply origin_arrangement_qn for reference render",
                        code="invalid_arguments",
                        hint="Pass origin_arrangement_qn to align phrase_qn clips with time_map arrangement_qn.",
                    )
                arr_origin = rational(origin_arrangement_qn, "origin_arrangement_qn")
            clip_end_sec = _qn_to_seconds(arr_origin + rational(clip["length_qn"]), steps)
            max_sec = max(max_sec, clip_end_sec)

            clip_notes = []
            for nid in clip["note_ids"]:
                n = note_by_id[nid]
                if n["mute"]:
                    continue
                n0 = arr_origin + rational(n["onset"])
                n1 = n0 + rational(n["duration_qn"])
                clip_notes.append((n, n0, n1))

            if sustain_policy == "interpret_cc64":
                clip_ev = [event_by_id[eid] for eid in clip["event_ids"]]
                timed = _apply_cc64_sustain(clip_notes, clip_ev, arr_origin, steps)
            else:
                timed = [(n, _qn_to_seconds(n0, steps), _qn_to_seconds(n1, steps)) for n, n0, n1 in clip_notes]
            scheduled.extend(timed)

        for _, t0, t1 in scheduled:
            max_sec = max(max_sec, t1 + release_sec)

        total_frames = max(1, int(math.ceil(max_sec * sample_rate)))

        mix_samples = None
        mix_meta = None
        if mix_source_region is not None:
            mix_samples, mix_meta = _load_mix_source(mix_source_region, store_root, sample_rate, channels)
            total_frames = max(total_frames, mix_meta["origin_frame"] + len(mix_samples))

        if total_frames > 120 * sample_rate or total_frames * channels * 8 + 128 > MAX_OUTPUT_BYTES:
            raise PocketError(
                f"Reference render ({total_frames / sample_rate:.2f} s, {total_frames * channels * 8 / (1024 * 1024):.2f} MiB) "
                "exceeds the 120 s / 64 MiB DOUBLE cap",
                code="unsupported_profile",
                hint="Render a shorter span, use channels=1 (mono), or lower sample_rate to stay within 64 MiB.",
            )

        buf = np.zeros((total_frames, channels), dtype=np.float64)
        headroom_linear = 10.0 ** (float(headroom_gain_db) / 20.0)

        for note, t0, t1 in scheduled:
            freq = _midi_to_hz(note["pitch"]["midi_note"], note["pitch"].get("cents_offset", 0.0))
            wave, pan = _synth_note(
                note["role_ref"],
                freq,
                note["velocity"]["value"],
                max(0.005, t1 - t0),
                release_sec,
                sample_rate,
            )
            if len(wave) == 0:
                continue
            wave = wave * headroom_linear
            start_idx = int(round(t0 * sample_rate))
            end_idx = min(total_frames, start_idx + len(wave))
            seg = wave[: end_idx - start_idx]
            if channels == 1:
                buf[start_idx:end_idx, 0] += seg
            else:
                left_g = math.cos((pan + 1.0) * math.pi / 4.0)
                right_g = math.sin((pan + 1.0) * math.pi / 4.0)
                buf[start_idx:end_idx, 0] += seg * left_g
                buf[start_idx:end_idx, 1] += seg * right_g

        if mix_samples is not None and mix_meta is not None:
            o0 = mix_meta["origin_frame"]
            o1 = o0 + len(mix_samples)
            buf[o0:o1] += mix_samples

        if not np.isfinite(buf).all():
            raise PocketError("Reference render produced nonfinite samples", code="invalid_arguments")
        peak_raw = float(np.max(np.abs(buf))) if buf.size else 0.0
        if peak_raw >= 1.0:
            raise PocketError(
                f"Reference render peak {peak_raw:.4f} >= 1.0; no silent clipping or normalization",
                code="invalid_arguments",
                hint="Peak amplitude >= 1.0; lower headroom_gain_db (default -12.0 dB) to prevent reference-synth clipping.",
            )

        wav_bytes = _encode_double_wav(buf, sample_rate)
        plan = {
            "settings": {"sample_rate": sample_rate, "channels": channels},
            "expected_frames": total_frames,
            "frame_tolerance": 0,
            "signal_expectation": "intentional_silence" if len(scheduled) == 0 and mix_samples is None else "music",
        }
        signal = {
            **measure_audio(io.BytesIO(wav_bytes), plan),
            "duration_seconds": round(total_frames / float(sample_rate), 6),
        }
        audio_handle = put_bytes(wav_bytes, store_root, "reference.wav", AUDIO_SCHEMA)
        processing = {
            "profile": PROFILE,
            "timbre_preset": TIMBRE_PRESET,
            "production_audio": False,
            "exact_source_pcm": False,
            "normalization": False,
            "limiting": False,
            "mixing": mix_samples is not None,
            "headroom_gain_db": float(headroom_gain_db),
            "sustain_policy": sustain_policy,
            "release_tail_ms": float(release_tail_ms),
            "sample_rate": sample_rate,
            "channels": channels,
            "output_subtype": "DOUBLE",
        }
        record = {
            "schema": RENDER_SCHEMA,
            "label": label or mat["material_id"],
            "material": material,
            "time_map": time_map,
            "audio": audio_handle,
            "signal": signal,
            "processing": processing,
            "mix_source_region": mix_meta,
            "note_count_rendered": len(scheduled),
            "mappings": [],
            "context": None,
        }
        render_handle = put_record(record, store_root)
        return receipt(
            artifacts={"render": render_handle, "audio": audio_handle},
            coverage={
                "profile": PROFILE,
                "production_audio": False,
                "exact_source_pcm": False,
                "human_listening": "not_performed",
            },
            signal=signal,
            note_count_rendered=len(scheduled),
        )

    return run_request(store_root, request_id, "midi_reference_render", inputs, work)


@call_memo("midi_reference_comparison")
def load_midi_reference_comparison(handle: ArtifactHandle, store_root: str) -> tuple[dict, list[dict]]:
    _verify_handles(handle, store_root)
    record = read_record(handle, store_root, COMPARISON_SCHEMA)
    renders = [load_midi_reference_render(record["baseline"], store_root)]
    for var_h in record["variants"]:
        renders.append(load_midi_reference_render(var_h, store_root))
    return record, renders


@per_call_verification
def midi_reference_compare(
    store_root: str,
    request_id: str,
    question: str,
    baseline_render: ArtifactHandle,
    candidate_renders: list[ArtifactHandle],
    attribution: dict,
    progression_diff_summary: dict | None = None,
) -> dict:
    """Bind a baseline and 1..6 candidate pocket.midi-reference-render/v1 handles for A/B listening review."""
    if not isinstance(question, str) or not question.strip() or len(question) > 512:
        raise PocketError("question must be nonempty text within 512 chars", code="invalid_arguments")
    if not isinstance(candidate_renders, list) or not (1 <= len(candidate_renders) <= 6):
        raise PocketError("candidate_renders must contain 1..6 reference render handles", code="invalid_arguments")
    attr = validate_attribution(attribution)

    inputs = {
        "question": question,
        "baseline_render": baseline_render,
        "candidate_renders": candidate_renders,
        "attribution": attr,
        "progression_diff_summary": progression_diff_summary,
    }

    def work():
        base_rec = load_midi_reference_render(baseline_render, store_root)
        var_recs = [load_midi_reference_render(h, store_root) for h in candidate_renders]
        all_recs = [base_rec, *var_recs]
        ready = all(r["signal"]["usable_for_expectation"] for r in all_recs)
        record = {
            "schema": COMPARISON_SCHEMA,
            "baseline": baseline_render,
            "variants": candidate_renders,
            "question": question,
            "attribution": attr,
            "progression_diff_summary": progression_diff_summary,
            "signal_ready": ready,
            "listening": "not_reviewed",
            "musical_verdict": None,
        }
        comp_handle = put_record(record, store_root)
        return receipt(
            artifacts={"comparison": comp_handle},
            coverage={
                "profile": PROFILE,
                "signal_ready": ready,
                "provider_playback": False,
                "human_listening": "not_performed",
            },
            variant_count=len(candidate_renders),
        )

    return run_request(store_root, request_id, "midi_reference_compare", inputs, work)
