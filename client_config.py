"""Print configuration only. No access to existing client configuration."""

import argparse
import json
from pathlib import Path
import sys

parser = argparse.ArgumentParser(description="Generate a local Godot MCP client entry")
parser.add_argument("client", choices=("codex", "claude", "cursor"))
parser.add_argument("project", type=Path, help="Existing project directory or an empty directory")
parser.add_argument("--godot", type=Path)
parser.add_argument("--agent", help="Agent label for the shared journal")
args = parser.parse_args()
root = args.project.expanduser().resolve(strict=True)
if not root.is_dir():
    parser.error("Expected a project directory")
server = Path(__file__).resolve().parent / "src/server.py"
command = sys.executable
options = [str(server), "--project", str(root), "--agent", args.agent or args.client]
if args.godot:
    options += ["--godot", str(args.godot.expanduser().resolve(strict=True))]
if args.client == "codex":
    print("[mcp_servers.godot]")
    print("command =", json.dumps(command, ensure_ascii=False))
    print("args =", json.dumps(options, ensure_ascii=False))
    print("tool_timeout_sec = 630")
else:
    entry = {"command": command, "args": options}
    if args.client == "claude":
        entry["type"] = "stdio"
    print(json.dumps({"mcpServers": {"godot": entry}}, ensure_ascii=False, indent=2))
