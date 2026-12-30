"""Local locked Git rolling integration engine for Gestalt-Work hard mode."""
from __future__ import annotations

import fcntl
import importlib
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
import time
import uuid


_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$")
_SAFE_GIT_FLAGS = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false")
_STRIPPED_GIT_ENV = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_SUPER_PREFIX",
)
_BASE_REF = "refs/gestalt/base"
_VERIFY_OUTPUT_TAIL_CHARS = 4000
_VERIFY_KILL_GRACE_SECONDS = 2.0
_RECENT_COMMIT_LIMIT = 20
_UNTRACKED_AGENT_NOISE = (".claude", ".agents", ".nanocode", ".nanoclimb")


def _validate_identifier(value: str, label: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER_RE.fullmatch(value):
        raise ValueError(f"{label} must match [A-Za-z0-9_][A-Za-z0-9_-]{{0,63}}")
    return value


def _resolve_project(project: str | Path) -> Path:
    path = Path(project).expanduser().resolve()
    if not path.is_dir():
        raise ValueError(f"Project directory does not exist: {project}")
    return path


def _clean_env(*, git_ceiling: Path | None = None) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key not in _STRIPPED_GIT_ENV}
    env["GIT_TERMINAL_PROMPT"] = "0"
    if git_ceiling is not None:
        env["GIT_CEILING_DIRECTORIES"] = str(git_ceiling)
    return env


def _git(
    args: list[str] | tuple[str, ...],
    *,
    cwd: Path | None = None,
    check: bool = True,
    timeout: int = 120,
    binary: bool = False,
) -> subprocess.CompletedProcess:
    cmd = ["git", *_SAFE_GIT_FLAGS]
    if cwd is not None:
        cmd.extend(["-c", f"safe.directory={cwd}", "-C", str(cwd)])
    cmd.extend(args)
    return subprocess.run(
        cmd,
        check=check,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=not binary,
        errors=None if binary else "replace",
        timeout=timeout,
        env=_clean_env(),
    )


def _branch_name(run_id: str) -> str:
    return f"gestalt/{run_id}"


def _work_root(project_path: Path) -> Path:
    return project_path / ".work" / "gestalt-work"


def _run_dir(project_path: Path, run_id: str) -> Path:
    _validate_identifier(run_id, "run_id")
    work_root = _work_root(project_path)
    candidate = work_root / run_id
    if not candidate.resolve().is_relative_to(work_root.resolve()):
        raise ValueError("Invalid run_id path")
    return candidate


def _integration_repo_path(project_path: Path, run_id: str) -> Path:
    return _run_dir(project_path, run_id) / "integration.git"


def _worktree_path(project_path: Path, run_id: str, agent_id: str) -> Path:
    _validate_identifier(agent_id, "agent_id")
    worktrees_root = _run_dir(project_path, run_id) / "worktrees"
    candidate = worktrees_root / agent_id
    if not candidate.resolve().is_relative_to(worktrees_root.resolve()):
        raise ValueError("Invalid agent_id path")
    return candidate


def _resolve_head_commit(repo_path: Path) -> str | None:
    try:
        inside = _git(["rev-parse", "--is-inside-work-tree"], cwd=repo_path, check=False)
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            return None
        head = _git(["rev-parse", "--verify", "--quiet", "HEAD^{commit}"], cwd=repo_path, check=False)
        if head.returncode != 0:
            return None
        sha = head.stdout.strip()
        return sha or None
    except (OSError, subprocess.SubprocessError):
        return None


def _resolve_ref_commit(repo_path: Path, ref: str) -> str | None:
    try:
        proc = _git(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], cwd=repo_path, check=False)
        if proc.returncode != 0:
            return None
        sha = proc.stdout.strip()
        return sha or None
    except (OSError, subprocess.SubprocessError):
        return None


def _is_initialized_integration_repo(integration_repo: Path, branch: str) -> bool:
    if not integration_repo.is_dir() or integration_repo.is_symlink():
        return False
    bare = _git(["rev-parse", "--is-bare-repository"], cwd=integration_repo, check=False)
    if bare.returncode != 0 or bare.stdout.strip() != "true":
        return False
    return _resolve_ref_commit(integration_repo, f"refs/heads/{branch}") is not None


def _state_db_path(project_path: Path) -> Path:
    delphi_home = Path(os.environ.get("DELPHI_HOME", project_path / ".kvasir" / "delphi")).resolve()
    return delphi_home / "gestalt-work" / "state.sqlite3"


