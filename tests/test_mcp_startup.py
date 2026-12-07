"""The MCP server must answer the handshake no matter what the service is doing (#17).

Through 3.5.2, ``main()`` ran the whole mode decision BEFORE the stdio server
started: two ``/health`` probes with 2 s timeouts and a 2 s sleep, and — when
both failed — construction of the embedding model. A client that gives a server
30 s to connect (Claude Code does) saw a timeout whenever the service was slow
or the model load was slow, and the session then had no knowledge-base tools at
all. A session that started while the service was down stayed in direct mode
for its whole life, even after the service came up.

The contract pinned here:

* starting the server does no network I/O and loads no model;
* the mode is resolved on the first tool call, and re-resolved while the
  service is down;
* the model is loaded in this process only for the embedded backend — for
  ``managed``/``external`` the service is the only way to reach the store, so
  the honest answer is "the service is down", not "Run ``rag index``".
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import ragtools.integration.mcp_server as m
from ragtools.config import Settings

SRC = Path(__file__).resolve().parents[1] / "src"


@pytest.fixture
def fresh(monkeypatch, tmp_path):
    """Isolated module state and a config that does not read the user's."""
    cfg = tmp_path / "config.toml"
    cfg.write_text('version = 3\nstorage_backend = "managed"\n'
                   'collection_strategy = "per_project"\n', encoding="utf-8")
    monkeypatch.setenv("RAG_CONFIG_PATH", str(cfg))
    monkeypatch.setenv("RAG_SERVICE_PORT", "1")  # nothing listens there
    for name, value in [("_mode", "uninitialized"), ("_http_client", None),
                        ("_settings", None), ("_encoder", None),
                        ("_init_error", None), ("_ops_state", None)]:
        monkeypatch.setattr(m, name, value)
    if hasattr(m, "_last_probe"):
        monkeypatch.setattr(m, "_last_probe", 0.0)
    return cfg


class _EncoderSpy:
    built = 0

    def __init__(self, *a, **k):
        type(self).built += 1
        self.dimension = 384


@pytest.fixture
def encoder_spy(monkeypatch):
    import ragtools.embedding.encoder as enc
    _EncoderSpy.built = 0
    monkeypatch.setattr(enc, "Encoder", _EncoderSpy)
    return _EncoderSpy


def _service(up: bool):
    def get(url, *a, **k):
        if up:
            return MagicMock(status_code=200)
        raise ConnectionError("refused")
    return get


# --- startup does nothing slow ---------------------------------------------


def test_initialize_makes_no_network_call(fresh, monkeypatch):
    calls = []
    monkeypatch.setattr("httpx.get", lambda *a, **k: calls.append(a) or MagicMock(status_code=200))
    m._initialize()
    assert calls == [], "startup must not probe the service"
    assert m._mode == "pending"


def test_initialize_never_loads_the_encoder(fresh, monkeypatch, encoder_spy):
    monkeypatch.setattr("httpx.get", _service(False))
    m._initialize()
    assert encoder_spy.built == 0


# --- the first call decides, later calls re-decide while the service is down --


def test_service_down_on_managed_backend_says_so_and_loads_no_model(
        fresh, monkeypatch, encoder_spy):
    monkeypatch.setattr("httpx.get", _service(False))
    m._initialize()

    out = m.list_projects()

    assert encoder_spy.built == 0
    assert "rag service start" in out
    assert "rag index" not in out, "must not blame a missing index for a stopped service"


def test_service_down_structured_search_carries_service_down(fresh, monkeypatch, encoder_spy):
    from ragtools.integration import mcp_errors
    monkeypatch.setattr("httpx.get", _service(False))
    m._initialize()
    out = m.search_knowledge_base("anything", project="p", structured=True)
    assert out["meta"]["error_code"] == mcp_errors.SERVICE_DOWN
    assert encoder_spy.built == 0


def test_service_that_comes_up_later_is_used_without_restarting(fresh, monkeypatch, encoder_spy):
    monkeypatch.setattr("httpx.get", _service(False))
    m._initialize()
    assert "rag service start" in m.list_projects()

    client = MagicMock()
    client.get.return_value = MagicMock(
        status_code=200, json=lambda: {"projects": [{"project_id": "alpha", "files": 1, "chunks": 2}]})
    monkeypatch.setattr("httpx.get", _service(True))
    monkeypatch.setattr("httpx.Client", lambda *a, **k: client)
    monkeypatch.setattr(m, "_last_probe", 0.0)  # past the re-probe throttle

    out = m.list_projects()

    assert m._mode == "proxy"
    assert m._ops_state.mode == "proxy"
    assert "alpha" in out
    assert encoder_spy.built == 0


