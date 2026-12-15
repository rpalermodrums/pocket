# SPDX-License-Identifier: AGPL-3.0-only
"""Tier 1 & Tier 2 E2E tests for P2.1-P2.3 & IMP-06 (DSP adapters, Native ALS XML, Acquisition)."""

from __future__ import annotations

import gzip
import importlib.util
import json
import math
import os
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from e2e_synth_helpers import band_rms_db, synth_groove, write_minimal_template_als

from pocket_music.errors import PocketError

# ---------------------------------------------------------------------------
# F8: IMP-09 Bounded-Section Acquisition & Tool Discovery (5 Tier 1 + 5 Tier 2)
# ---------------------------------------------------------------------------


def _fake_acq_runner(tmp_path: Path, calls_log: list[list[str]], *, duration_sec: int = 120):
    source_wav = synth_groove(
        tmp_path / "remote_src.wav", bpm=124.0, duration_sec=2.0, sr=24000, subtype="PCM_16"
    )

    def _run(args, *, timeout=180):
        calls_log.append(list(args))
        if "--version" in args or "-version" in args:
            return subprocess.CompletedProcess(args, 0, "1.0.0-synth", "")
        if "--dump-single-json" in args:
            return subprocess.CompletedProcess(
                args,
                0,
                json.dumps(
                    {
                        "id": "fixture_src",
                        "format_id": "wave",
                        "ext": "wav",
                        "duration": duration_sec,
                        "title": "Synthetic Remote",
                        "acodec": "pcm_s16le",
                        "webpage_url": "https://example.org/src",
                    }
                ),
                "",
            )
        if "-show_streams" in args:
            return subprocess.CompletedProcess(
                args,
                0,
                json.dumps(
                    {
                        "streams": [
                            {
                                "codec_type": "audio",
                                "sample_rate": "24000",
                                "channels": 2,
                                "codec_name": "pcm_s16le",
                                "duration": "2.0",
                            }
                        ],
                        "format": {},
                    }
                ),
                "",
            )
        if "--write-info-json" in args:
            tpl = Path(args[args.index("-o") + 1])
            shutil.copyfile(source_wav, tpl.parent / "original.wav")
            (tpl.parent / "original.info.json").write_text(
                json.dumps(
                    {
                        "id": "fixture_src",
                        "format_id": "wave",
                        "ext": "wav",
                        "duration": duration_sec,
                        "title": "Synthetic Remote",
                        "acodec": "pcm_s16le",
                        "webpage_url": "https://example.org/src",
                    }
                ),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(args, 0, "", "")
        if "-c:a" in args:
            pcm, sr = sf.read(source_wav, dtype="float32")
            sf.write(args[-1], pcm, sr, subtype="FLOAT")
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(f"Unexpected args: {args}")

    return _run


def test_t1_f8_tool_discovery_finds_binaries_under_minimal_path(tmp_path, monkeypatch):
    from pocket_music import acquisition as acq

    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    local_bin = tmp_path / ".local" / "bin"
    local_bin.mkdir(parents=True)
    for tool in ("yt-dlp", "ffmpeg", "ffprobe", "deno"):
        p = local_bin / tool
        p.write_text("#!/bin/sh\necho 1.0\n", encoding="utf-8")
        p.chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))

    seen_execs: list[str] = []

    def _capture_run(args, *, timeout=180):
        seen_execs.append(args[0])
        return subprocess.CompletedProcess(
            args,
            0,
            json.dumps(
                {
                    "entries": [
                        {
                            "id": "abc",
                            "title": "Synth",
                            "webpage_url": "https://example.org/abc",
                            "duration": 180,
                        }
                    ]
                }
            ),
            "",
        )

    monkeypatch.setattr(acq, "_run", _capture_run)
    disc = acq.discover_sources("synth ambient", limit=1)
    assert len(disc["candidates"]) == 1
    assert seen_execs and Path(seen_execs[0]).is_file() and os.access(seen_execs[0], os.X_OK)


def test_t1_f8_plan_acquisition_supports_opt_in_bounded_section(tmp_path):
    from pocket_music import acquisition as acq

    handle = acq.plan_acquisition(
        "https://example.org/archival.wav",
        str(tmp_path / "plan_sect"),
        version_note="Synthetic archival excerpt",
        authorization_note="Generated test",
        expected_source_id="fixture_src",
        section_start_seconds=60.0,
        section_end_seconds=360.0,
    )
    assert handle["section_start_seconds"] == 60.0
    assert handle["section_end_seconds"] == 360.0


