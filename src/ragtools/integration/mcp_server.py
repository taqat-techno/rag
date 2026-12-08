"""MCP server exposing RAG Tools to Claude CLI.

Architecture
------------
A **single** MCP server with per-tool access control. Three tool tiers:

  Core tools — always registered (6):
      - search_knowledge_base   — retrieve content from the local KB
      - search_project_context  — codebase-first layered retrieval
      - find_definition         — likely definition sites for a symbol
      - secret_audit            — secret findings in indexed content (needs the service)
      - list_projects           — enumerate indexed project IDs
      - index_status            — basic "is the KB ready?" check

  Optional diagnostic tools — default OFF, user grants per-tool (9):
      - service_status, recent_activity, tail_logs, crash_history,
        get_config, get_ignore_rules, get_paths, system_health,
        list_indexed_paths

  Optional project-inspection tools — default ON (5):
      - project_status, project_summary, list_project_files,
        get_project_ignore_rules, preview_ignore_effect

  Optional project-scoped writes — default ON, guarded (6):
      - run_index, reindex_project, add_project, set_project_mode,
        add_project_ignore_rule, remove_project_ignore_rule

  Optional shared-dependency tools — default ON (4):
      - list_dependencies, add_dependency, set_project_dependencies,
        remove_dependency

  Defaults live in ``config.Settings.mcp_tools``.

Disabled tools are NEVER registered — invisible to the agent, zero token
cost, zero distraction.

Runtime modes (shared across all tools)
---------------------------------------
Two module-level mode names exist and map to each other:

  ``_mode``          ``_ops_state.mode``   meaning
  ---------          --------------------  -------------------------------
  "proxy"            "proxy"               service is up; everything works
  "direct"           "degraded"            service is down; only core search
                                           works (direct Qdrant). Ops tools
                                           that need live state refuse.
                                           Embedded backend only.
  "service_down"     "degraded"            service is down and the backend
                                           (managed/external) is reachable
                                           only through it. No model loaded;
                                           re-probed on later calls.
  "pending"          "degraded"            just started; resolved on the first
                                           tool call (#17).

Startup does no network I/O and loads no model, so the handshake is answered
immediately whatever the service is doing; ``_resolve_mode()`` decides the mode
on the first tool call.

The two names exist because retrieval (core tools) has a well-defined
fallback (``direct`` mode — load encoder + open Qdrant per request), but
operational tools largely don't (they need the service's in-memory state:
activity log, watcher, scale info). Calling that ``degraded`` in the agent
envelope signals honestly that some tools won't work.

Safety boundaries (release-critical)
------------------------------------
  - All write tools (``run_index``, ``reindex_project``, ignore-rule
    add/remove) refuse in anything other than proxy mode.
  - ``reindex_project`` additionally requires ``confirm_token == project``
    to defeat blind prompt-injected invocations that don't know which
    project the user is actually working on.
  - ``add_project`` requires proxy mode (config writes need the service) and
    delegates all validation — path existence, ID uniqueness, duplicate-path
    detection — to the server. Auto-indexes after add, same as the admin UI.
  - No MCP tool can **delete** projects, shut down the service, or restore
    from backup — those stay CLI-only (destructive: wipes indexed data).
"""

from __future__ import annotations

import logging
import threading
import os
import sys
from typing import Any, Optional

from mcp.server.fastmcp import FastMCP

from ragtools.config import Settings
from ragtools.retrieval.scope import ScopeUnresolvedError, resolve_scope
from ragtools.integration.mcp_common import (
    McpState,
    WriteCooldown,
    err,
    ok,
    proxy_delete,
    proxy_get,
    proxy_put,
    proxy_post,
    require_proxy,
)
from ragtools.integration import mcp_errors as _errcodes

logger = logging.getLogger(__name__)


# Module-level state. The state object holds both search-mode globals
# (_encoder, _init_error) and ops-mode plumbing (httpx proxy client, mode).
_settings: Settings | None = None
_mode: str = "uninitialized"  # "proxy" | "direct" | "uninitialized"
_http_client = None
_encoder = None
_init_error: str | None = None

# Ops-tool state — only used when ops tools are registered.
_ops_state: McpState | None = None

# Shared per-process session id. Stamped on every proxy request so audit-log
# entries carry an attribution tag (``source = "mcp:<id>"``) — lets users
# distinguish between concurrent Claude Code sessions hitting the same service.
_session_id: str | None = None

# Per-process cooldown state for agent write tools. Shared across all write
# calls in this MCP session; reset only when the MCP process restarts.
_write_cooldown = WriteCooldown()


def _cooldown_guard(tool: str) -> Optional[dict]:
    """Return a COOLDOWN err envelope if ``tool`` is still cooling down,
    otherwise None. Never marks — callers mark on successful dispatch."""
    remaining = _write_cooldown.check(tool)
    if remaining is None:
        return None
    state = _ops_state or _fallback_state()
    return err(
        state,
        f"Tool '{tool}' is cooling down; wait {remaining:.1f}s before retrying.",
        code=_errcodes.COOLDOWN,
        hint="Cooldown resets automatically after the window expires.",
        extra={"retry_after_seconds": round(remaining, 2)},
    )


mcp_app = FastMCP("ragtools")


# ---------------------------------------------------------------------------
# Initialisation — probe for the service, pick a mode, register tools
# ---------------------------------------------------------------------------


#: Modes from which a tool call (re)resolves the mode. ``pending`` is the state
#: right after startup; ``service_down`` is "the backend needs the service and
#: it did not answer", which is worth asking again. Any other mode — including
#: one a caller or a test set directly — is left exactly as it is.
_RESOLVABLE_MODES = frozenset({"pending", "service_down"})
#: Seconds between probes while the service is down, so a burst of calls does
#: not pay one probe each.
_REPROBE_INTERVAL = 2.0
#: One probe, bounded. A healthy service answers /health in milliseconds.
_PROBE_TIMEOUT = 1.0
#: Backends whose store this process cannot open itself.
_SERVICE_ONLY_BACKENDS = frozenset({"managed", "external"})
_last_probe: float = 0.0
_resolve_lock = threading.Lock()


def _initialize() -> None:
    """Load settings, build the ops state and register tools. Nothing slow.

    This runs BEFORE the stdio server answers the client's handshake, so it does
    no network I/O and loads no model (#17). Until 3.5.2 it probed the service
    twice with 2 s timeouts and a 2 s sleep, then built the embedding model when
    both probes failed — long enough for a client's 30 s connect timeout to
    expire, after which the session had no knowledge-base tools at all. The mode
    is now decided on the first tool call by :func:`_resolve_mode`.

    Core tools are always registered. Ops tools are registered per the
    ``mcp_tools`` access dict in settings (default: all enabled).
    """
    global _mode, _settings, _init_error, _ops_state, _session_id, _last_probe

    _settings = Settings()
    _mode = "pending"
    _init_error = None
    _last_probe = 0.0

    _ops_state = McpState(_settings)
    _ops_state.mode = "degraded"
    # Share the session id so both core and ops tools produce identical
    # ``mcp:<id>`` source tags in the activity log.
    if _session_id is None:
        _session_id = _ops_state.session_id
    else:
        _ops_state.session_id = _session_id

    # --- Register the optional tools the user has granted access to ---
    _register_ops_tools()


def _resolve_mode() -> None:
    """Decide proxy / direct / service_down, on demand (#17).

    Called at the top of every tool. A no-op unless the mode is ``pending`` or
    ``service_down``, so a mode set by a caller is never overridden and a proxy
    session pays nothing. While the service is down it re-probes at most every
    :data:`_REPROBE_INTERVAL` seconds, so a service started after the client
    connected is picked up on the next call without restarting the session.
    """
    global _mode, _last_probe
    if _mode not in _RESOLVABLE_MODES:
        return
    with _resolve_lock:
        if _mode not in _RESOLVABLE_MODES:
            return
        import time
        now = time.monotonic()
        if _mode == "service_down" and now - _last_probe < _REPROBE_INTERVAL:
            return
        _last_probe = now
        if _probe_service():
            _enter_proxy_mode()
            return
        backend = (getattr(_settings, "storage_backend", "embedded") or "embedded").strip().lower()
        if backend in _SERVICE_ONLY_BACKENDS:
            _enter_service_down(backend)
        else:
            _enter_direct_mode()


def _probe_service() -> bool:
    import httpx
    url = f"http://{_settings.service_host}:{_settings.service_port}/health"
    try:
        return httpx.get(url, timeout=_PROBE_TIMEOUT).status_code == 200
    except Exception as e:  # noqa: BLE001 — any failure means "not reachable now"
        logger.debug("Service probe failed: %s", e)
        return False


def _enter_proxy_mode() -> None:
    global _mode, _http_client, _init_error, _session_id
    import httpx
    from ragtools.integration.mcp_common import _new_session_id, proxy_headers
    _session_id = _new_session_id() if _session_id is None else _session_id
    _http_client = httpx.Client(
        base_url=f"http://{_settings.service_host}:{_settings.service_port}",
        timeout=httpx.Timeout(5.0, read=120.0),
        # Carries the client-profile id when one is configured, so the service
        # re-checks authorization for itself rather than trusting that this
        # process already did.
        headers=proxy_headers(_session_id),
    )
    _init_error = None
    _mode = "proxy"
    if _ops_state is not None:
        _ops_state.mode = "proxy"
        _ops_state.http = _http_client
        _ops_state.init_error = None
    logger.info("MCP in PROXY mode (service at %s:%d)",
                _settings.service_host, _settings.service_port)


