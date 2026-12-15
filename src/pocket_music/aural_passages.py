# SPDX-License-Identifier: AGPL-3.0-only
"""Source-bound sung lines, separately searchable listening notes, and an edition-local positional index."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path

from .aural_store import _bounds, _encode, _integer, _reader, _text, extend_record
from .errors import PocketError

SCHEMA = "pocket.aural-passages/v1"
LYRIC = "x.pocket.lyric_line"
_INDEX = "x.pocket.passage_index/v1"
_LAYERS = (LYRIC, "feedback", "cue", "structure.phrase")
_LANG = re.compile(r"[A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8})*")


def _tokens(text):
    """Return original spellings. Interior straight/curly apostrophes stay within words."""
    start = None
    for i, ch in enumerate(text):
        if unicodedata.category(ch)[0] in "LMN":
            if start is None:
                start = i
        elif start is not None:
            if ch in "'’" and i + 1 < len(text) and unicodedata.category(text[i + 1])[0] in "LN":
                continue
            yield text[start:i]
            start = None
    if start is not None:
        yield text[start:]


def _key(token):
    return unicodedata.normalize("NFKC", token).casefold().replace("’", "'")


def _language(value):
    if not isinstance(value, str) or len(value) > 64 or not _LANG.fullmatch(value):
        raise PocketError("language requires a language tag such as en, pt-BR, or und")


def _check_line(line, frames):
    required = {"id", "language", "start_frame", "end_frame", "text"}
    if not isinstance(line, dict) or not required <= line.keys() <= required | {"part", "words"}:
        raise PocketError("Invalid sung line fields")
    _text(line["id"], "line id")
    if line.get("part") is not None:
        _text(line["part"], "part")
    _language(line["language"])
    _bounds(line["start_frame"], line["end_frame"], frames)
    _text(line["text"], "line text", 4096)
    terms = [_key(s) for s in _tokens(line["text"])]
    if not terms:
        raise PocketError("Line must contain searchable words")
    if "words" in line:
        words = line["words"]
        if not isinstance(words, list) or len(words) != len(terms):
            raise PocketError("Timed words must match the complete line in order")
        previous_end = line["start_frame"]
        for word, term in zip(words, terms):
            if not isinstance(word, dict) or word.keys() != {"text", "start_frame", "end_frame"}:
                raise PocketError("Invalid timed word fields")
            _text(word["text"], "word text", 4096)
            if [_key(s) for s in _tokens(word["text"])] != [term]:
                raise PocketError("Timed words must match the complete line in order")
            start, end = word["start_frame"], word["end_frame"]
            _bounds(start, end, frames)
            if start < previous_end or end > line["end_frame"]:
                raise PocketError("Timed words must be ordered, disjoint and inside their line")
            previous_end = end


def _profile(db):
    row = db.execute("SELECT value FROM meta WHERE key=?", (_INDEX,)).fetchone()
    if row is None:
        return None
    mark = json.loads(row[0])
    _integer(mark, 0, 2**63 - 1, "passage index watermark")
    return mark


def _create_index(db, temporary=False):
    namespace = "TEMP " if temporary else ""
    index_schema = "temp." if temporary else "main."
    db.execute(
        f"CREATE {namespace}TABLE pocket_passage_tokens (record_id INTEGER, ordinal INTEGER, "
        "field TEXT NOT NULL, part TEXT, language TEXT NOT NULL, term TEXT NOT NULL, "
        "start_frame INTEGER NOT NULL, end_frame INTEGER NOT NULL, PRIMARY KEY(record_id,ordinal)) WITHOUT ROWID"
    )
    db.execute(
        f"CREATE INDEX {index_schema}pocket_passage_terms ON pocket_passage_tokens"
        "(field,term,start_frame,record_id,ordinal)"
    )


def _source_rows(db, after):
    return db.execute(
        "SELECT id,layer,basis,start_frame,end_frame,value FROM records WHERE layer IN (?,?,?,?) AND id>?",
        (*_LAYERS, after),
    )


def _postings(row):
    record, layer, basis, start, end, raw = row
    value = json.loads(raw)
    lyric = layer == LYRIC
    if lyric:
        _check_line(value, end)
        if basis != "authored" or (start, end) != (value["start_frame"], value["end_frame"]):
            raise PocketError("A supplied lyric requires authored evidence on the matching line clock")
    text = value.get("text" if lyric else "label")
    if not isinstance(text, str):
        if lyric:
            raise PocketError("Missing sung line text")
        return
    field = "lyric" if lyric else ("listener" if basis == "listener" else "annotation")
    language = value.get("language")
    language = language.lower() if isinstance(language, str) and _LANG.fullmatch(language) else "und"
    part = value.get("part") if isinstance(value.get("part"), str) else None
    words = value.get("words") if lyric else None
    for i, spelling in enumerate(_tokens(text)):
        lo, hi = (words[i]["start_frame"], words[i]["end_frame"]) if words is not None else (start, end)
        yield (record, i, field, part, language, _key(spelling), lo, hi)


def _populate(db, after):
    for row in _source_rows(db, after):
        db.executemany("INSERT INTO pocket_passage_tokens VALUES(?,?,?,?,?,?,?,?)", _postings(row))


def _latest(db):
    return db.execute("SELECT coalesce(max(id),0) FROM records").fetchone()[0]


def sync_passage_index(db):
    """Append postings for a newly written edition that already advertises literal search."""
    mark = _profile(db)
    if mark is not None and mark != (latest := _latest(db)):
        _populate(db, mark)
        db.execute("UPDATE meta SET value=? WHERE key=?", (_encode(latest), _INDEX))


def validate_passage_index(db, frames):
    """Compare the derived index with canonical edition evidence, including frames and evidence class."""
    mark = _profile(db)
    if mark is None:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='pocket_passage_tokens'").fetchone():
            raise PocketError("Passage index is missing its watermark")
        return
    if mark != _latest(db):
        raise PocketError("Passage index is stale")
    count = 0
    ids = set()
    for row in _source_rows(db, 0):
        if row[1] == LYRIC:
            value = json.loads(row[5])
            _check_line(value, frames)
            if (row[3], row[4]) != (value["start_frame"], value["end_frame"]) or value["id"] in ids:
                raise PocketError("Duplicate lyric id or inconsistent line clock")
            ids.add(value["id"])
        expected = list(_postings(row))
        actual = list(
            map(
                tuple,
                db.execute(
                    "SELECT record_id,ordinal,field,part,language,term,start_frame,end_frame "
                    "FROM pocket_passage_tokens WHERE record_id=? ORDER BY ordinal",
                    (row[0],),
                ),
            )
        )
        if actual != expected:
            raise PocketError("Passage index differs from its evidence")
        count += len(actual)
    if count != db.execute("SELECT count(*) FROM pocket_passage_tokens").fetchone()[0]:
        raise PocketError("Orphaned passage index entries")


def aural_passage_attach(*, path: str, passages_path: str, output_path: str) -> dict:
    """Publish a child edition embedding source-bound supplied sung lines and positional text postings."""
    try:
        manifest = json.loads(Path(passages_path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise PocketError(f"Cannot read passage manifest: {exc}") from exc
    with _reader(path) as (parent, meta):
        if not isinstance(manifest, dict) or manifest.keys() != {
            "schema",
            "source_sha256",
            "producer",
            "lines",
        }:
            raise PocketError("Invalid passage manifest fields")
        source = meta["source"]
        if manifest["schema"] != SCHEMA or manifest["source_sha256"] != source["sha256"]:
            raise PocketError("Passages require the v1 schema and a matching source_sha256")
        producer = manifest["producer"]
        _text(producer, "producer")
        if not isinstance(manifest["lines"], list):
            raise PocketError("Passage lines must be an array")
        with extend_record(parent, meta, output_path) as (writer, edition):
            db = writer.db
            if _profile(db) is None:
                _create_index(db)
                db.execute("INSERT INTO meta VALUES(?,?)", (_INDEX, "0"))
            ids = {
                json.loads(raw)["id"]
                for (raw,) in db.execute("SELECT value FROM records WHERE layer=?", (LYRIC,))
            }
            for line in manifest["lines"]:
                _check_line(line, source["frames"])
                if line["id"] in ids:
                    raise PocketError(f"Duplicate sung line id: {line['id']}")
                ids.add(line["id"])
                lo, hi = line["start_frame"], line["end_frame"]
                writer.record(LYRIC, producer, "authored", lo, hi, line)
                writer.cover(LYRIC, producer, lo, hi)
    return {
        "schema": "pocket.aural-passage-attach/v1",
        "path": str(Path(output_path).expanduser().absolute()),
        "source_sha256": source["sha256"],
        "parent_edition": meta["recording_id"],
        "recording_id": edition,
        "lines_added": len(manifest["lines"]),
    }


def _cursor(cursor, scope):
    if cursor is None:
        return (-1, 0, 0)
    if not isinstance(cursor, str):
        raise PocketError("Invalid passage search cursor")
    match = re.fullmatch(r"([a-f0-9]{24}):([0-9]{1,19}):([0-9]{1,19}):([0-9]{1,19})", cursor)
    if not match or match[1] != scope:
        raise PocketError("Cursor belongs to another edition or passage search")
    values = tuple(int(s) for s in match.groups()[1:])
    for item in values:
        _integer(item, 0, 2**63 - 1, "cursor component")
    return values


def _anchor(db, terms, field):
    """Prefer a selective word when common opening words would cause a wide scan."""
    if len(terms) == 1:
        return 0
    # A bounded index probe avoids counting every occurrence of a common word.
    # On ties the opening word allows streaming results in source-clock order.
    frequencies = {}
    for word in dict.fromkeys(terms):
        frequencies[word] = db.execute(
            "SELECT count(*) FROM (SELECT 1 FROM pocket_passage_tokens WHERE field=? AND term=? LIMIT 256)",
            (field, word),
        ).fetchone()[0]
    return min(range(len(terms)), key=lambda i: frequencies[terms[i]])


def _search_rows(db, terms, field, part, language, start, end, after, limit):
    # Verify all words by ordinal within the same source row. A repeated phrase
    # may start twice within one row, including twice at the same line-level time.
    anchor = _anchor(db, terms, field)
    candidates = "pocket_passage_tokens first "
    anchor_values = ()
    if anchor:
        candidates = (
            "pocket_passage_tokens a CROSS JOIN pocket_passage_tokens first ON "
            "first.record_id=a.record_id AND first.ordinal=a.ordinal-? AND a.field=? AND a.term=? "
        )
        anchor_values = (anchor, field, terms[anchor])
    evidence = {
        "lyric": " AND r.layer='x.pocket.lyric_line' AND r.basis='authored'",
        "listener": " AND r.layer IN ('feedback','cue','structure.phrase') AND r.basis='listener'",
        "annotation": " AND r.layer IN ('cue','structure.phrase') AND r.basis IN ('authored','hypothesis')",
    }
    filters = [evidence[field]]
    params = []
    for column, value in (("part", part), ("language", language)):
        if value is not None:
            filters.append(f" AND first.{column}=?")
            params.append(value)
    remaining = ""
    if len(terms) > 2:
        remaining = (
            " AND NOT EXISTS (SELECT 1 FROM interior i WHERE NOT EXISTS "
            "(SELECT 1 FROM pocket_passage_tokens w WHERE w.record_id=first.record_id "
            "AND w.ordinal=first.ordinal+i.n AND w.term=i.term))"
        )
    interior = ", ".join(f"({i},?)" for i in range(1, len(terms) - 1))
    prefix = f"WITH interior(n,term) AS (VALUES {interior}) " if interior else ""
    return db.execute(
        prefix
        + "SELECT first.record_id,first.ordinal,first.start_frame,last.end_frame,first.part,first.language,"
        "r.layer,r.producer,r.basis,r.value FROM "
        + candidates
        + "JOIN pocket_passage_tokens last ON last.record_id=first.record_id AND last.ordinal=first.ordinal+? "
        "CROSS JOIN records r ON r.id=first.record_id WHERE first.field=? AND first.term=? "
        "AND first.start_frame<? AND (first.start_frame,first.record_id,first.ordinal)>(?,?,?) "
        "AND last.term=? AND last.end_frame>?"
        + "".join(filters)
        + remaining
        + " ORDER BY first.start_frame,first.record_id,first.ordinal LIMIT ?",
        (
            *terms[1:-1],
            *anchor_values,
            len(terms) - 1,
            field,
            terms[0],
            end,
            *after,
            terms[-1],
            start,
            *params,
            limit + 1,
        ),
    )


def aural_passage_search(
    *,
    path: str,
    query: str,
    field: str = "lyric",
    part: str | None = None,
    language: str | None = None,
    start_frame: int | None = None,
    end_frame: int | None = None,
    limit: int = 25,
    cursor: str | None = None,
) -> dict:
    """Find contiguous literal occurrences in retained lyrics, listener comments, or passage annotations."""
    _text(query, "query", 4096)
    terms = [_key(t) for t in _tokens(query)]
    if not 1 <= len(terms) <= 64:
        raise PocketError("A passage query requires 1 to 64 search tokens")
    if field not in ("lyric", "listener", "annotation"):
        raise PocketError("field must be lyric, listener, or annotation")
    if part is not None:
        _text(part, "part")
    if language is not None:
        _language(language)
        language = language.lower()
    _integer(limit, 1, 128, "limit")
    with _reader(path) as (db, meta):
        edition, source = meta["recording_id"], meta["source"]
        start = 0 if start_frame is None else start_frame
        end = source["frames"] if end_frame is None else end_frame
        _bounds(start, end, source["frames"])
        scope = hashlib.sha256(
            _encode([edition, terms, field, part, language, start, end]).encode()
        ).hexdigest()[:24]
        after = _cursor(cursor, scope)
        index_in_file = _profile(db) == _latest(db)
        if not index_in_file:
            # An older writer can append evidence without refreshing extension tables.
            # Temporary postings use the same tokenizer and leave the closed edition intact.
            _create_index(db, temporary=True)
            _populate(db, 0)
        has_evidence = (
            db.execute("SELECT 1 FROM pocket_passage_tokens WHERE field=? LIMIT 1", (field,)).fetchone()
            is not None
        )
        matches = _search_rows(db, terms, field, part, language, start, end, after, limit)
        hits, next_cursor, size = [], None, 0
        for row in matches:
            value = json.loads(row["value"])
            text = value["text" if field == "lyric" else "label"]
            offset = row["ordinal"]
            hit = {
                "field": field,
                "line_id": value.get("id") if field == "lyric" else None,
                "part": row["part"],
                "language": row["language"],
                "start_frame": row["start_frame"],
                "end_frame": row["end_frame"],
                "text": text,
                "word_offset": offset,
                "matched_words": list(_tokens(text))[offset : offset + len(terms)],
                "timing_precision": ("word" if "words" in value else "line")
                if field == "lyric"
                else "annotation",
                "citation": {
                    "recording_id": edition,
                    "record_id": row["record_id"],
                    "layer": row["layer"],
                    "producer": row["producer"],
                    "basis": row["basis"],
                },
            }
            hit_size = len(_encode(hit).encode())
            if hits and (len(hits) == limit or size + hit_size > 48000):
                h = hits[-1]
                next_cursor = f"{scope}:{h['start_frame']}:{h['citation']['record_id']}:{h['word_offset']}"
                break
            hits.append(hit)
            size += hit_size
        return {
            "schema": "pocket.aural-passage-search/v1",
            "source_sha256": source["sha256"],
            "recording_id": edition,
            "sample_rate": source["sample_rate"],
            "field": field,
            "index": "embedded" if index_in_file else "temporary",
            "coverage": {
                "scope": "retained_text_only",
                "field_has_text_in_edition": has_evidence,
                "searched_start_frame": start,
                "searched_end_frame": end,
            },
            "hits": hits,
            "next_cursor": next_cursor,
        }
