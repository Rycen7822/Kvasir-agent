import json

import pytest

from idea_spark.tools import (
    idea_spark_artifact_create,
    idea_spark_artifact_link,
    idea_spark_artifact_status_update,
    idea_spark_gate_record,
    idea_spark_message_post,
    idea_spark_need_create,
    idea_spark_need_update,
    idea_spark_room_create,
    idea_spark_room_export,
)


REQUIRED_HEADINGS = [
    "# Idea-Spark Room Report",
    "## Executive verdict",
    "## Idea card",
    "## Claim-level novelty table",
    "## Accepted / rejected / gate / claim summary",
    "## Feasibility and experiment plan",
    "## Reviewer risks",
    "## Artifact lifecycle",
    "## Schema transitions",
    "## Open needs",
    "## Full transcript appendix",
]


def call(handler, payload):
    return json.loads(handler(payload))


def make_room(title="export room"):
    room = call(
        idea_spark_room_create,
        {"title": title, "topic": "baseline", "created_by": "parent"},
    )
    assert room["success"] is True
    return room["room_id"]


def create_artifact(room_id, artifact_type, content, title="artifact"):
    artifact = call(
        idea_spark_artifact_create,
        {
            "room_id": room_id,
            "artifact_type": artifact_type,
            "producer_agent": "agent-a",
            "title": title,
            "content": content,
        },
    )
    assert artifact["success"] is True
    return artifact


def export_markdown(room_id):
    exported = call(idea_spark_room_export, {"room_id": room_id, "format": "markdown"})
    assert exported["success"] is True
    return exported


@pytest.mark.parametrize(("mode", "final_type", "heading"), [
    ("deep_exploration", "ResearchProposal", "Research proposal"),
    ("breadth_exploration", "IdeaPortfolio", "Selected ideas"),
])
def test_exploration_export_records_lineage_and_files_without_acceptance_gate(temp_idea_spark_db, tmp_path, mode, final_type, heading):
    from idea_spark.workflow import save_checkpoint

    room_id = call(idea_spark_room_create, {"title": "Explore", "topic": "Method gap", "workflow_mode": mode})["room_id"]
    create_artifact(room_id, "GapAnalysis", {"gap": "A mechanism limitation"})
    first = create_artifact(room_id, "IdeaCard", {"intuition": "C1"})
    revised = create_artifact(room_id, "IdeaCard", {"intuition": "C2"})
    assert call(idea_spark_artifact_link, {"room_id": room_id, "source_artifact_id": revised["artifact_id"],
        "target_artifact_id": first["artifact_id"], "relation": "evolves_from"})["success"] is True
    path = tmp_path / "proposal.md"
    path.write_text("# Proposal\nPredictions are unverified.", encoding="utf-8")
    proposal = call(idea_spark_artifact_create, {"room_id": room_id, "type": final_type, "title": "Research handoff", "file_path": str(path), "producer_agent": "writer"})
    completion = {"status": "completed", "final_artifact_id": proposal["artifact_id"]}
    if mode == "breadth_exploration":
        card_path = tmp_path / "idea.md"
        card_path.write_text("# Idea\nUnverified mechanism with explicit assumptions.")
        card = call(idea_spark_artifact_create, {"room_id": room_id, "type": "IdeaCard", "title": "Idea",
            "file_path": str(card_path), "producer_agent": "ideator"})
        completion["selected_candidate_artifact_ids"] = [card["artifact_id"]]
    save_checkpoint(room_id, completion)
    exported = export_markdown(room_id)
    text = exported["markdown"]
    assert f"## {heading}" in text
    if mode == "breadth_exploration":
        assert str(card_path) in text
    assert str(path) in text
    assert f"`{revised['artifact_id']}` evolves_from `{first['artifact_id']}`" in text
    assert "Status: completed" in text
    assert exported["gate_count"] == 0


def test_export_contains_required_markdown_sections_before_artifacts_exist(temp_idea_spark_db):
    room_id = make_room("empty export")

    exported = export_markdown(room_id)

    assert exported["format"] == "markdown"
    assert exported["artifact_count"] == 0
    assert exported["gate_count"] == 0
    assert exported["open_need_count"] == 0
    for heading in REQUIRED_HEADINGS:
        assert heading in exported["markdown"]


def test_export_orders_all_required_sections(temp_idea_spark_db):
    room_id = make_room()

    markdown = export_markdown(room_id)["markdown"]

    positions = [markdown.index(heading) for heading in REQUIRED_HEADINGS]
    assert positions == sorted(positions)


