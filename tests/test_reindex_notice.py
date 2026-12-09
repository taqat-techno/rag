"""An index built before 3.6.0 says so, and says what to do about it.

Upgrading to 3.6.0 changes nothing about an existing index: its collections
have no lexical vector, one cannot be added in place, and they are searched
exactly as before. Before this notice existed the only trace of that was a
count inside ``/api/status`` — a user who upgraded for better search got the
search they already had and nothing told them why.

The second half matters as much as the first: the notice names a rebuild as the
remedy, so a rebuild must actually clear it. That is proven here against the
real owner, not asserted in the wording.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from qdrant_client.models import Distance, VectorParams

from ragtools.service.owner import reindex_notice

FIXTURES = Path(__file__).parent / "fixtures"


# --- the wording rule -------------------------------------------------------

def test_no_notice_when_every_collection_is_hybrid():
    assert reindex_notice("hybrid", [], 3) == ""


def test_no_notice_when_dense_was_asked_for():
    """``dense`` is a choice. Dense-only collections then ARE the answer that
    was asked for, and telling that user to rebuild would be wrong."""
    assert reindex_notice("dense", ["a", "b"], 2) == ""


def test_the_notice_says_what_and_what_to_do():
    text = reindex_notice("hybrid", ["a", "b"], 5)
    assert "2 of 5 collections were built before 3.6.0" in text
    assert "rag rebuild" in text
    # The cost of the remedy, stated with it. That search keeps answering is
    # proven in tests/test_rebuild_keeps_search.py, not here.
    assert "search keeps answering" in text
    # It must not read as a fault: search is not broken.
    assert "Search still works" in text


def test_a_single_shared_index_is_not_called_one_of_one_collections():
    text = reindex_notice("hybrid", ["markdown_kb"], 1, per_project=False)
    assert text.startswith("The index was built before 3.6.0")


def test_the_shared_layout_is_not_told_to_rebuild():
    """A rebuild does not recreate the shared collection — proven below — so
    naming it as the remedy would be an instruction that does not work."""
    text = reindex_notice("hybrid", ["markdown_kb"], 1, per_project=False)
    assert "rag storage strategy per_project" in text
    assert "Run a full rebuild" not in text


# --- the real thing ---------------------------------------------------------

def _make_pre_360(owner) -> list[str]:
    """Replace every collection with one created exactly the 3.5.x way: a
    dense vector and nothing else. Returns the names."""
    names = [entry["name"] for entry in owner._router.describe()]
    for name in names:
        try:
            owner._client.delete_collection(name)
        except Exception:  # noqa: BLE001 — not created yet is fine
            pass
        owner._client.create_collection(
            collection_name=name,
            vectors_config=VectorParams(size=384, distance=Distance.COSINE))
    return names


@pytest.fixture(params=["shared", "per_project"])
def upgraded(request, tmp_path):
    """An owner whose collections all predate 3.6.0, already indexed into."""
    from ragtools.config import ProjectConfig, Settings
    from ragtools.service import app as app_module
    from ragtools.service.app import create_app
    from ragtools.service.owner import QdrantOwner

    settings = Settings(
        content_root=str(FIXTURES), state_db=str(tmp_path / "state.db"),
        data_dir=str(tmp_path / "data"), collection_strategy=request.param,
        retrieval_mode="hybrid",
        projects=[ProjectConfig(id="project_a", path=str(FIXTURES / "project_a")),
                  ProjectConfig(id="project_b", path=str(FIXTURES / "project_b"))])
    owner = QdrantOwner(settings=settings, client=Settings.get_memory_client())
    names = _make_pre_360(owner)
    # Indexing INTO an old collection does not fix it, so do that first: this
    # is the state of an install the day after it upgraded.
    owner.run_full_index()

    saved = (app_module._owner, app_module._settings)
    app_module._owner, app_module._settings = owner, settings
    try:
        yield (owner, TestClient(create_app(), base_url="http://127.0.0.1:21420"),
               request.param, names)
    finally:
        app_module._owner, app_module._settings = saved


def test_an_upgraded_index_reports_that_it_needs_attention(upgraded):
    owner, _client, _layout, names = upgraded
    retrieval = owner.get_status()["retrieval"]
    assert retrieval["dense_only_collections"] == len(names)
    assert retrieval["hybrid_collections"] == 0
    assert retrieval["reindex_needed"] is True
    assert len(retrieval["reindex_pending"]) == len(names)
    assert "built before 3.6.0" in retrieval["notice"]


def test_search_still_answers_on_an_upgraded_index(upgraded):
    """The notice says search still works. It has to."""
    _owner, client, _layout, _names = upgraded
    r = client.get("/api/search", params={"query": "backend architecture",
                                          "project": "project_a",
                                          "structured": "true"})
    assert r.status_code == 200, r.text
    assert r.json()["results"]


def test_the_dashboard_shows_it_in_words(upgraded):
    _owner, client, layout, _names = upgraded
    html = client.get("/ui/dash/status").text
    assert "index_predates_hybrid" in html               # the machine-readable key
    assert "not using the improved search yet" in html   # what a person reads
    remedy = "rag rebuild" if layout == "per_project" else "rag storage strategy"
    assert remedy in html


def test_the_status_endpoint_carries_the_notice(upgraded):
    """``rag status`` and the MCP ``index_status`` tool both print
    ``retrieval.notice`` from this endpoint."""
    _owner, client, _layout, _names = upgraded
    body = client.get("/api/status").json()
    assert "built before 3.6.0" in body["retrieval"]["notice"]


def test_the_remedy_the_notice_names_is_the_one_that_works(upgraded):
    """Run the rebuild for real under both layouts.

    Per project it must clear the notice, because the notice tells that user to
    rebuild. Shared it must NOT, and that half is the negative control: it is
    the observation that made the notice layout-aware. If a later change makes
    a shared rebuild recreate its collection, this fails and the wording should
    be simplified — on evidence, in either direction.
    """
    owner, client, layout, _names = upgraded
    owner.rebuild()
    retrieval = owner.get_status()["retrieval"]

    if layout == "per_project":
        assert retrieval["dense_only_collections"] == 0, retrieval
        assert retrieval["hybrid_collections"] >= 2
        assert retrieval["reindex_needed"] is False
        assert retrieval["notice"] == ""
        assert "index_predates_hybrid" not in client.get("/ui/dash/status").text
    else:
        assert retrieval["dense_only_collections"] == 1, retrieval
        assert retrieval["reindex_needed"] is True
        assert "rag storage strategy per_project" in retrieval["notice"]
        assert "Run a full rebuild" not in retrieval["notice"]


def test_an_empty_leftover_of_a_removed_project_does_not_ask_for_a_rebuild(upgraded):
    """Seen on the first real upgrade: two empty collections belonging to
    projects no longer in the config kept the notice up after a full rebuild.
    A rebuild walks the enabled projects and never touches them, so the notice
    could not be cleared by doing what it said.
    """
    owner, _client, _layout, _names = upgraded
    hybrid = {"name": "proj_live", "kind": "project", "project": "project_a",
              "points": 40, "reachable": True, "lexical": True}
    leftover = {"name": "proj_removed", "kind": "project",
                "project": "no-longer-configured", "points": 0,
                "reachable": True, "lexical": False}

    retrieval = owner._retrieval_status([hybrid, leftover])
    # Still COUNTED honestly as dense-only...
    assert retrieval["dense_only_collections"] == 1
    # ...but not something the user is told to rebuild for.
    assert retrieval["reindex_needed"] is False
    assert retrieval["notice"] == ""

    # Negative controls: the same collection matters as soon as it holds
    # searchable content, or belongs to a project that is still configured.
    assert owner._retrieval_status(
        [hybrid, dict(leftover, points=12)])["reindex_needed"] is True
    assert owner._retrieval_status(
        [hybrid, dict(leftover, project="project_b")])["reindex_needed"] is True
