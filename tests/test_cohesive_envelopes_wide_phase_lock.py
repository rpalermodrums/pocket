# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for cohesive zero-hole transition envelopes, opener filter bloom,
studio-grid Bar-1 locking, and wide half-beat overlap phase solving.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from scipy.signal import butter, sosfilt

from pocket_music.errors import PocketError
from pocket_music.set_audition import _apply_4band_slot_envelopes, set_audition_plan
from pocket_music.set_build_als import (
    lock_slot_studio_grid,
    set_build_als,
    solve_all_overlap_phases,
)
from tests.e2e_synth_helpers import write_minimal_template_als


def _write_drum_wav(
    path: Path,
    *,
    bpm: float = 120.0,
    duration_s: float = 20.0,
    offset_s: float = 0.0,
    sr: int = 24000,
    add_pad: bool = False,
) -> Path:
    """Synthesize a crisp kick + backbeat snare/hat drum track with an optional start offset."""
    n = round(duration_s * sr)
    sig = np.zeros(n, dtype=np.float64)

    k_len = round(0.085 * sr)
    kt = np.arange(k_len, dtype=np.float64) / sr
    freq_env = 58.0 + 95.0 * np.exp(-kt / 0.014)
    kick = 0.72 * np.sin(2.0 * math.pi * np.cumsum(freq_env) / sr) * np.exp(-kt / 0.028)

    s_len = round(0.065 * sr)
    st = np.arange(s_len, dtype=np.float64) / sr
    rng = np.random.default_rng(104729)
    snare = (0.34 * np.sin(2.0 * math.pi * 1950.0 * st) + 0.24 * rng.standard_normal(s_len)) * np.exp(-st / 0.016)

    h_len = round(0.024 * sr)
    ht = np.arange(h_len, dtype=np.float64) / sr
    hat = 0.22 * np.sin(2.0 * math.pi * 4200.0 * ht) * np.exp(-ht / 0.007)

    spb = 60.0 / bpm
    b_start = math.floor(-offset_s / spb) - 1
    b_end = math.ceil((duration_s - offset_s) / spb) + 1
    for b in range(b_start, b_end):
        t_b = offset_s + b * spb
        pos = round(t_b * sr)
        if 0 <= pos and pos + k_len <= n:
            # Stronger Bar-1 downbeat kick so 4-beat bar parity is unambiguous
            amp = 1.0 if (b % 4 == 0) else 0.72
            sig[pos : pos + k_len] += amp * kick
        if b % 4 in (1, 3) and 0 <= pos and pos + s_len <= n:
            sig[pos : pos + s_len] += snare
        for sub in (0.5,):
            hp = round((t_b + sub * spb) * sr)
            if 0 <= hp and hp + h_len <= n:
                sig[hp : hp + h_len] += hat

    if add_pad:
        t = np.arange(n, dtype=np.float64) / sr
        sig += 0.16 * np.sin(2.0 * math.pi * 72.0 * t) + 0.14 * np.sin(2.0 * math.pi * 440.0 * t)
        sig += 0.10 * np.sin(2.0 * math.pi * 2200.0 * t)

    stereo = np.column_stack([sig, sig])
    sf.write(str(path), np.clip(stereo, -0.95, 0.95), sr, subtype="PCM_24")
    return path


def _write_silence_wav(path: Path, *, duration_s: float = 16.0, sr: int = 24000) -> Path:
    sf.write(str(path), np.zeros((round(duration_s * sr), 2), dtype=np.float64), sr, subtype="PCM_24")
    return path


def _band_rms(mono: np.ndarray, sr: int, lo_hz: float, hi_hz: float) -> float:
    sos = butter(4, [lo_hz, hi_hz], btype="bandpass", fs=sr, output="sos")
    filt = sosfilt(sos, mono)
    return float(np.sqrt(np.mean(filt * filt) + 1e-24))


