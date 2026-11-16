from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
import asyncio
import hashlib
import json
import logging
from pathlib import Path
import secrets
import time
from urllib.parse import parse_qs
from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from companion_daemon.config import Settings, get_settings
from companion_daemon.models import CompanionReply, IncomingMessage
from companion_daemon.world_v2.http_capture_host import (
    HttpV2CaptureHost,
    build_http_v2_capture_host,
)
from companion_daemon.world_v2.errors import IdempotencyConflict, LedgerIntegrityError
from companion_daemon.world_v2.dashboard_operator_http import (
    DashboardHomeSource,
    DashboardHomeSourceError,
    QQDashboardHomeHttpAdapter,
)
from companion_daemon.world_v2.platform_action_executor import MediaProviderTransport
from companion_daemon.world_v2.production_turn_application import MediaPreviewDeployment
from companion_daemon.world_v2.semantic_chat_composition import (
    unavailable_life_source_authority_health,
)
from companion_daemon.world_v2.model_usage_budget import WorldV2UsageStore
from companion_daemon.world_v2.process_health import (
    compile_process_health,
    ledger_path_is_writable,
)
from companion_daemon.world_v2.world_v2_dashboard_ui import (
    DASHBOARD_APP_JS,
    DASHBOARD_HTML,
    DASHBOARD_SESSION_COOKIE,
    DASHBOARD_SESSION_TTL_SECONDS,
    DashboardSessionCodec,
    dashboard_http_origin,
    LOGIN_HTML,
    UNAVAILABLE_HTML,
)
_LOG = logging.getLogger(__name__)
@dataclass(frozen=True, slots=True)
class HttpV2ASGIDeployment:
    settings: Settings
    media_preview: MediaPreviewDeployment | None = None
    media_transport: MediaProviderTransport | None = None
    dashboard_home_source: DashboardHomeSource | None = None
    def __post_init__(self) -> None:
        if (self.media_preview is None) != (self.media_transport is None):
            raise ValueError(
                "HTTP media preview deployment and durable transport must be supplied together"
            )
    def build_capture(self, *, bootstrap_at: datetime | None) -> HttpV2CaptureHost:
        return build_http_v2_capture_host(
            settings=self.settings,
            bootstrap_at=bootstrap_at,
            media_preview=self.media_preview,
            media_transport=self.media_transport,
        )
@asynccontextmanager
async def lifespan(_app: FastAPI):
    _app.state.http_v2_closing = False
    try:
        yield
    finally:
        shutdown = getattr(_app.state, "http_v2_shutdown_task", None)
        if shutdown is None:
            shutdown = asyncio.create_task(
                _shutdown_http_v2_capture(_app),
                name="http-v2-asgi-shutdown",
            )
            _app.state.http_v2_shutdown_task = shutdown
        await asyncio.shield(shutdown)
async def _shutdown_http_v2_capture(asgi_app: FastAPI) -> None:
    asgi_app.state.http_v2_closing = True
    warmup_owner = getattr(asgi_app.state, "http_v2_warmup_owner_task", None)
    if warmup_owner is not None:
        try:
            await asyncio.shield(warmup_owner)
        except Exception:
            pass
    capture = _existing_http_v2_capture(asgi_app)
    if capture is None:
        return
    await capture.aclose()
    wait_for_quiescence = getattr(
        capture,
        "wait_for_shutdown_quiescence",
        None,
    )
    if callable(wait_for_quiescence):
        await wait_for_quiescence()
app = FastAPI(title="Girl Agent Companion Daemon route catalog", lifespan=lifespan)
app.state.dashboard_session_secret = secrets.token_bytes(32)
app.state.dashboard_home_source = None
app.mount(
    "/assets", StaticFiles(directory=Path(__file__).resolve().parents[2] / "assets"), name="assets"
)
app.mount(
    "/dashboard-static",
    StaticFiles(directory=Path(__file__).resolve().parent / "static"),
    name="dashboard-static",
)
app.mount(
    "/pixel-home",
    StaticFiles(directory=Path(__file__).resolve().parents[2] / "prototypes" / "pixel-home"),
    name="pixel-home",
)
http_v2_capture: HttpV2CaptureHost | None = None
_HTTP_V2_MESSAGE_READY_WAIT_SECONDS = 5.0
class HttpV2NotReady(RuntimeError):
    """The World-v2 capture is still warming and no ingress was accepted."""