def test_t1_f8_acquire_source_passes_download_sections_when_opted_in(tmp_path, monkeypatch):
    from pocket_music import acquisition as acq

    calls: list[list[str]] = []
    monkeypatch.setattr(acq, "_run", _fake_acq_runner(tmp_path, calls, duration_sec=3600))
    handle = acq.plan_acquisition(
        "https://example.org/archival_long.wav",
        str(tmp_path / "plan_long"),
        version_note="Synthetic bounded section",
        authorization_note="Generated test",
        expected_source_id="fixture_src",
        section_start_seconds=120.0,
        section_end_seconds=420.0,
    )
    res = acq.acquire_source(
        handle["plan_dir"], expected_plan_sha256=handle["sha256"], output_dir=str(tmp_path / "acq_out")
    )
    assert res["status"] == "completed"
    dl_cmd = next(c for c in calls if "--write-info-json" in c)
    assert "--download-sections" in dl_cmd


def test_t1_f8_acquire_source_preserves_exact_pcm_without_hidden_resampling(tmp_path, monkeypatch):
    from pocket_music import acquisition as acq

    calls: list[list[str]] = []
    monkeypatch.setattr(acq, "_run", _fake_acq_runner(tmp_path, calls, duration_sec=60))
    handle = acq.plan_acquisition(
        "https://example.org/exact.wav",
        str(tmp_path / "plan_exact"),
        version_note="Generated fixture",
        authorization_note="Generated test",
        expected_source_id="fixture_src",
    )
    res = acq.acquire_source(
        handle["plan_dir"], expected_plan_sha256=handle["sha256"], output_dir=str(tmp_path / "exact_out")
    )
    assert res["decoded"]["sample_rate"] == 24000
    dec_cmd = next(c for c in calls if "-c:a" in c)
    assert "-ar" not in dec_cmd and "-af" not in dec_cmd


def test_t1_f8_discover_sources_and_inspect_formats_work_with_resolved_binary(tmp_path, monkeypatch):
    from pocket_music import acquisition as acq

    def _run(args, *, timeout=180):
        if "--flat-playlist" in args or "ytsearch" in " ".join(args):
            return subprocess.CompletedProcess(
                args,
                0,
                json.dumps(
                    {
                        "entries": [
                            {
                                "id": "abc",
                                "title": "Synth",
                                "webpage_url": "https://example.org/abc",
                                "duration": 180,
                            }
                        ]
                    }
                ),
                "",
            )
        return subprocess.CompletedProcess(
            args,
            0,
            json.dumps({"id": "abc", "formats": [{"format_id": "251", "acodec": "opus", "abr": 128}]}),
            "",
        )

    monkeypatch.setattr(acq, "_run", _run)
    disc = acq.discover_sources("synth ambient", limit=2)
    assert len(disc["candidates"]) >= 1
    fmts = acq.inspect_source_formats("https://example.org/abc")
    assert len(fmts["formats"]) >= 1


def test_t2_f8_missing_binary_in_empty_path_raises_structured_pocket_error(tmp_path, monkeypatch):
    from pocket_music import acquisition as acq

    empty_bin = tmp_path / "empty_bin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))
    with pytest.raises(PocketError, match=r"(?i)(unavailable|executable|not found|missing)"):
        acq.discover_sources("synth", executable="definitely-missing-yt-dlp")


def test_t2_f8_unbounded_over_1800s_full_file_acquisition_refused(tmp_path, monkeypatch):
    from pocket_music import acquisition as acq

    calls: list[list[str]] = []
    monkeypatch.setattr(acq, "_run", _fake_acq_runner(tmp_path, calls, duration_sec=2400))
    handle = acq.plan_acquisition(
        "https://example.org/too_long.wav",
        str(tmp_path / "plan_2400"),
        version_note="Generated fixture",
        authorization_note="Generated test",
        expected_source_id="fixture_src",
    )
    res = acq.acquire_source(
        handle["plan_dir"],
        expected_plan_sha256=handle["sha256"],
        output_dir=str(tmp_path / "refused_2400"),
    )
    assert res["status"] == "failed"
    assert res["ready_for_analysis"] is False
    assert res["ready_as_requested_recording"] is False
    assert "30-minute" in res["reason"]
    assert not any(c for c in calls if "--write-info-json" in c)


