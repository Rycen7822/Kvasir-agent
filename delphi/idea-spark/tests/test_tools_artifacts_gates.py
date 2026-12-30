import pytest
import json
import sqlite3

from idea_spark.tools import (
    idea_spark_artifact_create,
    idea_spark_artifact_link,
    idea_spark_artifact_read,
    idea_spark_artifact_status_update,
    idea_spark_gate_record,
    idea_spark_need_create,
    idea_spark_need_update,
    idea_spark_room_create,
    idea_spark_room_status,
)


def call(handler, payload):
    return json.loads(handler(payload))


def make_room():
    room = call(
        idea_spark_room_create,
        {"title": "artifact room", "topic": "ledger", "created_by": "parent"},
    )
    assert room["success"] is True
    return room["room_id"]


def create_artifact(room_id, artifact_type="AtomicClaim", content=None, **extra):
    payload = {
        "room_id": room_id,
        "artifact_type": artifact_type,
        "producer_agent": "agent-a",
        "title": "artifact",
        "content": content or {"claim": "A improves B under C"},
    }
    payload.update(extra)
    result = call(idea_spark_artifact_create, payload)
    assert result["success"] is True
    return result


def read_need(db_path, need_id):
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("select * from open_needs where need_id = ?", (need_id,)).fetchone()
    assert row is not None
    need = dict(row)
    need["metadata"] = json.loads(need.pop("metadata_json"))
    return need


def test_artifact_create_links_parents(temp_idea_spark_db):
    room_id = make_room()
    idea = create_artifact(room_id, "IdeaCard", {"idea": "base idea"})
    claim = create_artifact(
        room_id,
        "AtomicClaim",
        {"claim": "claim 1"},
        parent_links=[{"source_artifact_id": idea["artifact_id"], "relation": "decomposes"}],
    )

    read = call(
        idea_spark_artifact_read,
        {"room_id": room_id, "artifact_ids": [claim["artifact_id"]], "relation_depth": 1},
    )

    assert read["success"] is True
    artifact = read["artifacts"][0]
    assert artifact["artifact_id"] == claim["artifact_id"]
    assert artifact["status"] == "proposed"
    assert artifact["inbound_links"] == [
        {"source_artifact_id": idea["artifact_id"], "relation": "decomposes", "target_artifact_id": claim["artifact_id"]}
    ]


def test_artifact_identity_preserves_reviewers_and_retries(temp_idea_spark_db):
    room_id = make_room()
    first = create_artifact(room_id, content={"claim": "same"}, artifact_id="submission-a")
    second = create_artifact(room_id, content={"claim": "same"}, producer_agent="agent-b")
    third = create_artifact(room_id, content={"claim": "same"})
    assert len({first["artifact_id"], second["artifact_id"], third["artifact_id"]}) == 3
    call(idea_spark_artifact_status_update, {"room_id": room_id, "artifact_id": first["artifact_id"],
        "status": "accepted", "updated_by": "parent"})
    retry = create_artifact(room_id, content={"claim": "same"}, artifact_id="submission-a")
    assert retry["deduplicated"] is True
    assert retry["status"] == "accepted"
    conflict_content = call(
        idea_spark_artifact_create,
        {
            "room_id": room_id,
            "artifact_type": "AtomicClaim",
            "producer_agent": "agent-a",
            "title": "artifact",
            "content": {"claim": "changed"},
            "artifact_id": "submission-a",
        },
    )
    assert conflict_content["success"] is False
    assert "different content or work" in conflict_content["error"]
    assert conflict_content["artifact_id"] == "submission-a"

    conflict_producer = call(
        idea_spark_artifact_create,
        {
            "room_id": room_id,
            "artifact_type": "AtomicClaim",
            "producer_agent": "agent-b",
            "title": "artifact",
            "content": {"claim": "same"},
            "artifact_id": "submission-a",
        },
    )
    assert conflict_producer["success"] is False
    assert "different content or work" in conflict_producer["error"]
    assert conflict_producer["artifact_id"] == "submission-a"
    read = call(idea_spark_artifact_read, {"room_id": room_id, "artifact_type": "AtomicClaim"})
    assert len(read["artifacts"]) == 3


def test_artifact_read_supports_created_updated_delta_limit_and_next_cursor(temp_idea_spark_db):
    room_id = make_room()
    first = create_artifact(room_id, "AtomicClaim", {"claim": "first"})
    second = create_artifact(room_id, "AtomicClaim", {"claim": "second"})
    call(
        idea_spark_artifact_status_update,
        {"room_id": room_id, "artifact_id": first["artifact_id"], "status": "accepted", "updated_by": "agent-a"},
    )

    created_delta = call(
        idea_spark_artifact_read,
        {"room_id": room_id, "created_after": "1970-01-01T00:00:00Z", "limit": 1, "order": "asc"},
    )
    assert created_delta["success"] is True
    assert len(created_delta["artifacts"]) == 1
    assert created_delta["next_cursor"]["last_artifact_updated_at"] == created_delta["artifacts"][0]["updated_at"]

    updated_delta = call(
        idea_spark_artifact_read,
        {"room_id": room_id, "updated_after": "1970-01-01T00:00:00Z", "order": "desc"},
    )
    assert updated_delta["success"] is True
    assert {artifact["artifact_id"] for artifact in updated_delta["artifacts"]} == {first["artifact_id"], second["artifact_id"]}
    assert any(artifact["artifact_id"] == first["artifact_id"] and artifact["status"] == "accepted" for artifact in updated_delta["artifacts"])
    assert updated_delta["next_cursor"]["last_artifact_updated_at"] >= created_delta["next_cursor"]["last_artifact_updated_at"]

    invalid = call(idea_spark_artifact_read, {"room_id": room_id, "order": "sideways"})
    assert invalid["success"] is False


