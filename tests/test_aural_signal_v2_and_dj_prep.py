# SPDX-License-Identifier: AGPL-3.0-only
"""Generated-fixture acceptance tests for signal v2, aural_render_audit, and profile='dj_prep'."""

from __future__ import annotations

import json
import math
import sqlite3
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

import pocket_music.aural_build as aural_build_mod
from pocket_music import (
    aural_boundaries,
    aural_build,
    aural_contrast,
    aural_harmony,
    aural_inspect,
    aural_music_dsp,
    aural_query,
    aural_render_audit,
    aural_signal,
    aural_store,
    aural_validate,
    peek,
)
from pocket_music.assets import identify_audio
from pocket_music.aural_signal import DROPOUT_LAYER, PRODUCER, PRODUCER_V2
from pocket_music.errors import PocketError

SR = 48000


def _write_stereo(path, mono: np.ndarray) -> None:
    stereo = np.stack([mono, mono], axis=1)
    sf.write(path, np.clip(stereo, -0.98, 0.98), SR, subtype="PCM_16")


def _synth_kick(rate: int, dur_s: float = 0.08) -> np.ndarray:
    n = round(rate * dur_s)
    t = np.arange(n) / rate
    freq = 55.0 + 55.0 * np.exp(-t / 0.016)
    phase = 2.0 * math.pi * np.cumsum(freq) / rate
    env = np.exp(-t / 0.030) * np.minimum(1.0, t / 0.0015)
    return 0.72 * env * np.sin(phase)


def _place(buf: np.ndarray, hit: np.ndarray, start_frame: int, gain: float = 1.0) -> None:
    if start_frame < 0 or start_frame >= len(buf):
        return
    end = min(len(buf), start_frame + len(hit))
    buf[start_frame:end] += gain * hit[: end - start_frame]


def test_signal_v2_universal_extended_bands_and_validation(tmp_path):
    """pocket.signal.rectangular/v2 isolates all 5 universal bands and passes aural_validate."""
    dur_s = 2.0
    t = np.arange(round(SR * dur_s)) / SR
    # Place known tones in each of the 5 extended bands at distinct levels.
    sig = (
        0.25 * np.sin(2.0 * math.pi * 80.0 * t)     # sub_power [35, 180)
        + 0.15 * np.sin(2.0 * math.pi * 300.0 * t)  # low_mid_power [180, 500)
        + 0.20 * np.sin(2.0 * math.pi * 2200.0 * t) # presence_power [1000, 4000)
        + 0.10 * np.sin(2.0 * math.pi * 7000.0 * t) # brilliance_power [4800, 10000)
        + 0.08 * np.sin(2.0 * math.pi * 14000.0 * t)# air_power [10000, 18000)
    )
    wav = tmp_path / "bands_v2.wav"
    aural = tmp_path / "bands_v2.aural"
    _write_stereo(wav, sig)

    receipt = aural_build(path=str(wav), output_path=str(aural), profile="signal", signal_version="v2")
    assert receipt["signal_producer"] == PRODUCER_V2
    assert aural_validate(path=str(aural))["valid"] is True

    page = aural_query(path=str(aural), layer="signal.window", producer=PRODUCER_V2, start_frame=0, end_frame=SR, limit=5)
    row = page["rows"][0]["value"]
    for key in ("sub_power", "low_mid_power", "presence_power", "brilliance_power", "air_power"):
        assert key in row and row[key] is not None and row[key] > 0.0
    # Tone amplitude A -> mean square power A^2 / 2.
    assert abs(row["sub_power"] - (0.25**2 / 2.0)) < 0.002
    assert abs(row["presence_power"] - (0.20**2 / 2.0)) < 0.002
    assert abs(row["air_power"] - (0.08**2 / 2.0)) < 0.0005


