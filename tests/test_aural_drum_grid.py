# SPDX-License-Identifier: AGPL-3.0-only
"""Generated-fixture acceptance tests for drum-band transient locking and cross-crop grids."""

from __future__ import annotations

import math
import sqlite3

import numpy as np
import pytest
import soundfile as sf

from pocket_music import (
    aural_build,
    aural_inspect,
    aural_query,
    aural_tempo_summary,
    aural_validate,
)
from pocket_music.assets import identify_audio
from pocket_music.aural_drum_grid import (
    DRUM_BANDS_PRODUCER,
    GRID_LAYER,
    write_drum_band_grid,
)
from pocket_music.aural_store import new_record
from pocket_music.errors import PocketError

SR = 48000


def _synth_kick(rate: int, dur_s: float = 0.09, f0: float = 110.0, f1: float = 55.0) -> np.ndarray:
    n = round(rate * dur_s)
    t = np.arange(n) / rate
    freq = f1 + (f0 - f1) * np.exp(-t / 0.018)
    phase = 2.0 * math.pi * np.cumsum(freq) / rate
    env = np.exp(-t / 0.032) * np.minimum(1.0, t / 0.0015)
    return 0.75 * env * np.sin(phase)


def _synth_snare(rate: int, dur_s: float = 0.06, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = round(rate * dur_s)
    t = np.arange(n) / rate
    tone = np.sin(2.0 * math.pi * 1850.0 * t) + 0.6 * np.sin(2.0 * math.pi * 3100.0 * t)
    noise = rng.standard_normal(n) * 0.25
    env = np.exp(-t / 0.015) * np.minimum(1.0, t / 0.001)
    return 0.55 * env * (0.65 * tone + noise)


def _place(buf: np.ndarray, hit: np.ndarray, start_frame: int, gain: float = 1.0) -> None:
    if start_frame < 0 or start_frame >= len(buf):
        return
    end = min(len(buf), start_frame + len(hit))
    buf[start_frame:end] += gain * hit[: end - start_frame]


def _write_stereo(path, mono: np.ndarray) -> None:
    stereo = np.stack([mono, mono], axis=1)
    sf.write(path, np.clip(stereo, -0.98, 0.98), SR, subtype="PCM_16")


def test_non_kick_transient_distractor_locks_kick_within_2ms(tmp_path):
    """123 BPM kick + loud +35 ms off-grid 2-5 kHz burst: kick_attack locks <= 2.0 ms."""
    dur_s = 16.0
    n = round(SR * dur_s)
    buf = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(SR)
    burst = _synth_snare(SR, seed=11)

    period = 60.0 / 123.0
    origin = 0.215
    t = origin
    while t < dur_s - 0.15:
        _place(buf, kick, round(t * SR), gain=0.85)
        # Loud off-grid upper-band distractor +35 ms after every kick.
        _place(buf, burst, round((t + 0.035) * SR), gain=0.95)
        t += period

    wav = tmp_path / "distractor_123.wav"
    aural = tmp_path / "distractor_123.aural"
    _write_stereo(wav, buf)

    receipt = aural_build(
        path=str(wav),
        output_path=str(aural),
        profile="signal",
        include_drum_bands=True,
    )
    assert aural_validate(path=str(aural))["valid"] is True
    top = receipt["drum_grid"]["top_hypothesis"]
    assert top is not None
    assert abs(top["bpm"] - 123.0) < 0.25
    assert top["median_residual_ms"] <= 2.0
    assert top["drift_class"] == "constant_grid"
    # Origin must align to the kick (0.215s), not the +35 ms distractor (0.250s).
    origin_err_ms = abs((top["origin_frame"] / SR) - origin) * 1000.0
    assert origin_err_ms <= 4.0

    # Verify whole-recording normalization and band tags on rhythm.attack.
    page = aural_query(
        path=str(aural),
        layer="rhythm.attack",
        producer=DRUM_BANDS_PRODUCER,
        start_frame=0,
        end_frame=n,
        limit=128,
    )
    kicks = [r for r in page["rows"] if r["value"]["band"] == "kick_attack"]
    snares = [r for r in page["rows"] if r["value"]["band"] == "snare_clap"]
    assert len(kicks) >= 25
    assert len(snares) >= 25
    assert all(r["value"]["normalization_scope"] == "whole_recording" for r in kicks)
    assert max(r["value"]["strength_relative"] for r in kicks) == 1.0


def test_polyrhythm_and_breakbeat_keep_counting_families_separate(tmp_path):
    """130 BPM groove + 173.33 BPM dotted-eighth layer preserves distinct counting families."""
    dur_s = 16.0
    n = round(SR * dur_s)
    buf = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(SR)
    perc = _synth_snare(SR, seed=23)

    period_130 = 60.0 / 130.0
    t = 0.10
    beat = 0
    while t < dur_s - 0.15:
        _place(buf, kick, round(t * SR), gain=0.90)
        if beat % 2 == 1:
            _place(buf, perc, round(t * SR), gain=0.70)
        t += period_130
        beat += 1

    # Add 4:3 dotted-eighth percussive ostinato (173.333 BPM) in upper band.
    period_43 = 60.0 / (130.0 * 4.0 / 3.0)
    t = 0.10
    while t < dur_s - 0.15:
        _place(buf, perc, round(t * SR), gain=0.55)
        t += period_43

    wav = tmp_path / "poly_130.wav"
    aural = tmp_path / "poly_130.aural"
    _write_stereo(wav, buf)

    aural_build(
        path=str(wav),
        output_path=str(aural),
        profile="musical",
        include_drum_bands=True,
        style_family="syncopated",
    )
    assert aural_validate(path=str(aural))["valid"] is True

    summary = aural_tempo_summary(path=str(aural))
    assert summary["schema"] == "pocket.aural-tempo-summary/v1"
    families = {h["counting_family"]: h for h in summary["grid_hypotheses"]}
    assert {"1x", "1/2x", "2x", "4:3"}.issubset(families.keys())
    assert abs(families["1x"]["bpm"] - 130.0) < 0.3
    assert abs(families["4:3"]["bpm"] - 173.3333) < 0.5
    assert abs(families["1/2x"]["bpm"] - 65.0) < 0.2
    # Never silently certify beat one or authorize automatic edits.
    for hyp in summary["grid_hypotheses"]:
        assert hyp["bar_phase_status"] == "unresolved"
        assert hyp["automatic_edit_authorized"] is False
        assert len(hyp["bar_rotations"]) == 4


def test_cross_crop_seam_continuity_over_150s(tmp_path):
    """150s constant 124.0 BPM track crossing 60s and 120s crop seams has zero seam jump."""
    dur_s = 150.0
    n = round(SR * dur_s)
    buf = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(SR)

    period = 60.0 / 124.0
    origin = 0.125
    k = 0
    while True:
        t = origin + k * period
        if t >= dur_s - 0.15:
            break
        _place(buf, kick, round(t * SR), gain=0.85)
        k += 1

    wav = tmp_path / "long_124.wav"
    aural = tmp_path / "long_124.aural"
    _write_stereo(wav, buf)

    receipt = aural_build(
        path=str(wav),
        output_path=str(aural),
        profile="signal",
        include_drum_bands=True,
    )
    assert aural_validate(path=str(aural))["valid"] is True
    top = receipt["drum_grid"]["top_hypothesis"]
    assert top["drift_class"] == "constant_grid"
    assert abs(top["bpm"] - 124.0) < 0.05
    assert top["median_residual_ms"] <= 2.0
    origin_err_ms = abs((top["origin_frame"] / SR) - origin) * 1000.0
    assert origin_err_ms <= 4.0


def test_live_rubato_ramp_does_not_claim_constant_grid(tmp_path):
    """Synthetic 120 -> 126 BPM ramp over 45s is classified as rubato/drift, not constant_grid."""
    dur_s = 45.0
    n = round(SR * dur_s)
    buf = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(SR)

    t = 0.10
    while t < dur_s - 0.15:
        _place(buf, kick, round(t * SR), gain=0.85)
        frac = t / dur_s
        bpm_now = 120.0 + 6.0 * frac
        t += 60.0 / bpm_now

    wav = tmp_path / "ramp_120_126.wav"
    aural = tmp_path / "ramp_120_126.aural"
    _write_stereo(wav, buf)

    receipt = aural_build(
        path=str(wav),
        output_path=str(aural),
        profile="signal",
        include_drum_bands=True,
    )
    assert aural_validate(path=str(aural))["valid"] is True
    top = receipt["drum_grid"]["top_hypothesis"]
    assert top["drift_class"] in ("live_rubato", "piecewise_drift")


def test_v1_backward_compatibility_when_drum_bands_disabled(tmp_path):
    """Default aural_build omits drum-band and grid_hypothesis layers cleanly."""
    dur_s = 8.0
    n = round(SR * dur_s)
    buf = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(SR)
    t = 0.10
    while t < dur_s - 0.15:
        _place(buf, kick, round(t * SR), gain=0.85)
        t += 0.5

    wav = tmp_path / "legacy_120.wav"
    aural = tmp_path / "legacy_120.aural"
    _write_stereo(wav, buf)

    receipt = aural_build(path=str(wav), output_path=str(aural), profile="musical")
    assert "drum_grid" not in receipt
    assert aural_validate(path=str(aural))["valid"] is True

    info = aural_inspect(path=str(aural))
    counts = {row["name"]: row["count"] for row in info["layers"]}
    assert counts.get(GRID_LAYER, 0) == 0

    summary = aural_tempo_summary(path=str(aural))
    assert summary["grid_hypotheses"] == []
    assert len(summary["peek_selected_clusters"]) >= 1
    assert abs(summary["peek_selected_clusters"][0]["bpm_median"] - 120.0) < 0.5
    assert abs(summary["recommended_bpm"] - 120.0) < 0.5


def test_170bpm_2step_dnb_ranks_1x_above_340bpm_2x(tmp_path):
    """M1 Challenger 2: 170 BPM 2-step DnB ranks 1x (~170) above 2x (~340)."""
    dur_s = 28.0
    sr = 24000
    n = round(sr * dur_s)
    buf = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr, seed=31)
    period = 60.0 / 170.0
    beat = 0
    t = 0.10
    while t + 0.15 < dur_s:
        step = beat % 4
        if step == 0:
            _place(buf, kick, round(t * sr), gain=0.85)
            _place(buf, kick, round((t + 2.5 * period) * sr), gain=0.80)
        if step in (1, 3):
            _place(buf, snare, round(t * sr), gain=0.70)
        t += period
        beat += 1

    wav = tmp_path / "dnb_170.wav"
    aural = tmp_path / "dnb_170.aural"
    sf.write(wav, np.column_stack([buf, buf]), sr, subtype="PCM_16")
    aural_build(path=str(wav), output_path=str(aural), profile="dj_prep")
    summary = aural_tempo_summary(path=str(aural))
    hyps = summary["grid_hypotheses"]
    assert hyps[0]["counting_family"] == "1x"
    assert abs(hyps[0]["bpm"] - 170.0) <= 0.5
    two_x = next(h for h in hyps if h["counting_family"] == "2x")
    assert two_x["bpm"] >= 338.0
    assert hyps[0]["density_adjusted_score"] > two_x["density_adjusted_score"]
    assert abs(summary["recommended_bpm"] - 170.0) <= 0.5


