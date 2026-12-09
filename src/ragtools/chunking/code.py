"""Code-aware chunking for source files.

Strategy
--------
Source files are split into *units* — semantically whole constructs such as a
class, a function/method, an import block, a constant block, or a comment
block. Units are then packed into chunks up to the token budget **without
splitting a unit across chunks** whenever possible. Sizes are real tokens of the
embedding model measured on ``Chunk.text`` (context header + body, special
tokens included), and no chunk exceeds the model window (``chunking/budget.py``).

A unit that does not fit on its own is split at the finest structural boundary
that makes it fit, with its signature repeated at the top of every continuation:
  - a Python class → its header and one unit per method (methods stay whole);
  - a Python function → groups of top-level body statements;
  - a brace block (class, function, …) → member-level blocks (depth 1);
  - anything else → lines; a single line longer than the budget → token cuts.

Per language:
  - **python**  — parsed with the stdlib ``ast`` (precise: classes, methods,
    functions, decorators, imports, constants, docstrings). Falls back to the
    generic splitter on syntax errors.
  - **brace languages** (js/ts/tsx/jsx/java/go/csharp/php/css/scss) — a
    brace-depth scanner keeps each top-level ``{ ... }`` block intact and
    classifies it (class / interface / enum / function / rule).
  - **sql** — split on statement boundaries (``;``).
  - **shell / html / other** — paragraph + size packing.

Symbols (classes, functions, methods, interfaces, enums, imports, decorators,
constants) are extracted into chunk metadata for retrieval.
"""

from __future__ import annotations

import ast
import re
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ragtools.chunking.budget import Budget, _cut_counted, finalize_chunks, pack
from ragtools.chunking.common import HEADER_SEP, build_chunk, chunk_header, redact_keep_lines
from ragtools.chunking.languages import CODE, COMMENT
from ragtools.models import Chunk

#: Marks a continuation piece of a split unit, after the repeated signature.
_CONT_MARK = "# ... (continued)"


@dataclass
class CodeUnit:
    """A semantically whole piece of source code."""

    text: str
    kind: str  # imports | class | function | method | constant | comment | rule | statement | code
    name: str | None = None
    class_name: str | None = None
    chunk_type: str = CODE
    symbols: list[str] = field(default_factory=list)
    signature: str | None = None  # declaration line for function/class units
    #: Smaller whole units this one is made of (a Python class → header +
    #: methods). Used, in place of the unit, only when it does not fit the budget.
    parts: list[CodeUnit] | None = None
    #: Structural pieces of ``text`` in order (``"\n".join(segments)`` is the
    #: text): where an oversized unit may be cut. ``None`` = derive (member
    #: blocks for brace languages, else lines).
    segments: list[str] | None = None


# ---------------------------------------------------------------------------
# Language parser registry (extensible)
# ---------------------------------------------------------------------------
#
# A language extractor turns source text into a list of CodeUnit. Register one
# with ``register_language(language, extractor)`` to add a language WITHOUT
# editing ``chunk_code_file``. Built-ins are registered at the bottom of this
# module; anything unregistered falls back to the generic paragraph splitter.

ExtractorFn = Callable[[str, str], "list[CodeUnit]"]

_LANGUAGE_EXTRACTORS: dict[str, ExtractorFn] = {}


def register_language(language: str, extractor: ExtractorFn) -> None:
    """Register a unit extractor for ``language``.

    ``extractor(source, language) -> list[CodeUnit]``. Re-registering overrides
    the previous extractor (useful for custom parsers and tests).
    """
    _LANGUAGE_EXTRACTORS[language] = extractor


