"""Five research operations over explicit project state and immutable requests."""
from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

from .apparatus import _sha256_file, compute_apparatus_digest
from .clean_overlay import EXCLUDED_NAMES, _git_env, validate_relative_keep_path, verify_regular_keep_files
from .evidence_contracts import EvidenceError, read_json, validate_document
from .leakage import audit_leakage_runs
from .metric import extract_metric_value, validate_metric_result
from .research_state import ResearchState, alive, now, process_identity, within
from .comparison import compare, environment_settings, file_reference, protocol_issues
from .observations import observations, timestamp

TERMINAL = {"completed", "failed", "cancelled", "timed_out", "interrupted", "imported"}
_SHA256_RE = re.compile(r"^[a-fA-F0-9]{64}$")
_KNOWN_RECEIPT_KINDS = {None, "managed_run", "verdict", "file_hash"}


def _is_null_control_run(record: dict) -> bool:
    spec = record.get("spec")
    null_ctrl = spec.get("null_control") if isinstance(spec, dict) else None
    return bool(
        (isinstance(null_ctrl, dict) and null_ctrl.get("enabled"))
        or isinstance(record.get("null_control_result"), dict)
    )


def _result_origin_kind(spec) -> str | None:
    origin = spec.get("result_origin") if isinstance(spec, dict) else None
    return origin.get("kind") if isinstance(origin, dict) else None


