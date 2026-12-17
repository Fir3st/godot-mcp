"""Clients of the local editor's GDScript language and debug adapters."""

from collections import deque
import json
import socket
import threading
import time

from project import Failure, snapshot


def send(sock, data):
    raw = json.dumps(data, ensure_ascii=False).encode()
    sock.sendall(f"Content-Length: {len(raw)}\r\n\r\n".encode() + raw)


def receive(reader):
    length = 0
    for _ in range(32):
        header = reader.readline(8192)
        if not header:
            raise ConnectionError("Editor closed the connection")
        if header == b"\r\n":
            break
        if header.lower().startswith(b"content-length:"):
            length = int(header.split(b":", 1)[1])
    if not 0 < length <= 16 * 1024 * 1024:
        raise Failure("ADAPTER", "Unexpected frame size")
    return json.loads(reader.read(length), strict=False)


def connect(info, kind):
    port = info.get(kind + "_port") if info else None
    if type(port) is not int or not 1024 <= port <= 65535:
        raise Failure("ADAPTER", f"Launch the editor with editor_start({kind}_port=...) first")
    return socket.create_connection(("127.0.0.1", port), timeout=8)


def language(project, info, a):
    path = project.path(a["path"], text=True)
    data, revision = snapshot(path)
    if data is None or path.suffix != ".gd":
        raise Failure("PATH", "Expected existing .gd file")
    uri = path.as_uri()
    with connect(info, "lsp") as sock, sock.makefile("rb") as reader:

        def message(method, params, req=None):
            packet = dict(jsonrpc="2.0", method=method, params=params)
            if req is not None:
                packet["id"] = req
            send(sock, packet)

        diagnostics = []

        def response(req):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                packet = receive(reader)
                if packet.get("method") == "textDocument/publishDiagnostics":
                    if packet["params"].get("uri") == uri:
                        diagnostics.extend(packet["params"]["diagnostics"])
                if packet.get("id") == req and "method" not in packet:
                    if packet.get("error"):
                        raise Failure("LSP", str(packet["error"]))
                    return packet.get("result")
                if "method" in packet and "id" in packet:
                    send(sock, dict(jsonrpc="2.0", id=packet["id"], result=None))
            raise Failure("TIMEOUT", "No language server response")

        message(
            "initialize",
            dict(
                processId=None,
                rootUri=project.root.as_uri(),
                rootPath=str(project.root),
                capabilities={},
            ),
            1,
        )
        hello = response(1)
        message("initialized", {})
        if a["action"] == "capabilities":
            return dict(revision=revision, server=hello)
        message(
            "textDocument/didOpen",
            dict(textDocument=dict(uri=uri, languageId="gdscript", version=1, text=data.decode())),
        )
        action = a["action"]
        params = dict(textDocument=dict(uri=uri))
        if action in ("resolve", "nativeSymbol"):
            params = a["item"]
        elif action not in ("documentSymbol", "documentLink"):
            params["position"] = dict(line=a["line"] - 1, character=a["column"] - 1)
        if action == "references":
            params["context"] = dict(includeDeclaration=True)
        if action == "rename":
            params["newName"] = a["new_name"]
        message("textDocument/" + action, params, 2)
        answer = response(2)
        message("textDocument/didClose", dict(textDocument=dict(uri=uri)))
        if isinstance(answer, dict) and "items" in answer:
            answer = answer["items"]
        result = dict(revision=revision, diagnostics=diagnostics[:100])
        if isinstance(answer, list):
            start = a.get("offset", 0)
            end = start + a.get("limit", 50)
            return dict(
                result,
                items=answer[start:end],
                total=len(answer),
                next=end if end < len(answer) else None,
            )
        return dict(result, value=answer)


