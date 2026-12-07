"""The v1 HTTP contract: routes and fields external clients read (#23).

The HTTP API is consumed directly by clients other than the bundled MCP server.
They address ``http://127.0.0.1:21420``, send no credentials, and read the
fields named below. Until this file existed nothing would have failed if one of
them was renamed.

The contract is documented in ``docs/wiki-src/Reference/HTTP-API.md`` under
"v1 contract". The rule is ADDITIVE ONLY: a field may be added; a field listed
here may not be renamed, removed, or change type within major version 3.

If a test here fails, the change is a breaking one. Do not edit the expectation
to match: restore the field, or ship the change in a major version.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

#: route -> fields a client reads, with the type each must have.
#: ``(str, type(None))`` means the field must be PRESENT and may be null.
HEALTH = {"status": str, "version": str, "storage_reachable": bool,
          "storage_error": (str, type(None))}
PROJECT_LIST_ITEM = {"project_id": str}
PROJECT_STATUS = {"path": str, "name": str, "mode": str,
                  "last_indexed": (str, type(None)), "stale": bool}
SEARCH_RESULT = {"file_path": str, "project_id": str, "line_start": int, "line_end": int,
                 "score": float, "text": str, "chunk_type": str}
DEFINITION = {"file_path": str, "project_id": str, "line_start": int, "line_end": int}


def _assert_fields(obj: dict, contract: dict, where: str) -> None:
    for field, kind in contract.items():
        assert field in obj, f"{where}: contract field {field!r} is missing"
        assert isinstance(obj[field], kind), (
            f"{where}: contract field {field!r} is {type(obj[field]).__name__}, "
            f"expected {kind}")


@pytest.fixture(scope="module")
def api(tmp_path_factory):
    """The real app over a docs project and a code project, addressed as the
    external clients address it."""
    from ragtools.config import ProjectConfig, Settings
    from ragtools.service import app as app_module
    from ragtools.service.app import create_app
    from ragtools.service.owner import QdrantOwner

    tmp = tmp_path_factory.mktemp("contract")
    fixtures = Path(__file__).parent / "fixtures"
    code = tmp / "codeproj"
    code.mkdir()
    (code / "billing.py").write_text(
        'class InvoiceBuilder:\n    """Builds invoices."""\n\n'
        '    def total(self, lines):\n        return sum(lines)\n', encoding="utf-8")
    settings = Settings(
        content_root=str(fixtures), state_db=str(tmp / "state.db"), data_dir=str(tmp / "data"),
        projects=[ProjectConfig(id="project_a", path=str(fixtures / "project_a")),
                  ProjectConfig(id="codeproj", path=str(code), mode="code")])
    owner = QdrantOwner(settings=settings, client=Settings.get_memory_client())
    owner.run_full_index()

    saved = (app_module._owner, app_module._settings)
    app_module._owner, app_module._settings = owner, settings
    try:
        yield TestClient(create_app(), base_url="http://127.0.0.1:21420")
    finally:
        app_module._owner, app_module._settings = saved


def test_health(api):
    r = api.get("/health")
    assert r.status_code == 200
    _assert_fields(r.json(), HEALTH, "GET /health")
    # Clients test for exactly this value.
    assert r.json()["status"] in ("ready", "migrating")


def test_project_list(api):
    r = api.get("/api/projects")
    assert r.status_code == 200
    projects = r.json()["projects"]
    assert isinstance(projects, list) and projects
    for item in projects:
        _assert_fields(item, PROJECT_LIST_ITEM, "GET /api/projects projects[]")
    assert {p["project_id"] for p in projects} == {"project_a", "codeproj"}


def test_project_status(api):
    r = api.get("/api/projects/project_a/status")
    assert r.status_code == 200
    _assert_fields(r.json(), PROJECT_STATUS, "GET /api/projects/{id}/status")
    assert r.json()["mode"] in ("docs", "code", "general")


def test_structured_search(api):
    r = api.get("/api/search", params={"query": "backend architecture",
                                       "project": "project_a", "top_k": 5,
                                       "structured": "true"})
    assert r.status_code == 200
    results = r.json()["results"]
    assert isinstance(results, list) and results, "the fixture project returned nothing"
    for item in results:
        _assert_fields(item, SEARCH_RESULT, "GET /api/search results[]")
        # Clients strip this prefix themselves; removing it server-side breaks them.
        assert item["file_path"].startswith(item["project_id"] + "/")
        assert item["chunk_type"] in ("code", "comment", "config", "documentation")
        assert 0.0 <= item["score"] <= 1.0
        assert item["line_start"] <= item["line_end"]


def test_search_accepts_the_largest_top_k_a_client_sends(api):
    r = api.get("/api/search", params={"query": "x", "project": "project_a",
                                       "top_k": 120, "structured": "true"})
    assert r.status_code == 200


def test_definitions(api):
    r = api.get("/api/definitions", params={"symbol": "InvoiceBuilder",
                                            "project": "codeproj", "top_k": 5})
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body["definitions"], list)
    assert body["definitions"], "the code fixture defines InvoiceBuilder"
    for item in body["definitions"]:
        _assert_fields(item, DEFINITION, "GET /api/definitions definitions[]")


def test_clients_need_no_credentials_and_no_special_headers(api):
    """Every contract route answers a bare GET — no token, no Origin, no profile."""
    for path, params in [("/health", {}), ("/api/projects", {}),
                         ("/api/projects/project_a/status", {})]:
        r = api.get(path, params=params, headers={"User-Agent": "node"})
        assert r.status_code == 200, path


def test_the_contract_is_documented():
    """Every contract field is named in the published reference."""
    doc = (Path(__file__).parent.parent / "docs" / "wiki-src" / "Reference"
           / "HTTP-API.md").read_text(encoding="utf-8")
    assert "## v1 contract" in doc
    section = doc.split("## v1 contract", 1)[1].split("\n## ", 1)[0]
    for contract in (HEALTH, PROJECT_LIST_ITEM, PROJECT_STATUS, SEARCH_RESULT, DEFINITION):
        for field in contract:
            assert f"`{field}`" in section, f"{field!r} is in the contract test but not the doc"
