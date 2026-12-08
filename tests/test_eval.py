"""The retrieval evaluation harness (scripts/eval_retrieval.py) and its gate.

The integration tests index the synthetic corpus through the product's own
indexer into an in-memory engine, once per collection layout, and run the
harness on it. ``TestSyntheticGate.test_no_regression_against_committed_baseline``
is the CI gate: it fails when a change to chunking, ranking or the model lowers
any group's hit@10 on the frozen synthetic set below the committed baseline.
"""

import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import eval_retrieval as E  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
GROUPS = {"identifier", "date", "code_symbol", "conceptual", "arabic"}


# --- Label files ----------------------------------------------------------


class TestLabels:
    def test_synthetic_set_shape(self):
        labels = E.load_labels(E.SYNTHETIC_LABELS)
        assert len(labels.scoreable) >= 40
        assert {r["group"] for r in labels.scoreable} == GROUPS
        statuses = {r["label_status"] for r in labels.scoreable}
        assert statuses == {"literal_match", "drafted_judgement"}
        assert any(r["label_status"] not in E.SCOREABLE for r in labels.rows)

    def test_every_expected_file_exists_in_the_corpus(self):
        corpus = E.parse_corpus()
        files = {f"{pid}/{rel}".lower() for pid, members in corpus.items() for rel in members}
        labels = E.load_labels(E.SYNTHETIC_LABELS)
        for row in labels.scoreable:
            assert set(row["scope"]) <= set(corpus), row["id"]
            for path in row["expected_files"]:
                assert path.lower() in files, (row["id"], path)

    def test_legacy_json_format_still_loads(self):
        labels = E.load_labels(FIXTURES / "eval_questions.json")
        assert len(labels.rows) == 10
        row = labels.rows[0]
        assert row["label_status"] == "literal_match"
        assert row["scope"] == ["project_a"]
        assert row["expected_files"] == ["project_a/README.md"]

    @pytest.mark.parametrize("line, message", [
        ('{"id": "a", "group": "date", "scope": ["p"], "expected_files": ["p/x"], "label_status": "literal_match"}',
         "missing 'query'"),
        ('{"id": "a", "query": "q", "group": "date", "scope": [], "expected_files": ["p/x"], "label_status": "literal_match"}',
         "non-empty 'scope'"),
        ('{"id": "a", "query": "q", "group": "date", "scope": ["p"], "expected_files": "p/x", "label_status": "literal_match"}',
         "'expected_files' must be a list"),
        ("not json", "not valid JSON"),
    ])
    def test_bad_rows_are_refused_by_line(self, tmp_path, line, message):
        bad = tmp_path / "bad.jsonl"
        bad.write_text(line + "\n", encoding="utf-8")
        with pytest.raises(E.EvalInputError, match=message) as exc:
            E.load_labels(bad)
        assert "line 1" in str(exc.value)

    def test_unscoreable_row_may_have_no_expected_files(self, tmp_path):
        f = tmp_path / "x.jsonl"
        f.write_text('{"id": "a", "query": "q", "group": "date", "scope": [], '
                     '"expected_files": [], "label_status": "unlabelled"}\n', encoding="utf-8")
        labels = E.load_labels(f)
        assert len(labels.rows) == 1 and labels.scoreable == []

    def test_duplicate_ids_refused(self, tmp_path):
        row = ('{"id": "a", "query": "q", "group": "date", "scope": ["p"], '
               '"expected_files": ["p/x"], "label_status": "literal_match"}\n')
        f = tmp_path / "dup.jsonl"
        f.write_text(row * 2, encoding="utf-8")
        with pytest.raises(E.EvalInputError, match="duplicate ids"):
            E.load_labels(f)

    def test_hash_ignores_line_endings(self, tmp_path):
        text = E.SYNTHETIC_LABELS.read_text(encoding="utf-8")
        crlf = tmp_path / "eval_synthetic.jsonl"
        crlf.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
        assert E.load_labels(crlf).sha256 == E.load_labels(E.SYNTHETIC_LABELS).sha256


# --- Scoring --------------------------------------------------------------


ROW = {"id": "q", "query": "x", "group": "date", "scope": ["p"],
       "expected_files": ["p/docs/target.md"], "label_status": "literal_match"}