def test_dj_prep_profile_detects_breakdown_dropout_and_skips_pitch_chord(tmp_path):
    """profile='dj_prep' detects >=4.0s / >=12dB low-end dropout and skips pitch.f0 & harmony.chord."""
    dur_s = 18.0
    n = round(SR * dur_s)
    t_arr = np.arange(n) / SR
    buf = np.zeros(n, dtype=np.float64)
    kick = _synth_kick(SR)
    # Continuous upper texture so the breakdown isn't silence, just a low-end dropout.
    pad = 0.08 * np.sin(2.0 * math.pi * 1200.0 * t_arr)
    buf += pad
    # Bass active 0-6s and 11.5-18s; drops out completely for 5.5s (6.0-11.5s).
    sub = 0.25 * np.sin(2.0 * math.pi * 65.0 * t_arr)
    buf[: round(6.0 * SR)] += sub[: round(6.0 * SR)]
    buf[round(11.5 * SR) :] += sub[round(11.5 * SR) :]
    t = 0.1
    while t < dur_s - 0.15:
        if t < 6.0 or t >= 11.5:
            _place(buf, kick, round(t * SR), 0.7)
        t += 0.5

    wav = tmp_path / "breakdown_18s.wav"
    aural = tmp_path / "breakdown_18s.aural"
    _write_stereo(wav, buf)

    receipt = aural_build(path=str(wav), output_path=str(aural), profile="dj_prep")
    assert receipt["signal_producer"] == PRODUCER_V2
    assert aural_validate(path=str(aural))["valid"] is True
    assert receipt["low_end_dropouts"]["dropouts"] == 1
    assert receipt["drum_grid"]["grid_hypotheses"] >= 1

    # Verify dropout interval matches 6.0-11.5s.
    page = aural_query(path=str(aural), layer=DROPOUT_LAYER, start_frame=0, end_frame=n, limit=8)
    assert len(page["rows"]) == 1
    row = page["rows"][0]
    assert 5.5 <= row["start_frame"] / SR <= 6.5
    assert 11.0 <= row["end_frame"] / SR <= 12.0
    assert row["value"]["drop_below_median_db"] >= 12.0

    # Verify pitch.f0 and harmony.chord were skipped by default.
    counts = {item["name"]: item["count"] for item in aural_inspect(path=str(aural))["layers"]}
    assert counts.get("pitch.f0", 0) == 0
    assert counts.get("harmony.chord", 0) == 0
    assert counts.get("structure.boundary", 0) >= 1


def test_dj_prep_ignores_short_dropout_under_4s(tmp_path):
    """A 2.0s bass cutout does not trigger a >=4.0s low-end dropout."""
    dur_s = 12.0
    n = round(SR * dur_s)
    t_arr = np.arange(n) / SR
    buf = 0.25 * np.sin(2.0 * math.pi * 65.0 * t_arr) + 0.08 * np.sin(2.0 * math.pi * 1200.0 * t_arr)
    # Remove bass for only 2.0s (5.0-7.0s).
    buf[round(5.0 * SR) : round(7.0 * SR)] = 0.08 * np.sin(2.0 * math.pi * 1200.0 * t_arr[round(5.0 * SR) : round(7.0 * SR)])

    wav = tmp_path / "short_drop.wav"
    aural = tmp_path / "short_drop.aural"
    _write_stereo(wav, buf)

    receipt = aural_build(path=str(wav), output_path=str(aural), profile="dj_prep")
    assert aural_validate(path=str(aural))["valid"] is True
    assert receipt["low_end_dropouts"]["dropouts"] == 0


