# SPDX-License-Identifier: AGPL-3.0-only
"""Portable, source-frame-indexed AURAL records and bounded read tools."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import tempfile
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from .errors import PocketError

FORMAT = "pocket.aural/v1"
APPLICATION_ID = 0x41555241
LAYERS = {
    "signal.window": "Local level, spectral band power, timbre and channel relationships.",
    "signal.loudness": "K-weighted integrated loudness (LUFS), gated active-body RMS, p9995/true peak, and crest factor.",
    "rhythm.attack": "Detected acoustic attacks and band-relative strengths.",
    "rhythm.tempo": "Competing pulse rates, fits and counting alternatives.",
    "rhythm.phase": "Metrical ambiguity, phase continuity, crop stability and drift.",
    "rhythm.grid": "Whole-recording cross-crop pulse and kick-lock grid hypotheses across counting families.",
    "rhythm.phrase": "Backbeat Beat-1 and candidate 8-bar phrase-boundary hypotheses (never auto-authorizing edits).",
    "harmony.chroma": "Local pitch-class evidence in C through B order.",
    "structure.repeat": "Paired similar-texture spans indexed at each occurrence.",
    "pitch.note": "Attributed note with MIDI pitch and optional cents displacement.",
    "harmony.chord": "Attributed local chord label.",
    "structure.phrase": "Attributed phrase, section or counted landmark.",
    "source.instrument": "Attributed instrument or instrument-family label.",
    "source.track": "Track, stem or deck attribution with explicit origin.",
    "cue": "Authored performance or arrangement cue.",
    "feedback": "Attributed listening judgment over a specific span.",
}
BASES = {"measurement", "hypothesis", "authored", "listener"}
OPTIONAL_LAYERS = {
    "pitch.f0": "Local periodic fundamental estimates on an identified audio scope.",
    "structure.boundary": "Acoustic change points with local evidence and stated resolution.",
}
# Imported and native producers can use different payload shapes on a shared layer.
ANNOTATIONS = {
    "rhythm.tempo": {"hypothesis", "authored"},
    "rhythm.attack": {"measurement", "authored"},
    "pitch.note": {"hypothesis", "authored"},
    "harmony.chord": {"hypothesis", "authored"},
    "structure.phrase": {"hypothesis", "authored", "listener"},
    "source.instrument": {"hypothesis", "authored", "listener"},
    "source.track": {"hypothesis", "authored"},
    "cue": {"authored"},
    "feedback": {"listener"},
}


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _integer(number, low, high, label):
    if type(number) is not int or not low <= number <= high:
        raise PocketError(f"{label} must be an integer in [{low}, {high}]")


def _bounds(start, end, frames):
    _integer(start, 0, frames - 1, "start_frame")
    _integer(end, start + 1, frames, "end_frame")


def _text(value, name, maximum=160):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise PocketError(f"{name} must contain 1 to {maximum} characters")


class _Writer:
    def __init__(self, db, frames):
        self.db = db
        self.frames = frames
        self.pending = []
        db.executemany(
            "INSERT INTO layers(name,description,max_span) VALUES(?,?,0) ON CONFLICT(name) DO NOTHING",
            LAYERS.items(),
        )
        self.spans = dict(db.execute("SELECT name,max_span FROM layers"))

    def _layer(self, name):
        if name not in self.spans:
            if name not in OPTIONAL_LAYERS and (
                not re.fullmatch(r"x\.[a-z0-9_-]+\.[a-z0-9_.-]+", name) or len(name) > 96
            ):
                raise PocketError("Extension layers must use x.<authority>.<name>")
            self.db.execute(
                "INSERT INTO layers(name,description,max_span) VALUES(?,?,0)",
                (name, OPTIONAL_LAYERS.get(name, "Producer extension")),
            )
            self.spans[name] = 0

    def record(self, layer, producer, basis, start, end, value):
        _bounds(start, end, self.frames)
        self._layer(layer)
        _text(producer, "producer")
        if basis not in BASES or not isinstance(value, dict):
            raise PocketError("A record requires a recognized basis and a JSON object")
        _annotation_value(layer, basis, value)
        if layer == "rhythm.attack" and end != start + 1:
            raise PocketError("An attack must occupy one source frame")
        self.spans[layer] = max(self.spans[layer], end - start)
        self.pending.append((layer, producer, basis, start, end, _encode(value)))
        if len(self.pending) >= 512:
            self.flush()

    def flush(self):
        self.db.executemany(
            "INSERT INTO records(layer,producer,basis,start_frame,end_frame,value) VALUES(?,?,?,?,?,?)",
            self.pending,
        )
        self.pending.clear()

    def cover(self, layer, producer, start, end):
        _bounds(start, end, self.frames)
        self._layer(layer)
        _text(producer, "producer")
        self.db.execute(
            "INSERT INTO coverage(layer,producer,start_frame,end_frame) VALUES(?,?,?,?)",
            (layer, producer, start, end),
        )

    def document(self, kind, value):
        return self.db.execute(
            "INSERT INTO documents(kind,value) VALUES(?,?)", (kind, _encode(value))
        ).lastrowid

    def finish(self):
        from .aural_passages import sync_passage_index

        self.flush()
        sync_passage_index(self.db)
        self.db.executemany(
            "UPDATE layers SET max_span=? WHERE name=?", ((span, layer) for layer, span in self.spans.items())
        )


@contextmanager
def _stage(output_path):
    """Stage beside the destination; publish the closed, committed database without clobbering."""
    target = Path(output_path).expanduser().absolute()
    if target.exists() or target.is_symlink():
        raise PocketError("AURAL destination already exists")
    try:
        with tempfile.TemporaryDirectory(prefix=".aural-", dir=target.parent) as directory:
            staged = Path(directory) / "record"
            with closing(sqlite3.connect(staged)) as db, db:
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA trusted_schema=OFF")
                yield db
            os.link(staged, target)
    except FileExistsError as exc:
        raise PocketError("AURAL destination already exists") from exc
    except (OSError, sqlite3.Error) as exc:
        raise PocketError(f"Could not create AURAL record: {exc}") from exc


@contextmanager
def new_record(output_path, source):
    with _stage(output_path) as db:
        db.executescript(Path(__file__).with_name("aural.sql").read_text())
        public_source = {k: source[k] for k in ("sha256", "sample_rate", "channels", "frames")}
        public_source.update((k, source[k]) for k in ("format", "subtype") if k in source)
        vocabulary = json.loads(Path(__file__).with_name("aural-vocabulary.json").read_text(encoding="utf-8"))
        meta = {
            "format": FORMAT,
            "source": public_source,
            "recording_id": uuid.uuid4().hex,
            "vocabulary": vocabulary,
        }
        db.executemany("INSERT INTO meta VALUES(?,?)", ((k, _encode(v)) for k, v in meta.items()))
        writer = _Writer(db, source["frames"])
        yield writer
        writer.finish()


@contextmanager
def extend_record(parent, meta, output_path):
    """Preserve the parent's SQL contents and evidence IDs while creating a distinct edition."""
    with _stage(output_path) as db:
        parent.backup(db)
        edition = uuid.uuid4().hex
        db.execute("UPDATE meta SET value=? WHERE key='recording_id'", (_encode(edition),))
        writer = _Writer(db, meta["source"]["frames"])
        yield writer, edition
        writer.finish()


