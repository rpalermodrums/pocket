# SPDX-License-Identifier: AGPL-3.0-only
import functools
import hashlib
import http.server
import json
import math
import shutil
import subprocess
import threading
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from pocket_music import acquisition as acq
from pocket_music.assets import sha256_file
from pocket_music.errors import PocketError


def planned(tmp_path, **kwargs):
    return acq.plan_acquisition("https://example.org/fixture.wav", str(tmp_path / "plan"),
                                version_note="Generated fixture; no recording edition inferred",
                                authorization_note="Generated test audio", expected_source_id="fixture", **kwargs)


def execute(tmp_path, handle):
    return acq.acquire_source(handle["plan_dir"], expected_plan_sha256=handle["sha256"],
                              output_dir=str(tmp_path / "result"))


class FixtureRunner:
    def __init__(self, tmp_path, *, silent=False):
        self.source = tmp_path / "source.wav"
        signal = np.zeros(16000) if silent else .12 * np.sin(2 * np.pi * 440 * np.arange(16000) / 16000)
        sf.write(self.source, signal, 16000, subtype="PCM_16")
        self.info = {"id": "fixture", "format_id": "wave", "ext": "wav", "duration": 1,
                     "title": "Generated test", "acodec": "pcm_s16le", "webpage_url": "https://example.org"}
        self.partial = self.bad_decode = self.mismatch = False
        self.calls = []

    def __call__(self, args, *, timeout=180):
        self.calls.append(args)
        if "--version" in args or "-version" in args:
            text = "fixture-version"
        elif "--dump-single-json" in args:
            text = json.dumps(self.info)
        elif "-show_streams" in args:
            text = json.dumps({"streams": [{"codec_type": "audio", "sample_rate": "16000", "channels": 1,
                                           "codec_name": "pcm_s16le", "duration": "1.0"}], "format": {}})
        elif "--write-info-json" in args:
            template = Path(args[args.index("-o") + 1])
            original = template.parent / ("original.wav.part" if self.partial else "original.wav")
            shutil.copyfile(self.source, original)
            info = {**self.info, "id": "wrong"} if self.mismatch else self.info
            (template.parent / "original.info.json").write_text(json.dumps(info))
            text = ""
        elif "-c:a" in args:
            signal, rate = sf.read(self.source, dtype="float32")
            sf.write(args[-1], signal, rate, subtype="FLOAT")
            return subprocess.CompletedProcess(args, 1 if self.bad_decode else 0, "", "broken" if self.bad_decode else "")
        else:
            raise AssertionError(args)
        return subprocess.CompletedProcess(args, 0, text, "")


def test_original_and_float_derivative_exact_no_hidden_processing(tmp_path, monkeypatch):
    runner = FixtureRunner(tmp_path)
    monkeypatch.setattr(acq, "_run", runner)
    handle = planned(tmp_path)
    result = execute(tmp_path, handle)
    assert result["status"] == "completed" and result["ready_for_analysis"]
    assert not result["ready_as_requested_recording"] and result["version_identity"] == "unverified"
    assert result["original"]["sha256"] == sha256_file(runner.source)
    data, rate = sf.read(result["decoded"]["local_path"], dtype="float32")
    expected, _ = sf.read(runner.source, dtype="float32")
    np.testing.assert_array_equal(data, expected)
    assert rate == 16000 and result["decoded"]["channels"] == 1
    command = next(c for c in runner.calls if "-c:a" in c)
    assert "-ar" not in command and "-ac" not in command and "-af" not in command
    with pytest.raises(PocketError, match="already exists"):
        execute(tmp_path, handle)


@pytest.mark.parametrize("mode", ["partial", "bad_decode", "mismatch"])
def test_partial_bad_decode_and_wrong_source_preserved_as_failed(tmp_path, monkeypatch, mode):
    runner = FixtureRunner(tmp_path)
    setattr(runner, mode, True)
    monkeypatch.setattr(acq, "_run", runner)
    result = execute(tmp_path, planned(tmp_path))
    assert result["status"] == "failed" and not result["ready_for_analysis"]
    assert Path(result["path"]).exists() and (tmp_path / "result" / ".staging").exists()


def test_silent_file_kept_but_not_ready(tmp_path, monkeypatch):
    runner = FixtureRunner(tmp_path, silent=True)
    monkeypatch.setattr(acq, "_run", runner)
    result = execute(tmp_path, planned(tmp_path))
    assert result["status"] == "completed" and not result["ready_for_analysis"]
    assert "digital_silence" in result["signal"]["reasons"]


