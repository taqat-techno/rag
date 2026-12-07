# SOP: Fresh Install (Dev)

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

## Purpose
Stand up a working Reg development environment from a fresh clone — for contributors and for anyone running Reg from source. (Each GitHub Release also ships prebuilt bundles: `RAGTools-<version>-macOS-arm64.zip` and `RAGTools-<version>-linux-x86_64.tar.gz`, besides the Windows installer and portable zip.)

## Scope
Covers source install via `pip install -e ".[dev]"`. Does NOT cover the Windows installer (see [Fresh Install (Packaged)](Operational-SOPs-Installation-Fresh-Install-Packaged)), upgrades (Phase 6 Release SOP), or repair (see [Repair Broken Installation](Operational-SOPs-Repair-Repair-Broken-Installation)).

## Which install path should I use?

```mermaid
flowchart TD
    Start([I want to use Reg]) --> Q1{What do I need?}
    Q1 -->|"Develop Reg itself<br/>or run from source"| Dev["Fresh Install (Dev) - you are here"]
    Q1 -->|"Use Reg on Windows<br/>without touching Python"| Pkg["Fresh Install (Packaged)"]
    Q1 -->|"Contribute a PR"| Dev
```

## Trigger
- New contributor onboarding.
- Setting up a clean dev environment after machine change.
- Reproducing an issue in a clean environment.

## Preconditions
- [ ] Python **3.10 or newer** available (`python --version` shows `3.10.x` or higher; 3.12 recommended). `pyproject.toml` requires `>=3.10`.
- [ ] Git installed.
- [ ] Write access to the target directory.
- [ ] No existing `rag` / `rag-mcp` binary on `PATH` that would shadow the new install.
- [ ] If a prior installed build is present on Windows, it does not conflict with this dev install (dev mode ignores `%LOCALAPPDATA%\RAGTools\` by default — see [Configuration Resolution](Architecture-Configuration-Resolution-Flow)).

## Inputs
- Repo URL: `https://github.com/taqat-techno/rag.git`.
- Target directory (absolute path) for the clone.

## Steps

1. **Clone:**
   ```
   git clone https://github.com/taqat-techno/rag.git
   cd rag
   ```

2. **Create a virtual environment (Python 3.12):**
   ```
   python -m venv .venv
   ```

3. **Activate:**
   - Windows (cmd): `.venv\Scripts\activate`
   - Windows (PowerShell): `.venv\Scripts\Activate.ps1`
   - macOS / Linux: `source .venv/bin/activate`

4. **Install in editable mode with dev extras:**
   ```
   pip install -e ".[dev]"
   ```
   Registers the `rag` and `rag-mcp` entry points.

5. **Run the verification probe:**
   ```
   rag version
   rag doctor
   ```
   `rag doctor` is the canonical readiness check — it prints installed package versions, service status, data dir, state DB, collection(s), ignore rules, login-startup registration, index freshness, watcher, project paths and log path. It does not load the encoder.

   Note: the first `rag` command that loads settings (e.g. `rag doctor`, not `rag version`) writes a canonical v3 `./ragtools.toml` in the current directory if none exists — `storage_backend = "embedded"` (a source checkout has no bundled `qdrant` binary, unless one is configured via `qdrant_binary`, placed in `<data_dir>/bin`, or on `PATH`) and `collection_strategy = "per_project"`.

6. **Run the test suite (optional, recommended for contributors):**
   ```
   pytest
   ```
   Tests use `QdrantClient(":memory:")` or stores under temporary directories; your `./data/` is not touched.

7. **Optional — start the service:**
   ```
   rag service start
   ```
   Admin panel binds on `http://127.0.0.1:21421` (dev default; installed mode uses 21420 to avoid collisions — see [Configuration Keys](Reference-Configuration-Keys)).

## Validation / expected result

- `rag version` prints `ragtools v<version>` matching `pyproject.toml`.
- `rag doctor` shows no `ERROR` / `MISSING` / `NOT FOUND` rows. (It always exits `0`; for a scriptable verdict use `rag doctor --json` and check `"ok"`.) `Service NOT RUNNING` and `Data directory NOT CREATED` are normal before the first start/index.
- Import probe: `python -c "import ragtools; print(ragtools.__version__)"` prints the version.
- If service was started: `curl http://127.0.0.1:21421/health` returns **200** once the encoder has loaded (5-10 s the first time; the first run may also download the embedding model).
- Directory `./data/` is created on first index or first service start — its absence before that is normal. `RAG_DATA_DIR` overrides it.

## Failure modes

| Symptom | Likely cause | Fix / Runbook |
|---|---|---|
| `python: command not found` | Python 3.12 not on PATH | Install Python 3.12 (python.org) or use `py -3.12` on Windows. |
| `pip install ... fails on torch wheel` | CPU/wheel mismatch or no network | Retry on a stable connection; `pip install --upgrade pip` first; ensure Python is 3.12. |
| `ModuleNotFoundError` at import | Venv not activated; install skipped | Activate venv, re-run `pip install -e ".[dev]"`. |
| `rag` command not found | Venv inactive, or shell needs reopen | Activate venv. |
| `rag service status` reports port 21421 occupied by a non-ragtools process | Another process on 21421 | [Port Conflict Resolution](Operational-SOPs-Service-Port-Conflict-Resolution). |
| Test suite fails on `sentence-transformers` download | Offline / firewall blocks Hugging Face | Pre-seed `~/.cache/huggingface/` from an online machine. |

## Recovery / rollback

- Remove the venv: `rm -rf .venv` (macOS/Linux) or `Remove-Item .venv -Recurse -Force` (PowerShell).
- Remove state: stop the service first (`rag service stop`), then `rm -rf ./data/` — forfeits the current index. See [Single-Process Invariant](Core-Concepts-Single-Process-Invariant). Delete `./ragtools.toml` too only if you also want to lose the project list.
- Start fresh from step 2.

## Related code paths
- `pyproject.toml` — entry points (`rag`, `rag-mcp`) and `[project.optional-dependencies].dev`.
- `src/ragtools/config.py:is_packaged` — dev vs installed detection.
- `src/ragtools/config.py:_default_service_port` — dev default 21421 / installed 21420.

## Related commands
- `rag version`, `rag doctor`, `rag service start`, `rag service status`.
- `pytest` — full test suite.

## Change log
- 2026-04-18 — Initial draft.
