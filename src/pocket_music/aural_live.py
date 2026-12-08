# SPDX-License-Identifier: AGPL-3.0-only
"""Queryable in-flight signal measurements on one continuous frame clock."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import uuid
from contextlib import closing, contextmanager
from itertools import chain
from pathlib import Path

import numpy as np
import soundfile as sf

from .assets import _stamp, identify_audio, sha256_file
from .aural_signal import LAYER, PRODUCER, _window_frames, iter_signal_windows, validate_window
from .aural_store import _encode, _integer, _text, new_record
from .errors import PocketError

_APP = 0x41554C56  # AULV, distinct from closed AURAL's AURA.
_FORMAT = "pocket.aural-live/v1"
_MAX_BYTES = 4 * 1024 * 1024
_MAX_FRAME = 2**63 - 1
_PARTIAL = "pocket.signal.live-runs/v1"

_DDL = """
CREATE TABLE session(id INTEGER PRIMARY KEY CHECK(id=1), stream_id TEXT NOT NULL,
    sample_rate INTEGER NOT NULL, channels INTEGER NOT NULL, frame INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'active', tail BLOB NOT NULL DEFAULT X'', lost INTEGER NOT NULL DEFAULT 0);
CREATE TABLE packets(start_frame INTEGER PRIMARY KEY, end_frame INTEGER NOT NULL, pcm BLOB, sha256 TEXT);
CREATE TABLE events(sequence INTEGER PRIMARY KEY, kind TEXT NOT NULL, start_frame INTEGER NOT NULL,
    end_frame INTEGER NOT NULL, value TEXT NOT NULL);
