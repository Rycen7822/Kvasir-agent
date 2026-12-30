"""Explicit fallback to the same Gestalt-Work contracts, plus local git integration subcommands."""
from __future__ import annotations

import argparse
import importlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from delphi.api import dispatch_checked  # noqa: E402


def _require_abs_dir(value: str, label: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError(f"{label} must be an absolute path")
    return path.resolve()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Gestalt-Work: same operations as ka_delphi plus git integration")
    subparsers = parser.add_subparsers(dest="command", required=True)

    call_p = subparsers.add_parser("call", help="Dispatch a complete ka_delphi gestalt_work JSON request")
    call_p.add_argument("--json-file", required=True, help="Complete ka_delphi arguments, including absolute project")

    merge_p = subparsers.add_parser("merge", help="Verify and fast-forward merge worker commits into integration.git")
    merge_p.add_argument("--project", required=True, help="Absolute path to the source project directory")
    merge_p.add_argument("--run-id", required=True, help="Gestalt-Work run_id")
    merge_p.add_argument("--agent-id", required=True, help="Worker agent_id")
    merge_p.add_argument("--repo-dir", required=True, help="Absolute path to the worker git repository")
    merge_p.add_argument("--task-id", default=None, help="Optional associated task_id")
    merge_p.add_argument("--verify-cmd", default=None, help="Optional verification shell command")
    merge_p.add_argument("--verify-timeout", type=int, default=300, help="Verification timeout in seconds")

    status_p = subparsers.add_parser("git-status", help="Inspect read-only progress on integration.git")
    status_p.add_argument("--project", required=True, help="Absolute path to the source project directory")
    status_p.add_argument("--run-id", required=True, help="Gestalt-Work run_id")

    wt_p = subparsers.add_parser("worktree", help="Create or clean up isolated worker clones")
    wt_sub = wt_p.add_subparsers(dest="worktree_action", required=True)
    for action, help_text in (
        ("create", "Create an isolated worker clone from integration.git"),
        ("cleanup", "Archive uncommitted diff and remove an isolated worker clone"),
    ):
        action_p = wt_sub.add_parser(action, help=help_text)
        action_p.add_argument("--project", required=True, help="Absolute path to the source project directory")
        action_p.add_argument("--run-id", required=True, help="Gestalt-Work run_id")
        action_p.add_argument("--agent-id", required=True, help="Worker agent_id")

    re_p = subparsers.add_parser("relay-eval", help="Evaluate a relay_climb candidate in a clean host overlay")
    re_p.add_argument("--project", required=True, help="Absolute path to the source project directory")
    re_p.add_argument("--run-id", required=True, help="Gestalt-Work run_id")
    re_p.add_argument("--agent-id", required=True, help="Worker agent_id")
    re_p.add_argument("--candidate", default=None, help="Optional candidate file or directory path")

    rs_p = subparsers.add_parser("relay-status", help="Inspect read-only progress of a relay_climb run")
    rs_p.add_argument("--project", required=True, help="Absolute path to the source project directory")
    rs_p.add_argument("--run-id", required=True, help="Gestalt-Work run_id")

    rst_p = subparsers.add_parser("relay-stage", help="Stage a clean ephemeral relay_climb leg sandbox")
    rst_p.add_argument("--project", required=True, help="Absolute path to the source project directory")
    rst_p.add_argument("--run-id", required=True, help="Gestalt-Work run_id")
    rst_p.add_argument("--agent-id", required=True, help="Worker agent_id")
    rst_p.add_argument("--seed-dir", default=None, help="Optional seed snapshot directory")
    rst_p.add_argument("--seed-score", type=float, default=None, help="Optional verified score of the starting seed")
    rst_p.add_argument(
        "--migrant-ref-dir",
        default=None,
        help="Optional read-only migrant reference snapshot directory",
    )

    rh_p = subparsers.add_parser("relay-harvest", help="Harvest final candidate and wipe a relay_climb leg sandbox")
    rh_p.add_argument("--project", required=True, help="Absolute path to the source project directory")
    rh_p.add_argument("--run-id", required=True, help="Gestalt-Work run_id")
    rh_p.add_argument("--agent-id", required=True, help="Worker agent_id")
    rh_p.add_argument("--seed-hash", default=None, help="Optional starting seed keep_hash")
    rh_p.add_argument("--starting-score", type=float, default=None, help="Optional starting score for this leg")
    rh_p.add_argument("--stop-reason", default="completed", help="Terminal leg stop reason")
    rh_p.add_argument("--metadata-json", default=None, help="Optional JSON object with extra worker leg metadata")

    return parser


def _format_relay_error(exc: BaseException, limit: int = 1200) -> str:
    msg = str(exc).strip()
    if len(msg) <= limit:
        return msg
    head, _, rest = msg.partition("\n")
    if rest and len(head) < limit // 3:
        keep = limit - len(head) - 6
        return f"{head}\n...\n{rest[-keep:]}"
    return "..." + msg[-(limit - 3):]


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "call":
        try:
            data = json.loads(Path(args.json_file).read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("workflow") != "gestalt_work":
                raise ValueError("Use workflow=gestalt_work")
            result = dispatch_checked(data)
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
            result = {"ok": False, "error_type": "invalid_input", "error": str(exc)[:400]}
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["ok"] else 1

    if args.command in {"relay-eval", "relay-status", "relay-stage", "relay-harvest"}:
        relay_eval = importlib.import_module("delphi.gestalt-work.relay_eval")
        try:
            project = _require_abs_dir(args.project, "project")
            if args.command == "relay-eval":
                result = relay_eval.evaluate_relay_candidate(
                    project,
                    args.run_id,
                    args.agent_id,
                    candidate_path=args.candidate,
                )
            elif args.command == "relay-status":
                summary = relay_eval.relay_progress_summary(project, args.run_id)
                result = {"ok": True, **summary}
            elif args.command == "relay-stage":
                staged = relay_eval.stage_relay_leg(
                    project,
                    args.run_id,
                    args.agent_id,
                    seed_dir=args.seed_dir,
                    seed_score=args.seed_score,
                    migrant_ref_dir=args.migrant_ref_dir,
                )
                result = {"ok": True, **staged}
            elif args.command == "relay-harvest":
                meta = None
                if args.metadata_json:
                    parsed_meta = json.loads(args.metadata_json)
                    if not isinstance(parsed_meta, dict):
                        raise ValueError("--metadata-json must decode to a JSON object")
                    meta = parsed_meta
                result = relay_eval.harvest_and_cleanup_relay_leg(
                    project,
                    args.run_id,
                    args.agent_id,
                    seed_hash=args.seed_hash,
                    starting_score=args.starting_score,
                    stop_reason=args.stop_reason,
                    metadata_patch=meta,
                )
            else:
                raise ValueError(f"Unsupported command: {args.command}")
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
            result = {"ok": False, "error_type": "relay_error", "error": _format_relay_error(exc)}
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["ok"] else 1

    git_integration = importlib.import_module("delphi.gestalt-work.git_integration")
    try:
        project = _require_abs_dir(args.project, "project")
        if args.command == "merge":
            repo_dir = _require_abs_dir(args.repo_dir, "repo_dir")
            stored_verify_cmd = git_integration.read_run_verify_cmd(project, args.run_id)
            cli_verify_cmd = args.verify_cmd.strip() if isinstance(args.verify_cmd, str) else None
            if stored_verify_cmd is not None:
                if args.verify_cmd is not None and cli_verify_cmd != stored_verify_cmd:
                    raise ValueError("Cannot override run's configured verify_cmd via --verify-cmd")
                verify_cmd = stored_verify_cmd
            else:
                verify_cmd = cli_verify_cmd or None
            result = git_integration.locked_merge(
                project,
                args.run_id,
                args.agent_id,
                repo_dir,
                task_id=args.task_id,
                verify_cmd=verify_cmd,
                verify_timeout=args.verify_timeout,
            )
        elif args.command == "git-status":
            summary = git_integration.git_progress_summary(project, args.run_id)
            result = {"ok": True, **summary}
        elif args.command == "worktree" and args.worktree_action == "create":
            created = git_integration.create_worktree(project, args.run_id, args.agent_id)
            result = {"ok": True, **created}
        elif args.command == "worktree" and args.worktree_action == "cleanup":
            cleaned = git_integration.cleanup_worktree(project, args.run_id, args.agent_id)
            result = {"ok": True, **cleaned}
        else:
            raise ValueError(f"Unsupported command: {args.command}")
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        result = {"ok": False, "error_type": "git_error", "error": str(exc)[:400]}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
