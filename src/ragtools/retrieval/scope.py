"""Fail-closed scope resolution (RAG v3, Stage S1 / A2).

A requested-but-empty project scope, or an unscoped call without an explicit
opt-in, must never silently widen to a global search. This module is the pure,
Qdrant-free contract for that decision; :class:`~ragtools.retrieval.searcher.Searcher`
builds the actual query filter from a :class:`ScopeDecision`.

Invariant (plan I2/I3): an unresolved project fails closed; another project is
never searched without explicit, authorized intent. The single sanctioned way
to search everything is ``allow_unscoped=True`` — a decision the router/profile
layer (S10/S12) makes, never an accident of empty input.

Plan: docs/planning/RAG_V3_LOCAL_DEV_IMPLEMENTATION_PLAN.md  (S1/A2 -> G1)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence


class ScopeUnresolvedError(ValueError):
    """A search scope could not be resolved and must not widen to global.

    Raised for a requested-but-empty scope (``[]``, blanks) or an unscoped
    call without ``allow_unscoped=True``. Callers surface this as an explicit
    refusal (e.g. MCP ``SCOPE_UNRESOLVED``), never as a silent global search.
    """


@dataclass(frozen=True)
class ScopeDecision:
    """Resolved search scope. ``project_ids`` is empty iff ``unscoped``."""

    project_ids: tuple[str, ...]
    unscoped: bool


def _clean(values: Sequence[str]) -> list[str]:
    return [v.strip() for v in values if v and v.strip()]


def resolve_scope(
    project_id: Optional[str] = None,
    project_ids: Optional[Sequence[str]] = None,
    *,
    allow_unscoped: bool = False,
) -> ScopeDecision:
    """Resolve a fail-closed search scope from caller input.

    * ``project_ids`` (non-None) takes precedence; blanks are stripped. If it
      resolves to nothing, that is a requested-but-empty scope → **refuse**.
    * else a non-blank ``project_id`` → single-project scope.
    * else a blank ``project_id`` (requested but empty) → **refuse**.
    * else both absent → refuse, unless ``allow_unscoped`` explicitly permits a
      global search.

    Raises :class:`ScopeUnresolvedError` on any refusal.
    """
    if project_ids is not None:
        cleaned = _clean(project_ids)
        if not cleaned:
            raise ScopeUnresolvedError(
                "empty project scope requested (project_ids resolved to no "
                "valid ids); refusing to widen to a global search"
            )
        return ScopeDecision(project_ids=tuple(cleaned), unscoped=False)

    if project_id is not None:
        pid = project_id.strip()
        if not pid:
            raise ScopeUnresolvedError(
                "blank project scope requested (project_id is empty); refusing "
                "to widen to a global search"
            )
        return ScopeDecision(project_ids=(pid,), unscoped=False)

    if allow_unscoped:
        return ScopeDecision(project_ids=(), unscoped=True)

    raise ScopeUnresolvedError(
        "no project scope resolved; refusing to search globally. Pass an "
        "explicit project/projects, or opt in to an authorized global search."
    )


# ---------------------------------------------------------------------------
# Implicit scope from the caller's working directory (#18)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CwdScope:
    """Which project a working directory belongs to, if exactly one.

    ``reason`` is ``inside`` (resolved), ``ambiguous`` (the folder contains
    projects but is inside none), or ``no_match``. ``candidates`` lists the
    projects under the folder, for the caller to pick from; it is never used
    to search.
    """

    project_id: Optional[str]
    reason: str
    candidates: tuple[str, ...] = ()


def _norm(path: str) -> str:
    import os
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def _is_within(child: str, parent: str) -> bool:
    import os
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def _ident(path) -> Optional[tuple[int, int]]:
    """The filesystem's identity for ``path``, or ``None`` if it has none."""
    try:
        st = path.stat()
    except (OSError, ValueError):
        return None
    return (st.st_dev, st.st_ino) if st.st_ino else None


def _may_ask_filesystem(path: str) -> bool:
    """Whether ``path`` may be ``stat``-ed to settle a case question.

    ``cwd`` reaches this code from ``GET /api/scope``, unauthenticated, so it is
    a caller's string. Touching the filesystem for it must not reach the
    network: on Windows ``stat(r"\\host\share")`` opens an SMB session to
    ``host`` and offers the service account's NTLM credentials. So:

    * never where ``os.path.normcase`` already folds case (Windows) — the text
      comparison is exact there and the filesystem adds nothing;
    * never a relative path, and never one written as a network or device
      path (``//host/...``, ``\\host\...``).

    What is left is an absolute local-looking path on a platform whose
    ``normcase`` preserves case (macOS, Linux) — the case this exists for.
    """
    import os

    if os.path.normcase("A") != "A":
        return False
    text = str(path)
    if text.startswith(("//", "\\")) or not os.path.isabs(text):
        return False
    return True


def _contains(parent: str, child: str) -> bool:
    """Whether folder ``child`` is ``parent`` or inside it.

    Text first, then the FILESYSTEM. Whether two spellings name one folder is a
    property of the filesystem, not the platform: ``os.path.normcase`` folds case
    on Windows only, but the default macOS volume is case-insensitive too, so
    ``/Users/a/Proj/src`` and a project at ``/Users/a/proj`` are one tree there
    and the text comparison alone said no. Comparing ``(st_dev, st_ino)`` of
    ``child`` and each of its ancestors with ``parent`` is exact everywhere,
    and on a case-sensitive volume two casings simply have different identities.
    (Same rule as ``upgrade.migrate.directory_identity``.)
    """
    if _is_within(_norm(child), _norm(parent)):
        return True
    if not (_may_ask_filesystem(parent) and _may_ask_filesystem(child)):
        return False
    from pathlib import Path

    target = _ident(Path(parent))
    if target is None:
        return False
    try:
        here = Path(child).resolve()
    except OSError:
        return False
    return any(_ident(p) == target for p in (here, *here.parents))


def resolve_from_cwd(cwd: Optional[str], projects) -> CwdScope:
    """The one project ``cwd`` is inside, or why there is none.

    Never widens. The deepest ENABLED project whose folder contains ``cwd``
    wins, so a nested project beats its parent. A folder that only contains
    projects is ``ambiguous`` — even when it contains exactly one: standing
    above a project is not working in it. Paths are compared as the filesystem
    sees them (case-insensitive wherever the volume is: Windows, default macOS);
    a sibling that merely shares a prefix (``alpha`` vs ``alpha-2``) is not a
    parent.
    """
    if not cwd or not str(cwd).strip():
        return CwdScope(None, "no_match")
    here = str(cwd)
    containing: list[tuple[int, str]] = []
    below: list[str] = []
    for p in projects:
        if not getattr(p, "enabled", True) or not getattr(p, "path", None):
            continue
        # Depth decides which of several nested projects wins, so it is taken
        # from the normalised text even when the filesystem made the match.
        if _contains(p.path, here):
            containing.append((len(_norm(p.path)), p.id))
        elif _contains(here, p.path):
            below.append(p.id)
    if containing:
        return CwdScope(max(containing)[1], "inside")
    if below:
        return CwdScope(None, "ambiguous", tuple(sorted(below)))
    return CwdScope(None, "no_match")
