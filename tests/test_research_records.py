import json
from pathlib import Path
import subprocess
import sys

from kvasir_agent.services.evidence import EvidenceService
from kvasir_agent.services.research_records import ResearchRecords
from kvasir_agent.services.research_state import now
from test_evidence_v3 import finish, legacy, project, start, write
from kvasir_agent.services.explicit_migration import Migration

ROOT = Path(__file__).resolve().parents[1]


def document(root, kind, record_id, metadata, dependencies=()):
    content = root / f"{record_id}.md"
    content.write_text("Saved research content.\n")
    return {"schema_version": 1, "record_id": record_id, "kind": kind, "title": record_id,
            "content": {"path": content.name},
            "dependencies": list(dependencies), "metadata": metadata}


def register(root, records, doc):
    path = f"{doc['record_id']}.json"
    write(root / path, doc)
    return records.register(path)


def reference(result):
    return {"record_id": result["record_id"], "revision": result["revision"]}


def test_saved_candidate_claim_and_review_versions(project):
    root, state, _ = project
    records = ResearchRecords(str(root))
    candidate = document(root, "candidate", "candidate", {"method_id": "base", "files": [{"path": "evaluate.py"}], "parents": [], "rationale": "Test one change."})
    saved_candidate = register(root, records, candidate)
    claim = document(root, "claim", "claim", {"statement": "The experiment supports the hypothesis.", "limitations": "One task.", "status": "proposal"}, [reference(saved_candidate)])
    saved_claim = register(root, records, claim)
    review = document(root, "review", "review", {"target": claim["content"], "reviewer": "human-declared", "outcome": "partial", "issues": [], "unresolved": ["Replication pending."]}, [reference(saved_claim)])
    saved_review = register(root, records, review)
    assert records.inspect(["review"])[0] == []
    assert saved_review["revision"] == "v1"
    candidate["metadata"]["rationale"] = "Revised rationale."
    updated = register(root, records, candidate)
    assert updated["revision"] != saved_candidate["revision"]
    issues, rows = records.inspect(["review"])
    assert issues == []
    assert Path(saved_candidate["record_path"]).exists()
    (root / "claim.md").write_text("Edited conclusion.\n")
    assert records.inspect(["review"])[0] == []
    saved = records.resolve("claim", saved_claim["revision"])
    assert state.path(saved["materials"]["claim.md"]).read_text() == "Saved research content.\n"


def test_source_receipt_distinguishes_query_coverage_and_actual_excerpt(project):
    root, state, _ = project
    records = ResearchRecords(str(root))
    (root / "paper.txt").write_text("First line.\nEvidence lives here.\n")
    metadata = {"source_id": "arxiv:1234", "version": "v2", "url": "https://example.org/paper", "retrieved_at": now(),
                "submitted_query": "strict query", "effective_query": "broader query", "coverage": {"mode": "abstract", "truncated": True},
                "locators": [{"kind": "lines", "path": "paper.txt", "start": 2, "end": 2, "excerpt": "Evidence lives here."}]}
    source = document(root, "source", "paper", metadata)
    register(root, records, source)
    (root / "paper.txt").write_text("First line.\nUpdated live material.\n")
    failures, rows = records.inspect(["paper"])
    assert not failures
    assert {"source_coverage:abstract", "source_truncated", "query_changed"} <= set(rows[0]["limitations"])
    source["metadata"]["locators"][0]["excerpt"] = "A made-up quote."
    register(root, records, source)
    assert any("locator_excerpt_mismatch" in issue for issue in records.inspect(["paper"])[0])


def test_index_failure_preserves_record_then_explicit_reindex_recovers(project, monkeypatch):
    root, state, _ = project
    records = ResearchRecords(str(root))
    doc = document(root, "negative_result", "negative", {"observation": "No improvement.", "scope": "This configuration.", "explanation": "Mechanism remains uncertain."})
    original = records._write_index
    monkeypatch.setattr(records, "_write_index", lambda: (_ for _ in ()).throw(OSError("disk failure")))
    result = register(root, records, doc)
    assert result["derivation_status"] == "partial" and Path(result["record_path"]).exists()
    monkeypatch.setattr(records, "_write_index", original)
    assert records.reindex()["records"] == 1
    index = json.loads(Path(result["index_path"]).read_text())
    assert Path(index["entries"][0]["content_path"]).read_text() == "Saved research content.\n"


