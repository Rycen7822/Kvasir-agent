#!/usr/bin/env python3
"""Internal JSON bridge for Pi; no server or implicit initialization."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kvasir_agent.api import call_tool, tools_list_payload
from kvasir_agent.services.evidence import EvidenceService
from kvasir_agent.services.evidence_contracts import EvidenceError


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--doctor", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.doctor:
            result = {"ok": True, "tools": [item["name"] for item in tools_list_payload()["tools"]]}
        else:
            raw = sys.stdin.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ValueError("Request is too large")
            request = json.loads(raw)
            if request.get("operation") == "lookup_run":
                service = EvidenceService(request["project"])
                service.ready()
                match = None
                runs_dir = service.state.path("runs")
                if runs_dir.is_dir():
                    for path in sorted(runs_dir.glob("*/run.json")):
                        try:
                            record = service.state.read_run(path.parent.name)
                        except EvidenceError:
                            continue
                        if record.get("idempotency_key") == request["idempotency_key"]:
                            match = service.status(record["run_id"])
                            break
                result = {"ok": True, "run": match}
            else:
                result = call_tool(request["name"], request.get("args", {}))
    except EvidenceError as exc:
        result = {"ok": False, "error_type": exc.kind, "error": str(exc)[:240]}
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        result = {"ok": False, "error_type": "bridge_error", "error": str(exc)[:240]}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
