---
name: research-search
description: >-
  Search papers, benchmarks, implementations, models, datasets, and research
  notes across alphaXiv, Hugging Face Hub, and Papers with Code using Kvasir's
  read-only research discovery MCP servers.
---

# Research Search

## 1. Routing, Search Modes & Sources
- **Use** Kvasir's read-only MCPs (`alphaxiv`, `paperswithcode`, `huggingface`); on Pi discover deferred tools via `tool_search`/`codemode`.
- **Mode**:
  - **Targeted lookup** *(known paper/benchmark/repo/model)*: query ONLY the matched server (skip Steps 2 & 4); tag authority (if user names a source, read it & flag gate status).
  - **Deep survey & synthesis** *(new problem, stagnation, or plan evidence)*: run Steps 2–5 **before** reading baseline code.

| Source | Best For | Key Tools |
| --- | --- | --- |
| `alphaxiv` | Papers, full text, PDF Q&A, linked GitHub code, researchers, notes/hot feeds | `discover_papers`, `get_paper_content`, `answer_pdf_queries`, `read_files_from_github_repository`, `find_researchers`, `get_researcher_papers`, `get_paper_notes`, `get_hot_feed` |
| `paperswithcode` | Benchmarks, SOTA evals, tasks, methods, lineage, venues, orgs, frameworks | `search_papers`, `get_paper_info`, `get_paper_evaluations`, `read_paper`, `get_related_papers`, `get_paper_lineage`, `get_task`, `get_method`, `get_benchmark`, `get_conference`, `get_organization` |
| `huggingface` | Models, datasets, Spaces, trending papers, repo files/cards (`hf://` URIs) | `hf_fs` (`search`, `ls`, `find`, `stat`, `cat`, `attach`), `hf_whoami` |

## 2. Hard Invariants
- **5-Gate Source Filter**: Core cited sources MUST satisfy ≥1 verifiable gate (state tag + evidence; NEVER fabricate prestige/acceptance):
  - `[Top Org]` top lab/company · `[Top Researcher]` leading researcher/engineer · `[Community]` strong traction (stars, HF trending, alphaXiv hot/notes) · `[Top Venue]` top-tier conference/journal · `[Adoption]` adopted by popular projects/top companies.
  - *De-risking*: prefer gated sources for negative/boundary findings; tag early preprints `[Pre-gate / Unverified]`.
- **Anti-anchoring**: Survey new problems / stagnation **before reading baseline code**.
- **Triage → Full Read**: Filter with metadata/search first (batch `hf_fs` `operations`: `hf://papers/<id>/paper.md`, `hf://models/trending`, `hf://datasets/<org>/<repo>/README.md`). For every shortlisted item, **read the complete paper & relevant code** — NEVER conclude from abstracts/snippets alone (use `docling` for local formula/figure-heavy PDFs).
- **Provenance & Anti-Echo**: Cite canonical IDs (arXiv/DOI/repo/HF/URL) & gate evidence. Count corroboration by **distinct primary origins** — never treat repeated blog/mirror copies as independent confirmation; keep lone-origin counterexamples prominent. NEVER treat literature metrics as local evidence.

## 3. Execution Flow (`[ROUTE]` → `[SURVEY]` → `[READ & NOTE]` → `[DRAFT & AUDIT]` → `[REPORT]`)
1. **`[ROUTE]`**: Match question to table; for broad surveys, fan out in parallel and cross-link via arXiv IDs.
2. **`[SURVEY]` 2×2 orthogonal survey, negative manifest & de-risking** *(Deep survey)*: Fan out parallel queries across `1A` domain data/representations, `1B` objectives/constraints/eval, `2A` cross-field architectures/FMs, `2B` training/inference/transfer. When fanning out follow-ups/subagents, pass an `already_covered_sources` negative manifest (canonical arXiv/DOI/URL list) so workers skip covered papers & return 1-round delta blind spots/counterexamples. Apply 5-gate filter & tag `Tier 1` (structural) vs `Tier 2` (engineering).
3. **`[READ & NOTE]` Full read + anti-compaction notes**: Read each shortlisted paper & core code in full, logging mechanisms, math/code details, caveats, & gate evidence to `.work/research-search/<topic>/notes.md`.
4. **`[DRAFT & AUDIT]` Segmented draft + re-read** *(Deep survey)*:
   - Edit `.work/research-search/<topic>/draft.md` in **segments**, re-checking `notes.md` & primary sources per segment.
   - Re-read the entire `draft.md`, cross-check thin/inconsistent spots against sources, then finalize. *(Read-only fallback: keep structured per-source notes inline before segmented synthesis.)*
5. **`[REPORT]` Direct inline delivery**: Treat `.work/` as internal scratch — NEVER return a path as the deliverable. Output the **complete finalized report inline** (unless user asks for a file), with provenance, gate tags, negative findings, & external-vs-local attribution.
