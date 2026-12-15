# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic-fixture tests for Priorities 1 (harmony.chroma), 2 (expanded rhythm.phrase), and 5 (set audition loop)."""

from __future__ import annotations

import gzip
import json
import math
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

from pocket_music import (
    aural_build,
    aural_harmonic_compatibility,
    aural_query,
    aural_validate,
    capabilities_list,
    set_audition_plan,
    set_audition_review,
    set_build_als,
)
from pocket_music.aural_drum_grid import PHRASE_LAYER
from pocket_music.aural_harmony import (
    CHROMA_LAYER,
    CHROMA_PROFILE_PRODUCER,
    classify_harmonic_relation,
)


def _midi_to_hz(midi: int) -> float:
    return 440.0 * (2.0 ** ((midi - 69) / 12.0))


def _make_tonal_groove_wav(
    path: Path,
    *,
    chord_midis: list[int],
    bpm: float = 120.0,
    duration_sec: float = 20.0,
    sr: int = 24000,
    kick_offset_sec: float = 0.0,
    crash_on_bar1: bool = False,
    mid_high_entry_bar: int | None = None,
    dropout_bars: tuple[int, int] | None = None,
) -> Path:
    n = int(round(duration_sec * sr))
    t = np.arange(n, dtype=np.float64) / sr
    sig = np.zeros((n, 2), dtype=np.float64)

    # Tonal chord pad (fundamental + gentle 2nd harmonic) for clean chroma detection.
    pad = np.zeros(n, dtype=np.float64)
    for m in chord_midis:
        f = _midi_to_hz(m)
        pad += 0.12 * np.sin(2.0 * math.pi * f * t) + 0.04 * np.sin(2.0 * math.pi * 2.0 * f * t)

    if mid_high_entry_bar is not None:
        bar_sec = 4.0 * (60.0 / bpm)
        entry_sec = 0.25 + mid_high_entry_bar * bar_sec + kick_offset_sec
        entry_idx = int(round(entry_sec * sr))
        bright = 0.24 * np.sin(2.0 * math.pi * 1760.0 * t) + 0.18 * np.sin(2.0 * math.pi * 2637.0 * t)
        pad[entry_idx:] += bright[entry_idx:]

    sig[:, 0] += pad
    sig[:, 1] += pad

    # Synthetic kick, snare backbeat (beats 2 & 4), and optional Beat-1 high-band crash.
    k_len = int(round(0.08 * sr))
    kt = np.arange(k_len) / sr
    kick = 0.72 * np.sin(2.0 * math.pi * 65.0 * kt) * np.exp(-kt / 0.025)

    s_len = int(round(0.05 * sr))
    st = np.arange(s_len) / sr
    rng = np.random.default_rng(123)
    snare = 0.35 * (np.sin(2.0 * math.pi * 1900.0 * st) + 0.4 * rng.standard_normal(s_len)) * np.exp(-st / 0.014)

    c_len = int(round(0.12 * sr))
    ct = np.arange(c_len) / sr
    crash = 0.32 * np.sin(2.0 * math.pi * 6500.0 * ct) * np.exp(-ct / 0.04)

    period = 60.0 / bpm
    beat_idx = 0
    while True:
        bt = 0.25 + beat_idx * period + kick_offset_sec
        if bt >= duration_sec - 0.15:
            break
        bar = beat_idx // 4
        in_dropout = dropout_bars is not None and dropout_bars[0] <= bar < dropout_bars[1]
        pos = int(round(bt * sr))
        if 0 <= pos and pos + k_len < n and not in_dropout:
            sig[pos : pos + k_len, 0] += kick
            sig[pos : pos + k_len, 1] += kick
        if beat_idx % 4 in (1, 3) and 0 <= pos and pos + s_len < n:
            sig[pos : pos + s_len, 0] += snare
            sig[pos : pos + s_len, 1] += snare
        if crash_on_bar1 and beat_idx % 4 == 0 and 0 <= pos and pos + c_len < n:
            sig[pos : pos + c_len, 0] += crash
            sig[pos : pos + c_len, 1] += crash
        beat_idx += 1

    peak = float(np.max(np.abs(sig)))
    if peak > 0.95:
        sig *= 0.95 / peak
    sf.write(str(path), sig, sr, subtype="PCM_24")
    return path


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