def _origin_url(repo_path: Path) -> str | None:
    proc = _git(["remote", "get-url", "origin"], cwd=repo_path, check=False)
    url = proc.stdout.strip() if proc.returncode == 0 else ""
    return url or None


def _origin_matches(repo_path: Path, integration_repo: Path) -> bool:
    url = _origin_url(repo_path)
    if not url:
        return False
    try:
        return Path(url).expanduser().resolve() == integration_repo.resolve()
    except OSError:
        return False


def _configure_worktree_identity(repo_dir: Path, agent_id: str) -> None:
    _git(["config", "--local", "user.name", agent_id], cwd=repo_dir)
    _git(["config", "--local", "user.email", f"{agent_id}@gestalt.local"], cwd=repo_dir)
    _git(["config", "--local", "commit.gpgsign", "false"], cwd=repo_dir)


def _strip_untracked_agent_noise(repo_dir: Path) -> None:
    """Remove untracked agent state dirs/files without touching tracked repository files."""
    present = [
        name
        for name in _UNTRACKED_AGENT_NOISE
        if (repo_dir / name).exists() or (repo_dir / name).is_symlink()
    ]
    if not present:
        return
    _git(["clean", "-ffdx", "--", *present], cwd=repo_dir, check=False)


def _format_git_error(exc: subprocess.CalledProcessError) -> str:
    detail = (exc.stderr or exc.stdout or "").strip()
    if isinstance(detail, bytes):
        detail = detail.decode("utf-8", errors="replace").strip()
    return detail[-400:] if detail else f"git exited with code {exc.returncode}"


def is_git_repo(project: str | Path) -> bool:
    """Return True iff project is inside a valid git work tree with a resolvable HEAD commit."""
    try:
        project_path = Path(project).expanduser().resolve()
    except OSError:
        return False
    if not project_path.is_dir():
        return False
    return _resolve_head_commit(project_path) is not None


