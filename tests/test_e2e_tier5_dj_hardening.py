# SPDX-License-Identifier: AGPL-3.0-only
"""Tier 5 adversarial DJ-deck, set-builder, layer-audit, and IMP-27..IMP-35 hardening E2E tests."""

from __future__ import annotations

import gzip
import math
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from e2e_synth_helpers import (
    CHORD_FREQS,
    band_rms_db,
    call_mcp_tool,
    place_hit,
    run_cli,
    synth_groove,
    synth_hat,
    synth_kick,
    synth_snare,
    synth_vocal_stem,
    write_minimal_template_als,
)

from pocket_music.errors import PocketError


def _read_als_root(als_path: Path) -> ET.Element:
    with gzip.open(als_path, "rb") as gz:
        return ET.fromstring(gz.read().decode("utf-8"))


def _track_envelopes(root: ET.Element, track_name: str) -> dict[int, list[tuple[float, float]]]:
    for tr in root.findall("./LiveSet/Tracks/AudioTrack"):
        eff = tr.find("./Name/EffectiveName")
        if eff is not None and eff.get("Value") == track_name:
            out: dict[int, list[tuple[float, float]]] = {}
            for env in tr.findall("./AutomationEnvelopes/Envelopes/AutomationEnvelope"):
                pt_el = env.find("./EnvelopeTarget/PointeeId")
                if pt_el is None or not pt_el.get("Value"):
                    continue
                tid = int(pt_el.get("Value"))
                pts = [
                    (float(ev.get("Time")), float(ev.get("Value")))
                    for ev in env.findall("./Automation/Events/FloatEvent")
                ]
                out[tid] = pts
            return out
    raise AssertionError(f"Track {track_name!r} not found in ALS")


def _track_target_ids(root: ET.Element, track_name: str) -> dict[str, int]:
    for tr in root.findall("./LiveSet/Tracks/AudioTrack"):
        eff = tr.find("./Name/EffectiveName")
        if eff is not None and eff.get("Value") == track_name:
            eq = "./DeviceChain/DeviceChain/Devices/Eq8"
            hp = tr.find(f"{eq}/Bands.0/ParameterA/Freq/AutomationTarget")
            mid = tr.find(f"{eq}/Bands.2/ParameterA/Gain/AutomationTarget")
            hi = tr.find(f"{eq}/Bands.3/ParameterA/Gain/AutomationTarget")
            lp = tr.find(f"{eq}/Bands.7/ParameterA/Freq/AutomationTarget")
            vol = tr.find("./DeviceChain/Mixer/Volume/AutomationTarget")
            res: dict[str, int] = {}
            for k, el in (("hp", hp), ("mid", mid), ("hi", hi), ("lp", lp), ("vol", vol)):
                if el is not None and el.get("Id"):
                    res[k] = int(el.get("Id"))
            return res
    raise AssertionError(f"Track {track_name!r} not found in ALS")


def _env_val_at(pts: list[tuple[float, float]], beat: float) -> float:
    if not pts:
        raise AssertionError("Empty automation envelope")
    ordered = sorted(pts, key=lambda p: p[0])
    if beat <= ordered[0][0]:
        return ordered[0][1]
    for k in range(len(ordered) - 1):
        t0, v0 = ordered[k]
        t1, v1 = ordered[k + 1]
        if t0 <= beat <= t1:
            if abs(t1 - t0) < 1e-9:
                return v1
            frac = (beat - t0) / (t1 - t0)
            return v0 + frac * (v1 - v0)
    return ordered[-1][1]


def _synth_feel_track(
    path: Path,
    *,
    bpm: float = 126.0,
    duration_sec: float = 28.0,
    sr: int = 24000,
    triplet_hats: bool = False,
    bright_hats: bool = True,
    amp_kick: float = 0.65,
    amp_snare: float = 0.36,
    amp_pad: float = 0.14,
    amp_hat: float = 0.24,
    chord_key: str = "C maj",
    q_shift_beats: int = 0,
    kick_step_shift: float = 0.0,
    halftime: bool = False,
) -> Path:
    n = round(duration_sec * sr)
    t = np.arange(n, dtype=np.float64) / sr
    sig = np.zeros(n, dtype=np.float64)
    kick = synth_kick(sr, amp=amp_kick)
    snare = synth_snare(sr, amp=amp_snare)
    hat = synth_hat(sr, amp=amp_hat if bright_hats else amp_hat * 0.15)
    period = 60.0 / bpm
    beat = 0
    cur = 0.0
    while cur + 0.12 < duration_sec:
        rot_b = (beat - q_shift_beats) % 4
        if halftime:
            if rot_b == 0:
                place_hit(sig, kick, round((cur + kick_step_shift * period) * sr))
            if rot_b == 2:
                place_hit(sig, snare, round(cur * sr))
        else:
            k_gain = 1.0 if rot_b == 0 else 0.72
            place_hit(sig, kick, round((cur + kick_step_shift * period) * sr), k_gain)
            if rot_b in (1, 3):
                place_hit(sig, snare, round(cur * sr))
        if triplet_hats:
            for frac in (1.0 / 3.0, 2.0 / 3.0):
                place_hit(sig, hat, round((cur + frac * period) * sr))
        else:
            for frac in (0.25, 0.50, 0.75):
                place_hit(sig, hat, round((cur + frac * period) * sr))
        cur += period
        beat += 1

    if amp_pad > 0.0:
        freqs = CHORD_FREQS.get(chord_key, CHORD_FREQS["C maj"])
        sig += sum((amp_pad / len(freqs)) * np.sin(2.0 * math.pi * f * t) for f in freqs)

    stereo = np.column_stack([sig, sig])
    sf.write(str(path), np.clip(stereo, -0.99, 0.99), sr, subtype="PCM_24")
    return path


def _synth_syncopated_170_break(path: Path, *, duration_sec: float = 28.0, sr: int = 24000) -> Path:
    bpm = 170.0
    period = 60.0 / bpm
    n = round(duration_sec * sr)
    sig = np.zeros(n, dtype=np.float64)
    kick = synth_kick(sr, amp=0.72)
    snare = synth_snare(sr, amp=0.48)
    hat = synth_hat(sr, amp=0.22)
    bar_idx = 0
    while bar_idx * 4.0 * period + 0.1 < duration_sec:
        b0 = bar_idx * 4.0 * period
        for off in (0.0, 1.5, 2.75):
            place_hit(sig, kick, round((b0 + off * period) * sr))
        for off in (1.0, 3.0):
            place_hit(sig, snare, round((b0 + off * period) * sr))
        for s16 in range(16):
            if s16 % 2 == 1:
                place_hit(sig, hat, round((b0 + (s16 / 4.0) * period) * sr), 0.75)
        bar_idx += 1
    sf.write(str(path), np.clip(np.column_stack([sig, sig]), -0.99, 0.99), sr, subtype="PCM_24")
    return path