def test_priority1_harmony_chroma_in_dj_prep_and_classifier():
    # Unit-verify all universal harmonic tension classes.
    assert classify_harmonic_relation("D min", "F maj")["relation"] == "lock"
    assert classify_harmonic_relation("A min", "E min")["relation"] == "dominant_subdominant"
    assert classify_harmonic_relation("E min", "E maj")["relation"] == "parallel_split_third"
    assert classify_harmonic_relation("E min", "F# min")["relation"] == "whole_step_modal"
    assert classify_harmonic_relation("E min", "Bb min")["relation"] == "tritone_monk_tension"
    assert classify_harmonic_relation("E min", "F min")["relation"] == "semitone_clash"
    assert classify_harmonic_relation("E min", "F min")["friction_level"] == "high_friction"
    assert classify_harmonic_relation("C maj", "E maj")["relation"] == "distant_chromatic"

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        # A minor (A3=57, C4=60, E4=64) vs E minor (E3=52, G3=55, B3=59).
        wav_am = _make_tonal_groove_wav(td_p / "a_min.wav", chord_midis=[57, 60, 64], duration_sec=16.0)
        wav_em = _make_tonal_groove_wav(td_p / "e_min.wav", chord_midis=[52, 55, 59], duration_sec=16.0)
        aur_am = td_p / "a_min.aural"
        aur_em = td_p / "e_min.aural"

        b_am = aural_build(path=str(wav_am), output_path=str(aur_am), profile="dj_prep", bpm_hint=120.0)
        b_em = aural_build(path=str(wav_em), output_path=str(aur_em), profile="dj_prep", bpm_hint=120.0)

        assert aural_validate(path=str(aur_am))["valid"] is True
        assert aural_validate(path=str(aur_em))["valid"] is True
        assert b_am["harmony_profile"]["layer"] == CHROMA_LAYER
        assert b_am["harmony_profile"]["top_key"] == "A min"
        assert b_em["harmony_profile"]["top_key"] == "E min"

        rows = [
            r
            for r in aural_query(
                path=str(aur_am), layer=CHROMA_LAYER, start_frame=0, end_frame=b_am["source"]["frames"]
            )["rows"]
            if r["producer"] == CHROMA_PROFILE_PRODUCER
        ]
        assert len(rows) == 1
        val = rows[0]["value"]
        assert rows[0]["producer"] == CHROMA_PROFILE_PRODUCER
        assert val["key_status"] == "hypothesis"
        assert val["automatic_edit_authorized"] is False
        assert len(val["pitch_class_profile"]) == 12
        assert len(val["tonal_hypotheses"]) == 3

        compat = aural_harmonic_compatibility(aural_path_a=str(aur_am), aural_path_b=str(aur_em))
        assert compat["schema"] == "pocket.aural-harmonic-compatibility/v1"
        assert compat["harmonic_relation"]["relation"] == "dominant_subdominant"
        assert compat["harmonic_relation"]["friction_level"] == "consonant"
        assert compat["automatic_edit_authorized"] is False
        assert compat["chroma_cosine_similarity"] > 0.25


