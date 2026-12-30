"""Typed research files and a rebuildable project index, without memory injection."""
from __future__ import annotations

from datetime import datetime
import re
import shutil
from urllib.parse import urlsplit, urlunsplit

from .apparatus import _sha256_file
from .evidence_contracts import EvidenceError, read_json, validate_document
from .research_state import ResearchState, now, within

_ARXIV_RE = re.compile(r"(?:arxiv\.org/(?:abs|pdf|html)/|arxiv:\s*)(\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?", re.I)
_DOI_RE = re.compile(r"(?:(?:dx\.)?doi\.org/|doi:\s*)(10\.\d{4,9}/[^\s<>\"'`)\]]+)", re.I)


def _canonical_origin(raw: str) -> str:
    cleaned = raw.strip().rstrip(".,;:)]}>\"'")
    if not cleaned:
        return ""
    m = _ARXIV_RE.search(cleaned)
    if m:
        return f"arxiv:{m.group(1)}"
    m = _DOI_RE.search(cleaned)
    if m:
        return "doi:" + m.group(1).rstrip(".,;:)]}>\"'").lower()
    if cleaned.lower().startswith(("http://", "https://")):
        parts = urlsplit(cleaned)
        return urlunsplit(("https", parts.netloc.lower(), parts.path.rstrip("/") or "", parts.query, ""))
    return re.sub(r"\s+", " ", cleaned)


def negative_result_summary(meta):
    bits = (meta.get("falsified_prediction"), meta.get("observation"), meta.get("scope"))
    return " | ".join(b.strip() for b in bits if isinstance(b, str) and b.strip())[:180]


