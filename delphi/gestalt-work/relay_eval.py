"""Host-isolated clean-overlay evaluation, mid-leg promotion, and leg staging for relay_climb."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
from typing import Any
import uuid

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from kvasir_agent.services.clean_overlay import (  # noqa: E402
    chmod_tree_readonly,
    copy_clean_tree,
    force_rmtree,
    hash_keep_files,
    hash_keep_files_exact,
    overlay_keep_files,
    stage_base_snapshot,
    validate_relative_keep_path,
    verify_regular_keep_files,
)
from kvasir_agent.services.promotion import (  # noqa: E402
    deduplicate_observations,
    evaluate_promotion,
    pooled_within_sd,
)
from .isolation import cleanup_isolated_home, stage_isolated_agent_home  # noqa: E402
from .relay_engine import MIN_ABSOLUTE_SCORE_DELTA, is_better  # noqa: E402
from .store import GestaltStore  # noqa: E402


__all__ = [
    "MIN_ABSOLUTE_SCORE_DELTA",
    "is_better",
    "parse_score",
    "evaluate_clean_overlay",
    "init_relay_run",
    "stage_relay_leg",
    "evaluate_relay_candidate",
    "harvest_and_cleanup_relay_leg",
    "relay_progress_summary",
]

_OUTPUT_TAIL_CHARS_MAX: int = 1_200
_KILL_GRACE_SECONDS: float = 1.5
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$")
_SLOT_AGENT_RE = re.compile(r"^s(\d+)-g(\d+)$")
_STRIPPED_GIT_ENV = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_SUPER_PREFIX",
)
_TAGGED_PREFIXES: tuple[str, ...] = (
    "kvasir_score=",
    "kvasir_score:",
    "nanoclimb_score=",
    "nanoclimb_score:",
    "nc_climb_score=",
    "nc_climb_score:",
    "nc_research_score=",
    "nc_research_score:",
    "score=",
    "score:",
)


def _validate_identifier(value: str, label: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER_RE.fullmatch(value):
        raise ValueError(f"{label} must match [A-Za-z0-9_][A-Za-z0-9_-]{{0,63}}")
    return value


def _resolve_project(project: str | Path) -> Path:
    path = Path(project).expanduser().resolve()
    if not path.is_dir():
        raise ValueError(f"Project directory does not exist: {project}")
    return path


def _make_store(project: Path, state_dir: str | Path | None = None) -> GestaltStore:
    store = GestaltStore(str(project))
    if state_dir is not None:
        store.root = Path(state_dir).expanduser().resolve() / "gestalt-work"
        store.db_path = store.root / "state.sqlite3"
    return store


def _relay_root(project_path: Path, run_id: str) -> Path:
    _validate_identifier(run_id, "run_id")
    work_root = project_path / ".work" / "gestalt-work"
    candidate = work_root / run_id / "relay"
    if not candidate.resolve().is_relative_to(work_root.resolve()):
        raise ValueError("Invalid run_id path")
    return candidate


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
    with path.open("a", encoding="utf-8") as stream:
        stream.write(line)


@contextmanager
def _file_lock(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _parse_finite_float(token: str) -> float | None:
    try:
        val = float(token.strip())
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def _parse_tagged_score(line: str) -> float | None:
    lower = line.lower()
    for prefix in _TAGGED_PREFIXES:
        search_end = len(lower)
        while True:
            idx = lower.rfind(prefix, 0, search_end)
            if idx == -1:
                break
            # Avoid matching compound keys like `baseline_score=` for bare `score=`/`score:`.
            if prefix in {"score=", "score:"} and idx > 0:
                prev_ch = lower[idx - 1]
                if prev_ch.isalnum() or prev_ch == "_":
                    search_end = idx
                    continue
            after = line[idx + len(prefix) :].strip()
            token = after.split()[0] if after.split() else after
            cleaned = token.rstrip(",;")
            val = _parse_finite_float(cleaned)
            if val is not None:
                return val
            search_end = idx
    return None


def _parse_json_score(line: str) -> float | None:
    if not line.startswith("{"):
        return None
    try:
        parsed = json.loads(line)
    except ValueError:
        return None
    if not isinstance(parsed, dict) or "score" not in parsed:
        return None
    raw = parsed["score"]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    val = float(raw)
    return val if math.isfinite(val) else None


def parse_score(stdout: str) -> float | None:
    """Parse finite numeric score from evaluator stdout (matching nanoclimb/src/eval.rs)."""
    if not isinstance(stdout, str) or not stdout.strip():
        return None
    lines = [raw.strip() for raw in stdout.splitlines()]
    non_empty = [line for line in lines if line]
    if not non_empty:
        return None
    for line in reversed(non_empty):
        tagged = _parse_tagged_score(line)
        if tagged is not None:
            return tagged
        js = _parse_json_score(line)
        if js is not None:
            return js
    return _parse_finite_float(non_empty[-1])


def _combine_output_tail(stdout: str, stderr: str) -> str:
    s_out = (stdout or "").strip()
    s_err = (stderr or "").strip()
    if s_out and s_err:
        combined = f"{s_err}\n{s_out}"
    else:
        combined = s_out or s_err
    if len(combined) <= _OUTPUT_TAIL_CHARS_MAX:
        return combined
    return combined[-_OUTPUT_TAIL_CHARS_MAX:]


def _reap_process_group(proc: subprocess.Popen[bytes]) -> tuple[bytes, bytes]:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        return proc.communicate(timeout=_KILL_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        try:
            proc.kill()
        except OSError:
            pass
        try:
            return proc.communicate(timeout=2.0)
        except subprocess.TimeoutExpired:
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass
            return b"", b""


def evaluate_clean_overlay(
    base_dir: Path | str,
    candidate_source: Path | str,
    keep_files: list[str],
    eval_cmd: str,
    scratch_parent: Path | str,
    timeout_seconds: int,
) -> dict[str, Any]:
    """Evaluate `candidate_source`'s `keep_files` overlaid onto a fresh throwaway copy of `base_dir`."""
    if not keep_files:
        raise ValueError("keep_files must not be empty")
    if isinstance(timeout_seconds, bool) or int(timeout_seconds) < 1:
        raise ValueError("timeout_seconds must be >= 1")
    timeout_val = int(timeout_seconds)

    base_path = Path(base_dir).expanduser().resolve()
    cand_path = Path(candidate_source).expanduser().resolve()
    scratch_path = Path(scratch_parent).expanduser().resolve()
    scratch_path.mkdir(parents=True, exist_ok=True)

    tag = f"{os.getpid()}-{uuid.uuid4().hex[:10]}"
    verify_dir = scratch_path / f"verify-{tag}"
    eval_tmp_dir = scratch_path / f"eval-tmp-{tag}"

    try:
        force_rmtree(verify_dir)
        force_rmtree(eval_tmp_dir)
        eval_tmp_dir.mkdir(parents=True, exist_ok=True)

        copy_clean_tree(base_path, verify_dir)
        overlay_keep_files(cand_path, verify_dir, keep_files)
        keep_hash = hash_keep_files(verify_dir, keep_files)
        exact_keep_digest = hash_keep_files_exact(verify_dir, keep_files)

        verify_resolved = verify_dir.resolve()
        tmp_resolved = eval_tmp_dir.resolve()
        env = {k: v for k, v in os.environ.items() if k not in _STRIPPED_GIT_ENV}
        env["KVASIR_RELAY_VERIFY"] = "1"
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_CEILING_DIRECTORIES"] = f"{verify_resolved}{os.pathsep}{verify_resolved.parent}"
        env["TMPDIR"] = str(tmp_resolved)
        env["TMP"] = str(tmp_resolved)
        env["TEMP"] = str(tmp_resolved)

        started = time.monotonic()
        proc = subprocess.Popen(
            ["/bin/sh", "-c", eval_cmd],
            cwd=str(verify_resolved),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            start_new_session=True,
        )
        try:
            out_bytes, err_bytes = proc.communicate(timeout=timeout_val)
        except subprocess.TimeoutExpired:
            out_bytes, err_bytes = _reap_process_group(proc)
            tail = _combine_output_tail(
                out_bytes.decode("utf-8", errors="replace"),
                err_bytes.decode("utf-8", errors="replace"),
            )
            raise RuntimeError(f"Evaluator timed out after {timeout_val}s\n{tail}".strip())
        except BaseException:
            if proc.poll() is None:
                _reap_process_group(proc)
            raise

        duration_ms = int(round((time.monotonic() - started) * 1000.0))
        stdout = out_bytes.decode("utf-8", errors="replace")
        stderr = err_bytes.decode("utf-8", errors="replace")
        tail = _combine_output_tail(stdout, stderr)

        if proc.returncode != 0:
            raise RuntimeError(f"Evaluator failed (exit {proc.returncode})\n{tail}".strip())

        score = parse_score(stdout)
        if score is None:
            raise RuntimeError(
                f"Evaluator exited 0 but printed no finite numeric score\n{tail}".strip()
            )

        return {
            "score": float(score),
            "duration_ms": duration_ms,
            "output_tail": tail,
            "keep_hash": keep_hash,
            "exact_keep_digest": exact_keep_digest,
        }
    finally:
        force_rmtree(verify_dir)
        force_rmtree(eval_tmp_dir)


