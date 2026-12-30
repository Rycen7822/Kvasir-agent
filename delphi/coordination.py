"""Durable delivery handoffs. The native host owns execution and communication."""
from __future__ import annotations

from contextlib import closing, contextmanager
import json
import fcntl
import os
from pathlib import Path
import re
import sqlite3
import uuid

from delphi.api import check_fields, text, write_json

OPERATIONS = {"batch_prepare", "followup", "record_delivery", "message", "record_message", "recover_delivery"}
TERMINAL = {"ended", "failed", "cancelled", "not_started"}
COLLABORATIVE = {"discussion", "synthesis", "revision", "integration"}


def identifier(value, label: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        raise ValueError(f"{label} must be a short ASCII identity")
    return value


def scope_identifier(value, label: str = "scope") -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", value) or ".." in value:
        raise ValueError(f"{label} must be a valid ASCII scope identity")
    return value


def _has_nonempty_regular_file(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            while chunk := fh.read(4096):
                if chunk.strip():
                    return True
    except OSError:
        return False
    return False


def scope(args: dict) -> str:
    return args.get("room_id", args.get("run_id", ""))


def encoded(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def call_args(args: dict, action: str, **fields) -> dict:
    return {**{key: args[key] for key in ("project", "workflow", "room_id", "run_id") if key in args},
            "action": action, **fields}


def role_input(args: dict, payload: dict) -> dict:
    if args["action"] != "prepare":
        return payload
    payload = json.loads(encoded(payload))
    items = payload.get("tasks", []) if args["workflow"] == "ponder_forge" else [payload]
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Role input must be an object")
        if "role_text" in item:
            raise ValueError("Use role_path for custom roles; role_text is internal")
        if "role_path" in item:
            path = Path(text(item["role_path"], "role_path")).expanduser()
            if not path.is_absolute():
                raise ValueError("role_path must be absolute")
            role = text(path.read_text(encoding="utf-8"), "role file")
            if len(role) > 32000:
                raise ValueError("Keep role files within 32000 characters")
            if args["workflow"] == "ponder_forge":
                item["system_prompt"] = role
                del item["role_path"]
            else:
                item["role_text"] = role
    return payload


@contextmanager
def native_guard(args: dict):
    journal = Handoffs(args)
    delivery_id = args.get("task_id", args.get("agent_id"))
    with (journal.directory / "native-record.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            journal.get(delivery_id)
        except ValueError:
            pass  # old component assignments need no new enrollment
        else:
            journal.preflight(delivery_id, args["status"], args.get("host_agent_id"))
        yield


class Handoffs:
    def __init__(self, args: dict):
        self.args = args
        self.key = (args["workflow"], scope(args))
        self.directory = Path(os.environ["DELPHI_HOME"]) / "mcp"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "coordination.sqlite3"
        with closing(sqlite3.connect(self.path, timeout=30.0)) as conn:
            conn.execute("PRAGMA busy_timeout = 30000")
            conn.executescript("""
                create table if not exists deliveries (
                    workflow text, scope text, delivery_id text, data_json text,
                    primary key(workflow,scope,delivery_id));
                create table if not exists handoff_events (
                    sequence integer primary key autoincrement, workflow text, scope text,
                    kind text, delivery_id text, data_json text);
                create index if not exists handoff_scope on handoff_events(workflow,scope,sequence);
                create table if not exists handoff_requests (
                    workflow text, scope text, request_id text, input_json text,
                    allocation_json text, result_json text,
                    primary key(workflow,scope,request_id));
            """)

    @contextmanager
    def connect(self, *, write=False):
        conn = sqlite3.connect(self.path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 30000")
            conn.execute("begin immediate" if write else "begin")
            yield conn
            if write:
                conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def reserve(self, request_id: str, payload: dict) -> tuple[dict, dict | None]:
        identifier(request_id, "request_id")
        signature = encoded(payload)
        with self.connect(write=True) as conn:
            row = conn.execute("select * from handoff_requests where workflow=? and scope=? and request_id=?",
                               (*self.key, request_id)).fetchone()
            if row:
                if row["input_json"] != signature:
                    raise ValueError("request_id belongs to different handoff input")
                return json.loads(row["allocation_json"]), json.loads(row["result_json"]) if row["result_json"] else None
            allocation = {"id": uuid.uuid4().hex,
                          "children": {item["id"]: "req_" + uuid.uuid4().hex for item in payload.get("items", [])}}
            conn.execute("insert into handoff_requests values(?,?,?,?,?,NULL)",
                         (*self.key, request_id, signature, encoded(allocation)))
            return allocation, None

    def complete(self, request_id: str, result: dict) -> None:
        with self.connect(write=True) as conn:
            conn.execute("update handoff_requests set result_json=? where workflow=? and scope=? and request_id=?",
                         (encoded(result), *self.key, request_id))

    def _get(self, conn, delivery_id: str) -> dict:
        row = conn.execute("select data_json from deliveries where workflow=? and scope=? and delivery_id=?",
                           (*self.key, delivery_id)).fetchone()
        if not row:
            raise ValueError("Unknown delivery; use its prepare result delivery_id")
        return json.loads(row[0])

    def get(self, delivery_id: str) -> dict:
        with self.connect() as conn:
            return self._get(conn, delivery_id)

    def _event(self, conn, kind: str, delivery_id: str, data: dict) -> None:
        conn.execute("insert into handoff_events(workflow,scope,kind,delivery_id,data_json) values(?,?,?,?,?)",
                     (*self.key, kind, delivery_id, encoded(data)))

    def save(self, delivery_id: str, patch: dict, *, require_terminal=False) -> dict:
        with self.connect(write=True) as conn:
            row = conn.execute("select data_json from deliveries where workflow=? and scope=? and delivery_id=?",
                               (*self.key, delivery_id)).fetchone()
            current = json.loads(row[0]) if row else {}
            if require_terminal and current.get("native_status") not in TERMINAL - {"not_started"}:
                raise ValueError("Record an actual native terminal outcome first")
            updated = {**current, **patch, "delivery_id": delivery_id}
            if current != updated:
                conn.execute("insert into deliveries values(?,?,?,?) on conflict(workflow,scope,delivery_id) "
                             "do update set data_json=excluded.data_json", (*self.key, delivery_id, encoded(updated)))
                self._event(conn, "delivery", delivery_id, updated)
            return updated

    def record(self, delivery_id: str, status: str, host_agent_id: str | None) -> dict:
        with self.connect(write=True) as conn:
            current = self._transition(conn, delivery_id, status, host_agent_id)
            target = "running" if status == "started" else status
            if current["native_status"] == target and (not host_agent_id or current.get("host_agent_id") == host_agent_id):
                return current
            current.update(native_status=target, host_agent_id=host_agent_id or current.get("host_agent_id"))
            conn.execute("update deliveries set data_json=? where workflow=? and scope=? and delivery_id=?",
                         (encoded(current), *self.key, delivery_id))
            self._event(conn, "native_state", delivery_id, {"native_status": target, "host_agent_id": current.get("host_agent_id")})
            return current

    def preflight(self, delivery_id: str, status: str, host_agent_id: str | None) -> None:
        with self.connect() as conn:
            self._transition(conn, delivery_id, status, host_agent_id)

    def _transition(self, conn, delivery_id, status, host_agent_id):
        current = self._get(conn, delivery_id)
        previous = current["native_status"]
        target = "running" if status == "started" else status
        if target == "running":
            if previous not in {"prepared", "running"}:
                raise ValueError("Terminal attempts cannot restart; prepare a followup")
            if current.get("host_agent_id") not in {None, host_agent_id}:
                raise ValueError("Delivery belongs to another host agent")
            for row in conn.execute("select delivery_id,data_json from deliveries where workflow=? and scope=?", self.key):
                other = json.loads(row[1])
                if row[0] != delivery_id and other.get("host_agent_id") == host_agent_id and other["native_status"] == "running":
                    raise ValueError("This host agent already has an active delivery")
        elif target == "not_started":
            if previous not in {"prepared", "not_started"}:
                raise ValueError("not_started is only for an unlaunched attempt")
        elif target == "cancelled":
            if previous not in {"prepared", "running", "cancelled"}:
                raise ValueError("Cannot cancel a delivery that already reached another terminal outcome")
        elif previous not in {"running", target}:
            raise ValueError("Record the actual native start before its terminal outcome")
        return current

    def event(self, kind: str, event_id: str, data: dict) -> None:
        with self.connect(write=True) as conn:
            self._event(conn, kind, event_id, data)

    def status(self, after_seq: int | None, limit: int) -> dict:
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer")
        limit = max(1, min(200, limit))
        with self.connect() as conn:
            last = conn.execute("select coalesce(max(sequence),0) from handoff_events where workflow=? and scope=?", self.key).fetchone()[0]
            if after_seq is not None and (type(after_seq) is not int or not 0 <= after_seq <= last):
                raise ValueError("after_seq must be this run's nonnegative returned cursor")
            if after_seq is None:
                rows = conn.execute("select * from handoff_events where workflow=? and scope=? order by sequence desc limit ?",
                                    (*self.key, limit)).fetchall()[::-1]
            else:
                rows = conn.execute("select * from handoff_events where workflow=? and scope=? and sequence>? order by sequence limit ?",
                                    (*self.key, after_seq, limit)).fetchall()
            cursor = rows[-1]["sequence"] if rows else after_seq if after_seq is not None else last
            events = [{"sequence": row["sequence"], "kind": row["kind"], "delivery_id": row["delivery_id"],
                       **json.loads(row["data_json"])} for row in rows]
            data = [json.loads(row[0]) for row in conn.execute("select data_json from deliveries where workflow=? and scope=?", self.key)]
        index = self.directory / "indexes" / (self.key[0] + "_" + scope_identifier(self.key[1], "scope") + ".json")
        write_json(index, data)
        selected = [recovery(item) for item in data[-limit:]] if after_seq is None else []
        return {"after_seq": cursor, "last_seq": last, "has_more": cursor < last,
                "events": events, "deliveries": selected, "delivery_count": len(data), "index_path": str(index)}


def recovery(item: dict) -> dict:
    state = item["native_status"]
    exists = _has_nonempty_regular_file(Path(item["file_path"]))
    action = ("already_collected" if item.get("collected") else "wait_native" if state == "running" else
              "confirm_native_outcome" if state == "prepared" else "never_started" if state == "not_started" else
              "collect_file" if exists else "save_full_reply_or_partial_finish")
    return {**item, "file_exists": exists, "recovery_action": action}


def capture(args: dict, payload: dict, result: dict) -> dict:
    """Index existing component deliveries, leaving scientific state in its owner."""
    if args["action"] not in {"prepare", "verify", "collect", "record", "update", "plan", "finish"}:
        return result
    journal = Handoffs(args)
    if args["action"] in {"prepare", "verify"}:
        assignments = result.get("assignments", [result])
        for item in assignments:
            delivery_id = item.get("artifact_id", item.get("task_id", item.get("agent_id")))
            if not delivery_id or not item.get("receipt_path"):
                continue
            existing = None
            try:
                existing = journal.get(delivery_id)
            except ValueError:
                pass
            role_path = Path(item["receipt_path"]).with_name("role.md")
            role_text = item.pop("role_template", payload.get("role_text", args.get("role", "Research contributor")))
            if not role_path.exists():
                role_path.write_text(role_text, encoding="utf-8")
            instructions_path = role_path.with_name("instructions.md")
            if not instructions_path.exists():
                instructions_path.write_text(item["instructions"], encoding="utf-8")
            info = {"agent_id": item.get("agent_id", item.get("agent", args.get("agent_id", ""))),
                    "file_path": item["file_path"], "receipt_path": item["receipt_path"],
                    "role_template_path": str(role_path), "instruction_path": str(instructions_path),
                    "phase": payload.get("phase", "independent"), "collected": False, "native_status": "prepared",
                    "host_agent_id": None, "task_id": item.get("task_id"), "role": args.get("role", "researcher"),
                    "artifact_type": payload.get("artifact_type", "MetaReview"),
                    "independent_locked": args["action"] == "verify"}
            data = existing or journal.save(delivery_id, info)
            item.update(delivery_id=delivery_id, role_template_path=data["role_template_path"],
                        instruction_path=data["instruction_path"])
    elif args["action"] == "collect":
        for item in result.get("deliveries", [result]):
            if not item.get("success", item.get("ok", True)):
                continue
            name = item.get("receipt_path")
            if name:
                receipt = json.loads(Path(name).read_text(encoding="utf-8"))
                delivery_id = receipt.get("artifact_id", receipt.get("task_id", receipt.get("agent_id")))
            else:
                delivery_id = args.get("task_id")
            if delivery_id:
                try:
                    journal.get(delivery_id)
                except ValueError:
                    continue  # legacy component receipts remain usable without enrollment
                journal.save(delivery_id, {"collected": True})
    elif args["action"] == "record":
        delivery_id = args.get("task_id", args.get("agent_id"))
        try:
            journal.get(delivery_id)
        except ValueError:
            return result
        journal.record(delivery_id, args["status"], args.get("host_agent_id"))
    elif not result.get("idempotent") and result.get("success", result.get("ok", True)):
        event_id = uuid.uuid4().hex
        result_path = journal.directory / "changes" / (event_id + ".json")
        write_json(result_path, result)
        journal.event("workflow_change", event_id, {"action": args["action"], "op": payload.get("op"),
                      "result_path": str(result_path)})
    return result


def validate_item(item: dict) -> None:
    if not isinstance(item, dict):
        raise ValueError("Each batch item must be an object")
    check_fields(item, {"id", "agent_id", "task", "title", "role", "role_path", "inputs", "phase", "round_id",
                        "artifact_type", "task_ids"}, {"id", "agent_id", "task"})
    identifier(item["id"], "item id")
    identifier(item["agent_id"], "agent_id")
    if len(text(item["task"], "task")) > 16000:
        raise ValueError("task exceeds 16000 characters; use an input file")
    for key in ("inputs", "task_ids"):
        if not isinstance(item.get(key, []), list) or len(item.get(key, [])) > 20 or any(not isinstance(x, str) for x in item.get(key, [])):
            raise ValueError(f"{key} must be at most 20 strings")
    for key in ("title", "role", "phase", "round_id", "artifact_type", "role_path"):
        if key in item and len(text(item[key], key)) > 1024:
            raise ValueError(f"{key} exceeds 1024 characters")


def prepare_item(args: dict, item: dict, request_id: str, directory: Path, invoke, *, previous=None) -> dict:
    workflow = args["workflow"]
    role_path = item.get("role_path", previous.get("role_template_path") if previous else None)
    role = item.get("role", previous.get("role", "researcher") if previous else "researcher")
    inputs = item.get("inputs", []) + ([previous["file_path"]] if previous else [])
    task = item["task"] + "\nInput files: " + json.dumps(inputs, ensure_ascii=False)
    if workflow == "idea_spark":
        payload = {"task": task, "title": item.get("title", item["task"][:120]),
                   "artifact_type": item.get("artifact_type", previous.get("artifact_type", "MetaReview") if previous else "MetaReview"), "inputs": inputs,
                   "phase": item.get("phase", "independent"), "round_id": item.get("round_id", "")}
        fields = {"agent_id": item["agent_id"], "role": role}
        if role_path:
            payload["role_path"] = role_path
    elif workflow == "ponder_forge":
        assignment = {"agent": item["agent_id"], "prompt": task, "system_prompt": "", "task_ids": item.get("task_ids", [])}
        if role_path and (item.get("role_path") or (Path(role_path).is_file() and Path(role_path).read_text(encoding="utf-8").strip())):
            assignment["role_path"] = role_path
        payload, fields = {"tasks": [assignment]}, {}
    else:
        payload, fields = {"task": task}, {"agent_id": item["agent_id"]}
        if previous:
            payload["followup_of"] = previous["agent_id"]
        if role_path:
            payload["role_path"] = role_path
    path = directory / (item["id"] + ".json")
    write_json(path, payload)
    result = invoke(call_args(args, "prepare", request_id=request_id, input_path=str(path), **fields))
    delivery = result["assignments"][0] if workflow == "ponder_forge" else result
    journal = Handoffs(args)
    hint = {"phase": item.get("phase", "revision" if previous else "independent")}
    if previous:
        hint.update(followup_of=previous["delivery_id"],
                    suggested_host_agent_id=previous.get("host_agent_id"),
                    independent_locked=previous.get("independent_locked", False))
        delivery["native_operation"] = "followup_if_available_else_spawn"
    journal.save(delivery["delivery_id"], hint)
    delivery.update(hint)
    return delivery


def execute(args: dict, payload: dict, invoke) -> dict:
    operation = payload["op"]
    allowed = {
        "batch_prepare": ({"op", "items"}, {"op", "items"}),
        "followup": ({"op", "delivery_id", "task", "phase", "inputs", "title"}, {"op", "delivery_id", "task"}),
        "record_delivery": ({"op", "delivery_id", "status", "host_agent_id"}, {"op", "delivery_id", "status"}),
        "message": ({"op", "from_delivery_id", "to_delivery_id", "message", "input_paths"}, {"op", "to_delivery_id", "message"}),
        "record_message": ({"op", "handoff_id", "status"}, {"op", "handoff_id", "status"}),
        "recover_delivery": ({"op", "delivery_id", "reply_path"}, {"op", "delivery_id", "reply_path"}),
    }
    check_fields(payload, *allowed[operation])
    if operation == "batch_prepare":
        items = payload["items"]
        if not isinstance(items, list) or not 1 <= len(items) <= 20:
            raise ValueError("Batch prepare requires 1 to 20 items")
        for item in items:
            validate_item(item)
        if len({item["id"] for item in items}) != len(items):
            raise ValueError("Batch item ids must be distinct")
    journal = Handoffs(args)
    allocation, cached = journal.reserve(args["request_id"], payload)
    if cached:
        return {**cached, "idempotent": True, "retry_note": "Same handoff; inspect native state before sending again"}
    directory = journal.directory / "handoffs" / allocation["id"]
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "request.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _, cached = journal.reserve(args["request_id"], payload)
        if cached:
            return {**cached, "idempotent": True, "retry_note": "Same handoff; inspect native state before sending again"}
        if operation == "batch_prepare":
            manifest = directory / "manifest.json"
            saved = json.loads(manifest.read_text(encoding="utf-8"))["deliveries"] if manifest.exists() else []
            successful = {item["id"]: item for item in saved if item["success"]}
            progress = {item["id"]: item for item in saved}
            deliveries = []
            for item in payload["items"]:
                if item["id"] in successful:
                    deliveries.append(successful[item["id"]])
                else:
                    try:
                        prepared = prepare_item(args, item, allocation["children"][item["id"]], directory, invoke)
                        brief = {key: prepared[key] for key in ("delivery_id", "agent_id", "agent", "task_id", "file_path",
                                 "receipt_path", "role_template_path", "instruction_path", "scratch_path", "scratch", "workspace", "phase") if key in prepared}
                        deliveries.append({"id": item["id"], "success": True, **brief})
                    except (OSError, ValueError, TypeError, KeyError) as exc:
                        deliveries.append({"id": item["id"], "success": False, "error": str(exc)[:240]})
                progress[item["id"]] = deliveries[-1]
                write_json(manifest, {"workflow": args["workflow"], "scope": scope(args),
                           "deliveries": [progress[x["id"]] for x in payload["items"] if x["id"] in progress]})
            completed = sum(item["success"] for item in deliveries)
            result = {"success": all(item["success"] for item in deliveries), "deliveries": deliveries, "manifest_path": str(manifest),
                      "collect_call": call_args(args, "collect", receipt_paths=[x["receipt_path"] for x in deliveries if x["success"]],
                                                request_id="collect_" + allocation["id"] + "_" + str(completed)),
                      "execution_owner": "native_host", "instruction": "Run prepared items within the host budget; never redispatch an already running item"}
        elif operation == "followup":
            previous = journal.get(payload["delivery_id"])
            if previous["native_status"] not in TERMINAL - {"not_started"}:
                raise ValueError("Observe the previous native terminal outcome before followup")
            if not previous.get("collected"):
                raise ValueError("Collect or recover the previous complete contribution before followup")
            if previous.get("independent_locked"):
                prev_agent = previous["agent_id"].lower()
                prefix = (
                    "report_checker_" if "report_checker" in prev_agent
                    else "local_verifier_" if "local_verifier" in prev_agent
                    else "final_verifier_"
                )
            else:
                prefix = "followup_"
            item = {"id": "followup", "agent_id": prefix + allocation["id"][:20], "task": payload["task"],
                    "phase": payload.get("phase", "revision"), "inputs": payload.get("inputs", [])}
            if "title" in payload:
                item["title"] = payload["title"]
            validate_item(item)
            result = prepare_item(args, item, "req_" + allocation["id"], directory, invoke, previous=previous)
        elif operation == "record_delivery":
            status = payload["status"]
            if status not in {"started", *TERMINAL}:
                raise ValueError("Record started/ended/failed/cancelled/not_started from actual native outcomes")
            if status == "started":
                text(payload.get("host_agent_id"), "host_agent_id")
            elif "host_agent_id" in payload:
                raise ValueError("Terminal records retain the already recorded host identity")
            item = journal.get(payload["delivery_id"])
            journal.preflight(payload["delivery_id"], status, payload.get("host_agent_id"))
            # Component state remains its owner; Idea/Ponder also need an explicit
            # native terminal fact distinct from artifact/report import.
            if args["workflow"] == "gestalt_work" or (args["workflow"] == "ponder_forge" and status in {"started", "cancelled"} and not item.get("collected")):
                fields = {"agent_id" if args["workflow"] == "gestalt_work" else "task_id":
                          item["agent_id"] if args["workflow"] == "gestalt_work" else item["task_id"], "status": status}
                if status == "started":
                    fields["host_agent_id"] = payload["host_agent_id"]
                invoke(call_args(args, "record", request_id="req_" + allocation["id"], **fields))
            result = journal.record(payload["delivery_id"], status, payload.get("host_agent_id"))
        elif operation == "message":
            sender_id = payload.get("from_delivery_id", "parent")
            sender = journal.get(sender_id) if sender_id != "parent" else None
            receiver = journal.get(payload["to_delivery_id"])
            independent = args["workflow"] == "ponder_forge"
            if args["workflow"] == "idea_spark":
                import importlib
                adapter = importlib.import_module("delphi.idea-spark.api")
                independent = json.loads(adapter._room(args["room_id"])["metadata_json"]).get("workflow_mode", "open_discussion") != "open_discussion"
            if sender and independent and (sender.get("independent_locked") or receiver.get("independent_locked")
                    or sender["phase"] not in COLLABORATIVE or receiver["phase"] not in COLLABORATIVE):
                raise ValueError("Independent review does not allow peer messaging; use the parent or a later synthesis/revision delivery")
            message = text(payload["message"], "message")
            if len(message) > 4000:
                raise ValueError("Keep messages within 4000 characters; share files for full reports")
            inputs = payload.get("input_paths", [])
            if not isinstance(inputs, list) or len(inputs) > 20 or any(not isinstance(path, str) for path in inputs):
                raise ValueError("input_paths must be at most 20 paths")
            message_path = directory / "message.md"
            message_path.write_text(message + "\nInput paths: " + json.dumps(inputs, ensure_ascii=False), encoding="utf-8")
            result = {"handoff_id": allocation["id"], "from_delivery_id": sender_id, "to_delivery_id": receiver["delivery_id"],
                      "target_host_agent_id": receiver.get("host_agent_id"), "message_path": str(message_path),
                      "native_operation": "send_message" if receiver.get("host_agent_id") and receiver["native_status"] == "running" else "parent_relay",
                      "status": "prepared", "instruction": "Send through actual native host tools; prepared is not delivered"}
            journal.event("message_prepared", allocation["id"], result)
        elif operation == "record_message":
            identifier(payload["handoff_id"], "handoff_id")
            if payload["status"] not in {"queued", "delivered", "failed"}:
                raise ValueError("Message status must come from the actual native receipt")
            with journal.connect() as conn:
                known = conn.execute("select 1 from handoff_events where workflow=? and scope=? and delivery_id=? and kind='message_prepared'",
                                     (*journal.key, payload["handoff_id"])).fetchone()
            if not known:
                raise ValueError("Unknown message handoff in this run")
            result = {"handoff_id": payload["handoff_id"], "status": payload["status"]}
            journal.event("message_receipt", payload["handoff_id"], result)
        else:
            item = journal.get(payload["delivery_id"])
            if item["native_status"] not in TERMINAL - {"not_started"}:
                raise ValueError("Recover only an observed terminal native attempt")
            source = Path(payload["reply_path"]).expanduser().resolve()
            body = text(source.read_text(encoding="utf-8"), "complete native reply")
            destination = Path(item["file_path"])
            if destination.is_symlink():
                raise ValueError("Delivery destination cannot be a symlink")
            if destination.exists() and not destination.is_file():
                raise ValueError("Delivery destination must be a regular file")
            if not _has_nonempty_regular_file(destination):
                destination.parent.mkdir(parents=True, exist_ok=True)
                temporary = destination.parent / (".reply_" + uuid.uuid4().hex + ".tmp")
                try:
                    temporary.write_text(body, encoding="utf-8")
                    temporary.replace(destination)
                finally:
                    temporary.unlink(missing_ok=True)
            result = invoke(call_args(args, "collect", receipt_paths=[item["receipt_path"]], request_id="req_" + allocation["id"]))
        if result.get("success", result.get("ok", True)):
            journal.complete(args["request_id"], result)
        return result


def contracts(args: dict) -> dict:
    from delphi.api import templates
    journal = Handoffs(args)
    directory = journal.directory / "contracts" / args["workflow"] / scope_identifier(scope(args), "scope")
    return templates(directory, {
        "batch_prepare": {"op": "batch_prepare", "items": [{"id": "item1", "agent_id": "reviewer1", "task": "Focused task", "inputs": []}]},
        "followup": {"op": "followup", "delivery_id": "DELIVERY_ID", "task": "Focused supplement", "phase": "revision"},
        "record_delivery": {"op": "record_delivery", "delivery_id": "DELIVERY_ID", "status": "started", "host_agent_id": "ACTUAL_NATIVE_ID"},
        "message": {"op": "message", "from_delivery_id": "parent", "to_delivery_id": "DELIVERY_ID", "message": "Concrete request", "input_paths": []},
        "record_message": {"op": "record_message", "handoff_id": "HANDOFF_ID", "status": "queued"},
        "recover_delivery": {"op": "recover_delivery", "delivery_id": "DELIVERY_ID", "reply_path": "/absolute/full-native-reply.md"},
        "changes": {"coordination": True, "after_seq": 0},
    })
