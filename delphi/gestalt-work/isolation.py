"""Per-generation ephemeral home and OAuth-safe credential isolation for Gestalt-Work.

Modeled on nanoclimb's isolated agent home staging: creates a disposable per-generation
`TMPDIR` / `CLAUDE_CONFIG_DIR` / `NANOCODE_HOME`, copies only safe credential files as
independent `0444` regular files (never symlinks), strips single-use OAuth refresh tokens
when an access token is present, and excludes memory, session, history, and prompt files.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import stat


__all__ = [
    "IsolatedHome",
    "is_safe_credential_entry",
    "sanitize_oauth_refresh_token",
    "stage_isolated_agent_home",
    "isolated_env",
    "cleanup_isolated_home",
]

_WALK_DEPTH_MAX = 64

_EXCLUDED_CREDENTIAL_MARKERS: tuple[str, ...] = (
    "gates.sqlite",
    "memory",
    "agents",
    "claude.md",
    "history",
    "session",
    "default",
)

_ALLOWED_CREDENTIAL_MARKERS: tuple[str, ...] = (
    "cred",
    "auth",
    "token",
    "account",
    "login",
)


@dataclass(frozen=True)
class IsolatedHome:
    root: Path
    tmp_dir: Path
    claude_config_dir: Path
    nanocode_home: Path
    copied_credentials: tuple[str, ...]
    stripped_refresh_tokens: int


def is_safe_credential_entry(name: str) -> bool:
    """Return True iff `name` looks like a safe credential file and not memory/session/prompt state."""
    if not isinstance(name, str) or not name:
        return False
    lower = name.lower()
    if any(marker in lower for marker in _EXCLUDED_CREDENTIAL_MARKERS):
        return False
    return any(marker in lower for marker in _ALLOWED_CREDENTIAL_MARKERS)


def sanitize_oauth_refresh_token(raw_bytes: bytes) -> tuple[bytes, bool]:
    """Strip single-use OAuth refresh tokens when a non-empty access token is present.

    Strips:
    - `claudeAiOauth.refreshToken` when `claudeAiOauth.accessToken` is a non-empty string.
    - Top-level `refreshToken` and `refresh_token` when top-level `accessToken` or
      `access_token` is a non-empty string.

    Never fails on non-JSON or non-UTF-8 input; returns `(raw_bytes, False)` unchanged.
    """
    payload = bytes(raw_bytes)
    try:
        parsed = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
        return payload, False

    if not isinstance(parsed, dict):
        return payload, False

    changed = False

    oauth = parsed.get("claudeAiOauth")
    if isinstance(oauth, dict):
        nested_access = oauth.get("accessToken")
        if isinstance(nested_access, str) and nested_access.strip():
            if "refreshToken" in oauth:
                del oauth["refreshToken"]
                changed = True

    top_access = parsed.get("accessToken")
    if not isinstance(top_access, str) or not top_access.strip():
        top_access = parsed.get("access_token")
    if isinstance(top_access, str) and top_access.strip():
        if "refreshToken" in parsed:
            del parsed["refreshToken"]
            changed = True
        if "refresh_token" in parsed:
            del parsed["refresh_token"]
            changed = True

    if not changed:
        return payload, False

    pretty = json.dumps(parsed, indent=2, ensure_ascii=False).encode("utf-8")
    return pretty, True


def _nonempty_env_path(key: str) -> Path | None:
    value = os.environ.get(key)
    if value and value.strip():
        return Path(value.strip()).expanduser()
    return None


def _stage_sanitized_credentials_copy(src: Path, dst: Path) -> bool:
    """Copy `src` to `dst` as an independent `0444` regular file with refresh tokens stripped."""
    raw = src.read_bytes()
    out_bytes, stripped = sanitize_oauth_refresh_token(raw)
    dst.write_bytes(out_bytes)
    os.chmod(dst, 0o444)
    return stripped


def _make_tree_owner_writable(root: Path) -> None:
    """Walk `root` top-down without following symlinks and mark dirs 0700 / files 0600."""
    pending: list[tuple[Path, int]] = [(root, 0)]
    while pending:
        current, depth = pending.pop()
        if depth > _WALK_DEPTH_MAX:
            continue
        try:
            st = os.lstat(current)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode):
            continue
        if stat.S_ISDIR(st.st_mode):
            try:
                os.chmod(current, (stat.S_IMODE(st.st_mode) | 0o700))
            except OSError:
                pass
            try:
                with os.scandir(current) as it:
                    for entry in it:
                        entry_path = Path(entry.path)
                        try:
                            entry_st = os.lstat(entry_path)
                        except OSError:
                            continue
                        if stat.S_ISLNK(entry_st.st_mode):
                            continue
                        if stat.S_ISDIR(entry_st.st_mode):
                            pending.append((entry_path, depth + 1))
                        elif stat.S_ISREG(entry_st.st_mode):
                            try:
                                os.chmod(entry_path, (stat.S_IMODE(entry_st.st_mode) | 0o600))
                            except OSError:
                                pass
            except OSError:
                continue
        elif stat.S_ISREG(st.st_mode):
            try:
                os.chmod(current, (stat.S_IMODE(st.st_mode) | 0o600))
            except OSError:
                pass


def cleanup_isolated_home(home_root: Path) -> None:
    """Make read-only entries owner-writable and cleanly remove `home_root` if it exists."""
    root = Path(home_root).expanduser()
    try:
        st = os.lstat(root)
    except FileNotFoundError:
        return
    except OSError:
        return

    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        if not stat.S_ISLNK(st.st_mode):
            try:
                os.chmod(root, (stat.S_IMODE(st.st_mode) | 0o600))
            except OSError:
                pass
        root.unlink(missing_ok=True)
        return

    _make_tree_owner_writable(root)
    shutil.rmtree(root)


def stage_isolated_agent_home(
    home_root: Path,
    *,
    host_home: Path | None = None,
    host_claude_dir: Path | None = None,
    host_nanocode_dir: Path | None = None,
) -> IsolatedHome:
    """Create disposable per-gen dirs and stage sanitized read-only (`0444`) credential copies.

    Only `<host_claude_dir>/.credentials.json` (if a regular file) and top-level safe
    credential files inside `<host_nanocode_dir>` are copied as independent `0444` regular
    files. Memory notes, `AGENTS.md`, `CLAUDE.md`, `gates.sqlite`, history, and session
    files are never copied.
    """
    root = Path(home_root).expanduser()
    cleanup_isolated_home(root)

    nanocode_home = root / "nanocode_home"
    claude_config_dir = root / "claude_config"
    tmp_dir = root / "tmp"
    nanocode_home.mkdir(parents=True, exist_ok=True)
    claude_config_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    explicit_host_home = Path(host_home).expanduser() if host_home is not None else None
    resolved_home = (
        explicit_host_home
        or _nonempty_env_path("HOME")
        or _nonempty_env_path("USERPROFILE")
    )

    if host_claude_dir is not None:
        resolved_claude: Path | None = Path(host_claude_dir).expanduser()
    elif explicit_host_home is not None:
        resolved_claude = explicit_host_home / ".claude"
    else:
        resolved_claude = _nonempty_env_path("CLAUDE_CONFIG_DIR") or (
            resolved_home / ".claude" if resolved_home is not None else None
        )

    if host_nanocode_dir is not None:
        resolved_nanocode: Path | None = Path(host_nanocode_dir).expanduser()
    elif explicit_host_home is not None:
        resolved_nanocode = explicit_host_home / ".nanocode"
    else:
        resolved_nanocode = _nonempty_env_path("NANOCODE_HOME") or (
            resolved_home / ".nanocode" if resolved_home is not None else None
        )

    copied_credentials: list[str] = []
    stripped_refresh_tokens = 0

    if resolved_claude is not None and resolved_claude.is_dir():
        src_creds = resolved_claude / ".credentials.json"
        if src_creds.is_file():
            dst_creds = claude_config_dir / ".credentials.json"
            stripped = _stage_sanitized_credentials_copy(src_creds, dst_creds)
            copied_credentials.append(str(dst_creds))
            if stripped:
                stripped_refresh_tokens += 1

    if resolved_nanocode is not None and resolved_nanocode.is_dir():
        try:
            entries = sorted(resolved_nanocode.iterdir(), key=lambda p: p.name)
        except OSError:
            entries = []
        for entry in entries:
            if not is_safe_credential_entry(entry.name):
                continue
            if not entry.is_file():
                continue
            dst_path = nanocode_home / entry.name
            try:
                stripped = _stage_sanitized_credentials_copy(entry, dst_path)
            except OSError:
                continue
            copied_credentials.append(str(dst_path))
            if stripped:
                stripped_refresh_tokens += 1

    return IsolatedHome(
        root=root,
        tmp_dir=tmp_dir,
        claude_config_dir=claude_config_dir,
        nanocode_home=nanocode_home,
        copied_credentials=tuple(copied_credentials),
        stripped_refresh_tokens=stripped_refresh_tokens,
    )


def isolated_env(
    home: IsolatedHome,
    *,
    git_ceiling: Path | None = None,
    base_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Return an environment mapping routed to `home` and optional `GIT_CEILING_DIRECTORIES`."""
    env = dict(os.environ if base_env is None else base_env)
    tmp_str = str(home.tmp_dir)
    env["TMPDIR"] = tmp_str
    env["TMP"] = tmp_str
    env["TEMP"] = tmp_str
    env["CLAUDE_CONFIG_DIR"] = str(home.claude_config_dir)
    env["NANOCODE_HOME"] = str(home.nanocode_home)
    if git_ceiling is not None:
        env["GIT_CEILING_DIRECTORIES"] = str(Path(git_ceiling).expanduser())
    return env