def init_relay_run(project: str | Path, run_id: str, config: dict[str, Any]) -> dict[str, Any]:
    """Bootstrap immutable clean `base/`, verify baseline score, and seed `best/` & `candidates/`."""
    project_path = _resolve_project(project)
    _validate_identifier(run_id, "run_id")
    keep_files = verify_regular_keep_files(project_path, list(config["keep_files"]))
    eval_cmd = str(config["eval_cmd"])
    timeout_seconds = int(config.get("eval_timeout_seconds", 300))

    relay_dir = _relay_root(project_path, run_id)
    base_dir = relay_dir / "base"
    best_dir = relay_dir / "best"
    candidates_dir = relay_dir / "candidates"
    scratch_dir = relay_dir / "scratch"
    host_legs_dir = relay_dir / "host-legs"
    legs_dir = relay_dir / "legs"

    try:
        for directory in (relay_dir, best_dir, candidates_dir, scratch_dir, host_legs_dir, legs_dir):
            directory.mkdir(parents=True, exist_ok=True)
        snap_info = stage_base_snapshot(project_path, base_dir)
        verify_regular_keep_files(base_dir, keep_files)
        eval_res = evaluate_clean_overlay(
            base_dir,
            base_dir,
            keep_files,
            eval_cmd,
            scratch_dir,
            timeout_seconds,
        )
        baseline_hash = str(eval_res["keep_hash"])
        baseline_exact_digest = str(eval_res["exact_keep_digest"])
        overlay_keep_files(base_dir, best_dir, keep_files)
        cand_dir = candidates_dir / baseline_hash
        cand_dir.mkdir(parents=True, exist_ok=True)
        overlay_keep_files(base_dir, cand_dir, keep_files)
        chmod_tree_readonly(base_dir)
    except BaseException:
        force_rmtree(relay_dir)
        raise

    return {
        "baseline_score": float(eval_res["score"]),
        "baseline_hash": baseline_hash,
        "baseline_exact_digest": baseline_exact_digest,
        "best_dir": str(best_dir),
        "relay_dir": str(relay_dir),
        "base_dir": str(base_dir),
        "snapshot_method": str(snap_info["method"]),
    }


def _load_relay_run_config(
    project_path: Path,
    run_id: str,
    *,
    state_dir: str | Path | None = None,
) -> tuple[GestaltStore, dict[str, Any], dict[str, Any]]:
    store = _make_store(project_path, state_dir=state_dir)
    run = store.run(run_id)
    if run.get("mode") != "relay_climb":
        raise ValueError(f"Run {run_id} is mode={run.get('mode')!r}; expected mode='relay_climb'")
    config = json.loads(run.get("config_json") or "{}")
    if not isinstance(config, dict):
        raise ValueError(f"Corrupt config_json for run {run_id}")
    return store, run, config