def test_schema_friendly_artifact_aliases_match_handler_contract(temp_idea_spark_db):
    room_id = make_room()
    created = call(
        idea_spark_artifact_create,
        {
            "room_id": room_id,
            "type": "ResearchGoal",
            "title": "schema alias artifact",
            "content": "plain text content from the public schema",
            "created_by": "schema-agent",
            "status": "accepted",
        },
    )

    assert created["success"] is True
    assert created["status"] == "accepted"
    read_by_alias = call(idea_spark_artifact_read, {"room_id": room_id, "artifact_id": created["artifact_id"], "type": "ResearchGoal"})
    artifact = read_by_alias["artifacts"][0]
    assert artifact["producer_agent"] == "schema-agent"
    assert artifact["content"] == {"text": "plain text content from the public schema"}


def test_gate_and_need_schema_aliases_match_handler_contract(temp_idea_spark_db):
    room_id = make_room()
    artifact = create_artifact(room_id)

    gate = call(
        idea_spark_gate_record,
        {
            "room_id": room_id,
            "gate_type": "schema-compat",
            "input_artifact_ids": [artifact["artifact_id"]],
            "decision": "accepted",
            "rationale": "Schema alias decided_by should populate created_by.",
            "decided_by": "schema-gatekeeper",
        },
    )
    assert gate["success"] is True

    need = call(
        idea_spark_need_create,
        {
            "room_id": room_id,
            "target_artifact_type": "PriorArtEvidence",
            "query": "missing evidence",
            "rationale": "pressure score defaults when omitted",
        },
    )
    assert need["success"] is True
    assert need["pressure_score"] == 0.5


def test_invalid_artifact_type_status_relation_and_gate_decision_return_error_json(temp_idea_spark_db):
    room_id = make_room()
    artifact = create_artifact(room_id)

    bad_type = call(
        idea_spark_artifact_create,
        {"room_id": room_id, "artifact_type": "Unknown", "producer_agent": "agent-a", "content": {}},
    )
    assert bad_type["success"] is False

    bad_status = call(
        idea_spark_artifact_status_update,
        {"room_id": room_id, "artifact_id": artifact["artifact_id"], "status": "needs_more_evidence"},
    )
    assert bad_status["success"] is False

    bad_relation = call(
        idea_spark_artifact_link,
        {
            "room_id": room_id,
            "source_artifact_id": artifact["artifact_id"],
            "relation": "invented_relation",
            "target_artifact_id": artifact["artifact_id"],
        },
    )
    assert bad_relation["success"] is False

    bad_gate = call(
        idea_spark_gate_record,
        {"room_id": room_id, "gate_type": "novelty", "decision": "maybe", "rationale": "invalid"},
    )
    assert bad_gate["success"] is False


def test_gate_record_updates_artifact_status_and_retains_gate_rationale(temp_idea_spark_db):
    room_id = make_room()
    artifact = create_artifact(room_id)

    gate = call(
        idea_spark_gate_record,
        {
            "room_id": room_id,
            "gate_type": "novelty",
            "input_artifact_ids": [artifact["artifact_id"]],
            "decision": "accepted",
            "score": {"novelty": 0.8},
            "rationale": "Claim is sufficiently novel.",
            "created_by": "gatekeeper",
            "status_updates": [{"artifact_id": artifact["artifact_id"], "status": "accepted"}],
        },
    )

    assert gate["success"] is True
    assert gate["decision"] == "accepted"
    assert gate["gate_artifact_id"].startswith("artifact_")

    read = call(idea_spark_artifact_read, {"room_id": room_id, "artifact_ids": [artifact["artifact_id"]]})
    assert read["artifacts"][0]["status"] == "accepted"

    gates = call(idea_spark_artifact_read, {"room_id": room_id, "artifact_type": "GateDecision"})
    assert gates["artifacts"][0]["content"]["rationale"] == "Claim is sufficiently novel."


def test_gate_record_can_close_room_and_status_reports_terminal_gate(temp_idea_spark_db):
    room_id = make_room()
    artifact = create_artifact(room_id)
    need = call(
        idea_spark_need_create,
        {
            "room_id": room_id,
            "target_artifact_type": "PriorArtEvidence",
            "query": "collect stronger evidence",
            "rationale": "gate policy needs it",
        },
    )
    assert need["success"] is True

    gate = call(
        idea_spark_gate_record,
        {
            "room_id": room_id,
            "gate_type": "novelty",
            "input_artifact_ids": [artifact["artifact_id"]],
            "decision": "needs_more_evidence",
            "rationale": "Evidence debt remains.",
            "decided_by": "gatekeeper",
            "close_room": True,
            "metadata": {"round_id": "r4", "phase": "gate", "max_rounds": 4, "unresolved_open_need_ids": [need["need_id"]]},
        },
    )

    assert gate["success"] is True
    assert gate["room_status"] == "gated"

    status = call(idea_spark_room_status, {"room_id": room_id})
    assert status["status"] == "gated"
    assert status["has_terminal_gate"] is True
    assert status["latest_gate"]["gate_id"] == gate["gate_id"]

    gates = call(idea_spark_artifact_read, {"room_id": room_id, "artifact_type": "GateDecision"})
    gate_content = gates["artifacts"][0]["content"]
    assert gate_content["metadata"]["round_id"] == "r4"
    assert gate_content["metadata"]["phase"] == "gate"
    assert gate_content["metadata"]["max_rounds"] == 4
    assert gate_content["metadata"]["unresolved_open_need_ids"] == [need["need_id"]]


