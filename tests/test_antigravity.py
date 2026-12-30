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
    call_cycle = lambda args: raw_call(args)["structuredContent"]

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
            "incumbent": {"summary": "Unsafe ref test", "git_ref": "--exec=evil"},
        }
    )["structuredContent"]
    assert rec2["ok"] is True

    ledger_text = Path(rec2["ledger_path"]).read_text(encoding="utf-8")
    assert "[clean_reset]" in ledger_text
    assert "target=val_loss < 2.85" in ledger_text

    saved_state = json.loads(
        (project / "Kvasir-agent" / "research" / "cycles" / cid / "state.json").read_text(encoding="utf-8")
    )
    assert "cleanReset" not in saved_state["ledger"][0] and "stretchTarget" not in saved_state["ledger"][0]
    assert saved_state["ledger"][1]["cleanReset"] is True
    assert saved_state["ledger"][1]["stretchTarget"] == "val_loss < 2.85"

    # Leading-dash incumbent.git_ref is cleanly rejected before advancing round 3.
    bad_ref = call_cycle(
        {"project": str(project), "action": "prepare_round", "cycle_id": cid, "clean_reset": True}
    )
    assert bad_ref["isError"] is True and bad_ref["structuredContent"]["error_type"] == "invalid_git_ref"
    assert call_cycle({"project": str(project), "action": "status", "cycle_id": cid})["structuredContent"]["round"] == 2


def test_agy_challenge_probe_inconclusive_and_finish_claim_map(tmp_path):
    import hashlib

    project, raw_call = _init_agy_cycle_caller(tmp_path)
    call_cycle = lambda args: raw_call(args)["structuredContent"]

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
