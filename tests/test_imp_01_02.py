# SPDX-License-Identifier: AGPL-3.0-only
"""Acceptance tests for IMP-01 (polyrhythm-safe drift + complex-phasor BPM + adaptive warps)
and IMP-02 (signal.loudness BS.1770-4 layer + opt-in headroom_contour gain staging).
"""

from __future__ import annotations

import gzip
import math
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import soundfile as sf

from pocket_music.aural_build import aural_build
from pocket_music.aural_drum_grid import (
    _classify_drift,
    compute_beat_locked_warps,
    compute_zero_phase_grid_lock,
    reconcile_grid_hypotheses,
)
from pocket_music.aural_signal import (
    LOUDNESS_LAYER,
    LOUDNESS_PRODUCER,
    measure_loudness_pcm,
    read_loudness_profile,
)
from pocket_music.aural_store import aural_inspect, aural_query
from pocket_music.set_build_als import set_build_als


def _synth_groove(
    path: Path,
    *,
    bpm: float,
    duration_sec: float,
    sr: int = 48000,
    amp_kick: float = 0.7,
    amp_snare: float = 0.45,
    amp_pad: float = 0.08,
    syncopated: bool = False,
) -> None:
    n = int(round(duration_sec * sr))
    t = np.arange(n, dtype=np.float64) / sr
    sig = amp_pad * np.sin(2.0 * math.pi * 220.0 * t)
    period = 60.0 / bpm
    rng = np.random.default_rng(42)

    # Kick burst (65 Hz) & snare burst (1.8 kHz noise)
    k_len = int(0.08 * sr)
    k_t = np.arange(k_len) / sr
    kick = amp_kick * np.sin(2.0 * math.pi * 65.0 * k_t) * np.exp(-k_t / 0.025)

    s_len = int(0.06 * sr)
    s_t = np.arange(s_len) / sr
    snare = amp_snare * np.sin(2.0 * math.pi * 1800.0 * s_t) * np.exp(-s_t / 0.018)
    snare *= 0.7 + 0.3 * rng.uniform(-1.0, 1.0, size=s_len)

    beat = 0
    while beat * period + 0.1 < duration_sec:
        pos = int(round(beat * period * sr))
        # On syncopated tracks, add dotted-8th (0.75 beat) ghost kicks on alternating bars.
        if not syncopated or (beat % 4 in (0, 2)):
            sig[pos : pos + k_len] += kick
        if syncopated and (beat % 4 == 0):
            g_pos = int(round((beat + 0.75) * period * sr))
            if g_pos + k_len < n:
                sig[g_pos : g_pos + k_len] += 0.75 * kick
            g2_pos = int(round((beat + 1.5) * period * sr))
            if g2_pos + k_len < n:
                sig[g2_pos : g2_pos + k_len] += 0.65 * kick
        if beat % 2 == 1:
            sig[pos : pos + s_len] += snare
        beat += 1

    stereo = np.column_stack([sig, sig])
    sf.write(str(path), stereo, sr, subtype="PCM_24")


