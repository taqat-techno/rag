"""Frontmatter and metadata extraction from Markdown files."""

from pathlib import Path
from typing import Any

import frontmatter


def extract_frontmatter(file_path: Path) -> tuple[dict[str, Any], str]:
    """Extract YAML frontmatter and body content from a Markdown file.

    Returns: (metadata_dict, body_content_string)
    If no frontmatter exists or parsing fails, returns ({}, full_content).
    """
    try:
        post = frontmatter.load(str(file_path))
        return dict(post.metadata), post.content
    except Exception:
        # Frontmatter parsing failed (malformed YAML) — treat as no frontmatter
        content = file_path.read_text(encoding="utf-8", errors="replace")
        return {}, content


def estimate_tokens(text: str) -> int:
    """Estimate token count using word count as proxy (``words * 1.33``).

    NOT used for chunk sizing any more, and must not be: it undercounts the
    model's real WordPiece tokens badly (on this repository 85% of Python
    chunks sized by it overflowed the 256-token window, so their tail was
    never embedded). Chunk sizes come from ``embedding.tokenizer`` via
    ``chunking.budget``. Kept only as a cheap, model-free approximation.
    """
    words = len(text.split())
    return int(words * 1.33)