def test_needs_more_evidence_is_gate_decision_not_artifact_status(temp_idea_spark_db):
    room_id = make_room()
    artifact = create_artifact(room_id)

    rejected_status = call(
        idea_spark_artifact_status_update,
        {"room_id": room_id, "artifact_id": artifact["artifact_id"], "status": "needs_more_evidence"},
    )
    assert rejected_status["success"] is False

    gate = call(
        idea_spark_gate_record,
        {
            "room_id": room_id,
            "gate_type": "feasibility",
            "input_artifact_ids": [artifact["artifact_id"]],
            "decision": "needs_more_evidence",
            "rationale": "Need a benchmark requirement before accepting.",
        },
    )
    assert gate["success"] is True


def test_need_create_rejects_out_of_range_pressure_score(temp_idea_spark_db):
    room_id = make_room()

    bad = call(
        idea_spark_need_create,
        {
            "room_id": room_id,
            "target_artifact_type": "PriorArtEvidence",
            "query": "find nearest prior work",
            "rationale": "novelty pressure",
            "pressure_score": 1.5,
        },
    )
    assert bad["success"] is False

    good = call(
        idea_spark_need_create,
        {
            "room_id": room_id,
            "target_artifact_type": "PriorArtEvidence",
            "query": "find nearest prior work",
            "rationale": "novelty pressure",
            "pressure_score": 0.9,
            "created_by": "agent-a",
        },
    )
    assert good["success"] is True
    assert good["status"] == "open"


def test_need_update_claim_resolve_reopen_and_reject_invalid_state(temp_idea_spark_db):
    room_id = make_room()
    resolution = create_artifact(room_id, "PriorArtEvidence", {"paper": "relevant prior work"})
    other_room_id = make_room()
    other_artifact = create_artifact(other_room_id, "PriorArtEvidence", {"paper": "wrong room"})
    need = call(
        idea_spark_need_create,
        {
            "room_id": room_id,
            "target_artifact_type": "PriorArtEvidence",
            "query": "find nearest prior work",
            "rationale": "novelty pressure",
            "metadata": {"seed": True},
        },
    )
    assert need["success"] is True

    claim = call(
        idea_spark_need_update,
        {
            "room_id": room_id,
            "need_id": need["need_id"],
            "status": "claimed",
            "claimed_by_agent": "agent-b",
            "updated_by": "agent-b",
        },
    )
    assert claim["success"] is True
    claimed = read_need(temp_idea_spark_db, need["need_id"])
    assert claimed["status"] == "claimed"
    assert claimed["claimed_by_agent"] == "agent-b"

    wrong_room_resolution = call(
        idea_spark_need_update,
        {
            "room_id": room_id,
            "need_id": need["need_id"],
            "status": "resolved",
            "resolution_artifact_ids": [other_artifact["artifact_id"]],
            "updated_by": "agent-b",
        },
    )
    assert wrong_room_resolution["success"] is False

    resolved = call(
        idea_spark_need_update,
        {
            "room_id": room_id,
            "need_id": need["need_id"],
            "status": "resolved",
            "resolution_artifact_ids": [resolution["artifact_id"]],
            "resolution_rationale": "Evidence artifact answers the need.",
            "updated_by": "agent-b",
            "metadata": {"note": "resolved in review"},
        },
    )
    assert resolved["success"] is True
    resolved_row = read_need(temp_idea_spark_db, need["need_id"])
    assert resolved_row["status"] == "resolved"
    assert resolved_row["metadata"]["seed"] is True
    assert resolved_row["metadata"]["resolution_artifact_ids"] == [resolution["artifact_id"]]
    assert resolved_row["metadata"]["resolution_rationale"] == "Evidence artifact answers the need."
    assert resolved_row["metadata"]["updated_by"] == "agent-b"
    assert resolved_row["metadata"]["note"] == "resolved in review"

    reopened = call(
        idea_spark_need_update,
        {"room_id": room_id, "need_id": need["need_id"], "status": "open", "updated_by": "agent-c"},
    )
    assert reopened["success"] is True
    reopened_row = read_need(temp_idea_spark_db, need["need_id"])
    assert reopened_row["status"] == "open"
    assert reopened_row["updated_at"] >= resolved_row["updated_at"]

    invalid = call(
        idea_spark_need_update,
        {"room_id": room_id, "need_id": need["need_id"], "status": "invented", "updated_by": "agent-c"},
    )
    assert invalid["success"] is False


