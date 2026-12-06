"""Text output an agent can cite and judge (#22).

Through 3.5.2 the default text output (what MCP returns unless the caller asks
for structured results):

* doubled every path — ``rag/rag/docs/x.md`` for ``rag/docs/x.md`` — because
  the formatter prefixed ``project_id`` onto a ``file_path`` the scanner had
  already stored as ``<project_id>/<rel>``;
* gave no confidence label per result;
* collapsed DIFFERENT sections under one H1 into one result (it deduplicated
  on file + first heading, meant only for versioned copies of a document);
* cut every snippet at a fixed 600 characters.

The structured ``file_path`` keeps its ``<project_id>/`` prefix: external HTTP
clients strip it themselves, so changing it would break them.
"""

from __future__ import annotations

import pytest

from ragtools.models import SearchResult
from ragtools.retrieval import formatter as F


def _r(file_path, *, project="rag", score=0.62, headings=("Guide",), start=10, end=20,
       text="Some content.", scope="project", scope_source="", **kw):
    return SearchResult(chunk_id=f"{file_path}:{start}", score=score, text=text, raw_text=text,
                        file_path=file_path, project_id=project, headings=list(headings),
                        confidence="HIGH" if score >= 0.7 else "MODERATE" if score >= 0.5 else "LOW",
                        line_start=start, line_end=end, scope=scope, scope_source=scope_source, **kw)


# --- single prefix -------------------------------------------------------------


@pytest.mark.parametrize("fmt", ["format_context", "format_context_compact",
                                 "format_context_brief", "format_dev_context"])
def test_every_text_format_prints_the_path_once(fmt):
    out = getattr(F, fmt)([_r("rag/docs/x.md")], "q")
    assert "rag/docs/x.md" in out
    assert "rag/rag/" not in out


def test_a_path_without_the_prefix_still_gets_one():
    out = F.format_context_compact([_r("docs/x.md")], "q")
    assert "rag/docs/x.md:L10-20" in out


def test_framework_hits_keep_their_own_prefix():
    out = F.format_context_compact(
        [_r("odoo-19/addons/sale/models/sale.py", project="odoo-19", scope="framework",
            scope_source="Odoo 19")], "q")
    assert "odoo-19/addons/sale/models/sale.py" in out
    assert "odoo-19/odoo-19/" not in out


def test_definitions_and_secret_audit_print_the_path_once():
    defs = F.format_definitions("X", [{"project_id": "rag", "file_path": "rag/src/x.py",
                                       "line_start": 3, "class_name": "X"}])
    audit = F.format_secret_audit({"scanned": 1, "findings": [
        {"project_id": "rag", "file_path": "rag/.env.example", "line_start": 2,
         "rules": ["api_key"]}]})
    assert "rag/src/x.py:L3" in defs and "rag/rag/" not in defs
    assert "rag/.env.example:L2" in audit and "rag/rag/" not in audit


# --- confidence per result -------------------------------------------------------


def test_compact_output_labels_each_result():
    out = F.format_context_compact([_r("rag/a.md", score=0.81),
                                    _r("rag/b.md", score=0.55, headings=("Other",)),
                                    _r("rag/c.md", score=0.41, headings=("Third",))], "q")
    assert "0.81 HIGH" in out and "0.55 MODERATE" in out and "0.41 LOW" in out


# --- dedup ------------------------------------------------------------------------


def test_different_sections_under_one_h1_are_all_kept():
    out = F.format_context_compact([
        _r("rag/guide.md", headings=("Guide", "Install"), start=10, end=20, text="install"),
        _r("rag/guide.md", headings=("Guide", "Upgrade"), start=30, end=40, text="upgrade"),
        _r("rag/guide.md", headings=("Guide", "Uninstall"), start=50, end=60, text="uninstall"),
    ], "q")
    assert "install" in out and "upgrade" in out and "uninstall" in out
    assert out.count("rag/guide.md") == 3


def test_two_chunks_of_one_long_section_are_both_kept():
    out = F.format_context_compact([
        _r("rag/guide.md", headings=("Guide", "Install"), start=10, end=20, text="part one"),
        _r("rag/guide.md", headings=("Guide", "Install"), start=21, end=30, text="part two"),
    ], "q")
    assert "part one" in out and "part two" in out


def test_versioned_copies_of_one_section_still_collapse_to_the_best():
    out = F.format_context_compact([
        _r("rag/proposal.md", headings=("Plan", "Costs"), score=0.60, text="old costs"),
        _r("rag/proposal_v2.md", headings=("Plan", "Costs"), score=0.66, text="new costs",
           start=12, end=22),
    ], "q")
    assert "new costs" in out and "old costs" not in out


