"""ONNX Runtime embedding backend — the same model, no PyTorch.

Selected by ``encoder_backend = "onnx"`` (see :class:`ragtools.embedding.encoder.Encoder`).
Imports only ``onnxruntime``, ``tokenizers`` and ``numpy``: nothing here, and
nothing it imports, pulls in ``torch``, ``transformers`` or
``sentence_transformers``. ``tests/test_onnx_encoder.py`` proves that in a
subprocess.

**It replicates the Sentence Transformers pipeline, step for step**, reading
every parameter from the model's own files instead of assuming it:

1. ``str(text).strip()`` — Sentence Transformers strips each input before
   tokenising (``models.Transformer.tokenize``).
2. Tokenise with ``tokenizer.json``, truncating at ``max_seq_length`` from
   ``sentence_bert_config.json`` (256 for ``all-MiniLM-L6-v2``) and padding to
   the longest text in the batch.
3. Run ``onnx/model.onnx`` to the token embeddings (``last_hidden_state``).
4. Pool as ``1_Pooling/config.json`` says. Only mean pooling is implemented;
   any other configuration is REFUSED rather than approximated.
5. L2-normalise (``torch.nn.functional.normalize``: ``v / max(||v||, 1e-12)``).

The previous version of this module wrapped ``fastembed``. Its measured parity
against the torch runtime (W5-A spike) was mean cosine 0.9939, **min 0.9087**:
not a runtime difference but a pipeline difference — that package truncates at
its own length, not at the model's 256. Replicating the pipeline is the fix.

**The model file is never fetched here.** It must already be in the local or
packaged cache, under the snapshot the cache's ``refs/main`` names, at
``onnx/model.onnx``. The build puts it there (``scripts/fetch_onnx_model.py``);
a missing file raises :class:`~ragtools.embedding.encoder.ModelUnavailable`
naming what was searched. Offline is the product's contract (see
``encoder.load_model``).
"""

from __future__ import annotations

import json
import os
import threading
from collections import OrderedDict
from pathlib import Path

import numpy as np

from ragtools.embedding.backend import RUNTIME_ONNX, ModelMetadata

_QUERY_CACHE_SIZE = 128

#: The bare id Settings uses, and the Hub namespace the cache stores it under.
DEFAULT_ONNX_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
_DEFAULT_NAMESPACE = "sentence-transformers"

#: Relative path of the ONNX graph inside a model snapshot. The same path the
#: model's Hub repository publishes it under, and the one Sentence Transformers'
#: own ONNX backend reads.
ONNX_FILE = "onnx/model.onnx"

_BACKEND_LABEL = "onnxruntime"


class OnnxModelFilesMissing(FileNotFoundError):
    """A file the ONNX pipeline needs is not in the snapshot it was pointed at."""

    searched: list = []


def repo_id(model_name: str) -> str:
    """``all-MiniLM-L6-v2`` -> ``sentence-transformers/all-MiniLM-L6-v2``.

    The same rule Sentence Transformers applies to a bare name.
    """
    return model_name if "/" in model_name else f"{_DEFAULT_NAMESPACE}/{model_name}"


def _cache_roots(cache_dir) -> list[Path]:
    """Where a Hugging Face cache might be, in the order the torch path searches."""
    roots: list[Path] = []
    if cache_dir is not None:
        roots.append(Path(cache_dir))
    else:
        for var in ("SENTENCE_TRANSFORMERS_HOME", "HF_HUB_CACHE"):
            raw = (os.environ.get(var) or "").strip()
            if raw:
                roots.append(Path(raw))
        raw = (os.environ.get("HF_HOME") or "").strip()
        if raw:
            roots.append(Path(raw) / "hub")
        roots.append(Path.home() / ".cache" / "huggingface" / "hub")
    return roots