def test_lock_slot_studio_grid_snaps_half_beat_offset_and_respects_exempt_flags(tmp_path: Path):
    """lock_slot_studio_grid anchors a half-beat-shifted drum track to Bar-1 with constant-BPM markers."""
    sr = 24000
    bpm = 131.0
    spb = 60.0 / bpm
    bar_s = 4.0 * spb
    offset_s = 0.220  # ~half a beat at 131 BPM (1 beat = 458.0 ms)
    wav = _write_drum_wav(tmp_path / "drums_131.wav", bpm=bpm, duration_s=18.0, offset_s=offset_s, sr=sr)

    slot = {
        "deck": "A",
        "label": "Studio 131",
        "source_path": str(wav),
        "source_start_sec": 0.0,
        "native_bpm": bpm,
        "duration_beats": 32.0,
    }
    locked = lock_slot_studio_grid(slot, true_bpm=bpm)
    assert locked["studio_grid_locked"] is True
    assert isinstance(locked.get("warp_markers"), list) and len(locked["warp_markers"]) >= 4

    # Verify constant-BPM warp markers (zero internal drift across 4-beat steps)
    wms = locked["warp_markers"]
    step_dt = [wms[k + 1][0] - wms[k][0] for k in range(len(wms) - 2)]
    step_db = [wms[k + 1][1] - wms[k][1] for k in range(len(wms) - 2)]
    implied_spb = [dt / db for dt, db in zip(step_dt, step_db, strict=True)]
    assert max(abs(x - spb) for x in implied_spb) < 1e-5

    # Verify source_start_sec lands on an exact Bar-1 kick transient (offset_s + k * bar_s)
    st = float(locked["source_start_sec"])
    rem_bar = abs(((st - offset_s + 0.5 * bar_s) % bar_s) - 0.5 * bar_s)
    assert rem_bar <= 0.012, f"Expected Bar-1 transient lock within 12 ms, got residual {rem_bar * 1000:.2f} ms"

    # Exempt flags leave the slot completely untouched
    free_slot = {**slot, "free_time_unwarped": True}
    assert lock_slot_studio_grid(free_slot) == free_slot
    dub_slot = {**slot, "pre_locked_dubplate": True}
    assert lock_slot_studio_grid(dub_slot) == dub_slot


@pytest.mark.parametrize("offset_ms", [210.0, -190.0])
def test_wide_half_beat_pass_locks_positive_and_negative_offsets_on_zero_start_exact_length_clips(
    tmp_path: Path, offset_ms: float
):
    """wide_half_beat_pass=True locks ±half-beat offsets on 0.0s-start exact-length clips while default False stays strict."""
    sr = 24000
    bpm = 120.0
    # Track A: 24s (48 beats), Track B: exact 16.0s (32 beats) starting at 0.0s with ±~200 ms offset
    wav_a = _write_drum_wav(tmp_path / "track_a.wav", bpm=bpm, duration_s=24.0, offset_s=0.0, sr=sr)
    wav_b = _write_drum_wav(
        tmp_path / f"track_b_{int(offset_ms)}.wav",
        bpm=bpm,
        duration_s=16.0,
        offset_s=offset_ms / 1000.0,
        sr=sr,
    )
    base_slots = [
        {
            "deck": "A",
            "label": "Deck A",
            "source_path": str(wav_a),
            "source_start_sec": 0.0,
            "native_bpm": bpm,
            "duration_beats": 40.0,
            "overlap_from_prev": 0.0,
            "transition_mode": "rotary_groove_blend",
        },
        {
            "deck": "B",
            "label": "Deck B Shifted",
            "source_path": str(wav_b),
            "source_start_sec": 0.0,
            "native_bpm": bpm,
            "duration_beats": 32.0,
            "overlap_from_prev": 16.0,
            "transition_mode": "rotary_groove_blend",
        },
    ]

    # Default wide_half_beat_pass=False preserves strict subdivision-safe guard
    if offset_ms > 0:
        strict_res = solve_all_overlap_phases(base_slots, tempo_bpm=bpm, wide_half_beat_pass=False)
        assert not (
            strict_res[1]["overlap_phase_verified"]
            and abs(float(strict_res[1]["post_shift_lag_ms"])) <= 15.0
            and abs(float(strict_res[1]["source_start_sec"])) >= 0.15
        )

    # wide_half_beat_pass=True resolves both positive and negative half-beat offsets cleanly
    wide_res = solve_all_overlap_phases(base_slots, tempo_bpm=bpm, wide_half_beat_pass=True)
    sl_b = wide_res[1]
    assert sl_b["overlap_phase_verified"] is True, f"Failed to verify wide pass for {offset_ms} ms: {sl_b}"
    assert abs(float(sl_b["post_shift_lag_ms"])) <= 15.0
    assert abs(float(sl_b["lag_1_ms"])) <= 15.0
    assert abs(float(sl_b["lag_2_ms"])) <= 15.0
    assert abs(float(sl_b["pre_shift_lag_ms"])) >= 140.0

    wms = sl_b["warp_markers"]
    assert all(wms[k][0] < wms[k + 1][0] and wms[k][1] < wms[k + 1][1] for k in range(len(wms) - 1))
    assert wms[0][0] >= 0.0
    assert wms[-1][0] <= 16.0