class Debugger:
    """One persistent DAP session, owned by a single stdio client."""

    def __init__(self, project, journal, info, trace):
        self.project = project
        self.journal = journal
        self.session = info["session"]
        self.trace = trace
        self.launch_args = {
            "project": str(project.root),
            "noDebug": False,
            "scene": "main",
            "playArgs": ["--headless"],
            "godot/custom_data": True,
        }
        self.socket = connect(info, "dap")
        self.socket.settimeout(None)
        self.seq = 0
        self.replies = {}
        self.events = deque(maxlen=200)
        self.dropped = 0
        self.condition = threading.Condition()
        self.ended = None
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            with self.socket.makefile("rb") as reader:
                while True:
                    packet = receive(reader)
                    with self.condition:
                        if packet.get("type") == "response":
                            self.replies[packet["request_seq"]] = packet
                        elif packet.get("type") == "event":
                            if len(self.events) == self.events.maxlen:
                                self.dropped += 1
                            self.events.append(packet)
                        self.condition.notify_all()
                    if packet.get("event") == "output":
                        self.journal.append(
                            "debug", packet.get("body", {}).get("output", ""), trace=self.trace
                        )
                    elif packet.get("event") in ("stopped", "terminated", "continued"):
                        self.journal.append("debug", packet["event"], trace=self.trace)
        except (OSError, ValueError, Failure) as err:
            with self.condition:
                self.ended = str(err)
                self.condition.notify_all()

    def close(self):
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.socket.close()
        self.reader.join(1)

    def _send(self, command, **arguments):
        self.seq += 1
        send(self.socket, dict(type="request", seq=self.seq, command=command, arguments=arguments))
        return self.seq

    def _response(self, seq):
        with self.condition:
            self.condition.wait_for(lambda: seq in self.replies or self.ended, timeout=10)
            if seq not in self.replies:
                raise Failure("DAP", self.ended or "Timed out. Check debugger state before retrying.")
            response = self.replies.pop(seq)
        if not response.get("success"):
            raise Failure("DAP", response.get("message", "Failed"), details=response.get("body"))
        return response.get("body", {})

    def request(self, command, **args):
        return self._response(self._send(command, **args))

    def run(self, a):
        action = a["action"]
        if action == "connect":
            return self.request(
                "initialize",
                adapterID="godot",
                linesStartAt1=True,
                columnsStartAt1=True,
                pathFormat="path",
                supportsVariableType=True,
            )
        if action in ("breakpoints", "breakpointLocations"):
            path = self.project.path(a["path"], text=True)
            if action == "breakpointLocations":
                return self.request(
                    action,
                    source={"path": str(path), "name": path.name},
                    line=a["line"],
                    endLine=a.get("end_line", a["line"]),
                )
            return self.request(
                "setBreakpoints",
                source={"path": str(path), "name": path.name},
                breakpoints=[dict(line=line) for line in a["lines"]],
            )
        if action == "launch":
            # Godot defers the launch reply until configurationDone.
            self.launch_args["scene"] = a.get("scene", "main")
            pending = self._send("launch", **self.launch_args)
            self.request("configurationDone")
            return self._response(pending)
        if action == "restart":
            if "scene" in a:
                self.launch_args["scene"] = a["scene"]
            return self.request(action, arguments=self.launch_args)
        if action == "godot/put_msg":
            return self.request(action, message=a["message"], data=a.get("data", []))
        if action == "events":
            with self.condition:
                self.condition.wait_for(
                    lambda: self.events or self.ended, timeout=a.get("wait_ms", 0) / 1000
                )
                data = dict(events=list(self.events), dropped=self.dropped, closed=self.ended)
                self.events.clear()
                self.dropped = 0
                return data
        if action == "scopes":
            return self.request(action, frameId=a["frame_id"])
        if action == "variables":
            return self.request(action, variablesReference=a["reference"])
        if action == "evaluate":
            return self.request(
                action, expression=a["expression"], frameId=a.get("frame_id", 0), context="watch"
            )
        if action in ("next", "stepIn", "pause", "continue", "stackTrace"):
            return self.request(action, threadId=a.get("thread_id", 1))
        return self.request(action)
