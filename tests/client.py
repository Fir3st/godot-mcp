"""Independent stdio client. Only reads public MCP responses."""

import json
from pathlib import Path
import select
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


class Client:
    def __init__(self, path, agent="tester"):
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "src/server.py"), "--project", str(path), "--agent", agent],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            bufsize=0,
        )
        self.index = 0
        self.messages = []
        self.buffer = b""
        self.handshake = self.rpc(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": agent, "version": "1"},
            },
        )
        self.send("notifications/initialized", {})

    def close(self):
        self.proc.stdin.close()
        try:
            code = self.proc.wait(15)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            self.proc.wait(15)
            raise
        finally:
            self.proc.stdout.close()
        if code:
            raise RuntimeError(f"server exited with {code}")

    def send(self, method, params, req=None):
        data = {"jsonrpc": "2.0", "method": method, "params": params}
        if req is not None:
            data["id"] = req
        self.proc.stdin.write((json.dumps(data) + "\n").encode())

    def rpc(self, method, params=None):
        self.index += 1
        self.send(method, params or {}, self.index)
        while True:
            while b"\n" not in self.buffer:
                if not select.select([self.proc.stdout], [], [], 60)[0]:
                    raise TimeoutError(method)
                chunk = self.proc.stdout.read(65536)
                if not chunk:
                    raise RuntimeError("Unexpected EOF")
                self.buffer += chunk
            line, self.buffer = self.buffer.split(b"\n", 1)
            packet = json.loads(line)
            if packet.get("method"):
                self.messages.append(packet)
                continue
            if packet.get("id") != self.index or "error" in packet:
                raise RuntimeError(packet)
            return packet["result"]

    def call(self, tool, expect_error=False, **args):
        reply = self.rpc("tools/call", dict(name=tool, arguments=args))
        if reply.get("isError", False) != expect_error:
            raise AssertionError((tool, reply["content"][0]))
        result = json.loads(reply["content"][0]["text"])
        if result != reply["structuredContent"]:
            raise AssertionError("Inconsistent structured result")
        return result
