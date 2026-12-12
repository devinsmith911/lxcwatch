import json
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS containers (
    vmid INTEGER PRIMARY KEY,
    node TEXT NOT NULL,
    name TEXT,
    status TEXT,
    tags TEXT,
    info TEXT,
    error TEXT,
    scanned_at REAL,
    seen_at REAL,
    started_at REAL
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    vmid INTEGER NOT NULL,
    node TEXT NOT NULL,
    kind TEXT NOT NULL,
    snapshot TEXT,
    status TEXT NOT NULL,
    rc INTEGER,
    created_at REAL NOT NULL,
    finished_at REAL,
    log TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS jobs_vmid ON jobs (vmid, created_at);
CREATE TABLE IF NOT EXISTS notified (
    key TEXT PRIMARY KEY,
    at REAL NOT NULL
);
-- Automatic updates per container: policy is off/security/packages/app.
CREATE TABLE IF NOT EXISTS auto_policy (
    vmid INTEGER PRIMARY KEY,
    policy TEXT NOT NULL DEFAULT 'off',
    rollback INTEGER NOT NULL DEFAULT 0,
    paused_at REAL,
    paused_reason TEXT
);
-- When lxcwatch first saw an update to a version (for the minimum-age wait).
CREATE TABLE IF NOT EXISTS first_seen (
    key TEXT PRIMARY KEY,
    at REAL NOT NULL
);
-- Version history: one row per changed app, package or release (history.py).
CREATE TABLE IF NOT EXISTS changes (
    id INTEGER PRIMARY KEY,
    vmid INTEGER NOT NULL,
    at REAL NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    old TEXT,
    new TEXT,
    job TEXT
);
CREATE INDEX IF NOT EXISTS changes_vmid ON changes (vmid, at);
CREATE INDEX IF NOT EXISTS changes_job ON changes (job);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""

# Job columns for lists: everything but the log.
JOB_COLS = "id, vmid, node, kind, snapshot, status, rc, created_at, finished_at, auto"


class DB:
    """The SQLite store. Every call is quick and synchronous: lxcwatch is one
    process and calls these from its event loop (job logs are written in
    batches, see Jobs._emit). The lock only matters if a thread ever shares it."""

    def __init__(self, data_dir: str):
        os.makedirs(data_dir, exist_ok=True)
        self.conn = sqlite3.connect(os.path.join(data_dir, "lxcwatch.db"), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        # Bumped on every write, so callers can cache what they built from the database.
        self.version = 0
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            # WAL with synchronous=NORMAL stays consistent after a crash; only the
            # last moments of writes can be lost, and it skips an fsync per commit.
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.execute("PRAGMA busy_timeout=5000")
            self.conn.executescript(SCHEMA)
            # Columns added after the first release.
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(containers)")}
            if "started_at" not in cols:
                self.conn.execute("ALTER TABLE containers ADD COLUMN started_at REAL")
                self.conn.commit()
            if "type" not in cols:  # lxc or qemu (VMs, since 2.7)
                self.conn.execute("ALTER TABLE containers ADD COLUMN type TEXT NOT NULL DEFAULT 'lxc'")
                self.conn.commit()
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(jobs)")}
            if "auto" not in cols:
                self.conn.execute("ALTER TABLE jobs ADD COLUMN auto INTEGER NOT NULL DEFAULT 0")
                self.conn.commit()

    def _exec(self, sql: str, params=()) -> sqlite3.Cursor:
        with self.lock, self.conn:
            self.version += 1
            return self.conn.execute(sql, params)

    def _all(self, sql: str, params=()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    # containers

    def upsert_seen(self, vmid: int, node: str, name: str, status: str, tags: str, started_at: float | None = None,
                    type: str = "lxc") -> None:
        self._exec(
            """INSERT INTO containers (vmid, node, name, status, tags, seen_at, started_at, type) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (vmid) DO UPDATE SET node=excluded.node, name=excluded.name,
               status=excluded.status, tags=excluded.tags, seen_at=excluded.seen_at, started_at=excluded.started_at,
               type=excluded.type""",
            (vmid, node, name, status, tags, time.time(), started_at, type),
        )

    def save_scan(self, vmid: int, info: dict | None, error: str | None) -> None:
        if info is None:
            self._exec("UPDATE containers SET error=?, scanned_at=? WHERE vmid=?", (error, time.time(), vmid))
        else:
            self._exec(
                "UPDATE containers SET info=?, error=?, scanned_at=? WHERE vmid=?",
                (json.dumps(info), error, time.time(), vmid),
            )

    def forget_missing(self, present: set[int]) -> None:
        """Forget guests that are gone: their scan results, automatic update
        policy and notification state. Their jobs stay, as history."""
        gone = [r["vmid"] for r in self._all("SELECT vmid FROM containers") if r["vmid"] not in present]
        if not gone:
            return
        marks = ",".join("?" * len(gone))
        with self.lock, self.conn:
            self.version += 1
            self.conn.execute(f"DELETE FROM containers WHERE vmid IN ({marks})", gone)
            self.conn.execute(f"DELETE FROM auto_policy WHERE vmid IN ({marks})", gone)
            for vmid in gone:  # keys are "<vmid>|..." and "<vmid>:..."
                self.conn.execute("DELETE FROM first_seen WHERE key LIKE ?", (f"{vmid}|%",))
                self.conn.execute("DELETE FROM notified WHERE key LIKE ?", (f"{vmid}:%",))

    def containers(self) -> list[dict]:
        rows = self._all("SELECT * FROM containers ORDER BY vmid")
        for r in rows:
            r["info"] = json.loads(r["info"]) if r["info"] else None
        return rows

    def container(self, vmid: int) -> dict | None:
        rows = self._all("SELECT * FROM containers WHERE vmid=?", (vmid,))
        if not rows:
            return None
        r = rows[0]
        r["info"] = json.loads(r["info"]) if r["info"] else None
        return r

    # jobs

    def create_job(self, job_id: str, vmid: int, node: str, kind: str, snapshot: str | None, auto: bool = False) -> None:
        self._exec(
            "INSERT INTO jobs (id, vmid, node, kind, snapshot, status, created_at, auto) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?)",
            (job_id, vmid, node, kind, snapshot, time.time(), int(auto)),
        )

    def update_job(self, job_id: str, **fields) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        self._exec(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))

    def append_log(self, job_id: str, text: str) -> None:
        self._exec("UPDATE jobs SET log = log || ? WHERE id=?", (text, job_id))

    def job(self, job_id: str) -> dict | None:
        rows = self._all("SELECT * FROM jobs WHERE id=?", (job_id,))
        return rows[0] if rows else None

    def jobs(self, vmid: int | None = None, limit: int = 50, node: str | None = None) -> list[dict]:
        if node is not None:  # a node's own updates
            return self._all(f"SELECT {JOB_COLS} FROM jobs WHERE kind='node' AND node=? ORDER BY created_at DESC LIMIT ?", (node, limit))
        if vmid is None:
            return self._all(f"SELECT {JOB_COLS} FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,))
        return self._all(f"SELECT {JOB_COLS} FROM jobs WHERE vmid=? ORDER BY created_at DESC LIMIT ?", (vmid, limit))

    def _latest_by(self, where: str, group: str) -> dict:
        # SQLite takes the bare columns from the row that has the MAX().
        rows = self._all(f"SELECT {JOB_COLS}, MAX(created_at) AS newest FROM jobs WHERE {where} GROUP BY {group}")
        out = {}
        for r in rows:
            del r["newest"]
            out[r[group]] = r
        return out

    def latest_jobs(self) -> dict[int, dict]:
        """The newest job of each guest (node jobs aside), by vmid."""
        return self._latest_by("kind != 'node'", "vmid")

    def latest_node_jobs(self) -> dict[str, dict]:
        """The newest update of each Proxmox node, by node name."""
        return self._latest_by("kind = 'node'", "node")

    def unfinished_jobs(self) -> list[dict]:
        return self._all("SELECT * FROM jobs WHERE status IN ('queued', 'running')")

    # automatic updates

    def auto_policies(self) -> dict[int, dict]:
        return {r["vmid"]: r for r in self._all("SELECT * FROM auto_policy")}

    def set_auto_policy(self, vmid: int, policy: str, rollback: bool) -> None:
        self._exec(
            """INSERT INTO auto_policy (vmid, policy, rollback) VALUES (?, ?, ?)
               ON CONFLICT (vmid) DO UPDATE SET policy=excluded.policy, rollback=excluded.rollback""",
            (vmid, policy, int(rollback)),
        )

    def pause_auto(self, vmid: int, reason: str | None) -> None:
        """Pause (with a reason) or resume (reason None) automatic updates for a container."""
        self._exec(
            """INSERT INTO auto_policy (vmid, paused_at, paused_reason) VALUES (?, ?, ?)
               ON CONFLICT (vmid) DO UPDATE SET paused_at=excluded.paused_at, paused_reason=excluded.paused_reason""",
            (vmid, time.time() if reason else None, reason),
        )

    def first_seen(self, key: str) -> float:
        """When `key` was first seen, recording now if it's new."""
        self._exec("INSERT OR IGNORE INTO first_seen (key, at) VALUES (?, ?)", (key, time.time()))
        return self._all("SELECT at FROM first_seen WHERE key=?", (key,))[0]["at"]

    def last_success(self, vmid: int, kinds: tuple[str, ...] = ("app", "os")) -> float:
        marks = ",".join("?" * len(kinds))
        rows = self._all(f"SELECT MAX(finished_at) AS at FROM jobs WHERE vmid=? AND status='success' AND kind IN ({marks})", (vmid, *kinds))
        return rows[0]["at"] or 0.0

    def last_successes(self, kinds: tuple[str, ...] = ("app", "os")) -> dict[int, float]:
        """last_success() for every guest at once."""
        marks = ",".join("?" * len(kinds))
        rows = self._all(f"SELECT vmid, MAX(finished_at) AS at FROM jobs WHERE status='success' AND kind IN ({marks}) GROUP BY vmid", kinds)
        return {r["vmid"]: r["at"] or 0.0 for r in rows}

    # version history

    def add_changes(self, vmid: int, changes: list[dict], job: str | None, at: float | None = None) -> None:
        at = at or time.time()
        with self.lock, self.conn:
            self.version += 1
            self.conn.executemany(
                "INSERT INTO changes (vmid, at, kind, name, old, new, job) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(vmid, at, c["kind"], c["name"], c.get("old"), c.get("new"), job) for c in changes])

    def changes(self, vmid: int, limit: int = 1000) -> list[dict]:
        return self._all("SELECT at, kind, name, old, new, job FROM changes WHERE vmid=? ORDER BY at DESC, id LIMIT ?", (vmid, limit))

    def job_changes(self, job_ids: list[str]) -> dict[str, list[dict]]:
        if not job_ids:
            return {}
        marks = ",".join("?" * len(job_ids))
        out: dict[str, list[dict]] = {}
        for r in self._all(f"SELECT job, kind, name, old, new FROM changes WHERE job IN ({marks}) ORDER BY id", tuple(job_ids)):
            out.setdefault(r.pop("job"), []).append(r)
        return out

    def prune_changes(self, before: float) -> None:
        self._exec("DELETE FROM changes WHERE at < ?", (before,))

    def prune_marks(self, before: float) -> None:
        """Drop old notification and first-seen marks. An update still pending
        after this long is announced once more, which is fine."""
        self._exec("DELETE FROM notified WHERE at < ?", (before,))
        self._exec("DELETE FROM first_seen WHERE at < ?", (before,))

    # notifications / misc

    def was_notified(self, key: str) -> bool:
        return bool(self._all("SELECT 1 FROM notified WHERE key=?", (key,)))

    def unmark_notified(self, key: str) -> None:
        self._exec("DELETE FROM notified WHERE key=?", (key,))

    def mark_notified(self, key: str) -> None:
        self._exec("INSERT OR IGNORE INTO notified (key, at) VALUES (?, ?)", (key, time.time()))

    def get(self, key: str) -> str | None:
        rows = self._all("SELECT value FROM kv WHERE key=?", (key,))
        return rows[0]["value"] if rows else None

    def set(self, key: str, value: str) -> None:
        self._exec("INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value=excluded.value", (key, value))

    def get_json(self, key: str, default=None):
        """A kv value stored as JSON; `default` if it's missing or unreadable."""
        raw = self.get(key)
        if raw is None:
            return default
        try:
            value = json.loads(raw)
        except ValueError:
            return default
        return default if value is None else value

    def set_json(self, key: str, value) -> None:
        self.set(key, json.dumps(value))
