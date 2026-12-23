# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for single-pass pitch-locked warp fidelity, DSP options, and perceptual loudness."""

from __future__ import annotations

import http.client
import inspect
import json
import math
import sys
import threading
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pocket_music as pm
from pocket_music.clasp import ClaspConfig, ClaspWorkspace, make_clasp_server
from pocket_music.cli import main as cli_main
from pocket_music.dsp_adapters import discover_dsp_adapters, time_stretch_pcm_profile
from pocket_music.errors import PocketError
from pocket_music.mcp_server import build_server
from pocket_music.set_audition import (
    _decode_pitch_locked_slot_span,
    measure_perceptual_slot_loudness,
    render_aux_clip_span,
)


def test_time_stretch_pcm_profile_validates_window_detector_pitchq_and_preserves_formant_default() -> None:
    sig = inspect.signature(time_stretch_pcm_profile)
    assert sig.parameters["formant"].default == "preserved"
    assert sig.parameters["transients"].default == "crisp"
    assert sig.parameters["window"].default == "standard"
    assert sig.parameters["detector"].default == "compound"
    assert sig.parameters["pitchq"].default == "quality"

    sr = 22050
    t = np.arange(sr, dtype=np.float64) / float(sr)
    pcm = np.column_stack([0.3 * np.sin(2.0 * math.pi * 220.0 * t)] * 2)
    with pytest.raises(PocketError, match="window"):
        time_stretch_pcm_profile(pcm, sr, tempo_ratio=1.02, window="invalid")
    with pytest.raises(PocketError, match="detector"):
        time_stretch_pcm_profile(pcm, sr, tempo_ratio=1.02, detector="invalid")
    with pytest.raises(PocketError, match="pitchq"):
        time_stretch_pcm_profile(pcm, sr, tempo_ratio=1.02, pitchq="invalid")
    with pytest.raises(PocketError, match="formant"):
        time_stretch_pcm_profile(pcm, sr, tempo_ratio=1.02, formant="invalid")