def test_decoded_mutation_during_scan_is_not_published(tmp_path, monkeypatch):
    runner = FixtureRunner(tmp_path)
    monkeypatch.setattr(acq, "_run", runner)
    original_scan = acq._scan
    def changed(path):
        result = original_scan(path)
        sf.write(path, np.ones(16000) * .01, 16000, subtype="FLOAT")
        return result
    monkeypatch.setattr(acq, "_scan", changed)
    result = execute(tmp_path, planned(tmp_path))
    assert result["status"] == "failed" and "changed during signal" in result["reason"]


def test_stale_plan_before_any_execution(tmp_path, monkeypatch):
    handle = planned(tmp_path)
    monkeypatch.setattr(acq, "_run", lambda *a, **k: pytest.fail("Must not run"))
    with pytest.raises(PocketError, match="identity"):
        acq.acquire_source(handle["plan_dir"], expected_plan_sha256="0" * 64,
                           output_dir=str(tmp_path / "bad"))
    assert not (tmp_path / "bad").exists()


def test_explicit_conversion_is_checked_not_merely_labeled(tmp_path, monkeypatch):
    runner = FixtureRunner(tmp_path)
    monkeypatch.setattr(acq, "_run", runner)
    result = execute(tmp_path, planned(tmp_path, sample_rate=48000, channels=2))
    assert result["status"] == "failed" and "policy mismatch" in result["reason"]
    command = next(c for c in runner.calls if "-c:a" in c)
    assert command[command.index("-ar") + 1] == "48000"
    assert command[command.index("-ac") + 1] == "2"


def test_malformed_metadata_preserved_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(acq, "_run", lambda args, **kw: subprocess.CompletedProcess(args, 0, "not-json", ""))
    result = execute(tmp_path, planned(tmp_path))
    assert result["status"] == "failed" and not result["ready_for_analysis"]


@pytest.mark.parametrize("url", ["file:///secret", "https://name:password@example.org/x", "https://open.spotify.com/track/x"])
def test_unsupported_urls(tmp_path, url):
    with pytest.raises(PocketError):
        acq.plan_acquisition(url, str(tmp_path / "bad"), version_note="unknown", authorization_note="fixture")


def test_discovery_is_bounded_and_does_not_download(monkeypatch):
    calls = []
    def metadata(args, **kwargs):
        calls.append(args)
        return {"entries": [{"id": str(n), "url": f"https://example.org/{n}"} for n in range(6)]}
    monkeypatch.setattr(acq, "_json_command", metadata)
    result = acq.discover_sources("artist song", limit=2)
    assert len(result["candidates"]) == 2 and not result["downloaded"]
    assert "--skip-download" in calls[0] and calls[0][-1] == "ytsearch2:artist song"
    with pytest.raises(PocketError):
        acq.discover_sources("artist", limit=11)


def test_reviewed_format_retry_is_pinned_and_mismatch_fails(tmp_path, monkeypatch):
    runner = FixtureRunner(tmp_path)
    monkeypatch.setattr(acq, "_run", runner)
    result = execute(tmp_path, planned(tmp_path, format_id="wave"))
    assert result["status"] == "completed"
    commands = [c for c in runner.calls if "-f" in c]
    assert all(c[c.index("-f") + 1] == "wave" for c in commands)
    other = tmp_path / "other"
    other.mkdir()
    failed = execute(other, planned(other, format_id="different"))
    assert failed["status"] == "failed" and "explicitly selected" in failed["reason"]
    assert not (other / "result" / ".staging" / "original.wav").exists()


def test_zero_exit_with_decoder_error_still_fails(tmp_path, monkeypatch):
    runner = FixtureRunner(tmp_path)
    def warning(args, **kwargs):
        result = runner(args, **kwargs)
        if "-c:a" in args:
            return subprocess.CompletedProcess(args, 0, "", "Error parsing Opus packet header.")
        return result
    monkeypatch.setattr(acq, "_run", warning)
    result = execute(tmp_path, planned(tmp_path))
    assert result["status"] == "failed" and not result["ready_for_analysis"]


def test_format_inspection_is_bounded_and_sanitized(monkeypatch):
    monkeypatch.setattr(acq, "_json_command", lambda *args, **kwargs: {
        "id": "example", "formats": [
            {"format_id": "140", "acodec": "aac", "url": "https://cdn.invalid/?secret=abc"},
            {"format_id": "251", "acodec": "opus"}, {"format_id": "video", "acodec": "none"}]})
    result = acq.inspect_source_formats("https://example.org/audio", limit=1)
    assert len(result["formats"]) == 1 and result["total_audio_formats"] == 2 and result["truncated"]
    assert "secret" not in json.dumps(result) and not result["downloaded"]