"""


def _connection(path, mode):
    uri = Path(path).expanduser().resolve().as_uri() + "?mode=" + mode
    try:
        db = sqlite3.connect(uri, uri=True, timeout=10, isolation_level=None)
    except sqlite3.Error as exc:
        raise PocketError(f"Cannot open AURAL live journal: {exc}") from exc
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        if (
            db.execute("PRAGMA application_id").fetchone()[0] != _APP
            or db.execute("PRAGMA user_version").fetchone()[0] != 1
        ):
            raise PocketError("Expected an AURAL live v1 journal")
        return db
    except sqlite3.Error as exc:
        db.close()
        raise PocketError(f"Cannot read AURAL live journal: {exc}") from exc
    except BaseException:
        db.close()
        raise


@contextmanager
def _transaction(db, *, write=False):
    try:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield
        db.commit()
    except sqlite3.Error as exc:
        db.rollback()
        raise PocketError(f"Live journal transaction failed: {exc}") from exc
    except BaseException:
        db.rollback()
        raise


def _event(db, kind, lo, hi, value):
    db.execute(
        "INSERT INTO events(kind,start_frame,end_frame,value) VALUES(?,?,?,?)", (kind, lo, hi, _encode(value))
    )


class LiveCapture:
    """A sequenced, checkpointed f32le PCM producer. Closing leaves the committed frame resumable."""

    @classmethod
    def create(cls, path, *, sample_rate, channels):
        _integer(sample_rate, 1, 768000, "sample_rate")
        _integer(channels, 1, 64, "channels")
        target = Path(path).expanduser().absolute()
        stream_id = uuid.uuid4().hex
        with tempfile.TemporaryDirectory(dir=target.parent) as scratch:
            staged = Path(scratch) / "journal"
            with closing(sqlite3.connect(staged)) as db, db:
                db.execute(f"PRAGMA application_id={_APP:d}")
                db.execute("PRAGMA user_version=1")
                db.executescript(_DDL)
                db.execute(
                    "INSERT INTO session(id,stream_id,sample_rate,channels) VALUES(1,?,?,?)",
                    (stream_id, sample_rate, channels),
                )
                _event(db, "started", 0, 0, {})
            try:
                os.link(staged, target)
            except FileExistsError as exc:
                raise PocketError("AURAL live journal already exists") from exc
        return cls.resume(target, stream_id=stream_id, start_frame=0)

    @classmethod
    def resume(cls, path, *, stream_id, start_frame):
        _integer(start_frame, 0, _MAX_FRAME, "start_frame")
        db = _connection(path, "rw")
        try:
            state = db.execute("SELECT * FROM session WHERE id=1").fetchone()
            if stream_id != state["stream_id"] or start_frame != state["frame"] or state["state"] != "active":
                raise PocketError(
                    "Expected an active live journal with matching stream_id and committed frame"
                )
            return cls(db, state)
        except BaseException:
            db.close()
            raise

    def __init__(self, db, state):
        self.db = db
        self.stream_id = state["stream_id"]
        self.sample_rate = state["sample_rate"]
        self.channels = state["channels"]
        self.frame = state["frame"]
        self.width = _window_frames(self.sample_rate)
        self.stride = self.channels * 4

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    def _state(self):
        state = self.db.execute("SELECT * FROM session WHERE id=1").fetchone()
        if state["state"] != "active" or state["frame"] != self.frame or state["stream_id"] != self.stream_id:
            raise PocketError("Live writer is stale or capture is finished; inspect the committed frame")
        return state

    def _emit(self, raw, offset):
        data = np.frombuffer(raw, dtype="<f4").reshape(-1, self.channels)
        for lo, hi, value in iter_signal_windows([data], self.sample_rate, self.channels):
            _event(self.db, "window", offset + lo, offset + hi, value)

    def append(self, pcm):
        """Append one bounded block of interleaved binary32 little-endian samples."""
        if not isinstance(pcm, bytes) or not 0 < len(pcm) <= _MAX_BYTES or len(pcm) % self.stride:
            raise PocketError("Live block must contain complete f32le source frames (maximum 4 MiB)")
        if not np.isfinite(np.frombuffer(pcm, dtype="<f4")).all():
            raise PocketError("Live PCM must be finite")
        end = self.frame + len(pcm) // self.stride
        _integer(end, 1, _MAX_FRAME, "committed frame")
        with _transaction(self.db, write=True):
            state = self._state()
            tail = state["tail"]
            data = tail + pcm
            n = len(data) // (self.width * self.stride) * (self.width * self.stride)
            if n:
                self._emit(data[:n], self.frame - len(tail) // self.stride)
            self.db.execute(
                "INSERT INTO packets VALUES(?,?,?,?)", (self.frame, end, pcm, hashlib.sha256(pcm).hexdigest())
            )
            self.db.execute("UPDATE session SET frame=?,tail=? WHERE id=1", (end, data[n:]))
        self.frame = end

    def gap(self, frames, reason):
        """Declare an exact positive source-clock jump and drain the preceding run's tail."""
        _integer(frames, 1, _MAX_FRAME - self.frame, "gap frames")
        _text(reason, "gap reason")
        end = self.frame + frames
        with _transaction(self.db, write=True):
            tail = self._state()["tail"]
            if tail:
                self._emit(tail, self.frame - len(tail) // self.stride)
            self.db.execute("INSERT INTO packets VALUES(?,?,NULL,NULL)", (self.frame, end))
            _event(self.db, "gap", self.frame, end, {"reason": reason})
            self.db.execute("UPDATE session SET frame=?,tail=X'',lost=lost+? WHERE id=1", (end, frames))
        self.frame = end

    def finish(self):
        """Commit the last partial window and end this source clock."""
        with _transaction(self.db, write=True):
            tail = self._state()["tail"]
            if tail:
                self._emit(tail, self.frame - len(tail) // self.stride)
            _event(self.db, "finished", self.frame, self.frame, {})
            self.db.execute("UPDATE session SET state='finished',tail=X'' WHERE id=1")


def aural_live_read(
    *, path: str, stream_id: str | None = None, after_sequence: int = 0, limit: int = 32
) -> dict:
    """Poll committed windows and gaps. Pass the returned cursor when polling again."""
    _integer(after_sequence, 0, _MAX_FRAME, "after_sequence")
    _integer(limit, 1, 128, "limit")
    with closing(_connection(path, "ro")) as db, _transaction(db):
        s = db.execute(
            "SELECT stream_id,sample_rate,channels,frame,state,lost FROM session WHERE id=1"
        ).fetchone()
        if (stream_id is not None or after_sequence) and stream_id != s["stream_id"]:
            raise PocketError("A live cursor requires the matching stream_id")
        high = db.execute("SELECT max(sequence) FROM events").fetchone()[0]
        if after_sequence > high:
            raise PocketError("Live cursor is beyond the committed sequence")
        rows = [
            dict(row)
            for row in db.execute(
                "SELECT * FROM events WHERE sequence>? ORDER BY sequence LIMIT ?", (after_sequence, limit)
            )
        ]
        for row in rows:
            row["value"] = json.loads(row["value"])
        last = rows[-1]["sequence"] if rows else after_sequence
        return {
            "schema": "pocket.aural-live-read/v1",
            "stream_id": s["stream_id"],
            "sample_rate": s["sample_rate"],
            "channels": s["channels"],
            "state": s["state"],
            "committed_frame": s["frame"],
            "missing_frames": s["lost"],
            "high_sequence": high,
            "events": rows,
            "has_more": last < high,
            "cursor": {"stream_id": s["stream_id"], "after_sequence": last},
        }


def pump(capture, stream):
    """Commit currently available bytes; handle reads cutting through a sample or interleaved frame."""
    carry = b""
    read = getattr(stream, "read1", stream.read)
    read_size = min(_MAX_BYTES // capture.stride, capture.width) * capture.stride
    while part := read(read_size):
        data = carry + part
        n = len(data) // capture.stride * capture.stride
        if n:
            capture.append(data[:n])
        carry = data[n:]
    if carry:
        raise PocketError("Input ended inside an interleaved f32le frame; resume from the committed frame")


def _verify_pcm(db, state, *, reference=None, output=None):
    pos = lost = 0
    for lo, hi, raw, digest in db.execute(
        "SELECT start_frame,end_frame,pcm,sha256 FROM packets ORDER BY start_frame"
    ):
        if lo != pos or type(hi) is not int or not lo < hi <= state["frame"]:
            raise PocketError("Malformed live packet timeline")
        pos = hi
        if raw is None and digest is None:
            lost += hi - lo
            continue
        if (
            not isinstance(raw, bytes)
            or len(raw) != (hi - lo) * state["channels"] * 4
            or len(raw) > _MAX_BYTES
            or hashlib.sha256(raw).hexdigest() != digest
        ):
            raise PocketError("Captured PCM failed length or digest verification")
        samples = np.frombuffer(raw, dtype="<f4").reshape(-1, state["channels"])
        if not np.isfinite(samples).all():
            raise PocketError("Captured PCM contains nonfinite samples")
        if reference is not None:
            reference.seek(lo)
            actual = reference.read(hi - lo, dtype="float64", always_2d=True)
            if not np.array_equal(samples, actual) or actual.astype("<f4").tobytes() != raw:
                raise PocketError(f"Final recording differs from live PCM within frames [{lo},{hi})")
        if output is not None:
            output.write(samples)
    if (pos, lost) != (state["frame"], state["lost"]):
        raise PocketError("Live capture timeline does not match its checkpoint")


def _project(db, state, writer, source_hash):
    producer = _PARTIAL if state["lost"] else PRODUCER
    gaps = iter(
        db.execute("SELECT start_frame,end_frame FROM packets WHERE pcm IS NULL ORDER BY start_frame")
    )
    gap = next(gaps, None)
    start = end = 0
    events = db.execute("SELECT kind,start_frame,end_frame,value FROM events ORDER BY sequence")
    first = next(events, None)
    if first is None or tuple(first)[:3] != ("started", 0, 0) or json.loads(first["value"]) != {}:
        raise PocketError("Live stream has an invalid start event")
    finished = False
    for kind, lo, hi, encoded in events:
        if finished:
            raise PocketError("Live stream contains events after its end")
        if kind == "window":
            if lo != end:
                raise PocketError("Live evidence has an unexpected frame discontinuity")
            run_end = gap["start_frame"] if gap else state["frame"]
            source = {
                "sample_rate": state["sample_rate"],
                "channels": state["channels"],
                "frames": run_end - start,
            }
            value = json.loads(encoded)
            validate_window(value, lo - start, hi - start, source)
            writer.record(LAYER, producer, "measurement", lo, hi, value)
            end = hi
        elif kind == "gap":
            if lo != end or gap is None or (lo, hi) != tuple(gap):
                raise PocketError("A live gap disagrees with the signal timeline")
            if start < end:
                writer.cover(LAYER, producer, start, end)
            value = json.loads(encoded)
            if not isinstance(value, dict):
                raise PocketError("Expected a live gap reason")
            _text(value.get("reason"), "gap reason")
            writer.record("x.pocket.live_gap", "pocket.live/v1", "authored", lo, hi, value)
            writer.cover("x.pocket.live_gap", "pocket.live/v1", lo, hi)
            start = end = hi
            gap = next(gaps, None)
        elif kind == "finished":
            if (lo, hi) != (state["frame"], state["frame"]) or json.loads(encoded) != {}:
                raise PocketError("Live stream has an invalid finish event")
            finished = True
        else:
            raise PocketError(f"Unexpected live event kind {kind!r}")
    if start < end:
        writer.cover(LAYER, producer, start, end)
    if not finished or end != state["frame"] or gap is not None:
        raise PocketError("Live signal timeline ends before its last committed frame")
    writer.record(
        "x.pocket.live_capture",
        "pocket.live/v1",
        "measurement",
        0,
        end,
        {
            "stream_id": state["stream_id"],
            "source_sha256": source_hash,
            "sample_format": "f32le",
            "captured_frames": end - state["lost"],
            "missing_frames": state["lost"],
            "signal_producer": producer,
        },
    )
    writer.cover("x.pocket.live_capture", "pocket.live/v1", 0, end)


def validate_live_edition(db, source):
    """Validate live-only facts in a portable AURAL edition after its generic integrity checks."""
    capture_layer = "x.pocket.live_capture"
    gap_layer = "x.pocket.live_gap"
    method = "pocket.live/v1"
    frames = source["frames"]

    def records(layer, producer):
        return db.execute(
            "SELECT start_frame,end_frame,basis,value FROM records WHERE layer=? AND producer=? "
            "ORDER BY start_frame,id",
            (layer, producer),
        )

    def spans(layer, producer):
        return (
            tuple(row)
            for row in db.execute(
                "SELECT start_frame,end_frame FROM coverage WHERE layer=? AND producer=? ORDER BY start_frame,end_frame",
                (layer, producer),
            )
        )

    def expect_span(ranges, lo, hi):
        if next(ranges, None) != (lo, hi):
            raise PocketError("Live coverage differs from its observed runs or declared gaps")

    capture_rows = records(capture_layer, method)
    row = next(capture_rows, None)
    if row is None or tuple(row)[:3] != (0, frames, "measurement") or next(capture_rows, None) is not None:
        raise PocketError("A live edition requires one whole-clock capture record")
    capture = json.loads(row["value"])
    missing = capture.get("missing_frames")
    _integer(missing, 0, frames - 1, "missing_frames")
    _integer(capture.get("captured_frames"), frames - missing, frames - missing, "captured_frames")
    identity = capture.get("stream_id")
    if (
        not isinstance(identity, str)
        or len(identity) != 32
        or any(c not in "0123456789abcdef" for c in identity)
    ):
        raise PocketError("Invalid live stream identity")
    producer = _PARTIAL if missing else PRODUCER
    if (
        capture.get("source_sha256") != source["sha256"]
        or capture.get("sample_format") != "f32le"
        or capture.get("signal_producer") != producer
    ):
        raise PocketError("Live capture metadata disagrees with its source or signal producer")
    capture_spans = spans(capture_layer, method)
    expect_span(capture_spans, 0, frames)
    if next(capture_spans, None) is not None:
        raise PocketError("Unexpected live capture coverage")

    gap_spans = spans(gap_layer, method)
    run_spans = spans(LAYER, producer)
    windows = records(LAYER, _PARTIAL)
    gap_total = run_start = 0
    for gap in chain(records(gap_layer, method), (None,)):
        run_end = gap["start_frame"] if gap is not None else frames
        if run_end < run_start:
            raise PocketError("Live gap intervals overlap")
        if run_end > run_start:
            expect_span(run_spans, run_start, run_end)
            if missing:
                local_source = dict(source, frames=run_end - run_start)
                pos = run_start
                while pos < run_end:
                    win = next(windows, None)
                    if win is None or win["start_frame"] != pos or win["basis"] != "measurement":
                        raise PocketError("Live signal windows must tile every observed run")
                    end = win["end_frame"]
                    validate_window(json.loads(win["value"]), pos - run_start, end - run_start, local_source)
                    pos = end
        if gap is not None:
            if gap["basis"] != "authored":
                raise PocketError("Live gap reasons require authored evidence")
            _text(json.loads(gap["value"]).get("reason"), "gap reason")
            run_start = gap["end_frame"]
            expect_span(gap_spans, run_end, run_start)
            gap_total += run_start - run_end
    if gap_total != missing or any(
        next(items, None) is not None for items in (gap_spans, run_spans, windows)
    ):
        raise PocketError("Live capture coverage, signal rows or missing-frame count disagree")
    if not missing and next(spans(LAYER, _PARTIAL), None) is not None:
        raise PocketError("An uninterrupted capture has unexpected partial-run coverage")


def aural_live_seal(
    *, path: str, output_path: str, audio_path: str | None = None, source_path: str | None = None
) -> dict:
    """Bind a finished live journal to an exact recording and publish a portable AURAL edition."""
    out = Path(output_path).expanduser().absolute()
    if os.path.lexists(out):
        raise PocketError("AURAL output already exists; choose a fresh path")
    if audio_path is not None and source_path is not None:
        raise PocketError("Supply either an audio_path for the captured WAV or an existing source_path")
    wave_path = Path(source_path or audio_path or out.with_suffix(".wav")).expanduser().absolute()
    if wave_path.resolve() == out.resolve() or wave_path.resolve() == Path(path).expanduser().resolve():
        raise PocketError("Live journal, audio and AURAL paths must be distinct")
    with closing(_connection(path, "ro")) as db, _transaction(db):
        s = db.execute("SELECT * FROM session WHERE id=1").fetchone()
        if s["state"] != "finished" or not s["frame"] or s["lost"] == s["frame"]:
            raise PocketError("Sealing requires a finished live stream containing captured PCM")
        if s["lost"] and source_path is None:
            raise PocketError("A stream containing gaps requires a recorded source covering the full clock")
        with tempfile.TemporaryDirectory(dir=out.parent if source_path else wave_path.parent) as scratch:
            if source_path:
                audio = wave_path
                stamp = _stamp(audio)
                asset = identify_audio(audio)
                if (asset["frames"], asset["channels"], asset["sample_rate"]) != (
                    s["frame"],
                    s["channels"],
                    s["sample_rate"],
                ):
                    raise PocketError("Final recording geometry differs from the captured clock")
                with sf.SoundFile(audio) as ref:
                    _verify_pcm(db, s, reference=ref)
            else:
                audio = Path(scratch) / "captured.wav"
                with sf.SoundFile(
                    audio,
                    "w",
                    samplerate=s["sample_rate"],
                    channels=s["channels"],
                    format="RF64",
                    subtype="FLOAT",
                    endian="LITTLE",
                ) as wave:
                    _verify_pcm(db, s, output=wave)
                asset = identify_audio(audio)
            with new_record(out, asset) as writer:
                _project(db, s, writer, asset["sha256"])
                if source_path:
                    if _stamp(audio) != stamp:
                        raise PocketError("Final recording changed during seal")
                else:
                    try:
                        os.link(audio, wave_path)
                    except FileExistsError as exc:
                        if (
                            wave_path.is_symlink()
                            or not wave_path.is_file()
                            or sha256_file(wave_path) != asset["sha256"]
                        ):
                            raise PocketError(
                                "Audio destination already contains a different recording"
                            ) from exc
    return {
        "schema": "pocket.aural-live-seal/v1",
        "stream_id": s["stream_id"],
        "source_sha256": asset["sha256"],
        "source_path": str(wave_path),
        "output_path": str(out),
        "frames": s["frame"],
        "missing_frames": s["lost"],
    }


def capture_stdin(args, stream):
    """CLI transport for an explicitly chosen source and fixed clock."""
    if args.mode == "start":
        sink = LiveCapture.create(args.path, sample_rate=args.sample_rate, channels=args.channels)
    else:
        if (args.gap_frames is None) != (args.gap_reason is None):
            raise PocketError("Supply both gap-frames and gap-reason for missing source frames")
        sink = LiveCapture.resume(args.path, stream_id=args.stream_id, start_frame=args.start_frame)
    with sink:
        if args.mode == "resume" and args.gap_frames is not None:
            sink.gap(args.gap_frames, args.gap_reason)
        pump(sink, stream)
        if not args.checkpoint:
            sink.finish()
        return {
            "schema": "pocket.aural-live-capture/v1",
            "stream_id": sink.stream_id,
            "committed_frame": sink.frame,
            "state": "active" if args.checkpoint else "finished",
        }