class TestScoring:
    def test_chunk_level_hits_and_file_level_rank(self):
        results = [("p", "p/a.md"), ("p", "p/a.md"), ("p", "p/a.md"),
                   ("p", "p/b.md"), ("p", "p/docs/target.md")]
        s = E.score_row(ROW, results)
        assert s["hit_at_3"] is False          # chunk 5
        assert s["hit_at_10"] is True
        assert s["file_rank"] == 3             # a, b, target after collapsing
        assert s["returned"] == 5

    def test_path_without_project_prefix_matches(self):
        assert E.score_row(ROW, [("p", "docs\\Target.md")])["hit_at_3"] is True

    def test_other_project_same_path_does_not_match(self):
        assert E.score_row(ROW, [("q", "docs/target.md")])["hit_at_10"] is False

    def test_hit_at_10_ignores_results_past_ten(self):
        results = [("p", f"p/f{i}.md") for i in range(10)] + [("p", "p/docs/target.md")]
        s = E.score_row(ROW, results)
        assert s["hit_at_10"] is False and s["file_rank"] == 0

    def test_errors_are_misses_and_counted(self):
        labels = E.LabelSet(path=Path("x.jsonl"), sha256="0", rows=[ROW])

        def broken(query, scope, top_k):
            raise RuntimeError("engine down")

        recs = E.evaluate(broken, labels)
        block = E.summarize(recs)["objective"][E.ALL]
        assert block["errors"] == 1 and block["hit_at_10"] == 0.0 and block["empty"] == 1

    def test_buckets_are_reported_separately(self):
        rows = [dict(ROW, id="o"), dict(ROW, id="d", label_status="drafted_judgement")]
        labels = E.LabelSet(path=Path("x.jsonl"), sha256="0", rows=rows)
        hits = {"o": [("p", "p/docs/target.md")], "d": []}
        recs = E.evaluate(lambda q, _scope, _k: hits[q], _relabel(labels))
        m = E.summarize(recs)
        assert m["objective"][E.ALL]["hit_at_10"] == 1.0
        assert m["drafted"][E.ALL]["hit_at_10"] == 0.0
        assert m["combined"][E.ALL]["hit_at_10"] == 0.5
        assert m["combined"][E.ALL]["queries"] == 2


def _relabel(labels):
    """Use each row's id as its query so a lambda can answer per row."""
    return E.LabelSet(path=labels.path, sha256=labels.sha256,
                      rows=[dict(r, query=r["id"]) for r in labels.rows])


# --- Gate -----------------------------------------------------------------


def _report(hit10=1.0, sha="abc", top_k=10):
    block = {"queries": 4, "hit_at_3": 0.5, "hit_at_10": hit10, "mrr_at_10": 0.5,
             "empty": 0, "errors": 0}
    groups = {"date": dict(block), E.ALL: dict(block)}
    return {"labels": {"file": "x.jsonl", "sha256": sha, "rows_scoreable": 4},
            "target": {"mode": "test"}, "top_k": top_k,
            "metrics": {"objective": groups, "drafted": {E.ALL: E._block([])},
                        "combined": copy.deepcopy(groups)}}


class TestCompare:
    def test_equal_runs_pass(self):
        regressions, lines = E.compare(_report(), _report())
        assert regressions == []
        assert any("date" in line for line in lines)

    def test_drop_fails(self):
        regressions, _ = E.compare(_report(1.0), _report(0.75))
        assert regressions and "objective/date" in regressions[0]

    def test_tolerance_absorbs_a_small_drop(self):
        assert E.compare(_report(1.0), _report(0.75), tolerance=0.25)[0] == []
        assert E.compare(_report(1.0), _report(0.5), tolerance=0.25)[0] != []

    def test_improvement_passes(self):
        assert E.compare(_report(0.5), _report(1.0))[0] == []

    def test_missing_group_fails(self):
        cur = _report()
        del cur["metrics"]["objective"]["date"]
        assert "objective/date: missing" in E.compare(_report(), cur)[0]

    def test_different_labels_are_not_comparable(self):
        with pytest.raises(E.EvalInputError, match="label files differ"):
            E.compare(_report(sha="abc"), _report(sha="def"))

    def test_different_top_k_is_not_comparable(self):
        with pytest.raises(E.EvalInputError, match="top_k differs"):
            E.compare(_report(top_k=10), _report(top_k=5))

    def test_drafted_bucket_does_not_gate_by_default(self):
        base, cur = _report(), _report()
        cur["metrics"]["combined"]["date"]["hit_at_10"] = 0.0
        assert E.compare(base, cur)[0] == []
        assert E.compare(base, cur, gate_bucket="combined")[0] != []


