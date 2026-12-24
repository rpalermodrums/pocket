# SPDX-License-Identifier: AGPL-3.0-only
"""Multi-scale tonal specificity, zoom-out context resolution and split-third dissonance regressions.

All audio is synthesized at runtime; no recordings are read or written outside ``tmp_path``.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from pocket_music.aural_harmony import (
    PITCH_NAMES,
    assess_chroma_dissonance,
    compute_audio_span_chroma,
    estimate_tonal_hypotheses,
    resolve_tonal_context_zoom_out,
)

SR = 24000


def _pc(name: str) -> int:
    return PITCH_NAMES.index(name)


def _vec(**weights: float) -> np.ndarray:
    v = np.zeros(12)
    for name, w in weights.items():
        v[_pc(name.replace("s", "#") if name.endswith("s") and len(name) == 2 else name)] = w
    return v


def _scale_vec(root: str, mode: str, bias: float = 0.01) -> np.ndarray:
    ints = (0, 2, 4, 5, 7, 9, 11) if mode == "maj" else (0, 2, 3, 5, 7, 8, 10)
    weights = (0.26, 0.08, 0.14, 0.09, 0.20, 0.10, 0.05)
    v = np.full(12, bias)
    for i, w in zip(ints, weights, strict=True):
        v[(_pc(root) + i) % 12] += w
    return v


def _hz(midi: int) -> float:
    return 440.0 * 2.0 ** ((midi - 69) / 12.0)


def _tone(midis: list[int], dur: float, amp: float = 0.12, harmonics: int = 4) -> np.ndarray:
    t = np.arange(round(dur * SR)) / SR
    sig = np.zeros_like(t)
    for m in midis:
        for h in range(1, harmonics + 1):
            sig += (amp / h) * np.sin(2.0 * math.pi * _hz(m) * h * t)
    return sig


def _melody(notes: list[int], dur: float, amp: float = 0.2) -> np.ndarray:
    seg = dur / len(notes)
    return np.concatenate([_tone([n], seg, amp=amp) for n in notes])


def _write(path: Path, mono: np.ndarray) -> str:
    sf.write(str(path), np.column_stack([mono, mono]), SR, subtype="PCM_24")
    return str(path)


# F major context: I - ii/V-of-V - V7 - I voicings that pin both tonic and major mode
_F_MAJOR_CHORDS = ([41, 53, 57, 60, 65], [43, 55, 59, 62, 67], [36, 48, 55, 58, 64], [41, 53, 57, 60, 65])


def _f_major_pad(dur: float) -> np.ndarray:
    seg = dur / len(_F_MAJOR_CHORDS)
    return np.concatenate([_tone(c, seg, amp=0.08) for c in _F_MAJOR_CHORDS])


# ---------------------------------------------------------------- tonal specificity metrics


def test_specificity_keys_present_and_drone_is_low_specificity() -> None:
    drone = _vec(F=0.5, C=0.5)
    hyps = estimate_tonal_hypotheses(drone, top_k=3)
    top = hyps[0]
    for key in (
        "hypothesis_margin",
        "mode_certainty",
        "active_pitch_cardinality",
        "low_tonal_specificity",
    ):
        assert key in top
    assert top["mode_certainty"] == 0.0
    assert top["active_pitch_cardinality"] == 2
    assert top["low_tonal_specificity"] is True
    assert top["hypothesis_margin"] == round(hyps[0]["correlation"] - hyps[1]["correlation"], 4)


def test_clear_diatonic_major_is_not_low_specificity() -> None:
    hyps = estimate_tonal_hypotheses(_scale_vec("F", "maj"), top_k=3)
    top = hyps[0]
    assert top["key"] == "F maj"
    assert top["mode_certainty"] >= 0.22
    assert top["hypothesis_margin"] >= 0.055
    assert top["active_pitch_cardinality"] >= 5
    assert top["low_tonal_specificity"] is False


def test_single_hypothesis_margin_defaults_to_zero_and_silence_is_empty() -> None:
    from pocket_music.aural_harmony import _tonal_specificity_metrics

    assert estimate_tonal_hypotheses(np.zeros(12)) == []
    one = [{"correlation": 0.9, "root_pitch_class": 5}]
    metrics = _tonal_specificity_metrics(_scale_vec("F", "maj"), one)
    assert metrics["hypothesis_margin"] == 0.0
    silent = _tonal_specificity_metrics(np.zeros(12), one)
    assert silent["low_tonal_specificity"] is True
    assert silent["active_pitch_cardinality"] == 0


def test_span_chroma_reports_specificity_for_sparse_melody(tmp_path: Path) -> None:
    wav = _write(tmp_path / "melody.wav", _melody([65, 69, 72, 69], 12.0))  # F A C A
    span = compute_audio_span_chroma(wav)
    assert span["low_tonal_specificity"] is True
    assert span["active_pitch_cardinality"] <= 5
    assert span["hypothesis_margin"] >= 0.0
    # Existing keys are untouched.
    for key in ("top_key", "tonal_confidence", "tonal_salient", "pitch_class_profile", "tonal_hypotheses"):
        assert key in span


def test_too_short_span_keeps_schema_and_is_low_specificity(tmp_path: Path) -> None:
    wav = _write(tmp_path / "blip.wav", _tone([65], 1.0))
    span = compute_audio_span_chroma(wav, 0.0, 0.002)
    assert span["top_key"] is None
    assert span["low_tonal_specificity"] is True
    assert span["hypothesis_margin"] == 0.0
    assert span["mode_certainty"] == 0.0
    assert span["active_pitch_cardinality"] == 0


# ---------------------------------------------------------------- zoom-out resolver


def test_sparse_melody_zooms_out_to_governing_f_major_context(tmp_path: Path) -> None:
    pad = _f_major_pad(24.0)
    solo = _melody([65, 69, 72, 69, 65, 72], 10.0)  # F A C only
    wav = _write(tmp_path / "solo_in_f.wav", np.concatenate([pad, solo, pad]))
    out = resolve_tonal_context_zoom_out(wav, 25.0, 33.0, bpm=120.0)

    assert out["low_tonal_specificity"] is True
    assert out["zoom_level_used"] in ("neighborhood", "full_timeline")
    assert out["evidence_status"] == "hypothesis"
    assert out["automatic_edit_authorized"] is False
    assert out["local_chroma"]["start_sec"] == pytest.approx(25.0, abs=0.01)
    cand = {c["key"] for c in out["candidate_keys"]}
    assert {"F maj", "D min"} <= cand
    assert out["resolved_top_key"] in ("F maj", "D min")
    assert out["resolved_confidence"] > 0.5
    assert out["governing_section_key"] in ("F maj", "D min", "C maj", "G min", "Bb maj")
    assert out["spans_internal_modulation"] is False


def test_short_span_always_zooms_even_when_locally_confident(tmp_path: Path) -> None:
    wav = _write(tmp_path / "pad.wav", _f_major_pad(48.0))
    short = resolve_tonal_context_zoom_out(wav, 10.0, 16.0)
    assert short["zoom_level_used"] != "local"
    long = resolve_tonal_context_zoom_out(wav, 0.0, 48.0)
    assert long["low_tonal_specificity"] is False
    assert long["zoom_level_used"] == "local"
    assert long["resolved_top_key"] in ("F maj", "D min")
    assert long["automatic_edit_authorized"] is False


def test_zoom_flags_internal_modulation(tmp_path: Path) -> None:
    f_pad = _f_major_pad(32.0)
    e_chords = ([52, 56, 59, 64], [57, 61, 64, 69], [47, 54, 59, 63], [49, 52, 56, 61])
    e_pad = np.concatenate([_tone(c, 8.0, amp=0.08) for c in e_chords])
    wav = _write(tmp_path / "mod.wav", np.concatenate([f_pad, e_pad]))
    out = resolve_tonal_context_zoom_out(wav, 26.0, 38.0, bpm=120.0)
    assert out["spans_internal_modulation"] is True
    assert isinstance(out["timeline_modulation_detected"], bool)


def test_resolver_rejects_missing_file(tmp_path: Path) -> None:
    from pocket_music.errors import PocketError

    with pytest.raises(PocketError):
        resolve_tonal_context_zoom_out(str(tmp_path / "nope.wav"))


def test_resolver_rejects_booleans_nan_out_of_bounds_and_corrupt_files(tmp_path: Path) -> None:
    from pocket_music.errors import PocketError

    wav = _write(tmp_path / "valid.wav", _f_major_pad(16.0))
    bad_file = tmp_path / "corrupt.wav"
    bad_file.write_text("not a wav file", encoding="utf-8")

    with pytest.raises(PocketError, match="Cannot decode"):
        resolve_tonal_context_zoom_out(str(bad_file))
    with pytest.raises(PocketError, match="Cannot decode"):
        compute_audio_span_chroma(str(bad_file))

    for kwargs in (
        {"start_sec": True},
        {"start_sec": -1.0},
        {"start_sec": float("nan")},
        {"start_sec": 20.0},
        {"start_sec": 4.0, "end_sec": 2.0},
        {"end_sec": True},
        {"bpm": True},
        {"bpm": -120.0},
        {"origin_sec": True},
        {"origin_sec": -5.0},
        {"origin_sec": 20.0},
    ):
        with pytest.raises(PocketError):
            resolve_tonal_context_zoom_out(wav, **kwargs)  # type: ignore[arg-type]


# ---------------------------------------------------------------- split-third / color-tone clashes

# Shapes modelled on a solo cello in F minor that also bends to A natural, over a shared F+C drone.
_CELLO_F_MIN = _vec(
    F=0.296,
    C=0.152,
    A=0.114,
    Ab=0.074,
    Cs=0.075,
    G=0.068,
    Bb=0.047,
    Eb=0.042,
    Fs=0.05,
    B=0.042,
    E=0.029,
    D=0.013,
)
_F_MAJ_DECK = _vec(
    F=0.20, D=0.15, C=0.14, A=0.13, Bb=0.15, G=0.10, E=0.02, Eb=0.02, Ab=0.025, Fs=0.01, B=0.015, Cs=0.002
)
_F_MIN_DECK = _vec(
    F=0.18, C=0.16, Bb=0.15, Ab=0.10, Eb=0.12, Cs=0.10, D=0.04, G=0.05, A=0.03, E=0.04, Fs=0.02, B=0.01
)


def test_new_dissonance_keys_are_additive() -> None:
    out = assess_chroma_dissonance(_scale_vec("F", "maj"), _scale_vec("F", "maj"))
    for key in (
        "shared_diatonic_fit",
        "cross_semitone_roughness",
        "excess_roughness",
        "peak_semitone_clash",
        "relative_detune_cents",
        "microtonal_detune_clash",
        "acoustic_clash",
        "split_third_conflict",
        "color_tone_semitone_clash",
    ):
        assert key in out
    empty = assess_chroma_dissonance(np.zeros(12), _scale_vec("F", "maj"))
    assert empty["split_third_conflict"] is False
    assert empty["color_tone_semitone_clash"] == 0.0
    assert empty["acoustic_clash"] is False


def test_solo_cello_over_major_deck_is_split_third_clash() -> None:
    out = assess_chroma_dissonance(_CELLO_F_MIN, _F_MAJ_DECK)
    assert out["split_third_conflict"] is True
    assert out["color_tone_semitone_clash"] > 0.0
    assert out["acoustic_clash"] is True
    # The decks share their F+C drone and plain diatonic fit stays "mostly fine": the older tests alone missed it.
    assert out["peak_semitone_clash"] < 0.085


def test_solo_cello_over_minor_deck_still_clashes_on_natural_sixth_color() -> None:
    out = assess_chroma_dissonance(_CELLO_F_MIN, _F_MIN_DECK)
    assert out["acoustic_clash"] is True
    assert out["split_third_conflict"] is True  # cello A natural vs deck Ab (m3), over shared tonic


def test_split_third_detection_is_symmetric_in_deck_order() -> None:
    ab = assess_chroma_dissonance(_CELLO_F_MIN, _F_MAJ_DECK)
    ba = assess_chroma_dissonance(_F_MAJ_DECK, _CELLO_F_MIN)
    assert ab["split_third_conflict"] is ba["split_third_conflict"] is True


def test_parallel_major_minor_split_third_clashes_but_relative_pairs_do_not() -> None:
    assert (
        assess_chroma_dissonance(_scale_vec("F", "maj"), _scale_vec("F", "min"))["split_third_conflict"]
        is True
    )
    for label, a, b in (
        ("unison", _scale_vec("F", "maj"), _scale_vec("F", "maj")),
        ("minor unison", _scale_vec("F", "min"), _scale_vec("F", "min")),
        ("relative", _scale_vec("F", "maj"), _scale_vec("D", "min")),
        ("fifth neighbor", _scale_vec("C", "maj"), _scale_vec("G", "maj")),
        ("fourth neighbor", _scale_vec("F", "maj"), _scale_vec("Bb", "maj")),
        ("minor fourth neighbor", _scale_vec("D", "min"), _scale_vec("G", "min")),
    ):
        out = assess_chroma_dissonance(a, b)
        assert out["acoustic_clash"] is False, (label, out)
        assert out["split_third_conflict"] is False, (label, out)


def test_cello_does_not_clash_with_itself_or_a_bare_drone() -> None:
    assert assess_chroma_dissonance(_CELLO_F_MIN, _CELLO_F_MIN)["acoustic_clash"] is False
    drone = _vec(F=0.5, C=0.5)
    assert assess_chroma_dissonance(_CELLO_F_MIN, drone)["split_third_conflict"] is False


def test_broadband_percussion_noise_chroma_does_not_fire_new_clash_paths() -> None:
    rng = np.random.default_rng(11)
    noise_a = 1.0 + 0.12 * rng.random(12)
    noise_b = 1.0 + 0.12 * rng.random(12)
    out = assess_chroma_dissonance(noise_a, noise_b)
    assert out["split_third_conflict"] is False
    assert out["color_tone_semitone_clash"] == 0.0
    assert out["acoustic_clash"] is False
