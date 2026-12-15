# SPDX-License-Identifier: AGPL-3.0-only
"""Generated-fixture acceptance tests for aural_handoff v2 (four-band, sustained overlap, batching)."""

from __future__ import annotations

import hashlib
import json
import math

import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfiltfilt

from pocket_music import aural_handoff, aural_handoff_batch

SR = 48000


def _sha256(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_flac(path, mono: np.ndarray) -> str:
    stereo = np.stack([mono, mono], axis=1)
    sf.write(path, np.clip(stereo, -0.98, 0.98), SR, format="FLAC", subtype="PCM_16")
    return _sha256(path)


def _synth_kick(rate: int, dur_s: float = 0.08) -> np.ndarray:
    n = round(rate * dur_s)
    t = np.arange(n) / rate
    freq = 55.0 + 55.0 * np.exp(-t / 0.016)
    phase = 2.0 * math.pi * np.cumsum(freq) / rate
    env = np.exp(-t / 0.030) * np.minimum(1.0, t / 0.0015)
    return 0.72 * env * np.sin(phase)


def _synth_hat(rate: int, dur_s: float = 0.04, seed: int = 3) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = round(rate * dur_s)
    t = np.arange(n) / rate
    noise = rng.standard_normal(n)
    sos = butter(2, [5500.0, 10500.0], btype="bandpass", fs=rate, output="sos")
    band = sosfiltfilt(sos, noise)
    band /= max(float(np.sqrt(np.mean(band**2))), 1e-6)
    env = np.exp(-t / 0.012) * np.minimum(1.0, t / 0.001)
    return 0.18 * env * band


def _synth_vocal_tone(rate: int, dur_s: float) -> np.ndarray:
    t = np.arange(round(rate * dur_s)) / rate
    # Centered inside vocal_lead [1000, 4000) Hz.
    return 0.35 * (0.6 * np.sin(2.0 * math.pi * 1600.0 * t) + 0.4 * np.sin(2.0 * math.pi * 2400.0 * t))


def _place(buf: np.ndarray, hit: np.ndarray, start_frame: int, gain: float = 1.0) -> None:
    if start_frame < 0 or start_frame >= len(buf):
        return
    end = min(len(buf), start_frame + len(hit))
    buf[start_frame:end] += gain * hit[: end - start_frame]


def _make_manifest(folder, name: str, deck_arrays: dict[str, np.ndarray], cues: list[dict]):
    mix = np.sum(list(deck_arrays.values()), axis=0)
    peak = max(float(np.max(np.abs(mix))), 1e-6)
    scale = 0.85 / peak if peak > 0.85 else 1.0
    mix = mix * scale

    mix_path = folder / f"{name}_mix.flac"
    mix_sha = _write_flac(mix_path, mix)
    decks = []
    for deck_id, arr in deck_arrays.items():
        p = folder / f"{name}_{deck_id}.flac"
        sha = _write_flac(p, arr * scale)
        decks.append(
            {
                "id": deck_id,
                "path": p.name,
                "sha256": sha,
                "clock_id": f"clk-{name}",
                "rendition": f"rend-{name}",
                "origin_frame": 0,
            }
        )
    manifest = {
        "schema": "pocket.aural-handoff-manifest/v1",
        "clock_id": f"clk-{name}",
        "sample_rate": SR,
        "rendition": f"rend-{name}",
        "alignment_producer": "synthetic-test/1",
        "deck_gain_basis": "common_print_gain",
        "master": {
            "id": "mix",
            "path": mix_path.name,
            "sha256": mix_sha,
            "clock_id": f"clk-{name}",
            "rendition": f"rend-{name}",
            "origin_frame": 0,
        },
        "decks": decks,
        "cues": cues,
    }
    mpath = folder / f"{name}_manifest.json"
    mpath.write_text(json.dumps(manifest, indent=2))
    return mpath


def test_sustained_70ms_kick_flam_vs_clean_hpf_swap(tmp_path):
    """Detects 70 ms sustained kick flam across a 12s blend; clears when incoming kick is HPF'd."""
    dur_s = 12.0
    n = round(SR * dur_s)
    kick = _synth_kick(SR)
    period = 0.5  # 120 BPM

    # Case A: Unfiltered overlapping kicks separated by 70 ms -> flam_detected True.
    deck_a = np.zeros(n)
    deck_b = np.zeros(n)
    t = 0.25
    while t < dur_s - 0.2:
        _place(deck_a, kick, round(t * SR), 0.85)
        _place(deck_b, kick, round((t + 0.070) * SR), 0.85)
        t += period

    m_flam = _make_manifest(
        tmp_path,
        "flam",
        {"deck_a": deck_a, "deck_b": deck_b},
        [
            {
                "id": "swap",
                "frame": round(6.0 * SR),
                "producer": "test/1",
                "expected_low_before": "deck_a",
                "expected_low_after": "deck_b",
                "overlap_bounds": [round(1.0 * SR), round(11.0 * SR)],
            }
        ],
    )
    rep_flam = aural_handoff(manifest_path=str(m_flam), cue_id="swap", bands_profile="four_band")
    so = rep_flam["sustained_overlap"]
    assert so["flam_detected"] is True
    pair = so["kick_flam_pairs"][0]
    assert pair["paired_kicks"] >= 15
    assert 60.0 <= pair["median_lag_ms"] <= 80.0
    assert so["sub_kick_collision_fraction"] >= 0.7

    # Case B: Clean HPF swap at 6.0s (deck_a holds sub+kick before 6s, deck_b holds sub+kick after 6s).
    clean_a = np.zeros(n)
    clean_b = np.zeros(n)
    t_arr = np.arange(n) / SR
    sub = 0.25 * np.sin(2.0 * math.pi * 65.0 * t_arr)
    swap_idx = round(6.0 * SR)
    clean_a[:swap_idx] += sub[:swap_idx]
    clean_b[swap_idx:] += sub[swap_idx:]
    t = 0.25
    while t < dur_s - 0.2:
        if t < 5.95:
            _place(clean_a, kick, round(t * SR), 0.85)
        else:
            _place(clean_b, kick, round(t * SR), 0.85)
        t += period

    m_clean = _make_manifest(
        tmp_path,
        "clean",
        {"deck_a": clean_a, "deck_b": clean_b},
        [
            {
                "id": "swap",
                "frame": round(6.0 * SR),
                "producer": "test/1",
                "expected_low_before": "deck_a",
                "expected_low_after": "deck_b",
                "overlap_bounds": [round(1.0 * SR), round(11.0 * SR)],
            }
        ],
    )
    rep_clean = aural_handoff(manifest_path=str(m_clean), cue_id="swap", bands_profile="four_band")
    assert rep_clean["sustained_overlap"]["flam_detected"] is False
    assert rep_clean["low_ownership"]["before"]["comparison"] == "matches"
    assert rep_clean["low_ownership"]["after"]["comparison"] == "matches"
    assert rep_clean["sustained_overlap"]["sub_kick_collision_fraction"] <= 0.15


def test_vocal_lead_masking_flags_uncarved_and_clears_carved(tmp_path):
    """Vocal/lead masking flags uncarved backing in 1-4 kHz and clears when carved -5 dB."""
    dur_s = 8.0
    vocal = _synth_vocal_tone(SR, dur_s)
    backing_hot = _synth_vocal_tone(SR, dur_s) * 0.95  # within < 0.5 dB -> masked!
    backing_carved = _synth_vocal_tone(SR, dur_s) * (10.0 ** (-6.0 / 20.0))  # -6 dB carved -> clear!

    cue = [{"id": "vox-entry", "frame": round(4.0 * SR), "producer": "test/1", "lead_deck_id": "vocals"}]
    m_hot = _make_manifest(tmp_path, "vox_hot", {"deck_a": backing_hot, "vocals": vocal}, cue)
    m_carved = _make_manifest(tmp_path, "vox_carved", {"deck_a": backing_carved, "vocals": vocal}, cue)

    rep_hot = aural_handoff(manifest_path=str(m_hot), cue_id="vox-entry", bands_profile="four_band", overlap_window_sec=6.0)
    rep_carved = aural_handoff(manifest_path=str(m_carved), cue_id="vox-entry", bands_profile="four_band", overlap_window_sec=6.0)

    assert rep_hot["sustained_overlap"]["vocal_lead_masking"]["masked"] is True
    assert rep_hot["sustained_overlap"]["vocal_lead_masking"]["masking_fraction"] >= 0.8
    assert rep_carved["sustained_overlap"]["vocal_lead_masking"]["masked"] is False
    assert rep_carved["sustained_overlap"]["vocal_lead_masking"]["min_lead_margin_db"] >= 4.5


def test_hi_hat_clash_distinguishes_dual_hot_from_shelf_crossover(tmp_path):
    """4.8-12 kHz clash fraction flags dual-hot hats and drops cleanly with -6 dB tuck."""
    dur_s = 8.0
    n = round(SR * dur_s)
    hat_a = _synth_hat(SR, seed=10)
    hat_b = _synth_hat(SR, seed=20)
    a_hot, b_hot = np.zeros(n), np.zeros(n)
    a_tuck, b_tuck = np.zeros(n), np.zeros(n)
    t = 0.125
    while t < dur_s - 0.1:
        _place(a_hot, hat_a, round(t * SR), 0.9)
        _place(b_hot, hat_b, round((t + 0.01) * SR), 0.9)
        if t < 4.0:
            _place(a_tuck, hat_a, round(t * SR), 0.9)
            _place(b_tuck, hat_b, round((t + 0.01) * SR), 0.9 * 10.0 ** (-6.5 / 20.0))
        else:
            _place(a_tuck, hat_a, round(t * SR), 0.9 * 10.0 ** (-6.5 / 20.0))
            _place(b_tuck, hat_b, round((t + 0.01) * SR), 0.9)
        t += 0.25

    cue = [{"id": "hat-swap", "frame": round(4.0 * SR), "producer": "test/1"}]
    m_hot = _make_manifest(tmp_path, "hat_hot", {"deck_a": a_hot, "deck_b": b_hot}, cue)
    m_tuck = _make_manifest(tmp_path, "hat_tuck", {"deck_a": a_tuck, "deck_b": b_tuck}, cue)

    r_hot = aural_handoff(manifest_path=str(m_hot), cue_id="hat-swap", bands_profile="four_band", overlap_window_sec=6.0)
    r_tuck = aural_handoff(manifest_path=str(m_tuck), cue_id="hat-swap", bands_profile="four_band", overlap_window_sec=6.0)

    assert r_hot["sustained_overlap"]["hi_hat_clash_fraction"] >= 0.75
    assert r_tuck["sustained_overlap"]["hi_hat_clash_fraction"] <= 0.15


def test_multi_cue_batch_hashes_each_print_once(tmp_path):
    """3 cues on one manifest hash each unique print file exactly once."""
    dur_s = 12.0
    n = round(SR * dur_s)
    kick = _synth_kick(SR)
    deck_a, deck_b = np.zeros(n), np.zeros(n)
    t = 0.25
    while t < dur_s - 0.2:
        if t < 6.0:
            _place(deck_a, kick, round(t * SR), 0.85)
        else:
            _place(deck_b, kick, round(t * SR), 0.85)
        t += 0.5

    cues = [
        {"id": "c1", "frame": round(3.0 * SR), "producer": "test/1"},
        {"id": "c2", "frame": round(6.0 * SR), "producer": "test/1", "expected_low_before": "deck_a", "expected_low_after": "deck_b"},
        {"id": "c3", "frame": round(9.0 * SR), "producer": "test/1"},
    ]
    m = _make_manifest(tmp_path, "batch", {"deck_a": deck_a, "deck_b": deck_b}, cues)
    batch = aural_handoff_batch(manifest_path=str(m), bands_profile="four_band", overlap_window_sec=4.0)
    assert batch["schema"] == "pocket.aural-handoff-batch/v1"
    assert batch["hashed_files_count"] == 3  # master + deck_a + deck_b hashed once across all 3 cues
    assert batch["summary"]["total_cues"] == 3
    assert batch["summary"]["flam_cues"] == []
    assert batch["summary"]["low_ownership_mismatches"] == []


def test_v1_backward_compatibility(tmp_path):
    """Default aural_handoff preserves pocket.aural-handoff/v1 method and low/upper bands."""
    dur_s = 6.0
    n = round(SR * dur_s)
    kick = _synth_kick(SR)
    deck_a, deck_b = np.zeros(n), np.zeros(n)
    for k in range(1, 6):
        _place(deck_a, kick, round(k * 0.5 * SR), 0.85)
    for k in range(6, 11):
        _place(deck_b, kick, round(k * 0.5 * SR), 0.85)

    m = _make_manifest(
        tmp_path,
        "v1compat",
        {"deck_a": deck_a, "deck_b": deck_b},
        [{"id": "swap", "frame": round(3.0 * SR), "producer": "test/1", "expected_low_before": "deck_a", "expected_low_after": "deck_b"}],
    )
    rep = aural_handoff(manifest_path=str(m), cue_id="swap")
    assert rep["schema"] == "pocket.aural-handoff/v1"
    assert rep["method"] == "pocket.handoff-band-envelope/v1"
    assert set(rep["bands_hz"].keys()) == {"low", "upper"}
    assert "sustained_overlap" not in rep
    assert "band_ownership" not in rep


def test_imp05_loud_highpassed_vocals_trigger_zero_kick_flams_and_report_aux_leakage(tmp_path):
    """Loud -18 dBFS 380 Hz and 600 Hz vocals yield 0 false flams and stay isolated in aux_sub_leakage."""
    dur_s = 8.0
    n = round(SR * dur_s)
    kick = _synth_kick(SR)
    deck_a = np.zeros(n)
    deck_b = np.zeros(n)
    t = 0.25
    while t < dur_s - 0.2:
        if t < 3.95:
            _place(deck_a, kick, round(t * SR), 0.80)
        else:
            _place(deck_b, kick, round(t * SR), 0.80)
        t += 0.5
    tt = np.arange(n, dtype=np.float64) / SR
    amp_minus18_rms = (10.0 ** (-18.0 / 20.0)) * math.sqrt(2.0)
    vocals = amp_minus18_rms * (
        0.7 * np.sin(2.0 * math.pi * 380.0 * tt) + 0.3 * np.sin(2.0 * math.pi * 600.0 * tt)
    ) * (np.sin(2.0 * math.pi * 2.0 * tt) > 0)

    m = _make_manifest(
        tmp_path,
        "imp05_clean_vocals",
        {"deck_a": deck_a, "deck_b": deck_b, "vocals": vocals},
        [{"id": "c1", "frame": round(4.0 * SR), "producer": "test/1", "overlap_bounds": [round(0.5 * SR), round(7.5 * SR)]}],
    )
    rep = aural_handoff(manifest_path=str(m), cue_id="c1", bands_profile="four_band", lead_deck_id="vocals")
    so = rep["sustained_overlap"]
    assert so["flam_detected"] is False
    assert [p["decks"] for p in so["kick_flam_pairs"]] == [["deck_a", "deck_b"]]
    assert so["kick_flam_pairs"][0]["flam_kicks"] == 0
    assert so["kick_detection_filter"]["pre_lowpass_hz"] == 150.0
    assert so["kick_detection_filter"]["pre_lowpass_order"] == 8
    leak = so["aux_sub_leakage"]["vocals"]
    assert leak["highpassed"] is True
    assert leak["sub_leakage_detected"] is False
    assert leak["physical_kick_attacks"] == 0
    assert so["sub_kick_collision_fraction"] <= 0.15


def test_imp05_unhighpassed_aux_kick_bleed_is_caught(tmp_path):
    """Genuine un-highpassed kick bleed on vocals lane at +65 ms is flagged in aux_sub_leakage and flam_detected."""
    dur_s = 8.0
    n = round(SR * dur_s)
    kick = _synth_kick(SR)
    deck_a = np.zeros(n)
    deck_b = _synth_vocal_tone(SR, dur_s) * 0.25
    vocals = np.zeros(n)
    t = 0.25
    while t < dur_s - 0.2:
        _place(deck_a, kick, round(t * SR), 0.80)
        _place(vocals, kick, round((t + 0.065) * SR), 0.70)
        t += 0.5

    m = _make_manifest(
        tmp_path,
        "imp05_bleed_vocals",
        {"deck_a": deck_a, "deck_b": deck_b, "vocals": vocals},
        [{"id": "c1", "frame": round(4.0 * SR), "producer": "test/1", "overlap_bounds": [round(0.5 * SR), round(7.5 * SR)]}],
    )
    rep = aural_handoff(manifest_path=str(m), cue_id="c1", bands_profile="four_band")
    so = rep["sustained_overlap"]
    leak = so["aux_sub_leakage"]["vocals"]
    assert leak["highpassed"] is False
    assert leak["sub_leakage_detected"] is True
    assert leak["flam_against_main"] is True
    assert leak["physical_kick_attacks"] >= 10
    assert so["flam_detected"] is True


def test_imp05_energy_weighted_vocal_masking_excludes_quiet_breath_cells(tmp_path):
    """Energy-weighted vocal_lead_masking ignores < -38 dBFS breath cells and weights loud phrases higher."""
    dur_s = 10.0
    n = round(SR * dur_s)
    tt = np.arange(n, dtype=np.float64) / SR
    lead = np.zeros(n)
    backing = np.zeros(n)

    # [0.5..3.5s]: loud -16 dBFS vocal phrase, unmasked.
    s0, s1 = round(0.5 * SR), round(3.5 * SR)
    amp_16 = (10.0 ** (-16.0 / 20.0)) * math.sqrt(2.0)
    lead[s0:s1] = amp_16 * np.sin(2.0 * math.pi * 1800.0 * tt[s0:s1])

    # [3.5..4.0s]: quiet -37 dBFS edge cell (>= -38.0 dBFS), masked by -35 dBFS backing.
    e0, e1 = round(3.5 * SR), round(4.0 * SR)
    amp_37 = (10.0 ** (-37.0 / 20.0)) * math.sqrt(2.0)
    amp_35 = (10.0 ** (-35.0 / 20.0)) * math.sqrt(2.0)
    lead[e0:e1] = amp_37 * np.sin(2.0 * math.pi * 1800.0 * tt[e0:e1])
    backing[e0:e1] = amp_35 * np.sin(2.0 * math.pi * 1800.0 * tt[e0:e1])

    # [4.0..9.5s]: quiet -50 dBFS breath (< -38.0 dBFS), hot -25 dBFS backing -> must be excluded.
    b0, b1 = round(4.0 * SR), round(9.5 * SR)
    amp_50 = (10.0 ** (-50.0 / 20.0)) * math.sqrt(2.0)
    amp_25 = (10.0 ** (-25.0 / 20.0)) * math.sqrt(2.0)
    lead[b0:b1] = amp_50 * np.sin(2.0 * math.pi * 1800.0 * tt[b0:b1])
    backing[b0:b1] = amp_25 * np.sin(2.0 * math.pi * 1800.0 * tt[b0:b1])

    m = _make_manifest(
        tmp_path,
        "imp05_weighted_masking",
        {"deck_a": backing, "vocals": lead},
        [{"id": "vox", "frame": round(5.0 * SR), "producer": "test/1", "overlap_bounds": [round(0.5 * SR), round(9.5 * SR)]}],
    )
    rep = aural_handoff(manifest_path=str(m), cue_id="vox", bands_profile="four_band", lead_deck_id="vocals")
    vm = rep["sustained_overlap"]["vocal_lead_masking"]
    assert vm["active_threshold_dbfs"] == -38.0
    assert vm["weighting"] == "linear_band_power"
    assert vm["active_lead_cells"] <= 8
    assert vm["masked_cells"] == 1
    assert vm["unweighted_masking_fraction"] >= 0.12
    assert vm["masking_fraction"] < 0.05
    assert vm["masked"] is False

    # All-quiet lead (< -38 dBFS everywhere) cleanly produces 0 active cells and finite JSON.
    quiet_lead = (10.0 ** (-48.0 / 20.0)) * np.sin(2.0 * math.pi * 1800.0 * tt)
    m_quiet = _make_manifest(
        tmp_path,
        "imp05_all_quiet",
        {"deck_a": backing, "vocals": quiet_lead},
        [{"id": "vox", "frame": round(5.0 * SR), "producer": "test/1", "overlap_bounds": [round(0.5 * SR), round(9.5 * SR)]}],
    )
    rep_q = aural_handoff(manifest_path=str(m_quiet), cue_id="vox", bands_profile="four_band", lead_deck_id="vocals")
    vm_q = rep_q["sustained_overlap"]["vocal_lead_masking"]
    assert vm_q["active_lead_cells"] == 0
    assert vm_q["masking_fraction"] == 0.0
    assert vm_q["min_lead_margin_db"] is None
    assert vm_q["masked"] is False
    json.dumps(rep_q, allow_nan=False)


def test_imp05_steady_65hz_sub_hum_triggers_zero_false_kicks(tmp_path):
    """Steady -30 dBFS 65 Hz sub hum on aux reports sub leakage without hallucinating kick flams."""
    dur_s = 8.0
    n = round(SR * dur_s)
    tt = np.arange(n, dtype=np.float64) / SR
    kick = _synth_kick(SR)
    deck_a = np.zeros(n)
    deck_b = np.zeros(n)
    t = 0.25
    while t < dur_s - 0.2:
        if t < 3.95:
            _place(deck_a, kick, round(t * SR), 0.80)
        else:
            _place(deck_b, kick, round(t * SR), 0.80)
        t += 0.5
    aux_hum = (10.0 ** (-30.0 / 20.0)) * math.sqrt(2.0) * np.sin(2.0 * math.pi * 65.0 * tt)

    m = _make_manifest(
        tmp_path,
        "imp05_steady_hum",
        {"deck_a": deck_a, "deck_b": deck_b, "aux": aux_hum},
        [{"id": "c1", "frame": round(4.0 * SR), "producer": "test/1", "overlap_bounds": [round(0.5 * SR), round(7.5 * SR)]}],
    )
    rep = aural_handoff(manifest_path=str(m), cue_id="c1", bands_profile="four_band")
    so = rep["sustained_overlap"]
    leak = so["aux_sub_leakage"]["aux"]
    assert leak["sub_leakage_detected"] is True
    assert leak["physical_kick_attacks"] == 0
    assert leak["flam_against_main"] is False
    assert so["flam_detected"] is False


def test_imp05_smooth_200ms_fade_sub_pad_triggers_no_flam(tmp_path):
    """Smooth 200 ms fade-in/out -24 dBFS 65 Hz sub pad on deck_b does not trigger false kick flams."""
    dur_s = 8.0
    n = round(SR * dur_s)
    tt = np.arange(n, dtype=np.float64) / SR
    kick = _synth_kick(SR)
    deck_a = np.zeros(n)
    t = 0.25
    while t < dur_s - 0.2:
        _place(deck_a, kick, round(t * SR), 0.80)
        t += 0.5
    env200 = np.minimum(1.0, tt / 0.200) * np.minimum(1.0, (dur_s - tt) / 0.200)
    deck_b = (10.0 ** (-24.0 / 20.0)) * math.sqrt(2.0) * np.sin(2.0 * math.pi * 65.0 * tt) * env200

    m = _make_manifest(
        tmp_path,
        "imp05_fade_pad",
        {"deck_a": deck_a, "deck_b": deck_b},
        [{"id": "c1", "frame": round(4.0 * SR), "producer": "test/1", "overlap_bounds": [round(0.2 * SR), round(7.8 * SR)]}],
    )
    rep = aural_handoff(manifest_path=str(m), cue_id="c1", bands_profile="four_band")
    so = rep["sustained_overlap"]
    assert so["flam_detected"] is False
    assert so["kick_flam_pairs"][0]["flam_kicks"] == 0


def test_imp05_180hz_and_200hz_bass_transients_rejected_by_dominance_gate(tmp_path):
    """180 Hz (5 ms attack) and 200 Hz (1.5 ms attack) bass transients at +55 ms are rejected as non-kicks."""
    dur_s = 8.0
    n = round(SR * dur_s)
    kick = _synth_kick(SR)
    deck_a = np.zeros(n)
    deck_b = _synth_vocal_tone(SR, dur_s) * 0.20
    t = 0.25
    while t < dur_s - 0.2:
        _place(deck_a, kick, round(t * SR), 0.80)
        t += 0.5

    for freq_hz, att_s, tag in ((180.0, 0.005, "180hz"), (200.0, 0.0015, "200hz")):
        tb = np.arange(round(0.12 * SR), dtype=np.float64) / SR
        bass_hit = 0.65 * np.exp(-tb / 0.035) * np.minimum(1.0, tb / att_s) * np.sin(2.0 * math.pi * freq_hz * tb)
        aux = np.zeros(n)
        tb_pos = 0.25
        while tb_pos < dur_s - 0.2:
            _place(aux, bass_hit, round((tb_pos + 0.055) * SR))
            tb_pos += 0.5
        m = _make_manifest(
            tmp_path,
            f"imp05_bass_{tag}",
            {"deck_a": deck_a, "deck_b": deck_b, "aux": aux},
            [{"id": "c1", "frame": round(4.0 * SR), "producer": "test/1", "overlap_bounds": [round(0.5 * SR), round(7.5 * SR)]}],
        )
        rep = aural_handoff(manifest_path=str(m), cue_id="c1", bands_profile="four_band")
        so = rep["sustained_overlap"]
        leak = so["aux_sub_leakage"]["aux"]
        assert leak["physical_kick_attacks"] == 0
        assert leak["rejected_mid_attacks"] >= 10
        assert leak["flam_against_main"] is False
        assert so["flam_detected"] is False


def test_imp05_batch_v1_with_cue_overlap_bounds_reports_v2_method(tmp_path):
    """aural_handoff_batch aligns top-level method to v2 when bands_profile='v1' and cues declare overlap_bounds."""
    dur_s = 8.0
    n = round(SR * dur_s)
    kick = _synth_kick(SR)
    deck_a, deck_b = np.zeros(n), np.zeros(n)
    t = 0.25
    while t < dur_s - 0.2:
        _place(deck_a if t < 4.0 else deck_b, kick, round(t * SR), 0.80)
        t += 0.5

    m_ov = _make_manifest(
        tmp_path,
        "batch_v1_ov",
        {"deck_a": deck_a, "deck_b": deck_b},
        [{"id": "c1", "frame": round(4.0 * SR), "producer": "test/1", "overlap_bounds": [round(0.5 * SR), round(7.5 * SR)]}],
    )
    batch_ov = aural_handoff_batch(manifest_path=str(m_ov), bands_profile="v1", overlap_window_sec=None)
    single_ov = aural_handoff(manifest_path=str(m_ov), cue_id="c1", bands_profile="v1")
    assert batch_ov["method"] == "pocket.handoff-band-envelope/v2"
    assert batch_ov["cues"][0]["method"] == "pocket.handoff-band-envelope/v2"
    assert batch_ov["method"] == single_ov["method"]

    m_plain = _make_manifest(
        tmp_path,
        "batch_v1_plain",
        {"deck_a": deck_a, "deck_b": deck_b},
        [{"id": "c1", "frame": round(4.0 * SR), "producer": "test/1"}],
    )
    batch_plain = aural_handoff_batch(manifest_path=str(m_plain), bands_profile="v1", overlap_window_sec=None)
    assert batch_plain["method"] == "pocket.handoff-band-envelope/v1"


def test_imp05_vocal_and_pad_bleed_kicks_detected_while_mid_bass_transients_stay_rejected(tmp_path):
    """Baseline-subtracted dominance catches <125 Hz kick bleed over -14 dBFS vocals/-12 dBFS pads while rejecting 160-200 Hz bass."""
    from pocket_music.aural_handoff import _detect_physical_kicks

    dur_s = 8.0
    n = round(SR * dur_s)
    tt = np.arange(n, dtype=np.float64) / SR
    tk = np.arange(round(0.09 * SR), dtype=np.float64) / SR
    kick = (
        np.exp(-tk / 0.030)
        * np.minimum(1.0, tk / 0.0015)
        * np.sin(2.0 * math.pi * np.cumsum(55.0 + 125.0 * np.exp(-tk / 0.016)) / SR)
    )
    amp14 = (10.0 ** (-14.0 / 20.0)) * math.sqrt(2.0)
    amp12 = (10.0 ** (-12.0 / 20.0)) * math.sqrt(2.0)
    vox14 = amp14 * (0.6 * np.sin(2.0 * math.pi * 350.0 * tt) + 0.4 * np.sin(2.0 * math.pi * 600.0 * tt))
    pad12 = amp12 * np.sin(2.0 * math.pi * 220.0 * tt)

    deck_a = np.zeros(n)
    vox_bleed = vox14.copy()
    pad_kicks = pad12.copy()
    t = 0.5
    while t < dur_s - 0.3:
        _place(deck_a, kick, round(t * SR), 0.80)
        _place(vox_bleed, kick, round((t + 0.065) * SR), 0.25)
        _place(pad_kicks, kick, round(t * SR), 0.45)
        t += 0.5

    m_bleed = _make_manifest(
        tmp_path,
        "imp05_vox_bleed_025",
        {"deck_a": deck_a, "vocals": vox_bleed},
        [{"id": "c1", "frame": round(4.0 * SR), "producer": "test/1", "overlap_bounds": [round(0.5 * SR), round(7.5 * SR)]}],
    )
    rep = aural_handoff(manifest_path=str(m_bleed), cue_id="c1", bands_profile="four_band")
    leak = rep["sustained_overlap"]["aux_sub_leakage"]["vocals"]
    assert leak["physical_kick_attacks"] >= 12
    assert leak["flam_against_main"] is True
    assert rep["sustained_overlap"]["flam_detected"] is True

    detected_pad, _ = _detect_physical_kicks(np.stack([pad_kicks, pad_kicks], axis=1), SR)
    assert len(detected_pad) >= 12

    for freq_hz in (160.0, 180.0, 200.0):
        tb = np.arange(round(0.12 * SR), dtype=np.float64) / SR
        bass_hit = 0.65 * np.exp(-tb / 0.035) * np.minimum(1.0, tb / 0.0015) * np.sin(2.0 * math.pi * freq_hz * tb)
        for base, tag in ((np.zeros(n), "solo"), (vox14, "vox14"), (pad12, "pad12")):
            sig = base.copy()
            tb_pos = 0.5
            while tb_pos < dur_s - 0.3:
                _place(sig, bass_hit, round(tb_pos * SR))
                tb_pos += 0.5
            k_bad, stats_bad = _detect_physical_kicks(np.stack([sig, sig], axis=1), SR)
            assert len(k_bad) == 0, (freq_hz, tag, stats_bad)
            assert stats_bad["rejected_mid_dominant"] >= 12, (freq_hz, tag, stats_bad)


def test_imp05_edge_beat1_kicks_short_slices_and_fade_hum_suppression(tmp_path):
    """Beat-1 t=0 kicks over -18 dBFS 65 Hz pad and 80-100 ms short slices detect while steady/fade sines stay 0."""
    from pocket_music.aural_handoff import _detect_physical_kicks

    tk = np.arange(round(0.09 * SR), dtype=np.float64) / SR
    kick = (
        np.exp(-tk / 0.030)
        * np.minimum(1.0, tk / 0.0015)
        * np.sin(2.0 * math.pi * np.cumsum(55.0 + 125.0 * np.exp(-tk / 0.016)) / SR)
    )
    amp18 = (10.0 ** (-18.0 / 20.0)) * math.sqrt(2.0)
    t0_buf = amp18 * np.sin(2.0 * math.pi * 65.0 * np.arange(round(0.5 * SR), dtype=np.float64) / SR)
    t0_buf[: len(kick)] += 0.80 * kick
    k_t0, _ = _detect_physical_kicks(np.stack([t0_buf, t0_buf], axis=1), SR)
    assert len(k_t0) == 1

    short80 = np.zeros(round(0.080 * SR), dtype=np.float64)
    short80[: len(kick[: len(short80)])] = 0.80 * kick[: len(short80)]
    short100 = np.zeros(round(0.100 * SR), dtype=np.float64)
    s15 = round(0.015 * SR)
    short100[s15:] = 0.80 * kick[: len(short100) - s15]
    assert len(_detect_physical_kicks(np.stack([short80, short80], axis=1), SR)[0]) == 1
    assert len(_detect_physical_kicks(np.stack([short100, short100], axis=1), SR)[0]) == 1

    dur_s = 8.0
    n = round(dur_s * SR)
    tt = np.arange(n, dtype=np.float64) / SR
    env100 = np.minimum(1.0, tt / 0.100) * np.minimum(1.0, (dur_s - tt) / 0.100)
    env200 = np.minimum(1.0, tt / 0.200) * np.minimum(1.0, (dur_s - tt) / 0.200)
    for arr in (
        (10.0 ** (-24.0 / 20.0)) * math.sqrt(2.0) * np.sin(2.0 * math.pi * 40.0 * tt),
        (10.0 ** (-30.0 / 20.0)) * math.sqrt(2.0) * np.sin(2.0 * math.pi * 65.0 * tt),
        (10.0 ** (-24.0 / 20.0)) * math.sqrt(2.0) * np.sin(2.0 * math.pi * 80.0 * tt),
        amp18 * np.sin(2.0 * math.pi * 40.0 * tt) * env100,
        amp18 * np.sin(2.0 * math.pi * 40.0 * tt) * env200,
    ):
        assert len(_detect_physical_kicks(np.stack([arr, arr], axis=1), SR)[0]) == 0


def test_imp05_aux_highpassed_flag_and_trailing_partial_overlap_cell(tmp_path):
    """Highpassed 160-180 Hz bass transients report highpassed=True, -42 dBFS 65 Hz hum False, and 0.3 s tail catches masking."""
    dur_s = 8.0
    n = round(SR * dur_s)
    tt = np.arange(n, dtype=np.float64) / SR
    kick = _synth_kick(SR)
    deck_a = np.zeros(n)
    t = 0.5
    while t < dur_s - 0.3:
        _place(deck_a, kick, round(t * SR), 0.80)
        t += 0.5

    for freq_hz, tag in ((160.0, "160"), (180.0, "180")):
        tb = np.arange(round(0.12 * SR), dtype=np.float64) / SR
        bass_hit = 0.36 * np.exp(-tb / 0.035) * np.minimum(1.0, tb / 0.0015) * np.sin(2.0 * math.pi * freq_hz * tb)
        aux = np.zeros(n)
        t_pos = 0.5
        while t_pos < dur_s - 0.3:
            _place(aux, bass_hit, round((t_pos + 0.055) * SR))
            t_pos += 0.5
        m_hp = _make_manifest(
            tmp_path,
            f"imp05_hp_{tag}",
            {"deck_a": deck_a, "aux": aux},
            [{"id": "c1", "frame": round(4.0 * SR), "producer": "test/1", "overlap_bounds": [round(0.5 * SR), round(7.5 * SR)]}],
        )
        leak = aural_handoff(manifest_path=str(m_hp), cue_id="c1", bands_profile="four_band")["sustained_overlap"]["aux_sub_leakage"]["aux"]
        assert leak["physical_kick_attacks"] == 0
        assert leak["sub_leakage_detected"] is False
        assert leak["highpassed"] is True

    hum42 = (10.0 ** (-42.0 / 20.0)) * math.sqrt(2.0) * np.sin(2.0 * math.pi * 65.0 * tt)
    m_hum = _make_manifest(
        tmp_path,
        "imp05_hum42",
        {"deck_a": deck_a, "aux": hum42},
        [{"id": "c1", "frame": round(4.0 * SR), "producer": "test/1", "overlap_bounds": [round(0.5 * SR), round(7.5 * SR)]}],
    )
    leak_hum = aural_handoff(manifest_path=str(m_hum), cue_id="c1", bands_profile="four_band")["sustained_overlap"]["aux_sub_leakage"]["aux"]
    assert leak_hum["highpassed"] is False

    # Trailing 0.3 s masked vocal burst in a 1.3 s overlap must not be dropped.
    n2 = round(3.0 * SR)
    tt2 = np.arange(n2, dtype=np.float64) / SR
    lead = np.zeros(n2)
    backing = np.zeros(n2)
    s0, s1, s2 = round(0.5 * SR), round(1.5 * SR), round(1.8 * SR)
    lead[s0:s1] = (10.0 ** (-24.0 / 20.0)) * math.sqrt(2.0) * np.sin(2.0 * math.pi * 1800.0 * tt2[s0:s1])
    lead[s1:s2] = (10.0 ** (-12.0 / 20.0)) * math.sqrt(2.0) * np.sin(2.0 * math.pi * 1800.0 * tt2[s1:s2])
    backing[s1:s2] = (10.0 ** (-10.0 / 20.0)) * math.sqrt(2.0) * np.sin(2.0 * math.pi * 1800.0 * tt2[s1:s2])
    m_tail = _make_manifest(
        tmp_path,
        "imp05_tail_03",
        {"deck_a": backing, "vocals": lead},
        [{"id": "c1", "frame": round(1.15 * SR), "producer": "test/1", "lead_deck_id": "vocals", "overlap_bounds": [s0, s2]}],
    )
    vm = aural_handoff(manifest_path=str(m_tail), cue_id="c1", bands_profile="four_band")["sustained_overlap"]["vocal_lead_masking"]
    assert vm["active_lead_cells"] == 3
    assert vm["masked_cells"] == 1
    assert vm["masked"] is True


def test_imp05_vibrato_vocal_kick_bleed_vs_180hz_bass_over_200hz_pad(tmp_path):
    """Vibrato -14 dBFS vocal (380+-25 Hz) + g=0.25 kick bleed is caught while 180 Hz bass over -12 dBFS 200 Hz pad stays rejected."""
    from pocket_music.aural_handoff import _detect_physical_kicks

    dur_s = 8.0
    n = round(SR * dur_s)
    tt = np.arange(n, dtype=np.float64) / SR
    tk = np.arange(round(0.09 * SR), dtype=np.float64) / SR
    kick = (
        np.exp(-tk / 0.030)
        * np.minimum(1.0, tk / 0.0015)
        * np.sin(2.0 * math.pi * np.cumsum(55.0 + 125.0 * np.exp(-tk / 0.016)) / SR)
    )
    amp14 = (10.0 ** (-14.0 / 20.0)) * math.sqrt(2.0)
    vib_phase = 2.0 * math.pi * np.cumsum(380.0 + 25.0 * np.sin(2.0 * math.pi * 5.0 * tt)) / SR
    vib_vox = amp14 * np.sin(vib_phase)

    deck_a = np.zeros(n)
    vox_bleed = vib_vox.copy()
    t = 0.5
    while t < dur_s - 0.3:
        _place(deck_a, kick, round(t * SR), 0.80)
        _place(vox_bleed, kick, round((t + 0.065) * SR), 0.25)
        t += 0.5

    m_vib = _make_manifest(
        tmp_path,
        "imp05_vib_bleed",
        {"deck_a": deck_a, "vocals": vox_bleed},
        [{"id": "c1", "frame": round(4.0 * SR), "producer": "test/1", "overlap_bounds": [round(0.5 * SR), round(7.5 * SR)]}],
    )
    rep = aural_handoff(manifest_path=str(m_vib), cue_id="c1", bands_profile="four_band")
    so = rep["sustained_overlap"]
    assert so["flam_detected"] is True
    assert so["aux_sub_leakage"]["vocals"]["physical_kick_attacks"] >= 12
    assert so["aux_sub_leakage"]["vocals"]["flam_against_main"] is True

    amp12 = (10.0 ** (-12.0 / 20.0)) * math.sqrt(2.0)
    pad200 = amp12 * np.sin(2.0 * math.pi * 200.0 * tt)
    tb = np.arange(round(0.12 * SR), dtype=np.float64) / SR
    bass180 = 0.65 * np.exp(-tb / 0.035) * np.minimum(1.0, tb / 0.005) * np.sin(2.0 * math.pi * 180.0 * tb)
    sig_bass = pad200.copy()
    tb_pos = 0.5
    while tb_pos < dur_s - 0.3:
        _place(sig_bass, bass180, round(tb_pos * SR))
        tb_pos += 0.5
    k_bad, stats_bad = _detect_physical_kicks(np.stack([sig_bass, sig_bass], axis=1), SR)
    assert len(k_bad) == 0
    assert stats_bad["rejected_mid_dominant"] >= 12


def test_imp05_sub_hum_plus_loud_vocal_highpassed_and_asymmetric_compare_method(tmp_path):
    """Un-highpassed -40 dBFS 65 Hz hum + -20 dBFS 380 Hz vocal reports highpassed=False; 150 Hz HPF reports True; asymmetric compare reports v2."""
    dur_s = 6.0
    n = round(SR * dur_s)
    tt = np.arange(n, dtype=np.float64) / SR
    kick = _synth_kick(SR)
    deck_a = np.zeros(n)
    deck_b = np.zeros(n)
    t = 0.5
    while t < dur_s - 0.3:
        _place(deck_a if t < 3.0 else deck_b, kick, round(t * SR), 0.80)
        t += 0.5

    amp40 = (10.0 ** (-40.0 / 20.0)) * math.sqrt(2.0)
    amp20 = (10.0 ** (-20.0 / 20.0)) * math.sqrt(2.0)
    vox_hum = amp40 * np.sin(2.0 * math.pi * 65.0 * tt) + amp20 * np.sin(2.0 * math.pi * 380.0 * tt)
    sos_hp = butter(4, 150.0, btype="highpass", fs=SR, output="sos")
    vox_hpf = sosfiltfilt(sos_hp, vox_hum)

    m_raw = _make_manifest(
        tmp_path,
        "hum40_vox20_raw",
        {"deck_a": deck_a, "deck_b": deck_b, "vocals": vox_hum},
        [{"id": "c1", "frame": round(3.0 * SR), "producer": "test/1", "overlap_bounds": [round(0.5 * SR), round(5.5 * SR)]}],
    )
    leak_raw = aural_handoff(manifest_path=str(m_raw), cue_id="c1", bands_profile="four_band")["sustained_overlap"]["aux_sub_leakage"]["vocals"]
    assert leak_raw["physical_kick_attacks"] == 0
    assert leak_raw["highpassed"] is False

    m_hpf = _make_manifest(
        tmp_path,
        "hum40_vox20_hpf",
        {"deck_a": deck_a, "deck_b": deck_b, "vocals": vox_hpf},
        [{"id": "c1", "frame": round(3.0 * SR), "producer": "test/1", "overlap_bounds": [round(0.5 * SR), round(5.5 * SR)]}],
    )
    leak_hpf = aural_handoff(manifest_path=str(m_hpf), cue_id="c1", bands_profile="four_band")["sustained_overlap"]["aux_sub_leakage"]["vocals"]
    assert leak_hpf["physical_kick_attacks"] == 0
    assert leak_hpf["highpassed"] is True

    # Asymmetric compare_manifest_path: candidate cue declares overlap_bounds -> v2 top-level method.
    m_ref = _make_manifest(
        tmp_path,
        "cmp_ref",
        {"deck_a": deck_a, "deck_b": deck_b},
        [{"id": "swap", "frame": round(3.0 * SR), "producer": "test/1", "expected_low_before": "deck_a", "expected_low_after": "deck_b"}],
    )
    m_cand = _make_manifest(
        tmp_path,
        "cmp_cand",
        {"deck_a": deck_a, "deck_b": deck_b},
        [{"id": "swap", "frame": round(3.0 * SR), "producer": "test/1", "expected_low_before": "deck_a", "expected_low_after": "deck_b", "overlap_bounds": [round(0.5 * SR), round(5.5 * SR)]}],
    )
    d_ref = json.loads(m_ref.read_text())
    d_cand = json.loads(m_cand.read_text())
    d_cand["clock_id"] = d_ref["clock_id"]
    for item in [d_cand["master"], *d_cand["decks"]]:
        item["clock_id"] = d_ref["clock_id"]
    m_cand.write_text(json.dumps(d_cand, indent=2))

    cmp_rep = aural_handoff(manifest_path=str(m_ref), cue_id="swap", compare_manifest_path=str(m_cand))
    assert cmp_rep["reference"]["method"] == "pocket.handoff-band-envelope/v1"
    assert cmp_rep["candidate"]["method"] == "pocket.handoff-band-envelope/v2"
    assert cmp_rep["method"] == "pocket.handoff-band-envelope/v2"


def test_imp05_boundary_safety_short_low_sr_and_80ms_15ms_kick():
    """Low-SR tail kick, <64-frame _kick_transient_low_over_mid, and 80 ms slice @15 ms execute safely and accurately."""
    from pocket_music.aural_handoff import _detect_physical_kicks, _kick_transient_low_over_mid

    assert _kick_transient_low_over_mid(np.ones((55, 2), dtype=np.float64), 0, 1000) == (-120.0, 0.0)

    sr_low = 600
    tail_buf = np.zeros((120, 2), dtype=np.float64)
    tk_low = np.arange(15, dtype=np.float64) / sr_low
    tail_buf[105:120, :] = (0.85 * np.sin(2.0 * math.pi * 80.0 * tk_low) * np.exp(-tk_low / 0.015))[:, None]
    k_low, _ = _detect_physical_kicks(tail_buf, sr_low)
    assert isinstance(k_low, list)

    tk = np.arange(round(0.09 * SR), dtype=np.float64) / SR
    kick = (
        np.exp(-tk / 0.030)
        * np.minimum(1.0, tk / 0.0015)
        * np.sin(2.0 * math.pi * np.cumsum(55.0 + 125.0 * np.exp(-tk / 0.016)) / SR)
    )
    short80_15ms = np.zeros(round(0.080 * SR), dtype=np.float64)
    s15 = round(0.015 * SR)
    short80_15ms[s15:] = 0.80 * kick[: len(short80_15ms) - s15]
    k80, _ = _detect_physical_kicks(np.stack([short80_15ms, short80_15ms], axis=1), SR)
    assert len(k80) == 1



