"""MCP tools and the subset of JSON Schema used at this boundary."""

import math
import re
from journal import LEVELS
from project import Failure

TOOLS = {}


def obj(fields, required=""):
    return {
        "type": "object",
        "properties": fields,
        "required": required.split(),
        "additionalProperties": False,
    }


def arr(items, maximum=256, minimum=0):
    return {"type": "array", "items": items, "maxItems": maximum, "minItems": minimum}


def integer(low, high):
    return {"type": "integer", "minimum": low, "maximum": high}


def choice(*values):
    return {"type": "string", "enum": list(values)}


def tool(name, text, fields=None, required="", read=False):
    TOOLS[name] = dict(
        name=name,
        description=text,
        inputSchema=obj(fields or {}, required),
        annotations={"readOnlyHint": read, "destructiveHint": not read, "openWorldHint": not read},
    )


STR = {"type": "string", "minLength": 1}
TEXT = {"type": "string"}
BOOL = {"type": "boolean"}
MAP = {"type": "object"}
PATH = dict(STR, description="Relative to project or res://")
REV = dict(STR, description="SHA-256 revision from read/inspect, or 'new' to create only")
TIME = integer(1, 600)
TARGET = choice("editor", "game")
DISPLAY = {
    "display": dict(
        choice("background", "headless", "windowed"),
        description="Default background on macOS (renders without windows), headless elsewhere. Use windowed only for explicit interactive requests.",
    ),
    "headless": dict(BOOL, description="Legacy option. On macOS false selects background. Omit when using display."),
}
PAGE = {"offset": integer(0, 10000000), "limit": integer(1, 500)}
TREE = dict(
    PAGE,
    node=dict(STR, description="Relative path, . for root"),
    depth=integer(0, 256),
    properties=arr(STR),
    signals=BOOL,
)
TYPE_HELP = ' Godot values: {"$type":"Vector2","args":[1,2]}, {"$load":"res://a.tres"}, {"$new":"BoxMesh","props":{}}.'
OP_FIELDS = dict(
    op=choice(
        "add",
        "instance",
        "set",
        "rename",
        "remove",
        "move",
        "reparent",
        "duplicate",
        "group",
        "connect",
        "disconnect",
        "script",
    ),
    node=STR,
    name=STR,
    target=STR,
    index=integer(0, 1000000),
    props=MAP,
    path=PATH,
    remove=BOOL,
    signal=STR,
    method=STR,
)
OP_FIELDS["class"] = STR
OPS = {
    "add": "class name",
    "instance": "path name",
    "set": "props",
    "rename": "name",
    "remove": "node",
    "move": "node index",
    "reparent": "node target",
    "duplicate": "node name",
    "group": "name",
    "connect": "signal target method",
    "disconnect": "signal target method",
    "script": "",
}