def _annotation_value(layer, basis, value):
    if layer in ANNOTATIONS and basis not in ANNOTATIONS[layer]:
        raise PocketError(f"Invalid basis for {layer}")
    if layer == "pitch.f0":
        hz = value.get("hz")
        if type(hz) not in (float, int) or not math.isfinite(hz) or hz <= 0:
            raise PocketError("Fundamental frequency hz must be a positive finite number")
    if layer == "rhythm.tempo":
        if "bpm" in value or basis == "authored":
            bpm = value.get("bpm")
            if type(bpm) not in (float, int) or not math.isfinite(bpm) or bpm <= 0:
                raise PocketError("Tempo bpm must be a positive finite number")
        if "count_unit" in value:
            _text(value["count_unit"], "count_unit")
    elif layer == "pitch.note":
        _integer(value.get("midi_note"), 0, 127, "midi_note")
        cents = value.get("cents", 0)
        if type(cents) not in (float, int) or not math.isfinite(cents):
            raise PocketError("cents must be finite")
    elif layer in ANNOTATIONS and layer != "rhythm.attack":
        _text(value.get("label"), "label", 4096)
        if layer == "harmony.chord" and "chord" in value:
            from .harmony_model import validate_attribution, validate_key_context, validate_structured_chord
            validated = validate_structured_chord(value["chord"], label="harmony.chord.chord")
            if value["label"] != validated["symbol"]:
                raise PocketError(
                    f"harmony.chord label {value['label']!r} disagrees with chord.symbol {validated['symbol']!r}",
                    code="invalid_arguments",
                )
            if value.get("key_context") is not None:
                validate_key_context(value["key_context"], label="harmony.chord.key_context")
            if "attribution" in value and value["attribution"] is not None:
                if isinstance(value["attribution"], dict):
                    validate_attribution(value["attribution"], label="harmony.chord.attribution")
                else:
                    _text(value["attribution"], "attribution")
    elif layer == "harmony.chroma" and "bass_chroma" in value and "upper_chroma" in value:
        for vec_name in ("bass_chroma", "upper_chroma"):
            vec = value.get(vec_name)
            if (
                not isinstance(vec, list)
                or len(vec) != 12
                or any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x < 0 for x in vec)
            ):
                raise PocketError(f"harmony.chroma.{vec_name} must be 12 finite nonnegative numbers", code="invalid_arguments")
        if not isinstance(value.get("bass_salient"), bool):
            raise PocketError("harmony.chroma.bass_salient must be boolean", code="invalid_arguments")
        toc = value.get("tuning_offset_cents", 0.0)
        if isinstance(toc, bool) or not isinstance(toc, (int, float)) or not math.isfinite(toc):
            raise PocketError("harmony.chroma.tuning_offset_cents must be finite numeric", code="invalid_arguments")
    if layer == "source.track":
        _text(value.get("role"), "role")
        _text(value.get("origin"), "origin")