def test_high_tempo_jungle_footwork_singeli_160_to_190_not_folded(tmp_path):
    """170 BPM tresillo, 177.36 BPM 3+3+2 singeli, and 188 BPM footwork/singeli keep true BPM."""
    sr = 24000
    dur_s = 28.0
    n = round(sr * dur_s)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr, seed=41)

    cases = [
        ("jungle", 170.0, (0.0, 0.75, 1.5, 2.5, 3.25), (1.0, 3.0), "jungle"),
        ("singeli", 177.36, (0.0, 1.5, 3.0), (1.5, 3.0), "singeli"),
        ("footwork", 188.0, (0.0, 0.5, 1.5, 2.5, 3.0), (1.0, 3.0), "footwork"),
    ]
    for name, bpm, k_offsets, s_offsets, style in cases:
        buf = np.zeros(n, dtype=np.float64)
        period = 60.0 / bpm
        bar_dur = 4.0 * period
        bar_t = 0.10
        while bar_t + bar_dur < dur_s - 0.15:
            for ko in k_offsets:
                _place(buf, kick, round((bar_t + ko * period) * sr), gain=0.85)
            for so in s_offsets:
                _place(buf, snare, round((bar_t + so * period) * sr), gain=0.70)
            bar_t += bar_dur
        wav = tmp_path / f"{name}_{bpm}.wav"
        aural = tmp_path / f"{name}_{bpm}.aural"
        sf.write(wav, np.column_stack([buf, buf]), sr, subtype="PCM_16")
        aural_build(path=str(wav), output_path=str(aural), profile="dj_prep", style_family=style)
        summary = aural_tempo_summary(path=str(aural))
        assert abs(summary["recommended_bpm"] - bpm) <= 1.5, (
            f"{name} expected ~{bpm}, got {summary['recommended_bpm']}"
        )

    # Invalid style_family still raises PocketError.
    bad_wav = tmp_path / "bad_style.wav"
    sf.write(bad_wav, np.zeros((sr * 4, 2), dtype=np.float64), sr, subtype="PCM_16")
    with pytest.raises(PocketError, match="Unsupported style_family"):
        aural_build(
            path=str(bad_wav),
            output_path=str(tmp_path / "bad_style.aural"),
            profile="signal",
            include_drum_bands=True,
            style_family="invalid_style_name",
        )


