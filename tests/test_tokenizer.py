"""embedding/tokenizer.py — real token counts, the model's window, torch-free.

These tests need the model's tokenizer files (the same cache the encoder
uses). They are found locally first; on a cold cache the Hub is reached,
exactly as the encoder tests already do.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from ragtools.embedding import tokenizer as tk
from ragtools.embedding.tokenizer import TokenizerUnavailable, get_token_counter

SRC = Path(__file__).resolve().parents[1] / "src"

# Run in a FRESH interpreter: this test process may already have imported torch
# through other tests, which would make an in-process check meaningless.
_CHECK = textwrap.dedent(
    """
    import sys, tempfile, pathlib
    sys.path.insert(0, {src!r})
    for mod in {modules!r}:
        __import__(mod)
    if {exercise!r}:
        from ragtools.embedding.tokenizer import get_token_counter
        from ragtools.chunking.dispatch import chunk_file
        c = get_token_counter()
        assert c.count("hello world") > 2
        d = pathlib.Path(tempfile.mkdtemp())
        (d / "m.py").write_text("def f(x):\\n    return x + 1\\n", encoding="utf-8")
        (d / "r.md").write_text("# T\\n\\nSome prose here.\\n", encoding="utf-8")
        assert chunk_file(d / "m.py", "p", "m.py")
        assert chunk_file(d / "r.md", "p", "r.md")
    heavy = sorted(m for m in ("torch", "sentence_transformers", "transformers") if m in sys.modules)
    print("HEAVY=" + ",".join(heavy))
    """
)


def _heavy_modules_after(modules: list[str], exercise: bool) -> list[str]:
    code = _CHECK.format(src=str(SRC), modules=modules, exercise=exercise)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr
    line = next(ln for ln in out.stdout.splitlines() if ln.startswith("HEAVY="))
    return [m for m in line[len("HEAVY="):].split(",") if m]


class TestTorchFree:
    def test_tokenizer_and_chunking_never_import_torch(self):
        heavy = _heavy_modules_after(
            ["ragtools.embedding.tokenizer", "ragtools.chunking.dispatch"], exercise=True
        )
        assert heavy == [], f"importing/using the tokenizer pulled in {heavy}"

    def test_negative_control_the_check_detects_torch(self):
        """The check above is only worth something if it can fail: importing
        sentence-transformers must be flagged.

        This used to import ``ragtools.embedding.encoder`` as the control. Since
        the ONNX runtime landed, that module imports ``SentenceTransformer``
        lazily, so it no longer pulls torch in — which is the point of that
        change, and is asserted below so the control cannot quietly go vacuous.
        """
        heavy = _heavy_modules_after(["sentence_transformers"], exercise=False)
        assert "sentence_transformers" in heavy and "torch" in heavy

    def test_importing_the_encoder_module_does_not_import_torch(self):
        heavy = _heavy_modules_after(["ragtools.embedding.encoder"], exercise=False)
        assert heavy == [], f"importing the encoder module pulled in {heavy}"


class TestCounter:
    def test_window_comes_from_the_model_config(self):
        c = get_token_counter()
        cfg = c.tokenizer_path.parent / "sentence_bert_config.json"
        assert c.window == json.loads(cfg.read_text(encoding="utf-8"))["max_seq_length"]

    def test_window_is_read_not_hard_coded(self, tmp_path):
        """A model directory declaring a different window gets that window."""
        real = get_token_counter()
        shutil.copy(real.tokenizer_path, tmp_path / "tokenizer.json")
        (tmp_path / "sentence_bert_config.json").write_text(
            json.dumps({"max_seq_length": 64}), encoding="utf-8"
        )
        c = get_token_counter(str(tmp_path))
        assert c.window == 64
        assert c.count("hello world") == real.count("hello world")

    def test_count_includes_special_tokens(self):
        c = get_token_counter()
        assert c.special_tokens == 2  # [CLS] and [SEP]
        assert c.count("") == 2
        assert c.count("hello world") == c.count_body("hello world") + 2
        assert c.count_many(["a b", "hello world"]) == [c.count("a b"), c.count("hello world")]

    def test_counter_does_not_truncate(self):
        c = get_token_counter()
        text = "word " * 5000
        assert c.count(text) > 5000 > c.window
        assert c.truncated(text) == c.count(text) - c.window

    def test_counts_real_wordpieces_not_words(self):
        """The bug: words * 1.33 badly undercounts code."""
        c = get_token_counter()
        code = "self._counters_lock = threading.Lock()  # x_y_z.foo(bar[0])"
        from ragtools.chunking.metadata import estimate_tokens

        assert c.count_body(code) > 2 * estimate_tokens(code)


class TestUnavailable:
    def test_model_directory_without_tokenizer_raises_typed_error(self, tmp_path):
        (tmp_path / "sentence_bert_config.json").write_text('{"max_seq_length": 256}')
        with pytest.raises(TokenizerUnavailable) as exc:
            get_token_counter(str(tmp_path))
        assert "tokenizer.json" in str(exc.value)

    def test_cache_miss_offline_raises_and_never_reaches_network(self, tmp_path, monkeypatch):
        monkeypatch.setattr(tk, "candidate_caches", lambda: [tmp_path])
        monkeypatch.setenv(tk.OFFLINE_ONLY_ENV, "1")

        def no_network(*a, **k):  # pragma: no cover - must not be called
            raise AssertionError("network fallback used while offline-only")

        import huggingface_hub

        monkeypatch.setattr(huggingface_hub, "hf_hub_download", no_network)
        with pytest.raises(TokenizerUnavailable):
            get_token_counter("org/definitely-not-a-cached-model")

    def test_chunker_fails_loudly_instead_of_estimating(self, tmp_path, monkeypatch):
        """No silent fallback to the word estimate: chunking raises by name."""
        from ragtools.chunking import budget as budget_mod
        from ragtools.chunking.dispatch import chunk_file

        def unavailable(model_name=None):
            raise TokenizerUnavailable("all-MiniLM-L6-v2", [tmp_path])

        monkeypatch.setattr(budget_mod, "get_token_counter", unavailable)
        p = tmp_path / "a.md"
        p.write_text("# T\n\nSome prose.\n", encoding="utf-8")
        with pytest.raises(TokenizerUnavailable):
            chunk_file(p, "proj", "a.md")
