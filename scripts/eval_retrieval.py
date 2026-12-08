"""Retrieval quality evaluation harness — and the gate that keeps ranking honest.

Every query goes through the product's own retrieval path: ``QdrantOwner.search``
in-process (the call the HTTP service makes for ``/api/search``), or the running
service's ``GET /api/search`` itself. Whatever ranking the product ships —
dense, hybrid, a reranker — is therefore what gets measured, under either
collection layout (``shared`` or ``per_project``).

Why not a bare ``Searcher``: with no routed collections it falls back to the
legacy single collection only under ``shared``. Under ``per_project`` it refuses
to guess and returns ``[]`` (``Searcher.resolve_collections``), so the old
harness scored every query as a miss. The owner asks ``CollectionRouter`` for
the scope's collections and tells the searcher the collections ARE the scope —
exactly what the service does.

Targets (exactly one is required; nothing defaults to the live installation):

  --synthetic                 index the frozen synthetic corpus
                              (tests/fixtures/eval_corpus.txt) into an in-memory
                              engine and evaluate it. Used by CI.
  --config F --data-dir D     an installation COPY: its config (for the project
                              list) and its data directory. --storage-url points
                              at an isolated engine instead of the embedded store.
  --service-url URL           a running service, read-only GET requests only.

Label files:

  JSONL, one object per line: id, query, group, scope (list of project ids),
  expected_files (list of "<project_id>/<relative path>"), label_status.
  Only ``literal_match`` (objective) and ``drafted_judgement`` (model-drafted)
  rows are scored; they are reported separately and combined, and only the
  objective bucket gates by default.

  The legacy JSON list format (tests/fixtures/eval_questions.json: query,
  project, expected_file) is still read; each entry becomes an objective row
  scoped to its project, in group "ungrouped".

Metrics, per group and overall, over the scoreable rows:

  hit_at_3 / hit_at_10   share of queries with an expected file among the
                         first 3 / 10 results AS RETURNED (chunk level)
  mrr_at_10              1 / rank of the first expected file after collapsing
                         results to distinct files (0 when not in the first 10)
  empty                  queries that returned nothing
  errors                 queries whose search raised (scored as misses)

Gate:

  --save-baseline F   write the report as JSON
  --compare F         print the delta per group; exit 1 when any group's
                      hit_at_10 in the gating bucket falls below the baseline
                      by more than --tolerance (default 0)

Exit codes: 0 ok, 1 regression, 2 the run could not be judged (bad input,
unreachable target, labels or top_k differ from the baseline).

Query text is never printed unless --verbose is passed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

FIXTURES = REPO / "tests" / "fixtures"
SYNTHETIC_CORPUS = FIXTURES / "eval_corpus.txt"
SYNTHETIC_LABELS = FIXTURES / "eval_synthetic.jsonl"
SYNTHETIC_BASELINE = FIXTURES / "eval_synthetic_baseline.json"

SCHEMA_VERSION = 1
#: label_status -> bucket. Anything else is loaded, counted, and not scored.
SCOREABLE = {"literal_match": "objective", "drafted_judgement": "drafted"}
BUCKETS = ("objective", "drafted", "combined")
ALL = "ALL"
#: Ports of the canonical installation's managed engine. The harness never
#: talks to them; an evaluation runs against a copy or an isolated engine.
PRODUCTION_ENGINE_PORTS = {21500, 21501}

#: A search function: (query, scope, top_k) -> [(project_id, file_path), ...]
SearchFn = Callable[[str, list, int], list]


class EvalInputError(Exception):
    """The run cannot be judged: bad labels, bad target, baseline mismatch."""


# --- Labels ------------------------------------------------------------------


@dataclass
class LabelSet:
    path: Path
    sha256: str
    rows: list = field(default_factory=list)

    @property
    def scoreable(self) -> list:
        return [r for r in self.rows if r["label_status"] in SCOREABLE]

    def describe(self) -> dict:
        return {
            "file": self.path.name,
            "sha256": self.sha256,
            "rows_total": len(self.rows),
            "rows_scoreable": len(self.scoreable),
            "by_status": dict(sorted(Counter(r["label_status"] for r in self.rows).items())),
            "scoreable_by_group": dict(sorted(Counter(r["group"] for r in self.scoreable).items())),
        }


def _require(cond: bool, where: str, what: str) -> None:
    if not cond:
        raise EvalInputError(f"{where}: {what}")


def _jsonl_rows(text: str) -> list:
    rows = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        where = f"line {n}"
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise EvalInputError(f"{where}: not valid JSON ({exc.msg})") from None
        _require(isinstance(obj, dict), where, "expected a JSON object")
        for key in ("id", "query", "group", "label_status"):
            _require(isinstance(obj.get(key), str) and obj[key].strip() != "", where, f"missing '{key}'")
        _require(isinstance(obj.get("scope"), list), where, "'scope' must be a list of project ids")
        _require(isinstance(obj.get("expected_files"), list), where, "'expected_files' must be a list")
        if obj["label_status"] in SCOREABLE:
            _require(bool(obj["scope"]), where, "a scoreable row needs a non-empty 'scope'")
            _require(bool(obj["expected_files"]), where, "a scoreable row needs 'expected_files'")
        rows.append({
            "id": obj["id"],
            "query": obj["query"],
            "group": obj["group"],
            "scope": [str(s) for s in obj["scope"]],
            "expected_files": [str(p) for p in obj["expected_files"]],
            "label_status": obj["label_status"],
        })
    return rows


def _legacy_rows(data) -> list:
    _require(isinstance(data, list), "legacy file", "expected a JSON list of questions")
    rows = []
    for i, q in enumerate(data):
        where = f"question {i}"
        _require(isinstance(q, dict) and bool(q.get("query")), where, "missing 'query'")
        _require(bool(q.get("expected_file")), where, "missing 'expected_file'")
        project = q.get("project")
        rows.append({
            "id": q.get("id") or f"legacy-{i + 1:03d}",
            "query": q["query"],
            "group": q.get("group") or "ungrouped",
            "scope": [project] if project else [],
            "expected_files": [q["expected_file"]],
            "label_status": "literal_match",
        })
    return rows


def load_labels(path) -> LabelSet:
    """Read a label file (JSONL, or the legacy JSON list). Raises EvalInputError."""
    p = Path(path)
    if not p.is_file():
        raise EvalInputError(f"label file not found: {p}")
    raw = p.read_bytes()
    text = raw.decode("utf-8-sig")
    stripped = text.lstrip()
    if p.suffix.lower() == ".json" or stripped.startswith("["):
        try:
            rows = _legacy_rows(json.loads(text))
        except json.JSONDecodeError as exc:
            raise EvalInputError(f"{p.name}: not valid JSON ({exc.msg})") from None
    else:
        rows = _jsonl_rows(text)
    ids = [r["id"] for r in rows]
    dupes = sorted(i for i, c in Counter(ids).items() if c > 1)
    _require(not dupes, p.name, f"duplicate ids: {', '.join(dupes[:5])}")
    # Hash the TEXT with line endings normalised: a Windows checkout with
    # autocrlf rewrites the bytes of an identical label file.
    digest = hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()
    return LabelSet(path=p, sha256=digest, rows=rows)


# --- Scoring -----------------------------------------------------------------


def norm(path: str) -> str:
    return (path or "").replace("\\", "/").strip().strip("/").lower()


def result_keys(project_id: str, file_path: str) -> set:
    """Every spelling a returned file can match: the path as stored, and the
    path qualified by its project (layouts and versions differ on which one the
    payload carries)."""
    path = norm(file_path)
    keys = {path}
    if project_id:
        keys.add(norm(f"{project_id}/{path}"))
    return keys


def score_row(row: dict, results: list) -> dict:
    """Score one query's results. ``results`` is [(project_id, file_path), ...]
    in the order the product returned them."""
    expected = {norm(p) for p in row["expected_files"]}
    matches = [bool(result_keys(pid, fp) & expected) for pid, fp in results]
    files: dict = {}  # (project, path) -> hit, in first-seen order
    for (pid, fp), hit in zip(results, matches):
        files.setdefault((pid, norm(fp)), hit)
    file_rank = next((i for i, hit in enumerate(list(files.values())[:10], 1) if hit), 0)
    return {
        "returned": len(results),
        "hit_at_3": any(matches[:3]),
        "hit_at_10": any(matches[:10]),
        "file_rank": file_rank,
    }


def evaluate(search: SearchFn, labels: LabelSet, top_k: int = 10) -> list:
    """Run every scoreable row. An exception is recorded and scored as a miss:
    from the caller's side a search that raised found nothing."""
    records = []
    for row in labels.scoreable:
        error = None
        try:
            results = list(search(row["query"], row["scope"], top_k))
        except Exception as exc:  # noqa: BLE001 — recorded, never silently dropped
            results, error = [], f"{type(exc).__name__}: {str(exc)[:200]}"
        rec = score_row(row, results)
        rec.update({
            "id": row["id"],
            "group": row["group"],
            "bucket": SCOREABLE[row["label_status"]],
            "error": error,
        })
        records.append(rec)
    return records


