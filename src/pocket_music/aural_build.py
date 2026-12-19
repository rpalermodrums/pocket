# SPDX-License-Identifier: AGPL-3.0-only
"""Build a whole-recording AURAL edition and index compatible Peek evidence."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Literal

import numpy as np
import soundfile as sf

from . import aural_signal, aural_store, peek
from .artifact_store import ArtifactHandle
from .assets import identify_audio
from .aural_boundaries import BoundaryAttacks
from .errors import PocketError

_PEEK_LAYERS = ("rhythm.attack", "rhythm.tempo", "rhythm.phase", "harmony.chroma", "structure.repeat")
_PEEK_CROP_SECONDS = 60


def _object(value, label):
    if not isinstance(value, dict):
        raise PocketError(f"Expected a Peek object at {label}")
    return value


def _rows(value, label):
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise PocketError(f"Expected a Peek array of objects at {label}")
    return value


def _finite(value, label):
    if type(value) not in (float, int) or not math.isfinite(value):
        raise PocketError(f"Expected a finite Peek number at {label}")
    return value


def _frame(value, label):
    if type(value) is not int:
        raise PocketError(f"Expected a Peek source frame integer at {label}")
    return value


def _bounds(start, end, lower, upper):
    if not lower <= start < end <= upper:
        raise PocketError("Peek interval is empty or outside its declared source/crop")
    return start, end


def _seconds_frame(seconds, rate):
    # Peek emits seconds even for integer sample boundaries. Nearest frame,
    # ties to even; retain the original estimate in the record and document.
    return round(_finite(seconds, "seconds") * rate)


def _read_map(path):
    try:
        with Path(path).expanduser().open(encoding="utf-8") as stream:
            item = json.load(stream)
    except (ValueError, OSError, UnicodeError) as exc:
        raise PocketError(f"Cannot read Peek JSON: {exc}") from exc
    item = _object(item, "root")
    if item.get("schema") == "pocket.portable-audio-analysis/v1":
        item = _object(item.get("analysis"), "analysis")
    return item


def _index_rhythm(rhythm, add, rate, end):
    if not isinstance(rhythm.get("status"), str) or "selected_pulse_grid" not in rhythm:
        raise PocketError("Peek rhythm requires a status and selected_pulse_grid (or null)")
    add("rhythm.tempo", "hypothesis", "/rhythm", {"kind": "status", "status": rhythm["status"]})
    selected = rhythm["selected_pulse_grid"]
    if selected is not None:
        _finite(_object(selected, "selected_pulse_grid").get("bpm"), "selected_pulse_grid.bpm")
        add(
            "rhythm.tempo",
            "hypothesis",
            "/rhythm/selected_pulse_grid",
            {**selected, "kind": "selected_pulse_grid"},
        )
    for key in ("tempo_candidates", "counting_alternatives"):
        for index, row in enumerate(_rows(rhythm.get(key), key)):
            _finite(row.get("bpm"), f"{key}.bpm")
            add("rhythm.tempo", "hypothesis", f"/rhythm/{key}/{index}", {**row, "kind": key})
    for index, row in enumerate(_rows(rhythm.get("local_windows"), "rhythm.local_windows")):
        lo = _seconds_frame(row.get("source_start_seconds"), rate)
        hi = _seconds_frame(row.get("source_end_seconds"), rate)
        # Older Peek includes a local fit whose nominal eight-second window
        # overhangs the crop by <1 ms at an almost-exact four-second step.
        if end < hi <= end + math.ceil(rate * 0.001):
            hi = end
        add(
            "rhythm.tempo",
            "hypothesis",
            f"/rhythm/local_windows/{index}",
            {**row, "kind": "local_window"},
            (lo, hi),
        )

    for key in ("acoustic_phase_candidates", "bar_interpretations"):
        for index, row in enumerate(_rows(rhythm.get(key, []), key)):
            add("rhythm.phase", "hypothesis", f"/rhythm/{key}/{index}", {**row, "kind": key})
    for key in ("bar_phase_status", "drift", "phase_count_continuity", "crop_stability"):
        value = rhythm.get(key)
        if value is None:
            continue
        if key == "bar_phase_status":
            if not isinstance(value, str):
                raise PocketError("Invalid Peek bar phase status")
            evidence = {"status": value}
        else:
            value = _object(value, key)
            # Large per-band arrays and independent refits remain in the document.
            evidence = {k: v for k, v in value.items() if not isinstance(v, (dict, list))}
            if key == "drift" and "local_bpm_range" in value:
                evidence["local_bpm_range"] = value["local_bpm_range"]
        add("rhythm.phase", "hypothesis", f"/rhythm/{key}", {**evidence, "kind": key})
    for parent, child in (("phase_count_continuity", "change_intervals"), ("crop_stability", "checks")):
        section = rhythm.get(parent)
        if section is None:
            continue
        for index, row in enumerate(_rows(section.get(child, []), f"{parent}.{child}")):
            lo = _frame(row.get("source_start_frame"), "source_start_frame")
            hi = _frame(row.get("source_end_frame_exclusive"), "source_end_frame_exclusive")
            add(
                "rhythm.phase",
                "hypothesis",
                f"/rhythm/{parent}/{child}/{index}",
                {**row, "kind": child},
                (lo, hi),
            )


def _project_map(report, source, writer, boundaries=()):
    if report.get("schema") != peek.SCHEMA:
        raise PocketError("Unsupported Peek track-map schema")
    asset = _object(report.get("asset"), "asset")
    rate = source["sample_rate"]
    if (
        asset.get("sha256") != source["sha256"]
        or any(_frame(asset.get(key), key) != source[key] for key in ("frames", "channels", "sample_rate"))
        or ("asset_id" in asset and asset["asset_id"] != "sha256:" + source["sha256"])
    ):
        raise PocketError("Peek evidence does not match source identity or geometry")
    region = _object(report.get("region"), "region")
    start, end = _bounds(
        _frame(region.get("start_frame"), "region.start_frame"),
        _frame(region.get("end_frame_exclusive"), "region.end_frame_exclusive"),
        0,
        source["frames"],
    )
    if (
        _frame(region.get("frames"), "region.frames") != end - start
        or _seconds_frame(region.get("start_seconds"), rate) != start
        or _seconds_frame(region.get("end_seconds"), rate) != end
    ):
        raise PocketError("Inconsistent Peek region frame and second coordinates")
    version = _object(report.get("provenance"), "provenance").get("analysis_version")
    if not isinstance(version, str) or not version.strip():
        raise PocketError("Peek evidence requires its analysis version")
    producer = f"pocket.peek/{version}"
    _object(report.get("signal"), "signal")
    onsets = _object(report.get("onsets"), "onsets")
    rhythm = _object(report.get("rhythm"), "rhythm")
    harmony = _object(report.get("harmony"), "harmony")
    repeats = _object(report.get("repetitions"), "repetitions")
    portable_asset = {key: value for key, value in asset.items() if key not in ("local_path", "filename")}
    doc = writer.document(peek.SCHEMA, {**report, "asset": portable_asset})
    for layer in _PEEK_LAYERS:
        writer.cover(layer, producer, start, end)

    def add(layer, basis, pointer, value, bounds=(start, end)):
        lo, hi = _bounds(*bounds, start, end)
        writer.record(layer, producer, basis, lo, hi, {**value, "document_id": doc, "pointer": pointer})

    for index, row in enumerate(_rows(onsets.get("events"), "onsets.events")):
        pos = _frame(row.get("source_frame"), "onsets.events.source_frame")
        if _seconds_frame(row.get("source_seconds"), rate) != pos:
            raise PocketError("Inconsistent Peek attack frame and seconds")
        _finite(row.get("strength_relative"), "strength_relative")
        if not any(boundary.replaces(row, start) for boundary in boundaries):
            add("rhythm.attack", "measurement", f"/onsets/events/{index}", row, (pos, pos + 1))
    _index_rhythm(rhythm, add, rate, end)

    for index, row in enumerate(_rows(harmony.get("windows"), "harmony.windows")):
        if "pitch_class_energy" not in row or not isinstance(row.get("status"), str):
            raise PocketError("Malformed Peek pitch-class window")
        energy = row["pitch_class_energy"]
        if energy is not None:
            if (
                harmony.get("pitch_class_order") != list(peek._PITCH_NAMES)
                or not isinstance(energy, list)
                or len(energy) != 12
            ):
                raise PocketError("Expected twelve Peek pitch classes in C through B order")
            for pc in energy:
                _finite(pc, "pitch_class_energy")
        bounds = (
            _seconds_frame(row.get("source_start_seconds"), rate),
            _seconds_frame(row.get("source_end_seconds"), rate),
        )
        add("harmony.chroma", "measurement", f"/harmony/windows/{index}", row, bounds)

    for index, row in enumerate(_rows(repeats.get("candidates"), "repetitions.candidates")):
        duration = _finite(row.get("duration_seconds"), "duration_seconds")
        _finite(row.get("feature_cosine_similarity"), "feature_cosine_similarity")
        for occurrence in ("a", "b"):
            time = _finite(row.get(f"source_{occurrence}_start_seconds"), "repeat start")
            bounds = (_seconds_frame(time, rate), _seconds_frame(time + duration, rate))
            add(
                "structure.repeat",
                "hypothesis",
                f"/repetitions/candidates/{index}",
                {**row, "occurrence": occurrence},
                bounds,
            )


def _stat_key(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _should_preload_pcm(
    profile: str,
    include_drum_bands: bool,
    include_polyphonic_notes: bool,
    track_map_paths: list[str] | None,
) -> bool:
    return (
        profile == "dj_prep"
        or include_drum_bands
        or include_polyphonic_notes
        or (profile == "musical" and not track_map_paths)
    )


def _load_validated_pcm(audio: Path, source: dict) -> tuple[np.ndarray, int]:
    try:
        pcm, read_rate = sf.read(str(audio), dtype="float64", always_2d=True)
    except (OSError, sf.SoundFileError, RuntimeError) as exc:
        raise PocketError(f"Cannot decode audio for AURAL build: {exc}") from exc
    if (
        read_rate != source["sample_rate"]
        or pcm.ndim != 2
        or pcm.shape != (source["frames"], source["channels"])
    ):
        raise PocketError("Decoded audio geometry does not match identified source")
    if not np.isfinite(pcm).all():
        raise PocketError("Audio contains nonfinite samples")
    pcm.setflags(write=False)
    return pcm, int(read_rate)


def aural_build(
    *,
    path: str,
    output_path: str,
    profile: Literal["signal", "musical", "dj_prep"] = "musical",
    track_map_paths: list[str] | None = None,
    annotations_path: str | None = None,
    note_store_root: str | None = None,
    note_hypotheses: ArtifactHandle | None = None,
    include_drum_bands: bool = False,
    include_polyphonic_notes: bool = False,
    bpm_hint: float | None = None,
    style_family: str | None = None,
    beats_per_bar: int = 4,
    signal_version: Literal["v1", "v2"] | None = None,
) -> dict:
    """Build a fresh, relocatable AURAL file from audio and optional source-bound records."""
    if profile not in ("signal", "musical", "dj_prep"):
        raise PocketError("Expected AURAL profile signal, musical, or dj_prep")
    if type(include_drum_bands) is not bool:
        raise PocketError("include_drum_bands must be a boolean")
    if type(include_polyphonic_notes) is not bool:
        raise PocketError("include_polyphonic_notes must be a boolean")
    if signal_version not in (None, "v1", "v2"):
        raise PocketError("signal_version must be 'v1', 'v2', or None")
    if track_map_paths is not None and (
        not isinstance(track_map_paths, list) or any(not isinstance(p, str) or not p for p in track_map_paths)
    ):
        raise PocketError("track_map_paths must be a list of Peek JSON paths")
    if not isinstance(path, str) or not path or not isinstance(output_path, str) or not output_path:
        raise PocketError("path and output_path must be nonempty file paths")
    if annotations_path is not None and (not isinstance(annotations_path, str) or not annotations_path):
        raise PocketError("annotations_path must be a file path")
    if (note_store_root is None) != (note_hypotheses is None):
        raise PocketError("Supply both note_store_root and note_hypotheses for a retained note revision")
    if note_store_root is not None and (not isinstance(note_store_root, str) or not note_store_root.strip()):
        raise PocketError("note_store_root must be a nonempty directory path")
    audio = Path(path).expanduser().resolve()
    use_dj_prep = profile == "dj_prep"
    resolved_signal = (
        aural_signal.PRODUCER_V2
        if (signal_version == "v2" or (signal_version is None and use_dj_prep))
        else aural_signal.PRODUCER
    )
    run_drum_bands = include_drum_bands or use_dj_prep
    try:
        before = audio.stat()
        asset = identify_audio(audio)
        source = {k: asset[k] for k in ("sha256", "frames", "channels", "sample_rate", "format", "subtype")}
        imported = len(track_map_paths or [])
        generated = 0
        drum_grid_summary = None
        dropout_summary = None
        loudness_summary = None
        boundary_summary = None
        harmony_summary = None
        polyphonic_notes_summary = None
        with aural_store.new_record(output_path, source) as writer:
            preloaded_pcm = (
                _load_validated_pcm(audio, source)
                if _should_preload_pcm(profile, include_drum_bands, include_polyphonic_notes, track_map_paths)
                else None
            )
            low_windows = aural_signal.write_signal(
                str(audio),
                source,
                writer,
                producer=resolved_signal,
                collect_low_windows=use_dj_prep,
                preloaded_pcm=preloaded_pcm,
            )
            if use_dj_prep and low_windows is not None:
                dropout_summary = aural_signal.write_low_end_dropouts(writer, source, low_windows)
            if use_dj_prep:
                loudness_summary = aural_signal.write_loudness_profile(
                    str(audio), source, writer, preloaded_pcm=preloaded_pcm
                )
            if track_map_paths:
                for map_path in track_map_paths:
                    _project_map(_read_map(map_path), source, writer)
            elif profile in ("musical", "dj_prep"):
                block = _PEEK_CROP_SECONDS * source["sample_rate"]
                previous = None
                for start in range(0, source["frames"], block):
                    stop = min(start + block, source["frames"])
                    boundary = (
                        BoundaryAttacks.measure(audio, source, stop, preloaded_pcm=preloaded_pcm)
                        if stop < source["frames"]
                        else None
                    )
                    report = peek._analyze_crop(
                        audio, asset, before, start, stop, None, 4, preloaded_pcm=preloaded_pcm
                    )
                    _project_map(
                        report, source, writer, tuple(b for b in (previous, boundary) if b is not None)
                    )
                    if boundary is not None:
                        boundary.write(writer, source)
                    previous = boundary
                    generated += 1
            if run_drum_bands:
                from .aural_drum_grid import write_drum_band_grid

                drum_grid_summary = write_drum_band_grid(
                    str(audio),
                    source,
                    writer,
                    bpm_hint=bpm_hint,
                    style_family=style_family,
                    beats_per_bar=beats_per_bar,
                    preloaded_pcm=preloaded_pcm,
                )
            if use_dj_prep:
                from .aural_harmony import write_chroma_profile
                from .aural_music_dsp import analyze_boundaries_only

                top_g = (drum_grid_summary or {}).get("top_hypothesis") or {}
                top_bpm = float(top_g["bpm"]) if top_g.get("bpm") else None
                top_orig = (
                    float(top_g["origin_frame"]) / float(source["sample_rate"])
                    if top_g.get("origin_frame") is not None
                    else 0.0
                )
                harmony_summary = write_chroma_profile(
                    str(audio),
                    source,
                    writer,
                    bpm=top_bpm,
                    origin_sec=top_orig,
                    preloaded_pcm=preloaded_pcm,
                )
                boundary_summary = analyze_boundaries_only(
                    str(audio),
                    source["sample_rate"],
                    0,
                    source["frames"],
                    writer,
                    "pocket.music/v1/master",
                    scope="master",
                    preloaded_pcm=preloaded_pcm,
                )
            if include_polyphonic_notes:
                from .aural_polyphonic_dsp import analyze_polyphonic_notes

                polyphonic_notes_summary = analyze_polyphonic_notes(
                    str(audio),
                    source["sample_rate"],
                    0,
                    source["frames"],
                    writer,
                    scope="master",
                    preloaded_pcm=preloaded_pcm,
                )
            if annotations_path is not None:
                aural_store.import_annotations(annotations_path, source, writer)
            if note_hypotheses is not None:
                from .aural_notes import import_note_history

                note_summary = import_note_history(note_store_root, note_hypotheses, source, writer)
            if _stat_key(audio.stat()) != _stat_key(before):
                raise PocketError("Source changed during AURAL build")
    except PocketError:
        raise
    except (OSError, UnicodeError, ValueError, OverflowError, sf.SoundFileError, RuntimeError) as exc:
        raise PocketError(f"Cannot build AURAL: {exc}") from exc
    return {
        "schema": "pocket.aural-build/v1",
        "format": "pocket.aural/v1",
        "source": source,
        "profile": profile,
        "signal_producer": resolved_signal,
        "generated_peek_crops": generated,
        "imported_peek_crops": imported,
        **({"drum_grid": drum_grid_summary} if drum_grid_summary is not None else {}),
        **({"harmony_profile": harmony_summary} if harmony_summary is not None else {}),
        **({"low_end_dropouts": dropout_summary} if dropout_summary is not None else {}),
        **({"loudness_profile": loudness_summary} if loudness_summary is not None else {}),
        **({"structure_boundaries": boundary_summary} if boundary_summary is not None else {}),
        **({"polyphonic_notes": polyphonic_notes_summary} if polyphonic_notes_summary is not None else {}),
        **({"notes": note_summary} if note_hypotheses is not None else {}),
    }
