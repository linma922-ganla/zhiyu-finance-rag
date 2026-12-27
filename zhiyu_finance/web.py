"""Local HTTP interface. Only server configuration can select a corpus or model."""
from contextlib import asynccontextmanager, closing, nullcontext
import json
import os
from pathlib import Path
import sqlite3
from threading import Lock
from time import perf_counter
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, field_validator
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import config, sync_ledger
from .compatible import ChatEndpoint
from .config import DEMO_DB, SOURCE_DB
from .cpi_review import CpiRelease
from .finance_rag import EmptyCorpusError, FinanceRag, MAX_QUESTION_CHARS
from .generator import LocalModelError
from .releases import ReleaseComparison
from .snapshot import SnapshotRag, temporary_demo
from .web_sync import WebSync, WebSyncError
from .web_annotation import install_annotations


class ModeChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["snapshot", "local"]
    confirm_download: Literal["DOWNLOAD"] | None = None


class TokenChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: SecretStr = Field(min_length=1, max_length=4096)


class AutoSync(BaseModel):
    model_config = ConfigDict(extra="forbid")
    auto: StrictBool
    interval: Literal[15, 30, 60, 180]
    direct: StrictBool | None = None


class HistoryImport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: Literal["csv", "jsonl"]
    content: SecretStr


class ManualSync(BaseModel):
    model_config = ConfigDict(extra="forbid")
    days: int = Field(strict=True)

    @field_validator("days")
    @classmethod
    def window(cls, value):
        if value not in (1, 3, 7):
            raise ValueError("invalid sync window")
        return value


class SyncStatus(BaseModel):
    # Explicit response allowlist. Never serialize credential metadata or paths.
    enabled: Literal[True] = True
    configured: bool
    can_save: bool
    token_source: Literal["env", "stored", "none"]
    auto: bool
    interval: int
    direct: bool
    retry_at: str | None
    running: bool
    verifying: bool
    last_sync: str | None
    message: str
    result: Literal["idle", "success", "partial", "error"]


class DisabledSync(BaseModel):
    enabled: Literal[False]


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)


class Source(BaseModel):
    ref: int
    source_id: str = ""
    published_at: str
    title: str = ""
    feed: str = ""
    text: str
    part: int = 0
    section: str = ""
    event_number: int = 0


class VerifiedFact(BaseModel):
    entity: str
    metric: str
    date: str
    period: str
    scope: str
    value: str
    unit: str
    quote: str
    source_id: str
    ref: int


class Movement(BaseModel):
    code: str
    label: str
    unit: str
    before: str | None = None
    after: str | None = None
    change_pct: str | None = None
    source: str | None = None
    missing: str | None = None


class Review(BaseModel):
    event: CpiRelease
    synthetic: bool
    minutes: int
    start: str
    end: str
    movements: list[Movement]


class Answer(BaseModel):
    answer: str
    route: str
    status: Literal["verified", "sourced", "partial", "refused"]
    synthetic: bool
    elapsed_ms: float
    sources: list[Source]
    facts: list[VerifiedFact] = Field(default_factory=list)
    comparisons: list[ReleaseComparison] = Field(default_factory=list)
    review: Review | None = None