def test_t2_f8_bounded_section_exceeding_1800s_or_inverted_bounds_refused(tmp_path):
    from pocket_music import acquisition as acq

    for s0, s1 in ((0.0, 2400.0), (300.0, 100.0), (-5.0, 60.0)):
        with pytest.raises(PocketError, match=r"(?i)(section|1800|bound|duration|start|end|range|exceed)"):
            acq.plan_acquisition(
                "https://example.org/bad_bounds.wav",
                str(tmp_path / f"bad_{s0}_{s1}"),
                version_note="Generated fixture",
                authorization_note="Generated test",
                section_start_seconds=s0,
                section_end_seconds=s1,
            )


def test_t2_f8_spotify_urls_strictly_refused(tmp_path):
    from pocket_music import acquisition as acq

    with pytest.raises(PocketError, match=r"(?i)(spotify|acquisition)"):
        acq.plan_acquisition(
            "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC",
            str(tmp_path / "sp"),
            version_note="Forbidden",
            authorization_note="Forbidden",
        )


def test_t2_f8_tampered_plan_sha256_refused_before_subprocess(tmp_path, monkeypatch):
    from pocket_music import acquisition as acq

    handle = acq.plan_acquisition(
        "https://example.org/tamper.wav",
        str(tmp_path / "plan_t"),
        version_note="Generated fixture",
        authorization_note="Generated test",
    )
    monkeypatch.setattr(
        acq, "_run", lambda *a, **k: pytest.fail("Must refuse before running external binary")
    )
    with pytest.raises(PocketError, match="identity"):
        acq.acquire_source(
            handle["plan_dir"], expected_plan_sha256="0" * 64, output_dir=str(tmp_path / "bad_sha")
        )


# ---------------------------------------------------------------------------
# F14: IMP-06 Single-Pass aural_build(profile="dj_prep") (5 Tier 1 + 5 Tier 2)
# ---------------------------------------------------------------------------