def test_render_audit_reports_real_rms_silences_and_rejects_corrupt_window(tmp_path):
    """aural_render_audit reports real RMS/bands/silences and raises PocketError on missing mean_square."""
    dur_s = 10.0
    n = round(SR * dur_s)
    t = np.arange(n) / SR
    buf = 0.20 * np.sin(2.0 * math.pi * 80.0 * t) + 0.12 * np.sin(2.0 * math.pi * 1800.0 * t)
    # Insert 2.0s of real digital silence from 4.0s to 6.0s.
    buf[round(4.0 * SR) : round(6.0 * SR)] = 0.0
    # Boost slot 2 slightly (+3 dB) from 6.0s to 10.0s.
    buf[round(6.0 * SR) :] *= 10.0 ** (3.0 / 20.0)

    wav = tmp_path / "render_10s.wav"
    aural = tmp_path / "render_10s.aural"
    _write_stereo(wav, buf)

    aural_build(path=str(wav), output_path=str(aural), profile="signal", signal_version="v2")
    audit = aural_render_audit(
        path=str(aural),
        slots=[
            {"index": 1, "label": "Track 1", "start_s": 0.0, "end_s": 4.0},
            {"index": 2, "label": "Track 2", "start_s": 6.0, "end_s": 10.0},
        ],
    )
    assert audit["schema"] == "pocket.aural-render-audit/v1"
    assert audit["signal_producer"] == PRODUCER_V2
    assert len(audit["silences"]) == 1
    assert 3.9 <= audit["silences"][0][0] <= 4.1
    assert 1.9 <= audit["silences"][0][2] <= 2.1
    assert audit["slot_stats"][0]["rms_dbfs"] > -25.0  # never falsely -120.0!
    assert audit["slot_stats"][0]["presence_dbfs"] is not None
    assert 2.5 <= audit["transitions"][0]["rms_change_db"] <= 3.5

    # Corrupt one signal.window row by removing mean_square -> must raise PocketError, never silently default!
    with sqlite3.connect(aural) as db:
        row_id, raw = db.execute("SELECT id, value FROM records WHERE layer='signal.window' LIMIT 1").fetchone()
        broken = json.loads(raw)
        del broken["mean_square"]
        db.execute("UPDATE records SET value=? WHERE id=?", (json.dumps(broken), row_id))
    raised = False
    try:
        aural_render_audit(path=str(aural))
    except PocketError:
        raised = True
    assert raised is True


def test_v1_signal_profile_remains_unchanged(tmp_path):
    """Default profile='signal' stays on pocket.signal.rectangular/v1 and works with audit & contrast."""
    dur_s = 4.0
    t = np.arange(round(SR * dur_s)) / SR
    buf = 0.20 * np.sin(2.0 * math.pi * 100.0 * t)
    wav = tmp_path / "v1_sig.wav"
    aural = tmp_path / "v1_sig.aural"
    _write_stereo(wav, buf)

    receipt = aural_build(path=str(wav), output_path=str(aural), profile="signal")
    assert receipt["signal_producer"] == PRODUCER
    assert aural_validate(path=str(aural))["valid"] is True

    page = aural_query(path=str(aural), layer="signal.window", producer=PRODUCER, start_frame=0, end_frame=SR, limit=1)
    assert "sub_power" not in page["rows"][0]["value"]

    audit = aural_render_audit(path=str(aural))
    assert audit["signal_producer"] == PRODUCER
    assert "sub_dbfs" not in audit["overall"]
    assert audit["overall"]["rms_dbfs"] > -25.0

    contrast = aural_contrast(path=str(aural), split_frame=2 * SR, window_frames=SR)
    assert contrast["producer"] == PRODUCER


def _synth_groove_wav(
    path: Path,
    *,
    sr: int,
    dur_s: float,
    channels: int = 2,
    dropout_span: tuple[float, float] | None = (20.0, 25.0),
) -> Path:
    n = round(sr * dur_s)
    t_arr = np.arange(n, dtype=np.float64) / sr
    buf = 0.08 * np.sin(2.0 * math.pi * 440.0 * t_arr) + 0.05 * np.sin(2.0 * math.pi * 660.0 * t_arr)
    sub = 0.22 * np.sin(2.0 * math.pi * 65.0 * t_arr)
    kick = _synth_kick(sr)
    if dropout_span is not None:
        d0, d1 = round(dropout_span[0] * sr), round(dropout_span[1] * sr)
        sub[d0:d1] = 0.0
    buf += sub
    t = 0.1
    while t < dur_s - 0.15:
        if dropout_span is None or not (dropout_span[0] <= t < dropout_span[1]):
            _place(buf, kick, round(t * sr), 0.7)
        t += 0.5
    if channels == 1:
        pcm = np.clip(buf, -0.98, 0.98)
    else:
        scales = [1.0 - 0.05 * idx for idx in range(channels)]
        pcm = np.clip(np.column_stack([s * buf for s in scales]), -0.98, 0.98)
    sf.write(path, pcm, sr, subtype="PCM_16")
    return path


