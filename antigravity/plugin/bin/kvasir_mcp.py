#!/usr/bin/env python3
"""Antigravity stdio MCP server wrapping Kvasir-agent's Python research engine."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, TextIO, cast

BIN_DIR = Path(__file__).resolve().parent
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))

from kvasir_hook import resolve_source_root  # noqa: E402

SOURCE_ROOT = resolve_source_root(BIN_DIR)
if SOURCE_ROOT is not None and str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))

from cycle_store import CYCLE_TOOL_DEFINITION, call_research_cycle  # noqa: E402
from kvasir_agent.api import (  # noqa: E402
    call_tool,
    is_tool_registered,
    tools_list_payload,
    unknown_tool_payload,
)
from kvasir_agent.services.redaction import redact_text  # noqa: E402

SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_NAME = "kvasir-agent"
SERVER_VERSION = "0.4.0"
SERVER_INSTRUCTIONS = (
    "Kvasir-agent research tools for Antigravity. Always pass `project` as the absolute research project "
    "directory (never a plugin directory). Core tools: ka_research_status (read-only), ka_experiment "
    "(managed runs with idempotency_key/run_id), ka_evidence (check/import), ka_delphi (Idea-Spark, "
    "Ponder-Forge, Gestalt-Work shared ledgers paired with AGY native subagents), and ka_research_cycle "
    "(bounded sequential research cycle state). Research state is initialized explicitly via CLI, never implicitly."
)


def initialize_payload(params: dict[str, Any] | None = None) -> dict[str, Any]:
    offered = (params or {}).get("protocolVersion")
    version = offered if offered in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
    return {
        "protocolVersion": version,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        "instructions": SERVER_INSTRUCTIONS,
    }


def list_tools_payload(params: dict[str, Any] | None = None) -> dict[str, Any]:
    tools = list(tools_list_payload(params)["tools"])
    tools.append(CYCLE_TOOL_DEFINITION)
    return {"tools": tools}


def dispatch_tool(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    args = arguments if isinstance(arguments, dict) else {}
    if name == CYCLE_TOOL_DEFINITION["name"]:
        return call_research_cycle(args)
    if is_tool_registered(name, args):
        return call_tool(name, args)
    return unknown_tool_payload(name)


def _jsonrpc_result(message_id: object, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": message_id, "result": result}


def _jsonrpc_error(message_id: object, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": message_id, "error": {"code": code, "message": redact_text(message)}}


def _mcp_tool_result(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        "structuredContent": payload,
        "isError": not bool(payload.get("ok", False)),
    }


def handle_message(message: dict[str, Any]) -> dict[str, Any] | None:
    if "id" not in message or message.get("id") is None:
        return None
    message_id = message["id"]
    if isinstance(message_id, bool) or not isinstance(message_id, (int, str)):
        return _jsonrpc_error(None, -32600, "Request id must be a string or integer")
    method = message.get("method")
    if not isinstance(method, str):
        return _jsonrpc_error(message_id, -32600, "Invalid request method")
    raw_params = message.get("params")
    if raw_params is not None and not isinstance(raw_params, dict):
        return _jsonrpc_error(message_id, -32602, "params must be an object")
    params: dict[str, Any] = raw_params or {}

    if method == "initialize":
        return _jsonrpc_result(message_id, initialize_payload(params))
    if method == "tools/list":
        return _jsonrpc_result(message_id, list_tools_payload(params))
    static = {"ping": {}, "resources/list": {"resources": []}, "prompts/list": {"prompts": []}}
    if method in static:
        return _jsonrpc_result(message_id, static[method])
    if method == "tools/call":
        name = params.get("name")
        raw_args = params.get("arguments")
        if not isinstance(name, str) or not name:
            return _jsonrpc_error(message_id, -32602, "tools/call requires params.name")
        if raw_args is not None and not isinstance(raw_args, dict):
            return _jsonrpc_error(message_id, -32602, "tools/call params.arguments must be an object")
        try:
            payload = dispatch_tool(name, raw_args or {})
        except Exception as exc:
            payload = {"ok": False, "error_type": "internal_error", "error": redact_text(str(exc))[:240]}
        return _jsonrpc_result(message_id, _mcp_tool_result(payload))
    return _jsonrpc_error(message_id, -32601, f"Unsupported method: {method}")


def run_stdio(input_stream: TextIO | None = None, output_stream: TextIO | None = None) -> int:
    in_stream = cast(TextIO, sys.stdin) if input_stream is None else input_stream
    out_stream = cast(TextIO, sys.stdout) if output_stream is None else output_stream
    for raw_line in in_stream:
        line = raw_line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
            if not isinstance(message, dict):
                response = _jsonrpc_error(None, -32600, "JSON-RPC message must be an object")
            else:
                response = handle_message(message)
        except json.JSONDecodeError as exc:
            response = _jsonrpc_error(None, -32700, f"Invalid JSON: {exc.msg}")
        if response is not None:
            out_stream.write(json.dumps(response, ensure_ascii=False) + "\n")
            out_stream.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Kvasir-agent MCP stdio server for Antigravity")
    parser.add_argument(
        "--smoke",
        nargs=argparse.REMAINDER,
        help="Run smoke check: initialize | tools/list | call <tool> [<json> | --stdin | --json-file <path>]",
    )
    args = parser.parse_args(argv)
    if args.smoke is not None:
        if not args.smoke or args.smoke[0] == "initialize":
            print(json.dumps(initialize_payload(), ensure_ascii=False))
            return 0
        if args.smoke[0] == "tools/list":
            print(json.dumps(list_tools_payload(), ensure_ascii=False))
            return 0
        if args.smoke[0] == "call" and len(args.smoke) >= 2:
            try:
                tool_name, rest = args.smoke[1], args.smoke[2:]
                if not rest:
                    raw_args: Any = {}
                elif rest == ["--stdin"]:
                    raw_text = sys.stdin.read().strip()
                    raw_args = json.loads(raw_text) if raw_text else {}
                elif len(rest) == 2 and rest[0] == "--json-file":
                    raw_args = json.loads(Path(rest[1]).read_text(encoding="utf-8"))
                elif len(rest) == 1 and not rest[0].startswith("--"):
                    raw_args = json.loads(rest[0])
                else:
                    raise ValueError("Expected --smoke call <tool> [<json> | --stdin | --json-file <path>]")
                if not isinstance(raw_args, dict):
                    raise ValueError("Tool arguments must be a JSON object")
                result = dispatch_tool(tool_name, raw_args)
            except Exception as exc:
                result = {"ok": False, "error_type": "smoke_error", "error": redact_text(str(exc))[:240]}
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result.get("ok") else 1
        raise SystemExit("--smoke expects: initialize | tools/list | call <tool> [<json> | --stdin | --json-file <path>]")
    return run_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