def _enter_service_down(backend: str) -> None:
    """The store is reachable only through the service, and it is not up.

    No model is loaded: there is nothing it could search. Through 3.5.2 this
    case fell into direct mode, built the encoder, failed a path check that a
    server-backed install can never pass, and told the user to run
    ``rag index`` — the wrong remedy for a stopped service.
    """
    global _mode, _init_error
    _mode = "service_down"
    _init_error = (
        f"The RAG service is not running at {_settings.service_host}:"
        f"{_settings.service_port}. This install uses the '{backend}' storage "
        "engine, which is reachable only through the service. Start it with "
        "`rag service start` (or open RAG Tools), then retry — this session "
        "picks it up without a restart."
    )
    if _ops_state is not None:
        _ops_state.mode = "degraded"
        _ops_state.init_error = _init_error
    logger.info("MCP: service down; backend %r needs it", backend)


def _enter_direct_mode() -> None:
    """Embedded backend and no service: open the store from this process."""
    global _mode, _encoder, _init_error
    _mode = "direct"
    logger.info("MCP in DIRECT mode (service unavailable, embedded store)")
    try:
        from pathlib import Path
        from ragtools.embedding.encoder import Encoder

        _encoder = Encoder(_settings.embedding_model, backend=_settings.encoder_backend)

        qdrant_path = Path(_settings.qdrant_path)
        if not qdrant_path.exists():
            _init_error = (
                "Knowledge base not initialized. "
                "Run `rag index` to index your projects first."
            )
        else:
            client = _settings.get_qdrant_client()
            try:
                present = {c.name for c in client.get_collections().collections}
                # Under the per-project model there is no single collection
                # to look for: readiness means at least one of the routed
                # collections exists. Checking only `collection_name` would
                # report a fully indexed per-project install as "not found".
                from ragtools.collection_router import build_router
                router, _reg, _fw = build_router(_settings)
                expected = router.all_collections()
                if expected and not (present & set(expected)):
                    missing = ", ".join(expected[:3]) + ("…" if len(expected) > 3 else "")
                    _init_error = (
                        f"No indexed collection found (expected {missing}). "
                        "Run `rag index` to create the index."
                    )
            finally:
                del client
    except Exception as e:
        _init_error = f"Failed to initialize RAG server: {e}"
        logger.exception("Direct mode initialization failed")
    if _ops_state is not None:
        _ops_state.mode = "degraded"


def _resolving(fn):
    """Wrap an optional tool so its first call resolves the mode.

    ``functools.wraps`` keeps ``__wrapped__``, and FastMCP builds the tool
    schema from ``inspect.signature``, which follows it — so the advertised
    parameters are exactly the undecorated function's.
    """
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        _resolve_mode()
        return fn(*args, **kwargs)
    return wrapper


def _register_ops_tools() -> None:
    """Conditionally register ops tools based on settings.mcp_tools.

    Called from ``_initialize()`` after the core state is set. Each entry
    in the access dict is consulted; tools not in the dict default to
    enabled (so adding new tools upstream doesn't silently lock them out
    of old configs).
    """
    # Not an ``assert`` — python -O strips those and would hand us a
    # NoneType-access error deep inside the loop.
    if _settings is None:
        logger.error(
            "MCP: _register_ops_tools called before _initialize; "
            "skipping optional-tool registration."
        )
        return
    access = getattr(_settings, "mcp_tools", {}) or {}

    tools = [
        # Phase 1 — diagnostics
        ("service_status",           service_status),
        ("recent_activity",          recent_activity),
        ("tail_logs",                tail_logs),
        ("crash_history",            crash_history),
        ("get_config",               get_config),
        ("get_ignore_rules",         get_ignore_rules),
        ("get_paths",                get_paths),
        ("system_health",            system_health),
        ("list_indexed_paths",       list_indexed_paths),
        # Phase 2 — project inspection
        ("project_status",           project_status),
        ("project_summary",          project_summary),
        ("list_project_files",       list_project_files),
        ("get_project_ignore_rules", get_project_ignore_rules),
        ("preview_ignore_effect",    preview_ignore_effect),
        # Phase 3 — project-scoped writes (Family B)
        ("run_index",                   run_index),
        ("reindex_project",             reindex_project),
        ("add_project",                 add_project),
        ("set_project_mode",            set_project_mode),
        ("add_project_ignore_rule",     add_project_ignore_rule),
        ("remove_project_ignore_rule", remove_project_ignore_rule),
        # Phase 4 — shared dependencies (catalog + per-project links)
        ("list_dependencies",           list_dependencies),
        ("add_dependency",              add_dependency),
        ("set_project_dependencies",    set_project_dependencies),
        ("remove_dependency",           remove_dependency),
    ]
    registered = []
    for name, fn in tools:
        if access.get(name, True):
            mcp_app.add_tool(_resolving(fn), name=name)
            registered.append(name)
    logger.info("MCP registered %d/%d optional tools: %s",
                len(registered), len(tools), ", ".join(registered) or "(none)")


def _check_ready() -> Optional[str]:
    """Return error message if not ready, or None if OK.

    Treats ``failed`` mode the same as ``direct`` mode with an init error —
    core tools return the structured error message instead of attempting
    an operation that will fail deeper in the stack.
    """
    if _mode == "proxy":
        return None
    if _mode == "failed":
        return f"[RAG STARTUP ERROR] {_init_error or 'MCP initialization failed.'}"
    return _init_error


# ---------------------------------------------------------------------------
# CORE tools — always registered
# ---------------------------------------------------------------------------


@mcp_app.tool()
@_resolving
def search_knowledge_base(
    query: str,
    project: str | None = None,
    projects: list[str] | None = None,
    top_k: int = 10,
    structured: bool = False,
    snippet_chars: int = 600,
) -> str | dict:
    """Search the local knowledge base (code + docs) for information relevant to a query.

    USE FIRST for any project-specific knowledge question. The knowledge base
    indexes BOTH documentation and source code (functions, classes, configs).
    Returns formatted context with source attribution and confidence scores.

    For development requests — implementing a feature, fixing a bug, changing
    an API, refactoring, or a workflow/architecture change — prefer
    ``search_project_context``, which searches the codebase first and returns a
    Relevant Files / Existing Implementation breakdown grounded in the repo.

    Scope (every search is scoped; nothing ever searches all projects):
      - Pass ``project="foo"`` → search only project ``foo``.
      - Pass ``projects=["a","b","c"]`` → search the union of those projects.
      - Pass neither → the project you are working in, resolved from the
        session's project folder; the result's first line names it. If that
        folder is not inside exactly one indexed project, the call is refused
        with the candidate project ids — retry with ``project=``.

    Output shape:
      - ``structured=False`` (default) → returns a formatted string suitable
        for direct injection into Claude's context (backward compatible).
      - ``structured=True`` → returns a dict::

            {
              "context": "...formatted string, same as default mode...",
              "results": [ {score, confidence, text, file_path,
                            project_id, headings}, ... ],
              "meta":    {query, count, project, projects, top_k, compact}
            }

        Use structured mode when the agent needs to count/filter/rank
        results programmatically rather than just read them.

    Args:
        query:    Natural-language search query.
        project:  Optional single project ID.
        projects: Optional list of project IDs (union search). Takes
                  precedence over ``project`` when both are given.
        top_k:    Maximum number of results to return (default 10).
        structured: When True, returns a structured dict instead of a string.
        snippet_chars: Characters of text shown per result in the text output
                  (50-20000, default 600). Raise it to read a section in full.
    """
    if not query or not query.strip():
        if structured:
            return {
                "context": "[RAG ERROR] Query cannot be empty.",
                "results": [],
                "meta": {"query": query, "count": 0, "error_code": _errcodes.INVALID_ARG},
            }
        return "[RAG ERROR] Query cannot be empty."

    note = None
    if project is None and projects is None:
        project, note, error = _implicit_scope(query, structured)
        if error is not None:
            return error
    if _mode == "proxy":
        result = _proxy_search(query.strip(), project, projects, top_k, structured,
                               snippet_chars)
    else:
        result = _direct_search(query.strip(), project, projects, top_k, structured,
                                snippet_chars)
    return _with_scope_note(result, note, project)


@mcp_app.tool()
@_resolving
def search_project_context(
    query: str,
    project: str | None = None,
    projects: list[str] | None = None,
    top_k: int = 10,
) -> str:
    """Codebase-first retrieval for development requests (Project Context Mode).

    USE WHEN the user wants to implement a feature, fix a bug, add/modify an
    API or endpoint, refactor, change a workflow, or review architecture —
    i.e. any request that should be grounded in the EXISTING implementation.

    Runs a layered search (project source code → documentation → config),
    reranks by context priority (source code > APIs > workflows > architecture
    > markdown docs), and returns a structured block:

        Relevant Files:        — actual repository files to look at
        Existing Implementation: — what each file already does
        Recommended Changes:    — (you complete this from the request)
        Sample Code:            — (you complete this, matching existing patterns)

    Always prefer extending the existing patterns it surfaces over inventing a
    new design. Cite the returned file paths in your answer.

    This is SEMANTIC DISCOVERY (fuzzy "where might this live / what patterns
    exist"), NOT precise code navigation. It complements but does NOT replace a
    language server / LSP: for exact definitions, references, call sites, rename
    safety, or type/diagnostic checks, use the editor's language tools and read
    the cited files. Do not treat its symbol list as authoritative or exhaustive.

    Args:
        query:    The development request, in natural language.
        project:  Single project ID to scope the search. Omit it (and
                  ``projects``) to use the project you are working in; the
                  result's first line names it, and a folder that is not inside
                  exactly one project is refused with candidates.
        projects: Optional list of project IDs (union search).
        top_k:    Max combined results to return (default 10).
    """
    if not query or not query.strip():
        return "[RAG ERROR] Query cannot be empty."
    note = None
    if project is None and projects is None:
        project, note, error = _implicit_scope(query, False)
        if error is not None:
            return error
    if _mode == "proxy":
        result = _proxy_dev_search(query.strip(), project, projects, top_k)
    else:
        result = _direct_dev_search(query.strip(), project, projects, top_k)
    return _with_scope_note(result, note, project)


