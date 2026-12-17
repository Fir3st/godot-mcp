#!/usr/bin/env python3
"""Local MCP stdio endpoint. Only protocol messages may reach stdout."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import signal
import sys
import threading
import time
from uuid import uuid4

from adapters import Debugger, language
from api import Manifest
from catalog import TOOLS, GLOBAL_SECTIONS, normalize, validate
from engine import Engine, executable, check_cancel, json_file
from journal import Journal, LEVELS, clean
from project import Project, Failure, atomic, lock, verify

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
LIMIT = 8 * 1024 * 1024
GUIDE = """Use project_info first. Read revisions before writing. Use expected=new for creation.
Use built-in Godot APIs first. Prefer named tools, then api and native_batch.
Discover services and signatures in the actual target (offline, game, editor).
Use native_handles to release retained values. Inspect api_audit for missing routes.
No generated snippets or runtime eval. Use script_task only for a documented gap in native APIs.
Do not use file_write, test_run, game_call or debug to bypass that rule.
Work only with trusted local projects. Godot can execute project scripts, editor plugins,
tests and game methods with your OS permissions. One shared editor and game per project.
Use project_lease for multi-step changes and release when done. Do not retry UNKNOWN
writes blindly. Inspect live_status and logs(trace=...) first. Use scene_edit on disk,
live_set with editor save for unsaved changes. Refresh editor after disk writes.
Use game_start once and reuse the session for input, reload and capture. On macOS the default
renders in the background. Only request display=windowed when the user asks for a visible window.
Editor play mode and DAP launch run headless. Read godot://guide."""
RESOURCES = {
    "godot://guide": ("Agent guide", "text/markdown"),
    "godot://project": ("Current project", "application/json"),
    "godot://issues": ("Recent diagnostics", "application/json"),
}
PROMPTS = {
    "diagnose": "Inspect project_info, logs summary and error traces. Reproduce in a scene or script test. Identify root cause, make a revision-checked repair and rerun that test.",
    "playtest": "Check project_info. Use game_start if needed, live_tree, game_input and game_profile to reproduce the goal. Reuse the session for capture on macOS. Compare actual and expected state. Report errors with trace IDs and stop your own game.",
    "edit_scene": "Inspect scene_tree, api and current revision. Apply related changes in one scene_edit. Reopen the scene to check ownership, connections and typed values, then run a smoke test.",
}


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class Workspace:
    def __init__(self, project, journal, engine):
        self.p = project
        self.log = journal
        self.engine = engine
        self.debugger = None
        self.lease = project.state / "lease.json"
        self._manifest = None
        self.retained = set()

    @property
    def manifest(self):
        if self._manifest is None:
            self._manifest = Manifest(self.engine.binary)
        return self._manifest

    def reservation(self, action, seconds=120):
        current = json_file(self.lease, 4096) if self.lease.exists() else None
        if current and current["until"] <= time.time():
            current = None
        if action == "status":
            return {"lease": current}
        if current and current["session"] != self.log.session:
            raise Failure("RESERVED", "Another session holds the project", lease=current)
        if action == "release":
            self.lease.unlink(missing_ok=True)
            return {"lease": None}
        if action == "acquire":
            current = dict(until=time.time() + seconds, session=self.log.session, agent=self.log.agent)
            atomic(self.lease, dump(current).encode())
            return {"lease": current}

    def run(self, name, a, trace, cancel):
        validate(a, TOOLS[name]["inputSchema"])
        normalize(self.p, name, a)
        check_cancel(cancel)
        if name == "logs":
            return self.log.query(**a)
        if name == "project_info":
            return self.engine.status()
        if name == "files":
            return self.p.files(**a)
        if name == "file_read":
            return self.p.read(**a)
        with lock(self.p.guard):
            check_cancel(cancel)
            if name == "project_lease":
                return self.reservation(**a)
            read = (
                name
                in (
                    "live_status",
                    "live_tree",
                    "capture",
                    "scene_tree",
                    "api",
                    "api_audit",
                    "asset_info",
                    "script_check",
                )
                or (name == "project_settings" and "changes" not in a)
                or (name == "resource" and not ("props" in a or "class" in a))
                or name == "native_handles"
            )
            if not read:
                self.reservation("check")
            if name == "project_init":
                return self.p.init(a["name"], a.get("renderer", "gl_compatibility"))
            if not self.p.config.exists():
                raise Failure("PROJECT", "Missing project.godot. Use project_init in a new directory.")
            if name in ("api", "api_audit"):
                return self.inspect_api(name, a, trace, cancel)
            if name == "native_batch":
                if any(op["op"] in ("utility", "construct", "constant") for op in a["ops"]):
                    self.manifest.prepare(a["ops"])
                if any(op.get("keep") or op["op"] == "watch" for op in a["ops"]):
                    self.retained.add(a["target"])
            if name == "native_handles" or (name == "script_task" and a.get("keep")):
                self.retained.add(a["target"])
            if name in (
                "native_batch",
                "scene_edit",
                "file_write",
                "file_patch",
                "file_delete",
                "file_move",
            ) and a.get("path", "").endswith(".tscn"):
                if self.engine.info("editor"):
                    status = self.engine.live("editor", "status", {}, uuid4().hex, cancel)
                    if a["path"] in status["unsaved"]:
                        raise Failure("UNSAVED", "Save editor changes before editing the file")
            if name == "file_write":
                return self.p.write(**a)
            if name == "file_patch":
                return self.p.patch(**a)
            if name in ("file_delete", "file_move"):
                return self.p.remove(**a)
            if name == "editor_install":
                return self.engine.install(trace, cancel, **a)
            if name == "language":
                return language(self.p, self.engine.info("editor"), a)
            if name == "debug":
                return self.debug(a, trace)
            if name in ("editor_start", "game_start"):
                return self.engine.start(name.split("_")[0], a, trace, cancel)
            if name in ("project_import", "project_export", "script_check", "test_run"):
                return self.engine.cli(name, a, trace, cancel)
            if name == "script_task":
                if verify(self.p.path(a["path"]), a["expected"]) is None:
                    raise Failure("MISSING", "Task script must already exist")
                self.log.append(
                    "fallback",
                    a["missing_api"],
                    "notice",
                    trace=trace,
                    path=a["path"],
                    revision=a["expected"],
                    target=a["target"],
                )
            if name == "game_call" and "missing_api" in a:
                self.log.append(
                    "fallback",
                    a["missing_api"],
                    "notice",
                    trace=trace,
                    node=a["node"],
                    method=a["method"],
                    target="game",
                )
            if name in (
                "scene_tree",
                "scene_edit",
                "resource",
                "asset_info",
                "project_settings",
            ) or (name in ("native_batch", "script_task") and a["target"] == "offline"):
                return self.engine.offline(name, a, trace, cancel)
            target = a.get("target", "editor" if name == "editor" else "game")
            op = name.removeprefix("live_").removeprefix("game_")
            return self.engine.live(target, op, a, trace, cancel)

    def inspect_api(self, name, a, trace, cancel):
        target = a.get("target", "offline")
        if name == "api":
            if a.get("section") in GLOBAL_SECTIONS or (
                "class" in a and a["class"] in self.manifest.builtins
            ):
                return self.manifest.query(a)
            request = a
        else:
            request = {"manifest": self.manifest.probes(), "timeout": a.get("timeout", 60)}
        if target == "offline":
            result = self.engine.offline(name, request, trace, cancel)
        else:
            result = self.engine.live(target, name, request, trace, cancel)
        return self.manifest.report(result, a) if name == "api_audit" else result

    def debug(self, a, trace):
        info = self.engine.info("editor")
        if self.debugger and (
            not info or self.debugger.session != info["session"] or self.debugger.ended
        ):
            self.debugger.close()
            self.debugger = None
        if not info:
            raise Failure("OFFLINE", "Start the editor with dap_port")
        if a["action"] == "connect":
            if self.debugger:
                raise Failure("BUSY", "Debugger is connected")
            self.debugger = Debugger(self.p, self.log, info, trace)
        if not self.debugger:
            raise Failure("DAP", "Connect first")
        try:
            return self.debugger.run(a) or {}
        finally:
            if a["action"] == "disconnect":
                self.debugger.close()
                self.debugger = None

    def close(self):
        if self.debugger:
            self.debugger.close()
        for target in self.retained:
            try:
                with lock(self.p.guard, timeout=2):
                    if self.engine.info(target):
                        self.engine.live(
                            target,
                            "native_handles",
                            {"action": "clear", "timeout": 2},
                            uuid4().hex,
                            threading.Event(),
                        )
            except (Failure, OSError):
                # The editor or game may already have exited.
                pass
        try:
            with lock(self.p.guard, timeout=2):
                self.reservation("release")
        except Failure:
            pass
        self.engine.close()