def _write_minimal_template_als(path: Path) -> None:
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<Ableton MajorVersion="5" MinorVersion="12.0_12049">
  <LiveSet>
    <Tracks>
      <AudioTrack Id="1">
        <Name><EffectiveName Value="Deck A"/></Name>
        <AutomationEnvelopes><Envelopes/></AutomationEnvelopes>
        <DeviceChain>
          <MainSequencer><Sample><ArrangerAutomation><Events>
            <AudioClip Id="0" Time="0">
              <CurrentStart Value="0"/><CurrentEnd Value="16"/>
              <Loop><LoopStart Value="0"/><LoopEnd Value="16"/><LoopOn Value="false"/></Loop>
              <Name Value="Template"/><IsWarped Value="true"/><SampleVolume Value="0.85"/>
              <SampleRef><DefaultDuration Value="48000"/><DefaultSampleRate Value="48000"/>
                <FileRef><RelativePathType Value="1"/><RelativePath Value=""/><Path Value=""/><OriginalFileSize Value="0"/></FileRef>
              </SampleRef>
              <WarpMarkers><WarpMarker Id="0" SecTime="0" BeatTime="0"/><WarpMarker Id="1" SecTime="1" BeatTime="2"/></WarpMarkers>
            </AudioClip>
          </Events></ArrangerAutomation></Sample></MainSequencer>
          <Mixer>
            <Volume><AutomationTarget Id="101"/></Volume>
            <Sends>
              <TrackSendHolder Id="0"><Send><AutomationTarget Id="102"/></Send></TrackSendHolder>
              <TrackSendHolder Id="1"><Send><AutomationTarget Id="103"/></Send></TrackSendHolder>
            </Sends>
          </Mixer>
          <DeviceChain><Devices><Eq8 Id="10">
            <Bands.0><ParameterA><Freq><AutomationTarget Id="104"/></Freq></ParameterA></Bands.0>
            <Bands.2><ParameterA><Gain><AutomationTarget Id="105"/></Gain></ParameterA></Bands.2>
            <Bands.3><ParameterA><Gain><AutomationTarget Id="106"/></Gain></ParameterA></Bands.3>
          </Eq8></Devices></DeviceChain>
        </DeviceChain>
      </AudioTrack>
      <AudioTrack Id="2">
        <Name><EffectiveName Value="Deck B"/></Name>
        <AutomationEnvelopes><Envelopes/></AutomationEnvelopes>
        <DeviceChain>
          <MainSequencer><Sample><ArrangerAutomation><Events/></ArrangerAutomation></Sample></MainSequencer>
          <Mixer>
            <Volume><AutomationTarget Id="201"/></Volume>
            <Sends>
              <TrackSendHolder Id="0"><Send><AutomationTarget Id="202"/></Send></TrackSendHolder>
              <TrackSendHolder Id="1"><Send><AutomationTarget Id="203"/></Send></TrackSendHolder>
            </Sends>
          </Mixer>
          <DeviceChain><Devices><Eq8 Id="20">
            <Bands.0><ParameterA><Freq><AutomationTarget Id="204"/></Freq></ParameterA></Bands.0>
            <Bands.2><ParameterA><Gain><AutomationTarget Id="205"/></Gain></ParameterA></Bands.2>
            <Bands.3><ParameterA><Gain><AutomationTarget Id="206"/></Gain></ParameterA></Bands.3>
          </Eq8></Devices></DeviceChain>
        </DeviceChain>
      </AudioTrack>
    </Tracks>
    <MainTrack>
      <AutomationEnvelopes><Envelopes/></AutomationEnvelopes>
      <DeviceChain><Mixer><Tempo><Manual Value="124.0"/><AutomationTarget Id="900"/></Tempo></Mixer></DeviceChain>
    </MainTrack>
  </LiveSet>