@mcp_app.tool()
@_resolving
def find_definition(symbol: str, project: str | None = None, top_k: int = 25) -> str:
    """Find where a symbol is likely DEFINED — file:line leads (cross-file code graph).

    USE WHEN the user asks "where is X defined / where is the X model/class/function",
    or you need to jump to a definition before editing it.

    This is SEMANTIC DISCOVERY, NOT authority: it matches the symbol against the
    code metadata already indexed (symbols / exports / function / class names) and
    returns file:line leads. For exact definitions, references, or rename safety,
    use the editor's language server (LSP) and read the cited file.

    Returns leads ordered definition-first. An empty result is NOT proof the symbol
    doesn't exist — it may live in an unindexed file (check the project's Mode via
    ``project_status``). Pass ``project`` to scope to one project.

    Args:
        symbol: The identifier to locate (function/class/qualified name).
        project: Optional project ID to scope the search.
        top_k: Max candidate chunks to scan (default 25).
    """
    if not symbol or not symbol.strip():
        return "[RAG ERROR] symbol cannot be empty."
    if _mode == "proxy":
        return _proxy_find_definition(symbol.strip(), project, top_k)
    return _direct_find_definition(symbol.strip(), project, top_k)


@mcp_app.tool()
@_resolving
def secret_audit(project: str | None = None) -> str:
    """Audit the indexed content for secret material — file:line + rule names,
    NEVER the value.

    USE WHEN verifying no credentials leaked into the index, or to find files to
    rotate/scrub. Reports files with live secrets (legacy points) and files whose
    secrets are already redaction-masked (rotate them at the source anyway).

    Requires the service to be running. Pass ``project`` to scope to one project.
    """
    if _mode != "proxy":
        return "[RAG ERROR] secret_audit requires the service to be running (rag service start)."
    return _proxy_secret_audit(project)


@mcp_app.tool()
@_resolving
def list_projects() -> str:
    """List all indexed projects in the knowledge base.

    USE TO discover valid project IDs for the ``project`` parameter of
    ``search_knowledge_base``.
    """
    if _mode == "proxy":
        return _proxy_list_projects()
    return _direct_list_projects()


@mcp_app.tool()
@_resolving
def index_status() -> str:
    """Quick "is the knowledge base ready?" check.

    USE TO decide whether a knowledge-base query can succeed right now.
    For a richer operational view, the optional ``service_status`` tool
    is more detailed.
    """
    if _mode == "proxy":
        return _proxy_index_status()
    return _direct_index_status()


def _collection_display(settings) -> str:
    """What to SHOW an agent as the knowledge base's identity.

    Never a name to query. ``settings.collection_name`` names no collection
    under ``per_project`` — the installed v3.4 machine held 15 ``proj_<uuid>``
    collections and no ``markdown_kb`` — so ``get_config`` and ``index_status``
    were reporting a nonexistent collection as the index.

    Direct mode has no service to ask, so it builds a router and CLOSES it: the
    registries hold SQLite handles and a leaked one keeps ``registry.db`` locked
    on Windows.
    """
    try:
        from ragtools.collection_router import build_router

        router, _reg, _fw = build_router(settings)
        try:
            return router.display_name()
        finally:
            router.close()
    except Exception:  # noqa: BLE001 — a label must never fail a tool call
        return ""


# ---------------------------------------------------------------------------
# OPTIONAL tools — registered per settings.mcp_tools
# Each has a WHEN / DO NOT USE first-line docstring to guide agent selection.
# ---------------------------------------------------------------------------


def service_status() -> dict:
    """Live state of the RAG service (collection, watcher, scale, mode).

    USE WHEN: diagnosing failures, reporting status to the user, or
              deciding whether search results may be stale.
    DO NOT USE: for general knowledge queries — ``index_status`` is the
                lighter "is the KB ready?" check.
    """
    if _ops_state is None or _ops_state.mode != "proxy":
        return err(_ops_state or _fallback_state(),
                   "Service is not running — status unavailable.",
                   code=_errcodes.SERVICE_DOWN,
                   hint="Start the service with: rag service start")

    parts: dict = {}
    for label, path in (("status", "/api/status"), ("watcher", "/api/watcher/status")):
        r = proxy_get(_ops_state, path)
        parts[label] = r["data"] if r.get("ok") else {"error": r.get("error", "unknown")}
    return ok(_ops_state, parts)


def recent_activity(limit: int = 50, level: str | None = None) -> dict:
    """Structured slice of the service activity log.

    USE WHEN: investigating "search is wrong" / "nothing got indexed" or
              tracing what happened between two user actions.
    DO NOT USE: for general knowledge queries.

    Args:
        limit: Max events (1-200).
        level: Optional filter — ``info`` / ``warning`` / ``error`` / ``success``.
    """
    limit = max(1, min(int(limit), 200))
    r = proxy_get(_ops_state, "/api/activity", params={"limit": limit})
    if not r.get("ok"):
        return r
    events = r["data"].get("events", [])
    if level:
        events = [e for e in events if e.get("level", "").lower() == level.lower()]
    return ok(_ops_state, {"events": events, "count": len(events)})


def tail_logs(source: str = "service", limit: int = 50) -> dict:
    """Last N lines of a whitelisted service log file.

    USE WHEN: the user asks you to help debug a failure or
              ``service_status`` returned something concerning.
    DO NOT USE: for general knowledge queries.

    Args:
        source: One of ``service``, ``watcher``, ``launcher``, ``watchdog``,
                ``supervisor``, ``tray``, ``qdrant``. Other values are rejected.
                ``qdrant`` is the managed engine's own output — the place to look
                when storage died and you need to know why.
        limit:  Max lines (capped at 500 to keep responses small).
    """
    if _ops_state is not None and _ops_state.mode == "proxy":
        return proxy_get(_ops_state, "/api/logs/tail",
                         params={"source": source, "limit": limit})
    try:
        from ragtools.service.logs import tail
        state = _ops_state or _fallback_state()
        data = tail(state.settings, source=source, limit=limit)
        if "error" in data:
            return err(state, data["error"],
                       code=_errcodes.INVALID_ARG,
                       hint=f"Valid sources: {data.get('available_sources')}")
        return ok(state, data)
    except Exception as e:
        return err(_ops_state or _fallback_state(),
                   f"Log tail failed: {e}", code=_errcodes.BACKEND_ERROR)


def crash_history() -> dict:
    """Unreviewed crash markers (service / supervisor / watcher give-ups).

    USE WHEN: the user asks "did anything go wrong recently?" or you need
              to explain why the index may be stale.
    DO NOT USE: unless the question is about RAG system reliability.
    """
    try:
        from ragtools.service.crash_history import list_unreviewed_crashes
        state = _ops_state or _fallback_state()
        items = list_unreviewed_crashes(state.settings)
        return ok(state, {"count": len(items), "items": items})
    except Exception as e:
        return err(_ops_state or _fallback_state(),
                   f"Could not read crash markers: {e}",
                   code=_errcodes.BACKEND_ERROR)


def get_config() -> dict:
    """Current RAG Tools configuration — chunks, paths, notifications, projects, ports.

    USE WHEN: explaining surprising behaviour to the user or auditing their setup.
    DO NOT USE: for general knowledge queries.
    """
    if _ops_state is not None and _ops_state.mode == "proxy":
        return proxy_get(_ops_state, "/api/config")
    try:
        state = _ops_state or _fallback_state()
        s = state.settings
        payload = {
            "embedding_model": s.embedding_model,
            "chunk_size": s.chunk_size,
            "chunk_overlap": s.chunk_overlap,
            "top_k": s.top_k,
            "score_threshold": s.score_threshold,
            "collection_name": _collection_display(s),
            "service_host": s.service_host,
            "service_port": s.service_port,
            "log_level": s.log_level,
            "qdrant_path": s.qdrant_path,
            "state_db": s.state_db,
            "desktop_notifications": s.desktop_notifications,
            "projects": [p.model_dump() for p in s.projects],
        }
        return ok(state, payload)
    except Exception as e:
        return err(_ops_state or _fallback_state(),
                   f"Could not load config: {e}",
                   code=_errcodes.BACKEND_ERROR)


def get_ignore_rules() -> dict:
    """Full set of ignore rules that decide which files get indexed.

    USE WHEN: the user asks "why isn't X being indexed?" — ignore rules
              are the most common cause. Three layers: built-in defaults,
              config ``ignore_patterns``, and ``.ragignore`` files.
    DO NOT USE: for general queries.
    """
    try:
        from ragtools.ignore import IgnoreRules
        state = _ops_state or _fallback_state()
        rules = IgnoreRules(
            content_root=state.settings.content_root,
            global_patterns=state.settings.ignore_patterns,
            use_ragignore=state.settings.use_ragignore_files,
        )
        patterns = rules.get_all_patterns()
        return ok(state, {
            "built_in": list(patterns.get("built-in", [])),
            "config": list(patterns.get("config", [])),
            "ragignore_files_enabled": state.settings.use_ragignore_files,
        })
    except Exception as e:
        return err(_ops_state or _fallback_state(),
                   f"Could not load ignore rules: {e}",
                   code=_errcodes.BACKEND_ERROR)