class EvidenceService:
    def __init__(self, project):
        self.state = ResearchState(project)

    def document(self, path, kind):
        return validate_document(read_json(within(self.state.project, path, exists=True)), kind)

    def ready(self):
        m = self.state.read_manifest()
        if self.state.events()[1]:
            raise EvidenceError("corrupt_events", "Event journal contains invalid lines.")
        return m

    def validate_environment(self, env):
        validate_document(env, "environment")
        repo = within(self.state.project, env["baseline"]["repo_path"], exists=True)
        if not repo.is_dir():
            raise EvidenceError("invalid_baseline", "Baseline repository is not a directory.")
        commit = env["baseline"].get("commit")
        if commit:
            try:
                result = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                        capture_output=True, text=True, timeout=10, env=_git_env())
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise EvidenceError("baseline_unavailable", "Baseline commit could not be inspected.") from exc
            if result.returncode or result.stdout.strip() != commit:
                raise EvidenceError("baseline_mismatch", "Baseline commit does not match.")
        for item in env["protected_files"] + env["datasets"]:
            path = within(self.state.project, item["path"], exists=True)
            if not path.is_file():
                raise EvidenceError("input_unavailable", "Declared input is not a file.")
        apparatus = compute_apparatus_digest(self.state.project, env)
        return {
            "ok": True,
            "environment_id": env["env_id"],
            "byte_integrity": "not_assessed",
            "apparatus_digest": apparatus["digest"],
            "apparatus": apparatus,
        }

    def receipt(self, record, *, detail=True):
        run_id = record["run_id"]
        status = record["status"]
        if status not in TERMINAL and not alive(record.get("worker")):
            status = "interrupted"
        out = {"ok": True, "run_id": run_id, "status": status,
               "record_path": f"Kvasir-agent/runs/{run_id}/run.json",
               "evidence_status": "recorded" if record.get("evidence_status") == "verified" else record.get("evidence_status", "pending"),
               "integrity_check": "not_performed"}
        if record.get("metric") is not None:
            out["metric"] = record["metric"]
        if record.get("derivation_status") == "partial":
            out["derivation_status"] = "partial"
        fields = ("created_at", "started_at", "finished_at", "cancel_requested_at",
                  "exit_code", "error_type", "logs_truncated", "elapsed_seconds") if detail else ("created_at", "error_type")
        for field in fields:
            if field in record:
                value = record[field]
                out[field] = value[:120] if isinstance(value, str) else value
        if record.get("spec", {}).get("schema_version") == 2:
            observed = self.observations(record)
            out["observations"] = observed if detail else {
                "progress": {k: observed["progress"][k] for k in ("status", "phase") if k in observed["progress"]},
                "cost": {k: observed["cost"][k] for k in ("status", "managed_wall_seconds") if k in observed["cost"]}}
        if detail and isinstance(record.get("clean_overlay_result"), dict):
            overlay_result = record["clean_overlay_result"]
            out["clean_overlay_verified"] = bool(overlay_result.get("verified"))
            out["clean_overlay"] = overlay_result
        if detail and isinstance(record.get("apparatus"), dict):
            out["apparatus_digest"] = record["apparatus"].get("digest")
            finish_app = record.get("apparatus_at_finish")
            if isinstance(finish_app, dict) and finish_app.get("digest") != out["apparatus_digest"]:
                out["apparatus_drifted_mid_run"] = True
        if detail and isinstance(record.get("replay_source"), dict):
            out["replay_source"] = record["replay_source"]
        if detail and isinstance(record.get("null_control_result"), dict):
            out["null_control"] = record["null_control_result"]
        return out

    def observations(self, record):
        return observations(self.state, record)

    def status(self, run_id=None):
        manifest = self.state.read_manifest()
        if run_id:
            return self.receipt(self.state.read_run(run_id))
        paths = sorted(self.state.path("runs").glob("*/run.json"))
        summaries, corrupt = [], []
        for path in paths:
            try:
                record = self.state.read_run(path.parent.name)
                try:
                    created = timestamp(record.get("created_at", "")).timestamp()
                except (ValueError, TypeError):
                    created = float("-inf")
                summaries.append((created, record["run_id"], record))
            except EvidenceError:
                corrupt.append({"run_id": path.parent.name[:80], "status": "corrupt"})
        summaries.sort(key=lambda x: (x[0], x[1]), reverse=True)
        selected = [self.receipt(item[2], detail=False) for item in summaries[:5]]
        _, bad = self.state.events()
        return {"ok": True, "project_id": manifest["project_id"], "status": "ready",
                "manifest_path": str(self.state.manifest), "runs": selected,
                "omitted_runs": max(0, len(paths) - len(selected)),
                "corrupt_runs": corrupt[:5], "omitted_corrupt_runs": max(0, len(corrupt) - 5),
                "research_index_path": "Kvasir-agent/research/index.json",
                "runs_path": str(self.state.path("runs")), "invalid_event_lines": bad[:5],
                "omitted_invalid_lines": max(0, len(bad) - 5)}

    def validate_overlay_keep_disjoint(self, env, keep_files, *, repo=None):
        repo_root = repo if repo is not None else within(self.state.project, env["baseline"]["repo_path"])
        protected_paths: set[Path] = set()
        for item in [*(env.get("protected_files") or []), *(env.get("datasets") or [])]:
            raw = item["path"]
            protected_paths.add(within(self.state.project, raw))
            lexical = Path(os.path.normpath(str(self.state.project / Path(raw))))
            if lexical.is_relative_to(self.state.project):
                protected_paths.add(lexical)
        for raw_keep in keep_files:
            try:
                rel_keep = validate_relative_keep_path(raw_keep)
            except ValueError as exc:
                raise EvidenceError("invalid_overlay_keep", str(exc)) from exc
            keep_lexical = repo_root / rel_keep
            try:
                keep_resolved = keep_lexical.resolve()
            except (OSError, RuntimeError, ValueError) as exc:
                raise EvidenceError("invalid_overlay_keep", f"Keep path could not be resolved: {raw_keep}") from exc
            for keep_cand in (keep_lexical, keep_resolved):
                for prot in protected_paths:
                    if keep_cand.is_relative_to(prot) or prot.is_relative_to(keep_cand):
                        raise EvidenceError(
                            "invalid_overlay_keep",
                            f"clean_overlay.keep_files cannot overlap protected_files or datasets: {raw_keep}",
                        )

    def run(self, spec_path, idempotency_key):
        self.ready()
        spec = self.document(spec_path, "run")
        state = self.state
        with state.locked():
            self.ready()
            for path in state.path("runs").glob("*/run.json"):
                try:
                    previous = state.read_run(path.parent.name)
                except EvidenceError:
                    continue
                if previous.get("idempotency_key") == idempotency_key:
                    if previous.get("spec") != spec:
                        raise EvidenceError("idempotency_conflict", "Key already belongs to a different request.")
                    return self.receipt(previous)
            env = self.document(spec["environment_path"], "environment")
            protocol = self.document(spec["comparison"]["protocol_path"], "comparison") if spec.get("comparison") else None
            candidate = self.document(spec["candidate_path"], "research") if spec.get("candidate_path") else None
            env_info = self.validate_environment(env)
            if candidate is not None:
                self.validate_candidate(candidate, spec, protocol)
            if protocol is not None:
                problems = protocol_issues(protocol, spec, env)
                if problems:
                    raise EvidenceError("invalid_comparison", ", ".join(problems[:3]))
            cwd = within(state.project, spec["cwd"], exists=True)
            if not cwd.is_dir():
                raise EvidenceError("invalid_path", "Run cwd is not a directory.")
            origin = spec.get("result_origin")
            if isinstance(origin, dict) and origin.get("kind") == "replayed":
                src_id = origin.get("source_run_id")
                if not isinstance(src_id, str) or not src_id.strip():
                    raise EvidenceError("invalid_replay_source", "result_origin.kind='replayed' requires source_run_id.")
                src_rec = state.read_run(src_id)
                if self.run_issues(src_rec):
                    raise EvidenceError("invalid_replay_source", "Replay source_run_id must be a completed valid run.")
                if _is_null_control_run(src_rec) or _result_origin_kind(src_rec.get("spec")) in {"replayed", "cached"}:
                    raise EvidenceError(
                        "invalid_replay_source",
                        "Replay source_run_id cannot be a null_control, replayed, or cached run.",
                    )
            overlay = spec.get("clean_overlay")
            if isinstance(overlay, dict) and overlay.get("enabled"):
                repo = within(state.project, env["baseline"]["repo_path"], exists=True)
                if not cwd.is_relative_to(repo):
                    raise EvidenceError("invalid_overlay_cwd", "Run cwd must reside inside baseline.repo_path when clean_overlay is enabled.")
                if any(part in EXCLUDED_NAMES for part in cwd.relative_to(repo).parts):
                    raise EvidenceError("invalid_overlay_cwd", "Run cwd must not traverse excluded namespaces when clean_overlay is enabled.")
                try:
                    verify_regular_keep_files(repo, overlay["keep_files"])
                except ValueError as exc:
                    raise EvidenceError("invalid_overlay_keep", str(exc)) from exc
                self.validate_overlay_keep_disjoint(env, overlay["keep_files"], repo=repo)
                base_ref = overlay.get("base_ref")
                if base_ref is not None and (base_ref.startswith("-") or not re.fullmatch(r"[A-Za-z0-9._/~^-]{1,128}", base_ref)):
                    raise EvidenceError("invalid_overlay_base_ref", "Invalid clean_overlay.base_ref.")
                static_audit = overlay.get("static_audit")
                if isinstance(static_audit, dict) and static_audit.get("enabled"):
                    for tsrc in static_audit.get("token_sources") or []:
                        tpath = within(state.project, tsrc["path"], exists=True)
                        if not tpath.is_file():
                            raise EvidenceError("input_unavailable", "Static audit token_source is not a file.")
            null_ctrl = spec.get("null_control")
            if isinstance(null_ctrl, dict) and null_ctrl.get("enabled"):
                nc_path = within(state.project, null_ctrl["train_csv_path"], exists=True)
                if not nc_path.is_file():
                    raise EvidenceError("input_unavailable", "null_control.train_csv_path is not a file.")
            if spec["purpose"] == "experiment":
                baseline = state.read_run(spec["baseline_run_id"])
                baseline_origin = _result_origin_kind(baseline.get("spec"))
                exp_origin = _result_origin_kind(spec)
                if (baseline.get("spec", {}).get("purpose") != "baseline"
                        or _is_null_control_run(baseline)
                        or baseline_origin == "cached"
                        or (baseline_origin == "replayed" and exp_origin != "replayed")
                        or self.run_issues(baseline)
                        or environment_settings(baseline["environment"]) != environment_settings(env)):
                    raise EvidenceError("invalid_baseline", "A completed baseline with matching declared settings is required.")
            run_id = "r_" + now().replace("-", "").replace(":", "").split(".")[0] + "_" + uuid4().hex[:12]
            run_dir = state.path(f"runs/{run_id}")
            reserved_roots = {
                "run.json", "result.json", "stdout.log", "stderr.log", "worker.log",
                "overlay_work", "overlay_tmp", "replay_source", "null_control_tmp",
            }
            run_dir_resolved = run_dir.resolve()
            for output in [spec["metrics_path"], *spec["outputs"],
                           *[spec[key] for key in ("progress_path", "cost_path") if key in spec]]:
                if not isinstance(output, str) or not output.strip() or output.endswith("/") or Path(output).is_absolute():
                    raise EvidenceError("invalid_output", "Outputs must be relative run artifacts, not control files.")
                target = within(run_dir, output)
                rel_parts = target.relative_to(run_dir_resolved).parts
                if not rel_parts or rel_parts[0] in reserved_roots:
                    raise EvidenceError("invalid_output", "Outputs must be relative run artifacts, not control files or staging dirs.")
            record = {"schema_version": 1, "run_id": run_id, "project_id": state.read_manifest()["project_id"],
                      "status": "starting", "created_at": now(), "idempotency_key": idempotency_key,
                      "spec": spec, "environment": env, "environment_id": env["env_id"],
                      "apparatus": env_info["apparatus"],
                      "trust": "managed_local", "evidence_status": "pending"}
            if protocol is not None:
                record.update(protocol=protocol, protocol_referenced_at=now())
                state.write(f"protocols/{run_id}.json", protocol)
            if candidate is not None:
                record["candidate"] = candidate
            state.write(f"environments/{run_id}.json", env)
            state.write(f"runs/{run_id}/run.json", record)
            state.event("run.prepared", {"run_id": run_id}, key=f"prepared:{run_id}")
            worker_script = Path(__file__).resolve().parents[2] / "scripts" / "ka_run_worker.py"
            try:
                with state.path(f"runs/{run_id}/worker.log").open("ab") as log:
                    worker = subprocess.Popen([sys.executable, str(worker_script), str(state.project), run_id],
                                              cwd=state.project, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                              start_new_session=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
                record["worker"] = process_identity(worker.pid)
            except OSError:
                record.update(status="failed", error_type="worker_start_failed", evidence_status="invalid", finished_at=now())
            state.write(f"runs/{run_id}/run.json", record)
        return self.receipt(record)

    def stop(self, run_id):
        self.ready()
        with self.state.locked():
            record = self.state.read_run(run_id)
            if record["status"] in TERMINAL:
                return self.receipt(record)
            record["cancel_requested_at"] = record.get("cancel_requested_at") or now()
            self.state.write(f"runs/{run_id}/run.json", record)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and alive(record.get("worker")):
            time.sleep(0.05)
            record = self.state.read_run(run_id)
            if record["status"] in TERMINAL:
                return self.receipt(record)
        if not alive(record.get("worker")):
            # A dead wrapper may have left its child alive. Only signal the
            # recorded instance, then persist an interruption, never success.
            from .evidence_runner import terminate
            terminate(record.get("process"))
            with self.state.locked():
                record = self.state.read_run(run_id)
                if record["status"] not in TERMINAL:
                    record.update(status="interrupted", evidence_status="invalid", finished_at=now())
                    self.state.write(f"runs/{run_id}/run.json", record)
        result = self.receipt(record)
        if result["status"] not in TERMINAL:
            result["status"] = "cancelling"
        return result

    def run_issues(self, record):
        issues = []
        if record.get("status") != "completed" or record.get("evidence_status") not in {"recorded", "verified"}:
            issues.append("run_evidence_incomplete")
        if record.get("trust") != "managed_local":
            issues.append("unverified_origin")
        spec, env = record.get("spec"), record.get("environment")
        if not isinstance(spec, dict) or not isinstance(env, dict):
            return issues + ["missing_request_snapshot"]
        try:
            validate_document(spec, "run")
            validate_document(env, "environment")
        except EvidenceError as exc:
            return sorted(set(issues + [exc.kind]))
        try:
            self.validate_run_inputs(record)
        except EvidenceError as exc:
            issues.append(exc.kind)
        overlay = spec.get("clean_overlay")
        if isinstance(overlay, dict) and overlay.get("enabled"):
            keep_files = list(overlay.get("keep_files") or [])
            overlay_res = record.get("clean_overlay_result")
            if isinstance(overlay_res, dict) and isinstance(overlay_res.get("keep_files"), list):
                for kf in overlay_res["keep_files"]:
                    if kf not in keep_files:
                        keep_files.append(kf)
            try:
                self.validate_overlay_keep_disjoint(env, keep_files)
            except EvidenceError as exc:
                issues.append(exc.kind)
        if spec.get("purpose") == "experiment":
            try:
                baseline = self.state.read_run(spec.get("baseline_run_id"))
                baseline_spec = baseline.get("spec")
                baseline_origin = _result_origin_kind(baseline_spec)
                exp_origin = _result_origin_kind(spec)
                if (not isinstance(baseline_spec, dict) or baseline_spec.get("purpose") != "baseline"
                        or _is_null_control_run(baseline)
                        or baseline_origin == "cached"
                        or (baseline_origin == "replayed" and exp_origin != "replayed")
                        or self.run_issues(baseline)
                        or environment_settings(baseline["environment"]) != environment_settings(env)):
                    issues.append("baseline_evidence_invalid")
            except EvidenceError:
                issues.append("baseline_evidence_unavailable")
        if not record.get("artifacts"):
            issues.append("missing_artifacts")
        for artifact in record.get("artifacts", []):
            try:
                p = within(self.state.path(f"runs/{record['run_id']}"), artifact["path"], exists=True)
                if not p.is_file():
                    issues.append("artifact_unavailable")
            except (EvidenceError, OSError):
                issues.append("artifact_unavailable")
        issues.extend(self.metric_issues(
            self.state.path(f"runs/{record['run_id']}"), spec.get("metrics_path"),
            env.get("primary_metric"), record.get("metric"), record.get("artifacts", [])))
        return sorted(set(issues))

    def validate_run_inputs(self, record):
        if record.get("protocol") is not None:
            spec = record["spec"]
            failures = protocol_issues(record["protocol"], spec, record["environment"])
            if failures:
                raise EvidenceError("invalid_comparison", ", ".join(failures[:3]))
        if record.get("candidate") is not None:
            self.validate_candidate(record["candidate"], record["spec"], record.get("protocol"))

    def validate_candidate(self, candidate, spec, protocol=None):
        from .research_records import ResearchRecords
        validate_document(candidate, "research")
        if candidate["kind"] != "candidate" or candidate["metadata"]["method_id"] != spec["method_id"]:
            raise EvidenceError("candidate_identity_mismatch", "Candidate and method do not match.")
        records = ResearchRecords(str(self.state.project))
        for reference in records.references(candidate):
            records.resolve(reference["record_id"], reference["revision"])
        if protocol is not None:
            role = "baseline" if spec["purpose"] == "baseline" else "candidate"
            declared = [file_reference(item) for item in protocol["method_inputs"][role]]
            if any(file_reference(item) not in declared for item in candidate["metadata"]["files"]):
                raise EvidenceError("protocol_candidate_mismatch", "Protocol does not pin the candidate inputs.")

    @staticmethod
    def metric_issues(root, path, contract, value, artifacts):
        """Check saved numbers against the metric file without byte checksums."""
        if not path or path not in {a.get("path") for a in artifacts if isinstance(a, dict)}:
            return ["missing_metric_artifact"]
        try:
            extracted = extract_metric_value(read_json(within(root, path, exists=True)), contract)
            if not extracted["ok"]:
                return [extracted["error_type"]]
            valid = validate_metric_result(contract, value=extracted["value"], artifacts=[])
            if not valid["ok"]:
                return [valid["error_type"]]
            return [] if extracted["value"] == value else ["metric_value_mismatch"]
        except (EvidenceError, OSError, TypeError, AttributeError):
            return ["metric_unavailable"]

    def import_issues(self, import_id, record):
        try:
            manifest = validate_document(record["manifest"], "import")
            env = validate_document(record["environment"], "environment")
            if record.get("import_id") != import_id or record.get("trust") != "external_unverified":
                return ["import_identity_mismatch"]
            artifacts = record["artifacts"]
            if len(artifacts) != len(manifest["artifacts"]):
                return ["import_artifact_manifest_mismatch"]
            root = self.state.path(f"artifacts/imports/{import_id}")
            issues, metric_path = [], None
            for index, (saved, source) in enumerate(zip(artifacts, manifest["artifacts"])):
                if saved.get("path") != f"artifact-{index}" or saved.get("source") != source["path"]:
                    issues.append("import_artifact_manifest_mismatch")
                    continue
                try:
                    if not within(root, saved["path"], exists=True).is_file():
                        issues.append("artifact_unavailable")
                except (EvidenceError, OSError):
                    issues.append("artifact_unavailable")
                if source["path"] == manifest["metrics_path"]:
                    metric_path = saved["path"]
            issues.extend(self.metric_issues(root, metric_path, env["primary_metric"],
                                             record.get("metric"), artifacts))
            return sorted(set(issues))
        except (EvidenceError, KeyError, TypeError, AttributeError, ValueError):
            return ["corrupt_import"]

    def _verify_run_receipt(self, record):
        issues = list(self.run_issues(record))
        run_dir = self.state.path(f"runs/{record['run_id']}")
        receipt = record.get("execution_receipt")
        exit_code = receipt.get("exit_code") if isinstance(receipt, dict) else None
        if (
            not isinstance(receipt, dict)
            or isinstance(exit_code, bool)
            or not isinstance(exit_code, int)
            or exit_code != 0
            or receipt.get("timed_out")
        ):
            issues.append("missing_or_invalid_execution_receipt")
        else:
            for log_name, key in (("stdout.log", "stdout_sha256"), ("stderr.log", "stderr_sha256")):
                expected = receipt.get(key)
                log_path = run_dir / log_name
                if expected is None or not log_path.is_file():
                    issues.append("receipt_log_missing:" + log_name)
                else:
                    try:
                        if _sha256_file(log_path)[0] != expected:
                            issues.append("receipt_log_hash_mismatch:" + log_name)
                    except OSError:
                        issues.append("receipt_log_missing:" + log_name)
        for artifact in record.get("artifacts", []):
            expected = artifact.get("sha256")
            if not isinstance(expected, str) or len(expected) != 64:
                issues.append("artifact_missing_sha256:" + str(artifact.get("path", "")))
                continue
            try:
                p = within(run_dir, artifact["path"], exists=True)
                if _sha256_file(p)[0] != expected:
                    issues.append("artifact_hash_mismatch:" + artifact["path"])
            except (EvidenceError, OSError):
                issues.append("artifact_unavailable")
        return sorted(set(issues))

    def _check_claim_map(self, claim_map_path):
        from .research_records import ResearchRecords
        issues, evidence = [], []
        try:
            claim_map_file = within(self.state.project, claim_map_path, exists=True)
            doc = read_json(claim_map_file)
        except EvidenceError as exc:
            return [exc.kind], []
        if not isinstance(doc, dict) or not isinstance(doc.get("claims"), list):
            return ["invalid_claim_map"], []
        pass_labels = {"passed", "pass", "verified", "confirmed", "ok"}

        def _has_pass_label(mapping: dict) -> bool:
            return any(
                isinstance(mapping.get(k), str) and mapping[k].strip().lower() in pass_labels
                for k in ("status", "outcome", "verdict")
            )

        verification = doc.get("verification") if isinstance(doc.get("verification"), dict) else None
        latest_verdict = (
            verification.get("latest_final_verdict")
            if verification and isinstance(verification.get("latest_final_verdict"), dict)
            else None
        )
        latest_confirmation = (
            verification.get("latest_confirmation")
            if verification and isinstance(verification.get("latest_confirmation"), dict)
            else None
        )
        open_challenges = verification.get("open_challenges") if verification else None
        has_open_challenges = (
            bool(open_challenges)
            if isinstance(open_challenges, list)
            else (open_challenges is not None)
        )
        confirmation_needs_correction = bool(
            latest_confirmation
            and latest_confirmation.get("confirmation_status") == "needs_correction"
        )
        effective = latest_confirmation if confirmation_needs_correction else latest_verdict
        effective_verdict_id = (
            effective["verdict_id"].strip()
            if effective
            and isinstance(effective.get("verdict_id"), str)
            and effective["verdict_id"].strip()
            else None
        )
        effective_verdict_val = (
            effective.get("verdict").strip().lower()
            if effective and isinstance(effective.get("verdict"), str)
            else None
        )
        has_clean_verdict = bool(
            verification is not None
            and latest_verdict is not None
            and effective is not None
            and effective_verdict_id
            and effective.get("repair_kind") in {None, "none"}
            and not verification.get("needs_research_repair")
            and not has_open_challenges
        )
        honest_inconclusive_verdict_id = (
            effective_verdict_id
            if has_clean_verdict and effective_verdict_val == "inconclusive"
            else None
        )
        has_verified_final_verdict = bool(
            has_clean_verdict and effective_verdict_val in {"pass", "inconclusive"}
        )
        final_md_text = None
        for candidate_path in (doc.get("deliverable_path"), doc.get("report_path")):
            if isinstance(candidate_path, str) and candidate_path.strip():
                try:
                    cand_target = within(self.state.project, candidate_path, exists=True)
                    if cand_target.is_file() and cand_target.stat().st_size <= 2_000_000:
                        final_md_text = cand_target.read_text(encoding="utf-8", errors="replace")
                        break
                except (EvidenceError, OSError):
                    pass
        if final_md_text is None:
            sibling_final = claim_map_file.parent / "final.md"
            try:
                if (
                    not sibling_final.is_symlink()
                    and sibling_final.is_file()
                    and sibling_final.resolve().is_relative_to(self.state.project)
                    and sibling_final.stat().st_size <= 2_000_000
                ):
                    final_md_text = sibling_final.read_text(encoding="utf-8", errors="replace")
            except (OSError, RuntimeError):
                pass
        is_partial_claim_map = not _has_pass_label(doc) and (
            doc.get("partial") is True
            or (isinstance(doc.get("status"), str) and doc["status"].strip().lower() == "partial")
            or (
                verification is not None
                and (
                    honest_inconclusive_verdict_id is not None
                    or (final_md_text is not None and "## Partial result" in final_md_text)
                )
            )
        )
        is_verified_empty_claim_map = not _has_pass_label(doc) and has_verified_final_verdict
        if not doc["claims"] and not is_partial_claim_map and not is_verified_empty_claim_map:
            return ["invalid_claim_map"], []
        for path_key, sha_key in (("deliverable_path", "deliverable_sha256"), ("report_path", "report_sha256")):
            if path_key in doc or sha_key in doc:
                rel, expected = doc.get(path_key), doc.get(sha_key)
                if not isinstance(rel, str) or not rel.strip() or not isinstance(expected, str) or not _SHA256_RE.fullmatch(expected):
                    issues.append("deliverable_receipt_invalid")
                else:
                    try:
                        target = within(self.state.project, rel.strip(), exists=True)
                        if not target.is_file():
                            issues.append("deliverable_missing")
                        elif _sha256_file(target)[0] != expected.lower():
                            issues.append("deliverable_hash_mismatch")
                    except (EvidenceError, OSError):
                        issues.append("deliverable_missing")
        verified_report_ids: set[str] = set()
        sibling_reports = claim_map_file.parent / "reports.json"
        try:
            if (
                not sibling_reports.is_symlink()
                and sibling_reports.is_file()
                and sibling_reports.resolve().is_relative_to(self.state.project)
            ):
                rows = read_json(sibling_reports)
                if isinstance(rows, list):
                    doc_run_id = (
                        doc["run_id"].strip()
                        if isinstance(doc.get("run_id"), str) and doc["run_id"].strip()
                        else None
                    )
                    verified_report_ids = {
                        row["report_id"].strip()
                        for row in rows
                        if isinstance(row, dict)
                        and isinstance(row.get("report_id"), str)
                        and row["report_id"].strip()
                        and (
                            (row.get("run_id") is None and doc_run_id is None)
                            or (
                                isinstance(row.get("run_id"), str)
                                and doc_run_id is not None
                                and row["run_id"].strip() == doc_run_id
                            )
                        )
                    }
        except (EvidenceError, OSError, RuntimeError):
            verified_report_ids = set()
        records_svc = ResearchRecords(str(self.state.project))
        run_cache: dict[str, list[str]] = {}
        run_records: dict[str, dict | None] = {}

        doc_cycle_id = doc["cycle_id"].strip() if isinstance(doc.get("cycle_id"), str) and doc["cycle_id"].strip() else None

        def _resolve_cycle_evidence_path(raw_path) -> str | None:
            if not isinstance(raw_path, str) or not raw_path.strip():
                return None
            rel = raw_path.strip()
            for base in (claim_map_file.parent, self.state.project):
                try:
                    target = within(base, rel, exists=True)
                    if target.is_file() and target.resolve().is_relative_to(self.state.project):
                        return target.resolve().relative_to(self.state.project).as_posix()
                except (EvidenceError, OSError, RuntimeError):
                    continue
            return None

        def check_run(rid: str) -> list[str]:
            if rid not in run_cache:
                try:
                    rec = self.state.read_run(rid)
                    run_records[rid] = rec
                    run_cache[rid] = self._verify_run_receipt(rec)
                except EvidenceError as exc:
                    run_records[rid] = None
                    run_cache[rid] = [exc.kind]
            return run_cache[rid]

        for index, claim in enumerate(doc["claims"]):
            if not isinstance(claim, dict):
                issues.append(f"claim[{index}]:invalid_entry")
                continue
            cid = str(claim.get("claim_id") or f"claim_{index}")
            trust = claim.get("current_trust")
            if trust in {"revoked", "suspended", "stale_dependency"}:
                issues.append(f"{cid}:untrusted_claim:{trust}")
            raw_run_ids = claim.get("run_ids")
            raw_record_ids = claim.get("record_ids")
            raw_verdict_ids = claim.get("confirmed_verdict_ids")
            if (
                (raw_run_ids is not None and not isinstance(raw_run_ids, list))
                or (raw_record_ids is not None and not isinstance(raw_record_ids, list))
                or (raw_verdict_ids is not None and not isinstance(raw_verdict_ids, list))
            ):
                issues.append(f"{cid}:invalid_field_type")
                evidence.append({"claim_id": cid, "issues": ["invalid_field_type"]})
                continue
            run_ids = [r.strip() for r in (raw_run_ids or []) if isinstance(r, str) and r.strip()]
            record_ids = [r.strip() for r in (raw_record_ids or []) if isinstance(r, str) and r.strip()]
            verdict_id = claim.get("verdict_id").strip() if isinstance(claim.get("verdict_id"), str) and claim.get("verdict_id").strip() else None
            verdict_ids = [v.strip() for v in (raw_verdict_ids or []) if isinstance(v, str) and v.strip()]
            claim_has_pass_label = _has_pass_label(claim)
            raw_report_id = claim.get("report_id").strip() if isinstance(claim.get("report_id"), str) and claim.get("report_id").strip() else None
            verified_report_id = (
                raw_report_id
                if (
                    raw_report_id
                    and raw_report_id in verified_report_ids
                    and not claim_has_pass_label
                    and trust in {None, "unregistered_report_bound", "unverified"}
                )
                else None
            )
            inconclusive_verdict = (
                honest_inconclusive_verdict_id
                if (
                    honest_inconclusive_verdict_id
                    and not claim_has_pass_label
                    and trust in {"unverified", "unregistered_report_bound"}
                )
                else None
            )
            claim_outcome = claim.get("outcome").strip().lower() if isinstance(claim.get("outcome"), str) else ""
            cycle_evidence_path = (
                (_resolve_cycle_evidence_path(claim.get("result")) or _resolve_cycle_evidence_path(claim.get("artifact")))
                if (
                    doc_cycle_id
                    and not claim_has_pass_label
                    and claim_outcome != "established"
                    and trust in {None, "unverified", "unregistered_report_bound"}
                    and not (cid == "FINAL" and isinstance(doc.get("incumbent"), dict))
                )
                else None
            )
            if not (run_ids or record_ids or verdict_id or verdict_ids or verified_report_id or inconclusive_verdict or cycle_evidence_path):
                issues.append(f"{cid}:bare_passed_label_without_evidence")
                evidence.append({"claim_id": cid, "issues": ["bare_passed_label_without_evidence"]})
                continue
            claim_issues = [f"run:{rid}:{x}" for rid in run_ids for x in check_run(rid)]
            if record_ids:
                rec_issues, _ = records_svc.inspect(record_ids)
                claim_issues.extend(f"record:{x}" for x in rec_issues)
            issues.extend(f"{cid}:{x}" for x in claim_issues)
            entry = {"claim_id": cid, "run_ids": run_ids, "record_ids": record_ids,
                     "verdict_id": verdict_id or inconclusive_verdict, "issues": claim_issues}
            if verified_report_id:
                entry["report_id"] = verified_report_id
            if cycle_evidence_path:
                entry["evidence_path"] = cycle_evidence_path
            evidence.append(entry)
        for key in ("embedded_receipts", "embedded_run_receipts"):
            raw_receipts = doc.get(key)
            if raw_receipts is None:
                continue
            if not isinstance(raw_receipts, list):
                issues.append(f"{key}:must_be_list")
                continue
            for idx, item in enumerate(raw_receipts):
                if not isinstance(item, dict):
                    issues.append(f"{key}[{idx}]:bare_passed_label_without_evidence")
                    continue
                kind = item.get("kind")
                if kind not in _KNOWN_RECEIPT_KINDS:
                    issues.append(f"{key}[{idx}]:invalid_receipt_kind")
                    continue
                raw_rid = item.get("run_id")
                rid = raw_rid.strip() if isinstance(raw_rid, str) and raw_rid.strip() else None
                raw_vid = item.get("verdict_id")
                has_valid_vid = isinstance(raw_vid, str) and bool(raw_vid.strip())
                raw_sha = item.get("sha256")
                has_valid_sha = isinstance(raw_sha, str) and bool(_SHA256_RE.fullmatch(raw_sha))
                raw_path = item.get("path")
                has_path = "path" in item and raw_path is not None
                is_file_hash = kind == "file_hash" or (raw_sha is not None and (has_path or rid is None))
                if is_file_hash:
                    if not isinstance(raw_path, str) or not raw_path.strip() or not has_valid_sha:
                        issues.append(f"{key}[{idx}]:invalid_file_hash_receipt")
                    else:
                        try:
                            target = within(self.state.project, raw_path.strip(), exists=True)
                            if not target.is_file():
                                issues.append(f"{key}[{idx}]:file_hash_unavailable")
                            elif _sha256_file(target)[0] != raw_sha.lower():
                                issues.append(f"{key}[{idx}]:file_hash_mismatch")
                        except (EvidenceError, OSError):
                            issues.append(f"{key}[{idx}]:file_hash_unavailable")
                elif raw_sha is not None and not has_valid_sha:
                    issues.append(f"{key}[{idx}]:invalid_receipt_sha256")
                if rid is not None:
                    run_errs = check_run(rid)
                    if run_errs:
                        issues.extend(f"{key}[{idx}]:{rid}:{x}" for x in run_errs)
                    elif (run_record := run_records.get(rid)) is not None:
                        issues.extend(
                            f"{key}[{idx}]:{rid}:receipt_field_mismatch:{field}"
                            for field in self._managed_run_field_mismatches(item, run_record)
                        )
                elif raw_rid is not None:
                    issues.append(f"{key}[{idx}]:bare_passed_label_without_evidence")
                elif kind == "managed_run":
                    issues.append(f"{key}[{idx}]:bare_passed_label_without_evidence")
                elif kind == "verdict":
                    if not has_valid_vid:
                        issues.append(f"{key}[{idx}]:bare_passed_label_without_evidence")
                elif not is_file_hash:
                    if not has_valid_vid:
                        issues.append(f"{key}[{idx}]:bare_passed_label_without_evidence")
        return sorted(set(issues)), evidence

    @staticmethod
    def _managed_run_field_mismatches(item: dict, run_record: dict) -> list[str]:
        mismatches: list[str] = []
        if "status" in item and item["status"] != "completed":
            mismatches.append("status")
        if "run_status" in item and item["run_status"] != "completed":
            mismatches.append("run_status")
        if "exit_code" in item:
            ec = item["exit_code"]
            if isinstance(ec, bool) or not isinstance(ec, int) or ec != 0:
                mismatches.append("exit_code")
        if "evidence_status" in item:
            ev = item["evidence_status"]
            rec_ev = run_record.get("evidence_status")
            allowed_ev = {"recorded", "verified"} if rec_ev == "verified" else (
                {"recorded"} if rec_ev == "recorded" else set()
            )
            if not isinstance(ev, str) or ev not in allowed_ev:
                mismatches.append("evidence_status")
        if "stdout_sha256" in item:
            s_sha = item["stdout_sha256"]
            rec_exec = run_record.get("execution_receipt")
            rec_stdout = rec_exec.get("stdout_sha256") if isinstance(rec_exec, dict) else None
            if (
                not isinstance(s_sha, str)
                or not _SHA256_RE.fullmatch(s_sha)
                or not isinstance(rec_stdout, str)
                or s_sha.lower() != rec_stdout.lower()
            ):
                mismatches.append("stdout_sha256")
        if "artifact_sha256" in item:
            a_sha = item["artifact_sha256"]
            rec_art_shas = {
                a["sha256"].lower()
                for a in run_record.get("artifacts", [])
                if isinstance(a, dict) and isinstance(a.get("sha256"), str) and _SHA256_RE.fullmatch(a["sha256"])
            }
            if not isinstance(a_sha, str) or not _SHA256_RE.fullmatch(a_sha) or a_sha.lower() not in rec_art_shas:
                mismatches.append("artifact_sha256")
        if "metric" in item:
            m_val = item["metric"]
            rec_metric = run_record.get("metric")
            if (
                isinstance(m_val, bool)
                or not isinstance(m_val, (int, float))
                or not math.isfinite(m_val)
                or isinstance(rec_metric, bool)
                or not isinstance(rec_metric, (int, float))
                or not math.isfinite(rec_metric)
                or m_val != rec_metric
            ):
                mismatches.append("metric")
        return mismatches

    def verify_claim_map_file(self, claim_map_path):
        issues, _ = self._check_claim_map(str(claim_map_path))
        return {"checked": True, "ok": not issues, "issues": issues}

    def check(self, spec_path):
        self.ready()
        spec = self.document(spec_path, "check")
        issues, evidence, extra_report = [], [], {}
        integrity_check = "not_performed"
        assessment = {"execution": "not_assessed", "integrity": "not_assessed",
                      "comparability": "not_assessed", "statistical_support": "not_assessed", "review": "not_assessed"}
        if spec["target"] == "environment":
            env = self.document(spec["environment_path"], "environment")
            try:
                evidence.append(self.validate_environment(env))
            except EvidenceError as exc:
                issues.append(exc.kind)
        elif spec["target"] == "comparison":
            protocol = self.document(spec["protocol_path"], "comparison")
            issues, comparison = compare(self, protocol)
            evidence.append(comparison)
            assessment["execution"] = "see_attempts"
            assessment["comparability"] = "declared_protocol_satisfied" if not issues else "incomplete"
        elif spec["target"] == "research":
            from .research_records import ResearchRecords
            records_svc = ResearchRecords(str(self.state.project))
            issues, evidence = records_svc.inspect(spec["record_ids"])
            extra_report["echo_diagnostics"] = records_svc.echo_diagnostics(spec["record_ids"])
            if any(row.get("kind") == "review" for row in evidence):
                assessment["review"] = "saved_bindings_checked" if not issues else "stale_or_invalid"
        elif spec["target"] == "claim_map":
            issues, evidence = self._check_claim_map(spec["claim_map_path"])
            integrity_check = "embedded_receipts"
            assessment["integrity"] = "embedded_receipts_verified" if not issues else "failed"
            assessment["execution"] = "verified_receipts" if not issues else "incomplete"
        elif spec["target"] == "leakage_audit":
            issues, evidence = audit_leakage_runs(self, spec)
            integrity_check = "leakage_audit"
            assessment["integrity"] = "leakage_audit_passed" if not issues else "failed"
            assessment["execution"] = "completed" if not issues else "incomplete"
        elif spec["target"] == "import":
            import_id = spec["import_id"]
            try:
                record = read_json(self.state.path(f"artifacts/imports/{import_id}/record.json"))
                issues.extend(self.import_issues(import_id, record))
                evidence.append({"import_id": import_id, "trust": "external_unverified"})
            except (EvidenceError, OSError):
                issues.append("import_unavailable")
            assessment["execution"] = "external_unverified"
        else:
            ids = spec.get("run_ids", [spec.get("run_id")])
            records, valid_records = [], []
            for run_id in ids:
                try:
                    record = self.state.read_run(run_id)
                    records.append(record)
                    failures = self.run_issues(record)
                    if spec["target"] == "claim":
                        if _is_null_control_run(record):
                            failures = sorted(set(failures + ["null_control_not_allowed_in_claim"]))
                        if _result_origin_kind(record.get("spec")) in {"replayed", "cached"}:
                            failures = sorted(set(failures + ["reused_result_not_independent"]))
                    if not failures:
                        valid_records.append(record)
                    issues.extend(f"{run_id}:{issue}" for issue in failures)
                    evidence.append({"run_id": run_id, "record_path": str(self.state.path(f"runs/{run_id}/run.json")), "issues": failures})
                except EvidenceError as exc:
                    issues.append(f"{run_id}:{exc.kind}")
            assessment["execution"] = "completed" if len(records) == len(ids) and all(r.get("status") == "completed" for r in records) else "incomplete"
            if spec["target"] == "claim" and records:
                seeds = {r["spec"]["seed"] for r in valid_records}
                if len(seeds) < spec["minimum_seeds"]:
                    issues.append("insufficient_observed_seeds")
                first = valid_records[0] if valid_records else None
                if any(environment_settings(r["environment"]) != environment_settings(first["environment"])
                       or r["spec"]["method_id"] != first["spec"]["method_id"]
                       or r["spec"].get("baseline_run_id") != first["spec"].get("baseline_run_id")
                       for r in valid_records):
                    issues.append("incomparable_runs")
                assessment["comparability"] = "legacy_cohort_satisfied" if not issues else "incomplete"
        report_id = "c_" + uuid4().hex
        report = {"schema_version": 1, "report_id": report_id, "created_at": now(), "spec": spec,
                  "status": "passed" if not issues else "failed", "issues": issues, "evidence": evidence,
                  "assessment": assessment, "integrity_check": integrity_check, "scientific_validity": "not_assessed",
                  **extra_report}
        with self.state.locked():
            self.ready()
            path = self.state.write(f"artifacts/checks/{report_id}.json", report)
            self.state.event("evidence.checked", {"report_id": report_id}, key=report_id)
        return {"ok": True, "report_id": report_id, "status": report["status"],
                "issues": issues[:5], "omitted_issues": max(0, len(issues) - 5),
                "report_path": str(path), "scientific_validity": "not_assessed"}

    def import_evidence(self, manifest_path):
        self.ready()
        manifest = self.document(manifest_path, "import")
        env = self.document(manifest["environment_path"], "environment")
        request = {**manifest, "artifacts": [file_reference(item) for item in manifest["artifacts"]]}
        with self.state.locked():
            self.ready()
            record, final = None, None
            for path in sorted(self.state.path("artifacts/imports").glob("i_*/record.json")):
                try:
                    saved = read_json(path)
                    saved_request = {**saved["manifest"], "artifacts": [file_reference(item) for item in saved["manifest"]["artifacts"]]}
                    matched = saved_request == request and environment_settings(saved["environment"]) == environment_settings(env)
                except (EvidenceError, KeyError, TypeError, AttributeError):
                    continue
                if matched:
                    record, final = saved, path.parent
                    issues = self.import_issues(final.name, record)
                    if issues:
                        raise EvidenceError("import_record_invalid", "Saved import is inconsistent: " + ", ".join(issues[:3]))
                    break
            if record is None:
                self.validate_environment(env)
                import_id = "i_" + uuid4().hex[:16]
                final = self.state.path(f"artifacts/imports/{import_id}")
                stage = self.state.path(f"artifacts/imports/.{import_id}-{uuid4().hex}")
                stage.mkdir(parents=True)
                try:
                    copied, metric_path = [], None
                    for index, item in enumerate(manifest["artifacts"]):
                        source = within(self.state.project, item["path"], exists=True)
                        if not source.is_file():
                            raise EvidenceError("artifact_unavailable", "Imported artifact is not a file.")
                        dest = stage / f"artifact-{index}"
                        shutil.copyfile(source, dest)
                        copied.append({"path": dest.name, "source": item["path"], "size_bytes": dest.stat().st_size})
                        if item["path"] == manifest["metrics_path"]:
                            metric_path = dest
                    if metric_path is None:
                        raise EvidenceError("missing_metric_artifact", "Metrics must be included in artifacts.")
                    extracted = extract_metric_value(read_json(metric_path), env["primary_metric"])
                    if not extracted["ok"]:
                        raise EvidenceError(extracted["error_type"], "Invalid imported metric.")
                    checked = validate_metric_result(env["primary_metric"], value=extracted["value"], artifacts=[])
                    if not checked["ok"]:
                        raise EvidenceError(checked["error_type"], "Imported metric violates its contract.")
                    record = {"schema_version": 1, "import_id": import_id, "manifest": manifest,
                              "environment": env, "created_at": now(), "trust": "external_unverified",
                              "metric": extracted["value"], "artifacts": copied, "derivation_status": "pending"}
                    self.state.write(f"{stage.relative_to(self.state.root)}/record.json", record)
                    stage.rename(final)
                finally:
                    if stage.exists():
                        shutil.rmtree(stage)
            import_id = record["import_id"]
            relative = f"artifacts/imports/{import_id}"
            try:
                self.state.write(f"{relative}/result.json", {"import_id": import_id, "metric": record["metric"],
                                 "method_id": manifest["method_id"], "trust": "external_unverified"})
                self.state.event("evidence.imported", {"import_id": import_id}, key=import_id)
                record["derivation_status"] = "complete"
            except (OSError, EvidenceError):
                record["derivation_status"] = "partial"
            self.state.write(f"{relative}/record.json", record)
        return {"ok": True, "import_id": import_id, "trust": "external_unverified", "metric": record["metric"],
                "derivation_status": record["derivation_status"], "record_path": str(final / "record.json")}

    def derive(self, record):
        """Idempotent materialized result; the run itself remains authoritative."""
        run_id = record["run_id"]
        spec = record["spec"]
        result = {"run_id": run_id, "method_id": spec["method_id"], "seed": spec["seed"],
                  "baseline_run_id": spec.get("baseline_run_id"), "status": record["status"],
                  "metric": record.get("metric"), "evidence_status": record["evidence_status"],
                  "trust": record["trust"], "record_path": str(self.state.path(f"runs/{run_id}/run.json"))}
        self.state.write(f"runs/{run_id}/result.json", result)
        self.state.event("run.finished", result, key=f"finished:{run_id}")

    def reconcile(self, run_id):
        self.ready()
        with self.state.locked():
            record = self.state.read_run(run_id)
            if record.get("trust") != "managed_local" or not isinstance(record.get("spec"), dict):
                raise EvidenceError("unsupported_record", "Only managed runs have derived results to reconcile.")
            if alive(record.get("worker")) or alive(record.get("process")):
                raise EvidenceError("run_active", "Run is still active.")
            if record["status"] not in TERMINAL:
                record.update(status="interrupted", evidence_status="invalid", finished_at=now())
            self.derive(record)
            record["derivation_status"] = "complete"
            self.state.write(f"runs/{run_id}/run.json", record)
        return self.receipt(record)
