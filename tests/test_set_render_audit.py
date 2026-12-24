# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for 5-axis post-render DJ set audit (set_render_audit)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from pocket_music import capabilities_list, set_render_audit
from pocket_music.errors import PocketError
from pocket_music.set_render_audit import propose_phase_trims


def _synth_track(
    path: Path,
    bpm: float = 128.0,
    n_beats: int = 128,
    sr: int = 48000,
    kick_offset_ms: float = 0.0,
    clap_on_13: bool = False,
) -> None:
    spb = 60.0 / bpm
    total_s = (n_beats + 4) * spb
    n_samples = round(total_s * sr)
    rng = np.random.default_rng(42)
    y = np.zeros(n_samples, dtype=np.float64)

    # Synthetic 4-on-the-floor kick (55-180 Hz) + beat-2/4 clap (1.8 kHz noise burst) + offbeat hat (7 kHz)
    k_len = int(0.08 * sr)
    kt = np.arange(k_len) / sr
    kick = 0.45 * np.sin(2.0 * np.pi * (55.0 + 130.0 * np.exp(-kt * 45.0)) * kt) * np.exp(-kt * 28.0)

    c_len = int(0.04 * sr)
    ct = np.arange(c_len) / sr
    clap = 0.22 * rng.standard_normal(c_len) * np.exp(-ct * 60.0) * np.sin(2.0 * np.pi * 1800.0 * ct)

    h_len = int(0.025 * sr)
    ht = np.arange(h_len) / sr
    hat = 0.10 * rng.standard_normal(h_len) * np.exp(-ht * 90.0) * np.sin(2.0 * np.pi * 7500.0 * ht)

    off_s = kick_offset_ms / 1000.0
    for b in range(n_beats + 2):
        idx = round((b * spb + off_s) * sr)
        if 0 <= idx and idx + k_len < n_samples:
            y[idx : idx + k_len] += kick
        is_clap_beat = (b % 2 == 0) if clap_on_13 else (b % 2 == 1)
        if is_clap_beat and 0 <= idx and idx + c_len < n_samples:
            y[idx : idx + c_len] += clap
        h_idx = round(((b + 0.5) * spb + off_s) * sr)
        if 0 <= h_idx and h_idx + h_len < n_samples:
            y[h_idx : h_idx + h_len] += hat

    stereo = np.stack([y, y], axis=1).astype(np.float32)
    sf.write(str(path), stereo, sr, subtype="FLOAT")


