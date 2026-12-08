"""Ship the embedding model ONCE, in the layout the loader reads.

Why the 3.5.3 bundle carried the same 86 MB weights seven times (measured on the
installed bundle, 2026-12-08):

* ``rag.spec`` added ``build/model_cache`` as PyInstaller data, so it landed in
  ``_internal/model_cache`` — a path nothing reads (``encoder.packaged_model_cache``
  looks beside the executable). ``scripts/build.py`` ALSO copies it to
  ``dist/rag/model_cache``, the path that is read. Two caches.
* Each cache held the weights up to three times: the snapshot file, its blob
  under ``models--…/blobs``, and Hugging Face's shared-blob copy under
  ``blobs/78/…``. On Windows the hub cannot symlink, so each is a full copy, and
  ``shutil.copytree`` dereferences symlinks on the other platforms anyway.
* The CI build cache (fixed key) kept the previous revision's snapshot beside
  the current one, and ``[InstallDelete]`` never touched ``{app}\\model_cache``,
  so an upgraded install also kept the snapshot of an older release.

This script fixes the first three at build time. ``installer.iss`` fixes the
last on upgrade.

  python scripts/slim_model_cache.py --source build/model_cache \\
      --dest dist/rag/model_cache --runtime torch      # or: --runtime onnx
  python scripts/slim_model_cache.py --check dist/rag  # exactly one weights file

The rebuilt cache holds, per model, ``refs/main`` and the ONE snapshot it names,
as real files: exactly what ``local_files_only`` loading reads. ``--runtime``
picks which weights that snapshot carries — ``model.safetensors`` for torch,
``onnx/model.onnx`` for onnx — never both.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

#: Torch-side weight files a Hugging Face snapshot may carry.
_TORCH_WEIGHTS = {"model.safetensors", "pytorch_model.bin"}
#: Never shipped by either runtime.
_FOREIGN_WEIGHTS = {"tf_model.h5", "flax_model.msgpack", "rust_model.ot"}
_FOREIGN_DIRS = {"openvino"}
_ONNX_GRAPH = "onnx/model.onnx"

#: What a model cache directory is allowed to contain before it is replaced.
#: Anything else means --dest is not what it claims to be, and nothing is deleted.
_CACHE_ENTRIES = {"blobs", ".locks", "CACHEDIR.TAG", "version.txt", ".no_exist"}

#: A file at least this large inside a model cache is model weights.
WEIGHTS_MIN_BYTES = 20 * 1024 * 1024


class SlimError(RuntimeError):
    pass


def _snapshot(repo: Path) -> tuple[str, Path]:
    ref = repo / "refs" / "main"
    snapshots = repo / "snapshots"
    if ref.is_file():
        revision = ref.read_text(encoding="utf-8").strip()
        snap = snapshots / revision
        if not snap.is_dir():
            raise SlimError(f"{ref} names {revision}, which has no snapshot")
        return revision, snap
    found = [p for p in snapshots.iterdir() if p.is_dir()] if snapshots.is_dir() else []
    if len(found) != 1:
        raise SlimError(
            f"{repo} has no refs/main and {len(found)} snapshots; refusing to guess "
            "which revision the product uses")
    return found[0].name, found[0]


def _wanted(rel: str, runtime: str) -> bool:
    parts = rel.split("/")
    name = parts[-1]
    if parts[0] in _FOREIGN_DIRS or name in _FOREIGN_WEIGHTS:
        return False
    if runtime == "torch":
        return parts[0] != "onnx"
    # onnx: the one graph the pipeline reads, and no torch weights
    if parts[0] == "onnx":
        return rel == _ONNX_GRAPH
    return name not in _TORCH_WEIGHTS


def build_slim_cache(source: Path, out: Path, runtime: str) -> list[Path]:
    """Write a one-snapshot-per-model cache of ``source`` into ``out`` (new dir)."""
    repos = sorted(p for p in source.glob("models--*") if p.is_dir())
    if not repos:
        raise SlimError(f"{source} holds no model (no models--* directory)")
    written: list[Path] = []
    for repo in repos:
        revision, snap = _snapshot(repo)
        target_repo = out / repo.name
        (target_repo / "refs").mkdir(parents=True)
        (target_repo / "refs" / "main").write_text(revision, encoding="utf-8")
        target_snap = target_repo / "snapshots" / revision
        for dirpath, _dirnames, filenames in os.walk(snap, followlinks=True):
            for filename in filenames:
                src = Path(dirpath) / filename
                rel = src.relative_to(snap).as_posix()
                if not _wanted(rel, runtime):
                    continue
                dst = target_snap / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src.resolve(), dst)          # a real file, never a link
                written.append(dst)
        if runtime == "torch":
            # Empty markers of files the Hub does not have, so an offline load
            # does not have to wonder about them. Bytes: zero.
            markers = repo / ".no_exist" / revision
            if markers.is_dir():
                for dirpath, _d, filenames in os.walk(markers):
                    for filename in filenames:
                        rel = (Path(dirpath) / filename).relative_to(markers)
                        dst = target_repo / ".no_exist" / revision / rel
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        dst.write_bytes(b"")
        has = {p.relative_to(target_snap).as_posix() for p in written
               if target_snap in p.parents}
        needed = _ONNX_GRAPH if runtime == "onnx" else None
        if needed and needed not in has:
            raise SlimError(f"{snap} has no {needed}; run scripts/fetch_onnx_model.py first")
        if runtime == "torch" and not (has & _TORCH_WEIGHTS):
            raise SlimError(f"{snap} has no torch weights ({', '.join(sorted(_TORCH_WEIGHTS))})")
    return written


def _assert_replaceable(dest: Path, source: Path) -> None:
    if not dest.exists():
        return
    if dest.resolve() == source.resolve() or dest.resolve() in source.resolve().parents:
        raise SlimError(f"--dest {dest} would delete --source {source}")
    unexpected = [p.name for p in dest.iterdir()
                  if not (p.name.startswith("models--") or p.name in _CACHE_ENTRIES)]
    if unexpected:
        raise SlimError(
            f"{dest} contains {unexpected}, which no model cache writes; refusing to "
            "replace a directory this script cannot prove is a model cache")


def slim(source: Path, dest: Path, runtime: str) -> None:
    _assert_replaceable(dest, source)
    staging = dest.with_name(dest.name + ".slim-staging")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        written = build_slim_cache(source, staging, runtime)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    if dest.exists():
        shutil.rmtree(dest)
    staging.rename(dest)
    total = sum(p.stat().st_size for p in dest.rglob("*") if p.is_file())
    print(f"{dest}: {len(written)} files, {total / 1e6:.1f} MB, runtime={runtime}")


def weights_files(bundle: Path) -> list[Path]:
    """Every model-weights-sized file inside any ``model_cache`` under ``bundle``."""
    found = []
    for cache in [p for p in bundle.rglob("model_cache") if p.is_dir()]:
        for p in cache.rglob("*"):
            if p.is_file() and p.stat().st_size >= WEIGHTS_MIN_BYTES:
                found.append(p)
    return sorted(found)


def check(bundle: Path) -> int:
    caches = sorted(p for p in bundle.rglob("model_cache") if p.is_dir())
    files = weights_files(bundle)
    for p in files:
        print(f"  {p.stat().st_size:>12,}  {p.relative_to(bundle)}")
    problems = []
    if caches != [bundle / "model_cache"]:
        problems.append(f"expected one model cache at {bundle / 'model_cache'}, found "
                        f"{[str(c.relative_to(bundle)) for c in caches]}")
    if len(files) != 1:
        problems.append(f"expected exactly one model-weights file, found {len(files)}")
    for line in problems:
        print(f"FAIL: {line}")
    if not problems:
        print("OK: one model cache, one weights file")
    return 1 if problems else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Ship the embedding model once.")
    p.add_argument("--source", type=Path)
    p.add_argument("--dest", type=Path)
    p.add_argument("--runtime", choices=("torch", "onnx"), default="torch")
    p.add_argument("--check", type=Path, metavar="BUNDLE",
                   help="verify a built bundle holds exactly one weights file")
    args = p.parse_args(argv)
    try:
        if args.check:
            return check(args.check)
        if not (args.source and args.dest):
            p.error("--source and --dest are required unless --check is given")
        slim(args.source, args.dest, args.runtime)
        return 0
    except SlimError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