def import_annotations(path, source, writer, *, interval=None, skip_existing=False):
    """Apply explicit external annotations to the identified recording at build time."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise PocketError(f"Cannot read annotation document: {exc}") from exc
    if (
        not isinstance(data, dict)
        or data.get("schema") != "pocket.aural-annotations/v1"
        or data.get("source_sha256") != source["sha256"]
        or not isinstance(data.get("records"), list)
    ):
        raise PocketError("Annotation input requires the v1 schema, matching source_sha256 and records array")
    added = 0
    for row in data["records"]:
        if not isinstance(row, dict) or row.keys() != {
            "layer",
            "producer",
            "basis",
            "start_frame",
            "end_frame",
            "value",
        }:
            raise PocketError("Invalid annotation record fields")
        layer, value = row["layer"], row["value"]
        if not isinstance(layer, str) or not isinstance(value, dict) or not isinstance(row["basis"], str):
            raise PocketError("Invalid annotation layer, basis or value")
        if row["basis"] not in ANNOTATIONS.get(layer, BASES if layer.startswith("x.") else ()):
            raise PocketError(f"Unsupported annotation layer or basis: {layer}")
        if {"document_id", "pointer"} & value.keys():
            raise PocketError("Edition-local evidence references cannot be supplied in external annotations")
        if layer == "rhythm.tempo" and "bpm" not in value:
            raise PocketError("External tempo annotations require bpm")
        lo, hi = row["start_frame"], row["end_frame"]
        _bounds(lo, hi, source["frames"])
        if interval is not None and not interval[0] <= lo < hi <= interval[1]:
            raise PocketError("Annotation falls outside the requested enrichment interval")
        _text(row["producer"], "producer")
        if skip_existing:
            writer.flush()
            matches = writer.db.execute(
                "SELECT value FROM records WHERE layer=? AND start_frame=? AND end_frame=? "
                "AND producer=? AND basis=?",
                (layer, lo, hi, row["producer"], row["basis"]),
            )
            if any(json.loads(raw) == value for (raw,) in matches):
                continue
        try:
            writer.record(layer, row["producer"], row["basis"], row["start_frame"], row["end_frame"], value)
        except (ValueError, OverflowError) as exc:
            if isinstance(exc, PocketError):
                raise
            raise PocketError("Annotation values must be finite JSON") from exc
        writer.cover(layer, row["producer"], row["start_frame"], row["end_frame"])
        added += 1
    return added


@contextmanager
def _reader(path):
    uri = Path(path).expanduser().resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            if (
                db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
                or db.execute("PRAGMA user_version").fetchone()[0] != 1
            ):
                raise PocketError("Unsupported AURAL file or major version")
            meta = {
                row["key"]: json.loads(row["value"])
                for row in db.execute("SELECT * FROM meta WHERE key IN ('source','recording_id','format')")
            }
            if (
                meta.get("format") != FORMAT
                or not isinstance(meta.get("recording_id"), str)
                or not meta["recording_id"].strip()
            ):
                raise PocketError("Invalid AURAL edition metadata")
            source = meta.get("source")
            if (
                not isinstance(source, dict)
                or not isinstance(source.get("sha256"), str)
                or not re.fullmatch("[a-f0-9]{64}", source["sha256"])
                or any(
                    type(source.get(k)) is not int or not 1 <= source[k] <= 2**63 - 1
                    for k in ("frames", "channels", "sample_rate")
                )
            ):
                raise PocketError("Invalid AURAL source metadata")
            yield db, meta
    except (sqlite3.Error, json.JSONDecodeError) as exc:
        raise PocketError(f"Cannot read AURAL file: {exc}") from exc


def aural_inspect(*, path: str, include_vocabulary: bool = False) -> dict:
    """Discover source identity, layers, counts and a bounded sample of each layer's coverage."""
    with _reader(path) as (db, meta):
        if type(include_vocabulary) is not bool:
            raise PocketError("include_vocabulary must be a boolean")
        if include_vocabulary:
            row = db.execute("SELECT value FROM meta WHERE key='vocabulary'").fetchone()
            meta["vocabulary"] = json.loads(row[0]) if row else None
        counts = dict(db.execute("SELECT layer,count(*) FROM records GROUP BY layer"))
        layers = []
        for row in db.execute("SELECT name,description FROM layers ORDER BY name"):
            name = row["name"]
            spans = [
                dict(r)
                for r in db.execute(
                    "SELECT producer,start_frame,end_frame FROM coverage "
                    "WHERE layer=? ORDER BY start_frame,end_frame,producer LIMIT 5",
                    (name,),
                )
            ]
            layers.append(
                {
                    **dict(row),
                    "count": counts.get(name, 0),
                    "coverage": spans[:4],
                    "coverage_truncated": len(spans) > 4,
                }
            )
        return {"schema": "pocket.aural-inspect/v1", **meta, "layers": layers}