def _track_decodes(monkeypatch, target_wav: Path, *, delay_per_open_s: float = 0.0) -> set[int]:
    orig_read = sf.SoundFile.read
    orig_blocks = sf.SoundFile.blocks
    decoded_ids: set[int] = set()
    retained_refs: list[sf.SoundFile] = []
    resolved = target_wav.resolve()

    def _record_open(sf_obj):
        name = getattr(sf_obj, "name", None)
        if name and Path(str(name)).resolve() == resolved:
            obj_id = id(sf_obj)
            is_new = obj_id not in decoded_ids
            decoded_ids.add(obj_id)
            if is_new:
                retained_refs.append(sf_obj)
                if delay_per_open_s > 0.0:
                    time.sleep(delay_per_open_s)

    def _wrapped_read(self, *args, **kwargs):
        _record_open(self)
        return orig_read(self, *args, **kwargs)

    def _wrapped_blocks(self, *args, **kwargs):
        _record_open(self)
        return orig_blocks(self, *args, **kwargs)

    monkeypatch.setattr(sf.SoundFile, "read", _wrapped_read)
    monkeypatch.setattr(sf.SoundFile, "blocks", _wrapped_blocks)
    return decoded_ids


def _sqlite_snapshot(aural_path: Path) -> dict[str, list[tuple]]:
    with sqlite3.connect(aural_path) as db:
        return {
            "meta": db.execute("SELECT key, value FROM meta WHERE key != 'recording_id' ORDER BY key").fetchall(),
            "layers": db.execute("SELECT name, description, max_span FROM layers ORDER BY name").fetchall(),
            "coverage": db.execute(
                "SELECT layer, producer, start_frame, end_frame FROM coverage ORDER BY rowid"
            ).fetchall(),
            "documents": db.execute("SELECT kind, value FROM documents ORDER BY id").fetchall(),
            "records": db.execute(
                "SELECT layer, producer, basis, start_frame, end_frame, value FROM records ORDER BY id"
            ).fetchall(),
        }


def test_imp06_single_pass_decodes_at_most_once_across_profiles_and_channels(tmp_path, monkeypatch):
    """aural_build decodes <= 1 time across dj_prep (>60s multi-crop), musical, signal, and 1/2/4 channels."""
    wav_65 = _synth_groove_wav(tmp_path / "groove_65s.wav", sr=24000, dur_s=65.0, channels=2)

    for idx, (profile, include_drums) in enumerate(
        (
            ("dj_prep", False),
            ("musical", False),
            ("signal", True),
            ("signal", False),
        )
    ):
        decoded = _track_decodes(monkeypatch, wav_65)
        out = tmp_path / f"mode_{idx}.aural"
        rec = aural_build(
            path=str(wav_65),
            output_path=str(out),
            profile=profile,
            include_drum_bands=include_drums,
        )
        assert len(decoded) == 1, f"profile={profile} include_drum_bands={include_drums}: got {len(decoded)}"
        assert aural_validate(path=str(out))["valid"] is True
        if profile in ("dj_prep", "musical"):
            assert rec["generated_peek_crops"] == 2
        monkeypatch.undo()

    # Confirm the non-preloaded multi-crop dj_prep baseline performs >= 8 decodes on >60s audio.
    decoded_fallback = _track_decodes(monkeypatch, wav_65)
    monkeypatch.setattr(aural_build_mod, "_should_preload_pcm", lambda *_a, **_kw: False)
    aural_build(path=str(wav_65), output_path=str(tmp_path / "fallback_65s.aural"), profile="dj_prep")
    assert len(decoded_fallback) >= 8
    monkeypatch.undo()

    # Verify mono (1 ch), stereo (2 ch), and 4-channel (4 ch) inputs decode exactly once in dj_prep.
    for ch in (1, 2, 4):
        wav_ch = _synth_groove_wav(
            tmp_path / f"ch_{ch}.wav", sr=24000, dur_s=12.0, channels=ch, dropout_span=(4.0, 9.0)
        )
        decoded_ch = _track_decodes(monkeypatch, wav_ch)
        out_ch = tmp_path / f"ch_{ch}.aural"
        rec_ch = aural_build(path=str(wav_ch), output_path=str(out_ch), profile="dj_prep")
        assert len(decoded_ch) == 1
        assert rec_ch["source"]["channels"] == ch
        assert aural_validate(path=str(out_ch))["valid"] is True
        monkeypatch.undo()


