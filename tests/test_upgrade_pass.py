# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic-fixture tests for the 6-finding Pocket & AURAL upgrade pass."""

from __future__ import annotations

import gzip
import json
import math
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import soundfile as sf

from pocket_music import aural_build, aural_query, aural_validate
from pocket_music.aural_drum_grid import (
    PHRASE_LAYER,
    compute_beat_locked_warps,
    reconcile_grid_hypotheses,
)
from pocket_music.errors import PocketError
from pocket_music.set_build_als import set_build_als
from pocket_music.stem_isolation import stem_extract_eq, stem_model_inspect, stem_separate_sam


def _make_kick_snare_audio(
    path: Path,
    *,
    bpm: float = 120.0,
    duration_sec: float = 40.0,
    sr: int = 24000,
    snare_on_even_beats: bool = False,
    dropout_bars: tuple[int, int] | None = None,
    drift_bpm_end: float | None = None,
) -> tuple[Path, list[float]]:
    n = int(round(duration_sec * sr))
    sig = np.zeros((n, 2), dtype=np.float64)

    # Prebuild short synthetic kick (60 Hz sine decay) and snare (2.2 kHz burst).
    k_len = int(round(0.08 * sr))
    kt = np.arange(k_len) / sr
    kick = 0.85 * np.sin(2.0 * math.pi * 70.0 * kt) * np.exp(-kt / 0.025)

    s_len = int(round(0.05 * sr))
    st = np.arange(s_len) / sr
    rng = np.random.default_rng(42)
    snare = 0.45 * (np.sin(2.0 * math.pi * 1800.0 * st) + 0.5 * rng.standard_normal(s_len)) * np.exp(-st / 0.014)

    # Build beat times (optionally drifting linearly from bpm to drift_bpm_end).
    beat_times: list[float] = []
    t = 0.25
    while t < duration_sec - 0.15:
        beat_times.append(t)
        frac = t / duration_sec
        cur_bpm = bpm if drift_bpm_end is None else (bpm + (drift_bpm_end - bpm) * frac)
        t += 60.0 / cur_bpm

    for idx, bt in enumerate(beat_times):
        bar = idx // 4
        in_dropout = dropout_bars is not None and dropout_bars[0] <= bar < dropout_bars[1]
        pos = int(round(bt * sr))
        if not in_dropout and pos + k_len < n:
            sig[pos : pos + k_len, 0] += kick
            sig[pos : pos + k_len, 1] += kick
        is_snare = (idx % 2 == 0) if snare_on_even_beats else (idx % 2 == 1)
        if is_snare and pos + s_len < n:
            sig[pos : pos + s_len, 0] += snare
            sig[pos : pos + s_len, 1] += snare

    # Add gentle continuous pad so dropout windows have non-zero floor.
    t_all = np.arange(n) / sr
    pad = 0.02 * np.sin(2.0 * math.pi * 440.0 * t_all)
    sig[:, 0] += pad
    sig[:, 1] += pad
    sf.write(str(path), sig, sr, subtype="PCM_24")
    return path, beat_times


