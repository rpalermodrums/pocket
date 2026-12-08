# SPDX-License-Identifier: AGPL-3.0-only
"""Generated-fixture acceptance tests for Route A offline .als set builder (set_build_als)."""

from __future__ import annotations

import gzip
import json
import math
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import soundfile as sf

from pocket_music import aural_build, set_build_als
from pocket_music.errors import PocketError

SR = 48000


def _write_stereo(path: Path, mono: np.ndarray) -> None:
    stereo = np.stack([mono, mono], axis=1)
    sf.write(path, np.clip(stereo, -0.98, 0.98), SR, subtype="PCM_16")


def _write_minimal_template_als(path: Path) -> None:
    """Generate a minimal valid Ableton Live XML template with Deck A, Deck B, EQ8, and stale FileRef."""
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<Ableton MajorVersion="5" MinorVersion="12.0_12049" SchemaChangeCount="1" Creator="Ableton Live 12.4.6">
  <LiveSet>
    <MainTrack>
      <DeviceChain>
        <Mixer>
          <Tempo>
            <Manual Value="124" />
            <AutomationTarget Id="1" />
          </Tempo>
        </Mixer>
      </DeviceChain>
      <AutomationEnvelopes><Envelopes /></AutomationEnvelopes>
    </MainTrack>
    <Tracks>
      <AudioTrack Id="10">
        <Name><EffectiveName Value="Deck A" /><UserName Value="Deck A" /></Name>
        <AutomationEnvelopes><Envelopes /></AutomationEnvelopes>
        <DeviceChain>
          <Mixer>
            <Volume><Manual Value="0.85" /><AutomationTarget Id="101" /></Volume>
          </Mixer>
          <DeviceChain>
            <Devices>
              <Eq8 Id="110">
                <Bands.0><ParameterA><Freq><Manual Value="32" /><AutomationTarget Id="111" /></Freq></ParameterA></Bands.0>
                <Bands.3><ParameterA><Gain><Manual Value="0" /><AutomationTarget Id="112" /></Gain></ParameterA></Bands.3>
              </Eq8>
            </Devices>
          </DeviceChain>
          <MainSequencer>
            <Sample>
              <ArrangerAutomation>
                <Events>
                  <AudioClip Id="1" Time="0">
                    <CurrentStart Value="0" />
                    <CurrentEnd Value="16" />
                    <Loop>
                      <LoopStart Value="0" />
                      <LoopEnd Value="16" />
                      <StartRelative Value="0" />
                      <LoopOn Value="false" />
                      <OutMarker Value="16" />
                      <HiddenLoopStart Value="0" />
                      <HiddenLoopEnd Value="16" />
                    </Loop>
                    <Name Value="Template" />
                    <IsWarped Value="true" />
                    <SampleVolume Value="0.85" />
                    <SampleRef>
                      <FileRef>
                        <RelativePathType Value="1" />
                        <RelativePath Value="Samples/Imported/stale.wav" />
                        <Path Value="/stale/machine/path/stale.wav" />
                        <OriginalFileSize Value="0" />
                      </FileRef>
                      <DefaultDuration Value="48000" />
                      <DefaultSampleRate Value="48000" />
                    </SampleRef>
                    <WarpMarkers>
                      <WarpMarker Id="0" SecTime="0" BeatTime="0" />
                      <WarpMarker Id="1" SecTime="8" BeatTime="16" />
                    </WarpMarkers>
                  </AudioClip>
                </Events>
              </ArrangerAutomation>
            </Sample>
          </MainSequencer>
        </DeviceChain>
      </AudioTrack>
      <AudioTrack Id="20">
        <Name><EffectiveName Value="Deck B" /><UserName Value="Deck B" /></Name>
        <AutomationEnvelopes><Envelopes /></AutomationEnvelopes>
        <DeviceChain>
          <Mixer>
            <Volume><Manual Value="0.85" /><AutomationTarget Id="201" /></Volume>
          </Mixer>
          <DeviceChain>
            <Devices>
              <Eq8 Id="210">
                <Bands.0><ParameterA><Freq><Manual Value="32" /><AutomationTarget Id="211" /></Freq></ParameterA></Bands.0>
                <Bands.3><ParameterA><Gain><Manual Value="0" /><AutomationTarget Id="212" /></Gain></ParameterA></Bands.3>
              </Eq8>
            </Devices>
          </DeviceChain>
          <MainSequencer>
            <Sample>
              <ArrangerAutomation>
                <Events />
              </ArrangerAutomation>
            </Sample>
          </MainSequencer>
        </DeviceChain>
      </AudioTrack>
    </Tracks>
  </LiveSet>
