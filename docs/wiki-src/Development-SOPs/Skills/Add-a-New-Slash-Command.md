# SOP: Add a New Slash Command (Claude Code Skill)

| | |
|---|---|
| **Owner** | TBD (proposed: eng lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Draft |

## Purpose
Author a Claude Code skill invoked via `/<name>` — for workflows that chain multiple `rag` commands, interactive confirmations, or project-specific automation.

## Scope
Covers skills living in `.claude/skills/<name>/SKILL.md` (in-repo). The in-repo skills today are `cross_platform_app_launch`, `macos_app_actions`, `macos_release`, `portability-audit`, `release-ship`, `wiki-update`, `windows_app_actions`. The `rag:*` commands (`/rag:setup`, `/rag:doctor`, `/rag:projects`, `/rag:reset`, `/rag:config`, `/rag:report`, `/rag:project-focus`, ...) are shipped by the rag-plugin bundle and are not edited here — changes to those go in the plugin repo.

## Trigger
- An operator chains several `rag` commands repeatedly — candidate for a skill.
- Interactive flow requires a confirmation gate (e.g. `DELETE` prompt before reset).
- Claude CLI users need an orchestrated flow that maps to an existing Operational SOP.

## Preconditions
- [ ] A local `.claude/skills/` directory (Claude Code loads skills from there).
- [ ] The underlying operation is already available as CLI commands, HTTP API, or MCP tool — skills orchestrate; they don't implement.

## Inputs
- Skill name (lowercase, hyphens allowed).
- Trigger conditions (when the skill should be offered).
- The SOP the skill implements — every user-facing skill should map to a documented Operational SOP (see [Operational SOPs](Home#operational-sops)).

## Steps

1. **Create the skill directory:**
   ```
   mkdir -p .claude/skills/<name>
   ```

2. **Write `SKILL.md`.** Start with YAML frontmatter: `name` and `description`. Claude Code reads the description to decide when to offer the skill. Then the title and body. The in-repo skills committed on `master` start directly with `# Title` and a blockquote and have no frontmatter; add it when you touch one. Use the body structure from the local example `.claude/skills/macos_release/SKILL.md`:

   ```markdown
   ---
   name: <name>
   description: Use when <trigger conditions>.
   ---

   # <Skill Title>

   > <One-sentence description of what this skill does.>

   ## Overview

   <2-3 sentences of context.>

   ## Steps

   1. ...
   2. ...
   ```

3. **Link to the backing SOP.** The skill body should include a cross-reference like:

   > Runs the flow documented at [Operational-SOPs/.../Page-Name](Operational-SOPs-...-Page-Name).

4. **Destructive operations: require `DELETE` confirmation.** The plugin's `/rag:reset` command is the canonical example — follow its pattern. It *prompts* for `DELETE` (once for `--soft`, twice for `--data`, three times for `--nuclear`); it does not bypass. On the product side, destructive HTTP/MCP operations additionally go through `ragtools.service.destructive` (preconditions + confirm token), so a skill cannot skip that gate by calling the API.

5. **Diagnostic operations: invoke `rag doctor` first.** Do not issue writes based on inferred state. `/rag:doctor` is the reference pattern.

6. **Test interactively.** Reload Claude Code and invoke `/<name>`. Verify:
   - The skill appears in the available-skills list.
   - The flow runs end to end.
   - Destructive steps actually halt without explicit confirmation.

## Mapping to Operational SOPs

Every local skill must map to (and link to) exactly one Operational SOP:

| Skill location | Backing SOP |
|---|---|
| `.claude/skills/<name>/SKILL.md` | `Operational-SOPs/.../<Name>.md` |

If the SOP does not exist yet, author the SOP first, then the skill. Skills without an SOP drift; SOPs without skills are fine.

## Validation / expected result

- Skill loads in Claude Code (`/<name>` autocompletes).
- Flow matches the linked SOP step-for-step.
- Destructive steps require explicit confirmation (`DELETE` verbatim where applicable).
- Idempotent: re-running the skill does not break state (or explicitly refuses).

## Failure modes

| Symptom | Likely cause | Fix |
|---|---|---|
| Skill not listed | Wrong path, missing `SKILL.md`, or missing frontmatter `description` | Must be at `.claude/skills/<name>/SKILL.md` with `name` / `description` frontmatter. |
| Skill loads but does nothing | Unclear instructions | Skill content is a prompt for the assistant — make intent explicit. |
| Destructive operation ran without confirmation | Missing prompt logic in skill body | Add the `DELETE` gate. See the plugin's `/rag:reset` command for the canonical pattern. |
| Skill orchestration drifts from the SOP it claims to run | SOP was updated; skill wasn't | Any change to an Operational SOP that has a backing skill requires a parallel update to the skill. |

## Recovery / rollback
- Delete `.claude/skills/<name>/` to remove.
- Re-author from scratch if the skill misbehaves — skill files are small.

## Related code paths
- `.claude/skills/macos_release/SKILL.md` — local example of SKILL.md format and length.
- `.claude/skills/windows_app_actions/SKILL.md`, `.claude/skills/macos_app_actions/SKILL.md` — additional format examples.

## Related commands
- `/<skill-name>` — invoke the skill.
- `/help` — list available skills.

## Notes on `rag:*` plugin skills

The `/rag:setup`, `/rag:doctor`, `/rag:projects`, `/rag:reset`, `/rag:config` (and the other `/rag:*`) commands are shipped in the rag-plugin bundle, not in this repo. They are mirrored in Operational SOPs (see the [Skill → SOP table](Home)) but their source of truth is the plugin. To propose changes to those skills, open an issue against the plugin repository — not here.

## Change log
- 2026-12-07 — Revalidated against 3.5.3: plugin command names are `/rag:<name>`; in-repo skill list; SKILL.md needs `name`/`description` frontmatter.
- 2026-04-18 — Initial draft.