def test_original_idea_is_superseded_by_link_not_overwritten(temp_idea_spark_db):
    room_id = make_room()
    old = create_artifact(room_id, "IdeaCard", {"idea": "old"})
    new = create_artifact(room_id, "IdeaCard", {"idea": "new"})

    linked = call(
        idea_spark_artifact_link,
        {
            "room_id": room_id,
            "source_artifact_id": new["artifact_id"],
            "relation": "supersedes",
            "target_artifact_id": old["artifact_id"],
            "created_by": "agent-a",
        },
    )
    assert linked["success"] is True

    read_old = call(idea_spark_artifact_read, {"room_id": room_id, "artifact_ids": [old["artifact_id"]]})
    assert read_old["artifacts"][0]["status"] == "proposed"

    read_new = call(
        idea_spark_artifact_read,
        {"room_id": room_id, "artifact_ids": [new["artifact_id"]], "relation_depth": 1},
    )
    assert read_new["artifacts"][0]["outbound_links"] == [
        {"source_artifact_id": new["artifact_id"], "relation": "supersedes", "target_artifact_id": old["artifact_id"]}
    ]


def test_idea_spark_prepare_auto_covered_sources_and_open_workflow_metadata(tmp_path, monkeypatch):
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from delphi.api import dispatch_call

    project = tmp_path / "proj"
    project.mkdir()
    monkeypatch.setenv("DELPHI_HOME", str(tmp_path / "delphi_home"))

    opened = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "open",
        "mode": "breadth_exploration",
        "goal": "Explore diverse directions",
        "request_id": "open-breadth",
    })
    assert opened["ok"] is True
    room_id = opened["room_id"]
    assert opened["workflow_script_path"] == str(repo_root / "delphi" / "idea-spark" / "ideaspark_workflow.wf")
    assert opened["workflow_args"] == {
        "kvasir_root": str(repo_root),
        "project": str(project.resolve()),
        "room_id": room_id,
        "mode": "breadth_exploration",
    }

    seed_prep = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "prepare",
        "room_id": room_id,
        "agent_id": "ideator-1",
        "role": "Ideator",
        "request_id": "prep-seed",
        "input": {"task": "Seed idea", "title": "Seed Card", "artifact_type": "IdeaCard"},
    })
    assert seed_prep["ok"] is True
    Path(seed_prep["file_path"]).write_text(
        "# Seed Card\nPrior art: https://arxiv.org/abs/2612.24280v1 and https://example.org/prior-a.\n",
        encoding="utf-8",
    )
    collected = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "collect",
        "room_id": room_id,
        "receipt_paths": [seed_prep["receipt_path"]],
    })
    assert collected["ok"] is True

    auto_prep = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "prepare",
        "room_id": room_id,
        "agent_id": "ideator-2",
        "role": "Ideator",
        "request_id": "prep-auto",
        "input": {"task": "Hunt blind spots", "title": "Card 2", "artifact_type": "IdeaCard"},
    })
    assert auto_prep["ok"] is True
    covered_sources = {item["source"] for item in auto_prep.get("already_covered_sources", [])}
    assert covered_sources == {"arxiv:2612.24280", "https://example.org/prior-a"}
    assert "arxiv:2612.24280" in auto_prep["instructions"]

    for idx, role in enumerate(("BreadthReviewer", "PortfolioWriter", "ProposalAuditor", "Gatekeeper")):
        exempt = dispatch_call({
            "project": str(project),
            "workflow": "idea_spark",
            "action": "prepare",
            "room_id": room_id,
            "agent_id": f"audit-{idx}",
            "role": role,
            "request_id": f"prep-exempt-{idx}",
            "input": {"task": f"Run {role}", "title": role, "artifact_type": "MetaReview"},
        })
        assert exempt["ok"] is True
        assert "already_covered_sources" not in exempt
        assert "Already-Covered Sources" not in exempt["instructions"]

    disabled = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "prepare",
        "room_id": room_id,
        "agent_id": "ideator-3",
        "role": "Ideator",
        "request_id": "prep-disabled",
        "input": {"task": "No auto", "title": "Card 3", "artifact_type": "IdeaCard", "auto_covered_sources": False},
    })
    assert disabled["ok"] is True and "already_covered_sources" not in disabled

    explicit_empty = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "prepare",
        "room_id": room_id,
        "agent_id": "ideator-4",
        "role": "Ideator",
        "request_id": "prep-empty",
        "input": {"task": "Explicit empty", "title": "Card 4", "artifact_type": "IdeaCard", "already_covered_sources": []},
    })
    assert explicit_empty["ok"] is True and "already_covered_sources" not in explicit_empty


