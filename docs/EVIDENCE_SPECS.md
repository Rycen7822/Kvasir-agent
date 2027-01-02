# Evidence file contracts

Files are JSON objects with an explicit `schema_version`. Existing v1 inputs remain supported; RunSpec and CheckSpec also accept the documented v2 shapes. Unknown fields are rejected. Paths resolve inside the explicit project; parent traversal and symlink escapes are rejected. Read only the contract needed for the operation:

| Contract | Example | Schema |
| --- | --- | --- |
| Environment | [example](specs/environment.example.json) | [schema](specs/environment.schema.json) |
| RunSpec | [example](specs/run.example.json) | [schema](specs/run.schema.json) |
| CheckSpec | [example](specs/check.example.json) | [schema](specs/check.schema.json) |
| ImportManifest | [example](specs/import.example.json) | [schema](specs/import.schema.json) |
| Comparison | [example](specs/comparison.example.json) | [schema](specs/comparison.schema.json) |
| Research record | [example](specs/research.example.json) | [schema](specs/research.schema.json) |
| Progress | [example](specs/progress.example.json) | [schema](specs/progress.schema.json) |
| Cost | [example](specs/cost.example.json) | [schema](specs/cost.schema.json) |

File references require only `path`, with an optional declared `version`. Current schemas and examples have no checksum fields. Old `sha256` and `environment_digest` fields are removed from the loaded document at the compatibility boundary, without rewriting old files or checking their values. IDs and declared versions identify records; they do not prove byte integrity.

## Environment

`baseline.repo_path` is a project directory. Optional `baseline.commit` checks its Git HEAD at launch. `protected_files` and `datasets` each contain at least one declared file reference; the existing field name `protected_files` does not imply byte immutability. Launch checks their paths and existence once. `primary_metric` uses `flat_key` or dotted `json_path`, with maximize/minimize direction and optional numeric range. The environment snapshot is saved under the ordinary run ID; there is no separate registration operation or repeated input hashing.

## RunSpec

`command` is an argv array, not an implicitly evaluated shell string. If a shell is necessary, specify it explicitly. `cwd` is a project directory. `purpose` is baseline or experiment; experiments require `baseline_run_id` for a completed baseline with available metrics and matching declared environment settings. `method_id` and `seed` identify comparisons. Resources enforce wall-clock timeout and maximum bytes saved per stdout/stderr log; they do not provide GPU allocation or OS sandboxing.

The child receives `KVASIR_RUN_DIR`, `KVASIR_RUN_ID` and `KVASIR_SEED`. Write `metrics_path` and all declared `outputs` under that unique run directory. Output paths are relative to the run, not to project cwd. For example, Python can write `Path(os.environ['KVASIR_RUN_DIR']) / 'metrics.json'`. Control record and log filenames are reserved.

The caller supplies an idempotency key. Same key and same RunSpec return the original run even after the server restarts. The original environment/protocol/candidate snapshots stay attached to that run; editing these separate files does not change a retry into another launch. Changing the RunSpec requires a new key. To deliberately run again with edited inputs, also use a new key. An interrupted start is never silently retried. Return receipts use project-relative paths where indicated.

## CheckSpec

Three shapes are supported:

- Environment: `target: environment`, `environment_path`.
- Run: `target: run`, `run_id`.
- Claim: `target: claim`, `claim`, distinct `run_ids`, `minimum_seeds`.

Each shape includes `schema_version`. Claim checks resolve actual records, reparse saved metrics, compare declared environments/methods/baselines and count distinct recorded seeds. Imported or incomplete records cannot establish managed execution. A completed check returns `ok=true` even when its report has `status=failed` and issues; actual read/write or argument failures remain tool errors. Checks do not repair evidence, prove byte integrity or certify scientific truth. Repeat a check only when relevant facts or the question change.

## ImportManifest

Copy external files into the project first. Supply origin type/source/run identity, environment reference, method/seed, metric path and artifact paths. Metrics must be among the artifacts. Imports use ordinary IDs, copy their evidence to a stable directory and always retain `external_unverified` trust. Imports check files and parse the saved metric; copying does not calculate or compare checksums. A supplied `trusted` field is rejected. Identical declared manifests and environment settings reuse the saved import and can retry partial result derivation, even if original artifact paths are gone. Give a new external result a distinct origin run identity; editing a source file does not overwrite a previous import.

