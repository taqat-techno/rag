# Prerequisites

| | |
|---|---|
| **Owner** | TBD (proposed: ops lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

## Supported platforms

| Platform | Status | Notes |
|---|---|---|
| Windows 11 | Supported | Primary target. Installer (`RAGTools-Setup-<version>.exe`) built on `windows-latest`. |
| macOS (arm64) | Supported | Release job runs on `macos-15`; asset `RAGTools-<version>-macOS-arm64.zip`. No Intel build. |
| Linux (x86_64) | Release artifact | Release job runs on `ubuntu-22.04`; asset `RAGTools-<version>-linux-x86_64.tar.gz`. |

## Runtime requirements

| Requirement | Minimum | Notes |
|---|---|---|
| Python | 3.10+ (3.12 recommended) | Dev install only. `pyproject.toml` requires `>=3.10`; release builds use 3.12. Packaged builds bundle their own interpreter. |
| Disk | Not measured | The packaged bundle includes PyTorch, the embedding model and the Qdrant engine; indexed data grows over time. |
| RAM | Not measured | The service holds PyTorch and the SentenceTransformer encoder in memory while running, plus a separate `qdrant.exe` process when `storage_backend = managed`. |
| Network | Dev first run only | A source install downloads the encoder (`all-MiniLM-L6-v2`) from Hugging Face once. Packaged builds bundle the model and load it locally first. |

## What is not required

- Docker, containers, or virtualization. Reg is local-first by design — see [Architecture Decisions](Standards-and-Governance-Architecture-Decisions).
- Cloud accounts or API keys for indexing/search.
- A database service you install or run yourself — Qdrant runs either embedded inside the Reg process, or (`managed`) as a pinned `qdrant.exe` that ships with Reg and is started and supervised by the Reg service on 127.0.0.1.
- A build toolchain on the target machine when using the packaged installer.

## What you will interact with

| Path | Purpose | Dev | Installed |
|---|---|---|---|
| `./data/` | Data dir (Qdrant storage, state DBs, logs) | Yes | - |
| `%LOCALAPPDATA%\RAGTools\` | Config (`config.toml`) and data dir (`data\`) | - | Yes |
| `127.0.0.1:21420` (installed) / `21421` (dev) | Service HTTP + admin panel | Both | Both |
| `127.0.0.1:21500` / `21501` | Managed Qdrant engine (HTTP / gRPC), only with `storage_backend = managed` | Both | Both |

See [File Layout](Reference-File-Layout) for the full inventory.

## Next steps

- Source install: [Quick Install (Dev)](Start-Here-Quick-Install-Dev).
- Windows installer: [Quick Install (Packaged)](Start-Here-Quick-Install-Packaged).
