"""Put the ONNX graph of the embedding model into a build's model cache.

BUILD time only. The service never downloads it: ``encoder_backend = "onnx"``
reads ``<snapshot>/onnx/model.onnx`` from the local or packaged cache and fails
with ``ModelUnavailable`` when it is absent (``embedding/onnx_encoder.py``).

The graph comes from the model's own Hub repository, at the SAME revision the
cache's ``refs/main`` already names — so the ONNX weights and the safetensors
weights the torch runtime reads are one model release, not two. The Hub file is
the export the model's maintainers publish (``onnx/model.onnx``); this project's
parity report measured it against the torch runtime before anyone relied on it
(``scripts/onnx_parity.py``).

Usage:
  python scripts/fetch_onnx_model.py build/model_cache
  python scripts/fetch_onnx_model.py build/model_cache --model all-MiniLM-L6-v2

With no snapshot in the cache yet, the tokenizer and configuration files are
fetched too (no PyTorch needed), so an ONNX build never has to import
``sentence_transformers`` to obtain its model.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ONNX_FILE = "onnx/model.onnx"

#: What the ONNX pipeline reads besides the graph. ``model.safetensors`` is
#: deliberately absent: an ONNX build does not ship the torch weights.
PIPELINE_FILES = (
    "config.json",
    "config_sentence_transformers.json",
    "modules.json",
    "sentence_bert_config.json",
    "special_tokens_map.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "vocab.txt",
    "1_Pooling/config.json",
)


def _repo(model: str) -> str:
    return model if "/" in model else f"sentence-transformers/{model}"


def _current_revision(cache: Path, repo: str) -> str | None:
    ref = cache / ("models--" + repo.replace("/", "--")) / "refs" / "main"
    return ref.read_text(encoding="utf-8").strip() if ref.is_file() else None


def fetch(cache: Path, model: str) -> Path:
    from huggingface_hub import hf_hub_download

    repo = _repo(model)
    cache.mkdir(parents=True, exist_ok=True)
    revision = _current_revision(cache, repo)
    if revision is None:
        # Pin the revision BEFORE fetching anything, so every file comes from one
        # commit even if the repository moves mid-build.
        from huggingface_hub import HfApi

        revision = str(HfApi().model_info(repo).sha)
        print(f"no snapshot in {cache}; pinning {repo}@{revision}")
        for name in PIPELINE_FILES:
            hf_hub_download(repo, name, revision=revision, cache_dir=str(cache))
        ref = cache / ("models--" + repo.replace("/", "--")) / "refs" / "main"
        ref.parent.mkdir(parents=True, exist_ok=True)
        ref.write_text(revision, encoding="utf-8")
    else:
        print(f"cache already holds {repo}@{revision}; adding the ONNX graph at that revision")

    path = Path(hf_hub_download(repo, ONNX_FILE, revision=revision, cache_dir=str(cache)))
    print(f"ONNX graph: {path} ({path.stat().st_size / 1e6:.1f} MB)")
    return path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Put the ONNX graph of the embedding model into a build cache.")
    parser.add_argument("cache", type=Path, help="the build's model cache (build/model_cache)")
    parser.add_argument("--model", default="all-MiniLM-L6-v2")
    args = parser.parse_args(argv)
    fetch(args.cache, args.model)
    return 0


if __name__ == "__main__":
    sys.exit(main())
