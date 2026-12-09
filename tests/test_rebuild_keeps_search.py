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


# --------------------------------------------------------------------------
# One very large file
#
# Found on the second real rebuild (rc.3): the lock was given back between
# FILES, and one file produced 37,209 chunks. Search stopped for the ten
# minutes that file took to encode. A file is not a small enough unit; the
# model slice is. These tests pause indexing BETWEEN TWO SLICES OF ONE FILE.
# --------------------------------------------------------------------------

def _owner_with_a_large_file(tmp_path, layout: str):
    from ragtools.config import ProjectConfig, Settings
    from ragtools.service.owner import QdrantOwner

    root = tmp_path / "big"
    root.mkdir()
    (root / "small.md").write_text(
        "# Notes\n\n## Backend architecture\n\nThe backend architecture is a "
        "service with a queue and a store.\n", encoding="utf-8")
    sections = "\n\n".join(
        f"## Story {n}\n\nAs a user of module {n} I want report number {n} "
        f"exported so that review {n} can be completed on time."
        for n in range(300))
    (root / "stories.md").write_text("# User stories\n\n" + sections + "\n",
                                     encoding="utf-8")
    settings = Settings(
        content_root=str(tmp_path), state_db=str(tmp_path / "state.db"),
        data_dir=str(tmp_path / "data"), collection_strategy=layout,
        retrieval_mode="hybrid",
        projects=[ProjectConfig(id="big", path=str(root))])
    return QdrantOwner(settings=settings, client=Settings.get_memory_client())


def _pause_between_model_slices(owner, monkeypatch, worker_ref, at_call: int = 2):
    """Stop the indexing thread before it takes the model for its Nth slice."""
    lock = owner._encoder._model_lock
    real = lock.indexing
    paused, release = threading.Event(), threading.Event()
    calls = {"n": 0}

    def gated():
        if threading.current_thread() is worker_ref.get("t"):
            calls["n"] += 1
            if calls["n"] == at_call:
                paused.set()
                assert release.wait(60), "the test never released indexing"
        return real()

    monkeypatch.setattr(lock, "indexing", gated)
    return paused, release


def _search_must_answer(owner, why: str):
    found: dict = {}

    def _search():
        try:
            found["results"] = owner.search("backend architecture", project_id="big")
        except BaseException as exc:  # noqa: BLE001
            found["error"] = exc

    searcher = threading.Thread(target=_search, daemon=True)
    searcher.start()
    searcher.join(SEARCH_DEADLINE)
    assert not searcher.is_alive(), why
    assert "error" not in found, found.get("error")
    return found["results"]


@pytest.mark.parametrize("layout", ["shared", "per_project"])
def test_search_answers_while_one_large_file_is_being_encoded_in_a_rebuild(
        tmp_path, monkeypatch, layout):
    owner = _owner_with_a_large_file(tmp_path, layout)
    owner.run_full_index()
    worker_ref: dict = {}
    paused, release = _pause_between_model_slices(owner, monkeypatch, worker_ref)
    outcome: dict = {}

    def _rebuild():
        try:
            outcome["stats"] = owner.rebuild()
        except BaseException as exc:  # noqa: BLE001
            outcome["error"] = exc

    worker = threading.Thread(target=_rebuild, daemon=True)
    worker_ref["t"] = worker
    worker.start()
    try:
        assert paused.wait(60), f"indexing never reached a second slice: {outcome}"
        results = _search_must_answer(
            owner, "search did not answer while ONE file was part-way through "
                   "encoding — the owner lock is held across the encode")
        assert results, "search answered, but with nothing"
        assert worker.is_alive(), "the rebuild had already finished"
    finally:
        release.set()
        worker.join(120)
    assert "error" not in outcome, outcome.get("error")
    assert outcome["stats"]["status"] == "completed", outcome["stats"]
    assert outcome["stats"]["failed_projects"] == []
    assert owner.search("report exported review", project_id="big")


@pytest.mark.parametrize("layout", ["shared", "per_project"])
def test_search_answers_while_one_large_file_is_being_encoded_in_an_ordinary_index(
        tmp_path, monkeypatch, layout):
    """The same file, edited on an ordinary day: the incremental run encodes it
    in one window, and that window used to hold the lock for the whole encode."""
    owner = _owner_with_a_large_file(tmp_path, layout)
    owner.run_full_index()
    big = tmp_path / "big" / "stories.md"
    big.write_text(big.read_text(encoding="utf-8").replace("exported", "printed"),
                   encoding="utf-8")
    worker_ref: dict = {}
    paused, release = _pause_between_model_slices(owner, monkeypatch, worker_ref)
    outcome: dict = {}

    def _index():
        try:
            outcome["stats"] = owner.run_incremental_index()
        except BaseException as exc:  # noqa: BLE001
            outcome["error"] = exc

    worker = threading.Thread(target=_index, daemon=True)
    worker_ref["t"] = worker
    worker.start()
    try:
        assert paused.wait(60), f"indexing never reached a second slice: {outcome}"
        _search_must_answer(
            owner, "search did not answer while a changed large file was "
                   "part-way through encoding in an incremental run")
        assert worker.is_alive(), "the index run had already finished"
    finally:
        release.set()
        worker.join(120)
    assert "error" not in outcome, outcome.get("error")
    assert not outcome["stats"].get("busy"), outcome["stats"]
    assert owner.search("report printed review", project_id="big")


def test_slicing_does_not_change_what_is_encoded(tmp_path):
    """Slices are encoded longest-first and put back in the caller's order."""
    import numpy as np

    from ragtools.embedding.encoder import Encoder

    encoder = Encoder()
    texts = [("word " * (1 + (n * 7) % 40)).strip() + f" item {n}" for n in range(150)]
    sliced = encoder.encode_batch(texts, batch_size=16)
    whole = encoder.encode_batch(texts, batch_size=len(texts))
    assert sliced.shape == whole.shape == (150, encoder.dimension)
    assert np.allclose(sliced, whole, atol=1e-4)


def test_indexing_does_not_take_the_model_while_a_query_is_waiting():
    """A plain lock is not enough: the indexing thread gives it back between
    slices and takes it straight back, and the waiting query can lose that race
    every time. So indexing must stand aside while a query is registered — even
    when the lock itself is free, which is the state this test sets up."""
    from ragtools.embedding.encoder import _ModelLock

    lock = _ModelLock()
    with lock._gate:
        lock._queries += 1             # a query has announced itself
    entered = threading.Event()

    def indexing():
        with lock.indexing():
            entered.set()

    indexer = threading.Thread(target=indexing, daemon=True)
    indexer.start()
    assert not entered.wait(0.5), "indexing took the model ahead of a waiting query"
    with lock._gate:                   # the query finishes
        lock._queries -= 1
        lock._gate.notify_all()
    assert entered.wait(10), "indexing never resumed after the query finished"
    indexer.join(10)


def test_indexing_is_not_stopped_forever_by_a_stream_of_queries(monkeypatch):
    from ragtools.embedding.encoder import _ModelLock

    monkeypatch.setattr(_ModelLock, "_DEFER_SECONDS", 0.2)
    lock = _ModelLock()
    with lock._gate:
        lock._queries += 1             # never goes away
    entered = threading.Event()
    indexer = threading.Thread(
        target=lambda: (lock.indexing().__enter__(), entered.set()), daemon=True)
    indexer.start()
    assert entered.wait(10), "indexing deferred to queries without limit"
