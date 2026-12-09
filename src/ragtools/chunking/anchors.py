"""Generic, chunker-agnostic line attribution.

Assigns each chunk a 1-based ``line_start``/``line_end`` by locating its raw text
in the source file. Works for any chunker (markdown / code / config) without
per-chunker surgery. Approximate — provenance is a *lead* (jump-to-file:line),
not an authoritative index — and degrades to 0 (unknown) when the text can't be
located (e.g. a chunk whose text was transformed).
"""

from __future__ import annotations

from pathlib import Path

# How many leading chars of a chunk to use as the search needle. Long enough to
# disambiguate, short enough to survive minor trailing differences.
_NEEDLE_LEN = 120

#: Second line of a continuation piece (``code._CONT_MARK`` on its own line).
_CONTINUED = "\n# ... (continued)\n"


def attribute_line_spans(chunks, file_path: Path | str):
    """Set ``line_start``/``line_end`` on each chunk in file order. Mutates and
    returns ``chunks``."""
    try:
        content = Path(file_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return chunks
    # The chunkers build chunks from the source redacted with the line count
    # preserved; search the same text, so a chunk that starts with a redacted
    # value is still found and its line numbers are the file's.
    from ragtools.chunking.common import redact_keep_lines

    content = redact_keep_lines(content)

    cursor = 0  # monotonic: chunks are emitted in file order
    for c in chunks:
        raw = c.raw_text or ""
        # A continuation piece of a split unit starts with the unit's signature
        # and a marker line, which are not in the file at that place: locate
        # (and count the lines of) the body the piece actually holds.
        marker = raw.find(_CONTINUED)
        if 0 <= marker and "\n" not in raw[:marker]:
            raw = raw[marker + len(_CONTINUED):]
        needle = raw.strip()[:_NEEDLE_LEN]
        # Packed units are joined with one blank line whatever the file had
        # between them (PEP 8 puts two between top-level definitions), so a
        # needle that crosses a join is not in the file. Stop at the first one.
        head = needle.split("\n\n", 1)[0]
        if len(head.strip()) >= 8:
            needle = head
        if not needle:
            continue
        idx = content.find(needle, cursor)
        if idx < 0:
            idx = content.find(needle)  # fall back to a global search
        if idx < 0:
            continue
        c.line_start = content.count("\n", 0, idx) + 1
        c.line_end = c.line_start + raw.count("\n")
        cursor = idx + len(needle)
    return chunks