def test_export_uses_gate_backed_statuses_for_verdict_inputs(temp_idea_spark_db):
    room_id = make_room()
    claim = create_artifact(room_id, "AtomicClaim", {"claim": "new optimizer improves stability"}, "stability claim")
    gate = call(
        idea_spark_gate_record,
        {
            "room_id": room_id,
            "gate_type": "novelty",
            "input_artifact_ids": [claim["artifact_id"]],
            "decision": "accepted",
            "score": {"novelty": 0.8},
            "rationale": "Gate-backed novelty rationale.",
            "created_by": "gatekeeper",
            "status_updates": [{"artifact_id": claim["artifact_id"], "status": "accepted"}],
        },
    )
    assert gate["success"] is True

    exported = export_markdown(room_id)

    assert exported["gate_count"] == 1
    assert "novelty" in exported["markdown"]
    assert "accepted" in exported["markdown"]
    assert "Gate-backed novelty rationale." in exported["markdown"]
    assert "stability claim" in exported["markdown"]


def test_export_includes_rejected_superseded_and_retracted_artifacts(temp_idea_spark_db):
    room_id = make_room()
    statuses = ["rejected", "superseded", "retracted"]
    for status in statuses:
        artifact = create_artifact(room_id, "AtomicClaim", {"claim": status}, f"{status} claim")
        updated = call(
            idea_spark_artifact_status_update,
            {"room_id": room_id, "artifact_id": artifact["artifact_id"], "status": status},
        )
        assert updated["success"] is True

    markdown = export_markdown(room_id)["markdown"]

    for status in statuses:
        assert f"{status} claim" in markdown
        assert status in markdown


def test_export_contains_open_needs_and_transcript_appendix(temp_idea_spark_db):
    room_id = make_room()
    need = call(
        idea_spark_need_create,
        {
            "room_id": room_id,
            "target_artifact_type": "PriorArtEvidence",
            "query": "nearest prior work for optimizer stability",
            "rationale": "Reviewer risk requires evidence.",
            "pressure_score": 0.7,
            "created_by": "agent-a",
        },
    )
    assert need["success"] is True
    posted = call(
        idea_spark_message_post,
        {
            "room_id": room_id,
            "round_id": "r1",
            "phase": "evidence",
            "agent_id": "agent-a",
            "content": "Need stronger prior-art evidence.",
        },
    )
    assert posted["success"] is True

    exported = export_markdown(room_id)

    assert exported["open_need_count"] == 1
    assert "nearest prior work for optimizer stability" in exported["markdown"]
    assert "Reviewer risk requires evidence." in exported["markdown"]
    assert "Need stronger prior-art evidence." in exported["markdown"]


def test_export_includes_discussion_trajectory_unresolved_needs_and_latest_gate(temp_idea_spark_db):
    room_id = make_room("trajectory export")
    idea = create_artifact(room_id, "IdeaCard", {"idea": "adaptive controller"}, "Adaptive controller idea")
    objection = create_artifact(room_id, "NoveltyObjection", {"attack": "closest baseline is similar"}, "Novelty attack")
    rebuttal = create_artifact(room_id, "Rebuttal", {"answer": "uses a different feedback signal"}, "Author rebuttal")
    revision = create_artifact(room_id, "RevisionPlan", {"change": "narrow claim and add ablation"}, "Improvement plan")
    experiment = create_artifact(room_id, "ExperimentPlan", {"plan": "run fixed-candidate ablation"}, "Ablation plan")
    scorecard = create_artifact(room_id, "ScoreCard", {"score": 0.62}, "Gate scorecard")
    for source, target, relation in [
        (objection, idea, "critiques"),
        (rebuttal, objection, "rebuts"),
        (revision, rebuttal, "supports"),
        (experiment, revision, "requires"),
        (scorecard, experiment, "supports"),
    ]:
        linked = call(
            idea_spark_artifact_link,
            {
                "room_id": room_id,
                "source_artifact_id": source["artifact_id"],
                "target_artifact_id": target["artifact_id"],
                "relation": relation,
            },
        )
        assert linked["success"] is True
    unresolved = call(
        idea_spark_need_create,
        {
            "room_id": room_id,
            "target_artifact_type": "PriorArtEvidence",
            "query": "unresolved official baseline evidence",
            "rationale": "Need remains open for final review.",
            "pressure_score": 0.8,
        },
    )
    assert unresolved["success"] is True
    resolved = call(
        idea_spark_need_create,
        {
            "room_id": room_id,
            "target_artifact_type": "BenchmarkRequirement",
            "query": "resolved benchmark protocol",
            "rationale": "Benchmark plan is now documented.",
            "pressure_score": 0.3,
        },
    )
    assert resolved["success"] is True
    updated = call(
        idea_spark_need_update,
        {"room_id": room_id, "need_id": resolved["need_id"], "status": "resolved", "updated_by": "planner"},
    )
    assert updated["success"] is True
    gate = call(
        idea_spark_gate_record,
        {
            "room_id": room_id,
            "gate_type": "overall",
            "decision": "needs_more_evidence",
            "input_artifact_ids": [scorecard["artifact_id"]],
            "rationale": "Latest gate requires stronger baseline evidence.",
            "decided_by": "gatekeeper",
            "metadata": {"round_id": "r4", "phase": "Gate", "max_rounds": 4},
        },
    )
    assert gate["success"] is True

    markdown = export_markdown(room_id)["markdown"]

    assert "Discussion trajectory" in markdown
    assert "Novelty attack" in markdown
    assert "Improvement plan" in markdown
    assert "Latest gate" in markdown
    assert "unresolved official baseline evidence" in markdown
    assert "status=open" in markdown
    assert "resolved benchmark protocol" in markdown
    assert "status=resolved" in markdown
    assert "Latest gate requires stronger baseline evidence." in markdown