# ---------------------------------------------------------------------------
# 1. DJ-Deck Register-Ownership Choreography (Strict Single-Owner Low & Mid)
# ---------------------------------------------------------------------------


def test_t5_dj_deck_strict_register_ownership_harmonic_weave_and_stem_handoff(tmp_path):
    from pocket_music.set_audition import _apply_4band_slot_envelopes, set_audition_plan
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    a = _synth_feel_track(tmp_path / "deck_a.wav", bpm=124.0, duration_sec=44.0, chord_key="C maj")
    b = _synth_feel_track(tmp_path / "deck_b.wav", bpm=124.0, duration_sec=44.0, chord_key="G maj")

    for mode in ("harmonic_weave", "stem_handoff"):
        out_dir = tmp_path / f"set_{mode}"
        res = set_build_als(
            template_als_path=str(tpl),
            output_dir=str(out_dir),
            project_name=f"DJ_{mode}",
            tempo_bpm=124.0,
            slots=[
                {
                    "deck": "A",
                    "source_path": str(a),
                    "duration_beats": 64.0,
                    "native_bpm": 124.0,
                    "transition_mode": "hardcut",
                },
                {
                    "deck": "B",
                    "source_path": str(b),
                    "duration_beats": 64.0,
                    "native_bpm": 124.0,
                    "overlap_from_prev": 32.0,
                    "swap_beats": 16.0,
                    "transition_mode": mode,
                },
            ],
        )
        root = _read_als_root(Path(res["als_path"]))
        ids_a = _track_target_ids(root, "Deck A")
        ids_b = _track_target_ids(root, "Deck B")
        env_a = _track_envelopes(root, "Deck A")
        env_b = _track_envelopes(root, "Deck B")

        # Overlap [32, 64], Bar-1 swap at beat 48.0.
        # Pre-swap (36.0): Deck A owns Low (<=40 Hz) & Mid (~0 dB); Deck B HPF>=200 & Mid<=-12 dB.
        assert _env_val_at(env_a[ids_a["hp"]], 36.0) <= 40.0
        assert _env_val_at(env_b[ids_b["hp"]], 36.0) >= 200.0
        assert _env_val_at(env_b[ids_b["mid"]], 36.0) <= -12.0
        assert _env_val_at(env_a[ids_a["mid"]], 36.0) >= -1.0

        # Post-swap (56.0): Deck B takes Low (<=40 Hz) & Mid (~0 dB); Deck A HPF>=200 & Mid<=-12 dB.
        assert _env_val_at(env_b[ids_b["hp"]], 56.0) <= 40.0
        assert _env_val_at(env_b[ids_b["mid"]], 56.0) >= -1.0
        assert _env_val_at(env_a[ids_a["hp"]], 56.0) >= 200.0
        assert _env_val_at(env_a[ids_a["mid"]], 56.0) <= -12.0

        aud = set_audition_plan(
            build_manifest_path=str(Path(res["als_path"]).parent / "build_manifest.json"),
            output_dir=str(out_dir / "audition"),
            render_full_set=True,
        )
        assert Path(aud["full_set_render_path"]).is_file()

    # Verify direct 4-band audio attenuation enforces single-owner Mid & Low pre-swap vs post-swap.
    sr = 24000
    dur_s = 32.0 * (60.0 / 124.0)
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    sub_sig = 0.45 * np.sin(2.0 * math.pi * 60.0 * t)
    mid_sig = 0.35 * np.sin(2.0 * math.pi * 1000.0 * t)
    pcm = np.column_stack([sub_sig + mid_sig, sub_sig + mid_sig])
    b_sub = np.linspace(0.0, 32.0, n)
    shaped = _apply_4band_slot_envelopes(
        pcm, b_sub, 0.0, 32.0, "harmonic_weave", 32.0, 16.0, "", 0.0, 0.0, 0.0, sr
    )
    pre_slice = shaped[round(2.0 * (60.0 / 124.0) * sr) : round(10.0 * (60.0 / 124.0) * sr)]
    post_slice = shaped[round(20.0 * (60.0 / 124.0) * sr) : round(28.0 * (60.0 / 124.0) * sr)]
    assert band_rms_db(pre_slice, sr, 35.0, 140.0) < band_rms_db(post_slice, sr, 35.0, 140.0) - 20.0
    assert band_rms_db(pre_slice, sr, 400.0, 2200.0) < band_rms_db(post_slice, sr, 400.0, 2200.0) - 10.0


# ---------------------------------------------------------------------------
# 2. Groove-Terrace Pacing & 4-5+ Min Sustaining Windows
# ---------------------------------------------------------------------------