def _make_fixture(tmp_path: Path, *, kick_offset_ms: float = 0.0, clap_on_13: bool = False) -> tuple[Path, Path]:
    b_dir = tmp_path / "build"
    a_dir = tmp_path / "audition"
    b_dir.mkdir(parents=True)
    a_dir.mkdir(parents=True)

    bpm = 128.0
    spb = 60.0 / bpm
    t1 = b_dir / "track1.wav"
    t2 = b_dir / "track2.wav"
    _synth_track(t1, bpm=bpm, n_beats=128)
    _synth_track(t2, bpm=bpm, n_beats=128, kick_offset_ms=kick_offset_ms, clap_on_13=clap_on_13)

    # Render simple 2-track set (overlap 16 beats: total 208 beats)
    sr = 48000
    d1, _ = sf.read(str(t1), dtype="float64", always_2d=True)
    d2, _ = sf.read(str(t2), dtype="float64", always_2d=True)
    n_tot = round(208 * spb * sr)
    mix = np.zeros((n_tot, 2), dtype=np.float64)
    n1 = round(112 * spb * sr)
    s2 = round(96 * spb * sr)
    n2 = min(len(d2), n_tot - s2)
    mix[:n1] += d1[:n1] * 0.7
    mix[s2 : s2 + n2] += d2[:n2] * 0.7
    full_wav = a_dir / "full_set_render.wav"
    sf.write(str(full_wav), mix.astype(np.float32), sr, subtype="FLOAT")

    dur1 = sf.info(str(t1)).duration
    dur2 = sf.info(str(t2)).duration
    bm = {
        "tempo_bpm": bpm,
        "tempo_curve": [{"beat": 0.0, "bpm": bpm}, {"beat": 208.0, "bpm": bpm}],
        "slots": [
            {
                "index": 1,
                "label": "Track 1",
                "collected_file": "track1.wav",
                "native_bpm": bpm,
                "source_start_sec": 0.0,
                "loop_start_beat": 0.0,
                "arr_start_beat": 0.0,
                "arr_end_beat": 112.0,
                "overlap_from_prev": 0.0,
                "warp_markers": [[0.0, 0.0], [round(dur1 - 0.005, 6), round((dur1 - 0.005) / spb, 6)]],
            },
            {
                "index": 2,
                "label": "Track 2",
                "collected_file": "track2.wav",
                "native_bpm": bpm,
                "source_start_sec": 0.0,
                "loop_start_beat": 0.0,
                "arr_start_beat": 96.0,
                "arr_end_beat": 208.0,
                "overlap_from_prev": 16.0,
                "swap_beats": 8.0,
                "warp_markers": [[0.0, 0.0], [round(dur2 - 0.005, 6), round((dur2 - 0.005) / spb, 6)]],
            },
        ],
        "aux_clips": [],
    }
    ap = {
        "full_set_render_path": str(full_wav),
        "transitions": [
            {
                "transition_id": "T01",
                "outgoing_slot_index": 1,
                "incoming_slot_index": 2,
                "overlap_beats": 16.0,
                "swap_beat": 104.0,
                "transition_mode": "rotary_groove_blend",
            }
        ],
    }
    (b_dir / "build_manifest.json").write_text(json.dumps(bm), encoding="utf-8")
    (a_dir / "audition_plan.json").write_text(json.dumps(ap), encoding="utf-8")
    return b_dir, a_dir


def test_clean_four_on_floor_passes_zero_hard_flags(tmp_path: Path) -> None:
    b_dir, a_dir = _make_fixture(tmp_path)
    out_json = tmp_path / "audit.json"
    res = set_render_audit(str(b_dir), str(a_dir), json_out_path=str(out_json))

    assert res["schema"] == "pocket.set-render-audit/v1"
    assert res["opener_ok"] is True
    assert res["hard_flag_count"] == 0, res["hard_flags"]
    assert res["musical_verdict"] is None
    assert res["proposed_trims"] == []
    assert out_json.is_file()


def test_clap_flip_and_kick_offset_detected_and_proposed(tmp_path: Path) -> None:
    b_dir, a_dir = _make_fixture(tmp_path, kick_offset_ms=36.0, clap_on_13=True)
    res = set_render_audit(str(b_dir), str(a_dir), rhythm_profile="four_on_floor")

    assert res["hard_flag_count"] >= 2
    assert any("CLAP_FLIP" in f for f in res["hard_flags"])
    assert any("KICK_OFFSET" in f or "PUNCH_BIN" in f for f in res["hard_flags"])

    trims = propose_phase_trims(res)
    assert len(trims) == 1
    assert trims[0]["slot_index"] == 2
    assert trims[0]["beat_shift"] == 1
    assert trims[0]["phase_trim_ms"] > 20.0
    assert trims[0]["auto_applied"] is False


def test_rhythm_profiles_downgrade_syncopated_clap_flip(tmp_path: Path) -> None:
    b_dir, a_dir = _make_fixture(tmp_path, clap_on_13=True)

    res_44 = set_render_audit(str(b_dir), str(a_dir), rhythm_profile="four_on_floor")
    assert any("CLAP_FLIP" in f for f in res_44["hard_flags"])

    res_dnb = set_render_audit(str(b_dir), str(a_dir), rhythm_profile="dnb_twostep")
    assert not any("CLAP_FLIP" in f for f in res_dnb["hard_flags"])
    assert any("CLAP_FLIP" in f for f in res_dnb["advisory_flags"])

    res_amb = set_render_audit(str(b_dir), str(a_dir), slot_rhythm_profiles={"2": "ambient_coda"})
    assert res_amb["hard_flag_count"] == 0