def _block(records: list) -> dict:
    n = len(records)
    if n == 0:
        return {"queries": 0, "hit_at_3": None, "hit_at_10": None,
                "mrr_at_10": None, "empty": 0, "errors": 0}
    return {
        "queries": n,
        "hit_at_3": round(sum(r["hit_at_3"] for r in records) / n, 4),
        "hit_at_10": round(sum(r["hit_at_10"] for r in records) / n, 4),
        "mrr_at_10": round(sum(1 / r["file_rank"] for r in records if r["file_rank"]) / n, 4),
        "empty": sum(1 for r in records if r["returned"] == 0),
        "errors": sum(1 for r in records if r["error"]),
    }


def summarize(records: list) -> dict:
    """{bucket: {group: block, ..., "ALL": block}} for objective, drafted, combined."""
    out = {}
    for bucket in BUCKETS:
        recs = [r for r in records if bucket == "combined" or r["bucket"] == bucket]
        groups = {g: _block([r for r in recs if r["group"] == g])
                  for g in sorted({r["group"] for r in recs})}
        groups[ALL] = _block(recs)
        out[bucket] = groups
    return out


def build_report(labels: LabelSet, target: dict, top_k: int, records: list) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "labels": labels.describe(),
        "target": target,
        "top_k": top_k,
        "metrics": summarize(records),
    }


