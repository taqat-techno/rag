"""Every search the service answers is recorded; usage is reportable (#21).

Through 3.5.2 the service kept 13,841 events and not one of them was a search,
so nothing could say who used the knowledge base, how often, or with what
result. Real usage had to be reconstructed from the engine's access log and a
bot's private query log.

Pinned here:

* one row per /api/search, /api/dev-search and /api/definitions call —
  refusals and errors included — with client, projects, result count, top
  score, latency and outcome;
* the query text only when ``usage_record_query_text`` is on (default off);
* recording never breaks a search;
* ``/api/usage`` and ``rag usage`` summarise it;
* a daily retention task prunes old searches and events and checkpoints the WAL;
* ``runtime.db`` keeps ``user_version`` 1, so a 3.5.2 build can still open it.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ragtools.config import ProjectConfig, Settings
from ragtools.runtime_store import RuntimeStore

FIXTURES = Path(__file__).parent / "fixtures"


# --- the store -------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    s = RuntimeStore(str(tmp_path / "runtime.db"))
    yield s
    s.close()


def test_record_and_summarise(store):
    store.record_search(tool="search", client="mcp:abc", user_agent="python-httpx",
                        projects=["alpha"], result_count=3, top_score=0.71,
                        latency_ms=40, outcome="ok")
    store.record_search(tool="search", client="mcp:abc", user_agent="python-httpx",
                        projects=["alpha"], result_count=0, top_score=None,
                        latency_ms=20, outcome="empty")
    store.record_search(tool="definitions", client="node", user_agent="node",
                        projects=["beta"], result_count=1, top_score=None,
                        latency_ms=10, outcome="ok")

    s = store.usage_summary(days=7)

    assert s["total"] == 3
    by_client = {c["client"]: c for c in s["by_client"]}
    assert by_client["mcp:abc"]["count"] == 2 and by_client["mcp:abc"]["empty"] == 1
    assert {t["tool"]: t["count"] for t in s["by_tool"]} == {"search": 2, "definitions": 1}
    assert {p["project"]: p["count"] for p in s["by_project"]} == {"alpha": 2, "beta": 1}
    assert s["latency_ms"]["p50"] is not None


def test_query_text_is_absent_unless_given(store):
    store.record_search(tool="search", client="c", user_agent="", projects=["a"],
                        result_count=1, top_score=0.5, latency_ms=1, outcome="ok")
    store.record_search(tool="search", client="c", user_agent="", projects=["a"],
                        result_count=1, top_score=0.5, latency_ms=1, outcome="ok",
                        query="how are invoices reconciled")
    rows = store.conn.execute("SELECT query FROM searches ORDER BY id").fetchall()
    assert [r[0] for r in rows] == [None, "how are invoices reconciled"]


def test_prune_keeps_recent_and_drops_old(store):
    store.record_search(tool="search", client="c", user_agent="", projects=["a"],
                        result_count=1, top_score=0.5, latency_ms=1, outcome="ok")
    old = (datetime.now(timezone.utc) - timedelta(days=200)).isoformat()
    store.conn.execute(
        "INSERT INTO searches (ts, tool, client, user_agent, projects_json, result_count, "
        "top_score, latency_ms, outcome) VALUES (?,?,?,?,?,?,?,?,?)",
        (old, "search", "c", "", '["a"]', 1, 0.5, 1, "ok"))
    store.conn.commit()

    removed = store.prune_searches(older_than_days=90)

    assert removed == 1
    assert store.conn.execute("SELECT COUNT(*) FROM searches").fetchone()[0] == 1


def test_checkpoint_truncates_the_wal(store, tmp_path):
    for _ in range(50):
        store.append_event("activity.info", "test", {"message": "x" * 200})
    wal = tmp_path / "runtime.db-wal"
    assert wal.exists() and wal.stat().st_size > 0
    store.checkpoint()
    assert wal.stat().st_size == 0


def test_a_closed_store_records_nothing_and_does_not_raise(store):
    store.close()
    store.record_search(tool="search", client="c", user_agent="", projects=["a"],
                        result_count=1, top_score=0.5, latency_ms=1, outcome="ok")
    assert store.usage_summary(days=7)["total"] == 0


def test_schema_version_stays_1_so_a_downgrade_can_open_it(store):
    """3.5.2 refuses a runtime.db newer than v1; the table is additive."""
    assert store.conn.execute("PRAGMA user_version").fetchone()[0] == 1


def test_an_existing_v1_database_gains_the_table(tmp_path):
    db = tmp_path / "runtime.db"
    con = sqlite3.connect(db)
    con.executescript("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, "
                      "type TEXT, source TEXT, payload_json TEXT); PRAGMA user_version = 1;")
    con.close()
    s = RuntimeStore(str(db))
    try:
        s.record_search(tool="search", client="c", user_agent="", projects=["a"],
                        result_count=0, top_score=None, latency_ms=1, outcome="empty")
        assert s.usage_summary(days=1)["total"] == 1
    finally:
        s.close()


# --- recording at the routes ---------------------------------------------------


@pytest.fixture
def svc(tmp_path, monkeypatch):
    from ragtools.service import app as app_module
    from ragtools.service.app import create_app
    from ragtools.service.owner import QdrantOwner

    settings = Settings(
        content_root=str(FIXTURES), state_db=str(tmp_path / "state.db"),
        data_dir=str(tmp_path / "data"),
        projects=[ProjectConfig(id="project_a", path=str(FIXTURES / "project_a")),
                  ProjectConfig(id="project_b", path=str(FIXTURES / "project_b"))])
    owner = QdrantOwner(settings=settings, client=Settings.get_memory_client())
    owner.run_full_index()
    runtime = RuntimeStore(str(tmp_path / "runtime.db"))
    monkeypatch.setattr(app_module, "_owner", owner)
    monkeypatch.setattr(app_module, "_settings", settings)
    monkeypatch.setattr(app_module, "_runtime", runtime)
    tc = TestClient(create_app(), raise_server_exceptions=True)
    yield tc, runtime, settings
    runtime.close()


def _rows(runtime):
    runtime.conn.row_factory = sqlite3.Row
    return [dict(r) for r in runtime.conn.execute("SELECT * FROM searches ORDER BY id")]


def test_a_search_writes_exactly_one_row(svc):
    tc, runtime, _ = svc
    r = tc.get("/api/search", params={"query": "backend architecture", "project": "project_a"},
               headers={"X-MCP-Session": "s1"})
    assert r.status_code == 200
    (row,) = _rows(runtime)
    assert row["tool"] == "search" and row["client"] == "mcp:s1"
    assert row["projects_json"] == '["project_a"]'
    assert row["result_count"] == r.json()["count"]
    assert row["outcome"] == ("ok" if r.json()["count"] else "empty")
    assert row["latency_ms"] >= 0
    assert row["query"] is None, "query text is off by default"


def test_an_empty_search_is_recorded_as_empty(svc):
    tc, runtime, _ = svc
    tc.get("/api/search", params={"query": "xyznonexistent12345", "project": "project_a"})
    (row,) = _rows(runtime)
    assert row["outcome"] == "empty" and row["result_count"] == 0


def test_a_refused_search_is_recorded_and_still_refused(svc):
    tc, runtime, _ = svc
    r = tc.get("/api/search", params={"query": "anything"})
    assert r.status_code == 422
    (row,) = _rows(runtime)
    assert row["outcome"] == "refused"


def test_dev_search_and_definitions_are_recorded(svc):
    tc, runtime, _ = svc
    tc.get("/api/dev-search", params={"query": "add an endpoint", "project": "project_a"})
    tc.get("/api/definitions", params={"symbol": "Settings", "project": "project_a"})
    assert [r["tool"] for r in _rows(runtime)] == ["dev_search", "definitions"]


def test_query_text_is_recorded_only_when_enabled(svc):
    tc, runtime, settings = svc
    object.__setattr__(settings, "usage_record_query_text", True)
    tc.get("/api/search", params={"query": "backend architecture", "project": "project_a"})
    (row,) = _rows(runtime)
    assert row["query"] == "backend architecture"


def test_client_falls_back_to_the_user_agent_family(svc):
    tc, runtime, _ = svc
    tc.get("/api/search", params={"query": "x", "project": "project_a"},
           headers={"User-Agent": "node"})
    assert _rows(runtime)[0]["client"] == "node"


def test_recording_failure_never_breaks_a_search(svc, monkeypatch):
    tc, runtime, _ = svc

    def boom(**kw):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(runtime, "record_search", boom)
    r = tc.get("/api/search", params={"query": "backend architecture", "project": "project_a"})
    assert r.status_code == 200


def test_usage_route_summarises(svc):
    tc, _, _ = svc
    tc.get("/api/search", params={"query": "backend architecture", "project": "project_a"},
           headers={"X-MCP-Session": "s1"})
    tc.get("/api/search", params={"query": "anything"})
    u = tc.get("/api/usage", params={"days": 7}).json()
    assert u["total"] == 2
    assert {o["outcome"] for o in u["by_outcome"]} >= {"refused"}
    assert u["recording_query_text"] is False


# --- retention -------------------------------------------------------------------


def test_the_maintenance_table_has_a_retention_task(tmp_path):
    from types import SimpleNamespace
    from ragtools.service.maintenance import build_default_tasks

    runtime = RuntimeStore(str(tmp_path / "runtime.db"))
    try:
        owner = SimpleNamespace(settings=SimpleNamespace(usage_retention_days=90,
                                                         events_keep=10))
        tasks = {t.name: t for t in build_default_tasks(owner, runtime=runtime)}
        assert "runtime-retention" in tasks
        for i in range(30):
            runtime.append_event("activity.info", "t", {"i": i})
        tasks["runtime-retention"].action()
        assert runtime.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] <= 10
    finally:
        runtime.close()


# --- the CLI ---------------------------------------------------------------------


def test_cli_usage_reads_the_store_when_the_service_is_down(tmp_path, monkeypatch):
    from typer.testing import CliRunner
    from ragtools import cli

    data = tmp_path / "data"
    s = RuntimeStore(str(data / "runtime.db"))
    s.record_search(tool="search", client="mcp:z", user_agent="", projects=["alpha"],
                    result_count=2, top_score=0.6, latency_ms=12, outcome="ok")
    s.close()
    monkeypatch.setattr(cli, "_service_usage", lambda days: None)  # service down
    monkeypatch.setenv("RAG_DATA_DIR", str(data))

    result = CliRunner().invoke(cli.app, ["usage", "--days", "7"])

    assert result.exit_code == 0, result.output
    assert "mcp:z" in result.output and "1" in result.output


# --- security-review follow-ups ---------------------------------------------------


def test_caller_supplied_strings_are_capped(store):
    from ragtools.runtime_store import MAX_FIELD, MAX_PROJECTS, MAX_QUERY

    store.record_search(tool="search", client="x" * 10_000, user_agent="u" * 10_000,
                        projects=["p" * 500] * 100, result_count=1, top_score=0.5,
                        latency_ms=1, outcome="ok", query="q" * 50_000)
    row = store.conn.execute(
        "SELECT client, user_agent, projects_json, query FROM searches").fetchone()
    import json as _json
    assert len(row[0]) == MAX_FIELD and len(row[1]) == 200
    projects = _json.loads(row[2])
    assert len(projects) == MAX_PROJECTS and all(len(p) == MAX_FIELD for p in projects)
    assert len(row[3]) == MAX_QUERY


def test_prune_bounds_the_row_count_inside_the_window(store):
    for _ in range(30):
        store.record_search(tool="search", client="c", user_agent="", projects=["a"],
                            result_count=1, top_score=0.5, latency_ms=1, outcome="ok")
    removed = store.prune_searches(older_than_days=90, keep=10)
    assert removed == 20
    assert store.conn.execute("SELECT COUNT(*) FROM searches").fetchone()[0] == 10


def test_cli_prints_hostile_client_names_as_text_not_markup(tmp_path, monkeypatch):
    from typer.testing import CliRunner
    from ragtools import cli

    data = tmp_path / "data"
    s = RuntimeStore(str(data / "runtime.db"))
    s.record_search(tool="search", client="[bold red]pwned[/bold red]", user_agent="",
                    projects=["[link=http://x]p[/link]"], result_count=1, top_score=0.5,
                    latency_ms=1, outcome="ok")
    s.close()
    monkeypatch.setattr(cli, "_service_usage", lambda days: None)
    monkeypatch.setenv("RAG_DATA_DIR", str(data))

    result = CliRunner().invoke(cli.app, ["usage"])

    assert result.exit_code == 0, result.output
    assert "[bold red]pwned[/bold red]" in result.output
    assert "[link=http://x]p[/link]" in result.output


ESC, BEL, NUL, CSI = chr(27), chr(7), chr(0), chr(0x9B)


def _has_control(text: str) -> bool:
    return any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in text)


def test_control_characters_never_reach_storage(store):
    import json as _json

    store.record_search(tool="search", client=f"evil{ESC}[2Jclient", user_agent=f"ua{BEL}",
                        projects=[f"p{ESC}]8;;http://x{BEL}"], result_count=1, top_score=0.5,
                        latency_ms=1, outcome="ok", query=f"q{NUL}{CSI}")
    row = store.conn.execute(
        "SELECT client, user_agent, projects_json, query FROM searches").fetchone()
    values = [row[0], row[1], row[3], *_json.loads(row[2])]
    assert not any(_has_control(str(v)) for v in values), values


def test_control_characters_in_old_rows_never_reach_the_terminal(tmp_path, monkeypatch):
    """A row written unsanitised (an older build, or by hand) is printed safely."""
    from typer.testing import CliRunner
    from ragtools import cli

    data = tmp_path / "data"
    s = RuntimeStore(str(data / "runtime.db"))
    s.conn.execute(
        "INSERT INTO searches (ts, tool, client, user_agent, projects_json, result_count, "
        "top_score, latency_ms, outcome) VALUES (?,?,?,?,?,?,?,?,?)",
        (datetime.now(timezone.utc).isoformat(timespec="seconds"), "search",
         f"raw{ESC}[31mclient", "", f'["raw{ESC}[31mproj"]'.replace(ESC, "\\u001b"),
         1, 0.5, 1, "ok"))
    s.conn.commit()
    s.close()
    monkeypatch.setattr(cli, "_service_usage", lambda days: None)
    monkeypatch.setenv("RAG_DATA_DIR", str(data))

    result = CliRunner().invoke(cli.app, ["usage"])

    assert result.exit_code == 0, result.output
    assert ESC not in result.output
    assert "raw?[31mclient" in result.output

