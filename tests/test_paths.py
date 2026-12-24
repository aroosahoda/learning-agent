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
