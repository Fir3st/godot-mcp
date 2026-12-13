"""Project boundary and optimistic writes shared by all stdio clients."""

import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time
from fnmatch import fnmatchcase


class Failure(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.data = {"code": code, "message": message, **details}


BLOCK = re.compile(
    r"^\.|\.env$|\.(pem|key|p12|pfx|crt|cer|csr|jks|der|p8|pub|sqlite3?|db)$|"
    r"^id_(rsa|dsa|ecdsa|ed25519)|authorized_keys|known_hosts|secret|token|credential|"
    r"cert|crt|csr|keystore|truststore|vault|private|pass|enc|^export_presets\.cfg$|"
    r"^(node_modules|__pycache__)$",
    re.I,
)
TEXT = {
    ".godot",
    ".gd",
    ".gdshader",
    ".gdshaderinc",
    ".tscn",
    ".tres",
    ".cfg",
    ".gdextension",
    ".json",
    ".csv",
    ".xml",
    ".txt",
    ".md",
    ".svg",
    ".cs",
    ".po",
    ".translation.txt",
    ".glsl",
    ".import",
    ".uid",
}
LIMIT = 4 * 1024 * 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, prefix=".gdmcp-") as tmp:
        try:
            tmp.write(data)
            tmp.flush()
            if path.exists():
                os.fchmod(tmp.fileno(), stat.S_IMODE(path.stat().st_mode))
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


@contextlib.contextmanager
def lock(path, timeout=15):
    deadline = time.monotonic() + timeout
    with path.open("a") as out:
        while True:
            try:
                fcntl.flock(out, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Failure("BUSY", "Another agent is using the project. Retry later.")
                time.sleep(0.025)
        yield


def snapshot(path):
    if not path.exists():
        return None, "new"
    if not path.is_file() or path.stat().st_size > LIMIT:
        raise Failure("SIZE", "Expected a regular file up to 4 MiB.")
    data = path.read_bytes()
    return data, digest(data)


def verify(path, expected):
    data, actual = snapshot(path)
    if actual != expected:
        raise Failure("CONFLICT", "Re-read before editing. Revision changed.", actual=actual)
    return data


class Project:
    def __init__(self, folder):
        self.root = Path(folder).expanduser().resolve(strict=True)
        for part in (".godot", ".godot/gdmcp"):
            directory = self.root / part
            if directory.is_symlink():
                raise Failure("PATH", "Unsafe Godot cache directory")
            directory.mkdir(mode=0o700, exist_ok=True)
        self.state = directory
        if directory.stat().st_uid != os.getuid():
            raise Failure("PATH", "Bridge directory must be owned by this user")
        directory.chmod(0o700)
        self.config = self.path("project.godot")
        self.guard = directory / "project.lock"

    def path(self, value, *, text=False):
        if not isinstance(value, str):
            raise Failure("PATH", "Expected a res:// path")
        parts = value.removeprefix("res://").split("/")
        p = self.root
        for part in parts:
            if not part or BLOCK.search(part) or any(c in part for c in "\\:\0\n\r"):
                raise Failure("PATH", "Hidden, sensitive or invalid path")
            p /= part
            if p.is_symlink() or (p.is_file() and p.stat().st_nlink > 1):
                raise Failure("PATH", "Linked paths are excluded")
        if text and p.suffix.lower() not in TEXT:
            raise Failure("PATH", "Not a supported project text format")
        if p.is_relative_to(self.root / "addons/godot_mcp"):
            raise Failure("PATH", "Managed addon. Use editor_install.")
        return p

    def res(self, p):
        return "res://" + p.relative_to(self.root).as_posix()

    def init(self, name, renderer):
        if self.config.exists():
            raise Failure("EXISTS", "project.godot already exists")
        data = (
            "config_version=5\n\n[application]\nconfig/name="
            + json.dumps(name, ensure_ascii=False)
            + '\nconfig/features=PackedStringArray("4.8")\n\n[rendering]\n'
            + "renderer/rendering_method="
            + json.dumps(renderer)
            + "\n"
        )
        return self.write("project.godot", data, "new")

    def read(self, path, start=1, lines=400):
        p = self.path(path, text=True)
        raw, revision = snapshot(p)
        if raw is None:
            raise Failure("MISSING", "File does not exist")
        content = raw.decode().splitlines(keepends=True)
        part = "".join(content[start - 1 : start - 1 + lines])
        if len(part.encode()) > 1024 * 1024:
            raise Failure("SIZE", "Read fewer lines (1 MiB per reply)")
        return dict(path=self.res(p), revision=revision, start=start, total=len(content), content=part)

    def write(self, path, content, expected):
        p = self.path(path, text=True)
        data = content.encode()
        if len(data) > LIMIT:
            raise Failure("SIZE", "Write exceeds 4 MiB")
        verify(p, expected)
        atomic(p, data)
        return dict(path=self.res(p), revision=digest(data), previous=expected, bytes=len(data))

    def patch(self, path, edits, expected):
        data = verify(self.path(path, text=True), expected)
        if data is None:
            raise Failure("MISSING", "Patch requires an existing file")
        content = data.decode()
        for i, edit in enumerate(edits):
            if content.count(edit["old"]) != 1:
                raise Failure("MATCH", "Expected a unique literal match", index=i)
            content = content.replace(edit["old"], edit["new"], 1)
        return self.write(path, content, expected)

    def remove(self, path, expected, destination=None):
        p = self.path(path, text=True)
        if p == self.config:
            raise Failure("PATH", "Cannot move or delete project.godot")
        if verify(p, expected) is None:
            raise Failure("MISSING", "File not found")
        if destination:
            target = self.path(destination, text=True)
            verify(target, "new")
            target.parent.mkdir(parents=True, exist_ok=True)
            p.rename(target)
        else:
            p.unlink()
        return dict(previous=expected, path=path, destination=destination)

    def files(self, pattern="*", query=None, offset=0, limit=100):
        """Stable traversal, literal search, paged by match. No agent-supplied regex."""
        items = []
        matches = skipped = 0
        for base, dirs, names in os.walk(self.root):
            folder = Path(base)
            dirs[:] = sorted(
                d
                for d in dirs
                if not BLOCK.search(d)
                and not (folder / d).is_symlink()
                and folder / d != self.root / "addons/godot_mcp"
            )
            for name in sorted(names):
                if BLOCK.search(name):
                    continue
                p = folder / name
                rel = p.relative_to(self.root).as_posix()
                if not fnmatchcase(rel, pattern) or p.is_symlink() or not p.is_file():
                    continue
                info = p.stat()
                if info.st_nlink > 1:
                    continue
                if query is None:
                    found = [{"path": self.res(p), "bytes": info.st_size}]
                else:
                    if p.suffix.lower() not in TEXT:
                        continue
                    if info.st_size > LIMIT:
                        skipped += 1
                        continue
                    found = self._find(p, query)
                for hit in found:
                    matches += 1
                    if matches <= offset:
                        continue
                    if len(items) == limit:
                        return dict(items=items, next=offset + limit, skipped_large=skipped)
                    items.append(hit)
        return dict(items=items, next=None, skipped_large=skipped)

    def _find(self, path, query):
        needle = query.casefold()
        with path.open(errors="replace") as f:
            for n, line in enumerate(f, 1):
                pos = line.casefold().find(needle)
                if pos >= 0:
                    yield dict(
                        path=self.res(path), line=n, text=line[max(0, pos - 100) : pos + 300].rstrip()
                    )
