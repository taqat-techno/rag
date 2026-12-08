"""Heading-aware Markdown chunking.

Sizes are real tokens of the embedding model, measured on ``Chunk.text`` — the
heading path plus the body, special tokens included — and no chunk exceeds the
model window (see ``chunking/budget.py``).
"""

import hashlib
import re
from pathlib import Path

from ragtools.chunking.budget import Budget, finalize_chunks, split_text
from ragtools.chunking.common import redact_keep_lines
from ragtools.chunking.metadata import extract_frontmatter
from ragtools.models import Chunk

# Pre-compiled regex patterns for hot paths
_HEADING_RE = re.compile(r'^(#{1,6})\s+(.+)$', re.MULTILINE)

_PREFIX_SEP = "\n\n"


def chunk_markdown_file(
    file_path: Path,
    project_id: str,
    relative_path: str,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
    *,
    budget: Budget | None = None,
) -> list[Chunk]:
    """Chunk a Markdown file into semantically meaningful pieces.

    Strategy:
    1. Extract frontmatter (if any)
    2. Split content into sections by heading boundaries
    3. For each section, if heading path + section fit the budget, emit one chunk
    4. Otherwise split at paragraph, then sentence, then line boundaries (then by
       tokens, for a single unbreakable line) with overlap
    5. Prepend heading hierarchy to each chunk's text field
    6. Store raw text (without headings) in raw_text field

    Args:
        file_path: Absolute path to the .md file
        project_id: Project identifier
        relative_path: Path relative to content root (for storage)
        chunk_size: Largest ``Chunk.text`` in real model tokens, special tokens
            included. ``None`` = the model window; never more than the window.
        chunk_overlap: Overlap in real tokens between pieces of a split section.
            ``None`` = ``budget.DEFAULT_CHUNK_OVERLAP``.
        budget: A prepared :class:`Budget` (overrides the two sizes).

    Returns: list of Chunk objects
    """
    budget = budget or Budget(chunk_size, chunk_overlap)
    metadata, body = extract_frontmatter(file_path)
    # Redact the WHOLE source before any split. The indexer redacts each chunk
    # too, but a rule can only match text that is in one chunk: a PEM block
    # (BEGIN..END) or a key = value pair cut across a boundary would pass it.
    # Real-token sizing splits far more often than the old estimate did.
    body = redact_keep_lines(body)
    sections = _split_by_headings(body)

    chunks = []
    chunk_index = 0

    for headings, section_text in sections:
        section_text = section_text.strip()
        if not section_text:
            continue

        prefix = _prefix_for(headings, budget)
        room = budget.room(prefix)
        for sub_text in split_text(section_text, room, budget):
            chunks.append(_make_chunk(
                project_id=project_id,
                file_path=relative_path,
                chunk_index=chunk_index,
                raw_text=sub_text,
                headings=headings,
                prefix=prefix,
            ))
            chunk_index += 1

    return finalize_chunks(chunks, budget)


def _prefix_for(headings: list[str], budget: Budget) -> str:
    """The heading-path prefix of ``Chunk.text`` (``A > B`` + blank line), or ``""``."""
    if not headings:
        return ""
    heading_names = [h.lstrip("#").strip() for h in headings]
    return budget.fit_header(" > ".join(heading_names)) + _PREFIX_SEP


def _split_by_headings(content: str) -> list[tuple[list[str], str]]:
    """Split markdown content into sections by heading boundaries.

    Returns list of (heading_hierarchy, section_text) tuples.
    Content before the first heading gets an empty heading list.

    Heading hierarchy tracks the current nesting:
    - "## Foo" → ["## Foo"]
    - "### Bar" under "## Foo" → ["## Foo", "### Bar"]
    - "## Baz" resets → ["## Baz"]
    """
    # Find all heading positions
    headings_found = []
    for match in _HEADING_RE.finditer(content):
        level = len(match.group(1))
        title = match.group(2).strip()
        start = match.start()
        end = match.end()
        headings_found.append((level, title, start, end))

    if not headings_found:
        # No headings — entire content is one section
        return [([], content)]

    sections = []
    current_hierarchy: list[tuple[int, str]] = []

    # Content before first heading
    pre_content = content[:headings_found[0][2]].strip()
    if pre_content:
        sections.append(([], pre_content))

    for i, (level, title, start, end) in enumerate(headings_found):
        # Update hierarchy: remove headings at same or deeper level
        current_hierarchy = [
            (l, t) for l, t in current_hierarchy if l < level
        ]
        current_hierarchy.append((level, title))

        # Extract section text (between this heading and next heading)
        if i + 1 < len(headings_found):
            section_text = content[end:headings_found[i + 1][2]]
        else:
            section_text = content[end:]

        section_text = section_text.strip()

        # Format heading hierarchy as list of strings
        hierarchy = [f"{'#' * l} {t}" for l, t in current_hierarchy]

        if section_text:
            sections.append((hierarchy, section_text))

    return sections


def _make_chunk(
    project_id: str,
    file_path: str,
    chunk_index: int,
    raw_text: str,
    headings: list[str],
    prefix: str,
) -> Chunk:
    """Create a Chunk with deterministic ID and heading-enriched text.

    ``token_count`` is set to the real count by ``finalize_chunks``.
    """
    return Chunk(
        chunk_id=_make_chunk_id(project_id, file_path, chunk_index),
        project_id=project_id,
        file_path=file_path,
        chunk_index=chunk_index,
        text=prefix + raw_text,
        raw_text=raw_text,
        headings=headings,
        token_count=0,
    )


def _make_chunk_id(project_id: str, file_path: str, chunk_index: int) -> str:
    """Generate deterministic chunk ID as a valid UUID string.

    Qdrant requires string point IDs to be valid UUIDs.
    We take the first 32 hex chars of the SHA256 hash and format as UUID.
    """
    raw = f"{project_id}::{file_path}::{chunk_index}"
    hex32 = hashlib.sha256(raw.encode()).hexdigest()[:32]
    return f"{hex32[:8]}-{hex32[8:12]}-{hex32[12:16]}-{hex32[16:20]}-{hex32[20:32]}"
