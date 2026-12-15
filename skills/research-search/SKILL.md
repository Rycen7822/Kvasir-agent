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
- **Provenance**: Cite titles, arXiv IDs, repo/model/dataset IDs, URLs, and gate evidence. NEVER treat literature metrics as local evidence.

## 3. Execution Flow (`[ROUTE]` → `[SURVEY]` → `[READ & NOTE]` → `[DRAFT & AUDIT]` → `[REPORT]`)
1. **`[ROUTE]`**: Match question to table; for broad surveys, fan out in parallel and cross-link via arXiv IDs.
2. **`[SURVEY]` 2×2 orthogonal survey & de-risking** *(Deep survey)*: Fan out parallel queries across `1A` domain data & structural representations, `1B` domain objectives/constraints/evaluation, `2A` cross-field AI/ML architectures & foundation models, `2B` cross-field training/inference/transfer paradigms. Apply the 5-gate filter, collect conflicting/negative boundary findings, and tag `Tier 1` (structural mechanism) vs `Tier 2` (engineering tweak).
3. **`[READ & NOTE]` Full read + anti-compaction notes**: Read each shortlisted paper and core code file in full, continuously logging key mechanisms, math/code details, caveats, and gate evidence to `.work/research-search/<topic>/notes.md` to survive compaction.
4. **`[DRAFT & AUDIT]` Segmented draft + full re-read** *(Deep survey)*:
   - Edit `.work/research-search/<topic>/draft.md` in **segments** (section by section), re-checking `notes.md` and source papers/code per segment instead of one-shot output.
   - Re-read the **entire `draft.md`** when finished, cross-check original docs/code if anything looks thin/inconsistent, and apply final edits.
   - *(Read-only agent/critic fallback: keep structured per-source notes inline before segmented synthesis and self-audit.)*
5. **`[REPORT]` Direct inline delivery**: Treat `.work/` strictly as internal scratch — NEVER return a file path as the deliverable. Output the **complete finalized report directly in your reply** (unless user explicitly requests a file), with provenance, gate tags, negative findings, and external-vs-local attribution.