def _load_force_rmtree():
    try:
        return importlib.import_module("kvasir_agent.services.clean_overlay").force_rmtree
    except ModuleNotFoundError:
        pass
    key = "_kvasir_clean_overlay"
    cached = sys.modules.get(key)
    if cached is not None:
        return cached.force_rmtree
    path = Path(__file__).resolve().parents[2] / "kvasir_agent" / "services" / "clean_overlay.py"
    spec = importlib.util.spec_from_file_location(key, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load clean_overlay.py from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(key, None)
        raise
    return mod.force_rmtree


_rmtree = _load_force_rmtree()


def _read_repo_verify_cmd(integration_repo: Path) -> str | None:
    proc = _git(["config", "--local", "--get", "gestalt.verifyCmd"], cwd=integration_repo, check=False)
    if proc.returncode == 1:
        return None
    if proc.returncode != 0:
        raise RuntimeError(f"Failed to read gestalt.verifyCmd from {integration_repo}: {proc.stderr.strip()[:300]}")
    cmd = proc.stdout.strip()
    return cmd or None


def init_integration_repo(
    project: str | Path,
    run_id: str,
    *,
    verify_cmd: str | None = None,
) -> dict:
    """Create or reuse <project>/.work/gestalt-work/<run_id>/integration.git seeded from HEAD."""
    _validate_identifier(run_id, "run_id")
    project_path = _resolve_project(project)
    head_commit = _resolve_head_commit(project_path)
    if not head_commit:
        raise ValueError(f"Project is not a valid git repository with a resolvable HEAD commit: {project_path}")

    clean_verify = verify_cmd.strip() if isinstance(verify_cmd, str) and verify_cmd.strip() else None
    branch = _branch_name(run_id)
    branch_ref = f"refs/heads/{branch}"
    integration_repo = _integration_repo_path(project_path, run_id)

    if _is_initialized_integration_repo(integration_repo, branch):
        existing_verify = _read_repo_verify_cmd(integration_repo)
        if clean_verify is not None:
            if existing_verify is None:
                _git(["config", "--local", "--", "gestalt.verifyCmd", clean_verify], cwd=integration_repo)
            elif existing_verify != clean_verify:
                raise ValueError("Integration repository already has a different gestalt.verifyCmd")
        base_commit = _resolve_ref_commit(integration_repo, _BASE_REF) or _resolve_ref_commit(integration_repo, branch_ref)
        return {
            "integration_repo": str(integration_repo),
            "integration_branch": branch,
            "base_commit": base_commit,
        }

    if integration_repo.exists() or integration_repo.is_symlink():
        raise ValueError(f"Integration repository path exists in an invalid state: {integration_repo}")

    integration_repo.parent.mkdir(parents=True, exist_ok=True)
    try:
        _git(["init", "--bare", "--", str(integration_repo)])
        _git(["config", "receive.denyNonFastForwards", "true"], cwd=integration_repo)
        _git(["config", "receive.denyDeletes", "true"], cwd=integration_repo)
        if clean_verify is not None:
            _git(["config", "--local", "--", "gestalt.verifyCmd", clean_verify], cwd=integration_repo)
        # Push by raw path and commit SHA so project's working tree, index, branches and remotes stay untouched.
        _git(
            ["push", "--no-verify", "--", str(integration_repo), f"{head_commit}:{branch_ref}"],
            cwd=project_path,
        )
        _git(["symbolic-ref", "HEAD", branch_ref], cwd=integration_repo)
        _git(["update-ref", _BASE_REF, head_commit], cwd=integration_repo)
    except subprocess.CalledProcessError as exc:
        _safe_rmtree(integration_repo)
        raise RuntimeError(f"Failed to initialize integration repository: {_format_git_error(exc)}") from exc
    except BaseException:
        _safe_rmtree(integration_repo)
        raise

    return {
        "integration_repo": str(integration_repo),
        "integration_branch": branch,
        "base_commit": head_commit,
    }


def create_worktree(project: str | Path, run_id: str, agent_id: str) -> dict:
    """Clone an isolated worker repo from integration.git on branch gestalt/<run_id>."""
    _validate_identifier(run_id, "run_id")
    _validate_identifier(agent_id, "agent_id")
    project_path = _resolve_project(project)
    branch = _branch_name(run_id)
    integration_repo = _integration_repo_path(project_path, run_id)

    if not _is_initialized_integration_repo(integration_repo, branch):
        raise ValueError(f"Integration repository is not initialized for run {run_id}")

    worktree_dir = _worktree_path(project_path, run_id, agent_id)
    if worktree_dir.is_symlink():
        raise ValueError(f"Worktree path must not be a symlink: {worktree_dir}")

    if worktree_dir.exists():
        branch_proc = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=worktree_dir, check=False)
        head = _resolve_head_commit(worktree_dir)
        if _origin_matches(worktree_dir, integration_repo) and branch_proc.returncode == 0 and branch_proc.stdout.strip() == branch and head:
            _configure_worktree_identity(worktree_dir, agent_id)
            _strip_untracked_agent_noise(worktree_dir)
            return {"repo_dir": str(worktree_dir), "branch": branch, "head": head}
        raise ValueError(f"Worktree directory already exists: {worktree_dir}")

    worktree_dir.parent.mkdir(parents=True, exist_ok=True)
    try:
        _git(["clone", "--branch", branch, "--", str(integration_repo), str(worktree_dir)])
        _configure_worktree_identity(worktree_dir, agent_id)
        _strip_untracked_agent_noise(worktree_dir)
        head = _resolve_head_commit(worktree_dir)
        if not head:
            raise RuntimeError("Cloned worktree has no resolvable HEAD commit")
    except subprocess.CalledProcessError as exc:
        _safe_rmtree(worktree_dir)
        raise RuntimeError(f"Failed to create worktree: {_format_git_error(exc)}") from exc
    except BaseException:
        _safe_rmtree(worktree_dir)
        raise

    return {"repo_dir": str(worktree_dir), "branch": branch, "head": head}


def _safe_rmtree(path: Path) -> None:
    try:
        _rmtree(path)
    except OSError:
        pass


