"""The v2 service: runs the existing pipeline on a customer message and records the run.

Reuses pipeline.py (which calls rules.py, guardrails.py and retrieval.py) unchanged, then applies the
abstention checks in grounding.py. Standard library only, so it can be used without FastAPI.
"""
import hashlib
import os
import threading
import time
from datetime import datetime, timezone

from .. import pipeline as pipeline_module
from ..config import ROOT, Settings
from ..pipeline import Pipeline
from ..retrieval import Index
from ..store import Conflict, NotFound
from . import grounding, seed
from .store import InboxStore, iso

MAX_MESSAGE = 4000
CHANNELS = ("whatsapp", "instagram", "web", "email", "sms")


class TooMany(Exception):
    pass


def inbox_db_path() -> str:
    """SQLite file for v2. Separate from version 1's opspilot-v2.db so the tables never collide."""
    return os.environ.get("OPSPILOT_INBOX_DB") or str(ROOT / "opspilot-inbox.db")


def version_label(*parts: str) -> str:
    return hashlib.sha256("\n\0".join(parts).encode()).hexdigest()[:12]


def knowledge_label(index: Index) -> str:
    """A label derived only from section ids and texts: the same documents give the same label on
    any machine and in any file order, and any change to a section gives a new one."""
    return "k-" + version_label(*sorted(f"{c.id}\n{c.text}" for c in index.chunks))


