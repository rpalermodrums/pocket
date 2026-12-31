# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic-fixture acceptance tests for Priority #5 (EQ/M-S stem carving, SAM Audio adapter, wav24 staging)."""

from __future__ import annotations

import gzip
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from scipy.signal import butter, sosfiltfilt

from pocket_music.aural_build import aural_build
from pocket_music.errors import PocketError
from pocket_music.set_build_als import set_build_als
from pocket_music.stem_isolation import (
    EXTRACT_SCHEMA,
    FISSION_SCHEMA,
    INSPECT_SCHEMA,
    SCULPT_SCHEMA,
    SEPARATION_SCHEMA,
    stem_extract_eq,
    stem_model_inspect,
    stem_sculpt_windows,
    stem_separate_fission,
    stem_separate_sam,
)


def _write_synthetic_mix(path: Path, sr: int = 48000, dur_sec: float = 3.0) -> None:
    n = int(sr * dur_sec)
    t = np.arange(n, dtype=np.float64) / sr
    # Centered 60 Hz sub-bass + centered 1600 Hz vocal tone + anti-phase (pure Side) 450 Hz pad.
    sub = 0.25 * np.sin(2.0 * np.pi * 60.0 * t)
    vocal = 0.20 * np.sin(2.0 * np.pi * 1600.0 * t)
    side_pad = 0.20 * np.sin(2.0 * np.pi * 450.0 * t)
    left = sub + vocal + side_pad
    right = sub + vocal - side_pad
    sf.write(str(path), np.column_stack([left, right]), sr, subtype="PCM_24")


def _write_template_als(path: Path) -> None:
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<Ableton MajorVersion="5" MinorVersion="12.0_12049" SchemaChangeCount="3" Creator="Ableton Live 12.0">
  <LiveSet>
    <Tracks>
      <AudioTrack Id="1">
        <Name><EffectiveName Value="Deck A" /></Name>
        <AutomationEnvelopes><Envelopes /></AutomationEnvelopes>
        <DeviceChain>
          <MainSequencer>
            <Sample>
              <ArrangerAutomation>
                <Events>
                  <AudioClip Id="10" Time="0">
                    <CurrentStart Value="0" /><CurrentEnd Value="16" />
                    <Loop><LoopStart Value="0" /><LoopEnd Value="16" /><StartRelative Value="0" /><LoopOn Value="false" /><OutMarker Value="16" /><HiddenLoopStart Value="0" /><HiddenLoopEnd Value="16" /></Loop>
                    <Name Value="TemplateClip" /><IsWarped Value="true" /><SampleVolume Value="0.85" />
                    <SampleRef><FileRef><RelativePathType Value="1" /><RelativePath Value="Samples/Old.wav" /><Path Value="/tmp/old.wav" /><OriginalFileSize Value="100" /></FileRef><DefaultDuration Value="48000" /><DefaultSampleRate Value="48000" /></SampleRef>
                    <WarpMarkers><WarpMarker Id="0" SecTime="0" BeatTime="0" /></WarpMarkers>
                  </AudioClip>
                </Events>
              </ArrangerAutomation>
            </Sample>
          </MainSequencer>
          <Mixer><Volume><AutomationTarget Id="101" /></Volume></Mixer>
          <DeviceChain><Devices><Eq8><Bands.0><ParameterA><Freq><AutomationTarget Id="102" /></Freq></ParameterA></Bands.0><Bands.3><ParameterA><Gain><AutomationTarget Id="103" /></Gain></ParameterA></Bands.3></Eq8></Devices></DeviceChain>
        </DeviceChain>
      </AudioTrack>
      <AudioTrack Id="2">
        <Name><EffectiveName Value="Deck B" /></Name>
        <AutomationEnvelopes><Envelopes /></AutomationEnvelopes>
        <DeviceChain>
          <MainSequencer><Sample><ArrangerAutomation><Events /></ArrangerAutomation></Sample></MainSequencer>
          <Mixer><Volume><AutomationTarget Id="201" /></Volume></Mixer>
          <DeviceChain><Devices><Eq8><Bands.0><ParameterA><Freq><AutomationTarget Id="202" /></Freq></ParameterA></Bands.0><Bands.3><ParameterA><Gain><AutomationTarget Id="203" /></Gain></ParameterA></Bands.3></Eq8></Devices></DeviceChain>
        </DeviceChain>
      </AudioTrack>
    </Tracks>
    <MainTrack><DeviceChain><Mixer><Tempo><Manual Value="124" /></Tempo></Mixer></DeviceChain></MainTrack>
  </LiveSet>
