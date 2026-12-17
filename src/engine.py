"""Godot subprocess supervision, staged saves and local live transport."""

from collections import deque
from functools import lru_cache
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
from uuid import uuid4

from journal import clean, severity
from project import Failure, atomic, digest, snapshot, verify, lock

BRIDGE = Path(__file__).resolve().parents[1] / "bridge"
PLUGIN = "res://addons/godot_mcp/plugin.cfg"


def executable(godot):
    if godot:
        return str(Path(godot).expanduser().resolve(strict=True))
    for app in ("godot4", "godot", "/Applications/Godot.app/Contents/MacOS/Godot"):
        if shutil.which(app):
            return app
    raise Failure("ENGINE", "Godot not found. Supply --godot /path/to/Godot")


def json_file(path, maximum=16 * 1024 * 1024):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > maximum:
        raise Failure("BRIDGE", f"Missing or oversized response: {path.name}")
    # Godot JSON.stringify leaves ANSI ESC (editor progress) unescaped.
    # Only the internal Godot reader accepts it. MCP remains strict JSON.
    return json.loads(path.read_bytes(), strict=False)


def check_cancel(cancel):
    if cancel.is_set():
        raise Failure("CANCELLED", "Request was cancelled")


def display_mode(args):
    if "display" in args:
        return args["display"]
    if args.get("headless"):
        return "headless"
    if sys.platform == "darwin":
        return "background"
    return "windowed" if "headless" in args else "headless"


@lru_cache(maxsize=1)
def check_embedded(binary):
    if sys.platform == "darwin":
        help_text = subprocess.run(
            [binary, "--embedded", "--help"], capture_output=True, timeout=5
        )
        if not help_text.returncode and b'"embedded"' in help_text.stdout:
            return
    raise Failure("DISPLAY", "Background rendering requires Godot 4.8 with the macOS embedded driver")


def drain_debugger(peer):
    # Keep the host connection open without buffering debugger traffic.
    # Diagnostics still go through stdout and the native bridge logger.
    with peer:
        try:
            while peer.recv(65536):
                pass
        except OSError:
            pass


