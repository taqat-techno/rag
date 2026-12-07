# Markdown for RAG — authoring standard

| | |
|---|---|
| **Owner** | TBD (proposed: docs lead) |
| **Last validated against version** | 3.5.3 |
| **Last reviewed** | 2026-12-07 |
| **Status** | Active |

This page defines how to write Markdown that the ragtools chunker will turn into high-value chunks. Every rule below is grounded in the actual implementation; file:line references point to the code that enforces the behaviour.

If you're an agent writing `.md` that a ragtools project will index from inside Claude Code, the [`rag-plugin` v0.7.0+ `markdown-authoring` skill](#how-the-plugin-automates-this) loads this standard for you. Humans writing by hand follow the same rules and run `/rag:md-rag-enhance` before committing.

---

## Why this matters (one paragraph)

The ragtools chunker splits files at `#`…`######` headings, prepends the full heading chain to every chunk before embedding, and stores the raw section text (without the heading prefix) in the Qdrant payload's `text` field (`src/ragtools/chunking/markdown.py:43-80, 255-258`; payload `src/ragtools/indexing/indexer.py:129`). Sections are sized with a word-count estimate of 1.33 tokens per word (`src/ragtools/chunking/metadata.py:24-31`) against `chunk_size = 400`, so a section stays whole up to about 300 words. The embedder is `all-MiniLM-L6-v2`, whose model config sets a **256-token** input window (`max_seq_length: 256` in the model's `sentence_bert_config.json`; ragtools does not override it); text past the window does not influence the vector. The MCP result formatter (compact mode) only shows the **deepest** heading as `project/file.md:Lstart-end > Heading` (`src/ragtools/retrieval/formatter.py:136-138`). These facts dictate every rule below. (This page covers documentation files; source code and config files go through separate chunkers in `src/ragtools/chunking/dispatch.py`.)

---

## The 8 hard rules

