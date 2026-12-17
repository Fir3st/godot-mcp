"""macOS integration with the installed engine and a real rendering device."""

import base64
import os
import struct
import sys
import time
import unittest

import test_studio


@unittest.skipUnless(sys.platform == "darwin", "Godot 4.8 macOS embedded display")
class Background(unittest.TestCase):
    setUp = test_studio.Studio.setUp

    def frame(self, target="game", view="window"):
        reply = self.a.rpc(
            "tools/call", {"name": "capture", "arguments": {"target": target, "view": view}}
        )
        self.assertFalse(reply["isError"], reply["content"][0])
        png = base64.b64decode(reply["content"][1]["data"], validate=True)
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        return struct.unpack(">II", png[16:24]), png

    def test_game_captures_share_one_background_session(self):
        game = self.call("game_start")
        self.assertEqual(game["display"], "embedded")
        frames = []
        for i in range(20):
            if i == 10:
                self.call("game_input", events=[{"action": "ui_accept", "pressed": True, "frames": 2}])
            size, png = self.frame()
            self.assertEqual(size, (640, 360))
            frames.append(png)
        self.assertNotEqual(frames[0], frames[-1])
        self.assertEqual(self.call("game_call", node="Title", method="get_text")["value"], "Count 1")
        self.assertEqual(self.call("project_info")["game"]["pid"], game["pid"])
        self.call("live_stop", target="game")

    def test_no_hidpi_preserves_window_override_and_legacy_capture(self):
        project = self.root / "project.godot"
        project.write_text(
            project.read_text().replace(
                "[display]",
                "[display]\nwindow/dpi/allow_hidpi=false\n"
                "window/size/window_width_override=800\nwindow/size/window_height_override=500",
            )
        )
        game = self.call("game_start", headless=False, scene="lab.tscn")
        self.assertEqual(game["display"], "embedded")
        self.assertEqual(self.frame()[0], (800, 500))
        self.call("live_stop", target="game")

    def test_smoke_test_renderer_and_error_reporting(self):
        script = self.root / "lab.gd"
        script.write_text(
            'extends Node2D\nfunc _ready():\n'
            '\tprint(DisplayServer.get_name(), " ", get_viewport().size)\n'
            '\tif "fail" in OS.get_cmdline_user_args():\n\t\tpush_error("Lab fault")\n'
        )
        self.assertIn("headless", str(self.call("test_run", frames=3)["output"]))
        rendered = self.call("test_run", display="background", frames=3)
        self.assertIn("embedded (640, 360)", rendered["output"])
        failed = self.call("test_run", display="background", frames=3, args=["fail"], expect_error=True)
        self.assertEqual(failed["error"]["code"], "GODOT")
        self.assertIn("ERROR: Lab fault", failed["error"]["errors"])

    def test_cancel_stops_only_the_test_process(self):
        game = self.call("game_start")
        (self.root / "runner.gd").write_text(
            'extends SceneTree\nfunc _initialize():\n'
            '\tFileAccess.open("res://runner.pid",FileAccess.WRITE).store_string(str(OS.get_process_id()))\n'
        )
        request = {
            "name": "test_run",
            "arguments": {"display": "background", "path": "runner.gd", "timeout": 10},
        }
        self.a.send("tools/call", request, req="running")
        marker = self.root / "runner.pid"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not (marker.exists() and marker.stat().st_size):
            time.sleep(0.05)
        self.a.send("notifications/cancelled", {"requestId": "running"})
        pid = int(marker.read_text())
        self.assertEqual(self.call("live_status", target="game")["session"], game["session"])
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        self.assertEqual(self.frame()[0], (640, 360))
        self.call("live_stop", target="game")

    def test_editor_play_and_debugger_use_headless_child(self):
        marker = self.root / "mode.txt"
        (self.root / "lab.gd").write_text(
            'extends Node2D\nfunc _ready():\n'
            '\tFileAccess.open("res://mode.txt",FileAccess.WRITE).store_string(DisplayServer.get_name())\n'
        )
        self.call("editor_install", expected=self.call("project_info")["revision"])
        self.call("editor_start", dap_port=test_studio.port())
        self.call("editor", action="open", path="lab.tscn")
        for action in ("play", "play_current", "launch"):
            marker.write_text("")
            if action == "launch":
                self.call("debug", action="connect")
                self.call("debug", action="launch")
            else:
                self.call("editor", action=action)
            try:
                deadline = time.monotonic() + 5
                while not marker.stat().st_size and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertEqual(marker.read_text(), "headless", action)
            finally:
                if action == "launch":
                    self.call("debug", action="disconnect")
                else:
                    self.call("editor", action="stop_play")
        self.call("live_stop", target="editor")

    def test_idle_editor_and_restart(self):
        self.call("editor_install", expected=self.call("project_info")["revision"])
        editor = self.call("editor_start")
        self.assertEqual(editor["display"], "embedded")
        self.call("editor", action="open", path="lab.tscn")
        self.call("editor", action="screen", screen="2D")
        for view in ("window", "2d", "2d", "3d"):
            if view == "3d":
                self.call("editor", action="screen", screen="3D")
            time.sleep(0.3)
            size, _ = self.frame("editor", view)
            self.assertGreater(min(size), 100)
        restarted = self.call("editor", action="restart")
        self.assertEqual(restarted["display"], "embedded")
        self.assertNotEqual(editor["session"], restarted["session"])
        self.call("live_stop", target="editor")