</Ableton>
"""
    with gzip.open(path, "wb") as gz:
        gz.write(xml.encode("utf-8"))


def test_set_build_als_collected_project_sanitization_branching_and_thread_validation(tmp_path):
    """Builds a collected project, strips stale template paths, validates via Thread, and seals manifest."""
    tpl = tmp_path / "template.als"
    _write_minimal_template_als(tpl)

    t = np.arange(round(SR * 20.0)) / SR
    track_a = tmp_path / "track_a.wav"
    track_b = tmp_path / "track_b.wav"
    _write_stereo(track_a, 0.25 * np.sin(2.0 * math.pi * 65.0 * t))
    _write_stereo(track_b, 0.25 * np.sin(2.0 * math.pi * 75.0 * t))

    out_dir = tmp_path / "branch_8a"
    receipt = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(out_dir),
        project_name="Synthetic Branch 8a",
        tempo_bpm=120.0,
        branch_name="experimental-8a",
        parent_set_sha256="a" * 64,
        slots=[
            {"deck": "A", "label": "Track A", "source_path": str(track_a), "duration_beats": 32, "native_bpm": 120.0},
            {"deck": "B", "label": "Track B", "source_path": str(track_b), "duration_beats": 32, "overlap_from_prev": 8, "swap_beats": 4, "native_bpm": 120.0},
        ],
    )
    assert receipt["schema"] == "pocket.set-build/v1"
    assert receipt["branch_name"] == "experimental-8a"
    assert receipt["parent_set_sha256"] == "a" * 64
    assert receipt["thread_validation"]["verified"] is True
    assert receipt["total_beats"] == 56.0
    assert (out_dir / "build_manifest.json").is_file()
    assert (out_dir / "build_manifest.json.sha256").is_file()
    assert len(receipt["collected_media"]) == 2

    # Confirm no stale template path survives in the written ALS XML.
    xml_text = gzip.open(receipt["als_path"], "rb").read().decode("utf-8")
    assert "/stale/machine/path/" not in xml_text
    root = ET.fromstring(xml_text)
    assert len(root.findall(".//AudioClip")) == 2

    # Refuses overwriting an existing output_dir.
    raised = False
    try:
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(out_dir),
            project_name="Duplicate",
            slots=[{"deck": "A", "source_path": str(track_a), "duration_beats": 16, "native_bpm": 120.0}],
        )
    except PocketError:
        raised = True
    assert raised is True


def test_set_build_als_refuses_unintended_loop(tmp_path):
    """Refuses a main-deck clip whose requested duration exceeds source audio when allow_loop=False."""
    tpl = tmp_path / "template.als"
    _write_minimal_template_als(tpl)
    short_wav = tmp_path / "short_4s.wav"
    _write_stereo(short_wav, 0.2 * np.sin(2.0 * math.pi * 80.0 * np.arange(SR * 4) / SR))

    raised = False
    try:
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp_path / "loop_fail"),
            project_name="Loop Fail",
            tempo_bpm=120.0,
            slots=[{"deck": "A", "source_path": str(short_wav), "duration_beats": 32, "native_bpm": 120.0}],
        )
    except PocketError:
        raised = True
    assert raised is True


def test_set_build_als_refuses_breakdown_collision_unless_allowed(tmp_path):
    """Refuses automated HPF cut overlapping an AURAL dj_prep low-end dropout unless explicitly allowed."""
    tpl = tmp_path / "template.als"
    _write_minimal_template_als(tpl)

    # 18s track at 120 BPM (36 beats) with a 5.5s bass dropout at 6.0-11.5s (beats 12-23).
    n = round(SR * 18.0)
    t = np.arange(n) / SR
    buf = 0.08 * np.sin(2.0 * math.pi * 1200.0 * t)
    sub = 0.25 * np.sin(2.0 * math.pi * 65.0 * t)
    buf[: round(6.0 * SR)] += sub[: round(6.0 * SR)]
    buf[round(11.5 * SR) :] += sub[round(11.5 * SR) :]
    wav = tmp_path / "with_breakdown.wav"
    aural = tmp_path / "with_breakdown.aural"
    _write_stereo(wav, buf)
    aural_build(path=str(wav), output_path=str(aural), profile="dj_prep")

    # HPF cut at beats 14..18 (7.0-9.0s) collides with the 6.0-11.5s dropout -> refused!
    slot = {
        "deck": "A",
        "label": "Breakdown Track",
        "source_path": str(wav),
        "aural_path": str(aural),
        "duration_beats": 32,
        "native_bpm": 120.0,
        "hpf_cuts": [{"rel_start_beat": 14, "rel_end_beat": 18, "freq_hz": 420.0}],
    }
    raised = False
    try:
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp_path / "collision_refused"),
            project_name="Refused",
            tempo_bpm=120.0,
            slots=[slot],
        )
    except PocketError:
        raised = True
    assert raised is True

    # Explicitly allowing breakdown collision succeeds and records it in the manifest.
    receipt = set_build_als(
        template_als_path=str(tpl),
        output_dir=str(tmp_path / "collision_allowed"),
        project_name="Allowed",
        tempo_bpm=120.0,
        allow_breakdown_collision=True,
        slots=[slot],
    )
    assert len(receipt["breakdown_collisions"]) == 1
    assert receipt["breakdown_collisions"][0]["freq_hz"] == 420.0