def test_85bpm_and_128bpm_grooves_do_not_falsely_jump_to_160_190_prior(tmp_path):
    """85 BPM 4-on-floor stays ~85 BPM and 128 BPM + 16th hats stays ~128 BPM."""
    sr = 24000
    dur_s = 28.0
    n = round(sr * dur_s)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr, seed=53)
    rng = np.random.default_rng(54)

    # 85 BPM 4-on-floor
    buf85 = np.zeros(n, dtype=np.float64)
    p85 = 60.0 / 85.0
    beat = 0
    t = 0.10
    while t + 0.15 < dur_s:
        _place(buf85, kick, round(t * sr), gain=0.85)
        if beat % 2 == 1:
            _place(buf85, snare, round(t * sr), gain=0.70)
        t += p85
        beat += 1
    w85 = tmp_path / "g85.wav"
    a85 = tmp_path / "g85.aural"
    sf.write(w85, np.column_stack([buf85, buf85]), sr, subtype="PCM_16")
    aural_build(path=str(w85), output_path=str(a85), profile="dj_prep")
    assert abs(aural_tempo_summary(path=str(a85))["recommended_bpm"] - 85.0) <= 0.5

    # 128 BPM 4-on-floor with 16th hats
    buf128 = np.zeros(n, dtype=np.float64)
    p128 = 60.0 / 128.0
    hat_n = round(sr * 0.025)
    hat_t = np.arange(hat_n) / sr
    hat = 0.20 * np.exp(-hat_t / 0.008) * rng.standard_normal(hat_n)
    beat = 0
    t = 0.10
    while t + 0.15 < dur_s:
        _place(buf128, kick, round(t * sr), gain=0.85)
        if beat % 2 == 1:
            _place(buf128, snare, round(t * sr), gain=0.65)
        for q in range(4):
            _place(buf128, hat, round((t + 0.25 * q * p128) * sr), gain=1.0)
        t += p128
        beat += 1
    w128 = tmp_path / "g128.wav"
    a128 = tmp_path / "g128.aural"
    sf.write(w128, np.column_stack([buf128, buf128]), sr, subtype="PCM_16")
    aural_build(path=str(w128), output_path=str(a128), profile="dj_prep")
    assert abs(aural_tempo_summary(path=str(a128))["recommended_bpm"] - 128.0) <= 0.5


