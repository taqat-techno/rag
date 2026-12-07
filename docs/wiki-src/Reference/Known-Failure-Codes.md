# Reference: Known Failure Codes

| | |
|---|---|
| **Owner** | TBD |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | **STUB** — awaiting authoritative catalog from [Q-2](Development-SOPs-Documentation-Open-Questions) and [Q-3](Development-SOPs-Documentation-Open-Questions) |

> **This is a scaffolded stub.** The `F-NNN` failure catalog and the `P-RULE` / `P-DEDUPE` pattern codes are defined in the **rag-plugin** (a separate repository), not in this repo: `skills/ragtools-ops/references/known-failures.md` (F-001..F-015 as of plugin 0.22.1), the classifier rubric in `commands/doctor.md` (`/rag:doctor`), and the `rag-log-scanner` agent. Whether this wiki mirrors that catalog is what Q-2 / Q-3 decide; rows here stay empty until then.

## Symptom → runbook router

Use this diagram to pick the right runbook before a failure code exists.

```mermaid
flowchart TD
    Start([Observed symptom]) --> Svc{Service won't start<br/>or stays unhealthy?}
    Svc -- yes --> Port{Port bind error?}
    Port -- yes --> RB1[Runbook: Port 21420 In Use]
    Port -- no --> Lock{Qdrant lock error?}
    Lock -- yes --> RB2[Runbook: Qdrant Lock Contention]
    Lock -- no --> RB3[Runbook: Service Fails to Start]

    Svc -- no --> MCP{Claude CLI tools missing<br/>or MCP errors?}
    MCP -- yes --> RB4[Runbook: MCP Server Fails to Load]
    MCP -- no --> Watch{Some files never indexed?}
    Watch -- yes --> RB5[Runbook: Watcher Permission Denied]
    Watch -- no --> Gate{Reset refused on pre-v2.4.1?}
    Gate -- yes --> RB6[Runbook: Pre-v2.4.1 Reset Blocked]
    Gate -- no --> SOP[Operational SOP:<br/>Repair Broken Installation]
```

## `F-NNN` — Failure codes (BLOCKED)

Populated once [Q-2](Development-SOPs-Documentation-Open-Questions) resolves.

| Code | Name | Symptom | Runbook |
|---|---|---|---|
| F-001 | TBD | TBD | TBD |
| F-002 | TBD | TBD | TBD |
| F-003 | TBD | TBD | TBD |
| F-004 | TBD | TBD | TBD |
| F-005 | TBD | TBD | TBD |
| F-006 | TBD | TBD | TBD |
| F-007 | TBD | TBD | TBD |
| F-008 | TBD | TBD | TBD |
| F-009 | TBD | TBD | TBD |
| F-010 | TBD | TBD | TBD |
| F-011 | TBD | TBD | TBD |
| F-012 | TBD | TBD | TBD |

## `P-*` — Pattern codes (BLOCKED)

Populated once [Q-3](Development-SOPs-Documentation-Open-Questions) resolves.

| Code | Name | Pattern | Rule reference |
|---|---|---|---|
| P-RULE | TBD | TBD | TBD |
| P-DEDUPE | TBD | TBD | TBD |

## What is known today (unofficial taxonomy)

The repo's `rag-log-monitor` agent (`.claude/agents/rag-log-monitor.md`) detects 18 categories of issues. These are not the same as `F-NNN` codes. Categories (from the agent definition):

- Python exceptions and tracebacks
- Failed test cases
- Qdrant lock / contention errors
- Qdrant collection errors
- Embedding-model load failures
- SQLite locking or corruption
- Config parse errors
- Import errors / missing dependencies
- MCP server startup / communication failures
- Watcher errors (permission denied, inotify limits)
- CLI command failures (Typer errors, bad arguments)
- HTTP route failures (404, 500, connection refused)
- Template / Jinja2 rendering errors
- Packaging issues (missing entry points, path resolution)
- Systemic repeated warnings
- Stuck states (hanging processes, infinite loops, timeouts)
- Deprecation warnings that may break
- Missing-implementation signals (`NotImplementedError`, TODO-triggered paths)

This page will be regenerated (not simply edited) once Q-2 / Q-3 provides an authoritative mapping from these categories to `F-NNN` codes with stable names and severities.

## Code paths (for the forthcoming catalog)

- `.claude/agents/rag-log-monitor.md` — this repo's log categorization source.
- rag-plugin `commands/doctor.md` (`/rag:doctor`) and `agents/rag-log-scanner.md` — classifier entry points (plugin repo, not this one).
- `src/ragtools/service/crash_history.py` — where persistent failure markers are read and dismissed (`GET /api/crash-history`).

## Related

- Runbooks: [Service Fails to Start](Runbooks-Service-Fails-to-Start), [MCP Server Fails to Load](Runbooks-MCP-Server-Fails-to-Load), [Qdrant Lock Contention](Runbooks-Qdrant-Lock-Contention), [Port 21420 In Use](Runbooks-Port-21420-In-Use), [Watcher Permission Denied](Runbooks-Watcher-Permission-Denied), [Pre-v2.4.1 Reset Blocked](Runbooks-Pre-v2-4-1-Reset-Blocked).
- SOP: [Repair Broken Installation](Operational-SOPs-Repair-Repair-Broken-Installation).
- Open Questions: [Q-2](Development-SOPs-Documentation-Open-Questions), [Q-3](Development-SOPs-Documentation-Open-Questions).