def get_paths() -> dict:
    """Absolute filesystem paths RAG Tools uses (data dir, logs, backups, PIDs).

    USE WHEN: you need to tell the user where to look for a log or where
              the index lives.
    DO NOT USE: for general queries.
    """
    from pathlib import Path
    state = _ops_state or _fallback_state()
    s = state.settings
    data_dir = Path(s.data_dir).resolve()
    return ok(state, {
        "data_dir":       str(data_dir),
        "qdrant_path":    str(Path(s.qdrant_path).resolve()),
        "state_db":       str(Path(s.state_db).resolve()),
        "logs_dir":       str(data_dir / "logs"),
        "backups_dir":    str(data_dir / "backups"),
        "service_pid":    str(data_dir / "service.pid"),
        "supervisor_pid": str(data_dir / "supervisor.pid"),
        "tray_pid":       str(data_dir / "tray.pid"),
    })


def system_health() -> dict:
    """One-call structured health check — JSON form of ``rag doctor``.

    USE WHEN: the user opens with "is my RAG setup working?" or after a
              crash to confirm what recovered.
    DO NOT USE: for general queries.
    """
    if _ops_state is not None and _ops_state.mode == "proxy":
        return proxy_get(_ops_state, "/api/system-health")
    return err(_ops_state or _fallback_state(),
               "system_health requires the service to be running.",
               code=_errcodes.SERVICE_DOWN,
               hint="Start the service with: rag service start")


_profile_store_cache = None


def _get_profile_store():
    """The client-profile store (cached), or ``None`` if settings are unavailable.

    Located at ``{data_dir}/profiles.db``. Only consulted when a client profile
    is actually named (see :func:`_active_profile`), so the single-owner default
    never creates or opens it.
    """
    global _profile_store_cache
    if _profile_store_cache is not None:
        return _profile_store_cache
    try:
        from pathlib import Path

        from ragtools.profile_store import ProfileStore

        settings = _settings or (getattr(_ops_state, "settings", None) if _ops_state else None)
        if settings is None:
            return None
        _profile_store_cache = ProfileStore(str(Path(settings.data_dir) / "profiles.db"))
        return _profile_store_cache
    except Exception:
        return None


def _active_profile():
    """Resolve the profile this MCP process serves.

    ``RAG_CLIENT_PROFILE`` unset → the owner (all tools); set → that profile
    loaded from the store (a named-but-absent id fails closed). Only opens the
    store when a profile is actually named, so the default path is side-effect
    free.
    """
    import os

    from ragtools.integration.mcp_authz import resolve_active_profile

    store = _get_profile_store() if os.environ.get("RAG_CLIENT_PROFILE") else None
    return resolve_active_profile(store=store)


def _ops_capability_error(tool: str):
    """Server-side capability re-check for a dict-returning ops tool (S12/S13).

    Returns an ``err(...)`` envelope if the active client profile may not use
    ``tool``, else ``None``. Owner-default grants everything, so this is a no-op
    for the single-owner setup; a retrieval-only profile is refused here before
    any mutation.
    """
    from ragtools.authz import CapabilityDenied
    from ragtools.integration.mcp_authz import require_capability

    state = _ops_state or _fallback_state()
    try:
        require_capability(_active_profile(), tool)
        return None
    except CapabilityDenied as e:
        return err(state, str(e), code=_errcodes.CAPABILITY_DENIED)
    except ValueError as e:
        return err(state, str(e), code=_errcodes.UNAUTHORIZED)


def add_project(
    project_id: str,
    path: str,
    name: str | None = None,
    enabled: bool = True,
) -> dict:
    """Onboard a new project folder. Persists to config and auto-indexes.

    USE WHEN: the user explicitly asks to add / onboard / register a
              specific folder as a project (e.g. "add C:/Work/docs as
              project `docs`"). The ``path`` MUST be an absolute local
              filesystem path the user provided — never guess it.
    DO NOT USE: to rename / edit an existing project (no such tool by
                design — edit via the admin panel), or to delete one.

    Behaviour:
      * Validates the path exists and is a directory (server-side).
      * Rejects duplicate ``project_id`` and duplicate absolute paths.
      * Writes the new entry to the TOML config.
      * Triggers an auto-index 3 s after the response returns, so the
        folder becomes searchable without a separate ``run_index`` call.

    Args:
        project_id: Short lowercase identifier, used in storage keys and as
                    the ``project`` argument elsewhere (e.g. in
                    ``search_knowledge_base``). Must be unique.
        path:       Absolute filesystem path to the project's root folder.
                    Must exist and be a directory. Provided by the user.
        name:       Display name (defaults to ``project_id``).
        enabled:    Whether the project is immediately active (default True).
    """
    _cap = _ops_capability_error("add_project")
    if _cap is not None:
        return _cap
    if _ops_state is None or _ops_state.mode != "proxy":
        return err(
            _ops_state or _fallback_state(),
            "add_project requires the service to be running — config writes "
            "cannot be persisted in direct mode.",
            code=_errcodes.SERVICE_DOWN,
            hint="Start the service with: rag service start",
        )
    if not project_id or not project_id.strip():
        return err(
            _ops_state,
            "project_id cannot be empty.",
            code=_errcodes.INVALID_ARG,
        )
    if not path or not path.strip():
        return err(
            _ops_state,
            "path cannot be empty. Pass the absolute folder path the user "
            "specified.",
            code=_errcodes.INVALID_ARG,
        )
    gate = _cooldown_guard("add_project")
    if gate is not None:
        return gate
    result = proxy_post(
        _ops_state,
        "/api/projects",
        json={
            "id": project_id.strip(),
            "name": (name or project_id).strip(),
            "path": path.strip(),
            "enabled": bool(enabled),
            "ignore_patterns": [],
        },
    )
    if result.get("ok"):
        _write_cooldown.mark("add_project")
    return result


def run_index(project: str) -> dict:
    """Run an incremental index for one project. Idempotent.

    USE WHEN: the user just added/edited a file in the project and wants
              it searchable now. Safe to call repeatedly — unchanged files
              are skipped.
    DO NOT USE: for general queries. This is a maintenance action.

    Args:
        project: Project ID.
    """
    _cap = _ops_capability_error("run_index")
    if _cap is not None:
        return _cap
    gate = _cooldown_guard("run_index")
    if gate is not None:
        return gate
    result = proxy_post(_ops_state, "/api/index",
                       json={"project": project, "full": False})
    if result.get("ok"):
        _write_cooldown.mark("run_index")
    return result


def reindex_project(project: str, confirm_token: str) -> dict:
    """Drop a project's indexed data and re-index it from scratch.

    USE WHEN: the project's index is known-corrupt, after a major content
              change, or after tightening ignore rules.
    DO NOT USE: as a first-line fix for search quality — try ``run_index``
                first. This is destructive per-project; auto-backed-up.

    Args:
        project: Project ID.
        confirm_token: Must equal the project ID exactly. Defeats blind
                       invocation by a prompt-injected instruction that
                       doesn't know the specific project name the user
                       is working on.
    """
    _cap = _ops_capability_error("reindex_project")
    if _cap is not None:
        return _cap
    if confirm_token != project:
        return err(
            _ops_state or _fallback_state(),
            "reindex_project requires confirm_token to equal the project ID.",
            code=_errcodes.CONFIRM_TOKEN_MISMATCH,
            hint=f"Pass confirm_token={project!r} to proceed.",
        )
    gate = _cooldown_guard("reindex_project")
    if gate is not None:
        return gate
    result = proxy_post(_ops_state, f"/api/projects/{project}/reindex")
    if result.get("ok"):
        _write_cooldown.mark("reindex_project")
    return result


def set_project_mode(project: str, mode: str, confirm_token: str = "") -> dict:
    """Set a project's Mode — what it indexes:
      - "docs"    = documentation / text / Markdown only (default)
      - "code"    = source & config files only (no docs-only Markdown)
      - "general" = both docs and code/config
    Secret-bearing files are ALWAYS excluded, regardless of Mode.

    USE WHEN: the user asks to change what a project indexes, e.g. "index the
              code in project X" (-> code or general), "make X docs-only" (-> docs).
    DO NOT USE: for content search (that's search_knowledge_base). This mutates
                project config and triggers a delete-aware reindex.

    Args:
        project: Project ID.
        mode: "docs", "code", or "general".
        confirm_token: Required for any narrowing Mode ("docs" or "code"), which
                       PURGES the now-excluded chunks. Must equal the project ID,
                       so a prompt-injected call can't blindly strip a project's
                       content. Not required for "general" (purely additive).
    """
    _cap = _ops_capability_error("set_project_mode")
    if _cap is not None:
        return _cap
    if _ops_state is None or _ops_state.mode != "proxy":
        return err(
            _ops_state or _fallback_state(),
            "set_project_mode requires the service to be running — config "
            "writes cannot be persisted in direct mode.",
            code=_errcodes.SERVICE_DOWN,
            hint="Start the service with: rag service start",
        )
    if not project or not project.strip():
        return err(_ops_state, "project cannot be empty.", code=_errcodes.INVALID_ARG)
    if mode not in ("docs", "code", "general"):
        return err(
            _ops_state,
            "mode must be one of: docs, code, general.",
            code=_errcodes.INVALID_ARG,
            hint="Use 'general' to index both docs and code.",
        )
    if mode != "general" and confirm_token != project:
        return err(
            _ops_state,
            f"Setting mode to {mode!r} purges the project's now-excluded chunks; "
            "confirm_token must equal the project ID.",
            code=_errcodes.CONFIRM_TOKEN_MISMATCH,
            hint=f"Pass confirm_token={project!r} to proceed.",
        )
    gate = _cooldown_guard("set_project_mode")
    if gate is not None:
        return gate
    result = proxy_post(
        _ops_state,
        f"/api/projects/{project.strip()}/mode",
        json={"mode": mode},
    )
    if result.get("ok"):
        _write_cooldown.mark("set_project_mode")
    return result


