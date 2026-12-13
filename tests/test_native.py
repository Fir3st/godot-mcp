"""Black-box routing tests. Compare against an independently dumped engine API."""

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from client import Client, ROOT


class Native(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name in ("lab.gd", "lab.tscn", "project.godot"):
            shutil.copy(ROOT / "demo" / name, self.root)
        self.client = Client(self.root, "author")
        self.addCleanup(self.client.close)
        self.call = self.client.call

    def batch(self, *ops, target="offline", **options):
        return self.call("native_batch", target=target, ops=list(ops), **options)

    def start_editor(self):
        rev = self.call("project_info")["revision"]
        self.call("editor_install", expected=rev)
        self.call("editor_start", headless=True)
        self.call("editor", action="open", path="lab.tscn")

    def dump_api(self):
        binary = self.call("project_info")["engine"]
        with tempfile.TemporaryDirectory() as work:
            subprocess.run(
                [binary, "--headless", "--dump-extension-api"],
                cwd=work,
                check=True,
                stdout=subprocess.DEVNULL,
                timeout=60,
            )
            return json.loads((Path(work) / "extension_api.json").read_bytes())

    def test_inventory_matches_engine_and_every_editor_service_resolves(self):
        manifest = self.dump_api()
        pairs = {(c["name"], m["name"]) for c in manifest["classes"] for m in c.get("methods", [])}
        builtin_count = sum(len(c.get("methods", [])) for c in manifest["builtin_classes"])
        singleton_names = {s["name"] for s in manifest["singletons"]}
        self.start_editor()
        audit = self.call("api_audit", target="editor", details=True, limit=7)
        self.assertEqual(audit["common"], len(pairs))
        self.assertEqual(audit["manifest_only"], 0)
        self.assertEqual(sum(audit["routes"].values()), audit["runtime_declarations"])
        self.assertEqual(audit["builtin_methods"].get("callable"), builtin_count)
        self.assertEqual(sum(audit["utilities"].values()), len(manifest["utility_functions"]))
        self.assertEqual(audit["next"], 7)
        self.assertIn("callback", audit["routes"])
        services = self.call("api", target="editor", section="services", limit=500)["items"]
        self.assertTrue(singleton_names.issubset(services), singleton_names - set(services))
        values = self.batch(*[{"op": "service", "service": key} for key in services], target="editor")[
            "results"
        ]
        self.assertEqual(len(values), len(services))
        self.assertTrue(all(isinstance(x, dict) and x.get("class") for x in values))
        self.assertEqual(self.call("api", section="builtins")["total"], len(manifest["builtin_classes"]))
        self.assertEqual(
            self.call("api", section="utilities", limit=1)["total"], len(manifest["utility_functions"])
        )
        self.assertEqual(
            self.call(
                "api",
                target="editor",
                section="methods",
                filter="get_inspector",
                **{"class": "EditorInterface"},
            )["items"][0]["route"],
            "instance",
        )
        self.assertNotIn(
            "EditorInterface", self.call("api", target="offline", section="services")["items"]
        )
        self.call("live_stop", target="editor")

    def test_editor_objects_and_plugin_context(self):
        self.start_editor()
        retained = self.batch(
            {"op": "call", "on": "editor", "method": "get_inspector", "keep": True},
            {"op": "call", "on": "plugin", "method": "get_class"},
            {"op": "call", "on": "editor", "method": "get_selection", "as": "selection"},
            {"op": "node", "node": "Title", "as": "label"},
            {"op": "call", "on": "selection", "method": "add_node", "args": [{"$ref": "label"}]},
            {"op": "call", "on": "editor", "method": "inspect_object", "args": [{"$ref": "label"}]},
            target="editor",
        )
        self.assertEqual(retained["results"][1], "EditorPlugin")
        inspector = retained["handles"]["0"]
        check = self.batch(
            {"op": "call", "on": inspector, "method": "get_edited_object", "as": "chosen"},
            {"op": "get", "on": "chosen", "property": "text"},
            {"op": "members", "on": inspector, "section": "methods", "filter": "get_edited_object"},
            target="editor",
        )
        self.assertEqual(check["results"][1], "Godot MCP")
        self.assertGreater(check["results"][2]["total"], 0)
        self.call("native_handles", target="editor", action="clear")
        self.call("live_stop", target="editor")

    def test_general_objects_static_and_builtin_dispatch(self):
        results = self.batch(
            {
                "op": "static",
                "class": "Image",
                "method": "create_empty",
                "args": [6, 8, False, 5],
                "as": "image",
            },
            {"op": "call", "on": "image", "method": "get_size"},
            {"op": "new", "class": "AStar2D", "as": "graph"},
            {"op": "construct", "class": "Vector2", "args": [3, 4], "as": "point"},
            {"op": "call", "on": "graph", "method": "add_point", "args": [12, {"$ref": "point"}]},
            {"op": "call", "on": "graph", "method": "get_point_position", "args": [12], "as": "p"},
            {"op": "call", "on": "p", "method": "length"},
            {"op": "service", "service": "Geometry2D", "as": "geo"},
            {
                "op": "call",
                "on": "geo",
                "method": "is_point_in_circle",
                "args": [{"$ref": "p"}, {"$type": "Vector2", "args": [0, 0]}, 6],
            },
            {"op": "operator", "method": "*", "args": [{"$ref": "p"}, 2]},
            {"op": "utility", "method": "pow", "args": [3, 4]},
            {"op": "static", "class": "String", "method": "chr", "args": [65]},
            {"op": "constant", "class": "Node", "name": "PROCESS_MODE_ALWAYS"},
            {"op": "new", "class": "Node3D", "as": "point3"},
            {"op": "get", "on": "point3", "property": "position"},
            {"op": "call", "on": "tree", "method": "get_root", "as": "root_window"},
            {"op": "call", "on": "root_window", "method": "get_class"},
        )["results"]
        self.assertEqual(results[1], {"$type": "Vector2i", "args": [6, 8]})
        self.assertEqual(results[5], {"$type": "Vector2", "args": [3, 4]})
        self.assertEqual(results[6], 5)
        self.assertIs(results[8], True)
        self.assertEqual(results[9]["args"], [6, 8])
        self.assertEqual(results[10:13], [81, "A", 3])
        self.assertEqual(results[14], {"$type": "Vector3", "args": [0, 0, 0]})
        self.assertEqual(results[16], "Window")

    def test_typed_values_collections_and_64bit_precision(self):
        values = [
            {"$type": "Array", "element": "int", "args": [5, 7]},
            {"$type": "Dictionary", "key": "int", "value": "String", "args": [[42, "ok"]]},
            {"$type": "PackedInt64Array", "args": ["9223372036854775807", "-9223372036854775808"]},
            {"$type": "PackedByteArray", "args": [0, 128, 255]},
            {"$type": "float", "args": ["inf"]},
            {"$type": "int", "args": ["9223372036854775807"]},
            {"$type": "StringName", "args": ["Example"]},
            {"$type": "NodePath", "args": ["Other:position"]},
        ]
        out = self.batch(*[{"op": "value", "value": v} for v in values], typed=True)["results"]
        self.assertEqual(out, values)
        out = self.batch(
            {"op": "value", "value": values[1], "as": "map"},
            {"op": "put", "on": "map", "key": 99, "value": "new"},
            {"op": "index", "on": "map", "key": 99},
            {"op": "value", "value": values[0], "as": "list"},
            {"op": "put", "on": "list", "key": 1, "value": 15},
            {"op": "index", "on": "list", "key": 1},
        )["results"]
        self.assertEqual(out[2], "new")
        self.assertEqual(out[5], 15)

    def test_handle_ownership_and_stale_node(self):
        self.call("game_start")
        other = Client(self.root, "second")
        self.addCleanup(other.close)
        result = self.batch(
            {"op": "node", "node": "Title", "keep": True},
            {"op": "new", "class": "Curve", "keep": True},
            target="game",
        )
        label = result["handles"]["0"]
        curve = result["handles"]["1"]
        self.batch(
            {
                "op": "call",
                "on": curve,
                "method": "add_point",
                "args": [{"$type": "Vector2", "args": [0.5, 0.3]}],
            },
            target="game",
        )
        other.call("native_batch", target="game", ops=[{"op": "ref", "on": curve}], expect_error=True)
        self.assertEqual(
            self.batch({"op": "get", "on": curve, "property": "point_count"}, target="game")["results"],
            [1],
        )
        self.call("game_control", action="reload")
        self.batch({"op": "get", "on": label, "property": "text"}, target="game", expect_error=True)
        self.assertEqual(
            self.call("native_handles", target="game", action="release", handles=[label, curve])[
                "released"
            ],
            2,
        )
        self.batch({"op": "ref", "on": curve}, target="game", expect_error=True)
        self.assertEqual(self.call("native_handles", target="game", action="list")["items"], [])
        self.call("live_stop", target="game")

    def test_signal_watch_callable_and_release(self):
        self.call("game_start")
        result = self.batch(
            {"op": "node", "node": "Title", "as": "label"},
            {
                "op": "value",
                "value": {"$type": "Callable", "args": [{"$ref": "label"}, "set_text"]},
                "as": "setter",
            },
            {"op": "call", "on": "setter", "method": "call", "args": ["changed"]},
            {"op": "get", "on": "label", "property": "text"},
            {"op": "watch", "signal": "renamed"},
            {"op": "call", "method": "set_name", "args": ["Stage"]},
            target="game",
        )
        self.assertEqual(result["results"][3], "changed")
        watch = result["results"][4]
        events = self.call("native_handles", action="events", target="game")["events"]
        self.assertEqual([(e["watch"], e["signal"]) for e in events], [(watch, "renamed")])
        self.call("native_handles", action="release", target="game", handles=[watch])
        self.batch({"op": "call", "method": "set_name", "args": ["Stage2"]}, target="game")
        self.assertEqual(self.call("native_handles", action="events", target="game")["events"], [])
        self.call("live_stop", target="game")

    def test_builtin_object_and_rid_ids_round_trip_in_process(self):
        self.call("game_start")
        out = self.batch(
            {"op": "node", "node": "Title", "as": "label"},
            {"op": "call", "on": "label", "method": "get_instance_id", "as": "id"},
            {"op": "utility", "method": "instance_from_id", "args": [{"$ref": "id"}], "as": "found"},
            {"op": "utility", "method": "is_same", "args": [{"$ref": "label"}, {"$ref": "found"}]},
            {"op": "call", "on": "label", "method": "get_canvas_item", "as": "item"},
            {"op": "call", "on": "item", "method": "get_id", "as": "base"},
            {"op": "utility", "method": "rid_from_int64", "args": [{"$ref": "base"}], "as": "rid"},
            {"op": "operator", "method": "==", "args": [{"$ref": "rid"}, {"$ref": "item"}]},
            target="game",
        )["results"]
        self.assertIs(out[3], True)
        self.assertTrue(out[4]["valid"])
        self.assertIs(out[7], True)
        self.call("live_stop", target="game")

    def test_rid_across_requests_and_explicit_native_free(self):
        self.call("game_start")
        server = {"op": "service", "service": "PhysicsServer2D", "as": "physics"}
        result = self.batch(
            server,
            {"op": "call", "on": "physics", "method": "circle_shape_create", "keep": True},
            target="game",
        )
        self.assertTrue(result["results"][1]["valid"])
        rid = result["handles"]["1"]
        response = self.batch(
            server,
            {"op": "call", "on": "physics", "method": "shape_set_data", "args": [{"$handle": rid}, 3.5]},
            {"op": "call", "on": "physics", "method": "shape_get_data", "args": [{"$handle": rid}]},
            {"op": "call", "on": "physics", "method": "free_rid", "args": [{"$handle": rid}]},
            target="game",
        )
        self.assertEqual(response["results"][2], 3.5)
        self.call("native_handles", action="release", target="game", handles=[rid])
        self.call("live_stop", target="game")

    def test_fallback_with_live_handle_revision_guard_and_audit(self):
        path = "game_rule.gd"
        text = (
            "@tool\nextends RefCounted\n"
            "func run(tree, _scene, _editor, data):\n"
            "\tawait tree.process_frame\n"
            "\treturn {'reward':data.title.text.length()*7+2}\n"
        )
        rev = self.call("file_write", path=path, content=text, expected="new")["revision"]
        self.call("game_start")
        title = self.batch({"op": "node", "node": "Title", "keep": True}, target="game")["handles"]["0"]
        args = dict(
            path=path,
            expected=rev,
            target="game",
            data={"title": {"$handle": title}},
            keep=True,
            missing_api="Custom project reward calculation based on the displayed title",
        )
        out = self.call("script_task", **args)
        self.assertEqual(out["value"], {"reward": 65})
        points = self.batch({"op": "index", "on": out["handle"], "key": "reward"}, target="game")
        self.assertEqual(points["results"], [65])
        self.assertEqual(
            self.call("logs", trace=out["trace"], source="fallback")["entries"][0]["revision"], rev
        )
        self.call("file_write", path=path, content=text + "\n", expected=rev)
        self.assertEqual(
            self.call("script_task", expect_error=True, **args)["error"]["code"], "CONFLICT"
        )
        self.call("live_stop", target="game")

    def test_virtual_callback_runs_through_godot_lifecycle(self):
        body = """@tool
extends RefCounted

class Gate extends Node:
    var code: int
    func _ready():
        set_meta("gate_id", code)

func run(_tree, scene, _editor, data):
    var gate = Gate.new()
    gate.code = data.code
    gate.name = "Gate"
    scene.add_child(gate)
    return gate
"""
        rev = self.call("file_write", path="gate.gd", expected="new", content=body)["revision"]
        self.call("game_start")
        route = self.call(
            "api_audit", target="game", **{"class": "Node"}, filter="_ready", route="callback"
        )
        self.assertIn("_ready", [x["name"] for x in route["items"]])
        self.batch({"op": "call", "method": "_ready"}, target="game", expect_error=True)
        task = self.call(
            "script_task",
            target="game",
            path="gate.gd",
            expected=rev,
            keep=True,
            missing_api="Custom _ready override initializes the project's gate ID",
            data={"code": 9007199254740993},
        )
        out = self.batch(
            {"op": "call", "on": task["handle"], "method": "get_meta", "args": ["gate_id"]},
            target="game",
        )
        self.assertEqual(out["results"], [{"$type": "int", "args": ["9007199254740993"]}])
        self.call("live_stop", target="game")

    def test_invalid_operation_never_executes_remaining_calls(self):
        self.call("game_start")
        self.batch(
            {"op": "node", "node": "Title", "as": "label"},
            {"op": "call", "on": "label", "method": "set_text", "args": []},
            {"op": "set", "on": "label", "props": {"text": "wrong"}},
            target="game",
            expect_error=True,
        )
        actual = self.call("live_tree", target="game", node="Title", properties=["text"])
        self.assertEqual(actual["nodes"][0]["props"]["text"], "Godot MCP")
        self.batch({"op": "utility", "method": "pow(3,3)", "args": []}, expect_error=True)
        self.batch({"op": "new", "class": "Node", "keep": True}, expect_error=True)
        self.batch({"op": "service", "service": "EditorInterface"}, target="game", expect_error=True)
        self.call("live_stop", target="game")

    def test_engine_error_stops_batch_and_discards_only_new_handles(self):
        self.call("game_start")
        previous = self.batch({"op": "ref", "on": "root", "keep": True}, target="game")["handles"]["0"]
        response = self.batch(
            {"op": "watch", "signal": "renamed"},
            {"op": "node", "node": "Title", "keep": True, "as": "t"},
            {"op": "utility", "method": "push_error", "args": ["intentional error"]},
            {"op": "set", "on": "t", "props": {"text": "wrong"}},
            target="game",
            expect_error=True,
        )
        actual = self.call("live_tree", target="game", node="Title", properties=["text"])
        self.assertEqual(actual["nodes"][0]["props"]["text"], "Godot MCP")
        self.assertIn("Operation 2", response["error"]["message"])
        entries = self.call("logs", trace=response["trace"], source="native")["entries"]
        self.assertEqual([x["index"] for x in entries[0]["steps"]], [0, 1, 2])
        self.assertEqual(entries[0]["steps"][2]["operation"], "utility.push_error")
        self.assertNotIn("intentional error", str(entries))
        retained = self.call("native_handles", target="game", action="list")["items"]
        self.assertEqual([x["handle"] for x in retained], [previous])
        self.call("live_stop", target="game")

    def test_signal_backpressure_and_drain(self):
        self.call("game_start")
        self.batch({"op": "watch", "signal": "renamed"}, target="game")
        for start in range(0, 140, 70):
            self.batch(
                *[
                    {"op": "call", "method": "set_name", "args": ["Stage%d" % index]}
                    for index in range(start, start + 70)
                ],
                target="game",
            )
        result = self.call("native_handles", target="game", action="events")
        self.assertEqual((len(result["events"]), result["dropped"]), (128, 12))
        drained = self.call("native_handles", target="game", action="events")
        self.assertEqual((drained["events"], drained["dropped"]), ([], 0))
        self.call("live_stop", target="game")

    def test_all_builtin_constructors_report_their_native_type(self):
        manifest = self.dump_api()
        builtins = manifest["builtin_classes"]
        types = next(x["values"] for x in manifest["global_enums"] if x["name"] == "Variant.Type")
        ids = [item["value"] for item in types if item["name"] not in ("TYPE_OBJECT", "TYPE_MAX")]
        self.assertEqual(len(ids), len(builtins))
        ops = [{"op": "construct", "class": c["name"], "as": "default" + c["name"]} for c in builtins]
        expected = []
        for kind, type_id in zip(builtins, ids):
            name = kind["name"]
            values = {
                "String": "#FF0000" if name == "Color" else "1",
                "Variant": None,
                "Object": {"$ref": "window"},
                "Vector3": {"$type": "Vector3", "args": [1, 0, 0]},
            }
            if name in ("Callable", "Signal"):
                values["StringName"] = {
                    "$type": "StringName",
                    "args": ["get_class" if name == "Callable" else "renamed"],
                }
            for ctor in kind["constructors"]:
                args = [
                    values.get(a["type"], {"$ref": "default" + a["type"]})
                    for a in ctor.get("arguments", [])
                ]
                if name in ("Plane", "Basis") and len(args) == 3:
                    args = [
                        {"$type": "Vector3", "args": xyz} for xyz in ([1, 0, 0], [0, 1, 0], [0, 0, 1])
                    ]
                ops.extend(
                    [
                        {
                            "op": "construct",
                            "class": name,
                            "args": args,
                            "as": "item",
                            "return_value": False,
                        },
                        {"op": "utility", "method": "typeof", "args": [{"$ref": "item"}]},
                    ]
                )
                expected.append(type_id)
        self.assertEqual(self.batch(*ops)["results"][len(builtins) + 1 :: 2], expected)
        bounds = self.batch(
            {"op": "value", "value": -9223372036854775808}, {"op": "value", "value": 9223372036854775807}
        )
        self.assertEqual(
            bounds["results"],
            [
                {"$type": "int", "args": ["-9223372036854775808"]},
                {"$type": "int", "args": ["9223372036854775807"]},
            ],
        )

    def test_every_operator_and_callable_on_builtin(self):
        results = {
            "!=": True,
            "%": 1,
            "&": 2,
            "*": 14,
            "**": 49,
            "+": 9,
            "-": 5,
            "/": 3,
            "<": False,
            "<<": 28,
            "<=": False,
            "==": False,
            ">": True,
            ">=": True,
            ">>": 1,
            "^": 5,
            "and": True,
            "in": True,
            "not": False,
            "or": True,
            "unary+": 7,
            "unary-": -7,
            "xor": False,
            "|": 7,
            "~": -8,
        }
        exported = {
            op["name"] for c in self.dump_api()["builtin_classes"] for op in c.get("operators", [])
        }
        self.assertEqual(exported, set(results))
        ops = [
            {
                "op": "operator",
                "method": key,
                "args": (
                    [7]
                    if key in ("unary+", "unary-", "~", "not")
                    else [7, [7]] if key == "in" else [7, 2]
                ),
            }
            for key in results
        ]
        ops += [
            {
                "op": "static",
                "class": "Callable",
                "method": "create",
                "args": ["abc", "length"],
                "as": "size",
            },
            {"op": "call", "on": "size", "method": "call"},
        ]
        out = self.batch(*ops)["results"]
        self.assertEqual(out[:-2], list(results.values()))
        self.assertEqual(out[-1], 3)

    def test_native_profile_is_searchable_and_excludes_payloads(self):
        result = self.batch(
            *[{"op": "value", "value": "my text", "as": "s"}] * 24,
            {"op": "call", "on": "s", "method": "length"},
        )
        found = self.call("logs", trace=result["trace"], source="native", contains="length")
        self.assertEqual(found["matches"], 1)
        step = found["entries"][0]["steps"][0]
        self.assertEqual((step["index"], step["operation"]), (24, "call.length"))
        self.assertGreaterEqual(step["us"], 0)
        self.assertNotIn("my text", str(self.call("logs", trace=result["trace"])))

    def test_operator_overload_result_types(self):
        manifest = self.dump_api()
        builtins = manifest["builtin_classes"]
        types = next(x["values"] for x in manifest["global_enums"] if x["name"] == "Variant.Type")
        ids = [item["value"] for item in types if item["name"] not in ("TYPE_OBJECT", "TYPE_MAX")]
        type_ids = dict(zip([c["name"] for c in builtins], ids))
        setup = [{"op": "construct", "class": name, "as": "var" + name} for name in type_ids]
        # Nonzero divisors, a valid rotation and a single substitution for String formatting.
        data = {name: {"$ref": "var" + name} for name in type_ids}
        data.update(
            {
                "Object": {"$ref": "window"},
                "int": 2,
                "float": 2.0,
                "Variant": None,
                "Color": {"$type": "Color", "args": [1, 1, 1, 1]},
                "Array": [1],
                "String": "%s",
                "StringName": {"$type": "StringName", "args": ["%s"]},
            }
        )
        for dim in (2, 3, 4):
            for name in ("Vector%d" % dim, "Vector%di" % dim):
                data[name] = {"$type": name, "args": [1] * dim}
        cases = [(c["name"], op) for c in builtins for op in c.get("operators", [])]
        for start in range(0, len(cases), 220):
            chunk = cases[start : start + 220]
            ops = setup.copy()
            for name, op in chunk:
                args = [data[name]]
                if "right_type" in op:
                    args.append(data[op["right_type"]])
                ops.extend(
                    [
                        {
                            "op": "operator",
                            "method": op["name"],
                            "args": args,
                            "as": "v",
                            "return_value": False,
                        },
                        {"op": "utility", "method": "typeof", "args": [{"$ref": "v"}]},
                    ]
                )
            with self.subTest(start=start):
                actual = self.batch(*ops)["results"][len(setup) + 1 :: 2]
                self.assertEqual(len(actual), len(chunk))
                for result, (name, op) in zip(actual, chunk):
                    self.assertEqual(result, type_ids[op["return_type"]], (name, op))

    def test_builtin_constants_and_global_enums(self):
        manifest = self.dump_api()
        names = [
            (kind["name"], item["name"])
            for kind in manifest["builtin_classes"]
            for item in kind.get("constants", [])
        ]
        names += [("Vector2", "AXIS_Y"), ("@GlobalScope", "INT64_MIN"), ("@GlobalScope", "TYPE_VECTOR3")]
        out = self.batch(*[{"op": "constant", "class": owner, "name": name} for owner, name in names])[
            "results"
        ]
        values = dict(zip(names, out))
        for kind, name in names[:-3]:
            self.assertEqual(values[kind, name]["$type"], kind)
        self.assertEqual(values["Vector2", "INF"]["args"], ["inf", "inf"])
        self.assertEqual(values["Color", "RED"]["args"], [1, 0, 0, 1])
        self.assertEqual(out[-3:], [1, {"$type": "int", "args": ["-9223372036854775808"]}, 9])
        self.batch(
            {"op": "constant", "class": "Color", "name": "RED", "_literal": "1"}, expect_error=True
        )

    def test_editor_restart_invalidates_old_handles(self):
        self.start_editor()
        old = self.call("live_status", target="editor")["session"]
        ref = self.batch({"op": "ref", "on": "editor", "keep": True}, target="editor")["handles"]["0"]
        self.call("editor", action="restart")
        self.assertNotEqual(self.call("live_status", target="editor")["session"], old)
        self.batch({"op": "ref", "on": ref}, target="editor", expect_error=True)
        self.call("live_stop", target="editor")

    def test_public_expression_file_access_and_object_lifetime(self):
        out = self.batch(
            {"op": "new", "class": "Expression", "as": "calc"},
            {"op": "call", "on": "calc", "method": "parse", "args": ["clamp($0 * 2, 0, 100)"]},
            {"op": "call", "on": "calc", "method": "execute", "args": [[23]]},
            {
                "op": "static",
                "class": "FileAccess",
                "method": "get_file_as_string",
                "args": ["res://lab.gd"],
            },
        )
        self.assertEqual(out["results"][2], 46)
        self.assertEqual(out["results"][3], (self.root / "lab.gd").read_text())
        self.batch(
            {
                "op": "static",
                "class": "FileAccess",
                "method": "get_file_as_string",
                "args": ["../outside.gd"],
            },
            expect_error=True,
        )
        self.call("game_start")
        h = self.batch({"op": "new", "class": "Node2D", "keep": True}, target="game")["handles"]["0"]
        self.batch({"op": "call", "method": "free"}, target="game", expect_error=True)
        self.batch({"op": "call", "on": h, "method": "free"}, target="game")
        self.batch({"op": "ref", "on": h}, target="game", expect_error=True)
        self.assertEqual(self.call("live_status", target="game")["scene"], "res://lab.tscn")
        self.call("live_stop", target="game")