def test_t5_groove_terrace_pacing_and_4to5_min_sustaining_window(tmp_path):
    from pocket_music.aural_drum_grid import aural_cue_candidates
    from pocket_music.set_build_als import build_continuous_tempo_curve

    # 300s (5.0 min) 160 BPM track with 16s static intro and 15s quiet outro:
    # duration_beats=None must sustain >= 240s (>= 640 beats) rather than over-chopping.
    sr = 16000
    dur_s = 300.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr
    sig = np.zeros(n, dtype=np.float64)
    kick = synth_kick(sr, amp=0.65)
    snare = synth_snare(sr, amp=0.38)
    period = 60.0 / 160.0
    beat = 0
    while beat * period + 0.08 < dur_s:
        p = round(beat * period * sr)
        place_hit(sig, kick, p)
        if beat % 2 == 1:
            place_hit(sig, snare, p)
        beat += 1
    s_in = round(16.0 * sr)
    s_out = round(285.0 * sr)
    sig[:s_in] += 0.06 * np.sin(2.0 * math.pi * 220.0 * t[:s_in])
    tm = t[s_in:s_out] - 16.0
    sig[s_in:s_out] += 0.22 * np.sin(2.0 * math.pi * (440.0 + 240.0 * np.sin(0.08 * tm)) * tm) * (
        0.35 + 0.65 * np.square(np.sin(0.05 * tm))
    )
    sig[s_out:] *= 0.015
    wav = tmp_path / "long_story.wav"
    sf.write(str(wav), np.column_stack([sig, sig]), sr, subtype="PCM_16")

    cues = aural_cue_candidates(path=str(wav), duration_beats=None, native_bpm=160.0)
    top = cues["candidates"][0]
    assert top["duration_sec"] >= 240.0
    assert top["duration_beats"] >= 640
    assert top["end_sec"] <= 286.0

    # Multi-track tempo terraces: [0,1] steady 124.0 BPM terrace, [2,3] steady 128.0 BPM terrace.
    slots = [
        {"duration_beats": 64.0, "native_bpm": 124.0, "overlap_in": 0.0},
        {"duration_beats": 64.0, "native_bpm": 125.0, "overlap_in": 16.0},
        {"duration_beats": 64.0, "native_bpm": 127.0, "overlap_in": 16.0},
        {"duration_beats": 64.0, "native_bpm": 128.0, "overlap_in": 16.0},
    ]
    tc = build_continuous_tempo_curve(
        slots,
        tempo_terraces=[
            {"start_slot": 0, "end_slot": 1, "bpm": 124.0},
            {"start_slot": 2, "end_slot": 3, "bpm": 128.0},
        ],
    )
    # Terrace 1 [0..72] flat at 124.0; glide completes by st_2=96.0; Terrace 2 [96..192] flat at 128.0.
    assert all(abs(bpm - 124.0) < 1e-6 for b, bpm in tc if b <= 72.0)
    bpms_at_96 = [bpm for b, bpm in tc if abs(b - 96.0) < 0.05]
    assert bpms_at_96 and abs(bpms_at_96[-1] - 128.0) < 1e-6
    assert all(abs(bpm - 128.0) < 1e-6 for b, bpm in tc if b >= 96.0)


# ---------------------------------------------------------------------------
# 3. IMP-33: 4:3 Dotted-Rhythm 16th Cueing & Breathable Vocal-Only Entry Bars
# ---------------------------------------------------------------------------