def cleanup_worktree(project: str | Path, run_id: str, agent_id: str) -> dict:
    """Archive any unmerged commits or uncommitted tracked/staged diff and remove the worker's isolated clone."""
    _validate_identifier(run_id, "run_id")
    _validate_identifier(agent_id, "agent_id")
    project_path = _resolve_project(project)
    worktrees_root = _run_dir(project_path, run_id) / "worktrees"
    worktree_dir = worktrees_root / agent_id

    if worktree_dir.is_symlink():
        worktree_dir.unlink()
        return {"archived_patch": None, "removed": True}

    resolved_worktree = worktree_dir.resolve()
    if resolved_worktree == project_path or not resolved_worktree.is_relative_to(worktrees_root.resolve()):
        raise ValueError(f"Refusing to clean path outside worktrees directory: {worktree_dir}")

    if not worktree_dir.exists():
        return {"archived_patch": None, "removed": False}

    archived_patch: str | None = None
    try:
        head = _resolve_head_commit(worktree_dir)
        if head:
            diff_base = "HEAD"
            remote_ref = f"refs/remotes/origin/{_branch_name(run_id)}"
            remote_head = _resolve_ref_commit(worktree_dir, remote_ref)
            if remote_head:
                mb_proc = _git(["merge-base", head, remote_head], cwd=worktree_dir, check=False)
                merge_base = mb_proc.stdout.strip() if mb_proc.returncode == 0 else ""
                if merge_base and merge_base != head:
                    diff_base = merge_base
            diff_proc = _git(["diff", "--binary", diff_base], cwd=worktree_dir, check=False, binary=True)
            patch = diff_proc.stdout if diff_proc.returncode == 0 else b""
        else:
            staged = _git(["diff", "--binary", "--cached"], cwd=worktree_dir, check=False, binary=True)
            unstaged = _git(["diff", "--binary"], cwd=worktree_dir, check=False, binary=True)
            patch = (staged.stdout if staged.returncode == 0 else b"") + (
                unstaged.stdout if unstaged.returncode == 0 else b""
            )
    except (OSError, subprocess.SubprocessError):
        patch = b""

    if patch and patch.strip():
        archive_path = _run_dir(project_path, run_id) / "archives" / f"{agent_id}.patch"
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = archive_path.with_name(f"{archive_path.name}.{uuid.uuid4().hex}.tmp")
        try:
            temp_path.write_bytes(patch)
            temp_path.replace(archive_path)
        finally:
            temp_path.unlink(missing_ok=True)
        archived_patch = str(archive_path)

    _rmtree(worktree_dir)
    return {"archived_patch": archived_patch, "removed": True}


def _reap_process_group(proc: subprocess.Popen[bytes]) -> bytes:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        out, _ = proc.communicate(timeout=_VERIFY_KILL_GRACE_SECONDS)
        return out or b""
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
            out, _ = proc.communicate(timeout=_VERIFY_KILL_GRACE_SECONDS)
            return out or b""
        except subprocess.TimeoutExpired as exc:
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
            return exc.output if isinstance(exc.output, bytes) else b""


def _run_verify_cmd(repo_path: Path, verify_cmd: str, timeout: int) -> dict | None:
    # Ceiling at repo_path.parent lets git inside repo_path and its subdirs resolve
    # repo_path/.git while blocking discovery from ascending into the parent project's .git.
    verify_env = _clean_env(git_ceiling=repo_path.resolve().parent)
    try:
        proc = subprocess.Popen(
            ["bash", "-lc", verify_cmd],
            cwd=str(repo_path),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=verify_env,
            start_new_session=True,
        )
    except OSError as exc:
        return {
            "ok": False,
            "verify_failed": True,
            "returncode": 127,
            "output": str(exc),
            "error": f"Failed to execute verification command: {exc}",
        }

    try:
        out_bytes, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        out_bytes = _reap_process_group(proc)
        tail = out_bytes.decode("utf-8", errors="replace")[-_VERIFY_OUTPUT_TAIL_CHARS:].strip()
        return {
            "ok": False,
            "verify_failed": True,
            "returncode": 124,
            "timed_out": True,
            "output": tail,
            "error": f"Verification command timed out after {timeout}s",
        }
    except BaseException:
        _reap_process_group(proc)
        raise

    if proc.returncode != 0:
        tail = (out_bytes or b"").decode("utf-8", errors="replace")[-_VERIFY_OUTPUT_TAIL_CHARS:].strip()
        return {
            "ok": False,
            "verify_failed": True,
            "returncode": proc.returncode,
            "output": tail,
            "error": f"Verification command failed with exit code {proc.returncode}",
        }
    return None