def _scope_token(meta, layer, start, end, producer):
    keys = [meta["recording_id"], layer, start, end]
    if producer is not None:
        keys.append(producer)
    return hashlib.sha256(_encode(keys).encode()).hexdigest()[:24]


def _decode_cursor(cursor, scope, frames):
    if cursor is None:
        return 0, 0
    if not isinstance(cursor, str) or len(cursor) > 70:
        raise PocketError("Malformed AURAL cursor")
    parts = cursor.split(":")
    if len(parts) != 3 or parts[0] != scope or not all(re.fullmatch("[0-9]{1,19}", p) for p in parts[1:]):
        raise PocketError("Cursor belongs to another edition or query, or is malformed")
    start, row_id = map(int, parts[1:])
    _integer(start, 0, frames - 1, "cursor frame")
    _integer(row_id, 1, 2**63 - 1, "cursor id")
    return start, row_id


def _coverage(db, layer, start, end, producer=None):
    select = " AND producer=?" if producer is not None else ""
    ranges = db.execute(
        "SELECT start_frame,end_frame FROM coverage WHERE layer=? "
        "AND start_frame<? AND end_frame>?" + select + " ORDER BY start_frame",
        (layer, end, start, producer) if producer is not None else (layer, end, start),
    )
    stop, covered = start, 0
    for lo, hi in ranges:
        hi = min(end, hi)
        covered += max(0, hi - max(lo, stop))
        stop = max(stop, hi)
        if stop == end:
            break
    status = "none" if not covered else "full" if covered == end - start else "partial"
    return {"status": status, "covered_frames": covered}


