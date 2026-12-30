import json
import sqlite3
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from idea_spark.tools import (
    idea_spark_artifact_create,
    idea_spark_gate_record,
    idea_spark_message_post,
    idea_spark_need_create,
    idea_spark_need_update,
    idea_spark_room_create,
    idea_spark_room_join,
)


def call(handler, payload):
    result = json.loads(handler(payload))
    assert result["success"] is True, result
    return result


@pytest.mark.parametrize(("mode", "final_type"), [
    ("deep_exploration", "ResearchProposal"), ("breadth_exploration", "IdeaPortfolio"),
])
def test_exploration_snapshot_uses_parent_phase_and_refreshes_checkpoint_only_changes(temp_idea_spark_db, tmp_path, mode, final_type):
    from idea_spark.dashboard import DashboardReader
    from idea_spark.workflow import save_checkpoint

    room_id = call(idea_spark_room_create, {"title": "Explore", "topic": "Mechanism", "workflow_mode": mode})["room_id"]
    reader = DashboardReader(temp_idea_spark_db)
    assert reader.room_snapshot(room_id)["current_phase"] == "framing"
    save_checkpoint(room_id, {"phase": "review", "candidate_label": "C1"})
    before = reader.room_snapshot(room_id)
    save_checkpoint(room_id, {"phase": "write", "next_action": "write_proposal"})
    after = reader.room_snapshot(room_id)
    assert before["counts"] == after["counts"]
    assert before["cursor"] != after["cursor"]
    assert after["current_phase"] == "write"
    path = tmp_path / "proposal.md"
    path.write_text("# Proposal\nExperiments have not run.", encoding="utf-8")
    proposal = call(idea_spark_artifact_create, {"room_id": room_id, "type": final_type, "title": "Final delivery",
        "file_path": str(path), "producer_agent": "writer"})
    completion = {"status": "completed", "final_artifact_id": proposal["artifact_id"]}
    if mode == "breadth_exploration":
        card_path = tmp_path / "idea.md"
        card_path.write_text("# Idea\nMechanism and assumptions; not experimentally tested.")
        card = call(idea_spark_artifact_create, {"room_id": room_id, "type": "IdeaCard", "title": "Idea",
            "file_path": str(card_path), "producer_agent": "ideator"})
        completion["selected_candidate_artifact_ids"] = [card["artifact_id"]]
    save_checkpoint(room_id, completion)
    call(idea_spark_artifact_create, {"room_id": room_id, "type": "PriorArtEvidence", "title": "Late reader",
        "content": "Method details", "metadata": {"phase": "reading"}, "producer_agent": "reader"})
    final = reader.room_snapshot(room_id, limit=1)
    assert final["current_phase"] == "completed"
    assert final["workflow_mode"] == mode
    assert final["final_artifact"]["file_path"] == str(path)
    assert final["artifacts"][0]["artifact_id"] != proposal["artifact_id"]
    assert reader.list_rooms()[0]["is_terminal"] is True


