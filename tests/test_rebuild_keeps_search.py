"""A rebuild must not take search away for its whole duration.

Found on the first real upgrade to 3.6.0: ``rebuild`` held the owner lock from
start to finish, every search takes that lock, and so search did not answer at
all for the 72 minutes the rebuild ran — on a machine whose consumers are bots
calling the HTTP API. The upgrade notice was telling every per-project user to
do exactly that.

The ordinary full index never had the problem: it holds the lock only while it
writes one window. These tests pin the same property for a rebuild, and they
do it without timing: the rebuild is PAUSED between two files, at a point where
it holds no lock by design, and a search is run while it is paused.
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"

#: Long enough that a search which is going to return has returned; short
#: enough that a failing run does not hang the suite.
SEARCH_DEADLINE = 20.0


def _build_owner(tmp_path, layout: str):
    from ragtools.config import ProjectConfig, Settings
    from ragtools.service.owner import QdrantOwner

    settings = Settings(
        content_root=str(FIXTURES), state_db=str(tmp_path / "state.db"),
        data_dir=str(tmp_path / "data"), collection_strategy=layout,
        retrieval_mode="hybrid",
        projects=[ProjectConfig(id="project_a", path=str(FIXTURES / "project_a")),
                  ProjectConfig(id="project_b", path=str(FIXTURES / "project_b"))])
    built = QdrantOwner(settings=settings, client=Settings.get_memory_client())
    built.run_full_index()
    return built


@pytest.fixture(params=["shared", "per_project"])
def owner(request, tmp_path):
    return _build_owner(tmp_path, request.param)


def _pause_rebuild_between_files(monkeypatch, at_call: int = 2):
    """Make the rebuild stop before hashing its SECOND file until released.

    Hashing a file is the first thing done for each file and needs no lock, so
    this is a point between two units of work, not inside one.
    """
    from ragtools.indexing.state import IndexState

    real = IndexState.hash_file
    paused, release = threading.Event(), threading.Event()
    calls = {"n": 0}
    rebuild_thread = {}

    def gated(path, *args, **kwargs):
        if threading.current_thread() is rebuild_thread.get("t"):
            calls["n"] += 1
            if calls["n"] == at_call:
                paused.set()
                assert release.wait(60), "the test never released the rebuild"
        return real(path, *args, **kwargs)

    monkeypatch.setattr(IndexState, "hash_file", staticmethod(gated))
    return paused, release, rebuild_thread


def test_search_answers_while_a_rebuild_is_in_progress(owner, monkeypatch):
    paused, release, rebuild_thread = _pause_rebuild_between_files(monkeypatch)
    outcome: dict = {}

    def _rebuild():
        try:
            outcome["stats"] = owner.rebuild()
        except BaseException as exc:  # noqa: BLE001 — reported by the assert below
            outcome["error"] = exc

    worker = threading.Thread(target=_rebuild, daemon=True)
    rebuild_thread["t"] = worker
    worker.start()
    try:
        assert paused.wait(60), f"the rebuild never reached its second file: {outcome}"

        found: dict = {}

        def _search():
            try:
                found["results"] = owner.search("backend architecture",
                                                project_id="project_a")
            except BaseException as exc:  # noqa: BLE001
                found["error"] = exc

        searcher = threading.Thread(target=_search, daemon=True)
        searcher.start()
        searcher.join(SEARCH_DEADLINE)

        # THE PROPERTY. With the lock held for the whole run this thread is
        # still blocked here, and stays blocked until the rebuild ends.
        assert not searcher.is_alive(), (
            "search did not answer while a rebuild was paused between two "
            "files — the rebuild is holding the owner lock across files")
        assert "error" not in found, found.get("error")
        assert found["results"], "search answered, but with nothing"
        # And it really was mid-rebuild, not after it.
        assert worker.is_alive(), "the rebuild had already finished"
    finally:
        release.set()
        worker.join(120)

    assert "error" not in outcome, outcome.get("error")
    assert outcome["stats"]["status"] == "completed", outcome["stats"]
    assert outcome["stats"]["failed_projects"] == []
    # The index the rebuild leaves behind still answers.
    assert owner.search("backend architecture", project_id="project_a")


def test_status_is_live_while_a_rebuild_is_in_progress(owner, monkeypatch):
    """The dashboard polls status. During a rebuild it used to get a stale
    snapshot for the whole run, for the same reason search got nothing."""
    paused, release, rebuild_thread = _pause_rebuild_between_files(monkeypatch)
    worker = threading.Thread(target=owner.rebuild, daemon=True)
    rebuild_thread["t"] = worker
    worker.start()
    try:
        assert paused.wait(60)
        status = owner.get_status()
        assert status.get("stale") is False, "status could not take the lock"
        assert status["storage_reachable"] is True
    finally:
        release.set()
        worker.join(120)


def test_a_project_removed_during_its_rebuild_is_not_brought_back(tmp_path, monkeypatch):
    """The price of giving the lock back between files: something else can
    change the project while its replacement is being filled. A rebuild that
    held the lock throughout could not see that happen; this one can, so it
    has to refuse the swap rather than resurrect a project the user deleted.
    """
    owner = _build_owner(tmp_path, "per_project")
    before = {c.name for c in owner._client.get_collections().collections}
    first = owner._settings.enabled_projects[0].id
    survivor = [p for p in owner._settings.projects if p.id != first]

    # Paused before the FIRST file: the first project's staging collection
    # exists and nothing has been swapped.
    paused, release, rebuild_thread = _pause_rebuild_between_files(
        monkeypatch, at_call=1)
    outcome: dict = {}
    worker = threading.Thread(
        target=lambda: outcome.update(stats=owner.rebuild()), daemon=True)
    rebuild_thread["t"] = worker
    worker.start()
    try:
        assert paused.wait(60)
        # A project list reloaded without this project. NOT the admin panel's
        # Remove button: that route is an exclusive destructive operation and
        # is refused while an index run is active. `update_projects` takes only
        # the owner lock, which is exactly what it could not get before, so
        # this is the path that became reachable — defence, not a common case.
        owner.update_projects(survivor)
    finally:
        release.set()
        worker.join(120)

    stats = outcome["stats"]
    assert stats["failed_projects"] == [first], stats
    assert stats["status"] == "completed_with_failures"
    assert first not in stats["projects"]
    # Its replacement was discarded, not adopted and not left behind.
    after = {c.name for c in owner._client.get_collections().collections}
    leftovers = {n for n in after - before if not any(
        owner._registry.get(p.id) is not None
        and owner._registry.get(p.id).collection_name == n for p in survivor)}
    assert not leftovers, f"staging collection(s) left behind: {leftovers}"
    # The project that was NOT removed was rebuilt normally.
    assert [p.id for p in survivor] == stats["projects"]