def test_t1_f14_single_pass_dj_prep_builds_all_required_layers(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_store import aural_inspect

    wav = synth_groove(
        tmp_path / "sp.wav", bpm=124.0, duration_sec=24.0, sr=24000, bass_dropout_span=(8.0, 14.0)
    )
    aural_p = tmp_path / "sp.aural"
    rec = aural_build(path=str(wav), output_path=str(aural_p), profile="dj_prep")
    assert rec["profile"] == "dj_prep"
    layers = {layer["name"] for layer in aural_inspect(path=str(aural_p))["layers"]}
    assert {"signal.window", "signal.loudness", "rhythm.grid", "harmony.chroma"} <= layers


def test_t1_f14_single_pass_dj_prep_produces_deterministic_identical_sqlite_records(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_store import aural_inspect, aural_query

    wav = synth_groove(tmp_path / "det.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    a1 = tmp_path / "det1.aural"
    a2 = tmp_path / "det2.aural"
    r1 = aural_build(path=str(wav), output_path=str(a1), profile="dj_prep")
    r2 = aural_build(path=str(wav), output_path=str(a2), profile="dj_prep")
    assert r1["source"] == r2["source"]
    assert r1["drum_grid"] == r2["drum_grid"]
    assert r1["loudness_profile"]["integrated_lufs"] == r2["loudness_profile"]["integrated_lufs"]
    i1 = aural_inspect(path=str(a1))
    q1 = aural_query(path=str(a1), layer="signal.window", start_frame=0, end_frame=i1["source"]["frames"])
    q2 = aural_query(path=str(a2), layer="signal.window", start_frame=0, end_frame=i1["source"]["frames"])
    assert q1["rows"] == q2["rows"]


def test_t1_f14_single_pass_dj_prep_decodes_source_audio_at_most_once(tmp_path, monkeypatch):
    from pocket_music import aural_build as ab

    wav = synth_groove(tmp_path / "once.wav", bpm=124.0, duration_sec=18.0, sr=24000)
    orig_sf_read = sf.SoundFile.read
    orig_sf_blocks = sf.SoundFile.blocks
    decoded_ids: set[int] = set()

    def _track_read(self, *args, **kwargs):
        if getattr(self, "name", None) and Path(str(self.name)).resolve() == wav.resolve():
            decoded_ids.add(id(self))
        return orig_sf_read(self, *args, **kwargs)

    def _track_blocks(self, *args, **kwargs):
        if getattr(self, "name", None) and Path(str(self.name)).resolve() == wav.resolve():
            decoded_ids.add(id(self))
        return orig_sf_blocks(self, *args, **kwargs)

    monkeypatch.setattr(sf.SoundFile, "read", _track_read)
    monkeypatch.setattr(sf.SoundFile, "blocks", _track_blocks)
    ab.aural_build(path=str(wav), output_path=str(tmp_path / "once.aural"), profile="dj_prep")
    assert len(decoded_ids) <= 1, f"Expected single-pass shared PCM decode (<= 1), got {len(decoded_ids)}"


def test_t1_f14_single_pass_dj_prep_passes_aural_validate(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_tools import aural_validate

    wav = synth_groove(tmp_path / "val.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    aural_p = tmp_path / "val.aural"
    aural_build(path=str(wav), output_path=str(aural_p), profile="dj_prep")
    val = aural_validate(path=str(aural_p))
    assert val["valid"] is True


def test_t1_f14_single_pass_dj_prep_preserves_source_sha256_and_frames(tmp_path):
    from pocket_music.assets import sha256_file
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_store import aural_inspect

    wav = synth_groove(tmp_path / "id.wav", bpm=124.0, duration_sec=16.0, sr=24000)
    aural_p = tmp_path / "id.aural"
    aural_build(path=str(wav), output_path=str(aural_p), profile="dj_prep")
    info = aural_inspect(path=str(aural_p))
    assert info["source"]["sha256"] == sha256_file(str(wav))
    assert info["source"]["frames"] == 24000 * 16


def test_t2_f14_aural_build_refuses_overwriting_existing_output(tmp_path):
    from pocket_music.aural_build import aural_build

    wav = synth_groove(tmp_path / "ex.wav", bpm=124.0, duration_sec=10.0, sr=24000)
    out = tmp_path / "ex.aural"
    out.write_text("do-not-overwrite", encoding="utf-8")
    with pytest.raises(PocketError, match=r"(?i)(exist|overwrite|output)"):
        aural_build(path=str(wav), output_path=str(out), profile="dj_prep")


def test_t2_f14_aural_build_refuses_unknown_profile(tmp_path):
    from pocket_music.aural_build import aural_build

    wav = synth_groove(tmp_path / "prof.wav", bpm=124.0, duration_sec=10.0, sr=24000)
    with pytest.raises(PocketError, match=r"(?i)(profile|unknown|unsupported)"):
        aural_build(path=str(wav), output_path=str(tmp_path / "p.aural"), profile="magic_profile")


def test_t2_f14_single_pass_dj_prep_handles_short_8s_clip_without_error(tmp_path):
    from pocket_music.aural_build import aural_build

    wav = synth_groove(tmp_path / "short8.wav", bpm=124.0, duration_sec=8.0, sr=24000)
    rec = aural_build(path=str(wav), output_path=str(tmp_path / "short8.aural"), profile="dj_prep")
    assert rec["profile"] == "dj_prep"


def test_t2_f14_single_pass_dj_prep_honors_signal_version_v2(tmp_path):
    from pocket_music.aural_build import aural_build
    from pocket_music.aural_signal import PRODUCER_V2

    wav = synth_groove(tmp_path / "v2.wav", bpm=124.0, duration_sec=16.0, sr=24000)
    rec = aural_build(
        path=str(wav), output_path=str(tmp_path / "v2.aural"), profile="dj_prep", signal_version="v2"
    )
    assert rec["signal_producer"] == PRODUCER_V2


def test_t2_f14_aural_build_refuses_corrupt_audio_file(tmp_path):
    from pocket_music.aural_build import aural_build

    bad = tmp_path / "corrupt.wav"
    bad.write_bytes(b"NOT_A_VALID_RIFF_WAV")
    with pytest.raises(PocketError, match=r"(?i)(read|decode|corrupt|format|audio|soundfile|open)"):
        aural_build(path=str(bad), output_path=str(tmp_path / "corrupt.aural"), profile="dj_prep")


# ---------------------------------------------------------------------------
# F20: IMP-16 & IMP-19 Offline Warping & Versioned dsp_adapters (5 + 5)
# ---------------------------------------------------------------------------


def test_t1_f20_dsp_adapters_discovers_ffmpeg_with_soxr_and_rubberband():
    from pocket_music.dsp_adapters import inspect_dsp_capabilities

    caps = inspect_dsp_capabilities()
    assert "profiles" in caps
    assert "catmull_rom_cubic/v1" in caps["profiles"]
    if shutil.which("ffmpeg") or Path("/opt/homebrew/bin/ffmpeg").is_file():
        assert caps["ffmpeg"]["available"] is True


def test_t1_f20_libsoxr_28bit_resamples_preserving_high_frequency_air(tmp_path):
    from pocket_music.dsp_adapters import discover_dsp_adapters, resample_pcm_profile

    if not discover_dsp_adapters()["profiles"]["libsoxr_28bit/v1"]["available"]:
        pytest.skip("Optional ffmpeg (libsoxr) binary unavailable in this environment")

    sr_in = 44100
    t = np.arange(sr_in * 2, dtype=np.float64) / sr_in
    # 15 kHz high-frequency air sine + 100 Hz bass
    pcm = np.column_stack(
        [0.3 * np.sin(2.0 * math.pi * 15000.0 * t) + 0.3 * np.sin(2.0 * math.pi * 100.0 * t)] * 2
    )
    out, sr_out = resample_pcm_profile(pcm, sr_in, 48000, profile="libsoxr_28bit/v1")
    assert sr_out == 48000
    assert abs(len(out) - 48000 * 2) <= 256
    assert band_rms_db(out, sr_out, 13000.0, 17000.0) > -20.0


def test_t1_f20_librubberband_mixed_formant_stretches_tempo_preserving_pitch():
    from pocket_music.dsp_adapters import discover_dsp_adapters, time_stretch_pcm_profile

    if not discover_dsp_adapters()["profiles"]["librubberband_mixed_formant/v1"]["available"]:
        pytest.skip("Optional ffmpeg (librubberband) binary unavailable in this environment")

    sr = 48000
    t = np.arange(sr * 3, dtype=np.float64) / sr
    pcm = np.column_stack([0.35 * np.sin(2.0 * math.pi * 440.0 * t)] * 2)
    out = time_stretch_pcm_profile(pcm, sr, tempo_ratio=1.05, profile="librubberband_mixed_formant/v1")
    expected_len = round(len(pcm) / 1.05)
    assert abs(len(out) - expected_len) <= int(0.05 * sr)
    # Verify 440 Hz pitch center preserved (not shifted to 462 Hz).
    mono = np.mean(out, axis=1)
    freqs = np.fft.rfftfreq(len(mono), 1.0 / sr)
    peak_hz = float(freqs[int(np.argmax(np.abs(np.fft.rfft(mono))))])
    assert abs(peak_hz - 440.0) <= 6.0


def test_t1_f20_catmull_rom_cubic_resamples_with_zero_external_binaries():
    from pocket_music.dsp_adapters import resample_pcm_profile

    sr_in = 44100
    t = np.arange(sr_in, dtype=np.float64) / sr_in
    pcm = np.column_stack([0.3 * np.sin(2.0 * math.pi * 1000.0 * t)] * 2)
    out, sr_out = resample_pcm_profile(pcm, sr_in, 48000, profile="catmull_rom_cubic/v1")
    assert sr_out == 48000 and len(out) == 48000


def test_t1_f20_set_audition_plan_declares_explicit_dsp_profile_metadata(tmp_path):
    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=120.0, duration_sec=20.0, sr=24000)
    w2 = synth_groove(tmp_path / "b.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "b"),
        project_name="DspMeta",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 120.0},
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 24.0,
                "overlap_from_prev": 8.0,
                "native_bpm": 124.0,
            },
        ],
    )
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "b/build_manifest.json"),
        output_dir=str(tmp_path / "aud"),
        render_rough_preview=True,
        dsp_profile="catmull_rom_cubic/v1",
    )
    assert "catmull_rom_cubic/v1" in json.dumps(plan)