def test_t5_imp33_metric_mod_16th_dotted_shaker_and_breathable_vocal_entry(tmp_path):
    from pocket_music.set_audition import _beat_to_sec, _synth_metric_mod_shaker_cue, set_audition_plan
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    t127 = _synth_feel_track(tmp_path / "t127.wav", bpm=127.5, duration_sec=36.0, sr=24000)
    t170 = _synth_feel_track(tmp_path / "t170.wav", bpm=170.0, duration_sec=36.0, sr=24000)
    vox = synth_vocal_stem(
        tmp_path / "vox_entry.wav",
        duration_sec=8.0,
        sr=24000,
        breath_spans=[(1.4, 2.2), (3.4, 4.0)],
        hpf_hz=420.0,
    )

    # Verify subtle high-passed velocity-sculpted 16th-note shaker/hat cueing at 170 BPM.
    cue_pcm = _synth_metric_mod_shaker_cue(
        4.0 * (60.0 / 127.5), 170.0, 24000, style="dotted_cadence_16th", hpf_hz=2600.0, level=0.22
    )
    assert band_rms_db(cue_pcm, 24000, 2600.0, 9500.0) > band_rms_db(cue_pcm, 24000, 40.0, 200.0) + 20.0
    # Velocity ramp builds toward Beat 1 (second half hotter than first half).
    assert np.sqrt(np.mean(cue_pcm[len(cue_pcm) // 2 :] ** 2)) > np.sqrt(
        np.mean(cue_pcm[: len(cue_pcm) // 2] ** 2)
    )

    # 4:3 metric modulation (127.5 -> 170.0) with dotted_cadence_16th high-passed shaker cue
    # before Beat 1 (beat 40), preceded by breathable 8-beat vocal-only entry [32..40].
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "mm_set"),
        project_name="MetricMod_4_3",
        tempo_bpm=127.5,
        metric_mod_indices=[1],
        slots=[
            {
                "deck": "A",
                "source_path": str(t127),
                "duration_beats": 40.0,
                "native_bpm": 127.5,
                "transition_mode": "hardcut",
                "fade_out_beats": 12.0,
            },
            {
                "deck": "B",
                "source_path": str(t170),
                "duration_beats": 32.0,
                "native_bpm": 170.0,
                "play_bpm": 170.0,
                "overlap_from_prev": 0.0,
                "transition_mode": "chapter_breath",
                "metric_mod_cue": {
                    "cue_beats": 4.0,
                    "style": "dotted_cadence_16th",
                    "hpf_hz": 2600.0,
                    "level": 0.25,
                },
            },
        ],
        aux_clips=[
            {
                "lane": "vocals",
                "source_path": str(vox),
                "arr_start_beat": 32.0,
                "duration_beats": 8.0,
                "native_bpm": 170.0,
                "hpf_hz": 420.0,
                "fade_in_beats": 1.0,
                "fade_out_beats": 1.0,
                "duck_main_mids_db": -9.0,
            }
        ],
    )
    assert res["slots"][1]["arr_start_beat"] == pytest.approx(40.0, abs=1e-6)
    assert res["slots"][1]["metric_mod_cue"]["style"] == "dotted_cadence_16th"

    aud = set_audition_plan(
        build_manifest_path=str(Path(res["als_path"]).parent / "build_manifest.json"),
        output_dir=str(tmp_path / "mm_aud"),
        render_full_set=True,
        render_rough_preview=True,
    )
    assert aud["transitions"][0]["metric_mod_cue_rendered"] is True
    full_pcm, sr = sf.read(aud["full_set_render_path"], dtype="float64")
    t_map = res["tempo_curve"]

    s_b37 = round(_beat_to_sec(37.0, 127.5, t_map) * sr)
    s_b39 = round(_beat_to_sec(39.8, 127.5, t_map) * sr)
    s_b42 = round(_beat_to_sec(42.0, 127.5, t_map) * sr)
    s_b48 = round(_beat_to_sec(48.0, 127.5, t_map) * sr)
    breath_seg = full_pcm[s_b37:s_b39]
    drop_seg = full_pcm[s_b42:s_b48]
    assert band_rms_db(breath_seg, sr, 1200.0, 8000.0) > band_rms_db(breath_seg, sr, 35.0, 120.0) + 12.0
    assert band_rms_db(drop_seg, sr, 35.0, 120.0) > band_rms_db(breath_seg, sr, 35.0, 120.0) + 14.0


# ---------------------------------------------------------------------------
# 4. aural_layer_audit Anti-Chop, Tremolo, Shimmer, and BPM-Fold Guards
# ---------------------------------------------------------------------------


def test_t5_aural_layer_audit_rejects_chops_tremolo_shimmer_bpm_fold_and_passes_clean(tmp_path):
    from pocket_music.aural_handoff import aural_layer_audit

    sr = 24000
    bpm = 124.0
    dur_s = 16.0
    n = round(dur_s * sr)
    t = np.arange(n, dtype=np.float64) / sr

    host = synth_groove(tmp_path / "host.wav", bpm=bpm, duration_sec=dur_s, sr=sr, amp_pad=0.16)

    # Clean groove-faithful layer (sparse aligned pad + aligned kick) -> PASSES.
    clean_sig = 0.07 * sum(np.sin(2.0 * math.pi * f * t) for f in CHORD_FREQS["C maj"]) / 3.0
    kick = synth_kick(sr, amp=0.45)
    for b in range(int(dur_s / (60.0 / bpm))):
        place_hit(clean_sig, kick, round(b * (60.0 / bpm) * sr))
    clean_p = tmp_path / "clean.wav"
    sf.write(str(clean_p), np.column_stack([clean_sig, clean_sig]), sr, subtype="PCM_24")
    res_clean = aural_layer_audit(host_path=str(host), layer_path=str(clean_p), bpm=bpm)
    assert res_clean["remix_guard_passed"] is True
    assert res_clean["groove_disruption_detected"] is False
    assert res_clean["tremolo_gating_detected"] is False
    assert res_clean["harmonic_shift_detected"] is False
    assert res_clean["unaligned_bpm_fold"] is False

    # 1) Arbitrary 2b+2b cross-section splice with 25 ms fade-dip seams -> CAUGHT.
    b2 = 2 * round((60.0 / bpm) * sr)
    t2 = np.arange(b2, dtype=np.float64) / sr
    sp_a = 0.25 * (np.sin(2.0 * math.pi * 130.81 * t2) + np.sin(2.0 * math.pi * 261.63 * t2))
    sp_b = 0.25 * (np.sin(2.0 * math.pi * 1174.66 * t2) + np.sin(2.0 * math.pi * 2349.32 * t2))
    fn = round(0.0125 * sr)
    win = np.ones(b2, dtype=np.float64)
    win[:fn] = np.linspace(0.0, 1.0, fn)
    win[-fn:] = np.linspace(1.0, 0.0, fn)
    spliced = np.concatenate([(sp_a if i % 2 == 0 else sp_b) * win for i in range(16)])
    splice_p = tmp_path / "splice_2b2b.wav"
    sf.write(str(splice_p), np.column_stack([spliced, spliced]), sr, subtype="PCM_24")
    res_splice = aural_layer_audit(host_path=str(host), layer_path=str(splice_p), bpm=bpm)
    assert res_splice["remix_guards"]["cross_section_splice_detected"] is True
    assert res_splice["remix_guard_passed"] is False

    # 2) Unrequested 8th-note downward-sawtooth tremolo gating -> CAUGHT.
    phase8 = (t * (bpm / 60.0) * 2.0) % 1.0
    motif = 0.22 * (np.sin(2.0 * math.pi * 329.63 * t) + 0.6 * np.sin(2.0 * math.pi * 523.25 * t))
    trem_sig = motif * (0.25 + 0.75 * np.exp(-phase8 / 0.18))
    trem_p = tmp_path / "tremolo_8th.wav"
    sf.write(str(trem_p), np.column_stack([trem_sig, trem_sig]), sr, subtype="PCM_24")
    res_trem = aural_layer_audit(host_path=str(host), layer_path=str(trem_p), bpm=bpm)
    assert res_trem["tremolo_gating_detected"] is True
    assert res_trem["remix_guard_passed"] is False

    # 3) Unrequested +12st pitch-shifted octave mirror shimmer -> CAUGHT.
    shim_sig = 0.06 * sum(np.sin(2.0 * math.pi * (2.0 * f) * t) for f in CHORD_FREQS["C maj"])
    shim_p = tmp_path / "shimmer_12st.wav"
    sf.write(str(shim_p), np.column_stack([shim_sig, shim_sig]), sr, subtype="PCM_24")
    res_shim = aural_layer_audit(host_path=str(host), layer_path=str(shim_p), bpm=bpm)
    assert res_shim["harmonic_shift_detected"] is True
    assert res_shim["remix_guard_passed"] is False

    # 4) Unaligned 4:3 BPM fold (176 BPM layer vs 132 BPM host) -> CAUGHT.
    h132 = synth_groove(tmp_path / "h132.wav", bpm=132.0, duration_sec=dur_s, sr=sr, amp_pad=0.0)
    l176 = synth_groove(tmp_path / "l176.wav", bpm=176.0, duration_sec=dur_s, sr=sr, amp_pad=0.0)
    res_fold = aural_layer_audit(host_path=str(h132), layer_path=str(l176), bpm=132.0)
    assert res_fold["unaligned_bpm_fold"] is True
    assert res_fold["remix_guards"]["bpm_fold"]["fold_relation"] == "4:3"
    assert res_fold["remix_guard_passed"] is False


# ---------------------------------------------------------------------------
# 5. IMP-27: 1b+2b+4b+8b Autocorrelation Tempo-Fold Check (3:4 & 5:8 vs True 4/4)
# ---------------------------------------------------------------------------


def test_t5_imp27_autocorrelation_fold_catches_3_4_and_5_8_and_passes_true_127_5(tmp_path):
    from pocket_music.aural_drum_grid import detect_tempo_fold_autocorr
    from pocket_music.set_build_als import check_tempo_fold_sanity, set_build_als

    brk_170 = _synth_syncopated_170_break(tmp_path / "brk_170.wav", duration_sec=28.0)
    true_127 = _synth_feel_track(tmp_path / "true_127.wav", bpm=127.5, duration_sec=28.0)

    # 3:4 fold: 170 BPM break falsely declared at 127.5 BPM -> flagged.
    fold_34 = detect_tempo_fold_autocorr(str(brk_170), 127.5)
    assert fold_34["fold_flagged"] is True
    assert fold_34["fold_type"] == "3:4"
    assert abs(fold_34["suggested_bpm"] - 170.0) < 1.0
    assert fold_34["ratio_scores"]["1.333x"] > fold_34["score_1x"]

    # 5:8 fold: 170 BPM break falsely declared at 106.25 BPM -> flagged.
    fold_58 = detect_tempo_fold_autocorr(str(brk_170), 106.25)
    assert fold_58["fold_flagged"] is True
    assert fold_58["fold_type"] == "5:8"
    assert abs(fold_58["suggested_bpm"] - 170.0) < 1.0

    # Genuine 127.5 BPM 4/4 groove declared at 127.5 BPM -> passes cleanly.
    ok_127 = detect_tempo_fold_autocorr(str(true_127), 127.5)
    assert ok_127["fold_flagged"] is False
    assert check_tempo_fold_sanity(str(true_127), 127.5)["fold_warning"] is False

    # Pre-build check inside set_build_als flags folded track placed in 127.5 terrace.
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "fold_set"),
        project_name="FoldCheck",
        tempo_bpm=127.5,
        slots=[
            {"deck": "A", "source_path": str(brk_170), "duration_beats": 32.0, "native_bpm": 127.5},
        ],
    )
    assert len(res["tempo_fold_warnings"]) == 1
    assert res["tempo_fold_warnings"][0]["fold_type"] == "3:4"