def get_language_extractor(language: str) -> ExtractorFn | None:
    """Return the registered extractor for ``language``, or None."""
    return _LANGUAGE_EXTRACTORS.get(language)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def chunk_code_file(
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
    """Chunk a source-code file into structure-aware chunks.

    ``chunk_size`` is the largest ``Chunk.text`` in real model tokens (special
    tokens included); ``None`` = the model window, and it is never more than the
    window. ``chunk_overlap`` is in real tokens; ``None`` = the default.
    """
    budget = budget or Budget(chunk_size, chunk_overlap)
    module = module or project_id
    original = file_path.read_text(encoding="utf-8", errors="replace")
    # Redact the WHOLE source before any split. The indexer redacts each chunk
    # too, but a rule can only match text that is in one chunk: a PEM block
    # (BEGIN..END) or a key = value pair cut across a boundary would pass it.
    # Real-token sizing splits far more often than the old estimate did.
    # The line count is preserved, so line N here is line N of the file.
    source = redact_keep_lines(original)
    if not source.strip():
        return []

    extractor = _LANGUAGE_EXTRACTORS.get(language)
    if extractor is _python_extractor:
        # A redaction can make valid Python unparseable (``token = abc123...``
        # becomes ``token = ***REDACTED:...***``); structure then comes from
        # the original source, text from the redacted lines.
        units = _extract_python_units(source, parse_source=original)
    elif extractor:
        units = extractor(source, language)
    else:
        units = _extract_generic_units(source)

    if not units:
        units = _extract_generic_units(source)

    chunks = _pack_units(
        units,
        project_id=project_id,
        relative_path=relative_path,
        language=language,
        module=module,
        file_name=Path(relative_path).name,
        extension=file_path.suffix.lower(),
        budget=budget,
    )
    return finalize_chunks(chunks, budget)


# ---------------------------------------------------------------------------
# Python (ast-based)
# ---------------------------------------------------------------------------


def _extract_python_units(source: str, parse_source: str | None = None) -> list[CodeUnit]:
    """Units of ``source``. ``parse_source`` — the same file before redaction,
    with the same line count — is parsed instead when ``source`` does not parse;
    every unit's TEXT is still taken from ``source``'s lines."""
    from_original = False
    try:
        tree = ast.parse(source)
    except SyntaxError:
        if parse_source is None or len(parse_source.splitlines()) != len(source.splitlines()):
            return _extract_generic_units(source)
        try:
            tree = ast.parse(parse_source)
        except SyntaxError:
            return _extract_generic_units(source)
        from_original = True

    lines = source.splitlines()
    units: list[CodeUnit] = []

    # Module docstring → comment unit.
    docstring = ast.get_docstring(tree)
    if docstring and from_original:
        from ragtools.secret_scan import redact_text

        docstring = redact_text(docstring)  # the AST holds the unredacted value
    if docstring:
        units.append(CodeUnit(text=docstring, kind="comment", chunk_type=COMMENT))

    import_segs: list[str] = []
    import_symbols: list[str] = []
    const_segs: list[str] = []
    const_symbols: list[str] = []

    def flush_imports() -> None:
        if import_segs:
            units.append(CodeUnit(
                text="\n".join(import_segs),
                kind="imports",
                name="imports",
                symbols=list(import_symbols),
            ))
            import_segs.clear()
            import_symbols.clear()

    def flush_consts() -> None:
        if const_segs:
            units.append(CodeUnit(
                text="\n".join(const_segs),
                kind="constant",
                name="constants",
                symbols=list(const_symbols),
            ))
            const_segs.clear()
            const_symbols.clear()

    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            flush_consts()
            import_segs.append(_segment(lines, node))
            import_symbols.extend(_import_names(node))
        elif isinstance(node, ast.ClassDef):
            flush_imports()
            flush_consts()
            units.extend(_python_class_units(lines, source, node))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            flush_imports()
            flush_consts()
            units.append(_python_function_unit(lines, node, class_name=None))
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            flush_imports()
            names = _assign_names(node)
            const_segs.append(_segment(lines, node))
            const_symbols.extend(names)
        elif isinstance(node, ast.Expr) and isinstance(getattr(node, "value", None), ast.Constant):
            # standalone string/docstring expression — skip (handled above) or treat as comment
            continue
        else:
            flush_imports()
            flush_consts()
            seg = _segment(lines, node)
            if seg.strip():
                units.append(CodeUnit(text=seg, kind="code"))

    flush_imports()
    flush_consts()
    return units


def _python_class_units(lines: list[str], source: str, node: ast.ClassDef) -> list[CodeUnit]:
    """Return the class as one unit; its ``parts`` (header + methods) are used
    in its place only when the whole class does not fit the token budget.

    Whether it fits is decided at packing time, in real tokens with the context
    header — not here, where the old code kept a class whole up to a hard-coded
    1,200 *estimated* tokens, almost five model windows.
    """
    class_seg = _segment(lines, node, with_decorators=True)
    class_name = node.name
    decorators = _decorator_names(node)
    method_names = [
        n.name for n in node.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    symbols = [class_name] + decorators + method_names
    sig = lines[node.lineno - 1].strip() if 0 < node.lineno <= len(lines) else None

    unit = CodeUnit(
        text=class_seg,
        kind="class",
        name=class_name,
        class_name=class_name,
        symbols=symbols,
        signature=sig,
    )
    if method_names:
        unit.parts = _python_class_parts(lines, node, decorators, sig)
    return [unit]


def _node_start(node: ast.AST) -> int:
    """First line of ``node``, decorators included (1-based)."""
    start = getattr(node, "lineno", 1)
    decos = getattr(node, "decorator_list", None) or []
    if decos:
        start = min(start, decos[0].lineno)
    return start


def _lines_text(lines: list[str], start: int, end: int) -> str:
    """Lines ``start..end`` (1-based, inclusive) without blank edge lines."""
    block = lines[start - 1:end]
    while block and not block[0].strip():
        block.pop(0)
    while block and not block[-1].strip():
        block.pop()
    return "\n".join(block)


def _python_class_parts(
    lines: list[str],
    node: ast.ClassDef,
    decorators: list[str],
    sig: str | None,
) -> list[CodeUnit]:
    """Header + one unit per method, covering EVERY line of the class.

    Statements between methods (attributes, nested classes) and the comments
    above a method are kept: the previous large-class path took only the lines
    before the first method plus the methods, and dropped the rest.
    """
    class_name = node.name
    body = node.body
    first_method = next(
        i for i, n in enumerate(body) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    )
    first_start = _node_start(body[first_method])
    header_text = _lines_text(lines, _node_start(node), first_start - 1)
    parts: list[CodeUnit] = [CodeUnit(
        text=header_text or f"class {class_name}:",
        kind="class",
        name=class_name,
        class_name=class_name,
        symbols=[class_name] + decorators,
        signature=sig,
    )]
    prev_end = first_start - 1
    pending_start: int | None = None
    pending_end = 0

    def flush_pending() -> None:
        nonlocal pending_start
        if pending_start is not None:
            text = _lines_text(lines, pending_start, pending_end)
            if text.strip():
                parts.append(CodeUnit(
                    text=text, kind="class", name=class_name, class_name=class_name,
                    symbols=[], signature=sig,
                ))
            pending_start = None

    for stmt in body[first_method:]:
        start = prev_end + 1  # leading comments / blank lines belong to the next unit
        end = getattr(stmt, "end_lineno", None) or stmt.lineno
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            flush_pending()
            parts.append(_python_function_unit(lines, stmt, class_name=class_name, start=start))
        else:
            if pending_start is None:
                pending_start = start
            pending_end = end
        prev_end = end
    flush_pending()
    return parts


def _python_function_unit(
    lines: list[str],
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    class_name: str | None,
    start: int | None = None,
) -> CodeUnit:
    """A function/method unit; ``segments`` group its top-level body statements.

    ``start`` (1-based) extends the unit upwards over comment lines that precede
    the definition inside a class.
    """
    own_start = _node_start(node)
    start = own_start if start is None else min(start, own_start)
    end = getattr(node, "end_lineno", None) or node.lineno
    seg = _lines_text(lines, start, end) if start < own_start else _segment(lines, node, with_decorators=True)
    decorators = _decorator_names(node)
    sig = lines[node.lineno - 1].strip() if 0 < node.lineno <= len(lines) else None
    # Cut points: the start of each top-level statement of the body.
    seg_lines = seg.split("\n")
    first_line = end - len(seg_lines) + 1  # 1-based line of seg_lines[0]
    cuts = sorted({_node_start(s) - first_line for s in node.body if _node_start(s) > first_line})
    bounds = [0] + [c for c in cuts if 0 < c < len(seg_lines)] + [len(seg_lines)]
    segments = ["\n".join(seg_lines[a:b]) for a, b in zip(bounds, bounds[1:]) if a < b]
    return CodeUnit(
        text=seg,
        kind="method" if class_name else "function",
        name=node.name,
        class_name=class_name,
        symbols=[node.name] + decorators,
        signature=sig,
        segments=segments,
    )


def _segment(lines: list[str], node: ast.AST, with_decorators: bool = False) -> str:
    """Extract the source lines for an AST node (1-based linenos)."""
    start = getattr(node, "lineno", 1)
    if with_decorators:
        decos = getattr(node, "decorator_list", []) or []
        if decos:
            start = min(start, decos[0].lineno)
    end = getattr(node, "end_lineno", start) or start
    return "\n".join(lines[start - 1:end]).rstrip()


def _import_names(node: ast.AST) -> list[str]:
    names: list[str] = []
    if isinstance(node, ast.Import):
        names = [a.asname or a.name for a in node.names]
    elif isinstance(node, ast.ImportFrom):
        mod = node.module or ""
        names = [f"{mod}.{a.name}" if mod else a.name for a in node.names]
    return names


def _assign_names(node: ast.AST) -> list[str]:
    names: list[str] = []
    if isinstance(node, ast.Assign):
        for t in node.targets:
            if isinstance(t, ast.Name):
                names.append(t.id)
    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        names.append(node.target.id)
    return names


def _decorator_names(node: ast.AST) -> list[str]:
    out: list[str] = []
    for d in getattr(node, "decorator_list", []) or []:
        name = _decorator_to_str(d)
        if name:
            out.append(f"@{name}")
    return out


def _decorator_to_str(d: ast.AST) -> str:
    if isinstance(d, ast.Name):
        return d.id
    if isinstance(d, ast.Attribute):
        return d.attr
    if isinstance(d, ast.Call):
        return _decorator_to_str(d.func)
    return ""


# ---------------------------------------------------------------------------
# Brace languages (heuristic depth scanner)
# ---------------------------------------------------------------------------

_STRING_RE = re.compile(r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`(?:\\.|[^`\\])*`""")
_LINE_COMMENT_RE = re.compile(r"//.*$|#.*$")

_CLASS_RE = re.compile(r"\b(class|interface|enum|struct|trait)\s+([A-Za-z_$][\w$]*)")
_FUNC_PATTERNS = [
    re.compile(r"\bfunction\s+([A-Za-z_$][\w$]*)"),          # function foo(
    re.compile(r"\bfunc\s+(?:\([^)]*\)\s*)?([A-Za-z_$][\w$]*)"),  # go: func foo( / func (r R) foo(
    re.compile(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*[:=].*=>"),  # const foo = () =>
    re.compile(r"\b(?:public|private|protected|internal|static|async|override|virtual|final)\b[^\n;{]*?\b([A-Za-z_$][\w$]*)\s*\("),
    re.compile(r"^([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*\{?"),    # bare method foo(...) {
]
_IMPORT_RE = re.compile(r"^\s*(import\b|export\b.*\bfrom\b|from\b|require\(|using\b|#include|package\b|use\b|@import\b)")


def _strip_code(line: str) -> str:
    """Remove string literals and line comments so braces inside them don't count."""
    no_strings = _STRING_RE.sub('""', line)
    return _LINE_COMMENT_RE.sub("", no_strings)


def _extract_brace_units(source: str, language: str) -> list[CodeUnit]:
    lines = source.split("\n")
    units: list[CodeUnit] = []
    buf: list[str] = []
    depth = 0
    opened_block = False

    def flush_block() -> None:
        nonlocal buf, opened_block
        text = "\n".join(buf).strip("\n")
        if text.strip():
            units.append(_classify_brace_unit(text, language))
        buf = []
        opened_block = False

    def flush_preamble() -> None:
        nonlocal buf
        text = "\n".join(buf).strip()
        if text:
            units.append(_classify_brace_unit(text, language))
        buf = []

    for raw in lines:
        buf.append(raw)
        code = _strip_code(raw)
        depth += code.count("{") - code.count("}")
        if depth < 0:
            depth = 0
        if depth == 0:
            if opened_block:
                flush_block()
            elif raw.strip() == "":
                flush_preamble()
        else:
            opened_block = True

    flush_preamble()
    return units


def _classify_brace_unit(text: str, language: str) -> CodeUnit:
    first = _first_code_line(text)

    # Import / top-level statement block (no block opened).
    if "{" not in _strip_code(text) and _IMPORT_RE.search(first):
        symbols = _scan_symbols(text)
        return CodeUnit(text=text, kind="imports", name="imports", symbols=symbols)

    # Prisma schema declarations (model / enum / type / view) — keyword isn't
    # `class`, so handle it explicitly (gated on language to avoid false hits).
    if language == "prisma":
        pm = _PRISMA_RE.search(first)
        if pm:
            keyword, name = pm.group(1), pm.group(2)
            return CodeUnit(
                text=text, kind=keyword, name=name,
                class_name=name if keyword in ("model", "view") else None,
                symbols=[name], signature=first,
            )

    m = _CLASS_RE.search(first)
    if m:
        keyword, name = m.group(1), m.group(2)
        kind = "class" if keyword in ("class", "struct", "trait") else keyword
        return CodeUnit(
            text=text, kind=kind, name=name,
            class_name=name if kind == "class" else None,
            symbols=_scan_symbols(text) or [name],
            signature=first,
        )

    for pat in _FUNC_PATTERNS:
        fm = pat.search(first)
        if fm:
            name = fm.group(1)
            return CodeUnit(text=text, kind="function", name=name, symbols=[name], signature=first)

    # CSS/SCSS rule, or unclassified block.
    if language in ("css", "scss") and "{" in first:
        selector = first.split("{")[0].strip()
        return CodeUnit(text=text, kind="rule", name=selector or None, symbols=[])

    return CodeUnit(text=text, kind="code", symbols=_scan_symbols(text))


def _first_code_line(text: str) -> str:
    for line in text.split("\n"):
        s = line.strip()
        if s and not s.startswith(("//", "#", "/*", "*", "<!--")):
            return s
    return text.strip().split("\n")[0] if text.strip() else ""


_PRISMA_RE = re.compile(r"\b(model|enum|type|view)\s+([A-Za-z_]\w*)")


def _scan_symbols(text: str) -> list[str]:
    symbols: list[str] = []
    for m in _CLASS_RE.finditer(text):
        symbols.append(m.group(2))
    # Patterns [0..3]: function / go-func / const-arrow / modifier-method. The
    # modifier-method pattern ([3]) is what surfaces class methods (e.g. an
    # `async sendSMS(...)`) as symbols so find_definition can resolve them.
    for pat in _FUNC_PATTERNS[:4]:
        for m in pat.finditer(text):
            symbols.append(m.group(1))
    # de-dup, preserve order
    seen: set[str] = set()
    out: list[str] = []
    for s in symbols:
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


# ---------------------------------------------------------------------------
# SQL
# ---------------------------------------------------------------------------

_SQL_NAME_RE = re.compile(
    r"\b(?:create|alter|drop)\s+(?:or\s+replace\s+)?(?:table|view|function|procedure|index|trigger|materialized\s+view)\s+(?:if\s+not\s+exists\s+)?[`\"\[]?([A-Za-z_][\w.]*)",
    re.IGNORECASE,
)