def test_t2_f20_missing_ffmpeg_fails_closed_when_strict_profile_requested(monkeypatch):
    from pocket_music import dsp_adapters

    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(
        dsp_adapters, "discover_external_tools", lambda *a, **k: {"ffmpeg": None, "ffprobe": None}
    )
    pcm = np.zeros((4800, 2), dtype=np.float64)
    with pytest.raises(PocketError, match=r"(?i)(ffmpeg|soxr|unavailable|missing|binary)"):
        dsp_adapters.resample_pcm_profile(pcm, 44100, 48000, profile="libsoxr_28bit/v1")


def test_t2_f20_pedalboard_dsp_adapter_handles_installed_or_missing_cleanly(monkeypatch):
    from pocket_music import dsp_adapters

    pcm = np.zeros((4800, 2), dtype=np.float64)
    if importlib.util.find_spec("pedalboard") is None:
        with pytest.raises(PocketError, match=r"(?i)(pedalboard|dsp|optional|missing|unavailable)"):
            dsp_adapters.apply_effect_profile(pcm, 48000, profile="pedalboard_dsp/v1")
    else:
        out = dsp_adapters.apply_effect_profile(pcm, 48000, profile="pedalboard_dsp/v1")
        assert out.shape == pcm.shape
    # Also simulate missing pedalboard explicitly to guarantee clean refusal.
    monkeypatch.setitem(__import__("sys").modules, "pedalboard", None)
    with pytest.raises(PocketError, match=r"(?i)(pedalboard|dsp|optional|missing|unavailable)"):
        dsp_adapters.apply_effect_profile(pcm, 48000, profile="pedalboard_dsp/v1")


