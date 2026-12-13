"""Windowed integration test. Explicit invocation on a desktop with a GPU."""

import base64
import struct
import unittest
from test_studio import Studio


class Capture(unittest.TestCase):
    setUp = Studio.setUp

    def capture(self, target, view):
        image = self.a.rpc(
            "tools/call",
            {"name": "capture", "arguments": {"target": target, "view": view, "width": 320}},
        )
        self.assertFalse(image["isError"], image["content"][0])
        png = base64.b64decode(image["content"][1]["data"], validate=True)
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        return png

    def test_editor_viewport(self):
        self.call("editor_install", expected=self.call("project_info")["revision"])
        self.call("editor_start", headless=False)
        self.call("editor", action="open", path="lab.tscn")
        self.call("editor", action="screen", screen="2D")
        self.assertEqual(struct.unpack(">I", self.capture("editor", "2d")[16:20])[0], 320)
        self.call("live_stop", target="editor")

    def test_windowed_frame(self):
        self.call("game_start", headless=False)
        self.call("game_control", action="wait", frames=5)
        png = self.capture("game", "window")
        self.assertEqual(struct.unpack(">II", png[16:24]), (320, 180))
        self.call("game_input", events=[{"action": "ui_accept", "pressed": True, "frames": 2}])
        self.assertNotEqual(png, self.capture("game", "window"))
        self.call("live_stop", target="game")


if __name__ == "__main__":
    unittest.main(defaultTest="Capture", verbosity=2)