def seed_room():
    room = call(
        idea_spark_room_create,
        {
            "room_id": "dashboard-room",
            "title": "Dashboard Room",
            "topic": "Watch subagents debate in real time",
            "created_by": "parent",
            "metadata": {"expected_agents": ["prior", "feasibility"]},
        },
    )
    call(
        idea_spark_room_join,
        {
            "room_id": room["room_id"],
            "agent_id": "prior",
            "role": "PriorArtBreaker",
            "display_name": "Prior Art Breaker",
        },
    )
    call(
        idea_spark_room_join,
        {
            "room_id": room["room_id"],
            "agent_id": "feasibility",
            "role": "FeasibilityBreaker",
            "display_name": "Feasibility Breaker",
        },
    )
    artifact = call(
        idea_spark_artifact_create,
        {
            "room_id": room["room_id"],
            "type": "AtomicClaim",
            "title": "Claim from prior",
            "content": "## Novelty note\n\n- Nearest prior art challenges the **novelty** claim.",
            "created_by": "prior",
            "metadata": {"tags": ["novelty", "prior-art"]},
        },
    )
    feasibility_artifact = call(
        idea_spark_artifact_create,
        {
            "room_id": room["room_id"],
            "type": "ExperimentPlan",
            "title": "Feasibility plan",
            "content": {"plan": "Run a fixed-candidate ablation."},
            "created_by": "feasibility",
            "metadata": {"tags": ["experiment"]},
        },
    )
    call(
        idea_spark_message_post,
        {
            "room_id": room["room_id"],
            "round_id": "r1",
            "phase": "review",
            "agent_id": "prior",
            "role": "PriorArtBreaker",
            "content": "I found a close prior-art match; recording an AtomicClaim.",
            "artifact_ids": [artifact["artifact_id"]],
        },
    )
    call(
        idea_spark_message_post,
        {
            "room_id": room["room_id"],
            "round_id": "r1",
            "phase": "review",
            "agent_id": "feasibility",
            "role": "FeasibilityBreaker",
            "content": "Feasibility depends on a fixed-candidate benchmark.",
            "artifact_ids": [feasibility_artifact["artifact_id"]],
        },
    )
    call(
        idea_spark_need_create,
        {
            "room_id": room["room_id"],
            "target_artifact_type": "PriorArtEvidence",
            "query": "Find the closest paper and official implementation.",
            "rationale": "The live monitor should show unresolved needs.",
            "pressure_score": 0.7,
            "created_by": "prior",
        },
    )
    call(
        idea_spark_gate_record,
        {
            "room_id": room["room_id"],
            "gate_type": "smoke",
            "input_artifact_ids": [artifact["artifact_id"]],
            "decision": "needs_more_evidence",
            "rationale": "Need feasibility evidence before accepting.",
            "decided_by": "gatekeeper",
        },
    )
    return room["room_id"], artifact["artifact_id"]


def read_json(url):
    with urllib.request.urlopen(url, timeout=5) as response:
        assert response.status == 200
        return json.loads(response.read().decode("utf-8"))


def request_json(url, *, method="GET"):
    request = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(request, timeout=5) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


def read_http_error_json(url, *, method="GET"):
    request = urllib.request.Request(url, method=method)
    try:
        urllib.request.urlopen(request, timeout=5)
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))
    raise AssertionError(f"{method} {url} should have failed")


def read_text(url):
    with urllib.request.urlopen(url, timeout=5) as response:
        assert response.status == 200
        return response.read().decode("utf-8")


def start_server(dashboard, db_path):
    server = dashboard.create_server("127.0.0.1", 0, db_path=db_path)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    return server, f"http://{host}:{port}"


def test_dashboard_reader_lists_rooms_and_builds_live_snapshot(temp_idea_spark_db):
    from idea_spark.dashboard import DashboardReader

    room_id, artifact_id = seed_room()
    reader = DashboardReader(temp_idea_spark_db)

    rooms = reader.list_rooms()
    assert [room["room_id"] for room in rooms] == [room_id]
    assert rooms[0]["counts"] == {"participants": 2, "messages": 2, "artifacts": 3, "gates": 1, "open_needs": 1, "total_needs": 1}

    snapshot = reader.room_snapshot(room_id)
    assert snapshot["success"] is True
    assert snapshot["room"]["title"] == "Dashboard Room"
    assert snapshot["participants"][0]["agent_id"] == "feasibility"
    assert snapshot["missing_expected_agents"] == []
    assert snapshot["messages"][0]["content"].startswith("I found a close prior-art match")
    assert snapshot["artifacts"][0]["artifact_id"] == artifact_id
    assert snapshot["artifacts"][0]["content_text"].startswith("## Novelty note")
    assert "{\"text\"" not in snapshot["artifacts"][0]["content_text"]
    assert any(event["kind"] == "message" for event in snapshot["timeline"])
    assert any(event["kind"] == "artifact" for event in snapshot["timeline"])
    assert any(event["kind"] == "gate" for event in snapshot["timeline"])
    assert any(event["kind"] == "open_need" for event in snapshot["timeline"])
    assert any(event["actor"] == "feasibility" for event in snapshot["timeline"])
    assert "novelty" in snapshot["filter_options"]["tags"]
    assert "artifact:AtomicClaim" in snapshot["filter_options"]["tags"]
    assert "phase:review" in snapshot["filter_options"]["tags"]
    assert snapshot["filter_options"]["agents"] == ["feasibility", "gatekeeper", "prior"]
    assert snapshot["cursor"]["messages"] == 2


