"""SQLite persistence: one table per entity, plus an append-only, hash-chained event log."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from . import models as m

STATE_DIR = ".dsp-spec"
M = TypeVar("M", bound=BaseModel)

TABLES: dict[type[BaseModel], str] = {
    m.Document: "document",
    m.Section: "section",
    m.Item: "item",
    m.Requirement: "requirement",
    m.Question: "question",
    m.Decision: "decision",
    m.Discovery: "discovery",
    m.DesignObject: "design_object",
    m.DesignObjectIn: "draft",
    m.Capture: "capture",
    m.Build: "build",
    m.Test: "test",
    m.Approval: "approval",
    m.ApprovalRequest: "approval_request",
}


class DriverError(Exception):
    """An expected problem whose message is safe and useful to show to the agent."""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def canonical(value: Any) -> str:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


_SECRET = re.compile(
    r"(?i)(bearer\s+[a-z0-9._~+/=-]{12,}"
    r"|eyJ[a-z0-9_-]{10,}\.[a-z0-9._-]{10,}"
    r"|(?:password|passwd|pwd|secret|token|api[_-]?key|client[_-]?secret)[\"']?\s*[:=]\s*[\"']?[^\s\"',;}]{4,})"
)


def redact(text: str) -> str:
    """Remove text that looks like a credential before it is stored."""
    return _SECRET.sub("[redacted]", text)


def find_project(start: Path | None = None) -> Path:
    """Find the project folder: explicit variable first, then the current folder and its parents."""
    candidates = [start] if start else []
    if not start:
        candidates += [Path(v) for k in ("DSP_SPEC_PROJECT", "CLAUDE_PROJECT_DIR") if (v := os.environ.get(k))]
        candidates.append(Path.cwd())
    for base in candidates:
        assert base is not None
        for folder in (base.resolve(), *base.resolve().parents):
            if (folder / STATE_DIR / "state.db").is_file():
                return folder
    raise DriverError("No dsp-spec project found here. Ask the user to run 'dsp-spec init' in the project folder.")


class Store:
    """All access to the project state. Each public tool call runs in one transaction."""

    def __init__(self, project: Path, create: bool = False) -> None:
        self.project = project.resolve()
        path = self.project / STATE_DIR / "state.db"
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
        elif not path.is_file():
            raise DriverError(f"No project state in {self.project}. Run 'dsp-spec init' first.")
        self.db = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self._depth = 0
        ready = self.db.execute("SELECT 1 FROM sqlite_master WHERE name='usage'").fetchone()
        if create or not ready:  # also adds tables that an older version did not have
            self._create()

    def _create(self) -> None:
        with self.transaction():
            for table in TABLES.values():
                self.db.execute(
                    f"CREATE TABLE IF NOT EXISTS {table} (id TEXT PRIMARY KEY, body TEXT NOT NULL, updated_at TEXT NOT NULL)"
                )
            self.db.execute("CREATE TABLE IF NOT EXISTS project (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS receipt (seq INTEGER PRIMARY KEY, at TEXT NOT NULL, tool TEXT NOT NULL,"
                " query TEXT NOT NULL, names TEXT NOT NULL)"
            )
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS event (seq INTEGER PRIMARY KEY, at TEXT NOT NULL, action TEXT NOT NULL,"
                " subject TEXT NOT NULL, detail TEXT NOT NULL, prev TEXT NOT NULL, hash TEXT NOT NULL)"
            )
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS usage (seq INTEGER PRIMARY KEY, at TEXT NOT NULL, session TEXT NOT NULL, tool TEXT NOT NULL,"
                " datasphere INTEGER NOT NULL, sent INTEGER NOT NULL, raw INTEGER NOT NULL, kept INTEGER NOT NULL)"
            )
            for op in ("UPDATE", "DELETE"):
                self.db.execute(
                    f"CREATE TRIGGER IF NOT EXISTS event_no_{op.lower()} BEFORE {op} ON event"
                    " BEGIN SELECT RAISE(ABORT, 'the event log is append-only'); END"
                )

    @contextmanager
    def transaction(self) -> Iterator[None]:
        if self._depth:
            yield
            return
        self.db.execute("BEGIN IMMEDIATE")
        self._depth = 1
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        else:
            self.db.execute("COMMIT")
        finally:
            self._depth = 0

    def close(self) -> None:
        self.db.close()

    # --- entities ---

    def put(self, entity: BaseModel) -> None:
        table = TABLES[type(entity)]
        key = getattr(entity, "id", None) or getattr(entity, "object", None) or getattr(entity, "name", None)
        self.db.execute(
            f"INSERT INTO {table} VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body, updated_at=excluded.updated_at",
            (key, canonical(entity), now()),
        )

    def get(self, kind: type[M], key: str) -> M | None:
        row = self.db.execute(f"SELECT body FROM {TABLES[kind]} WHERE id=?", (key,)).fetchone()
        return kind.model_validate_json(row["body"]) if row else None

    def all(self, kind: type[M]) -> list[M]:
        rows = self.db.execute(f"SELECT body FROM {TABLES[kind]} ORDER BY id").fetchall()
        return [kind.model_validate_json(r["body"]) for r in rows]

    def delete(self, kind: type[BaseModel], key: str) -> None:
        self.db.execute(f"DELETE FROM {TABLES[kind]} WHERE id=?", (key,))

    def next_id(self, kind: type[BaseModel], prefix: str) -> str:
        ids = [r["id"] for r in self.db.execute(f"SELECT id FROM {TABLES[kind]}")]
        numbers = [int(i[len(prefix) :]) for i in ids if i.startswith(prefix) and i[len(prefix) :].isdigit()]
        return f"{prefix}{max(numbers, default=0) + 1:03d}"

    # --- project settings ---

    def setting(self, key: str, default: str = "") -> str:
        row = self.db.execute("SELECT value FROM project WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO project VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value)
        )

    # --- event log ---

    def log_head(self) -> str:
        row = self.db.execute("SELECT hash FROM event ORDER BY seq DESC LIMIT 1").fetchone()
        return str(row["hash"]) if row else ""

    def log(self, action: str, subject: str, detail: Any = "") -> None:
        prev, at = self.log_head(), now()
        text = detail if isinstance(detail, str) else canonical(detail)
        value = digest([at, action, subject, text, prev])
        self.db.execute(
            "INSERT INTO event (at, action, subject, detail, prev, hash) VALUES (?,?,?,?,?,?)",
            (at, action, subject, text, prev, value),
        )

    def logged(self, action: str) -> list[tuple[str, Any]]:
        rows = self.db.execute("SELECT subject, detail FROM event WHERE action=? ORDER BY seq", (action,))
        return [(r["subject"], json.loads(r["detail"])) for r in rows]

    def log_is_intact(self) -> bool:
        prev = ""
        for r in self.db.execute("SELECT * FROM event ORDER BY seq"):
            if r["prev"] != prev or r["hash"] != digest([r["at"], r["action"], r["subject"], r["detail"], prev]):
                return False
            prev = r["hash"]
        return True

    # --- receipts written by hooks ---

    @staticmethod
    def name_hashes(text: str) -> set[str]:
        """Short hashes of identifier-like words, so a receipt never contains response text."""
        words = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{1,127}", text))
        return {hashlib.sha256(w.upper().encode()).hexdigest()[:12] for w in words}

    def add_receipt(self, tool: str, query: str, response: str) -> None:
        names = json.dumps(sorted(self.name_hashes(response))[:20000])
        self.db.execute(
            "INSERT INTO receipt (at, tool, query, names) VALUES (?,?,?,?)", (now(), tool, redact(query)[:2000], names)
        )
        self.db.execute("DELETE FROM receipt WHERE seq <= (SELECT MAX(seq) FROM receipt) - 2000")

    def has_receipt(self, tool: str, names: list[str]) -> bool:
        wanted: set[str] = set().union(*(self.name_hashes(n) for n in names)) if names else set()
        for r in self.db.execute("SELECT tool, names FROM receipt ORDER BY seq DESC"):
            if same_tool(r["tool"], tool) and wanted <= set(json.loads(r["names"])):
                return True
        return False


    def seen(self, name: str) -> tuple[str, str, str] | None:
        """Tool, query and time of the latest call whose response contained a name."""
        wanted = self.name_hashes(name)
        for r in self.db.execute("SELECT * FROM receipt ORDER BY seq DESC"):
            if wanted <= set(json.loads(r["names"])):
                return r["tool"], r["query"], r["at"]
        return None

    # --- definitions and sizes seen by hooks ---

    def capture(self, name: str, space: str = "") -> m.Capture | None:
        found = [c for c in self.all(m.Capture) if c.name == name and (not space or c.space == space)]
        if len({c.space for c in found}) > 1:
            raise DriverError(f"'{name}' exists in several spaces: {', '.join(sorted(c.space for c in found))}. Name the space.")
        return found[0] if found else None

    def add_capture(self, capture: m.Capture) -> None:
        seq = int(self.setting("capture_seq", "0")) + 1
        self.set_setting("capture_seq", str(seq))
        self.put(capture.model_copy(update={"seq": seq, "at": now(), "query": redact(capture.query)[:2000], "full": redact(capture.full)}))

    def add_usage(self, tool: str, datasphere: bool, sent: int, raw: int, kept: int) -> None:
        session = self.setting("session_started")
        self.db.execute(
            "INSERT INTO usage (at, session, tool, datasphere, sent, raw, kept) VALUES (?,?,?,?,?,?,?)",
            (now(), session, tool, int(datasphere), sent, raw, kept),
        )

    def session_tokens(self) -> int:
        row = self.db.execute("SELECT SUM(sent + kept) AS n FROM usage WHERE session=?", (self.setting("session_started"),)).fetchone()
        return tokens(row["n"] or 0)


def tokens(characters: int) -> int:
    """An estimate: about four characters per token. Good for comparing, not for billing."""
    return round(characters / 4)


def same_tool(seen: str, recorded: str) -> bool:
    """Clients prefix MCP tool names differently (mcp__server__tool, server-tool), so compare the ending."""

    def clean(value: str) -> str:
        return re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")

    a, b = clean(seen), clean(recorded)
    return a == b or a.endswith("_" + b) or b.endswith("_" + a)
