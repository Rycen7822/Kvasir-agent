# Parent Controller Reference (`[PARENT-ONLY]`)

Use when orchestrating an Idea-Spark room. Keep the phase loop advancing via explicit checkpoints, native host execution, and durable file collection.

Below, `idea-spark` abbreviates `python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark` (see `HOSTS.md`).

## 1. Mode & Ownership

- Create the room with `workflow_mode` (`open_discussion` *(default/legacy)* | `deep_exploration` | `breadth_exploration`) and load ONLY the matching doc: [open-discussion.md](modes/open-discussion.md), [deep-exploration.md](modes/deep-exploration.md), or [breadth-exploration.md](modes/breadth-exploration.md).
- For high-stakes criticism, rejection, or proposal verification, apply [verification-policy.md](verification-policy.md).
- Native host owns launches, follow-ups, waits, and cancellation; parent owns scientific decisions, checkpoints, and collection.

## 2. Parent Phase Loop

1. `[CLI / TOOL]` **Prepare delivery**: Allocate a fresh delivery per assignment with exact `phase`, `round_id` (deep mode uses `C1`/`C2`), and primary `artifact_type`:
   ```sh
   idea-spark files prepare --room-id ROOM --agent-id prior-art-r1 --role PriorArtBreaker \
     --round-id r1 --phase review --type PriorArtEvidence --title "Prior art review"
   ```
2. `[CLI / TOOL]` **Checkpoint before launch**: Record `phase`, `pending_receipts`, `next_action`, relevant artifact IDs, and explicit numeric counters (retries never auto-increment counters):
   ```sh
   idea-spark workflow checkpoint --room-id ROOM --json-file .work/checkpoint.json
   ```
3. `[HOST]` **Launch & wait**: Pass the worker its complete role instructions, exact input paths, isolated `.work/delphi/<artifact_id>/` scratch directory, and absolute `file_path`. Use finite waits and record observed launch failures. File presence alone NEVER proves worker completion.
4. `[FILE]` **Recover write failures first**: If a finished worker failed to write `file_path`, save its full native reply body to `file_path` BEFORE collecting or considering another assignment.
5. `[CLI / TOOL]` **Collect receipts**: Register completed deliveries after observed native completion/cancellation (per-receipt isolated; one failed receipt never discards another worker's delivery):
   ```sh
   idea-spark files collect /absolute/receipt-a.json /absolute/receipt-b.json
   ```
6. `[DECIDE]` **Inspect & update**: Read complete files, optionally call `idea_spark_artifact_link` (`evolves_from`, `cites`, `critiques`, `validates`, `audits`, `aliases`), `idea_spark_message_post`, `idea_spark_need_create`, or `idea_spark_need_update` when useful (do not claim-split every sentence), update `workflow checkpoint` (including `coverage_complete`, `termination_reason`, and `audit_blocked_artifact_ids` when applicable), and continue or finish.

## 2.5 Priority Order, On-Demand Audit & Audited Early-Stop

- **Scheduling priority**: Drain downstream verification before spawning more open-ended proposals — **`FeedbackAudit` (0) > `ObjectionValidation` (1) > Audited Deduplication (`aliases`) (2) > New Proposals / Ideation (3)**.
- **On-demand verification trigger**: Do NOT run full 3-stage audit on every rough draft. Dispatch [Objection Validator](roles/objection-validator.md) → [Feedback Auditor](roles/feedback-auditor.md) before: (a) rejecting/abandoning a candidate route or eliminating a shortlisted breadth card, (b) a core-mechanism/scope revision, (c) Step 6.5 [Proposal Auditor](roles/proposal-auditor.md) before `deep_exploration` completion, or (d) blocking objections driving an `open_discussion` gate.
- **Release & blocking rule**: Forward ONLY feedback texts approved verbatim by `FeedbackAuditor` (withheld optional `repair_suggestion` does not block an approved `diagnosis`; a withheld `diagnosis` or disputed audit blocks the bundle → record in `audit_blocked_artifact_ids`).
- **Audited early-stop**: Once a `route_obstruction` passes both `ObjectionValidation` and `FeedbackAudit` (`route_rejection_upheld=true`), parent may cancel/skip remaining lower-priority checks on that candidate and record `coverage_complete: false` with `termination_reason: "audited_rejection"`. Unfinished searches, worker failures, or `audit_blocked_artifact_ids` NEVER authorize a clean `accepted` gate or clean `READY_FOR_HUMAN` handoff.

## 3. Recovery & Edge-Case Rules

- **Collection failed**: Retry `files collect` with the **same** receipt path — preserves `artifact_id` and existing review status.
- **Checkpoint failed after collect**: Read the registered artifact and retry the explicit checkpoint — do NOT rerun research or double-increment `revision_count`.
- **Both file and reply unusable**: Retry a critical role AT MOST ONCE with a sharper brief if budget remains; otherwise record missing work and pick a bounded next action.
- **Revisions & independence**: Revisions ALWAYS get a fresh file + artifact ID (never overwrite prior deliveries). Identical prose from independent reviewers stays separate.
- **Wait semantics**: Native host wait observes running worker processes; ledger `idea_spark_round_wait` observes ledger arrivals ONLY.

## 4. Terminal Completion Contracts

| Mode | Terminal Action / Payload | Required Post-Check |
| --- | --- | --- |
| `open_discussion` | `idea_spark_gate_record` with `"close_room": true` (or `ka_delphi(action="finish")`) | Confirm `has_terminal_gate` is `true`. |
| `deep_exploration` | Checkpoint `{"status":"completed","final_artifact_id":"<ResearchProposal id>"}` OR `{"status":"stopped","stop_reason":"...","final_artifact_id":"<optional stage MetaReview>"}` | Wait/cancel pending host workers first; confirm `is_terminal` is `true`. Does NOT assert experiments succeeded. |
| `breadth_exploration` | Checkpoint `{"status":"completed","final_artifact_id":"<IdeaPortfolio id>","selected_candidate_artifact_ids":["<IdeaCard id>"]}` OR `{"status":"stopped","stop_reason":"..."}` | Ideas only (no experiments or gate required); confirm `is_terminal` is `true`. Optional resume fields: `idea_pool_artifact_id`, `round_index`. |

For a researcher-facing deliverable (distinct from raw `idea_spark_room_export`), load [handoff-report.md](handoff-report.md).
