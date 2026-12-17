import shutil
import socket
import tempfile
import unittest
from pathlib import Path
from client import Client, ROOT


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Studio(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name in ("lab.gd", "lab.tscn", "project.godot"):
            shutil.copy(ROOT / "demo" / name, self.root)
        self.a = Client(self.root, "builder")
        self.addCleanup(self.a.close)
        self.call = self.a.call

    def editor(self):
        rev = self.call("project_info")["revision"]
        self.call("editor_install", expected=rev)
        result = self.call("editor_start", headless=True, lsp_port=port(), dap_port=port())
        self.assertIn("4.8", result["version"])
        self.call("editor", action="open", path="lab.tscn")

    def test_editor_save_undo(self):
        self.editor()
        self.call("editor", action="select", node="Title")
        self.call("live_set", target="editor", node="Title", props={"text": "Hello"})
        self.assertIn("res://lab.tscn", self.call("live_status", target="editor")["unsaved"])
        self.assertEqual(
            self.call("live_stop", target="editor", expect_error=True)["error"]["code"], "BRIDGE"
        )
        self.call("editor", action="undo")
        before = self.call("live_tree", target="editor", node="Title", properties=["text"])
        self.assertEqual(before["nodes"][0]["props"]["text"], "Godot MCP")
        self.call("editor", action="redo")
        self.call("editor", action="save")
        self.assertIn('text = "Hello"', (self.root / "lab.tscn").read_text())
        self.call("live_stop", target="editor")

    def test_language_and_debugger(self):
        self.editor()
        symbols = self.call("language", action="documentSymbol", path="lab.gd")
        self.assertIn("_ready", str(symbols["items"]))
        original = (self.root / "lab.gd").read_bytes()
        renamed = self.call(
            "language", action="rename", path="lab.gd", line=3, column=7, new_name="points"
        )
        changes = renamed["value"]["changes"][(self.root / "lab.gd").resolve().as_uri()]
        self.assertEqual({edit["range"]["start"]["line"] for edit in changes}, {2, 9, 10, 11})
        self.assertEqual((self.root / "lab.gd").read_bytes(), original)
        self.call("debug", action="connect")
        locations = self.call("debug", action="breakpointLocations", path="lab.gd", line=6)
        self.assertEqual(locations["breakpoints"][0]["line"], 6)
        points = self.call("debug", action="breakpoints", path="lab.gd", lines=[6])
        self.assertTrue(points["breakpoints"][0]["verified"])
        self.call("debug", action="launch")
        events = []
        for _ in range(12):
            events += self.call("debug", action="events", wait_ms=1500)["events"]
            if any(e["event"] == "stopped" for e in events):
                break
        self.assertIn("stopped", [e["event"] for e in events], events)
        frame = self.call("debug", action="stackTrace")["stackFrames"][0]
        self.assertEqual(frame["line"], 6)
        scopes = self.call("debug", action="scopes", frame_id=frame["id"])["scopes"]
        members = next(s for s in scopes if "member" in s["name"].lower())
        values = self.call("debug", action="variables", reference=members["variablesReference"])
        self.assertIn("clicks", [v["name"] for v in values["variables"]])
        self.call("debug", action="continue")
        self.call("debug", action="disconnect")
        self.call("live_stop", target="editor")

    def test_native_animation_and_instance_round_trip(self):
        path = "level.tscn"
        scene = self.call(
            "scene_edit",
            path=path,
            root_class="Node2D",
            root_name="World",
            expected="new",
            ops=[
                {"op": "instance", "name": "Panel", "path": "lab.tscn"},
                {"op": "add", "class": "AnimationPlayer", "name": "Player"},
                {"op": "add", "class": "Timer", "name": "Clock"},
                {
                    "op": "connect",
                    "node": "Clock",
                    "signal": "timeout",
                    "target": "Player",
                    "method": "stop",
                },
                {"op": "group", "node": "Clock", "name": "timers"},
            ],
        )
        saved = self.call(
            "native_batch",
            target="offline",
            path=path,
            expected=scene["revision"],
            ops=[
                {"op": "node", "node": "Player", "as": "player"},
                {"op": "new", "class": "AnimationLibrary", "as": "lib"},
                {"op": "new", "class": "Animation", "as": "anim", "props": {"length": 2.5}},
                {"op": "call", "on": "anim", "method": "add_track", "args": [0], "as": "track"},
                {
                    "op": "call",
                    "on": "anim",
                    "method": "track_set_path",
                    "args": [{"$ref": "track"}, {"$type": "NodePath", "args": ["Panel:position"]}],
                },
                {
                    "op": "call",
                    "on": "anim",
                    "method": "track_insert_key",
                    "args": [0, 1.0, {"$type": "Vector2", "args": [10, 20]}],
                },
                {
                    "op": "call",
                    "on": "lib",
                    "method": "add_animation",
                    "args": ["rise", {"$ref": "anim"}],
                },
                {
                    "op": "call",
                    "on": "player",
                    "method": "add_animation_library",
                    "args": ["", {"$ref": "lib"}],
                },
            ],
        )
        self.assertNotEqual(saved["revision"], scene["revision"])
        reopened = self.call(
            "native_batch",
            target="offline",
            path=path,
            ops=[
                {"op": "node", "node": "Player", "as": "player"},
                {
                    "op": "call",
                    "on": "player",
                    "method": "get_animation",
                    "args": ["rise"],
                    "as": "anim",
                },
                {"op": "call", "on": "anim", "method": "track_get_key_value", "args": [0, 0]},
            ],
        )
        self.assertEqual(reopened["results"][-1], {"$type": "Vector2", "args": [10, 20]})
        tree = self.call("scene_tree", path=path, signals=True)
        clock = next(n for n in tree["nodes"] if n["node"] == "Clock")
        self.assertIn("timers", clock["groups"])
        self.assertIn({"signal": "timeout", "target": "Player", "method": "stop"}, clock["connections"])
        self.assertIn("Panel/Title", [n["node"] for n in tree["nodes"]])
        self.assertIn("lab.tscn", str(self.call("asset_info", path=path)["dependencies"]))

    def test_resource_and_rejected_scene_edit(self):
        path = "box.tres"
        saved = self.call(
            "resource",
            path=path,
            expected="new",
            props={"size": {"$type": "Vector3", "args": [2, 4, 8]}},
            **{"class": "BoxMesh"},
        )
        self.assertEqual(
            self.call("resource", path=path, properties=["size"])["props"]["size"]["args"], [2, 4, 8]
        )
        self.assertEqual(
            self.call(
                "resource",
                path=path,
                expected=saved["revision"],
                props={"subdivide_width": 3},
                properties=["subdivide_width"],
            )["props"]["subdivide_width"],
            3,
        )
        level = self.call(
            "scene_edit",
            path="room.tscn",
            expected="new",
            root_class="Node3D",
            ops=[
                {
                    "op": "add",
                    "name": "Box",
                    "class": "MeshInstance3D",
                    "props": {"mesh": {"$load": "box.tres"}},
                }
            ],
        )
        before = (self.root / "room.tscn").read_bytes()
        err = self.call(
            "scene_edit",
            expect_error=True,
            path="room.tscn",
            expected=level["revision"],
            ops=[
                {"op": "rename", "node": "Box", "name": "Moved"},
                {"op": "set", "node": "Moved", "props": {"missing": 42}},
            ],
        )
        self.assertIn("Operation 1", err["error"]["message"])
        self.assertEqual((self.root / "room.tscn").read_bytes(), before)
        api = self.call("api", section="methods", filter="get_mesh", **{"class": "MeshInstance3D"})
        self.assertIn("get_mesh", [item["name"] for item in api["items"]])

    def test_display_selection(self):
        invalid = self.call("game_start", headless=True, display="background", expect_error=True)
        self.assertEqual(invalid["error"]["code"], "ARGS")
        game = self.call("game_start", display="headless")
        self.assertEqual(game["display"], "headless")
        self.call("live_stop", target="game")

    def test_two_agents_share_game_and_traces(self):
        self.call("game_start", headless=True)
        other = Client(self.root, "qa")
        self.addCleanup(other.close)
        other.call("game_control", action="pause")
        self.assertTrue(self.call("live_status", target="game")["paused"])
        other.call("game_control", action="step", frames=3)
        self.call("game_control", action="resume")
        result = other.call(
            "game_input",
            events=[
                {"action": "ui_accept", "pressed": True, "frames": 2},
                {"action": "ui_accept", "pressed": False},
            ],
        )
        self.assertEqual(self.call("game_call", node="Title", method="get_text")["value"], "Count 1")
        profile = self.call(
            "game_profile", samples=4, interval=2, watch=[{"node": ".", "properties": ["clicks"]}]
        )
        samples = profile["samples"]
        self.assertEqual(samples[-1]["."]["clicks"], 1)
        self.assertGreater(samples[-1]["OBJECT_NODE_COUNT"], 1)
        self.assertGreaterEqual(samples[-1]["frame"] - samples[0]["frame"], 6)
        records = self.call("logs", trace=result["trace"], agent="qa", source="game.bridge")
        self.assertIn("Count 1", [e["message"] for e in records["entries"]])
        self.assertIn(
            "windowed",
            self.call("capture", target="game", expect_error=True)["error"]["message"].lower(),
        )
        other.call("live_stop", target="game")

    def test_script_diagnostics_and_log_follow(self):
        self.a.rpc("logging/setLevel", {"level": "error"})
        self.call("project_import")
        self.call("script_check", path="lab.gd")
        cursor = self.call("logs")["cursor"]
        self.call("file_write", path="bad.gd", expected="new", content="extends Node\nfunc broken(:\n")
        err = self.call("script_check", path="bad.gd", expect_error=True)
        self.assertEqual(err["error"]["code"], "GODOT")
        logs = self.call("logs", level="error", after=cursor, trace=err["trace"])
        self.assertIn("Parse Error", str(logs["entries"]))
        self.assertTrue(any(x["method"] == "notifications/message" for x in self.a.messages))
        rev = self.call("file_read", path="bad.gd")["revision"]
        self.call("file_delete", path="bad.gd", expected=rev)
        result = self.call("test_run", scene="lab.tscn", frames=10)
        self.assertIn("Lab ready", result["output"])

    def test_native_settings_and_task_audit(self):
        revision = self.call("project_info")["revision"]
        self.call(
            "project_settings",
            expected=revision,
            changes={
                "application/config/name": "Changed",
                "input/play": {
                    "deadzone": 0.5,
                    "events": [{"$new": "InputEventKey", "props": {"physical_keycode": 65}}],
                },
            },
        )
        self.assertEqual(
            self.call("project_settings", keys=["application/config/name"])["settings"][
                "application/config/name"
            ],
            "Changed",
        )
        body = "@tool\nextends RefCounted\nfunc run(_tree,_scene,_editor,data):\n\treturn data.ticks * 7 + 3\n"
        task = self.call("file_write", path="scoring.gd", expected="new", content=body)
        self.call(
            "script_task",
            target="offline",
            path="scoring.gd",
            expected=task["revision"],
            expect_error=True,
        )
        result = self.call(
            "script_task",
            target="offline",
            path="scoring.gd",
            expected=task["revision"],
            data={"ticks": 4},
            missing_api="No native project-specific scoring rule for custom ticks",
        )
        self.assertEqual(result["value"], 31)
        record = self.call("logs", source="fallback", trace=result["trace"])["entries"][0]
        self.assertEqual(record["revision"], task["revision"])

    def test_graph_undo_preserves_child_ownership(self):
        self.editor()

        def edit(**operation):
            self.call("live_edit", target="editor", operation=operation)

        edit(op="add", name="Container", **{"class": "Node2D"})
        edit(op="add", node="Container", name="Dot", **{"class": "Marker2D"})
        edit(op="duplicate", node="Container", name="Copy")
        edit(op="reparent", node="Copy/Dot", target=".")
        edit(op="rename", node="Dot", name="Anchor")
        edit(op="remove", node="Container")
        self.call("editor", action="undo")
        self.call("editor", action="save")
        saved = self.call("scene_tree", path="lab.tscn")
        self.assertEqual(
            {n["node"] for n in saved["nodes"]},
            {".", "Title", "Container", "Container/Dot", "Copy", "Anchor"},
        )
        self.call("live_stop", target="editor")

    def test_native_service_and_bulk_scene(self):
        path = "level.tscn"
        ops = [
            {
                "op": "add",
                "class": "Marker2D",
                "name": f"P{i}",
                "props": {"position": {"$type": "Vector2", "args": [i, 2 * i]}},
            }
            for i in range(250)
        ]
        self.call("scene_edit", path=path, root_class="Node2D", expected="new", ops=ops)
        first = self.call("scene_tree", path=path, limit=150, properties=["position"])
        second = self.call(
            "scene_tree", path=path, limit=150, properties=["position"], offset=first["next"]
        )
        nodes = first["nodes"] + second["nodes"]
        self.assertEqual(len(nodes), 251)
        self.assertEqual(
            [n["props"]["position"]["args"] for n in nodes[1:]], [[i, i * 2] for i in range(250)]
        )
        self.assertIsNone(second["next"])
        result = self.call(
            "native_batch",
            target="offline",
            path=path,
            ops=[
                {"op": "service", "service": "InputMap", "as": "actions"},
                {"op": "call", "on": "actions", "method": "has_action", "args": ["ui_accept"]},
            ],
        )
        self.assertIs(result["results"][-1], True)
        stats = self.call("logs", summary=True)["tools"]
        print("250 nodes, ms", stats["scene_edit"]["sum_ms"], stats["scene_tree"]["sum_ms"])

    def test_uid_survives_scene_save(self):
        path = self.root / "stable.tscn"
        path.write_text(
            '[gd_scene format=3 uid="uid://b23nsgvb3vklt"]\n\n[node name="Top" type="Node2D"]\n'
        )
        self.assertEqual(self.call("asset_info", path=path.name)["uid"], "uid://b23nsgvb3vklt")
        before = self.call("scene_tree", path=path.name)
        self.call(
            "scene_edit",
            path=path.name,
            expected=before["revision"],
            ops=[{"op": "add", "class": "Marker2D", "name": "Placed"}],
        )
        self.assertIn('uid="uid://b23nsgvb3vklt"', path.read_text().splitlines()[0])
        self.assertIn('name="Placed"', path.read_text())

    def test_pack_export(self):
        # A fresh data-only Linux preset. No signing or external templates.
        (self.root / "export_presets.cfg").write_text(
            '[preset.0]\nname="TestPack"\nplatform="Linux"\nrunnable=true\n'
            'export_filter="all_resources"\ninclude_filter=""\nexclude_filter=""\n'
            'export_path=""\n\n[preset.0.options]\nbinary_format/architecture="x86_64"\n'
        )
        self.call("project_import")
        self.call("project_export", mode="pack", preset="TestPack", output="build/test.pck")
        data = (self.root / "build/test.pck").read_bytes()
        self.assertEqual(data[:4], b"GDPC")
        self.assertIn(b"lab.tscn", data)

    def test_project_workflow_without_fallback(self):
        rev = self.call("project_info")["revision"]
        self.call(
            "file_write", path="score.gd", expected="new", content="extends Node\nvar bonus := 7\n"
        )
        self.call(
            "file_write",
            path="actor.gd",
            expected="new",
            content=(
                "extends Node2D\nvar count := 0\n"
                "func _ready():\n\tcount = get_node('/root/Score').bonus\n"
                "func pressed():\n\tcount += 1\n"
            ),
        )
        self.call("script_check", path="actor.gd")
        self.call(
            "scene_edit",
            path="game.tscn",
            root_class="Node2D",
            expected="new",
            ops=[
                {"op": "script", "path": "actor.gd"},
                {"op": "add", "class": "Button", "name": "Go", "props": {"text": "Go"}},
                {"op": "connect", "node": "Go", "signal": "pressed", "target": ".", "method": "pressed"},
            ],
        )
        self.call(
            "project_settings",
            expected=rev,
            changes={
                "application/run/main_scene": "res://game.tscn",
                "autoload/Score": "*res://score.gd",
            },
        )
        self.call("project_import")
        self.call("game_start")
        denied = self.call("game_call", node=".", method="pressed", expect_error=True)
        self.assertIn("missing_api", denied["error"]["message"])
        self.call("game_call", node="Go", method="emit_signal", args=["pressed"])
        tree = self.call("live_tree", target="game", depth=0, properties=["count"])
        self.assertEqual(tree["nodes"][0]["props"]["count"], 8)
        self.call(
            "live_edit", target="game", operation={"op": "add", "class": "Node", "name": "Runtime"}
        )
        self.assertIn("Runtime", [n["node"] for n in self.call("live_tree", target="game")["nodes"]])
        self.call("game_control", action="reload")
        self.assertNotIn("Runtime", [n["node"] for n in self.call("live_tree", target="game")["nodes"]])
        self.assertEqual(self.call("logs", source="fallback")["matches"], 0)
        self.call("live_stop", target="game")

    def test_exact_game_step(self):
        self.call(
            "file_write",
            path="tick.gd",
            expected="new",
            content="extends Node\nvar count := 0\nfunc _process(_delta):\n\tcount += 1\n",
        )
        self.call(
            "scene_edit",
            path="ticks.tscn",
            root_class="Node",
            expected="new",
            ops=[{"op": "script", "path": "tick.gd"}],
        )
        self.call("game_start", scene="ticks.tscn")
        self.call("game_control", action="pause")

        def count():
            return self.call("live_tree", target="game", depth=0, properties=["count"])["nodes"][0][
                "props"
            ]["count"]

        start = count()
        self.call("game_control", action="step", frames=1)
        self.assertEqual(count(), start + 1)
        self.call("game_control", action="step", frames=5)
        self.assertEqual(count(), start + 6)
        self.assertTrue(self.call("live_status", target="game")["paused"])
        self.call("live_stop", target="game")