## Local trust boundary

Managed evidence records local execution, saved settings, output paths/sizes and parsed metrics. Default status and audits do not certify unchanged bytes. Retain original external provenance and explicit user constraints. Saving a result or verifying a copy does not independently verify its execution or scientific interpretation. Managed runs inherit the host process environment and network stack (not an OS sandbox); strict anti-leakage benchmark evaluations must run inside an OS/network-isolated container rather than relying on prompt rules or regex URL hooks.

## Version 2: comparisons, replay screening, apparatus digest, and leakage audit

RunSpec v2 retains the v1 required fields and adds optional `comparison`, `candidate_path`, `progress_path`, `cost_path`, `result_origin`, `apparatus_amendment_reason`, `clean_overlay`, and `null_control`. Comparison binds `protocol_path`, `pair_id`, `metric_unit` and `metric_selection`. Protocol/candidate snapshots are saved at launch.

- **Runtime apparatus digest (diagnostic only)**: At launch and completion, Kvasir computes a runtime SHA-256 `apparatus` digest strictly over the bytes of declared `environment.protected_files` (never candidate code, `keep_files`, or plugin code; zero user/LLM-authored hashes). `comparison` and linked `research-cycle` rounds surface `apparatus_diagnostics` (`apparatus_drifted`, `drifted_pairs`, `mid_run_drifted_runs`) without blocking execution; intentional evaluator edits can be documented via `apparatus_amendment_reason`.
- **Read-only frozen-artifact replay screening**: Set `result_origin` to `fresh`/`cached`/`replayed`/`unknown` (missing origin is `unknown`). When `result_origin.kind == "replayed"`, `source_run_id` must name a completed non-replayed managed run; the runner mounts that run's recorded artifacts read-only (`chmod_tree_readonly`) at `KVASIR_REPLAY_SOURCE_DIR` (with `KVASIR_REPLAY_SOURCE_RUN_ID`). Under default `evaluation_mode: "confirmatory"`, cached/replayed results are rejected (`reused_result_not_independent`). Under opt-in `evaluation_mode: "paired_replay_screening"`, matched-`source_run_id` replayed pairs are permitted strictly for non-confirmatory screening (`confirmatory_eligible: false`, `promotion_allowed: false`); promoting to incumbent still requires fresh managed runs.

Comparison files identify the environment with `environment_id`, and declare dataset/evaluator and method input paths/versions, task/seed pairs, metric units/direction/selection and a wall-time timeout budget. `protocol_id` and optional `version` select the cohort. All attempts in that cohort remain visible; changed substantive protocol settings produce an explicit comparison issue without invalidating the original run. Comparison reports also include stdlib `promotion_diagnostics` (paired directional gain, SE, `min_se_multiple` check, and deterministic repeat deduplication over `(code_digest, metric)`), `apparatus_diagnostics`, optional `effort_diagnostics` (when `gestalt_run_summary_path` and/or `collective_bar` per-test outcome paths are provided: Top-Down slot accounting + `Union@k`/`pass@k` & `common_mode_ceiling` attribution), `censoring`, `validation_reuse_warning`, and `cost_separation`, while keeping `statistical_support: "not_assessed"` and `scientific_validity: "not_assessed"`.

CheckSpec v2 adds:

- `target: import`, `import_id`: recheck saved copies, mapping and metric even if the original external path is gone; origin remains `external_unverified`.
- `target: comparison`, `protocol_path`: inspect every managed attempt under that protocol ID/version (`confirmatory` default or opt-in `paired_replay_screening`).
- `target: research`, `record_ids`: check research revisions, snapshotted `material_hashes`, review `repair_kind` consistency, and dependencies; see [research records](RESEARCH_RECORDS.md).
- `target: claim_map`, `claim_map_path`: verify deliverable `claim-map.json` bindings (`deliverable_sha256`/`report_sha256`, per-claim `run_ids`/`record_ids`/`verdict_id`, rejecting bare `"passed"` labels without evidence) and re-hash completed managed runs' `execution_receipt` logs and declared artifacts on disk (`integrity_check: "embedded_receipts"`, `assessment.integrity: "embedded_receipts_verified" | "failed"`).
- `target: leakage_audit`, `candidate_run_id` (opt `null_run_ids`, `null_bound`, `direction`): verify `clean_overlay` exact byte hash (`keep_hash_exact`), `static_audit` findings, and optional detached `null_control` runs (requiring byte-for-byte `keep_hash_exact` equality to prevent decoy swaps, distinct `control_seed`s, and collapse within `null_bound`; `integrity_check: "leakage_audit"`, `assessment.integrity: "leakage_audit_passed" | "failed"`). Note: train-only target permutation checks supervised target/ID leakage scored against unshuffled eval truth and does not detect unsupervised transductive feature scaling.

Checks separate execution, comparability, statistical support and review, and retain scientific_validity=not_assessed. For targets other than `claim_map`, byte integrity remains `not_assessed` and `integrity_check` remains `not_performed`. Completed managed runs record `execution_receipt` (command, exit code, timeout flag, stdout/stderr SHA-256) and per-artifact `sha256` digests alongside `evidence_status=recorded`; old `verified` labels remain readable without implying fresh integrity verification. Idempotent imports check saved mapping, availability and metric consistency rather than overwrite their copies. Details remain in report files; tool summaries are bounded.

## Advisory progress and cost

RunSpec v2 may declare progress_path and cost_path relative to its run directory. Write the matching schema with KVASIR_RUN_ID. Files are read with a 64 KiB limit; missing or invalid observations never set completion or prevent stop. Progress older than 300 seconds is marked stale; heartbeat is not proof of process liveness. Requested/published/applied/serving versions remain separate declarations.

The wrapper records observed managed-process wall seconds. Program cost entries distinguish observed/estimated/unknown and run/search/selected_candidate scope; unknown value must be null. Unreported resources remain unknown. At completion an observation summary is retained; later status reads return current declared values without hashes or byte-change flags. Writers should atomically replace observation JSON files; an incomplete read is an unavailable observation, not an execution failure. Full ledgers remain at the returned paths, while status shows at most five entries. Plugin attempt wall totals do not certify complete host/search cost.

## Optional clean-overlay verification

RunSpec v2 may declare `clean_overlay` with required `enabled` (boolean), `keep_files` (1..200 distinct relative file paths), and optional `base_ref` (safe Git ref up to 128 characters). When `enabled` is true, `cwd` must reside within `baseline.repo_path` and every `keep_files` entry must be an existing regular non-symlink file outside excluded state/harness directories (such as `.git`, `Kvasir-agent`, `.work`, `.claude`, `.agents`, `.nanocode`, `.nanoclimb`, `results.tsv`).

At launch, the wrapper stages a throwaway clean base snapshot (`git archive` from `base_ref`, `baseline.commit`, or `HEAD`, falling back to a clean copy when not in Git), overlays only `keep_files`, computes both `keep_hash` and exact byte `keep_hash_exact`, optionally runs a diff-scoped `static_audit` (`token_sources`, `ban_urls`, `literal_cap`), and executes the command inside the throwaway directory with isolated `TMPDIR`/`TMP`/`TEMP`, `GIT_CEILING_DIRECTORIES`, and `KVASIR_CLEAN_OVERLAY=1`. Note that `clean_overlay` does not isolate host `HOME` caches (such as `~/.cache/huggingface`) or host/MCP network sockets; use a network- and filesystem-isolated container when strict offline anti-leakage containment is required. When `null_control` is enabled (`train_csv_path`, `target_column`, `control_seed`), the wrapper stages a deterministically permuted copy of the declared train-split CSV at `KVASIR_NULL_CONTROL_TRAIN_CSV` (and overwrites it inside `overlay_work` when repo-relative) while keeping `keep_hash_exact` anchored to `keep_files`. Throwaway directories are always removed on exit. Recorded runs persist `clean_overlay_result` (including `verified`, `method`, `base_ref`, `keep_files`, `keep_hash`, `keep_hash_exact`, and optional `static_audit`), surfaced on detailed run receipts as `clean_overlay_verified` and `clean_overlay`.