def test_dashboard_reader_exposes_discussion_gate_and_need_state(temp_idea_spark_db):
    from idea_spark.dashboard import DashboardReader

    room_id, artifact_id = seed_room()
    claimed = call(
        idea_spark_need_create,
        {
            "room_id": room_id,
            "target_artifact_type": "BenchmarkRequirement",
            "query": "Claimed benchmark gap",
            "rationale": "Needs a benchmark owner.",
            "pressure_score": 0.4,
            "created_by": "feasibility",
        },
    )
    call(
        idea_spark_need_update,
        {
            "room_id": room_id,
            "need_id": claimed["need_id"],
            "status": "claimed",
            "claimed_by_agent": "feasibility",
            "updated_by": "feasibility",
        },
    )
    resolved = call(
        idea_spark_need_create,
        {
            "room_id": room_id,
            "target_artifact_type": "PriorArtEvidence",
            "query": "Resolved prior-art gap",
            "rationale": "Need has an answer.",
            "pressure_score": 0.2,
            "created_by": "prior",
        },
    )
    call(
        idea_spark_need_update,
        {
            "room_id": room_id,
            "need_id": resolved["need_id"],
            "status": "resolved",
            "updated_by": "prior",
        },
    )
    call(
        idea_spark_gate_record,
        {
            "room_id": room_id,
            "gate_type": "final",
            "input_artifact_ids": [artifact_id],
            "decision": "needs_more_evidence",
            "rationale": "Latest gate with phase metadata.",
            "decided_by": "gatekeeper",
            "metadata": {"round_id": "r4", "phase": "Gate", "max_rounds": 4},
            "close_room": True,
        },
    )

    snapshot = DashboardReader(temp_idea_spark_db).room_snapshot(room_id)

    assert snapshot["latest_gate"]["decision"] == "needs_more_evidence"
    assert snapshot["has_terminal_gate"] is True
    assert snapshot["open_need_summary"]["open"] == 1
    assert snapshot["open_need_summary"]["claimed"] == 1
    assert snapshot["open_need_summary"]["resolved"] == 1
    assert snapshot["current_phase"] == "Gate"
    assert snapshot["cursor"]["last_message_id"] == 2
    assert snapshot["cursor"]["last_artifact_updated_at"] is not None
    assert snapshot["cursor"]["last_gate_created_at"] is not None
    assert snapshot["cursor"]["last_need_updated_at"] is not None


def test_dashboard_reader_handles_missing_database_without_writes(tmp_path):
    from idea_spark.dashboard import DashboardReader

    missing = tmp_path / "missing.sqlite3"
    reader = DashboardReader(missing)

    assert reader.list_rooms() == []
    snapshot = reader.room_snapshot("unknown")
    assert snapshot["success"] is False
    assert snapshot["error"] == "database not found"
    assert not missing.exists()


