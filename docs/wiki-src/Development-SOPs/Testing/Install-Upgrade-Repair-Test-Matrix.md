# SOP: Install / Upgrade / Repair Test Matrix

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

## Purpose
Define the coverage matrix every change must satisfy — which test runs must pass on which platform in which install mode before merge and before release.

## Scope
Applies to every PR touching `src/ragtools/` or install/packaging tooling. Feature-specific tests are authored alongside code; this SOP ensures the cross-cutting axes are also covered.

## Trigger
- Opening a PR.
- Cutting a release.
- Investigating a regression suspected to be platform- or mode-specific.

## Preconditions
- [ ] All dependencies installed (`pip install -e ".[dev]"`).
- [ ] For install/upgrade/repair checks: access to a Windows 11 host.

## Inputs
- Branch / tag under test.

## Test module inventory (`tests/`)

184 `test_*.py` modules as of v3.5.3 (`ls tests/test_*.py`). The table below lists representative modules per category, not every module:

| Category | Modules (representative) |
|---|---|
| **Unit — core pipeline** | `test_chunking`, `test_code_chunking`, `test_scanner`, `test_ignore`, `test_retrieval`, `test_indexing`, `test_map_data` |
| **Unit — config & state** | `test_config_migration`, `test_bootstrap_migration`, `test_upgrade_migration`, `test_runtime_store`, `test_registry` |
| **Unit — service internals** | `test_owner`, `test_process`, `test_scale_warning`, `test_destructive_guard`, `test_host_origin` |
| **Storage & engine** | `test_storage`, `test_storage_managed`, `test_engine_ownership`, `test_engine_lifecycle`, `test_collection_router`, `test_relayout` |
| **Integration — end-to-end pipeline** | `test_integration`, `test_incremental` |
| **Integration — service** | `test_service`, `test_pages`, `test_startup`, `test_supervisor`, `test_activity`, `test_jobs_api` |
| **Integration — MCP** | `test_mcp_proxy`, `test_mcp_authz`, `test_mcp_implicit_scope`, `test_mcp_tool_list` |
| **Installer / CI contracts** | `test_installer_contract`, `test_workflow_contract`, `test_ci_gates`, `test_release_artifacts` |
| **End-to-end (real engine / panel)** | `test_storage_managed_e2e`, `test_panel_e2e` |
| **Resilience** | `test_fatal_crash_logging`, `test_watcher_resilience`, `test_v340_recovery` |
| **Smoke** | `test_smoke`, `test_smoke_imports` |
| **Eval** | `test_eval` (runs retrieval quality eval via `scripts/eval_retrieval.py`) |

Common fixtures and guards from `tests/conftest.py`:
- `pytest_configure` — before collection, points `RAG_CONFIG_PATH` at a non-existent file, removes ambient `RAG_STORAGE_BACKEND` / `RAG_COLLECTION_STRATEGY` / `RAG_QDRANT_BINARY` / `RAG_STORAGE_URL`, pins `COLUMNS`/`LINES`, and allows the `testserver` Host via `RAG_ALLOWED_HOSTS`.
- `isolate_config` (autouse) — per-test `RAG_CONFIG_PATH` in tmp so tests never pick up a CWD `ragtools.toml`.
- `_no_real_autostart_registration` (autouse) — fails any test that reaches a real platform adapter's `install_autostart` / `remove_autostart` (opt out with the `allow_platform_writes` fixture).
- `_no_repository_pollution` (autouse, session) — fails the run if a test leaves a new file in the repo's `data/`.
- `settings` — defaults-only Settings.
- `memory_client` — `Settings.get_memory_client()`, in-memory Qdrant.

## Matrix — per-PR gate

| Axis | Windows (`windows-latest`) | macOS (`macos-15`) | Linux (`ubuntu-22.04`) |
|---|---|---|---|
| `pytest` full suite with coverage (`test.yml`) | CI required | CI required | CI required |
| No release-blocking test may report `skipped` (`scripts/check_no_silent_skips.py`) | CI required | CI required | CI required |
| `scripts/check_qdrant_compat.py` | CI required | CI required | CI required |
| `rag version` smoke | CI required | CI required | CI required |
| Installed startup | Manual (pre-release only) | Manual (pre-release only) | Manual (pre-release only) |

Baseline: `test.yml` runs on every push and PR to `master`/`main`. A PR that touches the paths listed at the top of `release-validation.yml` (`src/ragtools/platform/**`, `src/ragtools/upgrade/**`, `src/ragtools/service/**`, `scripts/**`, `installer.iss`, `winget/**`, `pyproject.toml`, storage/transport modules, and so on) also runs the full release-validation legs and `release gate` job. The installed-mode checks are release-gate, not PR-gate.

## Matrix — release gate

Additional checks beyond the per-PR gate. Automated ones run in `release-validation.yml` on the tag push (its `release gate` job fails if any release-blocking leg did not pass); the manual ones are enforced via the lifecycle gate in [Release Checklist](Development-SOPs-Release-Release-Checklist) and `docs/RELEASE_LIFECYCLE.md`.

Automated legs in `release-validation.yml` (release-blocking): `suite` (Windows / macOS-15 / Ubuntu; coverage floor 75% on Windows only), `linux-adapter`, `macos-adapter`, `clean-install`, `windows-autostart`, `storage-backends`, `posix-upgrade`, `bundle-contract`, `real-upgrade`, `upgrade-rehearsal`, `managed-qdrant-e2e`, `panel-e2e`, `transport-stress`. `winget-manifest` blocks on PRs and dispatches and is skipped on tags. `suite-macos-intel` is best-effort and never blocks.