def _probe_rebase_contention(repo_path: Path, local_head: str, remote_head: str) -> dict:
    """Read-only post-lock probe capturing overlapping and conflicting files before worker rebase erases them."""
    try:
        base_proc = _git(["merge-base", local_head, remote_head], cwd=repo_path, check=False)
        merge_base = base_proc.stdout.strip() if base_proc.returncode == 0 else ""
        if not merge_base:
            return {"overlapping_files": [], "conflicting_files": [], "probe_mode": "unavailable"}
        local_diff = _git(
            ["-c", "core.quotePath=false", "diff", "--no-renames", "--name-only", f"{merge_base}..{local_head}"],
            cwd=repo_path,
            check=False,
        )
        remote_diff = _git(
            ["-c", "core.quotePath=false", "diff", "--no-renames", "--name-only", f"{merge_base}..{remote_head}"],
            cwd=repo_path,
            check=False,
        )
        if local_diff.returncode != 0 or remote_diff.returncode != 0:
            return {"overlapping_files": [], "conflicting_files": [], "merge_base": merge_base, "probe_mode": "unavailable"}
        local_files = {line.strip() for line in local_diff.stdout.splitlines() if line.strip()}
        remote_files = {line.strip() for line in remote_diff.stdout.splitlines() if line.strip()}
        overlapping = sorted(local_files & remote_files)[:50]
        if not overlapping:
            return {"overlapping_files": [], "conflicting_files": [], "merge_base": merge_base, "probe_mode": "diff_disjoint"}
        mt_proc = _git(
            ["-c", "core.quotePath=false", "merge-tree", "--write-tree", "--name-only", local_head, remote_head],
            cwd=repo_path,
            check=False,
        )
        if mt_proc.returncode == 0:
            return {"overlapping_files": overlapping, "conflicting_files": [], "merge_base": merge_base, "probe_mode": "merge_tree_3way"}
        if mt_proc.returncode == 1:
            conflicting: list[str] = []
            for line in mt_proc.stdout.splitlines()[1:]:
                if not line.strip():
                    break
                conflicting.append(line.strip())
            return {
                "overlapping_files": overlapping,
                "conflicting_files": sorted(set(conflicting))[:50],
                "merge_base": merge_base,
                "probe_mode": "merge_tree_3way",
            }
        return {"overlapping_files": overlapping, "conflicting_files": list(overlapping), "merge_base": merge_base, "probe_mode": "diff_overlap_fallback"}
    except (OSError, subprocess.SubprocessError):
        return {"overlapping_files": [], "conflicting_files": [], "probe_mode": "unavailable"}


def _in_progress_git_operation(repo_path: Path) -> str | None:
    git_dir_proc = _git(["rev-parse", "--absolute-git-dir"], cwd=repo_path, check=False)
    if git_dir_proc.returncode != 0:
        return None
    git_dir = Path(git_dir_proc.stdout.strip())
    for marker, label in (
        ("rebase-merge", "rebase"),
        ("rebase-apply", "rebase"),
        ("MERGE_HEAD", "merge"),
        ("CHERRY_PICK_HEAD", "cherry-pick"),
        ("REVERT_HEAD", "revert"),
    ):
        if (git_dir / marker).exists():
            return label
    return None


def _log_git_event(
    project_path: Path,
    run_id: str,
    agent_id: str,
    kind: str,
    payload_dict: dict,
) -> None:
    db_path = _state_db_path(project_path)
    if not db_path.is_file():
        return
    payload = json.dumps(
        payload_dict,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    conn = None
    try:
        conn = sqlite3.connect(db_path.as_uri() + "?mode=rw", uri=True, timeout=10)
        conn.execute("begin immediate")
        row = conn.execute(
            "select 1 from runs where run_id=? and project=? and status='active'",
            (run_id, str(project_path)),
        ).fetchone()
        if row is not None:
            conn.execute(
                "insert into events(run_id,actor,kind,payload_json,created_ns) values(?,?,?,?,?)",
                (run_id, agent_id, kind, payload, time.time_ns()),
            )
            conn.commit()
        else:
            conn.rollback()
    except (sqlite3.Error, OSError):
        if conn is not None:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
    finally:
        if conn is not None:
            conn.close()


def _read_db_run_status(project_path: Path, run_id: str) -> str | None:
    db_path = _state_db_path(project_path)
    if not db_path.exists() and not db_path.is_symlink():
        return None
    conn = None
    try:
        conn = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=5)
        row = conn.execute(
            "select status from runs where run_id=? and project=?",
            (run_id, str(project_path)),
        ).fetchone()
        if not row:
            return None
        status = row[0]
        if not isinstance(status, str):
            raise ValueError(f"Corrupt run status for {run_id}")
        return status
    finally:
        if conn is not None:
            conn.close()