tool(
    "project_info",
    "Godot version, project.godot revision, root, active editor/game and agent session.",
    read=True,
)
tool(
    "project_init",
    "Create project.godot only if absent in the configured directory.",
    {"name": STR, "renderer": choice("gl_compatibility", "forward_plus", "mobile")},
    "name",
)
tool(
    "project_lease",
    "Reserve project mutations across multiple calls for this session. Expires automatically. Reads remain available.",
    {"action": choice("acquire", "release", "status"), "seconds": integer(5, 600)},
    "action",
)
tool(
    "project_settings",
    "Read selected ProjectSettings or save changes, including input/<action>, autoload/<Name> and application/run/main_scene. Null clears. Changes require expected."
    + TYPE_HELP,
    {"keys": arr(STR), "changes": MAP, "expected": REV},
)
tool(
    "project_import",
    "Run the native headless editor asset import and return diagnostics.",
    {"timeout": TIME},
)
tool(
    "project_export",
    "Export to a new project-relative artifact using a preconfigured Godot preset. Trusted unsigned projects only.",
    {"preset": STR, "mode": choice("pack", "debug", "release"), "output": PATH, "timeout": TIME},
    "preset mode output",
)
tool(
    "files",
    "List project files with glob pattern. Supply query for case-insensitive literal text search. Page via next offset.",
    dict(PAGE, pattern=STR, query=STR),
    read=True,
)
tool(
    "file_read",
    "Read UTF-8 project text including scripts, shaders, data and scene files. Start line is 1-based.",
    {"path": PATH, "start": integer(1, 10000000), "lines": integer(1, 10000)},
    "path",
    True,
)
tool(
    "file_write",
    "Create or atomically replace a UTF-8 file. Use file_patch for partial changes.",
    {"path": PATH, "expected": REV, "content": TEXT},
    "path expected content",
)
tool(
    "file_patch",
    "Apply ordered unique literal replacements in memory, then one checked write.",
    {"path": PATH, "expected": REV, "edits": arr(obj({"old": STR, "new": TEXT}, "old new"), 256, 1)},
    "path expected edits",
)
tool(
    "file_move",
    "Rename a text file without overwriting. Does not rewrite UID sidecars or references.",
    {"path": PATH, "expected": REV, "destination": PATH},
    "path expected destination",
)
tool(
    "file_delete",
    "Delete one revision-checked text file. Does not delete directories.",
    {"path": PATH, "expected": REV},
    "path expected",
)
tool(
    "script_check",
    "Parse a GDScript with the installed engine. Errors include trace and diagnostics.",
    {"path": PATH, "timeout": TIME},
    "path",
)
tool(
    "test_run",
    "Project/scene smoke test (default 120 frames) or SceneTree test script. Headless by default. Choose background for real rendering without windows on macOS. Fails on engine errors.",
    {
        "path": PATH, "scene": PATH, "frames": integer(1, 1000000), "timeout": TIME, "args": arr(STR),
        "display": choice("headless", "background"),
    },
)
CONTEXT = choice("offline", "editor", "game")
GLOBAL_SECTIONS = (
    "builtins",
    "global_enums",
    "global_constants",
    "utilities",
    "structures",
    "operators",
    "constructors",
)
tool(
    "api",
    "Discover the running target. Use section=services, builtins or utilities. Supply class and methods for native signatures and routes. Use api_audit for coverage.",
    {
        **PAGE,
        "class": STR,
        "section": choice(
            "properties",
            "methods",
            "signals",
            "constants",
            "services",
            "enums",
            "children",
            *GLOBAL_SECTIONS,
        ),
        "target": CONTEXT,
        "filter": STR,
        "inherited": BOOL,
    },
    read=True,
)
tool(
    "api_audit",
    "Compare loaded ClassDB against the selected Godot binary. Reports declaration routes, not executed coverage. details=true pages methods. Filter by class, name fragment, route or origin.",
    {
        **PAGE,
        "target": CONTEXT,
        "details": BOOL,
        "class": STR,
        "filter": STR,
        "route": STR,
        "origin": choice("runtime", "manifest", "both", "utility", "variant"),
        "timeout": TIME,
    },
    read=True,
)
tool("asset_info", "Get Godot resource UID and direct dependencies.", {"path": PATH}, "path")
tool(
    "scene_tree",
    "Inspect saved scene. Omit properties for structure, [] for storage properties, or supply property names.",
    dict(TREE, path=PATH),
    "path",
)
tool(
    "scene_edit",
    "One staged .tscn save. Use root_class only for creation. node defaults to root and is parent for add/instance. reparent uses target. group remove=true leaves. script without path detaches. Connect via signal,target,method."
    + TYPE_HELP,
    {
        "path": PATH,
        "expected": REV,
        "root_class": STR,
        "root_name": STR,
        "ops": arr(obj(OP_FIELDS, "op"), 1000),
    },
    "path expected ops",
)
tool(
    "resource",
    "Inspect .tres or create with class, edit with props. Writes require expected." + TYPE_HELP,
    {"path": PATH, "class": STR, "props": MAP, "properties": arr(STR), "expected": REV},
    "path",
)
tool(
    "editor_install",
    "Install/update and enable the local addon while editor is closed. enabled=false disables it without deleting files.",
    {"expected": REV, "enabled": BOOL},
    "expected",
)
tool(
    "editor_start",
    "Launch installed editor bridge without opening a window by default. Optional local LSP and DAP ports.",
    {
        **DISPLAY,
        "timeout": TIME,
        "lsp_port": integer(1024, 65535),
        "dap_port": integer(1024, 65535),
    },
)
tool(
    "editor",
    "Operate EditorInterface. open/reload/script use path, select uses node, reimport uses paths. play and play_current run headless. For screenshots and game control use game_start.",
    {
        "action": choice(
            "open",
            "reload",
            "save",
            "save_all",
            "select",
            "script",
            "screen",
            "scan",
            "reimport",
            "play",
            "play_current",
            "stop_play",
            "restart",
            "undo",
            "redo",
        ),
        "path": PATH,
        "paths": arr(PATH, 256, 1),
        "node": STR,
        "screen": choice("2D", "3D", "Script", "Game"),
        "line": integer(1, 1000000),
        "timeout": TIME,
    },
    "action",
)
tool(
    "game_start",
    "Start main or custom scene with an in-memory bridge. On macOS renders in the background by default. Reuse the running game for repeated captures.",
    {
        "scene": PATH,
        **DISPLAY,
        "args": arr(STR),
        "collisions": BOOL,
        "navigation": BOOL,
        "timeout": TIME,
    },
)
tool(
    "live_status",
    "Read live frame, scene and playback or editor selection, open and unsaved scenes. Also collects native logs.",
    {"target": TARGET},
    "target",
    True,
)
tool(
    "live_tree",
    "Inspect live game or edited scene. properties=[] returns storage properties. Node paths are relative to the scene.",
    dict(TREE, target=TARGET),
    "target",
    True,
)
tool(
    "live_edit",
    "Apply one structural operation to an open editor scene (UndoRedo) or a running game. Uses the same operations as scene_edit. Save explicitly in editor.",
    {"target": TARGET, "operation": obj(OP_FIELDS, "op")},
    "target operation",
)
tool(
    "live_set",
    "Change properties on a live node. Editor changes use UndoRedo and require editor save for persistence."
    + TYPE_HELP,
    {"target": TARGET, "node": STR, "props": MAP},
    "target node props",
)
tool(
    "live_stop",
    "Stop shared game or close editor. Rejects editor with unsaved scenes or active play.",
    {"target": TARGET},
    "target",
)
tool(
    "capture",
    "Return MCP PNG and dimensions from a running background or windowed game or editor viewport. Reuse the same session.",
    {
        "target": TARGET,
        "view": choice("window", "2d", "3d"),
        "index": integer(0, 3),
        "width": integer(64, 4096),
    },
    "target",
)
tool(
    "game_control",
    "Pause, resume, advance then pause, wait process frames, change speed or scene.",
    {
        "action": choice("pause", "resume", "step", "wait", "speed", "change", "reload"),
        "frames": integer(1, 3600),
        "speed": {"type": "number", "minimum": 0.001, "maximum": 100},
        "path": PATH,
        "timeout": TIME,
    },
    "action",
)
tool(
    "game_input",
    "Replay actions or typed mouse/key/touch InputEvents. Each step waits frames (default 1). Use frames alone to wait."
    + TYPE_HELP,
    {
        "events": arr(
            obj(
                {
                    "action": STR,
                    "pressed": BOOL,
                    "strength": {"type": "number", "minimum": 0, "maximum": 1},
                    "event": MAP,
                    "frames": integer(0, 3600),
                }
            ),
            512,
            1,
        ),
        "timeout": TIME,
    },
    "events",
)
tool(
    "game_call",
    "Invoke a public native method on a game node. Project methods require a reason describing the missing native capability."
    + TYPE_HELP,
    {
        "node": STR,
        "method": STR,
        "args": arr({}),
        "missing_api": {"type": "string", "minLength": 20},
        "timeout": TIME,
    },
    "node method",
)
tool(
    "game_profile",
    "Sample native Performance monitors and watched node properties at frame intervals.",
    {
        "samples": integer(1, 120),
        "interval": integer(1, 600),
        "watch": arr(obj({"node": STR, "properties": arr(STR, 32, 1)}, "node properties"), 16),
        "timeout": TIME,
    },
)
tool(
    "language",
    "Query editor GDScript LSP with explicit lsp_port. Input line / UTF-16 column start at 1. Returned positions are 0-based. rename returns proposed workspace edits without applying them. resolve accepts a completion item. nativeSymbol accepts Godot symbol params.",
    dict(
        PAGE,
        path=PATH,
        action=choice(
            "capabilities",
            "documentSymbol",
            "documentLink",
            "hover",
            "definition",
            "declaration",
            "references",
            "completion",
            "signatureHelp",
            "prepareRename",
            "rename",
            "resolve",
            "nativeSymbol",
        ),
        new_name=STR,
        item=MAP,
        line=integer(1, 10000000),
        column=integer(1, 10000000),
    ),
    "action path",
)
tool(
    "debug",
    "Editor DAP session. Use explicit dap_port. Connect, set breakpoints by path and 1-based lines, launch headless or attach, read events/stackTrace/scopes/variables and step. Disconnect when done. Separate from game_start.",
    {
        "action": choice(
            "connect",
            "breakpoints",
            "breakpointLocations",
            "launch",
            "attach",
            "restart",
            "godot/put_msg",
            "events",
            "threads",
            "pause",
            "continue",
            "stackTrace",
            "scopes",
            "variables",
            "evaluate",
            "next",
            "stepIn",
            "terminate",
            "disconnect",
        ),
        "path": PATH,
        "lines": arr(integer(1, 1000000)),
        "line": integer(1, 1000000),
        "end_line": integer(1, 1000000),
        "message": STR,
        "data": arr({}),
        "scene": PATH,
        "wait_ms": integer(0, 10000),
        "thread_id": integer(0, 2147483647),
        "frame_id": integer(0, 2147483647),
        "reference": integer(0, 2147483647),
        "expression": STR,
    },
    "action",
)
NATIVE = {
    "service": dict(STR, description="Runtime singleton name from api(section=services)."),
    "op": choice(
        "service",
        "new",
        "node",
        "load",
        "set",
        "get",
        "call",
        "static",
        "value",
        "ref",
        "index",
        "put",
        "constant",
        "construct",
        "utility",
        "operator",
        "members",
        "watch",
    ),
    "on": dict(
        STR, description="Receiver alias, retained handle, root, tree, window, editor or plugin."
    ),
    "as": STR,
    "class": STR,
    "path": PATH,
    "node": STR,
    "method": STR,
    "property": STR,
    "props": MAP,
    "args": arr({}),
    "name": STR,
    "key": {},
    "value": {},
    "signal": STR,
    "keep": BOOL,
    "section": choice("properties", "methods", "signals"),
    "filter": STR,
    "return_value": BOOL,
    **PAGE,
}
tool(
    "native_batch",
    "Call Godot directly. Offline path optional, supply expected for a staged save. Live keep=true returns handles by operation index. Use on or {$handle:id} later. Use as and {$ref:alias} within a batch. Methods: call, static(class,method), utility(method), construct(class), operator(method). Live changes apply immediately."
    + TYPE_HELP,
    {
        "target": CONTEXT,
        "path": PATH,
        "expected": REV,
        "ops": arr(obj(NATIVE, "op"), 512, 1),
        "typed": BOOL,
        "timeout": TIME,
    },
    "target ops",
)
tool(
    "native_handles",
    "Manage your own retained live objects, values, RIDs and signal watches. events drains the bounded signal queue. release takes handles. clear releases this client's table.",
    {
        "target": TARGET,
        "action": choice("list", "events", "release", "clear"),
        "handles": arr(STR, 256, 1),
    },
    "target action",
)
tool(
    "script_task",
    "Last resort ONLY for a task with no native Godot API. Identify the specific gap. Runs an existing revision-checked @tool RefCounted script with run(tree,scene,editor,data). Full host access. Never use as an alternative to native_batch or available tools.",
    {
        "target": choice("offline", "editor", "game"),
        "path": PATH,
        "expected": REV,
        "missing_api": {"type": "string", "minLength": 20},
        "data": MAP,
        "keep": BOOL,
        "typed": BOOL,
        "timeout": TIME,
    },
    "target path expected missing_api",
)
tool(
    "logs",
    "Shared rotating journal. Default newest page. Pass after=cursor for forward paging or wait_ms for new events. level is a minimum. summary aggregates timings, sources and recurring issues. source=native returns executed batch steps with zero-based index and engine dispatch time in us.",
    {
        "after": integer(0, 2**53 - 1),
        "limit": integer(1, 300),
        "level": choice(*LEVELS),
        "source": STR,
        "tool": STR,
        "trace": STR,
        "session": STR,
        "agent": STR,
        "contains": STR,
        "summary": BOOL,
        "wait_ms": integer(0, 30000),
    },
    read=True,
)


