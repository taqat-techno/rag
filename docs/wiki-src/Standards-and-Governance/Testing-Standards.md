# Standards & Governance: Testing Standards

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |

The non-negotiable rules for writing and running tests in this repo. For the coverage matrix (per-PR vs release-gate) see [Install / Upgrade / Repair Test Matrix](Development-SOPs-Testing-Install-Upgrade-Repair-Test-Matrix).

## The four invariants

1. **Tests never touch on-disk Qdrant.** Use `Settings.get_memory_client()` (returns `QdrantClient(":memory:")`) via the `memory_client` fixture. A test that opens `./data/qdrant/` is a bug.
2. **Tests never pick up the CWD `ragtools.toml`.** `pytest_configure` in `tests/conftest.py` sets `RAG_CONFIG_PATH` to a non-existent file before collection (so module- and session-scoped fixtures are covered too) and clears `RAG_STORAGE_BACKEND`, `RAG_COLLECTION_STRATEGY`, `RAG_QDRANT_BINARY` and `RAG_STORAGE_URL`; the `isolate_config` autouse fixture repeats it per test in `tmp_path`. If a test needs config, construct `Settings` with explicit init kwargs or point `RAG_CONFIG_PATH` at a controlled fixture file.
3. **Tests isolate state.** Use `tmp_path` / `tmp_path_factory` for any filesystem work. Never write under `./data/`, `./tests/data/`, or the user's home directory. The session-scoped `_no_repository_pollution` fixture fails the run if the suite creates anything new in the repository's `data/` (a fixed list of artifacts older tests already create there is tolerated); pass an explicit `state_db` / `qdrant_path` to `Settings()` instead.
4. **Tests never change the machine's autostart.** The autouse `_no_real_autostart_registration` fixture makes `install_autostart` / `remove_autostart` on the real Windows / Linux / macOS adapters raise; inject a fake adapter (and request `allow_platform_writes`) instead.

## Stack

- `pytest >=8.0.0` (required; pinned in `[project.optional-dependencies].dev`).
- `pytest-cov >=5.0.0` for coverage (optional).
- `pytest-asyncio >=0.23.0` for async helpers.
- `playwright >=1.44.0` in the separate `e2e` extra, only for the admin-panel browser gate (`test_panel_e2e.py`).
- No other test runner. No unittest. No nose.
- `pytest` runs with `--strict-markers --strict-config` (`pyproject.toml`); markers must be registered there (e.g. `release_blocking`).

## Fixtures (`tests/conftest.py`)

| Fixture | Scope | Purpose |
|---|---|---|
| `pytest_configure` (hook) | process | Sets `RAG_CONFIG_PATH` to a non-existent file, clears storage env vars, pins `COLUMNS=200` / `LINES=50` so CLI output does not depend on terminal width, and sets `RAG_ALLOWED_HOSTS=["testserver"]` so the Host check admits Starlette's `TestClient`. |
| `isolate_config` | function (autouse) | Monkeypatch `RAG_CONFIG_PATH` → non-existent path in tmp. Prevents leakage from dev `ragtools.toml`. |
| `settings` | function | `Settings()` with defaults only. |
| `memory_client` | function | `Settings.get_memory_client()`. In-memory Qdrant. |
| `allow_platform_writes` | function | Opt-out from the autostart guard, for tests with injected adapter roots. |
| `_no_real_autostart_registration` | function (autouse) | Real platform adapters refuse autostart writes. |
| `_no_repository_pollution` | session (autouse) | Fails the run if new files appear in the repository's `data/`. |

Additional fixtures live in test modules; don't move them to `conftest.py` unless they are genuinely shared.

## Module layout

- Unit tests mirror source modules: `test_chunking.py` for `src/ragtools/chunking/`, etc.
- Integration tests live alongside unit tests, named for what they integrate: `test_integration.py`, `test_service.py`, `test_mcp_proxy.py`.
- Eval: `test_eval.py` imports `scripts/eval_retrieval.py` for retrieval-quality gating.

As of v3.5.3 there are 184 `tests/test_*.py` modules; representative modules per category are listed in [Install / Upgrade / Repair Test Matrix](Development-SOPs-Testing-Install-Upgrade-Repair-Test-Matrix#test-module-inventory-tests).

Exception to invariant 1: the `*_e2e` modules (`test_storage_managed_e2e`, `test_panel_e2e`) exercise a real engine / admin panel and skip unless their `RAG_E2E_*` variables are set.

## What every PR must test

| Change kind | Required test |
|---|---|
| Bug fix | A regression test that fails against the broken code and passes against the fix. |
| New CLI command | A smoke test in `tests/test_smoke.py` (at minimum) plus a dedicated test module if the command has logic beyond argument parsing. |
| New HTTP endpoint | Integration test against FastAPI `TestClient` in `tests/test_service.py` or `tests/test_pages.py`. |
| New `QdrantOwner` method | Direct unit test with `memory_client`. |
| Chunking / encoding / retrieval change | Include an update to `scripts/eval_retrieval.py` inputs if the change could shift the quality metric. |
| Config schema change | Migration test in `test_config_migration.py`. Must cover both "old config, new code" and "new config, old defaults". |
| Packaging / install change | Manual release-gate test (see the test matrix). CI cannot fully cover this. |

## What not to test

- Third-party library behavior (Qdrant, SentenceTransformers, FastAPI). Trust it.
- Exact log strings. Test behavior, not log formatting.
- Flakey external services. Either mock, or move to an opt-in integration suite.

## Running

```
pytest                              # full suite
pytest tests/test_chunking.py       # single module
pytest -k "mcp or service"          # by expression
pytest --cov=ragtools               # with coverage
pytest -x                           # stop at first failure
```

Eval is separate:
```
python scripts/eval_retrieval.py --questions tests/fixtures/eval_questions.json
```

## Non-determinism

- Embedding outputs are deterministic for a fixed model version. If a retrieval test flaps, do **not** raise the tolerance — investigate.
- Time-sensitive assertions (watcher debounce, service startup) use `time.monotonic()` or explicit sleep-with-retry. Avoid wall-clock checks.

## Coverage expectations

No hard floor enforced today. Target: no regression in module-level coverage on changed files. CI does not block on coverage.

## Related

- [Install / Upgrade / Repair Test Matrix](Development-SOPs-Testing-Install-Upgrade-Repair-Test-Matrix).
- [Coding Standards](Standards-and-Governance-Coding-Standards).
- [Add a New Command](Development-SOPs-Commands-Add-a-New-Command).
- [Add a New HTTP Endpoint](Development-SOPs-HTTP-API-Add-a-New-Endpoint).
