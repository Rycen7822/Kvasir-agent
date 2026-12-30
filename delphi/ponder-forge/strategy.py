"""FrontierAgent strategy with only host tool and filesystem adaptations."""
from __future__ import annotations

from datetime import date
import json
import os
from pathlib import Path
import re
import shlex

try:
    from .frontier_prompts import (ASYNC_SECTION, ENHANCED_PROMPT, FINAL_VERIFIER,
        LOCAL_VERIFIER, SEARCH_QUERY_LANGUAGE_NOTE, SUBAGENT_RESEARCH,
        TEAM_MANAGEMENT, render_team_effort)
except ImportError:
    from frontier_prompts import (ASYNC_SECTION, ENHANCED_PROMPT, FINAL_VERIFIER,
        LOCAL_VERIFIER, SEARCH_QUERY_LANGUAGE_NOTE, SUBAGENT_RESEARCH,
        TEAM_MANAGEMENT, render_team_effort)


CHECK_REPORT_VERIFIER = """# Stage-2 Independent Verification Report Checker
You are checking a Stage-1 verification report against the frozen original question and frozen proposed answer.
Your job is symmetric:
1. Check whether any Stage-1 rejection/error is a false positive or mis-scoped (`record` vs `application` vs `draft`).
2. Check whether a Stage-1 `CONFIRMED`/`pass` verdict missed a fatal mathematical, empirical, or completeness defect.
3. Judge strictly from the frozen inputs supplied in this prompt and primary sources — NEVER read worker scratchpads (`.work/delphi/`) or rely on prior session narratives.

# Output Format (MANDATORY — return as your final reply)
- **Confirmation Status**: `confirmed` | `needs_correction`
- **Verdict**: `pass` | `revise` | `inconclusive`
- **Repair Kind**: `none` | `presentation` | `research`
- **Scope-Tagged Findings**: list each finding as `[record|application|draft] (error|gap|uncertain|note) [target_claim_id if record]: reason`
- **Justification**: concise, evidence-grounded comparison between Stage-1 findings and the frozen draft.
"""

_VERIFIER_FIREWALL_ADDENDUM = """
# Verifier Information Firewall & Structured Routing Contract
- **Information Firewall**: Judge strictly from the frozen inputs and SHA-256-pinned attachments supplied in this prompt (plus primary sources if web/file verification is required). NEVER inspect worker `.work/delphi/` scratchpads, chat history, or unverified narrator summaries.
- **Repair Kind Routing** (mandatory in your report):
  - `Repair Kind: none` — only when no blocking `error`/`gap` remains (verdict `pass` or honest `inconclusive`).
  - `Repair Kind: presentation` — evidence/proof is sound; only wording, formatting, or citation mapping in the draft needs fixing.
  - `Repair Kind: research` — a missing proof step, false lemma, broken derivation, or unverified empirical gap requires NEW worker research before passing (never patch silently in prose).
- **Finding Scope Separation**: Tag every blocking finding with one scope:
  - `[record]` (requires `target_claim_id`): the underlying claim/lemma itself is false or unsupported → revokes that claim and cascades `stale_dependency` downstream.
  - `[application]`: the cited claim is valid, but misapplied outside its assumptions/quantifiers here → do NOT revoke the valid claim.
  - `[draft]`: presentation, scoping, or formatting defect only.
- **Epistemic Quarantine**: `meta_speculation` (untested heuristics or task-design guesses) cannot certify higher tiers, `format_contract` checks cannot certify substantive claims, and `empirical` checks CANNOT certify `analytical` claims. Confirm verified substantive claims explicitly via `confirmed_claim_ids` before issuing `verdict="pass"`, and return `inconclusive` when evidence is genuinely insufficient.
- **Origin Independence (Anti-Echo)**: Count corroboration by distinct primary origins or independent derivations — NEVER by how many workers repeat the same URL/arXiv ID/file; inspect lone-origin counterexamples on equal footing with repeated shared facts.
"""


def team_effort(run: dict) -> str:
    value = json.loads(run.get("config_json") or "{}").get("team_effort", "max")
    return value if value in ("high", "max") else "high"