@pytest.mark.parametrize("sr,dur_s", [(24000, 65.0), (48000, 62.0)])
def test_imp06_single_pass_sqlite_and_json_equivalence_vs_non_preloaded(tmp_path, monkeypatch, sr, dur_s):
    """Single-pass dj_prep produces identical receipts and row-for-row SQLite tables at 24kHz and 48kHz."""
    wav = _synth_groove_wav(tmp_path / f"eq_{sr}.wav", sr=sr, dur_s=dur_s, channels=2)
    single_aural = tmp_path / f"single_{sr}.aural"
    ref_aural = tmp_path / f"ref_{sr}.aural"

    rec_single = aural_build(path=str(wav), output_path=str(single_aural), profile="dj_prep")
    assert aural_validate(path=str(single_aural))["valid"] is True
    assert rec_single["generated_peek_crops"] == 2

    monkeypatch.setattr(aural_build_mod, "_should_preload_pcm", lambda *_a, **_kw: False)
    rec_ref = aural_build(path=str(wav), output_path=str(ref_aural), profile="dj_prep")
    monkeypatch.undo()

    assert rec_single == rec_ref
    assert _sqlite_snapshot(single_aural) == _sqlite_snapshot(ref_aural)


def test_imp06_analyzers_preloaded_pcm_parity_and_none_fallback(tmp_path, monkeypatch):
    """Each modified analyzer matches disk output bit-for-bit and performs zero disk reads when preloaded."""
    sr = 48000
    dur_s = 12.0
    wav = _synth_groove_wav(tmp_path / "parity_48k.wav", sr=sr, dur_s=dur_s, channels=2, dropout_span=None)
    asset = identify_audio(wav)
    source = {k: asset[k] for k in ("sha256", "frames", "channels", "sample_rate", "format", "subtype")}
    stat = wav.stat()
    pcm, read_rate = sf.read(str(wav), dtype="float64", always_2d=True)
    ro_pcm = pcm.copy()
    ro_pcm.setflags(write=False)

    # 1. BoundaryAttacks.measure & peek._analyze_crop (exercising 48k -> 12k resample_poly on read-only PCM)
    b_disk = aural_boundaries.BoundaryAttacks.measure(wav, source, 6 * sr)
    p_disk = peek._analyze_crop(wav, asset, stat, 0, source["frames"], None, 4)

    def _forbid_io(*_args, **_kwargs):
        raise AssertionError("Disk audio decode must not run when preloaded_pcm is supplied")

    monkeypatch.setattr(sf, "read", _forbid_io)
    monkeypatch.setattr(sf, "SoundFile", _forbid_io)
    b_mem = aural_boundaries.BoundaryAttacks.measure(wav, source, 6 * sr, preloaded_pcm=(ro_pcm, read_rate))
    p_mem = peek._analyze_crop(wav, asset, stat, 0, source["frames"], None, 4, preloaded_pcm=(ro_pcm, read_rate))
    monkeypatch.undo()

    assert b_mem == b_disk
    assert p_mem == p_disk

    # 2. write_signal, write_loudness_profile, write_chroma_profile, analyze_boundaries_only
    a_disk = tmp_path / "analyzers_disk.aural"
    a_mem = tmp_path / "analyzers_mem.aural"
    with aural_store.new_record(a_disk, source) as w_disk:
        sig_disk = aural_signal.write_signal(str(wav), source, w_disk, producer=PRODUCER_V2, collect_low_windows=True)
        loud_disk = aural_signal.write_loudness_profile(str(wav), source, w_disk)
        chroma_disk = aural_harmony.write_chroma_profile(str(wav), source, w_disk, bpm=120.0, origin_sec=0.1)
        bound_disk = aural_music_dsp.analyze_boundaries_only(
            str(wav), sr, 0, source["frames"], w_disk, "pocket.music/v1/master", scope="master"
        )

    monkeypatch.setattr(sf, "read", _forbid_io)
    monkeypatch.setattr(sf, "SoundFile", _forbid_io)
    with aural_store.new_record(a_mem, source) as w_mem:
        sig_mem = aural_signal.write_signal(
            str(wav), source, w_mem, producer=PRODUCER_V2, collect_low_windows=True, preloaded_pcm=(ro_pcm, read_rate)
        )
        loud_mem = aural_signal.write_loudness_profile(str(wav), source, w_mem, preloaded_pcm=(ro_pcm, read_rate))
        chroma_mem = aural_harmony.write_chroma_profile(
            str(wav), source, w_mem, bpm=120.0, origin_sec=0.1, preloaded_pcm=(ro_pcm, read_rate)
        )
        bound_mem = aural_music_dsp.analyze_boundaries_only(
            str(wav),
            sr,
            0,
            source["frames"],
            w_mem,
            "pocket.music/v1/master",
            scope="master",
            preloaded_pcm=(ro_pcm, read_rate),
        )
    monkeypatch.undo()

    assert sig_mem == sig_disk
    assert loud_mem == loud_disk
    assert chroma_mem == chroma_disk
    assert bound_mem == bound_disk
    assert _sqlite_snapshot(a_mem) == _sqlite_snapshot(a_disk)

    # 3. Float32 + np.int64(rate) compatibility & mono 1D promotion
    mono_wav = _synth_groove_wav(tmp_path / "mono_1d.wav", sr=24000, dur_s=6.0, channels=1, dropout_span=None)
    mono_asset = identify_audio(mono_wav)
    mono_source = {k: mono_asset[k] for k in ("sha256", "frames", "channels", "sample_rate", "format", "subtype")}
    mono_pcm, mono_rate = sf.read(str(mono_wav), dtype="float32", always_2d=False)
    assert mono_pcm.ndim == 1
    with aural_store.new_record(tmp_path / "mono_f32.aural", mono_source) as w_f32:
        aural_signal.write_signal(str(mono_wav), mono_source, w_f32, preloaded_pcm=(mono_pcm, np.int64(mono_rate)))
        aural_signal.write_loudness_profile(str(mono_wav), mono_source, w_f32, preloaded_pcm=(mono_pcm, np.int64(mono_rate)))
        aural_harmony.write_chroma_profile(str(mono_wav), mono_source, w_f32, preloaded_pcm=(mono_pcm, np.int64(mono_rate)))
        aural_music_dsp.analyze_boundaries_only(
            str(mono_wav),
            mono_rate,
            0,
            mono_source["frames"],
            w_f32,
            "pocket.music/v1/master",
            preloaded_pcm=(mono_pcm, np.int64(mono_rate)),
        )


