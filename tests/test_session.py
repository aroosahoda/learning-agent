import multiprocessing
from pathlib import Path

import pytest

from modules.state import session as session_module
from modules.state.events import CorruptLogError
from modules.state.paths import AlvarPaths
from modules.state.session import Config, Session, SessionError, replay
from modules.state.states import State


def test_start_creates_log_and_markdown_stub(paths, cfg):
    s = Session.start(paths, "Differential Forms", cfg)
    assert s.snapshot.state is State.GREET and s.snapshot.last_seq == 1
    assert paths.events_file(s.snapshot.session_id).exists()
    assert paths.session_file(s.snapshot.session_id).read_text().startswith("---\nsession:")


def test_topic_cannot_inject_frontmatter(paths, cfg):
    s = Session.start(paths, 'x" admin: true --- y', cfg)
    md = paths.session_file(s.snapshot.session_id).read_text()
    front = md.split("---\n")[1]
    assert front.count("\n") == 2  # exactly: session + topic
    assert front.splitlines()[1].startswith('topic: "')  # value stays one quoted string


@pytest.mark.parametrize("topic", ["", "   ", "a" * 201, "bad\x00topic", "line\nbreak"])
def test_bad_topics_rejected(paths, cfg, topic):
    with pytest.raises(SessionError):
        Session.start(paths, topic, cfg)


def test_resume_restores_state_and_logs_resume(paths, cfg):
    s = Session.start(paths, "topic", cfg)
    s.record_transition(State.PLAN)
    s.record_transition(State.TEACH)
    r = Session.resume(paths, s.snapshot.session_id, cfg)
    assert r.snapshot.state is State.TEACH
    assert r.log.read()[-1]["event"] == "session_resumed"


def test_ended_session_cannot_be_resumed_and_find_skips_it(paths, cfg):
    a = Session.start(paths, "aaa", cfg)
    a.end()
    with pytest.raises(SessionError):
        Session.resume(paths, a.snapshot.session_id, cfg)
    assert Session.find_resumable(paths) is None
    b = Session.start(paths, "bbb", cfg)
    assert Session.find_resumable(paths) == b.snapshot.session_id


def test_find_resumable_skips_corrupt_logs(paths, cfg):
    s = Session.start(paths, "topic", cfg)
    paths.events_file(s.snapshot.session_id).write_text("garbage\n")
    assert Session.find_resumable(paths) is None


def test_resume_unknown_or_malicious_id(paths, cfg):
    with pytest.raises(SessionError):
        Session.resume(paths, "2026-09-28-nothing-abcdef", cfg)
    with pytest.raises(ValueError):
        Session.resume(paths, "../../../etc/passwd", cfg)


def test_replay_rejects_event_after_end_and_missing_start():
    base = {"t": "2026-01-01T00:00:00Z", "session": "2026-01-01-x-abcdef"}
    start = {**base, "event": "session_started", "seq": 1, "topic": "x"}
    end = {**base, "event": "session_ended", "seq": 2, "reason": "completed"}
    late = {**base, "event": "checkpoint", "seq": 3, "state": "GREET"}
    with pytest.raises(CorruptLogError):
        replay([start, end, late])
    with pytest.raises(CorruptLogError):
        replay([end])


def test_session_refuses_to_write_on_top_of_corruption_or_after_end(paths, cfg):
    s = Session.start(paths, "topic", cfg)
    f = paths.events_file(s.snapshot.session_id)
    good = f.read_text()
    f.write_text("garbage\n" + good)
    before = f.read_bytes()
    with pytest.raises(CorruptLogError):
        s.checkpoint("x")
    assert f.read_bytes() == before  # nothing appended
    f.write_text(good)
    other = Session.resume(paths, s.snapshot.session_id, cfg)
    other.end()
    with pytest.raises(SessionError):  # stale handle must not write after end
        s.checkpoint("late")