</Ableton>"""
    with gzip.open(path, "wb") as gz:
        gz.write(xml.encode("utf-8"))


def test_imp01_polyrhythm_safe_drift_classifier() -> None:
    # 1. Steady 128 BPM groove with a syncopated 4:3 dotted-eighth middle window -> constant_grid.
    period = 60.0 / 128.0
    kicks = []
    t = 0.0
    while t < 65.0:
        if 20.0 <= t < 38.0:
            kicks.extend([t, t + 0.75 * period, t + 1.5 * period])
            t += 2.0 * period
        else:
            kicks.append(t)
            t += period
    drift_sync, _ = _classify_drift(np.array(kicks), 65.0, None, ref_bpm=128.0)
    assert drift_sync == "constant_grid", f"Expected constant_grid, got {drift_sync}"

    # 2. Genuine tempo jump (120 -> 128 BPM at 30s) -> piecewise_drift.
    t1 = np.arange(0.0, 30.0, 60.0 / 120.0)
    t2 = np.arange(30.0, 65.0, 60.0 / 128.0)
    drift_jump, _ = _classify_drift(np.concatenate([t1, t2]), 65.0, None, ref_bpm=124.0)
    assert drift_jump in ("piecewise_drift", "live_rubato"), f"Expected drift on 120->128 jump, got {drift_jump}"

    # 3. Monotonic linear tempo ramp (120 -> 127 BPM over 70s) -> live_rubato.
    ramp_t = []
    cur = 0.0
    while cur < 70.0:
        ramp_t.append(cur)
        local_bpm = 120.0 + 7.0 * (cur / 70.0)
        cur += 60.0 / local_bpm
    drift_ramp, _ = _classify_drift(np.array(ramp_t), 70.0, None, ref_bpm=123.5)
    assert drift_ramp == "live_rubato", f"Expected live_rubato, got {drift_ramp}"


def test_imp01_complex_phasor_bpm_precision_and_adaptive_warps() -> None:
    sr = 48000
    true_bpm = 120.61
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        wav = tmp / "syncopated_120_61.wav"
        aural_p = tmp / "syncopated_120_61.aural"
        _synth_groove(wav, bpm=true_bpm, duration_sec=45.0, sr=sr, syncopated=True)
        receipt = aural_build(path=str(wav), output_path=str(aural_p), profile="dj_prep")
        top = receipt["drum_grid"]["top_hypothesis"]
        assert top is not None
        assert top["counting_family"] == "1x", f"Expected 1x rank 1, got {top}"
        assert top["drift_class"] == "constant_grid", f"Expected constant_grid, got {top}"
        assert abs(top["bpm"] - true_bpm) <= 0.15, f"Expected ~{true_bpm}, got {top['bpm']}"

        w_auto = compute_beat_locked_warps(str(aural_p), nominal_bpm=top["bpm"], step_beats="auto")
        assert w_auto["step_beats_mode"] == "auto"
        assert w_auto["median_locked_residual_ms"] <= 2.0, f"Residual too high: {w_auto}"


def test_imp02_signal_loudness_layer_and_headroom_contour() -> None:
    sr = 48000
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        quiet_vinyl = tmp / "quiet_dynamic_vinyl.wav"
        hot_master = tmp / "hot_limited_club.wav"
        quiet_aural = tmp / "quiet.aural"
        hot_aural = tmp / "hot.aural"
        tpl = tmp / "template.als"
        _write_minimal_template_als(tpl)

        # Quiet high-crest track (~-24 dBFS active RMS, sharp kicks) vs hot limited track (~-10 dBFS)
        _synth_groove(quiet_vinyl, bpm=124.0, duration_sec=34.0, sr=sr, amp_kick=0.45, amp_snare=0.25, amp_pad=0.03)
        _synth_groove(hot_master, bpm=124.0, duration_sec=34.0, sr=sr, amp_kick=0.60, amp_snare=0.45, amp_pad=0.35)

        q_rec = aural_build(path=str(quiet_vinyl), output_path=str(quiet_aural), profile="dj_prep")
        h_rec = aural_build(path=str(hot_master), output_path=str(hot_aural), profile="dj_prep")

        # Verify signal.loudness layer & reader
        assert "loudness_profile" in q_rec
        assert q_rec["loudness_profile"]["layer"] == LOUDNESS_LAYER
        assert q_rec["loudness_profile"]["producer"] == LOUDNESS_PRODUCER
        assert q_rec["loudness_profile"]["window_count"] >= 2

        q_prof = read_loudness_profile(str(quiet_aural))
        h_prof = read_loudness_profile(str(hot_aural))
        assert q_prof is not None and h_prof is not None
        assert q_prof["active_rms_dbfs"] < h_prof["active_rms_dbfs"] - 8.0
        assert q_prof["crest_factor_db"] > h_prof["crest_factor_db"] + 3.0
        assert q_prof["integrated_lufs"] < h_prof["integrated_lufs"] - 6.0

        info = aural_inspect(path=str(quiet_aural))
        assert any(l["name"] == LOUDNESS_LAYER and l["count"] >= 3 for l in info["layers"])
        page = aural_query(
            path=str(quiet_aural),
            layer=LOUDNESS_LAYER,
            start_frame=0,
            end_frame=info["source"]["frames"],
        )
        assert len(page["rows"]) >= 3

        # 1. Default loudness_mode="manual" preserves exact 0.85 clip gain (no implicit normalization).
        slots_base = [
            {
                "deck": "A",
                "label": "Quiet Vinyl",
                "source_path": str(quiet_vinyl),
                "aural_path": str(quiet_aural),
                "duration_beats": 32.0,
                "native_bpm": 124.0,
            },
            {
                "deck": "B",
                "label": "Hot Master",
                "source_path": str(hot_master),
                "aural_path": str(hot_aural),
                "duration_beats": 32.0,
                "overlap_from_prev": 8.0,
                "native_bpm": 124.0,
            },
        ]
        m_manual = set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp / "set_manual"),
            project_name="Manual Test",
            slots=slots_base,
            tempo_bpm=124.0,
        )
        assert m_manual["loudness_mode"] == "manual"
        assert all(s["gain_linear"] == 0.85 for s in m_manual["slots"])

        # 2. Opt-in loudness_mode="headroom_contour" tames the >10 dB cliff to <= 2.5 dB without clipping.
        m_staged = set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp / "set_staged"),
            project_name="Staged Test",
            slots=slots_base,
            tempo_bpm=124.0,
            loudness_mode="headroom_contour",
            target_lufs_curve=[-16.5, -16.0],
            warp_step_beats="auto",
        )
        assert m_staged["loudness_mode"] == "headroom_contour"
        assert m_staged["warp_step_beats"] == "auto"
        assert len(m_staged["loudness_staging"]) == 2
        g_quiet = m_staged["slots"][0]["gain_linear"]
        g_hot = m_staged["slots"][1]["gain_linear"]
        assert g_quiet > 0.85, f"Expected quiet vinyl boosted above 0.85, got {g_quiet}"
        assert g_hot < 0.85, f"Expected hot master trimmed below 0.85, got {g_hot}"
        s0_db = m_staged["loudness_staging"][0]["staged_rms_dbfs"]
        s1_db = m_staged["loudness_staging"][1]["staged_rms_dbfs"]
        assert abs(s1_db - s0_db) <= 2.5, f"Expected adjacent loudness step <= 2.5 dB, got {s0_db} vs {s1_db}"


def test_zero_phase_grid_lock_16th_subdivision_disambiguation() -> None:
    """Verify 16th-note Beat-1 disambiguator locks onto true Beat 1 when a +1/16 syncopated kick is louder."""
    sr = 48000
    bpm = 128.0
    period = 60.0 / bpm
    duration_sec = 28.0
    origin_true = 0.010
    n = int(round(duration_sec * sr))
    sig = np.zeros(n, dtype=np.float64)
    rng = np.random.default_rng(7)

    k_len = int(0.075 * sr)
    k_t = np.arange(k_len) / sr
    kick = np.sin(2.0 * math.pi * 75.0 * k_t) * np.exp(-k_t / 0.022)

    h_len = int(0.030 * sr)
    h_t = np.arange(h_len) / sr
    hat = rng.uniform(-1.0, 1.0, size=h_len) * np.exp(-h_t / 0.008)
    snare = np.sin(2.0 * math.pi * 2400.0 * h_t) * np.exp(-h_t / 0.012)

    beat = 0
    while origin_true + (beat + 0.5) * period + 0.1 < duration_sec:
        # Beat-1 / on-beat: strong hi-hat/snare + moderate kick
        p0 = int(round((origin_true + beat * period) * sr))
        sig[p0 : p0 + k_len] += 0.35 * kick
        sig[p0 : p0 + h_len] += 0.45 * hat
        if beat % 2 == 1:
            sig[p0 : p0 + h_len] += 0.55 * snare
        # Syncopated +1/16 sub-kick (louder in 50-220 Hz than on-beat kick, mimicking UK bass)
        p16 = int(round((origin_true + (beat + 0.25) * period) * sr))
        sig[p16 : p16 + k_len] += 0.72 * kick
        # Off-beat 8th-note hi-hat (+0.5 beat)
        p8 = int(round((origin_true + (beat + 0.5) * period) * sr))
        sig[p8 : p8 + h_len] += 0.38 * hat
        beat += 1

    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "syncopated_16th.wav"
        sf.write(str(wav), np.column_stack([sig, sig]), sr, subtype="PCM_24")
        res = compute_zero_phase_grid_lock(str(wav), nominal_bpm=bpm, snap_backbeat=True)
        assert "subdivision_shift_16ths" in res
        assert res["subdivision_shift_16ths"] == -1, f"Expected -1 16th shift, got {res}"
        err_ms = abs(((res["origin_seconds"] - origin_true + 0.5 * period) % period) - 0.5 * period) * 1000.0
        assert err_ms <= 12.0, f"Expected origin near {origin_true}s, got {res['origin_seconds']}s (err={err_ms:.1f}ms)"
        assert res["grid_mode"] == "global_linear"


def test_harmonic_relation_catches_cross_mode_fifth_key_signature_clash() -> None:
    """Verify Bb min vs F maj (4 steps apart on Circle of Fifths) flags key_signature_clash."""
    from pocket_music.aural_harmony import classify_harmonic_relation

    clash = classify_harmonic_relation("Bb min", "F maj")
    assert clash["relation"] == "key_signature_clash", f"Expected key_signature_clash, got {clash}"
    assert clash["friction_level"] == "high_friction"
    assert clash["cof_distance"] == 4

    ok_maj = classify_harmonic_relation("Bb maj", "F maj")
    assert ok_maj["relation"] == "dominant_subdominant"
    assert ok_maj["friction_level"] == "consonant"
    assert ok_maj["cof_distance"] == 1

    ok_min = classify_harmonic_relation("Bb min", "F min")
    assert ok_min["relation"] == "dominant_subdominant"
    assert ok_min["friction_level"] == "consonant"
    assert ok_min["cof_distance"] == 1


def test_zero_phase_grid_lock_beat1_vs_beat3_disambiguation() -> None:
    """Verify Beat-1 vs Beat-3 harmonic chord-change disambiguator shifts +2 beats when track starts on Beat 3."""
    sr = 48000
    bpm = 120.0
    period = 60.0 / bpm
    duration_sec = 32.0
    n = int(round(duration_sec * sr))
    sig = np.zeros(n, dtype=np.float64)
    t = np.arange(n, dtype=np.float64) / sr

    k_len = int(0.07 * sr)
    k_t = np.arange(k_len) / sr
    kick = 0.55 * np.sin(2.0 * math.pi * 70.0 * k_t) * np.exp(-k_t / 0.022)
    s_len = int(0.04 * sr)
    s_t = np.arange(s_len) / sr
    snare = 0.40 * np.sin(2.0 * math.pi * 2200.0 * s_t) * np.exp(-s_t / 0.014)

    origin = 0.05
    beat = 0
    while origin + beat * period + 0.1 < duration_sec:
        p0 = int(round((origin + beat * period) * sr))
        sig[p0 : p0 + k_len] += kick
        if beat % 2 == 1:
            sig[p0 : p0 + s_len] += snare
        beat += 1

    chords = [
        (261.63, 329.63, 392.00),  # C maj
        (349.23, 440.00, 523.25),  # F maj
        (392.00, 493.88, 587.33),  # G maj
        (220.00, 261.63, 329.63),  # A min
    ]
    for idx in range(16):
        c_start = int(round((origin + (2 + idx * 4) * period) * sr))
        c_end = min(n, int(round((origin + (6 + idx * 4) * period) * sr)))
        if c_start >= n:
            break
        freqs = chords[idx % 4]
        seg_t = t[c_start:c_end]
        pad = sum(0.14 * np.sin(2.0 * math.pi * f * seg_t) for f in freqs)
        sig[c_start:c_end] += pad

    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "beat3_start.wav"
        sf.write(str(wav), np.column_stack([sig, sig]), sr, subtype="PCM_24")
        res = compute_zero_phase_grid_lock(str(wav), nominal_bpm=bpm, snap_backbeat=True)
        assert res["beat1_vs_beat3_shift"] == 2, f"Expected +2 beat shift, got {res}"
        expected_o = origin + 2.0 * period
        assert abs(res["origin_seconds"] - expected_o) <= 0.025, f"Expected origin ~{expected_o}s, got {res}"


if __name__ == "__main__":
    test_imp01_polyrhythm_safe_drift_classifier()
    print("PASS: test_imp01_polyrhythm_safe_drift_classifier")
    test_imp01_complex_phasor_bpm_precision_and_adaptive_warps()
    print("PASS: test_imp01_complex_phasor_bpm_precision_and_adaptive_warps")
    test_imp02_signal_loudness_layer_and_headroom_contour()
    print("PASS: test_imp02_signal_loudness_layer_and_headroom_contour")
    test_zero_phase_grid_lock_16th_subdivision_disambiguation()
    print("PASS: test_zero_phase_grid_lock_16th_subdivision_disambiguation")
    test_harmonic_relation_catches_cross_mode_fifth_key_signature_clash()
    print("PASS: test_harmonic_relation_catches_cross_mode_fifth_key_signature_clash")
    test_zero_phase_grid_lock_beat1_vs_beat3_disambiguation()
    print("PASS: test_zero_phase_grid_lock_beat1_vs_beat3_disambiguation")