def _extract_sql_units(source: str) -> list[CodeUnit]:
    # Split on semicolons that terminate statements (naive but effective).
    statements = [s.strip() for s in source.split(";") if s.strip()]
    units: list[CodeUnit] = []
    for stmt in statements:
        m = _SQL_NAME_RE.search(stmt)
        name = m.group(1) if m else None
        units.append(CodeUnit(
            text=stmt + ";",
            kind="statement",
            name=name,
            symbols=[name] if name else [],
        ))
    return units


# ---------------------------------------------------------------------------
# Generic (shell, html, fallback)
# ---------------------------------------------------------------------------

_PARAGRAPH_RE = re.compile(r"\n\s*\n")
_SH_FUNC_RE = re.compile(r"^\s*(?:function\s+)?([A-Za-z_][\w]*)\s*\(\s*\)\s*\{")


def _extract_generic_units(source: str) -> list[CodeUnit]:
    paras = [p.strip("\n") for p in _PARAGRAPH_RE.split(source) if p.strip()]
    units: list[CodeUnit] = []
    for p in paras:
        m = _SH_FUNC_RE.search(p.split("\n", 1)[0])
        name = m.group(1) if m else None
        units.append(CodeUnit(
            text=p,
            kind="function" if name else "code",
            name=name,
            symbols=[name] if name else [],
        ))
    if not units and source.strip():
        units.append(CodeUnit(text=source.strip(), kind="code"))
    return units