# ---------------------------------------------------------------------------
# 6. IMP-28 & IMP-32: subdivision_pivot Two-Sided Trigger & 4-Band Choreography
# ---------------------------------------------------------------------------


def test_t5_imp28_imp32_subdivision_pivot_two_sided_threshold_and_choreography(tmp_path):
    from pocket_music.aural_drum_grid import (
        analyze_groove_feel_and_brightness,
        compute_triplet_ratio,
    )
    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import set_build_als

    straight_a = _synth_feel_track(tmp_path / "str_a.wav", bpm=126.0, duration_sec=36.0, triplet_hats=False)
    straight_b = _synth_feel_track(tmp_path / "str_b.wav", bpm=126.0, duration_sec=36.0, triplet_hats=False)
    triplet_c = _synth_feel_track(tmp_path / "tri_c.wav", bpm=126.0, duration_sec=36.0, triplet_hats=True)

    assert compute_triplet_ratio(str(straight_a), native_bpm=126.0) <= 0.36
    assert compute_triplet_ratio(str(triplet_c), native_bpm=126.0) >= 0.56
    feel_c = analyze_groove_feel_and_brightness(str(triplet_c), native_bpm=126.0)
    assert feel_c["subdivision_class"] == "triplet_shuffle"

    tpl = write_minimal_template_als(tmp_path / "tpl.als")

    # Straight + Straight 4/4 pair MUST NOT trigger subdivision_pivot under auto mode (IMP-32).
    res_str = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "str_pair"),
        project_name="StraightPair",
        tempo_bpm=126.0,
        slots=[
            {"deck": "A", "source_path": str(straight_a), "duration_beats": 48.0, "native_bpm": 126.0},
            {
                "deck": "B",
                "source_path": str(straight_b),
                "duration_beats": 48.0,
                "native_bpm": 126.0,
                "overlap_from_prev": 16.0,
                "swap_beats": 16.0,
            },
        ],
    )
    assert res_str["slots"][1]["transition_mode"] != "subdivision_pivot"

    # Straight (<=0.36) + Triplet (>=0.56) pair auto-triggers subdivision_pivot (IMP-28 + IMP-32).
    res_piv = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "piv_pair"),
        project_name="PivotPair",
        tempo_bpm=126.0,
        slots=[
            {"deck": "A", "source_path": str(straight_a), "duration_beats": 48.0, "native_bpm": 126.0},
            {
                "deck": "B",
                "source_path": str(triplet_c),
                "duration_beats": 48.0,
                "native_bpm": 126.0,
                "overlap_from_prev": 24.0,
                "swap_beats": 16.0,
            },
        ],
    )
    assert res_piv["slots"][1]["transition_mode"] == "subdivision_pivot"

    # Verify XML & rendered audio for subdivision_pivot:
    # Overlap is [24..48], b_mid = 32 (Bars 1-2 = [24..32], Bars 3-4 = [32..40], Bar 5 Beat 1 = 40).
    root = _read_als_root(Path(res_piv["als_path"]))
    ids_a = _track_target_ids(root, "Deck A")
    ids_b = _track_target_ids(root, "Deck B")
    env_a = _track_envelopes(root, "Deck A")
    env_b = _track_envelopes(root, "Deck B")

    assert _env_val_at(env_a[ids_a["lp"]], 28.0) <= 2200.0  # Track A highs darkened in Bars 1-2
    assert _env_val_at(env_b[ids_b["vol"]], 28.0) <= 0.05  # Track B silent in Bars 1-2
    assert _env_val_at(env_b[ids_b["hp"]], 36.0) >= 200.0  # Track B Low=0 in Bars 3-4
    assert _env_val_at(env_b[ids_b["hp"]], 42.0) <= 40.0  # Track B takes Low on Bar 5 Beat 1
    assert _env_val_at(env_a[ids_a["vol"]], 42.0) <= 0.05  # Track A exits completely on Bar 5 Beat 1

    aud = set_audition_plan(
        build_manifest_path=str(Path(res_piv["als_path"]).parent / "build_manifest.json"),
        output_dir=str(tmp_path / "piv_aud"),
        render_full_set=True,
    )
    full_pcm, sr = sf.read(aud["full_set_render_path"], dtype="float64")
    spb = 60.0 / 126.0
    # Solo Track A [4..16b] has bright >2.8 kHz hats; Bars 1-2 [24.5..31.5b] darken >2.8 kHz sharply!
    solo_a_hi = band_rms_db(full_pcm[round(4 * spb * sr) : round(16 * spb * sr)], sr, 2800.0, 9000.0)
    b12_hi = band_rms_db(full_pcm[round(24.5 * spb * sr) : round(31.5 * spb * sr)], sr, 2800.0, 9000.0)
    assert b12_hi < solo_a_hi - 12.0


# ---------------------------------------------------------------------------
# 7. IMP-29: Groove-Feel & Brightness Clustering (> 25% Pivot Warning)
# ---------------------------------------------------------------------------


