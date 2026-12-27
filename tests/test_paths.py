import multiprocessing
import os
import stat
from pathlib import Path

import pytest

from modules.state.paths import AlvarPaths, UnsafePathError, slugify


def test_init_creates_layout_idempotently_and_private(tmp_path):
    p = AlvarPaths.for_project(tmp_path)
    p.init()
    p.learner_md.write_text("keep me")
    p.init()
    assert p.learner_md.read_text() == "keep me"
    for sub in ("maps", "sessions", "events", "visuals", "cache/sources", "cache"):
        assert (p.root / sub).is_dir()
    if os.name == "posix":
        assert oct((p.root / "cache").stat().st_mode & 0o777) == "0o700"
        assert oct(p.root.stat().st_mode & 0o777) == "0o700"


@pytest.mark.parametrize(
    "bad", ["../../etc/passwd", "a/b", "", "X" * 5, "2026-01-01-topic-ZZZZZZ", "2026-01-01-x-abc123/../.."]
)
def test_bad_session_ids_rejected(paths, bad):
    with pytest.raises(ValueError):
        paths.events_file(bad)


def test_slugify_strips_traversal():
    assert slugify("../../Etc/Passwd!!") == "etc-passwd"
    with pytest.raises(ValueError):
        slugify("///")


def test_map_file_stays_inside_root(paths):
    assert paths.map_file("../../x").is_relative_to(paths.root)


@pytest.mark.skipif(os.name != "posix", reason="symlinks need privileges on Windows")
def test_symlinked_dir_is_refused(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    p = AlvarPaths.for_project(proj)
    p.init()
    (p.root / "events").rmdir()
    (p.root / "events").symlink_to(outside)
    with pytest.raises(UnsafePathError):
        p.events_dir()


@pytest.mark.skipif(os.name != "posix", reason="symlinks need privileges on Windows")
def test_symlinked_root_is_refused(tmp_path):
    (tmp_path / "real").mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".alvar").symlink_to(tmp_path / "real")
    with pytest.raises(UnsafePathError):
        AlvarPaths.for_project(proj).init()


@pytest.mark.parametrize(
    "component",
    [
        "",
        ".",
        "..",
        "../outside",
        "..\\outside",
        "folder/file",
        "folder\\file",
        "C:\\Windows",
        "C:outside",
        "\x00",
    ],
)
def test_reject_unsafe_path_components(
    paths: AlvarPaths,
    component: str,
) -> None:
    with pytest.raises(UnsafePathError):
        paths._safe(component)


def test_project_root(tmp_path: Path) -> None:
    paths = AlvarPaths.for_project(tmp_path)

    assert paths.project_root == tmp_path.resolve()


def test_init_preserves_existing_state(
    paths: AlvarPaths,
) -> None:
    paths.learner_md.write_text(
        "# Existing learner data",
        encoding="utf-8",
    )

    original_queue = paths.review_queue.read_bytes()

    paths.init()
    paths.init()

    assert paths.learner_md.read_text(encoding="utf-8") == "# Existing learner data"

    assert paths.review_queue.read_bytes() == original_queue


@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX permissions required",
)
def test_all_managed_directory_permissions(
    paths: AlvarPaths,
) -> None:
    directories = [
        paths.root,
        paths.root / "maps",
        paths.root / "sessions",
        paths.root / "events",
        paths.root / "visuals",
        paths.root / "cache",
        paths.root / "cache" / "sources",
    ]

    for directory in directories:
        directory.chmod(0o755)

    paths.init()

    for directory in directories:
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700


@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX permissions required",
)
def test_existing_file_permissions(
    paths: AlvarPaths,
) -> None:
    files = [
        paths.learner_md,
        paths.review_queue,
    ]

    for path in files:
        path.chmod(0o644)

    paths.init()

    for path in files:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def _initialize_project(project_dir: str) -> None:
    AlvarPaths.for_project(project_dir).init()


def test_concurrent_initialization(
    tmp_path: Path,
) -> None:
    context = multiprocessing.get_context("spawn")

    with context.Pool(processes=4) as pool:
        pool.map(
            _initialize_project,
            [str(tmp_path)] * 8,
        )

    paths = AlvarPaths.for_project(tmp_path)

    assert paths.learner_md.is_file()
    assert paths.review_queue.is_file()
    assert paths.events_dir().is_dir()

    # Verify that the resulting state remains valid.
    paths.init()


def test_session_lock_path(paths: AlvarPaths) -> None:
    session_id = "2026-12-24-python-a1b2c3"

    lock_path = paths.session_lock_file(session_id)

    assert lock_path.parent == paths.root / "sessions"
    assert lock_path.name == f"{session_id}.lock"
    assert lock_path.is_relative_to(paths.root)


@pytest.mark.parametrize(
    "session_id",
    [
        "../outside",
        "../../escape",
        "invalid-session",
        "",
    ],
)
def test_invalid_session_lock_path(
    paths: AlvarPaths,
    session_id: str,
) -> None:
    with pytest.raises(ValueError):
        paths.session_lock_file(session_id)


@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX symlink test",
)
def test_session_lock_rejects_symlink(
    paths: AlvarPaths,
    tmp_path: Path,
) -> None:
    session_id = "2026-12-24-python-a1b2c3"

    outside = tmp_path / "outside.lock"
    outside.write_text("protected", encoding="utf-8")

    lock_path = paths.session_lock_file(session_id)
    lock_path.symlink_to(outside)

    with pytest.raises(UnsafePathError):
        paths.session_lock_file(session_id)

    assert outside.read_text(encoding="utf-8") == "protected"


@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX symlink test",
)
@pytest.mark.parametrize(
    "filename",
    ["LEARNER.md", "review-queue.json"],
)
def test_init_rejects_dangling_symlink(
    paths: AlvarPaths,
    tmp_path: Path,
    filename: str,
) -> None:
    target = tmp_path / "nonexistent.txt"
    state_file = paths.root / filename

    state_file.unlink()
    state_file.symlink_to(target)

    with pytest.raises(UnsafePathError):
        paths.init()

    assert state_file.is_symlink()
    assert not target.exists()


@pytest.mark.parametrize(
    "filename",
    ["LEARNER.md", "review-queue.json"],
)
def test_init_rejects_directory_as_state_file(
    paths: AlvarPaths,
    filename: str,
) -> None:
    state_file = paths.root / filename

    state_file.unlink()
    state_file.mkdir()

    with pytest.raises(UnsafePathError):
        paths.init()

    assert state_file.is_dir()