1. **Never put knowledge before the first heading.** Content before the first `#`/`##` becomes an anchor-less chunk with an empty heading chain. Always open with `# Title` (or `## Title` if the file is a subsection of a larger doc). (`markdown.py:110-113`)
2. **Target 150–250 words per leaf section.** The whole section becomes one chunk. Only roughly the first 190 words (256 tokens at the chunker's 1.33 tokens/word estimate, minus the heading prefix) reach the embedding window, so put the section's key terms early.
3. **Hard cap: ~300 words per `###` section.** Past that (400 estimated tokens), the paragraph splitter fires and the tail becomes a chunk that shares the heading with the head but covers an unrelated topic — classic mixed-topic noise. (`markdown.py:148-196`)
4. **Separate every paragraph with a blank line.** The splitter falls back to sentence-level chunking when there are no `\n\n` boundaries; sentence-split chunks are the weakest kind. (`markdown.py:199-241`)
5. **Headings are keyword-rich and specific.** `## Configuring the chunk overlap` beats `## Configuration`. The heading is **prepended to every chunk's embedding** — it's the biggest single lever you have. (`markdown.py:255-258`)
6. **One idea per heading.** If a section covers two topics, split it into two sibling headings. Mixed-topic chunks are the number-one retrieval killer.
7. **Leaf headings must be unique within the file.** The MCP formatter shows only the deepest heading; two sections both called `### Usage` appear identically in search results apart from their line span. (`formatter.py:136-138`)
8. **Do not rely on YAML frontmatter for retrieval.** Frontmatter is stripped by `extract_frontmatter` and never embedded or stored. Put tags/keywords in the body. (`src/ragtools/chunking/metadata.py:9-21`)

---

## Soft rules (strongly recommended)

- Code blocks under ~60 lines. Longer → split into `### Step 1 — install`, `### Step 2 — configure`.
- Tables under ~15 rows. Beyond that, split into multiple tables by category or move to a dedicated reference page.
- Introduce every code block in prose. `The following command stops the service:` before the fence carries the semantic signal the code alone can't.
- Prefer one prose sentence at the start of a section before falling into bullets.
- No pseudo-headings (bold text used as a section title). They don't match the heading regex and don't create chunk boundaries.

---

## Five page templates

Every template produces 3–6 clean heading-anchored chunks in the 150–250-word sweet spot.

### Concept page

```markdown
# <Concept name>

## What it is
<1 paragraph, 80–120 words. Ends with a definition sentence.>

## Why it exists
<1 paragraph. Problem it solves.>

## Key rules
<bulleted invariants, one complete sentence each>

## Related concepts
<links to sibling pages>
```

### SOP page

```markdown
# SOP: <action>

## Purpose
<1 paragraph>

## Preconditions
<bulleted checklist>

## Step 1 — <verb + noun>
<prose + code block if needed>

## Step 2 — <verb + noun>
<...>

## Validation
<observable success criteria>

## Failure modes
<table linking to runbooks>
```

### Reference page

```markdown
# <Area> reference

## <Table 1 — ~10 rows>
| Field | Type | Default | Notes |

## <Table 2 — ~10 rows>
| Field | Type | Default | Notes |
```

### Runbook page

```markdown
# Runbook: <symptom>

## Symptom
<user-visible evidence>

## Likely causes
<bulleted>

## Diagnosis
### Check <X>
### Check <Y>

## Recovery
### If <cause A>
### If <cause B>

## Prevention
<paragraph>
```

### Architecture page

```markdown
# <Component> architecture

## What it is
## How it fits in the system
## Key decisions
### Decision — <name>
### Decision — <name>
## Failure modes
## Code paths
```

---

## Anti-patterns (what the chunker punishes)

| Anti-pattern | Why it hurts |
|---|---|
| Long intro before any heading | Anchor-less chunk; empty heading chain in search results. |
| One giant `##` covering many topics | Paragraph splitter creates chunks that share a heading but cover different ideas. |
| Vague headings (`Overview`, `Notes`, `Details`) | Dilutes the primary embedding signal prepended to every chunk. |
| 100-line code blocks with no surrounding prose | Counts as a single paragraph (unless it contains blank lines); when oversize, the sentence splitter mangles it. |
| 20-row tables | Same as above — single paragraph; splits strand rows across chunks. |
| Semantic info in YAML frontmatter | Stripped, never searchable. |
| Identical leaf headings across files (`### Usage` everywhere) | MCP output gives agents no way to distinguish sources. |
| Versioned copies (`x.md`, `x_v2.md`) with an identical heading chain | `formatter.py` dedup (`_deduplicate`) keeps only the highest-scoring copy of each section, silently. |
| Pseudo-headings (bold instead of `##`) | Regex doesn't match; no chunk boundary. |

---

## Pre-commit checklist

Run through this before committing Markdown under any indexed project. The `/rag:md-rag-enhance` command automates the first two; the rest need human judgment.

- [ ] File opens with a `#` heading — no knowledge in the intro
- [ ] Every `##`/`###` section ≤ 300 words
- [ ] Leaf headings unique within the file
- [ ] No knowledge in YAML frontmatter
- [ ] Code blocks ≤ 60 lines
- [ ] Tables ≤ 15 rows
- [ ] Every code block has a prose intro
- [ ] Headings are specific (not `Overview` / `Notes`)
- [ ] Blank lines around headings and code fences

---

## How the plugin automates this

The [rag-plugin](Development-SOPs-Plugins-Add-a-New-Plugin) v0.7.0+ ships two layers of automation for this standard:

### `markdown-authoring` skill — prevents bad Markdown at source

Activates when Claude Code writes or restructures Markdown that a ragtools knowledge base will index (the target folder belongs to a ragtools project, or the user says the page is going into their RAG index). It does not activate for ordinary READMEs or docs with no ragtools index behind them. The skill loads (as of rag-plugin 0.22.1):

- `references/rag-md-guidelines.md` — the full 359-line standard this page summarises
- `references/page-templates.md` — the 5 templates above as copy-paste scaffolds
- `references/anti-patterns.md` — anti-patterns with fixes

Generated Markdown is chunk-optimal from line 1. No rewrite needed.

### `/rag:md-rag-enhance` command — safely improves existing Markdown

Enhances Markdown already on disk. It runs only when a user types it. Five invocations:

| Command | Scope |
|---|---|
| `/rag:md-rag-enhance` | Every `.md` under the current directory (recursive, 500-file cap) — previews first and asks before writing |
| `/rag:md-rag-enhance --dry-run` | Report what would change; write nothing |
| `/rag:md-rag-enhance path/to/file.md` | One file |
| `/rag:md-rag-enhance --verbose` | Full per-file report |
| `/rag:md-rag-enhance --no-backup` | Skip the `.bak-pre-md-rag-enhance` sibling (for git-clean working trees) |

**Auto-fixes (100% safe, applied in place):**
- Bold-as-heading (`**Heading**` alone on a line) → real `## Heading`
- Missing blank lines around headings and code fences

**Reports only — never auto-applies:**
- Content before first heading
- Oversized sections (>300 words)
- Vague headings
- Duplicate leaf headings
- Big code blocks (>60 lines)
- Big tables (>15 rows)
- Knowledge in YAML frontmatter
- Code blocks without prose intro
- Skipped heading levels (`##` → `####`)

**Safety invariants:**
- Never touches code-fence interiors (commands, URLs, paths, versions, numbers are untouchable)
- Atomic writes with `.bak-pre-md-rag-enhance` backup (opt-out with `--no-backup`)

### Install / update

```
/plugins → update taqat-techno-plugins → restart Claude Code
```

Plugin docs: https://github.com/taqat-techno/plugins/wiki/Rag-Plugin

---

## Cross-file unity

Three rules that make many files feel like one knowledge base:

1. **Reserved section vocabulary.** Pick a small set — `## Purpose`, `## Scope`, `## Preconditions`, `## Steps`, `## Validation`, `## Failure modes`, `## Related`, `## Change log` — and reuse them. Predictable section names make cross-file retrieval predictable.
2. **One topic per file.** If a file has five unrelated `##` sections, split into five files.
3. **Keyword hygiene.** Use the same term for the same concept across files. Maintain a project-local `glossary.md`; link instead of redefining.

See also: [Documentation Standards](Standards-and-Governance-Documentation-Standards) for ownership, metadata tables, and review cadence.

---

## Related

- [Add a New Plugin](Development-SOPs-Plugins-Add-a-New-Plugin) — rag-plugin v0.7.0 capability list
- [Documentation Standards](Standards-and-Governance-Documentation-Standards) — page metadata, ownership, review workflow
- [Indexing Pipeline](Architecture-Indexing-Pipeline) — the end-to-end code path this standard is derived from
- Authoritative source: `src/ragtools/chunking/markdown.py`

## Change log

| Date | Version | Change |
|---|---|---|
| 2026-12-07 | 3.5.3 | Revalidated: payload field is `text`; 256-token window comes from the model config; formatter line refs and dedup rule updated; plugin skill trigger, reference files and command forms updated to rag-plugin 0.22.1. |
| 2026-04-19 | 2.5.2 | Initial page. Documents the 8 hard rules, 5 page templates, anti-patterns, and the `rag-plugin` v0.7.0 automation layer. |