def add_project_ignore_rule(project: str, pattern: str) -> dict:
    """Add an ignore pattern to a specific project's config.

    USE WHEN: the user wants certain files excluded from indexing.
              Ideally call ``preview_ignore_effect`` FIRST to verify what
              the pattern would affect. After adding, call ``run_index``
              or ``reindex_project`` to make the change effective.
    DO NOT USE: as a fix for search relevance — it removes content from
                the index rather than reranking.

    Args:
        project: Project ID.
        pattern: Gitignore-style pattern.
    """
    # The capability check comes FIRST. Through v3.5.0 this tool (and its
    # `remove` twin) enforced only the cooldown — a rate limit is not an
    # authorization decision, so a retrieval-only client could shrink another
    # client's index one pattern at a time, at a polite pace.
    _cap = _ops_capability_error("add_project_ignore_rule")
    if _cap is not None:
        return _cap
    gate = _cooldown_guard("add_project_ignore_rule")
    if gate is not None:
        return gate
    result = proxy_post(_ops_state, f"/api/projects/{project}/ignore",
                       json={"pattern": pattern})
    if result.get("ok"):
        _write_cooldown.mark("add_project_ignore_rule")
    return result


def remove_project_ignore_rule(project: str, pattern: str) -> dict:
    """Remove an ignore pattern from a specific project's config.

    USE WHEN: reverting a previously added ignore rule. After removing,
              call ``reindex_project`` so previously excluded files get
              picked up.
    DO NOT USE: as a content-management tool. This only affects future
                index behaviour.

    Args:
        project: Project ID.
        pattern: Pattern to remove (exact match).
    """
    _cap = _ops_capability_error("remove_project_ignore_rule")
    if _cap is not None:
        return _cap
    gate = _cooldown_guard("remove_project_ignore_rule")
    if gate is not None:
        return gate
    result = proxy_delete(_ops_state, f"/api/projects/{project}/ignore",
                         params={"pattern": pattern})
    if result.get("ok"):
        _write_cooldown.mark("remove_project_ignore_rule")
    return result


# --- Shared dependencies (catalog + per-project links) ---------------------


def list_dependencies() -> dict:
    """List the shared-dependency catalog and which projects use each entry.

    USE WHEN: before adding a dependency (it may already exist), before
              linking one to a project, or to answer "is this framework
              indexed and who shares it".
    DO NOT USE: for content queries — this describes configuration, not
                knowledge. To search a framework's code, just search the
                project that links it.
    """
    _cap = _ops_capability_error("list_dependencies")
    if _cap is not None:
        return _cap
    if _ops_state is None or _ops_state.mode != "proxy":
        return err(_ops_state or _fallback_state(),
                   "list_dependencies requires the service to be running.",
                   code=_errcodes.SERVICE_DOWN,
                   hint="Start the service with: rag service start")
    return proxy_get(_ops_state, "/api/dependencies")


def add_dependency(dependency_id: str, path: str, name: str | None = None) -> dict:
    """Register a shared dependency (a vendored framework) in the catalog.

    USE WHEN: the user names a folder that several projects share — a vendored
              Odoo core, a checked-in SDK — and wants it indexed once rather
              than once per project.
    DO NOT USE: to add a PROJECT (use ``add_project``), or to make a project
                use this (adding only registers it; call
                ``set_project_dependencies`` to link it).

    Adding indexes nothing on its own: a catalog entry is a declaration. The
    corpus is built when the first project links it.

    Args:
        dependency_id: Short lowercase id projects will select by. Must be unique.
        path:          ABSOLUTE path to the dependency's root folder. Never
                       guess it — a catalog entry is shared by many projects,
                       so it has no project to be relative to.
        name:          Display name (defaults to the folder name).
    """
    _cap = _ops_capability_error("add_dependency")
    if _cap is not None:
        return _cap
    if _ops_state is None or _ops_state.mode != "proxy":
        return err(_ops_state or _fallback_state(),
                   "add_dependency requires the service to be running — config "
                   "writes cannot be persisted in direct mode.",
                   code=_errcodes.SERVICE_DOWN,
                   hint="Start the service with: rag service start")
    if not (dependency_id or "").strip():
        return err(_ops_state, "dependency_id cannot be empty.",
                   code=_errcodes.INVALID_ARG)
    if not (path or "").strip():
        return err(_ops_state,
                   "path cannot be empty. Pass the absolute folder path the "
                   "user specified.",
                   code=_errcodes.INVALID_ARG)
    gate = _cooldown_guard("add_dependency")
    if gate is not None:
        return gate
    result = proxy_post(_ops_state, "/api/dependencies", json={
        "id": dependency_id.strip().lower(),
        "path": path.strip(),
        "name": (name or "").strip(),
    })
    if result.get("ok"):
        _write_cooldown.mark("add_dependency")
    return result


def set_project_dependencies(project: str, dependencies: list[str]) -> dict:
    """Set which catalog dependencies a project uses. REPLACES the whole list.

    USE WHEN: the user wants a project to use (or stop using) shared
              dependencies. Call ``list_dependencies`` first to get valid ids.
    DO NOT USE: with a partial list intending to add one — this is a
                REPLACEMENT. Pass every id the project should keep, or you
                will unlink the rest.

    Effects: linked folders are indexed once into a shared collection and left
    out of the project's own; unlinking releases the corpus (dropping it when
    no project uses it) and re-indexes the project so its files return.

    Args:
        project:      Project ID.
        dependencies: Catalog ids the project should use. Pass ``[]`` to use none.
    """
    _cap = _ops_capability_error("set_project_dependencies")
    if _cap is not None:
        return _cap
    if _ops_state is None or _ops_state.mode != "proxy":
        return err(_ops_state or _fallback_state(),
                   "set_project_dependencies requires the service to be running.",
                   code=_errcodes.SERVICE_DOWN,
                   hint="Start the service with: rag service start")
    if not (project or "").strip():
        return err(_ops_state, "project cannot be empty.", code=_errcodes.INVALID_ARG)
    if dependencies is None:
        return err(_ops_state,
                   "dependencies must be a list of catalog ids — pass [] to "
                   "clear them, never omit it.",
                   code=_errcodes.INVALID_ARG)
    gate = _cooldown_guard("set_project_dependencies")
    if gate is not None:
        return gate
    result = proxy_put(_ops_state, f"/api/projects/{project.strip()}/dependencies",
                       json={"dependencies": [str(d).strip() for d in dependencies if str(d).strip()]})
    if result.get("ok"):
        _write_cooldown.mark("set_project_dependencies")
    return result


def remove_dependency(dependency_id: str, confirm_token: str, cascade: bool = False) -> dict:
    """Delete a catalog entry. Refused while projects use it unless cascade.

    USE WHEN: the user no longer wants a shared dependency indexed at all.
    DO NOT USE: to stop ONE project using it — that is
                ``set_project_dependencies`` with the id omitted. Deleting the
                entry affects every project that links it.

    Args:
        dependency_id: Catalog id to remove.
        confirm_token: Must equal ``dependency_id`` exactly. Defeats a blind
                       call, since this changes what several projects search.
        cascade:       Unlink from every project first. Without it, a linked
                       entry is refused so the effect is never a surprise.
    """
    _cap = _ops_capability_error("remove_dependency")
    if _cap is not None:
        return _cap
    if _ops_state is None or _ops_state.mode != "proxy":
        return err(_ops_state or _fallback_state(),
                   "remove_dependency requires the service to be running.",
                   code=_errcodes.SERVICE_DOWN,
                   hint="Start the service with: rag service start")
    if confirm_token != dependency_id:
        return err(_ops_state,
                   "remove_dependency requires confirm_token to equal the "
                   "dependency id.",
                   code=_errcodes.INVALID_ARG,
                   hint=f"Pass confirm_token={dependency_id!r} to proceed.")
    gate = _cooldown_guard("remove_dependency")
    if gate is not None:
        return gate
    result = proxy_delete(
        _ops_state,
        f"/api/dependencies/{dependency_id.strip()}"
        + ("?cascade=true" if cascade else ""),
    )
    if result.get("ok"):
        _write_cooldown.mark("remove_dependency")
    return result


def project_status(project: str) -> dict:
    """Single-project orientation: enabled, Mode (docs/code/general), path,
    file/chunk counts, file-type breakdown, last indexed.

    USE WHEN: the user just said they're working on project X and you want a
              one-call overview before searching or acting on it. The ``mode``
              field tells you whether code is even indexed (docs = it is not).
    DO NOT USE: for general knowledge queries — search the project directly.
    """
    if _ops_state is None or _ops_state.mode != "proxy":
        return err(_ops_state or _fallback_state(),
                   "project_status requires the service to be running.",
                   code=_errcodes.SERVICE_DOWN,
                   hint="Start the service with: rag service start")
    return proxy_get(_ops_state, f"/api/projects/{project}/status")


def project_summary(project: str, top_files: int = 10) -> dict:
    """Content-focused snapshot for a project — top files by chunk count.

    USE WHEN: the user asks "what's in project X?" — answers via file sizes
              and top contributors, not a search hit list.
    DO NOT USE: for searching content — use ``search_knowledge_base``.

    Args:
        project:   Project ID.
        top_files: Number of top-chunk-count files to return (1-50).
    """
    if _ops_state is None or _ops_state.mode != "proxy":
        return err(_ops_state or _fallback_state(),
                   "project_summary requires the service to be running.",
                   code=_errcodes.SERVICE_DOWN,
                   hint="Start the service with: rag service start")
    return proxy_get(
        _ops_state,
        f"/api/projects/{project}/summary",
        params={"top_files": top_files},
    )


def list_project_files(project: str, limit: int = 200) -> dict:
    """List files recorded in the state DB for one project.

    USE WHEN: the user says "I added file X, did it get indexed?" — lets you
              check for that specific path.
    DO NOT USE: for general search — content search is ``search_knowledge_base``.
    """
    if _ops_state is None or _ops_state.mode != "proxy":
        return err(_ops_state or _fallback_state(),
                   "list_project_files requires the service to be running.",
                   code=_errcodes.SERVICE_DOWN,
                   hint="Start the service with: rag service start")
    return proxy_get(
        _ops_state,
        f"/api/projects/{project}/files",
        params={"limit": limit},
    )


