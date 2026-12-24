import json
import os
import stat

import pytest

from modules.state.atomic import atomic_write_json, atomic_write_text, durable_append, file_lock


def test_atomic_text_and_json_preserve_complete_content(tmp_path):
    path = tmp_path / "state.json"
    atomic_write_text(path, "old")
    atomic_write_json(path, {"topic": "a\nb", "text": "π"})
    assert json.loads(path.read_text(encoding="utf-8")) == {"topic": "a\nb", "text": "π"}
    assert list(tmp_path.iterdir()) == [path]


def test_failed_replace_preserves_original_and_cleans_temp(tmp_path, monkeypatch):
    path = tmp_path / "state.txt"
    atomic_write_text(path, "original")

    def fail(*args):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="simulated"):
        atomic_write_text(path, "replacement")
    assert path.read_text(encoding="utf-8") == "original"
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_atomic_write_is_private(tmp_path):
    path = tmp_path / "private"
    atomic_write_text(path, "sensitive")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_durable_append_retries_short_writes(tmp_path, monkeypatch):
    path = tmp_path / "log"
    original_write = os.write

    def short_write(fd, data):
        return original_write(fd, data[:3])

    monkeypatch.setattr(os, "write", short_write)
    durable_append(path, b"abcdefghijk\n")
    assert path.read_bytes() == b"abcdefghijk\n"


def test_durable_append_raises_if_write_makes_no_progress(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "write", lambda fd, data: 0)
    with pytest.raises(OSError, match="no progress"):
        durable_append(tmp_path / "log", b"event")


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_existing_append_and_lock_files_are_private(tmp_path):
    path = tmp_path / "log"
    path.write_bytes(b"old\n")
    path.chmod(0o644)
    with file_lock(path):
        assert stat.S_IMODE(path.with_name("log.lock").stat().st_mode) == 0o600
        durable_append(path, b"new\n")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.read_bytes() == b"old\nnew\n"
