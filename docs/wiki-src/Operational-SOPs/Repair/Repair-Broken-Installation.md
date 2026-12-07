# SOP: Repair a Broken Installation

| | |
|---|---|
| **Owner** | TBD |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

## Purpose
Decide which repair level to use, then run it. Orchestrator SOP — not the actual reset execution (that lives on each level's own page).

## Scope
All three reset levels plus the diagnostic escalation that precedes them. For the underlying model see [Reset Escalation](Architecture-Reset-Escalation).

## Trigger
- Searches return wrong, missing, or corrupt results.
- Service refuses to start.
- `rag doctor` reports `ERROR` / `MISSING` / `NOT FOUND` rows, or `/health` reports `degraded: true`.
- Post-upgrade behavior is off and restart does not fix it.

## Preconditions
- [ ] Ability to stop the service.
- [ ] Awareness that the data and nuclear levels are destructive manual deletes (the plugin's `/rag:reset` additionally requires typing `DELETE` verbatim and blocks versions before 2.4.1 — see [Pre-v2.4.1 Reset Blocked](Runbooks-Pre-v2-4-1-Reset-Blocked)).

## Inputs
- Output of `rag doctor` (or `rag doctor --json`), `rag selfcheck`, and `GET /health` (`issues`, `storage_degraded_reason`, `migration`, `recovery`).
- If using Claude Code: the rag plugin's `/rag:doctor` walks the same path interactively.

## Steps

1. **Diagnose first.**
   ```
   rag doctor
   rag selfcheck
   ```
   Or invoke `/rag:doctor` from Claude Code. Skipping to reset without diagnosis is a common anti-pattern and destroys evidence. Before resetting, rule out the cases a reset makes worse:
   - `/health` `status: "migrating"` or `rag selfcheck` reporting the index still being rebuilt → **not broken**; wait (`rag status`). A rebuild is refused while it runs.
   - A stopped migration re-index (`reindex_incomplete` / `reindex_blocked`, or selfcheck "reindex state") → fix the cause, then `rag upgrade --resume`.
   - "config schema" / "migration state" failures → `rag upgrade`.
   - `storage_degraded_reason` / `storage_unreachable` / `engine_restart_exhausted` → a storage-engine problem, not an index problem; see [Port Conflict Resolution](Operational-SOPs-Service-Port-Conflict-Resolution) and `data/logs/qdrant.log`.

2. **Classify (pick the lowest escalation that covers the symptom).**
   - Service running but search is wrong → **[Soft Reset](Operational-SOPs-Repair-Soft-Reset)** (`rag rebuild`).
   - Service fails to start with "bad file", SQLite corruption, or partial Qdrant segments → **[Data Reset](Operational-SOPs-Repair-Data-Reset)**.
   - Config corruption, or you want a clean-slate reinstall → **[Nuclear Reset](Operational-SOPs-Repair-Nuclear-Reset)**.

3. **Stop the service** if escalating past soft reset:
   ```
   rag service stop
   ```

4. **Execute the selected level.** Each level is documented on its own page.

5. **Restart and verify:**
   ```
   rag service start
   rag doctor
   ```

## Validation / expected result
- `rag doctor` shows no `ERROR` / `MISSING` / `NOT FOUND` rows (`rag doctor --json` → `"ok": true`); `/health` → `degraded: false`.
- Searches return plausible results.
- `rag status` shows chunk counts consistent with prior state (soft) or growing from zero (data / nuclear).

## Failure modes
| Symptom | Likely cause | Fix |
|---|---|---|
| `/rag:reset` refuses to run on old version | Plugin's pre-v2.4.1 gate | [Pre-v2.4.1 Reset Blocked](Runbooks-Pre-v2-4-1-Reset-Blocked). |
| `rag rebuild` refused | Migration in progress, indexing run active, or storage unreachable | Resolve the stated cause first (step 1). |
| Reset succeeds but problem persists | Root cause was not in state | Re-diagnose. Likely [Configuration Precedence](Operational-SOPs-Configuration-Configuration-Precedence) or a bug — capture evidence. |
| Watcher changes during a soft reset | Expected — the watcher keeps running; changes captured during a rebuild are queued and replayed after each project's swap | No action. |
| Data/nuclear delete fails — file in use | Service, tray or managed `qdrant.exe` still running | Stop service and tray; re-run. |

## Recovery / rollback
Data and nuclear levels have no rollback — data is destroyed by design. A soft reset leaves a failed project's previous index in place and backs up the state DB first (`rag backup list`). Escalate to the next level up if the chosen level did not resolve the symptom.

## Related code paths
- `src/ragtools/cli.py` — `doctor`, `selfcheck`, `rebuild`, `upgrade`.
- `src/ragtools/service/routes.py` — `/health`.
- `src/ragtools/selfcheck.py` — installation checks and failure categories.
- rag Claude Code plugin — `/rag:doctor`, `/rag:reset` (not part of this repository).

## Related commands
- `rag doctor`, `rag selfcheck`, `rag rebuild`, `rag upgrade [--resume]`, `rag service stop / start`.
- `/rag:doctor`, `/rag:reset` (plugin).

## Change log
- 2026-04-18 — Initial draft.