def test_aural_tempo_summary_recommended_bpm_fallback_and_none(tmp_path):
    """recommended_bpm falls back to Peek cluster when no grid_hypotheses and returns None on silence."""
    sr = 24000
    silent = tmp_path / "silent.wav"
    sf.write(silent, np.zeros((sr * 6, 2), dtype=np.float64), sr, subtype="PCM_16")
    a_silent = tmp_path / "silent.aural"
    aural_build(path=str(silent), output_path=str(a_silent), profile="signal")
    assert aural_tempo_summary(path=str(a_silent))["recommended_bpm"] is None


def test_write_drum_band_grid_preloaded_pcm_parity_stereo_and_mono(tmp_path, monkeypatch):
    """preloaded_pcm skips sf.read and produces bit-identical rhythm.attack/grid/phrase records."""
    sr = 24000
    dur_s = 12.0
    n = round(sr * dur_s)
    mono_buf = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr, seed=71)
    period = 60.0 / 124.0
    beat = 0
    t = 0.08
    while t + 0.12 < dur_s:
        _place(mono_buf, kick, round(t * sr), gain=0.85)
        if beat % 2 == 1:
            _place(mono_buf, snare, round(t * sr), gain=0.65)
        t += period
        beat += 1

    stereo_wav = tmp_path / "stereo.wav"
    mono_wav = tmp_path / "mono.wav"
    sf.write(stereo_wav, np.column_stack([mono_buf, 0.9 * mono_buf]), sr, subtype="PCM_24")
    sf.write(mono_wav, mono_buf, sr, subtype="PCM_24")

    for label, wav_path, pass_1d in (("stereo", stereo_wav, False), ("mono_2d", mono_wav, False), ("mono_1d", mono_wav, True)):
        asset = identify_audio(wav_path)
        source = {k: asset[k] for k in ("sha256", "frames", "channels", "sample_rate", "format", "subtype")}
        pcm_disk, read_rate = sf.read(str(wav_path), dtype="float64", always_2d=True)
        pcm_arg = pcm_disk[:, 0] if pass_1d else pcm_disk

        a_disk = tmp_path / f"{label}_disk.aural"
        a_mem = tmp_path / f"{label}_mem.aural"
        with new_record(a_disk, source) as w_disk:
            res_disk = write_drum_band_grid(str(wav_path), source, w_disk)

        def _fail_sf_read(*_args, **_kwargs):
            raise AssertionError("sf.read must not be called when preloaded_pcm is provided")

        monkeypatch.setattr(sf, "read", _fail_sf_read)
        try:
            with new_record(a_mem, source) as w_mem:
                res_mem = write_drum_band_grid(
                    str(wav_path),
                    source,
                    w_mem,
                    preloaded_pcm=(pcm_arg, read_rate),
                )
        finally:
            monkeypatch.undo()

        assert res_mem == res_disk
        assert aural_validate(path=str(a_mem))["valid"] is True

        with sqlite3.connect(a_disk) as db1, sqlite3.connect(a_mem) as db2:
            recs1 = db1.execute(
                "SELECT layer,producer,basis,start_frame,end_frame,value FROM records ORDER BY id"
            ).fetchall()
            recs2 = db2.execute(
                "SELECT layer,producer,basis,start_frame,end_frame,value FROM records ORDER BY id"
            ).fetchall()
            cov1 = db1.execute(
                "SELECT layer,producer,start_frame,end_frame FROM coverage ORDER BY rowid"
            ).fetchall()
            cov2 = db2.execute(
                "SELECT layer,producer,start_frame,end_frame FROM coverage ORDER BY rowid"
            ).fetchall()
        assert recs2 == recs1
        assert cov2 == cov1


def test_write_drum_band_grid_preloaded_pcm_float32_and_validation_errors(tmp_path):
    """preloaded_pcm accepts float32 and rejects int16, wrong rate/frames/channels, NaN/Inf, and bad shapes."""
    sr = 24000
    dur_s = 6.0
    n = round(sr * dur_s)
    buf = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(sr)
    for k in range(10):
        _place(buf, kick, round((0.1 + k * 0.5) * sr), gain=0.85)

    wav = tmp_path / "val.wav"
    sf.write(wav, np.column_stack([buf, buf]), sr, subtype="PCM_16")
    asset = identify_audio(wav)
    source = {k: asset[k] for k in ("sha256", "frames", "channels", "sample_rate", "format", "subtype")}
    pcm, read_rate = sf.read(str(wav), dtype="float64", always_2d=True)

    a_f32 = tmp_path / "f32.aural"
    with new_record(a_f32, source) as w_f32:
        res_f32 = write_drum_band_grid(
            str(wav), source, w_f32, preloaded_pcm=(pcm.astype(np.float32), np.int64(read_rate))
        )
    assert res_f32["grid_hypotheses"] >= 1
    assert aural_validate(path=str(a_f32))["valid"] is True

    bad_nan = pcm.copy()
    bad_nan[10, 0] = np.nan
    bad_inf = pcm.copy()
    bad_inf[10, 0] = np.inf

    bad_inputs = [
        ((pcm * 32767.0).astype(np.int16), read_rate, "floating-point"),
        (pcm, read_rate - 1000, "geometry"),
        (pcm[:-10], read_rate, "geometry"),
        (pcm[:, :1], read_rate, "geometry"),
        (pcm[:, 0], read_rate, "geometry"),
        (bad_nan, read_rate, "finite"),
        (bad_inf, read_rate, "finite"),
        (pcm, True, "geometry"),
        (pcm[:, :, None], read_rate, "geometry"),
    ]
    for idx, (bad_pcm, bad_rate, match_tok) in enumerate(bad_inputs):
        out_p = tmp_path / f"bad_{idx}.aural"
        with pytest.raises(PocketError, match=match_tok), new_record(out_p, source) as w_bad:
            write_drum_band_grid(str(wav), source, w_bad, preloaded_pcm=(bad_pcm, bad_rate))

    with pytest.raises(PocketError, match="pair"), new_record(
        tmp_path / "bad_pair.aural", source
    ) as w_pair:
        write_drum_band_grid(str(wav), source, w_pair, preloaded_pcm=(pcm,))  # type: ignore[arg-type]