def _finished_run_error(project_path: Path, run_id: str) -> dict | None:
    status = _read_db_run_status(project_path, run_id)
    if status is not None and status != "active":
        return {
            "ok": False,
            "run_finished": True,
            "error": f"Run {run_id} is finished (status={status}); refusing to merge.",
        }
    return None


def _read_db_verify_cmd(project_path: Path, run_id: str) -> str | None:
    db_path = _state_db_path(project_path)
    if not db_path.exists() and not db_path.is_symlink():
        return None
    conn = None
    try:
        conn = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=5)
        row = conn.execute(
            "select config_json from runs where run_id=? and project=?",
            (run_id, str(project_path)),
        ).fetchone()
        if not row or not row[0]:
            return None
        config = json.loads(row[0])
        if not isinstance(config, dict):
            raise ValueError(f"Corrupt run config_json for {run_id}")
        cmd = config.get("verify_cmd")
        if cmd is None:
            return None
        if not isinstance(cmd, str):
            raise ValueError(f"Corrupt verify_cmd for {run_id}")
        return cmd.strip() or None
    finally:
        if conn is not None:
            conn.close()


def read_run_verify_cmd(project: str | Path, run_id: str) -> str | None:
    """Authoritative lookup of verify_cmd from integration.git config and SQLite run state."""
    _validate_identifier(run_id, "run_id")
    project_path = _resolve_project(project)
    branch = _branch_name(run_id)
    integration_repo = _integration_repo_path(project_path, run_id)
    repo_cmd = (
        _read_repo_verify_cmd(integration_repo)
        if _is_initialized_integration_repo(integration_repo, branch)
        else None
    )
    db_cmd = _read_db_verify_cmd(project_path, run_id)
    if repo_cmd is not None and db_cmd is not None and repo_cmd != db_cmd:
        raise ValueError(
            f"Conflicting verify_cmd between integration.git and state.sqlite3 for run {run_id}"
        )
    return repo_cmd if repo_cmd is not None else db_cmd


