"""Host and Origin validation on the loopback HTTP API (#24).

Through 3.5.2 the API answered any request that reached the socket: a request
with ``Host: evil.example`` (what a DNS-rebinding page sends) was served, and a
POST carrying another site's ``Origin`` was executed. Loopback is a network
location, not an authorization.

Every test here fails against 3.5.2 except the ones marked "unaffected", which
pin that ordinary clients see no change.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ragtools.service import hostcheck

LOOPBACK = "127.0.0.1:21420"


@pytest.fixture
def svc(tmp_path, monkeypatch):
    """The real app, addressed the way real clients address it."""
    from ragtools.config import ProjectConfig, Settings
    from ragtools.service import app as app_module
    from ragtools.service.app import create_app
    from ragtools.service.owner import QdrantOwner

    monkeypatch.delenv("RAG_ALLOWED_HOSTS", raising=False)  # the suite-wide allowance
    monkeypatch.setattr(hostcheck, "_fallback", None)
    fixtures = Path(__file__).parent / "fixtures"
    settings = Settings(content_root=str(fixtures), state_db=str(tmp_path / "state.db"),
                        data_dir=str(tmp_path / "data"),
                        projects=[ProjectConfig(id="project_a", path=str(fixtures / "project_a"))])
    assert settings.allowed_hosts == []
    owner = QdrantOwner(settings=settings, client=Settings.get_memory_client())
    monkeypatch.setattr(app_module, "_owner", owner)
    monkeypatch.setattr(app_module, "_settings", settings)
    return TestClient(create_app(), base_url=f"http://{LOOPBACK}")


# --- Host ----------------------------------------------------------------------


@pytest.mark.parametrize("host", ["127.0.0.1:21420", "localhost:21420", "[::1]:21420",
                                  "127.0.0.1", "LOCALHOST:21420"])
def test_loopback_hosts_are_served(svc, host):
    r = svc.get("/api/projects", headers={"Host": host})
    assert r.status_code == 200


@pytest.mark.parametrize("host", ["evil.example:21420", "evil.example",
                                  "127.0.0.1.evil.example:21420", "192.168.1.20:21420",
                                  "localhost.evil.example"])
def test_a_non_loopback_host_is_refused(svc, host):
    """What a DNS-rebinding page sends: the right socket, the wrong name."""
    r = svc.get("/api/projects", headers={"Host": host})
    assert r.status_code == 403
    assert r.json()["code"] == "HOST_NOT_ALLOWED"


def test_a_refused_host_reaches_no_route(svc):
    r = svc.get("/api/search", params={"query": "x", "project": "project_a"},
                headers={"Host": "evil.example:21420"})
    assert r.status_code == 403
    assert "results" not in r.text and "formatted" not in r.text


def test_an_operator_can_allow_another_name(svc, monkeypatch):
    from ragtools.service import app as app_module

    object.__setattr__(app_module._settings, "allowed_hosts", ["rag.internal"])
    assert svc.get("/api/projects", headers={"Host": "rag.internal:21420"}).status_code == 200
    assert svc.get("/api/projects", headers={"Host": "other.internal"}).status_code == 403


# --- Origin on writes ----------------------------------------------------------


def _post(svc, origin=None, host=LOOPBACK):
    headers = {"Host": host}
    if origin is not None:
        headers["Origin"] = origin
    # A route that does not exist: reaching the router at all (404/405) proves
    # the request passed the check, without mutating anything.
    return svc.post("/api/__no_such_route__", headers=headers)


@pytest.mark.parametrize("origin", ["https://evil.example", "http://evil.example:21420",
                                    "http://127.0.0.1:9999", "http://localhost:21420",
                                    "null", "file://", "garbage"])
def test_a_write_from_another_origin_is_refused(svc, origin):
    r = _post(svc, origin)
    assert r.status_code == 403
    assert r.json()["code"] == "ORIGIN_NOT_ALLOWED"


def test_a_real_write_route_is_refused_before_it_runs(svc):
    r = svc.post("/api/index", headers={"Host": LOOPBACK, "Origin": "https://evil.example"})
    assert r.status_code == 403
    assert r.json()["code"] == "ORIGIN_NOT_ALLOWED"


def test_the_panels_own_origin_may_write(svc):
    assert _post(svc, f"http://{LOOPBACK}").status_code in (404, 405)
    assert _post(svc, "http://localhost:21420", host="localhost:21420").status_code in (404, 405)


def test_unaffected_a_client_that_sends_no_origin_may_write(svc):
    """The CLI, the MCP proxy, the tray and external HTTP clients."""
    assert _post(svc).status_code in (404, 405)


def test_unaffected_a_read_carrying_a_foreign_origin_is_still_served(svc):
    """Reads are protected by the Host check and the browser's same-origin
    policy; refusing them on Origin would only break harmless callers."""
    r = svc.get("/api/projects", headers={"Host": LOOPBACK, "Origin": "https://evil.example"})
    assert r.status_code == 200


# --- the parsing the two checks rest on ----------------------------------------


@pytest.mark.parametrize("header,name", [
    ("127.0.0.1:21420", "127.0.0.1"), ("localhost", "localhost"),
    ("[::1]:21420", "::1"), ("[::1]", "::1"), ("::1", "::1"),
    ("Evil.Example:80", "evil.example"), ("", ""),
])
def test_hostname_of(header, name):
    assert hostcheck.hostname_of(header) == name


def test_the_suite_wide_allowance_is_only_for_the_test_client():
    """`testserver` is allowed by tests/conftest.py, never by the product."""
    assert "testserver" not in hostcheck.LOOPBACK_HOSTS
    from ragtools.config import Settings

    assert Settings.model_fields["allowed_hosts"].default_factory() == []
