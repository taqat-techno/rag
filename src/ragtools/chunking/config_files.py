"""Chunking for structured config / data files.

Handles json, yaml/yml, toml, xml, ini, dockerfile, requirements.txt, .env and
similar. The aim is structure-aware grouping (top-level keys, sections, or
directives) packed up to ``chunk_size`` tokens, falling back to line packing
when the structure can't be parsed cheaply.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ragtools.chunking.budget import Budget, finalize_chunks, split_text_counted
from ragtools.chunking.common import HEADER_SEP, build_chunk, chunk_header
from ragtools.chunking.languages import CONFIG
from ragtools.models import Chunk
from ragtools.secret_scan import redact_text


def chunk_config_file(
    file_path: Path,
    project_id: str,
    relative_path: str,
    language: str,
    *,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
    module: str = "",
    budget: Budget | None = None,
) -> list[Chunk]:
    """Chunk a config/data file into structure-aware chunks.

    Sizes are real model tokens of ``Chunk.text`` (header included); ``None`` =
    the model window, never more. A single segment (one JSON key, one section)
    larger than the window is split by lines, keeping its label as the heading.
    """
    budget = budget or Budget(chunk_size, chunk_overlap)
    module = module or project_id
    source = file_path.read_text(encoding="utf-8", errors="replace")
    # Redact the WHOLE source before any split. The indexer redacts each chunk
    # too, but a rule can only match text that is in one chunk: a PEM block
    # (BEGIN..END) or a key = value pair cut across a boundary would pass it.
    # Real-token sizing splits far more often than the old estimate did.
    source = redact_text(source)
    if not source.strip():
        return []

    if language == "json":
        segments = _json_segments(source)
    elif language in ("yaml",):
        segments = _yaml_segments(source)
    elif language in ("toml", "ini", "dotenv"):
        segments = _section_segments(source)
    else:
        # xml, dockerfile, requirements, makefile, and any fallback → line packing
        segments = _line_segments(source)

    if not segments:
        segments = _line_segments(source)

    chunks = _pack(
        segments,
        project_id=project_id,
        relative_path=relative_path,
        language=language,
        module=module,
        file_name=Path(relative_path).name,
        extension=file_path.suffix.lower(),
        budget=budget,
    )
    return finalize_chunks(chunks, budget)


# --- segment producers: each returns list[(label, text, symbols)] ---


def _json_segments(source: str) -> list[tuple[str, str, list[str]]]:
    try:
        data = json.loads(source)
    except (json.JSONDecodeError, ValueError):
        return []
    if not isinstance(data, dict):
        return [("", source.strip(), [])]
    segments = []
    for key, value in data.items():
        text = json.dumps({key: value}, indent=2, ensure_ascii=False)
        segments.append((str(key), text, [str(key)]))
    return segments


_YAML_TOP_KEY_RE = re.compile(r"^([A-Za-z0-9_.-]+):")


def _yaml_segments(source: str) -> list[tuple[str, str, list[str]]]:
    lines = source.split("\n")
    segments: list[tuple[str, str, list[str]]] = []
    current_key = ""
    buf: list[str] = []

    def flush() -> None:
        text = "\n".join(buf).strip("\n")
        if text.strip():
            segments.append((current_key, text, [current_key] if current_key else []))

    for line in lines:
        m = _YAML_TOP_KEY_RE.match(line)
        if m:  # new top-level key starts
            if buf:
                flush()
            buf = []
            current_key = m.group(1)
        buf.append(line)
    if buf:
        flush()
    return segments


_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")


def _section_segments(source: str) -> list[tuple[str, str, list[str]]]:
    """TOML/INI sections delimited by ``[section]`` headers."""
    lines = source.split("\n")
    segments: list[tuple[str, str, list[str]]] = []
    current = "preamble"
    buf: list[str] = []

    def flush() -> None:
        text = "\n".join(buf).strip("\n")
        if text.strip():
            segments.append((current, text, [current]))

    for line in lines:
        m = _SECTION_RE.match(line)
        if m:
            if buf:
                flush()
            buf = [line]
            current = m.group(1)
        else:
            buf.append(line)
    if buf:
        flush()
    return segments


def _line_segments(source: str) -> list[tuple[str, str, list[str]]]:
    """Unstructured config (xml, dockerfile, ...): blank-line-separated blocks.

    Packing them into chunks — and splitting any block too large for one, by
    lines — is :func:`_pack`'s job, in real tokens.
    """
    blocks = re.split(r"\n\s*\n", source)
    return [("", b.strip("\n"), []) for b in blocks if b.strip()]


def _pack(
    segments: list[tuple[str, str, list[str]]],
    *,
    project_id: str,
    relative_path: str,
    language: str,
    module: str,
    file_name: str,
    extension: str,
    budget: Budget,
) -> list[Chunk]:
    chunks: list[Chunk] = []
    index = 0

    buf_text: list[str] = []
    buf_counts: list[int] = []
    buf_labels: list[str] = []
    buf_symbols: list[str] = []
    sep_n = budget.body("\n\n")

    def header_for(labels: list[str]) -> str:
        headings = [lbl for lbl in labels if lbl][:4]
        return budget.fit_header(chunk_header(language, file_name, headings))

    def cost(counts: list[int], labels: list[str]) -> int:
        h = header_for(labels)
        prefix = f"{h}{HEADER_SEP}" if h else ""
        return budget.specials + budget.body(prefix) + sum(counts) + sep_n * max(0, len(counts) - 1)

    def emit() -> None:
        nonlocal index, buf_text, buf_counts, buf_labels, buf_symbols
        raw = "\n\n".join(buf_text).strip()
        if raw:
            headings = [lbl for lbl in buf_labels if lbl][:4]
            chunks.append(build_chunk(
                project_id=project_id,
                file_path=relative_path,
                chunk_index=index,
                raw_text=raw,
                language=language,
                chunk_type=CONFIG,
                file_name=file_name,
                extension=extension,
                module=module,
                headings=headings,
                symbols=_dedup(buf_symbols),
                header=header_for(buf_labels),
            ))
            index += 1
        buf_text = []
        buf_counts = []
        buf_labels = []
        buf_symbols = []

    def add(label: str, text: str, symbols: list[str], n: int) -> None:
        buf_text.append(text)
        buf_counts.append(n)
        if label:
            buf_labels.append(label)
        buf_symbols.extend(symbols)

    for (label, text, symbols), n in zip(segments, budget.body_many([t for _, t, _ in segments])):
        own = [label] if label else []
        if cost([n], own) > budget.size:
            # One segment larger than a chunk: emit what is buffered, then this
            # segment alone, split by lines under its own label.
            emit()
            h = header_for(own)
            room = budget.room(f"{h}{HEADER_SEP}" if h else "")
            for piece, pn in split_text_counted(text, room, budget, levels=("paragraph", "line")):
                add(label, piece, symbols, pn)
                emit()
            continue
        if buf_text and cost(buf_counts + [n], buf_labels + own) > budget.size:
            emit()
        add(label, text, symbols, n)

    emit()
    return chunks


def _dedup(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for it in items:
        if it and it not in seen:
            seen.add(it)
            out.append(it)
    return out
