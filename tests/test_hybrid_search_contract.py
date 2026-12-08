"""The fields external bots read from ``/api/search?structured=true`` — pinned
through the hybrid path (3.6.0, #29).

The OpenClaw bots call the HTTP API directly and read ``score``,
``confidence``, ``text``, ``file_path``, ``project_id`` and ``headings``. Hybrid
ranking changes the ORDER of results; it must not change what any of those
fields is or means. In particular ``score`` stays a cosine similarity in
[threshold, 1], and ``confidence`` stays the label of that score — never an RRF
value, which is a function of rank alone.

Runs the real app over an index built by the real pipeline, under both
collection layouts, and first proves the index really is hybrid — otherwise
this would be one more test of the dense path.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

#: field -> type every result must carry it as.
STRUCTURED_RESULT = {
    "score": float,
    "confidence": str,
    "text": str,
    "file_path": str,
    "project_id": str,
    "headings": list,
}


def _label(score: float) -> str:
    return "HIGH" if score >= 0.7 else "MODERATE" if score >= 0.5 else "LOW"


@pytest.fixture(scope="module", params=["shared", "per_project"])
def app(request, tmp_path_factory):
    from ragtools.config import ProjectConfig, Settings
    from ragtools.service import app as app_module
    from ragtools.service.app import create_app
    from ragtools.service.owner import QdrantOwner

    tmp = tmp_path_factory.mktemp(f"hybrid_contract_{request.param}")
    fixtures = Path(__file__).parent / "fixtures"
    settings = Settings(
        content_root=str(fixtures), state_db=str(tmp / "state.db"),
        data_dir=str(tmp / "data"), collection_strategy=request.param,
        retrieval_mode="hybrid",
        projects=[ProjectConfig(id="project_a", path=str(fixtures / "project_a")),
                  ProjectConfig(id="project_b", path=str(fixtures / "project_b"))])
    owner = QdrantOwner(settings=settings, client=Settings.get_memory_client())
    owner.run_full_index()

    saved = (app_module._owner, app_module._settings)
    app_module._owner, app_module._settings = owner, settings
    try:
        yield owner, TestClient(create_app(), base_url="http://127.0.0.1:21420")
    finally:
        app_module._owner, app_module._settings = saved


def test_the_index_under_test_is_hybrid_and_status_says_so(app):
    owner, _client = app
    status = owner.get_status()
    lexical = [c["lexical"] for c in status["collections"] if c.get("points")]
    assert lexical and all(flag is True for flag in lexical), status["collections"]
    assert status["retrieval"]["mode"] == "hybrid"
    assert status["retrieval"]["hybrid_collections"] >= 1
    assert status["retrieval"]["dense_only_collections"] == 0


@pytest.mark.parametrize("params", [
    {"project": "project_a"},
    {"projects": ["project_a", "project_b"]},
])
def test_structured_search_fields_are_unchanged(app, params):
    _owner, client = app
    r = client.get("/api/search", params={"query": "backend architecture", "top_k": 10,
                                          "structured": "true", **params})
    assert r.status_code == 200, r.text
    results = r.json()["results"]
    assert results, "the fixture projects returned nothing"
    for item in results:
        for field, kind in STRUCTURED_RESULT.items():
            assert field in item, f"contract field {field!r} is missing"
            assert isinstance(item[field], kind), (
                f"{field!r} is {type(item[field]).__name__}, expected {kind.__name__}")
        # score is a cosine at or above the threshold, never an RRF value...
        assert 0.3 <= item["score"] <= 1.0
        # ...and confidence is still the label OF that score.
        assert item["confidence"] == _label(item["score"])
        assert item["file_path"].startswith(item["project_id"] + "/")
        assert all(isinstance(h, str) for h in item["headings"])
