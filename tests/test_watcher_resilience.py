"""The watcher survives its own failures, and a vanished file is not one (#25).

Through 3.5.2:

* an exception inside the watch loop was caught in ``_run_multi_root`` and the
  function returned normally. ``run()`` reads a normal return as a clean exit,
  so the retry/backoff and the give-up marker were unreachable for exactly the
  failures they exist for — the watcher stopped for good behind one log line;
* a file that disappeared between the scan and the read aborted the whole
  incremental run with ``Indexing error ... No such file or directory``.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from ragtools.config import ProjectConfig, Settings
from ragtools.service import watcher_thread as wt
from ragtools.service.watcher_thread import WatcherThread


def _watcher(tmp_path, monkeypatch) -> WatcherThread:
    project = tmp_path / "proj"
    project.mkdir()
    (project / "a.md").write_text("# A\n\ntext\n", encoding="utf-8")
    settings = Settings(qdrant_path=str(tmp_path / "qdrant"),
                        state_db=str(tmp_path / "state.db"),
                        data_dir=str(tmp_path / "data"),
                        projects=[ProjectConfig(id="proj", path=str(project))])
    w = WatcherThread(owner=MagicMock(), settings=settings)
    monkeypatch.setattr(WatcherThread, "_BASE_BACKOFF", 0)
    monkeypatch.setattr(WatcherThread, "_MAX_RETRIES", 2)
    monkeypatch.setattr("ragtools.service.notify.notify_watcher_gave_up",
                        lambda *a, **k: None)
    return w


def test_a_failure_inside_the_watch_loop_is_retried(tmp_path, monkeypatch):
    w = _watcher(tmp_path, monkeypatch)
    calls = []

    def flaky_watch(*paths, **kw):
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("the OS watch handle went away")
        return iter(())  # third start: runs, sees nothing, ends cleanly

    monkeypatch.setattr(wt, "watch", flaky_watch)
    w.run()

    assert len(calls) == 3, "the watcher did not restart after an in-loop failure"
    assert w.get_state_snapshot()["consecutive_failures"] == 0  # cleared by the restart


def test_repeated_failures_reach_the_give_up_marker(tmp_path, monkeypatch):
    w = _watcher(tmp_path, monkeypatch)
    calls = []

    def dead_watch(*paths, **kw):
        calls.append(1)
        raise RuntimeError("still broken")

    monkeypatch.setattr(wt, "watch", dead_watch)
    w.run()

    assert len(calls) == 3  # first try + _MAX_RETRIES
    marker = Path(tmp_path / "data" / "logs" / "watcher_gave_up.json")
    assert marker.exists(), "giving up left no marker for the crash banner"
    assert "still broken" in marker.read_text(encoding="utf-8")


def test_a_stop_request_is_still_a_clean_exit(tmp_path, monkeypatch):
    w = _watcher(tmp_path, monkeypatch)
    calls = []

    def watch_then_stop(*paths, **kw):
        calls.append(1)
        w._stop_event.set()
        raise RuntimeError("raised while shutting down")

    monkeypatch.setattr(wt, "watch", watch_then_stop)
    w.run()

    assert len(calls) == 1
    assert not (tmp_path / "data" / "logs" / "watcher_gave_up.json").exists()


# --- a file that vanished between the scan and the read -------------------------


@pytest.fixture
def owner(tmp_path):
    from ragtools.service.owner import QdrantOwner

    project = tmp_path / "proj"
    project.mkdir()
    for name in ("keep.md", "gone.md", "also.md"):
        (project / name).write_text(f"# {name}\n\nSome text about {name}.\n", encoding="utf-8")
    settings = Settings(content_root=str(tmp_path), state_db=str(tmp_path / "state.db"),
                        data_dir=str(tmp_path / "data"),
                        projects=[ProjectConfig(id="proj", path=str(project))])
    o = QdrantOwner(settings=settings, client=Settings.get_memory_client())
    o._test_project_dir = project
    return o


def _vanish_after_scan(owner, monkeypatch, name):
    """Delete ``name`` after the scan listed it and before anything reads it."""
    real_scan = owner._scan_files

    def scan_then_delete(project_id=None):
        files = real_scan(project_id)
        (owner._test_project_dir / name).unlink()
        return files

    monkeypatch.setattr(owner, "_scan_files", scan_then_delete)


def test_incremental_index_skips_a_file_that_vanished(owner, monkeypatch):
    _vanish_after_scan(owner, monkeypatch, "gone.md")

    stats = owner.run_incremental_index(project_id="proj")

    assert stats["indexed"] == 2, "the surviving files were not indexed"
    assert stats.get("vanished") == 1


def test_full_index_skips_a_file_that_vanished(owner, monkeypatch):
    _vanish_after_scan(owner, monkeypatch, "gone.md")

    stats = owner.run_full_index()

    assert stats["files_indexed"] == 2
    assert stats.get("vanished") == 1


def test_a_file_that_vanishes_after_hashing_is_skipped_too(owner, monkeypatch):
    """Gone between the hash and the chunk read, one window later."""
    import ragtools.service.owner as owner_module

    real_chunk = owner_module.chunk_file

    def chunk_or_missing(file_path, **kw):
        if Path(file_path).name == "gone.md":
            raise FileNotFoundError(2, "No such file or directory", str(file_path))
        return real_chunk(file_path=file_path, **kw)

    monkeypatch.setattr(owner_module, "chunk_file", chunk_or_missing)

    stats = owner.run_incremental_index(project_id="proj")

    assert stats["indexed"] == 2
    assert stats.get("vanished") == 1
    assert stats["deleted"] == 0, "a vanished file must not be handled as an emptied one"


def test_an_ordinary_run_reports_no_vanished_key(owner):
    stats = owner.run_incremental_index(project_id="proj")
    assert stats["indexed"] == 3
    assert "vanished" not in stats


# --- the engine timeouts: an explicit client timeout, and deletes that retry ----


@pytest.mark.parametrize("backend_cls", ["ManagedBackend", "ExternalBackend"])
def test_server_backends_set_an_explicit_request_timeout(monkeypatch, backend_cls):
    """The inherited default is httpx's 5 s; a delete by path on a large
    collection was measured at 8.6 s and 11.4 s in the engine log."""
    import ragtools.storage as storage

    seen = {}

    def fake_client(**kw):
        seen.update(kw)
        return MagicMock()

    monkeypatch.setattr(storage, "QdrantClient", fake_client)
    getattr(storage, backend_cls)("http://127.0.0.1:1").client()

    assert seen.get("timeout") == storage.ENGINE_TIMEOUT_S
    assert storage.ENGINE_TIMEOUT_S >= 30


def _no_sleep_retry(monkeypatch):
    import ragtools.indexing.indexer as indexer
    from ragtools.transport import retry_call

    monkeypatch.setattr(indexer, "retry_call",
                        lambda fn, **kw: retry_call(fn, sleep=lambda _s: None, **kw))
    return indexer


def test_a_batched_delete_survives_one_transient_timeout(monkeypatch):
    from qdrant_client.http.exceptions import ResponseHandlingException

    indexer = _no_sleep_retry(monkeypatch)
    client = MagicMock()
    client.delete.side_effect = [ResponseHandlingException("timed out"), None]

    assert indexer.delete_files_points(client, "c", ["a.md", "b.md"]) == 2
    assert client.delete.call_count == 2


def test_a_single_file_delete_survives_one_transient_timeout(monkeypatch):
    from qdrant_client.http.exceptions import ResponseHandlingException

    indexer = _no_sleep_retry(monkeypatch)
    client = MagicMock()
    client.delete.side_effect = [ResponseHandlingException("timed out"), None]

    indexer.delete_file_points(client, "c", "a.md")
    assert client.delete.call_count == 2