def get_project_ignore_rules(project: str) -> dict:
    """Effective ignore rules for a project — built-in, config, project-specific.

    USE WHEN: the user asks "why isn't file X being indexed in project Y?"
              Ignore rules are the most common cause.
    DO NOT USE: for the global ignore view — ``get_ignore_rules`` covers that.
    """
    if _ops_state is None or _ops_state.mode != "proxy":
        return err(_ops_state or _fallback_state(),
                   "get_project_ignore_rules requires the service to be running.",
                   code=_errcodes.SERVICE_DOWN,
                   hint="Start the service with: rag service start")
    return proxy_get(_ops_state, f"/api/projects/{project}/ignore")


def preview_ignore_effect(project: str, pattern: str) -> dict:
    """Dry-run: which files in the project WOULD be excluded by this pattern?

    USE WHEN: you're about to suggest adding an ignore pattern and want to
              verify its effect first. Returns the list of currently-indexed
              files the pattern would exclude. DOES NOT modify anything.
    DO NOT USE: to actually add the pattern — that requires a write tool.

    Args:
        project: Project ID.
        pattern: Gitignore-style pattern to test.
    """
    # preview_ignore_effect doesn't take a confirm token, so it's just a
    # proxy POST — reuse the shared helper.
    return proxy_post(
        _ops_state,
        f"/api/projects/{project}/ignore/preview",
        json={"pattern": pattern},
    )


def list_indexed_paths(project: str | None = None, limit: int = 200) -> dict:
    """List files currently recorded in the state DB.

    USE WHEN: the user reports "I added a file but it's not showing up".
    DO NOT USE: for general queries.

    Args:
        project: Optional project-ID filter.
        limit:   Max rows to return (1-1000).
    """
    import sqlite3
    from pathlib import Path
    state = _ops_state or _fallback_state()
    try:
        db_path = Path(state.settings.state_db)
        if not db_path.is_file():
            return err(state, "State DB does not exist yet.",
                       code=_errcodes.BACKEND_ERROR,
                       hint="Run: rag index .")
        limit = max(1, min(int(limit), 1000))
        conn = sqlite3.connect(db_path)
        try:
            if project:
                cur = conn.execute(
                    "SELECT file_path, project_id FROM file_state WHERE project_id = ? LIMIT ?",
                    (project, limit),
                )
            else:
                cur = conn.execute(
                    "SELECT file_path, project_id FROM file_state LIMIT ?", (limit,),
                )
            rows = [{"path": r[0], "project": r[1]} for r in cur.fetchall()]
            return ok(state, {"count": len(rows), "files": rows})
        finally:
            conn.close()
    except Exception as e:
        return err(state, f"Could not read state DB: {e}",
                   code=_errcodes.BACKEND_ERROR)


def _points_display(value) -> str:
    """``None`` means "could not count", which is not "empty".

    The service now reports ``points_count: null`` when the store is
    unreachable, because rendering a confident ``0`` beside a state DB claiming
    145,906 chunks is how a working index reads as data loss.
    """
    return "unknown (storage unreachable)" if value is None else str(value)


def _fallback_state() -> McpState:
    """Build an ephemeral McpState when _ops_state wasn't initialised.

    This only happens in odd test paths or misuse — the real path always
    calls ``_initialize()`` which sets ``_ops_state``.
    """
    s = McpState(_settings or Settings())
    s.mode = "degraded"
    return s


# ---------------------------------------------------------------------------
# Proxy-mode search impls (unchanged from pre-consolidation)
# ---------------------------------------------------------------------------


def _proxy_search(
    query: str,
    project: str | None,
    projects: list[str] | None,
    top_k: int,
    structured: bool = False,
    snippet_chars: int = 600,
) -> str | dict:
    try:
        params = {"query": query, "top_k": top_k, "compact": True}
        if snippet_chars != 600:
            params["snippet_chars"] = snippet_chars
        if projects:
            params["projects"] = ",".join(p for p in projects if p)
        elif project:
            params["project"] = project
        if structured:
            params["structured"] = "true"
        r = _http_client.get("/api/search", params=params)
        if r.status_code == 200:
            body = r.json()
            if structured:
                # The backend already shaped this into {context, results, meta}.
                return body
            return body["formatted"]
        if structured:
            return {
                "context": f"[RAG ERROR] Service returned {r.status_code}",
                "results": [],
                "meta": {"query": query, "count": 0,
                          "error_code": _errcodes.PROXY_HTTP_5XX if r.status_code >= 500 else _errcodes.PROXY_HTTP_4XX},
            }
        return f"[RAG ERROR] Service returned {r.status_code}: {r.text}"
    except Exception as e:
        if structured:
            return {
                "context": f"[RAG ERROR] {e}",
                "results": [],
                "meta": {"query": query, "count": 0,
                          "error_code": _errcodes.PROXY_CONNECT_FAILED},
            }
        return _proxy_error(e)


def _proxy_dev_search(
    query: str,
    project: str | None,
    projects: list[str] | None,
    top_k: int,
) -> str:
    try:
        params: dict = {"query": query, "top_k": top_k}
        if projects:
            params["projects"] = ",".join(p for p in projects if p)
        elif project:
            params["project"] = project
        r = _http_client.get("/api/dev-search", params=params)
        if r.status_code == 200:
            return r.json().get("formatted", "[RAG ERROR] Empty dev-search response.")
        return f"[RAG ERROR] Service returned {r.status_code}: {r.text}"
    except Exception as e:
        return _proxy_error(e)


def _direct_dev_search(
    query: str,
    project: str | None,
    projects: list[str] | None,
    top_k: int,
) -> str:
    error = _check_ready()
    if error:
        return f"[RAG ERROR] {error}"

    cap = _capability_error("search_project_context", False, query)
    if cap is not None:
        return cap

    stale = _migration_error(False, query)
    if stale is not None:
        return stale

    projects, scope_err = _authorized_scope(project, projects, False, query)
    if scope_err is not None:
        return scope_err
    project = None

    client = None
    router = None
    try:
        # Fail-closed (S1/A2): dev-search bypasses the owner, so enforce scope
        # here too — an unscoped/empty scope is refused, never widened.
        resolve_scope(project, projects, allow_unscoped=False)

        from ragtools.collection_router import build_router
        from ragtools.retrieval.dev_pipeline import dev_search
        from ragtools.retrieval.formatter import format_dev_context
        from ragtools.retrieval.searcher import Searcher

        client = _get_direct_client()
        # Same routing as the service's /api/dev-search, for the same reason:
        # an unrouted dev search under per_project reads nothing and reports it
        # as "no matches".
        router, _reg, _fw = build_router(_settings)
        searcher = Searcher(client=client, encoder=_encoder, settings=_settings,
                            collections=router.read_collections(
                                project_id=project, project_ids=projects),
                            router=router)
        outcome = dev_search(
            searcher, query,
            project_id=project, project_ids=projects, top_k=top_k,
            force_dev=True,  # the dev tool is always code-first
        )
        return format_dev_context(outcome.results, query, outcome.triggers,
                                  outcome.warnings, outcome.code_indexed)
    except ScopeUnresolvedError as e:
        return f"[RAG ERROR] SCOPE_UNRESOLVED: {e}"
    except Exception as e:
        logger.exception("dev-search failed")
        return f"[RAG ERROR] dev-search failed: {e}"
    finally:
        if router is not None:
            router.close()
        if client:
            del client


def _proxy_find_definition(symbol: str, project: str | None, top_k: int) -> str:
    try:
        params: dict = {"symbol": symbol, "top_k": top_k}
        if project:
            params["project"] = project
        r = _http_client.get("/api/definitions", params=params)
        if r.status_code == 200:
            from ragtools.retrieval.formatter import format_definitions
            return format_definitions(symbol, r.json().get("definitions", []))
        return f"[RAG ERROR] Service returned {r.status_code}: {r.text}"
    except Exception as e:
        return _proxy_error(e)


def _direct_find_definition(symbol: str, project: str | None, top_k: int) -> str:
    error = _check_ready()
    if error:
        return f"[RAG ERROR] {error}"

    cap = _capability_error("find_definition", False, symbol)
    if cap is not None:
        return cap

    stale = _migration_error(False, symbol)
    if stale is not None:
        return stale

    allowed, scope_err = _authorized_scope(project, None, False, symbol)
    if scope_err is not None:
        return scope_err
    # `find_definitions` takes ONE project, so a restricted client with several
    # has to say which. Refusing is the only fail-closed answer available: an
    # unscoped lookup would search every client's code, and silently picking the
    # first would answer about a project the caller did not name.
    if allowed is None:
        pass                                   # owner: unchanged
    elif len(allowed) == 1:
        project = allowed[0]
    else:
        return _envelope(
            f"this client is scoped to {len(allowed)} projects; name one with "
            f"`project=` — a symbol lookup searches a single project",
            _errcodes.SCOPE_UNRESOLVED, False, symbol)

    client = None
    router = None
    try:
        from ragtools.collection_router import build_router
        from ragtools.retrieval.codegraph import find_definitions
        from ragtools.retrieval.formatter import format_definitions
        from ragtools.retrieval.searcher import Searcher

        client = _get_direct_client()
        router, _reg, _fw = build_router(_settings)
        # A symbol may be defined in the project or in a framework it links —
        # both, and only those, as the service's code graph already reads.
        collections = router.read_collections(project_id=project)
        searcher = Searcher(client=client, encoder=_encoder, settings=_settings,
                            collections=collections, router=router)
        searcher.definition_collections = collections
        searcher.collection_scoped = router.is_per_project
        defs = find_definitions(searcher, symbol, project_id=project, top_k=top_k)
        return format_definitions(symbol, defs)
    except Exception as e:
        logger.exception("find_definition failed")
        return f"[RAG ERROR] find_definition failed: {e}"
    finally:
        if router is not None:
            router.close()
        if client:
            del client