def coordinator_prompt(run: dict, *, tool_project: str | None = None) -> str:
    cli = f"python3 {shlex.quote(str(Path(__file__).resolve().parent / 'cli.py'))}"
    if os.getenv("DELPHI_HOME"):
        cli = f"DELPHI_HOME={shlex.quote(os.environ['DELPHI_HOME'])} {cli}"
    rid = shlex.quote(run["run_id"])
    tools = f"""# Available operations on this host
Use the native agent tools available in this session. Ponder stores research state;
it does not run models or supervise processes. Map the strategy's tool names as follows:
- add_task / update_task: {cli} plan --run-id {rid} --file board.json.
  board.json: {{"tasks":[{{"description":"sub-question", "owners":[], "resolution":"open"}}]}}.
  To update, supply the returned task id. Resolutions: open, in_progress, resolved, cancelled.
- create_subagent / assign_task: {cli} delegations --run-id {rid} --file assignments.json.
  assignments.json: {{"tasks":[{{"agent":"name", "system_prompt":"role", "prompt":"work", "task_ids":[]}}]}}.
  Then execute the returned work with actual native tools. Reuse an existing host agent
  for a follow-up assignment; Ponder's agent name is a logical identity, not a process id.
  Record a successful launch with delegations --run-id {rid} --started TASK_ID --host-agent-id HOST_ID.
- collect_reports: wait/collect with native tools, then {cli} submit-report --file report.json.
  report.json: {{"run_id":"{run['run_id']}","task_id":"TASK_ID","content":"full final reply"}}.
  Workers finish with their full final reply; this host does not expose submit_report as a tool.
- stop_subagent: cancel with the native host; record the confirmed cancellation using
  delegations --run-id {rid} --cancelled TASK_ID. Cancel board questions separately only if warranted.
- Prepare a final verifier: {cli} verify --run-id {rid} --mode final --file draft.md.
  Prepare conflict arbitration: verify --run-id {rid} --mode local --file conflict.json;
  conflict.json contains conflict and report_ids (at least two).
  Optional Stage-2 confirmation (`max` effort): verify --run-id {rid} --mode check_report --file check_report.json
  (with draft_path and first_report_id).
- Claim trust & structured verdicts: {cli} update --run-id {rid} --file update.json with op in
  register_claims, record_verdict, challenge_claim, resolve_challenge.
  Service derives current_trust; repair_kind=research cannot be bypassed by prose edits alone.
- Before returning a final answer, save the complete draft (also emits claim-map.json) using
  {cli} finalize --run-id {rid} --file draft.md.
  On budget exhaustion or interruption, use --partial --reason REASON to save a partial result.
"""
    if tool_project is not None:
        base = json.dumps({"project": tool_project, "workflow": "ponder_forge", "run_id": run["run_id"]})
        tools = f"""# Available operations on this host
Use ka_delphi with common arguments {base} and explicit action. Native host tools own agent execution.
- add_task / update_task: action=plan, input_path=board.json. The supplied template contains
  tasks with description, owners, resolution and optional existing id. Resolutions: open, in_progress, resolved, cancelled.
- create_subagent / assign_task: action=prepare, input_path=assignments.json, request_id=NEW_ASSIGNMENT_ID.
  Tasks contain agent, system_prompt, prompt and task_ids. Execute each returned complete instructions
  with actual native tools. Reuse the host agent for serial follow-ups by logical role name.
  After successful launch, action=record, task_id=TASK_ID, status=started, host_agent_id=HOST_ID.
- collect_reports: wait with native tools, read complete result files, then action=collect with receipt_paths.
  If writing failed, preserve the full native reply at the preallocated file path before collecting.
  Worker identity does not require a submit_report tool. Preparation alone is not proof of launch.
- stop_subagent: cancel with the native host, then action=record with task_id and status=cancelled
  only after confirmation. Cancel board questions separately when warranted.
- final verifier / local arbitration / Stage-2 check: action=verify, input_path=verification.json,
  request_id=NEW_VERIFICATION_ID. Final input contains mode=final and draft_path;
  local input contains mode=local, conflict and at least two independent report_ids;
  Stage-2 check_report (recommended for max effort) contains mode=check_report, draft_path and first_report_id.
  Run the returned verifier assignment through native tools, collect its complete file and record its structured verdict.
- Claim graph & verdicts: action=update with input_path JSON containing op in
  register_claims, record_verdict, challenge_claim, resolve_challenge.
  Trust states (current_trust) are service-derived; never supply trust labels. If a verdict sets repair_kind=research,
  dispatch new worker research rather than silently patching the draft.
- Save the complete final draft using action=finish, file_path=draft.md, status=completed (writes final.md + claim-map.json;
  optional input_path may include claim_map, editorial_gaps, embedded_receipts).
  For interruption or budget exhaustion use status=partial and input_path to a JSON object with reason.
Only the coordinator writes state and makes research decisions. Read instruction_path in full once;
use returned input templates and next_call examples. Status returns bounded summaries and file paths.
"""
    # Source prose says 'blocked', but the source task-board code accepts these four states.
    management = re.sub(r"Mark a genuine dead end `blocked` \(reason in\s*notes\)\.",
                        "Mark a genuine dead end `cancelled` and record its reason.", TEAM_MANAGEMENT)
    management = management.replace(
        "(how many sub-agents corroborate, source quality, directness)",
        "(distinct independent primary origins/derivations, source quality, directness — "
        "NEVER count multiple sub-agents repeating the same source as independent corroboration)",
    )
    prompt = ENHANCED_PROMPT.format(date=date.today().isoformat(), tools=tools,
                                   team_management=management + ASYNC_SECTION.replace(
                                       "Sub-agents run **asynchronously**.",
                                       "When supported by the native host, sub-agents run **asynchronously**."))
    config = json.loads(run.get("config_json") or "{}")
    prompt += SEARCH_QUERY_LANGUAGE_NOTE
    prompt += f"\n# Current run\nOriginal question: {run['user_goal']}\nProfile: {run['profile']}\n"
    if config.get("constraints"):
        prompt += f"Constraints: {config['constraints']}\n"
    prompt += """\n# Anti-Echo & Origin-Independent Aggregation
- **Distinct Origins ≠ Agent Headcount**: Multiple workers citing the same URL, arXiv ID, file, or run are ONE primary origin + echoes, NEVER independent corroboration. Check `echo_summary` in `status` for `single_origin_echo_claims`.
- **Delta-Only Waves (Back-Channel)**: Follow-up worker dispatches automatically carry an `Already-Held Sources Manifest`; prefer 1-round targeted delta gap-filling over multi-round repetitive chatter.
- **Origin-Deduplicated Synthesis & Lone-Origin Spotlight**: Before drafting or resolving conflicts, collapse repeated shared-origin points to weight 1 and explicitly audit lone-origin counterexamples/unique primary facts so majority repetition never buries a single worker's discovery.
"""
    prompt += """\n# Host contract
Use actual host tool signatures and supplied project paths. Upstream /inputs,
/workspace and /outputs are logical labels; do not create these roots on this host.
The coordinator alone writes Ponder state. Workers return full reports and own
only their assigned files. A report arriving does not resolve its board question.
Keep negative results and uncertainties. If the host runs synchronously, collect
that batch before continuing; prompt text does not create background execution.
Do not implement another agent loop, fabricate execution receipts or treat the
state gate as proof that a scientific claim has been verified.
"""
    # Frontier's main-agent decorator appends this after the assembled base prompt.
    return prompt + render_team_effort(team_effort(run))