</Ableton>
"""
    with gzip.open(path, "wb") as gz:
        gz.write(xml.encode("utf-8"))


def test_stem_extract_eq_carves_mid_vocal_and_attenuates_side_and_bass(tmp_path: Path):
    src = tmp_path / "mix.wav"
    dst = tmp_path / "vocal_eq.wav"
    _write_synthetic_mix(src)

    rec = stem_extract_eq(
        source_path=str(src),
        output_path=str(dst),
        hpf_hz=300.0,
        hpf_order=4,
        lpf_hz=6000.0,
        lpf_order=4,
        side_attenuation_db=-24.0,
        presence_hz=1600.0,
        presence_gain_db=3.0,
        target_rms_dbfs=-14.0,
        peak_ceiling_dbfs=-1.0,
    )
    assert rec["schema"] == EXTRACT_SCHEMA
    assert dst.is_file()
    # Mid focus should push stereo correlation close to +1.0
    assert rec["measurements"]["stereo_correlation"] > 0.98
    assert rec["measurements"]["peak_dbfs"] <= -0.99

    # Verify 60 Hz sub-bass was strongly rejected relative to 1600 Hz vocal
    pcm, sr = sf.read(str(dst), dtype="float64", always_2d=True)
    mono = np.mean(pcm, axis=1)
    freqs = np.fft.rfftfreq(len(mono), 1.0 / sr)
    mag = np.abs(np.fft.rfft(mono))
    sub_bin = mag[np.argmin(np.abs(freqs - 60.0))]
    voc_bin = mag[np.argmin(np.abs(freqs - 1600.0))]
    assert voc_bin > sub_bin * 30.0


def test_stem_model_inspect_and_separate_via_custom_adapter_hook(tmp_path: Path):
    src = tmp_path / "mix.wav"
    _write_synthetic_mix(src, dur_sec=2.0)

    ckpt_dir = tmp_path / "fake_ckpt"
    ckpt_dir.mkdir()
    (ckpt_dir / "config.json").write_text(json.dumps({"model": "synthetic_custom"}), encoding="utf-8")

    # Minimal custom-adapter runner using stdlib wave only (works with isolated PYTHONPATH).
    runner = tmp_path / "custom_runner.py"
    runner.write_text(
        "import json, sys, wave\n"
        "from pathlib import Path\n"
        "req = json.loads(Path(sys.argv[1]).read_text())\n"
        "if req['mode'] == 'inspect':\n"
        "    out = {'status': 'ok', 'profile': {'backend': 'custom_mid_side_test'}}\n"
        "else:\n"
        "    with wave.open(req['input_wav_path'], 'rb') as wf:\n"
        "        nch, sw, sr, nf = wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getnframes()\n"
        "        raw = wf.readframes(nf)\n"
        "    t_bytes, r_bytes = bytearray(), bytearray()\n"
        "    step = nch * sw\n"
        "    for i in range(0, len(raw), step):\n"
        "        l = int.from_bytes(raw[i:i+sw], 'little', signed=True)\n"
        "        r = int.from_bytes(raw[i+sw:i+2*sw], 'little', signed=True)\n"
        "        m = (l + r) // 2\n"
        "        s = (l - r) // 2\n"
        "        t_bytes += m.to_bytes(sw, 'little', signed=True) * 2\n"
        "        r_bytes += s.to_bytes(sw, 'little', signed=True) + (-s).to_bytes(sw, 'little', signed=True)\n"
        "    for p, data in ((req['target_wav_path'], t_bytes), (req['residual_wav_path'], r_bytes)):\n"
        "        with wave.open(p, 'wb') as wf:\n"
        "            wf.setnchannels(2); wf.setsampwidth(sw); wf.setframerate(sr); wf.writeframes(data)\n"
        "    out = {'status': 'ok', 'backend': 'custom_mid_side_test', 'output_sample_rate': sr}\n"
        "Path(sys.argv[2]).write_text(json.dumps(out))\n",
        encoding="utf-8",
    )

    insp = stem_model_inspect(
        executable_path=sys.executable,
        checkpoint_path=str(ckpt_dir),
        adapter="custom_subprocess_v1",
        custom_runner_path=str(runner),
    )
    assert insp["schema"] == INSPECT_SCHEMA
    assert insp["available"] is True
    assert insp["recommended_adapter"] == "sam_audio_v1"
    assert "demucs" in insp["deprecated_backends"]

    out_dir = tmp_path / "sep_out"
    sep = stem_separate_sam(
        source_path=str(src),
        output_dir=str(out_dir),
        prompt="lead vocal",
        anchors=[{"polarity": "+", "start_sec": 0.2, "end_sec": 1.5}],
        executable_path=sys.executable,
        checkpoint_path=str(ckpt_dir),
        adapter="custom_subprocess_v1",
        custom_runner_path=str(runner),
        expected_checkpoint_sha256=insp["checkpoint_manifest_sha256"],
    )
    assert sep["schema"] == SEPARATION_SCHEMA
    assert sep["kind"] == "separation_estimate"
    assert Path(sep["outputs"]["target"]["path"]).is_file()
    assert Path(sep["outputs"]["residual"]["path"]).is_file()
    assert sep["leakage_audit"]["zero_lag_correlation"] > 0.999


def test_stem_model_inspect_reports_missing_sam_runtime_cleanly(tmp_path: Path):
    ckpt = tmp_path / "sam_ckpt"
    ckpt.mkdir()
    (ckpt / "config.json").write_text("{}", encoding="utf-8")

    insp = stem_model_inspect(
        executable_path=sys.executable,
        checkpoint_path=str(ckpt),
        adapter="sam_audio_v1",
    )
    assert insp["schema"] == INSPECT_SCHEMA
    assert insp["adapter"] == "sam_audio_v1"
    assert insp["recommended_adapter"] == "sam_audio_v1"
    assert insp["available"] is False
    assert insp["status"] == "requires_optional_setup"
    assert insp["preflight"]["ok"] is False
    assert "mlx_audio" in insp["error"]


def _write_mid_side_runner(path: Path) -> Path:
    path.write_text(
        "import json, sys, wave\n"
        "from pathlib import Path\n"
        "req = json.loads(Path(sys.argv[1]).read_text())\n"
        "if req['mode'] == 'inspect':\n"
        "    out = {'status': 'ok', 'profile': {'backend': 'custom_mid_side_test'}}\n"
        "else:\n"
        "    with wave.open(req['input_wav_path'], 'rb') as wf:\n"
        "        nch, sw, sr, nf = wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getnframes()\n"
        "        raw = wf.readframes(nf)\n"
        "    t_bytes, r_bytes = bytearray(), bytearray()\n"
        "    step = nch * sw\n"
        "    for i in range(0, len(raw), step):\n"
        "        l = int.from_bytes(raw[i:i+sw], 'little', signed=True)\n"
        "        r = int.from_bytes(raw[i+sw:i+2*sw], 'little', signed=True)\n"
        "        m = (l + r) // 2\n"
        "        s = (l - r) // 2\n"
        "        t_bytes += m.to_bytes(sw, 'little', signed=True) * 2\n"
        "        r_bytes += s.to_bytes(sw, 'little', signed=True) + (-s).to_bytes(sw, 'little', signed=True)\n"
        "    for p, data in ((req['target_wav_path'], t_bytes), (req['residual_wav_path'], r_bytes)):\n"
        "        with wave.open(p, 'wb') as wf:\n"
        "            wf.setnchannels(2); wf.setsampwidth(sw); wf.setframerate(sr); wf.writeframes(data)\n"
        "    out = {'status': 'ok', 'backend': 'custom_mid_side_test', 'output_sample_rate': sr}\n"
        "Path(sys.argv[2]).write_text(json.dumps(out))\n",
        encoding="utf-8",
    )
    return path


def _write_kick_and_vocal_audio(
    path: Path,
    *,
    sr: int = 24000,
    bpm: float = 120.0,
    duration_sec: float = 6.0,
    leading_silence_sec: float = 0.0,
    trailing_silence_sec: float = 0.0,
    sub_bleed_amp: float = 0.18,
) -> tuple[Path, list[float]]:
    n = round(sr * duration_sec)
    t = np.arange(n, dtype=np.float64) / sr
    sig = np.zeros(n, dtype=np.float64)
    beat_sec = 60.0 / bpm
    beat_times: list[float] = []
    cur = leading_silence_sec
    active_end = duration_sec - trailing_silence_sec
    k_len = round(0.08 * sr)
    kt = np.arange(k_len, dtype=np.float64) / sr
    kick = 0.85 * np.sin(2.0 * np.pi * 70.0 * kt) * np.exp(-kt / 0.025)
    while cur < active_end - 0.15:
        beat_times.append(cur)
        idx = round(cur * sr)
        n_copy = min(k_len, n - idx)
        if n_copy > 0:
            sig[idx : idx + n_copy] += kick[:n_copy]
        cur += beat_sec
    active_mask = (t >= leading_silence_sec) & (t <= active_end)
    sig += active_mask * (
        sub_bleed_amp * np.sin(2.0 * np.pi * 60.0 * t) + 0.22 * np.sin(2.0 * np.pi * 1600.0 * t)
    )
    sf.write(str(path), np.column_stack([sig, sig]), sr, subtype="PCM_24")
    return path, beat_times


def test_stem_sam_runner_preflight_and_inspect_survive_sigtrap_crash(tmp_path: Path):
    fake_site = tmp_path / "fake_site"
    (fake_site / "mlx").mkdir(parents=True)
    (fake_site / "mlx" / "__init__.py").write_text(
        "import os, signal\nos.kill(os.getpid(), signal.SIGTRAP)\n",
        encoding="utf-8",
    )
    (fake_site / "mlx_audio").mkdir()
    (fake_site / "mlx_audio" / "__init__.py").write_text("", encoding="utf-8")
    (fake_site / "mlx_audio" / "sts.py").write_text(
        "class SAMAudio: pass\nclass SAMAudioProcessor: pass\n",
        encoding="utf-8",
    )

    src_dir = Path(__file__).resolve().parents[1] / "src"
    env = {
        **os.environ,
        "PYTHONPATH": f"{fake_site}{os.pathsep}{src_dir}",
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
    }
    ckpt = tmp_path / "ckpt"
    ckpt.mkdir()
    (ckpt / "config.json").write_text("{}", encoding="utf-8")

    for mode in ("preflight", "inspect"):
        req = tmp_path / f"{mode}_req.json"
        resp = tmp_path / f"{mode}_resp.json"
        req.write_text(
            json.dumps({"mode": mode, "device": "auto", "checkpoint_path": str(ckpt)}),
            encoding="utf-8",
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "pocket_music.stem_sam_runner", str(req), str(resp)],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert proc.returncode == 1
        assert resp.is_file()
        payload = json.loads(resp.read_text(encoding="utf-8"))
        assert payload["status"] == "error"
        assert payload["failure_kind"] == "metal_mlx_preflight_crash"
        assert payload["returncode"] == -signal.SIGTRAP
        assert payload["signal"]["name"] == "SIGTRAP"
        assert payload["cpu_fallback_attempted"] is True


def test_stem_isolation_sigtrap_returns_structured_refusals_and_keeps_input_errors(tmp_path: Path):
    src = tmp_path / "mix.wav"
    _write_synthetic_mix(src, dur_sec=2.0)
    ckpt = tmp_path / "ckpt"
    ckpt.mkdir()
    (ckpt / "config.json").write_text("{}", encoding="utf-8")

    sigtrap_runner = tmp_path / "sigtrap_runner.py"
    sigtrap_runner.write_text("import os, signal\nos.kill(os.getpid(), signal.SIGTRAP)\n", encoding="utf-8")

    insp = stem_model_inspect(
        executable_path=sys.executable,
        checkpoint_path=str(ckpt),
        adapter="custom_subprocess_v1",
        custom_runner_path=str(sigtrap_runner),
    )
    assert insp["available"] is False
    assert insp["status"] == "unavailable"
    assert insp["returncode"] == -signal.SIGTRAP
    assert insp["signal"]["name"] == "SIGTRAP"
    assert "sigtrap" in json.dumps(insp).lower()

    out_dir = tmp_path / "sep_sigtrap"
    refusal = stem_separate_sam(
        source_path=str(src),
        output_dir=str(out_dir),
        prompt="vocals",
        executable_path=sys.executable,
        checkpoint_path=str(ckpt),
        adapter="custom_subprocess_v1",
        custom_runner_path=str(sigtrap_runner),
        trim_and_polish=True,
    )
    assert refusal["schema"] == SEPARATION_SCHEMA
    assert refusal["kind"] == "capability_refusal"
    assert refusal["available"] is False
    assert refusal["status"] == "unavailable"
    assert refusal["outputs"] is None
    assert refusal["fallback_applied"] is False
    assert refusal["returncode"] == -signal.SIGTRAP
    assert refusal.get("polished_path") is None
    assert not out_dir.exists()

    # Missing sam_audio_v1 runtime refuses via preflight before creating output_dir.
    sam_out = tmp_path / "sep_missing_sam"
    sam_refusal = stem_separate_sam(
        source_path=str(src),
        output_dir=str(sam_out),
        prompt="vocals",
        executable_path=sys.executable,
        checkpoint_path=str(ckpt),
        adapter="sam_audio_v1",
        trim_and_polish=True,
    )
    assert sam_refusal["available"] is False
    assert sam_refusal["status"] == "requires_optional_setup"
    assert sam_refusal["outputs"] is None
    assert sam_refusal.get("polished_path") is None
    assert "mlx_audio" in sam_refusal["error"]
    assert not sam_out.exists()

    # Invalid caller inputs still raise PocketError.
    with pytest.raises(PocketError, match="Unsupported device"):
        stem_model_inspect(
            executable_path=sys.executable,
            checkpoint_path=str(ckpt),
            device="tpu",
        )


def test_stem_separate_sam_trim_and_polish_preserves_raw_stems_and_computes_warps(tmp_path: Path):
    sr = 24000
    src, _ = _write_kick_and_vocal_audio(
        tmp_path / "vocal_with_silence.wav",
        sr=sr,
        bpm=120.0,
        duration_sec=8.0,
        leading_silence_sec=1.0,
        trailing_silence_sec=0.8,
    )
    aural_p = tmp_path / "vocal_with_silence.aural"
    aural_build(path=str(src), output_path=str(aural_p), profile="signal", include_drum_bands=True, bpm_hint=120.0)

    ckpt = tmp_path / "ckpt"
    ckpt.mkdir()
    (ckpt / "config.json").write_text("{}", encoding="utf-8")
    runner = _write_mid_side_runner(tmp_path / "mid_side_runner.py")

    raw_dir = tmp_path / "sep_raw"
    raw_res = stem_separate_sam(
        source_path=str(src),
        output_dir=str(raw_dir),
        prompt="lead vocal",
        executable_path=sys.executable,
        checkpoint_path=str(ckpt),
        adapter="custom_subprocess_v1",
        custom_runner_path=str(runner),
    )
    assert raw_res["available"] is True
    assert raw_res["status"] == "ok"
    assert raw_res.get("polished_path") is None
    assert raw_res.get("polished") is None
    assert not (raw_dir / "target_polished.wav").exists()

    pol_dir = tmp_path / "sep_polished"
    pol_res = stem_separate_sam(
        source_path=str(src),
        output_dir=str(pol_dir),
        prompt="lead vocal",
        executable_path=sys.executable,
        checkpoint_path=str(ckpt),
        adapter="custom_subprocess_v1",
        custom_runner_path=str(runner),
        trim_and_polish=True,
        polish_target_rms_dbfs=-16.0,
        aural_path=str(aural_p),
        nominal_bpm=120.0,
    )
    # Raw target.wav and residual.wav remain byte-for-byte identical to trim_and_polish=False.
    assert pol_res["outputs"]["target"]["sha256"] == raw_res["outputs"]["target"]["sha256"]
    assert pol_res["outputs"]["residual"]["sha256"] == raw_res["outputs"]["residual"]["sha256"]

    raw_pcm, _ = sf.read(pol_res["outputs"]["target"]["path"], dtype="float64", always_2d=True)
    pol_path = Path(pol_res["polished_path"])
    assert pol_path.is_file()
    assert pol_path.name == "target_polished.wav"
    assert pol_res["polished"]["raw_target_preserved"] is True
    assert pol_res["polished"]["raw_target_sha256"] == pol_res["outputs"]["target"]["sha256"]
    assert pol_res["polished"]["active_signal_detected"] is True

    pol_pcm, pol_sr = sf.read(str(pol_path), dtype="float64", always_2d=True)
    assert len(pol_pcm) < len(raw_pcm)
    lead_rms_db = 20.0 * np.log10(max(float(np.sqrt(np.mean(pol_pcm[: int(0.25 * pol_sr)] ** 2))), 1e-12))
    assert lead_rms_db >= -42.0
    assert pol_res["polished"]["peak_dbfs"] <= -0.99

    mono = np.mean(pol_pcm, axis=1)
    freqs = np.fft.rfftfreq(len(mono), 1.0 / pol_sr)
    mag = np.abs(np.fft.rfft(mono))
    sub_bin = mag[np.argmin(np.abs(freqs - 60.0))]
    voc_bin = mag[np.argmin(np.abs(freqs - 1600.0))]
    assert voc_bin > sub_bin * 30.0

    assert pol_res["relative_warp_markers"][0] == [0.0, 0.0]
    manifest = json.loads((pol_dir / "separation_manifest.json").read_text(encoding="utf-8"))
    assert manifest["polished_path"] == str(pol_path)
    assert manifest["polished"]["sha256"] == pol_res["polished"]["sha256"]


def test_stem_separate_sam_trim_and_polish_handles_silent_target_gracefully(tmp_path: Path):
    src = tmp_path / "mix.wav"
    _write_synthetic_mix(src, dur_sec=2.0)
    ckpt = tmp_path / "ckpt"
    ckpt.mkdir()
    (ckpt / "config.json").write_text("{}", encoding="utf-8")

    silent_runner = tmp_path / "silent_runner.py"
    silent_runner.write_text(
        "import json, sys, wave\n"
        "from pathlib import Path\n"
        "req = json.loads(Path(sys.argv[1]).read_text())\n"
        "if req['mode'] == 'inspect':\n"
        "    out = {'status': 'ok', 'profile': {'backend': 'silent_test'}}\n"
        "else:\n"
        "    with wave.open(req['input_wav_path'], 'rb') as wf:\n"
        "        nch, sw, sr, nf = wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getnframes()\n"
        "        raw = wf.readframes(nf)\n"
        "    zeros = bytes(len(raw))\n"
        "    for p, data in ((req['target_wav_path'], zeros), (req['residual_wav_path'], raw)):\n"
        "        with wave.open(p, 'wb') as wf:\n"
        "            wf.setnchannels(nch); wf.setsampwidth(sw); wf.setframerate(sr); wf.writeframes(data)\n"
        "    out = {'status': 'ok', 'backend': 'silent_test', 'output_sample_rate': sr}\n"
        "Path(sys.argv[2]).write_text(json.dumps(out))\n",
        encoding="utf-8",
    )
    res = stem_separate_sam(
        source_path=str(src),
        output_dir=str(tmp_path / "sep_silent"),
        prompt="vocals",
        executable_path=sys.executable,
        checkpoint_path=str(ckpt),
        adapter="custom_subprocess_v1",
        custom_runner_path=str(silent_runner),
        trim_and_polish=True,
    )
    assert res["polished"]["active_signal_detected"] is False
    assert Path(res["polished_path"]).is_file()
    assert res["polished"]["frames"] == res["outputs"]["target"]["frames"]


def test_stem_extract_eq_snap_to_attack_without_aural_path(tmp_path: Path):
    sr = 24000
    src, beat_times = _write_kick_and_vocal_audio(
        tmp_path / "direct_snap.wav",
        sr=sr,
        bpm=120.0,
        duration_sec=8.0,
        leading_silence_sec=0.25,
        sub_bleed_amp=0.0,
    )
    target_kick_frame = round(beat_times[4] * sr)
    offset_frame = target_kick_frame + round(0.025 * sr)
    end_frame = round(beat_times[10] * sr)
    dst = tmp_path / "snapped_direct.wav"

    rec = stem_extract_eq(
        source_path=str(src),
        output_path=str(dst),
        start_frame=offset_frame,
        end_frame=end_frame,
        snap_to_attack=True,
    )
    assert rec["output_path"] == rec["output"]["path"]
    assert Path(rec["output_path"]).is_file()
    assert "transient_snap" in rec
    assert rec["transient_snap"]["source"] == "direct_pcm_band_attacks"
    assert rec["transient_snap"]["band"] == "kick_attack"
    err_ms = abs(rec["transient_snap"]["snapped_start_frame"] - target_kick_frame) * 1000.0 / sr
    assert err_ms <= 5.0
    assert "relative_warp_markers" not in rec


def test_set_build_als_opt_in_wav24_staging_preserves_default_and_converts_flac(tmp_path: Path):
    sr = 48000
    t = np.arange(sr * 12, dtype=np.float64) / sr
    sig = 0.2 * np.sin(2.0 * np.pi * 220.0 * t)
    flac_src = tmp_path / "track_a.flac"
    sf.write(str(flac_src), np.column_stack([sig, sig]), sr, format="FLAC", subtype="PCM_24")

    tpl = tmp_path / "template.als"
    _write_template_als(tpl)

    # Default staging_audio_format="preserve" keeps .flac byte-for-byte.
    out_preserve = tmp_path / "proj_preserve"
    m_preserve = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(out_preserve),
        project_name="PreserveSet",
        slots=[{"source_path": str(flac_src), "duration_beats": 16.0}],
    )
    assert m_preserve["staging_audio_format"] == "preserve"
    pres_entry = next(iter(m_preserve["collected_media"].values()))
    assert pres_entry["relative_path"].endswith(".flac")
    assert pres_entry["source_sha256"] == pres_entry["staged_sha256"]

    # Explicit opt-in staging_audio_format="wav24" stages uncompressed PCM_24 WAV.
    out_wav = tmp_path / "proj_wav24"
    m_wav = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(out_wav),
        project_name="Wav24Set",
        slots=[{"source_path": str(flac_src), "duration_beats": 16.0}],
        staging_audio_format="wav24",
    )
    assert m_wav["staging_audio_format"] == "wav24"
    wav_entry = next(iter(m_wav["collected_media"].values()))
    assert wav_entry["relative_path"].endswith(".wav")
    assert wav_entry["staged_subtype"] == "PCM_24"
    assert wav_entry["source_sha256"] != wav_entry["staged_sha256"]
    staged_file = out_wav / wav_entry["relative_path"]
    assert sf.info(str(staged_file)).subtype == "PCM_24"
    assert m_wav["thread_validation"]["verified"] is True


def test_stem_separate_sam_upfront_validation_and_zero_leftover_files(tmp_path: Path):
    sr = 24000
    src, _ = _write_kick_and_vocal_audio(tmp_path / "mix24k.wav", sr=sr, duration_sec=2.0)
    ckpt = tmp_path / "ckpt"
    ckpt.mkdir()
    (ckpt / "config.json").write_text("{}", encoding="utf-8")
    runner = _write_mid_side_runner(tmp_path / "mid_side_runner.py")

    bad_aural = tmp_path / "corrupt.aural"
    bad_aural.write_text("not a sqlite database", encoding="utf-8")

    no_grid_aural = tmp_path / "no_grid.aural"
    aural_build(path=str(src), output_path=str(no_grid_aural), profile="signal", include_drum_bands=False)

    base_kwargs = {
        "source_path": str(src),
        "prompt": "lead vocal",
        "executable_path": sys.executable,
        "checkpoint_path": str(ckpt),
        "adapter": "custom_subprocess_v1",
        "custom_runner_path": str(runner),
    }

    invalid_cases = [
        ("hpf_gt_nyquist", {"trim_and_polish": True, "polish_hpf_hz": 12000.0}, "polish_hpf_hz"),
        ("bad_subtype", {"trim_and_polish": True, "polish_subtype": "BOGUS_SUBTYPE"}, "polish_subtype"),
        ("corrupt_aural", {"trim_and_polish": True, "aural_path": str(bad_aural)}, "Cannot read AURAL file"),
        ("no_grid_no_bpm", {"trim_and_polish": True, "aural_path": str(no_grid_aural)}, "nominal_bpm"),
        ("timeout_zero", {"timeout_sec": 0}, "timeout_sec"),
        ("timeout_bool", {"timeout_sec": True}, "timeout_sec"),
        ("bad_sha_short", {"expected_checkpoint_sha256": "abc123"}, "64-char lowercase hex"),
        ("bad_sha_upper", {"expected_checkpoint_sha256": "A" * 64}, "64-char lowercase hex"),
    ]
    for idx, (label, extra, msg) in enumerate(invalid_cases):
        out_dir = tmp_path / f"bad_{idx}_{label}"
        with pytest.raises(PocketError, match=msg):
            stem_separate_sam(output_dir=str(out_dir), **base_kwargs, **extra)
        assert not out_dir.exists()

    # Valid .aural without rhythm.grid succeeds when nominal_bpm is supplied.
    ok_dir = tmp_path / "ok_with_nominal_bpm"
    ok_res = stem_separate_sam(
        output_dir=str(ok_dir),
        trim_and_polish=True,
        aural_path=str(no_grid_aural),
        nominal_bpm=120.0,
        **base_kwargs,
    )
    assert ok_res["status"] == "ok"
    assert ok_res["relative_warp_markers"][0] == [0.0, 0.0]


def test_stem_separate_sam_post_separation_failure_cleans_output_dir(tmp_path: Path, monkeypatch):
    sr = 24000
    src, _ = _write_kick_and_vocal_audio(tmp_path / "mix24k.wav", sr=sr, duration_sec=2.0)
    ckpt = tmp_path / "ckpt"
    ckpt.mkdir()
    (ckpt / "config.json").write_text("{}", encoding="utf-8")

    # 1. Runner emits target.wav and residual.wav at 8000 Hz so polish_hpf_hz=5000 passes upfront
    #    (<= 24000*0.45) but fails inside _polish_stem_pcm (> 8000*0.45).
    low_sr_runner = tmp_path / "low_sr_runner.py"
    low_sr_runner.write_text(
        "import json, sys, wave\n"
        "from pathlib import Path\n"
        "req = json.loads(Path(sys.argv[1]).read_text())\n"
        "if req['mode'] == 'inspect':\n"
        "    out = {'status': 'ok', 'profile': {'backend': 'low_sr_test'}}\n"
        "else:\n"
        "    data = (1000).to_bytes(2, 'little', signed=True) * 1600\n"
        "    for p in (req['target_wav_path'], req['residual_wav_path']):\n"
        "        with wave.open(p, 'wb') as wf:\n"
        "            wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(8000); wf.writeframes(data)\n"
        "    out = {'status': 'ok', 'backend': 'low_sr_test', 'output_sample_rate': 8000}\n"
        "Path(sys.argv[2]).write_text(json.dumps(out))\n",
        encoding="utf-8",
    )
    out_low_sr = tmp_path / "fail_low_sr"
    with pytest.raises(PocketError, match="polish_hpf_hz must be <="):
        stem_separate_sam(
            source_path=str(src),
            output_dir=str(out_low_sr),
            prompt="vocals",
            executable_path=sys.executable,
            checkpoint_path=str(ckpt),
            adapter="custom_subprocess_v1",
            custom_runner_path=str(low_sr_runner),
            trim_and_polish=True,
            polish_hpf_hz=5000.0,
        )
    assert not out_low_sr.exists()

    # 2. Runner omits residual.wav while reporting status="ok".
    missing_res_runner = tmp_path / "missing_res_runner.py"
    missing_res_runner.write_text(
        "import json, sys, wave\n"
        "from pathlib import Path\n"
        "req = json.loads(Path(sys.argv[1]).read_text())\n"
        "if req['mode'] == 'inspect':\n"
        "    out = {'status': 'ok', 'profile': {'backend': 'missing_res_test'}}\n"
        "else:\n"
        "    data = (1000).to_bytes(2, 'little', signed=True) * 1600\n"
        "    with wave.open(req['target_wav_path'], 'wb') as wf:\n"
        "        wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(24000); wf.writeframes(data)\n"
        "    out = {'status': 'ok', 'backend': 'missing_res_test', 'output_sample_rate': 24000}\n"
        "Path(sys.argv[2]).write_text(json.dumps(out))\n",
        encoding="utf-8",
    )
    out_missing_res = tmp_path / "fail_missing_res"
    with pytest.raises(PocketError, match="emit both target.wav and residual.wav"):
        stem_separate_sam(
            source_path=str(src),
            output_dir=str(out_missing_res),
            prompt="vocals",
            executable_path=sys.executable,
            checkpoint_path=str(ckpt),
            adapter="custom_subprocess_v1",
            custom_runner_path=str(missing_res_runner),
        )
    assert not out_missing_res.exists()

    # 3. Manifest write failure after target.wav, residual.wav, and target_polished.wav are written.
    good_runner = _write_mid_side_runner(tmp_path / "good_runner.py")
    out_write_fail = tmp_path / "fail_manifest_write"
    orig_write_text = Path.write_text

    def _boom_on_manifest(self: Path, data: str, *args, **kwargs):
        if self.name == "separation_manifest.json":
            raise OSError("simulated disk full")
        return orig_write_text(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", _boom_on_manifest)
    with pytest.raises(OSError, match="simulated disk full"):
        stem_separate_sam(
            source_path=str(src),
            output_dir=str(out_write_fail),
            prompt="vocals",
            executable_path=sys.executable,
            checkpoint_path=str(ckpt),
            adapter="custom_subprocess_v1",
            custom_runner_path=str(good_runner),
            trim_and_polish=True,
        )
    assert not out_write_fail.exists()


def test_stem_separate_sam_trim_and_polish_short_frame_zero_phase_metadata(tmp_path: Path):
    sr = 24000
    ckpt = tmp_path / "ckpt"
    ckpt.mkdir()
    (ckpt / "config.json").write_text("{}", encoding="utf-8")
    runner = _write_mid_side_runner(tmp_path / "mid_side_runner.py")

    for n_frames, hpf_hz, expected_zp in (
        (20, 280.0, False),
        (32, 280.0, True),
        (20, None, None),
    ):
        src = tmp_path / f"short_{n_frames}_{hpf_hz}.wav"
        t = np.arange(n_frames, dtype=np.float64) / sr
        tone = 0.25 * np.sin(2.0 * np.pi * 1600.0 * t)
        sf.write(str(src), np.column_stack([tone, tone]), sr, subtype="PCM_24")

        res = stem_separate_sam(
            source_path=str(src),
            output_dir=str(tmp_path / f"out_{n_frames}_{hpf_hz}"),
            prompt="vocals",
            executable_path=sys.executable,
            checkpoint_path=str(ckpt),
            adapter="custom_subprocess_v1",
            custom_runner_path=str(runner),
            trim_and_polish=True,
            polish_hpf_hz=hpf_hz,
        )
        assert res["polished"]["zero_phase"] is expected_zp


def test_stem_sam_runner_auto_preserves_metal_sigtrap_when_cpu_fallback_exits_nonsignal(tmp_path: Path):
    fake_site = tmp_path / "fake_site"
    (fake_site / "mlx").mkdir(parents=True)
    (fake_site / "mlx" / "__init__.py").write_text("", encoding="utf-8")
    (fake_site / "mlx" / "core.py").write_text(
        "import os, signal\n"
        "cpu = 'cpu'\n"
        "gpu = 'gpu'\n"
        "def default_device():\n"
        "    return os.environ.get('MLX_DEFAULT_DEVICE', 'gpu')\n"
        "def set_default_device(dev):\n"
        "    if dev != 'cpu':\n"
        "        os.kill(os.getpid(), signal.SIGTRAP)\n"
        "class _Scalar:\n"
        "    def item(self):\n"
        "        if os.environ.get('MLX_DEFAULT_DEVICE') == 'cpu':\n"
        "            raise RuntimeError('cpu array eval failed')\n"
        "        os.kill(os.getpid(), signal.SIGTRAP)\n"
        "class _Arr:\n"
        "    def sum(self):\n"
        "        return _Scalar()\n"
        "def array(vals):\n"
        "    return _Arr()\n",
        encoding="utf-8",
    )
    (fake_site / "mlx_audio").mkdir()
    (fake_site / "mlx_audio" / "__init__.py").write_text("", encoding="utf-8")
    (fake_site / "mlx_audio" / "sts.py").write_text(
        "class SAMAudio: pass\nclass SAMAudioProcessor: pass\n",
        encoding="utf-8",
    )

    src_dir = Path(__file__).resolve().parents[1] / "src"
    env = {
        **os.environ,
        "PYTHONPATH": f"{fake_site}{os.pathsep}{src_dir}",
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
    }
    ckpt = tmp_path / "ckpt"
    ckpt.mkdir()
    (ckpt / "config.json").write_text("{}", encoding="utf-8")

    # device="auto": Metal SIGTRAPs (-5), CPU fallback raises RuntimeError (exit 1) -> preserve SIGTRAP.
    req_auto = tmp_path / "auto_req.json"
    resp_auto = tmp_path / "auto_resp.json"
    req_auto.write_text(
        json.dumps({"mode": "preflight", "device": "auto", "checkpoint_path": str(ckpt)}),
        encoding="utf-8",
    )
    proc_auto = subprocess.run(
        [sys.executable, "-B", "-m", "pocket_music.stem_sam_runner", str(req_auto), str(resp_auto)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc_auto.returncode == 1
    payload = json.loads(resp_auto.read_text(encoding="utf-8"))
    assert payload["status"] == "error"
    assert payload["returncode"] == -signal.SIGTRAP
    assert payload["signal"]["name"] == "SIGTRAP"
    assert payload["failure_kind"] == "metal_mlx_preflight_crash"
    assert payload["cpu_fallback_attempted"] is True
    assert payload["preflight"]["probes"]["mlx_audio"]["returncode"] == -signal.SIGTRAP
    assert payload["preflight"]["probes"]["mlx_audio_cpu_fallback"]["returncode"] == 1
    assert payload["preflight"]["probes"]["mlx_audio_cpu_fallback"]["failure_kind"] == "preflight_error"

    # device="cpu": array eval runs on CPU and surfaces RuntimeError cleanly.
    req_cpu = tmp_path / "cpu_req.json"
    resp_cpu = tmp_path / "cpu_resp.json"
    req_cpu.write_text(
        json.dumps({"mode": "preflight", "device": "cpu", "checkpoint_path": str(ckpt)}),
        encoding="utf-8",
    )
    proc_cpu = subprocess.run(
        [sys.executable, "-B", "-m", "pocket_music.stem_sam_runner", str(req_cpu), str(resp_cpu)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc_cpu.returncode == 1
    cpu_payload = json.loads(resp_cpu.read_text(encoding="utf-8"))
    assert cpu_payload["failure_kind"] == "preflight_error"
    assert "cpu array eval failed" in cpu_payload["error"]


def _write_fake_fission_multistem_runner(path: Path) -> Path:
    """Offline stdlib-only runner mimicking stem_fission_v1 multi-stem and target/residual modes."""
    path.write_text(
        "import json, sys, wave\n"
        "from pathlib import Path\n"
        "req = json.loads(Path(sys.argv[1]).read_text())\n"
        "mode = req['mode']\n"
        "if mode in ('inspect', 'preflight'):\n"
        "    out = {'status': 'ok', 'backend': 'stem_fission_fake', 'device_used': 'cpu', 'profile': {'backend': 'stem_fission_fake', 'device_used': 'cpu'}}\n"
        "elif mode == 'separate_multistem':\n"
        "    with wave.open(req['input_wav_path'], 'rb') as wf:\n"
        "        nch, sw, sr, nf = wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getnframes()\n"
        "        raw = wf.readframes(nf)\n"
        "    step = nch * sw\n"
        "    # Exact 4-way split whose sample sum == input (zeros on drums/bass, mid->vocals, side->other)\n"
        "    bufs = {k: bytearray() for k in ('vocals', 'drums', 'bass', 'other')}\n"
        "    zero_s = (0).to_bytes(sw, 'little', signed=True)\n"
        "    for i in range(0, len(raw), step):\n"
        "        l = int.from_bytes(raw[i:i+sw], 'little', signed=True)\n"
        "        r = int.from_bytes(raw[i+sw:i+2*sw], 'little', signed=True)\n"
        "        m = (l + r) // 2\n"
        "        s_l = l - m\n"
        "        s_r = r - m\n"
        "        bufs['vocals'] += m.to_bytes(sw, 'little', signed=True) * 2\n"
        "        bufs['other'] += s_l.to_bytes(sw, 'little', signed=True) + s_r.to_bytes(sw, 'little', signed=True)\n"
        "        bufs['drums'] += zero_s * 2\n"
        "        bufs['bass'] += zero_s * 2\n"
        "    out_dir = Path(req['output_stems_dir'])\n"
        "    out_dir.mkdir(parents=True, exist_ok=True)\n"
        "    stems_req = req.get('stems') or ['vocals', 'drums', 'bass', 'other']\n"
        "    emitted = {}\n"
        "    for k in stems_req:\n"
        "        p = out_dir / f'{k}.wav'\n"
        "        with wave.open(str(p), 'wb') as wf:\n"
        "            wf.setnchannels(2); wf.setsampwidth(sw); wf.setframerate(sr); wf.writeframes(bufs[k])\n"
        "        emitted[k] = str(p)\n"
        "    out = {'status': 'ok', 'backend': 'stem_fission_fake', 'device_used': 'cpu', 'dtype_used': 'float32', 'model_name': req.get('model_name', 'v1-Small'), 'quality': req.get('quality') or 'medium', 'stems': emitted, 'output_sample_rate': sr}\n"
        "else:\n"
        "    out = {'status': 'error', 'error': f'unsupported mode {mode}'}\n"
        "Path(sys.argv[2]).write_text(json.dumps(out))\n",
        encoding="utf-8",
    )
    return path


def test_stem_fission_v1_inspect_and_separate_refuse_cleanly_when_missing(tmp_path: Path):
    src = tmp_path / "mix.wav"
    _write_synthetic_mix(src, dur_sec=1.5)
    ckpt = tmp_path / "fission_weights"
    ckpt.mkdir()
    (ckpt / "config.json").write_text("{}", encoding="utf-8")

    insp = stem_model_inspect(
        executable_path=sys.executable,
        checkpoint_path=str(ckpt),
        adapter="stem_fission_v1",
    )
    assert insp["schema"] == INSPECT_SCHEMA
    assert insp["adapter"] == "stem_fission_v1"
    assert insp["available"] is False
    assert insp["status"] == "requires_optional_setup"
    assert "stem_fission" in insp["error"]

    out_dir = tmp_path / "fission_refused"
    refusal = stem_separate_fission(
        source_path=str(src),
        output_dir=str(out_dir),
        executable_path=sys.executable,
        checkpoint_path=str(ckpt),
        model_name="v1-Small",
    )
    assert refusal["schema"] == FISSION_SCHEMA
    assert refusal["kind"] == "capability_refusal"
    assert refusal["available"] is False
    assert refusal["status"] == "requires_optional_setup"
    assert not out_dir.exists()


def test_stem_separate_fission_validation_and_multistem_audit(tmp_path: Path):
    src = tmp_path / "mix.wav"
    _write_synthetic_mix(src, dur_sec=1.5)
    ckpt = tmp_path / "fission_weights"
    ckpt.mkdir()
    (ckpt / "v1-small.pt").write_bytes(b"synthetic-weights")
    runner = _write_fake_fission_multistem_runner(tmp_path / "fake_fission_runner.py")

    with pytest.raises(PocketError, match="Unsupported model_name"):
        stem_separate_fission(
            source_path=str(src),
            output_dir=str(tmp_path / "bad_model"),
            executable_path=sys.executable,
            checkpoint_path=str(ckpt),
            model_name="v99-Unknown",
            custom_runner_path=str(runner),
        )
    with pytest.raises(PocketError, match="Unsupported stem"):
        stem_separate_fission(
            source_path=str(src),
            output_dir=str(tmp_path / "bad_stem"),
            executable_path=sys.executable,
            checkpoint_path=str(ckpt),
            model_name="dereverb-v1-Large",
            stems=["drums"],
            custom_runner_path=str(runner),
        )

    out_dir = tmp_path / "fission_ok"
    res = stem_separate_fission(
        source_path=str(src),
        output_dir=str(out_dir),
        executable_path=sys.executable,
        checkpoint_path=str(ckpt),
        model_name="v1-Small",
        custom_runner_path=str(runner),
    )
    assert res["schema"] == FISSION_SCHEMA
    assert res["available"] is True
    assert res["status"] == "ok"
    assert sorted(res["outputs"].keys()) == ["bass", "drums", "other", "vocals"]
    assert res["leakage_audit"]["zero_lag_correlation"] > 0.999
    assert res["leakage_audit"]["reconstruction_rms_error"] < 1e-4
    assert (out_dir / "separation_manifest.json").is_file()


def test_chalk_separate_fission_mode_single_pass_and_refusal(tmp_path: Path):
    from pocket_music.chalk_separation import chalk_separate

    src = tmp_path / "mix.wav"
    _write_synthetic_mix(src, dur_sec=1.5)
    ckpt = tmp_path / "fission_weights"
    ckpt.mkdir()
    (ckpt / "v1-small.pt").write_bytes(b"synthetic-weights")

    ref_dir = tmp_path / "chalk_fission_refused"
    ref = chalk_separate(
        source_path=str(src),
        output_dir=str(ref_dir),
        mode="fission",
        executable_path=sys.executable,
        checkpoint_path=str(ckpt),
    )
    assert ref["available"] is False
    assert ref["kind"] == "capability_refusal"
    assert not ref_dir.exists()

    runner = _write_fake_fission_multistem_runner(tmp_path / "fake_fission_runner.py")
    ok_dir = tmp_path / "chalk_fission_ok"
    res = chalk_separate(
        source_path=str(src),
        output_dir=str(ok_dir),
        mode="fission",
        executable_path=sys.executable,
        checkpoint_path=str(ckpt),
        custom_runner_path=str(runner),
        gate_hallucinations=False,
    )
    assert res["available"] is True
    assert res["mode"] == "fission"
    assert res["strategy"] == "single_pass"
    assert {s["id"] for s in res["stems"]} == {"vocals", "drums", "bass", "other"}
    assert Path(res["stems_manifest_path"]).is_file()


# ---------------------------------------------------------------------------
# Chunked overlap-add (Stem Fission runner) and phrase/sub-band sculpting
# ---------------------------------------------------------------------------


def _load_fission_runner():
    import importlib

    return importlib.import_module("pocket_music.stem_fission_runner")


def test_overlap_add_separate_is_seamless_and_preserves_exact_length():
    runner = _load_fission_runner()
    rate = 1000
    rng = np.random.default_rng(7)
    audio = rng.standard_normal((2, 23_456)).astype(np.float32)

    def split(piece):  # position-wise (hence perfectly consistent) two-way split
        return {"half": piece * 0.5, "rest": piece * 0.5}

    stems, info = runner.overlap_add_separate(
        audio, rate, split, chunk_seconds=6.0, overlap_seconds=1.5
    )
    assert info["enabled"] is True
    assert info["chunks"] > 3
    assert info["frames"] == audio.shape[1]
    for name in ("half", "rest"):
        assert stems[name].shape == audio.shape
        assert np.max(np.abs(stems[name] - audio.astype(np.float64) * 0.5)) < 1e-6
    # Reconstruction across every seam: stems still sum to the input.
    assert np.max(np.abs(stems["half"] + stems["rest"] - audio)) < 1e-6


def test_overlap_add_separate_short_clip_takes_single_pass_and_pads_length_drift():
    runner = _load_fission_runner()
    calls = []

    def drifting(piece):
        calls.append(piece.shape)
        return {"a": piece[:, :-3]}  # model returns 3 frames short

    audio = np.ones((1, 2000), dtype=np.float32)
    stems, info = runner.overlap_add_separate(audio, 1000, drifting, chunk_seconds=30.0)
    assert info["enabled"] is False and info["chunks"] == 1
    assert calls == [(1, 2000)]
    assert stems["a"].shape == (1, 2000)

    _, disabled = runner.overlap_add_separate(audio, 100, lambda p: {"a": p}, chunk_seconds=None)
    assert disabled["enabled"] is False


def test_overlap_add_separate_crossfade_weights_are_complementary_and_validated():
    runner = _load_fission_runner()
    audio = np.ones((1, 10_000), dtype=np.float32)
    # Constant input + identity "separator": any weight error would show as a ripple.
    stems, info = runner.overlap_add_separate(
        audio, 1000, lambda p: {"x": p}, chunk_seconds=4.0, overlap_seconds=1.0
    )
    assert info["crossfade"].startswith("raised_cosine")
    assert np.max(np.abs(stems["x"] - 1.0)) < 1e-12
    for chunk, overlap in ((2.0, 0.5), (8.0, 4.0), (8.0, 0.01), (float("nan"), 1.0)):
        with pytest.raises(ValueError):
            runner.overlap_add_separate(audio, 1000, lambda p: {"x": p}, chunk_seconds=chunk, overlap_seconds=overlap)


def test_stem_separate_fission_validates_chunking_and_reports_it(tmp_path: Path):
    src = tmp_path / "mix.wav"
    _write_synthetic_mix(src, dur_sec=1.5)
    ckpt = tmp_path / "fission_weights"
    ckpt.mkdir()
    (ckpt / "v1-small.pt").write_bytes(b"synthetic-weights")
    runner = _write_fake_fission_multistem_runner(tmp_path / "fake_fission_runner.py")
    common = {
        "source_path": str(src),
        "executable_path": sys.executable,
        "checkpoint_path": str(ckpt),
        "custom_runner_path": str(runner),
    }
    with pytest.raises(PocketError, match="chunk_seconds"):
        stem_separate_fission(output_dir=str(tmp_path / "c1"), chunk_seconds=1.0, **common)
    with pytest.raises(PocketError, match="overlap_seconds"):
        stem_separate_fission(output_dir=str(tmp_path / "c2"), chunk_seconds=10.0, overlap_seconds=9.0, **common)
    ok = stem_separate_fission(output_dir=str(tmp_path / "c3"), chunk_seconds=10.0, overlap_seconds=1.0, **common)
    assert ok["chunking"]["enabled"] is False
    assert ok["chunking"]["chunk_seconds"] == 10.0
    assert ok["chunking"]["overlap_seconds"] == 1.0


def test_isolated_runner_sets_mps_fallback_without_overriding_caller(tmp_path: Path, monkeypatch):
    from pocket_music.stem_isolation import _run_isolated_subprocess

    probe = tmp_path / "env_probe.py"
    probe.write_text(
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "Path(sys.argv[2]).write_text(json.dumps({'status': 'ok', 'fallback': os.environ.get('PYTORCH_ENABLE_MPS_FALLBACK')}))\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("PYTORCH_ENABLE_MPS_FALLBACK", raising=False)
    assert _run_isolated_subprocess(Path(sys.executable), probe, {})["fallback"] == "1"
    monkeypatch.setenv("PYTORCH_ENABLE_MPS_FALLBACK", "0")
    assert _run_isolated_subprocess(Path(sys.executable), probe, {})["fallback"] == "0"


def _write_vocal_in_hats_stem(stem: Path, mix: Path, sr: int = 48000, dur_sec: float = 4.0) -> None:
    """Stem = >6 kHz 'hats' always on + 700 Hz 'vocal chop' bursts; mix adds a 60 Hz bass."""
    n = int(sr * dur_sec)
    t = np.arange(n, dtype=np.float64) / sr
    hats = 0.15 * np.sin(2 * np.pi * 9000.0 * t)
    chop = 0.2 * np.sin(2 * np.pi * 700.0 * t) * ((t > 1.0) & (t < 3.0))
    body = hats + chop
    sf.write(str(stem), np.column_stack([body, body]), sr, subtype="PCM_24")
    bass = 0.25 * np.sin(2 * np.pi * 60.0 * t)
    full = body + bass
    sf.write(str(mix), np.column_stack([full, full]), sr, subtype="PCM_24")


def test_stem_sculpt_windows_gates_low_band_only_and_leaves_outside_bit_identical(tmp_path: Path):
    stem, mix = tmp_path / "hats.wav", tmp_path / "mix.wav"
    _write_vocal_in_hats_stem(stem, mix)
    out = tmp_path / "sculpted.wav"
    receipt = stem_sculpt_windows(
        source_path=str(mix),
        stem_path=str(stem),
        output_path=str(out),
        windows=[{"start_sec": 1.5, "end_sec": 2.5, "attenuation": 1.0, "fade_sec": 0.05}],
        band_hz=(0.0, 3200.0),
    )
    assert receipt["schema"] == SCULPT_SCHEMA == "pocket.stem-sculpt/v1"
    assert receipt["outside_window_max_abs_diff"] == 0.0
    assert receipt["window_rms_delta_db"] < -3.0
    assert len(receipt["receipt_sha256"]) == 64

    sr = 48000
    before, _ = sf.read(str(stem), dtype="float64", always_2d=True)
    after, _ = sf.read(str(out), dtype="float64", always_2d=True)
    assert after.shape == before.shape
    # Bit-identical outside the window, including the un-sculpted chop at 1.0-1.5 s and 2.5-3.0 s.
    outside = np.ones(len(before), dtype=bool)
    outside[int(1.5 * sr): int(2.5 * sr)] = False
    assert np.array_equal(after[outside], before[outside])
    # Inside the plateau the <3.2 kHz chop is gone but the 9 kHz hat keeps its exact phase.
    mid = slice(int(1.7 * sr), int(2.3 * sr))
    spec_b = np.abs(np.fft.rfft(before[mid, 0]))
    spec_a = np.abs(np.fft.rfft(after[mid, 0]))
    freqs = np.fft.rfftfreq(len(before[mid, 0]), 1 / sr)
    low, hat = np.argmin(np.abs(freqs - 700.0)), np.argmin(np.abs(freqs - 9000.0))
    assert spec_a[low] < 0.02 * spec_b[low]
    assert spec_a[hat] == pytest.approx(spec_b[hat], rel=0.02)
    hat_before = sosfiltfilt(butter(4, 6000.0, btype="highpass", fs=sr, output="sos"), before[mid, 0])
    hat_after = sosfiltfilt(butter(4, 6000.0, btype="highpass", fs=sr, output="sos"), after[mid, 0])
    assert np.max(np.abs(hat_after - hat_before)) < 0.01

    win = receipt["continuity"]["windows"][0]
    assert win["edge_residual_abs"] == {"start": 0.0, "end": 0.0}
    assert int(1.5 * sr) < win["modified_start_frame"] < int(1.6 * sr)
    assert int(2.4 * sr) < win["modified_end_frame"] < int(2.5 * sr)
    assert win["band_rms_after_db"] < win["band_rms_before_db"] - 10.0
    assert receipt["modified_frame_span"]["start_frame"] == win["modified_start_frame"]


def test_stem_sculpt_windows_full_band_beats_gain_and_dub_throw(tmp_path: Path):
    stem, mix = tmp_path / "stem.wav", tmp_path / "mix.wav"
    _write_vocal_in_hats_stem(stem, mix)
    out = tmp_path / "out.wav"
    sr = 48000
    # 120 BPM: one beat = 0.5 s. Beats 2..4 starting at source offset 0.5 s => 1.5 s .. 2.5 s.
    receipt = stem_sculpt_windows(
        source_path=str(mix),
        stem_path=str(stem),
        output_path=str(out),
        windows=[{"start_beat": 2.0, "end_beat": 4.0, "attenuation": 0.5, "fade_sec": 0.02}],
        bpm=120.0,
        source_start_sec=0.5,
        compensatory_gain_db=3.0,
        dub_throws=[{"capture_start_sec": 1.2, "capture_end_sec": 1.4, "delay_sec": 0.75,
                     "feedback": 0.5, "wet_gain": 0.5, "bandpass_hz": [300.0, 2000.0]}],
    )
    win = receipt["parameters"]["windows"][0]
    assert (win["mapping"], win["start_frame"], win["end_frame"]) == ("beats", int(1.5 * sr), int(2.5 * sr))
    throw = receipt["parameters"]["dub_throws"][0]
    assert throw["repeats"] >= 3
    assert throw["landing_spans"][0]["start_frame"] == round(1.2 * sr) + round(0.75 * sr)
    # Dub repeats land outside the sculpt window yet inside declared modified regions.
    assert receipt["outside_window_max_abs_diff"] == 0.0
    before, _ = sf.read(str(stem), dtype="float64", always_2d=True)
    after, _ = sf.read(str(out), dtype="float64", always_2d=True)
    landing = throw["landing_spans"][0]
    assert np.max(np.abs(after[landing["start_frame"]:landing["end_frame"]] - before[landing["start_frame"]:landing["end_frame"]])) > 0.001
    # Frames before the capture (and before the first window) are untouched.
    assert np.array_equal(after[: int(1.2 * sr)], before[: int(1.2 * sr)])


def test_stem_sculpt_windows_validation_and_fresh_output_contract(tmp_path: Path):
    stem, mix = tmp_path / "stem.wav", tmp_path / "mix.wav"
    _write_vocal_in_hats_stem(stem, mix, dur_sec=2.0)
    ok_window = {"start_sec": 0.5, "end_sec": 1.0, "attenuation": 1.0, "fade_sec": 0.01}
    base = {"source_path": str(mix), "stem_path": str(stem)}
    existing = tmp_path / "exists.wav"
    existing.write_bytes(b"keep")
    with pytest.raises(PocketError, match="already exists"):
        stem_sculpt_windows(output_path=str(existing), windows=[ok_window], **base)
    assert existing.read_bytes() == b"keep"
    with pytest.raises(PocketError, match="already exists"):
        stem_sculpt_windows(output_path=str(stem), windows=[ok_window], **base)
    cases = [
        ([], "nonempty"),
        ([{"start_sec": 0.5}], "both start_sec and end_sec"),
        ([{"start_beat": 1.0, "end_beat": 2.0}], "require bpm"),
        ([{"start_sec": 0.5, "end_sec": 5.0}], "within the stem"),
        ([{"start_sec": 0.5, "end_sec": 1.0, "attenuation": 1.5}], "attenuation"),
        ([{"start_sec": 0.5, "end_sec": 0.52, "fade_sec": 0.05}], "fade_sec"),
        ([ok_window, {"start_sec": 0.9, "end_sec": 1.2}], "overlap"),
        ([{**ok_window, "bogus": 1}], "unsupported keys"),
    ]
    for index, (windows, match) in enumerate(cases):
        with pytest.raises(PocketError, match=match):
            stem_sculpt_windows(output_path=str(tmp_path / f"bad{index}.wav"), windows=windows, **base)
        assert not (tmp_path / f"bad{index}.wav").exists()
    for index, band in enumerate([(100.0,), (500.0, 400.0), (0.0, 24000.0)]):
        with pytest.raises(PocketError):
            stem_sculpt_windows(output_path=str(tmp_path / f"band{index}.wav"), windows=[ok_window], band_hz=band, **base)

    short = tmp_path / "short.wav"
    sf.write(str(short), np.zeros((1000, 2)), 48000, subtype="PCM_24")
    with pytest.raises(PocketError, match="share sample rate and frame count"):
        stem_sculpt_windows(source_path=str(mix), stem_path=str(short), output_path=str(tmp_path / "x.wav"),
                            windows=[ok_window])

    loud = tmp_path / "loud.wav"
    sf.write(str(loud), np.full((96000, 2), 0.9), 48000, subtype="PCM_24")
    with pytest.raises(PocketError, match="clip"):
        stem_sculpt_windows(source_path=str(loud), stem_path=str(loud), output_path=str(tmp_path / "clip.wav"),
                            windows=[ok_window], compensatory_gain_db=12.0)
    assert not (tmp_path / "clip.wav").exists()


def test_stem_sculpt_windows_and_fission_cli_mcp_and_capability_parity(tmp_path: Path):
    import subprocess

    from pocket_music.capabilities import PUBLIC_CAPABILITIES
    from pocket_music.mcp_server import build_server

    names = {row[0] for row in PUBLIC_CAPABILITIES}
    assert {"stem_separate_fission", "stem_sculpt_windows"} <= names
    tools = set(build_server()._tool_manager._tools.keys())
    assert {"stem_separate_fission", "stem_sculpt_windows"} <= tools

    stem, mix = tmp_path / "stem.wav", tmp_path / "mix.wav"
    _write_vocal_in_hats_stem(stem, mix, dur_sec=2.0)
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    spec = {"source_path": str(mix), "stem_path": str(stem), "output_path": str(tmp_path / "cli.wav"),
            "windows": [{"start_sec": 0.5, "end_sec": 1.5, "attenuation": 1.0, "fade_sec": 0.02}],
            "band_hz": [0, 3200]}
    spec_path = tmp_path / "sculpt.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    proc = subprocess.run([sys.executable, "-m", "pocket_music.cli", "stem-sculpt-windows", "--spec", str(spec_path)],
                          env=env, capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    cli_receipt = json.loads(proc.stdout)
    library = stem_sculpt_windows(**{**spec, "output_path": str(tmp_path / "lib.wav")})
    assert cli_receipt["output"]["sha256"] == library["output"]["sha256"]
    assert cli_receipt["outside_window_max_abs_diff"] == library["outside_window_max_abs_diff"] == 0.0

    ckpt = tmp_path / "weights"
    ckpt.mkdir()
    (ckpt / "config.json").write_text("{}", encoding="utf-8")
    fission_spec = tmp_path / "fission.json"
    fission_spec.write_text(json.dumps({"source_path": str(mix), "executable_path": sys.executable,
                                        "checkpoint_path": str(ckpt),
                                        "output_dir": str(tmp_path / "fission_out")}), encoding="utf-8")
    refused = subprocess.run(
        [sys.executable, "-m", "pocket_music.cli", "stem-separate-fission", "--spec", str(fission_spec)],
        env=env, capture_output=True, text=True, timeout=60, check=False)
    # Output directory is a spec argument for capability commands, like stem-separate-sam.
    assert refused.returncode == 0, refused.stderr
    refusal = json.loads(refused.stdout)
    assert refusal["schema"] == FISSION_SCHEMA
    assert refusal["kind"] == "capability_refusal"
    assert not (tmp_path / "fission_out").exists()


class _FakeTensor:
    """Minimal numpy-backed stand-in for the torch tensor surface used by the runner."""

    def __init__(self, array, dtype="float32"):
        self.array = np.asarray(array)
        self.dtype = dtype

    def to(self, dtype=None):
        return _FakeTensor(self.array, dtype or self.dtype)

    def detach(self):
        return self

    def cpu(self):
        return self

    def float(self):
        return _FakeTensor(self.array.astype(np.float32), "float32")

    def numpy(self):
        return self.array


def test_run_fission_chunks_long_input_through_model_surface(tmp_path: Path, monkeypatch):
    import types

    runner = _load_fission_runner()
    rate = 1000
    audio = np.random.default_rng(3).standard_normal((2, 9_500)).astype(np.float32)
    seen_lengths: list[int] = []

    class _FakeSeparator:
        @classmethod
        def from_pretrained(cls, model_name, **kwargs):
            assert kwargs["dtype"] == "bfloat16" and kwargs["device"] == "mps"
            return cls()

        def separate(self, tensor, sr):
            seen_lengths.append(tensor.array.shape[1])
            half = tensor.array * 0.5
            return {"vocals": _FakeTensor(half, "bfloat16"), "other": _FakeTensor(half, "bfloat16")}

    fake_torch = types.SimpleNamespace(
        float32="float32",
        bfloat16="bfloat16",
        from_numpy=lambda arr: _FakeTensor(arr),
        mps=types.SimpleNamespace(synchronize=lambda: None, empty_cache=lambda: None),
    )
    fake_fission = types.SimpleNamespace(
        StemSeparator=_FakeSeparator, load_audio=lambda path: (_FakeTensor(audio), rate)
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "stem_fission", fake_fission)

    stems, _wav_t, sr, quality, dtype_label, chunking = runner._run_fission(
        checkpoint_path=tmp_path,
        input_wav_path=tmp_path / "unused.wav",
        model_name="v1-Small",
        quality=None,
        requested_stems=None,
        device_used="mps",
        dtype_pref="auto",
        chunk_seconds=4.0,
        overlap_seconds=1.0,
    )
    assert dtype_label == "bfloat16" and quality == "medium" and sr == rate
    assert chunking["enabled"] is True and chunking["chunks"] == len(seen_lengths) >= 3
    assert max(seen_lengths) <= 4000
    assert stems["vocals"].array.shape == audio.shape
    assert np.max(np.abs(stems["vocals"].array + stems["other"].array - audio)) < 1e-5
    assert os.environ["PYTORCH_ENABLE_MPS_FALLBACK"] == "1"