# --- Gate --------------------------------------------------------------------


def compare(baseline: dict, current: dict, tolerance: float = 0.0,
            gate_bucket: str = "objective") -> tuple:
    """Return (regressions, lines). Raises EvalInputError when the two runs are
    not comparable — a delta between different label sets means nothing."""
    bl, cl = baseline.get("labels", {}), current.get("labels", {})
    if bl.get("sha256") != cl.get("sha256"):
        raise EvalInputError(
            f"label files differ (baseline {bl.get('file')} {str(bl.get('sha256'))[:12]}, "
            f"rows {bl.get('rows_scoreable')}; current {cl.get('file')} "
            f"{str(cl.get('sha256'))[:12]}, rows {cl.get('rows_scoreable')}); "
            f"re-record the baseline deliberately instead of comparing")
    if baseline.get("top_k") != current.get("top_k"):
        raise EvalInputError(
            f"top_k differs (baseline {baseline.get('top_k')}, current {current.get('top_k')})")
    base_gate = baseline.get("metrics", {}).get(gate_bucket, {})
    if not base_gate.get(ALL, {}).get("queries"):
        raise EvalInputError(f"the baseline has no '{gate_bucket}' rows to gate on")

    lines = [f"Delta vs baseline (gate: {gate_bucket} hit_at_10, tolerance {tolerance:g})",
             f"  baseline target: {_describe_target(baseline.get('target', {}))}"]
    regressions = []
    for bucket in BUCKETS:
        bgroups = baseline.get("metrics", {}).get(bucket, {})
        cgroups = current["metrics"].get(bucket, {})
        if not bgroups.get(ALL, {}).get("queries"):
            continue
        lines.append(f"  [{bucket}]")
        for group in sorted(set(bgroups) | set(cgroups), key=lambda g: (g == ALL, g)):
            b, c = bgroups.get(group), cgroups.get(group)
            if not b or not b.get("queries"):
                lines.append(f"    {group:14s} new group, not in the baseline")
                continue
            if not c or not c.get("queries"):
                lines.append(f"    {group:14s} MISSING from this run")
                if bucket == gate_bucket:
                    regressions.append(f"{bucket}/{group}: missing")
                continue
            d10 = c["hit_at_10"] - b["hit_at_10"]
            d3 = c["hit_at_3"] - b["hit_at_3"]
            dm = c["mrr_at_10"] - b["mrr_at_10"]
            de = c["empty"] - b["empty"]
            regressed = bucket == gate_bucket and d10 < -tolerance - 1e-9
            mark = "  REGRESSION" if regressed else ""
            lines.append(
                f"    {group:14s} hit@3 {c['hit_at_3']:.3f} ({d3:+.3f})  "
                f"hit@10 {c['hit_at_10']:.3f} ({d10:+.3f})  "
                f"mrr@10 {c['mrr_at_10']:.3f} ({dm:+.3f})  empty {c['empty']} ({de:+d}){mark}")
            if regressed:
                regressions.append(
                    f"{bucket}/{group}: hit_at_10 {b['hit_at_10']:.3f} -> {c['hit_at_10']:.3f}")
    return regressions, lines


