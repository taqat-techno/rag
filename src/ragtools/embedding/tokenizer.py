"""Count tokens the way the embedding model counts them — without loading the model.

Why this exists
---------------
``all-MiniLM-L6-v2`` reads at most ``max_seq_length`` tokens (256, declared in the
model's own ``sentence_bert_config.json``) and silently drops the rest at encode
time. Chunk sizes used to be *estimated* as ``words * 1.33``, which undercounts
real WordPiece tokens badly — on this repository 85% of Python chunks were longer
than the window, so most of their text was never embedded at all.

This module loads the model's **own** tokenizer (``tokenizer.json``) through the
``tokenizers`` library, so counts match what the encoder sees exactly, including
the ``[CLS]``/``[SEP]`` special tokens the encoder adds.

Constraints
-----------
* **Torch-free.** Importing this module, building a counter and counting must
  not import ``torch`` or ``sentence_transformers`` (``tests/test_tokenizer.py``
  proves it in a fresh interpreter). Chunking runs in processes that should not
  pay for — or depend on — the model runtime.
* **Offline-first, the same policy as** ``embedding/encoder.load_model``. The
  files are found in the local model cache first, with no network request. The
  Hub is reached only on a genuine cache miss, and never when
  ``RAG_EMBEDDING_OFFLINE_ONLY`` or ``HF_HUB_OFFLINE`` is set. Wherever the
  encoder can load the model, the tokenizer can load it too, and vice versa: they
  read the same cache.
* **No silent fallback.** If the tokenizer cannot be loaded this raises
  :class:`TokenizerUnavailable`. It never falls back to the word estimate,
  because that estimate is the bug being fixed. The chunkers let the error
  propagate: the encoder needs the same files, so a process that cannot load the
  tokenizer cannot embed anything either, and failing before chunking says so
  sooner and by name.

The cache search duplicates ``encoder.resolve_model_cache`` deliberately:
``encoder.py`` imports ``sentence_transformers`` at module level, so importing
its resolver would import torch.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_MODEL = "all-MiniLM-L6-v2"

#: Mirrors ``encoder.OFFLINE_ONLY_ENV``: opt out of any network fallback.
OFFLINE_ONLY_ENV = "RAG_EMBEDDING_OFFLINE_ONLY"

_TOKENIZER_FILE = "tokenizer.json"
_SBERT_CONFIG_FILE = "sentence_bert_config.json"


class TokenizerUnavailable(RuntimeError):
    """The embedding model's tokenizer (or its window) could not be loaded.

    Raised instead of falling back to a word-count estimate: a chunk sized by a
    guess is exactly how text ended up beyond the model window, unembedded.
    """

    def __init__(self, model: str, searched: list, cause: BaseException | None = None):
        self.model = model
        self.searched = [str(s) for s in searched]
        self.cause = cause
        detail = f" ({type(cause).__name__}: {cause})" if cause is not None else ""
        super().__init__(
            f"the tokenizer of embedding model {model!r} could not be loaded{detail}. "
            f"Searched: {', '.join(self.searched) or 'nothing'}. Chunks cannot be "
            f"sized against the model window without it."
        )


def repo_id_for(model_name: str) -> str:
    """The Hub repo id sentence-transformers resolves a bare model name to."""
    return model_name if "/" in model_name else f"sentence-transformers/{model_name}"


def _packaged_model_cache() -> Path | None:
    """The cache shipped inside a frozen installation (``<exe dir>/model_cache``)."""
    if not getattr(sys, "frozen", False):
        return None
    try:
        candidate = Path(sys.executable).resolve().parent / "model_cache"
    except OSError:
        return None
    return candidate if candidate.is_dir() else None


def candidate_caches() -> list[Path]:
    """Every hub-cache directory the product's encoder might load from, in order.

    Same order as ``encoder.resolve_model_cache`` (packaged bundle, then
    ``SENTENCE_TRANSFORMERS_HOME`` / ``HF_HUB_CACHE`` / ``HF_HOME``), then the
    locations the Hugging Face stack itself defaults to (``HF_HOME/hub`` and
    ``huggingface_hub``'s own default) — which is where the encoder ends up when
    ``resolve_model_cache`` returns ``None``.
    """
    out: list[Path] = []
    packaged = _packaged_model_cache()
    if packaged is not None:
        out.append(packaged)
    for var in ("SENTENCE_TRANSFORMERS_HOME", "HF_HUB_CACHE", "HF_HOME"):
        raw = (os.environ.get(var) or "").strip()
        if raw:
            out.append(Path(raw))
            if var == "HF_HOME":
                out.append(Path(raw) / "hub")
    try:
        from huggingface_hub import constants

        out.append(Path(constants.HF_HUB_CACHE))
    except Exception:  # pragma: no cover - huggingface_hub is a hard dependency
        out.append(Path.home() / ".cache" / "huggingface" / "hub")
    seen: set[str] = set()
    unique: list[Path] = []
    for p in out:
        key = str(p)
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def _network_allowed() -> bool:
    for var in (OFFLINE_ONLY_ENV, "HF_HUB_OFFLINE"):
        if (os.environ.get(var) or "").strip().lower() in {"1", "true", "yes", "on"}:
            return False
    return True


def _find_local(model_name: str, filename: str, searched: list) -> Path | None:
    """Locate ``filename`` of ``model_name`` without any network request."""
    as_dir = Path(model_name)
    if as_dir.is_dir():  # a model given as a local directory
        searched.append(as_dir)
        candidate = as_dir / filename
        return candidate if candidate.is_file() else None

    from huggingface_hub import try_to_load_from_cache

    repo_id = repo_id_for(model_name)
    for cache in candidate_caches():
        searched.append(cache)
        if not cache.is_dir():
            continue
        try:
            hit = try_to_load_from_cache(repo_id, filename, cache_dir=str(cache))
        except Exception:
            continue
        if isinstance(hit, str) and Path(hit).is_file():
            return Path(hit)
    return None


def _fetch(model_name: str, filename: str, searched: list) -> Path:
    """Local cache first; the Hub only on a miss, and only when permitted."""
    local = _find_local(model_name, filename, searched)
    if local is not None:
        return local
    if Path(model_name).is_dir() or not _network_allowed():
        raise TokenizerUnavailable(model_name, searched,
                                   FileNotFoundError(f"{filename} not in the local cache"))
    from huggingface_hub import hf_hub_download

    try:
        return Path(hf_hub_download(repo_id_for(model_name), filename))
    except Exception as exc:
        raise TokenizerUnavailable(model_name, searched, exc) from exc


@dataclass
class TokenCounter:
    """Counts tokens exactly as the encoder will see them.

    * :attr:`window` — the model's ``max_seq_length``; the encoder silently drops
      every token past it, special tokens included.
    * :meth:`count` / :meth:`count_many` — tokens **including** the special
      tokens the encoder adds. Compare these with :attr:`window`.
    * :meth:`count_body` / :meth:`count_body_many` — tokens **without** special
      tokens; additive across whitespace joins, for packing pieces into a budget.
    """

    model_name: str
    window: int
    tokenizer_path: Path
    _tokenizer: Any = field(repr=False)
    special_tokens: int = 0

    def __post_init__(self) -> None:
        self._lock = threading.Lock()
        self._body_cache: dict[str, int] = {}
        self.special_tokens = len(self._tokenizer.encode("", add_special_tokens=True).ids)

    # -- counting ------------------------------------------------------------

    def count(self, text: str) -> int:
        return self.count_body(text) + self.special_tokens

    def count_many(self, texts: list[str]) -> list[int]:
        return [n + self.special_tokens for n in self.count_body_many(texts)]

    def count_body(self, text: str) -> int:
        if not text:
            return 0
        cached = self._body_cache.get(text)
        if cached is not None:
            return cached
        n = len(self._tokenizer.encode(text, add_special_tokens=False).ids)
        if len(text) <= 256:  # cache short strings only (headers, separators, lines)
            with self._lock:
                if len(self._body_cache) > 50_000:
                    self._body_cache.clear()
                self._body_cache[text] = n
        return n

    def count_body_many(self, texts: list[str]) -> list[int]:
        if not texts:
            return []
        if len(texts) == 1:
            return [self.count_body(texts[0])]
        encs = self._tokenizer.encode_batch(list(texts), add_special_tokens=False)
        return [len(e.ids) for e in encs]

    def offsets(self, text: str) -> list[tuple[int, int]]:
        """Character span of every body token of ``text`` (no special tokens)."""
        return list(self._tokenizer.encode(text, add_special_tokens=False).offsets)

    def truncated(self, text: str) -> int:
        """Tokens of ``text`` the encoder would silently drop."""
        return max(0, self.count(text) - self.window)


def _load(model_name: str) -> TokenCounter:
    searched: list = []
    tok_path = _fetch(model_name, _TOKENIZER_FILE, searched)
    cfg_path = _fetch(model_name, _SBERT_CONFIG_FILE, searched)
    try:
        window = int(json.loads(cfg_path.read_text(encoding="utf-8"))["max_seq_length"])
    except Exception as exc:
        raise TokenizerUnavailable(model_name, searched, exc) from exc
    if window <= 8:
        raise TokenizerUnavailable(model_name, searched,
                                   ValueError(f"implausible max_seq_length {window}"))
    try:
        from tokenizers import Tokenizer

        tok = Tokenizer.from_file(str(tok_path))
    except Exception as exc:
        raise TokenizerUnavailable(model_name, searched, exc) from exc
    # tokenizer.json may carry its own truncation/padding settings; a counter
    # that truncates would report every long chunk as fitting.
    tok.no_truncation()
    tok.no_padding()
    return TokenCounter(model_name=model_name, window=window,
                        tokenizer_path=tok_path, _tokenizer=tok)


_counters: dict[str, TokenCounter] = {}
_counters_lock = threading.Lock()
_default_model: str | None = None


def configured_model_name() -> str:
    """The embedding model the product is configured with (``Settings.embedding_model``)."""
    global _default_model
    if _default_model is None:
        try:
            from ragtools.config import Settings

            _default_model = Settings().embedding_model or DEFAULT_MODEL
        except Exception:
            _default_model = DEFAULT_MODEL
    return _default_model


def get_token_counter(model_name: str | None = None) -> TokenCounter:
    """The (cached, process-wide) counter for ``model_name``.

    ``None`` means the configured embedding model. Raises
    :class:`TokenizerUnavailable` when the tokenizer cannot be loaded.
    """
    name = model_name or configured_model_name()
    counter = _counters.get(name)
    if counter is not None:
        return counter
    with _counters_lock:
        counter = _counters.get(name)
        if counter is None:
            counter = _load(name)
            _counters[name] = counter
    return counter


def _reset_for_tests() -> None:
    global _default_model
    with _counters_lock:
        _counters.clear()
    _default_model = None
