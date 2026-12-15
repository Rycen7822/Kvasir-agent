---
name: research-search
description: >-
  Search papers, benchmarks, implementations, models, datasets, and research
  notes across alphaXiv, Hugging Face Hub, and Papers with Code using Kvasir's
  read-only research discovery MCP servers.
---

# Research Search

## 1. Routing, Search Modes & Sources
- **Use** Kvasir's three read-only discovery MCP servers (`alphaxiv`, `paperswithcode`, `huggingface`) for papers, code, benchmarks, models, datasets, and researcher context. On Pi, discover deferred tools via `tool_search` or `codemode` before calling them.
- **Choose search mode**:
  - **Targeted lookup** *(known paper, benchmark, repo, or model)*: query ONLY the single matched server below (skip the 2×2 survey).
  - **New problem / escaping stagnation** *(open direction search or stuck local optimum)*: run the **2×2 orthogonal survey** (Sec 3 Step 2) across servers **before** reading the baseline codebase.

| Source | Best For | Key Tools |
| --- | --- | --- |
| `alphaxiv` | Paper discovery, full paper text, targeted PDF Q&A, linked GitHub repo files, researchers, notes/feeds | `discover_papers`, `get_paper_content`, `answer_pdf_queries`, `read_files_from_github_repository`, `find_researchers`, `get_researcher_papers`, `get_paper_notes`, `get_hot_feed` |
| `paperswithcode` | Benchmarks, SOTA evaluations, tasks, methods, paper lineage, conferences, frameworks | `search_papers`, `get_paper_info`, `get_paper_evaluations`, `read_paper`, `get_related_papers`, `get_paper_lineage`, `get_task`, `get_method`, `get_benchmark` |
| `huggingface` | Models, datasets, Spaces, daily/trending papers, repo files & cards (`hf://` URIs) | `hf_fs` (`search`, `ls`, `find`, `stat`, `cat`, `attach`), `hf_whoami` |

## 2. Hard Invariants
- **Anti-anchoring**: For new research problems or escaping local stagnation, survey the problem **before anchoring on the baseline codebase**.
- **Bounded reads**: Always start with search/metadata (`discover_papers`, `search_papers`, `hf_fs` `search`/`ls`); fetch full text (`get_paper_content`, `answer_pdf_queries`, `hf_fs` `cat`) ONLY for shortlisted papers or files. Batch related `hf_fs` `operations` in a single call using canonical `hf://` URIs (e.g., `hf://papers/<arxiv_id>/paper.md`, `hf://models/trending`, `hf://datasets/<org>/<repo>/README.md`).
- **Provenance & epistemic boundary**: Cite exact paper titles, arXiv IDs, repo/model/dataset identifiers, and URLs. Keep external metrics and claims attributed to their source — NEVER treat literature numbers as locally verified project evidence.

## 3. Execution Flow (`[ROUTE]` → `[SURVEY]` → `[READ]` → `[REPORT]`)
1. **`[ROUTE]` Match source to question**:
   - Paper deep-dive / PDF Q&A / linked repo code inspection → `alphaxiv`.
   - Benchmarks, leaderboard numbers, methods, or task taxonomy → `paperswithcode`.
   - Open weights, datasets, model cards, or daily Hugging Face papers → `huggingface` (`hf_fs`).
   - Broad literature survey → fan out parallel read-only queries across the relevant servers, then cross-check paper IDs (arXiv IDs link papers, models, datasets, and evaluations across all three).
2. **`[SURVEY]` 2×2 orthogonal survey & de-risking** *(for new research problems or escaping local stagnation)*:
   - Fan out parallel read-only queries across four orthogonal axes before reading the baseline codebase:
     - `1A` Domain data & structural/architectural representations
     - `1B` Domain objectives, physical/task constraints, & evaluation paradigms
     - `2A` Cross-field AI/ML architectures & foundation models
     - `2B` Cross-field AI/ML training, inference, & transfer paradigms
   - **De-risking**: collect conflicting, negative, or boundary-condition findings alongside supporting papers, and tag candidate directions as `Tier 1` (structural/domain mechanism) vs `Tier 2` (well-supported engineering tweak).
3. **`[READ]` Bounded deep-read**: Narrow from metadata hits to shortlisted papers/files, then pull full text, targeted PDF Q&A, or repo files.
4. **`[REPORT]` Provenance handoff**: Deliver cited titles, arXiv IDs, repo/model/dataset identifiers, URLs, negative/conflicting findings, and clear external-vs-local attribution.
