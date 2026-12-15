# SPDX-License-Identifier: AGPL-3.0-only
"""Project one verified revision of Pocket's native learned-note evidence into AURAL."""

from __future__ import annotations

from .artifact_store import read_record, verification_scope
from .audio_note_corrections import _load as load_note_history
from .audio_note_hypotheses import ANALYSIS_SCHEMA, MODEL_SCHEMA, SCHEMA
from .errors import PocketError

_LAYERS = {
    "note_hypothesis": "pitch.note",
    "attack": "rhythm.attack",
    "pulse_candidate": "rhythm.tempo",
    "phrase_anchor": "structure.phrase",
}
_STATUS_LAYER = "x.pocket.note_analysis"


def import_note_history(store_root, handle, source, writer):
    """Validate immutable native evidence, reusing the verified bytes for extraction."""
    if not isinstance(handle, dict) or handle.get("artifact_schema") != SCHEMA:
        raise PocketError("Expected a retained pocket.audio-note-hypotheses/v1 revision")
    with verification_scope():
        initial, rows, chain = load_note_history(handle, store_root)
        supplied = initial["source"]
        if any(supplied[key] != source[key] for key in ("sha256", "frames", "channels", "sample_rate")):
            raise PocketError(
                "Note hypotheses belong to another encoded source or source clock", code="source_mismatch"
            )
        analysis = read_record(initial["analysis"], store_root, ANALYSIS_SCHEMA)
        model = read_record(initial["model"], store_root, MODEL_SCHEMA)
    projection = analysis["analysis"]["projection"]
    producer = f"pocket.basic_pitch/{projection['decoder']}"
    lo, hi = supplied["start_frame"], supplied["end_frame_exclusive"]
    history = [
        {
            "sha256": revision["sha256"],
            "revision_index": body["revision_index"],
            "annotation_ids": [r["annotation_id"] for r in body["annotations"]],
        }
        for revision, body in chain
    ]
    # Relative content-addressed descriptors remain useful checkpoints for an
    # independent replay. Exclude the model declaration's host-local paths.
    doc = writer.document(
        "pocket.aural-note-ledger/v1",
        {
            "source": supplied,
            "analysis": analysis["analysis"],
            "transform": analysis["transform"],
            "projection_provenance": analysis.get("projection_provenance"),
            "settings": initial["settings"],
            "analysis_sha256": initial["analysis"]["sha256"],
            "model_sha256": initial["model"]["sha256"],
            "model_adapter": model["declaration"]["adapter"],
            "weights_sha256": model["weights"]["sha256"],
            "runtime_profile_sha256": model["profile_sha256"],
            "qualification_scope": model["qualification_scope"],
            "request_attribution": initial["request_attribution"],
            "limitations": initial["limitations"],
            "revisions": history,
            "annotations": rows,
        },
    )
    initial_count = len(projection["events"])
    status = {
        "status": "candidates" if initial_count else "no_candidates",
        "initial_candidates": initial_count,
        "excluded_candidates": len(projection["excluded"]),
        "corrections": len(rows) - initial_count,
        "decoder": projection["decoder"],
        "document_id": doc,
        "revision_sha256": handle["sha256"],
    }
    writer.cover("pitch.note", producer, lo, hi)
    writer.cover(_STATUS_LAYER, producer, lo, hi)
    writer.record(_STATUS_LAYER, producer, "hypothesis", lo, hi, status)
    timing = {row["event_index"]: row for row in projection["ledger"] if "event_index" in row}

    for index, row in enumerate(rows):
        item = row["annotation"]
        layer = _LAYERS[item["kind"]]
        start = item["source_frame"] if item["kind"] == "attack" else item["start_frame"]
        end = start + 1 if item["kind"] == "attack" else item["end_frame_exclusive"]
        value = {
            **item,
            **{k: v for k, v in row.items() if k != "annotation"},
            "document_id": doc,
            "pointer": f"/annotations/{index}",
        }
        if index < initial_count:
            value["timing"] = timing[index]
            writer.record(layer, producer, "hypothesis", start, end, value)
        else:
            producer_name = "pocket.note-correction/v1"
            writer.cover(layer, producer_name, start, end)
            writer.record(layer, producer_name, "authored", start, end, value)
    return {
        "revision_sha256": handle["sha256"],
        "initial_candidates": initial_count,
        "corrections": len(rows) - initial_count,
        "start_frame": lo,
        "end_frame": hi,
    }