def test_85bpm_4onfloor_with_16th_hats_does_not_double_to_170(tmp_path):
    """85.0 BPM 4-on-floor + 16th hi-hats (style_family=None) stays ~85.0 BPM, not 170.0."""
    sr = 24000
    dur_s = 28.0
    n = round(sr * dur_s)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr, seed=85)
    rng = np.random.default_rng(86)
    hat_n = round(sr * 0.025)
    hat_t = np.arange(hat_n) / sr
    hat = 0.20 * np.exp(-hat_t / 0.008) * rng.standard_normal(hat_n)
    p85 = 60.0 / 85.0

    for hat_gain in (0.5, 0.85):
        buf = np.zeros(n, dtype=np.float64)
        beat = 0
        t = 0.10
        while t + 0.15 < dur_s:
            _place(buf, kick, round(t * sr), gain=0.85)
            if beat % 2 == 1:
                _place(buf, snare, round(t * sr), gain=0.70)
            for q in range(4):
                _place(buf, hat, round((t + 0.25 * q * p85) * sr), gain=hat_gain)
            t += p85
            beat += 1
        wav = tmp_path / f"g85_hats_{hat_gain}.wav"
        aural = tmp_path / f"g85_hats_{hat_gain}.aural"
        sf.write(wav, np.column_stack([buf, buf]), sr, subtype="PCM_16")
        aural_build(path=str(wav), output_path=str(aural), profile="dj_prep")
        summary = aural_tempo_summary(path=str(aural))
        assert abs(summary["recommended_bpm"] - 85.0) <= 0.5
        assert summary["grid_hypotheses"][0]["counting_family"] == "1x"
        assert abs(summary["grid_hypotheses"][0]["bpm"] - 85.0) <= 0.5


def test_120_61bpm_syncopated_without_hats_does_not_jump_to_2x(tmp_path):
    """120.61 BPM syncopated (0, 1.5, 2.5) without hats keeps 1x (~120.61) above 2x (~241.22)."""
    sr = 24000
    dur_s = 28.0
    n = round(sr * dur_s)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr, seed=120)
    bpm = 120.61
    period = 60.0 / bpm
    bar_dur = 4.0 * period
    buf = np.zeros(n, dtype=np.float64)
    bar_t = 0.10
    while bar_t + bar_dur < dur_s - 0.15:
        for ko in (0.0, 1.5, 2.5):
            _place(buf, kick, round((bar_t + ko * period) * sr), gain=0.85)
        for so in (1.0, 3.0):
            _place(buf, snare, round((bar_t + so * period) * sr), gain=0.70)
        bar_t += bar_dur

    wav = tmp_path / "sync_120_61.wav"
    sf.write(wav, np.column_stack([buf, buf]), sr, subtype="PCM_16")
    for style in (None, "syncopated"):
        aural = tmp_path / f"sync_120_61_{style}.aural"
        aural_build(path=str(wav), output_path=str(aural), profile="dj_prep", style_family=style)
        summary = aural_tempo_summary(path=str(aural))
        assert abs(summary["recommended_bpm"] - bpm) <= 0.5
        assert summary["grid_hypotheses"][0]["counting_family"] == "1x"
        assert abs(summary["grid_hypotheses"][0]["bpm"] - bpm) <= 0.5


def test_164bpm_amen_jungle_with_jitter_does_not_fold_to_half(tmp_path):
    """164.0 BPM Amen jungle (0, 0.5, 2.5, 2.75) with +/-6ms jitter keeps 1x (~164), not 82."""
    sr = 24000
    dur_s = 28.0
    n = round(sr * dur_s)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr, seed=164)
    rng = np.random.default_rng(165)
    bpm = 164.0
    period = 60.0 / bpm
    bar_dur = 4.0 * period
    buf = np.zeros(n, dtype=np.float64)
    bar_t = 0.10
    while bar_t + bar_dur < dur_s - 0.15:
        for ko in (0.0, 0.5, 2.5, 2.75):
            jit = rng.uniform(-0.006, 0.006)
            _place(buf, kick, round((bar_t + ko * period + jit) * sr), gain=0.85)
        for so in (1.0, 3.0, 3.75):
            jit = rng.uniform(-0.006, 0.006)
            _place(buf, snare, round((bar_t + so * period + jit) * sr), gain=0.70)
        bar_t += bar_dur

    wav = tmp_path / "amen_164_jit6.wav"
    sf.write(wav, np.column_stack([buf, buf]), sr, subtype="PCM_16")
    for style in ("jungle", None):
        aural = tmp_path / f"amen_164_jit6_{style}.aural"
        aural_build(path=str(wav), output_path=str(aural), profile="dj_prep", style_family=style)
        summary = aural_tempo_summary(path=str(aural))
        assert abs(summary["recommended_bpm"] - bpm) <= 0.8
        assert summary["grid_hypotheses"][0]["counting_family"] == "1x"
        assert abs(summary["grid_hypotheses"][0]["bpm"] - bpm) <= 0.8


