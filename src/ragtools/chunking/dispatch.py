"""chunk_file — route a file to the right chunker based on its classification.

This is the single entry point the indexing pipeline should call. It replaces
direct calls to ``chunk_markdown_file`` so that source code and config files
are chunked with structure awareness while documentation keeps the existing
heading-based behavior.
"""

from __future__ import annotations

from pathlib import Path

from ragtools.chunking.anchors import attribute_line_spans
from ragtools.chunking.budget import Budget
from ragtools.chunking.code import chunk_code_file
from ragtools.chunking.config_files import chunk_config_file
from ragtools.chunking.hygiene import filter_chunks
from ragtools.chunking.languages import CODE, CONFIG, DOCUMENTATION, classify_file
from ragtools.chunking.markdown import chunk_markdown_file
from ragtools.models import Chunk


def chunk_file(
    file_path: Path,
    project_id: str,
    relative_path: str,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
) -> list[Chunk]:
    """Chunk any supported file, routing by classification.

    - documentation (md/README/text) → heading-aware markdown chunker
    - code (py/js/ts/java/go/...)     → code-aware chunker
    - config (json/yaml/toml/xml/...) → config chunker

    Unsupported files return an empty list. ``project_id`` doubles as the
    module label stored on each chunk.

    Sizes are real tokens of the embedding model, measured on ``Chunk.text``
    (context header + body, special tokens included). ``chunk_size`` is a
    target that is never allowed past the model window; ``None`` means the
    window itself. ``chunk_overlap`` is in real tokens; ``None`` means
    ``budget.DEFAULT_CHUNK_OVERLAP``. No chunk returned exceeds the window
    (``chunking/budget.py``), and ``token_count`` is the real count.

    Raises ``embedding.tokenizer.TokenizerUnavailable`` when the model's
    tokenizer cannot be loaded: chunks are never sized by a guess.
    """
    file_path = Path(file_path)
    fc = classify_file(file_path)
    if fc is None:
        return []
    budget = Budget(chunk_size, chunk_overlap)

    if fc.chunk_type == DOCUMENTATION:
        chunks = chunk_markdown_file(
            file_path=file_path,
            project_id=project_id,
            relative_path=relative_path,
            budget=budget,
        )
        # markdown chunker predates the metadata fields — enrich them here.
        for c in chunks:
            c.language = fc.language
            c.chunk_type = DOCUMENTATION
            c.file_name = file_path.name
            c.extension = fc.extension
            c.module = project_id
    elif fc.chunk_type == CODE:
        chunks = chunk_code_file(
            file_path=file_path,
            project_id=project_id,
            relative_path=relative_path,
            language=fc.language,
            module=project_id,
            budget=budget,
        )
    elif fc.chunk_type == CONFIG:
        chunks = chunk_config_file(
            file_path=file_path,
            project_id=project_id,
            relative_path=relative_path,
            language=fc.language,
            module=project_id,
            budget=budget,
        )
    else:
        return []

    # Drop content-free chunks (separators, near-empty doc fragments) before
    # they are embedded or stored — generic across all chunkers.
    chunks = filter_chunks(chunks)
    # Attach 1-based line spans for provenance (jump-to-file:line).
    attribute_line_spans(chunks, file_path)
    return chunks