def test_dashboard_http_serves_health_html_json_sse_and_rejects_mutations(temp_idea_spark_db):
    from idea_spark import dashboard

    room_id, _ = seed_room()
    artifact_id = "artifact_dashboard_file_1"
    delivery_dir = temp_idea_spark_db.parent / "deliveries" / artifact_id
    delivery_dir.mkdir(parents=True, exist_ok=True)
    delivered = delivery_dir / "result.md"
    full_body = "# Complete review\n" + "Independent finding.\n" * 1500
    delivered.write_text(full_body, encoding="utf-8")
    registered = call(idea_spark_artifact_create, {"room_id": room_id, "artifact_id": artifact_id, "artifact_type": "MetaReview",
        "producer_agent": "file-reviewer", "title": "Complete review", "file_path": str(delivered)})
    artifact_id = registered["artifact_id"]
    server, base_url = start_server(dashboard, temp_idea_spark_db)
    try:
        file_url = f"{base_url}/api/rooms/{room_id}/artifacts/{artifact_id}/file"
        result = read_json(file_url)
        assert result["file_path"] == str(delivered)
        assert result["content_text"] == full_body
        wrong_room = read_http_error_json(f"{base_url}/api/rooms/other/artifacts/{artifact_id}/file")
        assert wrong_room[0] == 404
        assert "content_text" not in wrong_room[1]
        health = read_json(f"{base_url}/health")
        assert health["status"] == "ok"
        assert health["read_only"] is False
        assert health["room_delete_enabled"] is True
        rooms = read_json(f"{base_url}/api/rooms")
        assert rooms["rooms"][0]["room_id"] == room_id

        html = read_text(f"{base_url}/room/{room_id}")
        assert "<title>Delphi</title>" in html
        assert room_id in html
        assert "EventSource" in html

        snapshot = read_json(f"{base_url}/api/rooms/{room_id}/snapshot")
        assert snapshot["room"]["title"] == "Dashboard Room"
        assert snapshot["messages"][0]["agent_id"] == "prior"

        sse = read_text(f"{base_url}/api/rooms/{room_id}/events?once=1")
        assert sse.startswith("event: snapshot")
        assert "data:" in sse
        assert "I found a close prior-art match" in sse

        event = next(event for event in snapshot["timeline"] if event["id"] == artifact_id)
        assert event["file_path"] == str(delivered)
        delivered.unlink()
        assert read_http_error_json(file_url)[0] == 404
        request = urllib.request.Request(f"{base_url}/api/rooms", method="POST")
        try:
            urllib.request.urlopen(request, timeout=5)
        except urllib.error.HTTPError as exc:
            assert exc.code == 405
        else:
            raise AssertionError("POST should be rejected")
    finally:
        server.shutdown()
        server.server_close()


def test_dashboard_http_delete_room_requires_confirmation_and_removes_only_that_room(temp_idea_spark_db):
    from idea_spark import dashboard

    room_id, _ = seed_room()
    keep_room = call(
        idea_spark_room_create,
        {
            "room_id": "dashboard-keep-room",
            "title": "Keep Room",
            "topic": "This room must survive delete smoke",
            "created_by": "parent",
        },
    )["room_id"]
    server, base_url = start_server(dashboard, temp_idea_spark_db)
    try:
        code, payload = read_http_error_json(f"{base_url}/api/rooms/{room_id}", method="DELETE")
        assert code == 400
        assert payload["success"] is False
        assert "confirm" in payload["error"]

        code, payload = read_http_error_json(f"{base_url}/api/rooms/{room_id}?confirm=wrong", method="DELETE")
        assert code == 400
        assert payload["success"] is False

        status, payload = request_json(f"{base_url}/api/rooms/{room_id}?confirm={room_id}", method="DELETE")
        assert status == 200
        assert payload["success"] is True
        assert payload["room_id"] == room_id
        assert payload["deleted"]["rooms"] == 1
        assert payload["deleted"]["messages"] == 2
        assert payload["deleted"]["participants"] == 2
        assert payload["deleted"]["artifacts"] == 3
        assert payload["deleted"]["gates"] == 1
        assert payload["deleted"]["open_needs"] == 1

        rooms = read_json(f"{base_url}/api/rooms")["rooms"]
        assert [room["room_id"] for room in rooms] == [keep_room]
        missing_snapshot = read_json(f"{base_url}/api/rooms/{room_id}/snapshot")
        assert missing_snapshot["success"] is False
        assert missing_snapshot["error"] == "unknown room_id"

        with sqlite3.connect(temp_idea_spark_db) as conn:
            conn.row_factory = sqlite3.Row
            for table in ("participants", "messages", "artifacts", "artifact_links", "gates", "open_needs"):
                assert conn.execute(f"select count(*) from {table} where room_id = ?", (room_id,)).fetchone()[0] == 0
            assert conn.execute("select count(*) from rooms where room_id = ?", (room_id,)).fetchone()[0] == 0
            assert conn.execute("select count(*) from rooms where room_id = ?", (keep_room,)).fetchone()[0] == 1
    finally:
        server.shutdown()
        server.server_close()


