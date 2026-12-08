# SOP: Add a New CLI Command

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

## Purpose
Add a new subcommand to the `rag` CLI, wired to either the service (via HTTP) or direct Qdrant access, with tests and docs.

## Scope
Covers Typer subcommand authoring, the dual-mode pattern, and test/doc coverage requirements. Does not cover new HTTP endpoints (see [Add a New HTTP Endpoint](Development-SOPs-HTTP-API-Add-a-New-Endpoint)) — if the command needs a new backend operation, do that first.

## Trigger
- New user-facing CLI action needed.
- Existing behavior needs a scripted entry point.

## Preconditions
- [ ] Dev environment set up ([Fresh Install (Dev)](Operational-SOPs-Installation-Fresh-Install-Dev)).
- [ ] Clear picture of which execution mode the command needs: service-required, dual-mode (service + direct fallback), or local-only.

## Inputs
- Command name, args, options, help text.
- Parent (top-level `app`, or a sub-typer: `service_app`, `project_app`, `ignore_app`, `storage_app`, `backup_app`, `tray_app`, `wiki_app`, `client_app`).

## Pattern reference

`src/ragtools/cli.py` already exposes three templates. Pick the one that matches your mode.

### Pattern A — Service required (no direct fallback)

Example: `rag index` (requires the indexer running inside the service). Note that `POST /api/index` **enqueues a job** and returns a `job_id`; `rag index` then polls `GET /api/jobs/{job_id}` until the job is `succeeded` / `failed` / `cancelled`. Long-running operations should follow that shape rather than holding one HTTP request open.

```python
@app.command()
def mycmd(option: str = typer.Option(..., "--option")):
    """One-line help."""
    settings = _get_settings()
    if _probe_service(settings):
        import httpx
        try:
            r = httpx.post(
                f"{_service_url(settings)}/api/mycmd",
                json={"option": option},
                timeout=30.0,
            )
            r.raise_for_status()
            # render response
        except typer.Exit:
            raise
        except Exception as e:
            console.print(f"[red]mycmd via service failed:[/red] {e}")
            raise typer.Exit(1)
    else:
        console.print(
            "[yellow]Service is not running.[/yellow] "
            "Start with: [bold]rag service start[/bold]"
        )
        raise typer.Exit(1)
```

### Pattern B — Dual-mode (service preferred, direct fallback)

Example: `rag search`, `rag status`, `rag projects`, `rag rebuild`.

```python
@app.command()
def mycmd(query: str = typer.Argument(...)):
    """One-line help."""
    settings = _get_settings()
    if _probe_service(settings):
        # HTTP path via httpx -> _service_url/api/mycmd
        ...
    else:
        # Direct path using settings.get_qdrant_client() + Encoder/Indexer/etc.
        ...
```

The direct path opens storage from the CLI process, which is only sound for `storage_backend = "embedded"`. Under `managed` or `external`, `rag rebuild`'s direct path refuses and tells the user to start the service. Follow that for any command that writes. Resolve collections through `collection_router.build_router(settings)` (as `rag search` does), never `settings.collection_name`. A destructive direct path must also pass `ragtools.service.destructive.assert_allowed(...)` before it deletes anything; `rag rebuild` does this.

### Pattern C — Local-only (no Qdrant touch)

Example: `rag version`, `rag ignore test`. (`rag doctor` is not local-only: it probes the service and opens a Qdrant client to check the collections.)

```python
@app.command()
def mycmd():
    """One-line help."""
    # Read-only diagnostics; no service probe, no Qdrant client.
    ...
```

## Steps

1. **Decide the mode** using the patterns above. Be honest about whether you need writes (service-required or dual-mode) or only reads (local-only).

2. **Add the command** to `src/ragtools/cli.py`:
   - Top-level commands: `@app.command()`.
   - Namespaced commands: `@service_app.command("name")`, `@project_app.command("name")`, `@storage_app.command("name")`, etc. (see Inputs for the full list). If you need a new namespace, add a new sub-typer: `my_app = typer.Typer(...); app.add_typer(my_app, name="my")`.

3. **Reuse helpers** — do not re-implement:
   - `_get_settings()` — load Settings. It first runs `bootstrap.ensure_config_current_once()`, so every CLI command migrates the config to the current schema before reading it.
   - `_probe_service(settings)` — health check.
   - `_service_url(settings)` — build base URL.
   - `_get_ignore_rules(settings)` — build ignore rules.
   - `console` — rich output.

4. **Handle errors consistently.** On HTTP failure or backend error, print a red message and `raise typer.Exit(1)`. Never swallow exceptions silently.

5. **Add tests.**
   - Smoke test in `tests/test_smoke.py` (invocation does not crash).
   - If the command touches indexing, routing, or state, add a dedicated test module or extend `tests/test_service.py` / `tests/test_integration.py`.
   - Config isolation is automatic (`pytest_configure` + the `isolate_config` autouse fixture in `tests/conftest.py` prevent a CWD `ragtools.toml` leaking into tests).
   - Use `memory_client` / `Settings.get_memory_client()` for Qdrant — **never an on-disk path in tests**.

6. **Update the CLI Reference** page (Phase 7 deliverable) with the new subcommand. Interim: add a row to `Architecture/CLI-Dual-Mode.md` if behavior is dual-mode-relevant.

7. **Run the suite:**
   ```
   pytest
   ```

## Validation / expected result

- `rag --help` lists the new command.
- `rag mycmd --help` prints the Typer-generated help.
- Smoke path works end-to-end with and without the service running (per the chosen mode).
- `pytest` passes.

## Failure modes

| Symptom | Likely cause | Fix |
|---|---|---|
| Command not found after `pip install -e` | Venv not reactivated | Reactivate venv. |
| Typer help missing the command | Decorator on wrong app | Confirm `@app.command()` vs sub-typer. |
| HTTP call hangs | Timeout missing or too long | Provide `timeout=` on `httpx` calls. `rag index` uses 60 s to enqueue and 30 s per job poll; `rag search` 10 s; `rag status` 5 s. Long operations should enqueue a job, not block. |
| Tests flaky on Qdrant | Using on-disk Qdrant | Switch to `Settings.get_memory_client()`. |
| Service probe unexpectedly succeeds in tests | A real service is running on the port the test resolves (source checkouts default to 21421, installed builds to 21420) | Monkey-patch `_probe_service`, or set `RAG_SERVICE_PORT` to a free port. |

## Recovery / rollback
- Revert `cli.py` changes.
- Roll back tests.

## Related code paths
- `src/ragtools/cli.py:app` (line 21) — top-level Typer app; sub-typers at lines 26-44.
- `src/ragtools/cli.py:_get_settings` (line 55).
- `src/ragtools/cli.py:_probe_service` (line 80).
- `src/ragtools/cli.py:_service_url` (line 98).
- `src/ragtools/cli.py:index` (line 109) — service-required reference implementation (enqueue + poll a job).
- `src/ragtools/cli.py:search` (line 180) — dual-mode reference implementation.
- `src/ragtools/cli.py:rebuild` (line 607) — dual-mode with backend refusal and destructive guard.
- `src/ragtools/cli.py:version` (line 770) — local-only reference implementation.

## Related commands
- `pytest`, `pytest tests/test_smoke.py`.
- `rag --help`, `rag mycmd --help`.

## Change log
- 2026-12-07 — Revalidated against 3.5.3: current sub-typers, line numbers and timeouts; `/api/index` is a job; `rag doctor` is no longer a local-only example; direct-path caveats for managed/external backends.
- 2026-04-18 — Initial draft.