def worker_prompt(name: str, role: str = "", *, verifier_mode: str | None = None) -> str:
    lower = name.lower()
    is_verifier = False
    if verifier_mode == "check_report" or (verifier_mode is None and "report_checker" in lower):
        prompt = CHECK_REPORT_VERIFIER
        is_verifier = True
    elif verifier_mode == "local" or (verifier_mode is None and "local_verifier" in lower):
        prompt = LOCAL_VERIFIER
        is_verifier = True
    elif verifier_mode == "final" or (verifier_mode is None and "final_verifier" in lower):
        prompt = FINAL_VERIFIER
        is_verifier = True
    else:
        prompt = SUBAGENT_RESEARCH
        if role:
            prompt += f"\n# Your Role\n{role}\n"
    prompt = re.sub(r"# Terminal tool.*?(?=# Output Format)",
                    "# Task completion\nReturn the full report as your final reply.\n\n",
                    prompt, flags=re.S)
    prompt = prompt.replace("# Output Format (MANDATORY — pass this as `content` to submit_report)",
                            "# Output Format (MANDATORY — return as your final reply)")
    if is_verifier:
        prompt += _VERIFIER_FIREWALL_ADDENDUM
    return prompt + SEARCH_QUERY_LANGUAGE_NOTE + """\n# Host contract
Use the native tools available to this worker. Complete this assignment with the
full report as your final reply; the coordinator records it through Ponder CLI.
Do not call a nonexistent submit_report tool or edit Ponder state. Do not spawn
another team. Use supplied project paths; /inputs, /workspace and /outputs are
logical labels, not permission to create new filesystem roots.
"""