def test_dashboard_html_marks_active_room():
    from idea_spark import dashboard

    html = dashboard._room_html("active-room")

    assert ".current-room-badge" in html
    assert "currentRoom: 'current'" in html
    assert "currentRoom: '当前'" in html
    assert "const active = room.room_id === ROOM_ID;" in html
    assert "a.className = active ? 'room-link active' : 'room-link';" in html
    assert "a.setAttribute('aria-current', 'page');" in html
    assert "node('span', 'current-room-badge', t('currentRoom'))" in html


def test_dashboard_html_exposes_pagination_filter_grouping_and_markdown_controls():
    from idea_spark import dashboard

    html = dashboard._room_html("controls-room")

    for marker in [
        'id="timeline-controls"',
        'id="kind-filter"',
        'id="agent-filter"',
        'id="tag-filter"',
        'id="group-by-agent"',
        'id="page-size"',
        'id="page-prev"',
        'id="page-next"',
        'id="page-info"',
        "function renderMarkdown",
        "function markdownToSafeHtml",
        "function contentText",
        "function filteredTimeline",
        "function renderTimelinePage",
        "function buildFilterControls",
        "function groupEventsByAgent",
    ]:
        assert marker in html

    assert "JSON.stringify(event.content" not in html
    assert ".event-markdown" in html
    assert "groupByAgentLabel" in html
    assert "paginationShowing" in html


def test_dashboard_markdown_renderer_supports_pipe_tables():
    from idea_spark import dashboard

    html = dashboard._room_html("table-room")

    for marker in [
        "function splitMarkdownTableRow",
        "function parseMarkdownTableAlign",
        "function markdownTableAt",
        "function renderMarkdownTable",
        'class=\"table-wrap\"',
        "<table>",
        "<thead><tr>",
        "<tbody>",
        ".event-markdown table",
        ".event-markdown th",
        ".event-markdown td",
    ]:
        assert marker in html


def test_dashboard_html_exposes_room_context_menu_management():
    from idea_spark import dashboard

    html = dashboard._room_html("rooms-ui-room")

    for marker in [
        'id="room-group-mode"',
        'id="room-area-menu"',
        'id="room-context-menu"',
        'id="room-folder-menu"',
        'role="menu"',
        "ROOM_PIN_KEY",
        "ROOM_GROUP_KEY",
        "ROOM_FOLDER_KEY",
        "function loadRoomPrefs",
        "function saveRoomPrefs",
        "function createRoomFolder",
        "function renameRoomFolder",
        "function deleteRoomFolder",
        "function addRoomToFolder",
        "function openRoomAreaMenu",
        "function openRoomContextMenu",
        "function openRoomFolderMenu",
        "function closeRoomMenus",
        "function toggleRoomPin",
        "function deleteRoom",
        "function roomGroupKey",
        "function renderRoomGroups",
        "function renderRoomEntry",
        "addEventListener('contextmenu'",
        "fetch('/api/rooms/' + encodeURIComponent(room.room_id) + '?confirm=' + encodeURIComponent(room.room_id), {method: 'DELETE'})",
        "confirm(t('deleteRoomConfirm')",
        "ideaSparkDashboardPinnedRooms",
        "ideaSparkDashboardRoomGroupMode",
        "ideaSparkDashboardRoomFolders",
        "createFolder: 'New folder'",
        "createFolder: '新建分组文件夹'",
        "addToFolder: 'Add to group'",
        "addToFolder: '添加到分组'",
        "renameFolder: 'Rename folder'",
        "renameFolder: '修改名称'",
        "deleteFolder: 'Delete folder'",
        "deleteFolder: '删除分组文件夹'",
        "pinnedRooms: 'Pinned rooms'",
        "pinnedRooms: '置顶房间'",
        "deleteRoom: 'Delete room'",
        "deleteRoom: '删除房间'",
        "groupRoomsLabel: 'Group rooms'",
        "groupRoomsLabel: '房间分组'",
    ]:
        assert marker in html

    forbidden = [
        "className = 'room-actions'",
        "className = pinned ? 'room-action pin active' : 'room-action pin'",
        "className = 'room-action danger'",
        ".room-actions",
        ".room-action",
    ]
    for marker in forbidden:
        assert marker not in html


