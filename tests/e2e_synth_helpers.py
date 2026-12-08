# SPDX-License-Identifier: AGPL-3.0-only
"""Deterministic runtime media, ALS, manifest, CLI, and MCP helpers for E2E tests."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import math
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfiltfilt

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(REPO_ROOT) not in sys.path:
    sys.path.append(str(REPO_ROOT))


def find_node_bin() -> str | None:
    """Resolve Node.js executable across PATH and standard macOS/mise/nvm paths."""
    found = shutil.which("node")
    if found:
        return found
    for cand in (
        Path("/opt/homebrew/bin/node"),
        Path("/usr/local/bin/node"),
        Path.home() / ".local" / "share" / "mise" / "shims" / "node",
        Path.home() / ".nvm" / "current" / "bin" / "node",
    ):
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None

CHORD_FREQS: dict[str, tuple[float, float, float]] = {
    "C maj": (261.63, 329.63, 392.00),
    "F maj": (349.23, 440.00, 523.25),
    "G maj": (392.00, 493.88, 587.33),
    "A min": (220.00, 261.63, 329.63),
    "D min": (293.66, 349.23, 440.00),
    "E min": (329.63, 392.00, 493.88),
    "Bb min": (233.08, 277.18, 349.23),
    "F# maj": (369.99, 466.16, 554.37),
    "B maj": (246.94, 311.13, 369.99),
}


def dbfs(x: np.ndarray) -> float:
    rms = float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))
    return 20.0 * math.log10(max(rms, 1e-12))


def peak_dbfs(x: np.ndarray) -> float:
    pk = float(np.max(np.abs(x))) if len(x) else 0.0
    return 20.0 * math.log10(max(pk, 1e-12))


def band_rms_db(pcm: np.ndarray, sr: int, lo_hz: float | None, hi_hz: float | None) -> float:
    mono = np.mean(pcm, axis=1) if pcm.ndim == 2 else np.asarray(pcm, dtype=np.float64)
    nyq = 0.5 * sr
    if lo_hz is not None and hi_hz is not None:
        sos = butter(3, [max(5.0, lo_hz), min(nyq * 0.95, hi_hz)], btype="bandpass", fs=sr, output="sos")
    elif lo_hz is not None:
        sos = butter(3, max(5.0, lo_hz), btype="highpass", fs=sr, output="sos")
    elif hi_hz is not None:
        sos = butter(3, min(nyq * 0.95, hi_hz), btype="lowpass", fs=sr, output="sos")
    else:
        return dbfs(mono)
    return dbfs(sosfiltfilt(sos, mono))


def synth_kick(sr: int, dur_s: float = 0.08, amp: float = 0.7) -> np.ndarray:
    n = max(1, round(sr * dur_s))
    t = np.arange(n, dtype=np.float64) / sr
    freq = 55.0 + 55.0 * np.exp(-t / 0.016)
    phase = 2.0 * math.pi * np.cumsum(freq) / sr
    env = np.exp(-t / 0.028) * np.minimum(1.0, t / 0.0015)
    return amp * env * np.sin(phase)


def synth_snare(sr: int, dur_s: float = 0.055, amp: float = 0.45, seed: int = 42) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = max(1, round(sr * dur_s))
    t = np.arange(n, dtype=np.float64) / sr
    noise = 0.7 + 0.3 * rng.uniform(-1.0, 1.0, size=n)
    return amp * np.sin(2.0 * math.pi * 1850.0 * t) * np.exp(-t / 0.016) * noise


def synth_hat(sr: int, dur_s: float = 0.035, amp: float = 0.18, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = max(1, round(sr * dur_s))
    t = np.arange(n, dtype=np.float64) / sr
    noise = rng.standard_normal(n)
    hi = min(0.45 * sr, 10500.0)
    lo = min(hi * 0.6, 5200.0)
    sos = butter(2, [lo, hi], btype="bandpass", fs=sr, output="sos")
    band = sosfiltfilt(sos, noise)
    band /= max(float(np.sqrt(np.mean(band**2))), 1e-6)
    return amp * np.exp(-t / 0.010) * np.minimum(1.0, t / 0.001) * band


def place_hit(buf: np.ndarray, hit: np.ndarray, start_frame: int, gain: float = 1.0) -> None:
    if start_frame < 0 or start_frame >= len(buf):
        return
    end = min(len(buf), start_frame + len(hit))
    buf[start_frame:end] += gain * hit[: end - start_frame]


def synth_groove(
    path: Path,
    *,
    bpm: float = 124.0,
    duration_sec: float = 20.0,
    sr: int = 48000,
    amp_kick: float = 0.68,
    amp_snare: float = 0.42,
    amp_pad: float = 0.10,
    amp_hat: float = 0.12,
    syncopated: bool = False,
    dense_break: bool = False,
    origin_offset_sec: float = 0.0,
    chord_key: str = "C maj",
    evolving_pad: bool = False,
    leading_silence_sec: float = 0.0,
    mid_drop_span: tuple[float, float] | None = None,
    outro_fade_sec: float = 0.0,
    bass_dropout_span: tuple[float, float] | None = None,
    spike_at_sec: float | None = None,
    ramp_bpm_end: float | None = None,
    jump_at_sec: float | None = None,
    jump_bpm: float | None = None,
    subtype: str = "PCM_24",
    fmt: str | None = None,
    seed: int = 42,
) -> Path:
    n = int(round(duration_sec * sr))
    t = np.arange(n, dtype=np.float64) / sr
    sig = np.zeros(n, dtype=np.float64)

    kick = synth_kick(sr, amp=amp_kick)
    snare = synth_snare(sr, amp=amp_snare, seed=seed)
    hat = synth_hat(sr, amp=amp_hat, seed=seed + 1)

    cur = origin_offset_sec
    beat = 0
    while cur + 0.05 < duration_sec:
        local_bpm = bpm
        if ramp_bpm_end is not None and duration_sec > 0:
            local_bpm = bpm + (ramp_bpm_end - bpm) * (cur / duration_sec)
        elif jump_at_sec is not None and jump_bpm is not None and cur >= jump_at_sec:
            local_bpm = jump_bpm
        period = 60.0 / local_bpm
        pos = int(round(cur * sr))
        if not syncopated or (beat % 4 in (0, 2)):
            place_hit(sig, kick, pos)
        if syncopated and (beat % 4 == 0):
            place_hit(sig, kick, int(round((cur + 0.75 * period) * sr)), 0.75)
            place_hit(sig, kick, int(round((cur + 1.50 * period) * sr)), 0.65)
        if dense_break:
            place_hit(sig, kick, int(round((cur + 0.50 * period) * sr)), 0.55)
            place_hit(sig, hat, int(round((cur + 0.25 * period) * sr)), 0.85)
            place_hit(sig, hat, int(round((cur + 0.75 * period) * sr)), 0.85)
        if beat % 2 == 1:
            place_hit(sig, snare, pos)
        place_hit(sig, hat, int(round((cur + 0.5 * period) * sr)))
        cur += period
        beat += 1

    if amp_pad > 0.0:
        freqs = CHORD_FREQS.get(chord_key, CHORD_FREQS["C maj"])
        pad = sum((amp_pad / len(freqs)) * np.sin(2.0 * math.pi * f * t) for f in freqs)
        if evolving_pad:
            mod = 0.35 + 0.65 * np.square(np.sin(math.pi * t / max(duration_sec / 3.0, 1.0)))
            pad = pad * mod + 0.08 * np.sin(2.0 * math.pi * (freqs[0] * 2.0) * t) * (
                t / max(duration_sec, 1.0)
            )
        sig += pad

    if bass_dropout_span is not None:
        s0, s1 = int(round(bass_dropout_span[0] * sr)), int(round(bass_dropout_span[1] * sr))
        s0, s1 = max(0, s0), min(n, s1)
        if s1 > s0:
            sos_hp = butter(4, 240.0, btype="highpass", fs=sr, output="sos")
            sig[s0:s1] = sosfiltfilt(sos_hp, sig[s0:s1])

    if leading_silence_sec > 0.0:
        cut = min(n, int(round(leading_silence_sec * sr)))
        sig[:cut] = 0.0

    if mid_drop_span is not None:
        d0, d1 = int(round(mid_drop_span[0] * sr)), int(round(mid_drop_span[1] * sr))
        sig[max(0, d0) : min(n, d1)] *= 0.005

    if outro_fade_sec > 0.0:
        fade_n = min(n, int(round(outro_fade_sec * sr)))
        if fade_n > 0:
            sig[-fade_n:] = 0.002 * sig[-fade_n:]

    if spike_at_sec is not None:
        idx = min(n - 1, max(0, int(round(spike_at_sec * sr))))
        sig[idx] = 0.995

    stereo = np.column_stack([sig, sig])
    stereo = np.clip(stereo, -0.999, 0.999)
    kw: dict[str, Any] = {"subtype": subtype}
    if fmt is not None:
        kw["format"] = fmt
    sf.write(str(path), stereo, sr, **kw)
    return path


def synth_vocal_stem(
    path: Path,
    *,
    duration_sec: float = 12.0,
    sr: int = 48000,
    amp: float = 0.28,
    freq_lo: float = 1550.0,
    freq_hi: float = 2350.0,
    breath_spans: list[tuple[float, float]] | None = None,
    active_spans: list[tuple[float, float]] | None = None,
    hpf_hz: float = 380.0,
    subtype: str = "PCM_16",
    fmt: str | None = None,
) -> Path:
    n = int(round(duration_sec * sr))
    t = np.arange(n, dtype=np.float64) / sr
    raw = amp * (0.6 * np.sin(2.0 * math.pi * freq_lo * t) + 0.4 * np.sin(2.0 * math.pi * freq_hi * t))
    if hpf_hz > 0.0:
        sos = butter(4, hpf_hz, btype="highpass", fs=sr, output="sos")
        raw = sosfiltfilt(sos, raw)
    if active_spans is not None:
        env = np.zeros(n, dtype=np.float64)
        for s0, s1 in active_spans:
            env[max(0, int(round(s0 * sr))) : min(n, int(round(s1 * sr)))] = 1.0
        if breath_spans:
            for b0, b1 in breath_spans:
                env[max(0, int(round(b0 * sr))) : min(n, int(round(b1 * sr)))] = 0.015
        raw *= env
    elif breath_spans:
        for b0, b1 in breath_spans:
            raw[max(0, int(round(b0 * sr))) : min(n, int(round(b1 * sr)))] *= 0.015
    stereo = np.column_stack([raw, raw])
    kw: dict[str, Any] = {"subtype": subtype}
    if fmt is not None:
        kw["format"] = fmt
    sf.write(str(path), np.clip(stereo, -0.98, 0.98), sr, **kw)
    return path


def synth_smf(notes: list[tuple[int, int, int, int]] | None = None, ppq: int = 480) -> bytes:
    """Pack a tiny single-track SMF MIDI fixture via struct."""
    notes = notes or [(0, 60, 100, 480), (480, 64, 96, 480), (960, 67, 92, 480)]
    events: list[tuple[int, bytes]] = []
    for tick, pitch, vel, dur in notes:
        events.append((tick, bytes([0x90, pitch & 0x7F, vel & 0x7F])))
        events.append((tick + dur, bytes([0x80, pitch & 0x7F, 0])))
    events.sort(key=lambda item: item[0])
    track_bytes = bytearray()
    last_tick = 0
    for tick, msg in events:
        delta = max(0, tick - last_tick)
        last_tick = tick
        vlq = []
        val = delta
        vlq.append(val & 0x7F)
        val >>= 7
        while val:
            vlq.append((val & 0x7F) | 0x80)
            val >>= 7
        track_bytes.extend(reversed(vlq))
        track_bytes.extend(msg)
    track_bytes.extend(b"\x00\xff\x2f\x00")
    header = b"MThd" + struct.pack(">IHHH", 6, 0, 1, ppq)
    chunk = b"MTrk" + struct.pack(">I", len(track_bytes)) + bytes(track_bytes)
    return header + chunk


def _empty_audio_track_xml(track_id: int, name: str, base: int) -> str:
    return f"""
      <AudioTrack Id="{track_id}">
        <Name><EffectiveName Value="{name}" /><UserName Value="{name}" /></Name>
        <AutomationEnvelopes><Envelopes /></AutomationEnvelopes>
        <DeviceChain>
          <Mixer>
            <Volume><Manual Value="0.85" /><AutomationTarget Id="{base + 1}" /></Volume>
            <Sends>
              <TrackSendHolder Id="0">
                <Send><Manual Value="0" /><AutomationTarget Id="{base + 2}" /></Send>
              </TrackSendHolder>
              <TrackSendHolder Id="1">
                <Send><Manual Value="0" /><AutomationTarget Id="{base + 3}" /></Send>
              </TrackSendHolder>
            </Sends>
          </Mixer>
          <DeviceChain>
            <Devices>
              <Eq8 Id="{base + 10}">
                <Bands.0><ParameterA><Freq>
                  <Manual Value="32" /><AutomationTarget Id="{base + 11}" />
                </Freq></ParameterA></Bands.0>
                <Bands.2><ParameterA><Gain>
                  <Manual Value="0" /><AutomationTarget Id="{base + 12}" />
                </Gain></ParameterA></Bands.2>
                <Bands.3><ParameterA><Gain>
                  <Manual Value="0" /><AutomationTarget Id="{base + 13}" />
                </Gain></ParameterA></Bands.3>
                <Bands.7><ParameterA><Freq>
                  <Manual Value="19000" /><AutomationTarget Id="{base + 14}" />
                </Freq></ParameterA></Bands.7>
              </Eq8>
              <StereoGain Id="{base + 20}">
                <BassMono><Manual Value="false" /><AutomationTarget Id="{base + 21}" /></BassMono>
                <BassMonoFrequency>
                  <Manual Value="120" /><AutomationTarget Id="{base + 22}" />
                </BassMonoFrequency>
              </StereoGain>
            </Devices>
          </DeviceChain>
          <MainSequencer><Sample><ArrangerAutomation><Events /></ArrangerAutomation></Sample></MainSequencer>
        </DeviceChain>
      </AudioTrack>"""


def write_minimal_template_als(path: Path, *, include_returns: bool = True) -> Path:
    """Write a minimal valid gzipped Ableton Live XML template with Deck A/B/Aux/Vocals & Returns."""
    extra_tracks_xml = _empty_audio_track_xml(50, "Aux", 500) + _empty_audio_track_xml(60, "Vocals", 600)
    returns_xml = ""
    if include_returns:
        returns_xml = """
      <ReturnTrack Id="30">
        <Name><EffectiveName Value="A-Reverb" /><UserName Value="A-Reverb" /></Name>
        <AutomationEnvelopes><Envelopes /></AutomationEnvelopes>
        <DeviceChain>
          <Mixer><Volume><Manual Value="0.85" /><AutomationTarget Id="301" /></Volume></Mixer>
          <DeviceChain><Devices>
            <Reverb Id="310">
              <PreDelay><Manual Value="12.0" /><AutomationTarget Id="311" /></PreDelay>
              <DecayTime><Manual Value="1500.0" /><AutomationTarget Id="312" /></DecayTime>
              <MixDirect><Manual Value="0.0" /><AutomationTarget Id="313" /></MixDirect>
              <MixDiffuse><Manual Value="1.0" /><AutomationTarget Id="314" /></MixDiffuse>
            </Reverb>
          </Devices></DeviceChain>
        </DeviceChain>
      </ReturnTrack>
      <ReturnTrack Id="40">
        <Name><EffectiveName Value="B-Delay" /><UserName Value="B-Delay" /></Name>
        <AutomationEnvelopes><Envelopes /></AutomationEnvelopes>
        <DeviceChain>
          <Mixer><Volume><Manual Value="0.85" /><AutomationTarget Id="401" /></Volume></Mixer>
          <DeviceChain><Devices>
            <Delay Id="410">
              <DelayLine_PingPong><Manual Value="true" /><AutomationTarget Id="411" /></DelayLine_PingPong>
              <Feedback><Manual Value="0.32" /><AutomationTarget Id="412" /></Feedback>
              <DryWet><Manual Value="1.0" /><AutomationTarget Id="413" /></DryWet>
            </Delay>
          </Devices></DeviceChain>
        </DeviceChain>
      </ReturnTrack>"""

    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Ableton MajorVersion="5" MinorVersion="12.0_12049" SchemaChangeCount="1" Creator="Ableton Live 12.4.6">
  <LiveSet>
    <MainTrack>
      <DeviceChain>
        <Mixer>
          <Tempo><Manual Value="124" /><AutomationTarget Id="1" /></Tempo>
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
            <Sends>
              <TrackSendHolder Id="0">
                <Send><Manual Value="0" /><AutomationTarget Id="102" /></Send>
              </TrackSendHolder>
              <TrackSendHolder Id="1">
                <Send><Manual Value="0" /><AutomationTarget Id="103" /></Send>
              </TrackSendHolder>
            </Sends>
          </Mixer>
          <DeviceChain>
            <Devices>
              <Eq8 Id="110">
                <Bands.0><ParameterA><Freq>
                  <Manual Value="32" /><AutomationTarget Id="111" />
                </Freq></ParameterA></Bands.0>
                <Bands.2><ParameterA><Gain>
                  <Manual Value="0" /><AutomationTarget Id="112" />
                </Gain></ParameterA></Bands.2>
                <Bands.3><ParameterA><Gain>
                  <Manual Value="0" /><AutomationTarget Id="113" />
                </Gain></ParameterA></Bands.3>
                <Bands.7><ParameterA><Freq>
                  <Manual Value="19000" /><AutomationTarget Id="114" />
                </Freq></ParameterA></Bands.7>
              </Eq8>
              <StereoGain Id="120">
                <BassMono><Manual Value="false" /><AutomationTarget Id="121" /></BassMono>
                <BassMonoFrequency><Manual Value="120" /><AutomationTarget Id="122" /></BassMonoFrequency>
              </StereoGain>
            </Devices>
          </DeviceChain>
          <MainSequencer><Sample><ArrangerAutomation><Events>
            <AudioClip Id="1" Time="0">
              <CurrentStart Value="0" /><CurrentEnd Value="16" />
              <Loop>
                <LoopStart Value="0" /><LoopEnd Value="16" /><StartRelative Value="0" />
                <LoopOn Value="false" /><OutMarker Value="16" />
                <HiddenLoopStart Value="0" /><HiddenLoopEnd Value="16" />
              </Loop>
              <Name Value="Template" /><IsWarped Value="true" />
              <WarpMode Value="0" /><SampleVolume Value="0.85" />
              <SampleRef>
                <FileRef>
                  <RelativePathType Value="1" />
                  <RelativePath Value="Samples/Imported/stale.wav" />
                  <Path Value="/stale/machine/path/stale.wav" />
                  <OriginalFileSize Value="0" />
                </FileRef>
                <DefaultDuration Value="48000" /><DefaultSampleRate Value="48000" />
              </SampleRef>
              <WarpMarkers>
                <WarpMarker Id="0" SecTime="0" BeatTime="0" />
                <WarpMarker Id="1" SecTime="8" BeatTime="16" />
              </WarpMarkers>
            </AudioClip>
          </Events></ArrangerAutomation></Sample></MainSequencer>
        </DeviceChain>
      </AudioTrack>
      <AudioTrack Id="20">
        <Name><EffectiveName Value="Deck B" /><UserName Value="Deck B" /></Name>
        <AutomationEnvelopes><Envelopes /></AutomationEnvelopes>
        <DeviceChain>
          <Mixer>
            <Volume><Manual Value="0.85" /><AutomationTarget Id="201" /></Volume>
            <Sends>
              <TrackSendHolder Id="0">
                <Send><Manual Value="0" /><AutomationTarget Id="202" /></Send>
              </TrackSendHolder>
              <TrackSendHolder Id="1">
                <Send><Manual Value="0" /><AutomationTarget Id="203" /></Send>
              </TrackSendHolder>
            </Sends>
          </Mixer>
          <DeviceChain>
            <Devices>
              <Eq8 Id="210">
                <Bands.0><ParameterA><Freq>
                  <Manual Value="32" /><AutomationTarget Id="211" />
                </Freq></ParameterA></Bands.0>
                <Bands.2><ParameterA><Gain>
                  <Manual Value="0" /><AutomationTarget Id="212" />
                </Gain></ParameterA></Bands.2>
                <Bands.3><ParameterA><Gain>
                  <Manual Value="0" /><AutomationTarget Id="213" />
                </Gain></ParameterA></Bands.3>
                <Bands.7><ParameterA><Freq>
                  <Manual Value="19000" /><AutomationTarget Id="214" />
                </Freq></ParameterA></Bands.7>
              </Eq8>
              <StereoGain Id="220">
                <BassMono><Manual Value="false" /><AutomationTarget Id="221" /></BassMono>
                <BassMonoFrequency><Manual Value="120" /><AutomationTarget Id="222" /></BassMonoFrequency>
              </StereoGain>
            </Devices>
          </DeviceChain>
          <MainSequencer><Sample><ArrangerAutomation><Events /></ArrangerAutomation></Sample></MainSequencer>
        </DeviceChain>
      </AudioTrack>{extra_tracks_xml}{returns_xml}
    </Tracks>
  </LiveSet>
</Ableton>
"""
    with gzip.open(path, "wb") as gz:
        gz.write(xml.encode("utf-8"))
    return path


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_handoff_manifest(
    folder: Path,
    name: str,
    deck_arrays: dict[str, np.ndarray],
    cues: list[dict[str, Any]],
    *,
    sr: int = 48000,
    clock_id: str | None = None,
    rendition: str | None = None,
) -> Path:
    cid = clock_id or f"clk-{name}"
    rend = rendition or f"rend-{name}"
    mix = np.sum(list(deck_arrays.values()), axis=0)
    peak = max(float(np.max(np.abs(mix))), 1e-6)
    scale = 0.85 / peak if peak > 0.85 else 1.0
    mix = mix * scale

    mix_path = folder / f"{name}_mix.flac"
    sf.write(str(mix_path), np.stack([mix, mix], axis=1), sr, format="FLAC", subtype="PCM_16")
    mix_sha = sha256_file(mix_path)
    decks = []
    for deck_id, arr in deck_arrays.items():
        p = folder / f"{name}_{deck_id}.flac"
        sf.write(str(p), np.stack([arr * scale, arr * scale], axis=1), sr, format="FLAC", subtype="PCM_16")
        decks.append(
            {
                "id": deck_id,
                "path": p.name,
                "sha256": sha256_file(p),
                "clock_id": cid,
                "rendition": rend,
                "origin_frame": 0,
            }
        )
    manifest = {
        "schema": "pocket.aural-handoff-manifest/v1",
        "clock_id": cid,
        "sample_rate": sr,
        "rendition": rend,
        "alignment_producer": "synthetic-e2e/1",
        "deck_gain_basis": "common_print_gain",
        "master": {
            "id": "mix",
            "path": mix_path.name,
            "sha256": mix_sha,
            "clock_id": cid,
            "rendition": rend,
            "origin_frame": 0,
        },
        "decks": decks,
        "cues": cues,
    }
    mpath = folder / f"{name}_manifest.json"
    mpath.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return mpath


