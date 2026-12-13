"""Cross-process journal. Sequence numbers are stable across log rotations."""

from collections import Counter, deque
from datetime import datetime, timezone
import json
import re
import time
from uuid import uuid4

from project import lock

LEVELS = ("debug", "info", "notice", "warning", "error", "critical", "alert", "emergency")
ANSI = re.compile(r"\x1b\[[\d;]*[a-zA-Z]")
SENSITIVE = re.compile(
    r"(?i)(?:bearer\s+|api[_-]?key|authorization|access[_-]?token|password|"
    r"secret|private key|://[^/\s]+:[^/\s]+@|eyJ[A-Za-z0-9_-]+\.)"
)
LOCATION = re.compile(r"(res://[^()\n]+?):(\d+)")
MAX_LOG = 4 * 1024 * 1024
COPIES = 4


def clean(text):
    text = ANSI.sub("", text).strip()
    if SENSITIVE.search(text):
        return "[redacted]"
    return text if len(text) <= 4096 else text[:4096] + "… [truncated]"


def severity(text):
    if re.search(r"(?i)(?:^|\s)(?:(?:script|parse|shader|compile) )?(?:error|fatal):", text):
        return "error"
    if re.search(r"(?i)\bwarning:", text):
        return "warning"
    return "info"


class Journal:
    def __init__(self, state, agent):
        self.agent = clean(agent)[:80]
        self.session = uuid4().hex[:12]
        self.guard = state / "journal.lock"
        self.paths = [state / f"events.{n}.jsonl" for n in range(COPIES)]
        self.publish = None

    def append(self, source, message, level="info", **fields):
        return self.batch([dict(source=source, message=message, level=level, **fields)])[0]

    def batch(self, entries):
        if not entries:
            return []
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        for entry in entries:
            entry.update(time=now, agent=self.agent, session=self.session)
            entry["message"] = clean(entry["message"])
            match = LOCATION.search(entry["message"])
            if match:
                entry.update(file=match[1], line=int(match[2]))
        with lock(self.guard):
            with self.guard.open("r+") as index:
                last = int(index.read() or 0)
                for seq, entry in enumerate(entries, last + 1):
                    entry["id"] = seq
                index.seek(0)
                index.write(str(last + len(entries)))
            path = self.paths[0]
            raw = b"".join((json.dumps(e, ensure_ascii=False) + "\n").encode() for e in entries)
            if path.exists() and path.stat().st_size + len(raw) > MAX_LOG:
                for i in range(COPIES - 1, 0, -1):
                    if self.paths[i - 1].exists():
                        self.paths[i - 1].replace(self.paths[i])
            with path.open("ab") as log:
                log.write(raw)
        if self.publish:
            for entry in entries:
                self.publish(entry)
        return entries

    def query(
        self,
        after=None,
        level="debug",
        source=None,
        trace=None,
        agent=None,
        tool=None,
        session=None,
        contains=None,
        limit=100,
        summary=False,
        wait_ms=0,
    ):
        deadline = time.monotonic() + wait_ms / 1000
        while True:
            result = self._scan(
                after, level, source, trace, agent, session, tool, contains, limit, summary
            )
            if result["matches"] or time.monotonic() >= deadline:
                return result
            # Wait on a small counter, not a rescan of the entire journal.
            while time.monotonic() < deadline:
                time.sleep(0.1)
                with lock(self.guard):
                    if int(self.guard.read_text() or 0) > result["latest"]:
                        break

    def _scan(self, after, level, source, trace, agent, session, tool, contains, limit, summary):
        entries = deque(maxlen=limit)
        levels, sources, issues = Counter(), Counter(), Counter()
        durations = {}
        oldest = None
        total = damaged = 0
        # Keeping file descriptors open preserves the snapshot even during rotation.
        with lock(self.guard):
            latest = int(self.guard.read_text() or 0)
            streams = [p.open("rb") for p in reversed(self.paths) if p.exists()]
        try:
            for stream in streams:
                for raw in stream:
                    try:
                        event = json.loads(raw)
                    except (ValueError, UnicodeError):
                        damaged += 1
                        continue
                    n = event["id"]
                    oldest = oldest or n
                    if n > latest:
                        break
                    if after is not None and n <= after:
                        continue
                    if LEVELS.index(event["level"]) < LEVELS.index(level):
                        continue
                    if any(
                        value and event.get(k) != value
                        for k, value in (
                            ("source", source),
                            ("trace", trace),
                            ("agent", agent),
                            ("session", session),
                            ("tool", tool),
                        )
                    ):
                        continue
                    if contains and contains.casefold() not in event["message"].casefold():
                        continue
                    total += 1
                    if summary:
                        levels[event["level"]] += 1
                        sources[event["source"]] += 1
                        if event["level"] in ("error", "warning"):
                            issues[event["message"][:300]] += 1
                        if "duration_ms" in event:
                            stat = durations.setdefault(
                                event["tool"], {"calls": 0, "max_ms": 0, "sum_ms": 0}
                            )
                            stat["calls"] += 1
                            stat["sum_ms"] += event["duration_ms"]
                            stat["max_ms"] = max(stat["max_ms"], event["duration_ms"])
                    elif after is None or len(entries) < limit:
                        entries.append(event)
        finally:
            for stream in streams:
                stream.close()
        cursor = entries[-1]["id"] if after is not None and total > limit and not summary else latest
        result = dict(
            matches=total,
            latest=latest,
            oldest=oldest,
            cursor=cursor,
            damaged=damaged,
            gap=bool(oldest and after is not None and after < oldest - 1),
        )
        if summary:
            return dict(
                result, levels=levels, sources=sources, issues=issues.most_common(20), tools=durations
            )
        return dict(result, entries=list(entries), more=total > limit)