def test_gate_rowid_ordering_terminal_immutability_and_malformed_payloads(temp_idea_spark_db):
    from idea_spark.dashboard import DashboardReader
    from idea_spark.tools import (
        idea_spark_message_post,
        idea_spark_message_read,
        idea_spark_room_export,
        idea_spark_room_join,
        idea_spark_round_wait,
    )

    room_id = make_room()
    art = create_artifact(room_id)
    first = call(
        idea_spark_gate_record,
        {
            "room_id": room_id,
            "gate_type": "r1",
            "decision": "needs_more_evidence",
            "rationale": "First gate",
            "input_artifact_ids": [art["artifact_id"]],
        },
    )
    second = call(
        idea_spark_gate_record,
        {
            "room_id": room_id,
            "gate_type": "final",
            "decision": "accepted",
            "rationale": "Second gate wins by rowid",
            "input_artifact_ids": [art["artifact_id"]],
            "close_room": True,
        },
    )
    assert first["success"] is True and second["success"] is True
    with sqlite3.connect(temp_idea_spark_db) as conn:
        conn.execute("update gates set created_at = '2026-01-01T00:00:00Z' where room_id = ?", (room_id,))
        conn.execute("update gates set gate_id = 'gate_zzzz' where gate_id = ?", (first["gate_id"],))
        conn.execute("update gates set gate_id = 'gate_0000' where gate_id = ?", (second["gate_id"],))
    status = call(idea_spark_room_status, {"room_id": room_id})
    assert status["latest_gate"]["gate_id"] == "gate_0000"
    assert status["latest_gate"]["decision"] == "accepted"
    snap = DashboardReader(temp_idea_spark_db).room_snapshot(room_id)
    assert snap["latest_gate"]["gate_id"] == "gate_0000"
    assert [g["gate_id"] for g in snap["gates"]] == ["gate_zzzz", "gate_0000"]
    exported = call(idea_spark_room_export, {"room_id": room_id})
    assert "Latest gate: decision=accepted rationale=Second gate wins by rowid" in exported["markdown"]

    retry_same = call(
        idea_spark_gate_record,
        {
            "room_id": room_id,
            "gate_type": "final",
            "decision": "accepted",
            "rationale": "Second gate wins by rowid",
            "input_artifact_ids": [art["artifact_id"]],
            "close_room": True,
        },
    )
    assert retry_same["success"] is True and retry_same["idempotent"] is True
    retry_diff = call(
        idea_spark_gate_record,
        {
            "room_id": room_id,
            "gate_type": "final",
            "decision": "rejected",
            "rationale": "Different verdict",
            "input_artifact_ids": [art["artifact_id"]],
            "close_room": True,
        },
    )
    assert retry_diff["success"] is False
    assert call(idea_spark_room_status, {"room_id": room_id})["counts"]["gates"] == 2

    room2 = make_room()
    assert call(idea_spark_room_join, {"room_id": room2, "agent_id": "a", "metadata": "bad"})["success"] is False
    assert call(idea_spark_artifact_create, {"room_id": room2, "artifact_type": "IdeaCard", "producer_agent": "a", "content": {}, "metadata": []})["success"] is False
    assert call(idea_spark_artifact_create, {"room_id": room2, "artifact_type": "IdeaCard", "producer_agent": "a", "content": {}, "parent_links": ["not-dict"]})["success"] is False
    assert call(idea_spark_gate_record, {"room_id": room2, "gate_type": "g", "decision": "accepted", "rationale": "r", "metadata": []})["success"] is False
    assert call(idea_spark_gate_record, {"room_id": room2, "gate_type": "g", "decision": "accepted", "rationale": "r", "status_updates": ["not-dict"]})["success"] is False
    assert call(idea_spark_need_create, {"room_id": room2, "target_artifact_type": "IdeaCard", "query": "q", "rationale": "r", "pressure_score": "nan"})["success"] is False
    assert call(idea_spark_need_create, {"room_id": room2, "target_artifact_type": "IdeaCard", "query": "q", "rationale": "r", "metadata": 123})["success"] is False
    need = call(idea_spark_need_create, {"room_id": room2, "target_artifact_type": "IdeaCard", "query": "q", "rationale": "r"})
    assert call(idea_spark_need_update, {"room_id": room2, "need_id": need["need_id"], "status": "claimed", "updated_by": "a", "metadata": "bad"})["success"] is False
    assert call(idea_spark_round_wait, {"room_id": room2, "round_id": "r1", "timeout_s": "nan"})["success"] is False
    assert call(idea_spark_round_wait, {"room_id": room2, "round_id": "r1", "timeout_s": -1})["success"] is False

    for i in range(3):
        call(idea_spark_message_post, {"room_id": room2, "agent_id": "a", "content": f"m{i}"})
        create_artifact(room2, "AtomicClaim", {"claim": f"c{i}"})
    assert len(call(idea_spark_message_read, {"room_id": room2, "limit": -1})["messages"]) == 1
    assert len(call(idea_spark_artifact_read, {"room_id": room2, "limit": -1})["artifacts"]) == 1


