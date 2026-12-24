import json
import multiprocessing as mp
import os
from pathlib import Path

import pytest

from modules.state.events import CorruptLogError, EventLog, read_events

SID = "2026-09-28-topic-abcdef"


def test_append_assigns_increasing_seq_and_validates(paths):
    log = EventLog(paths, SID)
    assert log.append("session_started", topic="t")["seq"] == 1
    assert log.append("state_transition", **{"from": "GREET", "to": "PLAN"})["seq"] == 2
    assert [e["seq"] for e in log.read()] == [1, 2]


def test_invalid_events_are_rejected_and_not_written(paths):
    log = EventLog(paths, SID)
    with pytest.raises(Exception):
        log.append("not_an_event")
    with pytest.raises(Exception):
        log.append("state_transition", to="PLAN")  # missing 'from'
    with pytest.raises(Exception):
        log.append("quiz_answered", node="x", correct=True, confidence="high")  # bad node id
    assert not log.path.exists() or log.path.read_bytes() == b""


def test_reserved_keys_cannot_be_overridden(paths):
    with pytest.raises(ValueError):
        EventLog(paths, SID).append("session_started", topic="t", seq=99)


def test_newlines_in_values_cannot_forge_extra_records(paths):
    log = EventLog(paths, SID)
    log.append("session_started", topic='x"}\n{"event":"session_ended"')
    assert len(log.read()) == 1 and len(log.path.read_text().splitlines()) == 1


def test_oversized_event_rejected(paths):
    log = EventLog(paths, SID, max_event_bytes=1024)
    with pytest.raises(ValueError):
        log.append("checkpoint", state="GREET", summary="x" * 1500)


def test_torn_tail_is_quarantined_then_log_continues(paths):
    log = EventLog(paths, SID)
    log.append("session_started", topic="t")
    with open(log.path, "ab") as f:
        f.write(b'{"t":"2026-09-28T00:00:00Z","event":"chec')  # crash mid-write
    with pytest.raises(CorruptLogError):
        log.read()  # strict reader refuses
    rec = log.append("checkpoint", state="GREET")  # writer repairs the tail
    assert rec["seq"] == 2
    assert len(log.read()) == 2
    assert b"chec" in Path(f"{log.path}.torn").read_bytes()


def test_mid_file_corruption_is_never_silently_skipped(paths):
    log = EventLog(paths, SID)
    log.append("session_started", topic="t")
    log.append("checkpoint", state="GREET")
    lines = log.path.read_text().splitlines()
    log.path.write_text("garbage\n" + lines[1] + "\n")
    with pytest.raises(CorruptLogError):
        log.read()


def test_seq_gap_and_foreign_session_detected(paths):
    log = EventLog(paths, SID)
    log.append("session_started", topic="t")
    log.append("checkpoint", state="GREET")
    lines = log.path.read_text().splitlines()
    log.path.write_text(lines[0] + "\n" + lines[1].replace('"seq":2', '"seq":5') + "\n")
    with pytest.raises(CorruptLogError):
        read_events(log.path, SID)
    log.path.write_text(lines[0].replace(SID, "2026-09-28-other-000000") + "\n")
    with pytest.raises(CorruptLogError):
        read_events(log.path, SID)


def _worker(args):
    root, n = args
    from modules.state.paths import AlvarPaths

    log = EventLog(AlvarPaths(root), SID)
    for _ in range(n):
        log.append("checkpoint", state="GREET")


def test_concurrent_writers_never_duplicate_or_lose_seq(paths):
    EventLog(paths, SID).append("session_started", topic="t")
    with mp.get_context("spawn").Pool(4) as pool:
        pool.map(_worker, [(paths.root, 15)] * 4)
    events = EventLog(paths, SID).read()
    assert [e["seq"] for e in events] == list(range(1, 62))
    json.dumps(events)


@pytest.mark.parametrize("bad_line", [b"garbage\n", b'{"seq":2}\n'])
def test_append_refuses_corrupt_committed_records(paths, bad_line):
    log = EventLog(paths, SID)
    log.append("session_started", topic="t")
    log.append("checkpoint", state="GREET")
    good = log.path.read_bytes()
    for corrupted in (bad_line + good, good + bad_line, good + bad_line + b'{"partial"'):
        log.path.write_bytes(corrupted)
        with pytest.raises(CorruptLogError):
            log.append("checkpoint", state="GREET")
        assert log.path.read_bytes() == corrupted
        assert not Path(f"{log.path}.torn").exists()