def test_priority2_expanded_rhythm_phrase_bar_phase_and_spectral_flux():
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        wav = _make_tonal_groove_wav(
            td_p / "phrase_flux.wav",
            chord_midis=[57, 60, 64],
            bpm=120.0,
            duration_sec=44.0,
            crash_on_bar1=True,
            mid_high_entry_bar=8,
            dropout_bars=(16, 20),
        )
        aur = td_p / "phrase_flux.aural"
        built = aural_build(path=str(wav), output_path=str(aur), profile="dj_prep", bpm_hint=120.0)
        assert aural_validate(path=str(aur))["valid"] is True

        rows = aural_query(path=str(aur), layer=PHRASE_LAYER, start_frame=0, end_frame=built["source"]["frames"])[
            "rows"
        ]
        assert len(rows) == 1
        ph = rows[0]["value"]
        assert ph["bar_phase_status"] == "hypothesis"
        assert ph["automatic_edit_authorized"] is False

        bar_hyps = ph["bar_phase_hypotheses"]
        assert len(bar_hyps) == 4
        assert {h["bar_offset_beats"] for h in bar_hyps} == {0, 1, 2, 3}
        # Beat 0 has kick + 6.5 kHz crash + snares on beats 1 & 3 -> rank 1 should be bar_offset_beats 0.
        assert bar_hyps[0]["bar_offset_beats"] == 0
        assert bar_hyps[0]["rank"] == 1

        downbeat_hyps = ph["phrase_downbeat_hypotheses"]
        assert len(downbeat_hyps) == 2
        assert {h["phrase_bar_offset"] for h in downbeat_hyps} == {0, 4}

        boundaries = ph["phrase_boundaries"]
        assert len(boundaries) >= 2
        # Verify mid/high spectral-flux entry (bar 8) and low-end dropout (bar 16) are both captured.
        assert any(abs(b["mid_high_delta_db"]) >= 4.5 for b in boundaries)
        assert any(abs(b["low_end_delta_db"]) >= 6.0 for b in boundaries)
        assert all("combined_novelty_db" in b and "low_end_delta_db" in b and "mid_high_delta_db" in b for b in boundaries)


