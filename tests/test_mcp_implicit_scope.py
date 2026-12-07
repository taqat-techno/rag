"""MCP searches with no project use the project the session is working in (#18).

The matcher itself is pinned in ``test_scope_from_cwd.py``; this file pins the
wiring: which tools resolve, what they search, what they tell the agent, and
that a restricted client profile is untouched.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import ragtools.integration.mcp_server as m
from ragtools.config import ProjectConfig, Settings


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "alpha" / "src").mkdir(parents=True)
    (tmp_path / "beta").mkdir()
    return tmp_path


def _client(scope_body=None, scope_status=200):
    """A proxy client: /api/scope answers ``scope_body``; searches succeed."""
    client = MagicMock()

    def get(path, params=None, **kw):
        if path == "/api/scope":
            return MagicMock(status_code=scope_status, json=lambda: scope_body)
        if path == "/api/search":
            if params and params.get("structured"):
                return MagicMock(status_code=200, json=lambda: {
                    "context": "ctx", "results": [], "meta": {"count": 0}})
            return MagicMock(status_code=200, json=lambda: {"formatted": "RESULTS"})
        if path == "/api/dev-search":
            return MagicMock(status_code=200, json=lambda: {"formatted": "DEV RESULTS"})
        raise AssertionError(f"unexpected GET {path}")

    client.get.side_effect = get
    return client


def _calls(client, path):
    return [c for c in client.get.call_args_list if c.args and c.args[0] == path]


@pytest.fixture
def proxy(monkeypatch, ws):
    settings = Settings(projects=[ProjectConfig(id="alpha", path=str(ws / "alpha")),
                                  ProjectConfig(id="beta", path=str(ws / "beta"))])
    monkeypatch.setattr(m, "_mode", "proxy")
    monkeypatch.setattr(m, "_settings", settings)
    monkeypatch.delenv("RAG_CLIENT_PROFILE", raising=False)

    def install(client, project_dir):
        monkeypatch.setattr(m, "_http_client", client)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project_dir))
        return client
    return install


def test_resolved_project_is_searched_and_named(proxy, ws):
    c = proxy(_client({"project": "alpha", "reason": "inside", "candidates": []}),
              ws / "alpha" / "src")

    out = m.search_knowledge_base("how are invoices reconciled")

    assert out.startswith("[RAG scope: project=alpha")
    assert "CLAUDE_PROJECT_DIR" in out.splitlines()[0]
    assert "RESULTS" in out
    (search,) = _calls(c, "/api/search")
    assert search.kwargs["params"]["project"] == "alpha"


def test_ambiguous_folder_is_refused_with_candidates_and_searches_nothing(proxy, ws):
    c = proxy(_client({"project": None, "reason": "ambiguous", "candidates": ["alpha", "beta"]}), ws)

    out = m.search_knowledge_base("anything")

    assert "SCOPE_UNRESOLVED" in out
    assert "alpha, beta" in out and "project=" in out
    assert _calls(c, "/api/search") == []


def test_unrelated_folder_points_at_list_projects(proxy, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    c = proxy(_client({"project": None, "reason": "no_match", "candidates": []}), elsewhere)
    out = m.search_knowledge_base("anything")
    assert "list_projects()" in out
    assert _calls(c, "/api/search") == []


def test_structured_result_carries_the_chosen_scope(proxy, ws):
    proxy(_client({"project": "alpha", "reason": "inside", "candidates": []}), ws / "alpha")
    out = m.search_knowledge_base("q", structured=True)
    assert out["meta"]["scope"]["project"] == "alpha"
    assert out["context"].startswith("[RAG scope: project=alpha")


def test_structured_refusal_carries_code_and_candidates(proxy, ws):
    from ragtools.integration import mcp_errors
    proxy(_client({"project": None, "reason": "ambiguous", "candidates": ["alpha", "beta"]}), ws)
    out = m.search_knowledge_base("q", structured=True)
    assert out["meta"]["error_code"] == mcp_errors.SCOPE_UNRESOLVED
    assert out["meta"]["candidates"] == ["alpha", "beta"]
    assert out["results"] == []


def test_explicit_project_skips_resolution(proxy, ws):
    c = proxy(_client({"project": "beta", "reason": "inside", "candidates": []}), ws / "beta")
    out = m.search_knowledge_base("q", project="alpha")
    assert _calls(c, "/api/scope") == []
    assert not out.startswith("[RAG scope")
    assert _calls(c, "/api/search")[0].kwargs["params"]["project"] == "alpha"


def test_explicit_projects_list_skips_resolution(proxy, ws):
    c = proxy(_client({"project": "beta", "reason": "inside", "candidates": []}), ws / "beta")
    m.search_knowledge_base("q", projects=["alpha", "beta"])
    assert _calls(c, "/api/scope") == []


def test_project_context_search_resolves_too(proxy, ws):
    c = proxy(_client({"project": "beta", "reason": "inside", "candidates": []}), ws / "beta")
    out = m.search_project_context("add an endpoint")
    assert out.startswith("[RAG scope: project=beta")
    assert _calls(c, "/api/dev-search")[0].kwargs["params"]["project"] == "beta"


def test_older_service_without_the_route_falls_back_to_local_settings(proxy, ws):
    c = proxy(_client(None, scope_status=404), ws / "alpha" / "src")
    out = m.search_knowledge_base("q")
    assert out.startswith("[RAG scope: project=alpha")
    assert _calls(c, "/api/search")[0].kwargs["params"]["project"] == "alpha"


def test_working_directory_is_the_fallback_when_the_env_var_is_absent(proxy, ws, monkeypatch):
    c = proxy(_client(None, scope_status=404), ws / "alpha")
    monkeypatch.delenv("CLAUDE_PROJECT_DIR")
    monkeypatch.chdir(ws / "beta")
    out = m.search_knowledge_base("q")
    assert out.startswith("[RAG scope: project=beta")
    assert "the working directory" in out.splitlines()[0]
    assert _calls(c, "/api/search")[0].kwargs["params"]["project"] == "beta"


def test_restricted_profile_is_left_exactly_as_it_was(proxy, ws, monkeypatch):
    """A scoped client must not gain a project because of where it runs."""
    c = proxy(_client({"project": "beta", "reason": "inside", "candidates": []}), ws / "beta")
    monkeypatch.setattr(m, "_active_profile",
                        lambda: SimpleNamespace(allowed_projects={"alpha"}))
    m.search_knowledge_base("q")
    assert _calls(c, "/api/scope") == []
    params = _calls(c, "/api/search")[0].kwargs["params"]
    assert "project" not in params and "projects" not in params


# --- the route ---------------------------------------------------------------


def test_scope_route_answers_from_the_live_project_list(monkeypatch, ws):
    from ragtools.service import app as app_module, routes
    monkeypatch.setattr(app_module, "_settings", Settings(projects=[
        ProjectConfig(id="alpha", path=str(ws / "alpha")),
        ProjectConfig(id="beta", path=str(ws / "beta"))]))

    inside = routes.scope_for_directory(cwd=str(ws / "alpha" / "src"))
    above = routes.scope_for_directory(cwd=str(ws))

    assert inside == {"cwd": str(ws / "alpha" / "src"), "project": "alpha",
                      "reason": "inside", "candidates": []}
    assert above["project"] is None and above["reason"] == "ambiguous"
    assert above["candidates"] == ["alpha", "beta"]


def test_scope_route_never_names_a_project_a_restricted_profile_cannot_read(monkeypatch, ws):
    from ragtools.service import app as app_module, destructive, routes
    monkeypatch.setattr(app_module, "_settings", Settings(projects=[
        ProjectConfig(id="alpha", path=str(ws / "alpha")),
        ProjectConfig(id="beta", path=str(ws / "beta"))]))
    monkeypatch.setattr(destructive, "request_profile",
                        lambda request: SimpleNamespace(allowed_projects={"alpha"}))

    above = routes.scope_for_directory(cwd=str(ws), request=object())
    inside_beta = routes.scope_for_directory(cwd=str(ws / "beta"), request=object())

    assert above["candidates"] == ["alpha"]
    assert inside_beta["project"] is None and inside_beta["candidates"] == []
