"""A search with no project resolves to the project the agent is working in (#18).

Through 3.5.2 an unscoped ``search_knowledge_base`` / ``search_project_context``
was refused with HTTP 422 ``SCOPE_UNRESOLVED`` — correct, because a global
search reads every client's content — but the refusal carried no way forward,
and the tool's own docstring promised the opposite. In twelve weeks of real
sessions every unprompted search by a main agent hit it and was abandoned.

The resolution added here never widens:

* exactly one project, the deepest one containing the working directory;
* a folder that merely CONTAINS several projects is ambiguous, not "all of them";
* the answer says which project it chose and why;
* a restricted client profile keeps its existing behaviour.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from ragtools.retrieval.scope import resolve_from_cwd


def _p(pid, path, enabled=True):
    return SimpleNamespace(id=pid, path=str(path), enabled=enabled)


@pytest.fixture
def tree(tmp_path):
    ws = tmp_path / "ws"
    (ws / "alpha" / "src" / "deep").mkdir(parents=True)
    (ws / "beta").mkdir(parents=True)
    (ws / "alpha" / "vendor" / "inner").mkdir(parents=True)
    (ws / "loose").mkdir(parents=True)
    projects = [
        _p("alpha", ws / "alpha"),
        _p("beta", ws / "beta"),
        _p("inner", ws / "alpha" / "vendor" / "inner"),
        _p("off", ws / "loose", enabled=False),
    ]
    return ws, projects


def test_project_root_resolves_to_that_project(tree):
    ws, projects = tree
    r = resolve_from_cwd(str(ws / "alpha"), projects)
    assert r.project_id == "alpha" and r.reason == "inside"


def test_subfolder_resolves_to_its_project(tree):
    ws, projects = tree
    r = resolve_from_cwd(str(ws / "alpha" / "src" / "deep"), projects)
    assert r.project_id == "alpha"


def test_nested_project_wins_over_its_parent(tree):
    ws, projects = tree
    r = resolve_from_cwd(str(ws / "alpha" / "vendor" / "inner"), projects)
    assert r.project_id == "inner"


def test_folder_above_several_projects_is_ambiguous_not_all(tree):
    ws, projects = tree
    r = resolve_from_cwd(str(ws), projects)
    assert r.project_id is None
    assert r.reason == "ambiguous"
    assert set(r.candidates) == {"alpha", "beta", "inner"}


def test_folder_above_exactly_one_project_is_still_not_resolved(tree):
    """Containing one project is not working in it; never guess upward-down."""
    ws, projects = tree
    only = [p for p in projects if p.id == "beta"]
    r = resolve_from_cwd(str(ws), only)
    assert r.project_id is None
    assert r.candidates == ("beta",)


def test_unrelated_folder_has_no_match(tree, tmp_path):
    _, projects = tree
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    r = resolve_from_cwd(str(elsewhere), projects)
    assert r.project_id is None and r.reason == "no_match" and r.candidates == ()


def test_disabled_project_is_never_chosen(tree):
    ws, projects = tree
    r = resolve_from_cwd(str(ws / "loose"), projects)
    assert r.project_id is None


def test_prefix_sibling_is_not_a_parent(tmp_path):
    """C:\\ws\\alpha must not claim C:\\ws\\alpha-2."""
    (tmp_path / "alpha").mkdir()
    (tmp_path / "alpha-2").mkdir()
    r = resolve_from_cwd(str(tmp_path / "alpha-2"), [_p("alpha", tmp_path / "alpha")])
    assert r.project_id is None


def _case_insensitive(path) -> bool:
    """Whether the volume holding ``path`` folds case (asked, not assumed)."""
    flipped = str(path).swapcase()
    return flipped != str(path) and os.path.exists(flipped) and \
        os.path.samefile(flipped, str(path))


@pytest.fixture
def case_insensitive_tree(tree):
    ws, _ = tree
    if not _case_insensitive(ws / "alpha"):
        pytest.skip("this volume is case-sensitive")
    return tree


def test_case_and_separator_differences_do_not_matter(case_insensitive_tree):
    tree = case_insensitive_tree
    ws, projects = tree
    weird = str(ws / "alpha" / "src").upper().replace("\\", "/")
    assert resolve_from_cwd(weird, projects).project_id == "alpha"


def test_case_is_judged_by_the_filesystem_not_normcase(case_insensitive_tree, monkeypatch):
    """macOS: `os.path.normcase` does not fold case there, but the default
    volume does. Simulated on any case-insensitive volume by making `_norm`
    case-preserving, as it is on macOS (portability audit, 2026-12-07)."""
    import ragtools.retrieval.scope as scope

    ws, projects = case_insensitive_tree
    monkeypatch.setattr(scope, "_norm",
                        lambda p: os.path.normpath(os.path.abspath(p)))
    monkeypatch.setattr(os.path, "normcase", lambda p: p)  # macOS normcase
    other_case = str(ws / "alpha" / "src").swapcase()

    assert resolve_from_cwd(other_case, projects).project_id == "alpha"


@pytest.mark.parametrize("cwd", ["\\\\attacker\\share\\x", "//attacker/share/x",
                                 "\\\\?\\UNC\\attacker\\share", "relative/dir"])
def test_a_network_or_relative_cwd_never_touches_the_filesystem(tree, monkeypatch, cwd):
    """`cwd` arrives unauthenticated through GET /api/scope. Stat-ing a UNC
    path makes Windows open an SMB session and offer NTLM credentials."""
    import pathlib

    import ragtools.retrieval.scope as scope

    _, projects = tree
    touched = []
    real_stat = pathlib.Path.stat

    def spy(self, *a, **k):
        touched.append(str(self))
        return real_stat(self, *a, **k)

    monkeypatch.setattr(pathlib.Path, "stat", spy)
    # Case-preserving normcase, as on macOS: the branch that may ask the disk.
    monkeypatch.setattr(os.path, "normcase", lambda p: p)
    assert resolve_from_cwd(cwd, projects).project_id is None
    assert not any("attacker" in t for t in touched), touched
    assert not any(t.startswith("relative") for t in touched), touched


def test_on_windows_the_filesystem_is_never_asked(tree, monkeypatch):
    """normcase folds case there, so text decides; a local stat adds nothing."""
    import ragtools.retrieval.scope as scope

    monkeypatch.setattr(os.path, "normcase", str.lower)
    assert scope._may_ask_filesystem(os.path.abspath("x")) is False


def test_missing_cwd_is_no_match(tree):
    _, projects = tree
    assert resolve_from_cwd("", projects).project_id is None
    assert resolve_from_cwd(None, projects).project_id is None
