"""Size chunks in the embedding model's real tokens and never exceed its window.

Every chunker plans against a :class:`Budget` and ends with
:func:`finalize_chunks`, which counts each ``Chunk.text`` (context header + body,
special tokens included — exactly what the encoder sees), stores the count in
``token_count``, and splits anything still over the window. The last step is a
guarantee, not the plan: planning is exact for the WordPiece tokenizer the
product ships, so it is not expected to fire, but no chunk leaves the chunking
layer longer than the model can read whatever the tokenizer does.

:func:`window_report` is what an indexer reports: chunks over the window and
tokens that would be truncated. After this module it must be zero.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass

from ragtools.embedding.tokenizer import TokenCounter, get_token_counter

logger = logging.getLogger("ragtools.chunking")

#: Overlap between consecutive pieces of a split unit, in real tokens. 25% of the
#: 256-token window — the same ratio as the old 400/100 estimated defaults.
DEFAULT_CHUNK_OVERLAP = 64

#: A context header may take at most this share of the window, so a pathological
#: heading path or symbol name can never leave a chunk with no room for content.
_HEADER_SHARE = 4

_PARAGRAPH_RE = re.compile(r"\n\s*\n")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


class Budget:
    """The token budget one file is chunked against.

    ``size`` is the largest ``Chunk.text`` allowed, special tokens included:
    ``chunk_size`` when given, never more than the model window. ``None`` means
    the window itself.
    """

    def __init__(
        self,
        chunk_size: int | None = None,
        chunk_overlap: int | None = DEFAULT_CHUNK_OVERLAP,
        counter: TokenCounter | None = None,
    ) -> None:
        self.counter = counter or get_token_counter()
        self.window = self.counter.window
        self.specials = self.counter.special_tokens
        size = self.window if not chunk_size or chunk_size <= 0 else min(int(chunk_size), self.window)
        # Below this a chunk cannot hold a header and any content.
        self.size = max(size, min(self.window, 32))
        overlap = DEFAULT_CHUNK_OVERLAP if chunk_overlap is None else max(0, int(chunk_overlap))
        self.overlap = min(overlap, self.size // 2)
        self.header_cap = max(8, self.size // _HEADER_SHARE)

    # -- counting --------------------------------------------------------------

    def body(self, text: str) -> int:
        """Tokens of ``text`` without special tokens."""
        return self.counter.count_body(text)

    def body_many(self, texts: list[str]) -> list[int]:
        return self.counter.count_body_many(texts)

    # -- headers ---------------------------------------------------------------

    def fit_header(self, header: str) -> str:
        """``header`` cut to at most :attr:`header_cap` tokens (normally unchanged)."""
        if not header or self.body(header) <= self.header_cap:
            return header
        return cut_by_tokens(header, self.header_cap, self.counter)[0].rstrip()

    def room(self, prefix: str) -> int:
        """Body tokens left in a chunk whose text starts with ``prefix``."""
        return self.size - self.specials - self.body(prefix)


# ---------------------------------------------------------------------------
# Splitting
# ---------------------------------------------------------------------------


def cut_by_tokens(text: str, max_tokens: int, counter: TokenCounter) -> list[str]:
    """Hard-split ``text`` into pieces of at most ``max_tokens`` body tokens.

    The last resort, for a single line with no usable boundary (minified code, a
    base64 blob, one enormous word). Cuts fall on token boundaries, moved back to
    the last whitespace in the piece when there is one, so words stay whole.
    Pieces are exact substrings of ``text``; whitespace at a cut is dropped.

    A cut inside a word can make the second half tokenize into MORE pieces than
    it did as a continuation, so every piece is re-counted and re-cut if needed.
    """
    return [p for p, _ in _cut_counted(text, max(1, max_tokens), counter)]


def _cut_counted(text: str, max_tokens: int, counter: TokenCounter) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    for piece in _cut_once(text, max_tokens, counter):
        n = counter.count_body(piece)
        if n <= max_tokens:
            out.append((piece, n))
        else:
            out.extend(_cut_counted(piece, max(1, max_tokens - (n - max_tokens)), counter))
    return out


def _cut_once(text: str, max_tokens: int, counter: TokenCounter) -> list[str]:
    offsets = counter.offsets(text)
    if len(offsets) <= max_tokens:
        return [text] if text.strip() else []
    pieces: list[str] = []
    start_tok = 0
    char_start = 0
    while start_tok < len(offsets):
        end_tok = min(start_tok + max_tokens, len(offsets))
        if end_tok >= len(offsets):
            piece_end = len(text)
            next_tok = end_tok
        else:
            piece_end = offsets[end_tok][0]
            next_tok = end_tok
            # Prefer a whitespace cut inside the piece, but not one that throws
            # away most of it.
            ws = max(text.rfind(" ", char_start, piece_end), text.rfind("\n", char_start, piece_end))
            if ws > char_start:
                back = end_tok
                while back > start_tok + 1 and offsets[back - 1][0] >= ws:
                    back -= 1
                if back - start_tok >= max_tokens // 2:
                    next_tok = back
                    piece_end = offsets[back][0]
        piece = text[char_start:piece_end]
        if piece.strip():
            pieces.append(piece.strip())
        start_tok = next_tok
        char_start = piece_end
    return pieces


def _levels_split(text: str, level: str) -> tuple[list[str], str]:
    if level == "paragraph":
        return [p.strip() for p in _PARAGRAPH_RE.split(text) if p.strip()], "\n\n"
    if level == "sentence":
        return [s.strip() for s in _SENTENCE_RE.split(text) if s.strip()], " "
    if level == "line":
        return [ln for ln in text.split("\n") if ln.strip()], "\n"
    raise ValueError(level)


def split_text(
    text: str,
    room: int,
    budget: Budget,
    levels: Iterable[str] = ("paragraph", "sentence", "line"),
    overlap: int | None = None,
) -> list[str]:
    """Split ``text`` into pieces of at most ``room`` body tokens.

    Tries each boundary level in turn (paragraph, then sentence, then line),
    recursing into any piece still too large, and falls back to
    :func:`cut_by_tokens`. Pieces at each level are packed greedily with up to
    ``overlap`` tokens carried from the end of one piece into the next.
    """
    return [p for p, _ in split_text_counted(text, room, budget, levels, overlap)]


def split_text_counted(
    text: str,
    room: int,
    budget: Budget,
    levels: Iterable[str] = ("paragraph", "sentence", "line"),
    overlap: int | None = None,
) -> list[tuple[str, int]]:
    """:func:`split_text`, with each piece's body-token count."""
    overlap = budget.overlap if overlap is None else overlap
    return _split_counted(text, max(1, room), budget, tuple(levels), overlap, None)