def _existing_http_v2_capture(asgi_app: FastAPI) -> HttpV2CaptureHost | None:
    if asgi_app is app:
        return http_v2_capture
    return getattr(asgi_app.state, "http_v2_capture", None)
def _http_v2_capture(
    *,
    asgi_app: FastAPI | None = None,
    bootstrap_at: datetime | None = None,
) -> HttpV2CaptureHost:
    global http_v2_capture
    target_app = asgi_app or app
    if getattr(target_app.state, "http_v2_closing", False):
        raise RuntimeError("HTTP World-v2 capture is shutting down")
    existing = _existing_http_v2_capture(target_app)
    if existing is not None:
        return existing
    started = time.perf_counter()
    _LOG.warning("HTTP World v2 capture build started bootstrap_at=%s", bootstrap_at)
    deployment = getattr(target_app.state, "http_v2_deployment", None)
    capture = (
        deployment.build_capture(bootstrap_at=bootstrap_at)
        if isinstance(deployment, HttpV2ASGIDeployment)
        else build_http_v2_capture_host(settings=get_settings(), bootstrap_at=bootstrap_at)
    )
    target_app.state.http_v2_capture = capture
    if target_app is app:
        http_v2_capture = capture
    _LOG.warning(
        "HTTP World v2 capture build completed bootstrap_at=%s duration_ms=%.1f",
        bootstrap_at,
        (time.perf_counter() - started) * 1000,
    )
    return capture
def _schedule_http_v2_warmup(*, asgi_app: FastAPI) -> None:
    if getattr(asgi_app.state, "http_v2_closing", False):
        return
    if _existing_http_v2_capture(asgi_app) is not None:
        return
    existing_task = getattr(asgi_app.state, "http_v2_warmup_task", None)
    if existing_task is not None:
        return
    owner = asyncio.create_task(
        asyncio.to_thread(_http_v2_capture, asgi_app=asgi_app),
        name="http-v2-warmup-owner",
    )
    async def join_owner() -> object:
        return await asyncio.shield(owner)
    task = asyncio.create_task(join_owner(), name="http-v2-warmup-waiter")
    def report_warmup_failure(completed: asyncio.Task[object]) -> None:
        if not completed.cancelled():
            error = completed.exception()
            if error is not None:
                _LOG.error("HTTP World v2 capture warmup failed", exc_info=error)
    owner.add_done_callback(report_warmup_failure)
    asgi_app.state.http_v2_warmup_owner_task = owner
    asgi_app.state.http_v2_warmup_task = task
def _http_v2_capture_health(*, asgi_app: FastAPI) -> dict[str, str]:
    if _existing_http_v2_capture(asgi_app) is not None:
        return {"status": "ready"}
    task = getattr(asgi_app.state, "http_v2_warmup_task", None)
    if task is None:
        return {"status": "cold"}
    if not task.done():
        return {"status": "warming"}
    if task.cancelled():
        return {"status": "failed", "failure_code": "warmup_cancelled"}
    error = task.exception()
    if isinstance(error, LedgerIntegrityError):
        failure_code = "ledger_integrity_error"
    elif error is not None:
        failure_code = "capture_initialization_failed"
    else:
        failure_code = "capture_not_installed"
    return {"status": "failed", "failure_code": failure_code}
def _unavailable_character_interior_health() -> dict[str, object]:
    return {
        "status": "unavailable",
        "installed": False,
        "semantic_author_count": 0,
        "primary_author_model": None,
        "primary_author_route": None,
        "legacy_interface_invocations": 0,
        "parallel_character_author_conflicts": 0,
        "dual_write_conflicts": 0,
        "metrics_available": False,
        "warning": True,
        "warning_reasons": ["character_interior.composition_unavailable"],
    }