def test_one_sided_verification_checkpoints_links_and_breadth_tiers_export(temp_idea_spark_db, tmp_path):
    from idea_spark.workflow import save_checkpoint

    room_id = call(
        idea_spark_room_create,
        {"title": "Breadth One-Sided", "topic": "Mechanism portfolio", "workflow_mode": "breadth_exploration"},
    )["room_id"]
    cards = {}
    for label in ("ready", "uncertain", "eliminated"):
        card_path = tmp_path / f"{label}.md"
        card_path.write_text(f"# {label} idea\nMechanism details.\n", encoding="utf-8")
        cards[label] = call(
            idea_spark_artifact_create,
            {
                "room_id": room_id,
                "type": "IdeaCard",
                "title": f"{label} card",
                "file_path": str(card_path),
                "producer_agent": "ideator",
            },
        )
    obj_a = create_artifact(room_id, "NoveltyObjection", {"issue": "exact overlap"}, "Overlap A")
    obj_b = create_artifact(room_id, "NoveltyObjection", {"issue": "same overlap"}, "Overlap B")
    val = create_artifact(room_id, "ObjectionValidation", {"assessment": "confirmed"}, "Validation")
    aud = create_artifact(room_id, "FeedbackAudit", {"route_rejection_upheld": True}, "Audit")
    for src, rel, dst in [
        (obj_b, "aliases", obj_a),
        (val, "validates", obj_a),
        (aud, "audits", val),
    ]:
        assert call(
            idea_spark_artifact_link,
            {"room_id": room_id, "source_artifact_id": src["artifact_id"], "relation": rel, "target_artifact_id": dst["artifact_id"]},
        )["success"] is True

    with pytest.raises(ValueError, match="termination_reason"):
        save_checkpoint(room_id, {"termination_reason": "bogus_reason"})
    with pytest.raises(ValueError, match="coverage_complete"):
        save_checkpoint(room_id, {"coverage_complete": "yes"})
    with pytest.raises(ValueError, match="cannot appear in both"):
        save_checkpoint(
            room_id,
            {
                "selected_candidate_artifact_ids": [cards["ready"]["artifact_id"]],
                "uncertain_candidate_artifact_ids": [cards["ready"]["artifact_id"]],
            },
        )

    portfolio_path = tmp_path / "portfolio.md"
    portfolio_path.write_text("# Portfolio\nTiered ideas.\n", encoding="utf-8")
    portfolio = call(
        idea_spark_artifact_create,
        {
            "room_id": room_id,
            "type": "IdeaPortfolio",
            "title": "Tiered portfolio",
            "file_path": str(portfolio_path),
            "producer_agent": "portfolio-writer",
        },
    )
    saved = save_checkpoint(
        room_id,
        {
            "status": "completed",
            "final_artifact_id": portfolio["artifact_id"],
            "selected_candidate_artifact_ids": [cards["ready"]["artifact_id"]],
            "uncertain_candidate_artifact_ids": [cards["uncertain"]["artifact_id"]],
            "eliminated_candidate_artifact_ids": [cards["eliminated"]["artifact_id"]],
            "audit_blocked_artifact_ids": [obj_b["artifact_id"]],
            "coverage_complete": False,
            "termination_reason": "audited_rejection",
        },
    )
    assert saved["is_terminal"] is True
    markdown = export_markdown(room_id)["markdown"]
    assert "Coverage complete: False" in markdown
    assert "Termination reason: audited_rejection" in markdown
    assert f"Audit-blocked artifacts: `{obj_b['artifact_id']}`" in markdown
    assert "### Uncertain / needs targeted check" in markdown
    assert "### Audited eliminations" in markdown
    assert f"`{val['artifact_id']}` validates `{obj_a['artifact_id']}`" in markdown
    assert f"`{aud['artifact_id']}` audits `{val['artifact_id']}`" in markdown
    assert f"`{obj_b['artifact_id']}` aliases `{obj_a['artifact_id']}`" in markdown