def test_t2_f20_unknown_dsp_profile_raises_pocket_error():
    from pocket_music.dsp_adapters import resample_pcm_profile

    pcm = np.zeros((4800, 2), dtype=np.float64)
    with pytest.raises(PocketError, match=r"(?i)(profile|unknown|unsupported)"):
        resample_pcm_profile(pcm, 44100, 48000, profile="nonexistent_resampler/v9")


def test_t2_f20_extreme_tempo_ratio_or_nan_pcm_refused():
    from pocket_music.dsp_adapters import resample_pcm_profile, time_stretch_pcm_profile

    with pytest.raises(PocketError, match=r"(?i)(finite|nan|non-?finite|pcm)"):
        resample_pcm_profile(np.full((2400, 2), np.nan), 44100, 48000, profile="catmull_rom_cubic/v1")
    with pytest.raises(PocketError, match=r"(?i)(ratio|tempo|range|bound|extreme)"):
        time_stretch_pcm_profile(
            np.zeros((2400, 2)), 48000, tempo_ratio=10.0, profile="librubberband_mixed_formant/v1"
        )


def test_t2_f20_default_preview_without_dsp_profile_remains_tagged_preview_only(tmp_path):
    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    w2 = synth_groove(tmp_path / "b.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "b"),
        project_name="PreviewTag",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 124.0},
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 24.0,
                "overlap_from_prev": 8.0,
                "native_bpm": 124.0,
            },
        ],
    )
    plan = set_audition_plan(
        build_manifest_path=str(tmp_path / "b/build_manifest.json"),
        output_dir=str(tmp_path / "aud"),
        render_rough_preview=True,
    )
    assert plan["dsp_fidelity"] == "preview_only_not_live_dsp"


# ---------------------------------------------------------------------------
# F21: IMP-08 Native .als Per-Clip WarpMode, BassMono, Eq8/Bands.7 & Returns
# ---------------------------------------------------------------------------


def test_t1_f21_native_als_writes_per_clip_warp_mode(tmp_path):
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    w2 = synth_groove(tmp_path / "b.wav", bpm=120.0, duration_sec=20.0, sr=24000)
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "warp_xml"),
        project_name="WarpModeXML",
        tempo_bpm=124.0,
        slots=[
            {
                "deck": "A",
                "source_path": str(w1),
                "duration_beats": 24.0,
                "native_bpm": 124.0,
                "warp_mode": "beats",
            },
            {
                "deck": "B",
                "source_path": str(w2),
                "duration_beats": 24.0,
                "overlap_from_prev": 8.0,
                "native_bpm": 120.0,
                "warp_mode": "complex_pro",
            },
        ],
    )
    root = ET.fromstring(gzip.open(res["als_path"], "rb").read().decode("utf-8"))
    modes = [el.attrib.get("Value") for el in root.findall(".//AudioClip/WarpMode")]
    assert "0" in modes and "6" in modes