def find_snapshot(model_name: str, cache_dir=None) -> tuple[Path | None, list[Path]]:
    """The snapshot directory the cache's ``refs/main`` names, and what was searched.

    Never a guess between revisions: with no ``refs/main`` the snapshot is used
    only when it is the ONLY one. Two revisions and no ref is ambiguous, and an
    ambiguous model is not a model this function will pick.
    """
    folder = "models--" + repo_id(model_name).replace("/", "--")
    searched: list[Path] = []
    for root in _cache_roots(cache_dir):
        repo = root / folder
        searched.append(repo)
        snapshots = repo / "snapshots"
        if not snapshots.is_dir():
            continue
        ref = repo / "refs" / "main"
        if ref.is_file():
            revision = ref.read_text(encoding="utf-8").strip()
            candidate = snapshots / revision
            if candidate.is_dir():
                return candidate, searched
            continue
        revisions = [p for p in snapshots.iterdir() if p.is_dir()]
        if len(revisions) == 1:
            return revisions[0], searched
    return None, searched


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class OnnxEncoder:
    """Encoder backed by ONNX Runtime, for one model snapshot on disk.

    Satisfies :class:`~ragtools.embedding.backend.EmbeddingBackend`.
    """

    def __init__(self, model_name: str = DEFAULT_ONNX_MODEL, *,
                 cache_dir=None, model_dir=None, threads: int | None = None):
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ImportError as exc:
            raise ImportError(
                "The ONNX embedding backend needs 'onnxruntime' and 'tokenizers' "
                "(both declared dependencies of ragtools). It does NOT need "
                "PyTorch. Reinstall ragtools, or set encoder_backend = \"torch\"."
            ) from exc

        self.model_name = model_name
        if model_dir is not None:
            snapshot, searched = Path(model_dir), [Path(model_dir)]
        else:
            snapshot, searched = find_snapshot(model_name, cache_dir)
        self.searched = searched
        if snapshot is None:
            missing = OnnxModelFilesMissing(
                f"no snapshot of {repo_id(model_name)!r} in "
                f"{', '.join(str(s) for s in searched) or 'any cache'}")
            missing.searched = searched
            raise missing
        self.snapshot = snapshot

        onnx_path = snapshot / ONNX_FILE
        required = [onnx_path, snapshot / "tokenizer.json",
                    snapshot / "sentence_bert_config.json",
                    snapshot / "1_Pooling" / "config.json",
                    snapshot / "modules.json"]
        missing = [str(p) for p in required if not p.is_file()]
        if missing:
            raise OnnxModelFilesMissing(
                f"the ONNX pipeline for {model_name!r} is incomplete at {snapshot}; "
                f"missing: {', '.join(missing)}. The ONNX graph is produced at "
                "BUILD time (scripts/fetch_onnx_model.py) and is never downloaded "
                "by the service.")

        st_config = _read_json(snapshot / "sentence_bert_config.json")
        self.max_seq_length = int(st_config["max_seq_length"])
        self._lowercase = bool(st_config.get("do_lower_case", False))

        pooling = _read_json(snapshot / "1_Pooling" / "config.json")
        other_modes = [k for k, v in pooling.items()
                       if k.startswith("pooling_mode_") and v
                       and k != "pooling_mode_mean_tokens"]
        if not pooling.get("pooling_mode_mean_tokens") or other_modes:
            raise ValueError(
                f"{model_name!r} pools with {other_modes or 'no mean pooling'}; "
                "the ONNX backend implements mean pooling only and will not "
                "approximate anything else.")
        self.dimension = int(pooling["word_embedding_dimension"])

        modules = _read_json(snapshot / "modules.json")
        self._normalize = any(m.get("type", "").endswith(".Normalize") for m in modules)

        tokenizer = Tokenizer.from_file(str(snapshot / "tokenizer.json"))
        # Whatever the file says about truncation and padding is replaced by
        # what Sentence Transformers passes at call time: truncate at the
        # model's max_seq_length, pad to the longest text of the batch.
        tokenizer.no_truncation()
        tokenizer.no_padding()
        tokenizer.enable_truncation(max_length=self.max_seq_length)
        pad_token = "[PAD]"
        pad_id = tokenizer.token_to_id(pad_token)
        if pad_id is None:
            pad_id = 0
        tokenizer.enable_padding(pad_id=pad_id, pad_token=pad_token)
        self._tokenizer = tokenizer

        options = ort.SessionOptions()
        if threads:
            options.intra_op_num_threads = int(threads)
        self._session = ort.InferenceSession(
            str(onnx_path), sess_options=options,
            providers=["CPUExecutionProvider"])
        self._input_names = [i.name for i in self._session.get_inputs()]

        self._query_cache: OrderedDict = OrderedDict()
        self._cache_lock = threading.Lock()

    # -- the pipeline ------------------------------------------------------

    def _embed(self, texts: list) -> np.ndarray:
        prepared = [str(t).strip() for t in texts]
        if self._lowercase:
            prepared = [t.lower() for t in prepared]
        encodings = self._tokenizer.encode_batch(prepared)
        input_ids = np.asarray([e.ids for e in encodings], dtype=np.int64)
        attention = np.asarray([e.attention_mask for e in encodings], dtype=np.int64)
        feeds = {}
        for name in self._input_names:
            if name == "input_ids":
                feeds[name] = input_ids
            elif name == "attention_mask":
                feeds[name] = attention
            elif name == "token_type_ids":
                feeds[name] = np.asarray([e.type_ids for e in encodings], dtype=np.int64)
            else:
                raise ValueError(f"the ONNX graph asks for an unknown input {name!r}")
        token_embeddings = np.asarray(self._session.run(None, feeds)[0], dtype=np.float32)
        mask = attention[:, :, None].astype(np.float32)
        summed = (token_embeddings * mask).sum(axis=1)
        counts = np.clip(mask.sum(axis=1), 1e-9, None)
        pooled = summed / counts
        if self._normalize:
            norms = np.linalg.norm(pooled, axis=1, keepdims=True)
            pooled = pooled / np.maximum(norms, 1e-12)
        return pooled.astype(np.float32)

    # -- EmbeddingBackend protocol -----------------------------------------

    def encode_batch(self, texts: list, batch_size: int = 64) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dimension), dtype=np.float32)
        # Length-sorted batches, as Sentence Transformers does: less padding,
        # and padding is masked out of the pooled result anyway.
        order = sorted(range(len(texts)), key=lambda i: -len(str(texts[i])))
        out = np.empty((len(texts), self.dimension), dtype=np.float32)
        for start in range(0, len(order), batch_size):
            idx = order[start:start + batch_size]
            out[idx] = self._embed([texts[i] for i in idx])
        return out

    def encode_query(self, query: str) -> np.ndarray:
        with self._cache_lock:
            if query in self._query_cache:
                self._query_cache.move_to_end(query)
                return self._query_cache[query]

        vec = self._embed([query])[0]

        with self._cache_lock:
            self._query_cache[query] = vec
            if len(self._query_cache) > _QUERY_CACHE_SIZE:
                self._query_cache.popitem(last=False)
        return vec

    def metadata(self) -> ModelMetadata:
        """Identity INCLUDING the runtime: these vectors came from ONNX Runtime."""
        return ModelMetadata(
            model_name=self.model_name,
            dimension=self.dimension,
            normalize=self._normalize,
            backend=_BACKEND_LABEL,
            runtime=RUNTIME_ONNX,
        )
