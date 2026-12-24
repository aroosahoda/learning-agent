"""Session init / resume by event replay (Phase 1.6)."""

from __future__ import annotations

import json
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from filelock import FileLock

from modules.config import Config
from modules.state.atomic import (
    SessionBusyError,
    _check_regular_target,
    atomic_write_text,
    session_lock,
)
from modules.state.events import CorruptLogError, EventLog
from modules.state.paths import AlvarPaths, slugify
from modules.state.states import State


class SessionError(RuntimeError):
    pass


@dataclass(frozen=True)
class SessionSnapshot:
    session_id: str
    topic: str
    state: State
    last_seq: int
    ended: bool


def replay(events: list[dict[str, Any]]) -> SessionSnapshot:
    """Fold schema-validated events into a snapshot without performing I/O."""
    if not events or events[0]["event"] != "session_started":
        raise CorruptLogError("log must begin with session_started")
    sid, topic = events[0]["session"], events[0]["topic"]
    state, ended = State.GREET, False
    for seq, e in enumerate(events, start=1):
        if e["seq"] != seq or e["session"] != sid:
            raise CorruptLogError(f"event seq {seq}: sequence or session mismatch")
        if seq == 1:
            continue
        if ended:
            raise CorruptLogError(f"event seq {seq} after session_ended")
        if e["event"] == "state_transition":
            if e["from"] != state.value:
                raise CorruptLogError(f"event seq {seq}: transition source does not match {state.value}")
            state = State(e["to"])
        elif e["event"] == "checkpoint":
            if e["state"] != state.value:
                raise CorruptLogError(f"event seq {seq}: checkpoint does not match {state.value}")
        elif e["event"] == "session_resumed":
            if e["from_seq"] != seq - 1:
                raise CorruptLogError(f"event seq {seq}: resume does not reference preceding event")
        elif e["event"] == "session_ended":
            ended = True
        elif e["event"] == "session_started":
            raise CorruptLogError(f"duplicate session_started at seq {seq}")
    return SessionSnapshot(sid, topic, state, len(events), ended)


def _session_file_lock(paths: AlvarPaths, session_id: str) -> FileLock:
    lock_path = paths.session_lock_file(session_id)
    _check_regular_target(lock_path)
    return FileLock(str(lock_path), timeout=0, mode=0o600)


class Session:
    def __init__(self, paths: AlvarPaths, snapshot: SessionSnapshot, config: Config) -> None:
        self.paths, self.snapshot, self.config = paths, snapshot, config
        self.log = EventLog(paths, snapshot.session_id, config.logging.max_event_bytes)
        self._lock = _session_file_lock(paths, snapshot.session_id)

    @contextmanager
    def drive(self) -> Iterator[None]:
        """Hold exclusive ownership while driving the session."""
        try:
            _check_regular_target(self.paths.session_lock_file(self.snapshot.session_id))
            with session_lock(self._lock):
                self._refresh()

                if self.snapshot.ended:
                    raise SessionError("Session has already ended.")

                yield
        except SessionBusyError as exc:
            raise SessionError(str(exc)) from exc

    @staticmethod
    def _ensure_session_stub(
        paths: AlvarPaths,
        session_id: str,
        topic: str,
    ) -> None:
        session_file = paths.session_file(session_id)

        if session_file.exists():
            if not session_file.is_file():
                raise SessionError("Session path is not a regular file.")
            return

        stub = f"---\nsession: {session_id}\ntopic: {json.dumps(topic)}\n---\n\n# Session: {slugify(topic)}\n"

        atomic_write_text(session_file, stub)

    @classmethod
    def start(
        cls,
        paths: AlvarPaths,
        topic: str,
        config: Config,
    ) -> Session:
        topic = topic.strip()

        if not 1 <= len(topic) <= 200 or not topic.isprintable():
            raise SessionError("Topic must contain 1–200 printable characters.")

        try:
            slug = slugify(topic, 40)
        except ValueError as exc:
            raise SessionError(str(exc)) from exc

        paths.init()

        day = datetime.now(UTC).strftime("%Y-%m-%d")

        for _ in range(5):
            sid = f"{day}-{slug}-{secrets.token_hex(3)}"
            lock = _session_file_lock(paths, sid)

            try:
                with session_lock(lock):
                    if paths.events_file(sid).exists() or paths.session_file(sid).exists():
                        continue

                    log = EventLog(
                        paths,
                        sid,
                        config.logging.max_event_bytes,
                    )

                    log.append(
                        "session_started",
                        expected_last_seq=0,
                        topic=topic,
                    )

                    cls._ensure_session_stub(
                        paths,
                        sid,
                        topic,
                    )

                    return cls(
                        paths,
                        replay(log.read()),
                        config,
                    )

            except SessionBusyError:
                continue

        raise SessionError("Could not allocate a unique session ID.")

    @classmethod
    def resume(
        cls,
        paths: AlvarPaths,
        session_id: str,
        config: Config,
    ) -> Session:
        log = EventLog(paths, session_id, config.logging.max_event_bytes)
        if not log.path.exists():
            raise SessionError("Session not found.")

        try:
            with session_lock(_session_file_lock(paths, session_id)):
                # Check all committed records and replay invariants first. A torn
                # tail is uncommitted: append() quarantines it before writing.
                events = log.read_committed()
                if not events:
                    raise SessionError("Session has no committed start event.")

                snap = replay(events)
                if snap.ended:
                    raise SessionError("Session has already ended.")

                cls._ensure_session_stub(paths, session_id, snap.topic)

                log.append(
                    "session_resumed",
                    expected_last_seq=snap.last_seq,
                    from_seq=snap.last_seq,
                )

                return cls(
                    paths,
                    replay(log.read()),
                    config,
                )

        except SessionBusyError as exc:
            raise SessionError(str(exc)) from exc

    @classmethod
    def find_resumable(cls, paths: AlvarPaths) -> str | None:
        candidates: list[tuple[float, str]] = []
        for f in paths.events_dir().glob("*.jsonl"):
            try:
                path = paths.events_file(f.stem)
                if path.is_file():
                    candidates.append((path.stat().st_mtime, f.stem))
            except (ValueError, OSError):
                continue  # validate reports unsafe or unreadable entries
        for _, sid in sorted(candidates, reverse=True):
            try:
                with session_lock(_session_file_lock(paths, sid)):
                    snap = replay(EventLog(paths, sid).read_committed())
                    if not snap.ended:
                        return sid
            except (CorruptLogError, SessionBusyError, ValueError, OSError):
                continue
        return None

    # -- mutations ------------------------------------------------------
    # Replay before writing to check session-level invariants, including session_ended.
    # EventLog.append separately validates the committed JSONL prefix under its writer lock.
    def _refresh(self) -> None:
        self.snapshot = replay(self.log.read())

    def _append(self, event: str, /, **fields: object) -> None:
        """Append with ownership already held and a freshly replayed snapshot."""
        self.log.append(event, expected_last_seq=self.snapshot.last_seq, **fields)
        self._refresh()

    def record_transition(self, to: State) -> None:
        with self.drive():
            self._append(
                "state_transition",
                **{
                    "from": self.snapshot.state.value,
                    "to": to.value,
                },
            )

    def checkpoint(self, summary: str) -> None:
        with self.drive():
            self._append(
                "checkpoint",
                state=self.snapshot.state.value,
                summary=summary[:2000],
            )

    def end(self, reason: str = "completed") -> None:
        with self.drive():
            self._append("session_ended", reason=reason)