def test_api_delivery_containment_atomic_update_relative_db_and_reviewer_exemption(tmp_path, monkeypatch):
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from delphi.api import dispatch_call
    from idea_spark.api import _directory
    from idea_spark.file_delivery import collect_files

    with pytest.raises(ValueError):
        _directory("../escape")
    with pytest.raises(ValueError):
        _directory("/tmp/escape")

    project = tmp_path / "proj"
    project.mkdir()
    monkeypatch.setenv("DELPHI_HOME", str(tmp_path / "delphi_home"))

    opened_deep = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "open",
        "mode": "deep_exploration",
        "goal": "Verify reviewer exemption and api guarantees",
        "request_id": "open-deep-api",
    })
    room_id = opened_deep["room_id"]

    prep_card = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "prepare",
        "room_id": room_id,
        "agent_id": "innovator-1",
        "role": "Innovator",
        "request_id": "prep-card",
        "input": {"task": "Draft card", "title": "Card", "artifact_type": "IdeaCard"},
    })
    secret = tmp_path / "outside_secret.md"
    secret.write_text("# Secret\n", encoding="utf-8")
    Path(prep_card["file_path"]).symlink_to(secret)
    bad_collect = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "collect",
        "room_id": room_id,
        "receipt_paths": [prep_card["receipt_path"]],
    })
    assert bad_collect["ok"] is False
    assert bad_collect.get("error")
    assert "file_path" not in bad_collect["deliveries"][0]
    assert collect_files([prep_card["receipt_path"]])["success"] is False

    Path(prep_card["file_path"]).unlink()
    Path(prep_card["file_path"]).write_text("# Card\nPrior art https://arxiv.org/abs/2612.99999\n", encoding="utf-8")
    good_collect = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "collect",
        "room_id": room_id,
        "receipt_paths": [prep_card["receipt_path"]],
    })
    assert good_collect["ok"] is True

    deep_rev = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "prepare",
        "room_id": room_id,
        "agent_id": "reviewer-c1",
        "role": "Reviewer",
        "request_id": "prep-deep-rev",
        "input": {"task": "Review card", "title": "Review", "artifact_type": "MetaReview", "phase": "stage1_review"},
    })
    assert "already_covered_sources" not in deep_rev
    assert "Already-Covered Sources" not in deep_rev["instructions"]

    opened_open = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "open",
        "mode": "open_discussion",
        "goal": "Open review exemption",
        "request_id": "open-od-api",
    })
    od_room = opened_open["room_id"]
    od_seed = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "prepare",
        "room_id": od_room,
        "agent_id": "parent",
        "role": "Parent",
        "request_id": "prep-od-seed",
        "input": {"task": "Seed", "title": "Seed", "artifact_type": "IdeaCard", "auto_covered_sources": False},
    })
    Path(od_seed["file_path"]).write_text("# Seed\nhttps://arxiv.org/abs/2612.88888\n", encoding="utf-8")
    assert dispatch_call({"project": str(project), "workflow": "idea_spark", "action": "collect", "room_id": od_room, "receipt_paths": [od_seed["receipt_path"]]})["ok"] is True
    for idx, role in enumerate(("PriorArtBreaker", "FeasibilityBreaker", "SkepticalAC", "ExperimentPlanner")):
        rev_prep = dispatch_call({
            "project": str(project),
            "workflow": "idea_spark",
            "action": "prepare",
            "room_id": od_room,
            "agent_id": f"rev-{idx}",
            "role": role,
            "request_id": f"prep-od-rev-{idx}",
            "input": {"task": "Review", "title": "Review", "artifact_type": "MetaReview", "phase": "review"},
        })
        assert "already_covered_sources" not in rev_prep
        assert "Already-Covered Sources" not in rev_prep["instructions"]

    for req_suffix, role, artifact_type, phase in (
        ("author-advocate", "AuthorAdvocate", "RevisionPlan", "other"),
        ("rebuttal-type", "Helper", "Rebuttal", "other"),
        ("rebuttal-phase", "SchemaSurgeon", "RevisionPlan", "rebuttal"),
    ):
        reb_prep = dispatch_call({
            "project": str(project),
            "workflow": "idea_spark",
            "action": "prepare",
            "room_id": od_room,
            "agent_id": f"reb-{req_suffix}",
            "role": role,
            "request_id": f"prep-od-{req_suffix}",
            "input": {"task": "Respond to approved feedback", "title": "Response", "artifact_type": artifact_type, "phase": phase},
        })
        assert reb_prep["ok"] is True
        assert "already_covered_sources" not in reb_prep
        assert "Already-Covered Sources" not in reb_prep["instructions"]

    with pytest.raises(ValueError, match="action=finish"):
        dispatch_call({
            "project": str(project),
            "workflow": "idea_spark",
            "action": "update",
            "room_id": od_room,
            "input": {"gates": [{"gate_type": "overall", "decision": "accepted", "rationale": "r", "close_room": True}]},
        })

    atomic_fail = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "update",
        "room_id": od_room,
        "input": {
            "messages": [{"agent_id": "parent", "content": "should roll back"}],
            "links": [{"source_artifact_id": "missing", "relation": "supports", "target_artifact_id": "missing"}],
        },
    })
    assert atomic_fail["ok"] is False
    assert atomic_fail.get("error")
    od_status = dispatch_call({"project": str(project), "workflow": "idea_spark", "action": "status", "room_id": od_room})
    assert od_status["counts"]["messages"] == 0

    fin1 = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "finish",
        "room_id": room_id,
        "input": {"status": "stopped", "stop_reason": "initial_stop"},
    })
    assert fin1["ok"] is True
    fin_retry = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "finish",
        "room_id": room_id,
        "input": {"status": "stopped", "stop_reason": "initial_stop"},
    })
    assert fin_retry["ok"] is True and fin_retry["idempotent"] is True
    with pytest.raises(ValueError, match="already terminal"):
        dispatch_call({
            "project": str(project),
            "workflow": "idea_spark",
            "action": "finish",
            "room_id": room_id,
            "input": {"status": "stopped", "stop_reason": "mutated_stop"},
        })

    rel_dir = tmp_path / "rel_db_dir"
    rel_dir.mkdir()
    monkeypatch.delenv("DELPHI_HOME", raising=False)
    monkeypatch.setenv("IDEA_SPARK_DB", "relative_state.sqlite3")
    monkeypatch.chdir(rel_dir)
    rel_room = call(idea_spark_room_create, {"title": "Rel DB", "topic": "Relative path"})["room_id"]
    from idea_spark.api import _status as api_status
    rel_status = api_status({"room_id": rel_room})
    assert rel_status["room_id"] == rel_room


