# SOP: Release Checklist

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

## Purpose
Cut a new Reg release — version bump, local verification, tag, GitHub Actions release, winget update.

## Scope
The full release flow for the Windows installer and portable zip, the macOS arm64 zip, the Linux x86_64 tarball, and winget. The authoritative checklist is `RELEASING.md` in the repo root; this SOP wraps it with ownership, validation, and failure matrix. **If this SOP and `RELEASING.md` disagree, `RELEASING.md` wins — except where CI enforces something different.** Those cases are called out below (currently: the winget manifest, step 4).

## Trigger
- A version is ready to ship (features merged, tests green).
- A hotfix is ready for a patch release.

## Preconditions
- [ ] All tests green on CI (`master` branch — the default branch; `main` does not exist).
- [ ] [Release-gate test matrix](Development-SOPs-Testing-Install-Upgrade-Repair-Test-Matrix#matrix--release-gate) passed on Windows, macOS arm64 and Linux.
- [ ] `docs/RELEASE_LIFECYCLE.md` reviewed; no new code path violates the lifecycle contract.
- [ ] You have push access to the repo and to winget-pkgs (or an approver will handle the winget PR).
- [ ] Clean working tree, on a `release/X.Y.Z` branch cut from `master`.

## Inputs
- Target version `X.Y.Z` (semver).
- Whether this is a pre-release (any tag containing `-`, e.g. `vX.Y.Z-rc.N`).

## Prepare (before tagging)

1. **Run the full test suite:**
   ```
   pytest
   ```

2. **Verify local build works:**
   ```
   python scripts/build.py --no-model
   ```
   Catches PyInstaller issues before CI spends minutes on them.

3. **Bump version in all three places:**
   - `pyproject.toml` → `version = "X.Y.Z"`
   - `src/ragtools/__init__.py` → `__version__ = "X.Y.Z"`
   - `installer.iss` → `#define MyAppVersion "X.Y.Z"`

   What CI checks: the Windows release job runs the built `rag.exe version` and fails unless it prints `ragtools vX.Y.Z` for the tag, which is `__init__.py`'s value. The installer's version is passed from the tag (`iscc /DMyAppVersion=<tag version>`), so `installer.iss` cannot make the installer misnamed. Nothing in CI compares `pyproject.toml` with the tag, so check it yourself; the monthly docs-freshness audit reads it.

4. **Do NOT touch the winget manifests in the release commit.** This step differs from `RELEASING.md` step 4, which says to put the new version and a placeholder SHA256 in the release commit. CI rejects that: a release PR that touches `pyproject.toml`, `installer.iss` or `winget/**` triggers `release-validation.yml`, and its `winget-manifest` leg (`scripts/check_winget_hash.py`) fails unless the manifest's SHA256 equals GitHub's digest of the installer at the manifest's own URL. A placeholder is not a 64-hex digest, and the new version's asset does not exist yet. So leave `winget/` describing the previous release (it stays valid) and update it in a follow-up PR after the release (steps 11–14). 3.5.2 and 3.5.3 were released this way.

5. **Walk the lifecycle gate** (each box must be checked for a release to ship):
   - [ ] No new code path writes user data into the install directory.
   - [ ] Any schema change bumped its version AND ships a migration step (`config.toml` `version`, SQLite `PRAGMA user_version`, or Qdrant collection dim check).
   - [ ] Dev-mode startup (`python -m ragtools.service.run` from source) does not touch `%LOCALAPPDATA%\RAGTools\` or register a startup task.
   - [ ] Installer manually tested on a machine that already has the previous version installed — upgrade path preserves user data.
   - [ ] Uninstall manually tested with the opt-in prompt answered both YES (full wipe) and NO (keep data) and both paths behave correctly.
   - [ ] `docs/RELEASE_LIFECYCLE.md` is still accurate for this version.

6. **Commit** (version bump + `CHANGELOG.md` entry) on the `release/X.Y.Z` branch, open a PR to `master`, and merge it once its checks are green:
   ```
   git commit -m "release(X.Y.Z): ..."
   ```

## Release

7. **Tag the merge commit on `master`:**
   ```
   git tag vX.Y.Z
   ```
   (The `v3.5.2` and `v3.5.3` tags point at the merge commits of their `release/3.5.x` PRs.)

8. **Push the tag:**
   ```
   git push origin vX.Y.Z
   ```

9. **GitHub Actions** — the tag push starts two workflows:
   - `release.yml` — three jobs: `build-windows` (`windows-latest`), `build-macos` (`macos-15`, arm64 only) and `build-linux` (`ubuntu-22.04`). Each one runs `scripts/check_qdrant_compat.py`, the full `pytest -q`, `scripts/build.py` (with the model) and `scripts/verify_bundle.py`, then uploads its asset with `fail_on_unmatched_files: true`. Windows also runs the version check from step 3 and builds the installer with Inno Setup.
   - `release-validation.yml` — the cross-platform validation legs plus the `release gate` job, which fails if any release-blocking leg did not pass. `winget-manifest` is skipped on tag pushes by design. `suite-macos-intel` is best-effort and never blocks the release.

10. **Verify the release on GitHub.** All four assets must be attached:
    - `RAGTools-Setup-X.Y.Z.exe` (Windows installer)
    - `RAGTools-X.Y.Z-portable.zip` (Windows portable)
    - `RAGTools-X.Y.Z-macOS-arm64.zip` (macOS Apple Silicon)
    - `RAGTools-X.Y.Z-linux-x86_64.tar.gz` (Linux)

    Release notes are generated by GitHub from the merged PRs (`generate_release_notes: true`), not from `CHANGELOG.md`. Edit them if they should match the changelog.

## Post-release

11. **Get the installer's SHA256.** Either download the installer and run:
    ```
    certutil -hashfile RAGTools-Setup-X.Y.Z.exe SHA256
    ```
    or read the digest GitHub records for the release asset. `scripts/check_winget_hash.py` uses that digest.

12. **Update all three `winget/` manifests** in a follow-up PR: `PackageVersion`, `InstallerUrl` and the real `InstallerSha256`.

13. **Verify before merging:**
    ```
    python scripts/check_winget_hash.py --expect-version X.Y.Z
    ```
    The PR's `winget-manifest` CI leg runs the same script without `--expect-version`. It checks that the manifest's hash matches the asset at the manifest's own URL.

14. **Submit winget PR.** Follow [Winget Submission](Development-SOPs-Release-Winget-Submission) for the end-to-end PR flow.

## Version numbering

- **X.Y.Z** — semantic versioning.
- **X** — major (breaking changes).
- **Y** — minor (new features).
- **Z** — patch (bug fixes).
- Pre-release tags: any tag containing `-` (e.g. `vX.Y.Z-rc.N`, `vX.Y.Z-beta.N`). GitHub Actions marks the release as pre-release.

## Validation / expected result

- GitHub release exists with all four assets (installer, portable zip, macOS arm64 zip, Linux tarball).
- `release-validation` `release gate` is green on the tag.
- Installer runs on a clean Windows VM; `rag doctor` reports OK.
- Upgrade over the previous version preserves user data (checked during prepare).
- winget manifest updated on `master` by the follow-up PR; PR open or merged at `microsoft/winget-pkgs`.
- `pyproject.toml`, `__init__.py`, and `installer.iss` all show the new version on `master`.

## Failure modes

| Symptom | Likely cause | Fix |
|---|---|---|
| Actions build fails on PyInstaller step | New dependency not in `rag.spec` hidden imports | Add the import; bump a patch; re-tag. |
| Actions build fails on Inno Setup | Missing asset or bad path in `installer.iss` | Fix; re-run. |
| "The built binary must be the tag being released" fails | `src/ragtools/__init__.py` not bumped to the tag's version | Fix the bump; delete and re-tag (see Recovery). |
| `winget-manifest` leg fails on the release PR | Manifest was edited in the release commit (new version, or placeholder SHA256) | Revert `winget/` in the release PR; update it after the release (step 4). |
| `verify_bundle.py` fails | Bundle built console-subsystem `ragw.exe`, duplicate `.dist-info`, or missing engine | Fix the build; re-tag. |
| Installer runs but upgrade loses data | Lifecycle gate was not actually verified | This is a release-blocker. Pull the release; investigate; only re-release after the gate is green. |
| SHA256 mismatch flagged by winget | Recomputed on a different file or after a rebuild | Re-compute against the actual attached release asset. |
| Pre-release attached as "latest" | Tag did not contain a `-` suffix | Rename/re-tag. |
| Tests pass locally, fail on CI | Platform-specific behavior | Reproduce on the matching CI runner; do not bypass with `--no-verify`. |

## Recovery / rollback

- **If the tag is pushed but the release is broken:** delete the GitHub release, delete the tag locally and remotely (`git tag -d vX.Y.Z && git push --delete origin vX.Y.Z`), fix, re-tag. Do not silently overwrite a released tag.
- **If the winget PR is wrong:** update it with the correct SHA256 and re-request review.

## Related code paths

- `RELEASING.md` — canonical checklist (this SOP mirrors it).
- `docs/RELEASE_LIFECYCLE.md` — the lifecycle contract every release must honor.
- `scripts/build.py` — PyInstaller + Inno Setup orchestration.
- `.github/workflows/release.yml` — CI release automation.
- `.github/workflows/release-validation.yml` — cross-platform validation legs, `winget-manifest` leg, and the `release gate` job.
- `scripts/check_winget_hash.py` — manifest-vs-published-asset hash check.
- `scripts/verify_bundle.py`, `scripts/check_qdrant_compat.py` — bundle and client/engine compatibility gates run by `release.yml`.
- `installer.iss` — Inno Setup script.
- `winget/` — winget manifest files.

## Related commands

- `pytest`, `python scripts/build.py --no-model`.
- `git tag vX.Y.Z && git push origin vX.Y.Z`.
- `certutil -hashfile <file> SHA256`.
- `python scripts/check_winget_hash.py --expect-version X.Y.Z`.

## Change log
- 2026-12-07 — Revalidated against 3.5.3: `master` not `main`; four assets on three platforms; the steps now match what `release.yml` / `release-validation.yml` enforce; winget is updated in a follow-up PR (conflicts with `RELEASING.md` step 4).
- 2026-04-18 — Initial draft (ports the current `RELEASING.md` v2.4.2 content).
