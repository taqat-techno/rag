# SOP: Soft Reset

| | |
|---|---|
| **Owner** | TBD |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

## Purpose
Rebuild the index of every enabled project from scratch. Preserves config and the data directory itself. In the product this is **`rag rebuild`** (there is no `rag reset` command); the three-level "reset" vocabulary comes from the rag Claude Code plugin's `/rag:reset`.

## Scope
Smallest of the three reset levels (see [Reset Escalation](Architecture-Reset-Escalation)). Use when search quality regresses but config is trusted. For a single project see [Enable / Disable / Rebuild](Operational-SOPs-Projects-Enable-Disable-Rebuild).

## Trigger
- `rag doctor` reports stale or missing collection entries.
- Embedding model changed and index must be rebuilt.
- Chunk parameters changed (`chunk_size`, `chunk_overlap`).

## Preconditions
- [ ] Willing to have the index rebuilt (minutes to hours, depending on size).
- [ ] Service running — required when `storage_backend` is `managed` or `external`. With the service stopped, `rag rebuild` works only for the `embedded` backend.
- [ ] No migration re-index or other indexing run in progress (the rebuild is refused otherwise).

## Inputs
None.

## Steps

1. **Invoke** one of:
   ```
   rag rebuild
   ```
   - the admin panel: Settings (`/config`) → Danger zone → **Rebuild the knowledge base** (its text says search returns nothing until it finishes; with the service's current rebuild that is not the case, see step 3);
   - `POST /api/rebuild`;
   - in Claude Code, `/rag:reset --soft` (plugin) — it gates on typing `DELETE` and refuses on versions before 2.4.1.

2. **Confirm:** `rag rebuild` asks `Continue? [y/N]`.

3. **What happens, service running:** the state DB is backed up, then each enabled project is rebuilt one at a time. Under `collection_strategy = "per_project"` it is indexed into a new collection while the old one keeps serving, counted, swapped in, and only then is the old collection dropped. Under `shared` it is rebuilt in place, each file's old points replaced as its new ones are written — nothing is dropped up front. A project that fails is left exactly as it was and listed in `failed_projects`. The CLI waits up to 300 s for the response.

   **Service stopped (embedded only):** the CLI deletes the embedded store (`qdrant_path`) and `index_state.db`, then re-indexes in-process.

## Validation / expected result
- With the service: chunk counts in `rag status` stay populated during the rebuild (old content serves until it is replaced) and settle at the rebuilt totals. Without the service: they grow from zero.
- The response / CLI output lists no `failed_projects`.
- `rag doctor` reports OK once the rebuild completes.
- Existing projects and config are intact.

## Failure modes
| Symptom | Likely cause | Fix |
|---|---|---|
| `Rebuild refused:` (exit 2 / HTTP 409) | Storage unreachable, a migration owns the index, an indexing run is active, or another destructive operation holds the lock | Read the message; wait or fix the cause; retry. |
| `Rebuild needs the service on this installation` | `storage_backend` is `managed`/`external` and the service is down | `rag service start`, then retry. |
| `/rag:reset` refuses to run | Plugin's pre-v2.4.1 gate | [Pre-v2.4.1 Reset Blocked](Runbooks-Pre-v2-4-1-Reset-Blocked). |
| CLI reports a timeout but indexing continues | Rebuild took longer than the CLI's 300 s wait | Watch `rag status` / the activity log. |
| Some projects in `failed_projects` | Per-project failure (encoder, storage) | Check service log; rebuild those projects individually. If stuck, escalate to [Data Reset](Operational-SOPs-Repair-Data-Reset). |
| Config-level issue remains | Root cause was not in state | [Configuration Precedence](Operational-SOPs-Configuration-Configuration-Precedence). |

## Recovery / rollback
Vectors have no rollback, but a project whose rebuild failed keeps its previous collection. State-DB backups: `rag backup list` / `rag backup restore`. If soft reset is insufficient, escalate to [Data Reset](Operational-SOPs-Repair-Data-Reset).

## Related code paths
- `src/ragtools/cli.py` — `rebuild` (service and offline paths).
- `src/ragtools/service/routes.py` — `/api/rebuild`.
- `src/ragtools/service/owner.py` — `rebuild` / `_rebuild_locked` / `_rebuild_project` (per_project: build → verify → swap → drop; shared: in place).
- `src/ragtools/service/destructive.py` — refusal preconditions.

## Related commands
- `rag rebuild`; `rag backup list / create / restore`; `/rag:reset --soft` (plugin).

## Change log
- 2026-04-18 — Initial draft.