class ResearchRecords:
    def __init__(self, project):
        self.state = ResearchState(project)

    def ready(self):
        self.state.read_manifest()
        if self.state.events()[1]:
            raise EvidenceError("corrupt_events", "Event journal needs explicit repair.")

    def read_document(self, path):
        return validate_document(read_json(within(self.state.project, path, exists=True)), "research")

    def material_issues(self, document, materials=None, material_hashes=None):
        issues, limitations = [], []
        materials = materials or {}
        material_hashes = material_hashes or {}

        def material_path(item):
            if item["path"] in materials:
                return self.state.path(materials[item["path"]])
            return within(self.state.project, item["path"], exists=True)

        files = [document["content"]]
        metadata = document["metadata"]
        if document["kind"] == "candidate":
            files += metadata["files"]
        if document["kind"] == "review":
            files += [metadata["target"]]
            if metadata["outcome"] == "approved" and metadata["unresolved"]:
                issues.append("approved_review_has_unresolved_issues")
            if metadata["outcome"] == "approved" and metadata.get("repair_kind") in {"presentation", "research"}:
                issues.append("approved_review_requires_repair_kind_none")
            if metadata["outcome"] == "approved" and metadata.get("evidence_outcome") == "inconclusive":
                limitations.append("reliable_inconclusive_finding")
            limitations.append("reviewer_and_outcome_are_declared")
        if document["kind"] == "claim":
            if metadata["status"] == "inconclusive":
                limitations.append("claim_inconclusive")
            if metadata.get("scope_relation") in {"narrowed_requires_independent_test", "diagnostic_pivot"}:
                indep = metadata.get("independent_validation_run_ids") or []
                prior_failed = set(metadata.get("prior_failed_run_ids") or [])
                if metadata["status"] == "supported" and not indep:
                    limitations.append("narrowed_claim_lacks_independent_validation")
                if indep and prior_failed and (set(indep) & prior_failed):
                    issues.append("narrowed_claim_reuses_failed_runs")
        for item in files:
            try:
                if not material_path(item).is_file():
                    issues.append("content_missing:" + item["path"])
            except (EvidenceError, OSError):
                issues.append("content_missing:" + item["path"])
        for orig_path, expected_sha in material_hashes.items():
            if orig_path not in materials:
                continue
            try:
                path = self.state.path(materials[orig_path])
                if not path.is_file():
                    issues.append("content_missing:" + orig_path)
                elif _sha256_file(path)[0] != expected_sha:
                    issues.append("material_snapshot_modified:" + orig_path)
            except (EvidenceError, OSError):
                issues.append("content_missing:" + orig_path)
        if document["kind"] == "source":
            coverage = metadata["coverage"]
            if coverage["mode"] != "fulltext":
                limitations.append("source_coverage:" + coverage["mode"])
            if coverage["truncated"]:
                limitations.append("source_truncated")
            if coverage.get("pages_total") is not None and coverage.get("pages_received", 0) < coverage["pages_total"]:
                limitations.append("source_pagination_incomplete")
            if metadata.get("submitted_query") != metadata.get("effective_query"):
                limitations.append("query_changed")
            try:
                if datetime.fromisoformat(metadata["retrieved_at"]).tzinfo is None:
                    issues.append("source_time_missing_timezone")
            except ValueError:
                issues.append("source_time_invalid")
            for locator in metadata["locators"]:
                try:
                    path = material_path(locator)
                    if locator["kind"] == "page":
                        limitations.append("page_locator_unresolved")
                        continue
                    if locator["end"] < locator["start"] or path.stat().st_size > 2_000_000:
                        issues.append("locator_range_invalid")
                        continue
                    lines = path.read_text(encoding="utf-8").splitlines()
                    if locator["end"] > len(lines):
                        issues.append("locator_range_invalid")
                    elif locator["excerpt"] not in "\n".join(lines[locator["start"] - 1:locator["end"]]):
                        issues.append("locator_excerpt_mismatch")
                except (EvidenceError, OSError, UnicodeError):
                    issues.append("locator_source_unavailable")
        return sorted(set(issues)), sorted(set(limitations))

    def resolve(self, record_id, revision=None):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", record_id):
            raise EvidenceError("invalid_record_id", "Invalid research record identity.")
        if revision is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", revision):
            raise EvidenceError("invalid_revision", "Invalid research revision.")
        paths = [self.state.path(f"research/records/{record_id}/{revision}.json")] if revision else list(self.state.path(f"research/records/{record_id}").glob("*.json"))
        if not paths:
            raise EvidenceError("research_record_missing", "Research record does not exist.")
        records = []
        for path in paths:
            saved = read_json(path)
            document = validate_document(saved["document"], "research")
            if document["record_id"] != record_id or path.stem != saved["revision"]:
                raise EvidenceError("corrupt_research_record", "Research identity mismatch.")
            saved["document"] = document
            records.append(saved)
        return max(records, key=lambda x: (x["registered_at"],
                   int(x["revision"][1:]) if re.fullmatch(r"v[0-9]+", x["revision"]) else 0, x["revision"]))

    @staticmethod
    def references(document):
        refs = list(document["dependencies"])
        if document["kind"] == "candidate":
            refs += document["metadata"]["parents"]
        if document["kind"] == "claim" and "origin_record" in document["metadata"]:
            refs.append(document["metadata"]["origin_record"])
        return refs

    @staticmethod
    def _declared_run_ids(document, *, include_prior_failed=False):
        ids = list(document.get("run_ids", []))
        if document["kind"] == "claim":
            meta = document["metadata"]
            ids += list(meta.get("independent_validation_run_ids", []))
            if include_prior_failed:
                ids += list(meta.get("prior_failed_run_ids", []))
        return list(dict.fromkeys(ids))

    def register(self, path):
        self.ready()
        document = self.read_document(path)
        record_id = document["record_id"]
        with self.state.locked():
            self.ready()
            for reference in self.references(document):
                self.resolve(reference["record_id"], reference["revision"])
            for run_id in self._declared_run_ids(document, include_prior_failed=True):
                self.state.read_run(run_id)
            folder = self.state.path(f"research/records/{record_id}")
            versions = [int(path.stem[1:]) for path in folder.glob("v*.json")
                        if re.fullmatch(r"v[0-9]+", path.stem)]
            version = max(versions, default=0) + 1
            while (folder / f"v{version}").exists():
                version += 1
            revision = f"v{version}"
            relative = f"research/records/{record_id}/{revision}.json"
            target = self.state.path(relative)
            snapshot = self.state.path(f"research/records/{record_id}/{revision}")
            snapshot.mkdir(parents=True)
            items = [document["content"]]
            if document["kind"] == "source":
                items += document["metadata"]["locators"]
            if document["kind"] == "candidate":
                items += document["metadata"]["files"]
            if document["kind"] == "review":
                items += [document["metadata"]["target"]]
            materials, material_hashes = {}, {}
            try:
                for item in items:
                    if item["path"] in materials:
                        continue
                    source = within(self.state.project, item["path"], exists=True)
                    if not source.is_file():
                        raise EvidenceError("invalid_research_content", "Research material must be a file.")
                    copy = snapshot / f"material-{len(materials)}{source.suffix[:16]}"
                    shutil.copyfile(source, copy)
                    materials[item["path"]] = str(copy.relative_to(self.state.root))
                    material_hashes[item["path"]] = _sha256_file(copy)[0]
                self.state.write(relative, {"schema_version": 1, "revision": revision,
                                           "registered_at": now(), "document": document,
                                           "materials": materials, "material_hashes": material_hashes})
            except Exception:
                # write() can fail during directory fsync after publishing JSON.
                # A published record must retain its material copies.
                if not target.exists():
                    shutil.rmtree(snapshot)
                raise
            try:
                self._write_index()
                derivation = "complete"
            except (OSError, EvidenceError, ValueError, KeyError, TypeError):
                derivation = "partial"
        return {"ok": True, "record_id": record_id, "revision": revision, "reused": False,
                "record_path": str(target), "index_path": str(self.state.path("research/index.json")),
                "derivation_status": derivation}

    def _write_index(self):
        entries = []
        directories = sorted(self.state.path("research/records").glob("*"))
        if len(directories) > 10000:
            raise EvidenceError("index_limit", "Research index exceeds the supported project size.")
        for folder in directories:
            if not folder.is_dir():
                continue
            latest = self.resolve(folder.name)
            document = latest["document"]
            copy = latest.get("materials", {}).get(document["content"]["path"])
            entry = {"record_id": folder.name, "kind": document["kind"], "title": document["title"],
                     "revision": latest["revision"],
                     "content_path": str(self.state.path(copy)) if copy else document["content"]["path"],
                     "record_path": str(self.state.path(f"research/records/{folder.name}/{latest['revision']}.json")),
                     "history_path": str(folder), "run_ids": document.get("run_ids", [])}
            if document["kind"] == "negative_result":
                meta = document["metadata"]
                summary = negative_result_summary(meta)
                if summary:
                    entry["summary"] = summary
                if meta.get("direction_id"):
                    entry["direction_id"] = meta["direction_id"]
            entries.append(entry)
        legacy = []
        for receipt in sorted(self.state.path("migrations").glob("*/complete.json")):
            migration = read_json(receipt, limit=50_000_000)
            for old, archived in migration.get("path_map", {}).items():
                legacy.append({"original_path": old, "archived_path": str(self.state.path(archived)),
                               "trust": "legacy_unverified", "migration_receipt": str(receipt)})
        index = {"schema_version": 1, "built_at": now(), "entries": entries, "legacy_paths": legacy,
                 "authority": "research/records; index is derived"}
        self.state.write("research/index.json", index)
        return {"ok": True, "records": len(entries), "legacy_paths": len(legacy),
                "index_path": str(self.state.path("research/index.json"))}

    def reindex(self):
        self.ready()
        with self.state.locked():
            self.ready()
            return self._write_index()

    def inspect(self, record_ids):
        self.ready()
        from .evidence import EvidenceService, _is_null_control_run, _result_origin_kind
        service = EvidenceService(str(self.state.project))
        rows, all_issues, memo = [], [], {}

        def visit(record_id, revision=None, stack=()):
            try:
                saved = self.resolve(record_id, revision)
                key = (record_id, saved["revision"])
                if key in stack:
                    return ["dependency_cycle"], []
                if len(stack) >= 50 or len(memo) >= 1000:
                    return ["dependency_depth_limit"], []
                if key in memo:
                    return memo[key]
                document = saved["document"]
                failures, limitations = self.material_issues(
                    document, saved.get("materials"), saved.get("material_hashes")
                )
                if "materials" not in saved:
                    limitations.append("legacy_materials_not_snapshotted")
                for reference in self.references(document):
                    dep_issues, dep_limits = visit(reference["record_id"], reference["revision"], (*stack, key))
                    failures.extend("dependency:" + reference["record_id"] + ":" + x for x in dep_issues)
                    limitations.extend(dep_limits)
                independent_claim_runs: set[str] = set()
                if document["kind"] == "claim":
                    meta = document["metadata"]
                    independent_claim_runs.update(meta.get("independent_validation_run_ids") or [])
                    if meta.get("status") == "supported":
                        independent_claim_runs.update(document.get("run_ids") or [])
                for run_id in self._declared_run_ids(document):
                    try:
                        run_record = self.state.read_run(run_id)
                        failures.extend("run:" + run_id + ":" + x for x in service.run_issues(run_record))
                        if run_id in independent_claim_runs:
                            if _is_null_control_run(run_record):
                                failures.append(f"run:{run_id}:null_control_not_allowed_in_claim")
                            if _result_origin_kind(run_record.get("spec")) in {"replayed", "cached"}:
                                failures.append(f"run:{run_id}:reused_result_not_independent")
                    except EvidenceError as exc:
                        failures.append(f"run:{run_id}:{exc.kind}")
                memo[key] = (sorted(set(failures)), sorted(set(limitations)))
                return memo[key]
            except (EvidenceError, OSError, KeyError, TypeError, ValueError) as exc:
                return [exc.kind if isinstance(exc, EvidenceError) else "corrupt_research_record"], []

        for record_id in record_ids:
            failures, limitations = visit(record_id)
            all_issues.extend(record_id + ":" + x for x in failures)
            try:
                saved = self.resolve(record_id)
                identity = {"revision": saved["revision"], "kind": saved["document"]["kind"]}
            except (EvidenceError, OSError, KeyError, TypeError, ValueError):
                identity = {}
            rows.append({"record_id": record_id, **identity, "issues": failures, "limitations": limitations,
                         "status": "stale_or_invalid" if failures else ("checked_with_limits" if limitations else "checked"),
                         "scientific_validity": "not_assessed"})
        return sorted(set(all_issues)), rows

    def echo_diagnostics(self, record_ids):
        """P2 observability: compute source-echo ratio and single-origin pseudo-corroboration across records."""
        resolved_cache: dict[tuple[str, str | None], dict | None] = {}
        origin_memo: dict[tuple[str, str], set[str]] = {}

        def safe_resolve(record_id, revision=None):
            cache_key = (record_id, revision)
            if cache_key not in resolved_cache:
                try:
                    resolved_cache[cache_key] = self.resolve(record_id, revision)
                except (EvidenceError, OSError, KeyError, TypeError, ValueError):
                    resolved_cache[cache_key] = None
            return resolved_cache[cache_key]

        def collect_origins(record_id, revision=None, stack=()):
            saved = safe_resolve(record_id, revision)
            if saved is None:
                return set()
            key = (record_id, saved["revision"])
            if key in stack or len(stack) >= 50:
                return set()
            if key in origin_memo:
                return origin_memo[key]
            doc = saved["document"]
            origins: set[str] = set()
            if doc["kind"] == "source":
                meta = doc["metadata"]
                primary = _canonical_origin(str(meta.get("url") or meta.get("source_id") or ""))
                origins.add(primary or f"source:{record_id}")
            for rid in self._declared_run_ids(doc):
                origins.add(f"run:{rid}")
            for ref in self.references(doc):
                origins |= collect_origins(ref["record_id"], ref["revision"], (*stack, key))
            origin_memo[key] = origins
            return origins

        origin_to_records: dict[str, list[str]] = {}
        sole_origin_claims: dict[str, list[str]] = {}
        total_mentions = 0
        for record_id in dict.fromkeys(record_ids):
            saved = safe_resolve(record_id)
            kind = saved["document"]["kind"] if saved else "unknown"
            origins = sorted(collect_origins(record_id))
            total_mentions += len(origins)
            for origin in origins:
                origin_to_records.setdefault(origin, []).append(record_id)
            if kind in {"claim", "review"} and len(origins) == 1:
                sole_origin_claims.setdefault(origins[0], []).append(record_id)

        unique_count = len(origin_to_records)
        echo_ratio = round(1.0 - (unique_count / total_mentions), 4) if total_mentions > 0 else 0.0
        duplicate_origins = [
            {"origin": origin, "record_count": len(rids), "record_ids": rids}
            for origin, rids in sorted(origin_to_records.items(), key=lambda kv: (-len(kv[1]), kv[0]))
            if len(rids) >= 2
        ]
        single_origin_echo_groups = [
            {"origin": origin, "record_ids": rids}
            for origin, rids in sorted(sole_origin_claims.items())
            if len(rids) >= 2
        ]
        return {
            "total_origin_mentions": total_mentions,
            "unique_origin_count": unique_count,
            "source_echo_ratio": echo_ratio,
            "duplicate_origins": duplicate_origins,
            "single_origin_echo_groups": single_origin_echo_groups,
            "single_origin_echo_risk": bool(single_origin_echo_groups),
        }