def test_invalid_rhythm_profile_raises(tmp_path: Path) -> None:
    with pytest.raises(PocketError):
        set_render_audit(str(tmp_path), str(tmp_path), rhythm_profile="polka")


def test_capability_registered() -> None:
    caps = capabilities_list(domain="set", limit=50)
    names = {c["public_tool"] for c in caps["capabilities"]}
    assert "set_render_audit" in names


def test_auto_profile_recognizes_16step_twostep_and_halftime_beat3_without_hard_flags(tmp_path: Path) -> None:
    """A 1.1.1-locked 2-step + half-time Beat-3 snare groove passes with 0 hard flags under rhythm_profile='auto'."""
    b_dir, a_dir = _make_fixture(tmp_path)
    # Overwrite slot 2 WAV with a 2-step groove (kicks on 1.0, 2.5, 3.5; lone half-time snare on Beat 3.0)
    bm = json.loads((b_dir / "build_manifest.json").read_text(encoding="utf-8"))
    s1_wav = b_dir / bm["slots"][0]["collected_file"]
    s2_wav = b_dir / bm["slots"][1]["collected_file"]
    sr = 48000
    bpm = float(bm["tempo_bpm"])
    spb = 60.0 / bpm
    dur_s = float(sf.info(str(s2_wav)).duration)
    n = round(dur_s * sr)
    buf = np.zeros(n, dtype=np.float64)
    rng = np.random.default_rng(11)
    n_bars = int(dur_s // (4.0 * spb))
    for bar in range(n_bars):
        t0 = bar * 4.0 * spb
        for kb in (0.0, 1.5, 2.5):  # 2 kicks on .5 upbeats vs 1 kick on 1.0!
            i0 = round((t0 + kb * spb) * sr)
            kl = min(round(0.08 * sr), n - i0)
            if kl > 0:
                tk = np.arange(kl, dtype=np.float64) / sr
                buf[i0 : i0 + kl] += 0.65 * np.sin(2.0 * np.pi * 110.0 * tk) * np.exp(-tk * 35.0)
        # Half-time snare on Beat 3.0 (2.0 * spb)
        is0 = round((t0 + 2.0 * spb) * sr)
        sl = min(round(0.06 * sr), n - is0)
        if sl > 0:
            ts = np.arange(sl, dtype=np.float64) / sr
            buf[is0 : is0 + sl] += 0.45 * rng.standard_normal(sl) * np.exp(-ts * 45.0)
    # Match Track 1 RMS so body RMS spread stays <= 3.5 dB
    d1, _ = sf.read(str(s1_wav), dtype="float64", always_2d=True)
    rms1 = float(np.sqrt(np.mean(d1 ** 2)))
    rms2 = float(np.sqrt(np.mean(buf ** 2)))
    buf *= rms1 / max(rms2, 1e-9)
    d2 = np.clip(np.column_stack([buf, buf]), -0.95, 0.95)
    sf.write(str(s2_wav), d2, sr)
    n_tot = round(208 * spb * sr)
    mix = np.zeros((n_tot, 2), dtype=np.float64)
    n1 = round(112 * spb * sr)
    s2_off = round(96 * spb * sr)
    n2 = min(len(d2), n_tot - s2_off)
    mix[:n1] += d1[:n1] * 0.7
    mix[s2_off : s2_off + n2] += d2[:n2] * 0.7
    sf.write(str(a_dir / "full_set_render.wav"), mix.astype(np.float32), sr, subtype="FLOAT")

    res_44 = set_render_audit(str(b_dir), str(a_dir), rhythm_profile="four_on_floor")
    assert res_44["hard_flag_count"] >= 1
    assert res_44["tracks"][1]["grid"]["twostep_bar1_locked"] is True
    assert res_44["tracks"][1]["grid"]["halftime_beat3_backbeat"] is True

    res_auto = set_render_audit(str(b_dir), str(a_dir), rhythm_profile="auto")
    assert res_auto["hard_flag_count"] == 0, res_auto["hard_flags"]


def test_json_out_path_refuses_overwrite_and_emits_valid_v3_error(tmp_path: Path) -> None:
    from pocket_music.error_contracts import CODES, error_envelope

    b_dir, a_dir = _make_fixture(tmp_path)
    existing = tmp_path / "already_there.json"
    existing.write_text('{"keep": true}\n', encoding="utf-8")

    with pytest.raises(PocketError) as exc_info:
        set_render_audit(str(b_dir), str(a_dir), json_out_path=str(existing))

    assert exc_info.value.code in CODES
    env = error_envelope(exc_info.value, version="v3")
    assert env["schema"] == "pocket.error/v3"
    assert existing.read_text(encoding="utf-8") == '{"keep": true}\n'


def test_real_set_build_als_and_set_audition_plan_and_indexless_manifest_compat(tmp_path: Path) -> None:
    from pocket_music.set_audition import set_audition_plan
    from pocket_music.set_build_als import set_build_als
    from tests.e2e_synth_helpers import synth_groove, write_minimal_template_als

    tpl = write_minimal_template_als(tmp_path / "tpl.als", include_returns=True)
    w1 = synth_groove(tmp_path / "s1.wav", bpm=124.0, duration_sec=36.0, sr=24000)
    w2 = synth_groove(tmp_path / "s2.wav", bpm=124.0, duration_sec=36.0, sr=24000)

    b_dir = tmp_path / "real_build"
    a_dir = tmp_path / "real_audition"
    set_build_als(
        template_als_path=str(tpl),
        output_dir=str(b_dir),
        project_name="RealAuditTest",
        tempo_bpm=124.0,
        slots=[
            {"deck": "A", "label": "Opener", "source_path": str(w1), "duration_beats": 48.0, "native_bpm": 124.0},
            {
                "deck": "B",
                "label": "Follow",
                "source_path": str(w2),
                "duration_beats": 48.0,
                "native_bpm": 124.0,
                "overlap_from_prev": 16.0,
                "transition_mode": "sculpt",
            },
        ],
    )
    set_audition_plan(
        build_manifest_path=str(b_dir / "build_manifest.json"),
        output_dir=str(a_dir),
        render_full_set=True,
    )

    res = set_render_audit(str(b_dir), str(a_dir))
    assert res["schema"] == "pocket.set-render-audit/v1"
    assert len(res["tracks"]) == 2
    assert len(res["transitions"]) == 1
    assert res["transitions"][0]["ov_b"] == 16.0

    # Also verify compatibility with manifests whose slots use "slot" or omit "index"
    # and transitions using 0-based outgoing_index / incoming_index.
    bm_path = b_dir / "build_manifest.json"
    ap_path = a_dir / "audition_plan.json"
    bm_mod = json.loads(bm_path.read_text(encoding="utf-8"))
    bm_mod["slots"][0].pop("index", None)
    bm_mod["slots"][1].pop("index", None)
    bm_mod["slots"][1]["slot"] = 2
    bm_path.write_text(json.dumps(bm_mod), encoding="utf-8")

    ap_mod = json.loads(ap_path.read_text(encoding="utf-8"))
    tr0 = ap_mod["transitions"][0]
    tr0.pop("outgoing_slot_index", None)
    tr0.pop("incoming_slot_index", None)
    tr0["outgoing_index"] = 0
    tr0["incoming_index"] = 1
    ap_path.write_text(json.dumps(ap_mod), encoding="utf-8")

    res_compat = set_render_audit(str(b_dir), str(a_dir), slot_rhythm_profiles={"2": "auto"})
    assert [t["index"] for t in res_compat["tracks"]] == [1, 2]
    assert res_compat["tracks"][1]["rhythm_profile"] == "auto"
    assert res_compat["transitions"][0]["outgoing_slot_index"] == 1
    assert res_compat["transitions"][0]["incoming_slot_index"] == 2