# ---------------------------------------------------------------------------
# Packing units into chunks
# ---------------------------------------------------------------------------


def _pack_units(
    units: list[CodeUnit],
    *,
    project_id: str,
    relative_path: str,
    language: str,
    module: str,
    file_name: str,
    extension: str,
    budget: Budget,
) -> list[Chunk]:
    """Pack units into chunks, each at most ``budget.size`` real tokens of ``Chunk.text``.

    The cost of a candidate chunk is computed exactly as it will be embedded:
    special tokens + context header + units joined by blank lines.
    """
    chunks: list[Chunk] = []
    index = 0

    counts: dict[int, int] = {}
    for u, n in zip(units, budget.body_many([u.text for u in units])):
        counts[id(u)] = n
    sep_n = budget.body("\n\n")

    def ucount(u: CodeUnit) -> int:
        n = counts.get(id(u))
        if n is None:
            n = budget.body(u.text)
            counts[id(u)] = n
        return n

    def header_for(us: list[CodeUnit]) -> str:
        return budget.fit_header(chunk_header(language, file_name, _headings_for(us)))

    def prefix_for(us: list[CodeUnit]) -> str:
        h = header_for(us)
        return f"{h}{HEADER_SEP}" if h else ""

    def cost(us: list[CodeUnit]) -> int:
        return (budget.specials + budget.body(prefix_for(us))
                + sum(ucount(u) for u in us) + sep_n * (len(us) - 1))

    def emit(units_in_chunk: list[CodeUnit]) -> None:
        nonlocal index
        if not units_in_chunk:
            return
        raw_text = "\n\n".join(u.text for u in units_in_chunk).strip()
        if not raw_text:
            return
        headings = _headings_for(units_in_chunk)
        class_name, function_name = _names_for(units_in_chunk)
        symbols: list[str] = []
        imports: list[str] = []
        exports: list[str] = []
        for u in units_in_chunk:
            symbols.extend(u.symbols)
            if u.kind == "imports":
                imports.extend(u.symbols)
            if u.name and not u.name.startswith("_") and u.kind in (
                "class", "function", "method", "interface", "enum",
            ):
                exports.append(u.name)
        signature = next((u.signature for u in units_in_chunk if u.signature), "")
        chunk_type = _chunk_type_for(units_in_chunk)
        chunks.append(build_chunk(
            project_id=project_id,
            file_path=relative_path,
            chunk_index=index,
            raw_text=raw_text,
            language=language,
            chunk_type=chunk_type,
            file_name=file_name,
            extension=extension,
            module=module,
            headings=headings,
            class_name=class_name,
            function_name=function_name,
            symbols=_dedup(symbols),
            imports=_dedup(imports),
            exports=_dedup(exports),
            signature=signature,
            header=header_for(units_in_chunk),
        ))
        index += 1

    buffer: list[CodeUnit] = []

    def flush() -> None:
        nonlocal buffer
        emit(buffer)
        buffer = []

    def emit_split(unit: CodeUnit) -> None:
        for piece in _split_oversized(unit, budget, prefix_for([unit]), language):
            emit([piece])

    queue: deque[CodeUnit] = deque(units)
    while queue:
        unit = queue.popleft()
        fits_alone = cost([unit]) <= budget.size

        # Too big as a whole, but made of smaller whole units (a class and its
        # methods): use those instead — split at method boundaries.
        if not fits_alone and unit.parts:
            queue.extendleft(reversed(unit.parts))
            continue

        # Comment/docstring blocks stay as their own chunk so chunk_type=comment
        # is preserved and isn't absorbed into adjacent code.
        if unit.chunk_type == COMMENT:
            flush()
            if fits_alone:
                emit([unit])
            else:
                emit_split(unit)
            continue

        if not fits_alone:
            # Oversized single unit — flush buffer, then split this unit alone.
            flush()
            emit_split(unit)
            continue

        if buffer and cost(buffer + [unit]) > budget.size:
            flush()

        buffer.append(unit)

    flush()
    return chunks