def validate(value, schema, at="arguments"):
    kind = schema.get("type")
    if not kind:
        return
    valid = {
        "object": (dict,),
        "array": (list,),
        "number": (float, int),
        "integer": (int,),
        "boolean": (bool,),
        "string": (str,),
    }
    if type(value) not in valid[kind]:
        raise Failure("ARGS", f"{at}: expected {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise Failure("ARGS", f"{at}: expected one of {schema['enum']}")
    if kind == "object" and "properties" in schema:
        for field in schema["required"]:
            if field not in value:
                raise Failure("ARGS", f"{at}: missing {field}")
        for key, child in value.items():
            if key not in schema["properties"]:
                raise Failure("ARGS", f"{at}: unexpected argument {key}")
            validate(child, schema["properties"][key], f"{at}.{key}")
    elif kind == "array":
        if not schema["minItems"] <= len(value) <= schema["maxItems"]:
            raise Failure("ARGS", f"{at}: invalid array length")
        for i, item in enumerate(value):
            validate(item, schema["items"], f"{at}[{i}]")
    elif kind == "string" and (len(value) < schema.get("minLength", 0) or "\0" in value):
        raise Failure("ARGS", f"{at}: invalid string")
    elif kind in ("integer", "number") and not schema["minimum"] <= value <= schema["maximum"]:
        raise Failure("ARGS", f"{at}: out of range")


def require(a, fields):
    for key in fields.split():
        if key not in a:
            raise Failure("ARGS", f"Missing {key} for {a.get('op',a.get('action','operation'))}")


def normalize(project, name, a):
    """Check dependent fields and turn all Godot file references into project paths."""

    def resource(path):
        return project.res(project.path(path))

    def variants(value, depth=0):
        if depth > 32:
            raise Failure("ARGS", "Too deeply nested")
        if isinstance(value, dict):
            if "$load" in value:
                value["$load"] = resource(value["$load"])
            for item in value.values():
                variants(item, depth + 1)
        elif isinstance(value, list):
            for item in value:
                variants(item, depth + 1)
        elif isinstance(value, float) and not math.isfinite(value):
            raise Failure("ARGS", "Nonfinite number")

    variants(a)
    for key in ("path", "scene", "destination", "output"):
        if key in a:
            a[key] = resource(a[key])
    if name in ("scene_edit", "scene_tree") and not a["path"].endswith(".tscn"):
        raise Failure("PATH", "Expected .tscn")
    if name == "resource" and not a["path"].endswith(".tres"):
        raise Failure("PATH", "Expected .tres")
    if name in ("script_check", "test_run") and "path" in a and not a["path"].endswith(".gd"):
        raise Failure("PATH", "Expected .gd")
    if name == "test_run" and "path" in a and "scene" in a:
        raise Failure("ARGS", "Choose script or scene")
    if "headless" in a and "display" in a:
        raise Failure("ARGS", "Choose display or legacy headless, never both")
    if name in ("scene_edit", "live_edit"):
        for op in a["ops"] if name == "scene_edit" else [a["operation"]]:
            require(op, OPS[op["op"]])
            if "path" in op:
                op["path"] = resource(op["path"])
    if name == "script_task" and not a["path"].endswith(".gd"):
        raise Failure("ARGS", "Expected .gd task")
    if name == "native_handles" and a["action"] == "release":
        require(a, "handles")
        if len(set(a["handles"])) != len(a["handles"]):
            raise Failure("ARGS", "Duplicate handle")
    if name == "script_task" and a.get("keep") and a["target"] == "offline":
        raise Failure("ARGS", "keep requires a live target")
    if name == "script_task" and "data" in a:
        a["data"] = native_value(project, a["data"])
    if name == "game_call" and "args" in a:
        a["args"] = native_value(project, a["args"])
    if name == "native_batch":
        if a["target"] == "offline":
            if "expected" in a:
                require(a, "path")
            if "path" in a and not a["path"].endswith((".tscn", ".tres")):
                raise Failure("PATH", "Expected .tscn or .tres")
        elif "path" in a or "expected" in a:
            raise Failure("ARGS", "Live batches use current scene, without disk revision")
        for op in a["ops"]:
            require(
                op,
                {
                    "service": "service",
                    "node": "node",
                    "new": "class",
                    "load": "path",
                    "set": "props",
                    "get": "property",
                    "call": "method",
                    "static": "class method",
                    "value": "value",
                    "ref": "on",
                    "index": "key",
                    "put": "key value",
                    "constant": "class name",
                    "construct": "class",
                    "utility": "method",
                    "operator": "method",
                    "members": "",
                    "watch": "signal",
                }[op["op"]],
            )
            if "path" in op:
                op["path"] = resource(op["path"])
            if a["target"] == "offline" and (op.get("keep") or op["op"] == "watch"):
                raise Failure("ARGS", "Watches and handles need a live target")
            if op.get("as") in ("root", "tree", "editor", "window", "plugin"):
                raise Failure("ARGS", "Reserved context alias")
            for key in ("args", "value", "props", "key"):
                if key in op:
                    op[key] = native_value(project, op[key])
    if name == "project_settings":
        keys = a.get("keys", []) + list(a.get("changes", {}))
        if not keys or any(
            re.search("(?i)secret|token|key_store|password|credential|cert|private|api_key", k)
            for k in keys
        ):
            raise Failure("ARGS", "Select non-sensitive project settings")
        for key, value in a.get("changes", {}).items():
            if value and (key.startswith("autoload/") or key == "application/run/main_scene"):
                if not isinstance(value, str):
                    raise Failure("ARGS", "Expected resource path")
                project.path(value.removeprefix("*"))
    if name == "editor":
        require(
            a,
            {
                "open": "path",
                "reload": "path",
                "select": "node",
                "script": "path",
                "screen": "screen",
                "reimport": "paths",
            }.get(a["action"], ""),
        )
        if "paths" in a:
            a["paths"] = [resource(p) for p in a["paths"]]
    if name == "language":
        if a["action"] in ("resolve", "nativeSymbol"):
            require(a, "item")
        elif a["action"] not in ("capabilities", "documentSymbol", "documentLink"):
            require(a, "line column")
        if a["action"] == "rename":
            require(a, "new_name")
    if name == "debug":
        require(
            a,
            {
                "breakpoints": "path lines",
                "breakpointLocations": "path line",
                "godot/put_msg": "message",
                "scopes": "frame_id",
                "variables": "reference",
                "evaluate": "expression",
            }.get(a["action"], ""),
        )
    if name == "game_control":
        require(a, {"change": "path", "speed": "speed"}.get(a["action"], ""))
    if name == "game_input":
        for item in a["events"]:
            if "action" in item and "event" in item:
                raise Failure("ARGS", "Choose event or action")
            require(item, "pressed" if "action" in item else "" if "event" in item else "frames")


def native_value(project, value):
    """Godot JSON numbers are doubles. Preserve int identity (including int64)."""
    if type(value) is int:
        if not -(2**63) <= value < 2**63:
            raise Failure("ARGS", "Godot integer exceeds 64-bit range")
        return {"$type": "int", "args": [str(value)]}
    if isinstance(value, str) and value.startswith("res://") and value != "res://":
        project.path(value)
    if isinstance(value, list):
        return [native_value(project, item) for item in value]
    if isinstance(value, dict):
        if "$type" in value and value["$type"] not in ("Array", "Dictionary", "Callable", "Signal"):
            if value["$type"] == "PackedInt64Array" and isinstance(value.get("args"), list):
                value["args"] = [str(n) for n in value["args"]]
            return value
        return {key: native_value(project, item) for key, item in value.items()}
    return value
