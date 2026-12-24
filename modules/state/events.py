"""Append-only, schema-validated JSONL event log (Phase 1.5). Source of truth for resume."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from modules.schema_check import SchemaError, validate
from modules.state.atomic import _check_regular_target, durable_append, file_lock
from modules.state.paths import AlvarPaths

_RESERVED = {"t", "event", "session", "seq"}


class CorruptLogError(RuntimeError):
    """The log has damage beyond a torn final line. Never auto-repaired."""


def utcnow() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class EventLog:
    def __init__(self, paths: AlvarPaths, session_id: str, max_event_bytes: int = 16384) -> None:
        self.session_id = session_id
        self._paths = paths
        paths.events_file(session_id)  # fail early on invalid IDs or unsafe paths
        self.max_event_bytes = max_event_bytes

    @property
    def path(self) -> Path:
        return self._paths.events_file(self.session_id)

    def append(self, event: str, /, *, expected_last_seq: int | None = None, **fields: Any) -> dict[str, Any]:
        clash = _RESERVED & fields.keys()
        if clash:
            raise ValueError(f"fields may not set reserved keys: {sorted(clash)}")
        path = self.path
        with file_lock(path):
            raw = _read_raw(path)
            prefix, separator, torn = raw.rpartition(b"\n")
            committed = prefix + separator
            # Verify the whole committed prefix before changing anything on disk.
            last_seq = len(_read_complete_events(path, committed, self.session_id))
            if expected_last_seq is not None and expected_last_seq != last_seq:
                raise ValueError(f"event log changed: expected last seq {expected_last_seq}, found {last_seq}")
            seq = last_seq + 1
            record = {"t": utcnow(), "event": event, "session": self.session_id, "seq": seq, **fields}
            validate("event", record)
            line = (json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode(
                "utf-8"
            )
            if len(line) > self.max_event_bytes:
                raise ValueError(f"event is {len(line)} bytes; limit is {self.max_event_bytes}")

            if torn:
                # Persist the evidence before truncating. On a second crash the
                # quarantine may contain a duplicate fragment, but no prior event is lost.
                durable_append(path.with_name(path.name + ".torn"), torn + b"\n")
                with path.open("rb+") as f:
                    f.truncate(len(committed))
                    f.flush()
                    os.fsync(f.fileno())
            durable_append(path, line)
        return record

    def read_committed(self) -> list[dict[str, Any]]:
        """Inspect the validated LF-terminated prefix without repairing a torn tail.

        Session recovery uses this before appending a resume event under its
        session lock. All complete records must still pass schema/sequence checks.
        """
        path = self.path
        if not path.exists():
            return []
        with file_lock(path):
            prefix, separator, _ = _read_raw(path).rpartition(b"\n")
            return _read_complete_events(path, prefix + separator, self.session_id)

    def read(self) -> list[dict[str, Any]]:
        """Strictly read every event. Raises CorruptLogError on any inconsistency."""
        return read_events(self.path, self.session_id)


def _read_raw(path: Path) -> bytes:
    try:
        _check_regular_target(path)
    except ValueError as e:
        raise CorruptLogError(str(e)) from e
    return path.read_bytes() if path.exists() else b""


def _read_complete_events(path: Path, raw: bytes, session_id: str | None) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for n, line in enumerate(raw.split(b"\n")[:-1], start=1):
        try:
            rec = json.loads(line.decode("utf-8"))
            validate("event", rec)
        except (ValueError, SchemaError) as e:
            raise CorruptLogError(f"{path}:{n}: {e}") from e
        if rec["seq"] != n:
            raise CorruptLogError(f"{path}:{n}: expected seq {n}, found {rec['seq']}")
        if session_id is not None and rec["session"] != session_id:
            raise CorruptLogError(f"{path}:{n}: belongs to session {rec['session']}")
        events.append(rec)
    return events


def read_events(path: Path, session_id: str | None = None) -> list[dict[str, Any]]:
    """Read a consistent snapshot under the writer lock, without repairing it."""
    if not path.exists() and not path.is_symlink():
        return []
    with file_lock(path):
        raw = _read_raw(path)
        if raw and not raw.endswith(b"\n"):
            raise CorruptLogError(f"{path}: unterminated final line (crash mid-write?)")
        return _read_complete_events(path, raw, session_id)
