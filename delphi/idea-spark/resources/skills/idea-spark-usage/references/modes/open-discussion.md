# Mode: Open Discussion (`workflow_mode: "open_discussion"`)

Review an existing research idea through independent criticism, rebuttal, re-review, and a parent-recorded terminal gate.

## Round Flow (`r0` → `r4` → `handoff`)

- **`r0 / seed`**: Save `ResearchGoal`, `IdeaCard`, and `EvaluationRubric`; save checkpoint.
- **`r1 / review`**: Dispatch relevant independent reviewers (`PriorArtBreaker`, `FeasibilityBreaker`, `SkepticalAC`, `ExperimentPlanner`), collect complete files, and save checkpoint. *(Independent reports stay distinct even when they agree.)*
- **`r2 / rebuttal`**: Dispatch `AuthorAdvocate` and any needed repair role (`SchemaSurgeon`, `BaselineRepair`) to answer specific objections with `Rebuttal`, `RevisionPlan`, `ExperimentPlan`, or baseline repairs citing input paths/IDs; collect and save checkpoint.
- **`r3 / re-review`**: Reviewers inspect revised files, state resolved vs. unresolved issues, and deliver `MetaReview` or `ScoreCard`. Persist important outstanding `OpenNeed` entries when useful; save checkpoint.
- **`r4 / gate`**: `Gatekeeper` delivers its proposed decision in its file. Parent reviews and calls `idea_spark_gate_record` (CLI requires `"close_room": true`; `ka_delphi` sets it automatically and does not accept `close_room` in the finish JSON). Verify `has_terminal_gate` is `true`.
- **`final / handoff`**: Export the ledger and write a standalone handoff report when requested.

## Hard Invariants

- `r1`, `r2`, and `r3` are progress checkpoints ONLY — a message, child summary, or parent synthesis NEVER closes the room.
- Use finite waits and the parent's file recovery policy. If the review budget is exhausted, record a truthful `decision: "needs_more_evidence"` gate instead of looping indefinitely.
- On user stop/interruption, report the interruption as observed; resume later from the room checkpoint.
- The parent alone owns the gate decision and its rationale.