def _proxy_secret_audit(project: str | None) -> str:
    try:
        params: dict = {}
        if project:
            params["project"] = project
        r = _http_client.get("/api/secret-audit", params=params)
        if r.status_code == 200:
            from ragtools.retrieval.formatter import format_secret_audit
            return format_secret_audit(r.json())
        return f"[RAG ERROR] Service returned {r.status_code}: {r.text}"
    except Exception as e:
        return _proxy_error(e)


def _proxy_list_projects() -> str:
    try:
        r = _http_client.get("/api/projects")
        if r.status_code == 200:
            data = r.json()["projects"]
            if not data:
                return "No projects found in the knowledge base."
            lines = [f"Indexed projects ({len(data)}):"]
            for p in data:
                lines.append(f"  - {p['project_id']} ({p['files']} files, {p['chunks']} chunks)")
            return "\n".join(lines)
        return f"[RAG ERROR] Service returned {r.status_code}: {r.text}"
    except Exception as e:
        return _proxy_error(e)


def _proxy_index_status() -> str:
    try:
        r = _http_client.get("/api/status")
        if r.status_code == 200:
            data = r.json()
            projects = data.get("projects", []) or []
            # An agent that knows the index predates hybrid search can say why
            # an exact-symbol query ranked poorly, instead of concluding the
            # symbol is absent.
            notice = (data.get("retrieval") or {}).get("notice") or ""
            tail = f"\n  Note: {notice}" if notice else ""
            return (
                f"[RAG STATUS] Knowledge base is ready (proxy mode).\n"
                f"  Collection: {data.get('collection_name', 'unknown')}\n"
                f"  Total files: {data.get('total_files', 0)}\n"
                f"  Total chunks: {data.get('total_chunks', 0)}\n"
                f"  Points: {_points_display(data.get('points_count'))}\n"
                f"  Projects: {', '.join(projects) if projects else '-'}\n"
                f"  Embedding model: {_settings.embedding_model}\n"
                f"  Score threshold: {_settings.score_threshold}\n"
                f"  Mode: proxy (forwarding to service)"
                f"{tail}"
            )
        return f"[RAG ERROR] Service returned {r.status_code}: {r.text}"
    except Exception as e:
        return _proxy_error(e)


def _proxy_error(e: Exception) -> str:
    import httpx
    if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
        return (
            "[RAG ERROR] Service unavailable. "
            "The RAG service may have stopped. "
            "Restart with: rag service start"
        )
    return f"[RAG ERROR] Proxy request failed: {e}"


# ---------------------------------------------------------------------------
# Direct-mode search impls (unchanged from pre-consolidation)
# ---------------------------------------------------------------------------


def _get_direct_client():
    return _settings.get_qdrant_client()


def _capability_error(tool: str, structured: bool, query: str):
    """Return an error envelope if the active profile may not use ``tool``, else ``None``.

    Resolves the active client profile (owner by default — see
    :func:`ragtools.integration.mcp_authz.resolve_active_profile`) and re-checks
    the capability server-side. A refusal or a misconfigured profile becomes the
    standard ``{context, results, meta.error_code}`` envelope.
    """
    from ragtools.authz import CapabilityDenied
    from ragtools.integration.mcp_authz import require_capability

    try:
        require_capability(_active_profile(), tool)
        return None
    except CapabilityDenied as e:
        code, detail = _errcodes.CAPABILITY_DENIED, str(e)
    except ValueError as e:
        code, detail = _errcodes.UNAUTHORIZED, str(e)
    msg = f"[RAG ERROR] {code}: {detail}"
    if structured:
        return {
            "context": msg,
            "results": [],
            "meta": {"query": query, "count": 0, "error_code": code},
        }
    return msg


def _envelope(message: str, code: str, structured: bool, query: str) -> "Any":
    """The one error shape every direct-mode retrieval path returns."""
    msg = f"[RAG ERROR] {code}: {message}"
    if structured:
        return {"context": msg, "results": [],
                "meta": {"query": query, "count": 0, "error_code": code}}
    return msg


def _authorized_scope(project, projects, structured: bool, query: str):
    """``(projects_or_None, error_or_None)`` — the scope this client may read.

    The missing enforcement. ``_capability_error`` checks the tool NAME and
    nothing checked the SCOPE, so a client restricted to one set of projects
    could omit the ``project`` argument and read everything indexed on the
    machine. The owner default is deliberately unchanged: ``None`` still means
    "search all", because for a single-owner install it always did.
    """
    from ragtools.integration.mcp_authz import scope_for_search
    from ragtools.profiles import ScopeDenied

    try:
        return scope_for_search(_active_profile(), project, projects), None
    except ScopeDenied as e:
        return None, _envelope(str(e), _errcodes.SCOPE_UNRESOLVED, structured, query)
    except ValueError as e:
        return None, _envelope(str(e), _errcodes.UNAUTHORIZED, structured, query)


def _working_directory() -> tuple[Optional[str], str]:
    """``(folder, where_it_came_from)`` for the session this server serves.

    ``CLAUDE_PROJECT_DIR`` first: Claude Code documents that it sets it in a
    spawned MCP server's environment to the project root. The process working
    directory is the fallback — its value for a stdio server is not documented,
    so the answer always says which one was used.
    """
    d = os.environ.get("CLAUDE_PROJECT_DIR")
    if d and d.strip():
        return d.strip(), "CLAUDE_PROJECT_DIR"
    try:
        return os.getcwd(), "the working directory"
    except OSError:
        return None, "the working directory"


def _implicit_scope(query: str, structured: bool):
    """``(project, note, error)`` for a search that named no project (#18).

    Through 3.5.2 such a call was refused with a bare ``SCOPE_UNRESOLVED`` and
    agents gave up. Now the project the session is working in is used — exactly
    one, or none:

    * resolved → ``(project, note, None)``; the note names the project and how
      it was found, and is prepended to the result;
    * not resolved → ``(None, None, error)``; the error lists the candidate
      projects and how to retry. Nothing is searched.

    Owner only. A restricted client profile returns ``(None, None, None)`` and
    keeps its existing behaviour (narrowing to its own projects), so this can
    never widen what a restricted client reads. In proxy mode the LIVE project
    list answers (``/api/scope``); the local settings are the fallback.
    """
    try:
        profile = _active_profile()
    except Exception:  # noqa: BLE001 — the existing path reports profile errors
        return None, None, None
    if getattr(profile, "allowed_projects", None) is not None:
        return None, None, None
    # A store that cannot answer at all is the more useful message: asking for
    # a project first would only cost the agent a turn before the same failure.
    if _mode != "proxy" and _check_ready():
        return None, None, None

    cwd, source = _working_directory()
    resolved = None
    if _mode == "proxy" and _http_client is not None and cwd:
        try:
            r = _http_client.get("/api/scope", params={"cwd": cwd})
            if r.status_code == 200:
                body = r.json()
                resolved = (body.get("project"), tuple(body.get("candidates") or ()))
        except Exception as e:  # noqa: BLE001 — fall back to local settings
            logger.debug("scope lookup failed, using local settings: %s", e)
    if resolved is None:
        from ragtools.retrieval.scope import resolve_from_cwd
        r2 = resolve_from_cwd(cwd, list(getattr(_settings, "projects", None) or []))
        resolved = (r2.project_id, r2.candidates)
    project, candidates = resolved

    if project:
        note = (f"[RAG scope: project={project} — resolved from {source} ({cwd}). "
                f"Pass project=\"<id>\" to search another project.]")
        return project, note, None

    where = f"{source} ({cwd})" if cwd else "no working directory is known, and it"
    if candidates:
        hint = (f"That folder contains these projects: {', '.join(candidates)}. "
                "Retry with project=\"<one of them>\", or projects=[...] for several.")
    else:
        hint = ("It is not inside any indexed project. Call list_projects() and "
                "retry with project=\"<id>\".")
    message = (f"No project was given, and {where} does not identify exactly one "
               f"indexed project. {hint} Searches are never run across every "
               "project implicitly.")
    error = _envelope(message, _errcodes.SCOPE_UNRESOLVED, structured, query)
    if structured:
        error["meta"]["candidates"] = list(candidates)
    return None, None, error


def _with_scope_note(result, note: Optional[str], project: Optional[str]):
    """Say, in the result itself, which project an implicit scope chose."""
    if not note:
        return result
    if isinstance(result, dict):
        result = dict(result)
        meta = dict(result.get("meta") or {})
        meta["scope"] = {"project": project, "source": "implicit", "note": note}
        result["meta"] = meta
        result["context"] = f"{note}\n\n{result.get('context', '')}"
        return result
    return f"{note}\n\n{result}"


def _migration_error(structured: bool, query: str):
    """Refuse to answer from a half-built index, in DIRECT mode too.

    ``guard_ready`` lives in ``QdrantOwner.search``, which the proxy path reaches
    and the direct path does not — it builds a ``Searcher`` itself. So while a
    layout rebuild was pending, an MCP client talking to the store directly got
    the ordinary "no matches" shape from an index that simply had not been built
    yet: the one answer that is both wrong and completely convincing.
    """
    try:
        from ragtools.upgrade import relayout
    except Exception:  # noqa: BLE001
        return None
    try:
        relayout.guard_ready(_settings)
    except relayout.MigrationInProgress as e:
        return _envelope(str(e), _errcodes.SERVICE_DOWN, structured, query)
    except Exception:  # noqa: BLE001 — never let readiness reporting break search
        return None
    return None