def test_imp06_preloaded_pcm_validation_errors_across_analyzers(tmp_path, monkeypatch):
    """Invalid preloaded_pcm inputs raise PocketError consistently across all modified analyzers."""
    sr = 24000
    wav = _synth_groove_wav(tmp_path / "val_err.wav", sr=sr, dur_s=6.0, channels=2, dropout_span=None)
    asset = identify_audio(wav)
    source = {k: asset[k] for k in ("sha256", "frames", "channels", "sample_rate", "format", "subtype")}
    stat = wav.stat()
    pcm, read_rate = sf.read(str(wav), dtype="float64", always_2d=True)

    bad_nan = pcm.copy()
    bad_nan[3 * sr + 10, 0] = np.nan
    bad_inf = pcm.copy()
    bad_inf[3 * sr + 10, 0] = np.inf

    common_bad = [
        ((pcm * 32767.0).astype(np.int16), read_rate),
        (pcm, read_rate - 1000),
        (pcm[:-10], read_rate),
        (bad_nan, read_rate),
        (bad_inf, read_rate),
        (pcm, True),
        (pcm[:, :, None], read_rate),
        (pcm,),  # malformed 1-tuple
    ]
    stereo_only_bad = [
        (pcm[:, :1], read_rate),
        (pcm[:, 0], read_rate),
    ]

    for bad in common_bad + stereo_only_bad:
        with pytest.raises(PocketError):
            aural_boundaries.BoundaryAttacks.measure(wav, source, 3 * sr, preloaded_pcm=bad)  # type: ignore[arg-type]
        with pytest.raises(PocketError):
            peek._analyze_crop(wav, asset, stat, 0, source["frames"], None, 4, preloaded_pcm=bad)  # type: ignore[arg-type]

    for idx, bad in enumerate(common_bad + stereo_only_bad):
        with pytest.raises(PocketError), aural_store.new_record(tmp_path / f"bad_sig_{idx}.aural", source) as w:
            aural_signal.write_signal(str(wav), source, w, preloaded_pcm=bad)  # type: ignore[arg-type]
        with pytest.raises(PocketError), aural_store.new_record(tmp_path / f"bad_loud_{idx}.aural", source) as w:
            aural_signal.write_loudness_profile(str(wav), source, w, preloaded_pcm=bad)  # type: ignore[arg-type]
        with pytest.raises(PocketError), aural_store.new_record(tmp_path / f"bad_chr_{idx}.aural", source) as w:
            aural_harmony.write_chroma_profile(str(wav), source, w, preloaded_pcm=bad)  # type: ignore[arg-type]

    for idx, bad in enumerate(common_bad):
        with pytest.raises(PocketError), aural_store.new_record(tmp_path / f"bad_bnd_{idx}.aural", source) as w:
            aural_music_dsp.analyze_boundaries_only(
                str(wav), sr, 0, source["frames"], w, "pocket.music/v1/master", preloaded_pcm=bad  # type: ignore[arg-type]
            )

    # Fast refusal when output_path exists must not decode audio.
    existing = tmp_path / "existing.aural"
    existing.write_text("keep", encoding="utf-8")
    decoded = _track_decodes(monkeypatch, wav)
    with pytest.raises(PocketError):
        aural_build(path=str(wav), output_path=str(existing), profile="dj_prep")
    assert len(decoded) == 0


