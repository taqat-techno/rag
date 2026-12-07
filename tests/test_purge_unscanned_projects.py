"""An index run deletes only what it could see was deleted (#54).

Through 3.5.3 the scanner skipped a project that was disabled or whose path was
missing, and the all-projects run then treated every file of that project as
deleted: its vectors and state rows were purged. The service runs an
all-projects incremental at every start, so disabling a project (which reads
as "pause") or starting with its drive unplugged erased its index.
"""

from __future__ import annotations

import shutil

import pytest

from ragtools.config import ProjectConfig, Settings
from ragtools.indexing.state import IndexState


def _project(root, name, text):
    p = root / name
    p.mkdir()
    (p / "notes.md").write_text(f"# {name}\n\n{text}\n", encoding="utf-8")
    return p


def _owner(tmp_path, projects):
    from ragtools.service.owner import QdrantOwner

    settings = Settings(content_root=str(tmp_path), state_db=str(tmp_path / "state.db"),
                        data_dir=str(tmp_path / "data"), projects=projects)
    return QdrantOwner(settings=settings, client=Settings.get_memory_client()), settings


def _rows(settings, pid):
    state = IndexState(settings.state_db)
    try:
        return state.get_all_for_project(pid)
    finally:
        state.close()


def _reload(owner, settings, projects):
    object.__setattr__(settings, "projects", projects)


@pytest.fixture
def two(tmp_path):
    a = _project(tmp_path, "alpha", "Alpha keeps the quokka notes.")
    b = _project(tmp_path, "beta", "Beta keeps the wombat notes.")
    projects = [ProjectConfig(id="alpha", path=str(a)), ProjectConfig(id="beta", path=str(b))]
    owner, settings = _owner(tmp_path, projects)
    owner.run_full_index()
    assert _rows(settings, "beta"), "fixture: beta was not indexed"
    return owner, settings, a, b


def test_disabling_a_project_keeps_its_index(two):
    owner, settings, a, b = two
    _reload(owner, settings, [ProjectConfig(id="alpha", path=str(a)),
                              ProjectConfig(id="beta", path=str(b), enabled=False)])

    stats = owner.run_incremental_index()

    assert stats["deleted"] == 0
    assert _rows(settings, "beta"), "disabling beta deleted its state rows"


def test_an_unreachable_project_keeps_its_index(two):
    owner, settings, a, b = two
    shutil.rmtree(b)  # the drive is unplugged

    stats = owner.run_incremental_index()

    assert stats["deleted"] == 0
    assert _rows(settings, "beta"), "an unreachable path deleted beta's state rows"


def test_the_full_index_keeps_an_unreachable_project_too(two):
    owner, settings, a, b = two
    shutil.rmtree(b)

    stats = owner.run_full_index()

    assert stats["deleted"] == 0
    assert _rows(settings, "beta")


def test_a_file_deleted_from_a_reachable_project_is_still_purged(two):
    owner, settings, a, b = two
    (a / "notes.md").unlink()

    stats = owner.run_incremental_index()

    assert stats["deleted"] == 1
    assert not _rows(settings, "alpha")
    assert _rows(settings, "beta")


def test_a_project_removed_from_the_config_is_still_cleaned_up(two):
    """Not paused, not unplugged: gone. Its rows have no owner left to keep them."""
    owner, settings, a, b = two
    _reload(owner, settings, [ProjectConfig(id="alpha", path=str(a))])

    stats = owner.run_incremental_index()

    assert stats["deleted"] == 1
    assert not _rows(settings, "beta")
