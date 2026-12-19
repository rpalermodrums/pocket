# SPDX-License-Identifier: AGPL-3.0-only
"""Add source-bound musical evidence to a closed offline or live-sealed AURAL edition."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .assets import _stamp, identify_audio, sha256_file
from .aural_store import _bounds, _encode, _integer, _reader, _text, extend_record, import_annotations
from .errors import PocketError

_METHOD = "pocket.music/v1/"
_RUN = "pocket.aural-enrichment/v1"
_UNITS = {
    "pitch.f0": "Periodic fundamental in Hz, continuous MIDI relative to A4=440 Hz, cents relative to "
    "nearest_midi_note. Periodicity is normalized autocorrelation; the power fraction is the "
    "portion explained at the estimated fundamental.",
    "harmony.chord": "Two ranked equal-tempered major/minor triad templates. Scores are fractions of "
    "local retained pitch-class energy. Margin is the difference in scores.",
    "structure.boundary": "A one-frame acoustic change candidate. Novelty combines adjacent contexts' "
    "pitch-class, spectral band and level distances on a 0–1 scale.",
}


def _load_stems(path, source):
    manifest = Path(path).expanduser().resolve()
    data = json.loads(manifest.read_bytes())
    if (
        not isinstance(data, dict)
        or data.get("schema") != "pocket.aural-stems/v1"
        or data.get("source_sha256") != source["sha256"]
        or data.get("sample_rate") != source["sample_rate"]
    ):
        raise PocketError("Stem manifest must identify the master recording hash and sample rate")
    attribution = data.get("alignment_producer")
    _text(attribution, "alignment_producer")
    items = data.get("stems")
    if not isinstance(items, list) or not 1 <= len(items) <= 32:
        raise PocketError("Supply between one and 32 attributed stem prints")
    seen = {"master"}
    stems = []
    for item in items:
        if not isinstance(item, dict):
            raise PocketError("A stem must be a print descriptor")
        scope = item.get("id")
        if not isinstance(scope, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", scope) or scope in seen:
            raise PocketError("Use distinct stem ids of 1 to 64 letters, digits, underscores or hyphens")
        seen.add(scope)
        for field in ("label", "role", "origin", "path"):
            _text(item.get(field), field, 4096 if field == "path" else 160)
        kind = item.get("kind")
        if kind not in ("session_stem", "separation_estimate", "deck_print"):
            raise PocketError("Unknown kind of stem print")
        if kind == "separation_estimate":
            _text(item.get("separation_method"), "separation_method")
        if "instrument" in item:
            _text(item["instrument"], "instrument")
        origin = item.get("origin_frame")
        _integer(origin, -(2**63), 2**63 - 1, "origin_frame")
        audio = (manifest.parent / Path(item["path"]).expanduser()).resolve()
        stamp = _stamp(audio)
        asset = identify_audio(audio)
        if item.get("sha256") != asset["sha256"] or asset["sample_rate"] != source["sample_rate"]:
            raise PocketError("Stem print bytes or rate differ from the declared alignment")
        card = {
            k: item[k]
            for k in ("label", "role", "kind", "origin", "origin_frame", "instrument", "separation_method")
            if k in item
        }
        card.update(
            scope=scope,
            sha256=asset["sha256"],
            channels=asset["channels"],
            frames=asset["frames"],
            alignment_producer=attribution,
        )
        stems.append((audio, stamp, card))
    return stems


def _analyze(writer, audio, rate, lo, hi, scope, card, origin, doc_id, index):
    from .aural_music_dsp import analyze_music

    producer = _METHOD + scope
    # Reject overlapping reruns of the same method and print. Neighboring targeted passes stay legal.
    for (run,) in writer.db.execute("SELECT value FROM documents WHERE kind=?", (_RUN,)):
        entry = json.loads(run)
        for previous in entry["passes"]:
            if previous["producer"] == producer:
                if previous["print"] != card:
                    raise PocketError("A music scope already identifies a different print or attribution")
                start, stop = previous["master_frames"]
                if start < hi and lo < stop:
                    raise PocketError("This musical producer already analyzed an overlapping interval")
    result = analyze_music(
        audio,
        rate,
        lo - origin,
        hi - origin,
        writer,
        producer,
        scope,
        origin,
        evidence_ref={"document_id": doc_id, "pointer": f"/passes/{index}"},
    )
    return {"producer": producer, "master_frames": [lo, hi], "print": card, "analysis": result}


def aural_enrich(
    *,
    path: str,
    audio_path: str,
    output_path: str,
    start_frame: int = 0,
    end_frame: int | None = None,
    analyze_master: bool = True,
    stems_path: str | None = None,
    annotations_path: str | None = None,
    harmony_profile: str = "triad_v1",
    beat_grid: dict | None = None,
    key_context: dict | None = None,
    include_polyphonic_notes: bool = False,
) -> dict:
    """Publish a child edition with musical hypotheses from a chosen passage, aligned prints or annotations."""
    if type(analyze_master) is not bool:
        raise PocketError("analyze_master must be a boolean")
    if type(include_polyphonic_notes) is not bool:
        raise PocketError("include_polyphonic_notes must be a boolean", code="invalid_arguments")
    if harmony_profile not in ("triad_v1", "jazz_v1"):
        raise PocketError("harmony_profile must be 'triad_v1' or 'jazz_v1'", code="invalid_arguments")
    if not (analyze_master or stems_path or annotations_path or include_polyphonic_notes):
        raise PocketError("Select a master, stem, polyphonic note or annotation input")
    for name, arg in (("path", path), ("audio_path", audio_path), ("output_path", output_path)):
        _text(arg, name, 4096)
    try:
        parent_path = Path(path).expanduser().resolve()
        audio = Path(audio_path).expanduser().resolve()
        inputs = {p: _stamp(p) for p in (parent_path, audio)}
        with _reader(parent_path) as (parent, meta):
            asset = identify_audio(audio)
            source = meta["source"]
            if any(asset[key] != source[key] for key in ("sha256", "sample_rate", "channels", "frames")):
                raise PocketError("Audio bytes and geometry must match the parent recording")
            end = source["frames"] if end_frame is None else end_frame
            _bounds(start_frame, end, source["frames"])
            rate = source["sample_rate"]
            stems = []
            for file in (stems_path, annotations_path):
                if file is not None:
                    _text(file, "input path", 4096)
                    inputs[Path(file).expanduser().resolve()] = _stamp(Path(file).expanduser())
            if stems_path is not None:
                stems = _load_stems(stems_path, source)
            with extend_record(parent, meta, output_path) as (writer, edition):
                passes = []
                doc_id = writer.document(_RUN, {"passes": []})
                if analyze_master:
                    if harmony_profile == "jazz_v1":
                        from .aural_jazz_harmony import PRODUCER_BASE, analyze_jazz_harmony

                        jazz_res = analyze_jazz_harmony(
                            audio,
                            rate,
                            start_frame,
                            end,
                            writer,
                            scope="master",
                            origin=0,
                            beat_grid=beat_grid,
                            key_context=key_context,
                            parent_db=parent,
                            evidence_ref={"document_id": doc_id, "pointer": "/passes/0"},
                        )
                        passes.append(
                            {
                                "producer": f"{PRODUCER_BASE}/master",
                                "master_frames": [start_frame, end],
                                "print": {"sha256": source["sha256"]},
                                "analysis": jazz_res,
                            }
                        )
                    else:
                        passes.append(
                            _analyze(
                                writer,
                                audio,
                                rate,
                                start_frame,
                                end,
                                "master",
                                {"sha256": source["sha256"]},
                                0,
                                doc_id,
                                0,
                            )
                        )
                if include_polyphonic_notes:
                    from .aural_polyphonic_dsp import analyze_polyphonic_notes

                    p_idx = len(passes)
                    poly_res = analyze_polyphonic_notes(
                        str(audio),
                        rate,
                        start_frame,
                        end,
                        writer,
                        scope="master",
                        origin=0,
                        evidence_ref={"document_id": doc_id, "pointer": f"/passes/{p_idx}"},
                    )
                    passes.append(
                        {
                            "producer": poly_res["producer"],
                            "master_frames": [start_frame, end],
                            "print": {"sha256": source["sha256"]},
                            "analysis": poly_res,
                        }
                    )
                for stem, stamp, card in stems:
                    inputs[stem] = stamp
                    origin = card["origin_frame"]
                    lo, hi = max(start_frame, origin), min(end, origin + card["frames"])
                    if lo >= hi:
                        raise PocketError("Stem print does not intersect the requested master interval")
                    scope = card["scope"]
                    index = len(passes)
                    passes.append(_analyze(writer, stem, rate, lo, hi, scope, card, origin, doc_id, index))
                    producer = card["alignment_producer"]
                    attribution = {**card, "document_id": doc_id, "pointer": f"/passes/{index}/print"}
                    writer.record("source.track", producer, "authored", lo, hi, attribution)
                    writer.cover("source.track", producer, lo, hi)
                    if "instrument" in card:
                        basis = "hypothesis" if card["kind"] == "separation_estimate" else "authored"
                        writer.record(
                            "source.instrument",
                            producer,
                            basis,
                            lo,
                            hi,
                            {**attribution, "label": card["instrument"]},
                        )
                        writer.cover("source.instrument", producer, lo, hi)
                count = 0
                if annotations_path is not None:
                    count = import_annotations(
                        Path(annotations_path).expanduser(),
                        source,
                        writer,
                        interval=(start_frame, end),
                        skip_existing=True,
                    )
                run = {
                    "parent_edition": meta["recording_id"],
                    "recording_id": edition,
                    "source_sha256": source["sha256"],
                    "passes": passes,
                    "annotations_added": count,
                }
                if annotations_path is not None:
                    run["annotations_sha256"] = sha256_file(annotations_path)
                if stems_path is not None:
                    run["stems_manifest_sha256"] = sha256_file(stems_path)
                writer.db.execute(
                    "UPDATE documents SET value=? WHERE id=?",
                    (_encode({**run, "schema": _RUN, "units": _UNITS}), doc_id),
                )
                if any(_stamp(p) != stamp for p, stamp in inputs.items()):
                    raise PocketError("Enrichment input changed during analysis")
        return {"schema": "pocket.aural-enrich/v1", **run, "document_id": doc_id}
    except PocketError:
        raise
    except (OSError, ValueError, TypeError, UnicodeError, OverflowError) as exc:
        raise PocketError(f"Cannot enrich AURAL edition: {exc}") from exc