def run_cli_raw(*args: Any, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(SRC_DIR)}
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "pocket_music.cli", *[str(a) for a in args]],
        env=env,
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )


def run_cli(
    tmp_path: Path,
    command: str,
    spec: dict[str, Any],
    *,
    output: Path | None = None,
    error_format: str | None = None,
    tag: str = "spec",
) -> subprocess.CompletedProcess[str]:
    spec_path = tmp_path / f"{command}_{tag}.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    args: list[str] = []
    if error_format is not None:
        args.extend(["--error-format", error_format])
    args.extend([command, "--spec", str(spec_path)])
    if output is not None:
        args.extend(["--output", str(output)])
    return run_cli_raw(*args)


def call_mcp_tool(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    error_format: str | None = None,
) -> tuple[bool, Any]:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def _run() -> tuple[bool, Any]:
        env = {**os.environ, "PYTHONPATH": str(SRC_DIR)}
        if error_format is not None:
            env["POCKET_ERROR_FORMAT"] = error_format
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "pocket_music.mcp_server"],
            env=env,
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(tool_name, arguments)
                text = next(block.text for block in result.content if block.type == "text")
                try:
                    payload = json.loads(text)
                except Exception:
                    payload = text
                return bool(result.isError), payload

    return asyncio.run(asyncio.wait_for(_run(), timeout=45))