@pytest.mark.parametrize(
    "style",
    ["melodic_cadence_handoff", "isolator_dub_wash", "subdivision_pivot", "rotary_groove_blend"],
)
def test_cohesive_envelope_profile_eliminates_mid_transition_silence_holes(style: str):
    """envelope_profile='cohesive' maintains a continuous combined A+B energy floor across all 4-band overlap styles."""
    sr = 24000
    ov_beats = 16.0
    dur_s = 8.0  # 16 beats @ 120 BPM
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    b_sub = np.linspace(0.0, ov_beats, n, endpoint=False)

    # Broadband steady stereo signal covering sub (70 Hz), body (220 Hz), harm (750 Hz), tops (4200 Hz)
    sig_a = (
        0.26 * np.sin(2.0 * math.pi * 70.0 * t)
        + 0.24 * np.sin(2.0 * math.pi * 220.0 * t)
        + 0.26 * np.sin(2.0 * math.pi * 750.0 * t)
        + 0.20 * np.sin(2.0 * math.pi * 4200.0 * t)
    )
    sig_b = (
        0.26 * np.sin(2.0 * math.pi * 74.0 * t + 0.7)
        + 0.24 * np.sin(2.0 * math.pi * 233.0 * t + 1.1)
        + 0.26 * np.sin(2.0 * math.pi * 810.0 * t + 1.7)
        + 0.20 * np.sin(2.0 * math.pi * 4500.0 * t + 2.3)
    )
    pcm_a = np.column_stack([sig_a, sig_a])
    pcm_b = np.column_stack([sig_b, sig_b])
    solo_rms = float(np.sqrt(np.mean((pcm_a * 0.85) ** 2)))

    out_a = _apply_4band_slot_envelopes(
        pcm_a, b_sub, -16.0, ov_beats, None, 0.0, 0.0, style, ov_beats, 8.0, 0.0, sr, envelope_profile="cohesive"
    )
    in_b = _apply_4band_slot_envelopes(
        pcm_b, b_sub, 0.0, 32.0, style, ov_beats, 8.0, None, 0.0, 0.0, 0.0, sr, envelope_profile="cohesive"
    )
    combined = out_a + in_b

    # Measure RMS in 16 half-second slices across the entire overlap
    slice_len = n // 16
    bin_rms = [
        float(np.sqrt(np.mean(combined[k * slice_len : (k + 1) * slice_len] ** 2) + 1e-18))
        for k in range(16)
    ]
    min_rel_db = 20.0 * math.log10(min(bin_rms) / solo_rms)
    assert min_rel_db >= -7.5, f"{style} cohesive profile dipped to {min_rel_db:.2f} dB vs solo floor"

    with pytest.raises(PocketError, match="Unsupported envelope_profile"):
        _apply_4band_slot_envelopes(pcm_a, b_sub, 0.0, ov_beats, None, 0.0, 0.0, style, ov_beats, 8.0, 0.0, sr, envelope_profile="bogus")


