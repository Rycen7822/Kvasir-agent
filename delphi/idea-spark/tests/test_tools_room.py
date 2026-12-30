import json
import socket
import threading

from idea_spark.tools import (
    idea_spark_artifact_create,
    idea_spark_gate_record,
    idea_spark_message_post,
    idea_spark_message_read,
    idea_spark_need_create,
    idea_spark_need_update,
    idea_spark_room_create,
    idea_spark_room_join,
    idea_spark_room_status,
    idea_spark_round_wait,
)


def call(handler, payload):
    return json.loads(handler(payload))


def make_room(expected_agents=None):
    payload = {
        "title": "test room",
        "topic": "evaluate an ML idea",
        "created_by": "parent",
        "metadata": {},
    }
    if expected_agents is not None:
        payload["metadata"]["expected_agents"] = expected_agents
    result = call(idea_spark_room_create, payload)
    assert result["success"] is True
    return result["room_id"]


def test_room_modes_persist_and_legacy_metadata_defaults_open(temp_idea_spark_db):
    from idea_spark.store import IdeaSparkStore

    for mode in ("deep_exploration", "breadth_exploration"):
        room = call(idea_spark_room_create, {"title": "Explore", "topic": "A challenge", "workflow_mode": mode})
        assert room["workflow_mode"] == mode
        assert call(idea_spark_room_status, {"room_id": room["room_id"]})["workflow_mode"] == mode
    legacy = make_room()
    with IdeaSparkStore().connect() as conn:
        conn.execute("update rooms set metadata_json = '{}' where room_id = ?", (legacy,))
    status = call(idea_spark_room_status, {"room_id": legacy})
    assert status["workflow_mode"] == "open_discussion"
    assert status["workflow_state"] == {}
    assert status["is_terminal"] is False


def test_room_rejects_unknown_or_conflicting_modes(temp_idea_spark_db):
    unknown = call(idea_spark_room_create, {"title": "Unknown", "topic": "Test", "workflow_mode": "unsupported"})
    assert unknown["success"] is False
    conflict = call(idea_spark_room_create, {
        "title": "Conflict", "topic": "Test", "workflow_mode": "open_discussion",
        "metadata": {"workflow_mode": "deep_exploration"},
    })
    assert conflict["success"] is False

    for bad_status in ("gated", "completed", "stopped", "invalid", "", None, 123):
        res = call(idea_spark_room_create, {"title": "BadStatus", "topic": "Test", "status": bad_status})
        assert res["success"] is False, bad_status
        assert "already exists" not in res["error"]

    for bad_protocol in (None, "", "   ", 123):
        res = call(idea_spark_room_create, {"title": "BadProtocol", "topic": "Test", "protocol": bad_protocol})
        assert res["success"] is False, bad_protocol
        assert "already exists" not in res["error"]


def test_exploration_candidate_gate_cannot_close_workflow(temp_idea_spark_db):
    for mode in ("deep_exploration", "breadth_exploration"):
        room = call(idea_spark_room_create, {"title": "Explore", "topic": "Test", "workflow_mode": mode})
        gate = {"room_id": room["room_id"], "gate_type": "candidate", "decision": "needs_more_evidence",
                "rationale": "Transfer remains uncertain", "input_artifact_ids": [], "close_room": True}
        assert call(idea_spark_gate_record, gate)["success"] is False
        status = call(idea_spark_room_status, {"room_id": room["room_id"]})
        assert status["counts"]["gates"] == 0
        gate["close_room"] = False
        assert call(idea_spark_gate_record, gate)["success"] is True
        status = call(idea_spark_room_status, {"room_id": room["room_id"]})
        assert status["status"] == "open"
        assert status["has_terminal_gate"] is False


def test_room_create_returns_dashboard_room_url(temp_idea_spark_db):
    result = call(
        idea_spark_room_create,
        {"room_id": "room_with.dots-1", "title": "link room", "topic": "surface dashboard link", "created_by": "parent"},
    )

    assert result["success"] is True
    assert result["dashboard_url"] == "http://127.0.0.1:8765/"
    assert result["room_url"] == "http://127.0.0.1:8765/room/room_with.dots-1"

    for bad_id in ("room with spaces", "../escape", "/tmp/escape", ".", "..", "a/b", "a..b", ""):
        rejected = call(
            idea_spark_room_create,
            {"room_id": bad_id, "title": "bad", "topic": "bad"},
        )
        assert rejected["success"] is False, bad_id


