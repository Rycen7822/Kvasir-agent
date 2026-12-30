"""Stdlib-only clean overlay staging, keep-file hashing, and safe cleanup utilities."""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any

EXCLUDED_NAMES: frozenset[str] = frozenset({
    ".git", "Kvasir-agent", ".kvasir", ".work",
    ".nanoclimb", ".nanoclimb_drain", ".nc-climb", ".nc-research",
    ".claude", ".nanocode", ".agents", "nohup.out", "runner.exit", "results.tsv",
})

_MAX_TAR_ENTRIES = 200_000


def validate_relative_keep_path(raw: str) -> Path:
    """Validate relative keep path: non-empty, no '..', no absolute, not inside EXCLUDED_NAMES."""
    if not isinstance(raw, str) or not raw or not raw.strip():
        raise ValueError("Keep path must be a non-empty relative path.")
    if "\x00" in raw or "\\" in raw:
        raise ValueError(f"Keep path contains invalid characters: {raw!r}")
    if raw.startswith("/") or raw.endswith("/"):
        raise ValueError(f"Keep path must be a relative file path: {raw!r}")
    if ".." in raw.split("/"):
        raise ValueError(f"Keep path must not contain '..': {raw!r}")
    rel = Path(raw)
    if rel.is_absolute() or rel.drive or rel.root:
        raise ValueError(f"Keep path must be relative: {raw!r}")
    parts = rel.parts
    if not parts or ".." in parts or parts == (".",):
        raise ValueError(f"Keep path must name a relative file: {raw!r}")
    for part in parts:
        if part in EXCLUDED_NAMES:
            raise ValueError(f"Keep path enters excluded namespace {part!r}: {raw!r}")
    return Path(*parts)


def force_rmtree(path: Path) -> None:
    """Make read-only entries owner-writable and remove tree/file safely if it exists."""
    target = Path(path)
    if not target.exists() and not target.is_symlink():
        return
    if target.is_symlink():
        target.unlink(missing_ok=True)
        return
    if not target.is_dir():
        try:
            os.chmod(target, stat.S_IMODE(target.stat().st_mode) | 0o200)
        except OSError:
            pass
        target.unlink(missing_ok=True)
        return

    def _make_writable(p: Path, is_dir: bool) -> None:
        try:
            if p.is_symlink():
                return
            mode = stat.S_IMODE(p.lstat().st_mode)
            needed = 0o700 if is_dir else 0o200
            if (mode & needed) != needed:
                os.chmod(p, mode | needed)
        except OSError:
            pass

    _make_writable(target, True)
    for dirpath, dirnames, filenames in os.walk(target, topdown=True, followlinks=False):
        dp = Path(dirpath)
        _make_writable(dp, True)
        for dname in dirnames:
            _make_writable(dp / dname, True)
        for fname in filenames:
            _make_writable(dp / fname, False)

    def _retry(func: Any, fpath: str, _exc: Any) -> None:
        p = Path(fpath)
        _make_writable(p.parent, True)
        _make_writable(p, p.is_dir() and not p.is_symlink())
        try:
            func(fpath)
        except FileNotFoundError:
            pass

    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(target, onexc=_retry)
        else:
            shutil.rmtree(target, onerror=_retry)
    except FileNotFoundError:
        pass


def copy_clean_tree(
    src: Path,
    dst: Path,
    *,
    extra_excludes: set[str] | None = None,
    max_depth: int = 64,
    max_entries: int = 200_000,
) -> None:
    """Recursively copy src -> dst excluding EXCLUDED_NAMES and symlinks escaping src."""
    src_root = Path(src).resolve()
    if not src_root.is_dir():
        raise ValueError(f"Source directory does not exist: {src}")
    dst_root = Path(dst)
    dst_root.mkdir(parents=True, exist_ok=True)
    os.chmod(dst_root, stat.S_IMODE(dst_root.stat().st_mode) | 0o700)
    dst_resolved = dst_root.resolve()
    if dst_resolved == src_root:
        raise ValueError("Destination directory must differ from source directory.")

    excludes = EXCLUDED_NAMES | (set(extra_excludes) if extra_excludes else set())
    entries = 0

    def _walk(cur_src: Path, cur_dst: Path, depth: int) -> None:
        nonlocal entries
        if depth > max_depth:
            raise ValueError(f"Directory depth exceeded max_depth={max_depth}.")
        with os.scandir(cur_src) as it:
            for entry in it:
                name = entry.name
                if name in excludes:
                    continue
                entries += 1
                if entries > max_entries:
                    raise ValueError(f"Entry count exceeded max_entries={max_entries}.")
                src_entry = cur_src / name
                dst_entry = cur_dst / name

                if entry.is_symlink():
                    try:
                        resolved = src_entry.resolve()
                    except (OSError, RuntimeError):
                        continue
                    if not resolved.is_relative_to(src_root):
                        continue
                    rel_parts = resolved.relative_to(src_root).parts
                    if any(part in excludes for part in rel_parts):
                        continue
                    rel_link = os.path.relpath(resolved, cur_src)
                    if dst_entry.is_symlink() or dst_entry.exists():
                        force_rmtree(dst_entry)
                    os.symlink(rel_link, dst_entry)
                    continue

                if entry.is_dir(follow_symlinks=False):
                    if src_entry.resolve() == dst_resolved:
                        continue
                    dst_entry.mkdir(exist_ok=True)
                    _walk(src_entry, dst_entry, depth + 1)
                    st = entry.stat(follow_symlinks=False)
                    os.chmod(dst_entry, stat.S_IMODE(st.st_mode) | 0o700)
                    continue

                if entry.is_file(follow_symlinks=False):
                    if dst_entry.is_symlink():
                        dst_entry.unlink()
                    shutil.copyfile(src_entry, dst_entry)
                    st = entry.stat(follow_symlinks=False)
                    os.chmod(dst_entry, stat.S_IMODE(st.st_mode) | 0o200)

    _walk(src_root, dst_resolved, 0)