def test_e2e_cohesive_set_build_studio_grid_opener_bloom_and_preview_full_parity(tmp_path: Path):
    """End-to-end cohesive set_build_als + set_audition_plan: studio_grid_lock, opener bloom, and preview/full wet-tail parity."""
    sr = 24000
    bpm = 120.0
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    wav_0 = _write_drum_wav(tmp_path / "slot0.wav", bpm=bpm, duration_s=28.0, offset_s=0.180, sr=sr, add_pad=True)
    wav_1 = _write_drum_wav(tmp_path / "slot1.wav", bpm=bpm, duration_s=28.0, offset_s=0.0, sr=sr, add_pad=True)
    wav_2_silent = _write_silence_wav(tmp_path / "slot2_silent.wav", duration_s=20.0, sr=sr)

    slots = [
        {
            "deck": "A",
            "label": "Opener",
            "source_path": str(wav_0),
            "source_start_sec": 0.0,
            "native_bpm": bpm,
            "duration_beats": 32.0,
            "overlap_from_prev": 0.0,
            "transition_mode": "rotary_groove_blend",
        },
        {
            "deck": "B",
            "label": "Cadence Deck",
            "source_path": str(wav_1),
            "source_start_sec": 0.0,
            "native_bpm": bpm,
            "duration_beats": 32.0,
            "overlap_from_prev": 16.0,
            "swap_beats": 8.0,
            "transition_mode": "melodic_cadence_handoff",
        },
        {
            "deck": "A",
            "label": "Breath Listener",
            "source_path": str(wav_2_silent),
            "source_start_sec": 0.0,
            "native_bpm": bpm,
            "duration_beats": 24.0,
            "overlap_from_prev": 0.0,
            "transition_mode": "chapter_breath",
            "free_time_unwarped": True,
        },
    ]

    # Validation guards on invalid parameters
    base_kw = {"template_als_path": str(tpl), "project_name": "Bad", "slots": slots, "tempo_bpm": bpm}
    with pytest.raises(PocketError, match="Unsupported envelope_profile"):
        set_build_als(output_dir=str(tmp_path / "bad_prof"), envelope_profile="invalid", **base_kw)
    with pytest.raises(PocketError, match="opener_filter_bloom_beats"):
        set_build_als(output_dir=str(tmp_path / "bad_bloom"), opener_filter_bloom_beats=-2.0, **base_kw)
    with pytest.raises(PocketError, match="studio_grid_lock"):
        set_build_als(output_dir=str(tmp_path / "bad_grid"), studio_grid_lock="yes", **base_kw)  # type: ignore[arg-type]

    build_dir = tmp_path / "build"
    receipt = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(build_dir),
        project_name="CohesiveTest",
        slots=slots,
        tempo_bpm=bpm,
        metric_mod_indices=[2],
        studio_grid_lock=True,
        envelope_profile="cohesive",
        opener_filter_bloom_beats=8.0,
        strict_energy_floor=False,
    )
    manifest_path = build_dir / "build_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert receipt["envelope_profile"] == "cohesive"
    assert manifest["studio_grid_lock"] is True
    assert manifest["envelope_profile"] == "cohesive"
    assert manifest["opener_filter_bloom_beats"] == 8.0
    assert manifest["slots"][0]["studio_grid_locked"] is True
    assert manifest["slots"][1]["studio_grid_locked"] is True
    assert manifest["slots"][2].get("free_time_unwarped") is True
    assert manifest["slots"][2].get("studio_grid_locked") is None

    aud_dir = tmp_path / "audition"
    plan = set_audition_plan(
        build_manifest_path=str(manifest_path),
        output_dir=str(aud_dir),
        render_rough_preview=True,
        render_full_set=True,
        dsp_profile="catmull_rom_cubic/v1",
    )
    assert plan["envelope_profile"] == "cohesive"

    # Full-set render assertions
    assert plan.get("full_set_render_path") is not None
    fx_kinds = {ev["kind"] for ev in plan.get("dub_fx_events", [])}
    assert "cohesive_cadence_tail" in fx_kinds
    assert "cohesive_chapter_breath_tail" in fx_kinds

    full_pcm, full_sr = sf.read(plan["full_set_render_path"], dtype="float64", always_2d=True)
    full_mono = np.mean(full_pcm, axis=1)

    # Opener filter bloom: sub (<180 Hz) in opening beats 0..2 is attenuated >= 10 dB vs body beats 10..14
    sub_open = _band_rms(full_mono[int(0.1 * full_sr) : int(1.0 * full_sr)], full_sr, 40.0, 170.0)
    sub_body = _band_rms(full_mono[int(5.0 * full_sr) : int(7.0 * full_sr)], full_sr, 40.0, 170.0)
    bloom_atten_db = 20.0 * math.log10((sub_body + 1e-12) / (sub_open + 1e-12))
    assert bloom_atten_db >= 10.0, f"Expected opener sub bloom >= 10 dB, got {bloom_atten_db:.2f} dB"

    # Chapter breath boundary is at beat 48.0 (24.0 s @ 120 BPM); Slot 2 is silent so energy past 24.3s is pure wet exhale
    tail_full = full_mono[int(24.3 * full_sr) : int(26.5 * full_sr)]
    tail_full_db = 20.0 * math.log10(float(np.sqrt(np.mean(tail_full**2) + 1e-18)))
    assert tail_full_db > -45.0, f"Expected full-set cohesive chapter_breath wet tail > -45 dBFS, got {tail_full_db:.2f}"

    # Preview/full-set parity: rough preview for transition 2 (chapter_breath) must also carry audible wet exhale tail
    handoff_doc = json.loads(Path(plan["handoff_batch_manifest_path"]).read_text(encoding="utf-8"))
    prev_pcm, prev_sr = sf.read(handoff_doc["master"]["path"], dtype="float64", always_2d=True)
    prev_mono = np.mean(prev_pcm, axis=1)
    cut_frame = int(handoff_doc["cues"][1]["frame"])
    tail_prev = prev_mono[cut_frame + int(0.3 * prev_sr) : cut_frame + int(2.5 * prev_sr)]
    tail_prev_db = 20.0 * math.log10(float(np.sqrt(np.mean(tail_prev**2) + 1e-18)))
    assert tail_prev_db > -45.0, f"Expected rough preview chapter_breath wet tail > -45 dBFS, got {tail_prev_db:.2f}"


