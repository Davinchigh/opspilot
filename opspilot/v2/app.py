"""FastAPI back end for the v2 inbox.

Keeps the version 1 protections: token auth (or local host names only, which blocks DNS rebinding),
a per-visitor workspace in demo mode, a per-address rate limit on writes, workspace and total caps,
a 24 hour purge in demo mode, a request body size limit and JSON-only writes. Errors always have the
shape {"error": "..."}.

Run locally:  python -m opspilot.v2 serve   (docs at /api/docs)
"""
import hmac
import json
import re
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..config import Settings
from ..store import Conflict, NotFound
from .service import CHANNELS, MAX_MESSAGE, InboxService, TooMany
from .store import STATUSES

LOCAL = {"127.0.0.1", "localhost", "::1"}
WORKSPACE = re.compile(r"[a-f0-9]{32}")
MAX_BODY = 32_000


class Unauthorised(Exception):
    pass


# ---------------------------------------------------------------------- request models
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Channel = Literal["whatsapp", "instagram", "web", "email", "sms"]
assert set(CHANNELS) == set(Channel.__args__)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewMessage(Strict):
    """A customer message. Without thread_id it starts a new thread."""
    body: Annotated[Text, Field(max_length=MAX_MESSAGE)]
    external_id: Annotated[Text, Field(max_length=200)] | None = None
    channel: Channel = "web"
    thread_id: Annotated[int, Field(ge=1)] | None = None
    customer_id: Annotated[int, Field(ge=1)] | None = None
    customer_name: Annotated[Text, Field(max_length=100)] | None = None


class ThreadMessage(Strict):
    body: Annotated[Text, Field(max_length=MAX_MESSAGE)]
    external_id: Annotated[Text, Field(max_length=200)] | None = None


class DecisionIn(Strict):
    run_id: Annotated[int, Field(ge=1)]
    action: Literal["approve", "edit", "reject"]
    reviewer: Annotated[Text, Field(max_length=100)]
    final_text: Annotated[str, Field(max_length=MAX_MESSAGE)] | None = None
    reason: Annotated[str, Field(max_length=500)] | None = None
    # Strict: only JSON true counts as an explicit acknowledgement, not "true" or 1.
    acknowledged: StrictBool = False


# ---------------------------------------------------------------------- response models
class CustomerRef(BaseModel):
    id: int
    name: str


class ThreadSummary(BaseModel):
    id: int
    channel: str
    status: str
    customer: CustomerRef
    preview: str
    last_customer_message_at: str | None
    due_at: str | None
    updated_at: str
    latest_run_id: int | None
    intent: str | None
    urgency: str | None
    handoff_reasons: list[str]
    abstained: bool | None
    abstain_reason: str | None


class ThreadList(BaseModel):
    threads: list[ThreadSummary]
    total: int
    limit: int
    offset: int


class Thread(BaseModel):
    id: int
    customer_id: int
    channel: str
    status: str
    last_customer_message_at: str | None
    due_at: str | None
    latest_run_id: int | None
    created_at: str
    updated_at: str


class Customer(BaseModel):
    id: int
    name: str
    phone: str | None
    email: str | None
    area: str | None
    notes: str
    created_at: str


class Message(BaseModel):
    id: int
    direction: Literal["in", "out", "note"]
    body: str
    author: str
    external_id: str | None
    origin: str
    created_at: str


class HistoryItem(BaseModel):
    id: int
    channel: str
    status: str
    last_customer_message_at: str | None
    created_at: str
    preview: str


class OrderItem(BaseModel):
    product: str
    quantity: int
    unit_price_ghs: float


class Order(BaseModel):
    id: int
    customer_id: int
    reference: str
    items: list[OrderItem]
    total_ghs: float
    status: str
    fulfilment: str
    area: str | None
    due_at: str
    created_at: str


class Decision(BaseModel):
    id: int
    thread_id: int
    run_id: int
    reviewer: str
    action: str
    final_text: str | None
    edit_distance: int
    reason: str | None
    acknowledged: bool
    created_at: str


class Passage(BaseModel):
    id: str
    score: float
    text: str


class Run(BaseModel):
    id: int
    thread_id: int
    message_id: int
    engine: str
    model: str
    prompt_version: str
    knowledge_version: str
    triage: dict[str, Any]
    passages: list[Passage]
    draft: str
    citations: list[str]
    abstained: bool
    abstain_reason: str | None
    handoff_reasons: list[str]
    latency_ms: float
    input_tokens: int
    output_tokens: int
    cost_usd: float
    created_at: str
    decision: Decision | None = None