def _git_env() -> dict[str, str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    env.pop("GIT_INDEX_FILE", None)
    return env


def _extract_git_archive(
    repo_root: Path,
    commit: str,
    dst_root: Path,
    excludes: frozenset[str] | set[str],
    env: dict[str, str],
) -> None:
    dst_root.mkdir(parents=True, exist_ok=True)
    os.chmod(dst_root, stat.S_IMODE(dst_root.stat().st_mode) | 0o700)
    dst_resolved = dst_root.resolve()

    with tempfile.TemporaryFile() as stderr_file:
        proc = subprocess.Popen(
            ["git", "-C", str(repo_root), "archive", "--format=tar", commit],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=stderr_file,
            env=env,
        )
        assert proc.stdout is not None
        entries = 0
        try:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as tf:
                for member in tf:
                    entries += 1
                    if entries > _MAX_TAR_ENTRIES:
                        raise ValueError(f"Archive entry count exceeded {_MAX_TAR_ENTRIES}.")
                    raw_name = member.name
                    while raw_name.startswith("./"):
                        raw_name = raw_name[2:]
                    if not raw_name or raw_name in {".", "/"}:
                        continue
                    if raw_name.startswith("/") or "\\" in raw_name or "\x00" in raw_name:
                        continue
                    parts = Path(raw_name).parts
                    if not parts or ".." in parts or any(part in excludes for part in parts):
                        continue

                    cur = dst_resolved
                    unsafe_parent = False
                    for part in parts[:-1]:
                        cur = cur / part
                        if cur.is_symlink():
                            unsafe_parent = True
                            break
                    if unsafe_parent:
                        continue

                    target = dst_resolved / Path(*parts)

                    if member.isdir():
                        if target.is_symlink():
                            target.unlink()
                        target.mkdir(parents=True, exist_ok=True)
                        os.chmod(target, (member.mode & 0o777) | 0o700)
                    elif member.isfile():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        if target.is_symlink():
                            target.unlink()
                        src_stream = tf.extractfile(member)
                        if src_stream is None:
                            continue
                        with src_stream, target.open("wb") as out_stream:
                            shutil.copyfileobj(src_stream, out_stream)
                        os.chmod(target, (member.mode & 0o777) | 0o200)
                    elif member.issym():
                        linkname = member.linkname
                        if not linkname or os.path.isabs(linkname) or "\\" in linkname or "\x00" in linkname:
                            continue
                        norm_target = Path(os.path.normpath(os.path.join(str(target.parent), linkname)))
                        if not norm_target.is_relative_to(dst_resolved):
                            continue
                        if any(part in excludes for part in norm_target.relative_to(dst_resolved).parts):
                            continue
                        target.parent.mkdir(parents=True, exist_ok=True)
                        if target.is_symlink() or target.exists():
                            force_rmtree(target)
                        os.symlink(linkname, target)
                    elif member.islnk():
                        linkname = member.linkname
                        while linkname.startswith("./"):
                            linkname = linkname[2:]
                        if not linkname or linkname.startswith("/") or "\\" in linkname or "\x00" in linkname:
                            continue
                        link_parts = Path(linkname).parts
                        if not link_parts or ".." in link_parts or any(part in excludes for part in link_parts):
                            continue
                        link_cur = dst_resolved
                        bad_link = False
                        for part in link_parts:
                            link_cur = link_cur / part
                            if link_cur.is_symlink():
                                bad_link = True
                                break
                        if bad_link or not link_cur.is_file():
                            continue
                        target.parent.mkdir(parents=True, exist_ok=True)
                        if target.is_symlink():
                            target.unlink()
                        shutil.copyfile(link_cur, target)
                        os.chmod(target, stat.S_IMODE(link_cur.stat().st_mode) | 0o200)
        except Exception:
            proc.kill()
            proc.wait()
            raise
        finally:
            proc.stdout.close()
        rc = proc.wait()
        if rc != 0:
            stderr_file.seek(0)
            err = stderr_file.read(512).decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"git archive failed (exit {rc}): {err}")

    while True:
        to_unlink: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(dst_resolved, topdown=True, followlinks=False):
            dp = Path(dirpath)
            for name in (*dirnames, *filenames):
                p = dp / name
                if not p.is_symlink():
                    continue
                try:
                    resolved = p.resolve()
                    bad = (
                        not resolved.is_relative_to(dst_resolved)
                        or any(part in excludes for part in resolved.relative_to(dst_resolved).parts)
                    )
                except (OSError, RuntimeError):
                    bad = True
                if bad:
                    to_unlink.append(p)
        if not to_unlink:
            break
        for p in to_unlink:
            p.unlink(missing_ok=True)