def test_room_create_accepts_custom_dashboard_base_url(temp_idea_spark_db):
    result = call(
        idea_spark_room_create,
        {
            "room_id": "custom-link-room",
            "title": "custom link room",
            "topic": "surface actual dashboard port",
            "created_by": "parent",
            "dashboard_base_url": "http://127.0.0.1:8879/",
        },
    )

    assert result["success"] is True
    assert result["dashboard_url"] == "http://127.0.0.1:8879/"
    assert result["room_url"] == "http://127.0.0.1:8879/room/custom-link-room"


def _unused_localhost_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_room_create_can_check_and_warn_when_dashboard_link_is_unreachable(temp_idea_spark_db):
    port = _unused_localhost_port()

    result = call(
        idea_spark_room_create,
        {
            "room_id": "dead-link-room",
            "title": "dead link room",
            "topic": "do not imply an unchecked URL is openable",
            "created_by": "parent",
            "dashboard_base_url": f"http://127.0.0.1:{port}",
            "check_dashboard": True,
        },
    )

    assert result["success"] is True
    assert result["dashboard_checked"] is True
    assert result["dashboard_reachable"] is False
    assert "dashboard link is not reachable" in result["dashboard_warning"]


def test_room_create_can_check_reachable_dashboard_link(temp_idea_spark_db):
    from idea_spark import dashboard

    server = dashboard.create_server("127.0.0.1", 0, db_path=temp_idea_spark_db)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    address = server.server_address
    host = str(address[0])
    port = int(address[1])
    try:
        result = call(
            idea_spark_room_create,
            {
                "room_id": "live-link-room",
                "title": "live link room",
                "topic": "prove dashboard link is openable",
                "created_by": "parent",
                "dashboard_base_url": f"http://{host}:{port}",
                "check_dashboard": True,
            },
        )
    finally:
        server.shutdown()
        server.server_close()

    assert result["success"] is True
    assert result["dashboard_checked"] is True
    assert result["dashboard_reachable"] is True
    assert "dashboard_warning" not in result


def test_room_create_validates_dashboard_base_url_and_loopback_check(temp_idea_spark_db):
    for bad_url in (
        "file:///etc/passwd",
        "ftp://127.0.0.1:8765",
        "javascript:alert(1)",
        "",
        "http://127.0.0.1:99999",
        "http://user:pass@127.0.0.1:8765",
        "http://127.0.0.1:8765?x=1",
        "http://127.0.0.1:8765#frag",
    ):
        res = call(
            idea_spark_room_create,
            {"room_id": "bad-url-room", "title": "bad", "topic": "bad", "dashboard_base_url": bad_url},
        )
        assert res["success"] is False, bad_url
        res_checked = call(
            idea_spark_room_create,
            {
                "room_id": "bad-url-room",
                "title": "bad",
                "topic": "bad",
                "dashboard_base_url": bad_url,
                "check_dashboard": True,
            },
        )
        assert res_checked["success"] is False, bad_url

    for remote_url in ("http://example.com:8765", "http://169.254.169.254", "https://internal.corp:8765"):
        blocked = call(
            idea_spark_room_create,
            {
                "room_id": "ssrf-room",
                "title": "ssrf",
                "topic": "ssrf",
                "dashboard_base_url": remote_url,
                "check_dashboard": True,
            },
        )
        assert blocked["success"] is False, remote_url
        blocked_meta = call(
            idea_spark_room_create,
            {
                "room_id": "ssrf-room",
                "title": "ssrf",
                "topic": "ssrf",
                "metadata": {"dashboard_base_url": remote_url},
                "check_dashboard": True,
            },
        )
        assert blocked_meta["success"] is False, remote_url

    assert call(idea_spark_room_status, {"room_id": "bad-url-room"})["success"] is False
    assert call(idea_spark_room_status, {"room_id": "ssrf-room"})["success"] is False

    unchecked_https = call(
        idea_spark_room_create,
        {
            "room_id": "remote-unchecked",
            "title": "remote",
            "topic": "unchecked https display url",
            "dashboard_base_url": "https://dashboard.example.com/",
        },
    )
    assert unchecked_https["success"] is True
    assert unchecked_https["dashboard_url"] == "https://dashboard.example.com/"
    assert unchecked_https["dashboard_checked"] is False

    port = _unused_localhost_port()
    for host in ("localhost", "[::1]"):
        checked = call(
            idea_spark_room_create,
            {
                "title": f"loopback {host}",
                "topic": "loopback check allowed",
                "dashboard_base_url": f"http://{host}:{port}",
                "check_dashboard": True,
                "dashboard_timeout_s": 0.05,
            },
        )
        assert checked["success"] is True
        assert checked["dashboard_checked"] is True


