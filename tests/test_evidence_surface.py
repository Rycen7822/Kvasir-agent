"""Public protocol, packaging and manual-only entrypoint regression checks."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from kvasir_agent.api import call_tool, tools_list_payload
from kvasir_agent.services.evidence_contracts import CONTRACTS

ROOT = Path(__file__).resolve().parents[1]


def test_active_skills_and_manual_is_outside_discovery():
    manifest = json.loads((ROOT / "package.json").read_text())
    skill_root = manifest["pi"]["skills"][0]
    active = sorted((ROOT / skill_root).rglob("SKILL.md"))
    assert {path.parent.name for path in active} == {
        "kvasir-agent", "research-cycle", "research-search", "docling", "paper-draw", "delphi-idea-spark", "delphi-ponder-forge", "delphi-gestalt-work"}
    assert "disable-model-invocation: true" in (ROOT / skill_root / "paper-draw" / "SKILL.md").read_text()
    manual = ROOT / "manual/init/SKILL.md"
    assert manual.is_file() and not manual.is_relative_to(ROOT / skill_root)
    surface = json.dumps(manifest) + "".join(path.read_text() for path in active) + json.dumps(tools_list_payload())
    for forbidden in ["ka_project_init", "manual/init", "ka_admin", "kvasir-agent-manual-init", "allow_implicit_invocation"]:
        assert forbidden not in surface
    assert '"manual" = "manual"' in (ROOT / "pyproject.toml").read_text()
    assert all(len(path.read_text()) < 4500 for path in active)
    for path in active:
        for target in re.findall(r"\]\(([^)]+)\)", path.read_text()):
            if not target.startswith(("http://", "https://", "file://", "customization://", "#")):
                resolved = (path.parent / target).resolve()
                assert resolved.is_file() and resolved.is_relative_to(ROOT), f"Broken skill link {target} in {path}"


def test_versioned_file_schemas_and_examples_match():
    for kind, schema in CONTRACTS.items():
        published = json.loads((ROOT / f"docs/specs/{kind}.schema.json").read_text())
        published.pop("$schema")
        assert published == schema
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema).validate(json.loads((ROOT / f"docs/specs/{kind}.example.json").read_text()))
    for kind in ["run", "check"]:
        Draft202012Validator(CONTRACTS[kind]).validate(json.loads((ROOT / f"docs/specs/{kind}-v2.example.json").read_text()))
    for branch in CONTRACTS["research"]["oneOf"]:
        kind = branch["properties"]["kind"]["const"]
        published = json.loads((ROOT / f"docs/specs/research-{kind}.schema.json").read_text())
        published.pop("$schema")
        assert published == branch


def test_manual_init_from_arbitrary_cwd_writes_no_prompt_files(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    for cmd in [[sys.executable, str(ROOT / "scripts/ka_admin.py"), "init", "--project", str(project)],
                ["bash", str(ROOT / "scripts/init_project.sh"), str(project)]]:
        proc = subprocess.run(cmd, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=10)
        assert proc.returncode == 0, proc.stderr + proc.stdout
        assert json.loads(proc.stdout)["ok"]
    assert not (project / ".codex").exists()
    assert not (project / "AGENTS.md").exists()
    assert sorted(p.name for p in project.iterdir()) == ["Kvasir-agent"]




def test_absolute_project_extra_arguments_and_traversal_fail_closed(tmp_path):
    for args in [{"project": "."}, {"project": str(tmp_path), "profile": "executor_local"},
                 {"project": str(tmp_path), "run_id": "../../outside"},
                 {"project_root": str(tmp_path)}]:
        assert not call_tool("ka_research_status", args)["ok"]
    assert list(tmp_path.iterdir()) == []




def test_public_catalog_is_small_and_explicit():
    expected = tools_list_payload()
    for definition in expected["tools"]:
        assert definition["inputSchema"]["required"]
        assert definition["inputSchema"]["additionalProperties"] is False
    assert len(json.dumps(expected, separators=(",", ":"))) < 5500


def test_doctor_checks_native_resources_without_initializing(tmp_path):
    proc = subprocess.run([sys.executable, str(ROOT / "scripts/doctor.py")], cwd=tmp_path,
                          capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    payload = json.loads(proc.stdout)
    assert len(payload["tools"]) == 4 and not payload["problems"]
    assert "runtime_doctor" not in payload
    assert list(tmp_path.iterdir()) == []


def test_delphi_invalid_calls_do_not_create_project_state(tmp_path):
    for fields in [
        {"workflow": "idea_spark", "action": "init"},
        {"workflow": "idea_spark", "action": "open", "goal": "Question", "request_id": "bad", "mode": "unsupported"},
        {"workflow": "idea_spark", "action": "status", "room_id": "room_absent"},
        {"workflow": "ponder_forge", "action": "update", "run_id": "run_absent"},
        {"workflow": "ponder_forge", "action": "status", "run_id": "run_absent", "command": "arbitrary"},
        {"workflow": "gestalt_work", "action": "open", "goal": "Question", "request_id": "bad", "mode": "unsupported"},
        {"workflow": "gestalt_work", "action": "status", "run_id": "run_absent"},
    ]:
        assert not call_tool("ka_delphi", {"project": str(tmp_path), **fields})["ok"]
    assert list(tmp_path.iterdir()) == []


def test_delphi_allocation_retry_and_independent_complete_files(tmp_path):
    for workflow in ("idea_spark", "ponder_forge"):
        project = tmp_path / workflow
        project.mkdir()
        base = {"project": str(project), "workflow": workflow}
        opened = call_tool("ka_delphi", {**base, "action": "open", "goal": "Research question", "request_id": "open"})
        assert opened["ok"], opened
        identity = {key: opened[key] for key in ("room_id", "run_id") if key in opened}
        deliveries = []
        full_body = "# Complete report\n" + "Independent research detail.\n" * 100
        for index in range(2):
            brief = project / f"brief-{index}.json"
            payload = ({"task": "Independent review", "title": "Full report", "artifact_type": "MetaReview"}
                       if workflow == "idea_spark" else {"tasks": [{"agent": f"reviewer-{index}", "prompt": "Independent review"}]})
            brief.write_text(json.dumps(payload))
            arguments = {**base, **identity, "action": "prepare", "input_path": str(brief), "request_id": f"review-{index}"}
            if workflow == "idea_spark":
                arguments["agent_id"] = f"reviewer-{index}"
            prepared = call_tool("ka_delphi", arguments)
            replay = call_tool("ka_delphi", arguments)
            assert prepared["ok"] and replay["ok"] and replay["idempotent"]
            delivery = prepared if workflow == "idea_spark" else prepared["assignments"][0]
            repeated = replay if workflow == "idea_spark" else replay["assignments"][0]
            assert repeated["file_path"] == delivery["file_path"]
            Path(delivery["file_path"]).write_text(full_body)
            deliveries.append(delivery)
            if workflow == "idea_spark":
                payload["task"] = "A different research task"
            else:
                payload["tasks"][0]["prompt"] = "A different research task"
            brief.write_text(json.dumps(payload))
            assert not call_tool("ka_delphi", arguments)["ok"]
        assert deliveries[0]["file_path"] != deliveries[1]["file_path"]
        result = call_tool("ka_delphi", {**base, **identity, "action": "collect",
                                         "receipt_paths": [item["receipt_path"] for item in deliveries]})
        assert result["ok"], result
        assert len(result["deliveries"]) == 2
        for item in result["deliveries"]:
            assert Path(item["file_path"]).read_text() == full_body
        status = call_tool("ka_delphi", {**base, **identity, "action": "status", "limit": 1})
        assert status["ok"] and status["has_more"]
        assert len(status["artifacts"] if workflow == "idea_spark" else status["reports"]) == 1
        assert full_body not in json.dumps(status)
        if workflow == "ponder_forge":
            draft = project / "draft.md"
            draft.write_text("Complete original answer.\n")
            verification = project / "verification.json"
            verification.write_text(json.dumps({"mode": "final", "draft_path": str(draft)}))
            arguments = {**base, **identity, "action": "verify", "input_path": str(verification), "request_id": "verification"}
            original = call_tool("ka_delphi", arguments)
            assert original["ok"] and "Complete original answer." in original["assignments"][0]["instructions"]
            draft.write_text("Different answer needing fresh verification.\n")
            assert not call_tool("ka_delphi", arguments)["ok"]


def _delphi_session(project, workflow="gestalt_work", **options):
    base = {"project": str(project), "workflow": workflow}
    counter = 0

    def invoke(action, payload=None, **fields):
        nonlocal counter
        counter += 1
        args = {**base, "action": action, **fields}
        if action != "status":
            args.setdefault("request_id", f"request_{counter}")
        if payload is not None:
            path = project / f"input-{counter}.json"
            path.write_text(json.dumps(payload))
            args["input_path"] = str(path)
        return call_tool("ka_delphi", args)

    opened = invoke("open", goal="Cooperative research", request_id="open", **options)
    assert opened["ok"], opened
    base.update({key: opened[key] for key in ("room_id", "run_id") if key in opened})
    return invoke


_gestalt_session = _delphi_session


def test_gestalt_dependencies_batch_atomicity_and_ready_transition(tmp_path):
    call = _gestalt_session(tmp_path)
    assert call("prepare", agent_id="a")["ok"]
    payload = {"op": "batch", "items": [{"id": "source", "title": "Read sources"},
                {"id": "synthesis", "title": "Synthesize sources", "depends_on": ["source"]}]}
    batch = call("update", payload, request_id="batch")
    assert batch["ok"], batch
    assert call("update", payload, request_id="batch")["task_ids"] == batch["task_ids"]
    first, second = batch["task_ids"]["source"], batch["task_ids"]["synthesis"]
    view = call("status")
    assert view["ready_task_ids"] == [first]
    assert next(x for x in view["tasks"] if x["task_id"] == second)["missing_inputs"][0]["task_id"] == first
    assert not call("update", {"op": "claim", "agent_id": "a", "task_id": second})["ok"]
    assert not call("update", {"op": "dependencies", "task_id": first, "depends_on": [second]})["ok"]
    assert not call("update", {"op": "batch", "items": [{"id": "x", "title": "Invalid batch", "depends_on": ["absent"]}]})["ok"]
    assert call("status")["task_counts"] == {"queued": 2}
    claimed = call("update", {"op": "claim", "agent_id": "a", "task_id": first})["task"]
    source = tmp_path / "source.md"
    source.write_text("Complete source reading.\n")
    assert call("update", {"op": "done", "agent_id": "a", "task_id": first,
                "claim_version": claimed["claim_version"], "summary": "Read complete", "paths": [str(source)]})["ok"]
    assert call("status")["ready_task_ids"] == [second]
    assert call("update", {"op": "claim", "agent_id": "a", "task_id": second})["ok"]


@pytest.mark.parametrize("workflow", ["idea_spark", "ponder_forge", "gestalt_work"])
def test_delphi_handoffs_recovery_followup_and_incremental_status(tmp_path, workflow):
    call = _delphi_session(tmp_path, workflow)
    role = tmp_path / "focused-role.md"
    role.write_text("Preserve assumptions and record unresolved questions.\n")
    payload = {"op": "batch_prepare", "items": [{"id": name, "agent_id": name,
                "task": "Read the complete source", "role_path": str(role)} for name in ("a", "b")]}
    batch = call("update", payload, request_id="prepare-batch")
    assert batch["ok"] and batch["success"], batch
    deliveries = batch["deliveries"]
    repeated = call("update", payload, request_id="prepare-batch")
    assert repeated["idempotent"] and [x["delivery_id"] for x in repeated["deliveries"]] == [x["delivery_id"] for x in deliveries]
    first, second = deliveries
    assert role.read_text().strip() in Path(first["role_template_path"]).read_text()
    assert not Path(first["file_path"]).exists()
    full_reply = tmp_path / "complete-native-reply.md"
    body = "# Full contribution\n" + "Concrete research details.\n" * 100
    full_reply.write_text(body)
    recover = {"op": "recover_delivery", "delivery_id": first["delivery_id"], "reply_path": str(full_reply)}
    assert not call("update", recover, request_id="recovery")["ok"]
    for item in deliveries:
        assert call("update", {"op": "record_delivery", "delivery_id": item["delivery_id"], "status": "started",
                                "host_agent_id": "native-" + item["id"]})["ok"]
    assert not call("update", recover, request_id="recovery")["ok"]
    assert call("update", {"op": "record_delivery", "delivery_id": first["delivery_id"], "status": "ended"})["ok"]
    collected = call("update", recover, request_id="recovery")
    assert collected["ok"] and collected.get("success", True), collected
    assert Path(first["file_path"]).read_text() == body
    followup = {"op": "followup", "delivery_id": first["delivery_id"], "task": "Resolve the remaining question"}
    next_delivery = call("update", followup, request_id="followup")
    assert next_delivery["ok"], next_delivery
    assert next_delivery["delivery_id"] != first["delivery_id"]
    assert next_delivery["file_path"] != first["file_path"]
    assert body == Path(first["file_path"]).read_text()
    assert next_delivery["suggested_host_agent_id"] == "native-a"
    assert first["file_path"] in next_delivery["instructions"]
    assert role.read_text().strip() in Path(next_delivery["role_template_path"]).read_text()
    assert call("update", followup, request_id="followup")["delivery_id"] == next_delivery["delivery_id"]
    state = call("status")["coordination"]
    original = next(x for x in state["deliveries"] if x["delivery_id"] == first["delivery_id"])
    assert original["native_status"] == "ended" and original["collected"]
    assert body not in json.dumps(state)
    changes = call("status", {"coordination": True, "after_seq": 0}, limit=1)["coordination"]
    assert changes["has_more"] and len(changes["events"]) == 1
    assert changes == call("status", {"coordination": True, "after_seq": 0}, limit=1)["coordination"]
    assert call("status", {"coordination": True, "after_seq": state["after_seq"]})["coordination"]["events"] == []
    message = {"op": "message", "from_delivery_id": next_delivery["delivery_id"],
               "to_delivery_id": second["delivery_id"], "message": "Please check the input assumptions"}
    peer = call("update", message)
    if workflow == "ponder_forge":
        assert not peer["ok"]
    else:
        assert peer["ok"] and peer["status"] == "prepared" and peer["target_host_agent_id"] == "native-b"
        assert call("update", {"op": "record_message", "handoff_id": peer["handoff_id"], "status": "queued"})["ok"]


@pytest.mark.parametrize("mode", ["deep_exploration", "breadth_exploration"])
def test_delphi_exploration_rejects_peer_review_exchange(tmp_path, mode):
    call = _delphi_session(tmp_path, "idea_spark", mode=mode)
    batch = call("update", {"op": "batch_prepare", "items": [{"id": name, "agent_id": name,
                           "task": "Independent review"} for name in ("a", "b")]})
    assert batch["ok"], batch
    first, second = batch["deliveries"]
    payload = {"op": "message", "from_delivery_id": first["delivery_id"], "to_delivery_id": second["delivery_id"], "message": "My review"}
    assert not call("update", payload)["ok"]
    assert call("update", {**payload, "from_delivery_id": "parent"})["ok"]


def test_idea_spark_one_sided_verification_roles_links_and_checkpoint_status(tmp_path):
    opened = call_tool(
        "ka_delphi",
        {
            "project": str(tmp_path),
            "workflow": "idea_spark",
            "action": "open",
            "mode": "deep_exploration",
            "goal": "Audit a methodological research proposal",
            "request_id": "open-deep",
        },
    )
    assert opened["ok"], opened
    controller = Path(opened["instruction_path"]).read_text(encoding="utf-8")
    assert "../verification-policy.md" not in controller
    assert "verification-policy.md" in controller
    room_id = opened["room_id"]
    delivered = {}
    for role, artifact_type in (
        ("ObjectionValidator", "ObjectionValidation"),
        ("FeedbackAuditor", "FeedbackAudit"),
        ("ProposalAuditor", "ProposalAudit"),
    ):
        brief = tmp_path / f"{role}.json"
        brief.write_text(json.dumps({"task": f"Run {role}", "title": role, "artifact_type": artifact_type}))
        prep = call_tool(
            "ka_delphi",
            {
                "project": str(tmp_path),
                "workflow": "idea_spark",
                "action": "prepare",
                "room_id": room_id,
                "agent_id": role.lower(),
                "role": role,
                "input_path": str(brief),
                "request_id": f"prep-{role}",
            },
        )
        assert prep["ok"], prep
        assert "../verification-policy.md" not in prep["instructions"]
        assert "verification-policy.md" in prep["instructions"]
        Path(prep["file_path"]).write_text(f"# {role}\nStructured verification output.\n", encoding="utf-8")
        collected = call_tool(
            "ka_delphi",
            {
                "project": str(tmp_path),
                "workflow": "idea_spark",
                "action": "collect",
                "room_id": room_id,
                "receipt_paths": [prep["receipt_path"]],
                "request_id": f"collect-{role}",
            },
        )
        assert collected["ok"], collected
        delivered[role] = collected["deliveries"][0]["artifact_id"]

    update_path = tmp_path / "update.json"
    update_path.write_text(
        json.dumps(
            {
                "links": [
                    {
                        "source_artifact_id": delivered["FeedbackAuditor"],
                        "relation": "audits",
                        "target_artifact_id": delivered["ObjectionValidator"],
                    }
                ],
                "checkpoint": {
                    "phase": "proposal_audit",
                    "coverage_complete": False,
                    "termination_reason": "review_inconclusive",
                    "audit_blocked_artifact_ids": [delivered["ObjectionValidator"]],
                },
            }
        )
    )
    updated = call_tool(
        "ka_delphi",
        {
            "project": str(tmp_path),
            "workflow": "idea_spark",
            "action": "update",
            "room_id": room_id,
            "input_path": str(update_path),
            "request_id": "update-audit",
        },
    )
    assert updated["ok"], updated
    status = call_tool(
        "ka_delphi",
        {"project": str(tmp_path), "workflow": "idea_spark", "action": "status", "room_id": room_id},
    )
    assert status["ok"], status
    assert status["checkpoint"]["coverage_complete"] is False
    assert status["checkpoint"]["termination_reason"] == "review_inconclusive"
    assert status["checkpoint"]["audit_blocked_artifact_ids"] == [delivered["ObjectionValidator"]]


def test_gestalt_claim_versions_and_publication_snapshots(tmp_path):
    call = _gestalt_session(tmp_path)
    for agent in ("a", "b"):
        assert call("prepare", agent_id=agent)["ok"]
    task = call("update", {"op": "reserve", "agent_id": "a", "title": "Protocol"})["task"]
    assert not call("update", {"op": "claim", "agent_id": "b", "task_id": task["task_id"]})["ok"]
    assert not call("update", {"op": "reserve", "agent_id": "a", "title": "Extra work"})["ok"]
    assert call("status")["task_counts"] == {"claimed": 1}
    assert not call("update", {"op": "release", "agent_id": "parent", "task_id": task["task_id"],
                                "claim_version": task["claim_version"]})["ok"]
    assert call("update", {"op": "release", "agent_id": "a", "task_id": task["task_id"],
                           "claim_version": task["claim_version"]})["ok"]
    current = call("update", {"op": "claim", "agent_id": "b", "task_id": task["task_id"]})["task"]
    source = tmp_path / "result.md"
    source.write_text("Original contribution with source and limits.\n")
    stale = {"op": "done", "agent_id": "a", "task_id": task["task_id"],
             "claim_version": task["claim_version"], "summary": "Old owner", "paths": [str(source)]}
    assert not call("update", stale)["ok"]
    payload = {**stale, "agent_id": "b", "claim_version": current["claim_version"], "summary": "Protocol complete"}
    saved = call("update", payload, request_id="completion")
    assert saved["ok"] and saved["task"]["state"] == "done"
    assert saved["task"]["publication_id"] == saved["publication_id"]
    source.write_text("Later edits must not change the published version.\n")
    repeated = call("update", payload, request_id="completion")
    assert repeated["idempotent"] and repeated["publication_id"] == saved["publication_id"]
    snapshot = Path(saved["files"][0]["snapshot_path"])
    assert snapshot.read_text() == "Original contribution with source and limits.\n"
    assert not call("update", {**payload, "summary": "Changed mutation"}, request_id="completion")["ok"]
    view = call("status", {"after_seq": 0}, limit=1)
    assert view["events_has_more"] and len(view["events"]) == 1
    assert snapshot.read_text() not in json.dumps(view)


def test_gestalt_parent_collection_preserves_partial_batch_and_distinct_authors(tmp_path):
    call = _gestalt_session(tmp_path)
    prepared = []
    for agent in ("a", "b"):
        item = call("prepare", agent_id=agent)
        assert item["ok"], item
        prepared.append(item)
        assert call("record", agent_id=agent, status="started", host_agent_id="synthetic-native-" + agent)["ok"]
        assert call("record", agent_id=agent, status="ended")["ok"]
    body = "# Complete contribution\n" + "Research details.\n" * 200
    Path(prepared[0]["file_path"]).write_text(body)
    paths = [item["receipt_path"] for item in prepared]
    partial = call("collect", receipt_paths=paths, request_id="batch")
    assert partial["ok"] and not partial["success"]
    assert partial["deliveries"][0]["success"] and not partial["deliveries"][1]["success"]
    Path(prepared[1]["file_path"]).write_text(body)
    collected = call("collect", receipt_paths=paths, request_id="batch")
    assert collected["success"] and collected["deliveries"][0]["idempotent"]
    assert collected["deliveries"][0]["publication_id"] != collected["deliveries"][1]["publication_id"]
    assert all(Path(item["files"][0]["snapshot_path"]).read_text() == body for item in collected["deliveries"])
    assert not call("collect", receipt_paths=paths[:1], request_id="batch")["ok"]
    final = tmp_path / "final.md"
    final.write_text("# One assembled final result\n")
    finished = call("finish", file_path=str(final))
    assert finished["ok"] and Path(finished["file_path"]).read_text() == final.read_text()


def test_delphi_inline_input_mutual_exclusion_size_cap_and_cross_idempotency(tmp_path):
    for workflow in ("idea_spark", "ponder_forge"):
        project = tmp_path / workflow
        project.mkdir()
        base = {"project": str(project), "workflow": workflow}
        open_payload = {"title": "Inline test"} if workflow == "idea_spark" else {"constraints": "Inline test"}
        opened = call_tool("ka_delphi", {**base, "action": "open", "goal": "Inline input check", "request_id": "open-1", "input": open_payload})
        assert opened["ok"], opened
        expected_wf = "ideaspark_workflow.wf" if workflow == "idea_spark" else "ponder_workflow.wf"
        assert opened["workflow_script_path"].endswith(expected_wf)
        assert opened["workflow_args"]["project"] == str(project.resolve())
        identity = {key: opened[key] for key in ("room_id", "run_id") if key in opened}

        payload = ({"task": "Check inline", "title": "Inline report", "artifact_type": "MetaReview"}
                   if workflow == "idea_spark" else {"tasks": [{"agent": "r1", "prompt": "Check inline"}]})
        prep_args = {**base, **identity, "action": "prepare", "request_id": "prep-inline"}
        if workflow == "idea_spark":
            prep_args["agent_id"] = "r1"

        first = call_tool("ka_delphi", {**prep_args, "input": payload})
        assert first["ok"], first
        brief = project / "brief.json"
        brief.write_text(json.dumps(payload), encoding="utf-8")
        replay_via_path = call_tool("ka_delphi", {**prep_args, "input_path": str(brief)})
        assert replay_via_path["ok"] and replay_via_path["idempotent"]
        if workflow == "idea_spark":
            assert replay_via_path["file_path"] == first["file_path"]
        else:
            assert replay_via_path["assignments"][0]["file_path"] == first["assignments"][0]["file_path"]

        mutated = ({"task": "Different", "title": "Inline report", "artifact_type": "MetaReview"}
                   if workflow == "idea_spark" else {"tasks": [{"agent": "r1", "prompt": "Different"}]})
        assert not call_tool("ka_delphi", {**prep_args, "input": mutated})["ok"]

        both = call_tool("ka_delphi", {**prep_args, "request_id": "prep-both", "input": payload, "input_path": str(brief)})
        assert not both["ok"] and both["error_type"] == "invalid_arguments"

        oversized = call_tool("ka_delphi", {**prep_args, "request_id": "prep-big", "input": {"blob": "x" * (260 * 1024)}})
        assert not oversized["ok"] and oversized["error_type"] == "invalid_arguments"

        if workflow == "ponder_forge":
            bad_collect = call_tool("ka_delphi", {
                **base, **identity, "action": "collect",
                "receipt_paths": [first["assignments"][0]["receipt_path"]],
                "input": {"status": "finished"},
            })
            assert not bad_collect["ok"] and bad_collect["error_type"] == "invalid_arguments"

    gestalt_dir = tmp_path / "gestalt"
    gestalt_dir.mkdir()
    g_open = call_tool("ka_delphi", {
        "project": str(gestalt_dir), "workflow": "gestalt_work", "action": "open",
        "goal": "Inline gestalt", "request_id": "g-open", "input": {"worker_count": 2},
    })
    assert g_open["ok"], g_open
    g_upd = call_tool("ka_delphi", {
        "project": str(gestalt_dir), "workflow": "gestalt_work", "action": "update",
        "run_id": g_open["run_id"], "request_id": "g-create",
        "input": {"op": "create", "title": "Inline task"},
    })
    assert g_upd["ok"] and g_upd["task"]["title"] == "Inline task"