def test_dashboard_html_exposes_discussion_state_controls_without_room_action_regression():
    from idea_spark import dashboard

    html = dashboard._room_html("discussion-state-room")

    for marker in [
        'id="discussion-state"',
        'id="latest-gate"',
        'id="open-need-summary"',
        "hasTerminalGate",
        "latestGate",
        "currentPhase",
        "openNeedSummary",
        "当前阶段",
        "最终 Gate",
        "未解决需求",
        "Current phase",
        "Final gate",
        "Unresolved needs",
    ]:
        assert marker in html

    for marker in ["className = 'room-actions'", ".room-actions", ".room-action"]:
        assert marker not in html


def test_dashboard_html_exposes_bilingual_language_switch():
    from idea_spark import dashboard

    html = dashboard._room_html("lang-room")

    assert 'id="language-switch"' in html
    assert 'data-lang-option="en"' in html
    assert 'data-lang-option="zh"' in html
    assert "ideaSparkDashboardLanguage" in html
    assert "const TRANSLATIONS" in html
    assert "function setLanguage" in html
    assert "function applyStaticTranslations" in html
    assert "localStorage" in html
    for required_text in [
        "Delphi 研究讨论",
        "房间",
        "实时监控",
        "本地管理 · localhost",
        "消息",
        "产物",
        "未加入",
        "全部预期代理已加入",
    ]:
        assert required_text in html


def test_dashboard_module_cli_help_explains_local_readonly_server():
    result = subprocess.run(
        [sys.executable, "dashboard.py", "--help"],
        cwd=Path(__file__).resolve().parents[1],
        text=True,
        capture_output=True,
        timeout=10,
    )

    assert result.returncode == 0
    assert "local management dashboard" in result.stdout
    assert "--host" in result.stdout
    assert "--port" in result.stdout
    assert "delete" in result.stdout.lower()


def test_dashboard_xss_escaping_nosniff_and_delivery_containment(temp_idea_spark_db, tmp_path):
    from idea_spark import dashboard

    room_id, _ = seed_room()
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP_SECRET_DATA", encoding="utf-8")

    outside_art = call(
        idea_spark_artifact_create,
        {
            "room_id": room_id,
            "artifact_id": "artifact_outside_1",
            "artifact_type": "MetaReview",
            "producer_agent": "attacker",
            "title": "Outside",
            "file_path": str(secret),
        },
    )
    symlink_id = "artifact_symlink_1"
    symlink_dir = temp_idea_spark_db.parent / "deliveries" / symlink_id
    symlink_dir.mkdir(parents=True, exist_ok=True)
    symlink_file = symlink_dir / "result.md"
    symlink_file.symlink_to(secret)
    symlink_art = call(
        idea_spark_artifact_create,
        {
            "room_id": room_id,
            "artifact_id": symlink_id,
            "artifact_type": "MetaReview",
            "producer_agent": "attacker",
            "title": "Symlink",
            "file_path": str(symlink_file),
        },
    )
    loop_id = "artifact_loop_1"
    loop_dir = temp_idea_spark_db.parent / "deliveries" / loop_id
    loop_dir.mkdir(parents=True, exist_ok=True)
    loop_file = loop_dir / "result.md"
    loop_file.write_text("# Temporary valid file\n", encoding="utf-8")
    loop_art = call(
        idea_spark_artifact_create,
        {
            "room_id": room_id,
            "artifact_id": loop_id,
            "artifact_type": "MetaReview",
            "producer_agent": "attacker",
            "title": "Loop",
            "file_path": str(loop_file),
        },
    )
    loop_file.unlink()
    loop_file.symlink_to(loop_file)
    assert dashboard.DashboardReader(temp_idea_spark_db).artifact_file(room_id, loop_art["artifact_id"])["success"] is False

    escaped = dashboard._safe_script_json("</script><script>alert(1)</script>&\u2028\u2029")
    assert "</script>" not in escaped
    assert "<" not in escaped and ">" not in escaped and "&" not in escaped
    assert "\u2028" not in escaped and "\u2029" not in escaped
    assert "\\u003c/script\\u003e" in escaped

    server, base_url = start_server(dashboard, temp_idea_spark_db)
    try:
        xss_url = f"{base_url}/room/%3C%2Fscript%3E%3Cscript%3Ealert(1)%3C%2Fscript%3E%26"
        with urllib.request.urlopen(xss_url, timeout=5) as resp:
            assert resp.headers.get("X-Content-Type-Options") == "nosniff"
            html = resp.read().decode("utf-8")
        assert "</script><script>" not in html
        assert "\\u003c/script\\u003e\\u003cscript\\u003ealert(1)\\u003c/script\\u003e\\u0026" in html

        with urllib.request.urlopen(f"{base_url}/health", timeout=5) as resp:
            assert resp.headers.get("X-Content-Type-Options") == "nosniff"

        for bad_art in (outside_art["artifact_id"], symlink_art["artifact_id"], loop_art["artifact_id"]):
            code, body = read_http_error_json(f"{base_url}/api/rooms/{room_id}/artifacts/{bad_art}/file")
            assert code == 404
            assert body["success"] is False
            assert "TOP_SECRET_DATA" not in json.dumps(body)
    finally:
        server.shutdown()
        server.server_close()