class InboxService:
    def __init__(self, settings: Settings, pipeline: Pipeline | None = None, db_path: str | None = None,
                 max_workspaces: int | None = None):
        self.settings = settings
        self.pipeline = pipeline or Pipeline(settings)
        self.store = InboxStore(db_path or inbox_db_path(), settings.database_url)
        if max_workspaces is None:
            max_workspaces = int(os.environ.get("OPSPILOT_MAX_WORKSPACES") or (300 if settings.demo else 0))
        self.max_workspaces = max_workspaces
        # Demo purge runs at most once a minute, not on every read.
        self.purge_every = 60.0
        self._last_purge = float("-inf")
        self._purge_lock = threading.Lock()
        # Labels, not tables: a hash of the prompts and of the documents the run used.
        self.prompt_version = "p-" + version_label(pipeline_module.TRIAGE_PROMPT, pipeline_module.DRAFT_PROMPT)
        self.knowledge_version = knowledge_label(self.pipeline.index)

    @property
    def engine(self) -> str:
        return "openai" if self.pipeline.client else "offline"

    def knowledge(self) -> dict:
        """The documents and sections behind the current version label."""
        documents: dict[str, list] = {}
        for chunk in self.pipeline.index.chunks:
            name, _, slug = chunk.id.partition("#")
            documents.setdefault(name, []).append({"id": chunk.id, "slug": slug, "text": chunk.text})
        return {
            "version": self.knowledge_version,
            "section_count": len(self.pipeline.index.chunks),
            "documents": [{"document": name, "sections": sections}
                          for name, sections in sorted(documents.items())],
        }

    def run(self, message: str) -> dict:
        """Run the pipeline, apply the abstention checks and shape a row for the runs table."""
        result = grounding.apply(self.pipeline.index, message, self.pipeline.run(message))
        metrics = result["metrics"]
        return {
            "engine": metrics["provider"],
            "model": self.settings.model if self.pipeline.client else "rules",
            "prompt_version": self.prompt_version,
            "knowledge_version": self.knowledge_version,
            "triage": result["triage"],
            "passages": result["sources"],
            "draft": result["draft"],
            "citations": result["citations"],
            # True when grounding.py replaced the draft with the holding reply; the reason says why.
            # (Phase 1 rows used it for "the draft cites nothing" and have no reason.)
            "abstained": result["abstained"],
            "abstain_reason": result["abstain_reason"],
            "abstain_detail": result["abstain_detail"],
            # Rules decide handoff; any flag means a person must look closely before approving.
            "handoff_reasons": result["flags"],
            "latency_ms": metrics["latency_ms"],
            "input_tokens": metrics["input_tokens"],
            "output_tokens": metrics["output_tokens"],
            "cost_usd": metrics["cost_usd"],
        }

    # ------------------------------------------------------------------ seed and demo workspaces
    def seed(self, workspace: str = "local", anchor: datetime | None = None, only_if_new: bool = False) -> bool:
        bundle = seed.build(self.run, anchor)
        return self.store.load_seed(workspace, bundle, only_if_new=only_if_new)

    def prepare_demo_workspace(self, workspace: str, on_create=None) -> None:
        """Demo mode: purge old workspaces, then give a new visitor their own copy of the sample data."""
        self._maybe_purge()
        if self.store.workspace_exists(workspace):
            return
        if on_create:
            on_create()  # e.g. the rate limit, so creating workspaces is not free
        if self.max_workspaces and self.store.count_workspaces() >= self.max_workspaces:
            raise Conflict("The demo is full for today. Try again tomorrow.")
        self.seed(workspace, only_if_new=True)

    def _maybe_purge(self) -> None:
        if not self.settings.ttl_hours:
            return
        with self._purge_lock:
            if time.monotonic() - self._last_purge < self.purge_every:
                return
            self._last_purge = time.monotonic()
        self.store.purge(self.settings.ttl_hours)

    def reset(self, workspace: str) -> None:
        self.store.delete_workspace(workspace)

    # ------------------------------------------------------------------ messages and decisions
    def _make_room(self, workspace: str) -> None:
        s = self.settings
        if s.max_tickets and self.store.count_visitor_messages(workspace) >= s.max_tickets:
            raise Conflict(f"This workspace holds {s.max_tickets} new messages. Reset it to add more.")
        if s.max_total and self.store.count_visitor_messages() >= s.max_total:
            raise Conflict("The demo is full for today. Try again tomorrow.")

    def add_message(self, workspace: str, body: str, *, channel: str = "web", external_id: str | None = None,
                    thread_id: int | None = None, customer_id: int | None = None,
                    customer_name: str | None = None) -> tuple[dict, bool]:
        """Add a customer message, run the pipeline and return (thread detail, created).

        Idempotent by external_id within a workspace: a repeat returns the first message's thread and
        runs nothing.
        """
        if not isinstance(body, str) or not body.strip():
            raise ValueError("body must be non-empty text")
        body = body.strip()
        if len(body) > MAX_MESSAGE:
            raise ValueError(f"body is longer than {MAX_MESSAGE} characters")
        if channel not in CHANNELS:
            raise ValueError(f"channel must be one of {', '.join(CHANNELS)}")
        if external_id is not None:
            existing = self.store.find_message(workspace, external_id)
            if existing:
                return self.store.thread(workspace, existing["thread_id"]), False
        if thread_id is not None:
            self.store.thread_customer(workspace, thread_id)  # 404 before running the pipeline
        elif customer_id is not None and not self.store.customer_exists(workspace, customer_id):
            raise NotFound(f"No customer {customer_id}")
        self._make_room(workspace)
        record = self.run(body)
        received = datetime.now(timezone.utc)
        due = iso(seed.due_after(received, record["triage"].get("urgency")))
        ids, created = self.store.add_inbound(
            workspace, body=body, channel=channel, run=record, due_at=due, external_id=external_id,
            thread_id=thread_id, customer_id=customer_id, customer_name=customer_name)
        return self.store.thread(workspace, ids["thread_id"]), created

    def decide(self, workspace: str, thread_id: int, run_id: int, action: str, reviewer: str,
               final_text: str | None = None, reason: str | None = None, acknowledged: bool = False) -> dict:
        decision = self.store.decide(workspace, thread_id, run_id, action, reviewer, final_text, reason,
                                     acknowledged)
        return {"decision": decision, "thread": self.store.thread(workspace, thread_id)}