def test_imp06_single_pass_speedup_with_simulated_open_decode_overhead(tmp_path, monkeypatch):
    """Single-pass dj_prep achieves >= 3x speedup when each audio decode open incurs fixed overhead."""
    wav = _synth_groove_wav(tmp_path / "speed_2s.wav", sr=24000, dur_s=2.0, channels=2, dropout_span=None)
    # Warm up lazy dj_prep module imports before timing so first-call import cost does not skew single-pass time.
    aural_build(path=str(wav), output_path=str(tmp_path / "speed_warmup.aural"), profile="dj_prep")
    delay_s = 0.75

    decoded_single = _track_decodes(monkeypatch, wav, delay_per_open_s=delay_s)
    t0 = time.perf_counter()
    aural_build(path=str(wav), output_path=str(tmp_path / "speed_single.aural"), profile="dj_prep")
    t_single = time.perf_counter() - t0
    assert len(decoded_single) == 1
    monkeypatch.undo()

    decoded_multi = _track_decodes(monkeypatch, wav, delay_per_open_s=delay_s)
    monkeypatch.setattr(aural_build_mod, "_should_preload_pcm", lambda *_a, **_kw: False)
    t1 = time.perf_counter()
    aural_build(path=str(wav), output_path=str(tmp_path / "speed_multi.aural"), profile="dj_prep")
    t_multi = time.perf_counter() - t1
    assert len(decoded_multi) >= 6
    assert t_multi >= 3.0 * t_single, f"Expected >=3x speedup (t_single={t_single:.3f}s, t_multi={t_multi:.3f}s)"
