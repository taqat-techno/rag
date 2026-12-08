"""Shared chunk-construction helpers used by all chunkers.

Keeps the deterministic chunk-ID algorithm and the Chunk builder in one place
so the markdown, code, and config chunkers stay consistent.
"""

from __future__ import annotations

import hashlib

from ragtools.models import Chunk

#: Between a chunk's context header and its body, in ``Chunk.text``.
HEADER_SEP = "\n\n"


def chunk_header(language: str, file_name: str, headings: list[str] | None) -> str:
    """The context header ``build_chunk`` prepends: ``language file_name > a > b``."""
    header = " ".join(b for b in [language, file_name] if b)
    if headings:
        header = f"{header} > {' > '.join(headings)}" if header else " > ".join(headings)
    return header


def make_chunk_id(project_id: str, file_path: str, chunk_index: int) -> str:
    """Generate a deterministic chunk ID as a valid UUID string.

    Identical algorithm to ``chunking.markdown._make_chunk_id`` — Qdrant
    requires string point IDs to be valid UUIDs, so we take the first 32 hex
    chars of the SHA256 hash and format as a UUID.
    """
    raw = f"{project_id}::{file_path}::{chunk_index}"
    hex32 = hashlib.sha256(raw.encode()).hexdigest()[:32]
    return f"{hex32[:8]}-{hex32[8:12]}-{hex32[12:16]}-{hex32[16:20]}-{hex32[20:32]}"


def build_chunk(
    *,
    project_id: str,
    file_path: str,
    chunk_index: int,
    raw_text: str,
    language: str,
    chunk_type: str,
    file_name: str,
    extension: str,
    module: str,
    headings: list[str] | None = None,
    class_name: str | None = None,
    function_name: str | None = None,
    symbols: list[str] | None = None,
    imports: list[str] | None = None,
    exports: list[str] | None = None,
    signature: str = "",
    header: str | None = None,
) -> Chunk:
    """Construct a fully-populated Chunk.

    The embedded ``text`` field is enriched with a lightweight context header
    (``language file_name > symbol path``) so the embedding captures where the
    chunk lives, while ``raw_text`` keeps the original content for display.

    ``header`` overrides the computed header: the chunkers pass the one they
    budgeted for (see :func:`chunk_header`), so the text they measured is the
    text that is embedded. ``token_count`` is left at 0 here and set to the real
    count, in one batch per file, by ``budget.finalize_chunks``.
    """
    headings = headings or []
    symbols = symbols or []

    if header is None:
        header = chunk_header(language, file_name, headings)

    text = f"{header}{HEADER_SEP}{raw_text}" if header else raw_text

    return Chunk(
        chunk_id=make_chunk_id(project_id, file_path, chunk_index),
        project_id=project_id,
        file_path=file_path,
        chunk_index=chunk_index,
        text=text,
        raw_text=raw_text,
        headings=headings,
        token_count=0,
        file_name=file_name,
        extension=extension,
        language=language,
        chunk_type=chunk_type,
        module=module,
        class_name=class_name,
        function_name=function_name,
        symbols=symbols,
        imports=imports or [],
        exports=exports or [],
        signature=signature,
    )
