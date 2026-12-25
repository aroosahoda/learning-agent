"""Crash-safe file writes and cross-platform locking."""

from __future__ import annotations

import contextlib
import json
import os
import stat
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from filelock import FileLock, Timeout


def _fsync_dir(directory: Path) -> None:
    if os.name != "posix":  # Windows cannot fsync directories
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write_text(path: Path | str, text: str, mode: int = 0o600) -> None:
    """Write via temp file + fsync + rename so readers never see a half-written file."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            os.chmod(tmp, mode)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
    _fsync_dir(path.parent)


def atomic_write_json(path: Path | str, obj: Any) -> None:
    atomic_write_text(path, json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def _check_regular_target(path: Path) -> None:
    """Reject existing symlinks (including dangling links) and special files."""
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISREG(mode):
        raise ValueError(f"not a regular file: {path}")


def durable_append(path: Path, data: bytes) -> None:
    """Append all bytes and sync them. Caller must hold the relevant file lock."""
    _check_regular_target(path)
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    try:
        if sys.platform != "win32" and os.name == "posix":
            os.fchmod(fd, 0o600)
        remaining = memoryview(data)
        while remaining:
            written = os.write(fd, remaining)
            if written <= 0:
                raise OSError(f"short write made no progress: {path}")
            remaining = remaining[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    _fsync_dir(path.parent)


@contextlib.contextmanager
def file_lock(target: Path | str, timeout: float = 10.0) -> Iterator[None]:
    """Advisory lock on '<target>.lock'. Works on Linux, macOS and Windows."""
    path = Path(str(target) + ".lock")
    _check_regular_target(path)
    with FileLock(str(path), timeout=timeout, mode=0o600):
        yield


class SessionBusyError(RuntimeError):
    """Raised when another process owns the session lock."""


@contextlib.contextmanager
def session_lock(lock: FileLock) -> Iterator[None]:
    """Acquire exclusive ownership of a session."""
    try:
        lock.acquire(timeout=0)
    except Timeout as exc:
        raise SessionBusyError("Session is already active in another process.") from exc

    try:
        yield
    finally:
        lock.release()
