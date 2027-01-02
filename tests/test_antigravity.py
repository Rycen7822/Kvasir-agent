"""Contract checks for Antigravity (AGY) plugin, installer, and stdio MCP adapter."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
AGY_ROOT = ROOT / "antigravity"
INSTALL_SH = ROOT / "scripts" / "install_agy.sh"
MCP_SCRIPT = AGY_ROOT / "plugin" / "bin" / "kvasir_mcp.py"
EXPECTED_AGY_SKILLS = {
    "kvasir-agent",
    "research-cycle",
    "research-search",
    "docling",
    "paper-draw",
    "delphi-idea-spark",
    "delphi-ponder-forge",
    "delphi-gestalt-work",
}
EXPECTED_TOOLS = {
    "ka_research_status",
    "ka_experiment",
    "ka_evidence",
    "ka_delphi",
    "ka_research_cycle",
}
ALLOWED_PLUGIN_KEYS = {
    "name",
    "displayName",
    "version",
    "description",
    "logo",
    "suggestedPrompts",
    "author",
    "homepage",
    "repository",
    "disabled",
}


def test_antigravity_templates_have_no_personal_paths_or_secrets():
    files = list(AGY_ROOT.rglob("*")) + list((ROOT / "skills" / "docling").rglob("*")) + list((ROOT / "skills" / "paper-draw").rglob("*")) + [
        ROOT / "scripts" / "install_agy.py", INSTALL_SH, ROOT / "docs" / "INSTALL_AGY.md",
    ]
    for path in files:
        if not path.is_file() or "__pycache__" in path.parts or ".venv" in path.parts or path.suffix.lower() in {".ttf", ".otf", ".png"}:
            continue
        text = path.read_text(encoding="utf-8")
        assert "/home/" not in text, f"Hardcoded /home/ path in {path}"
        assert "axv2_" not in text, f"Possible alphaXiv token in {path}"
        if path.suffix == ".json":
            assert "Bearer " not in text, f"Hardcoded Bearer header in {path}"

    manifest = json.loads((AGY_ROOT / "plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert set(manifest.keys()) <= ALLOWED_PLUGIN_KEYS
    assert manifest["name"] == "kvasir-agent"
    assert len(manifest.get("suggestedPrompts", [])) <= 3

    # antigravity/skills/ must only hold AGY-specific skills (never duplicate shared root skills/).
    assert {p.parent.name for p in (AGY_ROOT / "skills").glob("*/SKILL.md")} == {"research-cycle"}

    # alphaXiv disabledTools must stay aligned with Pi's ALPHAXIV_HIDDEN_TOOLS.
    pi_alpha = (ROOT / "mcp" / "alphaxiv.ts").read_text(encoding="utf-8")
    match = re.search(r"ALPHAXIV_HIDDEN_TOOLS\s*=\s*\[(.*?)\]\s*as const", pi_alpha, re.S)
    assert match
    template = json.loads((AGY_ROOT / "plugin" / "mcp_config.template.json").read_text(encoding="utf-8"))
    assert template["mcpServers"]["alphaxiv"]["disabledTools"] == re.findall(r'"([^"]+)"', match.group(1))


def test_install_agy_project_scope_preserves_headers_and_unrelated_skills(tmp_path):
    project = tmp_path / "research-proj"
    project.mkdir()
    unrelated_skill = project / ".agents" / "skills" / "custom-linter" / "SKILL.md"
    unrelated_skill.parent.mkdir(parents=True)
    unrelated_skill.write_text("---\nname: custom-linter\n---\nUnrelated skill.\n", encoding="utf-8")
    plugin_dir = tmp_path / "agy-plugins" / "kvasir-agent"

    base_env = {k: v for k, v in os.environ.items() if k not in {"ALPHAXIV_API_KEY", "HF_TOKEN", "AGY_PLUGIN_DIR"}}
    base_env.update({"KVASIR_PYTHON": sys.executable, "PYTHONDONTWRITEBYTECODE": "1"})

    def run_install(*args: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(INSTALL_SH), *args],
            env={**base_env, **(extra_env or {})},
            capture_output=True,
            text=True,
            timeout=30,
        )

    # 1. Fresh install with tokens in environment.
    proc = run_install(
        "--plugin-dir", str(plugin_dir), "--json", str(project),
        extra_env={"ALPHAXIV_API_KEY": "test-alpha-token", "HF_TOKEN": "test-hf-token"},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    summary = json.loads(proc.stdout)
    assert summary["ok"] is True
    assert set(summary["skills"]) == EXPECTED_AGY_SKILLS
    assert set(summary["tools"]) == EXPECTED_TOOLS
    assert summary["auth_headers_configured"] == {"huggingface": True, "alphaxiv": True}

    mcp_cfg_path = plugin_dir / "mcp_config.json"
    assert stat.S_IMODE(mcp_cfg_path.stat().st_mode) == 0o600
    mcp_cfg = json.loads(mcp_cfg_path.read_text(encoding="utf-8"))
    assert mcp_cfg["mcpServers"]["core"]["command"] == sys.executable
    assert mcp_cfg["mcpServers"]["core"]["env"]["KVASIR_SOURCE_ROOT"] == str(ROOT.resolve())
    assert mcp_cfg["mcpServers"]["alphaxiv"]["headers"] == {"Authorization": "Bearer test-alpha-token"}
    assert mcp_cfg["mcpServers"]["huggingface"]["headers"] == {"Authorization": "Bearer test-hf-token"}

    assert unrelated_skill.read_text(encoding="utf-8") == "---\nname: custom-linter\n---\nUnrelated skill.\n"
    assert not (project / "Kvasir-agent").exists()
    assert not (project / "AGENTS.md").exists()

    agents_root = project / ".agents"
    installed_md = [agents_root / "references" / "AGY_HOSTS.md"] + [
        agents_root / "skills" / name / "SKILL.md" for name in EXPECTED_AGY_SKILLS
    ]
    for md_path in installed_md:
        body = md_path.read_text(encoding="utf-8")
        assert "{{KVASIR_SOURCE_ROOT}}" not in body
        if md_path.parent.name in {"kvasir-agent", "delphi-idea-spark", "delphi-ponder-forge", "delphi-gestalt-work"}:
            assert "Antigravity (AGY) Host Binding" in body
            assert 'ServerName="kvasir-agent_core"' in body
            if md_path.parent.name.startswith("delphi-"):
                assert 'run_workflow(ScriptPath=opened["workflow_script_path"]' in body
        elif md_path.parent.name == "research-search":
            assert "Antigravity (AGY) Host Binding" in body
            assert "kvasir-agent_alphaxiv" in body and "kvasir-agent_paperswithcode" in body and "kvasir-agent_huggingface" in body
        elif md_path.parent.name == "docling":
            assert "Antigravity (AGY) Host Binding" in body
            assert "<SKILL_DIR>" not in body
            assert str(ROOT / "skills" / "docling" / "scripts" / "read_paper.py") in body
        elif md_path.parent.name == "paper-draw":
            assert "Antigravity (AGY) Host Binding" in body
            assert "disable-model-invocation: true" in body
            assert "<SKILL_DIR>" not in body
            local_skill_dir = agents_root / "skills" / "paper-draw"
            assert str(local_skill_dir / "scripts" / "setup_env.sh") in body
            assert str(ROOT / "skills" / "paper-draw") not in body
            for rel in ("scripts/setup_env.sh", "scripts/studio.py", "scripts/printpage.py", "scripts/figcheck.py", "scripts/onpage.py", "scripts/sheet.py", "scripts/figkit.py", "references/organizer.md", "assets/pool/trustgen-f1.png", "env_template/requirements.txt", "NOTICE"):
                assert (local_skill_dir / rel).is_file(), f"Missing self-contained paper-draw file: {rel}"
            assert not (plugin_dir / "bin" / "printpage.py").exists()
            assert not (plugin_dir / "bin" / "studio.py").exists()
        for target in re.findall(r"\]\(([^)]+)\)", body):
            if target.startswith("file://"):
                assert Path(target.removeprefix("file://")).is_file(), f"Broken file:// link {target} in {md_path}"
            elif not target.startswith(("http://", "https://", "customization://")):
                assert (md_path.parent / target).resolve().is_file(), f"Broken relative link {target} in {md_path}"

    # Installed kvasir_mcp.py resolves KVASIR_SOURCE_ROOT from sibling mcp_config.json without env override.
    direct_env = {k: v for k, v in base_env.items() if k != "KVASIR_SOURCE_ROOT"}
    direct = subprocess.run(
        [sys.executable, str(plugin_dir / "bin" / "kvasir_mcp.py"), "--smoke", "tools/list"],
        env=direct_env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert direct.returncode == 0, direct.stdout + direct.stderr
    assert {t["name"] for t in json.loads(direct.stdout)["tools"]} == EXPECTED_TOOLS

    # 2. Upgrade WITHOUT env tokens preserves existing headers and user-added paper-draw pool assets.
    custom_ref = agents_root / "skills" / "paper-draw" / "assets" / "pool" / "custom-ref.png"
    custom_ref.write_bytes(b"PNG-placeholder")
    upgrade = run_install("--plugin-dir", str(plugin_dir), "--json", str(project))
    assert upgrade.returncode == 0, upgrade.stdout + upgrade.stderr
    assert custom_ref.read_bytes() == b"PNG-placeholder"
    upgraded_cfg = json.loads(mcp_cfg_path.read_text(encoding="utf-8"))
    assert upgraded_cfg["mcpServers"]["alphaxiv"]["headers"] == {"Authorization": "Bearer test-alpha-token"}
    assert upgraded_cfg["mcpServers"]["huggingface"]["headers"] == {"Authorization": "Bearer test-hf-token"}

    # 3. Global skills mode + --no-remote-mcp.
    global_plugin = tmp_path / "agy-global-plugin"
    gproc = run_install("--plugin-dir", str(global_plugin), "--global-skills", "--no-remote-mcp", "--json")
    assert gproc.returncode == 0, gproc.stdout + gproc.stderr
    gsummary = json.loads(gproc.stdout)
    assert gsummary["mcp_servers"] == ["core"] and gsummary["skills_scope"] == "global_plugin"
    assert ((global_plugin / "skills" / "delphi-ponder-forge") / "../../references/AGY_HOSTS.md").resolve().is_file()

    # 4. Dry-run writes nothing (including --setup-docling env resolution); invalid relative project fails closed.
    dry_plugin = tmp_path / "dry-plugin"
    custom_docling = tmp_path / "docling-env"
    dproc = run_install(
        "--plugin-dir", str(dry_plugin), "--skip-alphaxiv", "--setup-docling", "--docling-env", str(custom_docling),
        "--dry-run", str(project),
    )
    assert dproc.returncode == 0 and not dry_plugin.exists() and not custom_docling.exists()
    dry_summary = json.loads(dproc.stdout)
    assert "alphaxiv" not in dry_summary["mcp_servers"]
    assert dry_summary["docling_env"] == str(custom_docling.resolve())
    assert run_install("--plugin-dir", str(dry_plugin), "relative/path").returncode != 0


def test_kvasir_mcp_stdio_protocol_and_research_cycle_lifecycle(tmp_path):
    project, uninit_project = tmp_path / "cycle-project", tmp_path / "uninitialized"
    project.mkdir()
    uninit_project.mkdir()
    env = {**os.environ, "KVASIR_SOURCE_ROOT": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"}

    init = subprocess.run(["bash", str(ROOT / "scripts" / "init_project.sh"), str(project)], env=env, capture_output=True, text=True, timeout=15)
    assert init.returncode == 0, init.stdout + init.stderr

    def rpc(messages: list[dict]) -> list[dict]:
        proc = subprocess.run(
            [sys.executable, str(MCP_SCRIPT)],
            input="\n".join(json.dumps(m) for m in messages) + "\n",
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert proc.returncode == 0, proc.stderr
        return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]

    def call_tool_msg(mid: int, name: str, arguments: dict) -> dict:
        return {"jsonrpc": "2.0", "id": mid, "method": "tools/call", "params": {"name": name, "arguments": arguments}}

    responses = rpc(
        [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "unknown/method"},
            call_tool_msg(5, "ka_research_status", {"project": str(uninit_project)}),
            call_tool_msg(6, "ka_research_cycle", {"project": str(project), "action": "start", "goal": "Verify AGY cycle", "rounds": 4}),
        ]
    )
    assert responses[0]["result"]["serverInfo"]["name"] == "kvasir-agent"
    assert responses[1]["result"] == {}
    assert {t["name"] for t in responses[2]["result"]["tools"]} == EXPECTED_TOOLS
    assert responses[3]["error"]["code"] == -32601
    assert responses[4]["result"]["isError"] is True and list(uninit_project.iterdir()) == []

    started = responses[5]["result"]["structuredContent"]
    assert started["ok"] is True
    cycle_id = started["cycle_id"]
    assert cycle_id.startswith("c_")

    def cycle(mid: int, action: str, **extra) -> dict:
        return call_tool_msg(mid, "ka_research_cycle", {"project": str(project), "action": action, "cycle_id": cycle_id, **extra})

    followups = rpc(
        [
            cycle(10, "prepare_round"),
            cycle(11, "record_round", summary="Bad prefix", request_keys=["wrong-prefix-1"]),
            cycle(
                12, "record_round",
                summary="Round 1 established baseline gate.",
                direction="write-gate", intent="explore_new", outcome="established", metric="nll=2.98",
                incumbent={"summary": "Per-cell write gate", "metric": "nll=2.98", "candidate_path": "model.py"},
                request_keys=[f"{cycle_id}-r0001-exp1"],
            ),
            cycle(13, "pause"),
            cycle(14, "resume"),
            cycle(15, "prepare_round"),
            cycle(16, "record_round", summary="Minor tweak 1.", direction="write-gate", intent="refine_incumbent", outcome="stalled"),
            cycle(17, "prepare_round"),
            cycle(18, "record_round", summary="Minor tweak 2.", direction="write-gate", intent="refine_incumbent", outcome="stalled"),
            cycle(19, "finish", summary="All verification objectives satisfied."),
        ]
    )
    prep1 = followups[0]["result"]["structuredContent"]
    assert prep1["request_key_prefix"] == f"{cycle_id}-r0001-"
    assert Path(prep1["observation_path"]).is_file()
    assert Path(prep1["ledger_path"]).is_file()
    assert followups[1]["result"]["isError"] is True
    rec1 = followups[2]["result"]["structuredContent"]
    assert rec1["launches"] == 1
    assert rec1["incumbent"]["summary"] == "Per-cell write gate"
    assert followups[3]["result"]["structuredContent"]["status"] == "paused"
    assert followups[4]["result"]["structuredContent"]["status"] == "active"
    prep2 = followups[5]["result"]["structuredContent"]
    obs2 = Path(prep2["observation_path"]).read_text(encoding="utf-8")
    assert "Per-cell write gate" in obs2 and "Read-Only Git Workspace Summary" in obs2
    rec3 = followups[8]["result"]["structuredContent"]
    assert rec3["stagnation_warning"] and "write-gate" in rec3["stagnation_warning"]
    assert "clean_reset=true" in rec3["stagnation_warning"] and "stretch_target" in rec3["stagnation_warning"]
    finished = followups[9]["result"]["structuredContent"]
    assert finished["ok"] is True and finished["status"] == "completed"

    saved_state = json.loads((project / "Kvasir-agent" / "research" / "cycles" / cycle_id / "state.json").read_text(encoding="utf-8"))
    assert saved_state["version"] == 1 and saved_state["id"] == cycle_id
    assert saved_state["status"] == "completed" and saved_state["result"] == "report.md"
    assert len(saved_state["ledger"]) == 3
    report_text = Path(finished["report_path"]).read_text(encoding="utf-8")
    assert "## Final Incumbent" in report_text and "Per-cell write gate" in report_text


def _init_agy_cycle_caller(tmp_path: Path):
    project = tmp_path / "proj"
    project.mkdir()
    init = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ka_admin.py"), "init", "--project", str(project)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert init.returncode == 0, init.stdout + init.stderr
    env = {**os.environ, "KVASIR_SOURCE_ROOT": str(ROOT)}

    def call_cycle(arguments: dict) -> dict:
        msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "ka_research_cycle", "arguments": arguments}}
        proc = subprocess.run(
            [sys.executable, str(MCP_SCRIPT)],
            input=json.dumps(msg) + "\n",
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout.splitlines()[0])["result"]

    return project, call_cycle


def test_agy_cycle_contract_direction_guardrails_and_negative_recall(tmp_path):
    project, call_cycle = _init_agy_cycle_caller(tmp_path)

    # Seed one project negative_result so new cycles recall it read-only.
    (project / "neg.md").write_text("Method A lost to strong baseline X at equal budget.\n", encoding="utf-8")
    (project / "neg.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "record_id": "neg-a",
                "kind": "negative_result",
                "title": "Method A budget-matched failure",
                "content": {"path": "neg.md"},
                "dependencies": [],
                "metadata": {
                    "observation": "Lost by 1.5 points across 5 seeds.",
                    "scope": "Main benchmark.",
                    "explanation": "Capacity bottleneck.",
                    "direction_id": "method-a",
                    "comparator": "Baseline X",
                    "falsified_prediction": "Method A beats Baseline X",
                },
            }
        ),
        encoding="utf-8",
    )
    reg = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ka_admin.py"), "research-register", "--project", str(project), "--spec-path", "neg.json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert reg.returncode == 0, reg.stdout + reg.stderr

    # Default start without contract never auto-generates one.
    plain = call_cycle({"project": str(project), "action": "start", "goal": "Quick exploration", "rounds": 2})
    assert plain["structuredContent"]["contract"] is None
    assert plain["structuredContent"]["known_negative_results"][0]["record_id"] == "neg-a"

    # Explicit opt-in frozen contract with max_pivots=1, max_supplements_per_direction=1.
    started = call_cycle(
        {
            "project": str(project),
            "action": "start",
            "goal": "Beat Baseline X on main benchmark",
            "rounds": 6,
            "contract": {
                "primary_prediction": "Method A beats Baseline X by >=1.0 at equal budget",
                "strongest_comparator": "Baseline X (reproduced)",
                "success_criterion": "Mean gain >=1.0 across 5 seeds",
                "falsification_criterion": "Loses or ties at equal budget",
                "pivot_policy": "allow_alternatives",
                "max_pivots": 1,
                "max_supplements_per_direction": 1,
                "backup_directions": ["method-b"],
            },
        }
    )
    sc = started["structuredContent"]
    cid = sc["cycle_id"]
    assert sc["contract"]["primaryPrediction"].startswith("Method A")
    assert sc["remaining_pivots"] == 1

    # Round 1: observation embeds frozen contract + recalled negative_result.
    prep1 = call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": cid})["structuredContent"]
    obs1 = Path(prep1["observation_path"]).read_text(encoding="utf-8")
    assert "Frozen Target Contract" in obs1 and "Known Refuted / Negative Results" in obs1 and "neg-a" in obs1

    # Frozen contract cannot be overwritten later.
    bad_contract = call_cycle(
        {"project": str(project), "action": "record_round", "cycle_id": cid, "summary": "try edit", "contract": {"max_pivots": 5}}
    )
    assert bad_contract["isError"] is True

    # Narrowed scope cannot overwrite primary incumbent.
    bad_inc = call_cycle(
        {
            "project": str(project),
            "action": "record_round",
            "cycle_id": cid,
            "summary": "Subset A win only",
            "direction": "method-a",
            "scope_status": "narrowed_diagnostic",
            "incumbent": {"summary": "Subset A win"},
        }
    )
    assert bad_inc["isError"] is True and bad_inc["structuredContent"]["error_type"] == "scope_narrowed_incumbent"

    # First supplement on method-a + diagnostic_lead succeeds without setting incumbent.
    r1 = call_cycle(
        {
            "project": str(project),
            "action": "record_round",
            "cycle_id": cid,
            "summary": "Equalized batch size on method-a; still lost overall, subset win noted.",
            "direction": "method-a",
            "intent": "discriminate",
            "decision": "supplement",
            "scope_status": "narrowed_diagnostic",
            "outcome": "refuted",
            "diagnostic_lead": {"summary": "Subset A +2.1", "scope": "low-label split"},
        }
    )["structuredContent"]
    assert r1["incumbent"] is None and len(r1["diagnostic_leads"]) == 1
    assert r1["supplements_by_direction"] == {"method-a": 1}

    # Round 2: second supplement on same direction is rejected; relabeling without pivot triggers stagnation.
    call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": cid})
    bad_sup = call_cycle(
        {"project": str(project), "action": "record_round", "cycle_id": cid, "summary": "Another tweak", "direction": "method-a", "decision": "supplement"}
    )
    assert bad_sup["isError"] is True and bad_sup["structuredContent"]["error_type"] == "supplement_limit_reached"

    r2 = call_cycle(
        {
            "project": str(project),
            "action": "record_round",
            "cycle_id": cid,
            "summary": "Renamed direction without real pivot.",
            "direction": "method-a-subset-analysis",
            "decision": "continue",
            "scope_status": "narrowed_diagnostic",
            "outcome": "exploratory",
        }
    )["structuredContent"]
    assert r2["stagnation_warning"] and "without a counted pivot" in r2["stagnation_warning"]

    # Round 3: valid pivot to method-b succeeds, and survives pause/resume without resetting count.
    call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": cid})
    r3 = call_cycle(
        {
            "project": str(project),
            "action": "record_round",
            "cycle_id": cid,
            "summary": "Pivoted to backup method-b after fair refutation.",
            "direction": "method-b",
            "intent": "explore_new",
            "decision": "pivot",
            "scope_status": "original",
            "outcome": "exploratory",
        }
    )["structuredContent"]
    assert r3["pivots_used"] == 1 and r3["remaining_pivots"] == 0 and r3["stagnation_warning"] is None

    call_cycle({"project": str(project), "action": "pause", "cycle_id": cid})
    resumed = call_cycle({"project": str(project), "action": "resume", "cycle_id": cid})["structuredContent"]
    assert resumed["pivots_used"] == 1 and resumed["remaining_pivots"] == 0

    # Round 4: second pivot is rejected after resume.
    call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": cid})
    bad_pivot = call_cycle(
        {"project": str(project), "action": "record_round", "cycle_id": cid, "summary": "Pivot again", "direction": "method-c", "decision": "pivot"}
    )
    assert bad_pivot["isError"] is True and bad_pivot["structuredContent"]["error_type"] == "pivot_limit_reached"

    fin = call_cycle({"project": str(project), "action": "finish", "cycle_id": cid, "summary": "Stopped honestly at pivot limit."})["structuredContent"]
    report = Path(fin["report_path"]).read_text(encoding="utf-8")
    assert "## Frozen Target Contract" in report and "## Diagnostic Leads (Non-Incumbent)" in report

    # fixed_method policy blocks even the first automatic pivot.
    fixed = call_cycle(
        {
            "project": str(project),
            "action": "start",
            "goal": "Replicate paper method Z",
            "rounds": 2,
            "contract": {"pivot_policy": "fixed_method"},
        }
    )["structuredContent"]["cycle_id"]
    call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": fixed})
    blocked = call_cycle(
        {"project": str(project), "action": "record_round", "cycle_id": fixed, "summary": "Try switch", "direction": "other", "decision": "pivot"}
    )
    assert blocked["isError"] is True and blocked["structuredContent"]["error_type"] == "pivot_not_allowed"


def test_agy_meta_review_notice_catches_refine_collapse_and_budget_midpoint(tmp_path):
    project, raw_call = _init_agy_cycle_caller(tmp_path)

    def call_cycle(args: dict) -> dict:
        return raw_call(args)["structuredContent"]

    # 6-round cycle so rounds 1..2 stay below 50% round budget; refine streak must fire independently.
    started = call_cycle({"project": str(project), "action": "start", "goal": "Improve model", "rounds": 6, "minutes": 60, "launches": 8})
    cid = started["cycle_id"]
    assert started["meta_review_notice"] is None

    call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": cid})
    r1 = call_cycle({
        "project": str(project), "action": "record_round", "cycle_id": cid,
        "summary": "LR tweak +0.1", "direction": "base", "intent": "refine_incumbent",
        "outcome": "established", "incumbent": {"summary": "Base + LR tweak", "metric": "0.81"},
    })
    assert r1["stagnation_warning"] is None and r1["meta_review_notice"] is None

    # Second consecutive refine_incumbent with another tiny incumbent bump: stagnation stays quiet, meta_review fires.
    call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": cid})
    r2 = call_cycle({
        "project": str(project), "action": "record_round", "cycle_id": cid,
        "summary": "Cosine decay +0.05", "direction": "base", "intent": "refine_incumbent",
        "outcome": "established", "incumbent": {"summary": "Base + cosine", "metric": "0.815"},
    })
    assert r2["stagnation_warning"] is None
    assert r2["meta_review_notice"] and "2 consecutive refine_incumbent rounds" in r2["meta_review_notice"]
    assert "clean_reset=true" in r2["meta_review_notice"] and "stretch_target" in r2["meta_review_notice"]

    # Next prepare_round embeds the notice in observation.md and ledger.md.
    prep3 = call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": cid})
    obs3 = Path(prep3["observation_path"]).read_text(encoding="utf-8")
    assert "Meta-review notice" in obs3 and "2 consecutive refine_incumbent rounds" in obs3

    # Switching to explore_new resets refine streak, while reaching 3/6 rounds triggers >=50% budget midpoint.
    r3 = call_cycle({
        "project": str(project), "action": "record_round", "cycle_id": cid,
        "summary": "Structural architecture test", "direction": "arch-v2", "intent": "explore_new", "outcome": "exploratory",
    })
    assert r3["meta_review_notice"] and "rounds 3/6" in r3["meta_review_notice"]
    assert "consecutive refine_incumbent" not in r3["meta_review_notice"]

    # Legacy state.json without startedAt still loads and evaluates cleanly.
    state_path = project / "Kvasir-agent" / "research" / "cycles" / cid / "state.json"
    raw = json.loads(state_path.read_text(encoding="utf-8"))
    raw.pop("startedAt", None)
    state_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    st = call_cycle({"project": str(project), "action": "status", "cycle_id": cid})
    assert st["ok"] is True and st["meta_review_notice"] and "rounds 3/6" in st["meta_review_notice"]


def test_agy_cycle_clean_reset_stages_stripped_workspace_and_brief(tmp_path):
    project, call_cycle = _init_agy_cycle_caller(tmp_path)

    # Set up a git repository with committed src/model.py + noisy committed nohup.out.
    (project / "src").mkdir()
    (project / "src" / "model.py").write_text("MODEL_VERSION = 'committed'\n", encoding="utf-8")
    (project / "nohup.out").write_text("committed noisy log\n", encoding="utf-8")
    for git_args in (
        ["init", "-q"],
        ["config", "user.email", "test@example.com"],
        ["config", "user.name", "Test"],
        ["add", "src/model.py", "nohup.out"],
        ["commit", "-q", "-m", "baseline"],
    ):
        proc = subprocess.run(["git", *git_args], cwd=project, capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stdout + proc.stderr

    # Add dirty untracked sweep scripts, ledger logs, agent memory, and a negative_result in research index.
    (project / "sweep_sa.py").write_text("for temp in [0.9, 0.95]: pass\n", encoding="utf-8")
    (project / "results.tsv").write_text("run\tval_loss\n1\t3.10\n", encoding="utf-8")
    (project / ".claude").mkdir()
    (project / ".claude" / "memory.md").write_text("ALWAYS_USE_SIMULATED_ANNEALING\n", encoding="utf-8")
    index_path = project / "Kvasir-agent" / "research" / "index.json"
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "entries": [
                    {
                        "record_id": "neg-sa-grid",
                        "kind": "negative_result",
                        "title": "SA cooling schedule sweep failed",
                        "run_ids": ["r_sa_1"],
                        "summary": "Simulated annealing cooling schedule sweep plateaued at val_loss=3.10",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    started = call_cycle(
        {
            "project": str(project),
            "action": "start",
            "goal": "Minimize validation loss on benchmark without leakage",
            "rounds": 5,
            "contract": {
                "primary_prediction": "Structural rewrite beats SA baseline",
                "success_criterion": "val_loss < 2.85 on held-out split",
            },
        }
    )["structuredContent"]
    cid = started["cycle_id"]

    # Round 1 (default prepare_round without clean_reset keeps legacy outputs untouched).
    prep1 = call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": cid})["structuredContent"]
    assert "clean_reset" not in prep1 and "clean_work_dir" not in prep1 and "clean_brief_path" not in prep1

    # Uncommitted incumbent edit to src/model.py + verbose round-1 narrative handover.
    (project / "src" / "model.py").write_text("MODEL_VERSION = 'incumbent-uncommitted'\n", encoding="utf-8")
    rec1 = call_cycle(
        {
            "project": str(project),
            "action": "record_round",
            "cycle_id": cid,
            "summary": "PRIOR_VERBOSE_HANDOVER_NARRATIVE: simulated annealing lr=0.01 sweep plateaued at 3.02.",
            "direction": "sa-sweep",
            "intent": "refine_incumbent",
            "outcome": "established",
            "metric": "val_loss=3.02",
            "incumbent": {
                "summary": "INCUMBENT_NARRATIVE_BELIEF: keep SA alpha=0.98",
                "metric": "val_loss=3.02",
                "candidate_path": "src/model.py",
            },
        }
    )["structuredContent"]
    assert "PRIOR_VERBOSE_HANDOVER_NARRATIVE" in Path(rec1["result_path"]).read_text(encoding="utf-8")

    # Reject invalid whitespace-only stretch_target and unsupported action args without advancing round.
    bad_stretch_prep = call_cycle(
        {"project": str(project), "action": "prepare_round", "cycle_id": cid, "clean_reset": True, "stretch_target": "   "}
    )
    assert bad_stretch_prep["isError"] is True and bad_stretch_prep["structuredContent"]["error_type"] == "invalid_arguments"
    bad_stretch_rec = call_cycle(
        {"project": str(project), "action": "record_round", "cycle_id": cid, "summary": "x", "stretch_target": "   "}
    )
    assert bad_stretch_rec["isError"] is True and bad_stretch_rec["structuredContent"]["error_type"] == "invalid_arguments"
    bad_action_arg = call_cycle(
        {"project": str(project), "action": "status", "cycle_id": cid, "clean_reset": True}
    )
    assert bad_action_arg["isError"] is True and bad_action_arg["structuredContent"]["error_type"] == "invalid_arguments"
    assert call_cycle({"project": str(project), "action": "status", "cycle_id": cid})["structuredContent"]["round"] == 1

    # Round 2: clean_reset stages stripped clean-work with uncommitted incumbent.candidate_path overlaid.
    prep2 = call_cycle(
        {
            "project": str(project),
            "action": "prepare_round",
            "cycle_id": cid,
            "clean_reset": True,
            "stretch_target": "val_loss < 2.85",
        }
    )["structuredContent"]
    assert prep2["ok"] is True and prep2["round"] == 2
    assert prep2["clean_reset"] is True
    assert prep2["stretch_target"] == "val_loss < 2.85"
    assert prep2["clean_snapshot_method"] == "git_archive"

    clean_work = Path(prep2["clean_work_dir"])
    assert clean_work == project / "Kvasir-agent" / "research" / "cycles" / cid / "rounds" / "0002" / "clean-work"
    assert (clean_work / "src" / "model.py").read_text(encoding="utf-8") == "MODEL_VERSION = 'incumbent-uncommitted'\n"
    for forbidden in (".git", "sweep_sa.py", "results.tsv", ".claude", "nohup.out", "Kvasir-agent"):
        assert not (clean_work / forbidden).exists(), f"Forbidden entry leaked into clean-work: {forbidden}"
    # Main project working tree stays untouched.
    assert (project / "sweep_sa.py").is_file() and (project / ".git").is_dir()

    clean_brief = Path(prep2["clean_brief_path"]).read_text(encoding="utf-8")
    assert "Clean-Artifact Structural Reset" in clean_brief
    assert f"Clean workspace (cwd): {clean_work}" in clean_brief
    assert "val_loss < 2.85" in clean_brief
    assert "Frozen Target Contract" in clean_brief
    assert "neg-sa-grid" in clean_brief
    assert "Simulated annealing cooling schedule sweep plateaued at val_loss=3.10" in clean_brief
    assert "PRIOR_VERBOSE_HANDOVER_NARRATIVE" not in clean_brief
    assert "INCUMBENT_NARRATIVE_BELIEF" not in clean_brief
    assert "sweep_sa.py" not in clean_brief

    bad_rec_ref = call_cycle(
        {
            "project": str(project),
            "action": "record_round",
            "cycle_id": cid,
            "summary": "Reject unsafe git ref at record time.",
            "incumbent": {"summary": "Unsafe ref test", "git_ref": "--exec=evil"},
        }
    )
    assert bad_rec_ref["isError"] is True and bad_rec_ref["structuredContent"]["error_type"] == "invalid_arguments"

    rec2 = call_cycle(
        {
            "project": str(project),
            "action": "record_round",
            "cycle_id": cid,
            "summary": "Structural rewrite beat target cleanly.",
            "direction": "arch-reset",
            "intent": "explore_new",
            "outcome": "established",
            "metric": "val_loss=2.82",
            "clean_reset": True,
            "stretch_target": "val_loss < 2.85",
            "incumbent": {"summary": "Clean reset winner"},
        }
    )["structuredContent"]
    assert rec2["ok"] is True

    ledger_text = Path(rec2["ledger_path"]).read_text(encoding="utf-8")
    assert "[clean_reset]" in ledger_text
    assert "target=val_loss < 2.85" in ledger_text

    state_file = project / "Kvasir-agent" / "research" / "cycles" / cid / "state.json"
    saved_state = json.loads(state_file.read_text(encoding="utf-8"))
    assert "cleanReset" not in saved_state["ledger"][0] and "stretchTarget" not in saved_state["ledger"][0]
    assert saved_state["ledger"][1]["cleanReset"] is True
    assert saved_state["ledger"][1]["stretchTarget"] == "val_loss < 2.85"

    # Poisoned leading-dash incumbent.gitRef on disk is cleanly rejected before advancing round 3.
    saved_state["incumbent"]["gitRef"] = "--exec=evil"
    state_file.write_text(json.dumps(saved_state, indent=2), encoding="utf-8")
    bad_ref = call_cycle(
        {"project": str(project), "action": "prepare_round", "cycle_id": cid, "clean_reset": True}
    )
    assert bad_ref["isError"] is True and bad_ref["structuredContent"]["error_type"] == "invalid_git_ref"
    assert call_cycle({"project": str(project), "action": "status", "cycle_id": cid})["structuredContent"]["round"] == 2


def test_agy_challenge_probe_inconclusive_and_finish_claim_map(tmp_path):
    import hashlib

    project, raw_call = _init_agy_cycle_caller(tmp_path)

    def call_cycle(args: dict) -> dict:
        return raw_call(args)["structuredContent"]

    cid = call_cycle({
        "project": str(project), "action": "start", "goal": "Stress-test incumbent",
        "rounds": 6, "minutes": 60, "launches": 8,
    })["cycle_id"]

    # Round 1 sets incumbent; rounds 2-3 skip challenge_probe -> co-evolution notice triggers.
    call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": cid})
    call_cycle({
        "project": str(project), "action": "record_round", "cycle_id": cid,
        "summary": "Incumbent M1", "direction": "m1", "intent": "explore_new",
        "outcome": "established", "incumbent": {"summary": "M1 v1", "metric": "0.80"},
    })
    for r in (2, 3):
        call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": cid})
        rec = call_cycle({
            "project": str(project), "action": "record_round", "cycle_id": cid,
            "summary": f"Round {r}", "direction": f"m{r}", "intent": "discriminate", "outcome": "inconclusive",
        })
    assert rec["meta_review_notice"] and "challenge_probe" in rec["meta_review_notice"]

    # Round 4 runs challenge_probe with inconclusive outcome.
    call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": cid})
    probe = call_cycle({
        "project": str(project), "action": "record_round", "cycle_id": cid,
        "summary": "Adversarial hard-case exposes boundary sensitivity",
        "direction": "m1", "intent": "challenge_probe", "outcome": "inconclusive",
    })
    assert probe["ok"] is True
    assert "unchallenged" not in (probe["meta_review_notice"] or "")

    fin = call_cycle({
        "project": str(project), "action": "finish", "cycle_id": cid,
        "summary": "Honest inconclusive final report.",
    })
    assert fin["ok"] is True and fin["claim_map_path"]
    claim_map = json.loads(Path(fin["claim_map_path"]).read_text(encoding="utf-8"))
    report_bytes = Path(fin["report_path"]).read_bytes()
    assert claim_map["report_sha256"] == hashlib.sha256(report_bytes).hexdigest()
    assert any(c["intent"] == "challenge_probe" and c["outcome"] == "inconclusive" for c in claim_map["claims"])


def test_install_agy_hooks_default_and_no_hooks_flag(tmp_path):
    plugin_dir = tmp_path / "agy-hooks-plugin"
    base_env = {k: v for k, v in os.environ.items() if k not in {"ALPHAXIV_API_KEY", "HF_TOKEN", "AGY_PLUGIN_DIR"}}
    base_env.update({"KVASIR_PYTHON": sys.executable, "PYTHONDONTWRITEBYTECODE": "1"})

    def run_install(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(INSTALL_SH), "--plugin-dir", str(plugin_dir), "--plugin-only", "--no-remote-mcp", *args],
            env=base_env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    dry = run_install("--no-hooks", "--dry-run")
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert json.loads(dry.stdout)["hooks_installed"] is False
    assert not plugin_dir.exists()

    installed = run_install("--json")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    summary = json.loads(installed.stdout)
    assert summary["hooks_installed"] is True

    hooks_path = plugin_dir / "hooks.json"
    hook_bin = plugin_dir / "bin" / "kvasir_hook.py"
    assert hooks_path.is_file() and stat.S_IMODE(hooks_path.stat().st_mode) == 0o644
    assert hook_bin.is_file() and stat.S_IMODE(hook_bin.stat().st_mode) == 0o755
    assert (plugin_dir / "bin" / "cycle_workflow.wf").is_file()
    assert (plugin_dir / "bin" / "cycle_workflow.py").is_file()
    hooks_cfg = json.loads(hooks_path.read_text(encoding="utf-8"))
    assert hooks_cfg["kvasir-pdf-guard"]["PreToolUse"][0]["matcher"] == "read_file"
    assert hooks_cfg["kvasir-mcp-guard"]["PreToolUse"][0]["matcher"] == "call_mcp_tool"
    assert isinstance(hooks_cfg["kvasir-stop-guard"]["Stop"], list)
    assert hooks_cfg["kvasir-stop-guard"]["Stop"][0]["command"] == "./bin/kvasir_hook.py"

    disabled = run_install("--no-hooks", "--json")
    assert disabled.returncode == 0, disabled.stdout + disabled.stderr
    assert json.loads(disabled.stdout)["hooks_installed"] is False
    assert not hooks_path.exists()


def test_kvasir_hook_pre_tool_use_and_stop_guards(tmp_path):
    import sqlite3

    hook_script = AGY_ROOT / "plugin" / "bin" / "kvasir_hook.py"
    plugin_root = tmp_path / "installed-plugin"
    plugin_root.mkdir()
    project = tmp_path / "research-project"
    project.mkdir()
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    base_env = {**os.environ, "PLUGIN_ROOT": str(plugin_root), "KVASIR_SOURCE_ROOT": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"}

    def run_hook(payload: dict | str, env: dict[str, str] | None = None) -> dict:
        raw_in = payload if isinstance(payload, str) else json.dumps(payload)
        proc = subprocess.run(
            [str(hook_script)],
            input=raw_in,
            cwd=str(AGY_ROOT / "plugin"),
            env=env or base_env,
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    # Fail-safe on invalid JSON or unknown events.
    assert run_hook("{not-json") == {}
    assert run_hook({"hookEventName": "UnknownEvent"}) == {}

    # PreToolUse read_file: allow non-PDF, block PDF with docling hint or existing paper.md.
    assert run_hook({
        "hookEventName": "PreToolUse", "cwd": str(project),
        "toolCall": {"id": "t1", "name": "read_file", "args": {"Path": str(project / "notes.md")}},
    }) == {}

    pdf_deny = run_hook({
        "hookEventName": "PreToolUse", "cwd": str(project),
        "toolCall": {"id": "t2", "name": "read_file", "args": {"Path": str(project / "Attention.PDF")}},
    })
    assert pdf_deny["decision"] == "deny" and "read_paper.py" in pdf_deny["reason"]
    assert ".work/docling/Attention" in pdf_deny["reason"]

    parsed_md = project / ".work" / "docling" / "NLP" / "Attention" / "paper.md"
    parsed_md.parent.mkdir(parents=True)
    parsed_md.write_text("# Attention\n", encoding="utf-8")
    pdf_deny_existing = run_hook({
        "hookEventName": "PreToolUse", "cwd": str(project),
        "toolCall": {"id": "t3", "name": "read_file", "args": {"Path": str(project / "Attention.pdf")}},
    })
    assert pdf_deny_existing["decision"] == "deny" and str(parsed_md) in pdf_deny_existing["reason"]

    # PreToolUse call_mcp_tool: non-core ignored; invalid/plugin/source project denied.
    assert run_hook({
        "hookEventName": "PreToolUse", "cwd": str(project),
        "toolCall": {"id": "t4", "name": "call_mcp_tool", "args": {"ServerName": "kvasir-agent_alphaxiv", "ToolName": "search", "Arguments": {}}},
    }) == {}
    for bad_project in ("relative/dir", str(project / "missing"), str(plugin_root), str(ROOT)):
        denied = run_hook({
            "hookEventName": "PreToolUse", "cwd": str(project),
            "toolCall": {"id": "t5", "name": "call_mcp_tool", "args": {
                "ServerName": "kvasir-agent_core", "ToolName": "ka_research_status", "Arguments": {"project": bad_project},
            }},
        })
        assert denied["decision"] == "deny", f"Expected deny for project={bad_project}"

    def _live_worker_identity() -> dict[str, object]:
        pid = os.getpid()
        stat_txt = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        return {
            "pid": pid,
            "start": stat_txt[stat_txt.rfind(")") + 2:].split()[19],
            "boot": Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip(),
        }

    # Custom plugin ServerName is guarded identically to kvasir-agent_core.
    custom_denied = run_hook({
        "hookEventName": "PreToolUse", "cwd": str(project),
        "toolCall": {"id": "t5b", "name": "call_mcp_tool", "args": {
            "ServerName": f"{plugin_root.name}_core", "ToolName": "ka_research_status", "Arguments": {"project": str(plugin_root)},
        }},
    })
    assert custom_denied["decision"] == "deny"

    # PreToolUse call_mcp_tool: active research-cycle RunTracker (prefix, concurrency, worker liveness, deadline, budget, retry).
    cid = "c_0123456789abcdef"
    state_path = project / "Kvasir-agent" / "research" / "cycles" / cid / "state.json"
    state_path.parent.mkdir(parents=True)
    state_data = {
        "version": 1, "id": cid, "project": str(project), "status": "active", "phase": "deciding",
        "round": 1, "maxRounds": 4, "launches": 0, "maxLaunches": 2, "requests": [], "pauseRequested": False,
    }
    state_path.write_text(json.dumps(state_data), encoding="utf-8")

    def mcp_run(key: str) -> dict:
        return run_hook({
            "hookEventName": "PreToolUse", "cwd": str(project),
            "toolCall": {"id": "t6", "name": "call_mcp_tool", "args": {
                "ServerName": "kvasir-agent_core", "ToolName": "ka_experiment",
                "Arguments": {"project": str(project), "action": "run", "spec_path": "s.json", "idempotency_key": key},
            }},
        })

    bad_prefix = mcp_run("wrong-prefix-1")
    assert bad_prefix["decision"] == "deny" and f"{cid}-" in bad_prefix["reason"]
    assert mcp_run(f"{cid}-r0001-exp1") == {}

    run_file = project / "Kvasir-agent" / "runs" / "r_owned1" / "run.json"
    run_file.parent.mkdir(parents=True)
    run_file.write_text(
        json.dumps({"run_id": "r_owned1", "status": "running", "idempotency_key": f"{cid}-r0001-exp1", "worker": _live_worker_identity()}),
        encoding="utf-8",
    )
    in_flight = mcp_run(f"{cid}-r0001-exp2")
    assert in_flight["decision"] == "deny" and "r_owned1" in in_flight["reason"]
    assert mcp_run(f"{cid}-r0001-exp1") == {}

    # Dead worker PID does not permanently block future launches in the cycle.
    run_file.write_text(
        json.dumps({"run_id": "r_owned1", "status": "running", "idempotency_key": f"{cid}-r0001-exp1", "worker": {"pid": 999999999, "start": "0", "boot": "dead"}}),
        encoding="utf-8",
    )
    assert mcp_run(f"{cid}-r0001-exp2") == {}

    state_data["maxLaunches"] = 1
    state_path.write_text(json.dumps(state_data), encoding="utf-8")
    run_file.write_text(json.dumps({"run_id": "r_owned1", "status": "completed", "idempotency_key": f"{cid}-r0001-exp1"}), encoding="utf-8")
    exhausted = mcp_run(f"{cid}-r0001-exp2")
    assert exhausted["decision"] == "deny" and "budget exhausted" in exhausted["reason"]
    assert mcp_run(f"{cid}-r0001-exp1") == {}

    # Expired active cycle ignores unrelated experiments while denying runs using its expired prefix.
    expired_state = {**state_data, "deadline": 1}
    state_path.write_text(json.dumps(expired_state), encoding="utf-8")
    assert mcp_run("standalone-exp-1") == {}
    expired_deny = mcp_run(f"{cid}-r0001-exp3")
    assert expired_deny["decision"] == "deny" and "deadline" in expired_deny["reason"]
    state_path.write_text(json.dumps(state_data), encoding="utf-8")

    # Stop hook: respects terminationReason, continuationActive, fullyIdle, debounce, workflow_managed, and uncollected Delphi.
    stop_base = {
        "hookEventName": "Stop", "cwd": str(project), "workspacePaths": [str(project)],
        "artifactDirectoryPath": str(artifacts), "conversationId": "conv-1",
        "terminationReason": "NO_TOOL_CALL", "continuationActive": False,
    }
    assert run_hook({**stop_base, "terminationReason": "USER_CANCELED"}) == {}
    assert run_hook({**stop_base, "continuationActive": True}) == {}
    assert run_hook({**stop_base, "fullyIdle": False}) == {}

    first_stop = run_hook(stop_base)
    assert first_stop["decision"] == "continue" and cid in first_stop["reason"]
    assert (artifacts / "scratch" / ".kvasir_stop_guard.json").is_file()
    assert run_hook(stop_base) == {}

    state_data["workflow_managed"] = True
    state_path.write_text(json.dumps(state_data), encoding="utf-8")
    assert run_hook(stop_base) == {}

    delphi_db = project / ".kvasir" / "delphi" / "mcp" / "coordination.sqlite3"
    delphi_db.parent.mkdir(parents=True)
    deliverable = project / ".kvasir" / "delphi" / "out.md"
    deliverable.write_text("deliverable body\n", encoding="utf-8")
    with sqlite3.connect(delphi_db) as conn:
        conn.executescript(
            "create table deliveries(workflow text, scope text, delivery_id text, data_json text);"
            "create table handoff_events(sequence integer primary key autoincrement, workflow text, scope text, kind text, delivery_id text, data_json text);"
        )
        conn.execute(
            "insert into deliveries values(?,?,?,?)",
            ("idea_spark", "room_1", "art_1", json.dumps({"collected": False, "native_status": "ended", "file_path": str(deliverable)})),
        )
    assert run_hook({**stop_base, "fullyIdle": False}) == {}
    delphi_stop = run_hook(stop_base)
    assert delphi_stop["decision"] == "continue" and "art_1" in delphi_stop["reason"] and "collect" in delphi_stop["reason"]
    assert run_hook(stop_base) == {}

    with sqlite3.connect(delphi_db) as conn:
        conn.execute(
            "update deliveries set data_json=? where delivery_id='art_1'",
            (json.dumps({"collected": True, "native_status": "ended", "file_path": str(deliverable)}),),
        )
    assert run_hook(stop_base) == {}

    # Special URI characters (?, #, %) in project paths open SQLite read-only cleanly.
    special_proj = tmp_path / "proj?q#1%20x"
    sp_db = special_proj / ".kvasir" / "delphi" / "mcp" / "coordination.sqlite3"
    sp_db.parent.mkdir(parents=True)
    sp_deliv = special_proj / ".kvasir" / "delphi" / "d.md"
    sp_deliv.write_text("body\n", encoding="utf-8")
    with sqlite3.connect(sp_db) as conn:
        conn.executescript(
            "create table deliveries(workflow text, scope text, delivery_id text, data_json text);"
            "create table handoff_events(sequence integer primary key autoincrement, workflow text, scope text, kind text, delivery_id text, data_json text);"
        )
        conn.execute(
            "insert into deliveries values(?,?,?,?)",
            ("idea_spark", "r1", "art_uri", json.dumps({"collected": False, "native_status": "ended", "file_path": str(sp_deliv)})),
        )
    sp_stop = run_hook({**stop_base, "cwd": str(special_proj), "workspacePaths": [str(special_proj)], "conversationId": "conv-uri"})
    assert sp_stop["decision"] == "continue" and "art_uri" in sp_stop["reason"]


def test_agy_cycle_store_cross_host_paths_budget_terminals_and_smoke_redaction(tmp_path):
    project, raw_call = _init_agy_cycle_caller(tmp_path)

    def call_cycle(args: dict) -> dict:
        return raw_call(args)["structuredContent"]

    env = {**os.environ, "KVASIR_SOURCE_ROOT": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"}

    # 1. prepare_round does not burn budget on duplicate call, pre-executor pause+resume on final round, or finish.
    c1 = call_cycle({"project": str(project), "action": "start", "goal": "Single round resume test", "rounds": 1})["cycle_id"]
    p1a = call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": c1})
    p1b = call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": c1})
    assert p1a["round"] == 1 and p1b["round"] == 1
    assert call_cycle({"project": str(project), "action": "status", "cycle_id": c1})["round"] == 0
    assert call_cycle({"project": str(project), "action": "pause", "cycle_id": c1})["status"] == "paused"
    resumed = call_cycle({"project": str(project), "action": "resume", "cycle_id": c1})
    assert resumed["ok"] is True and resumed["status"] == "active"

    # Cross-host state.json: Pi-style absolute path inside cycle_dir works; escaping path fails invalid_path.
    c1_dir = project / "Kvasir-agent" / "research" / "cycles" / c1
    r0_res = c1_dir / "rounds" / "0001" / "result.md"
    r0_res.parent.mkdir(parents=True, exist_ok=True)
    r0_res.write_text("# Pi Prior Result\npi-cross-host-sentinel\n", encoding="utf-8")
    sp1 = c1_dir / "state.json"
    st_raw = json.loads(sp1.read_text(encoding="utf-8"))
    st_raw["result"] = str(r0_res)
    sp1.write_text(json.dumps(st_raw, indent=2), encoding="utf-8")
    p_cross = call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": c1})
    assert p_cross["ok"] is True
    assert "pi-cross-host-sentinel" in Path(p_cross["observation_path"]).read_text(encoding="utf-8")
    assert json.loads(sp1.read_text(encoding="utf-8"))["result"] == "rounds/0001/result.md"

    st_bad = json.loads(sp1.read_text(encoding="utf-8"))
    st_bad["result"] = "/etc/passwd"
    sp1.write_text(json.dumps(st_bad, indent=2), encoding="utf-8")
    bad_path = raw_call({"project": str(project), "action": "prepare_round", "cycle_id": c1})
    assert bad_path["isError"] is True and bad_path["structuredContent"]["error_type"] == "invalid_path"

    st_bad["result"] = "rounds/0001/result.md"
    sp1.write_text(json.dumps(st_bad, indent=2), encoding="utf-8")

    # 2. Invented run_ids never fabricate requests; invalid incumbent.run_id rejected by schema.
    bad_rid = raw_call({
        "project": str(project), "action": "record_round", "cycle_id": c1, "summary": "bad",
        "incumbent": {"summary": "x", "run_id": "../escape"},
    })
    assert bad_rid["isError"] is True and bad_rid["structuredContent"]["error_type"] == "invalid_arguments"

    # begin_execution enters phase="executing" so pause keeps status="active" until record_round.
    bex = call_cycle({"project": str(project), "action": "begin_execution", "cycle_id": c1})
    assert bex["ok"] is True and bex["phase"] == "executing" and bex["round"] == 1
    p_mid = call_cycle({"project": str(project), "action": "pause", "cycle_id": c1})
    assert p_mid["status"] == "active" and p_mid["pause_requested"] is True
    rec1 = call_cycle({
        "project": str(project), "action": "record_round", "cycle_id": c1,
        "summary": "Done with ghost id", "run_ids": ["r_nonexistent_ghost"],
    })
    assert rec1["ok"] is True and rec1["launches"] == 0 and rec1["status"] == "paused"

    # 3. Terminal status preservation: finish -> stop keeps completed; record_round/finish reject terminal status.
    fin = call_cycle({"project": str(project), "action": "finish", "cycle_id": c1, "summary": "Completed cleanly."})
    assert fin["ok"] is True and fin["status"] == "completed"
    stopped_after = call_cycle({"project": str(project), "action": "stop", "cycle_id": c1, "reason": "late stop"})
    assert stopped_after["ok"] is True and stopped_after["status"] == "completed"
    assert raw_call({"project": str(project), "action": "record_round", "cycle_id": c1, "summary": "late"})["isError"] is True
    assert raw_call({"project": str(project), "action": "finish", "cycle_id": c1, "summary": "late"})["isError"] is True

    # 4. --smoke call supports --stdin, --json-file, and redacts secrets on error.
    req_file = tmp_path / "smoke_req.json"
    req_file.write_text(json.dumps({"project": str(project), "action": "status", "cycle_id": c1}), encoding="utf-8")
    proc_file = subprocess.run(
        [sys.executable, str(MCP_SCRIPT), "--smoke", "call", "ka_research_cycle", "--json-file", str(req_file)],
        env=env, capture_output=True, text=True, timeout=20,
    )
    assert proc_file.returncode == 0 and json.loads(proc_file.stdout)["cycle_id"] == c1

    proc_stdin = subprocess.run(
        [sys.executable, str(MCP_SCRIPT), "--smoke", "call", "ka_research_cycle", "--stdin"],
        input=json.dumps({"project": str(project), "action": "status", "cycle_id": c1}),
        env=env, capture_output=True, text=True, timeout=20,
    )
    assert proc_stdin.returncode == 0 and json.loads(proc_stdin.stdout)["cycle_id"] == c1

    proc_err = subprocess.run(
        [sys.executable, str(MCP_SCRIPT), "--smoke", "call", "ka_research_cycle", "--json-file", str(tmp_path / "missing-sk-1234567890abcdef123456.json")],
        env=env, capture_output=True, text=True, timeout=20,
    )
    assert proc_err.returncode == 1
    err_doc = json.loads(proc_err.stdout)
    assert err_doc["ok"] is False and "sk-1234567890abcdef123456" not in err_doc["error"] and "[REDACTED]" in err_doc["error"]


def test_kvasir_hook_stop_gestalt_modes_and_ponder_running(tmp_path):
    import sqlite3

    hook_script = AGY_ROOT / "plugin" / "bin" / "kvasir_hook.py"
    plugin_root = tmp_path / "installed-plugin"
    plugin_root.mkdir()
    project = tmp_path / "proj?g#1%20x"
    project.mkdir()
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    env = {**os.environ, "PLUGIN_ROOT": str(plugin_root), "KVASIR_SOURCE_ROOT": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"}

    def run_stop(conv_id: str, proj: Path = project) -> dict:
        payload = {
            "hookEventName": "Stop",
            "cwd": str(proj),
            "workspacePaths": [str(proj)],
            "artifactDirectoryPath": str(artifacts),
            "conversationId": conv_id,
            "terminationReason": "NO_TOOL_CALL",
            "continuationActive": False,
        }
        proc = subprocess.run(
            [str(hook_script)],
            input=json.dumps(payload),
            cwd=str(AGY_ROOT / "plugin"),
            env=env,
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    coord_db = project / ".kvasir" / "delphi" / "mcp" / "coordination.sqlite3"
    coord_db.parent.mkdir(parents=True)
    gestalt_db = project / ".kvasir" / "delphi" / "gestalt-work" / "state.sqlite3"
    gestalt_db.parent.mkdir(parents=True)
    note_file = project / ".kvasir" / "delphi" / "worker_note.md"
    note_file.write_text("archival worker output\n", encoding="utf-8")

    with sqlite3.connect(gestalt_db) as conn:
        conn.execute("create table runs(run_id text primary key, mode text not null, status text not null)")
        conn.executemany(
            "insert into runs values(?,?,?)",
            [
                ("run_hard", "hard", "active"),
                ("run_relay", "relay_climb", "active"),
                ("run_async_done", "async_collaboration", "completed"),
                ("run_async_live", "async_collaboration", "active"),
            ],
        )

    with sqlite3.connect(coord_db) as conn:
        conn.executescript(
            "create table deliveries(workflow text, scope text, delivery_id text, data_json text);"
            "create table handoff_events(sequence integer primary key autoincrement, workflow text, scope text, kind text, delivery_id text, data_json text);"
        )
        for scope_id, did in (("run_hard", "w1"), ("run_relay", "s0-g1"), ("run_async_done", "w_done")):
            conn.execute(
                "insert into deliveries values(?,?,?,?)",
                ("gestalt_work", scope_id, did, json.dumps({"collected": False, "native_status": "ended", "file_path": str(note_file)})),
            )

    assert run_stop("conv-gestalt-skip") == {}

    with sqlite3.connect(coord_db) as conn:
        conn.execute(
            "insert into deliveries values(?,?,?,?)",
            ("gestalt_work", "run_async_live", "w_live", json.dumps({"collected": False, "native_status": "ended", "file_path": str(note_file)})),
        )
    async_res = run_stop("conv-gestalt-async")
    assert async_res["decision"] == "continue" and "run_async_live/w_live" in async_res["reason"]

    # Ponder-Forge workers stay native_status='running' until collected; trigger only when file_path is non-empty.
    ponder_proj = tmp_path / "ponder-stop-proj"
    ponder_proj.mkdir()
    p_db = ponder_proj / ".kvasir" / "delphi" / "mcp" / "coordination.sqlite3"
    p_db.parent.mkdir(parents=True)
    p_result = ponder_proj / ".kvasir" / "delphi" / "ponder_result.md"
    p_result.write_text("", encoding="utf-8")
    with sqlite3.connect(p_db) as conn:
        conn.executescript(
            "create table deliveries(workflow text, scope text, delivery_id text, data_json text);"
            "create table handoff_events(sequence integer primary key autoincrement, workflow text, scope text, kind text, delivery_id text, data_json text);"
        )
        conn.execute(
            "insert into deliveries values(?,?,?,?)",
            ("ponder_forge", "pf_1", "task_1", json.dumps({"collected": False, "native_status": "running", "file_path": str(p_result)})),
        )
    assert run_stop("conv-ponder-empty", ponder_proj) == {}

    p_result.write_text("# Completed Ponder Worker Report\n", encoding="utf-8")
    ponder_res = run_stop("conv-ponder-nonempty", ponder_proj)
    assert ponder_res["decision"] == "continue" and "ponder_forge/pf_1/task_1" in ponder_res["reason"]


def test_agy_cycle_store_stop_active_runs_status_symlink_nonfinite_and_claim_map_split(tmp_path):
    import importlib.util
    import time
    from kvasir_agent.api import call_tool

    project, raw_call = _init_agy_cycle_caller(tmp_path)

    def call_cycle(args: dict) -> dict:
        return raw_call(args)["structuredContent"]

    (project / "dataset.txt").write_text("row\n", encoding="utf-8")
    (project / "slow.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    (project / "fail.py").write_text("import sys\nsys.exit(1)\n", encoding="utf-8")
    (project / "pass.py").write_text(
        "import json, os, pathlib\n"
        "(pathlib.Path(os.environ['KVASIR_RUN_DIR']) / 'metrics.json').write_text(json.dumps({'score': 0.91}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    (project / "env.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "env_id": "env_r2",
                "baseline": {"repo_path": "."},
                "protected_files": [{"path": "pass.py"}],
                "datasets": [{"path": "dataset.txt"}],
                "primary_metric": {"name": "score", "direction": "maximize", "parser": "json_path", "path": "score"},
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    for name, script in (("slow_spec.json", "slow.py"), ("fail_spec.json", "fail.py"), ("pass_spec.json", "pass.py")):
        (project / name).write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "purpose": "baseline",
                    "command": [sys.executable, script],
                    "cwd": ".",
                    "environment_path": "env.json",
                    "method_id": "m1",
                    "seed": 1,
                    "resources": {"timeout_seconds": 30, "max_log_bytes": 65536},
                    "metrics_path": "metrics.json",
                    "outputs": ["metrics.json"],
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    # 1. stop() discovers and stops in-flight <cycle_id>-* runs even before record_round populates state['requests'].
    c_stop = call_cycle({"project": str(project), "action": "start", "goal": "Stop live run test", "rounds": 2})["cycle_id"]
    call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": c_stop})
    call_cycle({"project": str(project), "action": "begin_execution", "cycle_id": c_stop})
    live_key = f"{c_stop}-r0001-live"
    live_run = call_tool("ka_experiment", {"project": str(project), "action": "run", "spec_path": "slow_spec.json", "idempotency_key": live_key})
    assert live_run["ok"] is True, live_run
    live_rid = live_run["run_id"]
    for _ in range(40):
        live_st = call_tool("ka_research_status", {"project": str(project), "run_id": live_rid})["status"]
        if live_st == "running":
            break
        time.sleep(0.05)
    assert live_st in {"starting", "running"}

    stopped = call_cycle({"project": str(project), "action": "stop", "cycle_id": c_stop, "reason": "abort live"})
    assert stopped["ok"] is True and stopped["status"] == "stopped"
    assert any(r.get("run_id") == live_rid for r in stopped["stop_receipts"])
    live_after = call_tool("ka_research_status", {"project": str(project), "run_id": live_rid})
    assert live_after["status"] in {"cancelled", "interrupted", "failed", "completed", "timed_out"}
    saved_stop = json.loads((project / "Kvasir-agent" / "research" / "cycles" / c_stop / "state.json").read_text(encoding="utf-8"))
    assert any(req.get("key") == live_key and req.get("runId") == live_rid for req in saved_stop["requests"])

    # 2. status list mode survives broken symlinks under cycles/.
    cycles_dir = project / "Kvasir-agent" / "research" / "cycles"
    (cycles_dir / "c_deadbeef01234567").symlink_to(tmp_path / "nonexistent-cycle-target")
    (cycles_dir / "dangling-entry").symlink_to(tmp_path / "nonexistent-other")
    listed = call_cycle({"project": str(project), "action": "status"})
    assert listed["ok"] is True and any(item["cycle_id"] == c_stop for item in listed["cycles"])

    # 3. _cycle_promotion_diagnostics & record_round tolerate non-finite metric values in run.json without raising ValueError.
    spec = importlib.util.spec_from_file_location("_test_cycle_store_r2", AGY_ROOT / "plugin" / "bin" / "cycle_store.py")
    assert spec is not None and spec.loader is not None
    cycle_store = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cycle_store)

    def _wait_terminal(rid: str) -> dict:
        for _ in range(100):
            st = call_tool("ka_research_status", {"project": str(project), "run_id": rid})
            if st["status"] in {"completed", "failed", "cancelled", "interrupted", "timed_out"}:
                return st
            time.sleep(0.05)
        raise AssertionError(f"Run {rid} did not reach terminal status")

    c_fin = call_cycle({"project": str(project), "action": "start", "goal": "Claim map split and non-finite metric", "rounds": 4})["cycle_id"]
    call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": c_fin})
    fail_run = call_tool("ka_experiment", {"project": str(project), "action": "run", "spec_path": "fail_spec.json", "idempotency_key": f"{c_fin}-r0001-fail"})
    assert fail_run["ok"] is True
    assert _wait_terminal(fail_run["run_id"])["status"] == "failed"
    r1 = call_cycle({
        "project": str(project), "action": "record_round", "cycle_id": c_fin,
        "summary": "Round 1 failed attempt.", "direction": "m1", "intent": "explore_new", "outcome": "failed",
        "request_keys": [f"{c_fin}-r0001-fail", f"{c_fin}-r0001-unlaunched"], "run_ids": [fail_run["run_id"]],
    })
    assert r1["ok"] is True

    call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": c_fin})
    pass_run1 = call_tool("ka_experiment", {"project": str(project), "action": "run", "spec_path": "pass_spec.json", "idempotency_key": f"{c_fin}-r0002-pass1"})
    pass_run2 = call_tool("ka_experiment", {"project": str(project), "action": "run", "spec_path": "pass_spec.json", "idempotency_key": f"{c_fin}-r0002-pass2"})
    assert pass_run1["ok"] is True and pass_run2["ok"] is True
    assert _wait_terminal(pass_run1["run_id"])["status"] == "completed"
    assert _wait_terminal(pass_run2["run_id"])["status"] == "completed"

    # Non-finite metric directly in _cycle_promotion_diagnostics returns None rather than raising ValueError.
    nan_records = [
        {"run_id": pass_run1["run_id"], "metric": float("nan")},
        {"run_id": pass_run2["run_id"], "metric": float("inf")},
    ]
    assert cycle_store._cycle_promotion_diagnostics(
        str(project), {"runId": pass_run1["run_id"]}, {"runId": pass_run2["run_id"]}, nan_records
    ) is None

    r2 = call_cycle({
        "project": str(project), "action": "record_round", "cycle_id": c_fin,
        "summary": "Round 2 valid pass.", "direction": "m1", "intent": "explore_new", "outcome": "established",
        "request_keys": [f"{c_fin}-r0002-pass1"], "run_ids": [pass_run1["run_id"]],
        "incumbent": {"summary": "Valid M1", "metric": "score=0.91", "run_id": pass_run1["run_id"]},
    })
    assert r2["ok"] is True

    # Corrupt pass_run2 metric to NaN on disk and promote it via record_round: must not crash with ValueError.
    p2_path = project / "Kvasir-agent" / "runs" / pass_run2["run_id"] / "run.json"
    p2_orig = p2_path.read_text(encoding="utf-8")
    p2_doc = json.loads(p2_orig)
    p2_doc["metric"] = float("nan")
    p2_path.write_text(json.dumps(p2_doc), encoding="utf-8")
    try:
        call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": c_fin})
        r3 = call_cycle({
            "project": str(project), "action": "record_round", "cycle_id": c_fin,
            "summary": "Round 3 non-finite metric check.", "direction": "m1", "intent": "verify_robustness", "outcome": "completed",
            "request_keys": [f"{c_fin}-r0002-pass2"], "run_ids": [pass_run2["run_id"]],
            "incumbent": {"summary": "Valid M1", "metric": "score=0.91", "run_id": pass_run1["run_id"]},
        })
        assert r3["ok"] is True
    finally:
        p2_path.write_text(p2_orig, encoding="utf-8")

    # 4. finish() separates failed denominator runs into attempt_receipts and moves unmatched request keys to editorial_gaps.
    finished = call_cycle({"project": str(project), "action": "finish", "cycle_id": c_fin, "summary": "Completed with honest denominator."})
    assert finished["ok"] is True
    cm = json.loads(Path(finished["claim_map_path"]).read_text(encoding="utf-8"))
    assert [r["run_id"] for r in cm["attempt_receipts"]] == [fail_run["run_id"]]
    embedded_ids = [r["run_id"] for r in cm["embedded_run_receipts"]]
    assert pass_run1["run_id"] in embedded_ids
    assert fail_run["run_id"] not in embedded_ids
    assert all(r.get("run_id") is not None for r in cm["embedded_run_receipts"])
    assert f"unmatched_request_key:{c_fin}-r0001-unlaunched" in cm["editorial_gaps"]
    by_claim = {c["claim_id"]: c for c in cm["claims"]}
    assert by_claim["R1"]["run_ids"] == []
    assert pass_run1["run_id"] in by_claim["R2"]["run_ids"]
    assert fail_run["run_id"] not in by_claim["FINAL"]["run_ids"]
    assert not any(issue.startswith("embedded_run_receipts") or issue.startswith("FINAL:") for issue in finished["claim_map_verification"]["issues"])


def test_agy_r3_finish_sync_stop_promotion_self_confirm_symlink_pause_and_hook_tmp(tmp_path, monkeypatch):
    import importlib.util
    import time
    from kvasir_agent.api import call_tool
    from kvasir_agent.services.evidence_contracts import EvidenceError

    project, raw_call = _init_agy_cycle_caller(tmp_path)

    def call_cycle(args: dict) -> dict:
        return raw_call(args)["structuredContent"]

    def _load_mod(path: Path, name: str):
        spec = importlib.util.spec_from_file_location(name, path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    cycle_store = _load_mod(AGY_ROOT / "plugin" / "bin" / "cycle_store.py", "_test_cycle_store_r3")
    kvasir_hook = _load_mod(AGY_ROOT / "plugin" / "bin" / "kvasir_hook.py", "_test_kvasir_hook_r3")

    (project / "dataset.txt").write_text("row\n", encoding="utf-8")
    (project / "slow.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    (project / "run_score.py").write_text(
        "import json, os, pathlib, sys\n"
        "score = float(sys.argv[1])\n"
        "(pathlib.Path(os.environ['KVASIR_RUN_DIR']) / 'metrics.json').write_text(json.dumps({'score': score}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    (project / "env.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "env_id": "env_r3",
                "baseline": {"repo_path": "."},
                "protected_files": [{"path": "run_score.py"}],
                "datasets": [{"path": "dataset.txt"}],
                "primary_metric": {"name": "score", "direction": "maximize", "parser": "json_path", "path": "score"},
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    def _write_spec(name: str, cmd: list[str], method_id: str = "m1") -> str:
        (project / name).write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "purpose": "baseline",
                    "command": cmd,
                    "cwd": ".",
                    "environment_path": "env.json",
                    "method_id": method_id,
                    "seed": 1,
                    "resources": {"timeout_seconds": 30, "max_log_bytes": 65536},
                    "metrics_path": "metrics.json",
                    "outputs": ["metrics.json"],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return name

    slow_spec = _write_spec("slow_spec.json", [sys.executable, "slow.py"])
    s80_spec = _write_spec("s80_spec.json", [sys.executable, "run_score.py", "0.80"], method_id="m_var")
    s100_spec = _write_spec("s100_spec.json", [sys.executable, "run_score.py", "1.00"], method_id="m_var")
    s85_spec = _write_spec("s85_spec.json", [sys.executable, "run_score.py", "0.85"], method_id="m_inc")
    s8501_spec = _write_spec("s8501_spec.json", [sys.executable, "run_score.py", "0.8501"], method_id="m_cand")
    s95_spec = _write_spec("s95_spec.json", [sys.executable, "run_score.py", "0.95"], method_id="m_cand")

    def _wait_terminal(rid: str) -> dict:
        for _ in range(100):
            st = call_tool("ka_research_status", {"project": str(project), "run_id": rid})
            if st["status"] in {"completed", "failed", "cancelled", "interrupted", "timed_out"}:
                return st
            time.sleep(0.05)
        raise AssertionError(f"Run {rid} did not reach terminal status")

    # 1. finish() reconciles untracked <cycle_id>-* and incumbent runs, and stops live runs before writing claim-map/report.
    c_fin = call_cycle({"project": str(project), "action": "start", "goal": "Finish live cleanup", "rounds": 2})["cycle_id"]
    call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": c_fin})
    call_cycle({"project": str(project), "action": "begin_execution", "cycle_id": c_fin})

    ext_inc = call_tool("ka_experiment", {"project": str(project), "action": "run", "spec_path": s85_spec, "idempotency_key": "standalone-baseline-1"})
    pass_prefixed = call_tool("ka_experiment", {"project": str(project), "action": "run", "spec_path": s95_spec, "idempotency_key": f"{c_fin}-r0001-pass"})
    live_prefixed = call_tool("ka_experiment", {"project": str(project), "action": "run", "spec_path": slow_spec, "idempotency_key": f"{c_fin}-r0001-live"})
    assert ext_inc["ok"] and pass_prefixed["ok"] and live_prefixed["ok"]
    assert _wait_terminal(ext_inc["run_id"])["status"] == "completed"
    assert _wait_terminal(pass_prefixed["run_id"])["status"] == "completed"
    for _ in range(40):
        live_st = call_tool("ka_research_status", {"project": str(project), "run_id": live_prefixed["run_id"]})["status"]
        if live_st == "running":
            break
        time.sleep(0.05)
    assert live_st in {"starting", "running"}

    fin = call_cycle(
        {
            "project": str(project),
            "action": "finish",
            "cycle_id": c_fin,
            "summary": "Finished while live run was active and prefixed run was untracked.",
            "incumbent": {"summary": "Standalone baseline", "metric": "score=0.85", "run_id": ext_inc["run_id"]},
        }
    )
    assert fin["ok"] is True and fin["status"] == "completed"
    assert any(item["run_id"] == live_prefixed["run_id"] for item in fin.get("stop_receipts", []))
    live_after = call_tool("ka_research_status", {"project": str(project), "run_id": live_prefixed["run_id"]})
    assert live_after["status"] in {"cancelled", "interrupted", "failed", "completed", "timed_out"}

    cm = json.loads(Path(fin["claim_map_path"]).read_text(encoding="utf-8"))
    embedded_ids = {r["run_id"] for r in cm["embedded_run_receipts"]}
    attempt_by_id = {r["run_id"]: r for r in cm["attempt_receipts"]}
    assert pass_prefixed["run_id"] in embedded_ids
    assert ext_inc["run_id"] in embedded_ids
    assert live_prefixed["run_id"] in attempt_by_id
    assert attempt_by_id[live_prefixed["run_id"]]["run_status"] != "running"
    assert "no_managed_run_receipts_attached" not in cm["editorial_gaps"]
    assert f"incumbent_run_not_completed:{ext_inc['run_id']}" not in cm["editorial_gaps"]
    assert fin["claim_map_verification"] == {"checked": True, "ok": True, "issues": []}

    # 2. _build_record_entry rejects unsafe/leading-dash git_ref, and begin_execution stages clean_reset atomically.
    try:
        cycle_store._build_record_entry(1, {"summary": "bad", "git_ref": "--bad-flag"}, None)
        raise AssertionError("Expected invalid_git_ref")
    except EvidenceError as exc:
        assert exc.kind == "invalid_git_ref"

    c_atomic = call_cycle({"project": str(project), "action": "start", "goal": "Atomic clean reset", "rounds": 1})["cycle_id"]
    call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": c_atomic})
    atomic_sp = project / "Kvasir-agent" / "research" / "cycles" / c_atomic / "state.json"
    atomic_st = json.loads(atomic_sp.read_text(encoding="utf-8"))
    atomic_st["incumbent"] = {"round": 0, "summary": "Poisoned", "gitRef": "--bad-flag"}
    atomic_sp.write_text(json.dumps(atomic_st, indent=2), encoding="utf-8")
    bad_bex = raw_call({"project": str(project), "action": "begin_execution", "cycle_id": c_atomic, "clean_reset": True})
    assert bad_bex["isError"] is True and bad_bex["structuredContent"]["error_type"] == "invalid_git_ref"
    after_bad_bex = json.loads(atomic_sp.read_text(encoding="utf-8"))
    assert after_bad_bex["round"] == 0 and after_bad_bex["phase"] == "deciding"

    # 3. Promotion self-confirm bypass blocked + begin_execution/finish emit promotion_diagnostics.
    r_v1 = call_tool("ka_experiment", {"project": str(project), "action": "run", "spec_path": s80_spec, "idempotency_key": "promo-v1"})["run_id"]
    r_v2 = call_tool("ka_experiment", {"project": str(project), "action": "run", "spec_path": s100_spec, "idempotency_key": "promo-v2"})["run_id"]
    r_cand = call_tool("ka_experiment", {"project": str(project), "action": "run", "spec_path": s8501_spec, "idempotency_key": "promo-cand"})["run_id"]
    r_conf = call_tool("ka_experiment", {"project": str(project), "action": "run", "spec_path": s95_spec, "idempotency_key": "promo-conf"})["run_id"]
    for rid in (r_v1, r_v2, r_cand, r_conf):
        assert _wait_terminal(rid)["status"] == "completed"

    synthetic_records = [
        {"run_id": r_v1, "status": "completed", "metric": 0.80, "spec": {"method_id": "m_var"}},
        {"run_id": r_v2, "status": "completed", "metric": 1.00, "spec": {"method_id": "m_var"}},
        {"run_id": ext_inc["run_id"], "status": "completed", "metric": 0.85, "clean_overlay_result": {"keep_hash": "h_inc"}},
        {"run_id": r_cand, "status": "completed", "metric": 0.8501, "clean_overlay_result": {"keep_hash": "h_cand"}},
        {"run_id": "r_non_terminal", "status": "running", "metric": 0.99, "clean_overlay_result": {"keep_hash": "h_cand"}},
    ]
    diag_self = cycle_store._cycle_promotion_diagnostics(
        str(project),
        {"runId": ext_inc["run_id"]},
        {"runId": r_cand, "confirmationRunIds": [r_cand, r_cand, "r_non_terminal"]},
        synthetic_records,
    )
    assert diag_self is not None
    assert diag_self["status"] == "stage_screening_lead"
    assert diag_self["fresh_confirmation_runs"] == 0
    assert diag_self["deterministic_candidate"] is False

    c_promo = call_cycle({"project": str(project), "action": "start", "goal": "Promo diagnostics", "rounds": 4})["cycle_id"]
    call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": c_promo})
    rec_base = call_cycle(
        {
            "project": str(project),
            "action": "record_round",
            "cycle_id": c_promo,
            "summary": "Base + variance runs",
            "run_ids": [r_v1, r_v2, ext_inc["run_id"]],
            "incumbent": {"summary": "Base", "metric": "score=0.85", "run_id": ext_inc["run_id"]},
        }
    )
    assert rec_base["ok"] is True

    call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": c_promo})
    bex_promo = call_cycle(
        {
            "project": str(project),
            "action": "begin_execution",
            "cycle_id": c_promo,
            "incumbent": {"summary": "Self-confirm attempt", "metric": "score=0.8501", "run_id": r_cand, "confirmation_run_ids": [r_cand]},
        }
    )
    assert bex_promo["ok"] is True
    assert "confirmationRunIds" not in bex_promo["incumbent"]
    assert bex_promo["promotion_diagnostics"]["status"] == "stage_screening_lead"
    assert bex_promo["promotion_diagnostics"]["fresh_confirmation_runs"] == 0

    call_cycle({"project": str(project), "action": "record_round", "cycle_id": c_promo, "summary": "R2 complete"})
    fin_promo = call_cycle(
        {
            "project": str(project),
            "action": "finish",
            "cycle_id": c_promo,
            "summary": "Finish with confirmed incumbent",
            "incumbent": {"summary": "Confirmed", "metric": "score=0.95", "run_id": r_conf, "confirmation_run_ids": [r_conf, r_v2]},
        }
    )
    assert fin_promo["ok"] is True
    assert fin_promo["incumbent"]["confirmationRunIds"] == [r_v2]
    assert fin_promo["promotion_diagnostics"]["fresh_confirmation_runs"] == 1

    # 4. Symlink loop converts RuntimeError to EvidenceError("invalid_path") without crashing direct callers.
    c_sym = call_cycle({"project": str(project), "action": "start", "goal": "Symlink loop", "rounds": 2})["cycle_id"]
    c_sym_dir = project / "Kvasir-agent" / "research" / "cycles" / c_sym
    loop_dir = c_sym_dir / "rounds" / "0001"
    loop_dir.mkdir(parents=True, exist_ok=True)
    (loop_dir / "loop_a").symlink_to(loop_dir / "loop_b")
    (loop_dir / "loop_b").symlink_to(loop_dir / "loop_a")
    ext_loop = tmp_path / "ext_loop"
    ext_loop.symlink_to(ext_loop)

    for bad_fn in (
        lambda: cycle_store._safe_path(c_sym_dir, "rounds/0001/loop_a/file.md"),
        lambda: cycle_store._normalize_cycle_rel(c_sym_dir, str(ext_loop / "art.md")),
    ):
        try:
            bad_fn()
            raise AssertionError("Expected EvidenceError")
        except EvidenceError as exc:
            assert exc.kind == "invalid_path"

    call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": c_sym})
    rec_sym = cycle_store.call_research_cycle(
        {
            "project": str(project),
            "action": "record_round",
            "cycle_id": c_sym,
            "summary": "Symlink artifact path",
            "artifact_path": str(loop_dir / "loop_a" / "artifact.md"),
        }
    )
    assert rec_sym["ok"] is True

    sym_sp = c_sym_dir / "state.json"
    sym_state = json.loads(sym_sp.read_text(encoding="utf-8"))
    sym_state["result"] = "rounds/0001/loop_a/result.md"
    sym_sp.write_text(json.dumps(sym_state, indent=2), encoding="utf-8")
    prep_sym = cycle_store.call_research_cycle({"project": str(project), "action": "prepare_round", "cycle_id": c_sym})
    assert prep_sym["ok"] is False and prep_sym["error_type"] == "invalid_path"

    # 5. pause persists reason into state["error"] and resume clears it.
    c_pause = call_cycle({"project": str(project), "action": "start", "goal": "Pause reason", "rounds": 2})["cycle_id"]
    paused = call_cycle({"project": str(project), "action": "pause", "cycle_id": c_pause, "reason": "Waiting on GPU quota"})
    assert paused["ok"] is True and paused["status"] == "paused" and paused["error"] == "Waiting on GPU quota"
    pause_state = json.loads((project / "Kvasir-agent" / "research" / "cycles" / c_pause / "state.json").read_text(encoding="utf-8"))
    assert pause_state["error"] == "Waiting on GPU quota"
    resumed = call_cycle({"project": str(project), "action": "resume", "cycle_id": c_pause})
    assert resumed["ok"] is True and resumed["error"] is None

    # 6. kvasir_hook._atomic_write_json cleans up .tmp on non-OSError failures too.
    hook_dir = tmp_path / "hook-tmp-cleanup"
    hook_dir.mkdir()
    target_json = hook_dir / "guard.json"

    def _boom_replace(src, dst):
        raise RuntimeError("non-os-failure")

    monkeypatch.setattr(kvasir_hook.os, "replace", _boom_replace)
    try:
        kvasir_hook._atomic_write_json(target_json, {"conv": "sig"})
        raise AssertionError("Expected RuntimeError")
    except RuntimeError as exc:
        assert "non-os-failure" in str(exc)
    assert list(hook_dir.glob("*.tmp")) == []
    assert not target_json.exists()


def test_agy_finish_and_begin_execution_preserve_prior_narrowed_scope(tmp_path):
    import importlib.util

    project, _ = _init_agy_cycle_caller(tmp_path)
    spec = importlib.util.spec_from_file_location("_test_cycle_store_r4_scope", AGY_ROOT / "plugin" / "bin" / "cycle_store.py")
    assert spec is not None and spec.loader is not None
    cycle_store = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cycle_store)

    started = cycle_store.call_research_cycle(
        {"project": str(project), "action": "start", "goal": "Guard narrowed prior round on finish", "rounds": 4}
    )
    assert started["ok"] is True
    cid = started["cycle_id"]
    state_path = project / "Kvasir-agent" / "research" / "cycles" / cid / "state.json"

    assert cycle_store.call_research_cycle({"project": str(project), "action": "prepare_round", "cycle_id": cid})["ok"] is True
    r1 = cycle_store.call_research_cycle(
        {
            "project": str(project),
            "action": "record_round",
            "cycle_id": cid,
            "summary": "Subset diagnostic check only.",
            "direction": "method-a",
            "intent": "discriminate",
            "scope_status": "narrowed_diagnostic",
            "outcome": "exploratory",
        }
    )
    assert r1["ok"] is True

    blocked_finish = cycle_store.call_research_cycle(
        {
            "project": str(project),
            "action": "finish",
            "cycle_id": cid,
            "summary": "Attempted promotion of narrowed round.",
            "scope_status": "original",
            "incumbent": {"summary": "Narrowed mirage", "metric": "slice=0.99"},
        }
    )
    assert blocked_finish["ok"] is False and blocked_finish["error_type"] == "scope_narrowed_incumbent"
    st = json.loads(state_path.read_text(encoding="utf-8"))
    assert st["status"] == "active" and st.get("incumbent") is None and st["ledger"][0].get("incumbent") is None

    assert cycle_store.call_research_cycle({"project": str(project), "action": "prepare_round", "cycle_id": cid})["ok"] is True
    blocked_bex = cycle_store.call_research_cycle(
        {
            "project": str(project),
            "action": "begin_execution",
            "cycle_id": cid,
            "scope_status": "original",
            "incumbent": {"summary": "Narrowed mirage via begin_execution", "metric": "slice=0.99"},
        }
    )
    assert blocked_bex["ok"] is False and blocked_bex["error_type"] == "scope_narrowed_incumbent"
    st = json.loads(state_path.read_text(encoding="utf-8"))
    assert st["round"] == 1 and st["phase"] == "deciding" and st.get("incumbent") is None and st["ledger"][0].get("incumbent") is None

    r2 = cycle_store.call_research_cycle(
        {
            "project": str(project),
            "action": "record_round",
            "cycle_id": cid,
            "summary": "Secondary metric check only.",
            "direction": "method-a",
            "intent": "discriminate",
            "scope_status": "secondary_only",
            "outcome": "exploratory",
        }
    )
    assert r2["ok"] is True

    blocked_secondary = cycle_store.call_research_cycle(
        {
            "project": str(project),
            "action": "finish",
            "cycle_id": cid,
            "summary": "Attempted promotion of secondary_only round.",
            "scope_status": "original",
            "incumbent": {"summary": "Secondary mirage", "metric": "aux=0.98"},
        }
    )
    assert blocked_secondary["ok"] is False and blocked_secondary["error_type"] == "scope_narrowed_incumbent"
    st = json.loads(state_path.read_text(encoding="utf-8"))
    assert st["status"] == "active" and st.get("incumbent") is None and st["ledger"][1].get("incumbent") is None

    honest_finish = cycle_store.call_research_cycle(
        {
            "project": str(project),
            "action": "finish",
            "cycle_id": cid,
            "summary": "Recorded as diagnostic lead instead of incumbent.",
            "scope_status": "original",
            "diagnostic_lead": {"summary": "Secondary diagnostic", "scope": "aux-only"},
        }
    )
    assert honest_finish["ok"] is True and honest_finish["status"] == "completed"
    st = json.loads(state_path.read_text(encoding="utf-8"))
    assert st.get("incumbent") is None and len(st["diagnosticLeads"]) == 1 and st["ledger"][1].get("incumbent") is None

    orig_cid = cycle_store.call_research_cycle(
        {"project": str(project), "action": "start", "goal": "Original scope finish check", "rounds": 3}
    )["cycle_id"]
    orig_state_path = project / "Kvasir-agent" / "research" / "cycles" / orig_cid / "state.json"
    assert cycle_store.call_research_cycle({"project": str(project), "action": "prepare_round", "cycle_id": orig_cid})["ok"] is True

    blocked_r0_bex = cycle_store.call_research_cycle(
        {
            "project": str(project),
            "action": "begin_execution",
            "cycle_id": orig_cid,
            "scope_status": "narrowed_diagnostic",
            "incumbent": {"summary": "Round 0 narrowed mirage", "metric": "slice=0.95"},
        }
    )
    assert blocked_r0_bex["ok"] is False and blocked_r0_bex["error_type"] == "scope_narrowed_incumbent"
    orig_st = json.loads(orig_state_path.read_text(encoding="utf-8"))
    assert orig_st["round"] == 0 and orig_st["phase"] == "deciding" and orig_st.get("incumbent") is None

    assert (
        cycle_store.call_research_cycle(
            {
                "project": str(project),
                "action": "record_round",
                "cycle_id": orig_cid,
                "summary": "Full original benchmark.",
                "direction": "method-b",
                "scope_status": "original",
                "outcome": "exploratory",
            }
        )["ok"]
        is True
    )
    assert cycle_store.call_research_cycle({"project": str(project), "action": "prepare_round", "cycle_id": orig_cid})["ok"] is True
    blocked_bex_narrow = cycle_store.call_research_cycle(
        {
            "project": str(project),
            "action": "begin_execution",
            "cycle_id": orig_cid,
            "scope_status": "secondary_only",
            "incumbent": {"summary": "Explicit secondary_only mirage on begin_execution", "metric": "aux=0.99"},
        }
    )
    assert blocked_bex_narrow["ok"] is False and blocked_bex_narrow["error_type"] == "scope_narrowed_incumbent"
    orig_st = json.loads(orig_state_path.read_text(encoding="utf-8"))
    assert orig_st["round"] == 1 and orig_st["phase"] == "deciding" and orig_st.get("incumbent") is None
    assert orig_st["ledger"][0].get("incumbent") is None

    blocked_narrow_flag = cycle_store.call_research_cycle(
        {
            "project": str(project),
            "action": "finish",
            "cycle_id": orig_cid,
            "summary": "Marked narrowed on finish.",
            "scope_status": "narrowed_diagnostic",
            "incumbent": {"summary": "Should block"},
        }
    )
    assert blocked_narrow_flag["ok"] is False and blocked_narrow_flag["error_type"] == "scope_narrowed_incumbent"

    ok_orig_finish = cycle_store.call_research_cycle(
        {
            "project": str(project),
            "action": "finish",
            "cycle_id": orig_cid,
            "summary": "Promoted original benchmark result.",
            "scope_status": "original",
            "incumbent": {"summary": "Original benchmark win", "metric": "score=0.91"},
        }
    )
    assert ok_orig_finish["ok"] is True and ok_orig_finish["incumbent"]["summary"] == "Original benchmark win"
    orig_st = json.loads(orig_state_path.read_text(encoding="utf-8"))
    assert orig_st["ledger"][0]["incumbent"] is True


def test_agy_cycle_persists_provenance_valid_claim_locations_and_exploratory_mode(tmp_path):
    import time
    from kvasir_agent.api import call_tool
    from kvasir_agent.services.evidence import EvidenceService

    project, raw_call = _init_agy_cycle_caller(tmp_path)

    def call_cycle(args: dict) -> dict:
        return raw_call(args)["structuredContent"]

    (project / "data.txt").write_text("row\n", encoding="utf-8")
    (project / "model.py").write_text("SCORE = 0.80\n", encoding="utf-8")
    (project / "eval.py").write_text(
        "import json, os, pathlib, sys\n"
        "out = pathlib.Path(os.environ['KVASIR_RUN_DIR']) / 'metrics.json'\n"
        "out.write_text(json.dumps({'score': float(sys.argv[1])}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    (project / "env.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "env_id": "env_prov",
                "baseline": {"repo_path": "."},
                "protected_files": [{"path": "eval.py"}],
                "datasets": [{"path": "data.txt"}],
                "primary_metric": {"name": "score", "direction": "maximize", "parser": "json_path", "path": "score"},
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    def _run_spec(name: str, payload: dict, key: str) -> str:
        (project / name).write_text(json.dumps(payload, indent=2), encoding="utf-8")
        started_run = call_tool("ka_experiment", {"project": str(project), "action": "run", "spec_path": name, "idempotency_key": key})
        assert started_run["ok"] is True
        rid = started_run["run_id"]
        for _ in range(100):
            st = call_tool("ka_research_status", {"project": str(project), "run_id": rid})
            if st["status"] in {"completed", "failed", "cancelled", "interrupted", "timed_out"}:
                assert st["status"] == "completed", st
                return rid
            time.sleep(0.05)
        raise AssertionError(f"Run {rid} timed out")

    base_rid = _run_spec(
        "spec_base.json",
        {
            "schema_version": 2,
            "purpose": "baseline",
            "command": [sys.executable, "eval.py", "0.80"],
            "cwd": ".",
            "environment_path": "env.json",
            "method_id": "m_base",
            "seed": 1,
            "resources": {"timeout_seconds": 30, "max_log_bytes": 65536},
            "metrics_path": "metrics.json",
            "outputs": ["metrics.json"],
            "clean_overlay": {"enabled": True, "keep_files": ["model.py"]},
        },
        "prov-base-1",
    )
    (project / "eval.py").write_text(
        "import json, os, pathlib, sys\n"
        "out = pathlib.Path(os.environ['KVASIR_RUN_DIR']) / 'metrics.json'\n"
        "out.write_text(json.dumps({'score': float(sys.argv[1]) + 0.0}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    drifted_rid = _run_spec(
        "spec_drifted.json",
        {
            "schema_version": 2,
            "purpose": "baseline",
            "command": [sys.executable, "eval.py", "0.85"],
            "cwd": ".",
            "environment_path": "env.json",
            "method_id": "m_cand",
            "seed": 2,
            "resources": {"timeout_seconds": 30, "max_log_bytes": 65536},
            "metrics_path": "metrics.json",
            "outputs": ["metrics.json"],
        },
        "prov-drifted-2",
    )
    replay_rid = _run_spec(
        "spec_replay.json",
        {
            "schema_version": 2,
            "purpose": "baseline",
            "command": [sys.executable, "eval.py", "0.83"],
            "cwd": ".",
            "environment_path": "env.json",
            "method_id": "m_replay",
            "seed": 3,
            "resources": {"timeout_seconds": 30, "max_log_bytes": 65536},
            "metrics_path": "metrics.json",
            "outputs": ["metrics.json"],
            "result_origin": {"kind": "replayed", "source_run_id": base_rid},
        },
        "prov-replay-3",
    )
    base_rec = EvidenceService(str(project)).state.read_run(base_rid)
    expected_keep_hash = base_rec["clean_overlay_result"]["keep_hash_exact"]

    # Uncontracted cycle: exploratory mode removes hard pivot/supplement caps while keeping narrowed-scope guard.
    started = call_cycle({"project": str(project), "action": "start", "goal": "Exploratory provenance check", "rounds": 5})
    cid = started["cycle_id"]
    assert started["max_pivots"] is None and started["remaining_pivots"] is None and started["max_supplements_per_direction"] is None

    call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": cid})
    r1 = call_cycle(
        {
            "project": str(project),
            "action": "record_round",
            "cycle_id": cid,
            "summary": "Baseline overlay run.",
            "direction": "d1",
            "decision": "supplement",
            "run_ids": [base_rid],
            "incumbent": {"summary": "Base model", "metric": "score=0.80", "run_id": base_rid},
            "diagnostic_lead": {"summary": "Subset probe", "scope": "low-label", "candidate_path": "model.py", "git_ref": "HEAD"},
        }
    )
    assert r1["ok"] is True
    r1_result_md = Path(r1["result_path"]).read_text(encoding="utf-8")
    assert "## Provenance Diagnostics" in r1_result_md and expected_keep_hash in r1_result_md

    # Second supplement on same direction succeeds without contract, and persists drift/replay/promotion diagnostics.
    call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": cid})
    r2 = call_cycle(
        {
            "project": str(project),
            "action": "record_round",
            "cycle_id": cid,
            "summary": "Drifted + replayed round.",
            "direction": "d1",
            "decision": "supplement",
            "run_ids": [drifted_rid, replay_rid],
            "incumbent": {"summary": "Unconfirmed cand", "metric": "score=0.85", "run_id": drifted_rid},
        }
    )
    assert r2["ok"] is True and r2["supplements_by_direction"] == {"d1": 2}

    state_path = project / "Kvasir-agent" / "research" / "cycles" / cid / "state.json"
    st = json.loads(state_path.read_text(encoding="utf-8"))
    assert st["ledger"][0]["keepHashes"] == {base_rid: expected_keep_hash}
    assert st["ledger"][0]["apparatusDiagnostics"]["apparatus_drifted"] is False
    assert st["ledger"][1]["replayedRunIds"] == [replay_rid]
    assert st["ledger"][1]["apparatusDiagnostics"]["apparatus_drifted"] is True
    assert st["ledger"][1]["promotionDiagnostics"]["status"] == "stage_screening_lead"

    ledger_md = (project / "Kvasir-agent" / "research" / "cycles" / cid / "ledger.md").read_text(encoding="utf-8")
    assert "scope=low-label" in ledger_md and "git=HEAD" in ledger_md and "path=model.py" in ledger_md
    assert "d1=2/unlimited" in ledger_md and "pivots=0/unlimited" in ledger_md
    assert "**Provenance diagnostics**:" in ledger_md
    assert "apparatus_drift=r2" in ledger_md and "promotion=r2:stage_screening_lead" in ledger_md and "replayed_runs=r2(1)" in ledger_md

    # Two pivots succeed in uncontracted mode, while narrowed_diagnostic incumbent promotion stays blocked.
    for direction in ("d2", "d3"):
        call_cycle({"project": str(project), "action": "prepare_round", "cycle_id": cid})
        piv = call_cycle(
            {"project": str(project), "action": "record_round", "cycle_id": cid, "summary": f"Pivot to {direction}", "direction": direction, "decision": "pivot"}
        )
        assert piv["ok"] is True
    assert piv["pivots_used"] == 2 and piv["remaining_pivots"] is None

    blocked_narrow = raw_call(
        {
            "project": str(project),
            "action": "finish",
            "cycle_id": cid,
            "summary": "Try narrowed incumbent without contract.",
            "scope_status": "narrowed_diagnostic",
            "incumbent": {"summary": "Subset win"},
        }
    )
    assert blocked_narrow["isError"] is True and blocked_narrow["structuredContent"]["error_type"] == "scope_narrowed_incumbent"

    fin = call_cycle({"project": str(project), "action": "finish", "cycle_id": cid, "summary": "Completed exploratory provenance cycle."})
    assert fin["ok"] is True and fin["claim_map_verification"]["ok"] is True and fin["claim_map_verification"]["issues"] == []
    cm = json.loads(Path(fin["claim_map_path"]).read_text(encoding="utf-8"))
    by_id = {c["claim_id"]: c for c in cm["claims"]}
    for claim in cm["claims"]:
        assert "ledger.md#round-" not in claim["location"]
        assert "#summary" not in claim["location"]
        assert (project / claim["location"]).is_file(), claim["location"]
    assert by_id["R1"]["keep_hashes"] == {base_rid: expected_keep_hash}
    assert by_id["R2"]["replayed_run_ids"] == [replay_rid]
    assert by_id["FINAL"]["location"] == cm["report_path"]