def aural_query(
    *,
    path: str,
    layer: str,
    start_frame: int,
    end_frame: int,
    limit: int = 32,
    cursor: str | None = None,
    producer: str | None = None,
) -> dict:
    """Page records overlapping a source-frame interval. Large values can be opened with aural_detail."""
    _integer(limit, 1, 128, "limit")
    with _reader(path) as (db, meta):
        frames = meta["source"]["frames"]
        _bounds(start_frame, end_frame, frames)
        _text(layer, "layer", 96)
        if producer is not None:
            _text(producer, "producer")
        item = db.execute("SELECT max_span FROM layers WHERE name=?", (layer,)).fetchone()
        if item is None:
            raise PocketError("Unknown layer; inspect the layer inventory")
        scope = _scope_token(meta, layer, start_frame, end_frame, producer)
        after = _decode_cursor(cursor, scope, frames)
        low = max(0, start_frame - item[0] + 1, after[0])
        select = " AND producer=?" if producer is not None else ""
        params = (layer, low, end_frame, start_frame, *after)
        matches = db.execute(
            "SELECT id,layer,producer,basis,start_frame,end_frame,value FROM records "
            "WHERE layer=? AND start_frame>=? AND start_frame<? "
            "AND end_frame>? AND (start_frame,id)>(?,?)" + select + " ORDER BY start_frame,id LIMIT ?",
            (*params, producer, limit + 1) if producer is not None else (*params, limit + 1),
        )
        rows, next_cursor, total_bytes = [], None, 0
        for row in matches:
            raw = row["value"]
            if not isinstance(raw, str):
                raise PocketError("An AURAL payload must be stored as JSON text")
            size = len(raw.encode())
            result = dict(row)
            if size > 12000:
                result["value"] = None
                result["value_ref"] = {"record_id": row["id"], "bytes": size}
                size = 100
            else:
                result["value"] = json.loads(raw)
            if len(rows) == limit or (rows and total_bytes + size + 512 > 48000):
                last = rows[-1]
                next_cursor = f"{scope}:{last['start_frame']}:{last['id']}"
                break
            rows.append(result)
            total_bytes += size + 512
        return {
            "schema": "pocket.aural-query/v1",
            "source_sha256": meta["source"]["sha256"],
            "layer": layer,
            **({"producer": producer} if producer is not None else {}),
            "start_frame": start_frame,
            "end_frame": end_frame,
            "rows": rows,
            "coverage": _coverage(db, layer, start_frame, end_frame, producer),
            "next_cursor": next_cursor,
        }


def _at_pointer(value, pointer):
    if not isinstance(pointer, str) or len(pointer) > 2048 or (pointer and not pointer.startswith("/")):
        raise PocketError("Expected an absolute JSON pointer or the empty string")
    try:
        for token in pointer.split("/")[1:]:
            if re.search("~(?![01])", token):
                raise KeyError(token)
            key = token.replace("~1", "/").replace("~0", "~")
            if isinstance(value, list):
                if not re.fullmatch("0|[1-9][0-9]{0,18}", key):
                    raise KeyError(key)
                value = value[int(key)]
            else:
                value = value[key]
    except (KeyError, IndexError, TypeError) as exc:
        raise PocketError("Pointer does not resolve in this value") from exc
    return value


def aural_detail(
    *,
    path: str,
    document_id: int | None = None,
    record_id: int | None = None,
    pointer: str = "",
    offset: int = 0,
    limit: int = 16,
) -> dict:
    """Read an exact retained value or navigate large objects, arrays and strings by pointer and page."""
    _integer(limit, 1, 32, "limit")
    _integer(offset, 0, 2**63 - 1, "offset")
    if (document_id is None) == (record_id is None):
        raise PocketError("Supply exactly one document_id or record_id")
    identifier = record_id if document_id is None else document_id
    _integer(identifier, 1, 2**63 - 1, "identifier")
    sql = (
        "SELECT value FROM records WHERE id=?"
        if document_id is None
        else "SELECT value FROM documents WHERE id=?"
    )
    with _reader(path) as (db, meta):
        row = db.execute(sql, (identifier,)).fetchone()
        if row is None:
            raise PocketError("Unknown AURAL identifier")
        value = _at_pointer(json.loads(row[0]), pointer)
        result = {
            "schema": "pocket.aural-detail/v1",
            "recording_id": meta["recording_id"],
            "document_id": document_id,
            "record_id": record_id,
            "pointer": pointer,
        }
        if len(_encode(value).encode()) <= 8000:
            if offset:
                raise PocketError("An inline value has no pages")
            return {**result, "value": value}
        if isinstance(value, str):
            step = 1600
            page = value[offset : offset + step]
        else:
            step = limit
            keys = list(value) if isinstance(value, dict) else range(len(value))
            page = []
            for key in keys[offset : offset + step]:
                child = value[key]
                preview = {"key": key}
                if len(_encode(child).encode()) <= 600:
                    preview["value"] = child
                else:
                    preview["type"] = type(child).__name__
                    preview["length"] = len(child)
                page.append(preview)
        return {
            **result,
            "length": len(value),
            "page": page,
            "next_offset": offset + step if offset + step < len(value) else None,
        }
