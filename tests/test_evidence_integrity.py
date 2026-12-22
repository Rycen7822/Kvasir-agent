"""Saved import mapping, provenance, metric consistency and clean-overlay checks."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kvasir_agent.api import call_tool
from kvasir_agent.services.clean_overlay import (
    chmod_tree_readonly,
    force_rmtree,
    hash_keep_files,
    hash_keep_files_exact,
    stage_base_snapshot,
)
from kvasir_agent.services.evidence import EvidenceService
from kvasir_agent.services.evidence_contracts import EvidenceError
from test_evidence_v3 import project, start, finish, write


def imported(project):
    root, state, _ = project
    write(root / "external.json", {"score": .9})
    manifest = {"schema_version": 1, "origin": {"type": "external_run", "source": "lab", "run_id": "outside"},
                "environment_path": "environment.json", "method_id": "external", "seed": 3,
                "metrics_path": "external.json", "artifacts": [{"path": "external.json"}]}
    write(root / "import.json", manifest)
    service = EvidenceService(str(root))
    return root, state, service, service.import_evidence("import.json")


@pytest.mark.parametrize("fault", ["bytes", "missing", "saved_metric", "identity"])
def test_idempotent_import_rechecks_saved_target(project, fault):
    root, state, service, result = imported(project)
    folder = state.path(f"artifacts/imports/{result['import_id']}")
    record = json.loads((folder / "record.json").read_text())
    if fault == "bytes":
        (folder / "artifact-0").write_text('{"score": 0}')
    elif fault == "missing":
        (folder / "artifact-0").unlink()
    else:
        record["metric" if fault == "saved_metric" else "trust"] = 100 if fault == "saved_metric" else "managed_local"
        (folder / "record.json").write_text(json.dumps(record))
    with pytest.raises(EvidenceError) as exc:
        service.import_evidence("import.json")
    assert exc.value.kind == "import_record_invalid"
    write(root / "check.json", {"schema_version": 2, "target": "import", "import_id": result["import_id"]})
    checked = service.check("check.json")
    assert checked["ok"] and checked["status"] == "failed"


def test_import_check_uses_saved_bytes_when_original_is_gone(project):
    root, state, service, result = imported(project)
    (root / "external.json").unlink()
    write(root / "check.json", {"schema_version": 2, "target": "import", "import_id": result["import_id"]})
    checked = service.check("check.json")
    assert checked["ok"]
    report = json.loads(Path(checked["report_path"]).read_text())
    assert report["evidence"][0]["trust"] == "external_unverified"
    assert report["integrity_check"] == "not_performed"
    assert report["assessment"]["integrity"] == "not_assessed"
    assert report["scientific_validity"] == "not_assessed"


def _init_git_repo(root: Path, tracked_files: list[str]) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(key, None)
    subprocess.run(["git", "init", "-q", str(root)], check=True, env=env)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.com"], check=True, env=env)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "Test"], check=True, env=env)
    subprocess.run(["git", "-C", str(root), "add", "--", *tracked_files], check=True, env=env)
    subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", "baseline"], check=True, env=env)
    return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True, env=env).strip()


def test_clean_overlay_runs_isolated_records_hash_and_cleans_up(project):
    root, state, spec = project
    (root / "candidate.py").write_text("VALUE = 0.5\n", encoding="utf-8")
    commit = _init_git_repo(root, ["evaluate.py", "data.txt", "candidate.py"])
    # Uncommitted candidate edit should be overlaid onto the clean HEAD snapshot.
    (root / "candidate.py").write_text("VALUE = 0.9\n", encoding="utf-8")

    code = (
        "import json, os, pathlib, subprocess, sys; "
        "sys.path.insert(0, str(pathlib.Path.cwd())); "
        "import candidate; "
        "assert os.environ.get('KVASIR_CLEAN_OVERLAY') == '1'; "
        f"assert pathlib.Path.cwd().resolve() != pathlib.Path({str(root)!r}).resolve(); "
        "assert pathlib.Path(os.environ['TMPDIR']).is_dir(); "
        "git = subprocess.run(['git', 'rev-parse', '--show-toplevel'], capture_output=True); "
        "assert git.returncode != 0, git.stdout; "
        "pathlib.Path('scratch_in_cwd.txt').write_text('ephemeral'); "
        "p = pathlib.Path(os.environ['KVASIR_RUN_DIR']); "
        "(p / 'metrics.json').write_text(json.dumps({'score': candidate.VALUE}))"
    )
    v2_spec = {
        **spec,
        "schema_version": 2,
        "command": [sys.executable, "-c", code],
        "clean_overlay": {"enabled": True, "keep_files": ["candidate.py"]},
    }
    write(root / "run.json", v2_spec)
    run_id = start(project, key="overlay-ok")
    record = finish(state, run_id)

    assert (record["status"], record["evidence_status"], record["metric"]) == ("completed", "recorded", 0.9)
    assert not state.path(f"runs/{run_id}/overlay_work").exists()
    assert not state.path(f"runs/{run_id}/overlay_tmp").exists()
    assert not (root / "scratch_in_cwd.txt").exists()

    service = EvidenceService(str(root))
    receipt = service.status(run_id)
    assert receipt["clean_overlay_verified"] is True
    overlay_info = receipt["clean_overlay"]
    assert overlay_info["method"] == "git_archive"
    assert overlay_info["base_ref"] == commit
    assert overlay_info["keep_files"] == ["candidate.py"]
    assert len(overlay_info["keep_hash"]) == 16
    assert overlay_info["keep_hash"] == hash_keep_files(root, ["candidate.py"])

    # Whitespace-only edits produce the exact same structural keep_hash.
    (root / "candidate.py").write_text("\nVALUE   =   0.9   \n\n", encoding="utf-8")
    assert hash_keep_files(root, ["candidate.py"]) == overlay_info["keep_hash"]

    write(root / "check.json", {"schema_version": 1, "target": "run", "run_id": run_id})
    checked = service.check("check.json")
    assert checked["ok"] and checked["status"] == "passed"


def test_clean_overlay_catches_untracked_workspace_dependency(project):
    root, state, spec = project
    (root / "candidate.py").write_text("VALUE = 0.5\n", encoding="utf-8")
    _init_git_repo(root, ["evaluate.py", "data.txt", "candidate.py"])

    # Leave an untracked helper script in the workspace and depend on it in candidate.py.
    (root / "sweep_helper.py").write_text("BONUS = 0.25\n", encoding="utf-8")
    (root / "candidate.py").write_text("import sweep_helper\nVALUE = 0.5 + sweep_helper.BONUS\n", encoding="utf-8")

    code = (
        "import json, os, pathlib, sys; "
        "sys.path.insert(0, str(pathlib.Path.cwd())); "
        "import candidate; "
        "p = pathlib.Path(os.environ['KVASIR_RUN_DIR']); "
        "(p / 'metrics.json').write_text(json.dumps({'score': candidate.VALUE}))"
    )
    dirty_spec = {**spec, "schema_version": 2, "command": [sys.executable, "-c", code]}
    write(root / "run.json", dirty_spec)
    dirty_run_id = start(project, key="dirty-pass")
    dirty_record = finish(state, dirty_run_id)
    assert (dirty_record["status"], dirty_record["evidence_status"], dirty_record["metric"]) == ("completed", "recorded", 0.75)

    clean_spec = {**dirty_spec, "clean_overlay": {"enabled": True, "keep_files": ["candidate.py"]}}
    write(root / "run.json", clean_spec)
    clean_run_id = start(project, key="clean-catch")
    clean_record = finish(state, clean_run_id)

    assert clean_record["status"] == "failed"
    assert clean_record["evidence_status"] == "invalid"
    stderr = state.path(f"runs/{clean_run_id}/stderr.log").read_text(encoding="utf-8")
    assert "sweep_helper" in stderr
    receipt = EvidenceService(str(root)).status(clean_run_id)
    assert receipt["clean_overlay_verified"] is False
    assert receipt["clean_overlay"]["verified"] is False
    assert not state.path(f"runs/{clean_run_id}/overlay_work").exists()
    assert not state.path(f"runs/{clean_run_id}/overlay_tmp").exists()


def test_clean_overlay_rejects_invalid_keep_files_cwd_and_base_ref(project):
    root, state, spec = project
    repo = root / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (repo / ".work").mkdir(parents=True)
    (repo / ".work" / "tmp.py").write_text("x = 1\n")
    (repo / "good.py").write_text("VALUE = 1\n")
    (repo / "link.py").symlink_to(repo / "good.py")
    (root / "outside").mkdir()
    (root / "outside.py").write_text("SECRET = 1\n")

    env = json.loads((root / "environment.json").read_text())
    env["baseline"]["repo_path"] = "repo"
    write(root / "environment.json", env)

    cases = [
        ("traversal", {"schema_version": 2, "cwd": "repo", "clean_overlay": {"enabled": True, "keep_files": ["../outside.py"]}}, "invalid_overlay_keep"),
        ("excluded_git", {"schema_version": 2, "cwd": "repo", "clean_overlay": {"enabled": True, "keep_files": [".git/HEAD"]}}, "invalid_overlay_keep"),
        ("excluded_work", {"schema_version": 2, "cwd": "repo", "clean_overlay": {"enabled": True, "keep_files": [".work/tmp.py"]}}, "invalid_overlay_keep"),
        ("symlink", {"schema_version": 2, "cwd": "repo", "clean_overlay": {"enabled": True, "keep_files": ["link.py"]}}, "invalid_overlay_keep"),
        ("missing", {"schema_version": 2, "cwd": "repo", "clean_overlay": {"enabled": True, "keep_files": ["absent.py"]}}, "invalid_overlay_keep"),
        ("cwd_outside", {"schema_version": 2, "cwd": "outside", "clean_overlay": {"enabled": True, "keep_files": ["good.py"]}}, "invalid_overlay_cwd"),
        ("bad_ref", {"schema_version": 2, "cwd": "repo", "clean_overlay": {"enabled": True, "keep_files": ["good.py"], "base_ref": "--exec=evil"}}, "invalid_overlay_base_ref"),
        ("v1_rejected", {"schema_version": 1, "cwd": "repo", "clean_overlay": {"enabled": True, "keep_files": ["good.py"]}}, "invalid_spec"),
    ]
    for name, overrides, expected_kind in cases:
        write(root / "run.json", {**spec, **overrides})
        result = call_tool("ka_experiment", {"action": "run", "project": str(root), "spec_path": "run.json", "idempotency_key": f"bad-{name}"})
        assert not result["ok"], (name, result)
        assert result["error_type"] == expected_kind, (name, result)
    assert not state.path("runs").exists()


def test_clean_overlay_fallback_copy_excludes_and_force_rmtree(tmp_path):
    src = tmp_path / "src"
    (src / "sub").mkdir(parents=True)
    (src / "sub" / "app.py").write_text("print('ok')\n")
    (src / ".work").mkdir()
    (src / ".work" / "scratch.py").write_text("x = 1\n")
    (src / "results.tsv").write_text("score\n1.0\n")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (src / "escape_link").symlink_to(outside)

    dst = tmp_path / "snap"
    meta = stage_base_snapshot(src, dst)
    assert meta == {"method": "clean_copy", "resolved_ref": None}
    assert (dst / "sub" / "app.py").is_file()
    assert not (dst / ".work").exists()
    assert not (dst / "results.tsv").exists()
    assert not (dst / "escape_link").exists()

    with pytest.raises(ValueError):
        stage_base_snapshot(src, tmp_path / "snap2", base_ref="nonexistent-ref")

    # Verify force_rmtree deletes read-only files and directories cleanly.
    ro_dir = dst / "readonly"
    ro_dir.mkdir()
    ro_file = ro_dir / "locked.txt"
    ro_file.write_text("locked")
    os.chmod(ro_file, 0o444)
    os.chmod(ro_dir, 0o555)
    force_rmtree(dst)
    assert not dst.exists()


def test_hash_keep_files_exact_distinguishes_indentation_and_chmod_readonly_skips_symlinks(tmp_path):
    import stat

    # Python indentation variants share 16-hex keep_hash but get distinct 64-hex exact digests.
    d1 = tmp_path / "v1"
    d2 = tmp_path / "v2"
    d1.mkdir()
    d2.mkdir()
    (d1 / "prog.py").write_text("if True:\n    x = 1\ny = 2\n", encoding="utf-8")
    (d2 / "prog.py").write_text("if True:\n    x = 1\n    y = 2\n", encoding="utf-8")

    h1 = hash_keep_files(d1, ["prog.py"])
    h2 = hash_keep_files(d2, ["prog.py"])
    assert len(h1) == 16 and h1 == h2
    e1 = hash_keep_files_exact(d1, ["prog.py"])
    e2 = hash_keep_files_exact(d2, ["prog.py"])
    assert len(e1) == 64 and len(e2) == 64 and e1 != e2

    # chmod_tree_readonly strips write bits bottom-up and strictly skips file & directory symlinks.
    ext_dir = tmp_path / "external_dir"
    ext_dir.mkdir()
    ext_file = ext_dir / "target.txt"
    ext_file.write_text("untouched", encoding="utf-8")
    os.chmod(ext_dir, 0o755)
    os.chmod(ext_file, 0o644)

    tree = tmp_path / "ro_tree"
    sub = tree / "nested"
    sub.mkdir(parents=True)
    inner_file = sub / "data.py"
    inner_file.write_text("x = 1\n", encoding="utf-8")
    (sub / "link_file").symlink_to(ext_file)
    (tree / "link_dir").symlink_to(ext_dir)

    chmod_tree_readonly(tree)
    assert (stat.S_IMODE(inner_file.lstat().st_mode) & 0o222) == 0
    assert (stat.S_IMODE(sub.lstat().st_mode) & 0o222) == 0
    assert (stat.S_IMODE(tree.lstat().st_mode) & 0o222) == 0
    # External symlink targets MUST remain writable (never followed).
    assert (stat.S_IMODE(ext_file.lstat().st_mode) & 0o200) != 0
    assert (stat.S_IMODE(ext_dir.lstat().st_mode) & 0o200) != 0

    force_rmtree(tree)
    assert not tree.exists()
    assert ext_file.is_file()


def test_claim_map_check_verifies_embedded_receipts_and_rejects_bare_passed(project):
    import hashlib

    root, state, _ = project
    service = EvidenceService(str(root))
    run_id = start(project, key="claim-map-run")
    record = finish(state, run_id)
    assert record["status"] == "completed"
    assert record["execution_receipt"]["exit_code"] == 0
    assert record["execution_receipt"]["timed_out"] is False
    assert all(len(a["sha256"]) == 64 for a in record["artifacts"])

    deliverable = root / "final_report.md"
    deliverable.write_text("# Final Report\nMeasured score from managed run.\n", encoding="utf-8")
    deliverable_sha = hashlib.sha256(deliverable.read_bytes()).hexdigest()

    # Valid claim-map passes embedded receipt verification.
    write(root / "claim-map.json", {
        "schema_version": 1,
        "deliverable_path": "final_report.md",
        "deliverable_sha256": deliverable_sha,
        "claims": [{"claim_id": "C1", "location": "final_report.md#L2", "run_ids": [run_id]}],
        "embedded_run_receipts": [{"run_id": run_id}],
    })
    write(root / "check-claim-map.json", {
        "schema_version": 2, "target": "claim_map", "claim_map_path": "claim-map.json",
    })
    ok = service.check("check-claim-map.json")
    assert ok["ok"] and ok["status"] == "passed"
    ok_report = json.loads(Path(ok["report_path"]).read_text(encoding="utf-8"))
    assert ok_report["integrity_check"] == "embedded_receipts"
    assert ok_report["assessment"]["integrity"] == "embedded_receipts_verified"

    # Bare "passed" label without real run/record/verdict binding is rejected.
    write(root / "bare-claim-map.json", {
        "schema_version": 1,
        "claims": [{"claim_id": "C_bare", "status": "passed"}],
        "embedded_receipts": ["passed"],
    })
    write(root / "check-bare.json", {
        "schema_version": 2, "target": "claim_map", "claim_map_path": "bare-claim-map.json",
    })
    bad = service.check("check-bare.json")
    assert bad["ok"] and bad["status"] == "failed"
    assert any("bare_passed_label_without_evidence" in item for item in bad["issues"])

    # Tampering with stdout.log after run completion is caught by claim_map receipt hash check.
    state.path(f"runs/{run_id}/stdout.log").write_text("forged stdout\n", encoding="utf-8")
    tampered = service.check("check-claim-map.json")
    assert tampered["ok"] and tampered["status"] == "failed"
    assert any("receipt_log_hash_mismatch:stdout.log" in item for item in tampered["issues"])