# --- Output ------------------------------------------------------------------


def _describe_target(t: dict) -> str:
    keys = ("mode", "storage_backend", "collection_strategy", "retrieval_mode_setting",
            "embedding_model", "ragtools_version", "url")
    return ", ".join(f"{k}={t[k]}" for k in keys if t.get(k) not in (None, ""))


def _fmt(v) -> str:
    return "  -  " if v is None else f"{v:.3f}"


def format_report(report: dict) -> list:
    lab = report["labels"]
    lines = [
        "=" * 78,
        "RETRIEVAL EVALUATION",
        "=" * 78,
        f"labels : {lab['file']} sha256 {lab['sha256'][:12]}  rows {lab['rows_total']} total, "
        f"{lab['rows_scoreable']} scoreable",
        f"         by status: {json.dumps(lab['by_status'])}",
        f"target : {_describe_target(report['target'])}",
        f"top_k  : {report['top_k']}",
    ]
    for bucket in BUCKETS:
        groups = report["metrics"][bucket]
        if not groups[ALL]["queries"]:
            lines.append(f"\n[{bucket}] no rows")
            continue
        binding = "  (binding)" if bucket == "objective" else ""
        lines.append(f"\n[{bucket}]{binding}")
        lines.append(f"  {'group':14s} {'n':>4s}  {'hit@3':>6s} {'hit@10':>6s} {'mrr@10':>6s} {'empty':>5s} {'errors':>6s}")
        for group, b in sorted(groups.items(), key=lambda kv: (kv[0] == ALL, kv[0])):
            lines.append(
                f"  {group:14s} {b['queries']:4d}  {_fmt(b['hit_at_3']):>6s} {_fmt(b['hit_at_10']):>6s} "
                f"{_fmt(b['mrr_at_10']):>6s} {b['empty']:5d} {b['errors']:6d}")
    return lines


