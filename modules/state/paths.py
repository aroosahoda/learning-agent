"""The .alvar/ folder: creation and safe path resolution (Phase 1.2)."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from filelock import FileLock

from modules.schema_check import validate
from modules.state.atomic import atomic_write_json, atomic_write_text

SUBDIRS = ("maps", "sessions", "events", "visuals", "cache/sources")
SESSION_ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-[a-z0-9-]{1,60}-[0-9a-f]{6}$")
_NON_SLUG = re.compile(r"[^a-z0-9]+")
_LEARNER_STUB = (
    "# Learner profile\n\n<!-- Populated in Phase 2.3. Ground truths, pace, voice, known misconceptions. -->\n"
)


class UnsafePathError(ValueError):
    """A path escaped .alvar/ or traverses a symlink."""


def slugify(text: str, max_len: int = 60) -> str:
    slug = _NON_SLUG.sub("-", text.strip().lower()).strip("-")[:max_len].strip("-")
    if not slug:
        raise ValueError("name has no usable characters (need a-z or 0-9)")
    return slug


@dataclass(frozen=True)
class AlvarPaths:
    root: Path  # absolute, resolved path of the .alvar directory

    @classmethod
    def for_project(cls, project_dir: Path | str = ".") -> AlvarPaths:
        return cls(Path(project_dir).resolve() / ".alvar")

    @property
    def project_root(self) -> Path:
        """Return the root directory of the project."""
        return self.root.parent

    # -- safety ---------------------------------------------------------
    def _safe(self, *parts: str) -> Path:
        """Resolve a path safely within the .alvar directory."""
        root = self.root

        if root.is_symlink():
            raise UnsafePathError(f"{root} is a symlink")

        candidate = root

        for part in parts:
            if not part or part in {".", ".."} or "/" in part or "\\" in part or ":" in part or "\x00" in part:
                raise UnsafePathError(f"invalid path component: {part!r}")

            candidate = candidate / part

            if candidate.is_symlink():
                raise UnsafePathError(f"symlink not allowed: {candidate}")

        resolved = candidate.resolve()

        if not resolved.is_relative_to(root):
            raise UnsafePathError(f"path escapes .alvar/: {candidate}")

        return resolved

    # -- well-known locations ------------------------------------------
    @property
    def learner_md(self) -> Path:
        return self._safe("LEARNER.md")

    @property
    def review_queue(self) -> Path:
        return self._safe("review-queue.json")

    def events_dir(self) -> Path:
        return self._safe("events")

    def events_file(self, session_id: str) -> Path:
        return self._safe("events", f"{self._check_session_id(session_id)}.jsonl")

    def session_file(self, session_id: str) -> Path:
        return self._safe("sessions", f"{self._check_session_id(session_id)}.md")

    def session_lock_file(self, session_id: str) -> Path:
        """Return the lock file path for a learning session."""
        return self._safe(
            "sessions",
            f"{self._check_session_id(session_id)}.lock",
        )

    def map_file(self, topic: str) -> Path:
        return self._safe("maps", f"{slugify(topic)}.md")

    @staticmethod
    def _check_session_id(session_id: str) -> str:
        if not SESSION_ID_RE.fullmatch(session_id):
            raise ValueError(f"invalid session id: {session_id!r}")
        return session_id

    @staticmethod
    def _ensure_private_dir(directory: Path) -> None:
        """Create a directory with private permissions."""
        if directory.is_symlink():
            raise UnsafePathError(f"symlink not allowed: {directory}")

        directory.mkdir(mode=0o700, exist_ok=True)

        if directory.is_symlink() or not directory.is_dir():
            raise UnsafePathError(f"not a safe directory: {directory}")

        if os.name == "posix":
            os.chmod(directory, 0o700)

    @staticmethod
    def _ensure_private_file(path: Path) -> None:
        """Restrict permissions without modifying file contents."""
        if path.is_symlink() or not path.is_file():
            raise UnsafePathError(f"not a safe file: {path}")

        if os.name == "posix":
            os.chmod(path, 0o600)

    # -- lifecycle ------------------------------------------------------
    def init(self) -> None:
        """Initialize the .alvar state directory safely and idempotently."""
        self._ensure_private_dir(self.root)

        lock_path = self._safe(".init.lock")

        if lock_path.exists():
            self._ensure_private_file(lock_path)

        with FileLock(str(lock_path), timeout=10, mode=0o600):
            self._ensure_private_file(lock_path)

            # Create all required directories.
            for sub in SUBDIRS:
                current = self.root
                parts: list[str] = []

                for part in sub.split("/"):
                    parts.append(part)
                    current = self._safe(*parts)
                    self._ensure_private_dir(current)

            # Resolve the initial state files.
            learner = self.learner_md
            queue = self.review_queue

            for path in (learner, queue):
                if path.is_symlink():
                    raise UnsafePathError(f"symlink not allowed: {path}")

                if path.exists() and not path.is_file():
                    raise UnsafePathError(f"not a safe file: {path}")

            # Create files only if they do not already exist.
            if not learner.exists():
                atomic_write_text(learner, _LEARNER_STUB)

            if not queue.exists():
                atomic_write_json(
                    queue,
                    {"version": 1, "cards": []},
                )

            # Restrict permissions without overwriting existing data.
            self._ensure_private_file(learner)
            self._ensure_private_file(queue)

            # Validate the existing or newly created review queue.
            validate(
                "review_queue",
                json.loads(queue.read_text(encoding="utf-8")),
            )