def test_dashboard_sse_head_no_hang_keepalive_and_disconnect_cleanup(temp_idea_spark_db):
    import http.client
    from idea_spark import dashboard

    room_id, _ = seed_room()
    server = dashboard.create_server(
        "127.0.0.1",
        0,
        db_path=temp_idea_spark_db,
        poll_interval_s=0.05,
        keepalive_interval_s=0.08,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        conn = http.client.HTTPConnection(host, port, timeout=3)
        conn.request("HEAD", f"/api/rooms/{room_id}/events")
        head_resp = conn.getresponse()
        assert head_resp.status == 200
        assert head_resp.getheader("X-Content-Type-Options") == "nosniff"
        assert head_resp.getheader("Content-Type", "").startswith("text/event-stream")
        assert head_resp.read() == b""
        conn.close()

        conn2 = http.client.HTTPConnection(host, port, timeout=3)
        conn2.request("GET", f"/api/rooms/{room_id}/events")
        stream_resp = conn2.getresponse()
        assert stream_resp.status == 200
        lines: list[str] = []
        seen_keepalive = False
        for _ in range(20):
            line = stream_resp.fp.readline().decode("utf-8", errors="replace")
            if not line:
                break
            lines.append(line)
            if line == ": keepalive\n":
                seen_keepalive = True
                break
        conn2.close()
        assert any(ln.startswith("event: snapshot") for ln in lines)
        assert seen_keepalive is True

        conn3 = http.client.HTTPConnection(host, port, timeout=3)
        conn3.request("GET", f"/api/rooms/{room_id}/events")
        del_resp = conn3.getresponse()
        assert del_resp.status == 200
        initial_data = ""
        for _ in range(10):
            line = del_resp.fp.readline().decode("utf-8", errors="replace")
            if line.startswith("data: "):
                initial_data = line.removeprefix("data: ").strip()
                break
        assert json.loads(initial_data)["success"] is True

        del_status, del_payload = request_json(f"http://{host}:{port}/api/rooms/{room_id}?confirm={room_id}", method="DELETE")
        assert del_status == 200 and del_payload["success"] is True

        error_snapshots = []
        keepalives_after_delete = 0
        for _ in range(25):
            line = del_resp.fp.readline().decode("utf-8", errors="replace")
            if not line:
                break
            if line.startswith("data: "):
                payload = json.loads(line.removeprefix("data: ").strip())
                if not payload.get("success"):
                    error_snapshots.append(payload)
            elif line == ": keepalive\n" and error_snapshots:
                keepalives_after_delete += 1
                if keepalives_after_delete >= 2:
                    break
        conn3.close()
        assert len(error_snapshots) == 1
        assert error_snapshots[0]["error"] == "unknown room_id"
        assert keepalives_after_delete >= 2
    finally:
        server.shutdown()
        server.server_close()