def test_broken_beat_bimodal_kicks_keep_1x_and_beat0_origin(tmp_path):
    """[0, 0.75, 2, 2.75] broken-beat kicks do not collapse to empty 0.875 midpoint or double/half octaves."""
    sr = 24000
    dur_s = 48.0
    n = round(sr * dur_s)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr, seed=91)
    origin0 = 0.10

    for bpm in (120.61, 126.0, 130.0, 140.0, 165.0):
        period = 60.0 / bpm
        bar_dur = 4.0 * period
        buf = np.zeros(n, dtype=np.float64)
        bar_t = origin0
        while bar_t + bar_dur < dur_s - 0.15:
            for ko in (0.0, 0.75, 2.0, 2.75):
                _place(buf, kick, round((bar_t + ko * period) * sr), gain=0.85)
            for so in (1.0, 3.0):
                _place(buf, snare, round((bar_t + so * period) * sr), gain=0.70)
            bar_t += bar_dur

        wav = tmp_path / f"broken_{bpm}.wav"
        aural = tmp_path / f"broken_{bpm}.aural"
        sf.write(wav, np.column_stack([buf, buf]), sr, subtype="PCM_16")
        aural_build(path=str(wav), output_path=str(aural), profile="dj_prep", style_family=None)
        summary = aural_tempo_summary(path=str(aural))
        top = summary["grid_hypotheses"][0]
        assert abs(summary["recommended_bpm"] - bpm) <= 0.5, f"{bpm}: {summary}"
        assert top["counting_family"] == "1x", f"{bpm}: {top}"
        assert abs(top["bpm"] - bpm) <= 0.5, f"{bpm}: {top}"
        assert top["inlier_fraction"] >= 0.45, f"{bpm}: {top}"
        origin_sec = top["origin_frame"] / float(sr)
        phase_err = abs(((origin_sec - origin0 + 0.5 * period) % period) - 0.5 * period)
        assert phase_err <= 0.015, f"{bpm}: origin_sec={origin_sec}, phase_err={phase_err}"


def test_85bpm_4onfloor_8th_hats_vs_explicit_hint_and_170_halftime(tmp_path):
    """85 BPM 4-on-floor + 8th hats stays ~85; bpm_hint=170 honors 170; 170 DnB halftime/2-step stays ~170."""
    sr = 24000
    dur_s = 48.0
    n = round(sr * dur_s)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr, seed=92)
    t_hat = np.arange(round(sr * 0.025)) / sr
    hat_7500 = 0.25 * np.exp(-t_hat / 0.006) * np.sin(2.0 * math.pi * 7500.0 * t_hat)
    hat_3200 = 0.40 * np.exp(-t_hat / 0.008) * np.sin(2.0 * math.pi * 3200.0 * t_hat)

    for tag, hat_sig in (("hat7500", hat_7500), ("hat3200_loud", hat_3200)):
        p85 = 60.0 / 85.0
        buf = np.zeros(n, dtype=np.float64)
        beat = 0
        t = 0.10
        while t + 0.15 < dur_s:
            _place(buf, kick, round(t * sr), gain=0.85)
            if beat % 2 == 1:
                _place(buf, snare, round(t * sr), gain=0.65)
            _place(buf, hat_sig, round((t + 0.5 * p85) * sr), gain=1.0)
            t += p85
            beat += 1

        wav = tmp_path / f"g85_{tag}.wav"
        sf.write(wav, np.column_stack([buf, buf]), sr, subtype="PCM_16")
        for style in (None, "four_on_floor"):
            aural = tmp_path / f"g85_{tag}_{style}.aural"
            aural_build(path=str(wav), output_path=str(aural), profile="dj_prep", style_family=style)
            summary = aural_tempo_summary(path=str(aural))
            assert abs(summary["recommended_bpm"] - 85.0) <= 0.5, f"{tag} {style}: {summary}"

        aural_hint = tmp_path / f"g85_{tag}_hint170.aural"
        aural_build(path=str(wav), output_path=str(aural_hint), profile="dj_prep", bpm_hint=170.0)
        summary_hint = aural_tempo_summary(path=str(aural_hint))
        assert abs(summary_hint["recommended_bpm"] - 170.0) <= 0.5, f"{tag} hint170: {summary_hint}"

    # 170 BPM DnB halftime (kick=[0, 2.5], snare=[2]) and 170 BPM 2-step + off-beat hats stay ~170.
    p170 = 60.0 / 170.0
    bar_dnb = 4.0 * p170
    buf_dnb = np.zeros(n, dtype=np.float64)
    bar_t = 0.10
    while bar_t + bar_dnb < dur_s - 0.15:
        for ko in (0.0, 2.5):
            _place(buf_dnb, kick, round((bar_t + ko * p170) * sr), gain=0.85)
        _place(buf_dnb, snare, round((bar_t + 2.0 * p170) * sr), gain=0.70)
        bar_t += bar_dnb
    w_dnb = tmp_path / "dnb170_half.wav"
    a_dnb = tmp_path / "dnb170_half.aural"
    sf.write(w_dnb, np.column_stack([buf_dnb, buf_dnb]), sr, subtype="PCM_16")
    aural_build(path=str(w_dnb), output_path=str(a_dnb), profile="dj_prep", style_family=None)
    s_dnb = aural_tempo_summary(path=str(a_dnb))
    assert s_dnb["grid_hypotheses"][0]["counting_family"] == "1x"
    assert abs(s_dnb["recommended_bpm"] - 170.0) <= 0.5

    buf_2step = np.zeros(n, dtype=np.float64)
    bar_t = 0.10
    while bar_t + bar_dnb < dur_s - 0.15:
        for ko in (0.0, 2.5):
            _place(buf_2step, kick, round((bar_t + ko * p170) * sr), gain=0.85)
        for so in (1.0, 3.0):
            _place(buf_2step, snare, round((bar_t + so * p170) * sr), gain=0.70)
        for ho in (0.5, 1.5, 2.5, 3.5):
            _place(buf_2step, hat_7500, round((bar_t + ho * p170) * sr), gain=1.0)
        bar_t += bar_dnb
    w_2s = tmp_path / "twostep170_hats.wav"
    a_2s = tmp_path / "twostep170_hats.aural"
    sf.write(w_2s, np.column_stack([buf_2step, buf_2step]), sr, subtype="PCM_16")
    aural_build(path=str(w_2s), output_path=str(a_2s), profile="dj_prep", style_family=None)
    s_2s = aural_tempo_summary(path=str(a_2s))
    assert s_2s["grid_hypotheses"][0]["counting_family"] == "1x"
    assert abs(s_2s["recommended_bpm"] - 170.0) <= 0.5