def test_the_same_chunk_twice_collapses():
    a = _r("rag/guide.md", headings=("Guide", "Install"), text="same")
    out = F.format_context_compact([a, a.model_copy()], "q")
    assert out.count("rag/guide.md") == 1


# --- snippet length ----------------------------------------------------------------


def test_snippet_length_is_a_parameter():
    long = "word " * 400  # 2,000 chars, no sentence breaks
    short = F.format_context_compact([_r("rag/a.md", text=long)], "q", snippet_chars=100)
    full = F.format_context_compact([_r("rag/a.md", text=long)], "q", snippet_chars=5000)
    assert len(short) < 300
    assert long.strip() in full


def test_snippet_default_is_unchanged():
    long = "word " * 400
    out = F.format_context_compact([_r("rag/a.md", text=long)], "q")
    body = out.split("\n", 1)[1]
    assert 590 <= len(body.replace(" [...]", "")) <= 610


def test_snippet_length_is_bounded():
    with pytest.raises(ValueError):
        F.format_context_compact([_r("rag/a.md")], "q", snippet_chars=10)


# --- wiring: the HTTP route and the MCP tool -----------------------------------


@pytest.fixture
def svc(tmp_path, monkeypatch):
    from pathlib import Path

    from fastapi.testclient import TestClient

    from ragtools.config import ProjectConfig, Settings
    from ragtools.service import app as app_module
    from ragtools.service.app import create_app
    from ragtools.service.owner import QdrantOwner

    fixtures = Path(__file__).parent / "fixtures"
    settings = Settings(content_root=str(fixtures), state_db=str(tmp_path / "state.db"),
                        data_dir=str(tmp_path / "data"),
                        projects=[ProjectConfig(id="project_a", path=str(fixtures / "project_a"))])
    owner = QdrantOwner(settings=settings, client=Settings.get_memory_client())
    owner.run_full_index()
    monkeypatch.setattr(app_module, "_owner", owner)
    monkeypatch.setattr(app_module, "_settings", settings)
    return TestClient(create_app(), raise_server_exceptions=True)


def test_the_route_honours_snippet_chars_and_prints_paths_once(svc):
    params = {"query": "backend architecture", "project": "project_a", "compact": "true"}
    short = svc.get("/api/search", params={**params, "snippet_chars": 60}).json()["formatted"]
    default = svc.get("/api/search", params=params).json()["formatted"]
    assert len(short) < len(default)
    assert "project_a/project_a/" not in default
    # The structured file_path keeps its prefix: HTTP clients strip it themselves.
    r = svc.get("/api/search", params={**params, "structured": "true"}).json()
    assert all(x["file_path"].startswith("project_a/") for x in r["results"])


def test_the_route_rejects_an_out_of_range_snippet(svc):
    r = svc.get("/api/search", params={"query": "x", "project": "project_a",
                                       "compact": "true", "snippet_chars": 10})
    assert r.status_code == 422


def test_dedup_is_linear_on_a_large_result_set():
    import time

    many = [_r("rag/big.md", headings=("Doc", f"Section {i}"), start=i * 10, end=i * 10 + 9,
               score=0.5 + (i % 100) / 1000) for i in range(20_000)]
    t0 = time.perf_counter()
    kept = F._deduplicate(many)
    elapsed = time.perf_counter() - t0
    assert len(kept) == 20_000          # every section is distinct: nothing collapses
    assert elapsed < 2.0, f"dedup took {elapsed:.1f}s on 20k results"


def test_the_bots_largest_top_k_is_still_accepted(svc):
    # Roy, Milo and the kit's single/split servers over-fetch with top_k up to 120.
    r = svc.get("/api/search", params={"query": "x", "project": "project_a", "top_k": 120})
    assert r.status_code == 200


def test_an_absurd_top_k_is_refused(svc):
    r = svc.get("/api/search", params={"query": "x", "project": "project_a", "top_k": 10_000})
    assert r.status_code == 422


def test_the_mcp_tool_forwards_snippet_chars(monkeypatch):
    from unittest.mock import MagicMock

    import ragtools.integration.mcp_server as m

    client = MagicMock()
    client.get.return_value = MagicMock(status_code=200, json=lambda: {"formatted": "ok"})
    monkeypatch.setattr(m, "_mode", "proxy")
    monkeypatch.setattr(m, "_http_client", client)

    m.search_knowledge_base("q", project="p", snippet_chars=2000)
    assert client.get.call_args.kwargs["params"]["snippet_chars"] == 2000

    m.search_knowledge_base("q", project="p")
    assert "snippet_chars" not in client.get.call_args.kwargs["params"], \
        "the default must not change the request older services receive"