| Check | Tool / how | Windows | macOS (arm64) | Linux |
|---|---|---|---|---|
| PyInstaller local build succeeds | `python scripts/build.py --no-model` | Required | Required | Required |
| Installer runs on a clean VM | Manual | Required | Required | Required |
| Upgrade over prior version preserves user data | Manual; inspect `%LOCALAPPDATA%\RAGTools\` / `~/Library/Application Support/RAGTools/` / `$XDG_DATA_HOME/RAGTools` (default `~/.local/share/RAGTools`) before and after | Required | Required | Required |
| Uninstall with "keep data" preserves user data | Manual (Inno Setup uninstaller prompt) | Required | — | — |
| Uninstall with "wipe" removes user data | Manual (Inno Setup uninstaller prompt) | Required | — | — |
| Soft reset rebuilds cleanly | Manual, on a test install (rag-plugin `/rag:reset --soft`, which calls `POST /api/rebuild`) | Required | Required | Required |
| Data reset requires `DELETE` verbatim | Manual (rag-plugin `/rag:reset --data`; the gate is plugin-side, there is no `rag reset` CLI command) | Required | Required | Required |
| Nuclear reset removes config | Manual (rag-plugin `/rag:reset --nuclear`) | Required | Required | Required |
| MCP proxy mode starts in <1 s when service is up | Manual with Claude CLI | Required | Required | Required |
| MCP direct mode loads encoder and serves | Manual with Claude CLI (service stopped; `embedded` backend only — under `managed`/`external` the MCP server reports the service as down instead of opening storage) | Required | Required | Required |
| `rag doctor` on fresh install reports OK | Manual | Required | Required | Required |

## Steps — running the suite

### Unit + integration
```
pytest
```
Runs all modules. Unit and integration tests use the in-memory Qdrant (`memory_client`); config isolation comes from `pytest_configure` + `isolate_config`. The `*_e2e` modules (`test_storage_managed_e2e`, `test_panel_e2e`) are the exception: they exercise a real engine / admin panel, and they skip unless `RAG_E2E_QDRANT` (+ `RAG_E2E_QDRANT_BIN`) or `RAG_E2E_PANEL_URL` is set. `release-validation.yml`'s `managed-qdrant-e2e` and `panel-e2e` legs set them.

### Filter by category
```
pytest tests/test_chunking.py tests/test_indexing.py tests/test_retrieval.py
pytest -k integration
pytest -k "mcp or service"
```

### Coverage
```
pytest --cov=ragtools
```
CI enforces `--cov-fail-under=75` on the Windows `suite` leg of `release-validation.yml` only.

### Retrieval eval
```
python scripts/eval_retrieval.py --questions tests/fixtures/eval_questions.json
```
Reports file recall@1/5/10, section recall@5/10, mean file and section MRR, average top score, and a failure breakdown (no results / wrong file / wrong section / low confidence). Run before release; regressions in any metric are a release blocker. This is a manual gate: no CI workflow runs the script directly.

## Validation / expected result

- PR gate: `test.yml` green on Windows, macOS and Linux runners (plus `release-validation` when the PR touches its paths).
- Release gate: every row in the release-gate table above has a green or manually-signed-off result.

## Failure modes

| Symptom | Likely cause | Fix |
|---|---|---|
| `tests/test_service.py` flaky | Port collision with a real running service | Source checkouts default to port 21421 and installed builds to 21420 (`config._default_service_port`). If a dev service is running on 21421, stop it or set `RAG_SERVICE_PORT` to a free port. |
| CI fails "No release-blocking test may report `skipped`" | A test skipped without a matching declared skip (node id + reason) in `scripts/check_no_silent_skips.py`, or a required test did not pass | Make the test run, or fix the precondition it skipped on. See `scripts/check_no_silent_skips.py`. |
| Qdrant-related tests slow or flaky | Using on-disk Qdrant | Use `memory_client` fixture exclusively. |
| `test_eval` quality regression | Embedding model or chunking change | Either justify with evidence or revert. Not a flake. |
| Installed-mode check fails on VM | PyInstaller missed a hidden import | Add to `rag.spec`; rebuild; re-test. |

## Recovery / rollback
- For broken CI: fix forward, not revert of the test change, unless the test itself is wrong.
- For installed-mode regressions discovered pre-release: do not tag; iterate on packaging.

## Related code paths
- `tests/` — all modules.
- `tests/conftest.py` — shared fixtures.
- `tests/fixtures/` — sample Markdown + eval questions.
- `scripts/eval_retrieval.py` — eval harness.
- `scripts/build.py` — packaging validation.
- `docs/RELEASE_LIFECYCLE.md` — the gate document for release-level checks.

## Related commands
- `pytest`, `pytest --cov=ragtools`, `python scripts/eval_retrieval.py`, `python scripts/build.py --no-model`.

## Change log
- 2026-12-07 — Revalidated against 3.5.3: 184 test modules; Linux added; per-PR gate now matches `test.yml`; release-validation legs listed; eval metrics corrected; reset rows attributed to the rag-plugin.
- 2026-04-18 — Initial draft (21 test modules).