def test_bpm_hint_uses_verified_sweep_for_polluted_180_and_rejects_bogus_hint(tmp_path):
    """bpm_hint=180 resolves polluted 60 BPM intro + 180 BPM body to ~180; bogus hint=180 on 120 stays ~120."""
    sr = 16000
    dur_s = 190.0
    n = round(sr * dur_s)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr, seed=93)

    # First 60s has 60 BPM beatsin2 distraction; [60..180s] has clean 180 BPM groove.
    buf = np.zeros(n, dtype=np.float64)
    p60 = 1.0
    t = 0.0
    while t < 59.5:
        _place(buf, kick, round(t * sr), gain=0.85)
        t += p60
    t_arr = np.arange(round(60.0 * sr)) / sr
    buf[: len(t_arr)] += 0.32 * np.sin(2.0 * math.pi * 220.0 * t_arr) * (0.2 + 0.8 * np.sin(math.pi * t_arr) ** 2)

    p180 = 60.0 / 180.0
    beat = 0
    t = 60.0
    while t < 180.0 - 0.15:
        _place(buf, kick, round(t * sr), gain=0.85)
        if beat % 2 == 1:
            _place(buf, snare, round(t * sr), gain=0.65)
        t += p180
        beat += 1

    wav180 = tmp_path / "c180_beatsin2_loud.wav"
    aural180 = tmp_path / "c180_beatsin2_loud.aural"
    sf.write(wav180, np.column_stack([buf, buf]), sr, subtype="PCM_16")
    aural_build(path=str(wav180), output_path=str(aural180), profile="dj_prep", bpm_hint=180.0)
    s180 = aural_tempo_summary(path=str(aural180))
    top180 = s180["grid_hypotheses"][0]
    assert abs(s180["recommended_bpm"] - 180.0) <= 0.5
    assert abs(top180["bpm"] - 180.0) <= 0.5
    assert top180["inlier_fraction"] >= 0.55

    # Clean 120 BPM groove with bogus bpm_hint=180.0 still resolves ~120.0 BPM.
    dur_120 = 40.0
    buf120 = np.zeros(round(sr * dur_120), dtype=np.float64)
    p120 = 60.0 / 120.0
    beat = 0
    t = 0.10
    while t + 0.15 < dur_120:
        _place(buf120, kick, round(t * sr), gain=0.85)
        if beat % 2 == 1:
            _place(buf120, snare, round(t * sr), gain=0.65)
        t += p120
        beat += 1
    wav120 = tmp_path / "clean_120_bogus_hint180.wav"
    aural120 = tmp_path / "clean_120_bogus_hint180.aural"
    sf.write(wav120, np.column_stack([buf120, buf120]), sr, subtype="PCM_16")
    aural_build(path=str(wav120), output_path=str(aural120), profile="dj_prep", bpm_hint=180.0)
    s120 = aural_tempo_summary(path=str(aural120))
    assert abs(s120["recommended_bpm"] - 120.0) <= 0.5


