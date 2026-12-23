# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for set-builder safety gates, declarative phase trims, seam energy & deliverables."""

from __future__ import annotations

import json
from collections import namedtuple
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from pocket_music import capabilities_list, check_seam_energy, set_export_deliverables
from pocket_music.error_contracts import error_envelope
from pocket_music.errors import PocketError
from pocket_music.set_audition import _check_disk_space_for_render
from pocket_music.set_build_als import _validate_aux_lane_overlaps, apply_slot_phase_trim, set_build_als


def _write_tone_wav(path: Path, dur_sec: float = 40.0, sr: int = 48000, quiet_spans: list[tuple[float, float]] | None = None) -> None:
    n = round(dur_sec * sr)
    t = np.arange(n) / float(sr)
    y = 0.25 * np.sin(2.0 * np.pi * 110.0 * t)
    for s0, s1 in quiet_spans or []:
        y[int(s0 * sr) : int(s1 * sr)] *= 0.02
    sf.write(str(path), np.stack([y, y], axis=1).astype(np.float32), sr, subtype="FLOAT")


def test_disk_space_preflight_blocks_low_free_space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Usage = namedtuple("Usage", ["total", "used", "free"])
    monkeypatch.setattr("shutil.disk_usage", lambda _p: Usage(10**9, 999 * 10**6, 10 * 1024 * 1024))
    with pytest.raises(PocketError) as exc_info:
        _check_disk_space_for_render(tmp_path, total_frames=48000 * 3600)
    assert exc_info.value.code == "io_error"
    assert error_envelope(exc_info.value, version="v3")["code"] == "io_error"


def test_aux_lane_overlap_guard() -> None:
    # Distinct lanes OK
    _validate_aux_lane_overlaps(
        [
            {"lane": "aux", "label": "C0", "arr_start_beat": 64.0, "duration_beats": 64.0},
            {"lane": "vocals", "label": "D0", "arr_start_beat": 80.0, "duration_beats": 64.0},
        ]
    )
    # Same lane overlap raises
    with pytest.raises(PocketError) as exc_info:
        _validate_aux_lane_overlaps(
            [
                {"lane": "aux", "label": "C0", "arr_start_beat": 64.0, "duration_beats": 64.0},
                {"lane": "aux", "label": "C1", "arr_start_beat": 112.0, "duration_beats": 64.0},
            ]
        )
    assert exc_info.value.code == "invalid_arguments"
    assert error_envelope(exc_info.value, version="v3")["code"] == "invalid_arguments"


def test_apply_slot_phase_trim_recomputes_markers(tmp_path: Path) -> None:
    wav = tmp_path / "t.wav"
    _write_tone_wav(wav, dur_sec=30.0)
    slot = {
        "source_path": str(wav),
        "native_bpm": 120.0,
        "source_start_sec": 4.0,
        "duration_beats": 32.0,
    }
    trimmed = apply_slot_phase_trim(slot, phase_trim_ms=-25.0, beat_shift=1)
    assert trimmed["skip_aural_resnap"] is True
    assert trimmed["bar_align_beats"] == 1
    assert abs(trimmed["source_start_sec"] - 4.475) < 0.002
    assert len(trimmed["warp_markers"]) == 2
    assert "phase_trim_ms" not in trimmed and "beat_shift" not in trimmed

    # Reject boolean phase_trim_ms and beat_shift directly and through set_build_als
    for bad_kwargs in ({"phase_trim_ms": True}, {"phase_trim_ms": False}, {"beat_shift": True}, {"beat_shift": False}):
        with pytest.raises(PocketError) as exc_bool:
            apply_slot_phase_trim(slot, **bad_kwargs)
        assert exc_bool.value.code == "invalid_arguments"

    from tests.e2e_synth_helpers import write_minimal_template_als

    tpl = write_minimal_template_als(tmp_path / "tpl_trim.als")
    with pytest.raises(PocketError) as exc_als_bool:
        set_build_als(
            template_als_path=str(tpl),
            output_dir=str(tmp_path / "bad_bool_build"),
            project_name="BadBoolTrim",
            slots=[{**slot, "phase_trim_ms": True}],
        )
    assert exc_als_bool.value.code == "invalid_arguments"