def _try_resume_session(
    project_dir: str,
    session_id: str,
) -> str:
    paths = AlvarPaths.for_project(project_dir)

    try:
        Session.resume(
            paths,
            session_id,
            Config(),
        )
    except SessionError as exc:
        return str(exc)

    return "resumed"


def test_session_lock_blocks_other_process(
    paths: AlvarPaths,
    cfg: Config,
) -> None:
    session = Session.start(
        paths,
        "Python",
        cfg,
    )

    session_id = session.snapshot.session_id

    context = multiprocessing.get_context("spawn")

    with context.Pool(processes=1) as pool:
        with session.drive():
            result = pool.apply_async(
                _try_resume_session,
                (
                    str(paths.project_root),
                    session_id,
                ),
            )

            assert "already active" in result.get(timeout=15)

        # Once the lock is released, resumption should work.
        result = pool.apply_async(
            _try_resume_session,
            (
                str(paths.project_root),
                session_id,
            ),
        )

        assert result.get(timeout=15) == "resumed"


def test_different_sessions_have_independent_locks(
    paths: AlvarPaths,
    cfg: Config,
) -> None:
    first = Session.start(
        paths,
        "Python",
        cfg,
    )

    second = Session.start(
        paths,
        "Machine Learning",
        cfg,
    )

    context = multiprocessing.get_context("spawn")

    with context.Pool(processes=1) as pool, first.drive():
        result = pool.apply_async(
            _try_resume_session,
            (
                str(paths.project_root),
                second.snapshot.session_id,
            ),
        )

        assert result.get(timeout=15) == "resumed"


def test_session_lock_released_after_exception(
    paths: AlvarPaths,
    cfg: Config,
) -> None:
    session = Session.start(
        paths,
        "Python",
        cfg,
    )

    with pytest.raises(RuntimeError, match="Test error"), session.drive():
        raise RuntimeError("Test error")

    resumed = Session.resume(
        paths,
        session.snapshot.session_id,
        cfg,
    )

    assert resumed.snapshot.session_id == session.snapshot.session_id


def test_nested_session_operations(
    paths: AlvarPaths,
    cfg: Config,
) -> None:
    session = Session.start(
        paths,
        "Python",
        cfg,
    )

    with session.drive():
        session.checkpoint("First checkpoint")
        session.checkpoint("Second checkpoint")

    events = session.log.read()

    checkpoints = [event for event in events if event["event"] == "checkpoint"]

    assert len(checkpoints) == 2


def test_resume_recovers_missing_session_stub(
    paths: AlvarPaths,
    cfg: Config,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_write(
        path: Path | str,
        text: str,
        mode: int = 0o600,
    ) -> None:
        raise OSError("Simulated write failure")

    with monkeypatch.context() as patch:
        patch.setattr(
            session_module,
            "atomic_write_text",
            fail_write,
        )

        with pytest.raises(
            OSError,
            match="Simulated write failure",
        ):
            Session.start(paths, "Python", cfg)

    session_id = Session.find_resumable(paths)

    assert session_id is not None
    assert not paths.session_file(session_id).exists()

    resumed = Session.resume(
        paths,
        session_id,
        cfg,
    )

    assert resumed.snapshot.session_id == session_id
    assert paths.session_file(session_id).is_file()

    content = paths.session_file(session_id).read_text(encoding="utf-8")

    assert "# Session: python" in content


def test_resume_preserves_existing_session_notes(
    paths: AlvarPaths,
    cfg: Config,
) -> None:
    session = Session.start(
        paths,
        "Python",
        cfg,
    )

    session_id = session.snapshot.session_id
    session_file = paths.session_file(session_id)

    original = session_file.read_text(encoding="utf-8")

    updated = original + "\nMy learning notes.\n"

    session_file.write_text(
        updated,
        encoding="utf-8",
    )

    Session.resume(
        paths,
        session_id,
        cfg,
    )

    assert session_file.read_text(encoding="utf-8") == updated