def _split_counted(
    text: str,
    room: int,
    budget: Budget,
    levels: tuple[str, ...],
    overlap: int,
    known: int | None,
) -> list[tuple[str, int]]:
    """:func:`split_text` returning ``(piece, body tokens)``; ``known`` = count of
    ``text`` when the caller already has it (no text is encoded twice)."""
    n = budget.body(text) if known is None else known
    if n <= room:
        return [(text, n)] if text.strip() else []
    for i, level in enumerate(levels):
        parts, sep = _levels_split(text, level)
        if len(parts) <= 1:
            continue
        expanded: list[tuple[str, int]] = []
        for part, pn in zip(parts, budget.body_many(parts)):
            if pn <= room:
                expanded.append((part, pn))
            else:
                # Sub-pieces of an oversized part are not overlapped with
                # each other here; they are packed (and overlapped) below.
                expanded.extend(_split_counted(part, room, budget, levels[i + 1:], 0, pn))
        return _pack_counted(expanded, room, budget, sep=sep, overlap=overlap)
    return _cut_counted(text, room, budget.counter)


def pack(
    parts: list[str],
    counts: list[int],
    room: int,
    budget: Budget,
    *,
    sep: str = "\n\n",
    overlap: int = 0,
    first_room: int | None = None,
) -> list[str]:
    """Greedily join ``parts`` with ``sep`` into pieces of at most ``room`` tokens.

    Every part must already fit ``room``. ``overlap`` tokens of trailing parts are
    repeated at the start of the next piece, counted in real tokens, and dropped
    from the front whenever they would push that piece over ``room``.
    ``first_room`` lets the first piece be larger (it carries no continuation
    prefix).
    """
    pairs = list(zip(parts, counts))
    return [p for p, _ in _pack_counted(pairs, room, budget, sep=sep, overlap=overlap,
                                        first_room=first_room)]


def _pack_counted(
    pairs: list[tuple[str, int]],
    room: int,
    budget: Budget,
    *,
    sep: str,
    overlap: int,
    first_room: int | None = None,
) -> list[tuple[str, int]]:
    sep_n = budget.body(sep)
    out: list[tuple[str, int]] = []
    cur: list[str] = []
    cur_n: list[int] = []
    cur_total = 0  # sum(cur_n) + separators between them
    limit = first_room if first_room is not None else room

    for part, n in pairs:
        if cur and cur_total + sep_n + n > limit:
            out.append((sep.join(cur), cur_total))
            limit = room
            keep: list[str] = []
            keep_n: list[int] = []
            keep_total = 0
            for p, pn in zip(reversed(cur), reversed(cur_n)):
                grown = pn + (sep_n + keep_total if keep else 0)
                if grown > overlap:
                    break
                keep.insert(0, p)
                keep_n.insert(0, pn)
                keep_total = grown
            while keep and keep_total + sep_n + n > limit:
                keep.pop(0)
                dropped = keep_n.pop(0)
                keep_total = keep_total - dropped - (sep_n if keep else 0)
            cur, cur_n, cur_total = keep, keep_n, (keep_total if keep else 0)
        cur_total = cur_total + (sep_n if cur else 0) + n
        cur.append(part)
        cur_n.append(n)
    if cur:
        out.append((sep.join(cur), cur_total))
    return out