def test_t5_imp29_excessive_subdivision_pivot_warning_and_whisker_clustering(tmp_path):
    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import set_build_als
    from pocket_music.whisker import cluster_groove_chapters

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    s1 = _synth_feel_track(
        tmp_path / "s1.wav", bpm=126.0, duration_sec=32.0, triplet_hats=False, bright_hats=False
    )
    t1 = _synth_feel_track(
        tmp_path / "t1.wav", bpm=126.0, duration_sec=32.0, triplet_hats=True, bright_hats=True
    )
    s2 = _synth_feel_track(
        tmp_path / "s2.wav", bpm=126.0, duration_sec=32.0, triplet_hats=False, bright_hats=True
    )
    t2 = _synth_feel_track(
        tmp_path / "t2.wav", bpm=126.0, duration_sec=32.0, triplet_hats=True, bright_hats=False
    )

    # Ping-pong sequence: S -> T -> S -> T (3/3 = 100% > 25% triggers IMP-29 advisory warning)
    res_ping = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "ping_set"),
        project_name="PingPong",
        tempo_bpm=126.0,
        slots=[
            {"deck": "A", "source_path": str(s1), "duration_beats": 40.0, "native_bpm": 126.0},
            {
                "deck": "B",
                "source_path": str(t1),
                "duration_beats": 40.0,
                "native_bpm": 126.0,
                "overlap_from_prev": 16.0,
                "swap_beats": 8.0,
            },
            {
                "deck": "A",
                "source_path": str(s2),
                "duration_beats": 40.0,
                "native_bpm": 126.0,
                "overlap_from_prev": 16.0,
                "swap_beats": 8.0,
            },
            {
                "deck": "B",
                "source_path": str(t2),
                "duration_beats": 40.0,
                "native_bpm": 126.0,
                "overlap_from_prev": 16.0,
                "swap_beats": 8.0,
            },
        ],
    )
    for sl in res_ping["slots"]:
        gp = sl["groove_profile"]
        assert "four_on_floor_score" in gp and "triplet_ratio" in gp and "brightness_db" in gp
    assert any(w["code"] == "IMP-29_excessive_subdivision_pivot" for w in res_ping["sequencing_warnings"])

    aud = set_audition_plan(
        build_manifest_path=str(Path(res_ping["als_path"]).parent / "build_manifest.json"),
        output_dir=str(tmp_path / "ping_aud"),
    )
    assert any(w["code"] == "IMP-29_excessive_subdivision_pivot" for w in aud["sequencing_warnings"])

    # Coherent sequence: S -> S -> S -> S -> T (1/4 = 25.0% <= 25% -> NO IMP-29 warning)
    res_coh = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "coh_set"),
        project_name="CoherentSet",
        tempo_bpm=126.0,
        slots=[
            {"deck": "A", "source_path": str(s1), "duration_beats": 40.0, "native_bpm": 126.0},
            {
                "deck": "B",
                "source_path": str(s2),
                "duration_beats": 40.0,
                "native_bpm": 126.0,
                "overlap_from_prev": 16.0,
                "swap_beats": 8.0,
            },
            {
                "deck": "A",
                "source_path": str(s1),
                "duration_beats": 40.0,
                "native_bpm": 126.0,
                "overlap_from_prev": 16.0,
                "swap_beats": 8.0,
            },
            {
                "deck": "B",
                "source_path": str(s2),
                "duration_beats": 40.0,
                "native_bpm": 126.0,
                "overlap_from_prev": 16.0,
                "swap_beats": 8.0,
            },
            {
                "deck": "A",
                "source_path": str(t1),
                "duration_beats": 40.0,
                "native_bpm": 126.0,
                "overlap_from_prev": 16.0,
                "swap_beats": 8.0,
            },
        ],
    )
    assert not res_coh["sequencing_warnings"]

    # Whisker clustering on mixed ping-pong records reduces pivot fraction cleanly via Python, CLI, and MCP.
    tracks = [
        {
            "track_id": "tr_1",
            "title": "Straight Dark",
            "profile": {
                "provenance": "measured",
                "bpm": 126.0,
                "four_on_floor_score": 0.72,
                "triplet_ratio": 0.14,
                "brightness_db": -12.0,
            },
        },
        {
            "track_id": "tr_2",
            "title": "Triplet Bright",
            "profile": {
                "provenance": "measured",
                "bpm": 126.0,
                "four_on_floor_score": 0.35,
                "triplet_ratio": 0.78,
                "brightness_db": -2.0,
            },
        },
        {
            "track_id": "tr_3",
            "title": "Straight Bright",
            "profile": {
                "provenance": "measured",
                "bpm": 126.0,
                "four_on_floor_score": 0.68,
                "triplet_ratio": 0.18,
                "brightness_db": -4.0,
            },
        },
        {
            "track_id": "tr_4",
            "title": "Triplet Dark",
            "profile": {
                "provenance": "measured",
                "bpm": 126.0,
                "four_on_floor_score": 0.30,
                "triplet_ratio": 0.74,
                "brightness_db": -10.0,
            },
        },
        {
            "track_id": "tr_5",
            "title": "Straight Mid",
            "profile": {
                "provenance": "measured",
                "bpm": 126.0,
                "four_on_floor_score": 0.70,
                "triplet_ratio": 0.20,
                "brightness_db": -8.0,
            },
        },
    ]
    w_res = cluster_groove_chapters(tracks)
    assert w_res["automatic_edit_authorized"] is False
    assert any(
        w["code"] == "IMP-29_excessive_subdivision_pivot" for w in w_res["baseline"]["advisory_warnings"]
    )
    assert w_res["baseline"]["track_ids"] == ["tr_1", "tr_2", "tr_3", "tr_4", "tr_5"]
    assert w_res["clustered"]["subdivision_pivot_fraction"] <= 0.25
    assert not w_res["clustered"]["advisory_warnings"]

    cli_cp = run_cli(tmp_path, "cluster-groove-chapters", {"tracks": tracks})
    assert cli_cp.returncode == 0
    is_err, mcp_res = call_mcp_tool("cluster_groove_chapters", {"tracks": tracks})
    assert is_err is False
    assert (
        mcp_res["clustered"]["subdivision_pivot_fraction"]
        == w_res["clustered"]["subdivision_pivot_fraction"]
    )


# ---------------------------------------------------------------------------
# 8. IMP-30: Pre-Overlap Solo BPM Glide, Safe -dt & Two-Endpoint lag_1/lag_2 Lock
# ---------------------------------------------------------------------------