def test_t1_f21_native_als_writes_lpf_cuts_onto_eq8_bands7(tmp_path):
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "lpf_xml"),
        project_name="LpfXML",
        tempo_bpm=124.0,
        slots=[
            {
                "deck": "A",
                "source_path": str(w1),
                "duration_beats": 24.0,
                "native_bpm": 124.0,
                "lpf_cuts": [{"rel_start_beat": 12.0, "rel_end_beat": 24.0, "freq_hz": 1800.0}],
            }
        ],
    )
    root = ET.fromstring(gzip.open(res["als_path"], "rb").read().decode("utf-8"))
    deck_a = root.find(".//Tracks/AudioTrack[@Id='10']")
    bands7_tid = deck_a.find(
        "./DeviceChain/DeviceChain/Devices/Eq8/Bands.7/ParameterA/Freq/AutomationTarget"
    ).attrib["Id"]
    env = next(
        e
        for e in deck_a.findall("./AutomationEnvelopes/Envelopes/AutomationEnvelope")
        if e.find("./EnvelopeTarget/PointeeId").attrib["Value"] == bands7_tid
    )
    vals = [float(e.attrib.get("Value", "0")) for e in env.findall("./Automation/Events/FloatEvent")]
    assert any(abs(v - 1800.0) < 1e-2 for v in vals)


def test_t1_f21_aux_duck_main_mids_db_auto_generates_main_deck_carve(tmp_path):
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "main.wav", bpm=124.0, duration_sec=24.0, sr=24000)
    aux_w = synth_groove(tmp_path / "aux.wav", bpm=124.0, duration_sec=10.0, sr=24000)
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "duck_mid"),
        project_name="DuckMid",
        tempo_bpm=124.0,
        slots=[{"deck": "A", "source_path": str(w1), "duration_beats": 32.0, "native_bpm": 124.0}],
        aux_clips=[
            {
                "lane": "aux",
                "source_path": str(aux_w),
                "arr_start_beat": 8.0,
                "duration_beats": 16.0,
                "native_bpm": 124.0,
                "duck_main_mids_db": -6.0,
            }
        ],
    )
    assert res["thread_validation"]["verified"] is True
    root = ET.fromstring(gzip.open(res["als_path"], "rb").read().decode("utf-8"))
    deck_a = root.find(".//Tracks/AudioTrack[@Id='10']")
    mid_tid = deck_a.find(
        "./DeviceChain/DeviceChain/Devices/Eq8/Bands.2/ParameterA/Gain/AutomationTarget"
    ).attrib["Id"]
    env = next(
        e
        for e in deck_a.findall("./AutomationEnvelopes/Envelopes/AutomationEnvelope")
        if e.find("./EnvelopeTarget/PointeeId").attrib["Value"] == mid_tid
    )
    vals = [float(e.attrib.get("Value", "0")) for e in env.findall("./Automation/Events/FloatEvent")]
    assert any(abs(v - (-6.0)) < 1e-2 for v in vals)


