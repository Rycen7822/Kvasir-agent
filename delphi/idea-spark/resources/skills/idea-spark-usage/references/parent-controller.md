# Parent Controller Reference (`[PARENT-ONLY]`)

Use when orchestrating an Idea-Spark room. Keep the phase loop advancing via explicit checkpoints, role-stratified reasoning, native host execution, and durable file collection.

Below, `idea-spark` abbreviates `python3 /absolute/plugin/root/delphi/cli.py --state-dir /absolute/project/.kvasir/delphi idea-spark` (see `HOSTS.md`).

## 1. Mode & Ownership

- Create the room with `workflow_mode` (`open_discussion` *(default/legacy)* | `deep_exploration` | `breadth_exploration`) and load ONLY the matching doc: [open-discussion.md](modes/open-discussion.md), [deep-exploration.md](modes/deep-exploration.md), or [breadth-exploration.md](modes/breadth-exploration.md).
- Apply [verification-policy.md](verification-policy.md) for Parsimony, anti-stitching, non-bloating repair, and high-stakes review/audit.
- Native host owns launches, model/thinking controls, follow-ups, waits, and cancellation; parent owns scientific decisions, checkpoints, and collection.

## 1.5 Role-Stratified Reasoning Effort (Do NOT Lock One Tier Across All Roles)

Match reasoning effort to the role's cognitive job instead of running every worker at one uniform tier:

| Stage / Role | Target Tier | Rationale |
| --- | --- | --- |
| `Reader`, `PortfolioWriter` | **`low`–`medium`** | Faithful compression, source extraction, and assembly; heavy CoT adds latency and speculation. |
| `BreadthIdeator` / `Innovator` (Stage-1 `IdeaCard`) | **Dual-track mix**: Track B (blind / cross-domain leap / Bit-Flip) = **`medium`** *(or `low`)*; Track A (subtractive lineage + Naive-Baseline audit) = **`high`** | Track B `medium` preserves taste entropy and avoids long-CoT bridge/synthesis collapse; Track A `high` catches hidden naive-baseline flaws under the strict ≤ 500-word, 0-display-equation card cap. |
| `GapFinder`, `BreadthReviewer`, Stage-1 `Reviewer`, `open_discussion` `r1` reviewers | **`high`** | Strong structural screening & single-primitive collision checks without `xhigh` 10× cost or nitpicking. |
| `deep_exploration` Stage-2 (`ProposalWriter` critical derivations, `ProposalAuditor`), `ObjectionValidator`, `FeedbackAuditor`, `open_discussion` terminal gates (`r3`/`r4`) | **`xhigh`** *(degrade to `high` if model/host lacks `xhigh`)* | Reserve maximum reasoning for locked-mechanism formalization, `impossibility` checks, and high-stakes rejection/handoff gates. |

- **Host mapping**:
  - **Pi / `subagent-pi` MCP (`pi_spawn_agent`)**: Pass `thinking` explicitly per worker according to the table above (degrade `xhigh` → `high` if the selected model rejects `xhigh`).
  - **Hosts without per-call `thinking` (e.g., native Antigravity `invoke_subagent`)**: Map light roles (`Reader`/`PortfolioWriter`) vs. heavy audit/deep roles via role-appropriate `Model` selection/inheritance when helpful, and enforce the Stage-1 concise math-free `IdeaCard` cap strictly.
- **Open-loop vs. closed-loop coupling boundary**: Keep lowered effort strictly on open-loop roles (`Track B` blind ideators discarded in single-pass cuts, `Reader`, `PortfolioWriter`). Never downgrade closed-loop gating/verification roles (`BreadthReviewer`, `Reviewer`, `Ponder-Forge` workers, `research-cycle` roles, `Gestalt-Work` workers/referees), where upstream misses shift rework onto higher-tier stages.
- **Model-family diversity**: In `breadth_exploration` Stage-1, when the host exposes multiple model families, prefer flat parallel blind writing across distinct families before cross-visibility.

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
3. `[HOST]` **Launch & wait**: Pass the worker its complete role instructions, exact input paths (NEVER dump 20–30 paper summaries into an Ideator), target reasoning tier per Section 1.5, isolated `.work/delphi/<artifact_id>/` scratch directory, and absolute `file_path`. Use finite waits and record observed launch failures. File presence alone NEVER proves worker completion.
4. `[FILE]` **Recover write failures first**: If a finished worker failed to write `file_path`, save its full native reply body to `file_path` BEFORE collecting or considering another assignment.
5. `[CLI / TOOL]` **Collect receipts**: Register completed deliveries after observed native completion/cancellation (per-receipt isolated; one failed receipt never discards another worker's delivery). For `IdeaCard` deliveries, inspect advisory `bloat_metrics` in the `collect` output to spot word-count or equation inflation immediately:
   ```sh
   idea-spark files collect /absolute/receipt-a.json /absolute/receipt-b.json
   ```
6. `[DECIDE]` **Inspect & update**: Read complete files, optionally call `idea_spark_artifact_link` (`evolves_from`, `cites`, `critiques`, `validates`, `audits`, `aliases`), `idea_spark_message_post`, `idea_spark_need_create`, or `idea_spark_need_update` when useful (do not claim-split every sentence), update `workflow checkpoint` (including `coverage_complete`, `termination_reason`, and `audit_blocked_artifact_ids` when applicable), and continue or finish.

## 2.5 Priority Order, Scoped On-Demand Audit & Audited Early-Stop

- **Scheduling priority (when audit stages are active)**: Drain downstream verification before spawning more work — **`FeedbackAudit` (0) > `ObjectionValidation` (1) > Audited Deduplication (`aliases`) (2) > New Proposals / Ideation (3)**.
- **Scoped on-demand 3-stage audit trigger**:
  - Run `ObjectionValidator` → `FeedbackAuditor` (`xhigh`) on **high-stakes `open_discussion` blocking gates**, **`deep_exploration` `reject` / core-mechanism revisions / Step 6.5 `ProposalAudit`**, or an explicit parent escalation on a disputed shortlisted card.
  - **Do NOT run 3-stage `MetaReview → ObjectionValidator → FeedbackAuditor → revise` loops by default in `breadth_exploration`**: breadth screening uses pre-review neutralization → single-pass independent screening → swap-consistent pairwise (`A↔B`) bottom-50% discard → at most 1 bounded subtractive polish.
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