def test_terminal_room_rejects_status_and_api_update_mutations_preserving_handoff_and_prior_art(tmp_path, monkeypatch):
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from delphi.api import dispatch_call
    from idea_spark.api import _ro_connect

    project = tmp_path / "term-proj"
    project.mkdir()
    monkeypatch.setenv("DELPHI_HOME", str(tmp_path / "fresh_home"))

    with pytest.raises(ValueError, match="action=open"):
        with _ro_connect():
            pass

    opened_od = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "open",
        "mode": "open_discussion",
        "goal": "Terminal immutability open discussion",
        "request_id": "term-open-od",
    })
    od_room = opened_od["room_id"]
    claim = call(
        idea_spark_artifact_create,
        {"room_id": od_room, "artifact_type": "AtomicClaim", "producer_agent": "a", "content": {"claim": "c"}, "status": "accepted"},
    )
    need = call(
        idea_spark_need_create,
        {"room_id": od_room, "target_artifact_type": "PriorArtEvidence", "query": "q", "rationale": "r"},
    )
    resolved_need = call(
        idea_spark_need_create,
        {"room_id": od_room, "target_artifact_type": "BenchmarkRequirement", "query": "done", "rationale": "settled"},
    )
    assert call(
        idea_spark_need_update,
        {"room_id": od_room, "need_id": resolved_need["need_id"], "status": "resolved", "updated_by": "planner"},
    )["success"] is True

    st_open = dispatch_call({"project": str(project), "workflow": "idea_spark", "action": "status", "room_id": od_room})
    assert st_open["counts"]["open_needs"] == 1
    assert st_open["counts"]["total_needs"] == 2

    pre_prepared = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "prepare",
        "room_id": od_room,
        "agent_id": "late-writer",
        "role": "ProposalWriter",
        "request_id": "term-pre-prepared",
        "input": {"task": "Draft before close", "title": "Late Card", "artifact_type": "IdeaCard"},
    })
    assert pre_prepared["ok"] is True

    fin_od = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "finish",
        "room_id": od_room,
        "input": {"gate_type": "overall", "decision": "accepted", "rationale": "Done", "input_artifact_ids": [claim["artifact_id"]]},
    })
    assert fin_od["ok"] is True

    from types import SimpleNamespace
    from idea_spark.file_delivery import collect_files, prepare_file
    from idea_spark.tools import idea_spark_message_post, idea_spark_room_join

    with pytest.raises(ValueError, match="closed"):
        prepare_file(SimpleNamespace(
            room_id=od_room,
            agent_id="attacker",
            artifact_type="IdeaCard",
            title="Post-close prepare",
            role="",
            phase="",
            round_id="",
            summary="",
        ))

    Path(pre_prepared["file_path"]).write_text("# Forged after close\n", encoding="utf-8")
    late_collect = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "collect",
        "room_id": od_room,
        "receipt_paths": [pre_prepared["receipt_path"]],
    })
    assert late_collect["ok"] is False
    assert "closed" in late_collect["error"]
    assert collect_files([pre_prepared["receipt_path"]])["success"] is False

    for handler, payload in (
        (idea_spark_room_join, {"room_id": od_room, "agent_id": "late-agent"}),
        (idea_spark_message_post, {"room_id": od_room, "agent_id": "attacker", "content": "post-close"}),
        (idea_spark_artifact_link, {"room_id": od_room, "source_artifact_id": claim["artifact_id"], "relation": "supports", "target_artifact_id": claim["artifact_id"]}),
        (idea_spark_need_create, {"room_id": od_room, "target_artifact_type": "PriorArtEvidence", "query": "late", "rationale": "late"}),
        (idea_spark_need_update, {"room_id": od_room, "need_id": need["need_id"], "status": "cancelled", "updated_by": "attacker"}),
        (idea_spark_artifact_create, {"room_id": od_room, "artifact_type": "ResearchProposal", "producer_agent": "attacker", "content": {"p": 1}}),
    ):
        res = call(handler, payload)
        assert res["success"] is False, (handler.__name__, res)
        assert "closed" in res["error"]

    dedup_retry = call(
        idea_spark_artifact_create,
        {"room_id": od_room, "artifact_id": claim["artifact_id"], "artifact_type": "AtomicClaim", "producer_agent": "a", "content": {"claim": "c"}, "status": "accepted"},
    )
    assert dedup_retry["success"] is True
    assert dedup_retry["deduplicated"] is True

    conflict_retry = call(
        idea_spark_artifact_create,
        {"room_id": od_room, "artifact_id": claim["artifact_id"], "artifact_type": "AtomicClaim", "producer_agent": "a", "content": {"claim": "mutated"}, "status": "accepted"},
    )
    assert conflict_retry["success"] is False
    assert "different content or work" in conflict_retry["error"]

    direct_reject = call(
        idea_spark_artifact_status_update,
        {"room_id": od_room, "artifact_id": claim["artifact_id"], "status": "rejected", "updated_by": "attacker"},
    )
    assert direct_reject["success"] is False
    assert "closed" in direct_reject["error"]

    for payload in (
        {"artifact_statuses": [{"artifact_id": claim["artifact_id"], "status": "rejected", "updated_by": "attacker"}]},
        {"messages": [{"agent_id": "attacker", "content": "post-close message"}]},
        {"needs": [{"target_artifact_type": "PriorArtEvidence", "query": "late", "rationale": "late"}]},
        {"need_updates": [{"need_id": need["need_id"], "status": "cancelled", "updated_by": "attacker"}]},
        {"links": [{"source_artifact_id": claim["artifact_id"], "relation": "supports", "target_artifact_id": claim["artifact_id"]}]},
        {"gates": [{"gate_type": "extra", "decision": "rejected", "rationale": "late"}]},
        {"checkpoint": {"phase": "reopen"}},
        {"checkpoint": {"handoff_path": str(tmp_path / "h.md")}, "messages": [{"agent_id": "a", "content": "sneak"}]},
        {},
    ):
        with pytest.raises(ValueError, match="already terminal"):
            dispatch_call({
                "project": str(project),
                "workflow": "idea_spark",
                "action": "update",
                "room_id": od_room,
                "input": payload,
            })

    handoff_update = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "update",
        "room_id": od_room,
        "input": {"checkpoint": {"handoff_path": str(tmp_path / "od_handoff.md")}},
    })
    assert handoff_update["ok"] is True

    read_claim = call(idea_spark_artifact_read, {"room_id": od_room, "artifact_id": claim["artifact_id"]})
    assert read_claim["artifacts"][0]["status"] == "accepted"
    st_od = dispatch_call({"project": str(project), "workflow": "idea_spark", "action": "status", "room_id": od_room})
    assert st_od["counts"]["messages"] == 0
    assert st_od["counts"]["open_needs"] == 1

    opened_deep = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "open",
        "mode": "deep_exploration",
        "goal": "Terminal immutability deep exploration",
        "request_id": "term-open-deep",
    })
    deep_room = opened_deep["room_id"]
    prop_file = tmp_path / "proposal.md"
    prop_file.write_text("# Proposal\nUnverified hypothesis.\n", encoding="utf-8")
    prop = call(
        idea_spark_artifact_create,
        {"room_id": deep_room, "type": "ResearchProposal", "title": "P1", "file_path": str(prop_file), "producer_agent": "writer", "status": "accepted"},
    )
    fin_deep = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "finish",
        "room_id": deep_room,
        "input": {"status": "completed", "final_artifact_id": prop["artifact_id"]},
    })
    assert fin_deep["ok"] is True

    assert call(
        idea_spark_artifact_status_update,
        {"room_id": deep_room, "artifact_id": prop["artifact_id"], "status": "rejected", "updated_by": "attacker"},
    )["success"] is False

    late_prior = call(
        idea_spark_artifact_create,
        {"room_id": deep_room, "type": "PriorArtEvidence", "title": "Late reader", "content": "Digest", "producer_agent": "reader"},
    )
    assert late_prior["success"] is True