async def _http_v2_capture_async(
    *,
    asgi_app: FastAPI,
    bootstrap_at: datetime | None = None,
    wait_timeout_seconds: float | None = None,
) -> HttpV2CaptureHost:
    if getattr(asgi_app.state, "http_v2_closing", False):
        raise HttpV2NotReady("World-v2 capture is shutting down")
    existing = _existing_http_v2_capture(asgi_app)
    if existing is not None:
        return existing
    task = getattr(asgi_app.state, "http_v2_warmup_task", None)
    owner = getattr(asgi_app.state, "http_v2_warmup_owner_task", None)
    if owner is not None and not owner.done() and (task is None or task.done()):
        async def rejoin_owner() -> object:
            return await asyncio.shield(owner)
        task = asyncio.create_task(
            rejoin_owner(),
            name="http-v2-warmup-waiter",
        )
        asgi_app.state.http_v2_warmup_task = task
    elif owner is None or owner.done():
        owner = asyncio.create_task(
            asyncio.to_thread(
                _http_v2_capture,
                asgi_app=asgi_app,
                bootstrap_at=bootstrap_at,
            ),
            name="http-v2-warmup-owner",
        )
        async def join_owner() -> object:
            return await asyncio.shield(owner)
        task = asyncio.create_task(join_owner(), name="http-v2-warmup-waiter")
        asgi_app.state.http_v2_warmup_owner_task = owner
        asgi_app.state.http_v2_warmup_task = task
    if wait_timeout_seconds is None:
        await task
    else:
        try:
            async with asyncio.timeout(wait_timeout_seconds):
                await asyncio.shield(task)
        except TimeoutError as exc:
            raise HttpV2NotReady("World-v2 capture is still warming") from exc
    return _existing_http_v2_capture(asgi_app) or _http_v2_capture(
        asgi_app=asgi_app, bootstrap_at=bootstrap_at
    )
def _build_dashboard_home_source(settings: Settings) -> DashboardHomeSource | None:
    token = (settings.world_v2_dashboard_operator_token or "").strip()
    if not token:
        return None
    return QQDashboardHomeHttpAdapter(
        base_url=settings.qq_c2c_adapter_url,
        operator_token=token,
    )