class Service:
    def __init__(self, mode: str, path: Path):
        self.mode = mode
        self.lock = Lock()  # Protect mutable coverage, encoder and generation state.
        self.endpoint = ChatEndpoint.configured() if mode == "compatible" else None
        self.model_state = "untested" if mode in ("compatible", "local") else "off"
        if mode == "local":
            self.rag = FinanceRag(path)
        else:
            self.rag = SnapshotRag(path, demo=mode == "demo", completion=self.endpoint)

    def probe_model(self):
        """Exercise the actual model without indexing or transmitting news."""
        prompt = "仅回复：测试成功"
        if self.mode == "local":
            from .generator import generate_local
            self.rag.encoder.encode(["模型自检"], show_progress_bar=False)
            if not generate_local(prompt, max_new_tokens=16).strip():
                raise LocalModelError("本地生成返回空文本，请检查模型与对话模板。")
        elif self.endpoint:
            self.endpoint(prompt, max_new_tokens=64)
        else:
            return
        self.model_state = "checked"

    def status(self, *, allow_empty=False):
        with self.lock:
            # Date choices and the summary must describe one SQLite snapshot
            # even when a background scan commits during a status refresh.
            coverage, dates, articles = None, [], 0
            if self.rag.source.is_file():
                with closing(sqlite3.connect(self.rag.source.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                    db.execute("BEGIN")
                    try:
                        _, _, dates, _, articles = self.rag.read_coverage(db)
                    except EmptyCorpusError:
                        if not allow_empty:
                            raise
                    if self.mode != "demo":
                        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                        if {"articles", "sync_days"} <= tables:
                            coverage = sync_ledger.describe(db)
                            articles = coverage["articles"]
            elif not allow_empty:
                raise EmptyCorpusError("找不到本地新闻库。")
            return {"coverage": coverage, "mode": self.mode, "model_state": self.model_state,
                    "remote_model": bool(self.endpoint and self.endpoint.remote),
                    "synthetic": self.rag.demo, "articles": articles, "dates": dates,
                    "timezone": "UTC+8", "max_question_chars": MAX_QUESTION_CHARS}

    def ask(self, question: str) -> Answer:
        start = perf_counter()
        with self.lock:
            try:
                result = self.rag.answer(question)
            except LocalModelError:
                self.model_state = "error"
                raise
        route = result["route"]
        sources = [{"ref": n, **row} for n, row in enumerate(result["sources"], 1)]
        status = "sourced"
        if route == "refusal" or (not sources and route != "cpi_review"):
            status = "refused"
        elif route == "verified_facts":
            status = "verified"
        elif "证据不足" in result["answer"]:
            status = "partial"
        return Answer(**{**result, "sources": sources}, status=status,
                      synthetic=self.rag.demo or result.get("review", {}).get("synthetic", False),
                      elapsed_ms=round((perf_counter() - start) * 1000, 2))


UNAVAILABLE = (LocalModelError, EmptyCorpusError, sqlite3.Error, OSError)
FAILURE = "暂时无法读取新闻库或模型，请检查服务端配置。"
MODEL_FAILURE = "模型调用失败。请检查模型目录、设备内存或兼容服务，重新运行 python -m zhiyu_finance.web_setup 自检。"


def event(kind: str, data: dict) -> str:
    return f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def create_app(mode: str | None = None, source: Path | None = None, *, probe=False,
               annotation_db: Path | None = None) -> FastAPI:
    mode = mode or os.environ.get("ZHIYU_WEB_MODE", "demo")
    if mode not in {"demo", "snapshot", "local", "compatible"}:
        raise ValueError("ZHIYU_WEB_MODE 仅支持 demo、snapshot、local、compatible")

    # Imported snapshots and public/demo deployments stay read-only by default.
    managed = (mode != "demo" and (source or SOURCE_DB).resolve() != DEMO_DB.resolve()
               and os.getenv("ZHIYU_WEB_SYNC") == "1"
               and os.getenv("ZHIYU_WEB_BIND", "127.0.0.1") in {"127.0.0.1", "::1"})

    checked = None
    switchable = managed and mode in ("snapshot", "local")
    switch_lock = Lock()
    default_pair = (config.GEN_DIR.resolve() == (config.ROOT / "models/qwen-05b").resolve()
                    and config.EMBED_DIR.resolve() == (config.ROOT / "models/multilingual-minilm").resolve())
    if probe and mode in ("local", "compatible"):
        checked = Service(mode, source or SOURCE_DB)
        checked.probe_model()

    @asynccontextmanager
    async def lifespan(app):
        with (temporary_demo() if mode == "demo" else nullcontext(source or SOURCE_DB)) as path:
            app.state.service = checked or Service(mode, path)
            sync = app.state.sync = WebSync(path) if managed else None
            try:
                if sync:
                    sync.start()
                yield
            finally:
                if sync:
                    await run_in_threadpool(sync.close)

    app = FastAPI(title="知域金融问答", lifespan=lifespan, docs_url=None, redoc_url=None)
    hosts = os.getenv("ZHIYU_WEB_HOSTS", "localhost,127.0.0.1,[::1]").split(",")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[h.strip() for h in hosts])

    @app.middleware("http")
    async def headers(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; object-src 'none'"
        )
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(WebSyncError)
    async def sync_error(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def invalid_question(request, exc):
        if request.url.path == "/api/model":
            return JSONResponse({"detail": "请选择快照或本机已配置的模型。"}, status_code=422)
        if request.url.path.startswith("/api/sync"):
            return JSONResponse({"detail": "请检查金十授权或同步参数。"}, status_code=422)
        return JSONResponse({"detail": f"请输入 1–{MAX_QUESTION_CHARS} 个字符的问题。"}, status_code=422)

    assets = Path(__file__).with_name("web_assets")
    app.mount("/assets", StaticFiles(directory=assets), name="assets")
    install_annotations(app, db=annotation_db)
    install_annotations(app, db=annotation_db, split="dev")

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(assets / "index.html")

    @app.get("/healthz")
    def health():
        try:
            app.state.service.status()
        except UNAVAILABLE:
            raise HTTPException(503, FAILURE) from None
        return {"status": "ok"}

    @app.get("/api/status")
    def status():
        try:
            result = app.state.service.status(allow_empty=managed)
            if switchable:
                result["local_option"] = "Qwen2.5-0.5B" if default_pair else "自定义本地模型"
                from .web_setup import missing_defaults
                result["missing_models"] = [repo for repo, _ in missing_defaults(config)] if default_pair else []
            return result
        except UNAVAILABLE:
            raise HTTPException(503, FAILURE) from None

    def manager(request: Request) -> WebSync:
        # Limit credential changes to the loopback workbench, even if the operator
        # widened TrustedHost for a read-only proxy. Never trust forwarded origins.
        h = request.headers
        if (not app.state.sync or not request.client
                or request.client.host not in {"127.0.0.1", "::1"}
                or request.url.hostname not in {"127.0.0.1", "localhost", "::1"}
                or h.get("x-zhiyu-client") != "workbench"
                or h.get("sec-fetch-site", "same-origin") != "same-origin"
                or (request.method == "POST" and (
                    h.get("origin") != f"{request.url.scheme}://{request.url.netloc}"
                    or h.get("content-type", "").split(";")[0].strip().lower() != "application/json"
                ))):
            raise HTTPException(403, "仅支持在本机工作台管理此设置。")
        return app.state.sync

    @app.post("/api/model")
    def switch_model(request: Request, body: ModeChange):
        manager(request)
        if not switchable:
            raise HTTPException(403, "当前服务不允许切换模型。")
        with switch_lock:
            current = app.state.service
            if body.confirm_download:
                if not default_pair or body.mode != "local":
                    raise HTTPException(409, "只能下载预设的本地模型。")
                from .web_setup import install_defaults, SetupError
                try:
                    install_defaults(config)
                except SetupError as exc:
                    raise HTTPException(409, str(exc)) from None
            if body.mode == current.mode and current.model_state in ("off", "checked"):
                return {"mode": current.mode}
            with current.lock:
                candidate = Service(body.mode, current.rag.source)
                if body.mode == "local":
                    from .doctor import diagnose
                    try:
                        for check in diagnose("local", True, current.rag.source):
                            if not check["ok"] and check["item"] != "database":
                                raise HTTPException(409, check["message"])
                        candidate.probe_model()
                    except HTTPException:
                        raise
                    except Exception:
                        raise HTTPException(503, MODEL_FAILURE) from None
                app.state.service = candidate
                return {"mode": candidate.mode}

    @app.get("/api/sync", response_model=SyncStatus | DisabledSync)
    def sync_status(request: Request):
        if not managed:
            return {"enabled": False}
        return manager(request).status()

    @app.post("/api/sync/token", response_model=SyncStatus)
    def token(request: Request, body: TokenChange):
        return manager(request).save_token(body.token.get_secret_value())

    @app.post("/api/sync/settings", response_model=SyncStatus)
    def configure_sync(request: Request, body: AutoSync):
        return manager(request).configure(body.auto, body.interval, body.direct)

    @app.post("/api/sync/import")
    async def import_history(request: Request):
        sync = manager(request)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 34 * 1024 * 1024:
                raise HTTPException(413, "请使用不超过 16 MiB 的文件。")
            raw.extend(chunk)
        try:
            body = HistoryImport.model_validate_json(raw)
        except ValueError:
            raise HTTPException(422, "请上传有效的 CSV 或 JSONL 文件。") from None
        return await run_in_threadpool(sync.import_history, body.format, body.content.get_secret_value())

    @app.post("/api/sync", status_code=202, response_model=SyncStatus)
    def manual_sync(request: Request, body: ManualSync):
        return manager(request).sync(body.days)

    @app.post("/api/ask", response_model=Answer)
    def ask(body: Question):
        try:
            return app.state.service.ask(body.question)
        except LocalModelError:
            raise HTTPException(503, MODEL_FAILURE) from None
        except UNAVAILABLE:
            raise HTTPException(503, FAILURE) from None

    @app.post("/api/ask/stream", response_class=StreamingResponse,
              responses={200: {"content": {"text/event-stream": {}}}})
    async def stream(body: Question):
        """Send progress, then one validated answer. Never stream an unchecked draft."""
        async def events():
            yield event("progress", {"stage": "search"})
            try:
                result = await run_in_threadpool(app.state.service.ask, body.question)
            except LocalModelError:
                yield event("error", {"detail": MODEL_FAILURE})
                return
            except UNAVAILABLE:
                yield event("error", {"detail": FAILURE})
                return
            yield event("result", result.model_dump(mode="json"))

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"X-Accel-Buffering": "no"})

    return app


def main(*, probe=False):
    import uvicorn

    app = create_app(probe=probe)
    if probe:
        print("模型自检通过。请在服务启动后打开 http://127.0.0.1:8000")
    uvicorn.run(app, host=os.getenv("ZHIYU_WEB_BIND", "127.0.0.1"), port=8000,
                proxy_headers=not (os.getenv("ZHIYU_WEB_SYNC") == "1"))


if __name__ == "__main__":
    main()