# --- Safety of the CLI ----------------------------------------------------


class TestCliSafety:
    def test_a_target_is_required(self, capsys):
        assert E.main(["--labels", str(E.SYNTHETIC_LABELS)]) == 2
        assert "choose exactly one target" in capsys.readouterr().err

    def test_two_targets_refused(self):
        assert E.main(["--synthetic", "--service-url", "http://127.0.0.1:1"]) == 2

    def test_live_installation_dir_refused(self, tmp_path, monkeypatch):
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        live = tmp_path / "RAGTools" / "data"
        live.mkdir(parents=True)
        with pytest.raises(E.EvalInputError, match="live installation"):
            E.check_not_production(live, None)

    @pytest.mark.parametrize("port", [21500, 21501])
    def test_canonical_engine_ports_refused(self, tmp_path, port):
        with pytest.raises(E.EvalInputError, match="canonical managed engine"):
            E.check_not_production(tmp_path, f"http://127.0.0.1:{port}")

    def test_isolated_engine_allowed(self, tmp_path):
        E.check_not_production(tmp_path, "http://127.0.0.1:21710")


# --- The harness on a real index, both layouts ----------------------------


@pytest.fixture(scope="module", params=["per_project", "shared"])
def synthetic(request, tmp_path_factory):
    """(owner, settings, labels) over the synthetic corpus, indexed in memory."""
    owner, settings = E.synthetic_owner(tmp_path_factory.mktemp(request.param), request.param)
    yield owner, settings, E.load_labels(E.SYNTHETIC_LABELS)
    owner.close()  # SQLite handles; Windows cannot delete an open .db


def _run(owner, settings, labels, search=None):
    search = search or E.owner_search_fn(owner)
    records = E.evaluate(search, labels, top_k=10)
    return records, E.build_report(labels, E.owner_target(settings, "synthetic_in_memory"),
                                   10, records)


class TestSyntheticGate:
    def test_harness_finds_content_under_the_layout(self, synthetic):
        owner, settings, labels = synthetic
        records, report = _run(owner, settings, labels)
        assert report["target"]["collection_strategy"] == settings.collection_strategy
        assert not any(r["error"] for r in records)
        overall = report["metrics"]["objective"][E.ALL]
        assert overall["queries"] == sum(1 for r in labels.rows if r["label_status"] == "literal_match")
        assert overall["hit_at_10"] > 0.5

    def test_no_regression_against_committed_baseline(self, synthetic):
        owner, settings, labels = synthetic
        _, report = _run(owner, settings, labels)
        baseline = json.loads(E.SYNTHETIC_BASELINE.read_text(encoding="utf-8"))
        regressions, lines = E.compare(baseline, report)
        assert regressions == [], "\n".join(lines)

    def test_a_worse_ranking_fails_the_gate(self, synthetic):
        """Negative control: drop only the top result of every query. The
        smallest degradation there is; if it does not trip the gate, the gate
        measures nothing."""
        owner, settings, labels = synthetic
        inner = E.owner_search_fn(owner)

        def worse(query, scope, top_k):
            return inner(query, scope, top_k + 1)[1:]

        _, report = _run(owner, settings, labels, search=worse)
        baseline = json.loads(E.SYNTHETIC_BASELINE.read_text(encoding="utf-8"))
        regressions, _ = E.compare(baseline, report)
        assert regressions

    def test_report_never_carries_query_text(self, synthetic):
        owner, settings, labels = synthetic
        records, report = _run(owner, settings, labels)
        text = json.dumps(report, ensure_ascii=False) + "\n".join(E.format_report(report))
        for row in labels.rows:
            assert row["query"] not in text, row["id"]
        verbose = "\n".join(E.format_verbose(labels, records))
        assert labels.scoreable[0]["query"] in verbose


def test_bare_searcher_finds_nothing_under_per_project(tmp_path):
    """Why the harness goes through the owner: a Searcher built without routed
    collections refuses to guess under per_project and returns nothing — the
    defect that made the previous harness score every query a miss."""
    from ragtools.retrieval.searcher import Searcher

    owner, settings = E.synthetic_owner(tmp_path, "per_project")
    try:
        bare = Searcher(client=owner.client, encoder=owner.encoder, settings=settings)
        assert bare.search("LedgerReconciler", project_id="ledger_service") == []
        assert owner.search("LedgerReconciler", project_ids=["ledger_service"])
    finally:
        owner.close()
