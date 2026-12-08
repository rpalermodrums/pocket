# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for 3-deck aux_clips render parity in set_build_als & set_audition.

Verifies:
1. unwarped=True aux_clips write IsWarped="false" in ALS, preserve exact 1.000x pitch
   across massive master tempo jumps (e.g. 120 -> 170 BPM), and do not raise false loop
   refusal when real elapsed duration fits inside source audio.
2. Warped aux_clips (unwarped=False) decode pitch-locked across tempo curves instead of
   chipmunking under variable-rate resampling.
3. lpf_hz, lpf_cuts, and hpf_cuts on aux_clips persist in the manifest and attenuate the
   corresponding bands in render_full_set.
4. reverb_throw / delay_throw on aux_clips produce audible wet tails past clip end and emit
   aux_send_throw entries in dub_fx_events.
5. duck_main_mids_db on aux_clips carves overlapping main-deck midrange energy in
   render_full_set (matching the Ableton Live EQ8 automation written by set_build_als).
"""
from __future__ import annotations

import gzip
import json
import math
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfilt

from pocket_music.set_audition import _render_full_set_print
from pocket_music.set_build_als import set_build_als
from tests.e2e_synth_helpers import write_minimal_template_als


def _write_tone_wav(
    path: Path,
    *,
    freqs_hz: list[tuple[float, float]],
    duration_s: float = 24.0,
    sr: int = 24000,
) -> Path:
    n = round(duration_s * sr)
    t = np.arange(n, dtype=np.float64) / float(sr)
    sig = np.zeros(n, dtype=np.float64)
    for freq, amp in freqs_hz:
        sig += float(amp) * np.sin(2.0 * np.pi * float(freq) * t)
    stereo = np.column_stack([sig, sig])
    sf.write(str(path), np.clip(stereo, -0.95, 0.95), sr, subtype="PCM_24")
    return path


def _write_silence_wav(path: Path, *, duration_s: float = 24.0, sr: int = 24000) -> Path:
    n = round(duration_s * sr)
    sf.write(str(path), np.zeros((n, 2), dtype=np.float64), sr, subtype="PCM_24")
    return path


def _dominant_freq_hz(mono: np.ndarray, sr: int) -> float:
    win = np.hanning(len(mono))
    spec = np.abs(np.fft.rfft(mono * win))
    freqs = np.fft.rfftfreq(len(mono), d=1.0 / sr)
    idx = int(np.argmax(spec[1:]) + 1)
    return float(freqs[idx])


def _band_rms(mono: np.ndarray, sr: int, lo_hz: float, hi_hz: float) -> float:
    sos = butter(4, [lo_hz, hi_hz], btype="bandpass", fs=sr, output="sos")
    filt = sosfilt(sos, mono)
    return float(np.sqrt(np.mean(filt * filt) + 1e-24))


def test_unwarped_aux_clip_preserves_exact_pitch_across_tempo_jump(tmp_path: Path):
    """An unwarped 3rd-deck ambient bridge holds 440.0 Hz across a 120 -> 170 BPM master jump."""
    sr = 24000
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    silent_a = _write_silence_wav(tmp_path / "silent_a.wav", duration_s=30.0, sr=sr)
    silent_b = _write_silence_wav(tmp_path / "silent_b.wav", duration_s=30.0, sr=sr)
    # 12s ambient tone at 440 Hz; 24 beats across 120->170 BPM lasts ~10.1s (< 12s),
    # whereas beat-warped at 90 BPM would demand 16.0s and falsely fail loop guard!
    aux_tone = _write_tone_wav(tmp_path / "aux_440.wav", freqs_hz=[(440.0, 0.55)], duration_s=12.0, sr=sr)

    slots = [
        {
            "deck": "A",
            "label": "Deck A 120",
            "source_path": str(silent_a),
            "source_start_sec": 0.0,
            "native_bpm": 120.0,
            "duration_beats": 32.0,
            "overlap_from_prev": 0.0,
            "transition_mode": "chapter_breath",
        },
        {
            "deck": "B",
            "label": "Deck B 170",
            "source_path": str(silent_b),
            "source_start_sec": 0.0,
            "native_bpm": 170.0,
            "duration_beats": 32.0,
            "overlap_from_prev": 0.0,
            "transition_mode": "chapter_breath",
        },
    ]
    tempo_curve = [[0.0, 120.0], [31.999, 120.0], [32.0, 170.0], [64.0, 170.0]]
    aux_clips = [
        {
            "lane": "aux",
            "label": "Ambient Cello Bridge",
            "source_path": str(aux_tone),
            "arr_start_beat": 20.0,
            "duration_beats": 24.0,
            "source_start_sec": 0.0,
            "native_bpm": 90.0,
            "unwarped": True,
            "allow_loop": False,
            "volume_linear": 0.9,
            "gain_linear": 0.9,
            "fade_in_beats": 2.0,
            "fade_out_beats": 2.0,
        }
    ]

    res = set_build_als(
        template_als_path=str(tpl),
        slots=slots,
        aux_clips=aux_clips,
        tempo_bpm=120.0,
        tempo_curve=tempo_curve,
        metric_mod_indices=[1],
        output_dir=str(tmp_path / "build"),
        project_name="UnwarpedAuxTest",
        multi_warp=False,
        strict_energy_floor=False,
    )

    manifest_path = Path(res["als_path"]).parent / "build_manifest.json"
    manifest = json.loads(manifest_path.read_text())
    assert manifest["aux_clips"][0]["unwarped"] is True

    # Verify ALS XML marks the 3rd-deck AudioClip with IsWarped="false"
    with gzip.open(res["als_path"], "rb") as gz:
        root = ET.fromstring(gz.read())
    aux_track = root.findall(".//Tracks/AudioTrack")[2]
    aux_clip_el = aux_track.find(".//AudioClip")
    assert aux_clip_el is not None
    assert aux_clip_el.find("./IsWarped").attrib["Value"] == "false"

    # Render full set and confirm 440 Hz stays rock-solid on BOTH sides of the 120->170 jump
    render_info = _render_full_set_print(
        manifest, manifest_path.parent, tmp_path / "render", sample_rate=sr, dsp_profile="catmull_rom_cubic/v1"
    )
    pcm, r_sr = sf.read(render_info["full_set_render_path"], dtype="float64", always_2d=True)
    mono = pcm[:, 0]
    # Beat 20 @ 120 BPM = 10.0s; jump at beat 32 = 16.0s; beat 44 @ 170 BPM = 16.0 + 12*(60/170) = 20.235s
    f_before = _dominant_freq_hz(mono[round(12.0 * r_sr) : round(15.0 * r_sr)], r_sr)
    f_after = _dominant_freq_hz(mono[round(16.5 * r_sr) : round(19.0 * r_sr)], r_sr)
    cents_before = abs(1200.0 * math.log2(f_before / 440.0))
    cents_after = abs(1200.0 * math.log2(f_after / 440.0))
    assert cents_before < 5.0, f"Expected 440 Hz before jump, got {f_before:.2f} Hz ({cents_before:.1f}c)"
    assert cents_after < 5.0, f"Expected 440 Hz after 170 BPM jump, got {f_after:.2f} Hz ({cents_after:.1f}c)"


def test_aux_clip_filters_send_throws_and_main_mid_ducking_parity(tmp_path: Path):
    """Aux lpf_hz/hpf_cuts/reverb_throw/delay_throw and duck_main_mids_db take effect in full-set renders."""
    sr = 24000
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    # Main deck carries strong 1200 Hz midrange tone so we can measure duck_main_mids_db cleanly
    main_mid = _write_tone_wav(
        tmp_path / "main_mid.wav", freqs_hz=[(120.0, 0.25), (1200.0, 0.55)], duration_s=30.0, sr=sr
    )
    # Aux clip carries low (100 Hz), mid (800 Hz), and high (6000 Hz) tones
    aux_multi = _write_tone_wav(
        tmp_path / "aux_multi.wav",
        freqs_hz=[(100.0, 0.45), (800.0, 0.45), (6000.0, 0.45)],
        duration_s=20.0,
        sr=sr,
    )
    silent_main = _write_silence_wav(tmp_path / "silent_main.wav", duration_s=30.0, sr=sr)

    # Part A: Aux filter + send throw verification (silent main deck so aux spectrum & wet tail are isolated)
    res_fx = set_build_als(
        template_als_path=str(tpl),
        slots=[
            {
                "deck": "A",
                "label": "Silent Bed",
                "source_path": str(silent_main),
                "source_start_sec": 0.0,
                "native_bpm": 120.0,
                "duration_beats": 48.0,
                "overlap_from_prev": 0.0,
            }
        ],
        aux_clips=[
            {
                "lane": "aux",
                "label": "Sculpted Dub Aux",
                "source_path": str(aux_multi),
                "arr_start_beat": 4.0,
                "duration_beats": 16.0,
                "source_start_sec": 0.0,
                "native_bpm": 120.0,
                "unwarped": True,
                "volume_linear": 0.9,
                "gain_linear": 0.9,
                "hpf_hz": 300.0,
                "lpf_hz": 2000.0,
                "hpf_cuts": [{"rel_start_beat": 0.0, "rel_end_beat": 16.0, "freq_hz": 350.0}],
                "lpf_cuts": [{"rel_start_beat": 0.0, "rel_end_beat": 16.0, "freq_hz": 1800.0}],
                "reverb_throw": {"rel_start_beat": 12.0, "rel_end_beat": 16.0, "level": 0.45},
                "delay_throw": {"rel_start_beat": 12.0, "rel_end_beat": 16.0, "level": 0.45},
            }
        ],
        tempo_bpm=120.0,
        output_dir=str(tmp_path / "build_fx"),
        project_name="AuxFxParity",
        multi_warp=False,
        strict_energy_floor=False,
    )
    m_fx_path = Path(res_fx["als_path"]).parent / "build_manifest.json"
    m_fx = json.loads(m_fx_path.read_text())
    assert m_fx["aux_clips"][0]["lpf_hz"] == 2000.0
    assert len(m_fx["aux_clips"][0]["hpf_cuts"]) == 1

    r_fx = _render_full_set_print(m_fx, m_fx_path.parent, tmp_path / "render_fx", sample_rate=sr)
    assert any(ev.get("kind") == "aux_send_throw" for ev in r_fx["dub_fx_events"])

    pcm_fx, _ = sf.read(r_fx["full_set_render_path"], dtype="float64", always_2d=True)
    mono_fx = pcm_fx[:, 0]
    # Active aux window: beats 4..20 @ 120 BPM = 2.0s..10.0s
    body = mono_fx[round(4.0 * sr) : round(8.0 * sr)]
    rms_low = _band_rms(body, sr, 60.0, 160.0)
    rms_mid = _band_rms(body, sr, 600.0, 1100.0)
    rms_hi = _band_rms(body, sr, 4500.0, 8000.0)
    assert rms_mid > rms_low * 6.0, f"HPF failed to attenuate 100 Hz (mid={rms_mid:.4f}, low={rms_low:.4f})"
    assert rms_mid > rms_hi * 6.0, f"LPF failed to attenuate 6000 Hz (mid={rms_mid:.4f}, hi={rms_hi:.4f})"

    # Post-clip wet tail window: beats 21..26 = 10.5s..13.0s (dry aux ended at 10.0s!)
    tail = mono_fx[round(10.5 * sr) : round(13.0 * sr)]
    tail_rms_db = 20.0 * math.log10(float(np.sqrt(np.mean(tail * tail) + 1e-24)))
    assert tail_rms_db > -45.0, f"Expected audible reverb/delay tail past clip end, got {tail_rms_db:.1f} dBFS"

    # Part B: duck_main_mids_db carves main-deck 1200 Hz midrange during overlap
    def _build_and_measure_main_mid(duck_db: float | None, tag: str) -> float:
        res_d = set_build_als(
            template_als_path=str(tpl),
            slots=[
                {
                    "deck": "A",
                    "label": "Main Mid",
                    "source_path": str(main_mid),
                    "source_start_sec": 0.0,
                    "native_bpm": 120.0,
                    "duration_beats": 32.0,
                    "overlap_from_prev": 0.0,
                }
            ],
            aux_clips=[
                {
                    "lane": "aux",
                    "label": "Silent Ducker",
                    "source_path": str(silent_main),
                    "arr_start_beat": 8.0,
                    "duration_beats": 16.0,
                    "source_start_sec": 0.0,
                    "native_bpm": 120.0,
                    "unwarped": True,
                    **({"duck_main_mids_db": duck_db} if duck_db is not None else {}),
                }
            ],
            tempo_bpm=120.0,
            output_dir=str(tmp_path / f"build_{tag}"),
            project_name=f"Duck_{tag}",
            multi_warp=False,
            strict_energy_floor=False,
        )
        mp = Path(res_d["als_path"]).parent / "build_manifest.json"
        m = json.loads(mp.read_text())
        rd = _render_full_set_print(m, mp.parent, tmp_path / f"render_{tag}", sample_rate=sr)
        p, _ = sf.read(rd["full_set_render_path"], dtype="float64", always_2d=True)
        # Beats 10..20 @ 120 BPM = 5.0s..10.0s (inside ducking window beats 8..24)
        seg = p[round(5.0 * sr) : round(10.0 * sr), 0]
        return _band_rms(seg, sr, 900.0, 1600.0)

    rms_no_duck = _build_and_measure_main_mid(None, "noduck")
    rms_ducked = _build_and_measure_main_mid(-12.0, "duck12")
    reduction_db = 20.0 * math.log10((rms_ducked + 1e-12) / (rms_no_duck + 1e-12))
    assert reduction_db < -6.0, f"Expected >= 6 dB mid reduction from duck_main_mids_db=-12, got {reduction_db:.2f} dB"


def test_warped_aux_clip_preserves_pitch_across_tempo_curve(tmp_path: Path):
    """A warped aux_clip (unwarped=False) stays pitch-locked across a 120 -> 144 BPM tempo ramp."""
    sr = 24000
    tpl = write_minimal_template_als(tmp_path / "tpl.als")
    silent = _write_silence_wav(tmp_path / "silent.wav", duration_s=30.0, sr=sr)
    aux_tone = _write_tone_wav(tmp_path / "aux_523.wav", freqs_hz=[(523.25, 0.55)], duration_s=24.0, sr=sr)

    res = set_build_als(
        template_als_path=str(tpl),
        slots=[
            {
                "deck": "A",
                "label": "Silent Ramp",
                "source_path": str(silent),
                "source_start_sec": 0.0,
                "native_bpm": 120.0,
                "duration_beats": 48.0,
                "overlap_from_prev": 0.0,
            }
        ],
        aux_clips=[
            {
                "lane": "aux",
                "label": "Warped Pitch-Locked Layer",
                "source_path": str(aux_tone),
                "arr_start_beat": 8.0,
                "duration_beats": 32.0,
                "source_start_sec": 0.0,
                "native_bpm": 120.0,
                "unwarped": False,
                "volume_linear": 0.9,
                "gain_linear": 0.9,
            }
        ],
        tempo_bpm=120.0,
        tempo_curve=[[0.0, 120.0], [16.0, 120.0], [32.0, 144.0], [48.0, 144.0]],
        output_dir=str(tmp_path / "build_warped_aux"),
        project_name="WarpedAuxPitchLock",
        multi_warp=False,
        strict_energy_floor=False,
    )
    mp = Path(res["als_path"]).parent / "build_manifest.json"
    m = json.loads(mp.read_text())
    r = _render_full_set_print(
        m, mp.parent, tmp_path / "render_warped_aux", sample_rate=sr, dsp_profile="librubberband_mixed_formant/v1"
    )
    pcm, r_sr = sf.read(r["full_set_render_path"], dtype="float64", always_2d=True)
    # After beat 32 the master tempo is 144 BPM (+315.6 cents varispeed if un-pitch-locked!)
    # Beats 0..16 @ 120 = 8.0s; beats 16..32 ramp 120->144 ≈ 7.29s => beat 32 ≈ 15.29s; beat 40 ≈ 18.62s
    seg_fast = pcm[round(16.0 * r_sr) : round(18.0 * r_sr), 0]
    f_fast = _dominant_freq_hz(seg_fast, r_sr)
    cents_err = abs(1200.0 * math.log2(f_fast / 523.25))
    assert cents_err < 25.0, f"Warped aux drifted to {f_fast:.2f} Hz ({cents_err:.1f}c) instead of pitch-locked 523.25 Hz"