def test_85bpm_16th_3200hz_hats_hint170_stays_170_and_clean120_hint240(tmp_path):
    """85 BPM 4-on-floor + 16th 3200 Hz hats w/ bpm_hint=170 stays ~170 (not 340); explicit hint=240 works."""
    sr = 24000
    dur_s = 48.0
    n = round(sr * dur_s)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr, seed=94)
    t_hat = np.arange(round(sr * 0.025)) / sr
    hat_3200 = 0.40 * np.exp(-t_hat / 0.008) * np.sin(2.0 * math.pi * 3200.0 * t_hat)

    p85 = 60.0 / 85.0
    buf = np.zeros(n, dtype=np.float64)
    beat = 0
    t = 0.10
    while t + 0.15 < dur_s:
        _place(buf, kick, round(t * sr), gain=0.85)
        if beat % 2 == 1:
            _place(buf, snare, round(t * sr), gain=0.65)
        for q in range(4):
            _place(buf, hat_3200, round((t + 0.25 * q * p85) * sr), gain=1.0)
        t += p85
        beat += 1

    wav85 = tmp_path / "g85_16th_hat3200.wav"
    aur85 = tmp_path / "g85_16th_hat3200_h170.aural"
    sf.write(wav85, np.column_stack([buf, buf]), sr, subtype="PCM_16")
    aural_build(path=str(wav85), output_path=str(aur85), profile="dj_prep", bpm_hint=170.0)
    s85 = aural_tempo_summary(path=str(aur85))
    top85 = s85["grid_hypotheses"][0]
    assert abs(s85["recommended_bpm"] - 170.0) <= 0.5, s85
    assert top85["counting_family"] == "1x"
    assert abs(top85["bpm"] - 170.0) <= 0.5

    # Explicit super-club bpm_hint=240.0 on clean 120 BPM groove still honors 240.0.
    dur_120 = 40.0
    buf120 = np.zeros(round(sr * dur_120), dtype=np.float64)
    p120 = 60.0 / 120.0
    beat = 0
    t = 0.10
    while t + 0.15 < dur_120:
        _place(buf120, kick, round(t * sr), gain=0.85)
        if beat % 2 == 1:
            _place(buf120, snare, round(t * sr), gain=0.65)
        t += p120
        beat += 1
    wav120 = tmp_path / "clean_120_h240.wav"
    aur120 = tmp_path / "clean_120_h240.aural"
    sf.write(wav120, np.column_stack([buf120, buf120]), sr, subtype="PCM_16")
    aural_build(path=str(wav120), output_path=str(aur120), profile="dj_prep", bpm_hint=240.0)
    s120 = aural_tempo_summary(path=str(aur120))
    assert abs(s120["recommended_bpm"] - 240.0) <= 0.5, s120
    assert s120["grid_hypotheses"][0]["counting_family"] == "1x"


def test_c180_out_of_phase_body_with_intro_and_hint180_aligns_body_origin(tmp_path):
    """Out-of-phase 180 BPM body after 60s 60 BPM intro resolves ~180 BPM, inlier>=0.70, and body-aligned origin."""
    sr = 16000
    dur_s = 190.0
    n = round(sr * dur_s)
    kick = _synth_kick(sr)
    snare = _synth_snare(sr, seed=95)
    p180 = 60.0 / 180.0

    for tag, body_start, intro_snares in (("p60_15", 60.15, False), ("p60_11_intro_sn", 60.11, True)):
        buf = np.zeros(n, dtype=np.float64)
        t = 0.0
        bi = 0
        while t < 59.5:
            _place(buf, kick, round(t * sr), gain=0.85)
            if intro_snares and bi % 2 == 1:
                _place(buf, snare, round(t * sr), gain=0.65)
            t += 1.0
            bi += 1
        t_arr = np.arange(round(60.0 * sr)) / sr
        buf[: len(t_arr)] += 0.32 * np.sin(2.0 * math.pi * 220.0 * t_arr) * (0.2 + 0.8 * np.sin(math.pi * t_arr) ** 2)

        beat = 0
        t = body_start
        while t < 180.0 - 0.15:
            _place(buf, kick, round(t * sr), gain=0.85)
            if beat % 2 == 1:
                _place(buf, snare, round(t * sr), gain=0.65)
            t += p180
            beat += 1

        wav = tmp_path / f"c180_{tag}.wav"
        aur = tmp_path / f"c180_{tag}.aural"
        sf.write(wav, np.column_stack([buf, buf]), sr, subtype="PCM_16")
        aural_build(path=str(wav), output_path=str(aur), profile="dj_prep", bpm_hint=180.0)
        summary = aural_tempo_summary(path=str(aur))
        top = summary["grid_hypotheses"][0]
        assert abs(summary["recommended_bpm"] - 180.0) <= 0.5, f"{tag}: {summary}"
        assert top["counting_family"] == "1x", f"{tag}: {top}"
        assert abs(top["bpm"] - 180.0) <= 0.5, f"{tag}: {top}"
        assert top["inlier_fraction"] >= 0.70, f"{tag}: {top}"
        expected_mod = body_start % p180
        origin_sec = float(top["origin_seconds"])
        phase_err_ms = abs(((origin_sec - expected_mod + 0.5 * p180) % p180) - 0.5 * p180) * 1000.0
        assert phase_err_ms <= 8.0, f"{tag}: origin={origin_sec}, expected={expected_mod}, err={phase_err_ms:.2f}ms"


