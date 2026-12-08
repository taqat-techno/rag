# Quick Install (Packaged)

| | |
|---|---|
| **Owner** | TBD (proposed: ops lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

Windows installer (`.exe`) from GitHub Releases. Bundles Python, all dependencies, the embedding model and the pinned managed Qdrant engine (`bin\qdrant.exe`) — no separate Python install required.

## Steps

1. **Download** `RAGTools-Setup-<version>.exe` from the latest [GitHub Release](https://github.com/taqat-techno/rag/releases).

2. **Run the installer.** Inno Setup will:
   - Install binaries to `{autopf}\RAGTools` — `%LOCALAPPDATA%\Programs\RAGTools\` for the default per-user install, or `C:\Program Files\RAGTools\` if you choose an all-users install.
   - Create the data directory at `%LOCALAPPDATA%\RAGTools\data\`.
   - Run the tasks you leave checked (all are checked by default):
     - **Add to PATH** — adds the install directory to your user `PATH`.
     - **Start automatically on Windows login** — runs `rag service install` and `rag tray install` (Task Scheduler entries `\RAGTools\Service` and `\RAGTools\Tray`).
     - **Start service and open admin panel after installation** — starts the service and opens `http://localhost:21420`.

3. **Verify** from a new terminal:
   ```
   rag version
   rag doctor
   ```

4. **Auto-start, if you unchecked it during install:**
   ```
   rag service install
   ```
   Registers a Windows Task Scheduler entry so the service starts on login. See [Install Startup Task](Operational-SOPs-Service-Install-Startup-Task).

5. **Open the admin panel.** Launch "RAG Tools" from the Start menu, or browse to `http://127.0.0.1:21420`.

## What changed on disk

| Path | Purpose |
|---|---|
| `{autopf}\RAGTools\` | Application binaries (`rag.exe`, `ragw.exe`, `bin\qdrant.exe`, `_internal\`) |
| `%LOCALAPPDATA%\RAGTools\config.toml` | User config — the canonical v3 config is written on first start if none exists |
| `%LOCALAPPDATA%\RAGTools\data\` | Qdrant storage + state DBs + logs |

See [File Layout](Reference-File-Layout).

## Uninstall

Use Windows "Apps & features" to remove. The uninstaller stops the service, removes the binaries and the Task Scheduler entries, then **asks** whether to also delete your user data under `%LOCALAPPDATA%\RAGTools\`. The default answer is No — the data is kept. For deeper resets see [Repair Broken Installation](Operational-SOPs-Repair-Repair-Broken-Installation).

## Next

- [Add a Project](Operational-SOPs-Projects-Add-a-Project) via the admin panel.
- [Installed App vs Standalone](Operational-SOPs-Runtime-Installed-App-vs-Standalone-Behavior) — behavioral differences relative to a dev install.
