"""No chunk exceeds the embedding model's window — issue #28.

The window is ``max_seq_length`` of the model (256 for all-MiniLM-L6-v2); the
encoder silently drops every token past it. Every test here measures
``Chunk.text`` (context header + body) with the model's own tokenizer,
special tokens included — the text the encoder actually reads.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from ragtools.chunking.budget import (
    Budget,
    WindowReport,
    cut_by_tokens,
    finalize_chunks,
    window_report,
)
from ragtools.chunking.code import chunk_code_file
from ragtools.chunking.dispatch import chunk_file
from ragtools.chunking.languages import _EXTENSION_MAP, _FILENAME_MAP, classify_file
from ragtools.chunking.markdown import chunk_markdown_file
from ragtools.embedding.tokenizer import get_token_counter
from ragtools.models import Chunk

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def counter():
    return get_token_counter()


def _assert_within_window(chunks, counter):
    assert chunks, "expected at least one chunk"
    real = counter.count_many([c.text for c in chunks])
    for c, n in zip(chunks, real):
        assert n <= counter.window, f"{c.file_path}#{c.chunk_index}: {n} > {counter.window}"
        assert c.token_count == n, "token_count must be the real count of Chunk.text"
    report = window_report(chunks, counter=counter)
    assert report.over_window == 0 and report.truncated_tokens == 0


def _words(text: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9]{3,}", text))


def _assert_no_text_lost(source: str, chunks):
    # Chunk.text: a Markdown heading lives in the context header, not raw_text.
    missing = _words(source) - set().union(*(_words(c.text) for c in chunks))
    assert not missing, f"words lost by chunking: {sorted(missing)[:10]}"


# ---------------------------------------------------------------------------
# Content generators for every supported file type
# ---------------------------------------------------------------------------

_BRACE = {"javascript", "typescript", "java", "go", "csharp", "php", "rust", "kotlin",
          "scala", "swift", "dart", "c", "cpp", "css", "scss", "prisma"}


def _statements(n: int) -> list[str]:
    return [f"value_{i} = compute_thing_{i}(alpha_{i}, beta_{i}[{i}], gamma.delta_{i})" for i in range(n)]


def _long_line(n: int = 2500) -> str:
    return " ".join(f"tok{i}_x" for i in range(n))


def _pathological(language: str) -> str:
    """A ~5,000+ token single unit, plus a single very long line."""
    stmts = _statements(300)
    long_line = _long_line()
    if language == "python":
        body = "\n".join("    " + s for s in stmts)
        return f"def giant(a, b):\n{body}\n    return {long_line.replace(' ', ' + ')}\n"
    if language in ("css", "scss"):
        decls = "\n".join(f"  --prop-{i}: value_{i} other_{i};" for i in range(600))
        return f".giant {{\n{decls}\n  content: \"{long_line}\";\n}}\n"
    if language in _BRACE:
        body = "\n".join(f"  {s};" for s in stmts)
        return f"function giant(a, b) {{\n{body}\n  return \"{long_line}\";\n}}\n"
    if language == "sql":
        cols = ",\n".join(f"  col_{i} VARCHAR(64) NOT NULL" for i in range(600))
        return f"CREATE TABLE giant (\n{cols}\n);\nSELECT '{long_line}';\n"
    if language in ("shell", "makefile"):
        body = "\n".join(f"  echo {s}" for s in stmts)
        return f"giant() {{\n{body}\n}}\necho {long_line}\n"
    if language == "html":
        rows = "\n".join(f"<li class=\"item_{i}\">entry_{i} label_{i}</li>" for i in range(600))
        return f"<ul>\n{rows}\n</ul>\n<p>{long_line}</p>\n"
    if language == "json":
        return json.dumps({"giant": [f"entry_{i}_value" for i in range(1500)], "line": long_line},
                          indent=2)
    if language == "yaml":
        items = "\n".join(f"  - entry_{i}_value" for i in range(1500))
        return f"giant:\n{items}\nline: {long_line}\n"
    if language in ("toml", "ini"):
        keys = "\n".join(f"key_{i} = \"value_{i}\"" for i in range(1200))
        return f"[giant]\n{keys}\nline = \"{long_line}\"\n"
    if language == "xml":
        rows = "\n".join(f"<item id=\"i{i}\">entry_{i}</item>" for i in range(1200))
        return f"<root>\n{rows}\n<line>{long_line}</line>\n</root>\n"
    if language in ("dockerfile", "requirements"):
        lines = "\n".join(f"RUN install package_{i} option_{i}" for i in range(1200))
        return f"{lines}\nRUN {long_line}\n"
    # documentation: one heading, one punctuation-free paragraph, one long line
    para = " ".join(f"word{i}" for i in range(3000))
    return f"# Giant\n\n{para}\n\n{long_line}\n"


def _supported_names() -> list[str]:
    names = [f"sample{ext}" for ext in _EXTENSION_MAP]
    names += [n for n in _FILENAME_MAP if classify_file(n) is not None]
    return names


@pytest.mark.parametrize("name", _supported_names())
def test_every_supported_file_type_fits_the_window(tmp_path, counter, name):
    fc = classify_file(name)
    assert fc is not None
    source = _pathological(fc.language)
    p = tmp_path / name
    p.write_text(source, encoding="utf-8")
    chunks = chunk_file(p, "proj", name)
    _assert_within_window(chunks, counter)
    _assert_no_text_lost(source, chunks)


# ---------------------------------------------------------------------------
# Pathological inputs named in the issue
# ---------------------------------------------------------------------------


class TestPathological:
    def test_single_5000_token_python_function(self, tmp_path, counter):
        stmts = _statements(500)
        src = "def giant(a, b):\n" + "\n".join("    " + s for s in stmts) + "\n"
        assert counter.count(src) > 5000
        p = tmp_path / "g.py"
        p.write_text(src, encoding="utf-8")
        chunks = chunk_code_file(p, "proj", "g.py", "python")
        _assert_within_window(chunks, counter)
        _assert_no_text_lost(src, chunks)
        assert len(chunks) >= 5000 // counter.window
        # Every continuation repeats the signature, and cuts fall on statements.
        for c in chunks[1:]:
            assert c.raw_text.startswith("def giant(a, b):\n# ... (continued)\n")
        for c in chunks:
            body = c.raw_text.split("# ... (continued)\n", 1)[-1]
            for line in body.split("\n"):
                if line.strip() and not line.startswith("def "):
                    assert line in src.split("\n"), "a statement was cut mid-line"
            assert c.function_name == "giant"

    def test_single_very_long_line(self, tmp_path, counter):
        src = "VALUES = [" + ", ".join(f"item_{i}" for i in range(4000)) + "]\n"  # one line
        assert counter.count(src) > 20 * counter.window
        p = tmp_path / "line.py"
        p.write_text(src, encoding="utf-8")
        chunks = chunk_code_file(p, "proj", "line.py", "python")
        _assert_within_window(chunks, counter)
        _assert_no_text_lost(src, chunks)
        assert len(chunks) > 20

    def test_single_unbroken_word(self, tmp_path, counter):
        # No whitespace at all. BERT maps any word over 100 characters to one
        # [UNK], so this costs few tokens; it must still fit and not crash.
        # Kept to 6,000 characters: secret_scan's rules are quadratic in the
        # length of one alphanumeric run (60,000 chars takes ~100 s to redact).
        src = "x = '" + "abcdefghij" * 600 + "'\n"
        p = tmp_path / "word.py"
        p.write_text(src, encoding="utf-8")
        _assert_within_window(chunk_code_file(p, "proj", "word.py", "python"), counter)

    def test_minified_javascript(self, tmp_path, counter):
        src = ";".join(f"var a{i}=function(b){{return b*{i}+c[{i}]}}" for i in range(3000))
        p = tmp_path / "app.min.js"
        p.write_text(src, encoding="utf-8")
        chunks = chunk_file(p, "proj", "app.min.js")
        _assert_within_window(chunks, counter)
        _assert_no_text_lost(src, chunks)

    def test_huge_heading_path_cannot_crowd_out_the_body(self, tmp_path, counter):
        heading = " ".join(f"heading{i}" for i in range(600))
        p = tmp_path / "h.md"
        p.write_text(f"# {heading}\n\nThe body text of this section.\n", encoding="utf-8")
        chunks = chunk_markdown_file(p, "proj", "h.md")
        _assert_within_window(chunks, counter)
        assert "The body text of this section." in chunks[0].text


# ---------------------------------------------------------------------------
# Structure-aware splitting
# ---------------------------------------------------------------------------


def _method(i: int) -> str:
    body = "\n".join(f"        self.attr_{i}_{j} = helper_{j}(arg_{i}, value_{j})" for j in range(6))
    return f"    def method_{i}(self, arg_{i}):\n        \"\"\"Doc {i}.\"\"\"\n{body}\n"


class TestPythonClass:
    def _big_class(self) -> str:
        parts = ["class Big(Base):", '    """A large class."""', "    LIMIT = 10", ""]
        for i in range(12):
            parts.append(_method(i))
            if i == 5:
                parts.append("    MIDDLE_ATTRIBUTE = 'kept'  # between methods\n")
        return "\n".join(parts)

    def test_large_class_splits_at_method_boundaries(self, tmp_path, counter):
        src = self._big_class()
        assert counter.count(src) > counter.window
        p = tmp_path / "big.py"
        p.write_text(src, encoding="utf-8")
        chunks = chunk_code_file(p, "proj", "big.py", "python")
        _assert_within_window(chunks, counter)
        for i in range(12):
            method = _method(i).strip()  # a chunk's first line loses its indent
            holders = [c for c in chunks if method in c.raw_text]
            assert holders, f"method_{i} was split across chunks"
            assert all(c.class_name == "Big" for c in holders)
        assert any(c.function_name == "method_3" for c in chunks)

    def test_statements_between_methods_are_not_dropped(self, tmp_path, counter):
        src = self._big_class()
        p = tmp_path / "big.py"
        p.write_text(src, encoding="utf-8")
        chunks = chunk_code_file(p, "proj", "big.py", "python")
        assert any("MIDDLE_ATTRIBUTE = 'kept'" in c.raw_text for c in chunks)
        assert any("LIMIT = 10" in c.raw_text for c in chunks)

    def test_small_class_still_kept_whole(self, tmp_path, counter):
        src = "class Small:\n    def a(self):\n        return 1\n\n    def b(self):\n        return 2\n"
        assert counter.count(src) < counter.window
        p = tmp_path / "s.py"
        p.write_text(src, encoding="utf-8")
        chunks = chunk_code_file(p, "proj", "s.py", "python")
        assert len(chunks) == 1
        assert "def a" in chunks[0].raw_text and "def b" in chunks[0].raw_text


class TestBraceClass:
    @pytest.mark.parametrize("ext,lang", [(".ts", "typescript"), (".dart", "dart"), (".java", "java")])
    def test_oversized_class_cuts_between_members(self, tmp_path, counter, ext, lang):
        members = [
            f"  method{i}(arg{i}) {{\n    const v{i} = compute{i}(arg{i}, other{i});\n"
            f"    return v{i} + offset{i};\n  }}"
            for i in range(40)
        ]
        src = "class Widget {\n" + "\n".join(members) + "\n}\n"
        assert counter.count(src) > counter.window
        p = tmp_path / f"w{ext}"
        p.write_text(src, encoding="utf-8")
        chunks = chunk_code_file(p, "proj", f"w{ext}", lang)
        _assert_within_window(chunks, counter)
        for m in members:
            assert any(m in c.raw_text for c in chunks), "a member was cut in half"
        for c in chunks[1:]:
            assert c.raw_text.startswith("class Widget {\n# ... (continued)\n")
            assert c.class_name == "Widget"


# ---------------------------------------------------------------------------
# Budget semantics
# ---------------------------------------------------------------------------


class TestBudget:
    def test_chunk_size_above_window_is_capped(self, counter):
        b = Budget(2000, 100, counter=counter)
        assert b.size == counter.window

    def test_default_is_the_window(self, counter):
        assert Budget(counter=counter).size == counter.window

    def test_smaller_chunk_size_is_honoured(self, tmp_path, counter):
        src = (FIXTURES / "project_a" / "README.md")
        chunks = chunk_markdown_file(src, "project_a", "project_a/README.md", chunk_size=100)
        assert chunks and all(c.token_count <= 100 for c in chunks)

    def test_overlap_is_counted_in_real_tokens(self, tmp_path, counter):
        sentences = [f"Sentence number {i} talks about topic_{i} and detail_{i}." for i in range(200)]
        p = tmp_path / "o.md"
        p.write_text("# Overlap\n\n" + " ".join(sentences) + "\n", encoding="utf-8")
        chunks = chunk_markdown_file(p, "proj", "o.md", chunk_overlap=48)
        _assert_within_window(chunks, counter)
        assert len(chunks) > 2
        for a, b in zip(chunks, chunks[1:]):
            a_sent = re.split(r"(?<=[.!?])\s+", a.raw_text)
            b_sent = re.split(r"(?<=[.!?])\s+", b.raw_text)
            shared = [s for s in b_sent if s in a_sent]
            assert shared, "consecutive split pieces should overlap"
            assert counter.count_body(" ".join(shared)) <= 48

    def test_chunk_ids_are_deterministic(self, counter):
        src = FIXTURES / "project_a" / "README.md"
        a = chunk_file(src, "p", "project_a/README.md")
        b = chunk_file(src, "p", "project_a/README.md")
        assert [(c.chunk_id, c.text) for c in a] == [(c.chunk_id, c.text) for c in b]
        assert [c.chunk_index for c in a] == list(range(len(a)))

    def test_cut_by_tokens_respects_limit_and_keeps_text(self, counter):
        text = "abcdefghij" * 3000 + " tail words here"
        pieces = cut_by_tokens(text, 50, counter)
        assert all(counter.count_body(p) <= 50 for p in pieces)
        assert "".join(pieces).replace(" ", "") == text.replace(" ", "")


def _pem() -> str:
    import base64

    body = base64.b64encode(bytes(range(256)) * 8).decode()
    lines = [body[i:i + 64] for i in range(0, len(body), 64)]
    return "-----BEGIN RSA PRIVATE KEY-----\n" + "\n".join(lines) + "\n-----END RSA PRIVATE KEY-----"


def _indexed(chunks):
    """What the indexer stores: per-chunk redaction (apply_source_class_and_redaction)."""
    from ragtools.secret_scan import redact_text

    for c in chunks:
        c.text, c.raw_text = redact_text(c.text), redact_text(c.raw_text)
    return chunks


class TestSecretsAreRedactedBeforeSplitting:
    """A split must never cut a secret in two: per-chunk redaction (indexer)
    only matches a PEM block whose BEGIN and END are in the same chunk, and a
    key = value pair whose key and value are. The chunkers redact the whole
    source first, so no split can hide a secret from the rules."""

    @pytest.mark.parametrize("name,wrap", [
        ("k.md", lambda pem: f"# Keys\n\n{pem}\n"),
        ("k.py", lambda pem: f'KEY = """\n{pem}\n"""\n'),
        ("k.yaml", lambda pem: "key: |\n" + "\n".join("  " + ln for ln in pem.split("\n")) + "\n"),
        ("k.txt", lambda pem: pem + "\n"),
    ])
    def test_pem_block_larger_than_the_window(self, tmp_path, counter, name, wrap):
        pem = _pem()
        assert counter.count(pem) > 2 * counter.window
        p = tmp_path / name
        p.write_text(wrap(pem), encoding="utf-8")
        chunks = _indexed(chunk_file(p, "proj", name))
        key_line = pem.split("\n")[5]
        assert not any(key_line in c.text for c in chunks), "private key material survived"
        assert any("REDACTED:private_key_block" in c.text for c in chunks)

    def test_assigned_secret_on_a_line_cut_by_tokens(self, tmp_path, counter):
        secret = "a1b2c3d4" * 6
        filler = ", ".join(f"item_{i}" for i in range(400))
        src = f'configure(x=[{filler}], api_key = "{secret}", y=[{filler}])\n'
        p = tmp_path / "c.py"
        p.write_text(src, encoding="utf-8")
        chunks = chunk_file(p, "proj", "c.py")
        _assert_within_window(chunks, counter)
        chunks = _indexed(chunks)
        assert not any(secret in c.text for c in chunks)


class TestRedactionKeepsStructure:
    """Whole-source redaction must not move line numbers (chunks cite
    file:line) or turn parseable source into a generic-chunker fallback."""

    def _pem_above_function(self, pem: str) -> str:
        return (f'KEY = """\n{pem}\n"""\n\n\n'
                "def target(a, b):\n    return a + b\n\n\n"
                "def second():\n    return 2\n")

    @pytest.mark.parametrize("size", ["small", "large"])
    def test_function_below_a_pem_block_keeps_its_true_line_numbers(self, tmp_path, size):
        pem = _pem() if size == "large" else (
            "-----BEGIN RSA PRIVATE KEY-----\nMIIBOgIBAAJBAKj34GkxFhD9\nabcdEFGH1234\n"
            "-----END RSA PRIVATE KEY-----")
        src = self._pem_above_function(pem)
        lines = src.split("\n")
        p = tmp_path / "k.py"
        p.write_text(src, encoding="utf-8")
        # A small budget puts each top-level unit in its own chunk, so each
        # function's chunk starts at the function: line_start is what is cited.
        chunks = chunk_file(p, "proj", "k.py", chunk_size=40)
        key_line = pem.split("\n")[2]
        assert not any(key_line in c.text for c in chunks), "key material survived"
        for name in ("target", "second"):
            real = lines.index(next(ln for ln in lines if ln.startswith(f"def {name}("))) + 1
            holder = next(c for c in chunks if f"def {name}(" in c.raw_text)
            assert holder.line_start > 0, f"{name}: line numbers lost"
            if holder.raw_text.startswith(f"def {name}("):
                assert holder.line_start == real, f"{name}: cited {holder.line_start}, real {real}"
            assert holder.line_start <= real <= holder.line_end, f"{name}: outside its cited span"

    def test_continuation_pieces_cite_the_lines_they_hold(self, tmp_path):
        src = "def giant(a, b):\n" + "\n".join("    " + s for s in _statements(500)) + "\n"
        lines = src.split("\n")
        p = tmp_path / "g.py"
        p.write_text(src, encoding="utf-8")
        chunks = chunk_file(p, "proj", "g.py")
        assert len(chunks) > 5
        for c in chunks:
            body = c.raw_text.split("# ... (continued)\n", 1)[-1].split("\n")
            assert c.line_start > 0, f"chunk {c.chunk_index}: line numbers lost"
            first = body[0] if c.chunk_index else lines[0]
            assert lines[c.line_start - 1].strip() == first.strip()
            assert c.line_end - c.line_start + 1 == len(body)

    def test_redact_keep_lines_preserves_line_count(self):
        from ragtools.chunking.common import redact_keep_lines

        text = f"a\nKEY = '''\n{_pem()}\n'''\nb\nc"
        out = redact_keep_lines(text)
        assert out.count("\n") == text.count("\n")
        assert out.split("\n")[-2:] == ["b", "c"]
        assert "REDACTED:private_key_block" in out

    def test_python_secret_in_string_literal_still_a_function(self, tmp_path):
        p = tmp_path / "s.py"
        p.write_text('def connect(host):\n    api_key = "0123456789abcdef0123456789abcdef"\n'
                     '    return open_session(host, api_key)\n', encoding="utf-8")
        chunks = chunk_file(p, "proj", "s.py")
        assert any(c.function_name == "connect" and "connect" in c.symbols for c in chunks)
        assert not any("0123456789abcdef0123" in c.text for c in chunks)

    def test_js_secret_in_string_literal_still_a_function(self, tmp_path):
        p = tmp_path / "s.js"
        p.write_text('function connect(host) {\n  const apiKey = "0123456789abcdef0123456789abcdef";\n'
                     '  return openSession(host, apiKey);\n}\n', encoding="utf-8")
        chunks = chunk_file(p, "proj", "s.js")
        assert any(c.function_name == "connect" and "connect" in c.symbols for c in chunks)
        assert not any("0123456789abcdef0123" in c.text for c in chunks)

    def test_python_unparseable_after_redaction_still_parsed_from_the_original(self, tmp_path):
        # `token = <bare hex name>` is valid Python; redacted it becomes
        # `token = ***REDACTED:...***`, which is not.
        p = tmp_path / "u.py"
        p.write_text("def first():\n    token = abcdef0123456789abcdef0123\n    return token\n\n\n"
                     "class Holder:\n    def method(self):\n        return 1\n", encoding="utf-8")
        chunks = chunk_file(p, "proj", "u.py")
        symbols = {s for c in chunks for s in c.symbols}
        assert {"first", "Holder", "method"} <= symbols
        assert any(c.function_name == "first" for c in chunks)
        assert not any("abcdef0123456789abcdef0123" in c.text for c in chunks)


class TestFinalizeSafetyNet:
    def test_oversized_chunk_is_resplit_and_renumbered(self, counter):
        budget = Budget(counter=counter)
        big = " ".join(f"word{i}" for i in range(2000))
        chunks = [
            Chunk(chunk_id="x", project_id="p", file_path="f.md", chunk_index=0,
                  text="Head\n\n" + big, raw_text=big),
            Chunk(chunk_id="y", project_id="p", file_path="f.md", chunk_index=1,
                  text="Head\n\nsmall tail", raw_text="small tail"),
        ]
        out = finalize_chunks(chunks, budget)
        assert len(out) > 2
        _assert_within_window(out, counter)
        assert all(c.text.startswith("Head\n\n") for c in out)
        assert [c.chunk_index for c in out] == list(range(len(out)))
        assert len({c.chunk_id for c in out}) == len(out)


class TestWindowReport:
    def _chunk(self, text, n=0):
        return Chunk(chunk_id="i", project_id="p", file_path="f", chunk_index=0,
                     text=text, raw_text=text, token_count=n)

    def test_counts_over_window_and_truncated_tokens(self, counter):
        long = "word " * 400  # 400 body tokens + 2 specials
        r = window_report([self._chunk("short text"), self._chunk(long)], counter=counter)
        assert r.window == counter.window
        assert r.chunks == 2 and r.over_window == 1
        assert r.truncated_tokens == counter.count(long) - counter.window
        assert not r.ok

    def test_recount_false_trusts_token_count(self, counter):
        r = window_report([self._chunk("x", n=300)], counter=counter, recount=False)
        assert r.over_window == 1 and r.truncated_tokens == 300 - counter.window

    def test_merge(self, counter):
        a = WindowReport(window=256, chunks=2, over_window=1, truncated_tokens=10,
                         total_tokens=300, max_tokens=266)
        b = WindowReport(window=256, chunks=3, total_tokens=200, max_tokens=100)
        m = a + b
        assert (m.chunks, m.over_window, m.truncated_tokens, m.max_tokens) == (5, 1, 10, 266)
        assert m.as_dict()["total_tokens"] == 500

    def test_zero_over_the_repository_fixtures(self, counter):
        chunks = []
        for p in sorted(FIXTURES.rglob("*")):
            if p.is_file() and classify_file(p) is not None:
                chunks.extend(chunk_file(p, "fx", p.relative_to(FIXTURES).as_posix()))
        assert chunks
        r = window_report(chunks, counter=counter)
        assert r.ok and r.truncated_tokens == 0, r.as_dict()


class TestIndexerReportsTheWindow:
    """The indexer says how much of what it embedded the model could not read.

    The chunkers guarantee zero; the run reports it instead of assuming it, so
    the release gate ("truncated tokens = 0") reads a measured number.
    """

    def _index(self, tmp_path, monkeypatch, text):
        from ragtools.config import Settings
        from ragtools.embedding.encoder import Encoder
        from ragtools.indexing.indexer import ensure_collection, index_file

        doc = tmp_path / "doc.md"
        doc.write_text(text, encoding="utf-8")
        client = Settings.get_memory_client()
        encoder = Encoder("all-MiniLM-L6-v2")
        ensure_collection(client, "window_test", encoder.dimension)
        stats: dict = {}
        count = index_file(client=client, encoder=encoder, collection_name="window_test",
                           project_id="p", file_path=doc, relative_path="doc.md",
                           window_stats=stats)
        return count, stats

    def test_a_long_file_is_indexed_with_nothing_truncated(self, tmp_path, monkeypatch):
        count, stats = self._index(tmp_path, monkeypatch, "# T\n\n" + ("alpha beta gamma delta. " * 900))
        assert count > 1
        assert stats == {"chunks_over_window": 0, "truncated_tokens": 0}

    def test_the_report_can_be_nonzero(self, tmp_path, monkeypatch):
        """Negative control: if a chunk past the window reached the encoder,
        the indexer would say so. Simulated by disabling the guarantee."""
        from ragtools.chunking import dispatch

        def oversized(*args, **kwargs):
            chunks = real(*args, **kwargs)
            chunks[0].text = chunks[0].text + (" zeta" * 600)
            return chunks

        import ragtools.indexing.indexer as indexer_mod

        real = indexer_mod.chunk_file
        assert real is dispatch.chunk_file
        monkeypatch.setattr(indexer_mod, "chunk_file", oversized)
        count, stats = self._index(tmp_path, monkeypatch, "# T\n\nshort body.\n")
        assert count >= 1
        assert stats["chunks_over_window"] == 1 and stats["truncated_tokens"] > 300