@pytest.mark.parametrize("format_id", ["140/251", "bestaudio", "", "-f 140", None])
def test_format_id_requires_concrete_token(tmp_path, format_id):
    if format_id is None:
        # Omission selects the default.
        planned(tmp_path, format_id=format_id)
    else:
        with pytest.raises(PocketError):
            planned(tmp_path, format_id=format_id)


def test_real_ytdlp_generated_http_audio(tmp_path):
    """No public recording: exercise optional binaries against a local generated WAV."""
    binaries = [shutil.which(x) for x in ("yt-dlp", "ffmpeg", "ffprobe")]
    if not all(binaries):
        pytest.skip("Optional yt-dlp/ffmpeg/ffprobe are not installed")
    source = tmp_path / "served"
    source.mkdir()
    t = np.arange(32000) / 16000
    sf.write(source / "fixture.wav", .1 * np.sin(2 * np.pi * 431 * t), 16000, subtype="PCM_16")
    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass
    handler = functools.partial(QuietHandler, directory=str(source))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        handle = acq.plan_acquisition(f"http://127.0.0.1:{server.server_port}/fixture.wav",
                                      str(tmp_path / "plan"), version_note="Generated fixture",
                                      authorization_note="Test-generated original")
        result = acq.acquire_source(handle["plan_dir"], expected_plan_sha256=handle["sha256"],
                                    output_dir=str(tmp_path / "acquired"), yt_dlp_executable=binaries[0],
                                    ffmpeg_executable=binaries[1], ffprobe_executable=binaries[2])
        assert result["status"] == "completed", result
        assert result["original"]["sha256"] == sha256_file(source / "fixture.wav")
        assert result["decoded"]["frames"] == 32000
        assert result["decoded"]["sample_rate"] == 16000 and result["decoded"]["channels"] == 1
        original, _ = sf.read(source / "fixture.wav", dtype="float32")
        decoded, _ = sf.read(result["decoded"]["local_path"], dtype="float32")
        np.testing.assert_array_equal(original, decoded)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_tool_discovery_minimal_path_resolves_fallback_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(acq.shutil, "which", lambda _name: None)
    local_bin = tmp_path / ".local" / "bin"
    local_bin.mkdir(parents=True)
    for name in ("yt-dlp", "ffmpeg", "ffprobe", "deno"):
        exe = local_bin / name
        exe.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
        exe.chmod(0o755)
    monkeypatch.setattr(acq, "_tool_search_dirs", lambda: (local_bin,))

    tools = acq.discover_external_tools()
    assert tools == {name: str(local_bin / name) for name in ("yt-dlp", "ffmpeg", "ffprobe", "deno")}

    runner = FixtureRunner(tmp_path)
    monkeypatch.setattr(acq, "_run", runner)
    runner.info["entries"] = [{"id": "fixture", "title": "Generated test", "webpage_url": "https://example.org/fixture", "duration": 10}]
    disc = acq.discover_sources("synth", limit=1)
    assert len(disc["candidates"]) == 1
    assert runner.calls[0][0] == str(local_bin / "yt-dlp")
    assert "--js-runtimes" in runner.calls[0]
    assert f"deno:{local_bin / 'deno'}" in runner.calls[0]

    runner.info.pop("entries")
    runner.calls.clear()
    fmts = acq.inspect_source_formats("https://example.org/audio")
    assert fmts["source"]["id"] == "fixture"
    assert runner.calls[0][0] == str(local_bin / "yt-dlp")
    assert f"deno:{local_bin / 'deno'}" in runner.calls[0]

    runner.calls.clear()
    res = execute(tmp_path, planned(tmp_path))
    assert res["status"] == "completed"
    dl_cmd = next(c for c in runner.calls if "--write-info-json" in c)
    assert dl_cmd[0] == str(local_bin / "yt-dlp")
    assert "--ffmpeg-location" in dl_cmd
    assert dl_cmd[dl_cmd.index("--ffmpeg-location") + 1] == str(local_bin / "ffmpeg")
    assert f"deno:{local_bin / 'deno'}" in dl_cmd
    probe_cmd = next(c for c in runner.calls if "-show_streams" in c)
    assert probe_cmd[0] == str(local_bin / "ffprobe")
    dec_cmd = next(c for c in runner.calls if "-c:a" in c)
    assert dec_cmd[0] == str(local_bin / "ffmpeg")