def test_t1_f21_native_als_configures_stereo_gain_bass_mono(tmp_path):
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "bass_mono"),
        project_name="BassMono",
        tempo_bpm=124.0,
        bass_mono_hz=130.0,
        slots=[{"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 124.0}],
    )
    root = ET.fromstring(gzip.open(res["als_path"], "rb").read().decode("utf-8"))
    bm_flags = [el.attrib.get("Value") for el in root.findall(".//StereoGain/BassMono/Manual")]
    bm_freqs = [
        float(el.attrib.get("Value", "0")) for el in root.findall(".//StereoGain/BassMonoFrequency/Manual")
    ]
    assert "true" in bm_flags
    assert any(abs(f - 130.0) < 1e-2 for f in bm_freqs)


def test_t1_f21_native_als_tunes_return_tracks_and_validates_with_thread(tmp_path):
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als", include_returns=True)
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "ret_fx"),
        project_name="ReturnFX",
        tempo_bpm=124.0,
        return_fx={"reverb": {"decay_ms": 2100.0}, "delay": {"feedback": 0.35}},
        slots=[{"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 124.0}],
    )
    assert res["thread_validation"]["verified"] is True
    root = ET.fromstring(gzip.open(res["als_path"], "rb").read().decode("utf-8"))
    decays = [float(el.attrib.get("Value", "0")) for el in root.findall(".//Reverb/DecayTime/Manual")]
    assert any(abs(d - 2100.0) < 1e-2 for d in decays)


def test_t2_f21_unsupported_warp_mode_raises_pocket_error(tmp_path):
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    with pytest.raises(PocketError, match=r"(?i)(warp_mode|warp mode|unsupported)"):
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp_path / "bad_wm"),
            project_name="BadWM",
            tempo_bpm=124.0,
            slots=[
                {
                    "deck": "A",
                    "source_path": str(w1),
                    "duration_beats": 24.0,
                    "native_bpm": 124.0,
                    "warp_mode": "superstretch",
                }
            ],
        )


@pytest.mark.parametrize("bad_freq", [-50.0, 0.0, 45000.0])
def test_t2_f21_invalid_lpf_cuts_or_bass_mono_hz_refused(tmp_path, bad_freq):
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    with pytest.raises(PocketError, match=r"(?i)(freq|lpf|hz|range|positive|nyquist)"):
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp_path / f"bad_freq_{bad_freq}"),
            project_name="BadFreq",
            tempo_bpm=124.0,
            slots=[
                {
                    "deck": "A",
                    "source_path": str(w1),
                    "duration_beats": 24.0,
                    "native_bpm": 124.0,
                    "lpf_cuts": [{"rel_start_beat": 0.0, "rel_end_beat": 8.0, "freq_hz": bad_freq}],
                }
            ],
        )
    with pytest.raises(PocketError, match=r"(?i)(bass_mono|hz|freq|range|positive)"):
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp_path / f"bad_bm_{bad_freq}"),
            project_name="BadBM",
            tempo_bpm=124.0,
            bass_mono_hz=bad_freq,
            slots=[{"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 124.0}],
        )


def test_t2_f21_out_of_range_duck_main_mids_db_refused(tmp_path):
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "main.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    aux_w = synth_groove(tmp_path / "aux.wav", bpm=124.0, duration_sec=8.0, sr=24000)
    with pytest.raises(PocketError, match=r"(?i)(duck_main_mids|carve|gain|range|db)"):
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp_path / "bad_duck"),
            project_name="BadDuck",
            tempo_bpm=124.0,
            slots=[{"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 124.0}],
            aux_clips=[
                {
                    "lane": "aux",
                    "source_path": str(aux_w),
                    "arr_start_beat": 4.0,
                    "duration_beats": 8.0,
                    "native_bpm": 124.0,
                    "duck_main_mids_db": 12.0,
                }
            ],
        )


def test_t2_f21_missing_return_tracks_when_return_fx_requested_fails_explicitly(tmp_path):
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "no_ret.als", include_returns=False)
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    with pytest.raises(PocketError, match=r"(?i)(return|reverb|delay|track|missing)"):
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp_path / "no_ret_out"),
            project_name="NoRet",
            tempo_bpm=124.0,
            return_fx={"reverb": {"decay_ms": 2000.0}},
            slots=[{"deck": "A", "source_path": str(w1), "duration_beats": 24.0, "native_bpm": 124.0}],
        )


def test_t2_f21_stale_template_fileref_paths_remain_sanitized(tmp_path):
    from pocket_music.set_build_als import set_build_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    w1 = synth_groove(tmp_path / "a.wav", bpm=124.0, duration_sec=20.0, sr=24000)
    res = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "sanitize"),
        project_name="Sanitize",
        tempo_bpm=124.0,
        bass_mono_hz=130.0,
        slots=[
            {
                "deck": "A",
                "source_path": str(w1),
                "duration_beats": 24.0,
                "native_bpm": 124.0,
                "warp_mode": "complex_pro",
            }
        ],
    )
    xml_text = gzip.open(res["als_path"], "rb").read().decode("utf-8")
    assert "/stale/machine/path/" not in xml_text