def stage_base_snapshot(
    repo_root: Path,
    dst: Path,
    *,
    base_ref: str | None = None,
    extra_excludes: set[str] | None = None,
) -> dict[str, Any]:
    """Create a clean base checkout at dst.

    If repo_root is a git repo and (base_ref or HEAD) resolves, extract via `git archive`
    and strip EXCLUDED_NAMES; otherwise fall back to copy_clean_tree.
    Returns {"method": "git_archive"|"clean_copy", "resolved_ref": str|None}.
    """
    src_root = Path(repo_root).resolve()
    if not src_root.is_dir():
        raise ValueError(f"Repository root is not a directory: {repo_root}")
    dst_path = Path(dst)
    if (dst_path.exists() or dst_path.is_symlink()) and dst_path.resolve() == src_root:
        raise ValueError("Snapshot destination must differ from repo_root.")
    if base_ref is not None:
        if (not isinstance(base_ref, str) or not base_ref.strip() or base_ref.startswith("-")
                or any(ch.isspace() for ch in base_ref) or "\x00" in base_ref):
            raise ValueError(f"Invalid base_ref: {base_ref!r}")

    excludes = EXCLUDED_NAMES | (set(extra_excludes) if extra_excludes else set())
    env = _git_env()

    resolved_commit: str | None = None
    use_git = False
    try:
        top_proc = subprocess.run(
            ["git", "-C", str(src_root), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=15, env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        if base_ref is not None:
            raise ValueError(f"Failed to inspect git repository for base_ref {base_ref!r}.") from exc
        top_proc = None

    if top_proc is not None and top_proc.returncode == 0:
        toplevel = Path(top_proc.stdout.strip()).resolve()
        if src_root.is_relative_to(toplevel):
            ref_target = base_ref if base_ref is not None else "HEAD"
            rev_proc = subprocess.run(
                ["git", "-C", str(src_root), "rev-parse", "--verify", "--quiet", f"{ref_target}^{{commit}}"],
                capture_output=True, text=True, timeout=15, env=env,
            )
            if rev_proc.returncode == 0 and rev_proc.stdout.strip():
                candidate_commit = rev_proc.stdout.strip()
                if src_root == toplevel:
                    resolved_commit = candidate_commit
                    use_git = True
                else:
                    rel_sub = src_root.relative_to(toplevel).as_posix()
                    tree_proc = subprocess.run(
                        ["git", "-C", str(toplevel), "cat-file", "-t", f"{candidate_commit}:{rel_sub}"],
                        capture_output=True, text=True, timeout=15, env=env,
                    )
                    if tree_proc.returncode == 0 and tree_proc.stdout.strip() == "tree":
                        resolved_commit = candidate_commit
                        use_git = True
                    elif base_ref is not None:
                        raise ValueError(f"Subdirectory {rel_sub!r} is not tracked at base_ref {base_ref!r}.")
            elif base_ref is not None:
                raise ValueError(f"Git base_ref {base_ref!r} did not resolve to a commit.")
        elif base_ref is not None:
            raise ValueError(f"Git base_ref {base_ref!r} cannot be resolved outside work tree.")
    elif base_ref is not None:
        raise ValueError(f"Git base_ref {base_ref!r} requested for non-git directory.")

    if dst_path.exists() or dst_path.is_symlink():
        force_rmtree(dst_path)

    if use_git and resolved_commit is not None:
        try:
            _extract_git_archive(src_root, resolved_commit, dst_path, excludes, env)
        except Exception:
            force_rmtree(dst_path)
            raise
        return {"method": "git_archive", "resolved_ref": resolved_commit}

    try:
        copy_clean_tree(src_root, dst_path, extra_excludes=extra_excludes)
    except Exception:
        force_rmtree(dst_path)
        raise
    return {"method": "clean_copy", "resolved_ref": None}


def _resolve_regular_keep_file(root: Path, rel: Path, raw: str) -> Path:
    cur = root
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"Keep path must not be or traverse a symlink: {raw!r}")
    if not cur.is_file():
        raise ValueError(f"Keep path is not an existing regular file: {raw!r}")
    if not cur.resolve().is_relative_to(root):
        raise ValueError(f"Keep path escapes root directory: {raw!r}")
    return cur


def verify_regular_keep_files(root: Path, keep_files: list[str]) -> list[str]:
    """Validate each keep path and verify it exists as a regular non-symlink file inside root."""
    root_resolved = Path(root).resolve()
    if not root_resolved.is_dir():
        raise ValueError(f"Root is not a directory: {root}")
    normalized: list[str] = []
    for raw in keep_files:
        rel = validate_relative_keep_path(raw)
        _resolve_regular_keep_file(root_resolved, rel, raw)
        normalized.append(rel.as_posix())
    return normalized


def overlay_keep_files(source_root: Path, dest_root: Path, keep_files: list[str]) -> None:
    """Validate and copy ONLY regular files in keep_files from source_root into dest_root."""
    src_root = Path(source_root).resolve()
    dst_root = Path(dest_root).resolve()
    if not src_root.is_dir():
        raise ValueError(f"Source root is not a directory: {source_root}")
    if not dst_root.is_dir():
        raise ValueError(f"Destination root is not a directory: {dest_root}")

    for raw in keep_files:
        rel = validate_relative_keep_path(raw)
        src_file = _resolve_regular_keep_file(src_root, rel, raw)

        cur_dst = dst_root
        for part in rel.parts[:-1]:
            cur_dst = cur_dst / part
            if cur_dst.is_symlink():
                cur_dst.unlink()
            elif cur_dst.exists() and not cur_dst.is_dir():
                cur_dst.unlink()
            cur_dst.mkdir(exist_ok=True)
            os.chmod(cur_dst, stat.S_IMODE(cur_dst.stat().st_mode) | 0o700)

        dst_file = dst_root / rel
        if dst_file.is_symlink():
            dst_file.unlink()
        elif dst_file.is_dir():
            force_rmtree(dst_file)
        elif dst_file.exists():
            os.chmod(dst_file, stat.S_IMODE(dst_file.stat().st_mode) | 0o200)

        shutil.copyfile(src_file, dst_file)
        os.chmod(dst_file, stat.S_IMODE(src_file.stat().st_mode) | 0o200)


def _hash_keep_files(root: Path, keep_files: list[str], *, exact: bool) -> str:
    root_resolved = Path(root).resolve()
    if not root_resolved.is_dir():
        raise ValueError(f"Root is not a directory: {root}")

    validated: dict[str, tuple[Path, str]] = {}
    for raw in keep_files:
        rel = validate_relative_keep_path(raw)
        validated[rel.as_posix()] = (rel, raw)

    hasher = hashlib.sha256()
    for posix_name in sorted(validated):
        rel, raw = validated[posix_name]
        raw_bytes = _resolve_regular_keep_file(root_resolved, rel, raw).read_bytes()
        payload = raw_bytes if exact else b" ".join(raw_bytes.split())
        hasher.update(posix_name.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(payload)
        hasher.update(b"\x00")
    digest = hasher.hexdigest()
    return digest if exact else digest[:16]


def hash_keep_files(root: Path, keep_files: list[str]) -> str:
    """Whitespace-collapsed structural SHA-256 hex digest (first 16 hex chars) of keep_files."""
    return _hash_keep_files(root, keep_files, exact=False)


def hash_keep_files_exact(root: Path, keep_files: list[str]) -> str:
    """Exact byte-level 64-hex SHA-256 digest of keep_files preserving indentation and raw bytes."""
    return _hash_keep_files(root, keep_files, exact=True)


def chmod_tree_readonly(root: Path) -> None:
    """Strip write bits bottom-up on regular files and directories, strictly skipping symlinks."""
    target = Path(root)
    if target.is_symlink() or not target.exists():
        return
    if not target.is_dir():
        os.chmod(target, stat.S_IMODE(target.lstat().st_mode) & ~0o222)
        return
    for dirpath, _dirnames, filenames in os.walk(target, topdown=False, followlinks=False):
        dp = Path(dirpath)
        for fname in filenames:
            fp = dp / fname
            if not fp.is_symlink():
                os.chmod(fp, stat.S_IMODE(fp.lstat().st_mode) & ~0o222)
        if not dp.is_symlink():
            os.chmod(dp, stat.S_IMODE(dp.lstat().st_mode) & ~0o222)
