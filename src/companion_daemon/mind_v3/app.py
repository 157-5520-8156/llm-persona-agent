"""Mind v3 — FastAPI HTTP Ingress & Observability App."""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

from companion_daemon.onebot_adapter import event_token_is_valid

from .clock import Clock
from .config import MindV3Config
from .dashboard_ui import render_mind_v3_dashboard_html
from .runtime import MindV3Runtime

logger = logging.getLogger(__name__)

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


def _require_loopback(request: Request) -> None:
    client_host = (request.client.host if request.client else "").strip().lower()
    if client_host not in _LOOPBACK_HOSTS:
        raise HTTPException(status_code=403, detail="loopback_only")


def create_mind_v3_app(
    *,
    config: MindV3Config | None = None,
    runtime: MindV3Runtime | None = None,
    start_scheduler: bool = True,
    clock: Clock | None = None,
) -> FastAPI:
    """Create the Mind v3 FastAPI app exposing OneBot webhook, health, and loopback snapshot."""
    owns_runtime = runtime is None
    rt = runtime if runtime is not None else MindV3Runtime(config=config, clock=clock)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if start_scheduler:
            await rt.start()
        try:
            yield
        finally:
            if owns_runtime:
                await rt.aclose()
            else:
                await rt.stop()

    app = FastAPI(title="Mind v3 Companion Daemon", lifespan=lifespan)
    app.state.mind_v3_runtime = rt

    @app.post("/onebot/event")
    async def onebot_event(request: Request) -> dict[str, Any]:
        authorization = request.headers.get("authorization")
        x_signature = request.headers.get("x-signature")
        if not event_token_is_valid(
            rt.config.onebot_event_token,
            authorization=authorization,
            x_signature=x_signature,
        ):
            raise HTTPException(status_code=401, detail="invalid_event_token")

        try:
            payload = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="invalid_json") from exc

        if not isinstance(payload, dict):
            return {"status": "ok"}

        # Fast-path ignore heartbeats and group traffic without touching ingress queues.
        if (
            payload.get("post_type") == "meta_event"
            or payload.get("message_type") == "group"
            or payload.get("group_id") not in (None, "", 0, "0")
        ):
            return {"status": "ok"}

        await rt.ingest_onebot_event(payload)
        return {"status": "ok"}

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return rt.health_snapshot()

    @app.get("/mind-v3/snapshot")
    async def mind_v3_snapshot(request: Request) -> dict[str, Any]:
        _require_loopback(request)
        return rt.state_snapshot()

    @app.get("/dashboard", response_class=HTMLResponse)
    async def mind_v3_dashboard(request: Request) -> HTMLResponse:
        _require_loopback(request)
        return HTMLResponse(
            content=render_mind_v3_dashboard_html(),
            headers={"Cache-Control": "private, no-store"},
        )

    @app.get("/mind-v3/dashboard/data")
    async def mind_v3_dashboard_data(request: Request) -> dict[str, Any]:
        _require_loopback(request)
        return rt.dashboard_snapshot()

    @app.post("/mind-v3/interactions")
    async def mind_v3_create_interaction(request: Request) -> dict[str, Any]:
        _require_loopback(request)
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="invalid_json") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="json_object_required")
        try:
            eta_raw = body.get("eta_minutes")
            eta_val = int(eta_raw) if eta_raw is not None else 0
            created = await rt.dispatch_real_world_interaction(
                kind=str(body.get("kind") or "custom"),
                title=str(body.get("title") or ""),
                detail=str(body.get("detail") or ""),
                sender_note=str(body.get("sender_note") or ""),
                target_place=str(body.get("target_place") or ""),
                amount_cny=body.get("amount_cny"),
                eta_minutes=eta_val,
                deliver_immediately_in_background=bool(body.get("background", True)),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "ok", "interaction": created}

    @app.post("/mind-v3/interactions/{interaction_id}/deliver")
    async def mind_v3_deliver_interaction(interaction_id: str, request: Request) -> dict[str, Any]:
        _require_loopback(request)
        delivered = await rt.deliver_real_world_interaction(interaction_id)
        if delivered is None:
            raise HTTPException(status_code=404, detail="interaction_not_found")
        return {"status": "ok", "interaction": delivered}

    @app.post("/mind-v3/interactions/{interaction_id}/receive")
    async def mind_v3_receive_interaction(interaction_id: str, request: Request) -> dict[str, Any]:
        _require_loopback(request)
        try:
            body = await request.json()
        except Exception:
            body = {}
        note = str(body.get("receiver_note") or "") if isinstance(body, dict) else ""
        settled = await rt.receive_companion_interaction(interaction_id, receiver_note=note)
        if settled is None:
            raise HTTPException(status_code=404, detail="interaction_not_found")
        return {"status": "ok", "interaction": settled}

    @app.get("/mind-v3/media/{asset_id}")
    async def mind_v3_media_asset(asset_id: str, request: Request) -> FileResponse:
        _require_loopback(request)
        asset = rt.store.get_media_asset(asset_id) if hasattr(rt.store, "get_media_asset") else None
        if not asset or not asset.get("file_path"):
            raise HTTPException(status_code=404, detail="media_not_found")
        path = Path(str(asset["file_path"])).resolve()
        if not path.is_file():
            raise HTTPException(status_code=404, detail="media_file_missing")
        return FileResponse(str(path), headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/mind-v3/voice/{filename}")
    async def mind_v3_voice_file(filename: str, request: Request) -> FileResponse:
        _require_loopback(request)
        safe_name = Path(filename).name
        if not safe_name or safe_name != filename or "/" in filename or "\\" in filename:
            raise HTTPException(status_code=400, detail="invalid_filename")
        vdir = getattr(rt.media, "_voice_dir", None)
        if vdir is None:
            raise HTTPException(status_code=404, detail="voice_dir_unavailable")
        resolved_dir = Path(vdir).resolve()
        target = (resolved_dir / safe_name).resolve()
        if resolved_dir not in target.parents or not target.is_file():
            raise HTTPException(status_code=404, detail="voice_file_not_found")
        return FileResponse(str(target), headers={"Cache-Control": "private, max-age=3600"})

    return app