def test_room_create_join_post_read_round_trip(temp_idea_spark_db):
    room_id = make_room(["agent-a"])

    joined = call(
        idea_spark_room_join,
        {"room_id": room_id, "agent_id": "agent-a", "role": "PriorArtBreaker", "display_name": "A"},
    )
    assert joined["success"] is True
    assert joined["status"] == "joined"

    posted = call(
        idea_spark_message_post,
        {
            "room_id": room_id,
            "round_id": "r1",
            "phase": "ideation",
            "agent_id": "agent-a",
            "role": "PriorArtBreaker",
            "content": "Claim needs prior-art check.",
            "artifact_ids": ["artifact-1"],
        },
    )
    assert posted["success"] is True
    assert isinstance(posted["message_id"], int)

    read = call(idea_spark_message_read, {"room_id": room_id})
    assert read["success"] is True
    assert read["messages"][0]["content"] == "Claim needs prior-art check."
    assert read["messages"][0]["artifact_ids"] == ["artifact-1"]


def test_round_wait_completes_when_expected_agents_arrive(temp_idea_spark_db):
    room_id = make_room(["agent-a", "agent-b"])
    for agent in ["agent-a", "agent-b"]:
        call(
            idea_spark_message_post,
            {
                "room_id": room_id,
                "round_id": "r1",
                "phase": "critique",
                "agent_id": agent,
                "content": f"{agent} arrived",
            },
        )

    waited = call(
        idea_spark_round_wait,
        {"room_id": room_id, "round_id": "r1", "phase": "critique", "timeout_s": 0.01},
    )

    assert waited["success"] is True
    assert waited["status"] == "complete"
    assert waited["arrived_agents"] == ["agent-a", "agent-b"]
    assert waited["missing_agents"] == []


def test_round_wait_times_out_without_deadlock_and_returns_partial_state(temp_idea_spark_db):
    room_id = make_room(["agent-a", "agent-b"])
    call(
        idea_spark_message_post,
        {
            "room_id": room_id,
            "round_id": "r1",
            "phase": "critique",
            "agent_id": "agent-a",
            "content": "only one agent arrived",
        },
    )

    waited = call(
        idea_spark_round_wait,
        {"room_id": room_id, "round_id": "r1", "phase": "critique", "timeout_s": 0.01},
    )

    assert waited["success"] is True
    assert waited["status"] == "timeout"
    assert waited["arrived_agents"] == ["agent-a"]
    assert waited["missing_agents"] == ["agent-b"]
    assert "continue with partial state" in waited["instruction"]


def test_round_wait_allows_round_only_parent_barrier(temp_idea_spark_db):
    room_id = make_room(["prior-art-breaker", "experiment-planner"])
    call(
        idea_spark_message_post,
        {
            "room_id": room_id,
            "round_id": "r1",
            "phase": "novelty_attack",
            "agent_id": "prior-art-breaker",
            "content": "prior art arrived",
        },
    )
    call(
        idea_spark_message_post,
        {
            "room_id": room_id,
            "round_id": "r1",
            "phase": "feasibility_attack",
            "agent_id": "experiment-planner",
            "content": "experiment plan arrived",
        },
    )

    waited = call(
        idea_spark_round_wait,
        {"room_id": room_id, "round_id": "r1", "expected_agents": ["prior-art-breaker", "experiment-planner"], "timeout_s": 0.01},
    )

    assert waited["success"] is True
    assert waited["status"] == "complete"
    assert waited["arrived_agents"] == ["prior-art-breaker", "experiment-planner"]
    assert waited["missing_agents"] == []
    assert waited["phase_filter"] == "*"


