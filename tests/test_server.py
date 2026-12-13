from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

from client import Client, ROOT

sys.path.insert(0, str(ROOT / "src"))
from journal import Journal


class Protocol(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.a = Client(self.root, "builder")
        self.addCleanup(self.a.close)
        self.a.call("project_init", name="Game")

    def test_discovery_and_invalid_arguments(self):
        self.assertIn("tools", self.a.handshake["capabilities"])
        catalog = {t["name"]: t for t in self.a.rpc("tools/list")["tools"]}
        self.assertNotIn("gdscript", catalog)
        self.assertIn("missing_api", catalog["script_task"]["inputSchema"]["required"])
        self.assertTrue(catalog["files"]["annotations"]["readOnlyHint"])
        guide = self.a.rpc("resources/read", {"uri": "godot://guide"})
        self.assertIn("native_batch", guide["contents"][0]["text"])
        result = self.a.call(
            "scene_edit",
            expect_error=True,
            path="level.tscn",
            expected="new",
            root_class="Node",
            ops=[{"op": "add", "name": "wrong"}],
        )
        self.assertEqual(result["error"]["code"], "ARGS")
        self.assertFalse((self.root / "level.tscn").exists())

    def test_path_escape_and_failed_patch_leave_original_unchanged(self):
        (self.root / "data").mkdir()
        (self.root / "alias").symlink_to(self.root / "data", target_is_directory=True)
        for path in [
            "../escape.gd",
            "/abs.gd",
            "res://a/../file.gd",
            "alias/x.gd",
            "res://.hidden/x.gd",
        ]:
            with self.subTest(path=path):
                result = self.a.call(
                    "file_write", expect_error=True, path=path, content="x", expected="new"
                )
                self.assertEqual(result["error"]["code"], "PATH")
        rev = self.a.call("file_write", path="test.txt", content="aaa\nX\nX", expected="new")["revision"]
        result = self.a.call(
            "file_patch",
            expect_error=True,
            path="test.txt",
            expected=rev,
            edits=[{"old": "aaa", "new": "first"}, {"old": "X", "new": "changed"}],
        )
        self.assertEqual(result["error"]["code"], "MATCH")
        self.assertEqual((self.root / "test.txt").read_text(), "aaa\nX\nX")

    def test_two_writers_share_a_revision_and_lease(self):
        other = Client(self.root, "reviewer")
        self.addCleanup(other.close)
        (self.root / "level.gd").write_text("extends Node\n")
        rev = hashlib.sha256(b"extends Node\n").hexdigest()

        def write(c, kind):
            return c.rpc(
                "tools/call",
                {
                    "name": "file_write",
                    "arguments": {
                        "path": "level.gd",
                        "content": "extends " + kind + "\n",
                        "expected": rev,
                    },
                },
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            one = pool.submit(write, self.a, "Node2D")
            two = pool.submit(write, other, "Node3D")
            results = [one.result(), two.result()]
        self.assertEqual(sum(r["isError"] for r in results), 1)
        self.assertEqual(
            next(r for r in results if r["isError"])["structuredContent"]["error"]["code"], "CONFLICT"
        )
        content = (self.root / "level.gd").read_text()
        self.assertIn(content, ["extends Node2D\n", "extends Node3D\n"])
        self.a.call("project_lease", action="acquire")
        new = other.call("file_read", path="level.gd")
        self.assertEqual(new["content"], content)
        self.assertEqual(
            other.call("file_delete", expect_error=True, path="level.gd", expected=new["revision"])[
                "error"
            ]["code"],
            "RESERVED",
        )
        self.a.call("project_lease", action="release")
        other.call("file_move", path="level.gd", destination="actors/new.gd", expected=new["revision"])
        self.assertEqual(
            self.a.call("files", pattern="*.gd", query="extends")["items"][0]["path"],
            "res://actors/new.gd",
        )

    def test_forward_cursor_and_summary(self):
        self.a.call("file_read", expect_error=True, path="missing.gd")
        first = self.a.call("logs", after=0, limit=1)
        second = self.a.call("logs", after=first["cursor"], limit=1)
        self.assertEqual(second["entries"][0]["id"], first["entries"][0]["id"] + 1)
        self.assertTrue(second["more"])
        summary = self.a.call("logs", summary=True)
        self.assertEqual(summary["levels"]["error"], 1)
        self.assertEqual(summary["tools"]["file_read"]["calls"], 1)


class LogRotation(unittest.TestCase):
    def test_rotation_retains_newest_and_reports_gap(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            journal = Journal(state, "qa")
            for n in range(160):
                journal.batch([dict(source="game", level="info", message="a" * 3900) for _ in range(32)])
            journal.append("game", "complete")
            logs = journal.query(after=0, limit=1, contains="complete")
            self.assertTrue(logs["gap"])
            self.assertEqual(logs["entries"][0]["id"], 5121)
            self.assertEqual(len(list(state.glob("*.jsonl"))), 4)
            self.assertLessEqual(max(p.stat().st_size for p in state.glob("*.jsonl")), 4 * 1024 * 1024)
