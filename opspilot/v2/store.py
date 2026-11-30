"""Storage for the v2 inbox: customers, orders, threads, messages, runs, decisions, knowledge gaps
and an audit log.

SQLite locally, Postgres when hosted, using the same SQL subset as version 1 ("?" placeholders,
RETURNING, ON CONFLICT, text timestamps, 0/1 integers for booleans). Every query names the
workspace, so one visitor can never read or change another visitor's rows.

The tables have their own names (the audit table is audit_events, not events) and SQLite uses its
own file, so they can never collide with the version 1 tables in the same database.
"""
import csv
import io
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from ..guardrails import mask_pii
from ..store import Conflict, NotFound, _Postgres, now
from .grounding import NOT_A_GAP

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS workspaces(
      id TEXT PRIMARY KEY, created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS customers(
      id {id}, workspace TEXT NOT NULL, name TEXT NOT NULL, phone TEXT, email TEXT, area TEXT,
      notes TEXT NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS orders(
      id {id}, workspace TEXT NOT NULL,
      customer_id BIGINT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
      reference TEXT NOT NULL, items TEXT NOT NULL, total_ghs DOUBLE PRECISION NOT NULL,
      status TEXT NOT NULL, fulfilment TEXT NOT NULL, area TEXT, due_at TEXT NOT NULL,
      created_at TEXT NOT NULL, UNIQUE(workspace, reference))""",
    """CREATE TABLE IF NOT EXISTS threads(
      id {id}, workspace TEXT NOT NULL,
      customer_id BIGINT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
      channel TEXT NOT NULL, status TEXT NOT NULL, last_customer_message_at TEXT, due_at TEXT,
      latest_run_id BIGINT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS messages(
      id {id}, workspace TEXT NOT NULL,
      thread_id BIGINT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
      direction TEXT NOT NULL CHECK (direction IN ('in', 'out', 'note')),
      body TEXT NOT NULL, author TEXT NOT NULL, external_id TEXT, origin TEXT NOT NULL,
      created_at TEXT NOT NULL, UNIQUE(workspace, external_id))""",
    """CREATE TABLE IF NOT EXISTS runs(
      id {id}, workspace TEXT NOT NULL,
      thread_id BIGINT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
      message_id BIGINT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
      engine TEXT NOT NULL, model TEXT NOT NULL, prompt_version TEXT NOT NULL,
      knowledge_version TEXT NOT NULL, triage TEXT NOT NULL, passages TEXT NOT NULL,
      draft TEXT NOT NULL, citations TEXT NOT NULL, abstained INTEGER NOT NULL,
      handoff_reasons TEXT NOT NULL, latency_ms DOUBLE PRECISION NOT NULL,
      input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
      cost_usd DOUBLE PRECISION NOT NULL, created_at TEXT NOT NULL, abstain_reason TEXT)""",
    # One row each time the flow abstained for want of a documented answer: the queue of things to
    # write down. The question is stored with phone numbers and emails masked.
    """CREATE TABLE IF NOT EXISTS knowledge_gaps(
      id {id}, workspace TEXT NOT NULL,
      thread_id BIGINT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
      run_id BIGINT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
      message_id BIGINT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
      question TEXT NOT NULL, intent TEXT, reason TEXT NOT NULL, detail TEXT NOT NULL,
      knowledge_version TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(workspace, run_id))""",
    """CREATE TABLE IF NOT EXISTS decisions(
      id {id}, workspace TEXT NOT NULL,
      thread_id BIGINT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
      run_id BIGINT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
      reviewer TEXT NOT NULL, action TEXT NOT NULL CHECK (action IN ('approve', 'edit', 'reject')),
      final_text TEXT, edit_distance INTEGER NOT NULL, reason TEXT, acknowledged INTEGER NOT NULL,
      created_at TEXT NOT NULL, UNIQUE(workspace, run_id))""",
    """CREATE TABLE IF NOT EXISTS audit_events(
      id {id}, workspace TEXT NOT NULL, thread_id BIGINT, actor TEXT NOT NULL, action TEXT NOT NULL,
      detail TEXT NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS inbox_hits(
      bucket TEXT NOT NULL, window_start BIGINT NOT NULL, total INTEGER NOT NULL,
      PRIMARY KEY(bucket, window_start))""",
    "CREATE INDEX IF NOT EXISTS customers_ws ON customers(workspace, id)",
    "CREATE INDEX IF NOT EXISTS orders_ws_customer ON orders(workspace, customer_id)",
    "CREATE INDEX IF NOT EXISTS threads_ws_status ON threads(workspace, status, due_at)",
    "CREATE INDEX IF NOT EXISTS threads_ws_customer ON threads(workspace, customer_id)",
    "CREATE INDEX IF NOT EXISTS messages_ws_thread ON messages(workspace, thread_id, id)",
    "CREATE INDEX IF NOT EXISTS runs_ws_thread ON runs(workspace, thread_id, id)",
    "CREATE INDEX IF NOT EXISTS decisions_ws_thread ON decisions(workspace, thread_id)",
    "CREATE INDEX IF NOT EXISTS audit_ws ON audit_events(workspace, id)",
    "CREATE INDEX IF NOT EXISTS gaps_ws ON knowledge_gaps(workspace, id)",
    "CREATE INDEX IF NOT EXISTS workspaces_created ON workspaces(created_at)",
]
# Children before parents, so foreign keys never block a delete.
TABLES = ("knowledge_gaps", "decisions", "runs", "messages", "orders", "threads", "customers", "audit_events")
OPEN = ("needs_reply", "handoff")
STATUSES = ("needs_reply", "handoff", "replied", "rejected")
CSV_COLUMNS = ("created_at", "thread_id", "customer", "actor", "action", "detail")


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def word_distance(a: str, b: str) -> int:
    """Edit distance counted in words (insert, delete or replace one word).

    Words rather than characters: character Levenshtein on a 4,000 character reply takes seconds in
    pure Python, while a reply has a few hundred words at most.
    """
    x, y = a.split(), b.split()
    if len(x) < len(y):
        x, y = y, x
    previous = list(range(len(y) + 1))
    for i, word in enumerate(x, 1):
        current = [i]
        for j, other in enumerate(y, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (word != other)))
        previous = current
    return previous[-1]


def safe_cell(value):
    """A leading = + - @ (or tab or carriage return) would run as a formula in a spreadsheet."""
    if isinstance(value, str) and value and value[0] in "=+-@\t\r":
        return "'" + value
    return value


class InboxStore:
    def __init__(self, path: str, database_url: str = ""):
        self.path, self.url = path, database_url
        self.clock = time.time  # replaceable in tests, so rate-limit windows are predictable
        self._local = threading.local()
        self._unique_errors: tuple = (sqlite3.IntegrityError,)
        if database_url:
            import psycopg  # only needed when hosted

            self._unique_errors = (psycopg.errors.UniqueViolation,)
        with self._db() as db:
            for statement in SCHEMA:
                db.execute(statement.format(
                    id="BIGSERIAL PRIMARY KEY" if database_url else "INTEGER PRIMARY KEY AUTOINCREMENT"))
            self._upgrade(db)

    def _upgrade(self, db) -> None:
        """Add columns that a database made by an earlier phase does not have yet."""
        if self.url:
            db.execute("ALTER TABLE runs ADD COLUMN IF NOT EXISTS abstain_reason TEXT")
        elif "abstain_reason" not in {r["name"] for r in db.execute("PRAGMA table_info(runs)").fetchall()}:
            db.execute("ALTER TABLE runs ADD COLUMN abstain_reason TEXT")

    # ---------------------------------------------------------------- connections
    def _postgres(self):
        """One connection per thread, reused between requests (same approach as version 1)."""
        import psycopg
        from psycopg.rows import dict_row

        held = getattr(self._local, "connection", None)
        if held is not None and not held.closed:
            if time.monotonic() - self._local.used < 30:
                return held
            try:
                held.execute("SELECT 1")
                return held
            except psycopg.Error:
                held.close()
        self._local.connection = psycopg.connect(
            self.url, autocommit=True, row_factory=dict_row, prepare_threshold=None, connect_timeout=10)
        self._local.used = time.monotonic()
        return self._local.connection

    @contextmanager
    def _db(self):
        """A transaction: commits on success, rolls back on error."""
        if self.url:
            connection = self._postgres()
            with connection.transaction():
                yield _Postgres(connection)
            self._local.used = time.monotonic()
            return
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _insert(db, table: str, row: dict) -> int:
        columns = ",".join(row)
        marks = ",".join("?" for _ in row)
        return db.execute(f"INSERT INTO {table}({columns}) VALUES({marks}) RETURNING id",
                          tuple(row.values())).fetchall()[0]["id"]

    @staticmethod
    def _event(db, workspace, thread_id, actor, action, detail: dict, at: str | None = None):
        db.execute("INSERT INTO audit_events(workspace,thread_id,actor,action,detail,created_at) "
                   "VALUES(?,?,?,?,?,?)",
                   (workspace, thread_id, actor, action, json.dumps(detail, sort_keys=True), at or now()))

    # ---------------------------------------------------------------- workspaces and seed
    def workspace_exists(self, workspace: str) -> bool:
        with self._db() as db:
            return db.execute("SELECT 1 AS x FROM workspaces WHERE id=?", (workspace,)).fetchone() is not None

    def count_workspaces(self) -> int:
        with self._db() as db:
            return db.execute("SELECT COUNT(*) AS n FROM workspaces").fetchone()["n"]

    def ensure_workspace(self, workspace: str) -> bool:
        """Register a workspace; True if it was new."""
        with self._db() as db:
            return bool(db.execute(
                "INSERT INTO workspaces(id,created_at) VALUES(?,?) ON CONFLICT(id) DO NOTHING RETURNING id",
                (workspace, now())).fetchall())

    def load_seed(self, workspace: str, bundle: dict, only_if_new: bool = False) -> bool:
        """Insert a seed bundle (see seed.py) in one transaction.

        With only_if_new, the workspace row is claimed in the same transaction, so two first requests
        arriving together seed it once: the second waits for the first and then finds the row.
        """
        with self._db() as db:
            claimed = bool(db.execute(
                "INSERT INTO workspaces(id,created_at) VALUES(?,?) ON CONFLICT(id) DO NOTHING RETURNING id",
                (workspace, now())).fetchall())
            if only_if_new and not claimed:
                return False
            customers = {}
            for c in bundle["customers"]:
                customers[c["key"]] = self._insert(db, "customers", {
                    "workspace": workspace, "name": c["name"], "phone": c["phone"], "email": c["email"],
                    "area": c["area"], "notes": c["notes"], "created_at": c["created_at"]})
            for o in bundle["orders"]:
                self._insert(db, "orders", {
                    "workspace": workspace, "customer_id": customers[o["customer"]],
                    "reference": o["reference"], "items": json.dumps(o["items"]), "total_ghs": o["total_ghs"],
                    "status": o["status"], "fulfilment": o["fulfilment"], "area": o["area"],
                    "due_at": o["due_at"], "created_at": o["created_at"]})
            for t in bundle["threads"]:
                thread_id = self._insert(db, "threads", {
                    "workspace": workspace, "customer_id": customers[t["customer"]], "channel": t["channel"],
                    "status": t["status"], "last_customer_message_at": t["last_customer_message_at"],
                    "due_at": t["due_at"], "latest_run_id": None, "created_at": t["created_at"],
                    "updated_at": t["updated_at"]})
                for m in t["messages"]:
                    message_id = self._insert(db, "messages", {
                        "workspace": workspace, "thread_id": thread_id, "direction": m["direction"],
                        "body": m["body"], "author": m["author"], "external_id": m["external_id"],
                        "origin": "seed", "created_at": m["created_at"]})
                    if m.get("run"):
                        run_id = self._insert(db, "runs", self._run_row(
                            workspace, thread_id, message_id, m["run"], m["created_at"]))
                        self._gap(db, workspace, thread_id, run_id, message_id, m["body"], m["run"],
                                  m["created_at"])
                        db.execute("UPDATE threads SET latest_run_id=? WHERE id=? AND workspace=?",
                                   (run_id, thread_id, workspace))
                        decision = m.get("decision")
                        if decision:
                            self._insert(db, "decisions", {
                                "workspace": workspace, "thread_id": thread_id, "run_id": run_id,
                                **decision})
            self._event(db, workspace, None, "system", "workspace_seeded",
                        {"customers": len(bundle["customers"]), "threads": len(bundle["threads"]),
                         "orders": len(bundle["orders"])})
        return True

    # ---------------------------------------------------------------- reading
    @staticmethod
    def _run(row) -> dict | None:
        if row is None:
            return None
        data = dict(row)
        data.pop("workspace", None)
        for key in ("triage", "passages", "citations", "handoff_reasons"):
            data[key] = json.loads(data[key])
        data["abstained"] = bool(data["abstained"])
        return data

    @staticmethod
    def _plain(row) -> dict:
        data = dict(row)
        data.pop("workspace", None)
        return data

    def list_threads(self, workspace: str, status: str | None = None, channel: str | None = None,
                     customer_id: int | None = None, q: str | None = None,
                     limit: int = 50, offset: int = 0) -> dict:
        where, args = ["t.workspace=?"], [workspace]
        if status == "open":
            where.append("t.status IN (?,?)")
            args += list(OPEN)
        elif status:
            where.append("t.status=?")
            args.append(status)
        if channel:
            where.append("t.channel=?")
            args.append(channel)
        if customer_id is not None:
            where.append("t.customer_id=?")
            args.append(customer_id)
        if q:
            pattern = "%" + q.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(LOWER(c.name) LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM messages m2 "
                         "WHERE m2.workspace=t.workspace AND m2.thread_id=t.id "
                         "AND LOWER(m2.body) LIKE ? ESCAPE '\\'))")
            args += [pattern, pattern]
        clause = " AND ".join(where)
        with self._db() as db:
            total = db.execute(f"SELECT COUNT(*) AS n FROM threads t JOIN customers c "
                               f"ON c.id=t.customer_id AND c.workspace=t.workspace WHERE {clause}",
                               args).fetchone()["n"]
            rows = db.execute(
                f"SELECT t.id,t.channel,t.status,t.customer_id,c.name AS customer_name,"
                f"t.last_customer_message_at,t.due_at,t.latest_run_id,t.updated_at,"
                f"r.triage,r.handoff_reasons,r.abstained,r.abstain_reason,"
                f"(SELECT m.body FROM messages m WHERE m.workspace=t.workspace AND m.thread_id=t.id "
                f" AND m.direction='in' ORDER BY m.id DESC LIMIT 1) AS preview "
                f"FROM threads t JOIN customers c ON c.id=t.customer_id AND c.workspace=t.workspace "
                f"LEFT JOIN runs r ON r.id=t.latest_run_id AND r.workspace=t.workspace "
                f"WHERE {clause} "
                f"ORDER BY CASE WHEN t.status IN (?,?) THEN 0 ELSE 1 END, "
                f"CASE WHEN t.status IN (?,?) THEN t.due_at END ASC, "
                f"t.last_customer_message_at DESC, t.id DESC LIMIT ? OFFSET ?",
                [*args, *OPEN, *OPEN, limit, offset]).fetchall()
        threads = []
        for row in rows:
            item = dict(row)
            triage = json.loads(item.pop("triage")) if item["triage"] else {}
            reasons = item.pop("handoff_reasons")
            threads.append({
                "id": item["id"], "channel": item["channel"], "status": item["status"],
                "customer": {"id": item["customer_id"], "name": item["customer_name"]},
                "preview": (item["preview"] or "")[:160],
                "last_customer_message_at": item["last_customer_message_at"], "due_at": item["due_at"],
                "updated_at": item["updated_at"], "latest_run_id": item["latest_run_id"],
                "intent": triage.get("intent"), "urgency": triage.get("urgency"),
                "handoff_reasons": json.loads(reasons) if reasons else [],
                "abstained": bool(item["abstained"]) if item["abstained"] is not None else None,
                "abstain_reason": item["abstain_reason"],
            })
        return {"threads": threads, "total": total, "limit": limit, "offset": offset}

    def thread(self, workspace: str, thread_id: int) -> dict:
        """One thread with its messages, the customer, their other threads, orders and the latest run."""
        with self._db() as db:
            row = db.execute("SELECT * FROM threads WHERE id=? AND workspace=?",
                             (thread_id, workspace)).fetchone()
            if not row:
                raise NotFound(f"No thread {thread_id}")
            thread = self._plain(row)
            customer = self._plain(db.execute("SELECT * FROM customers WHERE id=? AND workspace=?",
                                              (thread["customer_id"], workspace)).fetchone())
            messages = db.execute(
                "SELECT id,direction,body,author,external_id,origin,created_at FROM messages "
                "WHERE workspace=? AND thread_id=? ORDER BY created_at, id", (workspace, thread_id)).fetchall()
            history = db.execute(
                "SELECT t.id,t.channel,t.status,t.last_customer_message_at,t.created_at,"
                "(SELECT m.body FROM messages m WHERE m.workspace=t.workspace AND m.thread_id=t.id "
                " AND m.direction='in' ORDER BY m.id DESC LIMIT 1) AS preview "
                "FROM threads t WHERE t.workspace=? AND t.customer_id=? AND t.id<>? "
                "ORDER BY t.last_customer_message_at DESC, t.id DESC LIMIT 20",
                (workspace, thread["customer_id"], thread_id)).fetchall()
            orders = db.execute(
                "SELECT * FROM orders WHERE workspace=? AND customer_id=? ORDER BY due_at DESC, id DESC LIMIT 20",
                (workspace, thread["customer_id"])).fetchall()
            run = None
            if thread["latest_run_id"] is not None:
                run = self._run(db.execute("SELECT * FROM runs WHERE id=? AND workspace=?",
                                           (thread["latest_run_id"], workspace)).fetchone())
                if run:
                    decision = db.execute("SELECT * FROM decisions WHERE workspace=? AND run_id=?",
                                          (workspace, run["id"])).fetchone()
                    run["decision"] = self._decision(decision)
        return {
            "thread": thread,
            "customer": customer,
            "messages": [dict(m) for m in messages],
            "history": [{**dict(h), "preview": (h["preview"] or "")[:160]} for h in history],
            "orders": [{**self._plain(o), "items": json.loads(o["items"])} for o in orders],
            "latest_run": run,
        }

    @classmethod
    def _decision(cls, row) -> dict | None:
        if row is None:
            return None
        data = cls._plain(row)
        data["acknowledged"] = bool(data["acknowledged"])
        return data

    def find_message(self, workspace: str, external_id: str) -> dict | None:
        with self._db() as db:
            row = db.execute("SELECT id,thread_id FROM messages WHERE workspace=? AND external_id=?",
                             (workspace, external_id)).fetchone()
        return dict(row) if row else None

    def customer_exists(self, workspace: str, customer_id: int) -> bool:
        with self._db() as db:
            return db.execute("SELECT 1 AS x FROM customers WHERE id=? AND workspace=?",
                              (customer_id, workspace)).fetchone() is not None

    def thread_customer(self, workspace: str, thread_id: int) -> int:
        with self._db() as db:
            row = db.execute("SELECT customer_id FROM threads WHERE id=? AND workspace=?",
                             (thread_id, workspace)).fetchone()
        if not row:
            raise NotFound(f"No thread {thread_id}")
        return row["customer_id"]

    def count_visitor_messages(self, workspace: str | None = None) -> int:
        """Customer messages added through the API (seeded ones do not count towards the caps)."""
        sql, args = "SELECT COUNT(*) AS n FROM messages WHERE direction='in' AND origin='api'", []
        if workspace is not None:
            sql, args = sql + " AND workspace=?", [workspace]
        with self._db() as db:
            return db.execute(sql, args).fetchone()["n"]

    # ---------------------------------------------------------------- writing
    @staticmethod
    def _run_row(workspace, thread_id, message_id, run: dict, at: str) -> dict:
        return {
            "workspace": workspace, "thread_id": thread_id, "message_id": message_id,
            "engine": run["engine"], "model": run["model"], "prompt_version": run["prompt_version"],
            "knowledge_version": run["knowledge_version"], "triage": json.dumps(run["triage"]),
            "passages": json.dumps(run["passages"]), "draft": run["draft"],
            "citations": json.dumps(run["citations"]), "abstained": int(run["abstained"]),
            "handoff_reasons": json.dumps(run["handoff_reasons"]), "latency_ms": run["latency_ms"],
            "input_tokens": run["input_tokens"], "output_tokens": run["output_tokens"],
            "cost_usd": run["cost_usd"], "created_at": at, "abstain_reason": run["abstain_reason"],
        }

    def _gap(self, db, workspace, thread_id, run_id, message_id, question, run: dict, at: str) -> None:
        """Record a knowledge gap, in the same transaction as the run that abstained."""
        reason = run["abstain_reason"]
        if not reason or reason in NOT_A_GAP:
            return
        self._insert(db, "knowledge_gaps", {
            "workspace": workspace, "thread_id": thread_id, "run_id": run_id, "message_id": message_id,
            "question": mask_pii(question), "intent": run["triage"].get("intent"), "reason": reason,
            "detail": mask_pii(run["abstain_detail"] or ""),
            "knowledge_version": run["knowledge_version"], "created_at": at})

    def knowledge_gaps(self, workspace: str, reason: str | None = None, limit: int = 50,
                       offset: int = 0) -> dict:
        """This workspace's knowledge gaps, newest first."""
        clause, args = "workspace=?", [workspace]
        if reason:
            clause, args = clause + " AND reason=?", args + [reason]
        with self._db() as db:
            total = db.execute(f"SELECT COUNT(*) AS n FROM knowledge_gaps WHERE {clause}",
                               args).fetchone()["n"]
            rows = db.execute(f"SELECT * FROM knowledge_gaps WHERE {clause} "
                              "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                              [*args, limit, offset]).fetchall()
        return {"gaps": [self._plain(r) for r in rows], "total": total, "limit": limit, "offset": offset}

    def add_inbound(self, workspace: str, *, body: str, channel: str, run: dict, due_at: str,
                    external_id: str | None = None, thread_id: int | None = None,
                    customer_id: int | None = None, customer_name: str | None = None) -> tuple[dict, bool]:
        """Store a customer message and its pipeline run. Returns (ids, created).

        A repeated external_id returns the first message and writes nothing else: no new run and no
        new audit event.
        """
        at = now()
        try:
            with self._db() as db:
                if thread_id is not None:
                    row = db.execute("SELECT customer_id,channel FROM threads WHERE id=? AND workspace=?",
                                     (thread_id, workspace)).fetchone()
                    if not row:
                        raise NotFound(f"No thread {thread_id}")
                    # A follow-up arrives on the thread's own channel.
                    customer_id, channel = row["customer_id"], row["channel"]
                else:
                    if customer_id is not None:
                        if not db.execute("SELECT 1 AS x FROM customers WHERE id=? AND workspace=?",
                                          (customer_id, workspace)).fetchone():
                            raise NotFound(f"No customer {customer_id}")
                    else:
                        customer_id = self._insert(db, "customers", {
                            "workspace": workspace, "name": customer_name or "Unknown customer",
                            "phone": None, "email": None, "area": None, "notes": "", "created_at": at})
                    thread_id = self._insert(db, "threads", {
                        "workspace": workspace, "customer_id": customer_id, "channel": channel,
                        "status": "needs_reply", "last_customer_message_at": at, "due_at": due_at,
                        "latest_run_id": None, "created_at": at, "updated_at": at})
                name = db.execute("SELECT name FROM customers WHERE id=? AND workspace=?",
                                  (customer_id, workspace)).fetchone()["name"]
                message_id = self._insert(db, "messages", {
                    "workspace": workspace, "thread_id": thread_id, "direction": "in", "body": body,
                    "author": name, "external_id": external_id, "origin": "api", "created_at": at})
                run_id = self._insert(db, "runs", self._run_row(workspace, thread_id, message_id, run, at))
                self._gap(db, workspace, thread_id, run_id, message_id, body, run, at)
                status = "handoff" if run["handoff_reasons"] else "needs_reply"
                # A new message reopens the thread and replaces any undecided draft.
                db.execute("UPDATE threads SET status=?,last_customer_message_at=?,due_at=?,latest_run_id=?,"
                           "updated_at=? WHERE id=? AND workspace=?",
                           (status, at, due_at, run_id, at, thread_id, workspace))
                self._event(db, workspace, thread_id, name, "message_received",
                            {"message_id": message_id, "channel": channel, "external_id": external_id}, at)
                self._event(db, workspace, thread_id, "pipeline", "run_created",
                            {"run_id": run_id, "engine": run["engine"], "status": status,
                             "handoff_reasons": run["handoff_reasons"], "abstained": run["abstained"],
                             "abstain_reason": run["abstain_reason"],
                             "knowledge_version": run["knowledge_version"]}, at)
        except self._unique_errors:
            # The same webhook arrived twice at once: return the first message.
            existing = self.find_message(workspace, external_id) if external_id else None
            if existing:
                return {"message_id": existing["id"], "thread_id": existing["thread_id"]}, False
            raise
        return {"message_id": message_id, "thread_id": thread_id, "run_id": run_id}, True

    def decide(self, workspace: str, thread_id: int, run_id: int, action: str, reviewer: str,
               final_text: str | None = None, reason: str | None = None,
               acknowledged: bool = False) -> dict:
        """Approve, edit or reject the latest draft. Nothing is really sent."""
        if action not in ("approve", "edit", "reject"):
            raise ValueError("action must be 'approve', 'edit' or 'reject'")
        if not isinstance(reviewer, str) or not reviewer.strip() or len(reviewer) > 100:
            raise ValueError("reviewer name is required (up to 100 characters)")
        reviewer = reviewer.strip()
        with self._db() as db:
            thread = db.execute("SELECT * FROM threads WHERE id=? AND workspace=?",
                                (thread_id, workspace)).fetchone()
            if not thread:
                raise NotFound(f"No thread {thread_id}")
            run = self._run(db.execute("SELECT * FROM runs WHERE id=? AND workspace=? AND thread_id=?",
                                       (run_id, workspace, thread_id)).fetchone())
            if not run:
                raise NotFound(f"No run {run_id} on thread {thread_id}")
            if thread["latest_run_id"] != run_id:
                raise Conflict("A newer customer message arrived. Review the latest draft instead.")
            draft = run["draft"].strip()
            if action == "approve":
                if final_text is not None and final_text.strip() != draft:
                    raise ValueError("to change the text, use action 'edit'")
                final = draft
            elif action == "edit":
                final = (final_text or "").strip()
                if not final:
                    raise ValueError("final_text is required when editing")
                if final == draft:
                    raise ValueError("final_text is the same as the draft: use action 'approve'")
            else:
                final = None
            if not (final is None or 0 < len(final) <= 4000):
                raise ValueError("final text must be 1 to 4000 characters")
            if final is not None and run["handoff_reasons"] and acknowledged is not True:
                raise ValueError("this thread needs a person (" + ", ".join(run["handoff_reasons"]) +
                                 "): confirm you checked it by sending acknowledged: true")
            new_status = "rejected" if action == "reject" else "replied"
            at = now()
            # Conditional update, so two reviewers cannot both decide the same draft.
            changed = db.execute(
                "UPDATE threads SET status=?,due_at=NULL,updated_at=? "
                "WHERE id=? AND workspace=? AND latest_run_id=? AND status IN (?,?)",
                (new_status, at, thread_id, workspace, run_id, *OPEN)).rowcount
            if not changed:
                raise Conflict(f"Thread {thread_id} was already handled")
            distance = word_distance(draft, final) if action == "edit" else 0
            decision_id = self._insert(db, "decisions", {
                "workspace": workspace, "thread_id": thread_id, "run_id": run_id, "reviewer": reviewer,
                "action": action, "final_text": final, "edit_distance": distance,
                "reason": (reason or "").strip() or None, "acknowledged": int(acknowledged is True),
                "created_at": at})
            if final is not None:
                # "Sent" means written to the thread. No email, Telegram or WhatsApp is connected.
                self._insert(db, "messages", {
                    "workspace": workspace, "thread_id": thread_id, "direction": "out", "body": final,
                    "author": reviewer, "external_id": None, "origin": "api", "created_at": at})
            self._event(db, workspace, thread_id, reviewer, f"decision_{action}",
                        {"decision_id": decision_id, "run_id": run_id, "edit_distance": distance,
                         "acknowledged": acknowledged is True, "handoff_reasons": run["handoff_reasons"],
                         "reason": (reason or "").strip() or None}, at)
            row = db.execute("SELECT * FROM decisions WHERE id=? AND workspace=?",
                             (decision_id, workspace)).fetchone()
        return self._decision(row)

    # ---------------------------------------------------------------- audit
    def audit(self, workspace: str, limit: int = 200, thread_id: int | None = None) -> list[dict]:
        """The audit log, newest first."""
        sql = ("SELECT e.id,e.created_at,e.thread_id,c.name AS customer,e.actor,e.action,e.detail "
               "FROM audit_events e LEFT JOIN threads t ON t.id=e.thread_id AND t.workspace=e.workspace "
               "LEFT JOIN customers c ON c.id=t.customer_id AND c.workspace=e.workspace "
               "WHERE e.workspace=?")
        args: list = [workspace]
        if thread_id is not None:
            sql, args = sql + " AND e.thread_id=?", args + [thread_id]
        with self._db() as db:
            rows = db.execute(sql + " ORDER BY e.id DESC LIMIT ?", [*args, limit]).fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]

    def audit_csv(self, workspace: str) -> str:
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(CSV_COLUMNS)
        for row in reversed(self.audit(workspace, 5000)):
            row = {**row, "detail": json.dumps(row["detail"], sort_keys=True)}
            writer.writerow([safe_cell(row[c]) for c in CSV_COLUMNS])
        return out.getvalue()

    # ---------------------------------------------------------------- housekeeping
    def delete_workspace(self, workspace: str) -> None:
        with self._db() as db:
            for table in TABLES:
                db.execute(f"DELETE FROM {table} WHERE workspace=?", (workspace,))
            db.execute("DELETE FROM workspaces WHERE id=?", (workspace,))

    def purge(self, hours: int) -> int:
        """Delete whole workspaces created more than `hours` ago (demo only). Returns how many."""
        cutoff = iso(datetime.now(timezone.utc) - timedelta(hours=hours))
        with self._db() as db:
            old = [r["id"] for r in db.execute("SELECT id FROM workspaces WHERE created_at<?",
                                              (cutoff,)).fetchall()]
            for workspace in old:
                for table in TABLES:
                    db.execute(f"DELETE FROM {table} WHERE workspace=?", (workspace,))
                db.execute("DELETE FROM workspaces WHERE id=?", (workspace,))
            db.execute("DELETE FROM inbox_hits WHERE window_start<?", (int(self.clock()) - 3600,))
        return len(old)

    def hit(self, bucket: str) -> int:
        """Count one request in the current minute and return the total so far."""
        window = int(self.clock()) // 60 * 60
        with self._db() as db:
            return db.execute(
                "INSERT INTO inbox_hits(bucket,window_start,total) VALUES(?,?,1) "
                "ON CONFLICT(bucket,window_start) DO UPDATE SET total=inbox_hits.total+1 RETURNING total",
                (bucket, window)).fetchall()[0]["total"]
