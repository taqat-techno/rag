"""Parity of the ONNX runtime against the torch runtime, on real chunks.

The two runtimes cannot share a virtual environment in a torch-free check, so
each step runs in whichever interpreter has its runtime, and talks through
files:

  # 1. Texts: the PRODUCT chunker, read-only, over real folders (any interpreter)
  python scripts/onnx_parity.py collect --root docs --root src --out texts.json

  # 2. Vectors, once per runtime (torch venv, then the torch-free venv)
  python scripts/onnx_parity.py encode --runtime torch --texts texts.json \\
      --cache build/model_cache --out torch.npz
  python scripts/onnx_parity.py encode --runtime onnx  --texts texts.json \\
      --cache build/model_cache --out onnx.npz

  # 3. Cold start + peak memory, a FRESH process per run (repeat to see warm OS cache)
  python scripts/onnx_parity.py measure --runtime onnx --texts texts.json --cache build/model_cache

  # 4. The comparison (any interpreter with numpy)
  python scripts/onnx_parity.py compare torch.npz onnx.npz --json parity.json

What ``compare`` reports, and why each number is there:

* per-chunk cosine between the two runtimes' vectors of the SAME text — mean,
  min, percentiles. The lead's gate is mean >= 0.999.
* top-10 neighbour overlap for each query, torch-vs-torch against onnx-vs-onnx:
  "would a fresh ONNX index answer like a fresh torch index".
* top-10 overlap for an ONNX QUERY against TORCH chunk vectors: "would an ONNX
  service answer correctly from a collection torch built". That is the case an
  upgraded install hits if it switches runtime without re-indexing, and the
  number any rule allowing it must rest on.

Queries are synthetic — headings and symbol names drawn from the same chunks —
so the script and its inputs are safe for a public repository. Nothing here
writes outside the paths given on the command line.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path


def _chunk_texts(roots: list[Path]) -> tuple[list[str], list[str]]:
    from ragtools.chunking.dispatch import chunk_file

    skip_dirs = {".git", "__pycache__", ".venv", "node_modules", "build", "dist"}
    texts, queries = [], []
    for root in roots:
        for path in sorted(root.rglob("*")):
            if not path.is_file() or any(p in skip_dirs for p in path.parts):
                continue
            try:
                chunks = chunk_file(path, root.name, path.relative_to(root).as_posix())
            except Exception as exc:  # noqa: BLE001 — a file the chunker rejects is skipped, and said so
                print(f"skip {path}: {type(exc).__name__}: {exc}", file=sys.stderr)
                continue
            for c in chunks:
                texts.append(c.text)
                for name in (c.function_name, c.class_name):
                    if name:
                        queries.append(f"where is {name} implemented")
                if c.headings:
                    queries.append(f"how does {c.headings[-1]} work")
    return texts, queries


def cmd_collect(args) -> int:
    texts, queries = _chunk_texts([Path(r) for r in args.root])
    unique_q = sorted(set(q for q in queries if 8 <= len(q) <= 120),
                      key=lambda q: hashlib.sha256(q.encode()).hexdigest())
    queries = unique_q[: args.queries]
    Path(args.out).write_text(json.dumps({"chunks": texts, "queries": queries}), encoding="utf-8")
    print(f"{len(texts)} chunks, {len(queries)} queries -> {args.out}")
    return 0


def _encoder(runtime: str, cache: str | None):
    if cache:
        os.environ["SENTENCE_TRANSFORMERS_HOME"] = str(Path(cache).resolve())
    os.environ.setdefault("RAG_EMBEDDING_OFFLINE_ONLY", "1")
    from ragtools.embedding.encoder import Encoder

    return Encoder("all-MiniLM-L6-v2", backend=runtime)


def cmd_encode(args) -> int:
    import numpy as np

    data = json.loads(Path(args.texts).read_text(encoding="utf-8"))
    enc = _encoder(args.runtime, args.cache)
    t = time.perf_counter()
    chunks = enc.encode_batch(data["chunks"], batch_size=64)
    queries = np.stack([enc.encode_query(q) for q in data["queries"]])
    np.savez(args.out, chunks=chunks, queries=queries,
             runtime=args.runtime, seconds=time.perf_counter() - t)
    print(f"{args.runtime}: {chunks.shape} chunks, {queries.shape} queries in "
          f"{time.perf_counter() - t:.1f}s -> {args.out}")
    return 0


def _peak_memory_mb() -> float | None:
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class _Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t)]

        counters = _Counters()
        counters.cb = ctypes.sizeof(counters)
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi = ctypes.WinDLL("psapi")
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        if not psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(),
                                          ctypes.byref(counters), counters.cb):
            return None
        peak = counters.PeakWorkingSetSize
    else:
        import resource
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak = rss if sys.platform == "darwin" else rss * 1024
    return peak / 1e6


def cmd_measure(args) -> int:
    t0 = time.perf_counter()
    data = json.loads(Path(args.texts).read_text(encoding="utf-8"))
    sample = data["chunks"][:100]
    enc = _encoder(args.runtime, args.cache)
    t1 = time.perf_counter()
    enc.encode_batch(sample, batch_size=64)
    t2 = time.perf_counter()
    loaded = sorted(m for m in ("torch", "transformers", "sentence_transformers", "onnxruntime")
                    if m in sys.modules)
    print(json.dumps({
        "runtime": args.runtime,
        "construct_s": round(t1 - t0, 3),      # imports + model load
        "encode_100_s": round(t2 - t1, 3),
        "total_s": round(t2 - t0, 3),
        "peak_mb": round(_peak_memory_mb() or 0, 1),
        "modules_loaded": loaded,
    }))
    return 0


def _topk(q, c, k=10):
    import numpy as np

    scores = q @ c.T
    return np.argsort(-scores, axis=1)[:, :k]


def _overlap(a, b) -> list[float]:
    return [len(set(x) & set(y)) / len(x) for x, y in zip(a.tolist(), b.tolist())]


def cmd_compare(args) -> int:
    import numpy as np

    a, b = np.load(args.a), np.load(args.b)
    ca, cb = a["chunks"].astype(np.float64), b["chunks"].astype(np.float64)
    qa, qb = a["queries"].astype(np.float64), b["queries"].astype(np.float64)
    cos = (ca * cb).sum(1) / (np.linalg.norm(ca, axis=1) * np.linalg.norm(cb, axis=1))
    qcos = (qa * qb).sum(1) / (np.linalg.norm(qa, axis=1) * np.linalg.norm(qb, axis=1))
    fresh = _overlap(_topk(qa, ca), _topk(qb, cb))
    cross = _overlap(_topk(qa, ca), _topk(qb, ca))   # b-runtime query, a-runtime index

    def stats(x):
        x = np.asarray(x)
        return {"n": int(x.size), "mean": float(x.mean()), "min": float(x.min()),
                "p01": float(np.percentile(x, 1)), "p50": float(np.percentile(x, 50))}

    report = {
        "a": str(a["runtime"]), "b": str(b["runtime"]),
        "chunk_cosine": stats(cos),
        "query_cosine": stats(qcos),
        "top10_overlap_fresh_index": stats(fresh),
        "top10_overlap_b_query_on_a_index": stats(cross),
        "queries_with_identical_top10_fresh": int(sum(1 for o in fresh if o == 1.0)),
        "queries_with_identical_top10_cross": int(sum(1 for o in cross if o == 1.0)),
        "encode_seconds": {str(a["runtime"]): float(a["seconds"]), str(b["runtime"]): float(b["seconds"])},
    }
    text = json.dumps(report, indent=2)
    print(text)
    if args.json:
        Path(args.json).write_text(text, encoding="utf-8")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="ONNX vs torch runtime parity on real chunks.")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("collect")
    c.add_argument("--root", action="append", required=True)
    c.add_argument("--queries", type=int, default=200)
    c.add_argument("--out", required=True)
    c.set_defaults(fn=cmd_collect)

    for name, fn in (("encode", cmd_encode), ("measure", cmd_measure)):
        e = sub.add_parser(name)
        e.add_argument("--runtime", choices=("torch", "onnx"), required=True)
        e.add_argument("--texts", required=True)
        e.add_argument("--cache", default=None)
        if name == "encode":
            e.add_argument("--out", required=True)
        e.set_defaults(fn=fn)

    m = sub.add_parser("compare")
    m.add_argument("a")
    m.add_argument("b")
    m.add_argument("--json", default=None)
    m.set_defaults(fn=cmd_compare)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