def test_cohesive_chapter_breath_preserves_opposite_side_sculpt_hpf_and_fade_in(tmp_path: Path):
    """Under envelope_profile='cohesive', a slot entering via sculpt and exiting via chapter_breath keeps its sculpt pre-swap HPF and fade-in."""
    sr = 24000
    bpm = 120.0
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    wav_silent = _write_silence_wav(tmp_path / "silent.wav", duration_s=24.0, sr=sr)

    # Slot 1 has strong 70 Hz sub + 800 Hz mid so we can measure sculpt pre-swap HPF (240 Hz) and fade-in directly
    n = round(24.0 * sr)
    t = np.arange(n, dtype=np.float64) / sr
    sig_b = 0.48 * np.sin(2.0 * math.pi * 70.0 * t) + 0.30 * np.sin(2.0 * math.pi * 800.0 * t)
    wav_b = tmp_path / "slot1_sub_mid.wav"
    sf.write(str(wav_b), np.column_stack([sig_b, sig_b]), sr, subtype="PCM_24")

    slots = [
        {
            "deck": "A",
            "label": "Silent Opener",
            "source_path": str(wav_silent),
            "source_start_sec": 0.0,
            "native_bpm": bpm,
            "duration_beats": 32.0,
            "overlap_from_prev": 0.0,
            "transition_mode": "sculpt",
        },
        {
            "deck": "B",
            "label": "Sculpt-In Chapter-Out",
            "source_path": str(wav_b),
            "source_start_sec": 0.0,
            "native_bpm": bpm,
            "duration_beats": 32.0,
            "overlap_from_prev": 16.0,
            "swap_beats": 8.0,
            "fade_in_beats": 8.0,
            "transition_mode": "sculpt",
        },
        {
            "deck": "A",
            "label": "Silent Chapter Target",
            "source_path": str(wav_silent),
            "source_start_sec": 0.0,
            "native_bpm": bpm,
            "duration_beats": 24.0,
            "overlap_from_prev": 0.0,
            "transition_mode": "chapter_breath",
            "free_time_unwarped": True,
        },
    ]

    build_dir = tmp_path / "build"
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(build_dir),
        project_name="SculptChapterCohesive",
        slots=slots,
        tempo_bpm=bpm,
        metric_mod_indices=[2],
        envelope_profile="cohesive",
        strict_energy_floor=False,
    )
    aud_dir = tmp_path / "audition"
    plan = set_audition_plan(
        build_manifest_path=str(build_dir / "build_manifest.json"),
        output_dir=str(aud_dir),
        render_rough_preview=True,
        render_full_set=True,
        dsp_profile="catmull_rom_cubic/v1",
    )

    # Full-set render: Slot 1 enters at beat 16 (8.0s), swap at beat 24 (12.0s), chapter_breath cut at beat 48 (24.0s).
    full_pcm, full_sr = sf.read(plan["full_set_render_path"], dtype="float64", always_2d=True)
    full_mono = np.mean(full_pcm, axis=1)
    # Pre-swap (8.5..11.0s) must have 70 Hz sub attenuated by sculpt's 240 Hz HPF + entrance fade vs post-swap body (14.0..18.0s)
    sub_pre_full = _band_rms(full_mono[int(8.5 * full_sr) : int(11.0 * full_sr)], full_sr, 45.0, 120.0)
    sub_post_full = _band_rms(full_mono[int(14.0 * full_sr) : int(18.0 * full_sr)], full_sr, 45.0, 120.0)
    hpf_atten_full_db = 20.0 * math.log10((sub_post_full + 1e-12) / (sub_pre_full + 1e-12))
    assert hpf_atten_full_db >= 14.0, f"Full-set lost sculpt pre-swap HPF on chapter-adjacent slot: {hpf_atten_full_db:.2f} dB"

    # Cohesive chapter_breath wet exhale tail must still fire past 24.0s
    tail_full = full_mono[int(24.3 * full_sr) : int(26.5 * full_sr)]
    tail_full_db = 20.0 * math.log10(float(np.sqrt(np.mean(tail_full**2) + 1e-18)))
    assert tail_full_db > -45.0, f"Full-set missing cohesive chapter_breath wet tail: {tail_full_db:.2f} dBFS"

    # Rough preview parity: transition 1 (sculpt) must ALSO keep sculpt pre-swap HPF on Deck B!
    handoff_doc = json.loads(Path(plan["handoff_batch_manifest_path"]).read_text(encoding="utf-8"))
    deck_b_path = next(d["path"] for d in handoff_doc["decks"] if d["id"] == "B")
    deck_b_pcm, prev_sr = sf.read(deck_b_path, dtype="float64", always_2d=True)
    deck_b_mono = np.mean(deck_b_pcm, axis=1)
    tr1_swap_f = int(handoff_doc["cues"][0]["frame"])
    sub_pre_prev = _band_rms(deck_b_mono[tr1_swap_f - int(3.0 * prev_sr) : tr1_swap_f - int(0.5 * prev_sr)], prev_sr, 45.0, 120.0)
    sub_post_prev = _band_rms(deck_b_mono[tr1_swap_f + int(0.5 * prev_sr) : tr1_swap_f + int(3.0 * prev_sr)], prev_sr, 45.0, 120.0)
    hpf_atten_prev_db = 20.0 * math.log10((sub_post_prev + 1e-12) / (sub_pre_prev + 1e-12))
    assert hpf_atten_prev_db >= 14.0, f"Rough preview lost sculpt pre-swap HPF on chapter-adjacent slot: {hpf_atten_prev_db:.2f} dB"