def test_reprobe_is_throttled(fresh, monkeypatch):
    calls = []

    def get(*a, **k):
        calls.append(1)
        raise ConnectionError("refused")

    monkeypatch.setattr("httpx.get", get)
    m._initialize()
    m.list_projects()
    m.list_projects()
    m.list_projects()
    assert len(calls) == 1, "a burst of calls must not probe once each"


def test_embedded_backend_still_falls_back_to_direct_mode(fresh, monkeypatch, encoder_spy):
    fresh.write_text('version = 3\nstorage_backend = "embedded"\n', encoding="utf-8")
    monkeypatch.setattr("httpx.get", _service(False))
    m._initialize()
    m.index_status()
    assert m._mode == "direct"
    assert encoder_spy.built == 1


def test_a_mode_set_by_the_caller_is_left_alone(fresh, monkeypatch):
    """Tests and embedders set _mode directly; resolution must not override it."""
    calls = []
    monkeypatch.setattr("httpx.get", lambda *a, **k: calls.append(1) or MagicMock(status_code=200))
    monkeypatch.setattr(m, "_mode", "direct")
    monkeypatch.setattr(m, "_init_error", "Not ready.")
    m.list_projects()
    assert calls == [] and m._mode == "direct"


# --- optional tools resolve too, and keep their schema ---------------------


def test_optional_tool_triggers_resolution(fresh, monkeypatch):
    monkeypatch.setattr("httpx.get", _service(False))
    m._initialize()
    result = asyncio.run(m.mcp_app.call_tool("project_status", {"project": "p"}))
    text = json.dumps(result, default=str)
    assert m._mode == "service_down"
    assert "SERVICE_DOWN" in text or "rag service start" in text


def test_optional_tool_schema_is_unchanged_by_resolution_wrapper(fresh, monkeypatch):
    from mcp.server.fastmcp.utilities.func_metadata import func_metadata
    monkeypatch.setattr("httpx.get", _service(False))
    m._initialize()
    listed = {t.name: t.inputSchema for t in asyncio.run(m.mcp_app.list_tools())}
    expected = func_metadata(m.set_project_mode).arg_model.model_json_schema()
    assert listed["set_project_mode"]["properties"] == expected["properties"]
    assert set(listed["set_project_mode"].get("required", [])) == set(expected.get("required", []))


# --- end to end: a real process, a service that never answers ---------------


def _blackhole():
    """A listening socket that accepts and never replies: the slow-service case."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(16)
    return s


def test_handshake_answers_fast_when_the_service_hangs(tmp_path):
    hole = _blackhole()
    port = hole.getsockname()[1]
    cfg = tmp_path / "config.toml"
    cfg.write_text('version = 3\nstorage_backend = "managed"\n'
                   'collection_strategy = "per_project"\n', encoding="utf-8")
    env = {**os.environ, "RAG_CONFIG_PATH": str(cfg), "RAG_SERVICE_PORT": str(port),
           "PYTHONPATH": str(SRC), "PYTHONDONTWRITEBYTECODE": "1"}
    proc = subprocess.Popen([sys.executable, "-m", "ragtools.integration.mcp_server"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env=env)
    try:
        t0 = time.perf_counter()
        def send(obj):
            proc.stdin.write((json.dumps(obj) + "\n").encode())
            proc.stdin.flush()
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                         "clientInfo": {"name": "test", "version": "0"}}})
        first = proc.stdout.readline()
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        second = proc.stdout.readline()
        elapsed = time.perf_counter() - t0
    finally:
        proc.kill()
        hole.close()

    assert json.loads(first)["id"] == 1
    tools = json.loads(second)["result"]["tools"]
    assert any(t["name"] == "search_knowledge_base" for t in tools)
    # Python + imports dominate; the old path added >= 6 s of probes and sleeps
    # plus a model load before the first byte.
    assert elapsed < 5.0, f"handshake took {elapsed:.1f}s"
