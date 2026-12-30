import json
import re
from pathlib import Path

CANONICAL_TOOL_NAMES = {
    "idea_spark_room_create",
    "idea_spark_room_join",
    "idea_spark_room_status",
    "idea_spark_message_post",
    "idea_spark_message_read",
    "idea_spark_round_wait",
    "idea_spark_artifact_create",
    "idea_spark_artifact_read",
    "idea_spark_artifact_link",
    "idea_spark_artifact_status_update",
    "idea_spark_gate_record",
    "idea_spark_need_create",
    "idea_spark_need_update",
    "idea_spark_room_export",
}

NON_TOOL_IDEA_SPARK_NAMES = {
    "idea_spark_phase_ledger",
    "idea_spark_handoffs",
}



PACKAGE_ROOT = Path(__file__).resolve().parents[1]


def read_text(path):
    return (PACKAGE_ROOT / path).read_text(encoding="utf-8")


def skill_reference_texts():
    base = PACKAGE_ROOT / "resources/skills/idea-spark-usage"
    return [path.read_text(encoding="utf-8") for path in sorted((base / "references").rglob("*.md"))]


def test_examples_use_only_canonical_tool_names():
    text = "\n".join(
        [
            read_text("README.md"),
            read_text("resources/skills/idea-spark-usage/SKILL.md"),
            *skill_reference_texts(),
            read_text("examples/ml_idea_review_prompt.md"),
            read_text("examples/delegate_task_template.json"),
            read_text("examples/discussion_until_gate_template.json"),
        ]
    )
    mentioned = set(re.findall(r"\bidea_spark_[a-z_]+\b", text)) - NON_TOOL_IDEA_SPARK_NAMES

    assert CANONICAL_TOOL_NAMES <= mentioned
    assert mentioned <= CANONICAL_TOOL_NAMES
    assert "idea-spark_" not in text
    assert "old-prefix" not in text


def test_examples_include_gate_decision_before_final_consensus_rule():
    text = read_text("examples/ml_idea_review_prompt.md")

    assert text.index("idea_spark_gate_record") < text.index("no consensus without GateDecision")
    assert "no consensus without GateDecision" in text
    assert "message-only gate is not final" in text


def test_readme_and_bundled_skill_document_realtime_dashboard():
    readme = read_text("README.md")
    skill = read_text("resources/skills/idea-spark-usage/SKILL.md")
    cli_dashboard = read_text("resources/skills/idea-spark-usage/references/cli-dashboard.md")
    combined = f"{readme}\n{skill}\n{cli_dashboard}"

    assert "python3 dashboard.py" in combined
    assert "http://127.0.0.1:" in combined
    assert "read-only" in combined.lower()
    assert "EventSource" in combined or "SSE" in combined
    assert "subagent" in combined.lower()
    assert "EN" in combined
    assert "中文" in combined
    assert "local storage" in combined.lower()
    assert "room_delete_enabled" in combined


def test_examples_do_not_document_legacy_aliases_or_internal_execution():
    text = "\n".join(
        [
            read_text("README.md"),
            read_text("examples/ml_idea_review_prompt.md"),
            read_text("examples/delegate_task_template.json"),
            read_text("examples/discussion_until_gate_template.json"),
        ]
    ).lower()

    for forbidden in ["legacy alias", "automatic forwarding", "plugin-internal web", "plugin-internal terminal"]:
        assert forbidden not in text


def test_readme_and_prompt_document_discussion_until_gate_without_scheduler_claims():
    readme = read_text("README.md")
    prompt = read_text("examples/ml_idea_review_prompt.md")
    combined = f"{readme}\n{prompt}".lower()

    assert "local management dashboard" in readme
    assert "room_delete_enabled" in readme
    assert "purely read-only" not in readme.lower()
    for phase in [
        "r0/seed",
        "r1/review",
        "r2/rebuttal",
        "r3/re-review",
        "r4/gate",
        "final/handoff",
    ]:
        assert phase in prompt
    assert "Weakness / Feasibility Attack" not in prompt
    assert "idea_spark_phase_ledger.md" in prompt
    assert "current working directory" in prompt
    assert "audit ledger" in prompt
    assert "message-only gate is not final" in prompt
    for forbidden in ["plugin-internal agent launcher", "auto-spawn on message_post", "persistent child polling"]:
        assert forbidden not in combined


def test_discussion_until_gate_template_is_valid_cli_first_and_bounded():
    data = json.loads(read_text("examples/discussion_until_gate_template.json"))
    combined = f"{data['goal']}\n{data['context']}"

    assert data["role"] == "orchestrator"
    for phase in [
        "r0/seed",
        "r1/review",
        "r2/rebuttal",
        "r3/re-review",
        "r4/gate",
        "final/handoff",
    ]:
        assert phase in combined
    assert "Weakness / Feasibility Attack" not in combined
    assert "idea_spark_phase_ledger.md" in combined
    assert "stage checkpoint marker" in combined
    assert "current working directory" in combined
    assert "researcher-facing handoff" in combined
    assert "continues r1->r2->r3->r4" in combined
    assert "Parent must review the Gatekeeper file and call idea_spark_gate_record" in combined
    assert "do not call skill_manage" in combined.lower()
    assert "<ROOM_ID>" in combined
    assert "<IDEA_SUMMARY>" in combined


def test_bundled_workflow_references_resolve():
    base = PACKAGE_ROOT / "resources/skills/idea-spark-usage"
    for path in base.rglob("*.md"):
        for target in re.findall(r"\[[^\]]*\]\(([^)]+)\)", path.read_text(encoding="utf-8")):
            if target.startswith(("http://", "https://", "#")):
                continue
            assert (path.parent / target.split("#", 1)[0]).is_file(), (path, target)