def test_t5_imp30_pre_overlap_bpm_glide_and_two_endpoint_affine_phase_lock(tmp_path):
    from pocket_music.set_build_als import (
        _tempo_at_beat,
        _validate_tempo_curve_rules,
        build_continuous_tempo_curve,
        solve_all_overlap_phases,
    )

    # 1) Glide outgoing solo BEFORE st_next so overlap plays at dBPM == 0.000; mid-overlap drift fails.
    slots = [
        {"duration_beats": 64.0, "native_bpm": 122.0, "overlap_in": 0.0},
        {"duration_beats": 64.0, "native_bpm": 128.0, "overlap_in": 16.0},
    ]
    tc = build_continuous_tempo_curve(slots)
    ov_samples = [_tempo_at_beat(b, 122.0, tc) for b in np.linspace(48.0, 64.0, 17)]
    assert max(ov_samples) - min(ov_samples) == pytest.approx(0.0, abs=1e-6)
    assert ov_samples[0] == pytest.approx(128.0, abs=1e-4)

    with pytest.raises(PocketError, match=r"(?i)(IMP-11|IMP-30|overlap tempo plateau)"):
        _validate_tempo_curve_rules(
            [
                {"arr_start_beat": 0.0, "arr_end_beat": 64.0},
                {"arr_start_beat": 48.0, "arr_end_beat": 112.0, "overlap_from_prev": 16.0},
            ],
            [(0.0, 64.0), (48.0, 112.0)],
            122.0,
            [(0.0, 122.0), (48.0, 122.0), (64.0, 128.0), (112.0, 128.0)],
            set(),
        )

    # 2) Two-endpoint full-overlap affine solver fixes slope drift (lag_2 != lag_1) across 32 beats
    #    AND handles Track B anchored at 0.0s via safe -dt fallback onto Track A's trailing overlap.
    track_a = synth_groove(tmp_path / "a_124.wav", bpm=124.0, duration_sec=44.0, sr=24000, amp_pad=0.05)
    # Track B drifted (~124.55 BPM) so lag_1 vs lag_2 diverges over 32 beats without affine slope fix.
    track_b = synth_groove(tmp_path / "b_drift.wav", bpm=124.55, duration_sec=40.0, sr=24000, amp_pad=0.05)
    solved = solve_all_overlap_phases(
        [
            {"source_path": str(track_a), "duration_beats": 64.0, "native_bpm": 124.0},
            {
                "source_path": str(track_b),
                "duration_beats": 64.0,
                "native_bpm": 124.0,
                "source_start_sec": 0.0,
                "overlap_from_prev": 32.0,
            },
        ],
        tempo_bpm=124.0,
    )
    ov_slot = solved[1]
    assert ov_slot["overlap_phase_verified"] is True
    assert abs(ov_slot["lag_1_ms"]) <= 15.0
    assert abs(ov_slot["lag_2_ms"]) <= 15.0
    assert abs(ov_slot["lag_2_ms"] - ov_slot["lag_1_ms"]) <= 15.0
    assert len(ov_slot["warp_markers"]) >= 10
    assert ov_slot["warp_markers"][0][0] >= 0.0


# ---------------------------------------------------------------------------
# 9. IMP-31: Bar-1 Beat-1 Quarter-Note Parity mod 4 & Step-0 Kick Lock
# ---------------------------------------------------------------------------


def test_t5_imp31_bar1_beat1_parity_mod4_and_step0_kick_lock(tmp_path):
    from pocket_music.aural_drum_grid import score_bar1_beat1_parity, verify_kick_step0_lock
    from pocket_music.set_build_als import verify_bar1_beat1_parity

    sr = 24000
    bpm = 124.0
    # 1) Aligned q=0 groove passes both rotation & step-0 lock.
    g_q0 = _synth_feel_track(tmp_path / "q0.wav", bpm=bpm, duration_sec=20.0, sr=sr, q_shift_beats=0)
    r_q0 = score_bar1_beat1_parity(str(g_q0), native_bpm=bpm, origin_seconds=0.0)
    assert r_q0["winning_q"] == 0
    assert r_q0["aligned_to_q0"] is True
    assert r_q0["step0_locked"] is True

    # 2) Misaligned q=3 start (downbeat kick & snare rotated by 3 beats) -> caught as winning_q == 3 != 0.
    g_q3 = _synth_feel_track(tmp_path / "q3.wav", bpm=bpm, duration_sec=20.0, sr=sr, q_shift_beats=3)
    r_q3 = score_bar1_beat1_parity(str(g_q3), native_bpm=bpm, origin_seconds=0.0)
    assert r_q3["winning_q"] == 3
    assert r_q3["aligned_to_q0"] is False
    v_q3 = verify_bar1_beat1_parity(str(g_q3), bpm, origin_sec=0.0)
    assert v_q3["recommended_bar_offset_beats"] == 3

    # 3) Half-time q=2 groove locks downbeat kick to winning_q == 2 with halftime_detected=True.
    g_ht = _synth_feel_track(
        tmp_path / "ht.wav", bpm=bpm, duration_sec=20.0, sr=sr, q_shift_beats=2, halftime=True
    )
    r_ht = score_bar1_beat1_parity(str(g_ht), native_bpm=bpm, origin_seconds=0.0)
    assert r_ht["winning_q"] == 2
    assert any(rot["q"] == 2 and rot["halftime_detected"] for rot in r_ht["rotations"])

    # 4) Offbeat step-1 / -110 ms kick transient rejected by verify_kick_step0_lock.
    g_off = _synth_feel_track(
        tmp_path / "off_s1.wav", bpm=bpm, duration_sec=16.0, sr=sr, kick_step_shift=0.25
    )
    lock_off = verify_kick_step0_lock(str(g_off), native_bpm=bpm, beat1_sec=0.0)
    assert lock_off["step0_locked"] is False
    assert lock_off["locked_step"] == 1
    assert lock_off["diagnostic"] == "offbeat_16th_lock"


# ---------------------------------------------------------------------------
# 10. IMP-34: tight_hat_breakbeat Profile (Muffled Bars 1-2, Preview Bars 3-4, Open Post-Swap)
# ---------------------------------------------------------------------------