def _write_bound_handoff_prints(
    out_dir: Path, *, sr: int = 24000, duration_sec: float = 20.0, flam_offset_sec: float = 0.0
) -> tuple[Path, dict[str, Path]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    n = int(round(duration_sec * sr))
    deck_a = np.zeros((n, 2), dtype=np.float64)
    deck_b = np.zeros((n, 2), dtype=np.float64)

    k_len = int(round(0.08 * sr))
    kt = np.arange(k_len) / sr
    kick = 0.78 * np.sin(2.0 * math.pi * 65.0 * kt) * np.exp(-kt / 0.025)

    # Swap occurs around 10.0s (overlap window ~4.0s to 16.0s).
    # Before swap: Deck A owns low-end; after swap: Deck B owns low-end.
    # During overlap (6.0s to 14.0s), both decks have kicks; flam_offset_sec shifts Deck B kicks.
    period = 0.5  # 120 BPM
    for i in range(int(duration_sec / period)):
        t_a = 0.25 + i * period
        pos_a = int(round(t_a * sr))
        if t_a <= 14.0 and pos_a + k_len < n:
            gain_a = 1.0 if t_a < 10.0 else 0.35
            deck_a[pos_a : pos_a + k_len] += gain_a * kick[:, None]
        t_b = t_a + flam_offset_sec
        pos_b = int(round(t_b * sr))
        if t_b >= 6.0 and pos_b + k_len < n:
            gain_b = 0.35 if t_b < 10.0 else 1.0
            deck_b[pos_b : pos_b + k_len] += gain_b * kick[:, None]

    master = np.clip(deck_a + deck_b, -0.98, 0.98)
    p_a = out_dir / "deck_A.wav"
    p_b = out_dir / "deck_B.wav"
    p_m = out_dir / "master.wav"
    sf.write(str(p_a), deck_a, sr, subtype="PCM_24")
    sf.write(str(p_b), deck_b, sr, subtype="PCM_24")
    sf.write(str(p_m), master, sr, subtype="PCM_24")
    return p_m, {"A": p_a, "B": p_b}


def test_priority1_and_5_set_build_als_harmony_and_audition_loop():
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        sr = 24000
        # Deck A: A min (57, 60, 64), Deck B: Bb maj (58, 62, 65 -> semitone_clash!), Aux: E min (52, 55, 59 -> fifth).
        wav_a = _make_tonal_groove_wav(td_p / "slot_a.wav", chord_midis=[57, 60, 64], duration_sec=20.0, sr=sr)
        wav_b = _make_tonal_groove_wav(td_p / "slot_b.wav", chord_midis=[58, 62, 65], duration_sec=20.0, sr=sr)
        wav_aux = _make_tonal_groove_wav(td_p / "aux_em.wav", chord_midis=[52, 55, 59], duration_sec=10.0, sr=sr)

        aur_a = td_p / "slot_a.aural"
        aur_b = td_p / "slot_b.aural"
        aur_aux = td_p / "aux_em.aural"
        aural_build(path=str(wav_a), output_path=str(aur_a), profile="dj_prep", bpm_hint=120.0)
        aural_build(path=str(wav_b), output_path=str(aur_b), profile="dj_prep", bpm_hint=120.0)
        aural_build(path=str(wav_aux), output_path=str(aur_aux), profile="dj_prep", bpm_hint=120.0)

        tpl = _make_four_lane_template_als(td_p / "template.als")
        set_dir = td_p / "harmonic_set"
        manifest = set_build_als(
            template_als_path=str(tpl),
            output_dir=str(set_dir),
            project_name="HarmonicAuditionSet",
            tempo_bpm=120.0,
            slots=[
                {
                    "deck": "A",
                    "label": "A Minor Opener",
                    "source_path": str(wav_a),
                    "aural_path": str(aur_a),
                    "duration_beats": 24.0,
                    "native_bpm": 120.0,
                },
                {
                    "deck": "B",
                    "label": "Bb Major Clash",
                    "source_path": str(wav_b),
                    "aural_path": str(aur_b),
                    "duration_beats": 24.0,
                    "overlap_from_prev": 8.0,
                    "native_bpm": 120.0,
                },
            ],
            aux_clips=[
                {
                    "lane": "aux",
                    "label": "E Minor Horn",
                    "source_path": str(wav_aux),
                    "aural_path": str(aur_aux),
                    "arr_start_beat": 4.0,
                    "duration_beats": 8.0,
                    "native_bpm": 120.0,
                }
            ],
        )

        # Verify Priority 1 harmonic audit in build_manifest.json.
        assert len(manifest["harmonic_transitions"]) == 1
        ht = manifest["harmonic_transitions"][0]
        assert ht["transition_id"] == "T01"
        assert ht["relation"] == "semitone_clash"
        assert ht["friction_level"] == "high_friction"
        assert len(manifest["aux_harmonic_pairings"]) == 1
        assert manifest["aux_harmonic_pairings"][0]["relation"] == "dominant_subdominant"

        manifest_path = set_dir / "build_manifest.json"

        # 5A: Opt-in rough-preview mode (explicitly tagged preview_only_not_live_dsp).
        rough_plan = set_audition_plan(
            build_manifest_path=str(manifest_path),
            output_dir=str(td_p / "audition_rough"),
            pre_roll_beats=4.0,
            post_roll_beats=4.0,
            render_rough_preview=True,
        )
        assert rough_plan["schema"] == "pocket.set-audition-plan/v1"
        assert rough_plan["dsp_fidelity"] == "preview_only_not_live_dsp"
        assert rough_plan["transition_count"] == 1
        rough_rev = set_audition_review(
            audition_plan_path=rough_plan["audition_plan_path"],
            output_dir=str(td_p / "review_rough"),
        )
        assert rough_rev["schema"] == "pocket.set-audition-review/v1"
        assert rough_rev["dsp_fidelity"] == "preview_only_not_live_dsp"
        assert rough_rev["transitions"][0]["human_verdict"] is None
        assert rough_rev["transitions"][0]["harmonic_relation"]["relation"] == "semitone_clash"

        # 5B: Bound Live-print path + branch diff (baseline with 70 ms kick flam vs candidate with 0 ms lock).
        m_flam, decks_flam = _write_bound_handoff_prints(td_p / "prints_flam", sr=sr, flam_offset_sec=0.070)
        m_clean, decks_clean = _write_bound_handoff_prints(td_p / "prints_clean", sr=sr, flam_offset_sec=0.0)

        plan_flam = set_audition_plan(
            build_manifest_path=str(manifest_path),
            output_dir=str(td_p / "audition_flam"),
            pre_roll_beats=4.0,
            post_roll_beats=4.0,
            master_render_path=str(m_flam),
            deck_render_paths={k: str(v) for k, v in decks_flam.items()},
        )
        plan_clean = set_audition_plan(
            build_manifest_path=str(manifest_path),
            output_dir=str(td_p / "audition_clean"),
            pre_roll_beats=4.0,
            post_roll_beats=4.0,
            master_render_path=str(m_clean),
            deck_render_paths={k: str(v) for k, v in decks_clean.items()},
        )
        assert plan_flam["dsp_fidelity"] == "live_exported_prints"
        assert plan_clean["dsp_fidelity"] == "live_exported_prints"

        rev_flam = set_audition_review(
            audition_plan_path=plan_flam["audition_plan_path"],
            output_dir=str(td_p / "review_flam"),
        )
        assert rev_flam["hashed_files_count"] == 3
        assert rev_flam["transitions"][0]["flam_detected"] is True
        assert rev_flam["transitions"][0]["human_verdict"] is None

        rev_clean = set_audition_review(
            audition_plan_path=plan_clean["audition_plan_path"],
            output_dir=str(td_p / "review_clean"),
            compare_audition_plan_path=plan_flam["audition_plan_path"],
        )
        assert rev_clean["transitions"][0]["flam_detected"] is False
        assert rev_clean["summary"]["human_verdicts_recorded"] == 0
        assert rev_clean["branch_diff"]["resolved_flams"] == ["T01"]
        assert rev_clean["branch_diff"]["new_flams"] == []
        diff_file = td_p / "review_clean" / "branch_diff.json"
        assert diff_file.is_file()
        assert json.loads(diff_file.read_text(encoding="utf-8"))["resolved_flams"] == ["T01"]


def test_capabilities_registry_exposes_priorities_1_2_5():
    found = {}
    cursor = None
    while True:
        page = capabilities_list(limit=50, cursor=cursor)
        for row in page["capabilities"]:
            if row["public_tool"]:
                found[row["public_tool"]] = row
        cursor = page["next_cursor"]
        if cursor is None:
            break

    assert "aural_harmonic_compatibility" in found
    assert found["aural_harmonic_compatibility"]["output_schema"] == "pocket.aural-harmonic-compatibility/v1"
    assert found["aural_harmonic_compatibility"]["status"] == "available"
    assert found["aural_harmonic_compatibility"]["required_profile"]
    assert found["aural_harmonic_compatibility"]["prerequisites"]

    assert "set_build_als" in found
    assert found["set_build_als"]["output_schema"] == "pocket.set-build/v1"
    assert found["set_build_als"]["status"] == "available"
    assert found["set_build_als"]["required_profile"]
    assert found["set_build_als"]["prerequisites"]

    assert "set_audition_plan" in found
    assert found["set_audition_plan"]["output_schema"] == "pocket.set-audition-plan/v1"
    assert found["set_audition_plan"]["status"] == "available"
    assert found["set_audition_plan"]["required_profile"]
    assert found["set_audition_plan"]["prerequisites"]

    assert "set_audition_review" in found
    assert found["set_audition_review"]["output_schema"] == "pocket.set-audition-review/v1"
    assert found["set_audition_review"]["status"] == "available"
    assert found["set_audition_review"]["required_profile"]
    assert found["set_audition_review"]["prerequisites"]

    for stem_tool in ("stem_extract_eq", "stem_model_inspect", "stem_separate_sam"):
        assert stem_tool in found
        assert found[stem_tool]["status"] == "available"
        assert found[stem_tool]["required_profile"]
        assert found[stem_tool]["prerequisites"]
    assert "owned_local_model_process" in found["stem_model_inspect"]["side_effects"]
    assert "owned_local_model_process" in found["stem_separate_sam"]["side_effects"]


def test_warp_accurate_rough_preview_zero_false_flams_and_catches_real_flam():
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        sr = 24000
        # Two tracks at distinct native BPMs and phases, beat-locked onto a 122 BPM set.
        wav_a = _make_tonal_groove_wav(
            td_p / "warp_a.wav", chord_midis=[57, 60, 64], bpm=118.0, duration_sec=24.0, sr=sr, kick_offset_sec=0.14
        )
        wav_b = _make_tonal_groove_wav(
            td_p / "warp_b.wav", chord_midis=[57, 60, 64], bpm=124.0, duration_sec=24.0, sr=sr, kick_offset_sec=0.31
        )
        aur_a = td_p / "warp_a.aural"
        aur_b = td_p / "warp_b.aural"
        aural_build(path=str(wav_a), output_path=str(aur_a), profile="dj_prep", bpm_hint=118.0)
        aural_build(path=str(wav_b), output_path=str(aur_b), profile="dj_prep", bpm_hint=124.0)

        tpl = _make_four_lane_template_als(td_p / "template.als")
        locked_dir = td_p / "locked_set"
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(locked_dir),
            project_name="LockedRoughSet",
            tempo_bpm=122.0,
            multi_warp=True,
            slots=[
                {
                    "deck": "A",
                    "label": "118 Beat-Locked",
                    "source_path": str(wav_a),
                    "aural_path": str(aur_a),
                    "duration_beats": 32.0,
                    "native_bpm": 118.0,
                },
                {
                    "deck": "B",
                    "label": "124 Beat-Locked",
                    "source_path": str(wav_b),
                    "aural_path": str(aur_b),
                    "duration_beats": 32.0,
                    "overlap_from_prev": 16.0,
                    "swap_beats": 8.0,
                    "native_bpm": 124.0,
                },
            ],
        )
        plan_ok = set_audition_plan(
            build_manifest_path=str(locked_dir / "build_manifest.json"),
            output_dir=str(td_p / "plan_ok"),
            render_rough_preview=True,
        )
        rev_ok = set_audition_review(
            audition_plan_path=plan_ok["audition_plan_path"],
            output_dir=str(td_p / "rev_ok"),
        )
        assert rev_ok["transitions"][0]["flam_detected"] is False

        # Deliberately skew Deck B warp markers by +70 ms while leaving HPF disabled (swap_beats=0) -> catches flam!
        skew_dir = td_p / "skew_set"
        p_124 = 60.0 / 124.0
        bad_origin = (0.25 + 0.31 + 0.070) % p_124
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(skew_dir),
            project_name="SkewedRoughSet",
            tempo_bpm=122.0,
            multi_warp=True,
            slots=[
                {
                    "deck": "A",
                    "label": "118 Beat-Locked",
                    "source_path": str(wav_a),
                    "aural_path": str(aur_a),
                    "duration_beats": 32.0,
                    "native_bpm": 118.0,
                },
                {
                    "deck": "B",
                    "label": "124 Skewed +70ms",
                    "source_path": str(wav_b),
                    "warp_markers": [[bad_origin, 0.0], [bad_origin + 40.0 * p_124, 40.0]],
                    "duration_beats": 32.0,
                    "overlap_from_prev": 16.0,
                    "swap_beats": 0.0,
                    "native_bpm": 124.0,
                },
            ],
        )
        plan_bad = set_audition_plan(
            build_manifest_path=str(skew_dir / "build_manifest.json"),
            output_dir=str(td_p / "plan_bad"),
            render_rough_preview=True,
        )
        rev_bad = set_audition_review(
            audition_plan_path=plan_bad["audition_plan_path"],
            output_dir=str(td_p / "rev_bad"),
        )
        assert rev_bad["transitions"][0]["flam_detected"] is True