def test_tool_discovery_omits_deno_when_absent_and_preserves_explicit_path(tmp_path, monkeypatch):
    custom = tmp_path / "custom-yt-dlp"
    custom.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    custom.chmod(0o755)
    calls = []

    def _run(args, *, timeout=180):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, json.dumps({"entries": []}), "")

    monkeypatch.setattr(acq, "_run", _run)

    def _find_no_deno(name):
        if name == "deno":
            return None
        if "/" in name:
            p = Path(name)
            return str(p) if p.is_file() else None
        return None

    monkeypatch.setattr(acq, "_find_executable", _find_no_deno)
    acq.discover_sources("synth", limit=1, executable=str(custom))
    assert calls[0][0] == str(custom)
    assert "--js-runtimes" not in calls[0]


def test_bounded_section_plan_and_acquire_long_archival_source(tmp_path, monkeypatch):
    runner = FixtureRunner(tmp_path)
    runner.info["duration"] = 5220  # 87-minute archival recording
    monkeypatch.setattr(acq, "_run", runner)

    handle = planned(tmp_path, section_start_seconds=600.0, section_end_seconds=720.0)
    assert handle["acquisition_mode"] == "bounded_section"
    assert handle["section_start_seconds"] == 600.0
    assert handle["section_end_seconds"] == 720.0

    result = execute(tmp_path, handle)
    assert result["status"] == "completed"
    assert result["acquisition_mode"] == "bounded_section"
    assert result["section"] == {"start_seconds": 600.0, "end_seconds": 720.0}
    assert result["original"]["sha256"] == sha256_file(runner.source)

    dl_cmd = next(c for c in runner.calls if "--write-info-json" in c)
    assert "--download-sections" in dl_cmd
    assert dl_cmd[dl_cmd.index("--download-sections") + 1] == "*600-720"
    assert "--force-keyframes-at-cuts" not in dl_cmd


@pytest.mark.parametrize("kwargs", [
    {"section_start_seconds": 60.0},
    {"section_end_seconds": 120.0},
    {"section_start_seconds": -1.0, "section_end_seconds": 60.0},
    {"section_start_seconds": 100.0, "section_end_seconds": 100.0},
    {"section_start_seconds": 200.0, "section_end_seconds": 100.0},
    {"section_start_seconds": 100.0, "section_end_seconds": 1901.0},
    {"section_start_seconds": float("nan"), "section_end_seconds": 60.0},
    {"section_start_seconds": True, "section_end_seconds": 60.0},
    {"section_start_seconds": 60.0, "section_end_seconds": 120.0, "maximum_source_seconds": 100.0},
    {"maximum_source_seconds": 2400.0},
])
def test_bounded_section_plan_refusals(tmp_path, kwargs):
    out = tmp_path / "bad_plan"
    with pytest.raises(PocketError):
        planned(tmp_path, **kwargs)
    assert not out.exists()


@pytest.mark.parametrize("duration,s0,s1,reason_substr", [
    (50000, 60.0, 120.0, "maximum_source_seconds"),
    (100, 100.0, 150.0, "at or beyond"),
    (100, 60.0, 120.0, "exceeds source duration"),
])
def test_bounded_section_acquire_refusals(tmp_path, monkeypatch, duration, s0, s1, reason_substr):
    runner = FixtureRunner(tmp_path)
    runner.info["duration"] = duration
    monkeypatch.setattr(acq, "_run", runner)
    handle = planned(tmp_path, section_start_seconds=s0, section_end_seconds=s1)
    result = execute(tmp_path, handle)
    assert result["status"] == "failed"
    assert reason_substr in result["reason"]
    assert not any("--write-info-json" in c for c in runner.calls)