def _brace_member_segments(text: str) -> list[str]:
    """Cut points of a brace block: wherever nesting returns to depth <= 1.

    Inside ``class X { ... }`` that is after each member (field, method, nested
    block); inside a function, after each top-level statement or block.
    """
    groups: list[str] = []
    cur: list[str] = []
    depth = 0
    for line in text.split("\n"):
        cur.append(line)
        code = _strip_code(line)
        depth = max(0, depth + code.count("{") - code.count("}"))
        if depth <= 1:
            groups.append("\n".join(cur))
            cur = []
    if cur:
        groups.append("\n".join(cur))
    return groups


def _split_oversized(
    unit: CodeUnit,
    budget: Budget,
    prefix: str,
    language: str,
) -> list[CodeUnit]:
    """Split a unit that does not fit, at structural boundaries, in real tokens.

    ``prefix`` is the context header the pieces will carry. Every piece after
    the first repeats the unit's signature (capped like a header) and a
    continuation marker. Cut points, coarsest first: the unit's ``segments``
    (statement groups / member blocks), then lines, then token cuts for a
    single line longer than the budget. Overlap is real tokens of trailing
    segments.
    """
    text = unit.text
    if unit.segments is not None:
        segments = unit.segments
    elif get_language_extractor(language) is _extract_brace_units:
        segments = _brace_member_segments(text)
    else:
        segments = text.split("\n")

    first_line = next((ln for ln in text.split("\n") if ln.strip()), "")
    signature = budget.fit_header((unit.signature or first_line).strip())
    cont_prefix = f"{signature}\n{_CONT_MARK}\n"
    room_first = budget.room(prefix)
    room_cont = max(1, room_first - budget.body(cont_prefix))

    parts: list[str] = []
    part_counts: list[int] = []
    for seg, n in zip(segments, budget.body_many(segments)):
        if n <= room_cont:
            parts.append(seg)
            part_counts.append(n)
            continue
        seg_lines = seg.split("\n")
        for line, ln in zip(seg_lines, budget.body_many(seg_lines)):
            if ln <= room_cont:
                parts.append(line)
                part_counts.append(ln)
            else:
                for cut, cn in _cut_counted(line, room_cont, budget.counter):
                    parts.append(cut)
                    part_counts.append(cn)

    bodies = pack(parts, part_counts, room_cont, budget,
                  sep="\n", overlap=budget.overlap, first_room=room_first)

    pieces: list[CodeUnit] = []
    for i, body in enumerate(bodies):
        body = body.strip("\n")
        if not body.strip():
            continue
        first = not pieces
        pieces.append(CodeUnit(
            text=body if first else f"{cont_prefix}{body}",
            kind=unit.kind, name=unit.name,
            class_name=unit.class_name, chunk_type=unit.chunk_type,
            symbols=unit.symbols if first else [],
            signature=unit.signature,
        ))
    return pieces