# ---------------------------------------------------------------------------
# The guarantee
# ---------------------------------------------------------------------------


def finalize_chunks(chunks: list, budget: Budget) -> list:
    """Count every ``Chunk.text`` in one batch, and enforce the window.

    Sets ``token_count`` to the real count (special tokens included). A chunk
    still over ``budget.size`` — not expected, since every chunker plans in real
    tokens — has its body re-split under the same context prefix; chunk indices
    and ids are then renumbered so they stay sequential and deterministic.
    """
    if not chunks:
        return chunks
    counts = budget.counter.count_many([c.text for c in chunks])
    if all(n <= budget.size for n in counts):
        for c, n in zip(chunks, counts):
            c.token_count = n
        return chunks

    from ragtools.chunking.common import make_chunk_id

    out: list = []
    for c, n in zip(chunks, counts):
        if n <= budget.size:
            c.token_count = n
            out.append(c)
            continue
        logger.warning("chunk %s#%d of %d tokens exceeds the %d-token budget; re-splitting",
                       c.file_path, c.chunk_index, n, budget.size)
        raw = c.raw_text or ""
        prefix = c.text[: len(c.text) - len(raw)] if raw and c.text.endswith(raw) else ""
        if prefix and budget.body(prefix) > budget.header_cap:
            prefix = budget.fit_header(prefix.rstrip("\n")) + "\n\n"
        # A small safety margin covers a tokenizer that is not exactly additive.
        room = max(1, budget.room(prefix) - 4)
        for piece in split_text(raw or c.text, room, budget, overlap=0):
            text = prefix + piece
            while budget.counter.count(text) > budget.size and len(piece) > 1:
                piece = cut_by_tokens(piece, max(1, budget.body(piece) - 8), budget.counter)[0]
                text = prefix + piece
            out.append(c.model_copy(update={"raw_text": piece, "text": text,
                                            "token_count": budget.counter.count(text)}))
    for i, c in enumerate(out):
        c.chunk_index = i
        c.chunk_id = make_chunk_id(c.project_id, c.file_path, i)
    return out


# ---------------------------------------------------------------------------
# What the indexer reports
# ---------------------------------------------------------------------------


@dataclass
class WindowReport:
    """How much of a set of chunks the embedding model would never read."""

    window: int
    chunks: int = 0
    over_window: int = 0
    truncated_tokens: int = 0
    total_tokens: int = 0
    max_tokens: int = 0

    @property
    def ok(self) -> bool:
        return self.over_window == 0

    def merge(self, other: WindowReport) -> WindowReport:
        """Combine two reports (e.g. per-file reports into a run total)."""
        return WindowReport(
            window=max(self.window, other.window),
            chunks=self.chunks + other.chunks,
            over_window=self.over_window + other.over_window,
            truncated_tokens=self.truncated_tokens + other.truncated_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
            max_tokens=max(self.max_tokens, other.max_tokens),
        )

    __add__ = merge

    def as_dict(self) -> dict:
        return asdict(self)


def window_report(
    chunks: Iterable,
    *,
    counter: TokenCounter | None = None,
    recount: bool = True,
) -> WindowReport:
    """Count chunks over the model window and the tokens the encoder would drop.

    Measured on ``Chunk.text`` — what is embedded — with special tokens. With
    ``recount=False`` the chunks' ``token_count`` is trusted instead (it is set
    by :func:`finalize_chunks` from the same counter), which costs nothing.
    """
    counter = counter or get_token_counter()
    chunks = list(chunks)
    if recount:
        counts = counter.count_many([c.text for c in chunks])
    else:
        counts = [int(c.token_count or 0) for c in chunks]
    report = WindowReport(window=counter.window, chunks=len(counts))
    for n in counts:
        report.total_tokens += n
        report.max_tokens = max(report.max_tokens, n)
        if n > counter.window:
            report.over_window += 1
            report.truncated_tokens += n - counter.window
    return report


def make_budget(
    chunk_size: int | None,
    chunk_overlap: int | None,
    budget: Budget | None = None,
) -> Budget:
    """The chunkers' shared constructor: reuse ``budget`` when one is passed."""
    return budget if budget is not None else Budget(chunk_size, chunk_overlap)


__all__ = [
    "Budget",
    "DEFAULT_CHUNK_OVERLAP",
    "WindowReport",
    "cut_by_tokens",
    "finalize_chunks",
    "make_budget",
    "pack",
    "split_text",
    "split_text_counted",
    "window_report",
]