def test_bounded_section_formats_negative_zero_and_sub_ms_spans(tmp_path, monkeypatch):
    assert acq._format_section_seconds(-0.0) == "0"
    assert acq._format_section_seconds(10.0001) == "10.0001"
    assert acq._format_section_seconds(10.0002) == "10.0002"

    runner = FixtureRunner(tmp_path)
    runner.info["duration"] = 300
    monkeypatch.setattr(acq, "_run", runner)

    h_neg_zero = acq.plan_acquisition(
        "https://example.org/fixture.wav",
        str(tmp_path / "plan_neg_zero"),
        version_note="Generated fixture; no recording edition inferred",
        authorization_note="Generated test audio",
        expected_source_id="fixture",
        section_start_seconds=-0.0,
        section_end_seconds=10.0,
    )
    assert h_neg_zero["section_start_seconds"] == 0.0
    assert math.copysign(1.0, h_neg_zero["section_start_seconds"]) == 1.0
    plan_text = Path(h_neg_zero["path"]).read_text(encoding="utf-8")
    assert '"section_start_seconds": -0.0' not in plan_text
    plan_data = json.loads(plan_text)
    assert math.copysign(1.0, plan_data["section_start_seconds"]) == 1.0
    res_neg_zero = acq.acquire_source(
        h_neg_zero["plan_dir"],
        expected_plan_sha256=h_neg_zero["sha256"],
        output_dir=str(tmp_path / "out_neg_zero"),
    )
    assert res_neg_zero["status"] == "completed"
    assert math.copysign(1.0, res_neg_zero["section"]["start_seconds"]) == 1.0
    dl_neg_zero = next(c for c in runner.calls if "--write-info-json" in c)
    assert dl_neg_zero[dl_neg_zero.index("--download-sections") + 1] == "*0-10"

    runner.calls.clear()
    h_sub_ms = acq.plan_acquisition(
        "https://example.org/fixture.wav",
        str(tmp_path / "plan_sub_ms"),
        version_note="Generated fixture; no recording edition inferred",
        authorization_note="Generated test audio",
        expected_source_id="fixture",
        section_start_seconds=10.0001,
        section_end_seconds=10.0002,
    )
    res_sub_ms = acq.acquire_source(
        h_sub_ms["plan_dir"],
        expected_plan_sha256=h_sub_ms["sha256"],
        output_dir=str(tmp_path / "out_sub_ms"),
    )
    assert res_sub_ms["status"] == "completed"
    dl_sub_ms = next(c for c in runner.calls if "--write-info-json" in c)
    assert dl_sub_ms[dl_sub_ms.index("--download-sections") + 1] == "*10.0001-10.0002"


@pytest.mark.parametrize("s0,s1", [
    (0.0, 1e-7),
    (-0.0, 4e-7),
    (10.0, 10.0000004),
])
def test_bounded_section_rejects_collapsed_or_sub_microsecond_spans(tmp_path, monkeypatch, s0, s1):
    bad_plan_dir = tmp_path / "bad_plan"
    with pytest.raises(PocketError, match="distinct formatted endpoints"):
        acq.plan_acquisition(
            "https://example.org/fixture.wav",
            str(bad_plan_dir),
            version_note="Generated fixture; no recording edition inferred",
            authorization_note="Generated test audio",
            expected_source_id="fixture",
            section_start_seconds=s0,
            section_end_seconds=s1,
        )
    assert not bad_plan_dir.exists()

    # Forged sealed plan with valid SHA-256 must also be refused before creating output_dir or running subprocesses.
    base_handle = planned(tmp_path, section_start_seconds=0.0, section_end_seconds=10.0)
    plan_path = Path(base_handle["path"])
    forged = json.loads(plan_path.read_text(encoding="utf-8"))
    forged["section_start_seconds"] = s0
    forged["section_end_seconds"] = s1
    encoded = (json.dumps(forged, indent=2, sort_keys=True) + "\n").encode("utf-8")
    plan_path.write_bytes(encoded)
    forged_sha = hashlib.sha256(encoded).hexdigest()
    plan_path.with_suffix(".json.sha256").write_text(f"{forged_sha}\n", encoding="utf-8")

    monkeypatch.setattr(acq, "_run", lambda *a, **k: pytest.fail("Must not run subprocess for collapsed section"))
    forged_out = tmp_path / "forged_out"
    with pytest.raises(PocketError, match="distinct formatted endpoints"):
        acq.acquire_source(
            base_handle["plan_dir"],
            expected_plan_sha256=forged_sha,
            output_dir=str(forged_out),
        )
    assert not forged_out.exists()


def test_forged_plan_normalizes_negative_zero_in_acquire_source(tmp_path, monkeypatch):
    runner = FixtureRunner(tmp_path)
    runner.info["duration"] = 300
    monkeypatch.setattr(acq, "_run", runner)

    base_handle = planned(tmp_path, section_start_seconds=0.0, section_end_seconds=10.0)
    plan_path = Path(base_handle["path"])
    forged = json.loads(plan_path.read_text(encoding="utf-8"))
    forged["section_start_seconds"] = -0.0
    encoded = (json.dumps(forged, indent=2, sort_keys=True) + "\n").encode("utf-8")
    plan_path.write_bytes(encoded)
    forged_sha = hashlib.sha256(encoded).hexdigest()
    plan_path.with_suffix(".json.sha256").write_text(f"{forged_sha}\n", encoding="utf-8")

    result = acq.acquire_source(
        base_handle["plan_dir"],
        expected_plan_sha256=forged_sha,
        output_dir=str(tmp_path / "out_forged_neg_zero"),
    )
    assert result["status"] == "completed"
    assert math.copysign(1.0, result["section"]["start_seconds"]) == 1.0
    receipt_text = Path(result["path"]).read_text(encoding="utf-8")
    assert '"start_seconds": -0.0' not in receipt_text