def test_windowed_transition_span_chroma_detects_outro_modulation():
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        sr = 24000
        # Build a 24s track at 120 BPM (48 beats): first 12s Bb maj (clash vs A min), last 12s A min (lock vs A min!).
        n = 24 * sr
        t = np.arange(n, dtype=np.float64) / sr
        sig = np.zeros((n, 2), dtype=np.float64)
        mid = 12 * sr
        for m in (58, 62, 65):  # Bb maj in first half
            sig[:mid] += (0.18 * np.sin(2.0 * math.pi * _midi_to_hz(m) * t[:mid]))[:, None]
        for m in (57, 60, 64):  # A min in second half (beats 24..48)
            sig[mid:] += (0.18 * np.sin(2.0 * math.pi * _midi_to_hz(m) * t[mid:]))[:, None]
        mod_wav = td_p / "modulating.wav"
        sf.write(str(mod_wav), sig, sr, subtype="PCM_24")

        in_wav = _make_tonal_groove_wav(td_p / "incoming_am.wav", chord_midis=[57, 60, 64], duration_sec=20.0, sr=sr)
        tpl = _make_four_lane_template_als(td_p / "template.als")
        out_set = td_p / "mod_set"
        manifest = set_build_als(
            template_als_path=str(tpl),
            output_dir=str(out_set),
            project_name="WindowedHarmonySet",
            tempo_bpm=120.0,
            slots=[
                {"deck": "A", "label": "Bb->Am Modulator", "source_path": str(mod_wav), "duration_beats": 44.0, "native_bpm": 120.0},
                {"deck": "B", "label": "Am Incoming", "source_path": str(in_wav), "duration_beats": 24.0, "overlap_from_prev": 12.0, "native_bpm": 120.0},
            ],
        )
        ht = manifest["harmonic_transitions"][0]
        assert ht["window_key_a"] == "A min"
        assert ht["window_key_b"] == "A min"
        assert ht["relation"] == "lock"
        assert ht["audible_clash"] is False