def test_explicit_index_discovers_preserved_migration_paths(tmp_path):
    state = legacy(tmp_path, multiple=True)
    migration = Migration(state)
    migration.apply(migration.plan())
    result = ResearchRecords(str(tmp_path)).reindex()
    assert result["legacy_paths"] > 0
    index = json.loads(Path(result["index_path"]).read_text())
    assert all(Path(x["archived_path"]).exists() for x in index["legacy_paths"])
    assert all(x["trust"] == "legacy_unverified" for x in index["legacy_paths"])


def test_research_cli_and_mcp_check_share_explicit_project(project):
    root, state, _ = project
    records = ResearchRecords(str(root))
    doc = document(root, "negative_result", "negative", {"observation": "Failure.", "scope": "One test.", "explanation": "Unknown."})
    write(root / "negative.json", doc)
    proc = subprocess.run([sys.executable, str(ROOT / "scripts/ka_admin.py"), "research-register", "--project", str(root), "--spec-path", "negative.json"], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    write(root / "check.json", {"schema_version": 2, "target": "research", "record_ids": ["negative"]})
    assert EvidenceService(str(root)).check("check.json")["ok"]


def test_concurrent_research_registration_keeps_all_authority_and_index_entries(project):
    from concurrent.futures import ThreadPoolExecutor
    root, state, _ = project
    paths = []
    for index in range(8):
        doc = document(root, "negative_result", f"negative-{index}", {"observation": "No improvement.", "scope": "One trial.", "explanation": "Unknown."})
        paths.append(write(root / f"negative-{index}.json", doc))
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda path: ResearchRecords(str(root)).register(path), paths))
    assert all(result["derivation_status"] == "complete" for result in results)
    index = json.loads(state.path("research/index.json").read_text())
    assert len(index["entries"]) == 8
    assert len({entry["record_id"] for entry in index["entries"]}) == 8


def test_narrowed_claim_validation_and_negative_result_index_summary(project):
    root, state, _ = project
    records = ResearchRecords(str(root))
    failed_run = start(project, key="prior-failed")
    assert finish(state, failed_run)["status"] == "completed"
    indep_run = start(project, key="indep-valid")
    assert finish(state, indep_run)["status"] == "completed"

    idea = document(
        root,
        "idea",
        "orig-idea",
        {
            "hypothesis": "Method A beats strong baseline overall.",
            "alternatives": ["Method B"],
            "distinguishing_experiment": "Paired 5-seed benchmark.",
            "falsification": "Loses to baseline on >=3/5 datasets.",
        },
    )
    saved_idea = register(root, records, idea)

    narrowed_unverified = document(
        root,
        "claim",
        "narrowed-no-indep",
        {
            "statement": "Method A helps on low-label subset.",
            "limitations": "Narrowed from original claim.",
            "status": "supported",
            "origin_record": reference(saved_idea),
            "scope_relation": "narrowed_requires_independent_test",
            "prior_failed_run_ids": [failed_run],
        },
        [reference(saved_idea)],
    )
    register(root, records, narrowed_unverified)
    issues, rows = records.inspect(["narrowed-no-indep"])
    assert issues == []
    assert rows[0]["status"] == "checked_with_limits"
    assert "narrowed_claim_lacks_independent_validation" in rows[0]["limitations"]

    narrowed_reused = document(
        root,
        "claim",
        "narrowed-reused",
        {
            "statement": "Method A helps on low-label subset.",
            "limitations": "Reuses original run.",
            "status": "supported",
            "origin_record": reference(saved_idea),
            "scope_relation": "narrowed_requires_independent_test",
            "prior_failed_run_ids": [failed_run],
            "independent_validation_run_ids": [failed_run],
        },
    )
    register(root, records, narrowed_reused)
    reused_issues, reused_rows = records.inspect(["narrowed-reused"])
    assert any("narrowed_claim_reuses_failed_runs" in item for item in reused_issues)
    assert reused_rows[0]["status"] == "stale_or_invalid"

    diagnostic_valid = document(
        root,
        "claim",
        "diagnostic-valid",
        {
            "statement": "Method A gain holds on held-out low-label tasks.",
            "limitations": "Low-label regime only.",
            "status": "supported",
            "origin_record": reference(saved_idea),
            "scope_relation": "diagnostic_pivot",
            "prior_failed_run_ids": [failed_run],
            "independent_validation_run_ids": [indep_run],
        },
    )
    register(root, records, diagnostic_valid)
    valid_issues, valid_rows = records.inspect(["diagnostic-valid"])
    assert valid_issues == []
    assert valid_rows[0]["limitations"] == []
    assert valid_rows[0]["status"] == "checked"

    neg = document(
        root,
        "negative_result",
        "neg-method-a",
        {
            "observation": "Loses by 1.8 points after equalizing training budget.",
            "scope": "Main benchmark (5 seeds).",
            "explanation": "Regularizer suppresses capacity.",
            "direction_id": "method-a",
            "comparator": "Strong baseline X",
            "falsified_prediction": "Method A beats Baseline X at equal budget",
        },
    )
    neg["run_ids"] = [failed_run]
    register(root, records, neg)
    index = json.loads(state.path("research/index.json").read_text())
    neg_entry = next(e for e in index["entries"] if e["record_id"] == "neg-method-a")
    assert neg_entry["direction_id"] == "method-a"
    assert "Method A beats Baseline X" in neg_entry["summary"]


