"""Mind v3 — FastAPI HTTP Ingress & Observability App."""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
from typing import Any

from fastapi import FastAPI, HTTPException, Request

from companion_daemon.onebot_adapter import event_token_is_valid

from .config import MindV3Config
from .runtime import MindV3Runtime

logger = logging.getLogger(__name__)

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


def create_mind_v3_app(
    *,
    config: MindV3Config | None = None,
    runtime: MindV3Runtime | None = None,
    start_scheduler: bool = True,
) -> FastAPI:
    """Create the Mind v3 FastAPI app exposing OneBot webhook, health, and loopback snapshot."""
    owns_runtime = runtime is None
    rt = runtime if runtime is not None else MindV3Runtime(config=config)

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
        client_host = (request.client.host if request.client else "").strip().lower()
        if client_host not in _LOOPBACK_HOSTS:
            raise HTTPException(status_code=403, detail="loopback_only")
        return rt.state_snapshot()

    return app