def test_unseeded_tresillo_tempo_and_beat1_vs_beat3_disambiguation():
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        sr = 24000
        bpm = 136.0
        period = 60.0 / bpm
        dur_s = 28.0
        n = int(round(dur_s * sr))
        sig = np.zeros((n, 2), dtype=np.float64)

        k_len = int(round(0.08 * sr))
        kt = np.arange(k_len) / sr
        kick = 0.80 * np.sin(2.0 * math.pi * 65.0 * kt) * np.exp(-kt / 0.025)
        s_len = int(round(0.05 * sr))
        st = np.arange(s_len) / sr
        snare = 0.45 * np.sin(2.0 * math.pi * 1900.0 * st) * np.exp(-st / 0.014)

        # Tresillo kick pattern (0, 0.75, 1.5, 2.0, 2.75 beats in each 4-beat bar) + snares on beats 1 & 3 (backbeat).
        bars = int(dur_s / (4.0 * period))
        for b_idx in range(bars):
            bar_t = 0.20 + b_idx * 4.0 * period
            for k_off in (0.0, 0.75, 1.5, 2.0, 2.75):
                pos = int(round((bar_t + k_off * period) * sr))
                if pos + k_len < n:
                    sig[pos : pos + k_len] += kick[:, None]
            for s_off in (1.0, 3.0):
                pos = int(round((bar_t + s_off * period) * sr))
                if pos + s_len < n:
                    sig[pos : pos + s_len] += snare[:, None]
        tres_wav = td_p / "tresillo_136.wav"
        sf.write(str(tres_wav), np.clip(sig, -0.95, 0.95), sr, subtype="PCM_24")

        built_tres = aural_build(path=str(tres_wav), output_path=str(td_p / "tresillo.aural"), profile="dj_prep")
        top_bpm = built_tres["drum_grid"]["top_hypothesis"]["bpm"]
        assert abs(top_bpm - 136.0) < 0.6, f"Expected ~136.0 BPM without hint, got {top_bpm}"

        # Symmetrical 4-on-the-floor (no Beat-1 crash) with a bright pad entry on Bar 4 Beat 1 (bar_offset_beats=0).
        sym_wav = _make_tonal_groove_wav(
            td_p / "sym_4x4.wav",
            chord_midis=[57, 60, 64],
            bpm=124.0,
            duration_sec=24.0,
            sr=sr,
            crash_on_bar1=False,
            mid_high_entry_bar=4,
        )
        aur_sym = td_p / "sym_4x4.aural"
        built_sym = aural_build(path=str(sym_wav), output_path=str(aur_sym), profile="dj_prep")
        rows = aural_query(path=str(aur_sym), layer=PHRASE_LAYER, start_frame=0, end_frame=built_sym["source"]["frames"])["rows"]
        b_hyps = rows[0]["value"]["bar_phase_hypotheses"]
        assert b_hyps[0]["bar_offset_beats"] == 0
        beat3 = next(h for h in b_hyps if h["bar_offset_beats"] == 2)
        assert b_hyps[0]["score"] > beat3["score"]
        assert b_hyps[0]["boundary_accent_share"] > beat3["boundary_accent_share"]