def test_material_hashes_review_repair_kind_and_inconclusive_records(project):
    root, state, _ = project
    records = ResearchRecords(str(root))
    (root / "target.md").write_text("# Target\nClaim 1.\n", encoding="utf-8")

    # Approved review with repair_kind=research is flagged as invalid.
    bad_review = document(
        root,
        "review",
        "rev-bad-repair",
        {
            "target": {"path": "target.md"},
            "reviewer": "independent_verifier",
            "outcome": "approved",
            "issues": [],
            "unresolved": [],
            "repair_kind": "research",
            "finding_scopes": ["draft"],
        },
    )
    register(root, records, bad_review)
    issues, rows = records.inspect(["rev-bad-repair"])
    assert any("approved_review_requires_repair_kind_none" in item for item in issues)
    assert rows[0]["status"] == "stale_or_invalid"

    # Approved review with repair_kind=none and evidence_outcome=inconclusive records a reliable inconclusive limitation.
    ok_inconclusive = document(
        root,
        "review",
        "rev-inconclusive",
        {
            "target": {"path": "target.md"},
            "reviewer": "independent_verifier",
            "outcome": "approved",
            "issues": [],
            "unresolved": [],
            "repair_kind": "none",
            "evidence_outcome": "inconclusive",
            "finding_scopes": ["application"],
        },
    )
    saved_rev = register(root, records, ok_inconclusive)
    issues, rows = records.inspect(["rev-inconclusive"])
    assert issues == []
    assert "reliable_inconclusive_finding" in rows[0]["limitations"]

    # Claim with evidence_kind and status=inconclusive records claim_inconclusive limitation.
    inc_claim = document(
        root,
        "claim",
        "claim-inconclusive",
        {
            "statement": "Signal variance leaves effect size indeterminate.",
            "limitations": "Needs larger sample.",
            "status": "inconclusive",
            "evidence_kind": "empirical",
            "claim_map_location": "report.md#sec-3",
        },
    )
    register(root, records, inc_claim)
    c_issues, c_rows = records.inspect(["claim-inconclusive"])
    assert c_issues == []
    assert "claim_inconclusive" in c_rows[0]["limitations"]

    # Tampering with a snapshotted material copy is detected via saved material_hashes.
    rev_json = json.loads(Path(saved_rev["record_path"]).read_text(encoding="utf-8"))
    snap_rel = rev_json["materials"]["target.md"]
    state.path(snap_rel).write_text("# Tampered Target\n", encoding="utf-8")
    tamper_issues, tamper_rows = records.inspect(["rev-inconclusive"])
    assert any("material_snapshot_modified:target.md" in item for item in tamper_issues)
    assert tamper_rows[0]["status"] == "stale_or_invalid"