def list_mcp_tools() -> list[Any]:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def _run() -> list[Any]:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "pocket_music.mcp_server"],
            env={**os.environ, "PYTHONPATH": str(SRC_DIR)},
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return (await session.list_tools()).tools

    return asyncio.run(asyncio.wait_for(_run(), timeout=45))


def write_fake_sam_runner(path: Path, *, mode: str = "mid_side") -> Path:
    """Write a stdlib-only SAM runner script supporting ok/mid_side or sigtrap crash modes."""
    if mode == "sigtrap":
        code = "import os, signal, sys\nos.kill(os.getpid(), signal.SIGTRAP)\n"
    else:
        code = (
            "import json, sys, wave\n"
            "from pathlib import Path\n"
            "req = json.loads(Path(sys.argv[1]).read_text())\n"
            "dev = 'metal' if req.get('device') == 'metal' else 'cpu'\n"
            "if req['mode'] == 'inspect':\n"
            "    out = {'status': 'ok', 'profile': {'backend': 'synthetic_custom_sam', 'device_used': dev}}\n"
            "else:\n"
            "    with wave.open(req['input_wav_path'], 'rb') as wf:\n"
            "        nch, sw = wf.getnchannels(), wf.getsampwidth()\n"
            "        sr, nf = wf.getframerate(), wf.getnframes()\n"
            "        raw = wf.readframes(nf)\n"
            "    t_bytes, r_bytes = bytearray(), bytearray()\n"
            "    step = nch * sw\n"
            "    for i in range(0, len(raw), step):\n"
            "        l = int.from_bytes(raw[i:i+sw], 'little', signed=True)\n"
            "        r = int.from_bytes(raw[i+sw:i+2*sw], 'little', signed=True) if nch > 1 else l\n"
            "        m = (l + r) // 2\n"
            "        s = (l - r) // 2\n"
            "        t_bytes += m.to_bytes(sw, 'little', signed=True) * 2\n"
            "        s_b = s.to_bytes(sw, 'little', signed=True)\n"
            "        ns_b = (-s).to_bytes(sw, 'little', signed=True)\n"
            "        r_bytes += s_b + ns_b\n"
            "    for p, data in ((req['target_wav_path'], t_bytes), (req['residual_wav_path'], r_bytes)):\n"
            "        with wave.open(p, 'wb') as wf:\n"
            "            wf.setnchannels(2); wf.setsampwidth(sw); wf.setframerate(sr); wf.writeframes(data)\n"
            "    out = {\n"
            "        'status': 'ok',\n"
            "        'backend': 'synthetic_custom_sam',\n"
            "        'device_used': dev,\n"
            "        'output_sample_rate': sr,\n"
            "    }\n"
            "Path(sys.argv[2]).write_text(json.dumps(out))\n"
        )
    path.write_text(code, encoding="utf-8")
    return path
