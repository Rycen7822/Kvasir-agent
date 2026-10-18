"""Four public tools, routed through action-validated project operations."""
from __future__ import annotations
from dataclasses import dataclass
from jsonschema import Draft202012Validator
import json
from pathlib import Path

DEFINITIONS = json.loads((Path(__file__).resolve().parents[1] / "resources/tools.json").read_text())
PUBLIC_NAMES = frozenset(item["name"] for item in DEFINITIONS)

def definition(name):
    return next(item for item in DEFINITIONS if item["name"] == name)
from .services.evidence import EvidenceService
from .services.evidence_contracts import EvidenceError

@dataclass(frozen=True)
class ToolSpec:
    name: str
    @property
    def read_only(self):
        return self.name == "ka_research_status"
    def as_dict(self):
        return definition(self.name)

def list_tool_specs():
    return [ToolSpec(item["name"]) for item in DEFINITIONS]

def tools_list_payload(args=None):
    return {"tools": [spec.as_dict() for spec in list_tool_specs()]}

def public_tool_names(args=None):
    return set(PUBLIC_NAMES)

def is_tool_registered(name, args=None):
    return name in PUBLIC_NAMES

def unknown_tool_payload(name):
    return {"ok": False, "error_type": "tool_not_registered", "error": "Unknown tool."}

def call_tool(name, args=None):
    if name not in PUBLIC_NAMES:
        return unknown_tool_payload(name)
    args = {} if args is None else args
    error = next(Draft202012Validator(definition(name)["inputSchema"]).iter_errors(args), None)
    if error:
        return {"ok": False, "error_type": "invalid_arguments", "error": f"Invalid tool arguments ({error.validator})."}
    if name == "ka_experiment":
        required = {"spec_path", "idempotency_key"} if args["action"] == "run" else {"run_id"}
        if not required.issubset(args):
            return {"ok": False, "error_type": "invalid_arguments", "error": "Invalid tool arguments (required)."}
        if set(args) - required - {"project", "action"}:
            return {"ok": False, "error_type": "invalid_arguments", "error": "Invalid tool arguments (additionalProperties)."}
    try:
        if name == "ka_delphi":
            from .services.delphi import call_delphi
            return call_delphi(args)
        service = EvidenceService(args["project"])
        if name == "ka_research_status":
            return service.status(args.get("run_id"))
        if name == "ka_experiment":
            if args["action"] == "run":
                return service.run(args["spec_path"], args["idempotency_key"])
            return service.stop(args["run_id"])
        if args["action"] == "check":
            return service.check(args["spec_path"])
        return service.import_evidence(args["spec_path"])
    except EvidenceError as exc:
        return {"ok": False, "error_type": exc.kind, "error": str(exc)[:240]}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return {"ok": False, "error_type": "state_error", "error": "State or evidence could not be read or written."}