def format_verbose(labels: LabelSet, records: list) -> list:
    by_id = {r["id"]: r for r in labels.rows}
    lines = ["", "Per query (--verbose):"]
    for rec in records:
        mark = "ok  " if rec["hit_at_10"] else "MISS"
        lines.append(f"  {mark} {rec['id']} [{rec['group']}/{rec['bucket']}] returned={rec['returned']} "
                     f"file_rank={rec['file_rank']} :: {by_id[rec['id']]['query']}")
        if rec["error"]:
            lines.append(f"       error: {rec['error']}")
    return lines


# --- Targets -----------------------------------------------------------------


def owner_search_fn(owner) -> SearchFn:
    """The in-process target: ``QdrantOwner.search``, the call ``/api/search``
    makes. Scope goes in as ``project_ids`` exactly as the service passes it."""
    def search(query: str, scope: list, top_k: int) -> list:
        results = owner.search(query, project_ids=list(scope), top_k=top_k)
        return [(r.project_id, r.file_path) for r in results]
    return search


def owner_target(settings, mode: str) -> dict:
    from ragtools import __version__
    return {
        "mode": mode,
        "storage_backend": getattr(settings, "storage_backend", None),
        "collection_strategy": getattr(settings, "collection_strategy", None),
        "retrieval_mode_setting": getattr(settings, "retrieval_mode", None),
        "embedding_model": getattr(settings, "embedding_model", None),
        "ragtools_version": __version__,
    }