def _headings_for(units: list[CodeUnit]) -> list[str]:
    if len(units) == 1:
        u = units[0]
        if u.class_name and u.kind in ("method",):
            return [u.class_name, u.name or ""]
        if u.name:
            return [f"{u.kind} {u.name}" if u.kind in ("class", "function", "interface", "enum") else u.name]
        return [u.kind]
    # Mixed bag — label by the dominant kinds present.
    labels = _dedup([u.name or u.kind for u in units])
    return labels[:4]


def _names_for(units: list[CodeUnit]) -> tuple[str | None, str | None]:
    """Best-effort (class_name, function_name) for a chunk.

    Single-unit chunks map directly; multi-unit chunks (small files whose units
    pack together) surface the first class and first function/method they hold
    so the names aren't lost from the chunk metadata.
    """
    class_name: str | None = None
    function_name: str | None = None
    for u in units:
        if u.class_name and class_name is None:
            class_name = u.class_name
        if u.kind in ("function", "method") and function_name is None:
            function_name = u.name
        elif u.kind in ("class", "interface", "enum", "rule") and class_name is None:
            class_name = u.name
    return class_name, function_name


def _chunk_type_for(units: list[CodeUnit]) -> str:
    types = {u.chunk_type for u in units}
    if types == {COMMENT}:
        return COMMENT
    return CODE


def _dedup(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for it in items:
        if it and it not in seen:
            seen.add(it)
            out.append(it)
    return out


# ---------------------------------------------------------------------------
# Built-in language registrations
# ---------------------------------------------------------------------------


def _python_extractor(source: str, language: str) -> list[CodeUnit]:
    return _extract_python_units(source)


def _sql_extractor(source: str, language: str) -> list[CodeUnit]:
    return _extract_sql_units(source)


register_language("python", _python_extractor)
for _brace_lang in (
    "javascript", "typescript", "java", "go", "csharp", "php", "css", "scss",
    "rust", "kotlin", "scala", "swift", "dart", "c", "cpp", "prisma",
):
    register_language(_brace_lang, _extract_brace_units)
register_language("sql", _sql_extractor)