def test_pitch_locked_tempo_glide_stretches_in_single_pass_without_comb_notch(tmp_path: Path) -> None:
    """A solo tempo glide (e.g. 133.5 -> 138.0 BPM) must stretch in 1 unbroken pass with zero boundary notch."""
    sr = 24000
    dur_s = 12.0
    t = np.arange(round(dur_s * sr), dtype=np.float64) / float(sr)
    # Rich harmonic signal sensitive to phase-cancellation comb notches (fundamental + upper harmonics)
    sig = (
        0.25 * np.sin(2.0 * math.pi * 220.0 * t)
        + 0.18 * np.sin(2.0 * math.pi * 1320.0 * t)
        + 0.14 * np.sin(2.0 * math.pi * 2640.0 * t)
    )
    wav = tmp_path / "glide_vocal.wav"
    sf.write(str(wav), np.column_stack([sig, sig]), sr)

    # Simulate an 8-second render window where beat velocity glides smoothly from 133.5 to 138.0 BPM
    n_out = round(8.0 * sr)
    bpm_t = np.linspace(133.5, 138.0, n_out)
    b_sub = np.cumsum(bpm_t / 60.0) / float(sr)
    clip_obj = {
        "collected_file": "glide_vocal.wav",
        "source_path": str(wav),
        "native_bpm": 130.0,
        "source_start_sec": 0.5,
        "arr_start_beat": 0.0,
        "arr_end_beat": float(b_sub[-1]),
        "loop_start_beat": 0.5 * (130.0 / 60.0),
        "warp_markers": [[0.0, 0.0], [dur_s, dur_s * (130.0 / 60.0)]],
    }
    pcm_out, used_rb, _, seg_count = _decode_pitch_locked_slot_span(
        tmp_path, clip_obj, b_sub, 130.0, sr
    )
    assert len(pcm_out) == n_out
    assert seg_count == 1
    assert used_rb is True
    # Verify envelope continuity across the entire glide (no >= 3 dB comb dropout anywhere)
    mono = 0.5 * (pcm_out[:, 0] + pcm_out[:, 1])
    win = round(0.025 * sr)
    rms_db = [
        20.0 * math.log10(math.sqrt(float(np.mean(mono[k : k + win] ** 2)) + 1e-12))
        for k in range(win, len(mono) - 2 * win, win // 2)
    ]
    med_db = float(np.median(rms_db))
    assert min(rms_db) >= med_db - 2.0


def test_render_aux_clip_span_respects_explicit_cubic_varispeed_profile(tmp_path: Path) -> None:
    """Explicit catmull_rom_cubic/v1 vinyl varispeed must shift pitch proportionally rather than pitch-locking."""
    sr = 24000
    dur_s = 4.0
    t = np.arange(round(dur_s * sr), dtype=np.float64) / float(sr)
    f0 = 440.0
    wav = tmp_path / "cello.wav"
    sf.write(str(wav), np.column_stack([0.4 * np.sin(2.0 * math.pi * f0 * t)] * 2), sr)

    # Play a 120 BPM clip at 132 BPM (+10% speed -> ~484 Hz under true turntable varispeed)
    n_sub = round(2.0 * sr)
    b_sub = np.linspace(0.0, 2.0 * (132.0 / 60.0), n_sub, dtype=np.float64)
    a_obj = {
        "collected_file": "cello.wav",
        "source_path": str(wav),
        "native_bpm": 120.0,
        "source_start_sec": 0.0,
        "arr_start_beat": 0.0,
        "arr_end_beat": float(b_sub[-1]),
        "duration_beats": float(b_sub[-1]),
        "unwarped": False,
        "gain_db": 0.0,
    }
    dry_pcm, _, _ = render_aux_clip_span(
        tmp_path, a_obj, b_sub, 132.0, [[0.0, 132.0], [10.0, 132.0]], sr, dsp_profile="catmull_rom_cubic/v1"
    )
    freqs = np.fft.rfftfreq(len(dry_pcm), d=1.0 / sr)
    mag = np.abs(np.fft.rfft(dry_pcm[:, 0]))
    peak_hz = float(freqs[int(np.argmax(mag))])
    assert peak_hz == pytest.approx(484.0, abs=4.0)


def test_measure_perceptual_slot_loudness_distinguishes_sub_vs_midrange_and_cli_mcp_parity(
    tmp_path: Path, capsys
) -> None:
    """Equal broadband RMS sub-sine vs 1 kHz midrange tone must rank midrange higher in K-weighted loudness."""
    sr = 24000
    t = np.arange(round(12.0 * sr), dtype=np.float64) / float(sr)
    sub_wav = tmp_path / "sub_heavy.wav"
    mid_wav = tmp_path / "mid_vocal.wav"
    # Identical broadband amplitude (0.35), one at 50 Hz sub, one at 1200 Hz midrange
    sf.write(str(sub_wav), np.column_stack([0.35 * np.sin(2.0 * math.pi * 50.0 * t)] * 2), sr)
    sf.write(str(mid_wav), np.column_stack([0.35 * np.sin(2.0 * math.pi * 1200.0 * t)] * 2), sr)

    slots = [
        {"label": "Sub Heavy", "source_path": str(sub_wav), "native_bpm": 128.0, "duration_beats": 24.0},
        {"label": "Mid Vocal", "source_path": str(mid_wav), "native_bpm": 128.0, "duration_beats": 24.0},
    ]
    res = measure_perceptual_slot_loudness(slots=slots, target_k_loudness_db=-23.5)
    assert res["schema"] == "pocket.perceptual-slot-loudness/v1"
    assert res["automatic_edit_authorized"] is False
    assert res["read_only"] is True
    s_sub, s_mid = res["slots"]
    # Equal broadband RMS within 0.05 dB, but K-perceptual loudness of 1200 Hz is >5 dB louder than 50 Hz!
    assert abs(s_sub["broadband_rms_dbfs"] - s_mid["broadband_rms_dbfs"]) < 0.05
    assert s_mid["k_perceptual_dbfs"] - s_sub["k_perceptual_dbfs"] > 5.0
    assert s_sub["excess_sub_flag"] is True
    assert s_sub["suggested_sub_shelf_db"] < 0.0
    assert s_mid["excess_sub_flag"] is False

    # CLI parity
    spec_p = tmp_path / "loud_spec.json"
    spec_p.write_text(json.dumps({"slots": slots, "target_k_loudness_db": -23.5}), encoding="utf-8")
    assert cli_main(["measure-perceptual-slot-loudness", "--spec", str(spec_p)]) == 0
    assert json.loads(capsys.readouterr().out) == res

    # MCP registration parity
    server = build_server()
    mcp_names = {tool.name for tool in server._tool_manager.list_tools()}
    assert "measure_perceptual_slot_loudness" in mcp_names
    assert hasattr(pm, "measure_perceptual_slot_loudness")


def test_pitch_locked_loop_wrap_preserves_exact_pitch_across_partial_loop_cycles(tmp_path: Path) -> None:
    """Loop-enabled pitch-locked decode wrapping 1.875 cycles must keep 440 Hz pitch (no wrap-skewed r_seg)."""
    if not discover_dsp_adapters()["profiles"]["librubberband_mixed_formant/v1"]["available"]:
        pytest.skip("Optional ffmpeg (librubberband) binary unavailable in this environment")

    sr = 24000
    # 4-beat loop at 120 BPM = 2.0s loop
    dur_s = 2.5
    t = np.arange(round(dur_s * sr), dtype=np.float64) / float(sr)
    wav = tmp_path / "loop_chord.wav"
    sf.write(str(wav), np.column_stack([0.35 * np.sin(2.0 * math.pi * 440.0 * t)] * 2), sr)

    # Play 7.5 beats (1.875 cycles of the 4-beat loop -> wraps backward mid-segment!) at 132 BPM (+10% tempo)
    play_dur_s = 7.5 * (60.0 / 132.0)
    n_out = round(play_dur_s * sr)
    b_sub = np.linspace(0.0, 7.5, n_out, dtype=np.float64)
    clip_obj = {
        "collected_file": "loop_chord.wav",
        "source_path": str(wav),
        "native_bpm": 120.0,
        "source_start_sec": 0.0,
        "arr_start_beat": 0.0,
        "arr_end_beat": 7.5,
        "loop_on": True,
        "loop_start_beat": 0.0,
        "loop_end_beat": 4.0,
        "warp_markers": [[0.0, 0.0], [dur_s, dur_s * (120.0 / 60.0)]],
    }
    pcm_out, used_rb, _, seg_count = _decode_pitch_locked_slot_span(
        tmp_path, clip_obj, b_sub, 120.0, sr
    )
    assert len(pcm_out) == n_out
    assert used_rb is True
    assert seg_count == 1
    # Check pitch in the first full cycle (avoiding the wrap transient itself): must stay 440 Hz, NOT ~830 Hz!
    first_cycle = pcm_out[round(0.1 * sr) : round(1.5 * sr), 0]
    freqs = np.fft.rfftfreq(len(first_cycle), d=1.0 / sr)
    peak_hz = float(freqs[int(np.argmax(np.abs(np.fft.rfft(first_cycle))))])
    assert peak_hz == pytest.approx(440.0, abs=5.0)


def test_measure_perceptual_slot_loudness_edge_case_contracts_and_short_files(tmp_path: Path) -> None:
    """Reject bools, non-positive BPM/beats, negative or out-of-bounds source_start_sec, and preserve short spans."""
    sr = 24000
    # Short 0.45s (< 1.0s) fixture to verify t0 never clamps backward before source_start_sec
    t_short = np.arange(round(0.45 * sr), dtype=np.float64) / float(sr)
    short_wav = tmp_path / "short_hit.wav"
    sf.write(str(short_wav), np.column_stack([0.3 * np.sin(2.0 * math.pi * 880.0 * t_short)] * 2), sr)

    res_short = measure_perceptual_slot_loudness(
        slots=[{"source_path": str(short_wav), "source_start_sec": 0.15, "native_bpm": 120.0}]
    )
    span = res_short["slots"][0]["measured_span_sec"]
    assert span[0] == pytest.approx(0.15, abs=1e-3)
    assert span[1] == pytest.approx(0.45, abs=1e-3)

    for bad_slot, err_pat in (
        ({"source_path": 123}, "source_path"),
        ({"source_path": str(short_wav), "native_bpm": True}, "native_bpm"),
        ({"source_path": str(short_wav), "native_bpm": 0}, "native_bpm"),
        ({"source_path": str(short_wav), "native_bpm": -120.0}, "native_bpm"),
        ({"source_path": str(short_wav), "source_start_sec": True}, "source_start_sec"),
        ({"source_path": str(short_wav), "source_start_sec": -0.5}, "source_start_sec"),
        ({"source_path": str(short_wav), "source_start_sec": 9999.0}, "out of range"),
        ({"source_path": str(short_wav), "source_start_sec": 0.45}, "out of range"),
        ({"source_path": str(short_wav), "duration_beats": True}, "duration_beats"),
        ({"source_path": str(short_wav), "duration_beats": 0.0}, "duration_beats"),
        ({"source_path": str(short_wav), "duration_beats": -8.0}, "duration_beats"),
    ):
        with pytest.raises(PocketError, match=err_pat):
            measure_perceptual_slot_loudness(slots=[bad_slot])

    bad_txt = tmp_path / "not_audio.txt"
    bad_txt.write_text("not a wav file\n", encoding="utf-8")
    with pytest.raises(PocketError, match="unreadable audio source"):
        measure_perceptual_slot_loudness(slots=[{"source_path": str(bad_txt)}])


def test_clasp_scopes_measure_perceptual_slot_loudness_nested_source_paths(tmp_path: Path) -> None:
    """Clasp must reject outside-workspace source_path inside slots: list[dict] with HTTP 403."""
    ws_main = tmp_path / "ws"
    ws_outside = tmp_path / "outside"
    ws_main.mkdir()
    ws_outside.mkdir()
    sr = 16000
    t = np.arange(sr * 2, dtype=np.float64) / float(sr)
    sf.write(str(ws_main / "inside.wav"), np.column_stack([0.25 * np.sin(2.0 * math.pi * 440.0 * t)] * 2), sr)
    sf.write(str(ws_outside / "file.wav"), np.column_stack([0.25 * np.sin(2.0 * math.pi * 880.0 * t)] * 2), sr)

    config = ClaspConfig(
        workspaces=(ClaspWorkspace("default", ws_main.resolve(), read_only=False),),
        include_builtin_apps=False,
    )
    server = make_clasp_server(config, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        def _post(slots_payload: list[dict]) -> tuple[int, dict]:
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=15)
            body = json.dumps({"arguments": {"slots": slots_payload}}).encode("utf-8")
            conn.request(
                "POST",
                "/clasp/v1/providers/measure_perceptual_slot_loudness",
                body=body,
                headers={
                    "Content-Type": "application/json",
                    "Origin": server.origin,
                    "X-Pocket-CSRF": server.gateway.config.csrf_token,
                },
            )
            resp = conn.getresponse()
            parsed = json.loads(resp.read())
            st = resp.status
            conn.close()
            return st, parsed

        # 1. Absolute outside path -> HTTP 403
        st_abs, body_abs = _post([{"source_path": str(ws_outside / "file.wav")}])
        assert st_abs == 403
        assert body_abs["schema"] == "pocket.error/v3"
        assert str(ws_outside) not in json.dumps(body_abs)

        # 2. Canonical "/outside/file.wav" & "../outside/file.wav" traversal -> HTTP 403
        st_lit, body_lit = _post([{"source_path": "/outside/file.wav"}])
        assert st_lit == 403
        assert body_lit["schema"] == "pocket.error/v3"

        st_rel, body_rel = _post([{"source_path": "../outside/file.wav"}])
        assert st_rel == 403
        assert body_rel["schema"] == "pocket.error/v3"

        # 3. Non-string source_path inside dict -> HTTP 400 PocketError (never resolved against CWD)
        st_num, body_num = _post([{"source_path": 123}])
        assert st_num == 400
        assert body_num["schema"] == "pocket.error/v3"

        # 4. Authorized relative path inside workspace -> HTTP 200
        st_ok, body_ok = _post([{"source_path": "inside.wav", "native_bpm": 120.0}])
        assert st_ok == 200
        assert body_ok["ok"] is True
        assert body_ok["result"]["schema"] == "pocket.perceptual-slot-loudness/v1"
        assert body_ok["result"]["slot_count"] == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