def _make_four_lane_template_als(path: Path) -> Path:
    def _track_xml(tid: int, name: str, with_clip: bool) -> str:
        base = tid * 100
        clip_xml = ""
        if with_clip:
            clip_xml = """
              <AudioClip Id="0" Time="0">
                <CurrentStart Value="0"/>
                <CurrentEnd Value="16"/>
                <Loop>
                  <LoopStart Value="0"/>
                  <LoopEnd Value="16"/>
                  <StartRelative Value="0"/>
                  <LoopOn Value="false"/>
                  <OutMarker Value="16"/>
                  <HiddenLoopStart Value="0"/>
                  <HiddenLoopEnd Value="16"/>
                </Loop>
                <Name Value="Template"/>
                <IsWarped Value="true"/>
                <SampleVolume Value="0.85"/>
                <SampleRef>
                  <FileRef>
                    <RelativePathType Value="1"/>
                    <RelativePath Value="Samples/Imported/old.wav"/>
                    <Path Value="/stale/old.wav"/>
                    <OriginalFileSize Value="100"/>
                  </FileRef>
                  <DefaultDuration Value="48000"/>
                  <DefaultSampleRate Value="24000"/>
                </SampleRef>
                <WarpMarkers>
                  <WarpMarker Id="0" SecTime="0" BeatTime="0"/>
                  <WarpMarker Id="1" SecTime="2" BeatTime="4"/>
                </WarpMarkers>
              </AudioClip>"""
        return f"""
        <AudioTrack Id="{tid}">
          <Name><EffectiveName Value="{name}"/><UserName Value="{name}"/></Name>
          <AutomationEnvelopes><Envelopes/></AutomationEnvelopes>
          <DeviceChain>
            <Mixer>
              <Volume><AutomationTarget Id="{base + 1}"/><Manual Value="0.85"/></Volume>
              <Sends>
                <TrackSendHolder Id="0"><Send><AutomationTarget Id="{base + 2}"/><Manual Value="0"/></Send></TrackSendHolder>
                <TrackSendHolder Id="1"><Send><AutomationTarget Id="{base + 3}"/><Manual Value="0"/></Send></TrackSendHolder>
              </Sends>
            </Mixer>
            <DeviceChain>
              <Devices>
                <Eq8 Id="0">
                  <Bands.0><ParameterA><Freq><AutomationTarget Id="{base + 4}"/><Manual Value="32"/></Freq></ParameterA></Bands.0>
                  <Bands.2><ParameterA><Gain><AutomationTarget Id="{base + 5}"/><Manual Value="0"/></Gain></ParameterA></Bands.2>
                  <Bands.3><ParameterA><Gain><AutomationTarget Id="{base + 6}"/><Manual Value="0"/></Gain></ParameterA></Bands.3>
                </Eq8>
              </Devices>
            </DeviceChain>
            <MainSequencer>
              <Sample>
                <ArrangerAutomation>
                  <Events>{clip_xml}</Events>
                </ArrangerAutomation>
              </Sample>
            </MainSequencer>
          </DeviceChain>
        </AudioTrack>"""

    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Ableton MajorVersion="5" MinorVersion="12.0_12049">
  <LiveSet>
    <Tracks>
      {_track_xml(1, "Deck A", True)}
      {_track_xml(2, "Deck B", False)}
      {_track_xml(3, "aux", False)}
      {_track_xml(4, "vocals", False)}
    </Tracks>
    <MainTrack>
      <AutomationEnvelopes><Envelopes/></AutomationEnvelopes>
      <DeviceChain>
        <Mixer>
          <Tempo><AutomationTarget Id="9001"/><Manual Value="120.0"/></Tempo>
        </Mixer>
      </DeviceChain>
    </MainTrack>
  </LiveSet>