class Process:
    def __init__(self, engine, args, source, trace, cancel, timeout, embedded=None):
        self.journal = engine.log
        self.source, self.trace = source, trace
        self.lines = deque(maxlen=50)
        self.errors = deque(maxlen=10)
        self.deadline = time.monotonic() + timeout
        self.cancel = cancel
        if embedded:
            self._start_embedded(engine, args, embedded)
        else:
            self._spawn(engine, args)

    def _spawn(self, engine, args):
        check_cancel(self.cancel)
        self.process = subprocess.Popen(
            [engine.binary, "--path", str(engine.project.root), *args],
            cwd=engine.project.root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _start_embedded(self, engine, args, launch):
        check_embedded(engine.binary)
        host = str(os.getpid())
        packet = bytes(launch["packet"])
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(0.1)
            # macOS requires a nonzero host ID even without a parent NSWindow.
            flags = [
                "--embedded",
                "--remote-debug", f"tcp://127.0.0.1:{listener.getsockname()[1]}",
                "--wid", host,
                "--editor-pid", host,
                "--skip-breakpoints",
                "--ignore-error-breaks",
                "--audio-driver", "Dummy",
                "--single-window",
                "--resolution", launch["resolution"],
                "--max-fps", str(launch["fps"] or 60),
            ]
            self._spawn(engine, flags + args)
            peer = None
            try:
                while self.process.poll() is None and time.monotonic() < self.deadline:
                    check_cancel(self.cancel)
                    try:
                        peer, _ = listener.accept()
                        break
                    except socket.timeout:
                        continue
                if peer is None:
                    raise Failure(
                        "DISPLAY", "Godot did not connect to the embedded host", output=list(self.lines)
                    )
                peer.sendall(packet)
                threading.Thread(target=drain_debugger, args=(peer,), daemon=True).start()
            except Exception:
                if peer is not None:
                    peer.close()
                self.terminate()
                raise

    def _read(self):
        with self.process.stdout as out:
            partial = b""
            while True:
                # read1 returns as soon as the pipe has output. A burst needs
                # one lock and append per group rather than one per print().
                chunk = out.read1(65536)
                lines = (partial + chunk).split(b"\n")
                if chunk and len(lines[-1]) < 16384:
                    partial = lines.pop()
                else:
                    partial = b""
                records = []
                for raw in lines:
                    msg = clean(raw.decode(errors="replace"))
                    if not msg:
                        continue
                    level = severity(msg)
                    if level == "error":
                        self.errors.append(msg)
                    self.lines.append(msg)
                    records.append(
                        dict(
                            source=self.source,
                            message=msg,
                            level=level,
                            trace=self.trace,
                            pid=self.process.pid,
                        )
                    )
                    if len(records) == 64:
                        self.journal.batch(records)
                        records = []
                self.journal.batch(records)
                if not chunk:
                    break
        status = self.process.wait()
        self.journal.append(
            self.source,
            "Godot exited",
            "warning" if status else "debug",
            trace=self.trace,
            pid=self.process.pid,
            exit_code=status,
        )

    def terminate(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.reader.join(2)

    def finish(self):
        while self.process.poll() is None:
            if time.monotonic() > self.deadline or self.cancel.is_set():
                self.terminate()
                check_cancel(self.cancel)
                raise Failure("TIMEOUT", "Godot timed out", output=list(self.lines))
            self.cancel.wait(0.02)
        self.reader.join(5)
        if self.reader.is_alive():
            raise Failure("OUTPUT", "Output pipe still open. Check the process journal.")
        if self.process.returncode or self.errors:
            raise Failure(
                "GODOT",
                "Godot reported errors",
                exit_code=self.process.returncode,
                errors=list(self.errors),
                output=list(self.lines),
            )
        return {"exit_code": self.process.returncode, "output": list(self.lines)}


class Engine:
    def __init__(self, project, journal, binary):
        self.project, self.log, self.binary = project, journal, binary
        self.children = {}

    def info(self, target):
        path = self.project.state / (target + ".info")
        if not path.exists():
            return None
        try:
            data = json_file(path, 4096)
            if data.get("protocol") not in (1, 2) or type(data.get("pid")) is not int or data["pid"] < 1:
                return None
            os.kill(data["pid"], 0)
            ports = self.project.state / "editor.ports"
            if target == "editor" and ports.is_file():
                saved = json_file(ports, 4096)
                if saved["session"] == data["session"]:
                    data.update(saved)
            return data
        except (ProcessLookupError, FileNotFoundError):
            return None

    def status(self):
        project = self.project
        version = subprocess.run(
            [self.binary, "--version"], capture_output=True, timeout=5, check=True, text=True
        ).stdout.strip()
        return dict(
            root=str(project.root),
            engine=self.binary,
            version=version,
            revision=snapshot(project.config)[1],
            agent=self.log.agent,
            session=self.log.session,
            editor=self.info("editor"),
            game=self.info("game"),
            journal=str(project.state),
        )

    def cli(self, op, args, trace, cancel):
        flags = ["--headless"]
        embedded = None
        output = None
        if op == "project_import":
            flags += ["--import"]
        elif op == "script_check":
            flags += ["--check-only", "--script", args["path"]]
        elif op == "test_run":
            if args.get("display") == "background":
                embedded = self.offline("launch_info", {"target": "game"}, trace, cancel)
                flags = []
            if "path" in args:
                flags += ["--script", args["path"]]
            elif "scene" in args:
                flags += ["--scene", args["scene"]]
            if "path" not in args or "frames" in args:
                flags += ["--quit-after", str(args.get("frames", 120))]
            flags += ["--", *args.get("args", [])]
        elif op == "project_export":
            output = self.project.path(args["output"])
            if output.exists():
                raise Failure("EXISTS", "Use a fresh export path")
            if output.suffix.lower() not in {
                ".zip",
                ".pck",
                ".exe",
                ".app",
                ".x86_64",
                ".html",
                ".apk",
                ".aab",
            }:
                raise Failure("OUTPUT", "Expected an export artifact extension")
            output.parent.mkdir(parents=True, exist_ok=True)
            flags += ["--export-" + args["mode"], args["preset"], str(output)]
        proc = Process(self, flags, op, trace, cancel, args.get("timeout", 120), embedded)
        result = proc.finish()
        if output:
            if not output.exists() or (output.is_file() and not output.stat().st_size):
                raise Failure("OUTPUT", "Godot did not create an artifact", **result)
            result["artifact"] = self.project.res(output)
        return result

    def offline(self, op, a, trace, cancel):
        job = self.project.state / (uuid4().hex + ".json")
        reply = Path(str(job) + ".out")
        spec = {"op": op, "args": a}
        dest = staged = original = None
        path = a.get("path")
        if op in ("project_settings", "editor_install"):
            path = "res://project.godot"
        if path:
            dest = self.project.path(path)
        if (
            op in ("scene_edit", "editor_install")
            or (op == "native_batch" and "expected" in a)
            or "changes" in a
            or (op == "resource" and ("props" in a or "class" in a))
        ):
            if "expected" not in a:
                raise Failure("REVISION", "Supply expected revision, or 'new' to create")
            original = verify(dest, a["expected"])
            if original is None and not ("root_class" in a or "class" in a):
                raise Failure("MISSING", "Creation needs root_class (scene) or class (resource)")
            if original is not None and ("root_class" in a or "class" in a):
                raise Failure("EXISTS", "Constructor only allowed on new assets")
            staged = job.with_suffix(dest.suffix)
            spec["output"] = self.project.res(staged)
        try:
            atomic(job, json.dumps(spec, ensure_ascii=False, allow_nan=False).encode())
            flags = ["--headless", "--script", str(BRIDGE / "offline.gd"), "--", str(job)]
            proc = Process(self, flags, op, trace, cancel, a.get("timeout", 30))
            try:
                proc.finish()
            except Failure as err:
                if op == "native_batch" and err.data["code"] == "GODOT" and reply.is_file():
                    self._profile(a, json_file(reply), trace)
                raise
            result = json_file(reply)
            if op == "native_batch" and isinstance(result, dict):
                self._profile(a, result, trace)
            if not isinstance(result, dict) or result.get("error"):
                raise Failure("GODOT", result.get("error") if isinstance(result, dict) else "No result")
            if staged:
                raw, _ = snapshot(staged)
                if not raw:
                    raise Failure("OUTPUT", "Godot produced no staged output")
                check_cancel(cancel)
                result.update(self.project.write(path, raw.decode(), a["expected"]))
            elif dest and dest.suffix in {".tscn", ".tres", ".godot"}:
                result["revision"] = snapshot(dest)[1]
            return result
        finally:
            for tmp in (job, reply, staged):
                if tmp:
                    tmp.unlink(missing_ok=True)

    def install(self, trace, cancel, expected, enabled=True):
        project = self.project
        if self.info("editor"):
            raise Failure("BUSY", "Close the editor before changing its plugin")
        verify(project.config, expected)
        directory = project.root / "addons" / "godot_mcp"
        if directory.is_symlink() or directory.parent.is_symlink():
            raise Failure("PATH", "Linked addon path")
        if enabled:
            files = [
                BRIDGE / name
                for name in (
                    "plugin.cfg",
                    "plugin.gd",
                    "values.gd",
                    "live.gd",
                    "events.gd",
                    "graph.gd",
                    "native.gd",
                    "reflection.gd",
                    "handles.gd",
                )
            ]
            manifest = directory / "managed.json"
            if manifest.is_symlink() or (directory.exists() and not manifest.is_file()):
                raise Failure("CONFLICT", "Unmanaged addon already exists")
            previous = json_file(manifest) if manifest.exists() else {}
            for file in files:
                target = directory / file.name
                if target.is_symlink() or (
                    target.exists() and snapshot(target)[1] != previous.get(file.name)
                ):
                    raise Failure("CONFLICT", "Locally modified addon file", file=file.name)
            for file in files:
                atomic(directory / file.name, file.read_bytes())
            atomic(manifest, json.dumps({f.name: digest(f.read_bytes()) for f in files}).encode())
        args = dict(expected=expected, enabled=enabled, plugin=PLUGIN)
        return dict(self.offline("editor_install", args, trace, cancel), enabled=enabled)

    def start(self, target, a, trace, cancel):
        if self.info(target):
            raise Failure("BUSY", f"{target} already running")
        if target == "editor" and PLUGIN not in snapshot(self.project.config)[0].decode():
            raise Failure("PLUGIN", "Use editor_install first")
        mode = display_mode(a)
        flags = ["--headless"] if mode == "headless" else []
        launch = None
        if mode == "background" or (target == "game" and not a.get("scene")):
            launch = self.offline("launch_info", {"target": target}, trace, cancel)
        if target == "editor":
            flags += ["--editor"]
            for port in ("lsp", "dap"):
                if port + "_port" in a:
                    flags += ["--" + port + "-port", str(a[port + "_port"])]
        else:
            scene = a.get("scene")
            if not scene:
                scene = launch["scene"]
                if not scene:
                    raise Failure("SCENE", "Set the main scene or supply scene")
                if not scene.startswith("uid://"):
                    scene = self.project.res(self.project.path(scene))
            flags += ["--scene", scene, "--script", str(BRIDGE / "game.gd")]
            if a.get("collisions"):
                flags.append("--debug-collisions")
            if a.get("navigation"):
                flags.append("--debug-navigation")
            flags += ["--", *a.get("args", [])]
        embedded = launch if mode == "background" else None
        child = Process(self, flags, target, trace, cancel, a.get("timeout", 30), embedded)
        self.children[target] = child
        while time.monotonic() < child.deadline and child.process.poll() is None and not cancel.is_set():
            info = self.info(target)
            if info and info["pid"] == child.process.pid:
                if mode == "background" and info["display"] != "embedded":
                    child.terminate()
                    raise Failure("DISPLAY", "Godot did not start with the embedded display")
                if target == "editor":
                    ports = {k: a[k] for k in ("dap_port", "lsp_port") if k in a}
                    atomic(
                        self.project.state / "editor.ports",
                        json.dumps(dict(ports, session=info["session"])).encode(),
                    )
                    info.update(ports)
                try:
                    status = self.live(target, "status", {}, trace, cancel)
                except Failure:
                    if target == "game":
                        child.terminate()
                    raise
                return dict(info, status=status)
            cancel.wait(0.05)
        child.terminate()
        check_cancel(cancel)
        raise Failure("START", f"{target} did not register the bridge", output=list(child.lines))

    def live(self, target, op, a, trace, cancel):
        info = self.info(target)
        if not info:
            raise Failure("OFFLINE", f"No {target} bridge. Use {target}_start.")
        if info["protocol"] < 2 and op not in ("stop", "status", "editor"):
            raise Failure(
                "UPGRADE",
                "Stop the old bridge. For editor, run editor_install with the current project revision, then restart.",
            )
        if op == "editor" and a["action"] in ("play", "play_current") and not info.get("background_play"):
            raise Failure(
                "UPGRADE", "Close the editor and update the addon with editor_install for background Play"
            )
        if op == "editor" and a["action"] == "restart":
            child = self.children.get(target)
            if child and child.process.pid == info["pid"]:
                # Preserve the stdio owner's process supervision, display and
                # adapter ports. Live stop refuses dirty scenes and play mode.
                self.live(target, "stop", {}, uuid4().hex, cancel)
                options = {k: info[k] for k in ("dap_port", "lsp_port") if k in info}
                options["display"] = {"embedded": "background", "headless": "headless"}.get(
                    info["display"], "windowed"
                )
                options["timeout"] = a.get("timeout", 30)
                return self.start(target, options, trace, cancel)
            if info["display"] == "embedded":
                raise Failure("OWNER", "Restart the background editor from the client that started it")
        prefix = self.project.state / target
        request, busy, reply = [prefix.with_suffix(ext) for ext in (".request", ".busy", ".reply")]
        if busy.exists() and json_file(busy).get("session") == info["session"]:
            raise Failure(
                "BUSY", "A previous action is still running or failed inside Godot. Inspect logs."
            )
        timeout = a.get("timeout", 15)
        job = dict(
            session=info["session"],
            client=self.log.session,
            deadline=time.time() + timeout,
            id=trace,
            op=op,
            args=a,
        )
        check_cancel(cancel)
        atomic(request, json.dumps(job, ensure_ascii=False, allow_nan=False).encode())
        deadline = time.monotonic() + timeout
        try:
            while time.monotonic() < deadline and not cancel.is_set():
                if reply.exists():
                    response = json_file(reply)
                    reply.unlink()
                    if response.get("id") != trace:
                        continue
                    self._events(target, response.get("events", []), trace)
                    if op == "native_batch":
                        self._profile(a, response, trace)
                    if response.get("error"):
                        raise Failure("BRIDGE", clean(response["error"]))
                    if op == "stop":
                        child = self.children.get(target)
                        if child and child.process.pid == info["pid"]:
                            try:
                                child.process.wait(5)
                            except subprocess.TimeoutExpired:
                                raise Failure(
                                    "STOPPING", "Shutdown requested but process has not exited"
                                )
                    return response["result"]
                cancel.wait(0.015)
            raise Failure(
                "UNKNOWN", "No reply. Check live state and journal before retrying.", trace=trace
            )
        finally:
            request.unlink(missing_ok=True)

    def _profile(self, args, response, trace):
        # Record only dispatch names and engine time. Group records so one
        # large batch doesn't generate hundreds of MCP notifications.
        steps = []
        for i, (op, elapsed) in enumerate(zip(args["ops"], response.pop("timings", []))):
            label = op["op"]
            for key in ("service", "class", "method", "signal"):
                if key in op:
                    label += "." + clean(op[key])[:64]
            steps.append({"index": i, "operation": label, "us": elapsed})
        records = []
        for offset in range(0, len(steps), 24):
            group = steps[offset : offset + 24]
            records.append(
                dict(
                    source="native",
                    tool="native_batch",
                    level="debug",
                    trace=trace,
                    target=args["target"],
                    steps=group,
                    message=" ".join(step["operation"] for step in group),
                )
            )
        self.log.batch(records)

    def _events(self, target, events, trace):
        records = []
        for event in events:
            if event.get("level") not in ("info", "warning", "error"):
                continue
            # Managed processes also stream plain stdout. Keep native diagnostics and
            # call-scoped output separately so trace searches work across clients.
            record = {
                "source": target + ".bridge",
                "message": event["message"],
                "level": event["level"],
                "trace": event.get("trace") or trace,
            }
            for key in ("file", "line", "function", "kind", "ticks_ms", "frames"):
                if key in event:
                    record[key] = event[key]
            records.append(record)
            if len(records) == 32:
                self.log.batch(records)
                records = []
        self.log.batch(records)

    def close(self):
        for target, child in self.children.items():
            if child.process.poll() is not None:
                continue
            try:
                with lock(self.project.guard, timeout=2):
                    info = self.info(target)
                    if info and child.process.pid == info["pid"]:
                        self.live(target, "stop", {"timeout": 2}, uuid4().hex, threading.Event())
            except (Failure, OSError):
                # Never discard unsaved editor work on client disconnect.
                if target == "game":
                    child.terminate()
