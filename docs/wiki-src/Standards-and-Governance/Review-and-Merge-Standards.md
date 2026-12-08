# Standards & Governance: Review and Merge Standards

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |

How PRs move from draft to merged to published.

## PR lifecycle

```mermaid
flowchart LR
    D([Draft]) --> C{CI green?}
    C -- no --> F[Fix]
    F --> C
    C -- yes --> R{Review<br/>required?}
    R -- yes --> H{Human approval?}
    H -- no --> F
    H -- yes --> M[Merge to master]
    R -- no --> M
    M --> W{Touches<br/>docs/wiki-src?}
    W -- yes --> P[publish-wiki.yml<br/>syncs to GitHub Wiki]
    W -- no --> End([Done])
    P --> End
```

## Before opening a PR

- [ ] `pytest` passes locally.
- [ ] Changes scoped to the stated intent — no unrelated refactors.
- [ ] No commit bypasses (`--no-verify`, `--no-gpg-sign`) — if a hook fails, fix the cause.
- [ ] No new dependency added to `pyproject.toml` without justification in the PR description.
- [ ] If the change touches a documented behavior, the owning SOP / Runbook / Architecture page is also updated in the same PR (see [Documentation Standards](Standards-and-Governance-Documentation-Standards)).

## PR description

Short is fine. Include:

- **What** — one sentence.
- **Why** — one or two sentences. Links to issues or external context.
- **Testing** — which tests cover it; any manual checks performed.
- **Risk** — known. If "low, no user-facing change," say so explicitly.

Don't write a thousand-word description for a five-line change. Do write enough for a cold reviewer to understand scope.

## CI gate

- `.github/workflows/test.yml` runs on pushes and pull requests to `main` / `master`, on `windows-latest`, `macos-15` and `ubuntu-22.04` (Python 3.12): `scripts/check_qdrant_compat.py`, `pytest` with coverage, `scripts/check_no_silent_skips.py` (a release-blocking test reported as skipped fails the job), and `rag version`. **Must be green before merge.**
- `.github/workflows/release-validation.yml` runs on tag push, on demand, and on pull requests that touch the platform / upgrade code, `scripts/**`, or the installer — packaged-upgrade and platform legs.
- `.github/workflows/release.yml` runs on tag push (`v*`) — not a PR gate, but tag preparation requires a green PR first.
- `.github/workflows/publish-wiki.yml` runs on `master` / `main` push when `docs/wiki-src/**` (or the workflow / `scripts/publish_wiki.ps1`) changes and publishes to the GitHub Wiki. It runs after merge, so it does not block merge.
- Code owners: `.github/CODEOWNERS` assigns every path (`*`) to the repository admin (`a-lakosha`) and states that this owner's approval is required to merge into the protected default branch (`master`).

## Reviewer assignment

| PR touches... | Primary reviewer |
|---|---|
| `src/ragtools/service/` | Service owner |
| `src/ragtools/integration/` | MCP owner |
| `src/ragtools/indexing/`, `chunking/`, `retrieval/`, `embedding/` | Pipeline owner |
| `src/ragtools/config.py` | Lead eng (broad blast radius) |
| `pyproject.toml`, `installer.iss`, `scripts/build.py`, `.github/workflows/*` | Packaging / release owner |
| `docs/decisions.md` | Lead eng (ADR review) |
| `docs/wiki-src/**` | Docs lead; eng reviewer if code-linked content changed |
| `CLAUDE.md`, `.claude/**` | Lead eng |

Assignments will be filled with named individuals in Phase 10 per [Q-8](Development-SOPs-Documentation-Open-Questions).

## What requires explicit approval

- **Any ADR change.** Must have lead-eng sign-off. See [Architecture Decisions](Standards-and-Governance-Architecture-Decisions).
- **Any change to the single-process invariant** (ADR-1). Treat as an ADR change.
- **Release tag pushes.** The release-gate matrix in [Release Checklist](Development-SOPs-Release-Release-Checklist) must be green before tagging.
- **Wiki-src changes that update factual claims about the code** (e.g. config-key defaults, CLI flag behavior). Eng reviewer confirms the claim matches code.

## Merge rules

- **Merge commits** are what `master` actually uses: its first-parent history is `Merge pull request #N from ...` commits (e.g. #46, #47, #49 for 3.5.3). Squash merge is acceptable for a single-commit change (e.g. `chore: add MIT LICENSE (#11)`).
- **Do not force-push to `master`.** Ever.
- Tag operations: only from `master`, after a merged release PR. See [Release Checklist](Development-SOPs-Release-Release-Checklist).

## Commit messages

No strict convention enforced. Recommendations:

- Subject line < 72 chars, imperative mood ("Add", "Fix", "Remove" — not "Added", "Fixes").
- Body explains *why*, not *what*. The diff shows what.
- Release commits use the form `Release vX.Y.Z` (per `RELEASING.md`). Recent releases also use a conventional prefix (`release: 3.5.3`, `release(3.5.3): ...`); `master` history has both.
- Reference issues with `#NNN` in the body, not the subject.

## Post-merge responsibilities

- If the PR updated a documented behavior without updating the SOP/Runbook/Architecture page: open a follow-up doc PR **immediately**. A green merge is not complete until docs catch up.
- If the PR touched `docs/wiki-src/`: verify the `publish-wiki.yml` run on `master` succeeded and the wiki reflects the change.

## Related

- [Coding Standards](Standards-and-Governance-Coding-Standards).
- [Testing Standards](Standards-and-Governance-Testing-Standards).
- [Documentation Standards](Standards-and-Governance-Documentation-Standards).
- [Release Checklist](Development-SOPs-Release-Release-Checklist).
