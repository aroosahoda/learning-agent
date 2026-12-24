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
    atomic_write_text,
    session_lock,
)
from modules.state.events import CorruptLogError, EventLog, read_events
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
    """Fold events into current state. Pure function -> trivially testable."""
    if not events or events[0]["event"] != "session_started":
        raise CorruptLogError("log must begin with session_started")
    topic, state, ended = events[0]["topic"], State.GREET, False
    for e in events[1:]:
        if ended:
            raise CorruptLogError(f"event seq {e['seq']} after session_ended")
        if e["event"] == "state_transition":
            state = State(e["to"])
        elif e["event"] == "checkpoint":
            state = State(e["state"])
        elif e["event"] == "session_ended":
            ended = True
        elif e["event"] == "session_started":
            raise CorruptLogError(f"duplicate session_started at seq {e['seq']}")
    return SessionSnapshot(events[0]["session"], topic, state, events[-1]["seq"], ended)


class Session:
    def __init__(self, paths: AlvarPaths, snapshot: SessionSnapshot, config: Config) -> None:
        self.paths, self.snapshot, self.config = paths, snapshot, config
        self.log = EventLog(paths, snapshot.session_id, config.logging.max_event_bytes)
        self._lock = FileLock(
            str(paths.session_lock_file(snapshot.session_id)),
            timeout=0,
            mode=0o600,
        )

    @contextmanager
    def drive(self) -> Iterator[None]:
        """Hold exclusive ownership while driving the session."""
        try:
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

        paths.init()

        day = datetime.now(UTC).strftime("%Y-%m-%d")

        for _ in range(5):
            sid = f"{day}-{slugify(topic, 40)}-{secrets.token_hex(3)}"

            lock = FileLock(
                str(paths.session_lock_file(sid)),
                timeout=0,
                mode=0o600,
            )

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
        lock = FileLock(
            str(paths.session_lock_file(session_id)),
            timeout=0,
            mode=0o600,
        )

        try:
            with session_lock(lock):
                events = read_events(
                    paths.events_file(session_id),
                    session_id,
                )

                if not events:
                    raise SessionError("Session not found.")

                snap = replay(events)

                if snap.ended:
                    raise SessionError("Session has already ended.")

                cls._ensure_session_stub(
                    paths,
                    session_id,
                    snap.topic,
                )

                log = EventLog(
                    paths,
                    session_id,
                    config.logging.max_event_bytes,
                )

                log.append(
                    "session_resumed",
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
        files = sorted(paths.events_dir().glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        for f in files:
            try:
                snap = replay(read_events(f, f.stem))
            except (CorruptLogError, ValueError):
                continue  # `validate` command reports these; don't resume damaged sessions
            if not snap.ended:
                return snap.session_id
        return None

    # -- mutations ------------------------------------------------------
    # EventLog.append only inspects the log tail (O(1)); Session therefore re-reads the WHOLE
    # log strictly BEFORE writing, so damage or a concurrent session_ended is caught before
    # another event is appended on top of it.
    def _refresh(self) -> None:
        self.snapshot = replay(self.log.read())

    def _append(self, event: str, /, **fields: object) -> None:
        with self.drive():
            self.log.append(event, **fields)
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
        self._append("session_ended", reason=reason)