</Ableton>"""
    with gzip.open(path, "wb") as gz:
        gz.write(xml.encode("utf-8"))
    return path


def test_density_aware_grid_ranking():
    sr = 24000
    bpm = 128.0
    period = 60.0 / bpm
    # 64 beats with 1x kicks plus 25% syncopated half-beat kicks that would boost 2x (256 BPM) raw inliers.
    kicks = []
    for i in range(64):
        kicks.append({"frame": int(round((0.2 + i * period) * sr)), "strength_relative": 1.0})
        if i % 4 == 2:
            kicks.append({"frame": int(round((0.2 + (i + 0.5) * period) * sr)), "strength_relative": 0.6})
    hyps = reconcile_grid_hypotheses(kicks, [], sr, int(round(35.0 * sr)))
    assert len(hyps) == 4
    families = {h["counting_family"] for h in hyps}
    assert families == {"1x", "1/2x", "2x", "4:3"}
    assert hyps[0]["counting_family"] == "1x", f"Expected 1x top, got {hyps[0]}"
    assert abs(hyps[0]["bpm"] - 128.0) < 0.3
    assert hyps[0]["automatic_edit_authorized"] is False
    two_x = next(h for h in hyps if h["counting_family"] == "2x")
    assert two_x["density_penalty"] >= 0.16
    assert hyps[0]["density_adjusted_score"] > two_x["density_adjusted_score"]


def test_rhythm_phrase_backbeat_and_boundaries():
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        wav_p, _ = _make_kick_snare_audio(
            td_p / "phrase_test.wav",
            bpm=120.0,
            duration_sec=44.0,
            snare_on_even_beats=True,
            dropout_bars=(8, 16),
        )
        aural_p = td_p / "phrase_test.aural"
        built = aural_build(
            path=str(wav_p),
            output_path=str(aural_p),
            profile="signal",
            include_drum_bands=True,
            bpm_hint=120.0,
        )
        assert aural_validate(path=str(aural_p))["valid"] is True
        res = built["drum_grid"]
        assert res["phrase_layer"] == PHRASE_LAYER
        ph = res["phrase_hypothesis"]
        assert ph is not None
        assert ph["backbeat_beat1_shift"] == 1
        assert ph["bar_phase_status"] == "hypothesis"
        assert ph["automatic_edit_authorized"] is False
        assert len(ph["phrase_boundaries"]) >= 1
        directions = {b["direction"] for b in ph["phrase_boundaries"]}
        assert "drop_out" in directions or "drop_in" in directions

        rows = aural_query(
            path=str(aural_p),
            layer=PHRASE_LAYER,
            start_frame=0,
            end_frame=built["source"]["frames"],
        )["rows"]
        assert len(rows) == 1
        assert rows[0]["producer"] == "pocket.rhythm.phrase-grid/v1"


def test_stem_extract_eq_snap_and_relative_warps():
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        sr = 24000
        wav_p, beat_times = _make_kick_snare_audio(td_p / "aux_src.wav", bpm=120.0, duration_sec=20.0, sr=sr)
        aural_p = td_p / "aux_src.aural"
        aural_build(
            path=str(wav_p),
            output_path=str(aural_p),
            profile="signal",
            include_drum_bands=True,
            bpm_hint=120.0,
        )

        target_kick_frame = int(round(beat_times[8] * sr))
        offset_frame = target_kick_frame + int(round(0.028 * sr))
        end_frame = int(round(beat_times[24] * sr))
        receipt = stem_extract_eq(
            source_path=str(wav_p),
            output_path=str(td_p / "aux_carved.wav"),
            start_frame=offset_frame,
            end_frame=end_frame,
            aural_path=str(aural_p),
            snap_to_attack=True,
            nominal_bpm=120.0,
        )
        assert "transient_snap" in receipt
        snapped_err_ms = abs(receipt["transient_snap"]["snapped_start_frame"] - target_kick_frame) * 1000.0 / sr
        assert snapped_err_ms <= 5.0, f"Snap error too large: {snapped_err_ms}ms"
        assert receipt["source"]["start_frame"] == receipt["transient_snap"]["snapped_start_frame"]
        rel_warps = receipt["relative_warp_markers"]
        assert len(rel_warps) >= 2
        assert rel_warps[0] == [0.0, 0.0]


def test_set_build_als_multi_warp_and_four_lane_orchestral():
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        sr = 24000
        # Drifting track: 120.0 -> 121.8 BPM over 36s.
        wav_a, _ = _make_kick_snare_audio(
            td_p / "deck_a.wav", bpm=120.0, drift_bpm_end=121.8, duration_sec=36.0, sr=sr
        )
        aural_a = td_p / "deck_a.aural"
        aural_build(
            path=str(wav_a),
            output_path=str(aural_a),
            profile="signal",
            include_drum_bands=True,
            bpm_hint=120.0,
        )

        wav_b, _ = _make_kick_snare_audio(td_p / "deck_b.wav", bpm=120.0, duration_sec=24.0, sr=sr)
        wav_aux, _ = _make_kick_snare_audio(td_p / "aux_tool.wav", bpm=120.0, duration_sec=10.0, sr=sr)
        tpl = _make_four_lane_template_als(td_p / "template.als")

        warp_check = compute_beat_locked_warps(str(aural_a), nominal_bpm=120.0)
        assert len(warp_check["warp_markers"]) > 2
        assert warp_check["median_locked_residual_ms"] < 5.0

        manifest = set_build_als(
            template_als_path=str(tpl),
            output_dir=str(td_p / "out_set"),
            project_name="UpgradePassSet",
            tempo_bpm=120.0,
            multi_warp=True,
            tempo_curve=[[0.0, 120.0], [32.0, 126.0]],
            slots=[
                {
                    "deck": "A",
                    "label": "Drifting Opener",
                    "source_path": str(wav_a),
                    "aural_path": str(aural_a),
                    "duration_beats": 48.0,
                    "native_bpm": 120.0,
                    "mid_gain_db": [{"rel_start_beat": 16.0, "rel_end_beat": 32.0, "gain_db": -3.5}],
                    "reverb_throw": {"rel_start_beat": 40.0, "rel_end_beat": 46.0, "level": 0.55},
                },
                {
                    "deck": "B",
                    "label": "Hardcut Second",
                    "source_path": str(wav_b),
                    "duration_beats": 32.0,
                    "overlap_from_prev": 8.0,
                    "transition_mode": "hardcut",
                    "native_bpm": 120.0,
                    "delay_throw": {"rel_start_beat": 0.0, "rel_end_beat": 4.0, "level": 0.4},
                },
            ],
            aux_clips=[
                {
                    "lane": "aux",
                    "label": "Perc Tool",
                    "source_path": str(wav_aux),
                    "arr_start_beat": 24.0,
                    "duration_beats": 16.0,
                    "native_bpm": 120.0,
                    "hpf_hz": 240.0,
                    "relative_warp_markers": [[0.0, 0.0], [4.0, 8.0], [8.0, 16.0]],
                },
                {
                    "lane": "vocals",
                    "label": "Vocal Hook",
                    "source_path": str(wav_aux),
                    "arr_start_beat": 40.0,
                    "duration_beats": 8.0,
                    "native_bpm": 120.0,
                    "reverb_throw": {"rel_start_beat": 4.0, "rel_end_beat": 8.0, "level": 0.6},
                },
            ],
        )

        assert manifest["thread_validation"]["verified"] is True
        assert manifest["slots"][0]["warp_marker_count"] > 2
        assert manifest["slots"][0]["median_locked_residual_ms"] < 5.0
        assert manifest["slots"][1]["transition_mode"] == "hardcut"
        assert len(manifest["aux_clips"]) == 2
        assert manifest["aux_clips"][0]["warp_marker_count"] == 3
        assert manifest["tempo_curve"] == [[0.0, 120.0], [32.0, 126.0]]

        # Inspect generated XML to confirm multi-point WarpMarkers, aux/vocals clips, sends, Mid-EQ, and Tempo curve.
        root = ET.fromstring(gzip.open(manifest["als_path"], "rb").read())
        tracks = root.findall(".//Tracks/AudioTrack")
        deck_a_clip = tracks[0].find(".//AudioClip")
        assert len(deck_a_clip.findall("./WarpMarkers/WarpMarker")) > 2
        assert tracks[2].find(".//AudioClip") is not None
        assert tracks[3].find(".//AudioClip") is not None

        a_pointees = {e.find("./EnvelopeTarget/PointeeId").attrib["Value"] for e in tracks[0].findall("./AutomationEnvelopes/Envelopes/AutomationEnvelope")}
        assert "102" in a_pointees  # A-Reverb send
        assert "105" in a_pointees  # EQ8 Band 2 Mid Gain

        b_pointees = {e.find("./EnvelopeTarget/PointeeId").attrib["Value"] for e in tracks[1].findall("./AutomationEnvelopes/Envelopes/AutomationEnvelope")}
        assert "203" in b_pointees  # B-Delay send

        mt_pointees = {e.find("./EnvelopeTarget/PointeeId").attrib["Value"] for e in root.findall("./LiveSet/MainTrack/AutomationEnvelopes/Envelopes/AutomationEnvelope")}
        assert "9001" in mt_pointees  # Master Tempo automation


def test_stem_sam_device_option_and_validation():
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        ckpt = td_p / "fake_ckpt.bin"
        ckpt.write_bytes(b"checkpoint-bytes")
        # Custom mock runner verifying device parameter propagation and CPU reporting.
        mock_runner = td_p / "mock_runner.py"
        mock_runner.write_text(
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "req = json.loads(Path(sys.argv[1]).read_text())\n"
            "dev = req.get('device', 'auto')\n"
            "if req['mode'] == 'inspect':\n"
            "    out = {'status': 'ok', 'profile': {'backend': 'mock', 'device_requested': dev, 'device_used': 'cpu' if dev == 'cpu' else 'metal', 'mlx_env': os.environ.get('MLX_DEFAULT_DEVICE')}}\n"
            "else:\n"
            "    import shutil\n"
            "    shutil.copy2(req['input_wav_path'], req['target_wav_path'])\n"
            "    shutil.copy2(req['input_wav_path'], req['residual_wav_path'])\n"
            "    out = {'status': 'ok', 'backend': 'mock', 'device_requested': dev, 'device_used': 'cpu'}\n"
            "Path(sys.argv[2]).write_text(json.dumps(out))\n",
            encoding="utf-8",
        )

        res = stem_model_inspect(
            executable_path=sys.executable,
            checkpoint_path=str(ckpt),
            adapter="custom_subprocess_v1",
            custom_runner_path=str(mock_runner),
            device="cpu",
        )
        assert res["available"] is True
        assert res["device_requested"] == "cpu"
        assert res["device_used"] == "cpu"
        assert res["profile"]["mlx_env"] == "cpu"

        wav_p, _ = _make_kick_snare_audio(td_p / "sep_in.wav", bpm=120.0, duration_sec=4.0)
        sep = stem_separate_sam(
            source_path=str(wav_p),
            output_dir=str(td_p / "sep_out"),
            prompt="drums",
            executable_path=sys.executable,
            checkpoint_path=str(ckpt),
            adapter="custom_subprocess_v1",
            custom_runner_path=str(mock_runner),
            device="cpu",
        )
        assert sep["device_requested"] == "cpu"
        assert sep["device_used"] == "cpu"

        # Invalid device must raise PocketError.
        try:
            stem_model_inspect(
                executable_path=sys.executable,
                checkpoint_path=str(ckpt),
                adapter="custom_subprocess_v1",
                custom_runner_path=str(mock_runner),
                device="tpu",
            )
            raise AssertionError("Expected PocketError for unsupported device")
        except PocketError:
            pass
