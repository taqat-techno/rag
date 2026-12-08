# Architecture: Reset Escalation

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Related decisions** | `docs/decisions.md` — Decision 24 (destructive operations prove their preconditions first). The three-level escalation itself is not a numbered decision. |

## Context

When state gets into a bad shape, users want three clearly labeled escape hatches, not one giant hammer. Reset escalation exposes **soft**, **data**, and **nuclear** levels — each with explicit scope and typed `DELETE` confirmation.

**Where it lives.** The escalation is implemented by the rag Claude Code plugin's `/rag:reset` command, not by the ragtools CLI — there is no `rag reset` command. The product supplies only the soft level's mechanism (`rag rebuild` / `POST /api/rebuild`); the data and nuclear levels are file deletions that `/rag:reset` displays for the user to run by hand.

## Decision link

- `docs/decisions.md` — Decision 24 (destructive-operation preconditions).
- [Repair Broken Installation](Operational-SOPs-Repair-Repair-Broken-Installation).

## Diagram

```mermaid
flowchart TD
    Symptom([Something is wrong]) --> Doctor[rag doctor]
    Doctor --> Class{Classification}
    Class -->|"collection corrupt / state drift"| Soft["Soft reset<br/>/rag:reset --soft"]
    Class -->|"data dir corrupt"| Data["Data reset<br/>/rag:reset --data"]
    Class -->|"config + data corrupt"| Nuclear["Nuclear reset<br/>/rag:reset --nuclear"]

    Soft --> S1["Service UP:<br/>POST /api/rebuild<br/>(or MCP reindex_project for one project)"]
    S1 --> S2[Projects rebuilt from configured paths]

    Data --> D1[Service DOWN]
    D1 --> D2["User deletes the data directory"]
    D2 --> D3[Re-index on next start]

    Nuclear --> N1[Service DOWN]
    N1 --> N2["User deletes the whole RAGTools app dir<br/>(config, data, logs)"]
    N2 --> N3[Start over from setup]

    S2 --> Confirm["Typed DELETE: once (soft),<br/>twice (data), three times (nuclear)"]
    D3 --> Confirm
    N3 --> Confirm
```

## Walkthrough

`/rag:reset` refuses every level until the user types `DELETE` exactly — once for soft, twice for data, three times for nuclear. It shows destructive shell commands but does not execute them itself.

### Soft reset

- Requires the service to be running.
- Rebuilds through the product: all projects via `POST /api/rebuild`, or one project via the MCP `reindex_project` tool (confirm token, cooldown, state-DB backup).
- The rebuild is guarded by `service/destructive.py`: it is refused with `409` when storage is unreachable, a migration owns the index, an indexing run is active, or another destructive operation holds the lock. A state-DB backup is taken before it mutates anything.
- Config is untouched; the service keeps running.

Use when: search returns wrong or missing results but config and data dir are otherwise fine.

### Data reset

- Requires the service to be stopped (`rag service stop`).
- The user deletes the data directory (`Settings.data_dir`: `%LOCALAPPDATA%\RAGTools\data\` installed, `./data/` dev, or the platform equivalent).
- The index is rebuilt on the next start.

Use when: data files themselves look corrupt (bad SQLite, partial Qdrant segments, stale lock files).

### Nuclear reset

- Requires the service to be stopped.
- The user deletes the full app directory (`%LOCALAPPDATA%\RAGTools\` installed) — config, data, and logs. The installed program files are not affected.

Use when: you want to start over from a clean installation. Effectively equivalent to uninstall + reinstall for state purposes.

## Version gate

`/rag:reset` refuses to run against installations older than **v2.4.1**: before that release the config write path could land in the wrong directory and the post-reset startup sync could treat projects as orphaned. The gate is enforced by the plugin, not the product. See [Pre-v2.4.1 Reset Blocked](Runbooks-Pre-v2-4-1-Reset-Blocked) and the migration guide [Pre-v2.4.1 to Current](Change-History-Migration-Guides-Pre-v2-4-1-to-Current). Schema details are tracked as [Q-7](Development-SOPs-Documentation-Open-Questions).

## Code paths

- rag plugin — `commands/reset.md` (`/rag:reset`): escalation, confirmation, version gate.
- `src/ragtools/cli.py` — `rebuild` command (service or embedded-only offline path).
- `src/ragtools/service/routes.py` — `POST /api/rebuild`.
- `src/ragtools/service/owner.py` — `QdrantOwner.rebuild`.
- `src/ragtools/service/destructive.py` — preconditions, backup, refusal codes.

## Edge cases

- **Service running at reset time** — soft reset goes through `/api/rebuild`; data and nuclear resets require stopping the service first (Qdrant lock + file-in-use).
- **Managed engine** — the index lives in the managed `qdrant.exe` storage under the data directory; deleting the data directory with the service stopped removes it too.
- **Data dir symlinked elsewhere** — deletion follows the symlink; nuclear deletion is physical.
- **Partial deletion interrupted** — re-run the same level.

## Invariants

- No level runs without explicit `DELETE` confirmation.
- Each escalation level is a strict superset of the one below in what it destroys.
- Soft and data resets preserve config; nuclear deletes everything.
- The product never deletes the data or app directory on its own behalf.
