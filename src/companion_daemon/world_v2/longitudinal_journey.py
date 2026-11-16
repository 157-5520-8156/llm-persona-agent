from __future__ import annotations
import asyncio
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import time
import traceback
from typing import Awaitable, Callable
from .longitudinal_review import context_evidence_visibility
from .replay_evaluator import ReplayEvaluator
from .sqlite_ledger import SQLiteWorldLedger
CONTRACT = "longitudinal-journey.1"
RECIPIENT = "longitudinal-capture-user"
class JourneyClock:
    def __init__(self, at: datetime):
        self.current = at
        self._presentation_current = at
        self._waiters: list[tuple[datetime, asyncio.Future]] = []
    def now(self) -> datetime:
        return self.current
    def presentation_now(self) -> datetime:
        return self._presentation_current
    async def presentation_sleep(self, seconds: float) -> None:
        self._presentation_current += timedelta(seconds=max(0, seconds))
        await asyncio.sleep(0)
    async def timer_sleep(self, seconds: float) -> None:
        future = asyncio.get_running_loop().create_future()
        waiter = (self.current + timedelta(seconds=max(0, seconds)), future)
        self._waiters.append(waiter)
        try:
            await future
        finally:
            self._waiters.remove(waiter)
    def next_timer(self) -> datetime | None:
        return min((at for at, future in self._waiters if not future.done()), default=None)
    def advance(self, at: datetime) -> None:
        if at < self.current:
            raise ValueError("journey clock cannot move backward")
        self.current = at
        self._presentation_current = max(self._presentation_current, at)
        for due, future in tuple(self._waiters):
            if due <= at and not future.done():
                future.set_result(None)
class CaptureDelivery:
    def __init__(self, clock: JourneyClock):
        self.clock = clock
        self.records: list[dict] = []
        self._wall_started = time.monotonic()
    def wall_elapsed_seconds(self) -> float:
        return time.monotonic() - self._wall_started
    def _capture(self, kind: str, text: str) -> dict:
        identifier = f"journey-message-{len(self.records) + 1}"
        self.records.append(
            {
                "kind": kind,
                "text": text,
                "message_id": identifier,
                "virtual_at": self.clock.now().isoformat(),
                "wall_elapsed_seconds": self.wall_elapsed_seconds(),
            }
        )
        return {"status": "ok", "data": {"message_id": identifier}}
    async def send_text(self, recipient_id: str, text: str) -> dict:
        return self._capture("text", text)
    async def send_typing(self, recipient_id: str, *, state: str) -> dict:
        return self._capture("typing", state)
    async def send_reaction(self, recipient_id: str, *, message_id: str, reaction_id: str) -> dict:
        return self._capture("reaction", f"{message_id}:{reaction_id}")
    async def send_sticker(self, recipient_id: str, *, sticker_id: str) -> dict:
        return self._capture("sticker", sticker_id)
    async def get_message(self, recipient_id: str, *, message_id: str) -> dict:
        record = next((item for item in self.records if item["message_id"] == message_id), None)
        if record is None:
            return {"status": "failed", "retcode": 1}
        return {
            "status": "ok",
            "retcode": 0,
            "data": {"message_id": message_id, "message": record["text"]},
        }
def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
def cold_evidence(database: Path):
    with sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True) as connection:
        worlds = connection.execute("SELECT world_id FROM world_v2_heads").fetchall()
    if len(worlds) != 1:
        raise ValueError("a journey must contain exactly one isolated world")
    ledger = SQLiteWorldLedger(path=database, world_id=worlds[0][0])
    try:
        return ledger.export_replay_evidence()
    finally:
        ledger.close()