def test_repeated_torn_tails_preserve_quarantine_and_prior_events(paths):
    log = EventLog(paths, SID)
    start = log.append("session_started", topic="t")
    for fragment in (b'{"first"', b'{"second": "\xe2\x82'):
        with log.path.open("ab") as f:
            f.write(fragment)
        log.append("checkpoint", state="GREET")
    assert log.read()[0] == start
    assert [e["seq"] for e in log.read()] == [1, 2, 3]
    assert Path(f"{log.path}.torn").read_bytes() == b'{"first"\n{"second": "\xe2\x82\n'


def test_invalid_new_event_does_not_modify_torn_log(paths):
    from modules.schema_check import SchemaError

    log = EventLog(paths, SID)
    log.append("session_started", topic="t")
    original = log.path.read_bytes() + b'{"partial"'
    log.path.write_bytes(original)
    with pytest.raises(SchemaError):
        log.append("checkpoint")
    assert log.path.read_bytes() == original
    assert not Path(f"{log.path}.torn").exists()


def test_quarantine_failure_leaves_original_log_untouched(paths, monkeypatch):
    log = EventLog(paths, SID)
    log.append("session_started", topic="t")
    original = log.path.read_bytes() + b'{"partial"'
    log.path.write_bytes(original)

    def fail(fd):
        raise OSError("simulated fsync failure")

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError, match="simulated fsync failure"):
        log.append("checkpoint", state="GREET")
    assert log.path.read_bytes() == original


@pytest.mark.parametrize("suffix", [".torn", ".lock"])
def test_event_sidecars_reject_symlinks(paths, tmp_path, suffix):
    log = EventLog(paths, SID)
    log.append("session_started", topic="t")
    original = log.path.read_bytes() + b'{"partial"'
    log.path.write_bytes(original)
    target = tmp_path / "outside"
    target.write_bytes(b"untouched")
    sidecar = Path(f"{log.path}{suffix}")
    sidecar.unlink(missing_ok=True)
    try:
        sidecar.symlink_to(target)
    except OSError:
        pytest.skip("symlink creation unavailable")
    with pytest.raises(ValueError, match="not a regular file"):
        log.append("checkpoint", state="GREET")
    assert log.path.read_bytes() == original
    assert target.read_bytes() == b"untouched"


def _crash_mid_append(path, ready):
    from modules.state.atomic import file_lock

    with file_lock(path):
        with path.open("ab") as f:
            f.write(b'{"crash":')
            f.flush()
            os.fsync(f.fileno())
        ready.set()
        # The parent kills us while we still own the lock.
        import time

        time.sleep(60)


def test_killed_writer_releases_lock_and_next_append_repairs_tail(paths):
    log = EventLog(paths, SID)
    first = log.append("session_started", topic="t")
    ctx = mp.get_context("spawn")
    ready = ctx.Event()
    process = ctx.Process(target=_crash_mid_append, args=(log.path, ready))
    process.start()
    try:
        assert ready.wait(15), "writer did not reach the simulated crash point"
    finally:
        if process.is_alive():
            process.kill()
        process.join(15)
    assert process.exitcode is not None and process.exitcode != 0
    assert log.append("checkpoint", state="GREET")["seq"] == 2
    assert log.read()[0] == first
    assert Path(f"{log.path}.torn").read_bytes() == b'{"crash":\n'


def test_expected_sequence_rejects_stale_append_without_repair(paths):
    log = EventLog(paths, "2026-01-01-test-abcdef")
    log.append("session_started", topic="test")
    with log.path.open("ab") as stream:
        stream.write(b'{"t":')
    before = log.path.read_bytes()
    assert len(log.read_committed()) == 1
    assert log.path.read_bytes() == before
    with pytest.raises(ValueError, match="event log changed"):
        log.append("checkpoint", expected_last_seq=0, state="GREET")
    assert log.path.read_bytes() == before
    assert not log.path.with_suffix(".jsonl.torn").exists()