def test_research_records_echo_diagnostics_detects_single_origin_echo_vs_distinct_origins(project):
    root, _state, _ = project
    records = ResearchRecords(str(root))
    (root / "p1.txt").write_text("Line 1\nEcho finding.\n", encoding="utf-8")
    (root / "p2.txt").write_text("Line 1\nDistinct finding.\n", encoding="utf-8")

    # Two source records pointing to different URL variants of the SAME arXiv paper.
    s1 = register(root, records, document(root, "source", "src-abs", {
        "source_id": "paper-abs", "version": "v1", "url": "https://arxiv.org/abs/2612.24280v1",
        "retrieved_at": now(), "submitted_query": "q", "effective_query": "q",
        "coverage": {"mode": "fulltext", "truncated": False},
        "locators": [{"kind": "lines", "path": "p1.txt", "start": 2, "end": 2, "excerpt": "Echo finding."}],
    }))
    s2 = register(root, records, document(root, "source", "src-pdf", {
        "source_id": "paper-pdf", "version": "v2", "url": "https://arxiv.org/pdf/2612.24280v2.pdf",
        "retrieved_at": now(), "submitted_query": "q", "effective_query": "q",
        "coverage": {"mode": "fulltext", "truncated": False},
        "locators": [{"kind": "lines", "path": "p1.txt", "start": 2, "end": 2, "excerpt": "Echo finding."}],
    }))
    s3 = register(root, records, document(root, "source", "src-other", {
        "source_id": "paper-other", "version": "v1", "url": "https://example.org/distinct-study",
        "retrieved_at": now(), "submitted_query": "q", "effective_query": "q",
        "coverage": {"mode": "fulltext", "truncated": False},
        "locators": [{"kind": "lines", "path": "p2.txt", "start": 2, "end": 2, "excerpt": "Distinct finding."}],
    }))

    register(root, records, document(root, "claim", "claim-a", {
        "statement": "Claim A from abs URL.", "limitations": "None.", "status": "supported",
    }, [reference(s1)]))
    register(root, records, document(root, "claim", "claim-b", {
        "statement": "Claim B from pdf URL.", "limitations": "None.", "status": "supported",
    }, [reference(s2)]))
    register(root, records, document(root, "claim", "claim-c", {
        "statement": "Claim C from distinct origin.", "limitations": "None.", "status": "supported",
    }, [reference(s3)]))

    # Claims A and B echo the same canonical arXiv origin -> single_origin_echo_risk=True, echo_ratio=0.5.
    write(root / "check-echo.json", {"schema_version": 2, "target": "research", "record_ids": ["claim-a", "claim-b"]})
    checked = EvidenceService(str(root)).check("check-echo.json")
    assert checked["ok"] and checked["status"] == "passed"
    report = json.loads(Path(checked["report_path"]).read_text(encoding="utf-8"))
    diag = report["echo_diagnostics"]
    assert diag["total_origin_mentions"] == 2
    assert diag["unique_origin_count"] == 1
    assert diag["source_echo_ratio"] == 0.5
    assert diag["single_origin_echo_risk"] is True
    assert diag["single_origin_echo_groups"] == [{"origin": "arxiv:2612.24280", "record_ids": ["claim-a", "claim-b"]}]

    # Claims A and C have distinct canonical origins -> zero echo, no single-origin echo risk.
    diag_distinct = records.echo_diagnostics(["claim-a", "claim-c"])
    assert diag_distinct["unique_origin_count"] == 2
    assert diag_distinct["source_echo_ratio"] == 0.0
    assert diag_distinct["single_origin_echo_risk"] is False