def test_check_seam_energy_flags_quiet_intro_and_breakdown_weave(tmp_path: Path) -> None:
    t1 = tmp_path / "t1.wav"
    t2 = tmp_path / "t2.wav"
    # t1 has a breakdown at 16..24s; t2 has a quiet intro 0..10s
    _write_tone_wav(t1, dur_sec=40.0, quiet_spans=[(16.0, 24.0)])
    _write_tone_wav(t2, dur_sec=40.0, quiet_spans=[(0.0, 10.0)])

    slots = [
        {"label": "Track 1", "source_path": str(t1), "native_bpm": 120.0, "source_start_sec": 0.0, "duration_beats": 64.0, "overlap_from_prev": 0.0},
        {"label": "Track 2", "source_path": str(t2), "native_bpm": 120.0, "source_start_sec": 0.0, "duration_beats": 64.0, "overlap_from_prev": 16.0},
    ]
    aux = [{"label": "Weave 1", "arr_start_beat": 32.0, "duration_beats": 16.0}]
    res = check_seam_energy(slots, aux_clips=aux)
    assert res["schema"] == "pocket.seam-energy-check/v1"
    assert res["ok"] is False
    assert any("QUIET_INCOMING_SEAM" in w for w in res["warnings"])
    assert any("WEAVE_OVER_BREAKDOWN" in w for w in res["warnings"])

    # Empty aux_clips=[] is allowed; empty slots=[] and out-of-bounds source_start_sec are rejected
    res_no_aux = check_seam_energy([slots[0]], aux_clips=[])
    assert res_no_aux["aux"] == []

    with pytest.raises(PocketError) as exc_empty:
        check_seam_energy([])
    assert exc_empty.value.code == "invalid_arguments"

    with pytest.raises(PocketError) as exc_oob:
        check_seam_energy([{**slots[0], "source_start_sec": 45.0}])
    assert exc_oob.value.code == "invalid_arguments"


def test_set_export_deliverables_writes_cue_and_tracklist(tmp_path: Path) -> None:
    wav = tmp_path / "full_set_render.wav"
    _write_tone_wav(wav, dur_sec=24.0)
    bm = tmp_path / "build_manifest.json"
    ap = tmp_path / "audition_plan.json"
    bm.write_text(
        json.dumps(
            {
                "slots": [
                    {"label": "Opener", "native_bpm": 128.0, "arr_start_beat": 0.0, "arr_end_beat": 32.0, "transition_mode": "rotary_groove_blend"},
                    {"label": "Closer", "native_bpm": 130.0, "arr_start_beat": 16.0, "arr_end_beat": 48.0, "transition_mode": "rotary_groove_blend"},
                ],
                "aux_clips": [],
            }
        ),
        encoding="utf-8",
    )
    ap.write_text(
        json.dumps({"full_set_render_path": str(wav), "transitions": [{"swap_sec": 12.0}]}),
        encoding="utf-8",
    )
    out = set_export_deliverables(str(bm), str(ap), str(tmp_path / "renders"), title="Test Set", tag="v1")
    assert out["schema"] == "pocket.set-deliverables/v1"
    assert Path(out["cue_path"]).is_file()
    assert Path(out["tracklist_path"]).is_file()
    assert "Opener" in Path(out["tracklist_path"]).read_text(encoding="utf-8")
    assert len(out["slot_rms_dbfs"]) == 2

    names = {c["public_tool"] for c in capabilities_list(domain="set", limit=50)["capabilities"]}
    assert "check_seam_energy" in names and "set_export_deliverables" in names

    # Refuses overwriting existing deliverables for the same title+tag
    with pytest.raises(PocketError, match="will not be overwritten") as exc_dup:
        set_export_deliverables(str(bm), str(ap), str(tmp_path / "renders"), title="Test Set", tag="v1")
    assert exc_dup.value.code == "io_error"
