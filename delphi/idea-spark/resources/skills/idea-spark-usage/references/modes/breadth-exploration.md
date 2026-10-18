# Breadth Exploration

Use only for rooms with `workflow_mode=breadth_exploration`. Develop several distinct research ideas for one problem, organize them by mechanism, and deliver a portfolio with separate IdeaCard files. Research and source reading are allowed; implementing methods and running experiments are outside this mode.

The organization, ordinal selection and two-level exploration are informed by [AIM: Agentic Idea Management for Automated Research](https://arxiv.org/abs/2609.38445). This is an ideation-only adaptation. AIM's measured gains rely on execution feedback; literature and reviewer judgments cannot establish those gains here.

## Parent decisions

1. **Frame:** state the research question, constraints, existing inputs and finite time/assignment budget. Save a ResearchGoal when useful. Choose several genuinely different initial approaches; do not fill a fixed candidate quota with paraphrases.
2. **Generate:** give [Ideator](../roles/breadth-ideator.md) a focused direction and the relevant files. Each delivery is one IdeaCard. Native assignments can run in parallel; the parent owns actual concurrency and may reuse agents for later work.
3. **Organize:** group the current pool by mechanism, assumption or method. Start with a small number of useful groups; split, merge or rename when new candidates or readings change the structure. Ideas from different parent lineages may belong together. Keep grouping and comparison in an IdeaPortfolio file rather than expanding the checkpoint with full prose. Regroup only when it changes a research decision.
4. **Review:** ask [Reviewer](../roles/breadth-reviewer.md) to independently examine representative candidates and their nearest prior work. Reuse [Reader](../roles/reader.md) for focused source questions. The parent dispatches readers. Review all shortlisted files, but do not require a separate reviewer or reader for every draft or citation.
5. **Compare and select:** order directions and candidates using explicit reasons about mechanism clarity, difference from close work, feasibility and unresolved assumptions. Relative ranks may tie. These are provisional judgments, not predicted experimental rewards. Distinguish documented conflicts from unknowns; agreement and rising ranks are not evidence of performance.
6. **Allocate the next round:** choose both a direction-level and candidate-level action. Exploit a promising direction or explore an underexamined one; within it refine a promising mechanism or try a different uncertain mechanism. Give Ideator one concrete task: refinement, cross-pollination, objection-guided revision or a new direction. For a combination, name the source idea files and explain the interaction. Avoid broadcasting the whole pool to every worker.
7. **Deliver:** have [Portfolio Writer](../roles/portfolio-writer.md) assemble an IdeaPortfolio index linking the selected IdeaCard files. Read and collect the complete files, account for pending native work, then finish through the workflow checkpoint. The parent owns the shortlist and completion decision.

Keep an alternative when it offers a distinct mechanism despite uncertainty. No score automatically accepts a candidate. Material revisions get fresh files and identities; old files remain readable. Use optional `evolves_from`/`cites` links when they help explain a change, without creating a claim-level ledger for every sentence.

## Budget and stopping

Set a finite budget suitable for the question. Two or three rounds and three to five final candidates are examples, not required counts. Stop when the budget is spent, useful directions have been covered, or another round would only rename/rephrase existing mechanisms. Low reviewer confidence alone does not trigger repeated evidence searches or a mandatory revision loop.

A completed portfolio may retain unverified hypotheses, unresolved novelty or feasibility questions, and tentative preferences. If useful output is incomplete when work stops, deliver the available files and a stop reason. Do not invent experimental observations or add an implementation audit/acceptance gate.

## Artifacts and checkpoint

- Use IdeaCard for individual mechanisms, PriorArtEvidence for source reading, MetaReview for reviews and IdeaPortfolio for the evolving direction map and final index.
- Save `phase`, `round_index`, `next_action`, `next_inputs` and `pending_receipts` as needed. `idea_pool_artifact_id` points to the latest collected IdeaPortfolio map; `selected_candidate_artifact_ids` lists collected IdeaCards in this room. Full grouping, ranks, rationale and sources stay in the files. Counters are explicit values, not increments caused by collection retries.
- Complete with `{"status":"completed","final_artifact_id":"<collected IdeaPortfolio id>","selected_candidate_artifact_ids":["<collected IdeaCard id>"]}`. The index and selected card files must exist and be nonempty; at least one selected idea is needed, without enforcing a fixed portfolio size. Confirm `is_terminal=true`. No ResearchProposal or gate is required.
- Stop with `{"status":"stopped","stop_reason":"budget_exhausted"}` and optionally a collected stage-file `final_artifact_id`. Stopping without a final file is allowed. Record which work is missing and preserve usable ideas.

The final index states why candidates differ, why they were selected, which questions remain and how to find each full IdeaCard by its durable absolute path. Cards explain the problem, mechanism, related-work difference, sources, key assumptions and failure conditions. A brief future validation suggestion is allowed, with no implementation or execution. Completion establishes file delivery only.