def test_round_wait_accepts_explicit_multi_phase_barrier(temp_idea_spark_db):
    room_id = make_room(["prior", "planner", "author"])
    for agent, phase in [("prior", "novelty_attack"), ("planner", "feasibility_attack")]:
        call(
            idea_spark_message_post,
            {"room_id": room_id, "round_id": "r1", "phase": phase, "agent_id": agent, "content": f"{agent} arrived"},
        )

    waited = call(
        idea_spark_round_wait,
        {"room_id": room_id, "round_id": "r1", "phases": ["novelty_attack", "feasibility_attack"], "expected_agents": ["prior", "planner"], "timeout_s": 0.01},
    )

    assert waited["success"] is True
    assert waited["status"] == "complete"
    assert waited["arrived_agents"] == ["prior", "planner"]
    assert waited["phase_filter"] == ["novelty_attack", "feasibility_attack"]


def test_round_wait_uses_per_call_expected_agents_without_mutating_room_metadata(temp_idea_spark_db):
    room_id = make_room(["prior", "feasibility", "author", "gatekeeper"])
    call(
        idea_spark_message_post,
        {
            "room_id": room_id,
            "round_id": "r2",
            "phase": "rebuttal",
            "agent_id": "author",
            "content": "author rebuttal arrived",
        },
    )

    waited = call(
        idea_spark_round_wait,
        {
            "room_id": room_id,
            "round_id": "r2",
            "phase": "rebuttal",
            "expected_agents": ["author"],
            "timeout_s": 0.01,
        },
    )

    assert waited["success"] is True
    assert waited["status"] == "complete"
    assert waited["arrived_agents"] == ["author"]
    assert waited["missing_agents"] == []

    status = call(idea_spark_room_status, {"room_id": room_id})
    assert status["expected_agents"] == ["prior", "feasibility", "author", "gatekeeper"]
    assert status["missing_expected_agents"] == ["prior", "feasibility", "author", "gatekeeper"]


def test_message_read_filters_and_limit_cap(temp_idea_spark_db):
    room_id = make_room()
    for i in range(205):
        call(
            idea_spark_message_post,
            {
                "room_id": room_id,
                "round_id": "r1" if i % 2 == 0 else "r2",
                "phase": "phase-a" if i % 2 == 0 else "phase-b",
                "agent_id": "agent-a" if i % 2 == 0 else "agent-b",
                "content": f"message {i}",
            },
        )

    capped = call(idea_spark_message_read, {"room_id": room_id, "limit": 999})
    assert capped["success"] is True
    assert len(capped["messages"]) == 200

    filtered = call(
        idea_spark_message_read,
        {"room_id": room_id, "round_id": "r1", "phase": "phase-a", "agent_id": "agent-a"},
    )
    assert filtered["success"] is True
    assert filtered["messages"]
    assert all(msg["round_id"] == "r1" for msg in filtered["messages"])
    assert all(msg["phase"] == "phase-a" for msg in filtered["messages"])
    assert all(msg["agent_id"] == "agent-a" for msg in filtered["messages"])


def test_message_read_supports_after_message_id_and_order(temp_idea_spark_db):
    room_id = make_room()
    message_ids = []
    for i in range(5):
        posted = call(
            idea_spark_message_post,
            {"room_id": room_id, "round_id": "r1", "phase": "review", "agent_id": "agent-a", "content": f"message {i}"},
        )
        message_ids.append(posted["message_id"])

    ascending = call(
        idea_spark_message_read,
        {"room_id": room_id, "after_message_id": message_ids[1], "order": "asc"},
    )

    assert ascending["success"] is True
    assert [msg["message_id"] for msg in ascending["messages"]] == message_ids[2:]
    assert ascending["next_cursor"]["last_message_id"] == message_ids[-1]

    descending = call(
        idea_spark_message_read,
        {"room_id": room_id, "after_message_id": message_ids[1], "order": "desc"},
    )

    assert descending["success"] is True
    assert [msg["message_id"] for msg in descending["messages"]] == list(reversed(message_ids[2:]))
    assert descending["next_cursor"]["last_message_id"] == message_ids[-1]

    invalid = call(idea_spark_message_read, {"room_id": room_id, "order": "sideways"})
    assert invalid["success"] is False


def test_room_status_reports_missing_expected_agents(temp_idea_spark_db):
    room_id = make_room(["agent-a", "agent-b"])
    call(idea_spark_room_join, {"room_id": room_id, "agent_id": "agent-a", "role": "PriorArtBreaker"})
    call(
        idea_spark_message_post,
        {"room_id": room_id, "round_id": "r1", "phase": "start", "agent_id": "agent-a", "content": "hello"},
    )

    status = call(idea_spark_room_status, {"room_id": room_id})

    assert status["success"] is True
    assert status["counts"]["participants"] == 1
    assert status["counts"]["messages"] == 1
    assert status["counts"]["artifacts"] == 0
    assert status["expected_agents"] == ["agent-a", "agent-b"]
    assert status["joined_agents"] == ["agent-a"]
    assert status["missing_expected_agents"] == ["agent-b"]