def test_t5_imp34_tight_hat_breakbeat_muffled_entry_and_post_swap_open(tmp_path):
    from pocket_music.set_audition import _apply_4band_slot_envelopes, set_audition_plan
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    a = _synth_feel_track(tmp_path / "brk_a.wav", bpm=170.0, duration_sec=36.0, sr=24000, bright_hats=True)
    b = _synth_feel_track(tmp_path / "brk_b.wav", bpm=170.0, duration_sec=36.0, sr=24000, bright_hats=True)

    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "brk_set"),
        project_name="TightHatBreakbeat",
        tempo_bpm=170.0,
        slots=[
            {"deck": "A", "source_path": str(a), "duration_beats": 64.0, "native_bpm": 170.0},
            {
                "deck": "B",
                "source_path": str(b),
                "duration_beats": 64.0,
                "native_bpm": 170.0,
                "overlap_from_prev": 32.0,
                "swap_beats": 16.0,
                "transition_mode": "tight_hat_breakbeat",
            },
        ],
    )
    root = _read_als_root(Path(res["als_path"]))
    ids_b = _track_target_ids(root, "Deck B")
    env_b = _track_envelopes(root, "Deck B")
    # Overlap is [32..64]; b_mid = 40; swap = 48.
    assert _env_val_at(env_b[ids_b["lp"]], 32.0) <= 1900.0
    assert _env_val_at(env_b[ids_b["hi"]], 32.0) <= -15.0
    assert 3500.0 <= _env_val_at(env_b[ids_b["lp"]], 40.0) <= 5000.0
    assert _env_val_at(env_b[ids_b["lp"]], 48.0) >= 18000.0
    assert _env_val_at(env_b[ids_b["hi"]], 48.0) >= -0.5

    aud = set_audition_plan(
        build_manifest_path=str(Path(res["als_path"]).parent / "build_manifest.json"),
        output_dir=str(tmp_path / "brk_aud"),
        render_full_set=True,
    )
    assert Path(aud["full_set_render_path"]).is_file()

    # Verify >2800 Hz progression: Bars 1-2 <= 0.05, Bars 3-4 <= 0.29, Post-swap ~ 1.0.
    sr = 24000
    spb = 60.0 / 170.0
    n = round(32.0 * spb * sr)
    t = np.arange(n, dtype=np.float64) / sr
    hi_test = 0.20 * np.sin(2.0 * math.pi * 5000.0 * t)
    pcm = np.column_stack([hi_test, hi_test])
    b_sub = np.linspace(0.0, 32.0, n)
    shaped = _apply_4band_slot_envelopes(
        pcm,
        b_sub,
        0.0,
        32.0,
        "tight_hat_breakbeat",
        32.0,
        16.0,
        "",
        0.0,
        0.0,
        0.0,
        sr,
        stage_headroom=1.0,
    )
    rms_b12 = float(np.sqrt(np.mean(shaped[round(1.0 * spb * sr) : round(6.5 * spb * sr)] ** 2)))
    rms_b34 = float(np.sqrt(np.mean(shaped[round(9.5 * spb * sr) : round(13.5 * spb * sr)] ** 2)))
    rms_post = float(np.sqrt(np.mean(shaped[round(18.0 * spb * sr) : round(28.0 * spb * sr)] ** 2)))
    assert rms_b12 / rms_post <= 0.05
    assert 0.10 <= (rms_b34 / rms_post) <= 0.29


# ---------------------------------------------------------------------------
# 11. IMP-35: Integer-Bar Pre-Roll (pre_beats=8) & Warp-Grid Preservation
# ---------------------------------------------------------------------------


def test_t5_imp35_quantized_preroll_and_warp_grid_preservation_without_resnap(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.dsp_adapters import (
        PROFILE_LIBRUBBERBAND_MIXED_FORMANT,
        build_preroll_warp_markers,
        quantized_pre_roll_beats,
        warp_slice_with_quantized_preroll,
    )
    from pocket_music.set_build_als import prepare_pitch_locked_slot_media, set_build_als

    # 1) Exact integer-bar pre-roll: at 126 BPM, 8 beats = 3.80952381 s (NEVER fixed 4.0 s = 8.4 beats!).
    pr = quantized_pre_roll_beats(start_sec=12.0, src_bpm=126.0, preferred_pre_beats=8, beats_per_bar=4)
    assert pr["pre_beats"] == 8
    assert pr["pre_roll_sec"] == pytest.approx(8.0 * 60.0 / 126.0, abs=1e-6)
    assert abs(pr["pre_roll_sec"] - 4.0) > 0.15

    # 2) Dense warp markers anchor bit-exactly at beat = pre_beats -> t = pre_beats * 60 / play_bpm.
    wms = build_preroll_warp_markers(8, 130.0, 20.0, step_beats=4.0)
    expected_b8_t = round(8.0 * 60.0 / 130.0, 8)
    assert [expected_b8_t, 8.0] in wms

    from pocket_music.dsp_adapters import discover_dsp_adapters

    if not discover_dsp_adapters()["profiles"][PROFILE_LIBRUBBERBAND_MIXED_FORMANT]["available"]:
        pytest.skip("Optional ffmpeg (librubberband) binary unavailable in this environment")

    # 3) End-to-end pre-warped slice + set_build_als preserves loop_start_beat == 8.0 without .aural re-snap!
    src_wav = _synth_feel_track(tmp_path / "src_126.wav", bpm=126.0, duration_sec=36.0, sr=24000)
    aural_p = tmp_path / "src_126.aural"
    aural_build(path=str(src_wav), output_path=str(aural_p), profile="dj_prep")

    wres = warp_slice_with_quantized_preroll(
        str(src_wav),
        str(tmp_path / "warped_130.wav"),
        start_sec=8.0 * (60.0 / 126.0),
        duration_beats=32.0,
        src_bpm=126.0,
        play_bpm=130.0,
        preferred_pre_beats=8,
        tail_pad_beats=12.0,
        target_sr=24000,
        profile=PROFILE_LIBRUBBERBAND_MIXED_FORMANT,
    )
    assert wres["pre_beats"] == 8
    assert wres["loop_start_beat"] == 8.0
    assert wres["new_start_sec"] == pytest.approx(8.0 * 60.0 / 130.0, abs=1e-6)
    assert wres["resnap_allowed"] is False
    assert [round(8.0 * 60.0 / 130.0, 8), 8.0] in wres["warp_markers"]

    prep = prepare_pitch_locked_slot_media(
        tmp_path / "pw_cache",
        src_wav,
        src_bpm=126.0,
        play_bpm=130.0,
        start_sec=8.0 * (60.0 / 126.0),
        duration_beats=32.0,
        pre_beats=8,
        aural_path=aural_p,
    )
    assert prep["pre_beats"] == 8
    assert prep["skip_aural_resnap"] is True
    assert prep["aural_path"] is None
    assert prep["source_start_sec"] == pytest.approx(8.0 * 60.0 / 130.0, abs=1e-6)

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    als_res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "imp35_set"),
        project_name="IMP35_WarpPreserve",
        tempo_bpm=130.0,
        slots=[
            {
                "deck": "A",
                **prep,
                "duration_beats": 32.0,
                # Even with aural_path passed alongside skip_aural_resnap=True, Beat-1 must NOT re-snap!
                "aural_path": str(aural_p),
            }
        ],
    )
    placed = als_res["slots"][0]
    assert placed["loop_start_beat"] == pytest.approx(8.0, abs=1e-6)
    exp_t = 8.0 * 60.0 / 130.0
    assert any(abs(w[0] - exp_t) < 1e-4 and abs(w[1] - 8.0) < 1e-4 for w in placed["warp_markers"])