def locked_merge(
    project: str | Path,
    run_id: str,
    agent_id: str,
    repo_dir: str | Path,
    *,
    task_id: str | None = None,
    verify_cmd: str | None = None,
    verify_timeout: int = 300,
) -> dict:
    """Verify, lock, fast-forward check, and push worker commits to integration.git."""
    _validate_identifier(run_id, "run_id")
    _validate_identifier(agent_id, "agent_id")
    if not isinstance(verify_timeout, int) or isinstance(verify_timeout, bool) or verify_timeout <= 0:
        raise ValueError("verify_timeout must be a positive integer")
    project_path = _resolve_project(project)
    branch = _branch_name(run_id)
    branch_ref = f"refs/heads/{branch}"
    remote_ref = f"refs/remotes/origin/{branch}"
    integration_repo = _integration_repo_path(project_path, run_id)

    if not _is_initialized_integration_repo(integration_repo, branch):
        raise ValueError(f"Integration repository is not initialized for run {run_id}")

    finished_err = _finished_run_error(project_path, run_id)
    if finished_err is not None:
        return finished_err

    stored_verify_cmd = read_run_verify_cmd(project_path, run_id)
    if verify_cmd is not None and not isinstance(verify_cmd, str):
        raise ValueError("verify_cmd must be a string")
    caller_verify_cmd = verify_cmd.strip() if isinstance(verify_cmd, str) else None
    if stored_verify_cmd is not None:
        if verify_cmd is not None and caller_verify_cmd != stored_verify_cmd:
            raise ValueError("Cannot override run's configured verify_cmd")
        effective_verify: str | None = stored_verify_cmd
    else:
        effective_verify = caller_verify_cmd or None

    repo_path = Path(repo_dir).expanduser().resolve()
    if not repo_path.is_dir():
        return {"ok": False, "error": f"Repository directory does not exist: {repo_dir}"}
    if repo_path == project_path:
        return {"ok": False, "error": "Refusing to merge directly from the project main workspace"}

    local_head = _resolve_head_commit(repo_path)
    if not local_head:
        return {"ok": False, "error": f"Repository directory is not a valid git checkout with HEAD: {repo_path}"}

    origin_url = _origin_url(repo_path)
    if not origin_url:
        return {"ok": False, "error": "Worker repository has no origin remote configured"}
    if not _origin_matches(repo_path, integration_repo):
        return {
            "ok": False,
            "error": f"Worker repository origin ({origin_url}) does not match {integration_repo}",
        }

    in_progress = _in_progress_git_operation(repo_path)
    if in_progress:
        return {
            "ok": False,
            "needs_commit": True,
            "error": f"Unfinished git {in_progress} in progress; resolve or abort it before merging.",
        }

    status_proc = _git(["status", "--porcelain"], cwd=repo_path, check=False)
    if status_proc.returncode != 0:
        return {"ok": False, "error": f"Failed to inspect working tree status: {status_proc.stderr.strip()[:300]}"}
    if status_proc.stdout.strip():
        dirty_lines = [line.rstrip() for line in status_proc.stdout.splitlines() if line.strip()]
        return {
            "ok": False,
            "needs_commit": True,
            "error": "Working tree has uncommitted changes; commit or clean them before merging.",
            "hint": "Run: git status, then `git add ... && git commit -m '...'`, then call merge again.",
            "dirty_files": dirty_lines[:20],
        }

    fetch_args = ["fetch", "--no-tags", "origin", f"+{branch_ref}:{remote_ref}"]
    rebase_hint = (
        f"Run: git fetch origin && git rebase origin/{branch}, "
        "resolve conflicts, re-run tests, then call merge again."
    )

    def _handle_needs_rebase(target_remote_head: str) -> dict:
        probe = _probe_rebase_contention(repo_path, local_head, target_remote_head)
        _log_git_event(
            project_path,
            run_id,
            agent_id,
            "merge_needs_rebase",
            {
                "agent_id": agent_id,
                "branch": branch,
                "local_head": local_head,
                "remote_head": target_remote_head,
                "task_id": task_id,
                **probe,
            },
        )
        return {
            "ok": False,
            "needs_rebase": True,
            "remote_head": target_remote_head,
            "overlapping_files": probe.get("overlapping_files", []),
            "conflicting_files": probe.get("conflicting_files", []),
            "hint": rebase_hint,
        }

    fetch_init = _git(fetch_args, cwd=repo_path, check=False)
    if fetch_init.returncode != 0:
        return {"ok": False, "error": f"Failed to fetch integration branch: {fetch_init.stderr.strip()[:300]}"}
    pre_lock_remote_head = _resolve_ref_commit(repo_path, remote_ref)
    if pre_lock_remote_head is None:
        return {"ok": False, "error": f"Remote tracking ref {remote_ref} could not be resolved"}

    ahead_proc = _git(["rev-list", "--count", f"{pre_lock_remote_head}..{local_head}"], cwd=repo_path, check=False)
    if ahead_proc.returncode != 0:
        return {"ok": False, "error": f"Failed to count commits ahead: {ahead_proc.stderr.strip()[:300]}"}
    if int(ahead_proc.stdout.strip() or "0") == 0:
        return {
            "ok": False,
            "nothing_to_merge": True,
            "error": f"No commits ahead of origin/{branch}.",
        }

    pre_ancestor_proc = _git(["merge-base", "--is-ancestor", pre_lock_remote_head, local_head], cwd=repo_path, check=False)
    if pre_ancestor_proc.returncode != 0:
        return _handle_needs_rebase(pre_lock_remote_head)

    def _log_verify_failed(failed_res: dict) -> dict:
        _log_git_event(
            project_path,
            run_id,
            agent_id,
            "verify_failed",
            {
                "agent_id": agent_id,
                "branch": branch,
                "returncode": failed_res.get("returncode"),
                "timed_out": bool(failed_res.get("timed_out")),
                "task_id": task_id,
            },
        )
        return failed_res

    if effective_verify is not None:
        failed = _run_verify_cmd(repo_path, effective_verify, verify_timeout)
        if failed is not None:
            return _log_verify_failed(failed)

    # Keep merge.lock intact across lock/unlock cycles so concurrent callers share one inode.
    lock_path = integration_repo / "merge.lock"
    needs_rebase_remote: str | None = None
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            finished_err = _finished_run_error(project_path, run_id)
            if finished_err is not None:
                return finished_err

            current_head = _resolve_head_commit(repo_path)
            if current_head != local_head:
                return {
                    "ok": False,
                    "error": "Repository HEAD changed during verification; re-run merge.",
                }

            fetch_proc = _git(fetch_args, cwd=repo_path, check=False)
            if fetch_proc.returncode != 0:
                return {"ok": False, "error": f"Failed to fetch latest {branch}: {fetch_proc.stderr.strip()[:300]}"}

            remote_head = _resolve_ref_commit(repo_path, remote_ref)
            if not remote_head:
                return {"ok": False, "error": f"Failed to resolve latest {remote_ref}"}

            ancestor_proc = _git(["merge-base", "--is-ancestor", remote_head, local_head], cwd=repo_path, check=False)
            if ancestor_proc.returncode != 0:
                needs_rebase_remote = remote_head
            elif local_head == remote_head:
                return {
                    "ok": False,
                    "nothing_to_merge": True,
                    "error": f"No commits ahead of origin/{branch}.",
                }
            else:
                push_proc = _git(["push", "--no-verify", "origin", f"{local_head}:{branch_ref}"], cwd=repo_path, check=False)
                if push_proc.returncode != 0:
                    return {
                        "ok": False,
                        "error": f"Fast-forward push to {branch} failed: {push_proc.stderr.strip()[:300]}",
                        "hint": rebase_hint,
                    }
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    if needs_rebase_remote is not None:
        return _handle_needs_rebase(needs_rebase_remote)

    _log_git_event(
        project_path,
        run_id,
        agent_id,
        "code_merged",
        {"agent_id": agent_id, "branch": branch, "commit": local_head, "task_id": task_id},
    )
    return {
        "ok": True,
        "commit": local_head,
        "branch": branch,
        "agent_id": agent_id,
        "task_id": task_id,
    }


