# SPDX-License-Identifier: AGPL-3.0-only
"""Club mastering (``set_master_render``) and dancefloor upgrades to ``set_render_audit``.

All audio is synthesized at runtime in ``tmp_path``; nothing here depends on real recordings.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from scipy.signal import resample_poly

from pocket_music import capabilities_list, set_master_render, set_render_audit
from pocket_music.cli import main as cli_main
from pocket_music.errors import PocketError
from pocket_music.mcp_server import build_server
from pocket_music.set_mastering import DEFAULT_EQ, _lufs

SR = 44100


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sub_heavy_mix(path: Path, seconds: float = 24.0) -> Path:
    t = np.arange(round(seconds * SR)) / SR
    phase = (t * 2.0) % 1.0  # two sub-bass kicks per second
    kick = 0.55 * np.sin(2 * np.pi * 50.0 * t) * np.exp(-phase * 5.0)
    vox = 0.12 * np.sin(2 * np.pi * 1000.0 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 0.7 * t))
    rng = np.random.default_rng(1)
    left = kick + vox + 0.02 * rng.standard_normal(t.size)
    right = kick + vox + 0.02 * rng.standard_normal(t.size)
    sf.write(str(path), np.stack([left, right], axis=1), SR, subtype="FLOAT")
    return path


# --------------------------------------------------------------- mastering --
def test_master_receipt_targets_lufs_and_true_peak_without_touching_source(tmp_path: Path) -> None:
    src = _sub_heavy_mix(tmp_path / "mix.wav")
    before = _sha(src)
    out = tmp_path / "mastered.wav"
    res = set_master_render(str(src), str(out))

    assert res["schema"] == "pocket.set-master/v1"
    assert res["musical_verdict"] is None
    assert _sha(src) == before == res["source_sha256"]
    assert out.is_file() and res["output_sha256"] == _sha(out)
    assert abs(res["out_lufs"] - (-8.75)) <= 0.3
    assert res["in_lufs"] < res["out_lufs"]
    assert res["out_peak_dbtp"] <= -1.0 + 0.05
    for key in ("avg_vca_gr_db", "max_vca_gr_db", "max_tp_lim_gr_db", "crest_db", "mono_correlation_min"):
        assert key in res

    # Independently re-measure the written file: loudness and 8x-oversampled true peak.
    data, sr = sf.read(str(out), dtype="float64", always_2d=True)
    assert sr == SR and data.shape[1] == 2
    assert abs(_lufs(data, sr) - res["out_lufs"]) < 0.05
    tp = 20 * np.log10(np.max(np.abs(resample_poly(data, 8, 1, axis=0))))
    assert tp <= -1.0 + 0.1


def test_high_passed_sidechain_reduces_kick_pumping_vs_wideband_detector(tmp_path: Path) -> None:
    src = _sub_heavy_mix(tmp_path / "sub.wav")
    common = {"vca_threshold_db": -24.0}
    hp = set_master_render(str(src), str(tmp_path / "hp.wav"), sidechain_hpf_hz=135.0, **common)
    wide = set_master_render(str(src), str(tmp_path / "wide.wav"), sidechain_hpf_hz=0.0, **common)

    assert hp["max_vca_gr_db"] < wide["max_vca_gr_db"] - 2.0
    assert hp["max_vca_gr_db"] <= 4.0 and hp["pumping_warning"] is False
    assert wide["max_vca_gr_db"] > 4.0 and wide["pumping_warning"] is True
    assert any(w.startswith("PUMPING_WARNING") for w in wide["warnings"])


def test_wide_out_of_phase_side_content_is_narrowed_for_mono_pa(tmp_path: Path) -> None:
    rng = np.random.default_rng(3)
    n = SR * 10
    mid = 0.1 * rng.standard_normal(n)
    side = 0.1 * rng.standard_normal(n)
    src = tmp_path / "wide.wav"
    sf.write(str(src), np.stack([mid + side, mid - side], axis=1), SR, subtype="FLOAT")

    guarded = set_master_render(str(src), str(tmp_path / "guarded.wav"), min_mono_correlation=0.35)
    free = set_master_render(str(src), str(tmp_path / "free.wav"), min_mono_correlation=-1.0)
    assert free["width_narrowed_db"] == 0.0
    assert guarded["width_narrowed_db"] > 0.0
    assert guarded["mono_correlation_min"] > free["mono_correlation_min"]


def test_tail_fade_decays_to_silence_and_eq_overrides_validate(tmp_path: Path) -> None:
    src = _sub_heavy_mix(tmp_path / "mix.wav", seconds=12.0)
    faded = tmp_path / "faded.wav"
    res = set_master_render(str(src), str(faded), tail_fade_sec=2.0)
    data, _ = sf.read(str(faded), always_2d=True)
    assert res["tail_fade_sec"] == 2.0
    assert np.max(np.abs(data[-64:])) < 1e-3
    assert np.max(np.abs(data[: SR])) > 0.05

    assert set(DEFAULT_EQ) >= {"hpf_hz", "mid_punch_hz", "side_air_hz", "width_trim_db"}
    with pytest.raises(PocketError):
        set_master_render(str(src), str(tmp_path / "bad_eq.wav"), eq={"nope_hz": 1.0})
    assert not (tmp_path / "bad_eq.wav").exists()


def test_master_refuses_overwrite_same_path_mono_and_silence(tmp_path: Path) -> None:
    src = _sub_heavy_mix(tmp_path / "mix.wav", seconds=6.0)
    existing = tmp_path / "keep.wav"
    existing.write_bytes(b"do not replace")
    with pytest.raises(PocketError) as exc:
        set_master_render(str(src), str(existing))
    assert exc.value.code == "invalid_request"
    assert existing.read_bytes() == b"do not replace"

    with pytest.raises(PocketError):
        set_master_render(str(src), str(src))

    mono = tmp_path / "mono.wav"
    sf.write(str(mono), np.zeros(SR) + 0.1, SR)
    with pytest.raises(PocketError) as exc2:
        set_master_render(str(mono), str(tmp_path / "m_out.wav"))
    assert exc2.value.code == "invalid_arguments"

    silent = tmp_path / "silent.wav"
    sf.write(str(silent), np.zeros((SR * 2, 2)), SR)
    with pytest.raises(PocketError):
        set_master_render(str(silent), str(tmp_path / "s_out.wav"))
    assert not (tmp_path / "s_out.wav").exists()


def test_set_master_render_in_catalog_cli_and_mcp_with_parity(tmp_path: Path, capsys) -> None:
    rows = {}
    cursor = None
    while True:
        page = capabilities_list(limit=50, cursor=cursor)
        rows.update({r["public_tool"]: r for r in page["capabilities"] if r["public_tool"]})
        cursor = page["next_cursor"]
        if cursor is None:
            break
    row = rows["set_master_render"]
    assert row["output_schema"] == "pocket.set-master/v1"
    assert row["side_effects"] == ["new_local_artifacts"]

    tools = {t.name: t for t in build_server()._tool_manager.list_tools()}
    assert "set_master_render" in tools
    assert tools["set_master_render"].annotations.readOnlyHint is False
    assert tools["set_master_render"].annotations.idempotentHint is False

    src = _sub_heavy_mix(tmp_path / "mix.wav", seconds=8.0)
    lib = set_master_render(str(src), str(tmp_path / "lib.wav"))
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"source_path": str(src), "output_path": str(tmp_path / "cli.wav")}), encoding="utf-8")
    assert cli_main(["set-master-render", "--spec", str(spec)]) == 0
    cli_out = json.loads(capsys.readouterr().out)
    for key in ("in_lufs", "out_lufs", "avg_vca_gr_db", "max_vca_gr_db", "out_peak_dbtp", "crest_db"):
        assert cli_out[key] == lib[key]


# ------------------------------------------------------------ dancefloor audit
BPM = 128.0
SPB = 60.0 / BPM


def _kick_track(path: Path, kick_beats: list[float], n_beats: int = 100, *, fade_tail_s: float | None = 2.5) -> None:
    """Mono-in-stereo kick-per-listed-beat track over a pad; optional cosine fade over the final seconds."""
    sr = 48000
    n = round(n_beats * SPB * sr)
    y = np.zeros(n)
    kt = np.arange(int(0.12 * sr)) / sr
    kick = 0.5 * np.sin(2 * np.pi * (55.0 + 120.0 * np.exp(-kt * 45.0)) * kt) * np.exp(-kt * 22.0)
    for b in kick_beats:
        i = round(b * SPB * sr)
        if i + kick.size < n:
            y[i : i + kick.size] += kick
    y += 0.08 * np.sin(2 * np.pi * 700.0 * np.arange(n) / sr)  # sustained pad: audible through the very last sample
    if fade_tail_s is not None:
        m = round(fade_tail_s * sr)
        y[-m:] *= 0.5 * (1.0 + np.cos(np.pi * np.arange(m) / (m - 1)))
    sf.write(str(path), np.stack([y, y], axis=1).astype(np.float32), sr, subtype="FLOAT")


def _single_slot_set(tmp_path: Path, kick_beats: list[float], *, fade_tail_s: float | None = 2.5,
                     aux_clips: list[dict] | None = None, n_beats: int = 96) -> tuple[Path, Path]:
    b_dir, a_dir = tmp_path / "build", tmp_path / "audition"
    b_dir.mkdir()
    a_dir.mkdir()
    track = b_dir / "track.wav"
    _kick_track(track, kick_beats, n_beats + 4, fade_tail_s=None)
    master = a_dir / "full_set_render.wav"
    _kick_track(master, kick_beats, n_beats, fade_tail_s=fade_tail_s)
    dur = sf.info(str(track)).duration
    bm = {
        "tempo_bpm": BPM,
        "slots": [{
            "index": 1, "label": "Synthetic Slot", "collected_file": "track.wav", "native_bpm": BPM,
            "source_start_sec": 0.0, "loop_start_beat": 0.0, "arr_start_beat": 0.0,
            "arr_end_beat": float(n_beats), "overlap_from_prev": 0.0,
            "warp_markers": [[0.0, 0.0], [round(dur - 0.005, 6), round((dur - 0.005) / SPB, 6)]],
        }],
        "aux_clips": aux_clips or [],
    }
    (b_dir / "build_manifest.json").write_text(json.dumps(bm), encoding="utf-8")
    (a_dir / "audition_plan.json").write_text(json.dumps({"full_set_render_path": str(master), "transitions": []}),
                                              encoding="utf-8")
    return b_dir, a_dir


def test_section_phase_shift_flags_extra_half_beat_breakdown(tmp_path: Path) -> None:
    # Four-on-the-floor, an 8-beat kick-less breakdown, then it resumes half a beat late.
    beats = [float(b) for b in range(0, 48)] + [b + 0.5 for b in range(57, 96)]
    b_dir, a_dir = _single_slot_set(tmp_path, beats)
    res = set_render_audit(str(b_dir), str(a_dir))

    sec = res["tracks"][0]["grid"]["section_phase"]
    assert sec["shifted"] is True
    assert 0.40 <= abs(sec["delta_beats"]) <= 0.60
    assert abs(abs(sec["delta_ms"]) - 0.5 * SPB * 1000.0) < 25.0
    markers = sec["warp_prescription"]["markers"]
    assert len(markers) == 4 and sec["warp_prescription"]["auto_applied"] is False
    assert 44 <= sec["boundary_beat_approx"] <= 60
    assert any("SECTION_PHASE_SHIFT" in f for f in res["advisory_flags"])
    assert any(f.startswith("SECTION_PHASE_SHIFT") for f in res["tracks"][0]["flags"])
    assert not any("SECTION_PHASE_SHIFT" in f for f in res["hard_flags"])


def test_steady_grid_has_no_section_phase_shift_and_opt_out_removes_diagnostics(tmp_path: Path) -> None:
    b_dir, a_dir = _single_slot_set(tmp_path, [float(b) for b in range(96)])
    res = set_render_audit(str(b_dir), str(a_dir))
    assert res["tracks"][0]["grid"]["section_phase"]["shifted"] is False
    assert not any("SECTION_PHASE_SHIFT" in f for f in res["advisory_flags"])
    assert res["ending"]["abrupt_cutoff"] is False

    off = set_render_audit(str(b_dir), str(a_dir), check_section_phase=False, check_ending=False,
                           check_aux_clutter=False)
    assert "section_phase" not in off["tracks"][0]["grid"]
    assert "ending" not in off and "aux_vocal_mud" not in off["tracks"][0]


def test_abrupt_ending_cutoff_flagged_and_clean_fade_is_not(tmp_path: Path) -> None:
    beats = [float(b) for b in range(96)]
    (tmp_path / "abrupt").mkdir()
    b1, a1 = _single_slot_set(tmp_path / "abrupt", beats, fade_tail_s=None)
    abrupt = set_render_audit(str(b1), str(a1))
    assert abrupt["ending"]["abrupt_cutoff"] is True
    assert abrupt["ending"]["final_0p25s_rms_dbfs"] > -45.0
    assert any(f.startswith("ABRUPT_ENDING_CUTOFF") for f in abrupt["advisory_flags"])
    assert not any("ABRUPT_ENDING_CUTOFF" in f for f in abrupt["hard_flags"])

    (tmp_path / "faded").mkdir()
    b2, a2 = _single_slot_set(tmp_path / "faded", beats, fade_tail_s=2.5)
    faded = set_render_audit(str(b2), str(a2))
    assert faded["ending"]["abrupt_cutoff"] is False
    assert not any("ABRUPT_ENDING_CUTOFF" in f for f in faded["advisory_flags"])


def _aux(lane: str, start: float, end: float, duck: float | None = None) -> dict:
    row = {"lane": lane, "label": f"Aux {lane}", "arr_start_beat": start, "arr_end_beat": end, "unwarped": True}
    if duck is not None:
        row["duck_main_mids_db"] = duck
    return row


@pytest.mark.parametrize(
    ("aux", "expect"),
    [
        ([_aux("a", 24, 56), _aux("b", 32, 64)], True),  # two concurrent aux clips in the body
        ([_aux("a", 24, 56, duck=-1.5)], True),  # one deep main-mid duck
        ([_aux("a", 24, 56, duck=-1.2)], True),  # boundary is inclusive
        ([_aux("a", 24, 56, duck=-0.6)], False),  # gentle duck, single clip
        ([_aux("a", 24, 40), _aux("b", 40, 56)], False),  # sequential, never concurrent
        ([_aux("a", 0, 4), _aux("b", 0, 4, duck=-6.0)], False),  # entirely inside the transition margin
    ],
)
def test_aux_vocal_mud_risk_advisory(tmp_path: Path, aux: list[dict], expect: bool) -> None:
    b_dir, a_dir = _single_slot_set(tmp_path, [float(b) for b in range(96)], aux_clips=aux)
    res = set_render_audit(str(b_dir), str(a_dir))
    flagged = any("AUX_VOCAL_MUD_RISK" in f for f in res["advisory_flags"])
    assert flagged is expect
    assert res["tracks"][0]["aux_vocal_mud"]["at_risk"] is expect
    assert not any("AUX_VOCAL_MUD_RISK" in f for f in res["hard_flags"])
