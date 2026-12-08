"""The ONNX runtime behind ``Encoder`` (3.6.0, issue #32 runtime half).

Runs in two environments, and is meant to:

* the ordinary dev/CI venv (torch installed) — everything, including the
  in-suite parity check against the torch runtime;
* a torch-free venv (onnxruntime + tokenizers, no torch, no transformers, no
  sentence-transformers) — everything except the parity check, which needs the
  torch runtime to compare against and says so in its skip reason.

The live tests need the ONNX graph. The fixture uses a local copy when one
exists and otherwise fetches it ONCE into a temporary cache with the same build
script the release uses. That download is a TEST fixture; the product never
downloads it (see ``test_a_missing_graph_is_named_and_never_downloaded``).

Node ids ``test_live_onnx_encoder_satisfies_the_protocol``,
``test_live_onnx_output_is_normalized``, ``test_empty_batch_is_safe`` and
``test_missing_dependency_gives_an_actionable_error`` are named by
``scripts/check_no_silent_skips.py`` and are kept on purpose.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from ragtools.embedding.backend import RUNTIME_ONNX, RUNTIME_TORCH, ModelMetadata

ROOT = Path(__file__).resolve().parents[1]
MODEL = "all-MiniLM-L6-v2"
_HAS_TORCH_RUNTIME = importlib.util.find_spec("sentence_transformers") is not None


def _local_snapshot_with_graph():
    from ragtools.embedding.onnx_encoder import ONNX_FILE, find_snapshot

    for cache in (ROOT / "build" / "model_cache", None):
        snap, _ = find_snapshot(MODEL, cache)
        if snap is not None and (snap / ONNX_FILE).is_file():
            return snap
    return None


@pytest.fixture(scope="session")
def onnx_snapshot(tmp_path_factory) -> Path:
    snap = _local_snapshot_with_graph()
    if snap is not None:
        return snap
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import fetch_onnx_model
    finally:
        sys.path.pop(0)
    cache = tmp_path_factory.mktemp("onnx_model_cache")
    graph = fetch_onnx_model.fetch(cache, MODEL)
    return graph.parent.parent


@pytest.fixture(scope="session")
def onnx_encoder(onnx_snapshot):
    from ragtools.embedding.onnx_encoder import OnnxEncoder

    return OnnxEncoder(MODEL, model_dir=onnx_snapshot)


# --- structure: no model needed ------------------------------------------------


def test_module_imports_without_fastembed_installed():
    """Importing the module must not require its runtime — only CONSTRUCTING
    the encoder does. (Name kept from the fastembed era; still true, and now
    also true of onnxruntime.)"""
    from ragtools.embedding import onnx_encoder
    assert onnx_encoder.DEFAULT_ONNX_MODEL.endswith("all-MiniLM-L6-v2")


def test_missing_dependency_gives_an_actionable_error(monkeypatch):
    """Without onnxruntime the error says what is missing and what it is not."""
    from ragtools.embedding.onnx_encoder import OnnxEncoder

    monkeypatch.setitem(sys.modules, "onnxruntime", None)
    with pytest.raises(ImportError) as ei:
        OnnxEncoder()
    msg = str(ei.value)
    assert "onnxruntime" in msg
    assert "PyTorch" in msg          # tell the user what it avoids


def test_onnx_metadata_declares_its_runtime():
    meta = ModelMetadata(model_name="all-MiniLM-L6-v2", dimension=384,
                         normalize=True, backend="onnxruntime", runtime=RUNTIME_ONNX)
    assert meta.runtime == RUNTIME_ONNX
    assert meta.runtime != RUNTIME_TORCH


def test_the_backend_defaults_to_torch_from_settings():
    from ragtools.embedding.encoder import resolve_encoder_backend

    assert resolve_encoder_backend() == "torch"


def test_the_backend_follows_the_setting(monkeypatch):
    from ragtools.embedding.encoder import resolve_encoder_backend

    monkeypatch.setenv("RAG_ENCODER_BACKEND", "onnx")
    assert resolve_encoder_backend() == "onnx"


def test_an_unknown_backend_is_refused_not_defaulted():
    from ragtools.embedding.encoder import resolve_encoder_backend

    with pytest.raises(ValueError, match="encoder_backend"):
        resolve_encoder_backend("tensorflow")


def test_a_missing_graph_is_named_and_never_downloaded(tmp_path, monkeypatch):
    """An empty cache is a build defect, reported with the path searched.

    The network is made unusable for the duration: any attempt to reach the Hub
    would surface as a socket error rather than as ModelUnavailable.
    """
    import socket

    from ragtools.embedding.encoder import ModelUnavailable, load_onnx_model

    def _no_network(*a, **k):
        raise AssertionError("the ONNX path tried to open a network connection")

    monkeypatch.setattr(socket, "create_connection", _no_network)
    monkeypatch.setattr(socket.socket, "connect", _no_network)
    with pytest.raises(ModelUnavailable) as ei:
        load_onnx_model(MODEL, cache_folder=tmp_path)
    assert str(tmp_path) in str(ei.value)
    assert "MODEL failure" in str(ei.value)


def test_a_snapshot_without_the_graph_names_the_build_step(tmp_path):
    from ragtools.embedding.onnx_encoder import OnnxEncoder, OnnxModelFilesMissing

    (tmp_path / "tokenizer.json").write_text("{}", encoding="utf-8")
    with pytest.raises(OnnxModelFilesMissing, match="fetch_onnx_model"):
        OnnxEncoder(MODEL, model_dir=tmp_path)


def test_the_torch_runtime_in_a_torch_free_install_says_what_to_set(monkeypatch):
    """Asking for torch where it is absent must name the setting that fixes it."""
    from ragtools.embedding import encoder as enc

    monkeypatch.delitem(enc.__dict__, "SentenceTransformer", raising=False)
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)
    with pytest.raises(enc.ModelUnavailable) as ei:
        enc.load_model(MODEL, allow_network=False)
    assert 'encoder_backend = "onnx"' in str(ei.value)


def test_the_onnx_path_never_imports_torch(onnx_snapshot):
    """The point of the runtime: constructing and using it loads no torch stack.

    A fresh interpreter, because this process may already have imported torch
    for other tests. NEGATIVE CONTROL: the 3.5.x ``encoder.py`` imported
    ``sentence_transformers`` at module level, so ``import
    ragtools.embedding.encoder`` alone put ``torch`` in ``sys.modules``.
    """
    code = (
        "import sys\n"
        "from ragtools.embedding.encoder import Encoder\n"
        "from ragtools.embedding.onnx_encoder import OnnxEncoder\n"
        "import ragtools.embedding.encoder as e\n"
        "e.load_onnx_model = lambda name, **k: OnnxEncoder(name, model_dir=sys.argv[1])\n"
        "enc = Encoder('all-MiniLM-L6-v2', backend='onnx')\n"
        "assert enc.encode_batch(['x']).shape == (1, 384)\n"
        "bad = sorted(m for m in ('torch', 'transformers', 'sentence_transformers') if m in sys.modules)\n"
        "print('LOADED:' + ','.join(bad))\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "src"), env.get("PYTHONPATH", "")])
    out = subprocess.run([sys.executable, "-c", code, str(onnx_snapshot)],
                         capture_output=True, text=True, env=env, timeout=300)
    assert out.returncode == 0, out.stderr[-3000:]
    assert out.stdout.strip().splitlines()[-1] == "LOADED:", out.stdout


# --- live: the real model under ONNX Runtime ----------------------------------


def test_live_onnx_encoder_satisfies_the_protocol(onnx_encoder):
    from ragtools.embedding.backend import EmbeddingBackend

    enc = onnx_encoder
    assert isinstance(enc, EmbeddingBackend)
    assert enc.dimension == 384
    assert enc.metadata().runtime == RUNTIME_ONNX
    assert enc.metadata().model_name == MODEL

    batch = enc.encode_batch(["alpha", "beta"])
    assert batch.shape == (2, 384)
    assert batch.dtype == np.float32
    q = enc.encode_query("alpha")
    assert q.shape == (384,)
    assert (enc.encode_query("alpha") == q).all()
    assert np.allclose(batch[0], q, atol=1e-6)


def test_live_onnx_output_is_normalized(onnx_encoder):
    v = onnx_encoder.encode_batch(["normalization check", "a second, longer sentence"])
    assert np.allclose(np.linalg.norm(v, axis=1), 1.0, atol=1e-5)


def test_empty_batch_is_safe(onnx_encoder):
    assert onnx_encoder.encode_batch([]).shape == (0, 384)


def test_truncation_is_at_the_models_max_seq_length(onnx_encoder):
    """Text past 256 tokens cannot change the vector — the model never sees it."""
    assert onnx_encoder.max_seq_length == 256
    head = " ".join(f"word{i}" for i in range(400))
    a = onnx_encoder.encode_batch([head])[0]
    b = onnx_encoder.encode_batch([head + " entirely different tail text " * 50])[0]
    assert np.allclose(a, b, atol=1e-6)


def test_batch_order_and_padding_do_not_change_a_vector(onnx_encoder):
    texts = ["short", "a much longer sentence that forces padding in the batch " * 5, "mid size text"]
    together = onnx_encoder.encode_batch(texts, batch_size=3)
    alone = np.stack([onnx_encoder.encode_batch([t])[0] for t in texts])
    assert np.allclose(together, alone, atol=1e-5)


def test_surrounding_whitespace_is_stripped_like_sentence_transformers(onnx_encoder):
    a = onnx_encoder.encode_batch(["  padded query \n"])[0]
    b = onnx_encoder.encode_batch(["padded query"])[0]
    assert np.allclose(a, b, atol=1e-6)


def test_the_encoder_class_dispatches_to_onnx(onnx_snapshot, monkeypatch):
    from ragtools.embedding import encoder as enc
    from ragtools.embedding.onnx_encoder import OnnxEncoder

    monkeypatch.setattr(enc, "load_onnx_model",
                        lambda name, **k: OnnxEncoder(name, model_dir=onnx_snapshot))
    e = enc.Encoder(MODEL, backend="onnx")
    assert e.backend == "onnx"
    assert e.dimension == 384
    assert e.metadata().runtime == RUNTIME_ONNX
    assert e.encode_batch(["x", "y"]).shape == (2, 384)
    assert e.encode_query("x").shape == (384,)


@pytest.mark.skipif(not _HAS_TORCH_RUNTIME,
                    reason="torch runtime not installed (torch-free venv)")
def test_onnx_matches_the_torch_runtime(onnx_encoder):
    """In-suite parity on varied text, including a truncated one.

    The full report (2,085 real chunks, 200 queries) is scripts/onnx_parity.py;
    this keeps a regression in the pipeline from reaching it unnoticed.
    """
    from ragtools.embedding.encoder import Encoder

    texts = [
        "How does the service own the managed engine?",
        "def resolve_model_cache():\n    packaged = packaged_model_cache()",
        "  leading and trailing whitespace  ",
        "Ünïcödé, emoji 🚀 and Arabic نص عربي",
        " ".join(f"token{i}" for i in range(600)),        # far past 256 tokens
        "x",
    ]
    torch_enc = Encoder(MODEL, backend="torch")
    t = torch_enc.encode_batch(texts)
    o = onnx_encoder.encode_batch(texts)
    cos = (t * o).sum(axis=1) / (np.linalg.norm(t, axis=1) * np.linalg.norm(o, axis=1))
    assert cos.min() > 0.99999, cos