class Server:
    def __init__(self, ws):
        self.ws = ws
        self.write_lock = threading.Lock()
        self.pending = {}
        self.guard = threading.Lock()
        self.initialized = False
        self.version = VERSIONS[0]
        self.level = None
        self.log = ws.log
        self.log.publish = self.notify_log

    def send(self, **fields):
        data = (dump({"jsonrpc": "2.0", **fields}) + "\n").encode()
        with self.write_lock:
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()

    def error(self, req, code, message):
        self.send(id=req, error={"code": code, "message": message})

    def notify_log(self, event):
        if self.level is not None and LEVELS.index(event["level"]) >= self.level:
            self.send(
                method="notifications/message",
                params=dict(level=event["level"], logger="godot", data=event),
            )

    def tool(self, name, args, meta, cancel):
        trace = uuid4().hex
        began = time.monotonic()
        audit = name != "logs"
        context = dict(trace=trace, tool=name)
        if isinstance(args, dict):
            for key in ("target", "action", "path", "scene", "node", "method"):
                if isinstance(args.get(key), str):
                    context[key] = clean(args[key])[:256]
            if isinstance(args.get("ops"), list):
                context["operations"] = len(args["ops"])
        if audit:
            self.log.append("mcp", "started", "debug", **context)
        if isinstance(meta, dict) and isinstance(meta.get("progressToken"), (str, int)):
            self.send(
                method="notifications/progress",
                params={
                    "progressToken": meta["progressToken"],
                    "progress": 0,
                    "total": 1,
                    "message": name,
                },
            )
        failed = False
        image = None
        try:
            result = self.ws.run(name, args, trace, cancel)
            if not isinstance(result, dict):
                raise Failure("BRIDGE", "No result returned. Inspect logs before retrying.")
            if name == "capture":
                image = result.pop("png")
            fields = {"trace": trace, **result}
            if len(dump(fields).encode()) > 2 * 1024 * 1024:
                raise Failure(
                    "SIZE", "Result exceeds 2 MiB. Narrow the request and verify any side effects."
                )
        except Failure as err:
            failed = True
            fields = {"trace": trace, "error": err.data}
        except Exception as err:
            failed = True
            fields = {"trace": trace, "error": {"code": type(err).__name__, "message": clean(str(err))}}
        elapsed = round((time.monotonic() - began) * 1000, 2)
        if audit:
            if failed:
                context["error_code"] = fields["error"]["code"]
            elif "revision" in fields:
                context["revision"] = fields["revision"]
            self.log.append(
                "mcp",
                fields["error"]["message"] if failed else "completed",
                "error" if failed else "info",
                duration_ms=elapsed,
                **context,
            )
        if isinstance(meta, dict) and isinstance(meta.get("progressToken"), (str, int)):
            self.send(
                method="notifications/progress",
                params={
                    "progressToken": meta["progressToken"],
                    "progress": 1,
                    "total": 1,
                    "message": name,
                },
            )
        content = [{"type": "text", "text": dump(fields)}]
        if image and not failed:
            content.append({"type": "image", "mimeType": "image/png", "data": image})
        response = {"isError": failed, "content": content}
        if self.version in VERSIONS[:2]:
            response["structuredContent"] = fields
        return response

    def read_resource(self, uri):
        if uri == "godot://guide":
            return (Path(__file__).resolve().parents[1] / "GUIDE.md").read_text()
        if uri == "godot://project":
            return dump(self.ws.engine.status())
        return dump(self.log.query(level="warning", limit=50))

    def handle(self, req, method, params, cancel):
        try:
            if method == "tools/call":
                name = params.get("name")
                if not isinstance(name, str) or name not in TOOLS:
                    return self.error(req, -32602, "Unknown tool")
                result = self.tool(name, params.get("arguments", {}), params.get("_meta"), cancel)
            elif method == "resources/read":
                uri = params.get("uri")
                if uri not in RESOURCES:
                    return self.error(req, -32002, "Resource not found")
                result = {
                    "contents": [dict(uri=uri, mimeType=RESOURCES[uri][1], text=self.read_resource(uri))]
                }
            elif method == "prompts/get":
                name = params.get("name")
                args = params.get("arguments", {})
                if (
                    name not in PROMPTS
                    or not isinstance(args, dict)
                    or not isinstance(args.get("goal"), str)
                ):
                    return self.error(req, -32602, "Expected known prompt and goal")
                result = {
                    "messages": [
                        {
                            "role": "user",
                            "content": {"type": "text", "text": args["goal"] + "\n" + PROMPTS[name]},
                        }
                    ]
                }
            else:
                return self.error(req, -32601, "Method not found")
            if not cancel.is_set():
                self.send(id=req, result=result)
        except Exception as err:
            self.error(req, -32603, clean(str(err)))
        finally:
            with self.guard:
                self.pending.pop(req, None)

    def dispatch(self, message, pool):
        if (
            not isinstance(message, dict)
            or message.get("jsonrpc") != "2.0"
            or not isinstance(message.get("method"), str)
        ):
            return self.error(None, -32600, "Invalid request")
        method = message["method"]
        params = message.get("params", {})
        if "id" not in message:
            if method == "notifications/cancelled" and isinstance(params, dict):
                key = params.get("requestId")
                with self.guard:
                    if type(key) in (str, int) and key in self.pending:
                        self.pending[key].set()
            return
        req = message["id"]
        if type(req) not in (int, str):
            return self.error(None, -32600, "Invalid ID")
        if not isinstance(params, dict):
            return self.error(req, -32602, "Invalid params")
        if method == "initialize":
            if self.initialized or not isinstance(params.get("protocolVersion"), str):
                return self.error(req, -32602, "Invalid initialization")
            self.initialized = True
            version = params["protocolVersion"]
            self.version = version if version in VERSIONS else VERSIONS[0]
            capabilities = {"tools": {}, "resources": {}, "prompts": {}, "logging": {}}
            result = dict(
                protocolVersion=self.version,
                capabilities=capabilities,
                serverInfo=dict(name="godot-mcp", version="2.1.0"),
                instructions=GUIDE,
            )
        elif method == "ping":
            result = {}
        elif not self.initialized:
            return self.error(req, -32002, "Initialize first")
        elif method == "tools/list":
            result = {"tools": list(TOOLS.values())}
        elif method == "resources/list":
            result = {"resources": [dict(uri=k, name=v[0], mimeType=v[1]) for k, v in RESOURCES.items()]}
        elif method == "resources/templates/list":
            result = {"resourceTemplates": []}
        elif method == "prompts/list":
            result = {
                "prompts": [
                    dict(name=k, description=v, arguments=[dict(name="goal", required=True)])
                    for k, v in PROMPTS.items()
                ]
            }
        elif method == "logging/setLevel":
            if params.get("level") not in LEVELS:
                return self.error(req, -32602, "Invalid log level")
            self.level = LEVELS.index(params["level"])
            result = {}
        else:
            cancel = threading.Event()
            with self.guard:
                if req in self.pending or len(self.pending) >= 16:
                    return self.error(req, -32000, "Duplicate request ID or queue full")
                self.pending[req] = cancel
            pool.submit(self.handle, req, method, params, cancel)
            return
        self.send(id=req, result=result)

    def serve(self):
        source = sys.stdin.buffer
        with ThreadPoolExecutor(max_workers=4) as pool:
            try:
                while line := source.readline(LIMIT + 1):
                    if len(line) > LIMIT:
                        while line and not line.endswith(b"\n"):
                            line = source.readline(LIMIT)
                        self.error(None, -32600, "Request exceeds 8 MiB")
                        continue
                    try:
                        message = json.loads(line.decode())
                        self.dispatch(message, pool)
                    except (ValueError, RecursionError):
                        self.error(None, -32700, "Invalid JSON")
            except (KeyboardInterrupt, BrokenPipeError):
                with self.guard:
                    for cancel in self.pending.values():
                        cancel.set()


def main():
    parser = argparse.ArgumentParser(description="Godot 4.8 MCP server over stdio")
    parser.add_argument("--project", required=True, help="Existing project directory or empty directory")
    parser.add_argument("--godot", help="Path to Godot executable")
    parser.add_argument("--agent", default="local", help="Label for this client's events")
    args = parser.parse_args()
    os.umask(0o077)
    project = Project(args.project)
    log = Journal(project.state, args.agent)
    ws = Workspace(project, log, Engine(project, log, executable(args.godot)))
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        Server(ws).serve()
    finally:
        log.publish = None
        ws.close()


if __name__ == "__main__":
    main()