def test_room_status_reports_latest_gate_terminal_flag_open_need_summary_and_cursors(temp_idea_spark_db):
    room_id = make_room(["agent-a", "agent-b"])
    call(idea_spark_room_join, {"room_id": room_id, "agent_id": "agent-a", "role": "PriorArtBreaker"})
    first_message = call(
        idea_spark_message_post,
        {"room_id": room_id, "round_id": "r1", "phase": "review", "agent_id": "agent-a", "content": "first"},
    )
    latest_message = call(
        idea_spark_message_post,
        {"room_id": room_id, "round_id": "r1", "phase": "review", "agent_id": "agent-b", "content": "second"},
    )
    assert latest_message["message_id"] > first_message["message_id"]

    need = call(
        idea_spark_need_create,
        {
            "room_id": room_id,
            "target_artifact_type": "PriorArtEvidence",
            "query": "find prior art",
            "rationale": "novelty pressure",
            "pressure_score": 0.8,
        },
    )
    assert need["success"] is True

    artifact = call(
        idea_spark_artifact_create,
        {
            "room_id": room_id,
            "artifact_type": "AtomicClaim",
            "producer_agent": "agent-a",
            "title": "claim",
            "content": {"claim": "A improves B"},
        },
    )
    assert artifact["success"] is True

    gate = call(
        idea_spark_gate_record,
        {
            "room_id": room_id,
            "gate_type": "novelty",
            "decision": "needs_more_evidence",
            "input_artifact_ids": [artifact["artifact_id"]],
            "rationale": "Need stronger prior-art evidence.",
            "created_by": "gatekeeper",
            "close_room": True,
        },
    )
    assert gate["success"] is True

    status = call(idea_spark_room_status, {"room_id": room_id})

    assert status["success"] is True
    assert status["expected_agents"] == ["agent-a", "agent-b"]
    assert status["joined_agents"] == ["agent-a"]
    assert status["missing_expected_agents"] == ["agent-b"]
    assert status["latest_gate"]["gate_id"] == gate["gate_id"]
    assert status["latest_gate"]["decision"] == "needs_more_evidence"
    assert status["latest_gate"]["input_artifact_ids"] == [artifact["artifact_id"]]
    assert status["has_terminal_gate"] is True
    assert status["open_need_summary"]["open"] == 1
    assert status["open_need_summary"]["claimed"] == 0
    assert status["open_need_summary"]["resolved"] == 0
    assert status["cursors"]["last_message_id"] == latest_message["message_id"]
    assert status["cursors"]["last_artifact_updated_at"]
    assert status["cursors"]["last_gate_created_at"]
    assert status["cursors"]["last_need_updated_at"]


def test_room_status_counts_open_needs_as_unresolved_and_total_needs_as_all_rows(temp_idea_spark_db):
    room_id = make_room()
    open_need = call(
        idea_spark_need_create,
        {
            "room_id": room_id,
            "target_artifact_type": "PriorArtEvidence",
            "query": "find close prior art",
            "rationale": "novelty gap",
        },
    )
    resolved_need = call(
        idea_spark_need_create,
        {
            "room_id": room_id,
            "target_artifact_type": "BenchmarkRequirement",
            "query": "settled benchmark question",
            "rationale": "baseline setup gap",
        },
    )
    call(
        idea_spark_need_update,
        {"room_id": room_id, "need_id": resolved_need["need_id"], "status": "resolved", "updated_by": "planner"},
    )

    status = call(idea_spark_room_status, {"room_id": room_id})

    assert status["success"] is True
    assert status["counts"]["open_needs"] == 1
    assert status["counts"]["total_needs"] == 2
    assert status["open_need_summary"]["open"] == 1
    assert status["open_need_summary"]["resolved"] == 1

    call(
        idea_spark_need_update,
        {"room_id": room_id, "need_id": open_need["need_id"], "status": "resolved", "updated_by": "planner"},
    )
    resolved_status = call(idea_spark_room_status, {"room_id": room_id})

    assert resolved_status["counts"]["open_needs"] == 0
    assert resolved_status["counts"]["total_needs"] == 2
