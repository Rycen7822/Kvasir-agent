---
name: research-search
description: >-
  Search papers, benchmarks, implementations, models, datasets, and research
  notes across alphaXiv, Hugging Face Hub, and Papers with Code using Kvasir's
  read-only research discovery MCP servers.
---

# Research Search

Use Kvasir's three read-only discovery MCP servers (via `call_mcp_tool`) to gather papers, code, benchmarks, models, datasets, and researcher context. Read the target tool's schema file under `<appDataDir>/mcp/<serverName>/<toolName>.json` before its first call in a session.

## Choose a source

| Source (`ServerName`) | Best for | Key tools |
| --- | --- | --- |
| `kvasir-agent_alphaxiv` | Paper discovery, full paper text, targeted PDF Q&A, linked GitHub repo files, researchers, notes/feeds | `discover_papers`, `get_paper_content`, `answer_pdf_queries`, `read_files_from_github_repository`, `find_researchers`, `get_researcher_papers`, `get_paper_notes`, `get_hot_feed` |
| `kvasir-agent_paperswithcode` | Benchmarks, SOTA evaluations, tasks, methods, paper lineage, conferences, frameworks | `search_papers`, `get_paper_info`, `get_paper_evaluations`, `read_paper`, `get_related_papers`, `get_paper_lineage`, `get_task`, `get_method`, `get_benchmark` |
| `kvasir-agent_huggingface` | Models, datasets, Spaces, daily/trending papers, repo files & cards (`hf://` URIs) | `hf_fs` (`search`, `ls`, `find`, `stat`, `cat`, `attach`), `hf_whoami` |

## Search workflow

1. **Match source to question**:
   - Paper deep-dive / PDF questions / repo code inspection → `kvasir-agent_alphaxiv`.
   - Benchmarks, leaderboard numbers, methods, or task taxonomy → `kvasir-agent_paperswithcode`.
   - Open weights, datasets, model cards, or daily Hugging Face papers → `kvasir-agent_huggingface` (`hf_fs`).
   - Broad literature survey → fan out parallel read-only queries across the relevant servers, then cross-check paper IDs (arXiv IDs link papers, models, datasets, and evaluations across all three).
2. **Keep reads bounded**:
   - Start with search/metadata (`discover_papers`, `search_papers`, `hf_fs` `search`/`ls`), then fetch full text (`get_paper_content`, `answer_pdf_queries`, `hf_fs` `cat`) only for the shortlisted papers or files.
   - For `hf_fs`, batch related `operations` in a single call and use canonical `hf://` URIs (e.g., `hf://papers/<arxiv_id>/paper.md`, `hf://models/trending`, `hf://datasets/<org>/<repo>/README.md`).
3. **Report with provenance**:
   - Cite exact paper titles, arXiv IDs, repo/model/dataset identifiers, and URLs.
   - Keep external metrics and claims clearly attributed to their source; do not treat literature numbers as locally verified project evidence.