class ThreadDetail(BaseModel):
    thread: Thread
    customer: Customer
    messages: list[Message]
    history: list[HistoryItem]
    orders: list[Order]
    latest_run: Run | None


class MessageResult(BaseModel):
    duplicate: bool
    thread: ThreadDetail


class DecisionResult(BaseModel):
    decision: Decision
    delivery: str
    thread: ThreadDetail


class AuditEvent(BaseModel):
    id: int
    created_at: str
    thread_id: int | None
    customer: str | None
    actor: str
    action: str
    detail: dict[str, Any]


class Section(BaseModel):
    id: str
    slug: str
    text: str


class Document(BaseModel):
    document: str
    sections: list[Section]


class Knowledge(BaseModel):
    version: str
    section_count: int
    documents: list[Document]


class KnowledgeGap(BaseModel):
    id: int
    thread_id: int
    run_id: int
    message_id: int
    question: str
    intent: str | None
    reason: str
    detail: str
    knowledge_version: str
    created_at: str


class KnowledgeGapList(BaseModel):
    gaps: list[KnowledgeGap]
    total: int
    limit: int
    offset: int


# ---------------------------------------------------------------------- body size limit
class BodyLimit:
    """Rejects bodies over `limit` bytes, by Content-Length and by the bytes actually received.

    The body is read (up to the limit) before the app runs, then replayed, so nothing downstream can
    read more than the limit.
    """

    def __init__(self, app, limit: int = MAX_BODY):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, send)
        length = dict(scope["headers"]).get(b"content-length")
        if length is not None and (not length.isdigit() or int(length) > self.limit):
            return await self._reject(send)
        chunks, size, more = [], 0, True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > self.limit:
                return await self._reject(send)
            chunks.append(chunk)
            more = message.get("more_body", False)
        body, sent = b"".join(chunks), False

        async def replay():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay, send)

    @staticmethod
    async def _reject(send):
        data = json.dumps({"error": f"request body is larger than {MAX_BODY} bytes"}).encode()
        await send({"type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(data)).encode())]})
        await send({"type": "http.response.body", "body": data})


# ---------------------------------------------------------------------- app
def create_app(settings: Settings | None = None, service: InboxService | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    service = service or InboxService(settings)
    app = FastAPI(
        title="OpsPilot inbox API", version="2.0.0-phase2",
        description="Customer conversations with cited drafts. A person approves every reply; nothing is sent.",
        docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None)
    app.state.service = service
    app.add_middleware(BodyLimit, limit=MAX_BODY)

    def error(status: int, message: str) -> JSONResponse:
        return JSONResponse({"error": message}, status_code=status, headers={"Cache-Control": "no-store"})

    @app.exception_handler(RequestValidationError)
    async def invalid(_, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", ()) if p not in ("body", "query", "path"))
        return error(400, f"{where}: {first.get('msg', 'invalid request')}" if where else
                     first.get("msg", "invalid request"))

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_, exc: StarletteHTTPException):
        return error(exc.status_code, str(exc.detail))

    for kind, status in ((NotFound, 404), (Conflict, 409), (TooMany, 429), (Unauthorised, 401),
                         (ValueError, 400)):
        app.add_exception_handler(kind, lambda _, exc, status=status: error(status, str(exc)))

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    # ------------------------------------------------------------------ dependencies
    def address(request: Request) -> str:
        # x-real-ip is set by the hosting proxy; the socket address is used locally.
        given = request.headers.get("x-real-ip") if settings.demo else None
        return given or (request.client.host if request.client else "unknown")

    def limit(request: Request) -> None:
        if settings.rate_per_minute and service.store.hit(f"ip:{address(request)}") > settings.rate_per_minute:
            raise TooMany("Too many requests. Wait a minute and try again.")

    def workspace(request: Request) -> str:
        if settings.token:
            given = request.headers.get("Authorization", "").encode()
            if not hmac.compare_digest(given, f"Bearer {settings.token}".encode()):
                raise Unauthorised("not authorised")
        elif not settings.demo:
            # Without a token, only answer to local host names (blocks DNS rebinding).
            if request.url.hostname not in LOCAL:
                raise Unauthorised("not authorised")
        if not settings.demo:
            return "local"
        name = request.headers.get("X-Workspace", "")
        if not WORKSPACE.fullmatch(name):
            raise ValueError("send an X-Workspace header: 32 characters, 0-9 and a-f")
        service.prepare_demo_workspace(name, on_create=lambda: limit(request))
        return name

    def writer(request: Request, ws: Annotated[str, Depends(workspace)]) -> str:
        # Requiring JSON stops plain cross-site form posts.
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            raise ValueError("Content-Type must be application/json")
        limit(request)
        return ws

    Reader = Annotated[str, Depends(workspace)]
    Writer = Annotated[str, Depends(writer)]
    ThreadId = Annotated[int, Path(ge=1, le=10**12)]

    # ------------------------------------------------------------------ routes
    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/api/meta")
    def meta(ws: Reader):
        return {"engine": service.engine, "model": settings.model if service.pipeline.client else "rules",
                "prompt_version": service.prompt_version, "knowledge_version": service.knowledge_version,
                "demo": settings.demo, "sending": "simulated: approved replies are recorded, never sent"}

    @app.get("/api/threads", response_model=ThreadList)
    def list_threads(ws: Reader,
                     status: Literal["open", "needs_reply", "handoff", "replied", "rejected"] | None = None,
                     channel: Channel | None = None,
                     customer_id: Annotated[int | None, Query(ge=1)] = None,
                     q: Annotated[str | None, Query(max_length=100)] = None,
                     limit_: Annotated[int, Query(alias="limit", ge=1, le=200)] = 50,
                     offset: Annotated[int, Query(ge=0, le=100_000)] = 0):
        assert status in (None, "open", *STATUSES)
        return service.store.list_threads(ws, status, channel, customer_id, (q or "").strip() or None,
                                          limit_, offset)

    @app.get("/api/threads/{thread_id}", response_model=ThreadDetail)
    def get_thread(thread_id: ThreadId, ws: Reader):
        return service.store.thread(ws, thread_id)

    def added(detail: dict, created: bool) -> JSONResponse:
        body = MessageResult(duplicate=not created, thread=detail).model_dump(mode="json")
        return JSONResponse(body, status_code=201 if created else 200)

    @app.post("/api/messages", response_model=MessageResult, status_code=201,
              responses={200: {"model": MessageResult, "description": "Repeated external_id"}})
    def add_message(data: NewMessage, ws: Writer):
        detail, created = service.add_message(
            ws, data.body, channel=data.channel, external_id=data.external_id, thread_id=data.thread_id,
            customer_id=data.customer_id, customer_name=data.customer_name)
        return added(detail, created)

    @app.post("/api/threads/{thread_id}/messages", response_model=MessageResult, status_code=201,
              responses={200: {"model": MessageResult, "description": "Repeated external_id"}})
    def add_thread_message(thread_id: ThreadId, data: ThreadMessage, ws: Writer):
        detail, created = service.add_message(ws, data.body, external_id=data.external_id, thread_id=thread_id)
        return added(detail, created)

    @app.post("/api/threads/{thread_id}/decision", response_model=DecisionResult)
    def decide(thread_id: ThreadId, data: DecisionIn, ws: Writer):
        result = service.decide(ws, thread_id, data.run_id, data.action, data.reviewer, data.final_text,
                                data.reason, data.acknowledged)
        delivery = ("not sent: the reply was rejected" if data.action == "reject"
                    else "simulated: the reply was added to the thread; nothing was sent")
        return {**result, "delivery": delivery}

    @app.get("/api/knowledge", response_model=Knowledge)
    def knowledge(ws: Reader):
        return service.knowledge()

    @app.get("/api/knowledge-gaps", response_model=KnowledgeGapList)
    def knowledge_gaps(ws: Reader,
                       reason: Annotated[str | None, Query(max_length=50)] = None,
                       limit_: Annotated[int, Query(alias="limit", ge=1, le=200)] = 50,
                       offset: Annotated[int, Query(ge=0, le=100_000)] = 0):
        return service.store.knowledge_gaps(ws, reason, limit_, offset)

    @app.get("/api/audit", response_model=list[AuditEvent])
    def audit(ws: Reader, limit_: Annotated[int, Query(alias="limit", ge=1, le=1000)] = 200,
              thread_id: Annotated[int | None, Query(ge=1)] = None):
        return service.store.audit(ws, limit_, thread_id)

    @app.get("/api/audit.csv", response_class=Response)
    def audit_csv(ws: Reader):
        return Response(service.store.audit_csv(ws), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="opspilot-audit.csv"'})

    @app.post("/api/reset")
    def reset(ws: Writer):
        # Demo only: the local audit log stays append-only.
        if not settings.demo:
            raise ValueError("reset is only available in the public demo")
        service.reset(ws)
        return {"ok": True}

    return app