def _direct_search(
    query: str,
    project: str | None,
    projects: list[str] | None,
    top_k: int,
    structured: bool = False,
    snippet_chars: int = 600,
) -> str | dict:
    error = _check_ready()
    if error:
        if structured:
            return {
                "context": f"[RAG ERROR] {error}",
                "results": [],
                "meta": {"query": query, "count": 0,
                          "error_code": _errcodes.SERVICE_DOWN},
            }
        return f"[RAG ERROR] {error}"

    # Server-side capability re-check (S12/S13 §24.2). With no profile configured
    # the active profile is the owner (grants every tool), so this is a no-op for
    # the single-owner default; a configured restricted profile is refused here
    # regardless of what its tool list showed.
    cap_err = _capability_error("search_knowledge_base", structured, query)
    if cap_err is not None:
        return cap_err

    stale = _migration_error(structured, query)
    if stale is not None:
        return stale

    projects, scope_err = _authorized_scope(project, projects, structured, query)
    if scope_err is not None:
        return scope_err
    project = None      # the authorized list is now the only scope that counts

    client = None
    router = None
    try:
        from ragtools.collection_router import build_router
        from ragtools.retrieval.formatter import format_context_compact
        from ragtools.retrieval.searcher import Searcher

        client = _get_direct_client()
        # Route it exactly as the service does. A bare Searcher falls back to
        # the legacy single-collection name, which under per_project names
        # nothing that exists — so direct mode answered "no matches" for a
        # fully indexed machine, while the same query through the service
        # returned hits. Two surfaces, opposite answers.
        router, _reg, _fw = build_router(_settings)
        searcher = Searcher(client=client, encoder=_encoder, settings=_settings,
                            router=router)

        results = searcher.search(
            query=query,
            project_id=project,
            project_ids=projects,
            top_k=top_k,
            score_threshold=_settings.score_threshold,
            # Fail-closed (S1/A2): MCP-direct refuses an unscoped/empty scope
            # just like the service path — no silent global search.
            allow_unscoped=False,
            collections=router.read_collections(project_id=project,
                                                project_ids=projects),
            collection_scoped=router.is_per_project,
        )
        context = format_context_compact(results, query, snippet_chars=snippet_chars)
        if structured:
            return {
                "context": context,
                "results": [
                    {
                        "score": r.score,
                        "confidence": r.confidence,
                        "text": r.raw_text,
                        "file_path": r.file_path,
                        "project_id": r.project_id,
                        "headings": r.headings,
                        # Which source answered. The service surface has carried
                        # this since the label existed; direct mode dropped it,
                        # so the same hit was framework-attributed on one
                        # surface and unattributed on the other.
                        "scope": r.scope,
                        "scope_source": r.scope_source,
                    }
                    for r in results
                ],
                "meta": {
                    "query": query,
                    "count": len(results),
                    "project": project,
                    "projects": projects,
                    "top_k": top_k,
                    "mode": "direct",
                },
            }
        return context
    except ScopeUnresolvedError as e:
        if structured:
            return {
                "context": f"[RAG ERROR] {e}",
                "results": [],
                "meta": {"query": query, "count": 0,
                          "error_code": _errcodes.SCOPE_UNRESOLVED},
            }
        return f"[RAG ERROR] SCOPE_UNRESOLVED: {e}"
    except Exception as e:
        logger.exception("Search failed")
        if structured:
            return {
                "context": f"[RAG ERROR] Search failed: {e}",
                "results": [],
                "meta": {"query": query, "count": 0,
                          "error_code": _errcodes.BACKEND_ERROR},
            }
        return f"[RAG ERROR] Search failed: {e}"
    finally:
        # The router owns SQLite handles; on Windows a leaked one keeps the
        # registry file locked.
        if router is not None:
            router.close()
        if client:
            del client


def _direct_list_projects() -> str:
    error = _check_ready()
    if error:
        return f"[RAG ERROR] {error}"

    client = None
    try:
        client = _get_direct_client()
        from ragtools.collection_router import build_router
        router, _reg, _fw = build_router(_settings)

        # Count chunks per project so the output matches proxy-mode shape:
        # "Indexed projects (N):\n  - pid (F files, C chunks)".
        # Every routed collection is scrolled: on a per-project install the
        # projects live in separate collections, so scrolling only the shared
        # one would list none of them.
        project_counts: dict[str, int] = {}
        project_files: dict[str, set[str]] = {}
        for collection_name in router.all_collections():
            offset = None
            while True:
                try:
                    results, offset = client.scroll(
                        collection_name=collection_name,
                        limit=256,
                        offset=offset,
                        with_payload=["project_id", "file_path"],
                        with_vectors=False,
                    )
                except Exception:  # noqa: BLE001 — collection not created yet
                    # Stop paging THIS collection and move to the next one.
                    # Never abandon the remaining collections: a project whose
                    # collection is missing contributes nothing, it does not
                    # make the other projects disappear.
                    break
                for point in results:
                    pid = point.payload.get("project_id")
                    if not pid:
                        continue
                    project_counts[pid] = project_counts.get(pid, 0) + 1
                    fp = point.payload.get("file_path")
                    if fp:
                        project_files.setdefault(pid, set()).add(fp)
                if offset is None:
                    break

        if not project_counts:
            return "No projects found in the knowledge base."

        lines = [f"Indexed projects ({len(project_counts)}):"]
        for p in sorted(project_counts):
            files = len(project_files.get(p, set()))
            chunks = project_counts[p]
            lines.append(f"  - {p} ({files} files, {chunks} chunks)")
        return "\n".join(lines)

    except Exception as e:
        logger.exception("list_projects failed")
        return f"[RAG ERROR] Failed to list projects: {e}"
    finally:
        if client:
            del client


def _direct_index_status() -> str:
    error = _check_ready()
    if error:
        return f"[RAG STATUS] {error}"

    client = None
    try:
        client = _get_direct_client()
        from ragtools.collection_router import build_router
        # The router holds SQLite handles; a leaked one keeps registry.db locked
        # on Windows, so it is closed on every path out of this block.
        router, _reg, _fw = build_router(_settings)
        try:
            names = router.all_collections()
            # The same label the service reports on /api/status, so proxy mode
            # and direct mode name the knowledge base identically. It replaces
            # a fall back to `_settings.collection_name`, which under
            # `per_project` named a collection Qdrant does not have.
            collection_name = router.display_name()
        finally:
            router.close()
        # Aggregate across every routed collection — reading only the shared
        # one reports 0 chunks on a per-project install.
        count = 0
        for name in names:
            try:
                count += int(client.get_collection(name).points_count or 0)
            except Exception:  # noqa: BLE001 — a not-yet-created collection is 0
                continue

        if count == 0:
            return (
                "[RAG STATUS] Collection exists but is empty. "
                "Run `rag index` to populate it."
            )

        # Augment direct-mode output to match proxy-mode key set so agents
        # can parse consistently across modes. Pull file/project counts from
        # the state DB when available — fall back to dashes if the state DB
        # doesn't exist yet (index was created out-of-band).
        total_files = "-"
        projects_str = "-"
        try:
            from pathlib import Path as _P
            from ragtools.indexing.state import IndexState
            if _P(_settings.state_db).exists():
                state = IndexState(_settings.state_db)
                try:
                    summary = state.get_summary()
                    total_files = str(summary.get("total_files", "-"))
                    projects = summary.get("projects", []) or []
                    projects_str = ", ".join(projects) if projects else "-"
                finally:
                    state.close()
        except Exception:
            # State DB read is best-effort — don't fail the status call.
            pass

        return (
            f"[RAG STATUS] Knowledge base is ready (direct mode).\n"
            f"  Collection: {collection_name}\n"
            f"  Total files: {total_files}\n"
            f"  Total chunks: {count}\n"
            f"  Points: {count}\n"
            f"  Projects: {projects_str}\n"
            f"  Embedding model: {_settings.embedding_model}\n"
            f"  Score threshold: {_settings.score_threshold}\n"
            f"  Mode: direct (per-request Qdrant access — lock released between queries)"
        )

    except Exception as e:
        logger.exception("index_status failed")
        return f"[RAG ERROR] Failed to get index status: {e}"
    finally:
        if client:
            del client


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _safe_initialize() -> None:
    """Wrap ``_initialize`` so an unexpected exception doesn't crash the
    MCP process. Instead we set ``_mode = "failed"`` + ``_init_error`` and
    let the tool entry points return a structured error envelope.

    This turns "MCP disconnected with no detail" into "agent receives a
    `STARTUP_FAILED` error it can show the user."
    """
    global _mode, _init_error, _ops_state
    try:
        _initialize()
    except BaseException as exc:
        import traceback
        _mode = "failed"
        _init_error = f"MCP initialization crashed: {type(exc).__name__}: {exc}"
        logger.error(
            "MCP _initialize() crashed — staying alive in FAILED mode.\n%s",
            traceback.format_exc(),
        )
        # Build a minimal ops state so tools can construct error envelopes.
        if _ops_state is None:
            try:
                _ops_state = McpState(_settings or Settings())
            except Exception:
                # Even Settings() failed. Build a best-effort state.
                _ops_state = McpState.__new__(McpState)
                _ops_state.mode = "failed"
                _ops_state.http = None
                _ops_state.session_id = "unknwn"
                _ops_state.init_error = _init_error
        _ops_state.mode = "failed"


def main():
    """Entry point for the MCP server."""
    logging.basicConfig(
        level=logging.WARNING,
        stream=sys.stderr,
        format="%(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    _safe_initialize()
    mcp_app.run(transport="stdio")


if __name__ == "__main__":
    main()