def stage_relay_leg(
    project: str | Path,
    run_id: str,
    agent_id: str,
    keep_files: list[str] | None = None,
    seed_dir: str | Path | None = None,
    *,
    seed_score: float | None = None,
    migrant_ref_dir: str | Path | None = None,
    state_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Wipe and stage a clean ephemeral worker sandbox (`legs/<agent_id>/{work,home}`) + host leg dir."""
    project_path = _resolve_project(project)
    _validate_identifier(run_id, "run_id")
    _validate_identifier(agent_id, "agent_id")

    store: GestaltStore | None = None
    config: dict[str, Any] = {}
    if keep_files is None or seed_dir is None or seed_score is None:
        store, _run, config = _load_relay_run_config(project_path, run_id, state_dir=state_dir)
    else:
        try:
            store, _run, config = _load_relay_run_config(project_path, run_id, state_dir=state_dir)
        except ValueError:
            store = None

    relay_dir = Path(config.get("relay_dir") or _relay_root(project_path, run_id))
    base_dir = Path(config.get("base_dir") or (relay_dir / "base"))
    if not base_dir.is_dir():
        raise ValueError(f"Relay base snapshot does not exist: {base_dir}")

    eff_keep = list(keep_files) if keep_files is not None else list(config.get("keep_files") or [])
    if not eff_keep:
        raise ValueError("keep_files must not be empty")

    eff_seed = Path(seed_dir).expanduser().resolve() if seed_dir is not None else Path(config.get("best_dir") or (relay_dir / "best")).resolve()
    if not eff_seed.is_dir():
        raise ValueError(f"Seed directory does not exist: {eff_seed}")

    eff_migrant_ref: Path | None = None
    if migrant_ref_dir is not None:
        eff_migrant_ref = Path(migrant_ref_dir).expanduser().resolve()
        if not eff_migrant_ref.is_dir():
            raise ValueError(f"Migrant reference directory does not exist: {eff_migrant_ref}")

    leg_root = relay_dir / "legs" / agent_id
    work_dir = leg_root / "work"
    home_root = leg_root / "home"
    migrant_ref_root = leg_root / "migrant_ref"
    host_leg_dir = relay_dir / "host-legs" / agent_id
    seed_snapshot = host_leg_dir / "seed_snapshot"

    force_rmtree(leg_root)
    host_leg_dir.mkdir(parents=True, exist_ok=True)
    force_rmtree(host_leg_dir / "best_candidate")
    force_rmtree(seed_snapshot)
    (host_leg_dir / "best_score.json").unlink(missing_ok=True)

    with _file_lock(relay_dir / "relay.lock"):
        copy_clean_tree(base_dir, work_dir)
        overlay_keep_files(eff_seed, work_dir, eff_keep)
        seed_hash = hash_keep_files(work_dir, eff_keep)
        seed_exact_digest = hash_keep_files_exact(work_dir, eff_keep)
        seed_snapshot.mkdir(parents=True, exist_ok=True)
        overlay_keep_files(work_dir, seed_snapshot, eff_keep)
        if eff_migrant_ref is not None:
            migrant_ref_root.mkdir(parents=True, exist_ok=True)
            overlay_keep_files(eff_migrant_ref, migrant_ref_root, eff_keep)
            chmod_tree_readonly(migrant_ref_root)

    isolated = stage_isolated_agent_home(home_root)
    eff_seed_score = seed_score
    if eff_seed_score is None:
        eff_seed_score = config.get("incumbent_score", config.get("baseline_score"))

    _atomic_write_json(
        host_leg_dir / "leg_meta.json",
        {
            "agent_id": agent_id,
            "started_ns": time.time_ns(),
            "seed_hash": seed_hash,
            "seed_exact_digest": seed_exact_digest,
            "seed_snapshot_dir": str(seed_snapshot),
            "seed_score": float(eff_seed_score) if eff_seed_score is not None else None,
            "seed_dir": str(eff_seed),
            "migrant_ref_dir": str(migrant_ref_root) if eff_migrant_ref is not None else None,
        },
    )

    if store is not None:
        try:
            store.update_worker_metadata(
                run_id,
                agent_id,
                {
                    "seed_hash": seed_hash,
                    "seed_exact_digest": seed_exact_digest,
                    "seed_score": float(eff_seed_score) if eff_seed_score is not None else None,
                    "seed_dir": str(eff_seed),
                },
            )
        except ValueError:
            pass

    return {
        "work_dir": str(work_dir),
        "leg_root": str(leg_root),
        "host_leg_dir": str(host_leg_dir),
        "home_root": str(home_root),
        "tmp_dir": str(isolated.tmp_dir),
        "claude_config_dir": str(isolated.claude_config_dir),
        "nanocode_home": str(isolated.nanocode_home),
        "seed_hash": seed_hash,
        "seed_exact_digest": seed_exact_digest,
        "seed_snapshot_dir": str(seed_snapshot),
        "migrant_ref_dir": str(migrant_ref_root) if eff_migrant_ref is not None else None,
    }


def _stage_candidate_override(
    candidate_path: Path,
    work_dir: Path,
    scratch_dir: Path,
    keep_files: list[str],
) -> Path:
    resolved = candidate_path if candidate_path.is_absolute() else (work_dir / candidate_path)
    if not resolved.exists() and not candidate_path.is_absolute():
        resolved = Path.cwd() / candidate_path
    resolved = resolved.expanduser().resolve()
    if not resolved.exists():
        raise ValueError(f"Candidate path does not exist: {candidate_path}")

    stage_dir = scratch_dir / f"cand-override-{os.getpid()}-{uuid.uuid4().hex[:10]}"
    force_rmtree(stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)
    try:
        if resolved.is_dir():
            overlay_keep_files(resolved, stage_dir, keep_files)
            return stage_dir
        if not resolved.is_file():
            raise ValueError(f"Candidate path must be a regular file or directory: {resolved}")
        if len(keep_files) == 1:
            rel = validate_relative_keep_path(keep_files[0])
            dst = stage_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(resolved.read_bytes())
            return stage_dir
        overlay_keep_files(work_dir, stage_dir, keep_files)
        matches = [
            validate_relative_keep_path(k)
            for k in keep_files
            if validate_relative_keep_path(k).name == resolved.name
        ]
        if len(matches) != 1:
            raise ValueError(
                f"Multi-file submission ({', '.join(keep_files)}) requires a candidate directory "
                f"or a file uniquely matching one keep basename; got {resolved.name!r}"
            )
        dst = stage_dir / matches[0]
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(resolved.read_bytes())
        return stage_dir
    except BaseException:
        force_rmtree(stage_dir)
        raise


def _slot_and_wave(agent_id: str, worker: dict[str, Any]) -> tuple[int, int]:
    ordinal = worker.get("ordinal")
    generation = worker.get("generation")
    if isinstance(ordinal, int) and ordinal >= 1 and isinstance(generation, int) and generation >= 1:
        return ordinal, generation
    match = _SLOT_AGENT_RE.fullmatch(agent_id)
    if match:
        return int(match.group(1)), int(match.group(2))
    return 1, 1


def _read_json_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _finite_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _local_leg_reference(
    host_leg_dir: Path,
    leg_meta: dict[str, Any],
    config: dict[str, Any],
    direction: str,
) -> tuple[float | None, str, str]:
    seed_score = _finite_float(leg_meta.get("seed_score"))
    if seed_score is None:
        seed_score = _finite_float(config.get("incumbent_score", config.get("baseline_score")))
    seed_hash = str(leg_meta.get("seed_hash") or "")
    seed_exact = str(leg_meta.get("seed_exact_digest") or "")

    prev_saved = _read_json_file(host_leg_dir / "best_score.json")
    prev_score = _finite_float(prev_saved.get("score"))
    if prev_score is not None and (seed_score is None or is_better(prev_score, seed_score, direction)):
        return (
            prev_score,
            str(prev_saved.get("keep_hash") or ""),
            str(prev_saved.get("exact_keep_digest") or ""),
        )
    return seed_score, seed_hash, seed_exact


def _relay_local_observations(
    conn: Any,
    store: GestaltStore,
    run_id: str,
    *,
    keep_hash: str,
    exact_keep_digest: str,
    ref_score: float,
    ref_hash: str,
    ref_exact: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], float | None]:
    if not store._table_exists(conn, "relay_evals"):
        all_rows: list[Any] = []
    else:
        cols = store._table_columns(conn, "relay_evals")
        digest_col = "exact_keep_digest" if "exact_keep_digest" in cols else "NULL as exact_keep_digest"
        all_rows = conn.execute(
            f"select score, keep_hash, {digest_col} from relay_evals where run_id=?",
            (run_id,),
        ).fetchall()

    grouped: dict[str, list[dict[str, Any]]] = {}
    for r in all_rows:
        key = str(r[2] or r[1])
        grouped.setdefault(key, []).append({"score": float(r[0]), "code_digest": key})
    sigma = pooled_within_sd(
        [[obs["score"] for obs in deduplicate_observations(items)[0]] for items in grouped.values()]
    )

    cand_obs = [
        {"score": float(r[0]), "code_digest": str(r[2] or r[1])}
        for r in all_rows
        if (exact_keep_digest and r[2] == exact_keep_digest)
        or (not r[2] and r[1] == keep_hash)
    ]

    ref_rows = [
        {"score": float(r[0]), "code_digest": str(r[2] or r[1])}
        for r in all_rows
        if (ref_exact and r[2] == ref_exact)
        or (not ref_exact and ref_hash and r[1] == ref_hash)
    ]
    use_ref_rows = False
    if ref_rows:
        ref_distinct, _ = deduplicate_observations(ref_rows)
        ref_mean = sum(o["score"] for o in ref_distinct) / len(ref_distinct)
        if abs(ref_mean - ref_score) <= max(1e-4, 1e-6 * abs(ref_score)):
            use_ref_rows = True
    inc_obs = (
        ref_rows
        if use_ref_rows
        else [{"score": ref_score, "code_digest": ref_exact or ref_hash or "seed"}]
    )
    return cand_obs, inc_obs, sigma


def _evaluate_local_promotion(
    store: GestaltStore,
    run_id: str,
    *,
    agent_id: str,
    slot_idx: int,
    wave: int,
    keep_hash: str,
    exact_keep_digest: str,
    confirm_results: list[dict[str, Any]],
    direction: str,
    gate_cfg: dict[str, Any],
    ref_score: float,
    ref_hash: str,
    ref_exact: str,
    record_confirm_rows: bool,
    had_snapshot_before: bool,
    snapshot_dir: Path,
    cand_source: Path,
    keep_files: list[str],
    updated_candidate_snapshot: bool,
) -> dict[str, Any]:
    now_ns = time.time_ns()
    fresh_obs: list[dict[str, Any]] = []
    with store.connect(write=True) as conn:
        run = store._run(conn, run_id)
        cfg = json.loads(run.get("config_json") or "{}")
        if record_confirm_rows:
            for idx, item in enumerate(confirm_results):
                sc = float(item["score"])
                eid = f"eval_{uuid.uuid4().hex}"
                conn.execute(
                    "insert into relay_evals("
                    "eval_id,run_id,agent_id,slot_idx,wave,score,keep_hash,exact_keep_digest,"
                    "improved_leg,improved_global,duration_ms,candidate_dir,created_ns"
                    ") values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        eid,
                        run_id,
                        agent_id,
                        int(slot_idx),
                        int(wave),
                        sc,
                        keep_hash,
                        exact_keep_digest,
                        0,
                        0,
                        int(item.get("duration_ms", 0)),
                        None,
                        now_ns + idx + 1,
                    ),
                )
        for item in confirm_results:
            fresh_obs.append(
                {
                    "score": float(item["score"]),
                    "code_digest": str(exact_keep_digest or keep_hash),
                }
            )

        cand_obs, inc_obs, sigma = _relay_local_observations(
            conn,
            store,
            run_id,
            keep_hash=keep_hash,
            exact_keep_digest=exact_keep_digest,
            ref_score=ref_score,
            ref_hash=ref_hash,
            ref_exact=ref_exact,
        )
        decision = evaluate_promotion(
            cand_obs,
            inc_obs,
            direction=direction,
            pooled_sd=sigma,
            prior_spread=float(gate_cfg.get("prior_spread", 0.0)),
            se_floor=float(gate_cfg.get("se_floor", 1e-9)),
            min_se_multiple=float(gate_cfg.get("min_se_multiple", 1.0)),
            require_confirmation=True,
            fresh_obs=fresh_obs if fresh_obs else None,
        )
        promoted_local = decision["status"] == "promote"
        confirmed_mean = float(decision["candidate_mean"])

        if record_confirm_rows and keep_hash != cfg.get("incumbent_hash"):
            inc_raw = cfg.get("incumbent_score", cfg.get("baseline_score"))
            beats_global_mean = inc_raw is not None and is_better(confirmed_mean, float(inc_raw), direction)
            if promoted_local and not beats_global_mean:
                row_exists = (
                    conn.execute(
                        "select 1 from relay_candidates where run_id=? and keep_hash=?",
                        (run_id, keep_hash),
                    ).fetchone()
                    is not None
                )
                if row_exists and (updated_candidate_snapshot or not had_snapshot_before):
                    conn.execute(
                        "update relay_candidates set score=? where run_id=? and keep_hash=?",
                        (confirmed_mean, run_id, keep_hash),
                    )
                    snapshot_dir.mkdir(parents=True, exist_ok=True)
                    overlay_keep_files(cand_source, snapshot_dir, keep_files)
            else:
                if not had_snapshot_before or beats_global_mean:
                    conn.execute(
                        "delete from relay_candidates where run_id=? and keep_hash=?",
                        (run_id, keep_hash),
                    )
                elif updated_candidate_snapshot:
                    conn.execute(
                        "update relay_candidates set score=? where run_id=? and keep_hash=?",
                        (confirmed_mean, run_id, keep_hash),
                    )

        if promoted_local:
            store._event(
                conn,
                run_id,
                agent_id,
                "relay_local_confirmed",
                {
                    "agent_id": agent_id,
                    "score": confirmed_mean,
                    "keep_hash": keep_hash,
                    "exact_keep_digest": exact_keep_digest,
                    "promotion_decision": decision,
                },
            )
        else:
            store._event(
                conn,
                run_id,
                agent_id,
                "relay_local_promotion_rejected",
                {
                    "agent_id": agent_id,
                    "keep_hash": keep_hash,
                    "exact_keep_digest": exact_keep_digest,
                    "promotion_decision": decision,
                },
            )
    return {
        "promoted_local": promoted_local,
        "decision": decision,
        "confirmed_score": confirmed_mean,
    }


def _checkpoint_leg_best(
    host_leg_dir: Path,
    cand_source: Path,
    keep_files: list[str],
    direction: str,
    *,
    score: float,
    keep_hash: str,
    exact_keep_digest: str,
    duration_ms: int,
    elapsed_secs: float | None,
    allow_checkpoint: bool = True,
    promotion_rejected: bool | None = None,
) -> bool:
    checkpoint_dir = host_leg_dir / "best_candidate"
    score_path = host_leg_dir / "best_score.json"
    checkpointed = False
    is_rejected = (not allow_checkpoint) if promotion_rejected is None else bool(promotion_rejected)
    with _file_lock(host_leg_dir / "eval.lock"):
        if allow_checkpoint:
            prev_saved = _read_json_file(score_path)
            prev_score = prev_saved.get("score")
            if prev_score is None or is_better(score, float(prev_score), direction):
                checkpoint_dir.mkdir(parents=True, exist_ok=True)
                overlay_keep_files(cand_source, checkpoint_dir, keep_files)
                _atomic_write_json(
                    score_path,
                    {
                        "score": score,
                        "keep_hash": keep_hash,
                        "exact_keep_digest": exact_keep_digest,
                    },
                )
                checkpointed = True
        event: dict[str, Any] = {
            "score": score,
            "keep_hash": keep_hash,
            "exact_keep_digest": exact_keep_digest,
            "improved": checkpointed,
            "duration_ms": duration_ms,
            "elapsed_secs": round(elapsed_secs, 3) if elapsed_secs is not None else None,
            "ts_ns": time.time_ns(),
        }
        if is_rejected:
            event["promotion_rejected"] = True
        _append_jsonl(host_leg_dir / "eval_events.jsonl", event)
    return checkpointed


def _clear_screening_lead_on_error(
    store: GestaltStore,
    run_id: str,
    relay_dir: Path,
    *,
    keep_hash: str,
    eval_id: str,
    snapshot_dir: Path,
) -> None:
    try:
        with _file_lock(relay_dir / "relay.lock"):
            with store.connect(write=True) as conn:
                run = store._run(conn, run_id)
                cfg = json.loads(run.get("config_json") or "{}")
                lead = cfg.get("screening_lead")
                if isinstance(lead, dict) and (
                    lead.get("eval_id") == eval_id or lead.get("keep_hash") == keep_hash
                ):
                    cfg.pop("screening_lead", None)
                    conn.execute(
                        "update runs set config_json=? where run_id=?",
                        (json.dumps(cfg, sort_keys=True, separators=(",", ":"), ensure_ascii=False), run_id),
                    )
                if not snapshot_dir.is_dir() and store._table_exists(conn, "relay_candidates"):
                    conn.execute(
                        "delete from relay_candidates where run_id=? and keep_hash=?",
                        (run_id, keep_hash),
                    )
        store.refresh_index(run_id)
    except Exception:
        pass


def evaluate_relay_candidate(
    project: str | Path,
    run_id: str,
    agent_id: str,
    *,
    candidate_path: str | Path | None = None,
    state_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Evaluate a worker candidate in a clean host overlay, checkpoint leg best, and promote global breakthroughs."""
    project_path = _resolve_project(project)
    _validate_identifier(run_id, "run_id")
    _validate_identifier(agent_id, "agent_id")

    store, _run, config = _load_relay_run_config(project_path, run_id, state_dir=state_dir)
    worker = store.worker(run_id, agent_id)
    slot_idx, wave = _slot_and_wave(agent_id, worker)

    keep_files = list(config["keep_files"])
    eval_cmd = str(config["eval_cmd"])
    direction = str(config["direction"])
    timeout_seconds = int(config.get("eval_timeout_seconds", 300))
    diversity_top_m = int(config.get("diversity_top_m", 2))

    relay_dir = Path(config.get("relay_dir") or _relay_root(project_path, run_id))
    base_dir = Path(config.get("base_dir") or (relay_dir / "base"))
    best_dir = Path(config.get("best_dir") or (relay_dir / "best"))
    work_dir = relay_dir / "legs" / agent_id / "work"
    host_leg_dir = relay_dir / "host-legs" / agent_id
    verify_scratch = host_leg_dir / "verify_tmp"
    host_leg_dir.mkdir(parents=True, exist_ok=True)
    verify_scratch.mkdir(parents=True, exist_ok=True)

    temp_frozen_dir: Path | None = None
    try:
        if candidate_path is not None:
            temp_frozen_dir = _stage_candidate_override(
                Path(candidate_path),
                work_dir,
                verify_scratch,
                keep_files,
            )
        else:
            if not work_dir.is_dir():
                raise ValueError(f"Worker sandbox does not exist for {agent_id}: {work_dir}")
            frozen_dir = verify_scratch / f"cand-frozen-{os.getpid()}-{uuid.uuid4().hex[:10]}"
            force_rmtree(frozen_dir)
            frozen_dir.mkdir(parents=True, exist_ok=True)
            temp_frozen_dir = frozen_dir
            overlay_keep_files(work_dir, frozen_dir, keep_files)
        cand_source = temp_frozen_dir

        eval_res = evaluate_clean_overlay(
            base_dir,
            cand_source,
            keep_files,
            eval_cmd,
            verify_scratch,
            timeout_seconds,
        )
        score = float(eval_res["score"])
        keep_hash = str(eval_res["keep_hash"])
        exact_keep_digest = str(eval_res["exact_keep_digest"])
        duration_ms = int(eval_res["duration_ms"])

        checkpoint_dir = host_leg_dir / "best_candidate"
        leg_meta = _read_json_file(host_leg_dir / "leg_meta.json")
        started_ns = leg_meta.get("started_ns")
        elapsed_secs = (
            max(0.0, (time.time_ns() - int(started_ns)) / 1_000_000_000.0)
            if isinstance(started_ns, int) and started_ns > 0
            else None
        )

        gate_cfg = config.get("promotion_gate")
        swarm_mode = str(config.get("swarm_mode", "greedy"))
        island_mode = swarm_mode in {"isolated", "selective"}
        local_ref_score, local_ref_hash, local_ref_exact = (
            _local_leg_reference(host_leg_dir, leg_meta, config, direction)
            if (gate_cfg and island_mode)
            else (None, "", "")
        )
        beats_local = bool(
            gate_cfg
            and island_mode
            and local_ref_score is not None
            and is_better(score, local_ref_score, direction)
        )
        snapshot_dir = relay_dir / "candidates" / keep_hash
        checkpointed_leg_best = False
        promotion_decision: dict[str, Any] | None = None
        local_promotion_decision: dict[str, Any] | None = None

        if not gate_cfg:
            checkpointed_leg_best = _checkpoint_leg_best(
                host_leg_dir,
                cand_source,
                keep_files,
                direction,
                score=score,
                keep_hash=keep_hash,
                exact_keep_digest=exact_keep_digest,
                duration_ms=duration_ms,
                elapsed_secs=elapsed_secs,
                allow_checkpoint=True,
            )

        with _file_lock(relay_dir / "relay.lock"):
            had_snapshot_before = snapshot_dir.is_dir()
            rec = store.record_relay_eval(
                run_id,
                agent_id=agent_id,
                slot_idx=slot_idx,
                wave=wave,
                score=score,
                keep_hash=keep_hash,
                exact_keep_digest=exact_keep_digest,
                duration_ms=duration_ms,
                candidate_dir=str(checkpoint_dir) if checkpointed_leg_best else None,
                snapshot_dir=str(snapshot_dir),
                direction=direction,
                diversity_top_m=diversity_top_m,
                defer_promotion=bool(gate_cfg),
            )
            needs_local_confirm = bool(beats_local and not rec.get("deferred_promotion"))
            if needs_local_confirm:
                with store.connect(write=True) as conn:
                    store._event(
                        conn,
                        run_id,
                        agent_id,
                        "relay_local_screening",
                        {
                            "eval_id": rec["eval_id"],
                            "agent_id": agent_id,
                            "score": score,
                            "keep_hash": keep_hash,
                            "exact_keep_digest": exact_keep_digest,
                        },
                    )
            pruned_set = set(rec.get("pruned_snapshot_dirs") or [])
            if not (gate_cfg and (rec.get("deferred_promotion") or needs_local_confirm)):
                if rec.get("updated_candidate_snapshot") or (
                    not snapshot_dir.is_dir() and str(snapshot_dir) not in pruned_set
                ):
                    snapshot_dir.mkdir(parents=True, exist_ok=True)
                    overlay_keep_files(cand_source, snapshot_dir, keep_files)
            if rec["improved_global"]:
                best_dir.mkdir(parents=True, exist_ok=True)
                overlay_keep_files(cand_source, best_dir, keep_files)

            protected_dirs = {
                base_dir.resolve(),
                best_dir.resolve(),
            }
            if str(snapshot_dir) not in pruned_set:
                protected_dirs.add(snapshot_dir.resolve())
            for old_dir_str in rec.get("pruned_snapshot_dirs") or []:
                old_dir = Path(old_dir_str).expanduser().resolve()
                if old_dir not in protected_dirs and old_dir.is_relative_to((relay_dir / "candidates").resolve()):
                    force_rmtree(old_dir)

        if gate_cfg:
            if not rec.get("deferred_promotion"):
                if not island_mode:
                    checkpointed_leg_best = _checkpoint_leg_best(
                        host_leg_dir,
                        cand_source,
                        keep_files,
                        direction,
                        score=score,
                        keep_hash=keep_hash,
                        exact_keep_digest=exact_keep_digest,
                        duration_ms=duration_ms,
                        elapsed_secs=elapsed_secs,
                        allow_checkpoint=True,
                    )
                elif not needs_local_confirm:
                    _checkpoint_leg_best(
                        host_leg_dir,
                        cand_source,
                        keep_files,
                        direction,
                        score=score,
                        keep_hash=keep_hash,
                        exact_keep_digest=exact_keep_digest,
                        duration_ms=duration_ms,
                        elapsed_secs=elapsed_secs,
                        allow_checkpoint=False,
                        promotion_rejected=False,
                    )
                    rec["improved_leg"] = False
                else:
                    local_confirm_results: list[dict[str, Any]] = []
                    try:
                        with store.connect() as conn:
                            cand_obs_pre, inc_obs_pre, _ = _relay_local_observations(
                                conn,
                                store,
                                run_id,
                                keep_hash=keep_hash,
                                exact_keep_digest=exact_keep_digest,
                                ref_score=float(local_ref_score),
                                ref_hash=local_ref_hash,
                                ref_exact=local_ref_exact,
                            )
                        pair_det = (
                            deduplicate_observations(cand_obs_pre)[1]
                            and deduplicate_observations(inc_obs_pre)[1]
                        )
                        if not pair_det:
                            for _ in range(int(gate_cfg.get("confirm_runs", 2))):
                                local_confirm_results.append(
                                    evaluate_clean_overlay(
                                        base_dir,
                                        cand_source,
                                        keep_files,
                                        eval_cmd,
                                        verify_scratch,
                                        timeout_seconds,
                                    )
                                )
                        with _file_lock(relay_dir / "relay.lock"):
                            local_res = _evaluate_local_promotion(
                                store,
                                run_id,
                                agent_id=agent_id,
                                slot_idx=slot_idx,
                                wave=wave,
                                keep_hash=keep_hash,
                                exact_keep_digest=exact_keep_digest,
                                confirm_results=local_confirm_results,
                                direction=direction,
                                gate_cfg=gate_cfg,
                                ref_score=float(local_ref_score),
                                ref_hash=local_ref_hash,
                                ref_exact=local_ref_exact,
                                record_confirm_rows=True,
                                had_snapshot_before=had_snapshot_before,
                                snapshot_dir=snapshot_dir,
                                cand_source=cand_source,
                                keep_files=keep_files,
                                updated_candidate_snapshot=bool(rec.get("updated_candidate_snapshot")),
                            )
                    except BaseException:
                        _clear_screening_lead_on_error(
                            store,
                            run_id,
                            relay_dir,
                            keep_hash=keep_hash,
                            eval_id=str(rec["eval_id"]),
                            snapshot_dir=snapshot_dir,
                        )
                        raise
                    local_promotion_decision = local_res["decision"]
                    local_confirmed_score = float(local_res["confirmed_score"])
                    if local_res["promoted_local"]:
                        checkpointed_leg_best = _checkpoint_leg_best(
                            host_leg_dir,
                            cand_source,
                            keep_files,
                            direction,
                            score=local_confirmed_score,
                            keep_hash=keep_hash,
                            exact_keep_digest=exact_keep_digest,
                            duration_ms=duration_ms,
                            elapsed_secs=elapsed_secs,
                            allow_checkpoint=True,
                        )
                        rec["score"] = local_confirmed_score
                        rec["improved_leg"] = checkpointed_leg_best
                    else:
                        _checkpoint_leg_best(
                            host_leg_dir,
                            cand_source,
                            keep_files,
                            direction,
                            score=local_confirmed_score,
                            keep_hash=keep_hash,
                            exact_keep_digest=exact_keep_digest,
                            duration_ms=duration_ms,
                            elapsed_secs=elapsed_secs,
                            allow_checkpoint=False,
                            promotion_rejected=True,
                        )
                        rec["improved_leg"] = False
            else:
                confirm_results: list[dict[str, Any]] = []
                try:
                    if not store.relay_pair_deterministic(run_id, keep_hash, exact_keep_digest):
                        for _ in range(int(gate_cfg.get("confirm_runs", 2))):
                            confirm_results.append(
                                evaluate_clean_overlay(
                                    base_dir,
                                    cand_source,
                                    keep_files,
                                    eval_cmd,
                                    verify_scratch,
                                    timeout_seconds,
                                )
                            )
                    with _file_lock(relay_dir / "relay.lock"):
                        confirmed = store.confirm_relay_promotion(
                            run_id,
                            agent_id=agent_id,
                            slot_idx=slot_idx,
                            wave=wave,
                            keep_hash=keep_hash,
                            exact_keep_digest=exact_keep_digest,
                            confirm_results=confirm_results,
                            snapshot_dir=str(snapshot_dir),
                            direction=direction,
                        )
                        if confirmed["promoted"]:
                            snapshot_dir.mkdir(parents=True, exist_ok=True)
                            overlay_keep_files(cand_source, snapshot_dir, keep_files)
                            best_dir.mkdir(parents=True, exist_ok=True)
                            overlay_keep_files(cand_source, best_dir, keep_files)
                except BaseException:
                    _clear_screening_lead_on_error(
                        store,
                        run_id,
                        relay_dir,
                        keep_hash=keep_hash,
                        eval_id=str(rec["eval_id"]),
                        snapshot_dir=snapshot_dir,
                    )
                    raise
                promotion_decision = confirmed["decision"]
                confirmed_score = float(promotion_decision.get("candidate_mean", score))
                rec["improved_global"] = bool(confirmed["promoted"])
                rec["incumbent_score"] = confirmed["incumbent_score"]
                rec["incumbent_hash"] = confirmed["incumbent_hash"]
                rec["incumbent_agent_id"] = confirmed["incumbent_agent_id"]
                if confirmed["promoted"]:
                    checkpointed_leg_best = _checkpoint_leg_best(
                        host_leg_dir,
                        cand_source,
                        keep_files,
                        direction,
                        score=confirmed_score,
                        keep_hash=keep_hash,
                        exact_keep_digest=exact_keep_digest,
                        duration_ms=duration_ms,
                        elapsed_secs=elapsed_secs,
                        allow_checkpoint=True,
                    )
                    rec["score"] = confirmed_score
                    rec["improved_leg"] = checkpointed_leg_best
                elif island_mode and local_ref_score is not None:
                    extra_local_results: list[dict[str, Any]] = []
                    if not confirm_results:
                        with store.connect() as conn:
                            cand_obs_pre, inc_obs_pre, _ = _relay_local_observations(
                                conn,
                                store,
                                run_id,
                                keep_hash=keep_hash,
                                exact_keep_digest=exact_keep_digest,
                                ref_score=float(local_ref_score),
                                ref_hash=local_ref_hash,
                                ref_exact=local_ref_exact,
                            )
                        pair_det = (
                            deduplicate_observations(cand_obs_pre)[1]
                            and deduplicate_observations(inc_obs_pre)[1]
                        )
                        if not pair_det:
                            for _ in range(int(gate_cfg.get("confirm_runs", 2))):
                                extra_local_results.append(
                                    evaluate_clean_overlay(
                                        base_dir,
                                        cand_source,
                                        keep_files,
                                        eval_cmd,
                                        verify_scratch,
                                        timeout_seconds,
                                    )
                                )
                    eff_local_confirm = extra_local_results if extra_local_results else confirm_results
                    with _file_lock(relay_dir / "relay.lock"):
                        local_res = _evaluate_local_promotion(
                            store,
                            run_id,
                            agent_id=agent_id,
                            slot_idx=slot_idx,
                            wave=wave,
                            keep_hash=keep_hash,
                            exact_keep_digest=exact_keep_digest,
                            confirm_results=eff_local_confirm,
                            direction=direction,
                            gate_cfg=gate_cfg,
                            ref_score=float(local_ref_score),
                            ref_hash=local_ref_hash,
                            ref_exact=local_ref_exact,
                            record_confirm_rows=bool(extra_local_results),
                            had_snapshot_before=had_snapshot_before,
                            snapshot_dir=snapshot_dir,
                            cand_source=cand_source,
                            keep_files=keep_files,
                            updated_candidate_snapshot=False,
                        )
                    local_promotion_decision = local_res["decision"]
                    local_confirmed_score = float(local_res["confirmed_score"])
                    if local_res["promoted_local"]:
                        checkpointed_leg_best = _checkpoint_leg_best(
                            host_leg_dir,
                            cand_source,
                            keep_files,
                            direction,
                            score=local_confirmed_score,
                            keep_hash=keep_hash,
                            exact_keep_digest=exact_keep_digest,
                            duration_ms=duration_ms,
                            elapsed_secs=elapsed_secs,
                            allow_checkpoint=True,
                        )
                        rec["score"] = local_confirmed_score
                        rec["improved_leg"] = checkpointed_leg_best
                    else:
                        _checkpoint_leg_best(
                            host_leg_dir,
                            cand_source,
                            keep_files,
                            direction,
                            score=local_confirmed_score,
                            keep_hash=keep_hash,
                            exact_keep_digest=exact_keep_digest,
                            duration_ms=duration_ms,
                            elapsed_secs=elapsed_secs,
                            allow_checkpoint=False,
                            promotion_rejected=True,
                        )
                        rec["improved_leg"] = False
                else:
                    _checkpoint_leg_best(
                        host_leg_dir,
                        cand_source,
                        keep_files,
                        direction,
                        score=confirmed_score,
                        keep_hash=keep_hash,
                        exact_keep_digest=exact_keep_digest,
                        duration_ms=duration_ms,
                        elapsed_secs=elapsed_secs,
                        allow_checkpoint=False,
                        promotion_rejected=True,
                    )
                    rec["improved_leg"] = False

        store.refresh_index(run_id)
        out = {
            "ok": True,
            "eval_id": rec["eval_id"],
            "score": rec["score"],
            "keep_hash": rec["keep_hash"],
            "exact_keep_digest": exact_keep_digest,
            "improved_leg": rec["improved_leg"],
            "improved_global": rec["improved_global"],
            "incumbent_score": rec["incumbent_score"],
            "incumbent_hash": rec["incumbent_hash"],
            "incumbent_agent_id": rec["incumbent_agent_id"],
            "duration_ms": duration_ms,
            "output_tail": eval_res["output_tail"],
        }
        if promotion_decision is not None:
            out["screening_lead"] = not rec["improved_global"]
            out["promotion_decision"] = promotion_decision
        if local_promotion_decision is not None:
            out["local_promotion_decision"] = local_promotion_decision
        return out
    finally:
        if temp_frozen_dir is not None:
            force_rmtree(temp_frozen_dir)


def _query_leg_eval_stats(
    store: GestaltStore,
    run_id: str,
    agent_id: str,
    direction: str,
    *,
    seed_hash: str | None = None,
    seed_exact_digest: str | None = None,
) -> tuple[float | None, int, bool, set[str], set[str], int]:
    gate_active = False
    event_rows: list[Any] = []
    with store.connect() as conn:
        cols = store._table_columns(conn, "relay_evals")
        eval_id_sel = "eval_id" if "eval_id" in cols else "NULL"
        exact_sel = "exact_keep_digest" if "exact_keep_digest" in cols else "NULL"
        rows = conn.execute(
            f"select {eval_id_sel}, score, improved_global, keep_hash, {exact_sel} "
            "from relay_evals where run_id=? and agent_id=?",
            (run_id, agent_id),
        ).fetchall()
        if rows and store._table_exists(conn, "runs"):
            run_row = conn.execute("select config_json from runs where run_id=?", (run_id,)).fetchone()
            if run_row is not None:
                try:
                    cfg = json.loads(run_row[0] or "{}")
                    gate_active = bool(isinstance(cfg, dict) and cfg.get("promotion_gate"))
                except ValueError:
                    gate_active = False
        if gate_active and store._table_exists(conn, "events"):
            event_rows = conn.execute(
                "select kind, payload_json from events where run_id=? and actor=? "
                "and kind in ("
                "'relay_screening_lead','relay_promotion_rejected','relay_incumbent',"
                "'relay_local_screening','relay_local_promotion_rejected','relay_local_confirmed'"
                ") order by sequence asc",
                (run_id, agent_id),
            ).fetchall()
    if not rows:
        return None, 0, False, set(), set(), 0

    any_global = any(int(r[2]) == 1 for r in rows)
    legacy_hashes = {str(r[3]) for r in rows if not r[4]}
    exact_digests = {str(r[4]) for r in rows if r[4]}
    non_baseline = 0
    for r in rows:
        row_kh = str(r[3])
        row_exact = str(r[4]) if r[4] else None
        if row_exact is not None and seed_exact_digest is not None:
            if row_exact != str(seed_exact_digest):
                non_baseline += 1
        elif seed_hash is not None:
            if row_kh != str(seed_hash):
                non_baseline += 1
        else:
            non_baseline += 1

    if not gate_active:
        scores = [float(r[1]) for r in rows]
        best: float | None = min(scores) if direction == "minimize" else max(scores)
        return best, len(rows), any_global, legacy_hashes, exact_digests, non_baseline

    key_by_eval_id: dict[str, str] = {}
    scores_by_key: dict[str, list[float]] = {}
    promoted_keys: set[str] = set()
    keys_by_hash: dict[str, set[str]] = {}
    for r in rows:
        eid = str(r[0]) if r[0] else ""
        sc = float(r[1])
        kh = str(r[3])
        ck = str(r[4] or kh)
        if eid:
            key_by_eval_id[eid] = ck
        scores_by_key.setdefault(ck, []).append(sc)
        keys_by_hash.setdefault(kh, set()).add(ck)
        if int(r[2]) == 1:
            promoted_keys.add(ck)

    screened_keys: set[str] = set()
    promoted_score_by_hash: dict[str, float] = {}
    local_confirmed_score_by_key: dict[str, float] = {}
    for kind, raw_payload in event_rows:
        try:
            payload = json.loads(raw_payload or "{}")
        except ValueError:
            continue
        if not isinstance(payload, dict):
            continue
        ev_id = str(payload.get("eval_id") or "")
        ev_hash = str(payload.get("keep_hash") or "")
        ev_exact = str(payload.get("exact_keep_digest") or "")

        def _event_keys(*, require_unique_hash: bool = False) -> set[str]:
            if ev_exact and ev_exact in scores_by_key:
                return {ev_exact}
            if ev_id and ev_id in key_by_eval_id:
                return {key_by_eval_id[ev_id]}
            if ev_hash in keys_by_hash and (not require_unique_hash or len(keys_by_hash[ev_hash]) == 1):
                return set(keys_by_hash[ev_hash])
            return set()

        if kind in ("relay_screening_lead", "relay_local_screening"):
            screened_keys.update(_event_keys(require_unique_hash=False))
        elif kind in ("relay_promotion_rejected", "relay_local_promotion_rejected"):
            screened_keys.update(_event_keys(require_unique_hash=True))
        elif kind == "relay_incumbent" and ev_hash:
            sc_val = _finite_float(payload.get("score"))
            if sc_val is not None:
                promoted_score_by_hash[ev_hash] = sc_val
        elif kind == "relay_local_confirmed":
            sc_val = _finite_float(payload.get("score"))
            if sc_val is not None:
                for ck in _event_keys(require_unique_hash=True):
                    local_confirmed_score_by_key[ck] = sc_val

    hash_by_key: dict[str, str] = {str(r[4] or r[3]): str(r[3]) for r in rows}
    eligible_scores: list[float] = []
    for ck, cand_scores in scores_by_key.items():
        if ck in promoted_keys:
            kh = hash_by_key.get(ck, "")
            eligible_scores.append(
                promoted_score_by_hash.get(kh, sum(cand_scores) / len(cand_scores))
            )
        elif ck in local_confirmed_score_by_key:
            eligible_scores.append(local_confirmed_score_by_key[ck])
        elif ck in screened_keys:
            continue
        else:
            eligible_scores.append(sum(cand_scores) / len(cand_scores))

    best = (
        (min(eligible_scores) if direction == "minimize" else max(eligible_scores))
        if eligible_scores
        else None
    )
    return best, len(rows), any_global, legacy_hashes, exact_digests, non_baseline


def harvest_and_cleanup_relay_leg(
    project: str | Path,
    run_id: str,
    agent_id: str,
    *,
    seed_hash: str | None = None,
    starting_score: float | None = None,
    stop_reason: str = "completed",
    metadata_patch: dict[str, Any] | None = None,
    state_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Verify any unverified final edits, record leg completion, and wipe `legs/<agent_id>` completely."""
    project_path = _resolve_project(project)
    _validate_identifier(run_id, "run_id")
    _validate_identifier(agent_id, "agent_id")

    store, _run, config = _load_relay_run_config(project_path, run_id, state_dir=state_dir)
    keep_files = list(config["keep_files"])
    direction = str(config["direction"])
    relay_dir = Path(config.get("relay_dir") or _relay_root(project_path, run_id))
    leg_root = relay_dir / "legs" / agent_id
    work_dir = leg_root / "work"
    home_root = leg_root / "home"
    host_leg_dir = relay_dir / "host-legs" / agent_id
    checkpoint_dir = host_leg_dir / "best_candidate"

    leg_meta = _read_json_file(host_leg_dir / "leg_meta.json")
    eff_seed_hash = seed_hash or leg_meta.get("seed_hash")
    eff_seed_exact = leg_meta.get("seed_exact_digest")
    eff_starting = (
        float(starting_score)
        if starting_score is not None
        else float(
            leg_meta.get("seed_score")
            if leg_meta.get("seed_score") is not None
            else config.get("baseline_score", 0.0)
        )
    )

    harvest_eval_error: str | None = None
    try:
        (
            _best_pre,
            _cnt_pre,
            _imp_pre,
            recorded_legacy_hashes,
            recorded_exact_digests,
            _nb_pre,
        ) = _query_leg_eval_stats(
            store,
            run_id,
            agent_id,
            direction,
            seed_hash=eff_seed_hash,
            seed_exact_digest=eff_seed_exact,
        )

        def _try_eval_unrecorded(
            cand_dir: Path,
            *,
            skip_exact: set[str],
            skip_legacy_hashes: set[str],
            check_seed_fallback: bool = False,
        ) -> tuple[str | None, str | None]:
            nonlocal harvest_eval_error
            if not cand_dir.is_dir():
                return None, None
            try:
                cand_hash = hash_keep_files(cand_dir, keep_files)
                cand_exact = hash_keep_files_exact(cand_dir, keep_files)
            except (OSError, ValueError):
                return None, None
            already_seen = (cand_exact in skip_exact) or (cand_hash in skip_legacy_hashes)
            if not already_seen and check_seed_fallback and eff_seed_exact is None and eff_seed_hash:
                already_seen = cand_hash == eff_seed_hash
            if not already_seen:
                try:
                    evaluate_relay_candidate(
                        project_path,
                        run_id,
                        agent_id,
                        candidate_path=cand_dir,
                        state_dir=state_dir,
                    )
                    recorded_exact_digests.add(cand_exact)
                except (OSError, ValueError, RuntimeError) as exc:
                    harvest_eval_error = str(exc)[:300]
            return cand_hash, cand_exact

        _cp_hash, cp_exact = _try_eval_unrecorded(
            checkpoint_dir,
            skip_exact=recorded_exact_digests,
            skip_legacy_hashes=recorded_legacy_hashes,
        )
        work_skip_exact = set(recorded_exact_digests)
        if eff_seed_exact:
            work_skip_exact.add(str(eff_seed_exact))
        if cp_exact:
            work_skip_exact.add(cp_exact)
        _try_eval_unrecorded(
            work_dir,
            skip_exact=work_skip_exact,
            skip_legacy_hashes=recorded_legacy_hashes,
            check_seed_fallback=True,
        )

        (
            leg_best_score,
            leg_eval_count,
            leg_improved_global,
            _lh,
            _ed,
            leg_non_baseline_eval_count,
        ) = _query_leg_eval_stats(
            store,
            run_id,
            agent_id,
            direction,
            seed_hash=eff_seed_hash,
            seed_exact_digest=eff_seed_exact,
        )
        best_saved = _read_json_file(host_leg_dir / "best_score.json")
        leg_best_hash = best_saved.get("keep_hash")
        leg_best_exact_digest = best_saved.get("exact_keep_digest")

        patch = {
            **(metadata_patch or {}),
            "leg_best_score": leg_best_score,
            "leg_eval_count": leg_eval_count,
            "non_baseline_eval_count": leg_non_baseline_eval_count,
        }
        if harvest_eval_error is not None:
            patch["harvest_eval_error"] = harvest_eval_error

        completion = store.record_relay_leg_complete(
            run_id,
            agent_id=agent_id,
            improved_global=leg_improved_global,
            starting_score=eff_starting,
            stop_reason=stop_reason,
            metadata_patch=patch,
        )
    finally:
        cleanup_isolated_home(home_root)
        force_rmtree(leg_root)
        force_rmtree(host_leg_dir / "verify_tmp")
        force_rmtree(host_leg_dir / "seed_snapshot")

    return {
        "ok": True,
        "agent_id": agent_id,
        "stop_reason": stop_reason,
        "leg_best_score": leg_best_score,
        "leg_best_hash": leg_best_hash,
        "leg_best_exact_digest": leg_best_exact_digest,
        "leg_eval_count": leg_eval_count,
        "non_baseline_eval_count": leg_non_baseline_eval_count,
        "improved_global": leg_improved_global,
        "incumbent_score": completion["incumbent_score"],
        "pool_consecutive_stalls": completion["pool_consecutive_stalls"],
        "wiped_leg_dir": not leg_root.exists(),
    }


def relay_progress_summary(
    project: str | Path,
    run_id: str,
    *,
    state_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Read-only relay progress summary backed by SQLite."""
    project_path = _resolve_project(project)
    _validate_identifier(run_id, "run_id")
    store = _make_store(project_path, state_dir=state_dir)
    return store.relay_summary(run_id)