def service_search_fn(base_url: str, timeout: float = 120.0) -> SearchFn:
    """The running service: ``GET /api/search?structured=true`` only."""
    base = base_url.rstrip("/")

    def search(query: str, scope: list, top_k: int) -> list:
        params = [("query", query), ("top_k", str(top_k)), ("structured", "true")]
        params += [("projects", p) for p in scope]
        req = urllib.request.Request(f"{base}/api/search?{urllib.parse.urlencode(params)}",
                                     method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.load(resp)
        return [(r.get("project_id", ""), r.get("file_path", "")) for r in data.get("results", [])]
    return search


def service_target(base_url: str) -> dict:
    req = urllib.request.Request(f"{base_url.rstrip('/')}/health", method="GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            health = json.load(resp)
    except Exception as exc:  # noqa: BLE001
        raise EvalInputError(f"service at {base_url} did not answer /health: {exc}") from None
    storage = health.get("storage") if isinstance(health.get("storage"), dict) else {}
    return {
        "mode": "service",
        "url": base_url,
        "ragtools_version": health.get("version"),
        "storage_backend": storage.get("backend") or health.get("storage_backend"),
        "collection_strategy": storage.get("collection_strategy") or health.get("collection_strategy"),
        "retrieval_mode_setting": health.get("retrieval_mode"),
        "embedding_model": health.get("embedding_model"),
    }


def _production_dirs() -> list:
    dirs = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        dirs.append(Path(local) / "RAGTools")
    try:
        from ragtools.config import _get_app_dir  # the packaged app dir, per platform
        app = _get_app_dir()
        if app:
            dirs.append(Path(app))
    except Exception:  # noqa: BLE001 — the env-derived path is still checked
        pass
    return [d.resolve() for d in dirs]


def check_not_production(data_dir: Path, storage_url: str | None) -> None:
    """Refuse the live installation. An evaluation reads a copy or an isolated
    engine; it never opens the canonical store or its engine's ports."""
    resolved = data_dir.resolve()
    for prod in _production_dirs():
        if resolved == prod or prod in resolved.parents:
            raise EvalInputError(
                f"{resolved} is inside the live installation ({prod}); copy it and "
                f"evaluate the copy")
    if storage_url:
        port = urllib.parse.urlparse(storage_url).port
        if port in PRODUCTION_ENGINE_PORTS:
            raise EvalInputError(
                f"{storage_url} is the canonical managed engine's port; start an "
                f"isolated engine on other ports")


def installation_owner(config: Path, data_dir: Path, storage_url: str | None):
    """A QdrantOwner over an installation copy. Init kwargs outrank env vars and
    the TOML, so a stray RAG_* variable cannot redirect it."""
    if not config.is_file():
        raise EvalInputError(f"config file not found: {config}")
    if not data_dir.is_dir():
        raise EvalInputError(f"data directory not found: {data_dir}")
    check_not_production(data_dir, storage_url)
    os.environ["RAG_CONFIG_PATH"] = str(config.resolve())

    from ragtools.config import Settings
    from ragtools.service.owner import QdrantOwner

    overrides: dict = {
        "data_dir": str(data_dir),
        "qdrant_path": str(data_dir / "qdrant"),
        "state_db": str(data_dir / "index_state.db"),
    }
    if storage_url:
        overrides.update(storage_backend="external", storage_url=storage_url)
    settings = Settings(**overrides)
    if settings.storage_backend == "managed":
        raise EvalInputError(
            "this config uses the managed engine; pass --storage-url for an isolated "
            "engine serving a copy of its storage")
    return QdrantOwner(settings=settings), settings


# --- Synthetic corpus --------------------------------------------------------


FILE_MARK = "=== FILE: "


def parse_corpus(path: Path = SYNTHETIC_CORPUS) -> dict:
    """{project_id: {relative_path: text}} from the bundle's ``=== FILE: p/rel ===``
    sections. One file instead of a directory: a new folder under
    tests/fixtures would become an extra project for every test that scans it."""
    files: dict = {}
    current = None
    buf: list = []

    def flush():
        if current is not None:
            pid, rel = current
            files.setdefault(pid, {})[rel] = "\n".join(buf).strip("\n") + "\n"

    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith(FILE_MARK) and line.rstrip().endswith("==="):
            flush()
            ref = line[len(FILE_MARK):].rstrip().rstrip("=").strip()
            pid, _, rel = ref.partition("/")
            if not pid or not rel:
                raise EvalInputError(f"corpus: bad file marker {line!r}")
            current, buf = (pid, rel), []
        elif current is not None:
            buf.append(line)
    flush()
    return files


def materialize_corpus(root: Path, corpus: dict | None = None) -> dict:
    """Write the corpus under ``root``; return {project_id: project_dir}."""
    corpus = corpus or parse_corpus()
    dirs = {}
    for pid, members in corpus.items():
        pdir = root / pid
        for rel, text in members.items():
            target = pdir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
        dirs[pid] = pdir
    return dirs


def synthetic_owner(workdir: Path, layout: str):
    """Index the synthetic corpus into an in-memory engine through the product's
    own indexer, under ``layout``. Returns (owner, settings)."""
    from ragtools.config import ProjectConfig, Settings
    from ragtools.service.owner import QdrantOwner

    dirs = materialize_corpus(workdir / "corpus")
    data_dir = workdir / f"data-{layout}"
    data_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings(
        content_root=str(workdir / "corpus"),
        data_dir=str(data_dir),
        qdrant_path=str(data_dir / "qdrant"),
        state_db=str(data_dir / "index_state.db"),
        storage_backend="embedded",
        collection_strategy=layout,
        projects=[ProjectConfig(id=pid, path=str(p), mode="general")
                  for pid, p in sorted(dirs.items())],
    )
    owner = QdrantOwner(settings=settings, client=Settings.get_memory_client())
    stats = owner.run_full_index()
    if isinstance(stats, dict) and stats.get("busy"):
        raise EvalInputError("the synthetic index run was skipped (index busy)")
    return owner, settings


# --- CLI ---------------------------------------------------------------------


def run(args) -> int:
    labels_path = Path(args.labels) if args.labels else (SYNTHETIC_LABELS if args.synthetic else None)
    if labels_path is None:
        raise EvalInputError("--labels is required (except with --synthetic)")
    labels = load_labels(labels_path)
    if not labels.scoreable:
        raise EvalInputError(f"{labels.path.name} has no scoreable rows")
    if args.top_k < 1:
        raise EvalInputError("--top-k must be at least 1")

    workdir = owner = None
    try:
        if args.synthetic:
            workdir = Path(tempfile.mkdtemp(prefix="rag-eval-"))
            owner, settings = synthetic_owner(workdir, args.layout)
            search, target = owner_search_fn(owner), owner_target(settings, "synthetic_in_memory")
        elif args.service_url:
            target = service_target(args.service_url)
            search = service_search_fn(args.service_url)
        else:
            if not (args.config and args.data_dir):
                raise EvalInputError(
                    "choose a target: --synthetic, --service-url URL, or --config FILE "
                    "with --data-dir DIR (an installation copy)")
            owner, settings = installation_owner(Path(args.config), Path(args.data_dir),
                                                 args.storage_url)
            search, target = owner_search_fn(owner), owner_target(settings, "in_process")

        records = evaluate(search, labels, top_k=args.top_k)
    finally:
        if owner is not None:
            owner.close()  # SQLite handles; Windows cannot delete an open .db
        if workdir is not None:
            shutil.rmtree(workdir, ignore_errors=True)

    if records and all(r["error"] for r in records):
        first = records[0]["error"]
        raise EvalInputError(f"every query failed; the target is not answering ({first})")

    report = build_report(labels, target, args.top_k, records)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print("\n".join(format_report(report)))
        if args.verbose:
            print("\n".join(format_verbose(labels, records)))

    if args.save_baseline:
        Path(args.save_baseline).write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8", newline="\n")
        print(f"\nbaseline written: {args.save_baseline}", file=sys.stderr if args.json else sys.stdout)

    if args.compare:
        baseline = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        regressions, lines = compare(baseline, report, args.tolerance, args.gate_bucket)
        out = sys.stderr if args.json else sys.stdout
        print("\n" + "\n".join(lines), file=out)
        if regressions:
            print("\nGATE: FAIL - " + "; ".join(regressions), file=out)
            return 1
        print("\nGATE: PASS", file=out)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Evaluate retrieval quality through the product's own search path.")
    p.add_argument("--labels", "--questions", dest="labels",
                   help="label file (.jsonl, or the legacy .json list); --questions is "
                        "the old name, kept because the docs still use it")
    tgt = p.add_argument_group("target (exactly one)")
    tgt.add_argument("--synthetic", action="store_true",
                     help="index the frozen synthetic corpus in memory and evaluate it")
    tgt.add_argument("--layout", choices=("shared", "per_project"), default="per_project",
                     help="collection layout for --synthetic (default per_project)")
    tgt.add_argument("--config", help="config.toml of an installation copy")
    tgt.add_argument("--data-dir", help="data directory of an installation copy")
    tgt.add_argument("--storage-url", help="isolated engine serving that copy (external mode)")
    tgt.add_argument("--service-url", help="a running service; read-only GET requests")
    p.add_argument("--top-k", type=int, default=10, help="results requested per query (default 10)")
    p.add_argument("--save-baseline", metavar="FILE", help="write the report as JSON")
    p.add_argument("--compare", metavar="FILE", help="compare with a saved baseline and gate")
    p.add_argument("--tolerance", type=float, default=0.0,
                   help="allowed drop in a group's hit_at_10 before the gate fails (default 0)")
    p.add_argument("--gate-bucket", choices=BUCKETS, default="objective",
                   help="which labels gate (default objective: only those are binding)")
    p.add_argument("--json", action="store_true", help="print the report as JSON")
    p.add_argument("--verbose", action="store_true", help="also print per-query lines WITH query text")
    return p


def main(argv: Iterable[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:  # Arabic query text must not crash a cp1252 console
            stream.reconfigure(errors="backslashreplace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    targets = sum([bool(args.synthetic), bool(args.service_url),
                   bool(args.config or args.data_dir or args.storage_url)])
    if targets != 1:
        print("error: choose exactly one target: --synthetic, --service-url, or "
              "--config/--data-dir", file=sys.stderr)
        return 2
    try:
        return run(args)
    except EvalInputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