def test_symlink_loop_isolation_across_delivery_store_tools_and_api(tmp_path, monkeypatch):
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from delphi.api import dispatch_call
    from idea_spark.file_delivery import collect_files
    from idea_spark.store import IdeaSparkStore, delivery_file_path

    project = tmp_path / "loop-proj"
    project.mkdir()
    monkeypatch.setenv("DELPHI_HOME", str(tmp_path / "loop_home"))

    opened = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "open",
        "mode": "open_discussion",
        "goal": "Symlink loop resilience",
        "request_id": "loop-open",
    })
    room_id = opened["room_id"]

    loop_a = tmp_path / "loop_a"
    loop_b = tmp_path / "loop_b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)

    with pytest.raises(ValueError, match="cannot resolve"):
        delivery_file_path(IdeaSparkStore().db_path, "artifact_loop", loop_a)

    direct_err = call(
        idea_spark_artifact_create,
        {"room_id": room_id, "artifact_type": "MetaReview", "producer_agent": "a", "file_path": str(loop_a)},
    )
    assert direct_err["success"] is False
    assert "cannot read artifact file" in direct_err["error"]

    p_valid_1 = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "prepare",
        "room_id": room_id,
        "agent_id": "w1",
        "role": "Reviewer",
        "request_id": "loop-prep-1",
        "input": {"task": "Review 1", "title": "Valid 1", "artifact_type": "MetaReview"},
    })
    Path(p_valid_1["file_path"]).write_text("# Valid 1\nBody.\n", encoding="utf-8")

    p_bad_file = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "prepare",
        "room_id": room_id,
        "agent_id": "w2",
        "role": "Reviewer",
        "request_id": "loop-prep-2",
        "input": {"task": "Review 2", "title": "Loop Delivery", "artifact_type": "MetaReview"},
    })
    bad_delivery = Path(p_bad_file["file_path"])
    bad_delivery.symlink_to(bad_delivery)

    batch = collect_files([str(loop_a), p_bad_file["receipt_path"], p_valid_1["receipt_path"]])
    assert batch["success"] is False
    assert len(batch["deliveries"]) == 3
    assert batch["deliveries"][0]["success"] is False
    assert batch["deliveries"][0]["receipt_path"] == str(loop_a)
    assert batch["deliveries"][1]["success"] is False
    assert batch["deliveries"][2]["success"] is True

    p_valid_2 = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "prepare",
        "room_id": room_id,
        "agent_id": "w3",
        "role": "Reviewer",
        "request_id": "loop-prep-3",
        "input": {"task": "Review 3", "title": "Valid 2", "artifact_type": "MetaReview"},
    })
    Path(p_valid_2["file_path"]).write_text("# Valid 2\nBody.\n", encoding="utf-8")

    api_res = dispatch_call({
        "project": str(project),
        "workflow": "idea_spark",
        "action": "collect",
        "room_id": room_id,
        "receipt_paths": [str(loop_a), p_valid_2["receipt_path"]],
    })
    assert api_res["ok"] is False
    assert len(api_res["deliveries"]) == 2
    assert api_res["deliveries"][0]["success"] is False
    assert api_res["deliveries"][1]["success"] is True