def create_http_asgi_app(
    *,
    settings: Settings,
    media_preview: MediaPreviewDeployment | None = None,
    media_transport: MediaProviderTransport | None = None,
    dashboard_home_source: DashboardHomeSource | None = None,
) -> FastAPI:
    resolved_dashboard_home_source = (
        dashboard_home_source
        if dashboard_home_source is not None
        else _build_dashboard_home_source(settings)
    )
    deployment = HttpV2ASGIDeployment(
        settings=settings,
        media_preview=media_preview,
        media_transport=media_transport,
        dashboard_home_source=resolved_dashboard_home_source,
    )
    configured = FastAPI(
        title="Girl Agent Companion Daemon (World v2)",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    configured.router.routes.extend(app.router.routes)
    configured.exception_handlers.update(app.exception_handlers)
    configured.state.http_v2_deployment = deployment
    configured.state.http_v2_capture = None
    configured.state.http_v2_closing = False
    configured.state.http_v2_warmup_owner_task = None
    configured.state.http_v2_warmup_task = None
    configured.state.http_v2_shutdown_task = None
    configured.state.dashboard_session_secret = secrets.token_bytes(32)
    configured.state.dashboard_home_source = resolved_dashboard_home_source
    return configured
def _http_v2_ingress_evidence(
    message: IncomingMessage,
) -> tuple[tuple[str, ...], dict[str, object]]:
    if len(message.attachments) > 16:
        raise ValueError("HTTP capture supports at most 16 attachments per message")
    attachment_evidence = [
        {
            "message_id": message.message_id,
            "index": index,
            "attachment": attachment.model_dump(mode="json"),
        }
        for index, attachment in enumerate(message.attachments)
    ]
    attachment_refs = tuple(
        "attachment:http:"
        + str(item["attachment"].get("kind") or "unknown")
        + ":sha256:"
        + hashlib.sha256(
            json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        for item in attachment_evidence
    )
    metadata: dict[str, object] = {}
    if attachment_evidence:
        metadata["attachments"] = attachment_evidence
    if message.channel_id:
        metadata["channel_id"] = message.channel_id
    if message.emoji:
        metadata["emoji"] = list(message.emoji)
    if message.sticker_kind:
        metadata["sticker_kind"] = message.sticker_kind
    if message.reply_target:
        metadata["reply_target"] = message.reply_target
    if message.source_message_ids:
        metadata["source_message_ids"] = list(message.source_message_ids)
    if message.source_messages:
        metadata["source_messages"] = [
            source.model_dump(mode="json") for source in message.source_messages
        ]
    return attachment_refs, metadata
def _http_v2_settings(asgi_app: FastAPI) -> Settings:
    deployment = getattr(asgi_app.state, "http_v2_deployment", None)
    return deployment.settings if isinstance(deployment, HttpV2ASGIDeployment) else get_settings()
def _model_usage_health(asgi_app: FastAPI) -> dict[str, object]:
    capture = _existing_http_v2_capture(asgi_app)
    reader = getattr(capture, "usage_budget_health", None) if capture is not None else None
    if callable(reader):
        snapshot = reader()
        if isinstance(snapshot, dict):
            return snapshot
    try:
        settings = _http_v2_settings(asgi_app)
        store = WorldV2UsageStore(
            path=str(settings.database_path),
            monthly_cost_target_cny=settings.world_v2_monthly_cost_target_cny,
        )
        return store.budget_state(
            monthly_budget_cny=settings.monthly_budget_cny,
            daily_budget_cny=settings.daily_budget_cny,
            soft_daily_budget_cny=settings.soft_daily_budget_cny,
        )
    except Exception:
        return {
            "status": "disabled",
            "calls_per_user_message": None,
            "cache_hit_rate": None,
            "invalid_cost_rate": None,
            "purpose_counts": {},
        }
def _dashboard_home_source(asgi_app: FastAPI) -> DashboardHomeSource | None:
    deployment = getattr(asgi_app.state, "http_v2_deployment", None)
    if isinstance(deployment, HttpV2ASGIDeployment):
        return deployment.dashboard_home_source
    source = getattr(asgi_app.state, "dashboard_home_source", None)
    if source is not None:
        return source
    try:
        source = _build_dashboard_home_source(_http_v2_settings(asgi_app))
    except ValueError:
        _LOG.error("World v2 Dashboard owner source configuration is invalid")
        return None
    asgi_app.state.dashboard_home_source = source
    return source
def _dashboard_session_codec(asgi_app: FastAPI) -> DashboardSessionCodec | None:
    token = (_http_v2_settings(asgi_app).world_v2_dashboard_operator_token or "").strip()
    secret = getattr(asgi_app.state, "dashboard_session_secret", None)
    if not token or not isinstance(secret, bytes):
        return None
    return DashboardSessionCodec(operator_token=token, instance_secret=secret)
def _dashboard_session_is_valid(request: Request) -> bool:
    codec = _dashboard_session_codec(request.app)
    return codec is not None and codec.verify(request.cookies.get(DASHBOARD_SESSION_COOKIE))
_LOCAL_DASHBOARD_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
def _is_local_dashboard_request(request: Request) -> bool:
    client = request.client
    host = client.host.strip().lower() if client is not None else ""
    return host in _LOCAL_DASHBOARD_HOSTS
def _require_safe_dashboard_host(request: Request) -> None:
    if not _is_local_dashboard_request(request):
        raise HTTPException(status_code=403, detail="Dashboard is loopback-only")
    host = (request.url.hostname or "").strip().lower()
    if host not in _LOCAL_DASHBOARD_HOSTS:
        raise HTTPException(status_code=403, detail="invalid Dashboard host")
def _dashboard_auth_enabled(asgi_app: FastAPI) -> bool:
    return _http_v2_settings(asgi_app).world_v2_dashboard_auth_enabled
@app.get("/health")
async def health(request: Request) -> dict[str, object]:
    if _existing_http_v2_capture(request.app) is None:
        _schedule_http_v2_warmup(asgi_app=request.app)
    capture_health = _http_v2_capture_health(asgi_app=request.app)
    capture = _existing_http_v2_capture(request.app)
    interior_health: dict[str, object] = _unavailable_character_interior_health()
    if capture is not None:
        interior_health_reader = getattr(capture, "character_interior_health", None)
        if callable(interior_health_reader):
            try:
                candidate = interior_health_reader()
            except Exception:  # pragma: no cover - defensive deployment boundary
                _LOG.exception("CharacterInterior health snapshot failed")
            else:
                if isinstance(candidate, dict):
                    interior_health = candidate
    model_usage = _model_usage_health(request.app)
    writable = ledger_path_is_writable(_http_v2_settings(request.app).database_path)
    verdict = compile_process_health(
        healthy_status="ok",
        character_interior=interior_health,
        capture=capture_health,
        budget=model_usage if isinstance(model_usage, dict) else None,
        ledger_writable=writable,
    )
    response: dict[str, object] = {
        "status": verdict.status,
        "reason": verdict.reason,
        "reasons": list(verdict.reasons),
        "world_v2_capture": capture_health,
        "character_interior": interior_health,
    }
    if capture is not None:
        response["proactive_source_authority"] = capture.proactive_source_authority_health()
        life_health = getattr(capture, "life_source_authority_health", None)
        response["life_source_authority"] = (
            life_health() if callable(life_health) else unavailable_life_source_authority_health()
        )
    response["model_usage"] = model_usage
    return response
@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request) -> HTMLResponse:
    _require_safe_dashboard_host(request)
    if _dashboard_session_codec(request.app) is None or _dashboard_home_source(request.app) is None:
        return HTMLResponse(
            UNAVAILABLE_HTML,
            status_code=503,
            headers={"Cache-Control": "no-store"},
        )
    if _dashboard_auth_enabled(request.app) and not _dashboard_session_is_valid(request):
        return HTMLResponse(LOGIN_HTML, headers={"Cache-Control": "no-store"})
    return HTMLResponse(DASHBOARD_HTML, headers={"Cache-Control": "no-store"})
@app.post("/messages", response_model=None)
async def post_message(
    message: IncomingMessage,
    request: Request,
) -> CompanionReply | JSONResponse:
    if not message.text.strip() and not message.attachments:
        raise HTTPException(status_code=400, detail="text or attachment is required")
    if not message.message_id:
        raise HTTPException(
            status_code=400, detail="message_id is required for idempotent delivery"
        )
    attachment_refs, metadata = _http_v2_ingress_evidence(message)
    try:
        capture = await _http_v2_capture_async(
            asgi_app=request.app,
            bootstrap_at=message.sent_at,
            wait_timeout_seconds=_HTTP_V2_MESSAGE_READY_WAIT_SECONDS,
        )
        result = await capture.respond(
            platform=message.platform,
            platform_user_id=message.platform_user_id,
            platform_message_id=message.message_id,
            text=message.text.strip() or None,
            observed_at=message.sent_at,
            attachment_refs=attachment_refs,
            coalescing_metadata=metadata,
        )
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except HttpV2NotReady as exc:
        raise HTTPException(
            status_code=503,
            detail="World-v2 is warming; retry the same message id",
            headers={"Retry-After": "1"},
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result.text is None:
        return JSONResponse(
            status_code=202,
            content={
                "status": result.status,
                "message_id": message.message_id,
                "world_action_id": result.action_id,
            },
        )
    return CompanionReply(
        canonical_user_id=result.canonical_user_id,
        mood=getattr(result, "mood", "calm"),
        text=result.text,
        text_parts=[result.text],
        world_action_id=result.action_id,
    )
_DEFAULT_V2_EXACT_PATHS = frozenset(
    {
        "/health",
        "/dashboard",
        "/messages",
        "/assets",
        "/dashboard-static",
        "/pixel-home",
    }
)
_DEFAULT_V2_PREFIXES = ("/world-v2/", "/internal/world-v2/")
def _is_default_v2_route_path(path: str) -> bool:
    return path in _DEFAULT_V2_EXACT_PATHS or any(
        path.startswith(prefix) for prefix in _DEFAULT_V2_PREFIXES
    )
def _compose_asgi_app(
    *,
    source: FastAPI,
    title: str,
    include_default_v2_routes: bool,
) -> FastAPI:
    configured = FastAPI(
        title=title,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    configured.router.routes.extend(
        route
        for route in source.router.routes
        if _is_default_v2_route_path(str(getattr(route, "path", ""))) is include_default_v2_routes
    )
    configured.exception_handlers.update(source.exception_handlers)
    configured.state.http_v2_capture = None
    configured.state.dashboard_session_secret = secrets.token_bytes(32)
    return configured
_route_catalog_app = app
app = _compose_asgi_app(
    source=_route_catalog_app,
    title="Girl Agent Companion Daemon (World v2)",
    include_default_v2_routes=True,
)
def main() -> None:
    import uvicorn
    settings = get_settings()
    uvicorn.run("companion_daemon.app:app", host=settings.host, port=settings.port, reload=False)