def git_progress_summary(project: str | Path, run_id: str) -> dict:
    """Return read-only progress metrics for <project>/.work/gestalt-work/<run_id>/integration.git."""
    _validate_identifier(run_id, "run_id")
    project_path = _resolve_project(project)
    branch = _branch_name(run_id)
    branch_ref = f"refs/heads/{branch}"
    integration_repo = _integration_repo_path(project_path, run_id)

    if not _is_initialized_integration_repo(integration_repo, branch):
        raise ValueError(f"Integration repository is not initialized for run {run_id}")

    head_commit = _resolve_ref_commit(integration_repo, branch_ref)
    if not head_commit:
        raise ValueError(f"Integration branch {branch} has no resolvable commit")

    base_commit = _resolve_ref_commit(integration_repo, _BASE_REF)
    if not base_commit:
        project_head = _resolve_head_commit(project_path)
        if project_head:
            anc = _git(["merge-base", "--is-ancestor", project_head, head_commit], cwd=integration_repo, check=False)
            if anc.returncode == 0:
                base_commit = project_head
    if not base_commit:
        roots = _git(["rev-list", "--max-parents=0", head_commit], cwd=integration_repo, check=False)
        root_lines = [line.strip() for line in roots.stdout.splitlines() if line.strip()] if roots.returncode == 0 else []
        base_commit = root_lines[0] if root_lines else head_commit

    if base_commit == head_commit:
        commit_count = 0
        recent_commits: list[dict] = []
        diff_stat = ""
    else:
        rev_range = f"{base_commit}..{head_commit}"
        count_proc = _git(["rev-list", "--count", rev_range], cwd=integration_repo)
        commit_count = int(count_proc.stdout.strip() or "0")

        log_proc = _git(
            [
                "log",
                f"-n{_RECENT_COMMIT_LIMIT}",
                "--format=%H%x1f%h%x1f%an%x1f%aI%x1f%s%x1e",
                rev_range,
            ],
            cwd=integration_repo,
        )
        recent_commits = []
        for record in log_proc.stdout.split("\x1e"):
            record = record.strip()
            if not record:
                continue
            parts = record.split("\x1f")
            if len(parts) == 5:
                recent_commits.append(
                    {
                        "commit": parts[0],
                        "short": parts[1],
                        "author": parts[2],
                        "timestamp": parts[3],
                        "subject": parts[4],
                    }
                )

        diff_proc = _git(["diff", "--stat", rev_range], cwd=integration_repo)
        diff_stat = diff_proc.stdout.strip()

    return {
        "base_commit": base_commit,
        "head_commit": head_commit,
        "commit_count": commit_count,
        "recent_commits": recent_commits,
        "diff_stat": diff_stat,
        "integration_branch": branch,
        "integration_repo": str(integration_repo),
    }
